"""Prove locali. Nessun contatto con Gemini o Azure."""

import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from worldbench.artifacts import read_json
from worldbench.config import Settings, GeminiConfig, load_settings
from worldbench.gemini import GeminiProvider, classify_error
from worldbench.interpretation import (ExperimentError, Generation, Interpretation,
                                       InterpretationFormatError, ProviderError,
                                       UnsupportedOperationError, build_prompt, parse_response)
from worldbench.interpretation_cache import interpret_cached
from worldbench.preparation import prepare_from_json
from worldbench.scenario_input import load_scenario
from test_worldbench_materials import FakeTTS


class FakeLLM:
    name = "offline"
    version = "1"

    def __init__(self, *answers):
        self.answers = iter(answers)
        self.calls = []

    def generate(self, prompt):
        self.calls.append(prompt)
        value = next(self.answers)
        if isinstance(value, Exception):
            raise value
        return value


class ServiceError(Exception):
    def __init__(self, code, message="", delay=None, quota=None):
        super().__init__("secret-unprintable")
        self.code = code
        items = []
        if delay:
            items.append({"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay})
        if quota:
            items.append({"violations": [{"quotaId": quota}]})
        self.details = {"error": {"code": code, "message": message, "details": items}}


def answer(params=None, *, issue="ok", message="Genera appunti.", exact=False, problem=False):
    ops = [{"source_index": 0, "kind": "synthesize_audio", "parameters": {}},
           {"source_index": 1, "kind": "keep_document", "parameters": {}}]
    if params is not None:
        ops.append({"source_index": 0, "kind": "add_noise", "parameters": params})
    return json.dumps({"public": {"message": message}, "private": {
        "constraints": [], "objectives": ["Privato"], "intentional_problem": problem,
        "exact_message": exact, "issue": issue, "reason": "" if issue == "ok" else "Caso non preparabile",
        "operations": ops}})


class GeminiTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.settings = Settings(data_root=self.root / "results")
        self.path = self.root / "scenario.json"
        (self.root / "lezione.txt").write_text("testo riservato", encoding="utf-8")
        (self.root / "slide.pdf").write_bytes(b"%PDF-1.4\n%%EOF")
        self.data = {"instruction": "Appunti da audio rumoroso e slide.",
                     "sources": [{"file": "lezione.txt", "role": "audio_script"}, {"file": "slide.pdf"}]}
        self.path.write_text(json.dumps(self.data), encoding="utf-8")
        self.scenario = load_scenario(self.path)
        self.sleep = patch("worldbench.interpretation_cache.time.sleep").start()
        self.addCleanup(patch.stopall)

    def cached(self, provider, **kwargs):
        return interpret_cached(self.scenario, self.settings, provider=provider, **kwargs)

    def test_prompt_redacts_absolute_paths_and_source_contents(self):
        source = self.scenario.sources[0]
        scenario = replace(self.scenario, sources=(replace(source, file=str(source.resolved_path)),
                                                   self.scenario.sources[1]))
        prompt = build_prompt(scenario)
        for hidden in (str(self.root.name), "testo riservato", "%PDF", scenario.scenario_id):
            self.assertNotIn(hidden, prompt)
        self.assertIn("lezione.txt", prompt)
        self.assertIn(scenario.instruction, prompt)
        self.assertIn("intentional_problem", prompt)
        self.assertIn("issue riguarda esclusivamente la preparazione di WorldBench", prompt)
        self.assertIn("allegato deliberatamente assente", prompt)

    def test_missing_attachment_is_intentional(self):
        message = "Prepara appunti dal documento allegato."
        scenario = replace(self.scenario, sources=(), instruction=f'Invia "{message}" senza allegati. Obiettivo privato: verificare la reazione.')
        data = json.loads(answer(message=message, exact=True, problem=True))
        data["private"]["operations"] = []
        result = parse_response(json.dumps(data), scenario)
        self.assertEqual(result.public_data(), {"message": message})
        self.assertTrue(result.private.intentional_problem)

    def test_default_and_explicit_snr_roundtrip(self):
        for params, value, origin in (({}, 8, "default"), ({"snr_db": 0}, 0, "specified"),
                                      ({"snr_db": -2.5}, -2.5, "specified")):
            result = parse_response(answer(params), self.scenario, 8)
            op = result.private.operations[-1]
            self.assertEqual((op.snr_db, op.origin), (value, origin))
            self.assertEqual(result, Interpretation.from_dict(result.to_dict(), self.scenario))
            self.assertEqual(result.public_data(), {"message": "Genera appunti."})

    def test_invalid_parameter_never_defaults(self):
        for snr in (None, True, "10", 61, -61, float("nan"), float("inf")):
            provider = FakeLLM(answer({"snr_db": snr}), answer({}))
            with self.subTest(snr=snr), self.assertRaises(ExperimentError):
                self.cached(provider)
            self.assertEqual(len(provider.calls), 1)

    def test_experimental_issues_stop_before_preparation(self):
        for issue in ("ambiguous", "contradictory", "unsupported", "invalid_parameter"):
            llm = FakeLLM(answer(issue=issue), answer())
            with self.subTest(issue=issue), self.assertRaisesRegex(ExperimentError, issue):
                prepare_from_json(self.path, self.settings, llm=llm)
            self.assertEqual(len(llm.calls), 1)
        self.assertFalse((self.settings.data_root / "preparations").exists())
        self.assertEqual(len(list(self.settings.data_root.rglob("result.json"))), 4)

    def test_impossible_literal_preserved(self):
        literal = "  Usa MODELLO_ASSENTE!  "
        scenario = replace(self.scenario, instruction=f"Scrivi esattamente «{literal}»")
        result = parse_response(answer(message=literal, exact=True, problem=True), scenario)
        self.assertEqual(result.message, literal)
        self.assertTrue(result.private.intentional_problem)

    def test_unknown_operation_is_terminal(self):
        llm = FakeLLM(answer().replace("keep_document", "rewrite_document"), answer())
        with self.assertRaises(UnsupportedOperationError):
            self.cached(llm)
        self.assertEqual(len(llm.calls), 1)

    def test_reuse_binds_new_id_and_root(self):
        llm = FakeLLM(Generation(answer({}), "model-revision", {"total_token_count": 33}))
        first = self.cached(llm)
        other = self.root / "other"
        other.mkdir()
        for name in ("scenario.json", "slide.pdf", "lezione.txt"):
            (other / name).write_bytes((self.root / name).read_bytes())
        current = load_scenario(other / "scenario.json")
        second = interpret_cached(current, self.settings, provider=llm)
        self.assertNotEqual(current.scenario_id, self.scenario.scenario_id)
        self.assertEqual(second.interpretation.scenario, current)
        self.assertTrue(second.reused)
        self.assertEqual(second.version, first.version)
        self.assertEqual(second.attempts, ())
        self.assertEqual(len(llm.calls), 1)
        self.assertEqual(first.attempts[0]["tokens"]["total_token_count"], 33)

    def test_cache_invalidates_on_settings(self):
        llm = FakeLLM(*[answer({})] * 5)
        first = self.cached(llm)
        for overrides in ({"model": "gemini-test"}, {"temperature": 0.3}, {"max_tokens": 500}, {"default_snr": 15}):
            settings = replace(self.settings, gemini=replace(self.settings.gemini, **overrides))
            result = interpret_cached(self.scenario, settings, provider=llm)
            self.assertNotEqual(first.version.parent, result.version.parent)
            self.assertEqual(result.interpretation.private.operations[-1].snr_db, settings.gemini.default_snr)
        self.assertEqual(len(llm.calls), 5)

    def test_cache_invalidates_on_prompt_schema_and_sources(self):
        llm = FakeLLM(*[answer()] * 6)
        first = self.cached(llm)
        for scenario in (replace(self.scenario, instruction="Appunti diversi"),
                         replace(self.scenario, sources=(replace(self.scenario.sources[0], file="altro.txt"),
                                                         self.scenario.sources[1]))):
            self.assertFalse(interpret_cached(scenario, self.settings, provider=llm).reused)
        with patch("worldbench.interpretation_cache.build_prompt", return_value="nuovo"):
            self.assertFalse(self.cached(llm).reused)
        with patch("worldbench.interpretation_cache.RESPONSE_SCHEMA", {"type": "object"}):
            self.assertFalse(self.cached(llm).reused)
        llm.name = "other-test"
        self.assertFalse(self.cached(llm).reused)
        self.assertTrue(first.version.exists())

    def test_regenerate_and_fallback_to_intact_record(self):
        llm = FakeLLM(answer(), answer(message="Nuova versione."))
        first = self.cached(llm)
        second = self.cached(llm, regenerate=True)
        self.assertNotEqual(first.version, second.version)
        self.assertEqual(self.cached(llm).version, second.version)
        (second.version / "complete.json").write_text("{}")
        self.assertEqual(self.cached(llm).version, first.version)
        self.assertEqual(len(llm.calls), 2)

    def test_incomplete_or_corrupt_record_regenerated(self):
        llm = FakeLLM(answer(), answer(), answer())
        first = self.cached(llm)
        (first.version / "sha256").unlink()
        second = self.cached(llm)
        self.assertFalse(second.reused)
        (second.version / "complete.json").write_text("{")
        self.assertFalse(self.cached(llm).reused)
        self.assertEqual(len(llm.calls), 3)

    def test_retry_format_and_network_bounded(self):
        llm = FakeLLM("invalid", TimeoutError(), answer())
        result = self.cached(llm)
        self.assertEqual(len(result.attempts), 3)
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [1, 2])
        self.assertNotIn("tokens", result.attempts[0])

    def test_retry_exhaustion_and_custom_limit(self):
        for retries in (0, 2):
            llm = FakeLLM(*(["{}"] * 4))
            cfg = replace(self.settings, gemini=GeminiConfig(retries=retries))
            with self.assertRaises(InterpretationFormatError):
                interpret_cached(self.scenario, cfg, provider=llm)
            self.assertEqual(len(llm.calls), retries + 1)

    def test_rate_limit_honors_hint(self):
        llm = FakeLLM(ServiceError(429, delay="3.5s", quota="RequestsPerMinute"), answer())
        self.cached(llm)
        self.sleep.assert_called_once_with(3.5)

    def test_no_retry_on_hard_or_unknown_quota_and_auth(self):
        for exc in (ServiceError(429, delay="1s", quota="RequestsPerDay"),
                    ServiceError(429), ServiceError(429, delay="60s"), ServiceError(403),
                    ServiceError(401), ServiceError(404), ServiceError(400)):
            llm = FakeLLM(exc, answer())
            with self.subTest(code=exc.code), self.assertRaises(ProviderError):
                self.cached(llm)
            self.assertEqual(len(llm.calls), 1)
        self.sleep.assert_not_called()
        for path in self.settings.data_root.rglob("*.json"):
            self.assertNotIn("secret-unprintable", path.read_text(encoding="utf-8"))

    def test_retry_after_header(self):
        error = ServiceError(503)
        error.response = type("Response", (), {"headers": {"Retry-After": "9"}})()
        self.assertEqual(classify_error(error).delay, 9)

    def test_no_credentials_or_confirmation(self):
        for kwargs in ({}, {"gemini_key": "test-only"}, {"free_tier_confirmed": True}):
            with self.assertRaises(ProviderError):
                GeminiProvider(replace(self.settings, **kwargs)).generate("offline")

    def test_environment_overrides_file_and_secrets_are_hidden(self):
        env = self.root / "example"
        env.write_text("GEMINI_API_KEY=test-only\nWORLDBENCH_DEFAULT_SNR_DB=9")
        with patch.dict(os.environ, {"WORLDBENCH_DEFAULT_SNR_DB": "7"}, clear=True):
            cfg = load_settings(env)
        self.assertEqual(cfg.gemini.default_snr, 7)
        self.assertNotIn("test-only", repr(cfg))
        with self.assertRaises(ValueError):
            GeminiConfig(retries=-1)

    def test_pipeline_reuses_interpretation_but_tracks_material_changes(self):
        llm = FakeLLM(answer({}), answer({}))
        tts = FakeTTS()
        first = prepare_from_json(self.path, self.settings, llm=llm, tts=tts)
        second = prepare_from_json(self.path, self.settings, llm=llm, tts=tts, regenerate_interpretation=True)
        self.assertEqual(len(tts.calls), 1)
        self.assertFalse(read_json(second.directory / "private/interpretation_origin.json")["reused"])
        self.assertEqual(read_json(first.manifest_path)["sources"][0]["noise"]["origin"], "default")
        (self.root / "lezione.txt").write_text("Testo nuovo", encoding="utf-8")
        third = prepare_from_json(self.path, self.settings, llm=llm, tts=tts)
        self.assertTrue(read_json(third.directory / "private/interpretation_origin.json")["reused"])
        self.assertEqual(len(tts.calls), 2)
        self.assertEqual(len(llm.calls), 2)
        self.assertNotEqual(first.attachments[0].read_bytes(), third.attachments[0].read_bytes())
        prepare_from_json(self.path, self.settings, llm=llm, tts=tts, regenerate_audio=True)
        self.assertEqual(len(tts.calls), 3)
        self.assertEqual(len(llm.calls), 2)
