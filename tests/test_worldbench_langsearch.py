import json
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

from worldbench.langsearch_diagnostic import LangSearch, settings, report, validate_results, quota, main


class Diagnostic(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = self.root/".env"
        self.env.write_text("LANGSEARCH_COUNT=3")
        with patch.dict("os.environ",{},clear=True):
            self.cfg = settings(self.env)
        self.cfg.update(API_KEY="synthetic-secret", REQUESTS="3", TOKENS="90000")
        conn = patch("worldbench.langsearch.http.client.HTTPSConnection")
        self.addCleanup(conn.stop)
        self.conn = conn.start().return_value
        self.response = self.conn.getresponse.return_value
        self.response.status = 200
        self.response.getheader.return_value = None
        self.hit = dict(url="https://example.org",name="A",snippet="abstract")
        self.body = dict(data=dict(webPages=dict(value=[self.hit])),usage=dict(input_tokens=3,output_tokens=7))

    def call(self):
        self.response.read.return_value = json.dumps(self.body).encode()
        return LangSearch(self.root,self.cfg,send=True,retention=True).search("test")

    def test_modes(self):
        self.assertEqual(self.cfg["COUNT"],"3")
        for mode in ["snippet","text","highlights","both"]:
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                self.root = Path(tmp)
                self.cfg["MODE"] = mode
                self.hit.update(text="page",highlights=["excerpt"])
                result = self.call()
                validate_results(result)
                args = self.conn.request.call_args.args
                self.assertEqual(args[3]["Authorization"],"Bearer synthetic-secret")
                contents = json.loads(args[2]).get("contents",{})
                self.assertEqual("text" in contents, mode in ("both","text"))
                self.assertEqual("highlights" in contents, mode in ("both","highlights"))
                self.assertEqual(report(self.root)["tokens"],10)
                for path in self.root.rglob("*.json"):
                    self.assertNotIn("synthetic-secret",path.read_text())

    def test_block(self):
        with self.assertRaises(PermissionError):
            LangSearch(self.root,self.cfg).search("test")
        for field,value in [("COUNT","51"),("RPS","6"),("MODE","invalid")]:
            with self.assertRaises(ValueError):
                LangSearch(self.root,dict(self.cfg,**{field:value}))
        self.conn.request.assert_not_called()

    def test_failures(self):
        self.response.status = 401
        self.assertEqual(self.call()["error"],"auth")
        self.response.status = 200
        self.conn.getresponse.side_effect = [TimeoutError(),OSError()]
        self.assertEqual(self.call()["error"],"timeout")
        self.assertEqual(self.call()["error"],"network")
        self.assertEqual(report(self.root)["unknown"],3)
        with self.assertRaises(RuntimeError):
            self.call()

    def test_empty(self):
        self.body.pop("usage")
        self.body["data"]["webPages"]["value"] = []
        self.assertEqual(self.call(),dict(error="",results=[]))
        self.body = {}
        self.assertEqual(self.call()["error"],"structure")
        self.body["data"] = set()
        self.response.read.return_value = b"!"
        self.assertEqual(LangSearch(self.root,self.cfg,send=True,retention=True).search("test")["error"],"json")

    @patch("worldbench.langsearch.time.sleep")
    def test_limits(self,sleep):
        self.cfg["TPM"]="20005"
        self.call()
        self.call()
        self.assertGreater(sleep.call_args.args[0],58)
        self.cfg["TOKENS"]="20019"
        with self.assertRaises(RuntimeError):
            self.call()
        self.assertIsNone(quota(100,1,2,1))

    def test_resume(self):
        with patch("worldbench.langsearch_diagnostic.ROOT",self.root/"private"), patch(
                "worldbench.langsearch_diagnostic.settings",return_value=self.cfg), patch(
                "sys.argv",["test","connect","--send","--rights-confirmed"]), patch("builtins.print"):
            self.response.read.return_value = json.dumps(self.body).encode()
            main()
            main()
        self.conn.request.assert_called_once()

    def test_rate_pause(self):
        self.response.status = 429
        self.response.getheader.return_value = "60"
        self.body = dict(code="429",log_id="sample",message="limit")
        self.assertEqual(self.call()["error"],"rate_or_quota")
        with self.assertRaises(RuntimeError):
            self.call()
        self.conn.request.assert_called_once()

    @patch("worldbench.langsearch.time.sleep")
    def test_spacing(self,sleep):
        self.cfg["RPS"]="1"
        with patch("worldbench.langsearch.time.time",return_value=100):
            self.call()
            self.call()
        sleep.assert_called_once_with(1)

    def test_ordinary_selective_cache(self):
        marker = "DO_NOT_ARCHIVE_BODY_450000"
        self.hit.update(text=marker,highlights=[marker],unknown=dict(nested=marker),
                        datePublished="2026-12-31")
        self.body["log_id"] = marker + " body"
        with patch("worldbench.langsearch_diagnostic.ROOT",self.root/"private"), patch(
                "worldbench.langsearch_diagnostic.settings",return_value=self.cfg), patch(
                "sys.argv",["test","repeat","--send","--rights-confirmed"]), patch("builtins.print"):
            self.response.read.return_value = json.dumps(self.body).encode()
            main()
            main()
        self.conn.request.assert_called_once()
        for f in self.root.rglob("*.json"):
            self.assertNotIn(marker.encode(),f.read_bytes(),f)
        cache, = self.root.glob("private/*/cache/*/complete.json")
        self.assertEqual(json.loads(cache.read_text())["value"]["results"][0]["metadata"]["datePublished"],
                         "2026-12-31")

    def test_comparison(self):
        from worldbench.langsearch_diagnostic import compare
        from worldbench.langsearch import parse
        first = parse(self.body)
        self.hit["snippet"]=""
        second = parse(self.body)
        self.assertEqual(compare(first,second)["availability"],1)
        self.assertEqual(compare(first,second)["changed"],1)

    def test_quota(self):
        self.response.status = 429
        self.body = dict(message="Daily limit")
        self.assertEqual(self.call()["error"],"quota")
        low,high = quota(100,1,4,1)
        self.assertEqual((low,high),(2500,5000))

    def test_manual_network(self):
        with patch("worldbench.langsearch_diagnostic.ROOT",self.root/"private"), patch(
                "worldbench.langsearch_diagnostic.settings",side_effect=lambda p:self.cfg.copy()), patch.dict(
                "os.environ",LANGSEARCH_REQUESTS="2",LANGSEARCH_TOKENS="40000"), patch(
                "sys.argv",["test","connect","--experimental","--send","--retry-network"]) as args, patch("builtins.print"):
            with self.assertRaises(SystemExit):
                main()
            args.pop()
            self.conn.getresponse.side_effect = OSError()
            with self.assertRaises(SystemExit):
                main()
            with self.assertRaises(SystemExit):
                main()
            args.append("--retry-network")
            self.conn.getresponse.side_effect = None
            self.response.read.return_value = json.dumps(self.body).encode()
            with patch.dict("os.environ",LANGSEARCH_TOKENS="39999"), self.assertRaises(RuntimeError):
                main()
            main()
            with self.assertRaises(RuntimeError):
                main()
            self.assertEqual(self.conn.request.call_count,2)
            self.assertEqual(len(list(self.root.rglob("end.json"))),2)
            self.assertFalse(list(self.root.rglob("complete.json")))

    def test_binary(self):
        with patch("worldbench.langsearch_diagnostic.ROOT",self.root/"private"), patch(
                "worldbench.langsearch_diagnostic.settings",side_effect=lambda p:self.cfg.copy()), patch.dict(
                "os.environ",LANGSEARCH_REQUESTS="3",LANGSEARCH_TOKENS="40559"), patch(
                "sys.argv",["test","connect","--experimental","--send"]) as args, patch("builtins.print"):
            self.conn.getresponse.side_effect = OSError()
            with self.assertRaises(SystemExit):
                main()
            self.conn.getresponse.side_effect = None
            self.body["usage"] = dict(input_tokens=8,output_tokens=551)
            self.response.read.return_value = json.dumps(self.body).encode()
            args.append("--retry-network")
            main()
            args.pop()
            args[1]="binary"
            self.hit["text"]="private-example"
            self.response.read.return_value = json.dumps(self.body).encode()
            with patch.dict("os.environ",LANGSEARCH_TOKENS="40558"), self.assertRaises(RuntimeError):
                main()
            main()
            payload = json.loads(self.conn.request.call_args.args[2])
            self.assertEqual(payload,dict(query="Binary search algorithm time complexity and prerequisites",
                             count=5,contents=dict(text=dict(maxCharacters=3000))))
            with self.assertRaises(SystemExit):
                main()
            self.assertEqual(self.conn.request.call_count,3)
            for path in self.root.rglob("*.json"):
                self.assertNotIn("private-example",path.read_text())
