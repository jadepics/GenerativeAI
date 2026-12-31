"""Verifica offline l'input e il confronto del Judge su tre casi annotati."""

import copy
import json
from pathlib import Path
import subprocess
import sys
import unittest


EVALUATOR = Path(__file__).resolve().parents[1]
from evaluator.judge.contract import FIELDS, build_judge_payload, compare_to_expected, response_schema


class JudgeContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture = EVALUATOR / "tests" / "fixtures" / "judge_cases.json"
        cls.cases = json.loads(fixture.read_text(encoding="utf-8"))["cases"]

    def response_from_annotations(self, sample):
        expected = sample["expected"]
        return copy.deepcopy({field: expected.get(field, []) for field in FIELDS})

    def test_payload_does_not_include_human_annotations(self):
        for case in self.cases:
            for sample in case["samples"]:
                with self.subTest(case=case["id"], sample=sample["id"]):
                    payload = build_judge_payload(case, sample)
                    self.assertEqual(set(payload["input"]), {"instruction", "sources", "concepts", "notes"})
                    self.assertEqual(payload["input"]["notes"], sample["notes"])
                    self.assertEqual(set(response_schema()["required"]), set(FIELDS))
                    for annotation_key in ('"human_annotation"', '"expected"', '"coverage_diagnostic"'):
                        self.assertNotIn(annotation_key, json.dumps(payload))

    def test_cli_json_can_be_read_as_utf8(self):
        result = subprocess.run(
            [sys.executable, "-B", "-m", "evaluator.judge.contract",
             "--fixture", str(EVALUATOR / "tests" / "fixtures" / "judge_cases.json"),
             "--case", "duplicato_semantico", "--sample", "una_parafrasi_e_una_omissione"],
            cwd=EVALUATOR.parent, check=True, capture_output=True, timeout=15,
        )
        payload = json.loads(result.stdout)
        self.assertIn("\u00b0C", payload["input"]["sources"][0]["text"])

    def test_six_manual_responses_match_annotations(self):
        self.assertEqual(sum(len(case["samples"]) for case in self.cases), 6)
        for case in self.cases:
            for sample in case["samples"]:
                with self.subTest(case=case["id"], sample=sample["id"]):
                    response = self.response_from_annotations(sample)
                    response["covered_concepts"].reverse()
                    for pair in response["reported_real_conflicts"]:
                        pair.reverse()
                    result = compare_to_expected(case, sample, response)
                    self.assertTrue(result["passed"])
                    self.assertEqual(result["differences"], {})

    def test_semantically_wrong_response_reports_the_difference(self):
        case = next(case for case in self.cases if case["id"] == "valori_diversi_in_condizioni_diverse")
        sample = next(sample for sample in case["samples"] if sample["id"] == "falso_conflitto")
        response = self.response_from_annotations(sample)
        response["false_conflict_claim"] = False
        result = compare_to_expected(case, sample, response)
        self.assertFalse(result["passed"])
        self.assertEqual(result["differences"], {
            "false_conflict_claim": {"expected": True, "actual": False},
        })

    def test_invalid_assignments_and_invented_quotes_are_rejected(self):
        case = self.cases[0]
        sample = case["samples"][0]
        response = self.response_from_annotations(sample)
        response["missing_concepts"].append(response["covered_concepts"][0])
        with self.assertRaisesRegex(ValueError, "piu stati"):
            compare_to_expected(case, sample, response)
        response = self.response_from_annotations(sample)
        response["unsupported_claims"] = ["Testo inventato dal giudice."]
        with self.assertRaisesRegex(ValueError, "comparire negli appunti"):
            compare_to_expected(case, sample, response)


    def test_quotes_can_match_markdown_and_latex_rendering(self):
        case = self.cases[0]
        sample = copy.deepcopy(case["samples"][0])
        sample["notes"] = r"**Dato mancante**. Il modello prevede \(T \propto \sqrt{L}\)."
        sample["expected"]["unsupported_claims"] = [r"**Dato mancante**.", r"\(T \propto \sqrt{L}\)"]
        response = self.response_from_annotations(sample)
        response["unsupported_claims"] = ["Dato mancante.", "T ∝ sqrt(L)"]
        self.assertTrue(compare_to_expected(case, sample, response)["passed"])

    def test_changed_formula_is_rejected(self):
        case = self.cases[0]
        sample = copy.deepcopy(case["samples"][0])
        sample["notes"] = r"Il modello prevede \(T \propto \sqrt{L}\)."
        response = self.response_from_annotations(sample)
        for quote in ("T = sqrt(L)", "T ∝ sqrt(R)", "T ∝ -sqrt(L)"):
            with self.subTest(quote=quote), self.assertRaisesRegex(ValueError, "comparire negli appunti"):
                response["unsupported_claims"] = [quote]
                compare_to_expected(case, sample, response)

    def test_differently_formatted_duplicate_quotes_are_rejected(self):
        case = self.cases[0]
        sample = copy.deepcopy(case["samples"][0])
        sample["notes"] = "**Dato mancante**."
        response = self.response_from_annotations(sample)
        response["unsupported_claims"] = ["**Dato mancante**.", "Dato mancante."]
        with self.assertRaisesRegex(ValueError, "distinte"):
            compare_to_expected(case, sample, response)


if __name__ == "__main__":
    unittest.main()
