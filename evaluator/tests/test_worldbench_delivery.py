"""Collauda il contratto handoff, run e Ground Truth senza servizi esterni."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from evaluator.worldbench_input import json_digest

ROOT = Path(__file__).resolve().parents[2]


def write_json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


class WorldBenchDeliveryTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix="wb-delivery-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.output_dir = self.root / "aippunti"
        self.run_dir = self.output_dir / "run_test"
        self.run_dir.mkdir(parents=True)
        self.run_path = self.run_dir / "run.json"
        self.request_path = self.root / "richiesta.json"
        self.handoff_path = self.root / "handoff.json"
        self.preparation_dir = self.root / "prep"
        self.preparation_path = self.preparation_dir / "private" / "complete.json"
        self.preparation_path.parent.mkdir(parents=True)
        self.export_path = self.root / "complete.json"
        self.report_path = self.root / "evaluation.json"
        self.audio = self.preparation_dir / "attachments" / "lezione.wav"
        self.slide = self.preparation_dir / "attachments" / "slide.pdf"
        for path in (self.audio, self.slide):
            path.parent.mkdir(exist_ok=True)
            path.touch()
        self.run = {"run_id": "run_test", "status": "partial", "artifacts": [
            {"type": "raw_transcription", "path": "stt.json", "source_id": "source_001"},
            {"type": "structured_notes", "path": "notes.md",
             "source_artifacts": {"source_001": "stt.json"}},
            {"type": "final_pdf", "path": "appunti.pdf"},
        ]}
        self.request = {"message": "Genera appunti.", "attachments": [str(self.audio), str(self.slide)],
                        "output_dir": str(self.output_dir)}
        preparation = {"status": "completed", "scenario_id": "scenario_test",
                       "sources": [{"attachment": {"path": str(path)}} for path in (self.audio, self.slide)]}
        self.handoff = {"status": "partial", "exit_code": 3, "scenario_id": "scenario_test",
                        "preparation": str(self.preparation_dir), "preparation_manifest": str(self.preparation_path),
                        "request_path": str(self.request_path), "output_dir": str(self.output_dir),
                        "aippunti": {"run_id": "run_test", "status": "partial", "manifest_path": str(self.run_path)}}
        self.export = {"identity": {}, "value": {
            "scenario": "scenario_test", "status": "preliminary", "message": self.request["message"],
            "manifest": json_digest(preparation), "transcript": [{"source": 0, "text": "il pendolo oscilla"}],
        }}
        write_json(self.preparation_path, preparation)
        write_json(self.run_dir / "stt.json", {"provider_response": {"text": "il pendolo oscilla"}})
        write_json(self.run_dir / "events.jsonl", {"event": "request_validated", "run_id": "run_test",
                   "input_sources": [{"source_id": "source_001", "kind": "audio"},
                                     {"source_id": "source_002", "kind": "document"}]})

    def evaluate(self, *, write_digest=True):
        write_json(self.run_path, self.run)
        write_json(self.request_path, self.request)
        write_json(self.handoff_path, self.handoff)
        write_json(self.export_path, self.export)
        if write_digest:
            self.export_path.with_name("sha256").write_text(json_digest(self.export), encoding="ascii")
        return subprocess.run(
            [sys.executable, "-B", "-m", "evaluator", "--handoff", str(self.handoff_path),
             "--ground-truth", str(self.export_path), "--output", str(self.report_path)],
            cwd=ROOT, capture_output=True, text=True, timeout=15,
        )

    def read_report(self):
        invocation = self.evaluate()
        self.assertEqual(invocation.returncode, 0, invocation.stderr)
        return json.loads(self.report_path.read_text(encoding="utf-8"))

    def test_partial_run_uses_same_scenario_and_lists_missing_sources(self):
        report = self.read_report()
        self.assertEqual(report["scenario_id"], "scenario_test")
        self.assertEqual(report["run_status"], "partial")
        self.assertEqual(report["inputs"]["handoff"], "handoff.json")
        self.assertTrue(report["ground_truth"]["digest_verified"])
        self.assertEqual(report["metrics"]["wer"]["value"], 0)
        self.assertEqual(report["source_coverage"], {
            "status": "computed", "requested": ["source_001", "source_002"],
            "used": ["source_001"], "not_used": ["source_002"],
        })

    def test_failed_run_keeps_intermediate_transcription_available(self):
        self.run["status"] = "failed"
        self.handoff.update(status="failed", exit_code=1)
        self.handoff["aippunti"]["status"] = "failed"
        self.run["artifacts"] = self.run["artifacts"][:1]
        report = self.read_report()
        self.assertEqual(report["run_status"], "failed")
        self.assertEqual(report["metrics"]["cer"]["value"], 0)
        self.assertEqual(report["source_coverage"]["reason"], "missing_structured_notes")

    def test_failed_handoff_without_attachments_still_has_a_report(self):
        self.run.update(status="failed", artifacts=[])
        self.handoff.update(status="failed", exit_code=1)
        self.handoff["aippunti"]["status"] = "failed"
        self.request["attachments"] = []
        preparation = json.loads(self.preparation_path.read_text(encoding="utf-8"))
        preparation["sources"] = []
        write_json(self.preparation_path, preparation)
        self.export["value"].update(manifest=json_digest(preparation), transcript=None)
        write_json(self.run_dir / "events.jsonl", {"event": "request_rejected", "run_id": "run_test"})

        report = self.read_report()
        self.assertEqual(report["run_status"], "failed")
        self.assertEqual(report["metrics"]["wer"]["status"], "not_applicable")
        self.assertEqual(report["source_coverage"]["reason"], "invalid_or_missing_request_event")

    def test_legacy_manifest_keeps_unknown_usage_unavailable(self):
        del self.run["artifacts"][1]["source_artifacts"]
        report = self.read_report()
        self.assertEqual(report["source_coverage"]["reason"], "missing_source_artifacts")

    def test_same_scenario_with_different_preparation_is_rejected(self):
        self.export["value"]["manifest"] = "0" * 64
        invocation = self.evaluate()
        self.assertEqual(invocation.returncode, 2)
        self.assertIn("preparazione o richiesta diversa", invocation.stderr)
        self.assertFalse(self.report_path.exists())

    def test_handoff_requires_verified_digest_for_ground_truth(self):
        invocation = self.evaluate(write_digest=False)
        self.assertEqual(invocation.returncode, 2)
        self.assertIn("file sha256", invocation.stderr)
        self.assertFalse(self.report_path.exists())

    def test_handoff_rejects_mismatched_run_metadata(self):
        self.run["run_id"] = "other_run"
        invocation = self.evaluate()
        self.assertEqual(invocation.returncode, 2)
        self.assertIn("non coincidono con l'handoff", invocation.stderr)
        self.assertFalse(self.report_path.exists())


if __name__ == "__main__":
    unittest.main()
