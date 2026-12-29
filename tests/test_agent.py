"""Test di integrazione end-to-end con provider finto. Non consumano quote Groq."""
from __future__ import annotations

import json
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from aippunti.app.foundation import Policy, execute
from aippunti.app.engine import Settings, explicit_model_constraints, ConstraintError
from aippunti.app.groq_gateway import ProviderError


class FakeGroq:
    def __init__(self):
        self.calls = []
        self.step = 0

    def chat(self, *, model, messages, tools=None, max_tokens=None):
        self.calls.append(("chat", model))
        if tools:
            self.step += 1
            sequence = [
                ("transcribe_audio", {"source_id": "source_001", "model": "whisper-large-v3-turbo"}),
                ("generate_notes", {"model": "openai/gpt-oss-20b"}),
                ("render_pdf", {}),
            ]
            if self.step <= len(sequence):
                tool, arguments = sequence[self.step - 1]
                msg = {"role": "assistant", "content": "", "tool_calls": [
                    {"id": f"tool_{self.step}", "type": "function", "function": {"name": tool,
                                                      "arguments": json.dumps(arguments)}}]}
            else:
                msg = {"role": "assistant", "content": "Ho completato gli appunti."}
        else:
            msg = {"role": "assistant", "content": "# Lezione di prova\n\n## Introduzione\n\nDefinizione di algoritmi e strutture dati.\n\n- Esempio A\n"}
        return {"model": model, "choices": [{"message": msg}],
                "usage": {"prompt_tokens": 60, "completion_tokens": 40, "total_tokens": 100}}

    def transcribe(self, *, path, model):
        self.calls.append(("stt", model))
        return {"text": "Lezione su algoritmi e strutture dati. Esempio A.",
                "language": "it", "segments": [{"text": "Lezione su algoritmi...", "start": 0, "end": 3}]}


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app_dir = Path(self.tmp.name)
        self.materials = self.app_dir / "materials"
        self.results = self.app_dir / "results"
        self.materials.mkdir()
        self.audio = self.materials / "lezione.wav"
        with wave.open(str(self.audio), "wb") as writer:
            writer.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            writer.writeframes(b"\0\0" * 8000)
        self.policy = Policy(self.app_dir, (self.materials.resolve(),),
                             (self.results.resolve(),), frozenset({".wav", ".pdf"}))
        # Engine legge il catalogo interno previsto dal package nella struttura aippunti/config.
        (self.app_dir / "config").mkdir()
        real_config = Path(__file__).resolve().parents[1] / "aippunti" / "config" / "models.json"
        (self.app_dir / "config" / "models.json").write_bytes(real_config.read_bytes())
        self.req = self.app_dir / "richiesta.json"
        self.audio_before = self.audio.read_bytes()

    def write_request(self, message="Genera appunti universitari completi"):
        self.req.write_text(json.dumps({"message": message, "attachments": ["materials/lezione.wav"],
                                        "output_dir": "results"}), encoding="utf-8")

    def test_gemini_orchestrator_routes_notes_to_groq_and_recovers(self):
        import httpx

        self.write_request()
        groq = FakeGroq()
        orchestrator = FakeGroq()

        def gemini_reply(url, *, json, **kwargs):
            self.assertTrue(url.endswith("/openai/chat/completions"))
            self.assertEqual(json["model"], "gemini-3.1-flash-lite")
            if orchestrator.step == 2:
                return httpx.Response(429)
            return httpx.Response(200, json=orchestrator.chat(
                model=json["model"], messages=json["messages"], tools=json["tools"],
            ))

        settings = {"AIPPUNTI_ORCHESTRATOR_PROVIDER": "gemini", "AIPPUNTI_NOTES_PROVIDER": "groq",
                    "GEMINI_API_KEY": "test-key"}
        with patch.dict("os.environ", settings), patch(
                "aippunti.app.gemini_gateway.httpx.post", side_effect=gemini_reply) as post:
            manifest, status = execute(self.req, self.policy, gateway=groq)
            resumed, resumed_status = execute(self.req, self.policy, gateway=FakeGroq(), resume=True)
        self.assertEqual((status, resumed_status), ("completed", "completed"))
        self.assertEqual(post.call_count, 3)
        self.assertEqual(groq.calls, [("stt", "whisper-large-v3-turbo"), ("chat", "openai/gpt-oss-20b")])
        self.assertTrue((manifest.parent / "appunti.pdf").is_file())
        self.assertTrue((resumed.parent / "appunti.pdf").is_file())

    def test_long_transcript_resumes_after_block_rate_limit(self):
        source_text = "Una cache memorizza temporaneamente i dati richiesti. " * 24

        class LimitedGroq(FakeGroq):
            def transcribe(self, *, path, model):
                result = super().transcribe(path=path, model=model)
                result["text"] = source_text
                return result

            def chat(self, **kwargs):
                if not kwargs.get("tools") and self.calls[-1] == ("chat", "openai/gpt-oss-20b"):
                    raise ProviderError("Quota esaurita", status_code=429)
                return super().chat(**kwargs)

        self.write_request()
        settings = {"AIPPUNTI_MAX_SOURCE_CHARS": "1000", "AIPPUNTI_NOTES_PROVIDER": "groq",
                    "AIPPUNTI_ORCHESTRATOR_PROVIDER": "groq"}
        with patch.dict("os.environ", settings):
            original, original_status = execute(self.req, self.policy, gateway=LimitedGroq())
            self.assertEqual(original_status, "failed")
            original_bytes = original.read_bytes()
            old_artifacts = json.loads(original_bytes)["artifacts"]
            checkpoints = [artifact for artifact in old_artifacts if artifact["type"] == "notes_checkpoint"]
            self.assertEqual([artifact["block"] for artifact in checkpoints], [1])

            stub = FakeGroq()
            manifest, status = execute(self.req, self.policy, gateway=stub, resume=True)
            self.assertEqual(status, "completed")
            self.assertEqual(original.read_bytes(), original_bytes)
            self.assertTrue((manifest.parent / "appunti.pdf").is_file())
            artifacts = json.loads(manifest.read_text(encoding="utf-8"))["artifacts"]
            recovered = [artifact for artifact in artifacts if artifact["type"] == "notes_checkpoint"]
            self.assertEqual([entry["stage"] for entry in recovered], ["block", "block", "block", "merge"])
            self.assertEqual(recovered[0]["reused_from"]["run_id"], original.parent.name)
            self.assertEqual(stub.calls, [("chat", "openai/gpt-oss-20b")] * 3)

            cached = FakeGroq()
            _, status = execute(self.req, self.policy, gateway=cached, resume=True)
            self.assertEqual(status, "completed")
            self.assertEqual(cached.calls, [])

    def test_cloudflare_resume_uses_only_cloudflare_and_preserves_provider_logs(self):
        import httpx

        self.write_request()
        with patch.dict("os.environ", {"AIPPUNTI_ORCHESTRATOR_PROVIDER": "groq",
                                       "AIPPUNTI_NOTES_PROVIDER": "groq"}):
            source, status = execute(self.req, self.policy, gateway=FakeGroq())
        self.assertEqual(status, "completed")
        model = "@cf/openai/gpt-oss-120b"
        self.write_request(f"Usa il modello {model} per gli appunti.")
        response = httpx.Response(200, json={
            "model": model,
            "choices": [{"message": {"content": "# Appunti\nEsempio A."}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 40, "completion_tokens": 10, "total_tokens": 50},
        })
        credentials = {
            "AIPPUNTI_ORCHESTRATOR_PROVIDER": "gemini",
            "AIPPUNTI_NOTES_PROVIDER": "cloudflare",
            "GROQ_API_KEY": "",
            "GEMINI_API_KEY": "",
            "CLOUDFLARE_ACCOUNT_ID": "a" * 32,
            "CLOUDFLARE_API_TOKEN": "test-token",
        }
        with patch.dict("os.environ", credentials), patch(
                "aippunti.app.cloudflare_gateway.httpx.post",
                side_effect=[response, httpx.Response(429)]) as post:
            manifest, status = execute(self.req, self.policy, resume=True)
            failed, failed_status = execute(self.req, self.policy, resume=True)

        self.assertEqual((status, failed_status), ("completed", "failed"))
        self.assertEqual(post.call_count, 2)
        url = f"https://api.cloudflare.com/client/v4/accounts/{credentials['CLOUDFLARE_ACCOUNT_ID']}/ai/v1/chat/completions"
        for call in post.call_args_list:
            self.assertEqual(call.args[0], url)
            self.assertEqual(call.kwargs["headers"], {"Authorization": "Bearer test-token"})
            request = call.kwargs["json"]
            self.assertEqual(request["model"], model)
            self.assertIn("Lezione su algoritmi e strutture dati.", request["messages"][-1]["content"])
        self.assertTrue((manifest.parent / "appunti.pdf").is_file())
        artifacts = json.loads(manifest.read_text(encoding="utf-8"))["artifacts"]
        self.assertEqual(artifacts[0]["reused_from"]["run_id"], source.parent.name)
        self.assertEqual(artifacts[1]["provider"], "cloudflare")
        for run, outcome in ((manifest, "completed"), (failed, "failed")):
            events = [json.loads(line) for line in (run.parent / "events.jsonl").read_text(
                encoding="utf-8").splitlines()]
            calls = [event for event in events if event["event"] == f"provider_call_{outcome}"]
            self.assertEqual([(event["provider"], event["purpose"]) for event in calls],
                             [("cloudflare", "notes_generation")])
            self.assertEqual(calls[0].get("total_tokens" if outcome == "completed" else "http_status"),
                             50 if outcome == "completed" else 429)

    def test_completed_audio_to_pdf_and_trace(self):
        self.write_request()
        stub = FakeGroq()
        manifest, status = execute(self.req, self.policy, gateway=stub)
        self.assertEqual(status, "completed")
        folder = manifest.parent
        self.assertTrue((folder / "notes.md").is_file())
        self.assertTrue((folder / "appunti.pdf").is_file())
        self.assertTrue((folder / "artifacts" / "stt_001.json").is_file())
        self.assertTrue((folder / "artifacts" / "notes_draft_001.md").is_file())
        self.assertEqual(self.audio.read_bytes(), self.audio_before)
        data = json.loads(manifest.read_text(encoding="utf-8"))
        self.assertEqual(data["status"], "completed")
        self.assertEqual(len(data["artifacts"]), 4)
        self.assertIn(("stt", "whisper-large-v3-turbo"), stub.calls)
        events = [json.loads(line) for line in (folder / "events.jsonl").read_text().splitlines()]
        self.assertEqual(sum(event["event"] == "orchestrator_decision" for event in events), 3)
        self.assertTrue(any(event["event"] == "provider_call_completed" for event in events))
        from pypdf import PdfReader
        reader = PdfReader(str(folder / "appunti.pdf"))
        self.assertIn("Introduzione", reader.pages[0].extract_text())

    def test_resume_transcribes_only_missing_segments_after_a_429_at_minute_45(self):
        frames_per_segment = 300 * 8000
        audio_frames = b"\0\0" * frames_per_segment
        with wave.open(str(self.audio), "wb") as writer:
            writer.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            for _ in range(18):
                writer.writeframesraw(audio_frames)
        self.write_request()

        class SegmentWhisper(FakeGroq):
            def __init__(self, fail_at=None):
                super().__init__()
                self.uploads = []
                self.fail_at = fail_at

            def transcribe(self, *, path, model):
                index = int(path.stem.split("_")[-1])
                with wave.open(str(path), "rb") as reader:
                    if reader.getnframes() != frames_per_segment:
                        raise AssertionError("Durata del segmento inattesa")
                self.uploads.append(index)
                if index == self.fail_at:
                    raise ProviderError("Quota esaurita", status_code=429)
                text = f"Contenuto del segmento {index}."
                return {"text": text, "segments": [{"text": text, "start": 2, "end": 4}]}

        interrupted = SegmentWhisper(fail_at=10)
        resumed = SegmentWhisper()
        settings = {"AIPPUNTI_NOTES_PROVIDER": "groq", "AIPPUNTI_ORCHESTRATOR_PROVIDER": "groq",
                    "AIPPUNTI_AUDIO_SEGMENT_SECONDS": "300", "AIPPUNTI_MAX_PROVIDER_CALLS": "18"}
        with patch.dict("os.environ", settings):
            old_manifest, status = execute(self.req, self.policy, gateway=interrupted)
            self.assertEqual(status, "failed")
            old_bytes = old_manifest.read_bytes()
            old = json.loads(old_bytes)
            self.assertIn("Segmento 10/18", old["error"]["message"])
            checkpoints = [a for a in old["artifacts"] if a["type"] == "audio_segment_transcription"]
            self.assertEqual([a["index"] for a in checkpoints], list(range(1, 10)))
            self.assertEqual(interrupted.uploads, list(range(1, 11)))
            self.assertFalse(any(a["type"] == "raw_transcription" for a in old["artifacts"]))

            manifest, status = execute(self.req, self.policy, gateway=resumed, resume=True)
            self.assertEqual(status, "completed")

        self.assertEqual(old_manifest.read_bytes(), old_bytes)
        self.assertEqual(resumed.uploads, list(range(10, 19)))
        self.assertTrue((manifest.parent / "appunti.pdf").is_file())
        artifacts = json.loads(manifest.read_text(encoding="utf-8"))["artifacts"]
        complete = next(a for a in artifacts if a["type"] == "raw_transcription")
        self.assertEqual(len(complete["segment_artifacts"]), 18)
        transcript = json.loads((manifest.parent / complete["path"]).read_text(encoding="utf-8"))
        tenth = transcript["provider_response"]["segments"][9]
        self.assertEqual(tenth, {"text": "Contenuto del segmento 10.", "start": 2702.0, "end": 2704.0})
        from aippunti.app.rag import ask_lesson
        result = ask_lesson(self.policy, manifest, "segmento 18", retrieve_only=True)
        self.assertIn("lezione.wav, 85:02–85:04", result)

    def test_forced_model_is_respected_not_silently_substituted(self):
        self.write_request("Utilizza il modello whisper-large-v3 per la trascrizione.")
        manifest, status = execute(self.req, self.policy, gateway=FakeGroq())
        self.assertEqual(status, "failed")
        self.assertIn("Modello obbligatorio", json.loads(manifest.read_text())["error"]["message"])

    def test_unknown_forced_model_rejected(self):
        self.write_request("Utilizza il modello whisper-inesistente per la trascrizione.")
        manifest, status = execute(self.req, self.policy, gateway=FakeGroq())
        self.assertEqual(status, "failed")
        self.assertIn("non disponibile", json.loads(manifest.read_text())["error"]["message"])

    def test_orchestrator_change_from_prompt_rejected(self):
        self.write_request("Cambia il modello orchestratore a modello-xyz e genera gli appunti.")
        manifest, status = execute(self.req, self.policy, gateway=FakeGroq())
        self.assertEqual(status, "failed")
        self.assertIn("orchestratore", json.loads(manifest.read_text())["error"]["message"])

    def test_pdf_only_complete(self):
        from reportlab.pdfgen import canvas
        pdf = self.materials / "slide.pdf"
        c = canvas.Canvas(str(pdf))
        c.drawString(40, 740, "Lezione di algoritmi: grafi, nodi e archi.")
        c.save()
        self.req.write_text(json.dumps({"message": "Genera appunti dalle slide", 
                                        "attachments": ["materials/slide.pdf"],
                                        "output_dir": "results"}), encoding="utf-8")
        class FakePdfRun(FakeGroq):
            def chat(self, *, model, messages, tools=None, max_tokens=None):
                if tools:
                    self.step += 1
                    order = [("read_document", {"source_id":"source_001"}),
                             ("generate_notes", {"model":"openai/gpt-oss-20b"}),
                             ("render_pdf", {})]
                    if self.step <= len(order):
                        name, args = order[self.step-1]
                        return {"model": model, "choices": [{"message": {"role":"assistant", "tool_calls":[
                          {"id":f"call_{self.step}", "type":"function", "function":{
                           "name": name, "arguments":json.dumps(args)}}]}}]}
                    return {"model": model, "choices": [{"message": {"role":"assistant", "content":"Fatto"}}]}
                return super().chat(model=model, messages=messages, tools=tools, max_tokens=max_tokens)
        manifest, status = execute(self.req, self.policy, gateway=FakePdfRun())
        self.assertEqual(status, "completed")
        self.assertTrue((manifest.parent / "artifacts" / "document_001.json").exists())
        self.assertTrue((manifest.parent / "appunti.pdf").exists())

    def test_same_tool_can_be_recalled_preserving_raw_outputs(self):
        class FakeRetry(FakeGroq):
            def chat(self, *, model, messages, tools=None, max_tokens=None):
                if tools:
                    self.step += 1
                    order = [("transcribe_audio", {"source_id":"source_001", "model":"whisper-large-v3-turbo"}),
                             ("transcribe_audio", {"source_id":"source_001", "model":"whisper-large-v3"}),
                             ("generate_notes", {"model":"openai/gpt-oss-20b"}),
                             ("render_pdf", {})]
                    if self.step <= len(order):
                        name, args = order[self.step-1]
                        return {"model": model, "choices": [{"message": {"role":"assistant", "tool_calls":[
                          {"id":f"call_{self.step}","type":"function", "function":{
                            "name":name,"arguments":json.dumps(args)}}]}}]}
                    return {"model":model, "choices":[{"message":{"role":"assistant","content":"Fatto"}}]}
                return super().chat(model=model, messages=messages, tools=tools, max_tokens=max_tokens)
        self.write_request()
        manifest, status = execute(self.req, self.policy, gateway=FakeRetry())
        self.assertEqual(status, "completed")
        self.assertTrue((manifest.parent / "artifacts" / "stt_001.json").exists())
        self.assertTrue((manifest.parent / "artifacts" / "stt_002.json").exists())
        self.assertEqual(json.loads((manifest.parent / "artifacts" / "stt_002.json").read_text())["model"], "whisper-large-v3")

    def test_multi_run_not_overwrite(self):
        self.write_request()
        m1, a = execute(self.req, self.policy, gateway=FakeGroq())
        m2, b = execute(self.req, self.policy, gateway=FakeGroq())
        self.assertEqual((a,b), ("completed", "completed"))
        self.assertNotEqual(m1, m2)
        self.assertTrue((m1.parent / "appunti.pdf").exists())


if __name__ == "__main__":
    unittest.main()
