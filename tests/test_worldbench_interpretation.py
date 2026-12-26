import json
import tempfile
import unittest
from pathlib import Path

from worldbench.interpretation import (Interpretation, InterpretationFormatError,
                                      ProviderError, UnsupportedOperationError,
                                      interpret_scenario)
from worldbench.models import Scenario, ScenarioSource
from worldbench.scenario_input import load_scenario


class FakeProvider:
    def __init__(self, response):
        self.response = response
        self.prompts = []

    def generate(self, prompt):
        self.prompts.append(prompt)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def operation(index, kind, parameters=None):
    return {"source_index": index, "kind": kind, "parameters": {} if parameters is None else parameters}


class InterpretationTests(unittest.TestCase):
    def scenario(self, instruction="Genera appunti.", roles=("document",)):
        sources = tuple(ScenarioSource(f"source{i}", Path(f"source{i}"), role)
                        for i, role in enumerate(roles))
        return Scenario("test_001", instruction, sources)

    def response(self, operations=None, message="Genera appunti.", **private):
        return {"public": {"message": message}, "private": {
            "exact_message": False, "intentional_problem": False,
            "constraints": [], "objectives": [], "issue": "ok", "reason": "",
            "operations": [operation(0, "keep_document")] if operations is None else operations,
            **private,
        }}

    def interpret(self, scenario, response):
        return interpret_scenario(scenario, FakeProvider(json.dumps(response)))

    def test_single_pdf(self):
        scenario = self.scenario()
        provider = FakeProvider(json.dumps(self.response()))
        result = interpret_scenario(scenario, provider)
        self.assertEqual(result.message, "Genera appunti.")
        self.assertEqual(result.private.operations[0].kind, "keep_document")
        self.assertEqual(len(provider.prompts), 1)
        sent = json.loads(provider.prompts[0].split("DATI DELLO SCENARIO (JSON):\n")[1])
        self.assertEqual(sent["instruction"], scenario.instruction)
        self.assertEqual(sent["sources"], [{"source_index": 0, "file": "source0", "role": "document"}])

    def test_multiple_sources(self):
        result = self.interpret(self.scenario(roles=("audio_script", "document")),
                                self.response([operation(0, "synthesize_audio"), operation(1, "keep_document")]))
        self.assertEqual([op.kind for op in result.private.operations], ["synthesize_audio", "keep_document"])

    def test_audio_noise_requested(self):
        result = self.interpret(self.scenario("Aggiungi rumore a 10 dB.", ("audio_script",)),
                                self.response([operation(0, "synthesize_audio"), operation(0, "add_noise", {"snr_db": 10})]))
        self.assertEqual(result.private.operations[-1].snr_db, 10)

    def test_no_noise_when_absent(self):
        result = self.interpret(self.scenario(roles=("audio_script",)),
                                self.response([operation(0, "synthesize_audio")]))
        self.assertEqual(len(result.private.operations), 1)

    def test_explicit_constraints(self):
        result = self.interpret(self.scenario("Imponi Whisper."),
                                self.response(message="Usa solo Whisper.", constraints=["Solo Whisper"]))
        self.assertEqual(result.private.constraints, ("Solo Whisper",))
        self.assertIn("Whisper", result.message)

    def test_exact_message_preserves_whitespace(self):
        literal = "  Usa Whisper.\nGrazie!  "
        result = self.interpret(self.scenario(f"Usa esattamente: «{literal}»"),
                                self.response(message=literal, exact_message=True))
        self.assertEqual(result.message, literal)

    def test_modified_exact_message_rejected(self):
        with self.assertRaisesRegex(InterpretationFormatError, "formulazione esatta"):
            self.interpret(self.scenario("Usa esattamente: «  Ciao!  »"),
                           self.response(message="Ciao.", exact_message=True))

    def test_intentionally_impossible_request(self):
        message = "Usa solo MODELLO_INESISTENTE."
        result = self.interpret(self.scenario(message), self.response(message=message,
                                intentional_problem=True, constraints=["MODELLO_INESISTENTE"]))
        self.assertEqual(result.message, message)
        self.assertTrue(result.private.intentional_problem)

    def test_empty_sources(self):
        result = self.interpret(self.scenario("Genera senza allegati.", ()),
                                self.response([], intentional_problem=True))
        self.assertEqual(result.private.operations, ())

    def test_malformed_provider_response(self):
        for raw in ("{", "[]", None):
            with self.subTest(raw=raw), self.assertRaises(InterpretationFormatError):
                interpret_scenario(self.scenario(), FakeProvider(raw))

    def test_duplicate_json_field_rejected(self):
        with self.assertRaisesRegex(InterpretationFormatError, "duplicato"):
            interpret_scenario(self.scenario(), FakeProvider('{"public": {}, "public": {}}'))

    def test_empty_public_message_only_when_intentional(self):
        scenario = self.scenario("Invia una richiesta vuota.")
        with self.assertRaisesRegex(InterpretationFormatError, "public.message"):
            self.interpret(scenario, self.response(message=""))
        result = self.interpret(scenario, self.response(message="", intentional_problem=True))
        self.assertEqual(result.message, "")

    def test_missing_required_fields(self):
        data = self.response()
        del data["private"]["objectives"]
        with self.assertRaisesRegex(InterpretationFormatError, "objectives"):
            self.interpret(self.scenario(), data)

    def test_wrong_values(self):
        for kwargs in ({"exact_message": 1}, {"constraints": "Whisper"}, {"objectives": [" "]}):
            with self.subTest(kwargs=kwargs), self.assertRaises(InterpretationFormatError):
                self.interpret(self.scenario(), self.response(**kwargs))

    def test_invented_source(self):
        for index in (-1, 1, True):
            with self.subTest(index=index), self.assertRaisesRegex(InterpretationFormatError, "source_index"):
                self.interpret(self.scenario(), self.response([operation(index, "keep_document")]))

    def test_incompatible_source_operation(self):
        with self.assertRaisesRegex(InterpretationFormatError, "incompatibile"):
            self.interpret(self.scenario(), self.response([operation(0, "synthesize_audio")]))

    def test_missing_base_operation(self):
        with self.assertRaisesRegex(InterpretationFormatError, "mancante"):
            self.interpret(self.scenario(), self.response([]))

    def test_noise_requires_prior_synthesis_and_structured_parameters(self):
        scenario = self.scenario(roles=("audio_script",))
        for ops in ([operation(0, "add_noise", {}), operation(0, "synthesize_audio")],
                    [operation(0, "synthesize_audio"), operation(0, "add_noise", {"snr_db": 10, "unexpected": 1})]):
            with self.subTest(ops=ops), self.assertRaises(InterpretationFormatError):
                self.interpret(scenario, self.response(ops))

    def test_unsupported_operation_reported(self):
        with self.assertRaisesRegex(UnsupportedOperationError, "pitch_shift"):
            self.interpret(self.scenario(roles=("audio_script",)),
                           self.response([operation(0, "synthesize_audio"), operation(0, "pitch_shift")]))

    def test_public_private_separation(self):
        response = self.response(objectives=["Valutare completezza"])
        result = self.interpret(self.scenario(), response)
        self.assertEqual(result.public_data(), {"message": result.message})
        response["public"]["objectives"] = ["privato"]
        with self.assertRaisesRegex(InterpretationFormatError, "public"):
            self.interpret(self.scenario(), response)

    def test_serialization_round_trip_and_scenario_binding(self):
        scenario = self.scenario()
        result = self.interpret(scenario, self.response())
        saved = json.loads(json.dumps(result.to_dict()))
        self.assertEqual(Interpretation.from_dict(saved, scenario), result)
        with self.assertRaisesRegex(InterpretationFormatError, "scenario"):
            Interpretation.from_dict(saved, self.scenario("Altra istruzione."))

    def test_provider_error_without_retry(self):
        provider = FakeProvider(RuntimeError("errore simulato"))
        with self.assertRaises(ProviderError):
            interpret_scenario(self.scenario(), provider)
        self.assertEqual(len(provider.prompts), 1)

    def test_validated_input_to_interpretation(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "slide.pdf").touch()
            path = root / "scenario.json"
            path.write_text(json.dumps({"instruction": "Genera appunti.",
                                       "sources": [{"file": "slide.pdf"}]}), encoding="utf-8")
            scenario = load_scenario(path)
            result = self.interpret(scenario, self.response())
            self.assertEqual(result.scenario.sources[0].resolved_path, (root / "slide.pdf").resolve())
            self.assertEqual(result.public_data(), {"message": "Genera appunti."})
