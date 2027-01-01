"""Collaudo del Judge e della completezza dal flusso normale."""

from contextlib import redirect_stdout, redirect_stderr
import hashlib
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from evaluator.judge.run_report import RunJudgeOptions
from evaluator.valuta_run import build_evaluation, main
from evaluator.worldbench_input import json_digest


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


class RunJudgeTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix="run-judge-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.run = self.root / "run.json"
        self.request = self.root / "richiesta.json"
        self.preparation = self.root / "preparazione.json"
        self.export = self.root / "complete.json"
        self.output = self.root / "evaluation.json"
        self.notes = self.root / "notes.md"
        self.calls = []
        script = "Il pendolo oscilla."
        message = "Genera appunti."
        audio = self.root / "lezione.wav"
        audio.write_bytes(b"audio di prova")
        source_sha = hashlib.sha256(audio.read_bytes()).hexdigest()
        script_sha = hashlib.sha256(script.encode("utf-8")).hexdigest()
        preparation = {"status": "completed", "scenario_id": "test", "sources": [
            {"source_index": 0, "role": "audio_script",
             "original": {"sha256": script_sha}, "attachment": {"sha256": source_sha}},
        ]}
        write_json(self.preparation, preparation)
        write_json(self.request, {"message": message, "attachments": [str(audio)]})
        write_json(self.run, {"run_id": "run_test", "status": "completed", "artifacts": [
            {"type": "structured_notes", "path": "notes.md"},
            {"type": "raw_transcription", "path": "stt.json"},
        ]})
        write_json(self.root / "stt.json", {"provider_response": {"text": script}})
        write_json(self.root / "events.jsonl", {
            "event": "request_validated", "run_id": "run_test", "message": message,
            "input_sources": [{"source_id": "source_001", "name": audio.name, "kind": "audio",
                               "sha256": source_sha}],
        })
        self.notes.write_text(script, encoding="utf-8")
        concepts = [
            {"id": key, "statement": f"Concetto {key}", "importance": weight,
             "references": [{"source": 0}], "conflicts": conflicts}
            for key, weight, conflicts in (("A", 5, ["B"]), ("B", 3, ["A"]), ("C", 1, []))
        ]
        export = {"identity": {}, "value": {
            "scenario": "test", "message": message, "manifest": json_digest(preparation),
            "transcript": [{"source": 0, "text": script}], "concepts": concepts,
            "sources": [{"index": 0, "role": "audio_script", "sha256": script_sha}],
        }}
        write_json(self.export, export)
        self.export.with_name("sha256").write_text(json_digest(export), encoding="ascii")

    def answer(self, request, real_conflicts=()):
        self.calls.append(request)
        return {"finish_reason": "stop", "response_model": "offline", "content": json.dumps({
            "A": {"covered_concepts": ["A"], "missing_concepts": ["B"], "uncertain_concepts": ["C"],
                  "reported_real_conflicts": list(real_conflicts), "false_conflict_claim": False,
                  "unsupported_claims": []},
            "catalog_conflict_checks": [
                {"concept_ids": ["B", "A"], "verdict": "compatible", "evidence": "Prove distinte."}
            ],
        })}

    def evaluate(self, ask=None, response=None, max_calls=12):
        return build_evaluation(
            self.run, None, self.output, request_path=self.request, ground_truth_path=self.export,
            run_judge=RunJudgeOptions(preparation_path=self.preparation, response_path=response, ask=ask, max_calls=max_calls),
        )

    def assert_completeness(self, report):
        simple = report["metrics"]["completeness_simple"]
        weighted = report["metrics"]["completeness_weighted"]
        self.assertAlmostEqual(simple["value"], 1 / 3)
        self.assertAlmostEqual(weighted["value"], 5 / 9)
        self.assertEqual(weighted["concept_counts"], {"covered": 1, "missing": 1, "uncertain": 1})
        self.assertEqual(report["metrics"]["wer"]["value"], 0)

    def test_completeness_and_replay_through_cli(self):
        online = self.evaluate(ask=self.answer)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(online["scope"], "judge_run")
        self.assert_completeness(online)

        saved = self.root / "salvato.json"
        write_json(saved, online)
        argv = ["evaluator", "--run", str(self.run), "--request", str(self.request),
                "--ground-truth", str(self.export), "--output", str(self.output),
                "--judge-preparation", str(self.preparation), "--judge-response", str(saved)]
        with patch("sys.argv", argv), redirect_stdout(StringIO()):
            main()
        replay = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual(replay["judge"]["source"], "saved_response")
        self.assert_completeness(replay)
        self.notes.write_text("Testo cambiato.", encoding="utf-8")
        invalid = self.evaluate(response=saved)
        self.assertEqual(invalid["judge"]["reason"], "saved_judge_response_mismatch")

    def test_inconsistent_conflict_keeps_valid_coverage(self):
        report = self.evaluate(ask=lambda request: self.answer(request, [["A", "B"]]))
        self.assertEqual(report["judge"]["status"], "partial")
        self.assertEqual(report["judge"]["reason"], "catalog_conflict_verdict_inconsistent")
        self.assertEqual(report["judge"]["conflict_validation"], {
            "consistent": False, "inconsistent_pairs": [["A", "B"]],
        })
        self.assert_completeness(report)

    def test_incomplete_coverage_still_blocks_both_scores(self):
        def answer(request):
            attempt = self.answer(request)
            payload = json.loads(attempt["content"])
            payload["A"]["uncertain_concepts"] = []
            return {**attempt, "content": json.dumps(payload)}

        report = self.evaluate(ask=answer)
        self.assertEqual(report["judge"]["status"], "unavailable")
        self.assertEqual(report["judge"]["reason"], "invalid_judge_response")
        self.assertIsNone(report["metrics"]["completeness_simple"]["value"])
        self.assertIsNone(report["metrics"]["completeness_weighted"]["value"])

    def grouped_answer(self, request):
        self.calls.append(request)
        payload = json.loads(request["messages"][1]["content"])
        if "sources" in payload:
            answer = {"reported_real_conflicts": [], "false_conflict_claim": False,
                      "unsupported_claims": [{"claim": "Descrizione di prova.", "citation": "Il pendolo oscilla."}],
                      "catalog_conflict_checks": [
                          {"concept_ids": ["A", "B"], "verdict": "compatible", "evidence": "Prove distinte."}
                      ]}
        else:
            states = {"A": "covered" if "oscilla" in payload["notes"] else "missing",
                      "B": "missing", "C": "uncertain"}
            return {"finish_reason": "stop", "response_model": "offline", "content": "\n".join(
                f"{item['id']}={states[item['id']]}" for item in payload["concepts"]
            )}
        return {"finish_reason": "stop", "response_model": "offline", "content": json.dumps(answer)}

    def test_grouped_path_and_replay_through_evaluator(self):
        with patch("evaluator.judge.long_run.SINGLE_REQUEST_BYTES", 1):
            report = self.evaluate(ask=self.grouped_answer)
        self.assert_completeness(report)
        self.assertEqual(report["judge"]["strategy"], "grouped")
        self.assertEqual(report["judge"]["result"]["unsupported_claims"], ["Il pendolo oscilla."])
        self.assertEqual(report["judge"]["status"], "computed")
        self.assertEqual([x["kind"] for x in report["judge"]["attempt"]["batches"]], ["coverage", "fidelity"])
        self.assertTrue(all("response_format" not in x for x in self.calls))

        saved = self.root / "grouped.json"
        write_json(saved, report)
        replay = self.evaluate(response=saved)
        self.assertEqual(replay["metrics"], report["metrics"])
        self.assertEqual(replay["judge"]["result"], report["judge"]["result"])
        self.assertEqual(len(self.calls), 2)

    def test_coverage_checks_later_notes_and_retains_score_without_fidelity(self):
        self.notes.write_text("Prima parte.\n" * 100 + "Il pendolo oscilla.", encoding="utf-8")
        with patch("evaluator.judge.long_run.SINGLE_REQUEST_BYTES", 1), patch(
                "evaluator.judge.long_run.NOTES_BYTES", 1000), patch(
                "evaluator.judge.long_run.NOTES_OVERLAP", 40):
            report = self.evaluate(ask=self.grouped_answer, max_calls=2)
        self.assert_completeness(report)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(report["judge"]["status"], "partial")
        self.assertEqual(report["judge"]["fidelity"]["reason"], "judge_call_budget")
        self.assertIsNone(report["judge"]["result"]["unsupported_claims"])

    def test_grouped_coverage_rejects_repeated_id(self):
        def answer(request):
            return {"finish_reason": "stop", "content": (
                "A=covered\nA=missing\nB=missing\nC=uncertain"
            )}
        with patch("evaluator.judge.long_run.SINGLE_REQUEST_BYTES", 1):
            report = self.evaluate(ask=answer)
        self.assertEqual(report["judge"]["reason"], "judge_coverage_batch_failed")
        self.assertIsNone(report["metrics"]["completeness_simple"]["value"])
        self.assertEqual(report["metrics"]["wer"]["value"], 0)

    def test_insufficient_coverage_budget_makes_no_calls(self):
        with patch("evaluator.judge.long_run.CONCEPTS_PER_CALL", 1):
            report = self.evaluate(ask=self.grouped_answer, max_calls=2)
        self.assertEqual(self.calls, [])
        self.assertEqual(report["judge"]["reason"], "judge_call_budget")
        self.assertEqual(report["judge"]["attempt"]["planned_coverage_calls"], 3)

    def test_different_preparation_blocks_call(self):
        preparation = json.loads(self.preparation.read_text(encoding="utf-8"))
        preparation["sources"][0]["attachment"]["sha256"] = "0" * 64
        write_json(self.preparation, preparation)
        report = self.evaluate(ask=self.answer)
        self.assertEqual(report["judge"]["reason"], "invalid_judge_input")
        self.assertEqual(self.calls, [])

    def test_live_cli_reserves_output_before_call(self):
        argv = ["evaluator", "--run", str(self.run), "--request", str(self.request),
                "--ground-truth", str(self.export), "--output", str(self.output),
                "--judge-preparation", str(self.preparation), "--judge"]
        with patch("sys.argv", argv), redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            with patch("evaluator.valuta_run.request_online_judge",
                       side_effect=lambda request, env: self.answer(request)):
                main()
                with self.assertRaises(SystemExit):
                    main()
        self.assertEqual(len(self.calls), 1)
        self.assert_completeness(json.loads(self.output.read_text(encoding="utf-8")))


if __name__ == "__main__":
    unittest.main()
