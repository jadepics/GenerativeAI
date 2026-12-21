"""Test di integrazione end-to-end con provider finto. Non consumano quote Groq."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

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
        self.audio = self.materials / "lezione.mp3"
        self.audio.write_bytes(b"offline-test-only")
        self.policy = Policy(self.app_dir, (self.materials.resolve(),),
                             (self.results.resolve(),), frozenset({".mp3", ".pdf"}))
        # Engine legge il catalogo interno previsto dal package nella struttura aippunti/config.
        (self.app_dir / "config").mkdir()
        real_config = Path(__file__).resolve().parents[1] / "aippunti" / "config" / "models.json"
        (self.app_dir / "config" / "models.json").write_bytes(real_config.read_bytes())
        self.req = self.app_dir / "richiesta.json"
        self.audio_before = self.audio.read_bytes()

    def write_request(self, message="Genera appunti universitari completi"):
        self.req.write_text(json.dumps({"message": message, "attachments": ["materials/lezione.mp3"],
                                        "output_dir": "results"}), encoding="utf-8")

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
