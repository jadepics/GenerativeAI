import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from worldbench.config import Settings
from worldbench.gt_protocol import Session, obj
from worldbench.gt_batches import Monitor, Limits, Pause
from worldbench.gt_budget import usage
from worldbench.interpretation import ProviderError


class BackoffTests(unittest.TestCase):
    def run_case(self, hint, waits, requests=4):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = root/"run"
            run.mkdir()
            provider = Mock()
            provider.structured.side_effect = ProviderError("temporaneo", transient=True, delay=hint, code=503)
            session = Session(root/"cache",provider,Settings().gemini,2)
            session.monitor = Monitor(root,run,Limits(requests=requests))
            with patch("worldbench.gt_protocol.time.sleep") as nap, self.assertRaises(Pause):
                session.ask("review_units","test",obj(),None,lambda d:None)
            self.assertEqual([x.args[0] for x in nap.call_args_list], waits)
            spent = usage(root)
            self.assertEqual(spent["requests"],provider.structured.call_count)
            self.assertEqual(spent["unknown"],min(3,requests,len(waits)+1))
            self.assertEqual(spent["held"],session.monitor.reserve_tokens*spent["unknown"])
            self.assertEqual(len(list(root.rglob("wait_*.json"))),len(waits))

    def test_waits(self):
        self.run_case(None,[30,60])
        self.run_case(90,[90,90])
        self.run_case(120,[120,120])
        self.run_case(121,[])
        self.run_case(None,[30],1)

    def test_provider_hints(self):
        from worldbench.gemini import _retry_delay
        exc = Mock()
        exc.response.headers = {"Retry-After":"38"}
        info = dict(details=[{"@type":"google.rpc.RetryInfo","retryDelay":"75s"}])
        self.run_case(_retry_delay(exc, info),[75,75])
        exc.response.headers = {"Retry-After":"121"}
        self.run_case(_retry_delay(exc, info),[])

    def test_policy_does_not_change_checkpoint(self):
        from worldbench.gt_protocol import digest
        from worldbench.artifacts import read_json
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            provider = Mock()
            provider.structured.return_value = Mock(text="{}", tokens={}, model_version="fake")
            session = Session(root,provider,Settings().gemini,2)
            session.ask("units","prompt",obj(),None,lambda d:None)
            data = next(root.glob("*/complete.json"))
            snapshot = data.read_bytes()
            with patch("worldbench.gt_protocol.GT_BACKOFF",(10,20)):
                self.assertEqual(session.ask("units","prompt",obj(),None,lambda d:None),{})
            self.assertEqual(data.read_bytes(),snapshot)
            self.assertEqual(provider.structured.call_count,1)
            self.assertEqual(read_json(next(root.rglob("backoff.json")))["maximum"],120)

    def test_private_provider_diagnostics(self):
        import json
        import sys
        from dataclasses import replace
        from worldbench.gemini import GeminiProvider, SDK_VERSION
        settings = Settings(gemini_key="fake-secret",free_tier_confirmed=True,
                            gemini=replace(Settings().gemini,retries=0,timeout_ms=45678))
        from unittest.mock import MagicMock
        sdk = MagicMock()
        sdk.__version__ = SDK_VERSION
        exc = Exception("private body fake-secret")
        exc.code = 503
        exc.details = {"error":{"status":"UNAVAILABLE","message":"The model is overloaded. fake-secret",
                       "details":[{"@type":"type.googleapis.com/google.rpc.RetryInfo","retryDelay":"80s"}]}}
        exc.response = Mock(headers={"Authorization":"Bearer fake-secret","Retry-After":"45",
                                     "x-request-id":"req-1234abcd"})
        client = sdk.Client.return_value.__enter__.return_value
        client.models.generate_content.side_effect = exc
        with TemporaryDirectory() as tmp, patch.dict(sys.modules,{"google":Mock(genai=sdk),"google.genai":sdk}):
            root = Path(tmp)
            session = Session(root/"cache",GeminiProvider(settings),settings.gemini,0)
            session.monitor = Monitor(root,root,Limits())
            with self.assertRaises(ProviderError) as caught:
                session.ask("queries","synthetic",obj(),None,lambda data:None)
            self.assertEqual(caught.exception.delay,80)
            for pattern in ("attempt_1.json","result.json"):
                file, = root.rglob(pattern)
                row = json.loads(file.read_text())
                self.assertEqual(row["http_code"],503)
                self.assertEqual(row["timeout_ms"],45678)
                self.assertEqual(row["provider_status"],"UNAVAILABLE")
                self.assertEqual(row["provider_message"],"The model is overloaded")
                self.assertEqual(row["request_id"],"req-1234abcd")
                self.assertEqual(row["retry_after"],"45")
                self.assertIsNone(row["retry_seconds"])
            for file in root.rglob("*.json"):
                self.assertNotIn("fake-secret",file.read_text())
                self.assertNotIn("Authorization",file.read_text())
            client.models.generate_content.assert_called_once()

    def test_unsafe_fields(self):
        from worldbench.gemini import classify_error
        exc = Exception("do not log")
        exc.code = 503
        exc.details = dict(error=dict(message="private prompt and password", requestId="Bearer token"))
        exc.response = Mock(headers={"Retry-After":"secret","Authorization":"secret"})
        self.assertEqual(classify_error(exc).diagnostics,{})
        exc.response.headers = {"retry-after":"Fri, 01 Jan 2027 00:00:00 GMT"}
        self.assertIn("retry_after", classify_error(exc).diagnostics)
        self.assertEqual(classify_error(TimeoutError()).diagnostics,{})
