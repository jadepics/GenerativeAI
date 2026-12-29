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


def sample(statement, start=1, value="1"):
    return dict(statement=statement, start=start, end=start, subject="sensore",
                condition="a riposo", quantity="massa", value=value, measure="kg")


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
        if "units" in fields:
            info = json.JSONDecoder().raw_decode(prompt[prompt.index('{"source":'):])[0]
            first = info["first"]
            items = [sample(x, first, str(i+1)) for i,x in enumerate(
                     ("A vale 1" if "Correggi solo" in prompt else "A=1", "B=2"))]
            data = dict(units=[dict(context="esperimento",facts=items)], gaps=self.gaps)
        elif "scores" in fields:
            if self.reject:
                self.reject -= 1
                data = dict(issues=[dict(target="U0F0",reason="Precisare A")],scores=[],conflicts=[])
            else:
                data = dict(issues=[],scores=[dict(id=k,importance=4) for k in ("U0F0","U0F1")],
                            conflicts=[])
        elif "errors" in fields:
            data = dict(errors=[])
        elif "items" in fields:
            request = json.loads(prompt[prompt.index('{"context":'):])
            items = []
            for key, pair in request["requested"].items():
                if "label" in fields["items"]["items"]["properties"]:
                    label = "equivalent" if request["evidence"][pair[0]]["statement"] == request["evidence"][pair[1]]["statement"] else "conflict"
                    items.append(dict(id=key, label=label))
                else:
                    items.append(dict(id=key, importance=4))
            data = dict(items=items)
        elif "behaviors" in fields:
            data = dict(behaviors=["Rispetta i vincoli"])
        elif "issues" in fields:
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
            data = dict(groups=[dict(members=list(facts)[::2], conflicts=["S0_U0F1"]),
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
        from worldbench.gt_batches import Limits
        kwargs.setdefault("limits", Limits(requests=1000, rpm=1000, tokens=100000000))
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
        self.assertEqual(result["concepts"][0]["conflicts"], ["S0_U0F1"])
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
        self.assertEqual(len(self.llm.calls), 3)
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
        from worldbench.gt_batches import Limits, Pause
        with self.assertRaises(Pause):
            self.run_gt(limits=Limits(requests=2))
        path = preliminary(self.prepared,self.settings,provider=self.llm,estimate_only=True)
        self.assertEqual(read_json(path)["adaptive_budget"]["work"]["requests"],5)
        result = self.run_gt()
        self.assertEqual(len(self.llm.calls),7)
        self.assertEqual(len(result["concepts"][0]["references"]), 2)

    def test_resume_after_review_interruption(self):
        self.prepare(["A=1 B=2"])
        original = self.llm.structured
        def interrupt(prompt, schema, pdf):
            if "scores" in schema["properties"]:
                raise KeyboardInterrupt()
            return original(prompt, schema, pdf)
        self.llm.structured = interrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_gt()
        self.llm.structured = original
        self.run_gt()
        self.assertEqual(len(self.llm.calls), 4)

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
        from worldbench.gt_segments import generate, catalog
        from unittest.mock import Mock
        session = Mock(cycles=2, monitor=None)
        def answer(task, prompt, schema, pdf, check):
            info = json.JSONDecoder().raw_decode(prompt[prompt.index('{"source":'):])[0]
            self.assertEqual(info["first"],1)
            if task == "units":
                part = dict(units=[dict(context="esempio",facts=[dict(sample("B>A"),end=info["page_count"])])],
                            gaps=["zona"])
            else:
                part = dict(issues=[], scores=[dict(id="U0F0",importance=3)], conflicts=[])
            check(part)
            return part
        session.ask.side_effect = answer
        blocks = [Evidence(0, "page", a,b,pdf=b"x") for a,b in [(1,3),(3,5),(6,6)]]
        raw = generate(session,blocks)
        concepts,gaps = catalog(generate(session,blocks,{},raw),blocks)
        refs = next(iter(concepts.values()))["references"]
        self.assertEqual([(x["start"],x["end"]) for x in refs],[(1,3),(3,5),(6,6)])
        self.assertEqual(gaps[-1]["first"],6)
        for a,b in [(0,1),(2,1),(1,4)]:
            from worldbench.gt_segments import check_units
            with self.assertRaises(ValueError):
                check_units(dict(units=[dict(context="X",facts=[dict(sample("X"),start=a,end=b)])],gaps=[]),blocks[0])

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
        from worldbench.gt_diagnostic import sample_pdf
        from pypdf import PdfReader, PdfWriter
        from io import BytesIO
        writer = PdfWriter()
        for _ in range(2):
            for page in PdfReader(BytesIO(sample_pdf())).pages:
                writer.add_page(page)
        out = BytesIO()
        writer.write(out)

        from worldbench.gt_segments import generate, catalog

        class Split:
            monitor = None
            cycles = 2

            def ask(self, task, prompt, schema, pdf, check):
                if len(PdfReader(BytesIO(pdf)).pages)>1:
                    raise ProviderError("risposta_troncata")
                if task=="units":
                    data=dict(units=[dict(context="prova",facts=[sample("A")])],gaps=[])
                else:
                    data=dict(issues=[],scores=[dict(id="U0F0",importance=2)],conflicts=[])
                check(data)
                return data
        blocks=[Evidence(0,"page",4,7,pdf=out.getvalue())]
        session=Split()
        data=generate(session,blocks)
        result,_=catalog(generate(session,blocks,{},data),blocks)
        self.assertEqual([x["start"] for x in next(iter(result.values()))["references"]],[4,5,6,7])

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

    def test_large_catalog(self):
        from worldbench.gt_batches import Limits, candidates, partition, evaluate
        from worldbench.gt_protocol import Session
        facts = {str(i):dict(statement=f"Sensore{i} temperatura {i} K",
                              reference={"source": i % 2}) for i in range(3000)}
        facts["2999"]["statement"] = facts["0"]["statement"]
        limits = Limits(neighbors=2, posting=8, batch=64)
        pairs = candidates(facts, limits)
        self.assertIn(("0","2999"), pairs)
        self.assertEqual(len(pairs), len(set(pairs)))
        groups, _ = partition(facts, {("0","2999"):"equivalent"})
        ids = [i for g in groups["groups"] for i in g["members"]]
        self.assertEqual(sorted(ids), sorted(facts))
        session = Session(self.root, self.llm, self.settings.gemini, 2)
        concepts = {k:dict(statement=v["statement"], conflicts=[]) for k,v in facts.items()}
        result = evaluate(session, dict(concepts=concepts, message="Misure"), limits)
        self.assertEqual({x["id"] for x in result["scores"]}, set(facts))
        self.assertEqual(len(result["scores"]), 3000)

    def test_inconsistent_triangle(self):
        from worldbench.gt_batches import partition
        facts = dict.fromkeys("abc")
        edges = {("a","b"):"equivalent", ("b","c"):"equivalent", ("a","c"):"conflict"}
        groups, issues = partition(facts, edges)
        self.assertEqual(len(groups["groups"]), 2)
        self.assertTrue(issues)
        self.assertEqual(groups["groups"][0]["members"], ["a","b"])

    def test_gt_limit_is_independent(self):
        from dataclasses import replace
        from worldbench.gt_batches import Limits, Pause
        from worldbench.gt_segments import adaptive, weight
        from worldbench.gt_sources import script_blocks
        script = "\n".join("Misure 1 2 3 4." for _ in range(13))
        self.prepare([script])
        self.assertEqual(self.settings.gemini.max_tokens, 4096)
        self.assertEqual([weight(b) for b in adaptive(script_blocks(0,script,6000))], [48,4])
        for limit in (8192, 16384):
            self.settings = replace(self.settings, gt_output_tokens=limit)
            estimate = read_json(preliminary(self.prepared,self.settings,estimate_only=True))
            self.assertEqual((estimate["density_limit"],estimate["output_limit"],estimate["blocks"]),
                             (51,limit,2))
        self.settings = replace(self.settings, gt_output_tokens=8192)
        with self.assertRaises(Pause):
            self.run_gt(limits=Limits(tokens=8191))
        self.assertFalse(self.llm.calls)
        self.run_gt()
        count = len(self.llm.calls)
        self.run_gt()
        self.assertEqual(len(self.llm.calls),count)
        self.settings = replace(self.settings,gt_output_tokens=16384)
        self.run_gt()
        self.assertGreater(len(self.llm.calls),count)

    def test_grant_exhaustion_and_partial_cache(self):
        from worldbench.gt_batches import Limits, Pause
        from worldbench.artifacts import new_directory
        from worldbench.gt_budget import usage
        self.prepare(["A=1 B=2"])
        def quote(**options):
            record=preliminary(self.prepared,self.settings,provider=self.llm,estimate_only=True,**options)
            return read_json(record)["adaptive_budget"]
        cold=quote()
        first=quote(approval=cold["approval_code"])
        with self.assertRaises(ValueError):
            quote(approval=cold["approval_code"])
        root=self.settings.data_root/"ground_truth"
        ticket=new_directory(root/"ledger")
        from worldbench.artifacts import write_json
        write_json(ticket/"start.json",dict(start=0,scenario=cold["scenario"],
                                          reserve=first["grant"]["tokens"],task="repair_units"))
        with self.assertRaises(Pause):
            self.run_gt()
        self.assertFalse(self.llm.calls)
        self.assertEqual(usage(root)["unknown"],1)
        self.assertEqual(quote()["grant_left"]["tokens"],0)
        self.assertEqual(quote()["grant"],first["grant"])
        renewed=quote(approval=quote()["approval_code"])
        self.assertEqual(renewed["grant_left"]["tokens"],cold["additional"]["tokens"])
        with self.assertRaises(Pause):
            self.run_gt(limits=Limits(requests=3,rpm=100,tokens=200000))
        self.assertEqual(quote()["work"]["requests"],2)
        self.assertEqual(quote()["grant"],renewed["grant"])
        self.run_gt()
        self.assertEqual(quote()["work"]["requests"],0)

    def test_real_gate_without_network(self):
        from worldbench.gt_batches import Pause
        from worldbench.gt_budget import usage
        self.prepare(["A=1 B=2"])
        root = self.settings.data_root/"ground_truth"
        with self.assertRaises(Pause):
            preliminary(self.prepared,self.settings,authorized=True)
        self.assertEqual(usage(root)["requests"],0)
        self.assertFalse((root/"permissions").exists())

    def test_partial_checkpoint_integrity(self):
        from worldbench.gt_batches import Limits, Pause
        from dataclasses import replace
        self.prepare(["A=1 B=2"])
        with self.assertRaises(Pause):
            self.run_gt(limits=Limits(requests=1))
        def count(settings):
            p = preliminary(self.prepared,settings,provider=self.llm,estimate_only=True)
            return read_json(p)["adaptive_budget"]["work"]["requests"]
        self.assertEqual(count(self.settings),3)
        self.assertEqual(count(replace(self.settings,gt_output_tokens=4096)),4)
        storage=self.settings.data_root/"ground_truth"/"extractions"
        marker=next(storage.glob("*/versions/*/sha256"))
        marker.write_text("invalid")
        self.assertEqual(count(self.settings),4)
        self.assertTrue(self.run_gt()["concepts"])
        self.assertEqual(marker.read_text(),"invalid")

    def test_remaining_authorization(self):
        from worldbench.gt_batches import Limits, Pause
        from worldbench.artifacts import cache_lock
        self.prepare(["A=1 B=2"])
        limits = Limits(requests=1,rpm=100,tokens=200000)
        def preview(**options):
            path = preliminary(self.prepared,self.settings,provider=self.llm,limits=limits,
                               estimate_only=True,**options)
            return read_json(path)["adaptive_budget"]
        cold = preview()
        self.assertEqual(cold["work"]["requests"],4)
        with self.assertRaises(ValueError):
            preview(approval="wrong")
        grant = preview(approval=cold["approval_code"])["grant"]
        self.assertFalse(self.llm.calls)
        with self.assertRaises(Pause):
            self.run_gt(limits=limits)
        paused = preview()
        self.assertEqual(paused["work"]["requests"],3)
        self.assertEqual(paused["scenario_used"]["requests"],1)
        self.assertEqual(paused["grant"],grant)
        self.assertTrue(self.run_gt()["concepts"])
        warm = preview()
        self.assertEqual(warm["additional"],dict(requests=0,tokens=0,reserve=0))
        self.assertEqual(warm["grant"],grant)
        self.assertEqual(len(self.llm.calls),4)
        with cache_lock(self.settings.data_root/"ground_truth"/"execution"):
            with self.assertRaises(RuntimeError):
                preview()

    def test_budget_resume(self):
        from worldbench.gt_batches import Limits, Pause
        self.prepare(["A=1 B=2"])
        with self.assertRaises(Pause):
            self.run_gt(limits=Limits(requests=1))
        self.assertEqual(len(self.llm.calls), 1)
        self.assertTrue(self.run_gt()["concepts"])
        self.assertEqual(len(self.llm.calls), 4)

    def test_partial_pair_repair(self):
        from worldbench.gt_batches import relate, Limits
        from worldbench.gt_protocol import Session
        original = self.llm.structured
        def broken(prompt, schema, pdf):
            if not self.llm.calls:
                self.llm.calls.append((prompt,pdf))
                return Generation(json.dumps(dict(items=[dict(id="0",label="distinct"),
                                                        dict(id="bogus",label="distinct")])))
            return original(prompt,schema,pdf)
        self.llm.structured = broken
        facts = {k:dict(statement=k) for k in "abc"}
        result = relate(Session(self.root,self.llm,self.settings.gemini,2), facts,
                        [("a","b"),("a","c")], Limits())
        self.assertEqual(result[("a","b")], "distinct")
        self.assertEqual(result[("a","c")], "conflict")
        self.assertEqual(len(self.llm.calls), 3)

    def test_usage_reuse_and_unknown(self):
        from worldbench.gt_batches import Monitor, Limits
        from worldbench.artifacts import new_directory
        root = new_directory(self.root)
        log = Monitor(self.root, root, Limits())
        log.record("extract")
        for tokens in (None, {"total_token_count": 0}):
            log.record("extract", new_directory(root), dict(attempt=1, task="extract", seconds=1, tokens=tokens))
        log.report()
        total = read_json(root / "usage.json")["total"]
        self.assertEqual(total["requests"], 2)
        self.assertEqual(total["reused"], 1)
        self.assertEqual(total["total_token_count_unknown"], 1)
        self.assertEqual(total["total_token_count"], 0)

    def test_partial_and_distant(self):
        from worldbench.gt_batches import Limits, candidates, partition
        facts = {str(i):dict(statement=f"X{i} errore {i}") for i in range(80)}
        facts["0"] = dict(statement="Rame a 10 K", reference=dict(source=0))
        facts["79"] = dict(statement="Rame a 10 K", reference=dict(source=3))
        facts["78"] = dict(statement="Rame a 20 K")
        pairs = candidates(facts, Limits())
        self.assertIn(("0","79"), pairs)
        self.assertIn(("0","78"), pairs)
        groups, _ = partition(facts, {("0","79"):"equivalent", ("0","78"):"distinct"})
        self.assertEqual(len(groups["groups"]),79)
        self.assertNotIn("78", groups["groups"][0]["members"])

    def test_split_group(self):
        from worldbench.gt_batches import Limits, relate
        from worldbench.gt_protocol import Session
        send = self.llm.structured
        def fail_once(prompt, schema, pdf):
            if not self.llm.calls:
                self.llm.calls.append((prompt, pdf))
                raise ProviderError("risposta_troncata")
            return send(prompt, schema, pdf)
        self.llm.structured = fail_once
        facts = {k:dict(statement=k) for k in "abc"}
        result = relate(Session(self.root, self.llm, self.settings.gemini, 2),
                        facts, [("a","b"),("b","c")], Limits())
        self.assertEqual(len(result), 2)
        self.assertEqual(len(self.llm.calls),5)

    def test_batch_review_correction(self):
        from worldbench.gt_batches import Limits, relate
        from worldbench.gt_protocol import Session
        send = self.llm.structured
        def review(prompt, schema, pdf):
            if len(self.llm.calls) == 1:
                self.llm.calls.append((prompt,pdf))
                return Generation(json.dumps(dict(errors=["1"])))
            return send(prompt,schema,pdf)
        self.llm.structured = review
        facts = {k:dict(statement=k) for k in "abc"}
        relate(Session(self.root,self.llm,self.settings.gemini,2),
               facts, [("a","b"),("a","c")], Limits())
        prompt = self.llm.calls[2][0]
        self.assertEqual(list(json.loads(prompt[prompt.index('{"context":'):])["requested"]), ["1"])
        self.assertEqual(len(self.llm.calls),4)

    def test_missing_no_transitivity(self):
        from worldbench.gt_batches import partition
        result, anomalies = partition(dict.fromkeys("abc"), {("a","b"):"equivalent",("b","c"):"equivalent"})
        self.assertEqual(len(result["groups"]),2)
        self.assertEqual(len(anomalies),1)

    def test_rpm_release_and_recheck(self):
        from unittest.mock import patch
        from worldbench.gt_batches import Monitor, Limits, Pause
        from worldbench.artifacts import cache_lock, new_directory
        for mode in ("wait", "requests", "tokens", "interrupted"):
            with self.subTest(mode=mode):
                root = new_directory(self.root)
                run = new_directory(root)
                monitor = Monitor(root, run, Limits(rpm=1, requests=2, tokens=20))
                monitor.reserve_tokens = 10
                clock = [1000.]
                naps = []

                def sleep(delay):
                    with cache_lock(root / "ledger"):
                        pass
                    naps.append(delay)
                    clock[0] += delay
                    if mode == "interrupted":
                        raise KeyboardInterrupt
                    if len(naps) == 1 and mode != "tokens":
                        rival = Monitor(root, run, Limits(rpm=1, requests=2, tokens=20))
                        rival.reserve_tokens = 10
                        rival.reserve("other", 1)
                    if mode == "tokens":
                        from worldbench.artifacts import write_json
                        write_json(first / "result.json", dict(tokens=dict(total_token_count=11)))

                with patch("worldbench.gt_batches.time.time", side_effect=lambda: clock[0]), \
                     patch("worldbench.gt_batches.time.monotonic", side_effect=lambda: clock[0]), \
                     patch("worldbench.gt_batches.time.sleep", side_effect=sleep):
                    first = monitor.reserve("extract", 1)
                    clock[0] += 15
                    with self.assertRaises(KeyboardInterrupt if mode == "interrupted" else Pause):
                        monitor.reserve("extract", 1)
                    self.assertEqual(naps, [45])
                    self.assertTrue((first / "start.json").exists())
                    if mode == "interrupted":
                        monitor.reserve("extract", 1)
                        self.assertEqual(len(naps), 1)
                monitor.report()
                self.assertEqual(read_json(run / "usage.json")["total"]["rpm_wait_seconds"], 45)

    def test_only_rpm_waits(self):
        from unittest.mock import patch
        from worldbench.gt_batches import Monitor, Limits, Pause
        from worldbench.artifacts import new_directory
        run = new_directory(self.root)
        log = Monitor(self.root, run, Limits(rpm=1, requests=2, tokens=20))
        log.reserve_tokens = 10
        now = [400.]
        def sleep(delay):
            now[0] += delay
        with patch("worldbench.gt_batches.time.time", side_effect=lambda: now[0]), \
             patch("worldbench.gt_batches.time.monotonic", side_effect=lambda: now[0]), \
             patch("worldbench.gt_batches.time.sleep", side_effect=sleep) as nap:
            log.reserve("relations",1)
            now[0] += 10
            second = log.reserve("relations",1)
            self.assertEqual(read_json(second / "start.json")["rpm_wait_seconds"], 50)
            log.record("relations", second, dict(tokens=None, task="relations", attempt=1, seconds=3))
            with self.assertRaises(Pause):
                log.reserve("relations",1)
            nap.assert_called_once_with(50)
            log.report()
            usage = read_json(run / "usage.json")
            self.assertEqual(usage["total"]["seconds"], 3)
            self.assertEqual(usage["phases"]["relations"]["rpm_wait_seconds"], 50)

    def test_rpm_race_and_cumulative_precedence(self):
        from unittest.mock import patch
        from worldbench.gt_batches import Monitor, Limits, Pause
        from worldbench.artifacts import new_directory
        run = new_directory(self.root)
        limits = Limits(rpm=1, requests=3, tokens=30)
        monitor = Monitor(self.root, run, limits)
        monitor.reserve_tokens = 10
        now = [900.]
        delays = []

        def advance(delay):
            delays.append(delay)
            now[0] += delay
            if len(delays) == 1:
                other = Monitor(self.root, run, limits)
                other.reserve_tokens = 10
                other.reserve("other", 1)

        with patch("worldbench.gt_batches.time.time", side_effect=lambda: now[0]), \
             patch("worldbench.gt_batches.time.monotonic", side_effect=lambda: now[0]), \
             patch("worldbench.gt_batches.time.sleep", side_effect=advance):
            monitor.reserve("relations", 1)
            now[0] += 59.5
            path = monitor.reserve("relations", 2)
            self.assertEqual(delays, [0.5, 60])
            self.assertEqual(read_json(path / "start.json")["rpm_wait_seconds"], 60.5)
            with self.assertRaises(Pause):
                monitor.reserve("relations", 3)
            self.assertEqual(delays, [0.5, 60])
            self.assertEqual(len(list((self.root / "ledger").glob("*/start.json"))), 3)

    def test_atomic_export_four_readings(self):
        from copy import deepcopy
        from worldbench.gt_segments import catalog, export_atomic
        from worldbench.gt_sources import Evidence
        statements = ["R2 misura 10 ohm", "R2 assorbe 25 mA", "R2 pesa 50 g", "R2 dura 60 s"]
        context = "Prova A: " + "; ".join(statements)
        facts = [dict(sample(text,value=value),subject="R2",condition="Prova A",
                      quantity=quantity,measure=unit) for text,quantity,value,unit in zip(
                      statements,["resistenza","corrente","massa","durata"],
                      ["10","25","50","60"],["ohm","mA","g","s"])]
        proposal = dict(units=[dict(context=context,facts=facts)],gaps=[])
        review = dict(issues=[],conflicts=[],scores=[dict(id=f"U0F{i}",importance=i+1) for i in range(4)])
        concepts,_ = catalog(dict(segments=[dict(proposal=proposal,review=review)]),
                             [Evidence(0,"line",1,1,context)])
        data = dict(scenario="X",concepts=list(concepts.values()),expected=[],transcript="testo")
        before = deepcopy(data)
        items = export_atomic(data)["expected_concepts"]
        self.assertEqual(len(items),4)
        for i,item in enumerate(items):
            self.assertEqual(item["content"],statements[i]+" — Prova A")
            self.assertEqual(item["id"],f"concept_{i+1:03d}")
            self.assertEqual(item["importance"],i+1)
            self.assertEqual(item["sources"],[dict(type="audio",reference="reference_transcript.txt")])
            self.assertEqual(data["concepts"][i]["context"],context)
        self.assertEqual(data,before)

    def test_atomic_export_shared_statement_requires_review(self):
        from worldbench.gt_segments import export_atomic
        text = "Il corpo ha massa 1 kg e percorre 3 m."
        concepts = []
        for quantity,value,measure in [("massa","1","kg"),("spazio","3","m")]:
            fact = dict(sample(text,value=value),quantity=quantity,measure=measure)
            concepts.append(dict(id=quantity,context=text,statement=text,importance=4,
                                 references=[],evidence=[dict(fact=fact)]))
        checks = []
        result = export_atomic(dict(scenario="X",transcript=None,expected=[],concepts=concepts),
                               checks=checks)
        self.assertEqual(len(result["expected_concepts"]),2)
        self.assertEqual([x["catalog_id"] for x in checks],["massa","spazio"])
        self.assertTrue(all(text in c["content"] for c in result["expected_concepts"]))

    def test_atomic_export_qualifiers_and_limits(self):
        from worldbench.gt_segments import export_atomic
        cases = [
            ("La massa di X vale 1 kg", "X", "al buio", "La massa di X vale 1 kg \u2014 al buio"),
            ("La massa di X vale 1 kg", "X", "alla luce", "La massa di X vale 1 kg \u2014 alla luce"),
            ("Vale 1 kg", "X", "a riposo", "Vale 1 kg \u2014 X \u2014 a riposo \u2014 massa"),
            ("La cellula è l'unità della vita.", "cellula", "?", "La cellula è l'unità della vita."),
            ("F = m · a", "F", "m costante", "F = m · a \u2014 m costante"),
            ("Per x > 0, log(x²) = 2 log(x)", "x", "x > 0", "Per x > 0, log(x²) = 2 log(x)"),
            ("Se la pressione sale, la valvola si apre e il gas esce.",
             "valvola", "Se la pressione sale", "Se la pressione sale, la valvola si apre e il gas esce."),
            ("È impermeabile.", "membrana", "?", "È impermeabile. \u2014 membrana"),
            ("Si dimezza.", "?", "?", "Si dimezza."),
            ("Il segnale supera quello di R20", "R2", "?", "Il segnale supera quello di R20 \u2014 R2"),
        ]
        for i,(statement,subject,condition,expected) in enumerate(cases):
            with self.subTest(statement=statement):
                fact = dict(sample(statement),subject=subject,condition=condition)
                if i>=3:
                    fact.update(quantity="?",value="?",measure="?")
                concept = dict(id="original", statement=statement, context="La velocità è 2 m/s. Prova Q.",
                               importance=3,references=[dict(source=0,unit="page",start=2,end=3)],
                               evidence=[dict(fact=fact)],conflicts=["altro"])
                checks = []
                gt = dict(concepts=[concept],scenario="X",transcript=None,expected=[])
                item = export_atomic(gt,["source.pdf"],checks=checks)["expected_concepts"][0]
                self.assertEqual(item["content"],expected)
                self.assertEqual([x["page"] for x in item["sources"]],[2,3])
                self.assertEqual(checks[0]["catalog_id"],concept["id"])
                self.assertEqual(concept["conflicts"],["altro"])

    def test_units_local_and_export(self):
        from worldbench.gt_segments import export_atomic
        self.prepare(["A=1 B=2"])
        value=self.run_gt()
        self.assertEqual(len(self.llm.calls),4)
        self.assertEqual(value["concepts"][0]["importance"],4)
        self.assertTrue(value["private_units"])
        first=export_atomic(value)
        self.assertEqual(first,export_atomic(value))
        self.assertEqual(len(first["expected_concepts"]),2)
        self.assertNotIn("esperimento",first["expected_concepts"][0]["content"])
        self.assertIn("a riposo",first["expected_concepts"][0]["content"])
        self.assertEqual(first["expected_behavior"][0]["description"],"Rispetta i vincoli")
        self.assertNotIn("privato",json.dumps(first))
        self.assertTrue(value["concepts"][0]["evidence"])

    def test_segment_scores_integrity(self):
        from worldbench.gt_segments import check_review
        for n in (False,0,6,2.1):
            with self.assertRaises(ValueError):
                check_review(dict(issues=[],scores=[dict(id="x",importance=n)],conflicts=[]),{"x"})
        for ids in ([],["y"],["x","x"]):
            with self.assertRaises(ValueError):
                check_review(dict(issues=[],scores=[dict(id=k,importance=4) for k in ids],conflicts=[]),{"x"})

    def test_atomic_prompt_identity_and_grant(self):
        from unittest.mock import patch
        from worldbench import ground_truth
        self.prepare(["A=1 B=2"])
        def quote(**options):
            record=preliminary(self.prepared,self.settings,provider=self.llm,estimate_only=True,**options)
            return read_json(record)["adaptive_budget"]
        with patch.object(ground_truth, "INSTRUCTIONS", "historical"):
            prior = quote()
            grant = quote(approval=prior["approval_code"])["grant"]
            old = self.run_gt()
        storage = self.settings.data_root/"ground_truth"/"extractions"
        archived = {path:path.read_bytes() for path in storage.rglob("complete.json")}
        self.assertTrue(archived)
        current = quote()
        self.assertNotEqual(prior["scenario"],current["scenario"])
        self.assertIsNone(current["grant"])
        with self.assertRaises(ValueError):
            quote(approval=prior["approval_code"])
        self.assertEqual(current["work"]["requests"],2)
        new = self.run_gt()
        self.assertNotEqual(new["extraction"],old["extraction"])
        self.assertNotEqual(new["analysis"],old["analysis"])
        self.assertEqual(new["behaviors_version"],old["behaviors_version"])
        self.assertEqual({p:p.read_bytes() for p in archived},archived)
        self.llm.calls.clear()
        with patch.object(ground_truth, "INSTRUCTIONS", "historical"):
            self.assertEqual(quote()["grant"],grant)
            self.assertEqual(self.run_gt()["analysis"],old["analysis"])
        self.assertFalse(self.llm.calls)

    def test_atomic_review_targeted_repair(self):
        from worldbench.gt_segments import local, Invalid, indexed, catalog
        from worldbench.gt_sources import Evidence
        from copy import deepcopy
        source = ("In P il carrello di massa 3 kg percorre 8 m in 2 s. "
                  "La velocità media è 4 m/s. Una seconda lettura in P indica massa 5 kg.")
        block = Evidence(0,"line",1,1,"1: "+source)
        def unit(items):
            return dict(units=[dict(context="P",facts=items)],gaps=[])
        def reading(statement,q,v,u):
            return dict(sample(statement,value=v),subject="carrello",condition="P",quantity=q,measure=u)
        facts = [reading("In P il carrello ha massa 3 kg.","massa","3","kg"),
                 reading("In P il carrello percorre 8 m.","spazio","8","m"),
                 reading("In P il tragitto del carrello dura 2 s.","tempo","2","s"),
                 reading("In P la velocità media del carrello è 4 m/s.","velocità media","4","m/s"),
                 reading("In P il carrello ha massa 5 kg.","massa","5","kg")]
        good = unit(facts)
        bad = deepcopy(good)
        items = bad["units"][0]["facts"]
        for item in items[:3]:
            item["statement"] = source.split(".")[0]+"."
        items[3]["statement"] = "La velocità media è 4 m/s."
        ids = list(indexed(good))
        issues = [dict(target=i,reason="Solo la misura del proprio ID con carrello e prova P") for i in ids[:4]]
        rejected = dict(issues=issues,scores=[],conflicts=[])
        approved = dict(issues=[],scores=[dict(id=k,importance=i+1) for i,k in enumerate(ids)],
                        conflicts=[dict(left=ids[0],right=ids[4])])

        class Stub:
            cycles = 1
            def __init__(self,*answers):
                self.answers = iter(answers)
                self.tasks = []
            def ask(self,task,prompt,schema,pdf,check):
                self.tasks.append(task)
                if task=="review_units":
                    self.audit = prompt
                if task=="repair_units":
                    self.repair = prompt
                reply = next(self.answers)
                check(reply)
                return reply

        stub = Stub(bad,rejected,good,approved)
        initial = local(stub,block)
        checked = local(stub,block,{},initial)
        self.assertEqual(stub.tasks,["units","review_units","repair_units","review_units"])
        self.assertEqual(checked["proposal"],good)
        self.assertEqual(checked["review"],approved)
        for key in ids[:4]:
            self.assertIn('"target": "'+key+'"',stub.repair)
        self.assertNotIn('"target": "missing"',stub.repair)
        concepts,_ = catalog(dict(segments=[checked]),[block])
        self.assertEqual(len(concepts),5)
        self.assertEqual(concepts["S0_U0F0"]["conflicts"],["S0_U0F4"])
        for i,c in enumerate(concepts.values()):
            self.assertEqual(c["importance"],i+1)
            self.assertEqual(c["evidence"][0]["fact"],facts[i])
            self.assertEqual(c["references"][0]["start"],1)
        incomplete = deepcopy(good)
        incomplete["units"][0]["facts"][3] = items[3]
        with self.assertRaisesRegex(Invalid,"Revisione locale"):
            local(Stub(rejected,incomplete,dict(rejected,issues=issues[-1:])),block,{},bad)
        other = deepcopy(good)
        other["units"][0]["facts"][-1]["statement"]="Modifica vietata"
        with self.assertRaisesRegex(Invalid,"fuori bersaglio"):
            local(Stub(rejected,other),block,{},bad)
        with self.assertRaises(Invalid):
            local(Stub(rejected,unit(facts+[facts[0]])),block,{},bad)

        # Stesse misure corrette, enunciati diversi ma ancora contaminati.
        ordinary = deepcopy(good)
        ordinary["units"][0]["facts"][1]["statement"]="In P il carrello percorre 8 m in 2 s."
        report = dict(rejected,issues=[dict(target=ids[1],reason="Durata estranea allo spazio")])
        redo = Stub(report,good,approved)
        self.assertEqual(local(redo,block,{},ordinary)["proposal"],good)
        self.assertEqual(redo.tasks,["review_units","repair_units","review_units"])
        missing = dict(rejected,issues=[dict(target="missing",reason="Prima misura assente")])
        self.assertEqual(local(Stub(missing,good,approved),block,{},unit(facts[1:]))["proposal"],good)

    def test_atomic_prompt_integral_relations(self):
        from worldbench.gt_segments import local, indexed
        from worldbench.gt_sources import Evidence
        statements = ["Una tangente è una retta che tocca una circonferenza in un solo punto.",
                      "Per x positivo, log(x²) = 2 log(x).",
                      "Se la pressione sale, la valvola si apre e il gas esce."]
        proposal = dict(units=[dict(context="lezione",facts=[
            dict(sample(t),subject="?",condition="?",quantity="?",value="?",measure="?")
            for t in statements])],gaps=[])
        block = Evidence(0,"line",1,1,"1: "+" ".join(statements))
        class Stub:
            cycles = 2
            def __init__(self):
                self.tasks = []
            def ask(self,task,prompt,schema,pdf,check):
                self.tasks.append(task)
                if task=="units":
                    self.extract = prompt
                    data = proposal
                else:
                    self.audit = prompt
                    data = dict(issues=[],scores=[dict(id=i,importance=4) for i in indexed(proposal)],
                                conflicts=[])
                check(data)
                return data
        session = Stub()
        result = local(session,block,{},local(session,block))
        self.assertEqual(session.tasks,["units","review_units"])
        self.assertEqual(result["proposal"],proposal)
        for word in ("definizioni","formule","causali","quattro statement","tutto e solo"):
            self.assertIn(word,session.extract)
        for word in ("testi diversi","coincidenza","autonomia semantica","missing","estranee"):
            self.assertIn(word,session.audit)
        self.assertNotIn("tutta l'affermazione e il contesto",session.extract)

    def test_quantity_version_cache(self):
        from unittest.mock import patch
        from worldbench import ground_truth
        self.prepare(["A=1 B=2"])
        old = self.run_gt()
        previous = set((self.settings.data_root / "ground_truth" / "extractions").glob("*/versions/*/complete.json"))
        self.assertTrue(previous)
        with patch.object(ground_truth, "INSTRUCTIONS", ground_truth.INSTRUCTIONS + " v2"):
            current = self.run_gt()
            self.assertNotEqual(old["analysis"], current["analysis"])
        self.assertTrue(all(path.exists() for path in previous))
        self.llm.calls.clear()
        self.assertEqual(self.run_gt()["analysis"], old["analysis"])
        self.assertFalse(self.llm.calls)

    def test_quantity_contract_and_catalog(self):
        from worldbench.gt_segments import catalog, field_issues, indexed, Invalid
        from worldbench.gt_sources import Evidence
        block = Evidence(0, "line", 1, 1, "1: prova")
        base = dict(sample("R2 misura 1 ohm"), subject="R2", quantity="resistenza", measure="ohm")
        facts = [base, base.copy(), dict(base, statement="R2 misura 2 ohm", value="2"),
                 dict(base, condition="a caldo", value="3", statement="R2 a caldo misura 3 ohm"),
                 dict(base, quantity="impedenza", value="4", statement="Impedenza 4 ohm"),
                 dict(base, quantity="temperatura T2", value="2", measure="K", statement="T2 vale 2 K"),
                 dict(base, statement="R2 è danneggiato", quantity="?", value="?", measure="?")]
        proposal = dict(units=[dict(context="prova",facts=facts)],gaps=[])
        review = dict(issues=[], conflicts=[], scores=[dict(id=k,importance=3) for k in indexed(proposal)])
        data = dict(segments=[dict(proposal=proposal,review=review)])
        concepts,_ = catalog(data,[block])
        self.assertEqual(len(concepts),6)
        self.assertEqual(len(concepts["S0_U0F0"]["evidence"]),2)
        self.assertEqual(concepts["S0_U0F0"]["conflicts"],["S0_U0F2"])
        self.assertEqual(sum(len(c["conflicts"]) for c in concepts.values()),2)
        for bad in [dict(base,quantity="1"),dict(base,quantity=" 1,00 "),
                    dict(base,quantity="-2"),dict(base,value="1 kg")]:
            facts[0] = bad
            self.assertEqual(field_issues(indexed(proposal))[0]["target"],"U0F0")
            with self.assertRaises(Invalid):
                catalog(data,[block])

    def test_quantity_repair_and_second_review(self):
        from worldbench.gt_segments import local, Invalid
        from worldbench.gt_sources import Evidence
        block = Evidence(0,"line",1,1,"1: Il sensore a riposo ha massa 1 kg.")
        fact = sample("Il sensore a riposo ha massa 1 kg.")
        def proposal(items):
            return dict(units=[dict(context="prova",facts=items)],gaps=[])
        bad = proposal([dict(fact,quantity="1")])
        good = proposal([fact])
        approved = dict(issues=[],scores=[dict(id="U0F0",importance=4)],conflicts=[])

        class Mock:
            cycles = 1
            def __init__(self, repair):
                self.calls = []
                self.repair = repair

            def ask(self, task, prompt, schema, pdf, check):
                self.calls.append(task)
                output = {"units":bad,"review_units":approved,"repair_units":self.repair}[task]
                if task=="repair_units":
                    assert "U0F0" in prompt and "quantity numerica" in prompt
                check(output)
                return output

        session = Mock(good)
        raw = local(session,block)
        result = local(session,block,{},raw)
        self.assertEqual(result["proposal"],good)
        self.assertEqual(raw,bad)
        self.assertEqual(session.calls,["units","review_units","repair_units","review_units"])
        for failed in (bad,dict(units=[],gaps=[])):
            with self.assertRaises(Invalid):
                local(Mock(failed),block,{},bad)

    def test_overlap_absolute_pdf_references(self):
        from worldbench.gt_segments import catalog
        from worldbench.gt_sources import Evidence
        blocks = [Evidence(0,"page",1,2,pdf=b"first"),Evidence(0,"page",2,3,pdf=b"second")]
        segments = []
        for pos in (2,1):
            fact = dict(sample("A=1",start=pos),condition="?")
            proposal = dict(units=[dict(context="esperimento",facts=[fact])],gaps=[])
            review = dict(issues=[],conflicts=[],scores=[dict(id="U0F0",importance=4)])
            segments.append(dict(proposal=proposal,review=review))
        concepts,_ = catalog(dict(segments=segments),blocks)
        self.assertEqual(len(concepts),1)
        concept = next(iter(concepts.values()))
        self.assertEqual([e["fact"]["start"] for e in concept["evidence"]],[2,1])
        self.assertEqual([r["start"] for r in concept["references"]],[2])
        blocks[1] = Evidence(0,"page",3,4,pdf=b"second")
        self.assertEqual(len(catalog(dict(segments=segments),blocks)[0]),2)

    def test_overlap_conservative_catalog(self):
        from worldbench.gt_sources import Evidence
        from worldbench.gt_segments import catalog, mean_importance
        from itertools import permutations
        for scores,expected in [([3,3],3),([3,4],4),([3,5],4),([2,5],4),([4,5],5),([1,1,5],2)]:
            for perm in permutations(scores):
                self.assertEqual(mean_importance(perm),expected)
        text="In prova X il carrello ha massa iniziale 1 kg."
        def pair(extra=None,ctx="prova X.",source=0,repeat=False,line=2):
            nodes=[]
            for n in range(2):
                fact=dict(sample(text,2),subject="carrello",condition="prova X",quantity="massa iniziale")
                if n:
                    fact.update(start=line,end=line)
                    fact.update(extra or {})
                facts=[fact,fact] if repeat and n else [fact]
                proposal=dict(units=[dict(context=ctx if n else "prova X",facts=facts)],gaps=[])
                review=dict(scores=[dict(id=f"U0F{i}",importance=3+n) for i in range(len(facts))],
                            issues=[],conflicts=[])
                nodes.append(dict(proposal=proposal,review=review))
            return catalog(dict(segments=nodes),[Evidence(0,"line",1,2,""),Evidence(source,"line",2,3,"")])[0]
        self.assertEqual(len(pair()),1)
        self.assertEqual(len(pair(dict(quantity="massa"))),1)
        for option in [dict(source=1),dict(line=3),dict(ctx="prova X a caldo"),
                       dict(extra=dict(condition="prova B")),dict(extra=dict(subject="carrello B")),
                       dict(extra=dict(value="2")),dict(extra=dict(measure="g")),
                       dict(extra=dict(quantity="pressione")),dict(extra=dict(statement=text+" Extra"))]:
            self.assertEqual(len(pair(**option)),2)
        self.assertEqual(sum(len(x["members"]) for x in pair(repeat=True).values()),3)
        self.assertGreaterEqual(len(pair(repeat=True)),2)

    def test_atomic_private_categories(self):
        from worldbench.gt_segments import check_atomic, Invalid
        from worldbench.artifacts import read_json
        with TemporaryDirectory() as tmp:
            sample_item = dict(id="x",content="A",importance=3,sources=[{}])
            checks = [dict(id="x",severity=s,reason="controllo") for s in ("info","warning")]
            check_atomic(Path(tmp),dict(expected_concepts=[sample_item]),checks)
            self.assertEqual(read_json(Path(tmp)/"atomic_checks.json")["summary"],
                             dict(info=1,warning=1,error=0))
        with TemporaryDirectory() as tmp:
            with self.assertRaises(Invalid):
                check_atomic(Path(tmp),dict(expected_concepts=[sample_item,sample_item]),[])
            self.assertEqual(read_json(Path(tmp)/"atomic_checks.json")["summary"]["error"],1)

    def test_overlap_occurrences(self):
        from worldbench.gt_segments import catalog
        from worldbench.gt_sources import Evidence

        def run(first, second, source=0, line=2, context="prova", conflict=False):
            blocks = [Evidence(0,"line",1,2,"1: testo\n2: A=1 B=2"),
                      Evidence(source,"line",2,3,"2: A=1 B=2\n3: A=1")]
            segments = []
            for fact, where, label, score in [(first,2,"prova",5),(second,line,context,2)]:
                facts = [dict(fact,start=where,end=where)]
                links = []
                if conflict and not segments:
                    facts.append(sample("A=2",start=2,value="2"))
                    links.append(dict(left="U0F0",right="U0F1"))
                proposal = dict(units=[dict(context=label,facts=facts)],gaps=[])
                review = dict(issues=[],conflicts=links,scores=[
                    dict(id=f"U0F{i}",importance=score) for i in range(len(facts))])
                segments.append(dict(proposal=proposal,review=review))
            return catalog(dict(segments=segments),blocks)[0]

        unknown = dict(sample("A=1"),condition="?")
        for fact in (unknown,sample("A=1")):
            result = run(fact,fact.copy())
            self.assertEqual(len(result),1)
            item = next(iter(result.values()))
            self.assertEqual(len(item["references"]),1)
            self.assertEqual(item["members"],["S0_U0F0","S1_U0F0"])
            self.assertEqual([x["importance"] for x in item["evidence"]],[5,2])
            self.assertEqual(item["importance"],4)
            self.assertTrue(item["score_disagreement"])
        for options in (dict(source=1),dict(line=3),dict(context="altro")):
            self.assertEqual(len(run(unknown,unknown,**options)),2)
        for other in (dict(unknown,statement="B=1"),dict(unknown,quantity="durata"),
                      dict(unknown,value="2",statement="A=2"),sample("A=1")):
            self.assertEqual(len(run(unknown,other)),2)
        result = run(sample("A=1"),sample("A=2",value="2"))
        self.assertEqual(result["S0_U0F0"]["conflicts"],["S1_U0F0"])
        result = run(unknown,unknown,conflict=True)
        self.assertEqual(len(result),2)
        self.assertEqual(result["S0_U0F0"]["conflicts"],["S0_U0F1"])

    def test_independent_contexts_and_duplicates(self):
        from worldbench.gt_segments import catalog
        from worldbench.gt_sources import Evidence
        facts = [sample("A=1"), sample("A=1",value="1.0"), sample("A=2",value="2"),
                 dict(sample("A=1"),condition="altro ambiente"),
                 dict(sample("A=1"),subject="altro strumento"),dict(sample("A=1"),condition="?"),
                 dict(sample("A=1"),condition="?"),dict(sample("A=1"),measure="Kg")]
        proposal=dict(units=[dict(context="esperimento",facts=facts)],gaps=[])
        review=dict(scores=[dict(id=f"U0F{i}",importance=1 if i==1 else 5) for i in range(len(facts))],
                    issues=[],conflicts=[])
        concepts,gaps=catalog(dict(segments=[dict(proposal=proposal,review=review)]),
                               [Evidence(0,"line",1,1,"1: A=1")])
        self.assertEqual(len(concepts),7)
        first=concepts["S0_U0F0"]
        self.assertEqual(len(first["evidence"]),2)
        self.assertEqual(first["importance"],3)
        self.assertTrue(first["score_disagreement"])
        self.assertEqual(first["conflicts"],["S0_U0F2"])
        self.assertEqual(concepts["S0_U0F2"]["conflicts"],[first["id"]])
        self.assertEqual(sum(len(c["members"]) for c in concepts.values()),8)

    def test_density_and_token_limit(self):
        from worldbench.gt_segments import adaptive
        from worldbench.gt_sources import Evidence
        text = "1: a=1 b=2 c=3.\n2: a=4 b=5 c=6."
        block = Evidence(0,"line",1,2,text)
        parts = list(adaptive([block],2))
        self.assertEqual(len(parts),2)
        self.assertEqual("".join(p.text for p in parts),text)
        self.assertEqual(len(list(adaptive([block]))),1)

    def test_non_target_unchanged(self):
        from worldbench.gt_segments import preserve
        base=dict(units=[dict(context="X",facts=[sample("A"),sample("B")])],gaps=[])
        changed=dict(units=[dict(context="X",facts=[sample("A"),sample("C")])],gaps=[])
        with self.assertRaises(ValueError):
            preserve(base,changed,{"U0F0"})

    def test_preview_ranges_and_transcript(self):
        from worldbench.gt_segments import export_atomic
        self.prepare(["lezione 1", "lezione 2"])
        gt = self.run_gt()
        first = gt["concepts"][0]
        self.assertEqual(len(first["evidence"]), 2)
        self.assertEqual([x["source"] for x in first["references"]], [0,1])
        self.assertEqual(len(gt["transcript"]),2)
        self.assertEqual(gt["scientific_check"],"not_performed")
        self.assertEqual(export_atomic(gt)["expected_concepts"][0]["importance"],4)
        self.assertFalse(gt["speech_verified"])

    def test_lexical_units_and_numbers(self):
        from worldbench.gt_segments import catalog
        from worldbench.gt_sources import Evidence
        items=[dict(sample("Massa 2 kg",value="2"),measure="kg"),
               dict(sample("Massa 2.00 chilogrammi",value="2.00"),measure="chilogrammi"),
               dict(sample("Massa circa 2 kg",value="?"),measure="kg")]
        proposal=dict(units=[dict(context="esperimento",facts=items)],gaps=[])
        review=dict(scores=[dict(id=f"U0F{i}",importance=3) for i in range(3)],issues=[],conflicts=[])
        result,_=catalog(dict(segments=[dict(proposal=proposal,review=review)]),
                         [Evidence(0,"line",1,1,"misure")])
        self.assertEqual(len(result),2)
        self.assertEqual(len(result["S0_U0F0"]["members"]),2)
        self.assertFalse(result["S0_U0F0"]["conflicts"])

    def test_segment_sessions_no_global_decisions(self):
        self.prepare(["A=1 B=2.\nA=1 B=2."])
        data=self.run_gt(chars=10)
        self.assertEqual(len(self.llm.calls),6)
        self.assertEqual(len(data["segment_map"]),2)
        self.assertEqual(len(data["concepts"][0]["evidence"]),2)
        self.assertEqual(sum("privato" in prompt for prompt,_ in self.llm.calls[:2]),0)
        self.assertFalse(any("requested" in prompt for prompt,_ in self.llm.calls))

    def test_unresolved_report_blocks_publication(self):
        self.prepare(["A=1 B=2"])
        self.llm.reject=3
        with self.assertRaises(ValueError):
            self.run_gt()
        self.assertFalse(list((self.settings.data_root/"ground_truth/runs").glob("*/complete.json")))


    def test_local_estimate_and_projection(self):
        from worldbench.ground_truth import preliminary
        self.prepare(["Valore 10 kg"])
        estimate=read_json(preliminary(self.prepared,self.settings,estimate_only=True))
        self.assertEqual(estimate["projected_total_tokens"],
                         estimate["projected_input_tokens"]+estimate["projected_output_tokens"])
        self.assertFalse(estimate["excludes_visual_input"])
        self.assertFalse(self.llm.calls)

    def test_unscored_repair_is_rejected(self):
        self.prepare(["A=1 B=2"])
        original = self.llm.structured
        self.llm.reject=1
        def invalid(prompt,schema,pdf):
            if "scores" in schema["properties"] and not self.llm.reject:
                return Generation(json.dumps(dict(issues=[],scores=[],conflicts=[])), "test", None)
            return original(prompt,schema,pdf)
        self.llm.structured=invalid
        with self.assertRaises(ValueError):
            self.run_gt()

    def test_original_errors_not_corrected(self):
        self.prepare(["A=1 B=2"])
        gt=self.run_gt()
        self.assertEqual(gt["concepts"][0]["statement"],"A=1")
        self.assertEqual(gt["scientific_check"],"not_performed")
        self.assertFalse(gt["definitive"])

    def test_conflict_targets_and_target_only(self):
        from worldbench.gt_segments import check_review
        for a,b in (("x","x"),("a","z")):
            with self.assertRaises(ValueError):
                check_review(dict(issues=[],scores=[dict(id="a",importance=4)],
                                  conflicts=[dict(left=a,right=b)]),{"a"})

    def test_overlap_coverage(self):
        from worldbench.gt_segments import adaptive
        from worldbench.gt_sources import script_blocks, check_coverage
        script = ("A=1 B=2.\r\n"*80)+"K=3"
        blocks=list(adaptive(script_blocks(0,script,600),12))
        check_coverage(blocks,len(script),script.splitlines(keepends=True))
        self.assertTrue(any(x.last>=y.first for x,y in zip(blocks,blocks[1:])))

    def test_dense_line_absolute_coordinates(self):
        from worldbench.gt_segments import adaptive
        from worldbench.gt_sources import script_blocks, check_coverage
        script = "Titolo.\n" + "P=1. "*180 + "\nFine."
        parts = list(adaptive(script_blocks(0,script,6000),51,[dict(source=0,text=script)]))
        check_coverage(parts,len(script),script.splitlines(keepends=True))
        chars=[p for p in parts if p.unit=="character"]
        self.assertGreater(len(chars),1)
        for block in chars:
            self.assertEqual(block.text,script[block.first-1:block.last])

    def test_provenance_overlap_minimum(self):
        from worldbench.gt_segments import catalog
        from worldbench.gt_sources import Evidence
        blocks = [Evidence(0,"line",i,i+1,"") for i in [1,2]]
        segments=[]
        for importance in (5,2):
            prop=dict(units=[dict(context="esperimento",facts=[sample("M=1 kg",2)])],gaps=[])
            audit=dict(scores=[dict(id="U0F0",importance=importance)],issues=[],conflicts=[])
            segments.append(dict(proposal=prop,review=audit))
        result,gaps=catalog(dict(segments=segments),blocks)
        self.assertFalse(gaps)
        self.assertEqual(len(result),1)
        item=next(iter(result.values()))
        self.assertEqual(len(item["evidence"]),2)
        self.assertEqual(len(item["references"]),1)
        self.assertEqual(item["importance"],4)
        self.assertTrue(item["score_disagreement"])

    def test_disabled_global_tasks(self):
        from unittest.mock import patch
        self.prepare(["M=1 kg"])
        with patch("worldbench.gt_batches.candidates",side_effect=AssertionError), patch(
                "worldbench.gt_batches.evaluate",side_effect=AssertionError):
            data=self.run_gt()
        self.assertEqual(len(self.llm.calls),4)
        self.assertFalse(data["definitive"])
        self.assertEqual(data["scientific_evidence"],[])

    def test_schema_draft_private_projection(self):
        from worldbench.gt_segments import export_atomic
        from worldbench.gt_diagnostic import sample_pdf
        self.prepare([sample_pdf(),"M=1 kg"])
        gt=self.run_gt()
        preview=export_atomic(gt)
        self.assertEqual(set(preview),{"scenario_id","reference_transcript","expected_concepts","expected_behavior"})
        ids=set()
        for concept in preview["expected_concepts"]:
            self.assertEqual(set(concept),{"id","content","importance","sources"})
            self.assertNotIn(concept["id"],ids)
            ids.add(concept["id"])
            self.assertIn(concept["importance"],range(1,6))
            for source in concept["sources"]:
                self.assertIn(source["type"],("audio","slides"))
                self.assertTrue(source["reference"])
                if source["type"]=="slides":
                    self.assertGreaterEqual(source["page"],1)
        self.assertEqual(set(preview["expected_behavior"][0]),{"id","description"})
        self.assertNotIn("conflicts",json.dumps(preview))
        self.assertNotIn("private_units",json.dumps(preview))

    def test_adaptive_request_independent(self):
        self.prepare(["A=1."])
        self.run_gt()
        self.llm.calls.clear()
        self.prepare(["A=1."],"Solo concetti essenziali")
        self.run_gt()
        self.assertEqual(len(self.llm.calls),3)
        self.assertTrue(any("Solo concetti essenziali" in p for p,_ in self.llm.calls))

    def test_measured_context_conflict(self):
        from worldbench.gt_segments import catalog
        from worldbench.gt_sources import Evidence

        def compare(value="2", source=1, condition="a riposo", context=None, both="a riposo", **fields):
            facts = [dict(sample("Il sensore a riposo ha massa 1 kg"),condition=both),
                     dict(sample(f"Il sensore a riposo ha massa {value} kg",start=2,value=value),
                          condition=condition, **fields)]
            contexts = ["Prova A: massa del sensore 1 kg", context or f"Prova A: massa del sensore {value} kg"]
            blocks, segments = [], []
            for i,(label,fact) in enumerate(zip(contexts,facts)):
                blocks.append(Evidence(source if i else 0,"line",i+1,i+1,label))
                proposal = dict(units=[dict(context=label,facts=[fact])],gaps=[])
                review = dict(scores=[dict(id="U0F0",importance=4)],issues=[],conflicts=[])
                segments.append(dict(proposal=proposal,review=review))
            concepts,gaps = catalog(dict(segments=segments),blocks)
            self.assertFalse(gaps)
            self.assertEqual(len(concepts),2)
            for i,item in enumerate(concepts.values()):
                self.assertEqual(item["context"],contexts[i])
                self.assertEqual(item["evidence"][0]["fact"],facts[i])
                self.assertEqual(item["references"],[dict(source=blocks[i].source,unit="line",start=i+1,end=i+1)])
            from worldbench.gt_segments import export_atomic
            from copy import deepcopy
            before = deepcopy(concepts)
            preview = export_atomic(dict(concepts=list(concepts.values()),expected=[],scenario="X",transcript="testo"))
            self.assertEqual(len(preview["expected_concepts"]),2)
            self.assertEqual(concepts,before)
            return [item["conflicts"] for item in concepts.values()]

        for source in (0,1):
            self.assertEqual(compare(source=source),[["S1_U0F0"],["S0_U0F0"]])
        for unknown in ("?", "ignota", "non specificata", "A o B"):
            self.assertEqual(compare(both=unknown,condition=unknown),[[],[]])
        self.assertEqual(compare(measure="chilogrammi",context="Prova A: massa del sensore 2 chilogrammi"),
                         [["S1_U0F0"],["S0_U0F0"]])
        for options in [dict(condition="a caldo"),dict(subject="sensore B"),
                        dict(condition="?"),dict(condition="ignota"),dict(condition="A o B"),
                        dict(quantity="peso"),dict(measure="Kg"),dict(value="1.00"),
                        dict(context="Prova B: massa del sensore 2 kg"),
                        dict(context="Prova A: massa del sensore circa 2 kg"),
                        dict(context="Prova A: massa del sensore 2 kg a 80 K")]:
            with self.subTest(options=options):
                self.assertEqual(compare(**options),[[],[]])

    def test_numeric_unknown_not_conflict(self):
        from worldbench.gt_segments import numeric
        for text in ("M circa 3 kg", "M ≤ 3 kg", "M ≈ 3 kg"):
            self.assertIsNone(numeric(sample(text,value="3")))

    def test_absolute_script_ids_and_mismatched_review(self):
        from worldbench.gt_segments import check_units, check_review, catalog
        from worldbench.gt_sources import Evidence
        block = Evidence(2,"line",10,11,"10: fonte\n11: altro")
        evidence=dict(units=[dict(context="esperimento", facts=[sample("M=1 kg",10)])],gaps=[])
        check_units(evidence,block)
        with self.assertRaises(ValueError):
            check_units(evidence, Evidence(2,"line",1,2,"1: testo"))
        with self.assertRaises(ValueError):
            check_review(dict(issues=[dict(target="U1F1",reason="errore")],scores=[],conflicts=[]),{"U0F0"})
        data=dict(segments=[dict(proposal=evidence,review=dict(issues=[],scores=[dict(id="U0F0",importance=5)],conflicts=[]))])
        concepts,_=catalog(data,[block])
        self.assertEqual(next(iter(concepts.values()))["references"][0]["start"],10)

    def test_constraint_scores_message_and_cache(self):
        self.prepare(["A=1 B=2"])
        result=self.run_gt()
        self.assertNotIn("privato",self.llm.calls[0][0])
        self.assertIn("privato",self.llm.calls[1][0])
        self.assertIn("Appunti",self.llm.calls[1][0])
        self.assertTrue(len(result["private_units"][0]["proposal"]["units"][0]["facts"])==2)
        self.llm.calls.clear()
        second=self.run_gt(supervision=True)
        self.assertFalse(self.llm.calls)
        self.assertEqual(second["status"],"review_pending")
        self.assertEqual(second["concepts"],result["concepts"])

    def test_unresolved_and_checkpoint(self):
        from worldbench.gt_batches import Limits, Pause
        self.prepare(["A=1 B=2"])
        with self.assertRaises(Pause):
            self.run_gt(limits=Limits(requests=2))
        self.assertEqual(len(self.llm.calls),2)
        gt=self.run_gt()
        self.assertEqual(len(self.llm.calls),4)
        self.assertEqual(len(gt["concepts"]),2)
        usage=list((self.settings.data_root/"ground_truth/runs").glob("*/usage.json"))
        total=[read_json(u)["total"] for u in usage]
        self.assertEqual(sum(r["requests"] for r in total),4)
        self.assertEqual(sum(r["total_token_count"] for r in total),48)

    def test_long_lecture_nominal_progress(self):
        from worldbench.gt_segments import adaptive,forecast
        from worldbench.gt_sources import script_blocks,check_coverage
        script = "\n".join(f"Nella prova {i} la resistenza vale {i} ohm, corrente {i+1} ampere, tensione {i+2} V." for i in range(540))
        parts=list(adaptive(script_blocks(0,script,6000)))
        check_coverage(parts,len(script),script.splitlines(keepends=True))
        self.assertTrue(forecast(parts)["projected_total_tokens"]>0)
        self.assertGreater(len(parts),10)
        self.assertLess(len(parts),len(script.splitlines()))

    def test_preview_artifacts_resolve(self):
        from worldbench.gt_diagnostic import sample_pdf
        self.prepare([sample_pdf(),"Esempio."])
        path=preliminary(self.prepared,self.settings,provider=self.llm)
        preview=read_json(path.parent/"atomic_preview.json")
        notes = read_json(path.parent/"atomic_checks.json")
        self.assertEqual(notes["projection"],3)
        self.assertTrue(notes["checks"])
        self.assertTrue(set(n["catalog_id"] for n in notes["checks"]) <=
                        {c["id"] for c in read_json(path.parent/"catalog.json")["concepts"]})
        for concept in preview["expected_concepts"]:
            for ref in concept["sources"]:
                target=path.parent/ref["reference"]
                self.assertTrue(target.is_file())
                if ref["type"]=="slides":
                    self.assertEqual(target.read_bytes(),sample_pdf())
                else:
                    self.assertEqual(target.read_text(encoding="utf8"),"Esempio.")

    def test_broken_semantic_report_stops(self):
        self.prepare(["Esempio."])
        old = self.llm.structured
        def incomplete(prompt, schema, pdf):
            if "scores" in schema["properties"]:
                return Generation(json.dumps(dict(issues=[],scores=[],conflicts=[])), "test", None)
            return old(prompt,schema,pdf)
        self.llm.structured=incomplete
        with self.assertRaises(ValueError):
            self.run_gt()
        self.assertFalse(list((self.settings.data_root/"ground_truth/runs").glob("*/complete.json")))
