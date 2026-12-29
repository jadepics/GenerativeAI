"""Verifica il collegamento offline di una risposta del Judge al run sintetico."""

import json
from pathlib import Path
import tempfile
import unittest


EVALUATOR = Path(__file__).resolve().parents[1]
from evaluator.judge.contract import FIELDS
from evaluator.judge.pilot import build_request
from evaluator.judge.saved_report import SavedJudgeInput
from evaluator.valuta_run import build_evaluation


class SavedJudgeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="saved-judge-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        fixture = EVALUATOR / "tests" / "fixtures" / "judge_holdout_v2.json"
        case = json.loads(fixture.read_text(encoding="utf-8"))["cases"][0]
        sample = case["samples"][0]
        self.notes = self.root / "notes.md"
        self.notes.write_text(sample["notes"] + "\n", encoding="utf-8")
        self.run = self.root / "run.json"
        self.manifest = {
            "run_id": "test-calibration",
            "status": "completed",
            "synthetic": True,
            "artifacts": [{"type": "structured_notes", "path": "notes.md"}],
        }
        self.run.write_text(json.dumps(self.manifest), encoding="utf-8")
        self.pilot_path = self.root / "pilot.json"
        self.answer = {field: sample["expected"][field] for field in FIELDS}
        self.record = {
            "case_id": case["id"], "status": "compared", "finish_reason": "stop",
            "response_id": "simulato", "request": build_request(case),
            "variants": [{"sample_id": sample["id"], "alias": "A", "passed": False}],
            "content": json.dumps({"A": self.answer}),
        }
        self.source = SavedJudgeInput(self.pilot_path, fixture, case["id"], sample["id"])

    def evaluate(self):
        self.pilot_path.write_text(json.dumps({
            "model": "offline", "rubric_version": "v2", "cases": [self.record],
        }), encoding="utf-8")
        return build_evaluation(self.run, None, self.root / "evaluation.json", saved_judge=self.source)

    def test_reads_raw_answer_and_recomputes_match(self):
        report = self.evaluate()
        self.assertEqual(report["scope"], "judge_calibration")
        self.assertEqual(report["judge"]["source"], "saved_response")
        self.assertTrue(report["judge"]["comparison"]["passed"])
        self.assertEqual(report["judge"]["result"], self.answer)
        self.assertEqual(report["judge"]["inputs"]["notes"], "notes.md")

    def test_rejects_notes_that_differ_from_evaluated_sample(self):
        self.notes.write_text("Testo di un'altra prova.", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "note del run"):
            self.evaluate()

    def test_rejects_changed_sources_in_the_saved_request(self):
        message = self.record["request"]["messages"][1]
        submitted = json.loads(message["content"])
        submitted["sources"][0]["text"] = "Una fonte diversa."
        message["content"] = json.dumps(submitted)
        with self.assertRaisesRegex(ValueError, "sources"):
            self.evaluate()

    def test_rejects_attaching_fixture_score_to_real_run(self):
        self.manifest["synthetic"] = False
        self.run.write_text(json.dumps(self.manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "run sintetico"):
            self.evaluate()


if __name__ == "__main__":
    unittest.main()
