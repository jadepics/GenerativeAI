import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from worldbench.artifacts import read_json
from worldbench.config import GeminiConfig
from worldbench.gt_batches import Pause
from worldbench.gt_protocol import Invalid, publish
from worldbench.gt_science import select, validate_review, validate_plan, verify_science
from worldbench.interpretation import Generation


def fact(key, importance=2, conflicts=None):
    return dict(id=key, importance=importance, conflicts=conflicts or [],
                context="esperimento", statement="Misura " + key)


def screen(key, reasons=None):
    return dict(id=key, verifiable="yes", reasons=reasons or [])


def judgment(key, references, outcome="supported"):
    return dict(id=key, outcome=outcome, reason="Confronto con il manuale", references=references,
                positions=[], corrections=[], follow_up=[])


class Engine:
    def __init__(self):
        self.calls = []
        self.more = False

    def structured(self, prompt, schema, pdf):
        fields = schema["properties"]
        self.calls.append(list(fields)[0])
        data = json.loads(prompt.split("\n")[-1])
        if "concepts" in fields:
            reply = dict(concepts=[screen(c["id"]) for c in data])
        elif "queries" in fields:
            reply = dict(queries=[dict(ids=list(data["targets"]), query="context" if data["past"] else "measure")])
        else:
            ids = list(data["evidence"])
            rows = [judgment(key, ids, "supported" if ids else "not_verified") for key in data["targets"]]
            if self.more and len(ids) == 1:
                rows[0]["follow_up"] = ["Controllare condizioni"]
            reply = dict(sources=[dict(id=i, kind="manual", decision="accepted", reason="pertinente")
                                  for i in ids], judgments=rows)
        return Generation(json.dumps(reply))


class OfflineSearch:
    identity = dict(name="test", version=1)

    def __init__(self):
        self.calls = []

    def search(self, query):
        self.calls.append(query)
        hit = dict(url="https://example.org/"+query, text="Misura", title="Manuale", metadata={"year":2020})
        return dict(error="", results=[hit, hit, dict(hit, text="")])


