"""Passaggio WorldBench–AIppunti con una CLI reale e provider simulati."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path[:0] = [str(ROOT), str(ROOT / "aippunti")]

from reportlab.pdfgen import canvas
from test_agent import FakeGroq
from test_worldbench_gemini import FakeLLM, answer
from test_worldbench_materials import FakeTTS
from worldbench.config import Settings
from worldbench.run_scenario import run_scenario


class MixedGroq(FakeGroq):
    def chat(self, *, model, messages, tools=None, max_tokens=None):
        if not tools:
            prompt = messages[-1]["content"]
            if "Lezione su algoritmi e strutture dati." not in prompt or "La slide aggiunge il dato 42." not in prompt:
                raise AssertionError("Il generatore deve ricevere entrambe le fonti")
            return super().chat(model=model, messages=messages, max_tokens=max_tokens)

        calls = [
            ("transcribe_audio", {"source_id": "source_001", "model": "whisper-large-v3-turbo"}),
            ("read_document", {"source_id": "source_002"}),
            ("generate_notes", {"model": "openai/gpt-oss-20b"}),
            ("render_pdf", {}),
        ]
        reply = {"role": "assistant", "content": "Concluso"}
        if self.step < len(calls):
            name, arguments = calls[self.step]
            reply["tool_calls"] = [{"id": f"tool_{self.step}", "type": "function",
                                    "function": {"name": name, "arguments": json.dumps(arguments)}}]
        self.step += 1
        return {"model": model, "choices": [{"message": reply}]}


class HandoffTests(unittest.TestCase):
    def setUp(self):
        root = str(Path(tempfile.mkdtemp(prefix="wb-")).resolve())
        self.root = Path("\\\\?\\" + root if os.name == "nt" else root)
        self.addCleanup(shutil.rmtree, self.root)
        self.settings = Settings(data_root=Path(root) / "w")
        (self.root / "lezione.txt").write_text("Una lezione sintetica sugli algoritmi.", encoding="utf-8")
        page = canvas.Canvas(str(self.root / "slide.pdf"))
        page.drawString(40, 740, "La slide aggiunge il dato 42.")
        page.save()
        self.scenario = self.root / "scenario.json"
        self.scenario.write_text(json.dumps({
            "scenario_id": "prova_mista",
            "instruction": "Istruzione privata di prova.",
            "sources": [{"file": "lezione.txt", "role": "audio_script"},
                        {"file": "slide.pdf", "role": "document"}],
        }), encoding="utf-8")

    def test_mixed_scenario_reaches_real_aippunti_cli_and_records_run_id(self):
        tts = FakeTTS()
        providers = {"AIPPUNTI_ORCHESTRATOR_PROVIDER": "groq", "AIPPUNTI_NOTES_PROVIDER": "groq"}
        with patch.dict(os.environ, providers):
            handoff = run_scenario(
                self.scenario, self.settings, llm=FakeLLM(answer(message="Integra audio e slide.")), tts=tts,
                aippunti_command=(sys.executable, str(Path(__file__).resolve())),
            )
        self.assertEqual(len(tts.calls), 1)
        result = json.loads(handoff.read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "completed", result.get("error"))
        self.assertEqual(result["scenario_id"], "prova_mista")
        self.assertEqual(result["exit_code"], 0)
        request = json.loads(Path(result["request_path"]).read_text(encoding="utf-8"))
        self.assertEqual(set(request), {"message", "attachments", "output_dir"})
        self.assertEqual(request["message"], "Integra audio e slide.")
        attachments = [Path(path) for path in request["attachments"]]
        self.assertEqual([path.suffix for path in attachments], [".wav", ".pdf"])
        public = Path(result["preparation"]) / "attachments"
        self.assertTrue(all(path.is_relative_to(public) for path in attachments))
        manifest_path = Path(result["aippunti"]["manifest_path"])
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(result["aippunti"]["run_id"], manifest["run_id"])
        self.assertTrue((manifest_path.parent / "appunti.pdf").stat().st_size)
        draft = next(entry for entry in manifest["artifacts"] if entry["type"] == "notes_draft")
        self.assertEqual(set(draft["source_artifacts"]), {"source_001", "source_002"})

    def test_startup_error_is_recorded_without_assigning_a_run_id(self):
        with patch("worldbench.run_scenario.subprocess.run", side_effect=OSError("Avvio impossibile")):
            handoff = run_scenario(self.scenario, self.settings, llm=FakeLLM(answer()), tts=FakeTTS())
        result = json.loads(handoff.read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "failed")
        self.assertIsNone(result["aippunti"])
        self.assertEqual(result["error"]["stage"], "launch")
        self.assertTrue(Path(result["request_path"]).is_file())

    def test_failed_aippunti_run_keeps_its_run_id(self):
        providers = {"AIPPUNTI_ORCHESTRATOR_PROVIDER": "groq", "AIPPUNTI_NOTES_PROVIDER": "groq",
                     "AIPPUNTI_MAX_AGENT_STEPS": "1"}
        with patch.dict("os.environ", providers):
            manifest = run_scenario(
                self.scenario, self.settings, llm=FakeLLM(answer()), tts=FakeTTS(),
                aippunti_command=(sys.executable, str(Path(__file__).resolve())),
            )
        result = json.loads(manifest.read_text(encoding="utf-8"))
        self.assertEqual(result["exit_code"], 1)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["aippunti"]["status"], "failed")
        self.assertTrue(result["aippunti"]["run_id"].startswith("run_"))


if __name__ == "__main__":
    from app import foundation
    import runpy

    execute = foundation.execute
    with patch("dotenv.load_dotenv", return_value=False), patch.object(
            foundation, "execute",
            side_effect=lambda path, policy, **kwargs: execute(path, policy, gateway=MixedGroq(), **kwargs)):
        runpy.run_path(str(ROOT / "aippunti" / "main.py"), run_name="__main__")
