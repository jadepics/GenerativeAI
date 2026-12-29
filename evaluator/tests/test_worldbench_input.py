"""Prove offline del formato Ground Truth esportato da WorldBench."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[2]


class WorldBenchInputTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="worldbench-evaluator-")
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.export = self.folder / "complete.json"
        self.run = self.folder / "run.json"
        self.output = self.folder / "evaluation.json"

    def write_export(self, scripts):
        record = {
            "identity": {"extraction": "fixture", "analysis": "fixture"},
            "value": {
                "scenario": "scenario_test",
                "status": "preliminary",
                "speech_verified": False,
                "scientific_check": "not_performed",
                "transcript": (
                    [{"source": i, "text": text} for i, text in enumerate(scripts)]
                    if scripts else None
                ),
            },
        }
        canonical = json.dumps(record, sort_keys=True, ensure_ascii=False, allow_nan=False)
        self.export.write_text(json.dumps(record), encoding="utf-8")
        self.export.with_name("sha256").write_text(
            hashlib.sha256(canonical.encode("utf-8")).hexdigest(), encoding="utf-8"
        )

    def evaluate(self, hypothesis=None):
        artifacts = []
        if hypothesis is not None:
            (self.folder / "stt.json").write_text(
                json.dumps({"provider_response": {"text": hypothesis}}), encoding="utf-8"
            )
            artifacts.append({"type": "raw_transcription", "path": "stt.json"})
        self.run.write_text(json.dumps({
            "run_id": "test-run", "status": "completed", "artifacts": artifacts,
        }), encoding="utf-8")
        return subprocess.run(
            [sys.executable, "-B", "-m", "evaluator", "--run", str(self.run),
             "--ground-truth", str(self.export), "--output", str(self.output)],
            cwd=REPO_ROOT, capture_output=True, text=True, timeout=15,
        )

    def read_report(self, hypothesis=None):
        result = self.evaluate(hypothesis)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(self.output.read_text(encoding="utf-8"))

    def test_single_script_defines_reference(self):
        self.write_export(["il gatto dorme"])
        report = self.read_report("il gatto dorma")
        self.assertEqual(report["scenario_id"], "scenario_test")
        self.assertEqual(report["metrics"]["wer"]["status"], "computed")
        self.assertAlmostEqual(report["metrics"]["wer"]["value"], 1 / 3)
        self.assertAlmostEqual(report["metrics"]["cer"]["value"], 1 / 14)
        self.assertEqual(report["ground_truth"]["reference_source"], 0)
        self.assertTrue(report["ground_truth"]["digest_verified"])
        self.assertFalse(report["ground_truth"]["speech_verified"])
        self.assertNotIn("il gatto dorme", self.output.read_text(encoding="utf-8"))

    def test_multiple_scripts_are_not_guessed(self):
        self.write_export(["primo script", "secondo script"])
        report = self.read_report("primo script")
        metric = report["metrics"]["wer"]
        self.assertEqual(metric["status"], "unavailable")
        self.assertEqual(metric["reason"], "ambiguous_ground_truth_transcript")
        self.assertIsNone(metric["value"])

    def test_document_only_export(self):
        self.write_export([])
        report = self.read_report()
        self.assertEqual(report["metrics"]["wer"]["status"], "not_applicable")

    def test_invalid_digest_is_rejected(self):
        self.write_export(["il gatto dorme"])
        self.export.with_name("sha256").write_text("0" * 64, encoding="utf-8")
        result = self.evaluate("il gatto dorma")
        self.assertEqual(result.returncode, 2)
        self.assertIn("digest sha256", result.stderr)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