class Science(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.engine = Engine()
        self.search = OfflineSearch()
        self.monitor = Mock()
        self.gt = dict(scientific_check="not_performed", concepts=[fact("a",5), fact("b",5), fact("c")],
                       expected=["privato"])
        self.path = self.prepare("first")

    def prepare(self, name):
        folder = self.root/"runs"/name
        folder.mkdir(parents=True)
        publish(folder, dict(version=name), dict(self.gt, scenario=name))
        return folder/"complete.json"

    def verify(self, **kwargs):
        return verify_science(self.path, gemini=self.engine, config=GeminiConfig(),
                              monitor=self.monitor, search=self.search, **kwargs)

    def test_incremental_rounds(self):
        self.engine.more = True
        self.search.retention = False
        for stage in ("screen","queries"):
            self.assertEqual(read_json(self.verify(stop_after=stage))["stage"],stage)
        with self.assertRaises(PermissionError):
            self.verify(stop_after="search")
        self.assertFalse(self.search.calls)
        self.search.retention = True
        for stage in ("search","assessment"):
            self.assertEqual(read_json(self.verify(stop_after=stage))["stage"],stage)
        self.assertEqual(len(self.engine.calls),3)
        # Ricerca e giudizio separati perdono il testo al checkpoint.
        self.assertEqual(self.search.calls,["measure","measure"])
        self.verify(stop_after="queries",cycle=2)
        self.assertEqual(len(self.engine.calls),4)
        self.verify(stop_after="search",cycle=2)
        self.assertEqual(self.search.calls,["measure","measure","context"])
        result = self.verify(stop_after="assessment",cycle=2)
        self.assertEqual(read_json(result)["value"]["status"],"completed")
        self.verify()
        self.assertEqual(len(self.engine.calls),5)
        self.assertEqual(len(self.search.calls),5)

    def test_selective(self):
        marker = "SYNTHETIC_NEVER_STORE_1958"
        secret = "Testo " + marker + " con molte parole che non devono essere archiviate"
        hit = dict(url="https://example.org/ref",title="Manuale",text=secret,
                   metadata=dict(text=secret,highlights=[marker],snippet=marker,extra=dict(value=marker),
                                 datePublished="2026-12-30",year=2026))
        self.search.search = Mock(return_value=dict(error="",results=[hit,dict(hit,url="broken")]))
        call = self.engine.structured
        def evaluate(prompt, schema, pdf):
            if "judgments" in schema["properties"]:
                self.assertIn(marker,prompt)
            return call(prompt,schema,pdf)
        self.engine.structured = evaluate
        path = self.verify()
        value = read_json(path)["value"]
        item, = value["evidence"].values()
        self.assertEqual(item["title"],"Manuale")
        self.assertEqual(item["metadata"]["year"],2026)
        self.assertEqual(item["metadata"]["characters"],len(secret))
        self.assertEqual(len(item["metadata"]["sha256"]),64)
        self.assertTrue(value["assessments"][0]["judgments"][0]["reason"])
        self.assertEqual(value["queries"]["measure"]["hits"][-1]["decision"],"rejected")
        self.verify(search_limit=0)
        self.search.search.assert_called_once()
        for file in self.root.rglob("*"):
            if file.is_file():
                self.assertNotIn(marker.encode(),file.read_bytes(),file)

    def test_invalid_output_never_saved(self):
        marker="TESTO_UNICO_RISERVATO_933"
        self.search.search = Mock(return_value=dict(error="",results=[
            dict(url="https://example.org/a",title="Documento",text=marker,metadata={})]))
        original = self.engine.structured
        for malformed in (False,True):
            def copy(prompt,schema,pdf):
                reply = original(prompt,schema,pdf)
                if "judgments" not in schema["properties"]:
                    return reply
                if malformed:
                    return Generation("broken " + marker)
                value = json.loads(reply.text)
                value["judgments"][0]["reason"] = "Estratto: " + marker
                return Generation(json.dumps(value))
            self.engine.structured = copy
            with self.assertRaises(Invalid):
                self.verify()
            for file in self.root.rglob("*"):
                if file.is_file():
                    self.assertNotIn(marker.encode(),file.read_bytes(),file)
        self.engine.structured = original
        self.verify()
        self.assertEqual(self.search.search.call_count,3)

    def test_selection(self):
        facts = {k:fact(k) for k in "abcdef"}
        facts["a"]["importance"] = 5
        facts["b"]["conflicts"] = ["c"]
        facts["c"]["conflicts"] = ["b"]
        rows = dict(concepts=[screen(k, ["critico"] if k in "ae" else []) for k in facts])
        selected = select(facts, rows, ["a"], ["d"], False)
        self.assertEqual(set(selected), set("abcde"))
        self.assertEqual(len(selected["a"]), 3)
        self.assertEqual(set(select(facts, rows, [], [], True)), set(facts))
        with self.assertRaises(Invalid):
            select(facts, rows, ["x"], [], False)

    def test_outcomes(self):
        source = dict(id="e", decision="accepted")
        for outcome in ("supported","contradicted","partially_supported","inconclusive","not_verified"):
            row = judgment("a", [] if outcome == "not_verified" else ["e"], outcome)
            if outcome == "inconclusive":
                row["positions"] = [dict(view=v, references=["e"]) for v in ("x","y")]
            data = dict(sources=[source], judgments=[row])
            validate_review(data, ["a"], ["e"])
            row["references"] = ["missing"]
            with self.assertRaises(Invalid):
                validate_review(data, ["a"], ["e"])
        for decision in ("rejected","uncertain"):
            source["decision"] = decision
            with self.assertRaises(Invalid):
                validate_review(dict(sources=[source], judgments=[judgment("a", ["e"])]), ["a"], ["e"])

    def test_incomplete(self):
        with self.assertRaises(Invalid):
            validate_plan(dict(queries=[dict(query="measure",ids=["a"])]), self.gt, {})
        self.engine.structured = lambda *args: Generation('{"concepts":[]}')
        with self.assertRaises(Invalid):
            self.verify()
        self.assertFalse(self.search.calls)

    def test_changed_evidence_and_legacy(self):
        from worldbench.gt_science import VERSION, digest
        marker = "ARCHIVIO_STORICO_DA_NON_RIUSARE"
        old = dict(version=VERSION,provider=self.search.identity,query="measure")
        folder = self.root/"science"/"cache"/digest([VERSION,""])/"search"/digest(old)/"old"/"record"
        folder.mkdir(parents=True)
        publish(folder,old,dict(error="",results=[dict(url="https://example.org/doc",title="Old",
                                                       metadata={},text=marker)]))
        (folder.parent/"request.json").write_text(json.dumps(old))
        original = (folder/"complete.json").read_bytes()
        with self.assertRaises(Pause):
            self.verify(search_limit=1)
        self.assertEqual(self.search.calls,[])
        self.verify(stop_after="search",search_limit=2)
        first = read_json(max(self.root.glob("science/versions/*/search/*/history.json")))
        source_id = first["measure"]["hits"][0]["id"]
        self.search.search = Mock(return_value=dict(error="",results=[dict(
            url="https://example.org/measure",text="SYNTHETIC_UPDATED_TEXT",title="Manuale",metadata={})]))
        original_call = self.engine.structured
        def check(prompt,schema,pdf):
            self.assertNotIn(marker,prompt)
            if "judgments" in schema["properties"]:
                self.assertNotIn(source_id,prompt)
                self.assertIn("SYNTHETIC_UPDATED_TEXT",prompt)
            return original_call(prompt,schema,pdf)
        self.engine.structured = check
        value = read_json(self.verify(search_limit=3))["value"]
        self.assertNotIn(source_id,value["outcomes"]["a"]["references"])
        self.verify(search_limit=0)
        self.search.search.assert_called_once()
        self.assertEqual(original,(folder/"complete.json").read_bytes())
        for f in self.root.rglob("*.json"):
            if not f.is_relative_to(folder):
                self.assertNotIn(marker.encode(),f.read_bytes())
                self.assertNotIn(b"SYNTHETIC_UPDATED_TEXT",f.read_bytes())

    def test_private_cache(self):
        before = self.path.read_bytes()
        result = read_json(self.verify())["value"]
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(result["preliminary"], read_json(self.path)["value"])
        self.assertEqual(len(result["evidence"]), 1)
        self.assertEqual(result["outcomes"]["a"]["references"], result["outcomes"]["b"]["references"])
        self.assertEqual(result["outcomes"]["c"]["outcome"], "not_verified")
        self.assertEqual(result["queries"]["measure"]["hits"][-1]["decision"], "rejected")
        self.assertEqual(len(list(self.root.iterdir())), 2)
        self.path = self.prepare("other")
        self.verify(search_limit=0)
        self.assertEqual(len(self.engine.calls), 3)
        self.assertEqual(self.monitor.reserve.call_count, 3)
        self.verify(refresh="second")
        self.assertEqual(self.search.calls, ["measure","measure"])

    def test_integrity_and_recovery(self):
        self.verify()
        cache = self.root/"science"/"cache"
        marker, = cache.glob("*/search/*/*/record/sha256")
        marker.write_text("invalid")
        with self.assertRaises(Pause):
            self.verify(search_limit=1)
        self.verify(search_limit=2)
        self.assertEqual(self.search.calls, ["measure", "measure"])
        self.assertEqual(marker.read_text(), "invalid")
        (self.path.parent/"sha256").write_text("invalid")
        with self.assertRaises(Invalid):
            self.verify()
        self.assertEqual(len(self.engine.calls), 3)

    def test_resume(self):
        self.engine.more = True
        with self.assertRaises(Pause):
            self.verify(search_limit=1)
        self.assertFalse(list((self.root/"science"/"versions").glob("*/complete.json")))
        with self.assertRaises(Pause):
            self.verify(search_limit=2)
        # Anche il recupero parziale del ciclo 2 ha consumato uno slot.
        with self.assertRaises(Pause):
            self.verify(search_limit=3)
        result = read_json(self.verify(search_limit=5))["value"]
        self.assertEqual(self.search.calls, ["measure","context","measure","measure","context"])
        self.assertEqual(len(self.engine.calls), 5)
        self.assertEqual(len(result["evidence"]), 2)

    def test_error_and_empty(self):
        self.search.search = Mock(side_effect=[dict(error="offline", results=[]),dict(error="",results=[])])
        with self.assertRaises(Pause):
            self.verify()
        with self.assertRaises(Pause):
            self.verify(search_limit=1)
        result = read_json(self.verify(search_limit=2))["value"]
        self.assertEqual(result["outcomes"]["a"]["outcome"], "not_verified")
        self.assertEqual(self.search.search.call_count, 2)


class Production(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        from worldbench.gt_langsearch import ScientificSearch, configuration
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        with patch.dict("os.environ", {}, clear=True):
            cfg = configuration(self.root/"missing")
        cfg.update(API_KEY="offline-secret", REQUESTS="4", TOKENS="80000",
                   SCENARIO_REQUESTS="3", SCENARIO_TOKENS="60000")
        self.provider = ScientificSearch(self.root/"search",cfg,"sample",send=True,retention=True)
        http = patch("worldbench.langsearch.http.client.HTTPSConnection")
        self.addCleanup(http.stop)
        self.conn = http.start().return_value
        self.response = self.conn.getresponse.return_value
        self.response.status = 200
        self.response.getheader.return_value = None
        self.response.read.return_value = json.dumps(dict(data=dict(webPages=dict(value=[
            dict(name="A",url="https://example.org",text="source")])),usage=dict(total_tokens=9))).encode()
        sleep = patch("worldbench.langsearch.time.sleep")
        self.addCleanup(sleep.stop)
        self.sleep = sleep.start()

    def test_limits(self):
        self.assertEqual(self.provider.identity["contents"],dict(text=dict(maxCharacters=3000)))
        self.assertEqual(self.provider.identity["count"],5)
        self.conn.getresponse.side_effect = OSError()
        with self.assertRaises(Pause):
            self.provider.search("measure")
        self.assertEqual(self.conn.request.call_count,3)
        self.assertEqual([x.args[0] for x in self.sleep.call_args_list if x.args[0]>=30],[30,60])
        self.conn.getresponse.side_effect = None
        with self.assertRaises(Pause):
            self.provider.search("measure")
        from worldbench.gt_protocol import digest
        self.provider.scenario = digest("other")
        self.provider.cfg["TOKENS"]="79999"
        with self.assertRaises(Pause):
            self.provider.search("measure")
        self.provider.cfg["TOKENS"]="80000"
        self.provider.search("measure")
        with self.assertRaises(Pause):
            self.provider.search("more")
        self.assertEqual(self.conn.request.call_count,4)

    def test_pause(self):
        self.response.status = 429
        self.response.read.return_value = b'{"message":"daily quota"}'
        with self.assertRaises(Pause):
            self.provider.search("measure")
        self.conn.request.assert_called_once()

    def test_access(self):
        self.provider.retention = False
        with self.assertRaises(PermissionError):
            self.provider.search("measure")
        self.conn.request.assert_not_called()
        self.provider.retention = True
        self.response.status = 401
        with self.assertRaises(PermissionError):
            self.provider.search("measure")
        self.conn.request.assert_called_once()

    def test_server(self):
        self.response.status = 503
        self.response.getheader.return_value = "121"
        with self.assertRaises(Pause):
            self.provider.search("measure")
        self.conn.request.assert_called_once()

    def test_pipeline(self):
        folder = self.root/"runs"/"version"
        folder.mkdir(parents=True)
        raw = dict(scientific_check="not_performed", scenario="sample", concepts=[fact("a",5)],
                   expected=["private"])
        publish(folder,{},raw)
        path = folder/"complete.json"
        original = path.read_bytes()
        engine = Engine()
        def verify():
            return verify_science(path,gemini=engine,config=GeminiConfig(), monitor=Mock(),search=self.provider)
        self.provider.to_gemini = True
        self.provider.public_queries = set()
        with self.assertRaises(Pause):
            verify()
        self.conn.request.assert_not_called()
        self.provider.public_queries.add("measure")
        result = read_json(verify())["value"]
        self.assertEqual(result["preliminary"],raw)
        self.assertEqual(path.read_bytes(),original)
        self.assertNotIn("private",self.conn.request.call_args.args[2].decode())
        self.provider.cfg["REQUESTS"]="0"
        verify()
        self.conn.request.assert_called_once()
        self.assertFalse((self.root/"public").exists())

    def test_cli_offline(self):
        from unittest.mock import patch
        from io import StringIO
        from worldbench.config import Settings
        from worldbench.gt_science_diagnostic import main
        folder = self.root/"ground_truth"/"runs"/"test"
        folder.mkdir(parents=True)
        publish(folder,{},dict(scientific_check="not_performed", scenario="s", concepts=[fact("a",5)]))
        path = folder/"complete.json"
        with patch("worldbench.gt_science_diagnostic.load_settings",return_value=Settings(data_root=self.root)), patch(
                "worldbench.gt_langsearch.configuration",return_value=self.provider.cfg), patch(
                "sys.argv",["diag","quote",str(path),"--stage","screen","--general","2","80000",
                            "--scenario","1","40000"]), patch("sys.stdout",new_callable=StringIO) as stdout:
            main()
            output = json.loads(stdout.getvalue())
            self.assertEqual(output["work"]["stage"],"screen")
            self.assertGreater(output["work"]["largest"],32768)
            self.assertFalse(output["next_fits"])
            self.assertFalse((folder.parents[1]/"permissions").exists())
            self.assertFalse((folder.parents[1]/"ledger").exists())
            self.conn.request.assert_not_called()

    def test_entry(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        from worldbench.gt_langsearch import verify_preliminary
        from worldbench.config import Settings
        folder = self.root/"ground_truth"/"runs"/"pre"
        folder.mkdir(parents=True)
        publish(folder,{},dict(scientific_check="not_performed", scenario="s", concepts=[fact("a",5)]))
        path = folder/"complete.json"
        from worldbench.gt_batches import Monitor, Limits
        from worldbench.gt_langsearch import science_budget
        from worldbench.gt_budget import usage
        limits = Limits(requests=10,tokens=400000,rpm=10)
        monitor = Monitor(folder.parents[1],folder,limits)
        params = dict(monitor=monitor,send=True,public_queries=["measure"])
        config = Settings(data_root=self.root)
        with self.assertRaises(PermissionError):
            verify_preliminary(path,config,**params)
        monitor.scenario = "s"
        monitor.grant = dict(requests=500,tokens=10000000)
        with self.assertRaises(PermissionError):
            verify_preliminary(path,config,**params)
        with patch("worldbench.gt_langsearch.GeminiProvider", return_value=Engine()), patch(
                "worldbench.gt_langsearch.ROOT",self.root/"search"), patch(
                "worldbench.gt_langsearch.configuration",return_value=self.provider.cfg):
            caps = dict(requests=1,tokens=40000)
            def quote(code=None):
                return science_budget(path,config,limits,approve=code,ceilings=caps,
                                      public_queries=["measure"])
            self.assertEqual(quote()["work"]["stage"],"screen")
            self.conn.request.assert_not_called()
            from worldbench.gt_science_diagnostic import status
            self.assertEqual(status(monitor.root,path,"s")["scenario"]["requests"],0)
            monitor.scenario = "another"
            with self.assertRaises(PermissionError):
                verify_preliminary(path,config,**params)
            monitor.scenario = "s"
            code = quote()["approval_code"]
            with self.assertRaises(ValueError):
                quote("wrong")
            quote(code)
            self.assertEqual(status(monitor.root,path,"s")["remaining"],caps)
            with self.assertRaises(ValueError):
                quote(code)
            monitor.limits = Limits(requests=11,tokens=400000,rpm=10)
            with self.assertRaises(PermissionError):
                verify_preliminary(path,config,**params)
            monitor.limits = limits
            stopped = verify_preliminary(path,config,stop_after="screen",**params)
            def state():
                log = read_json(max((monitor.root/"science"/"monitor").glob("*/usage.json")))
                return log["science_status"],log["partial"]
            self.assertEqual(read_json(stopped)["stage"],"screen")
            self.assertEqual(state(),("paused",False))
            with self.assertRaises(Pause):
                verify_preliminary(path,config,stop_after="queries",**params)
            self.assertEqual(state(),("suspended",True))
            caps.update(requests=3,tokens=120000)
            self.assertEqual(quote()["work"]["stage"],"queries")
            quote(quote()["approval_code"])
            verify_preliminary(path,config,stop_after="queries",**params)
            with self.assertRaises(PermissionError):
                verify_preliminary(path,config,stop_after="search",**params)
            self.conn.request.assert_not_called()
            with self.assertRaises(PermissionError):
                verify_preliminary(path,config,stop_after="assessment",transient=True,**params)
            self.conn.request.assert_not_called()
            verify_preliminary(path,config,stop_after="search",transient=True,**params)
            estimates = science_budget(path,config,limits,transient=True,to_gemini=True,
                                       public_queries=["measure"],stop_after="assessment")
            self.assertEqual(estimates["work"]["reacquisitions"],1)
            self.assertEqual(estimates["work"]["stage"],"assessment")
            self.assertEqual(estimates["work"]["requests"],1)
            self.conn.request.assert_called_once()
            with self.assertRaises(PermissionError):
                verify_preliminary(path,config,stop_after="assessment",**params)
            with self.assertRaises(PermissionError):
                verify_preliminary(path,config,transient=True,stop_after="assessment",**params)
            with self.assertRaises(Pause):
                verify_preliminary(path,config,transient=True,to_gemini=True,public_queries=[],
                                   monitor=monitor,send=True,stop_after="assessment")
            self.conn.request.assert_called_once()
            with self.assertRaises(Pause), patch("worldbench.gt_langsearch.configuration",
                    return_value=dict(self.provider.cfg,SCENARIO_REQUESTS="1")):
                verify_preliminary(path,config,transient=True,to_gemini=True,stop_after="assessment",**params)
            self.conn.request.assert_called_once()
            self.assertEqual(usage(monitor.root,"s")["requests"],2)
            result = verify_preliminary(path,config,transient=True,to_gemini=True,stop_after="assessment",**params)
            verify_preliminary(path,config,retention=True,**params)
            self.assertEqual(usage(monitor.root,"s")["requests"],3)
            self.assertEqual(len(list((monitor.root/"permissions"/"s").glob("*/grant.json"))),2)
            self.assertEqual(status(monitor.root,path,"s")["search_scenario"]["requests"],2)
            self.assertEqual(read_json(result)["value"]["status"],"completed")
            self.assertEqual(state(),("completed",False))
            self.assertEqual(self.conn.request.call_count,2)
