"""Verifica offline l'invio di una sola variante con la rubrica aggiornata."""

import json
from pathlib import Path
import tempfile
import unittest


EVALUATOR = Path(__file__).resolve().parents[1]
from evaluator.judge.contract import FIELDS
from evaluator.judge.pilot import run_pilot


class JudgeSinglePilotTests(unittest.TestCase):
    def setUp(self):
        fixture = EVALUATOR / "tests" / "fixtures" / "judge_holdout_v2.json"
        self.cases = json.loads(fixture.read_text(encoding="utf-8"))["cases"]
        directory = tempfile.TemporaryDirectory(prefix="judge-single-")
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name) / "pilot.json"

    def test_single_call_and_explicit_false_conflict_quote(self):
        calls = []
        sample = self.cases[0]["samples"][0]

        def fake_provider(request):
            calls.append(request)
            instruction, data = request["messages"]
            packet = json.loads(data["content"])
            self.assertEqual(list(packet["variants"]), ["A"])
            self.assertNotIn("expected", packet)
            self.assertNotIn("human_annotation", packet)
            self.assertIn("inserisci anche in unsupported_claims", instruction["content"])
            self.assertIn("anche se la formula è matematicamente corretta", instruction["content"])
            self.assertIn("Prova a isolare la stessa variabile", instruction["content"])
            answer = {"A": {field: sample["expected"][field] for field in FIELDS}}
            return {"response_id": "simulato", "finish_reason": "stop",
                    "content": json.dumps(answer), "usage": {"total_tokens": 10}}

        report = run_pilot(self.cases, self.output, fake_provider, single=True)
        self.assertEqual(len(calls), 1)
        self.assertEqual(report["rubric_version"], "v4")
        self.assertEqual(report["summary"]["variants_matched"], 1)

    def test_single_mode_rejects_multiple_samples_before_calling(self):
        case = self.cases[0]
        case["samples"].append(case["samples"][0])

        def forbidden_call(_):
            self.fail("Non deve partire una richiesta.")

        with self.assertRaises(ValueError):
            run_pilot(self.cases, self.output, forbidden_call, single=True)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
