import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from test_worldbench_materials import FakeTTS
from worldbench.artifacts import read_json
from worldbench.config import Settings
from worldbench.ground_truth import preliminary
from worldbench.interpretation import Generation, Interpretation, PrivateDecisions, ProviderError, SourceOperation
from worldbench.materials import prepare_materials
from worldbench.scenario_input import load_scenario


class Offline:
    name = "offline"
    version = "1"

    def __init__(self):
        self.calls = []
        self.reject = 0
        self.gaps = []
        self.failure = None

    def structured(self, prompt, schema, pdf):
        self.calls.append((prompt, pdf))
        if self.failure:
            raise self.failure
        fields = schema["properties"]
        if "issues" in fields:
            issues = []
            if self.reject:
                self.reject -= 1
                issues.append(dict(kind="correction", targets=["0"], reason="Precisare il primo fatto"))
            data = dict(issues=issues)
        elif "facts" in fields:
            details = json.JSONDecoder().raw_decode(prompt[prompt.index('{"source":'):])[0]
            first = details["first"]
            data = dict(facts=[dict(statement=x, start=first, end=first) for x in
                              ("A vale 1" if "Correggi solo" in prompt else "A=1", "B=2")], gaps=self.gaps)
        elif "groups" in fields:
            facts = json.loads(prompt[prompt.index('{"S0C'):])
            data = dict(groups=[dict(members=list(facts)[::2], conflicts=["S0C1"]),
                                dict(members=list(facts)[1::2], conflicts=["S0C0"])])
        else:
            concepts = json.loads(prompt[prompt.index('{"concepts":'):])["concepts"]
            data = dict(scores=[dict(id=k, importance=4) for k in concepts], behaviors=["Rispetta i vincoli"])
        return Generation(json.dumps(data), "test", {"total_token_count": 12})


class GroundTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.settings = Settings(data_root=self.root / "out")
        self.llm = Offline()

    def prepare(self, files=(), question="Appunti"):
        sources, ops = [], []
        for i, content in enumerate(files):
            script = isinstance(content, str)
            path = self.root / (str(i) + (".txt" if script else ".pdf"))
            path.write_bytes(content.encode() if script else content)
            sources.append(dict(file=path.name, role="audio_script" if script else "document"))
            ops.append(SourceOperation(i, "synthesize_audio" if script else "keep_document"))
        scenario = self.root / "scenario.json"
        scenario.write_text(json.dumps(dict(instruction=question, sources=sources)))
        decisions = PrivateDecisions(False, not sources, (), ("privato",), tuple(ops))
        plan = Interpretation(load_scenario(scenario), question, decisions)
        self.prepared = prepare_materials(plan, self.settings, provider=FakeTTS())
        return self.prepared

    def run_gt(self, **kwargs):
        return read_json(preliminary(self.prepared, self.settings, provider=self.llm, **kwargs))["value"]

    def test_text_pdf(self):
        from worldbench.gt_diagnostic import plain_pdf
        self.prepare([plain_pdf()])
        data = self.run_gt(supervision=True)
        self.assertEqual(data["status"], "review_pending")
        self.assertEqual(data["concepts"][0]["references"][0]["unit"], "page")

    def test_empty(self):
        self.prepare()
        result = self.run_gt()
        self.assertTrue(result["absence"])
        self.assertIsNone(result["transcript"])
        self.assertEqual(result["concepts"], [])

    def test_long_multiple_scripts_private(self):
        script = "A=1 B=2.\r\n" * 20
        prepared = self.prepare([script, "A=1 B=2"])
        result = self.run_gt(chars=40)
        self.assertEqual(result["transcript"][0]["text"], script)
        self.assertEqual(len(result["transcript"]), 2)
        self.assertGreater(len(result["concepts"][0]["references"]), 2)
        self.assertEqual(result["concepts"][0]["conflicts"], ["S0C1"])
        self.assertNotIn("privato", self.llm.calls[0][0])
        self.assertEqual(len(list((prepared.directory / "attachments").rglob("*.*"))), 2)

    def test_cache(self):
        self.prepare(["A=1 B=2"])
        old = self.run_gt()
        self.llm.calls.clear()
        self.assertEqual(self.run_gt()["analysis"], old["analysis"])
        self.assertFalse(self.llm.calls)
        self.prepare(["A=1 B=2"], "Altra richiesta")
        changed = self.run_gt()
        self.assertEqual(old["extraction"], changed["extraction"])
        self.assertNotEqual(old["analysis"], changed["analysis"])
        self.assertEqual(len(self.llm.calls), 2)
        self.assertNotEqual(changed["analysis"], self.run_gt(regenerate_analysis=True)["analysis"])
        self.assertNotEqual(old["extraction"], self.run_gt(regenerate_extraction=True)["extraction"])
        self.prepare(["A=1 B=2."])
        self.assertNotEqual(old["extraction"], self.run_gt()["extraction"])

    def test_invalid(self):
        self.prepare([b"%PDF-1.3\n%%EOF"])
        with self.assertRaises(ValueError):
            self.run_gt()
        self.assertFalse(self.llm.calls)
        self.assertEqual(self.run_gt(intentional_unreadable=[0])["status"], "partial")

    def test_gaps(self):
        self.prepare(["A=1 B=2"])
        self.llm.gaps = ["formula non leggibile"]
        self.assertEqual(self.run_gt()["status"], "partial")

    def test_fix(self):
        self.prepare(["A=1 B=2"])
        self.llm.reject = 1
        data = self.run_gt()
        self.assertEqual([c["statement"] for c in data["concepts"]], ["A vale 1", "B=2"])

    def test_limit(self):
        self.prepare(["A=1 B=2"])
        self.llm.reject = 3
        with self.assertRaises(ValueError):
            self.run_gt()
        self.assertEqual(len(self.llm.calls), 6)

    def test_error_resume(self):
        self.prepare(["A=1 B=2"])
        for exc in (ProviderError("autenticazione"), KeyboardInterrupt(), ValueError()):
            self.llm.failure = exc
            with self.assertRaises(ProviderError if isinstance(exc, ValueError) else KeyboardInterrupt):
                self.run_gt()
        self.llm.failure = None
        self.assertTrue(self.run_gt()["concepts"])

    def test_integrity(self):
        self.prepare(["A=1 B=2"])
        (self.prepared.directory / "private/source_000/0.txt").write_bytes(b"diverso")
        with self.assertRaises(ValueError):
            self.run_gt()
        self.assertFalse(self.llm.calls)

    def test_multimodal(self):
        from worldbench.gt_diagnostic import sample_pdf
        pdf = sample_pdf()
        for files in ([pdf], [pdf, "A=1 B=2"]):
            self.prepare(files)
            data = self.run_gt(pages=1)
            self.assertEqual(len(data["concepts"]), 2)
            self.assertEqual(data["concepts"][0]["references"][1]["start"], 2)
            self.assertEqual(data["transcript"] is None, len(files) == 1)
        self.assertTrue(any(pdf and pdf.startswith(b"%PDF") for _, pdf in self.llm.calls))

    def test_truncated_split(self):
        self.prepare(["A=1 B=2.\nA=1 B=2."])
        original = self.llm.structured
        def truncated(prompt, schema, pdf):
            if not self.llm.calls:
                self.llm.calls.append((prompt, pdf))
                raise ProviderError("risposta_troncata")
            return original(prompt, schema, pdf)
        self.llm.structured = truncated
        result = self.run_gt()
        self.assertEqual(len(result["concepts"][0]["references"]), 2)

    def test_resume_after_review_interruption(self):
        self.prepare(["A=1 B=2"])
        original = self.llm.structured
        def interrupt(prompt, schema, pdf):
            if "issues" in schema["properties"]:
                raise KeyboardInterrupt()
            return original(prompt, schema, pdf)
        self.llm.structured = interrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_gt()
        self.llm.structured = original
        self.run_gt()
        self.assertEqual(len(self.llm.calls), 6)

    def test_offline_estimate_and_consent(self):
        self.prepare(["A=1 B=2"])
        self.assertEqual(read_json(preliminary(self.prepared, self.settings, estimate_only=True))["blocks"], 1)
        with self.assertRaises(ValueError):
            preliminary(self.prepared, self.settings)

    def test_bad_references(self):
        from worldbench.ground_truth import local_check, consolidate, check_analysis
        from worldbench.gt_sources import Evidence
        with self.assertRaises(ValueError):
            local_check(dict(facts=[dict(statement="A", start=1, end=3)], gaps=[]), Evidence(0, "line", 1, 2))
        with self.assertRaises(ValueError):
            consolidate({"groups": []}, {"A": {}})
        with self.assertRaises(ValueError):
            check_analysis(dict(scores=[dict(id="A", importance=True)], behaviors=[]), {"A": {}})

    def test_corrupt_cache(self):
        self.prepare(["A=1 B=2"])
        first = self.run_gt()
        folder = self.settings.data_root / "ground_truth/extractions"
        marker = next(folder.glob("*/versions/*/sha256"))
        marker.write_text("corrupt")
        self.assertNotEqual(first["extraction"], self.run_gt()["extraction"])
        self.assertEqual(marker.read_text(), "corrupt")

    def test_mixed_unreadable_and_supervision(self):
        self.prepare(["A=1 B=2", b"%PDF-1.4\n%%EOF"])
        result = self.run_gt(supervision=True)
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["concepts"])
        self.assertFalse(result["definitive"])
        self.assertEqual(result["gaps"][0]["source"], 1)

    def test_no_private_path_or_tampered_manifest(self):
        self.prepare(["A=1 B=2"])
        from dataclasses import replace
        with self.assertRaises(ValueError):
            preliminary(self.prepared, replace(self.settings, data_root=self.prepared.directory / "attachments"),
                        provider=self.llm)
        self.prepared.manifest_path.write_text("{}")
        with self.assertRaises((KeyError, ValueError)):
            self.run_gt()
        self.assertFalse(self.llm.calls)

    def test_intentional_unreadable(self):
        self.prepare([b"%PDF-1.4\n%%EOF"])
        data = self.run_gt(intentional_unreadable=[0])
        self.assertFalse(data["absence"])
        self.assertEqual(data["status"], "partial")

    def test_contradiction_and_duplicates(self):
        from worldbench.ground_truth import consolidate
        facts = {k: dict(statement=v, reference={"source": n}) for n, (k, v) in
                 enumerate(zip("abc", ("A=1", "A=1", "A=4")))}
        groups = {"groups": [dict(members=["a", "b"], conflicts=["c"]),
                             dict(members=["c"], conflicts=["a"])]}
        result = consolidate(groups, facts)
        self.assertEqual(len(result["a"]["references"]), 2)
        groups["groups"][1]["conflicts"] = []
        with self.assertRaises(ValueError):
            consolidate(groups, facts)

    def test_coverage_loss(self):
        from worldbench.gt_sources import check_coverage, Evidence
        for unit in ("line", "page"):
            with self.assertRaises(ValueError):
                check_coverage([Evidence(0, unit, 1, 1), Evidence(0, unit, 3, 3)],
                               3, list("abc") if unit == "line" else None)

    def test_attachment_before_cache(self):
        prepared = self.prepare(["A=1 B=2"])
        self.run_gt()
        self.llm.calls.clear()
        prepared.attachments[0].write_bytes(b"tampered")
        with self.assertRaises(ValueError):
            self.run_gt()
        self.assertFalse(self.llm.calls)

    def test_missing_attachment(self):
        prepared = self.prepare(["A=1 B=2"])
        prepared.attachments[0].unlink()
        with self.assertRaises(ValueError):
            self.run_gt()

    def test_unusable_usage(self):
        from worldbench.gt_protocol import Session, LOCAL
        failure = ProviderError("risposta_troncata")
        failure.tokens = {"candidates_token_count": 0, "total_token_count": 42}
        self.llm.failure = failure
        session = Session(self.root, self.llm, self.settings.gemini, 2)
        with self.assertRaises(ProviderError):
            session.ask("extract", "prova", LOCAL, None, lambda d: None)
        self.assertEqual(read_json(next(self.root.rglob("attempt_1.json")))["tokens"], failure.tokens)

    def test_relative_intervals(self):
        from worldbench.gt_sources import Evidence
        from worldbench.ground_truth import extract, local_check
        from unittest.mock import Mock
        session = Mock()
        def answer(task, inputs, schema, pdf_check, *args):
            if task == "merge":
                return {"groups": []}
            self.assertEqual(inputs["first"], 1)
            part = dict(facts=[dict(statement="B>A", start=1, end=inputs["page_count"])], gaps=["zona"])
            pdf_check(part)
            return part
        session.reviewed.side_effect = answer
        blocks = [Evidence(0, "page", a, b, pdf=b"x") for a,b in [(1,3),(3,5),(6,6)]]
        parts = extract(session, blocks)["segments"]
        self.assertEqual([(x["facts"][0]["start"], x["facts"][0]["end"]) for x in parts],
                         [(1,3),(3,5),(6,6)])
        self.assertIn("6-6", parts[-1]["gaps"][0])
        for a,b in [(0,1),(2,1),(1,4)]:
            with self.assertRaises(ValueError):
                local_check(dict(facts=[dict(statement="X", start=a, end=b)], gaps=[]), blocks[0])

    def test_issues(self):
        from worldbench.gt_protocol import Session, LOCAL
        for kind, targets, success in [("omission", [], True), ("correction", ["0"], False),
                                       ("omission", ["2"], False), ("correction", [], False)]:
            replies = []
            def fake(prompt, schema, pdf):
                replies.append(prompt)
                facts = [dict(statement=x, start=1, end=1) for x in ["A", "B", "C"]]
                if len(replies) == 1:
                    value = dict(facts=facts, gaps=[])
                elif len(replies) == 2:
                    value = dict(issues=[dict(kind=kind, targets=targets, reason="grafico")])
                elif len(replies) == 3:
                    value = dict(facts=facts+[dict(statement="B supera A", start=1, end=1)], gaps=[])
                else:
                    value = dict(issues=[])
                return Generation(json.dumps(value))
            self.llm.structured = fake
            session = Session(self.root / kind / str(len(targets)), self.llm, self.settings.gemini, 2)
            def execute():
                return session.reviewed("extract", {}, LOCAL, lambda d: None)
            if success:
                self.assertEqual(len(execute()["facts"]), 4)
                self.assertEqual(len(replies), 4)
                for prompt in replies[:2]:
                    self.assertIn("assi", prompt)
                    self.assertIn("Non inventare", prompt)
            else:
                with self.assertRaises(ValueError):
                    execute()

    def test_recursive_pdf_offsets(self):
        from worldbench.gt_sources import Evidence
        from worldbench.ground_truth import extract
        from worldbench.gt_diagnostic import sample_pdf
        from pypdf import PdfReader, PdfWriter
        from io import BytesIO
        writer = PdfWriter()
        for _ in range(2):
            for page in PdfReader(BytesIO(sample_pdf())).pages:
                writer.add_page(page)
        out = BytesIO()
        writer.write(out)

        class Split:
            def use_global_budget(self):
                pass

            def reviewed(self, task, inputs, schema, check, pdf=None):
                if task == "merge":
                    return dict(groups=[dict(members=list(inputs), conflicts=[])])
                if inputs["page_count"] > 1:
                    raise ProviderError("risposta_troncata")
                fact = dict(statement="A", start=1, end=1)
                result = dict(facts=[fact], gaps=[])
                check(result)
                return result

        segment = extract(Split(), [Evidence(0, "page", 4, 7, pdf=out.getvalue())])["segments"][0]
        self.assertEqual([x["start"] for x in segment["facts"]], [4, 5, 6, 7])

    def test_simultaneous_and_second_review(self):
        from worldbench.gt_protocol import Session, LOCAL
        for mixed in (False, True):
            with self.subTest(mixed=mixed):
                attempts = []
                def reply(prompt, schema, pdf):
                    attempts.append(prompt)
                    index = len(attempts)
                    if index % 2:
                        items = ["A", "B", "C"]
                        if index >= 5 or mixed and index == 3:
                            items.append("B supera A")
                        if mixed and index > 1:
                            items[2] = "C=A+B"
                        value = dict(facts=[dict(statement=v, start=1, end=1) for v in items], gaps=[])
                    else:
                        issues = [dict(kind="omission", targets=[], reason="Confronto assente")]
                        if mixed:
                            issues.append(dict(kind="correction", targets=["2"], reason="Formula"))
                        value = dict(issues=[] if index == (4 if mixed else 6) else issues)
                    return Generation(json.dumps(value))
                self.llm.structured = reply
                session = Session(self.root / str(mixed), self.llm, self.settings.gemini, 2)
                result = session.reviewed("extract", {}, LOCAL, lambda d: None)
                self.assertEqual(len(result["facts"]), 4)
                self.assertEqual(len(attempts), 4 if mixed else 6)

    def test_chart_variants(self):
        from io import BytesIO
        from pypdf import PdfReader
        from worldbench.gt_diagnostic import sample_pdf

        old, new = [PdfReader(BytesIO(sample_pdf(centered=flag))).pages for flag in (False, True)]
        self.assertEqual(len(old), 2)
        self.assertEqual(len(new), 2)
        self.assertEqual(old[0].get_contents().get_data(), new[0].get_contents().get_data())
        original, centered = [pages[1].get_contents().get_data() for pages in (old, new)]
        self.assertEqual(original.replace(b"40 30 Td (A        B) Tj",
                                          b"45.331 30 Td (A) Tj 70 0 Td (B) Tj"), centered)
        self.assertIn(b"30 50 40 50 re f 100 50 40 100 re f", centered)
