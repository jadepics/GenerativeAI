import io
import json
import math
import os
import struct
import tempfile
import unittest
import wave
from array import array
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from xml.etree import ElementTree

from worldbench.artifacts import read_json, sha256_file
from worldbench.audio import (AudioError, add_white_noise, concatenate_wav,
                              inspect_wav, validate_snr, write_pcm_wav)
from worldbench.audio_cache import AudioCache
from worldbench.config import Settings, SpeechConfig, load_settings
from worldbench.interpretation import Interpretation, PrivateDecisions, SourceOperation
from worldbench.materials import MaterialPreparationError, prepare_materials
from worldbench.scenario_input import load_scenario
from worldbench.tts import (AzureSpeechTTS, TTSError, TTSQuotaError, build_ssml,
                            segment_script)


def pcm_values(values):
    return b"".join(int(value).to_bytes(2, "little", signed=True) for value in values)


class FakeTTS:
    name = "offline_test"

    def __init__(self):
        self.calls = []
        self.fail_at = None

    def check_ready(self):
        pass

    def synthesize(self, text, config, destination):
        self.calls.append(text)
        if self.fail_at == len(self.calls):
            destination.write_bytes(b"partial")
            raise TTSError("interruzione simulata")
        # Audio tecnico deterministico, diverso per testo, senza alcuna voce simulata come prova reale.
        value = 1000 + sum(map(ord, text)) % 1000
        write_pcm_wav(destination, pcm_values([value, -value] * 2000))


class MaterialTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.provider = FakeTTS()
        self.config = SpeechConfig(chunk_chars=10)
        self.cache = AudioCache(self.root / "cache", self.provider)
        self.text = "abcdefghijklmnopqrstuvwxyz"

    def test_segmentation_preserves_every_character_and_limit(self):
        text = "Prima frase.\r\n\r\nSeconda & terza? L’ultima. 😀 fine."
        config = SpeechConfig(chunk_chars=15)
        segments = segment_script(text, config)
        self.assertEqual("".join(segments), text)
        self.assertTrue(all(0 < len(s) <= 15 for s in segments))
        self.assertEqual(segments, segment_script(text, config))
        for segment in segments:
            xml = ElementTree.fromstring(build_ssml(segment, config))
            self.assertEqual("".join(xml.itertext()), segment)

    def test_long_script_and_invalid_limit(self):
        text = ("Una frase naturale sulla ricerca binaria. " * 2000).rstrip()
        segments = segment_script(text, SpeechConfig())
        self.assertEqual("".join(segments), text)
        self.assertTrue(all(len(s) <= 1200 and len(build_ssml(s, SpeechConfig())) < 64_000 for s in segments))
        self.assertGreater(len(segments), 60)
        with self.assertRaises(ValueError):
            SpeechConfig(chunk_chars=1501)
        with self.assertRaises(TTSError):
            segment_script("   ", self.config)

    def test_concatenation_keeps_pcm_order(self):
        segments = [self.root / f"{i}.wav" for i in range(2)]
        for file, samples in zip(segments, ([1, -2, 3], [4, -5])):
            write_pcm_wav(file, pcm_values(samples))
        output = self.root / "combined.wav"
        info = concatenate_wav(segments, output)
        self.assertEqual(info["frames"], 5)
        with wave.open(str(output), "rb") as reader:
            self.assertEqual(reader.readframes(5), pcm_values([1, -2, 3, 4, -5]))

    def test_corrupt_and_wrong_format_segments_rejected(self):
        path = self.root / "bad.wav"
        write_pcm_wav(path, pcm_values([1, 2, 3]))
        path.write_bytes(path.read_bytes()[:-2])
        with self.assertRaises(AudioError):
            concatenate_wav([path], self.root / "out.wav")
        wrong = self.root / "wrong.wav"
        with wave.open(str(wrong), "wb") as w:
            w.setparams((2, 2, 8000, 0, "NONE", "not compressed"))
            w.writeframes(pcm_values([1, 2]))
        with self.assertRaises(AudioError):
            concatenate_wav([wrong], self.root / "out2.wav")

    def test_estimate_and_cache_reuse(self):
        expected = self.cache.estimate(self.text, self.config)
        self.assertEqual(expected.characters, len(self.text))
        self.assertEqual(expected.missing_segments, 3)
        first = self.cache.synthesize(self.text, self.config)
        self.assertEqual(first.characters_sent, len(self.text))
        self.assertEqual(inspect_wav(first.path)["frames"], 12_000)
        second = self.cache.synthesize(self.text, self.config)
        self.assertEqual(second.path, first.path)
        self.assertTrue(second.reused_audio)
        self.assertEqual(len(self.provider.calls), 3)
        self.assertEqual(self.cache.estimate(self.text, self.config).characters, 0)

    def test_resume_after_failure_estimates_only_missing_segments(self):
        self.provider.fail_at = 2
        with self.assertRaises(TTSError):
            self.cache.synthesize(self.text, self.config)
        self.assertEqual(self.provider.calls, ["abcdefghij", "klmnopqrst"])
        estimate = self.cache.estimate(self.text, self.config)
        self.assertEqual(estimate.reused_segments, 1)
        self.assertEqual(estimate.characters, 16)
        self.provider.fail_at = None
        result = self.cache.synthesize(self.text, self.config)
        self.assertEqual(result.characters_sent, 16)
        self.assertEqual(result.reused_segments, 1)
        self.assertEqual(self.provider.calls, ["abcdefghij", "klmnopqrst", "klmnopqrst", "uvwxyz"])
        self.assertTrue(list(result.generation_dir.rglob("error.json")))
        self.assertIn(b"partial", [p.read_bytes() for p in result.generation_dir.rglob("audio.wav")])
        reservations = [read_json(p) for p in (self.cache.root / "usage").glob("*.json")]
        self.assertEqual(sum(r["characters"] for r in reservations), 36)

    def test_corrupted_segment_regenerated_and_old_artifacts_preserved(self):
        result = self.cache.synthesize(self.text, self.config)
        manifest = read_json(result.manifest_path)
        segment = result.generation_dir / manifest["segments"][1]["path"]
        segment.write_bytes(b"corrupt")
        self.assertEqual(self.cache.estimate(self.text, self.config).characters, 10)
        repaired = self.cache.synthesize(self.text, self.config)
        self.assertEqual(repaired.generation_dir, result.generation_dir)
        self.assertNotEqual(repaired.path, result.path)
        self.assertTrue(result.path.exists())
        self.assertEqual(segment.read_bytes(), b"corrupt")
        self.assertEqual(len(self.provider.calls), 4)

    def test_corrupt_complete_reassembled_without_api_calls(self):
        first = self.cache.synthesize(self.text, self.config)
        first.path.write_bytes(b"corrupt")
        repaired = self.cache.synthesize(self.text, self.config)
        self.assertEqual(repaired.characters_sent, 0)
        self.assertEqual(len(self.provider.calls), 3)
        self.assertNotEqual(repaired.path, first.path)
        self.assertEqual(inspect_wav(repaired.path)["frames"], 12_000)

    def test_changed_script_voice_rate_or_segmentation_uses_new_cache_key(self):
        first = self.cache.synthesize(self.text, self.config)
        for text, config in (
            (self.text + "!", self.config),
            (self.text, replace(self.config, voice="it-IT-DiegoNeural")),
            (self.text, replace(self.config, rate_percent=10)),
            (self.text, replace(self.config, chunk_chars=9)),
        ):
            with self.subTest(text=text, config=config):
                result = self.cache.synthesize(text, config)
                self.assertNotEqual(result.cache_key, first.cache_key)
                self.assertGreater(result.characters_sent, 0)

    def test_force_regeneration_preserves_prior_version(self):
        first = self.cache.synthesize(self.text, self.config)
        digest = sha256_file(first.path)
        second = self.cache.synthesize(self.text, self.config, force_regenerate=True)
        self.assertEqual(first.cache_key, second.cache_key)
        self.assertNotEqual(first.generation_dir, second.generation_dir)
        self.assertEqual(sha256_file(first.path), digest)
        self.assertEqual(second.characters_sent, len(self.text))
        self.assertEqual(self.cache.synthesize(self.text, self.config).path, second.path)

    def test_forced_interruption_can_resume_explicitly(self):
        first = self.cache.synthesize(self.text, self.config)
        self.provider.fail_at = len(self.provider.calls) + 2
        with self.assertRaises(TTSError):
            self.cache.synthesize(self.text, self.config, force_regenerate=True)
        latest = sorted((self.cache.root / first.cache_key).iterdir())[-1]
        self.provider.fail_at = None
        recovered = self.cache.synthesize(self.text, self.config, resume_id=latest.name)
        self.assertEqual(recovered.characters_sent, 16)
        self.assertEqual(recovered.generation_dir, latest)

    def test_budget_blocks_before_calls_and_includes_failed_reservations(self):
        estimate = self.cache.estimate(self.text, self.config)
        limited = AudioCache(self.cache.root, self.provider, estimate.conservative_units - 1)
        with self.assertRaises(TTSQuotaError):
            limited.synthesize(self.text, self.config)
        self.assertEqual(self.provider.calls, [])
        self.provider.fail_at = 1
        with self.assertRaises(TTSError):
            self.cache.synthesize(self.text, self.config)
        limited = AudioCache(self.cache.root, self.provider, estimate.conservative_units)
        with self.assertRaises(TTSQuotaError):
            limited.synthesize(self.text, self.config)
        self.assertEqual(len(self.provider.calls), 1)

    def test_missing_azure_key_without_request(self):
        provider = AzureSpeechTTS("")
        with patch("worldbench.tts.build_opener") as opener:
            with self.assertRaisesRegex(TTSError, "AZURE_SPEECH_KEY mancante"):
                AudioCache(self.root / "azure", provider).synthesize("Ciao.", self.config)
            opener.assert_not_called()
        self.assertFalse(list((self.root / "azure" / "usage").glob("*.json")))

    def test_azure_rest_builds_request_and_wraps_pcm_offline(self):
        class FakeResponse(io.BytesIO):
            status = 200
            headers = {"Content-Type": "audio/pcm", "Content-Length": "8"}

        with patch("worldbench.tts.build_opener") as opener:
            opener.return_value.open.return_value = FakeResponse(pcm_values([100, 200, -300, -400]))
            output = self.root / "speech.wav"
            AzureSpeechTTS("test-only").synthesize("Ciao & <3", self.config, output)
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.full_url, "https://germanywestcentral.tts.speech.microsoft.com/cognitiveservices/v1")
            self.assertEqual(request.get_header("X-microsoft-outputformat"), "raw-16khz-16bit-mono-pcm")
            self.assertIn(b"&amp;", request.data)
            self.assertEqual(inspect_wav(output)["frames"], 4)

    def test_azure_http_quota_errors_are_explicit_and_no_retry(self):
        with patch("worldbench.tts.build_opener") as opener:
            opener.return_value.open.side_effect = HTTPError("https://example.invalid", 429, "quota", {}, None)
            with self.assertRaisesRegex(TTSQuotaError, "429"):
                AzureSpeechTTS("test-only").synthesize("Ciao.", self.config, self.root / "x.wav")
            self.assertEqual(opener.return_value.open.call_count, 1)

    def test_azure_rejects_truncated_or_non_audio_response(self):
        class FakeResponse(io.BytesIO):
            status = 200

        for headers in ({"Content-Type": "application/json"},
                        {"Content-Type": "audio/pcm", "Content-Length": "100"}):
            with self.subTest(headers=headers), patch("worldbench.tts.build_opener") as opener:
                response = FakeResponse(b"abcd")
                response.headers = headers
                opener.return_value.open.return_value = response
                output = self.root / "azure-invalid.wav"
                with self.assertRaises(TTSError):
                    AzureSpeechTTS("test-only").synthesize("Ciao.", self.config, output)
                self.assertFalse(output.exists())
        with patch("worldbench.tts.build_opener") as opener, patch("worldbench.tts.MAX_ACCEPTED_SEGMENT_SECONDS", 0.0002):
            response = FakeResponse(b"abcdabcd")
            response.headers = {"Content-Type": "audio/pcm", "Content-Length": "8"}
            opener.return_value.open.return_value = response
            with self.assertRaisesRegex(TTSError, "troncamento"):
                AzureSpeechTTS("test-only").synthesize("Ciao.", self.config, self.root / "truncated.wav")

    def test_local_azure_request_rate_waits_when_window_is_full(self):
        self.provider.name = "azure_speech_rest"
        folder = self.cache.root / "usage"
        folder.mkdir(parents=True)
        now = datetime.now(timezone.utc).isoformat()
        for i in range(20):
            (folder / f"{i}.json").write_text(json.dumps({"timestamp": now, "provider": self.provider.name,
                                                         "characters": 10, "conservative_units": 100}))
        with patch("worldbench.audio_cache.time.sleep") as sleep:
            result = self.cache.synthesize("Ciao.", self.config)
        sleep.assert_called_once()
        self.assertGreater(sleep.call_args.args[0], 50)
        self.assertEqual(result.characters_sent, 5)

    def test_invalid_provider_audio_never_marked_complete(self):
        original_synthesize = self.provider.synthesize

        def malformed(text, config, destination):
            destination.write_bytes(b"not a wav")

        def silent(text, config, destination):
            write_pcm_wav(destination, pcm_values([0] * 100))

        for invalid in (malformed, silent):
            self.provider.synthesize = invalid
            with self.assertRaises(AudioError):
                self.cache.synthesize("Ciao.", self.config)
            self.assertEqual(self.cache.estimate("Ciao.", self.config).characters, 5)
        self.provider.synthesize = original_synthesize
        result = self.cache.synthesize("Ciao.", self.config)
        self.assertEqual(result.characters_sent, 5)
        self.assertEqual(inspect_wav(result.path)["frames"], 4000)

    def test_noise_requires_numeric_parameters(self):
        for snr in (20, 10, 0, -3.5, 12.5):
            self.assertEqual(validate_snr(snr), snr)
        for invalid in ("10 dB", "rumore moderato", True, None, float("inf")):
            with self.subTest(invalid=invalid), self.assertRaises(AudioError):
                validate_snr(invalid)

    def test_noise_is_reproducible_measures_snr_and_preserves_input(self):
        source = self.root / "original.wav"
        # Pieno livello per verificare la normalizzazione anti-clipping a 0 dB.
        write_pcm_wav(source, pcm_values(round(32760 * math.sin(i / 10)) for i in range(16000)))
        digest = sha256_file(source)
        for target in (0, 10, 20, -3):
            with self.subTest(target=target):
                a, b = self.root / f"a{target}.wav", self.root / f"b{target}.wav"
                result = add_white_noise(source, a, target, 42)
                add_white_noise(source, b, target, 42)
                self.assertAlmostEqual(result["actual_snr_db"], target, delta=0.25)
                with wave.open(str(source), "rb") as clean_reader, wave.open(str(a), "rb") as noisy_reader:
                    clean = struct.unpack("<16000h", clean_reader.readframes(16000))
                    altered = struct.unpack("<16000h", noisy_reader.readframes(16000))
                reference = [round(x * result["normalization_scale"]) for x in clean]
                independently_measured = 10 * math.log10(
                    sum(x*x for x in reference) / sum((y-x)**2 for x, y in zip(reference, altered)))
                self.assertAlmostEqual(independently_measured, target, delta=0.25)
                self.assertEqual(inspect_wav(a), inspect_wav(source))
                self.assertEqual(sha256_file(a), sha256_file(b))
                self.assertNotEqual(sha256_file(a), digest)
                self.assertLessEqual(result["normalization_scale"], 1)
        self.assertEqual(sha256_file(source), digest)
        self.assertLess(add_white_noise(source, self.root / "new.wav", 0, 99)["normalization_scale"], 1)
        self.assertNotEqual(sha256_file(self.root / "new.wav"), sha256_file(self.root / "a0.wav"))

    def test_noise_preserves_channels_and_rejects_bad_parameters(self):
        source = self.root / "stereo.wav"
        with wave.open(str(source), "wb") as w:
            w.setparams((2, 2, 8000, 0, "NONE", "not compressed"))
            w.writeframes(pcm_values([1000, -1000] * 1000))
        dest = self.root / "stereo-noisy.wav"
        add_white_noise(source, dest, 10, 42)
        self.assertEqual(inspect_wav(source, internal=False), inspect_wav(dest, internal=False))
        for snr, seed in ((float("nan"), 42), (float("inf"), 42), (10, True)):
            with self.assertRaises(AudioError):
                add_white_noise(source, self.root / "invalid.wav", snr, seed)
        silent = self.root / "silence.wav"
        write_pcm_wav(silent, pcm_values([0] * 100))
        with self.assertRaises(AudioError):
            add_white_noise(silent, self.root / "noise.wav", 10, 1)
        with self.assertRaises(FileExistsError):
            add_white_noise(source, dest, 10, 42)

    def _interpretation(self, scenario_id, detail):
        script = self.root / "lesson.txt"
        pdf = self.root / "slide.pdf"
        script.write_bytes(b"Lezione & testo.\r\n")
        pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
        scenario_file = self.root / f"{scenario_id}.json"
        scenario_file.write_text(json.dumps({"scenario_id": scenario_id, "instruction": "Istruzione privata",
            "sources": [{"file": "lesson.txt", "role": "audio_script"}, {"file": "slide.pdf"}]}))
        scenario = load_scenario(scenario_file)
        operations = [SourceOperation(0, "synthesize_audio", None), SourceOperation(1, "keep_document", None)]
        if detail is not None:
            operations.insert(1, SourceOperation(0, "add_noise", detail, "specified"))
        decisions = PrivateDecisions(False, False, (), ("obiettivo privato",), tuple(operations))
        return Interpretation(scenario, "Genera appunti.", decisions)

    def test_prepare_preserves_originals_provenance_and_reuses_across_scenarios(self):
        settings = Settings(speech=self.config, data_root=self.root / "results")
        clean = prepare_materials(self._interpretation("first", None), settings, provider=self.provider)
        calls = len(self.provider.calls)
        noisy = prepare_materials(self._interpretation("second", 0), settings, provider=self.provider)
        self.assertEqual(len(self.provider.calls), calls)
        manifest = read_json(noisy.manifest_path)
        audio, pdf = manifest["sources"]
        self.assertTrue(audio["synthesis"]["reused_audio"])
        self.assertEqual(audio["noise"]["target_snr_db"], 0)
        self.assertEqual(Path(audio["original"]["path"]).read_bytes(), (self.root / "lesson.txt").read_bytes())
        self.assertEqual(Path(pdf["attachment"]["path"]).read_bytes(), (self.root / "slide.pdf").read_bytes())
        self.assertEqual(sha256_file(noisy.attachments[0]), audio["attachment"]["sha256"])
        self.assertEqual(sha256_file(clean.attachments[0]), audio["synthesis"]["clean_audio"]["sha256"])
        self.assertNotEqual(sha256_file(noisy.attachments[0]), sha256_file(clean.attachments[0]))
        self.assertTrue(all(p.is_relative_to(noisy.directory / "attachments") for p in noisy.attachments))
        self.assertEqual(len([p for p in (noisy.directory / "attachments").rglob("*") if p.is_file()]), 2)

    def test_document_only_or_empty_scenario_needs_no_tts_credentials(self):
        (self.root / "slide.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
        for sources, operations in (([{"file": "slide.pdf"}], (SourceOperation(0, "keep_document", None),)),
                                     ([], ())):
            with self.subTest(sources=sources), patch("worldbench.tts.build_opener") as opener:
                path = self.root / "document.json"
                path.write_text(json.dumps({"instruction": "Genera appunti", "sources": sources}))
                scenario = load_scenario(path)
                decisions = PrivateDecisions(False, not sources, (), (), operations)
                result = prepare_materials(Interpretation(scenario, "Appunti", decisions),
                                           Settings(data_root=self.root / "results"))
                self.assertEqual(len(result.attachments), len(sources))
                opener.assert_not_called()
                self.assertEqual(read_json(result.manifest_path)["status"], "completed")

    def test_invalid_numeric_parameter_fails_before_cost(self):
        settings = Settings(speech=self.config, data_root=self.root / "results")
        with self.assertRaisesRegex(MaterialPreparationError, "SNR"):
            prepare_materials(self._interpretation("test", True), settings, provider=self.provider)
        self.assertEqual(self.provider.calls, [])
        self.assertTrue(list(settings.data_root.rglob("failed.json")))

    def test_prepare_checks_combined_budget_and_deduplicates_estimates(self):
        (self.root / "one.txt").write_text("Prima frase.", encoding="utf-8")
        (self.root / "two.txt").write_text("Altra frase.", encoding="utf-8")
        path = self.root / "multiple.json"
        path.write_text(json.dumps({"scenario_id": "multi", "instruction": "Genera appunti",
            "sources": [{"file": "one.txt", "role": "audio_script"}, {"file": "two.txt", "role": "audio_script"}]}))
        decisions = PrivateDecisions(False, False, (), (), (SourceOperation(0, "synthesize_audio", None),
                                                            SourceOperation(1, "synthesize_audio", None)))
        units = self.cache.estimate("Prima frase.", self.config).conservative_units
        settings = Settings(speech=self.config, data_root=self.root / "results", monthly_limit=units)
        with self.assertRaisesRegex(MaterialPreparationError, "Limite mensile"):
            prepare_materials(Interpretation(load_scenario(path), "Appunti", decisions), settings, provider=self.provider)
        self.assertEqual(self.provider.calls, [])
        (self.root / "two.txt").write_text("Prima frase.", encoding="utf-8")
        result = prepare_materials(Interpretation(load_scenario(path), "Appunti", decisions), settings, provider=self.provider)
        manifest = read_json(result.manifest_path)
        self.assertTrue(manifest["sources"][1]["synthesis"]["reused_audio"])
        self.assertEqual(read_json(result.directory / "private" / "estimate.json")["characters"], 12)

    def test_configuration_env_precedence_and_no_secret_in_repr(self):
        env = self.root / ".env"
        env.write_text("AZURE_SPEECH_KEY=test-placeholder\nWORLDBENCH_TTS_CHUNK_CHARS=50\n")
        with patch.dict(os.environ, {"WORLDBENCH_TTS_CHUNK_CHARS": "60"}, clear=True):
            settings = load_settings(env)
        self.assertEqual(settings.speech.chunk_chars, 60)
        self.assertEqual(settings.azure_key, "test-placeholder")
        self.assertNotIn("test-placeholder", repr(settings))
