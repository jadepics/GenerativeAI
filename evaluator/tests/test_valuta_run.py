"""Test locali del report STT, senza invocare AIppunti o Groq."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[2]


class ValutaRunTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="valuta-run-")
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)

    def genera_report(
        self, *, attachment: str, run_status: str,
        hypothesis: str | None = None, reference: str | None = None,
    ) -> dict:
        request_path = self.folder / "richiesta.json"
        request = {
            "message": "Genera appunti dalla lezione.",
            "attachments": [attachment],
            "output_dir": "results",
        }
        request_path.write_text(json.dumps(request), encoding="utf-8")

        artifacts = []
        if hypothesis is not None:
            transcript_dir = self.folder / "artifacts"
            transcript_dir.mkdir()
            transcript_path = transcript_dir / "stt_001.json"
            transcript = {"provider_response": {"text": hypothesis}}
            transcript_path.write_text(json.dumps(transcript), encoding="utf-8")
            artifacts.append({"type": "raw_transcription", "path": "artifacts/stt_001.json"})

        run_path = self.folder / "run.json"
        manifest = {"run_id": "run_di_test", "status": run_status, "artifacts": artifacts}
        run_path.write_text(json.dumps(manifest), encoding="utf-8")

        output_path = self.folder / "evaluation.json"
        command = [
            sys.executable, "-B", "-m", "evaluator", "--run", str(run_path),
            "--request", str(request_path), "--output", str(output_path),
        ]
        if reference is not None:
            reference_path = self.folder / "reference.txt"
            reference_path.write_text(reference, encoding="utf-8")
            command += ["--reference", str(reference_path)]

        completed = subprocess.run(command, cwd=REPO_ROOT, capture_output=True, text=True, timeout=15)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        report = json.loads(output_path.read_text(encoding="utf-8"))
        self.assertEqual(report["run_id"], "run_di_test")
        self.assertEqual(report["run_status"], run_status)
        self.assertEqual(report["status"], "completed")
        return report

    def verifica_metriche_calcolate(self, report: dict):
        for metric, expected in (("wer", 1 / 3), ("cer", 1 / 14)):
            with self.subTest(metric=metric):
                result = report["metrics"][metric]
                self.assertEqual(result["status"], "computed")
                self.assertAlmostEqual(result["value"], expected)

    def verifica_metriche_senza_valore(self, report: dict, status: str, reason: str):
        for metric in ("wer", "cer"):
            with self.subTest(metric=metric):
                result = report["metrics"][metric]
                self.assertEqual(result["status"], status)
                self.assertIsNone(result["value"])
                self.assertEqual(result["reason"], reason)

    def test_audio_con_trascrizione_e_riferimento(self):
        report = self.genera_report(
            attachment="materials/lezione.wav", run_status="completed",
            hypothesis="il gatto dorma", reference="il gatto dorme",
        )
        self.assertTrue(report["inputs"]["has_audio"])
        self.verifica_metriche_calcolate(report)

    def test_solo_slide(self):
        report = self.genera_report(attachment="materials/slide.pdf", run_status="completed")
        self.assertFalse(report["inputs"]["has_audio"])
        self.verifica_metriche_senza_valore(report, "not_applicable", "no_audio_input")

    def test_audio_senza_trascrizione(self):
        report = self.genera_report(
            attachment="materials/lezione.wav", run_status="failed",
            reference="il gatto dorme",
        )
        self.assertTrue(report["inputs"]["has_audio"])
        self.verifica_metriche_senza_valore(report, "unavailable", "missing_transcript")

    def test_pdf_mancante_con_trascrizione(self):
        report = self.genera_report(
            attachment="materials/lezione.wav", run_status="failed",
            hypothesis="il gatto dorma", reference="il gatto dorme",
        )
        self.assertEqual(report["inputs"]["stt_artifact"], "artifacts/stt_001.json")
        self.verifica_metriche_calcolate(report)


if __name__ == "__main__":
    unittest.main()
