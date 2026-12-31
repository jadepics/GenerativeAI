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
        result = read_json(self.verify(search_limit=2))["value"]
        self.assertEqual(self.search.calls, ["measure","context"])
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

    def test_entry(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        from worldbench.gt_langsearch import verify_preliminary
        from worldbench.config import Settings
        folder = self.root/"ground_truth"/"runs"/"pre"
        folder.mkdir(parents=True)
        publish(folder,{},dict(scientific_check="not_performed", scenario="s", concepts=[fact("a",5)]))
        path = folder/"complete.json"
        monitor = SimpleNamespace(root=folder.parents[1],scenario=None,record=Mock(),reserve=Mock())
        params = dict(monitor=monitor,send=True,public_queries=["measure"])
        config = Settings(data_root=self.root)
        with self.assertRaises(PermissionError):
            verify_preliminary(path,config,**params)
        with patch("worldbench.gt_langsearch.GeminiProvider", return_value=Engine()), patch(
                "worldbench.gt_langsearch.ROOT",self.root/"search"), patch(
                "worldbench.gt_langsearch.configuration",return_value=self.provider.cfg):
            result = verify_preliminary(path,config,retention=True,**params)
            self.assertEqual(read_json(result)["value"]["status"],"completed")
            self.conn.request.assert_called_once()
