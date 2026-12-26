"""Cache locale degli audio TTS e contabilità conservativa delle richieste."""

import json
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from .artifacts import (cache_lock, new_directory, read_json, sha256_bytes,
                        sha256_file, utc_now, write_json)
from .audio import AudioError, concatenate_wav, inspect_wav
from .config import SpeechConfig
from .tts import (AZURE_PROVIDER, MAX_ACCEPTED_SEGMENT_SECONDS, REST_OUTPUT_FORMAT,
                  SEGMENTATION_VERSION, TTSError, TTSProvider, TTSQuotaError,
                  build_ssml, segment_script)


@dataclass(frozen=True)
class SynthesisEstimate:
    cache_key: str
    characters: int
    conservative_units: int
    missing_segments: int
    reused_segments: int


@dataclass(frozen=True)
class SynthesizedAudio:
    path: Path
    manifest_path: Path
    generation_dir: Path
    cache_key: str
    reused_audio: bool
    reused_segments: int
    synthesized_segments: int
    characters_sent: int
    conservative_units: int


def _text_hash(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def _try_json(path: Path):
    try:
        return read_json(path)
    except (OSError, ValueError):
        return None


def _wav_record(path: Path, *, segment: bool = False) -> dict:
    info = inspect_wav(path)
    if segment and not info["has_signal"]:
        raise AudioError("Segmento di sintesi interamente silenzioso")
    if segment and info["duration_seconds"] >= MAX_ACCEPTED_SEGMENT_SECONDS:
        raise AudioError("Segmento al limite di durata: possibile troncamento")
    return {"sha256": sha256_file(path), **info}


class AudioCache:
    def __init__(self, root: Path, provider: TTSProvider, monthly_limit: int = 450_000):
        if type(monthly_limit) is not int or not 0 <= monthly_limit <= 500_000:
            raise ValueError("Limite locale mensile non valido")
        self.root = root.resolve()
        self.provider = provider
        self.monthly_limit = monthly_limit

    def _plan(self, text: str, config: SpeechConfig) -> tuple[str, dict, tuple[str, ...]]:
        segments = segment_script(text, config)
        plan = {
            "script_sha256": _text_hash(text),
            "provider": self.provider.name,
            "configuration": asdict(config),
            "audio_format": "wav_pcm_mono_16000_16bit",
            "provider_output_format": REST_OUTPUT_FORMAT if self.provider.name == AZURE_PROVIDER else "wav_pcm_mono_16000_16bit",
            "segmentation": SEGMENTATION_VERSION,
            "max_accepted_segment_seconds": MAX_ACCEPTED_SEGMENT_SECONDS,
            "ssml_version": 1,
            "segments": [{"index": i, "text_sha256": _text_hash(segment), "characters": len(segment),
                          "conservative_units": len(build_ssml(segment, config))}
                         for i, segment in enumerate(segments)],
        }
        key = sha256_bytes(json.dumps(plan, sort_keys=True, ensure_ascii=False).encode("utf-8"))
        return key, plan, segments

    def _valid_segments(self, generation: Path, plan: dict, invalid: list[dict]) -> dict[int, tuple[Path, dict]]:
        valid = {}
        for descriptor in plan["segments"]:
            index = descriptor["index"]
            folder = generation / "segments" / f"{index:05d}"
            for attempt in sorted(folder.glob("*"), reverse=True):
                marker = _try_json(attempt / "complete.json")
                if not isinstance(marker, dict) or marker.get("segment") != descriptor:
                    invalid.append({"path": attempt.relative_to(generation).as_posix(),
                                    "reason": "segmento senza marker valido"})
                    continue
                try:
                    if sha256_file(attempt / "text.txt") != descriptor["text_sha256"]:
                        invalid.append({"path": attempt.relative_to(generation).as_posix(),
                                        "reason": "hash testo non corrispondente"})
                        continue
                    audio = _wav_record(attempt / "audio.wav", segment=True)
                    if marker.get("audio") != audio:
                        invalid.append({"path": attempt.relative_to(generation).as_posix(),
                                        "reason": "hash o metadati audio non corrispondenti"})
                        continue
                except (OSError, AudioError):
                    invalid.append({"path": attempt.relative_to(generation).as_posix(),
                                    "reason": "segmento mancante o WAV non valido"})
                    continue
                valid[index] = (attempt / "audio.wav", audio)
                break
        return valid

    @staticmethod
    def _segment_records(generation: Path, valid: dict) -> list[dict]:
        return [{"index": index, "path": path.relative_to(generation).as_posix(), **audio}
                for index, (path, audio) in sorted(valid.items())]

    def _valid_complete(self, generation: Path, plan: dict, valid: dict, invalid: list[dict]) -> Path | None:
        if len(valid) != len(plan["segments"]):
            return None
        expected = self._segment_records(generation, valid)
        for assembled in sorted((generation / "assembled").glob("*"), reverse=True):
            marker = _try_json(assembled / "complete.json")
            if (not isinstance(marker, dict) or marker.get("segments") != expected
                    or marker.get("script_sha256") != plan["script_sha256"]):
                invalid.append({"path": assembled.relative_to(generation).as_posix(),
                                "reason": "WAV ricomposto senza marker compatibile"})
                continue
            try:
                record = _wav_record(assembled / "audio.wav")
                if marker.get("audio") == record and record["frames"] == sum(x["frames"] for x in expected):
                    return assembled / "audio.wav"
            except (OSError, AudioError):
                pass
            invalid.append({"path": assembled.relative_to(generation).as_posix(),
                            "reason": "WAV ricomposto mancante, corrotto o non corrispondente"})
        return None

    def _select(self, key: str, plan: dict, force: bool, resume_id: str | None):
        if force and resume_id is not None:
            raise ValueError("Rigenerazione e ripresa esplicita sono alternative")
        if force:
            return None, {}, None, []
        incomplete = None
        for generation in sorted((self.root / key).glob("*"), reverse=True):
            if resume_id is not None and generation.name != resume_id:
                continue
            if _try_json(generation / "plan.json") != plan:
                continue
            try:
                if sha256_file(generation / "script.txt") != plan["script_sha256"]:
                    continue
            except OSError:
                continue
            invalid = []
            valid = self._valid_segments(generation, plan, invalid)
            complete = self._valid_complete(generation, plan, valid, invalid)
            if complete is not None:
                return generation, valid, complete, invalid
            if incomplete is None:
                incomplete = generation, valid, None, invalid
        if incomplete is not None:
            return incomplete
        if resume_id is not None:
            raise TTSError("Generazione da riprendere non trovata o incompatibile")
        return None, {}, None, []

    @staticmethod
    def _estimate(key: str, plan: dict, valid: dict) -> SynthesisEstimate:
        missing = [segment for segment in plan["segments"] if segment["index"] not in valid]
        return SynthesisEstimate(key, sum(s["characters"] for s in missing),
                                 sum(s["conservative_units"] for s in missing),
                                 len(missing), len(valid))

    def estimate(self, text: str, config: SpeechConfig, *, force_regenerate: bool = False,
                 resume_id: str | None = None) -> SynthesisEstimate:
        key, plan, _ = self._plan(text, config)
        with cache_lock(self.root):
            _, valid, _, _ = self._select(key, plan, force_regenerate, resume_id)
            return self._estimate(key, plan, valid)

    def check_budget(self, estimated_units: int) -> None:
        """Preflight per una o più sintesi, prima di contattare il servizio."""
        if type(estimated_units) is not int or estimated_units < 0:
            raise ValueError("Stima delle unità non valida")
        if estimated_units:
            with cache_lock(self.root):
                self._check_budget(self._usage(), estimated_units)

    def _usage(self) -> list[dict]:
        records = []
        for path in (self.root / "usage").glob("*.json"):
            record = _try_json(path)
            if (not isinstance(record, dict) or type(record.get("conservative_units")) is not int
                    or record["conservative_units"] < 0 or type(record.get("characters")) is not int
                    or record["characters"] < 0 or not isinstance(record.get("timestamp"), str)
                    or not isinstance(record.get("provider"), str) or not record["provider"]):
                raise TTSQuotaError("Registro locale dei consumi non valido")
            try:
                timestamp = datetime.fromisoformat(record["timestamp"])
                if timestamp.utcoffset() is None:
                    raise ValueError
            except ValueError:
                raise TTSQuotaError("Timestamp non valido nel registro locale") from None
            if record.get("provider") == self.provider.name:
                records.append(record)
        return records

    @staticmethod
    def _monthly_units(records: list[dict], now: datetime) -> int:
        month = now.strftime("%Y-%m")
        return sum(record["conservative_units"] for record in records
                   if datetime.fromisoformat(record["timestamp"]).astimezone(timezone.utc).strftime("%Y-%m") == month)

    def _check_budget(self, records: list[dict], units: int) -> None:
        if self._monthly_units(records, datetime.now(timezone.utc)) + units > self.monthly_limit:
            raise TTSQuotaError("Limite mensile locale di sintesi raggiunto o stima superiore al residuo")

    def _reserve(self, descriptor: dict, generation: Path, attempt: Path) -> None:
        records = self._usage()
        if self.provider.name == AZURE_PROVIDER:
            now = datetime.now(timezone.utc)
            recent = sorted((datetime.fromisoformat(r["timestamp"]) for r in records
                             if (now - datetime.fromisoformat(r["timestamp"])).total_seconds() < 60))
            if len(recent) >= 20:
                delay = max(0, 60.1 - (now - recent[-20]).total_seconds())
                if delay > 61:
                    raise TTSQuotaError("Orologio locale incoerente con il registro delle richieste")
                time.sleep(delay)
        self._check_budget(records, descriptor["conservative_units"])
        folder = self.root / "usage"
        folder.mkdir(exist_ok=True)
        write_json(folder / (generation.name + "_" + attempt.name + ".json"), {
            "timestamp": utc_now(), "provider": self.provider.name,
            "generation": str(generation), "attempt": str(attempt),
            "segment_index": descriptor["index"], "characters": descriptor["characters"],
            "conservative_units": descriptor["conservative_units"],
            "state": "reserved_before_request",
        })

    @staticmethod
    def _event(generation: Path, state: str, **details) -> None:
        event = new_directory(generation / "events")
        write_json(event / "event.json", {"timestamp": utc_now(), "state": state, **details})

    def synthesize(self, text: str, config: SpeechConfig, *, force_regenerate: bool = False,
                   resume_id: str | None = None) -> SynthesizedAudio:
        key, plan, segments = self._plan(text, config)
        with cache_lock(self.root):
            generation, valid, complete, invalid = self._select(key, plan, force_regenerate, resume_id)
            estimate = self._estimate(key, plan, valid)
            if complete is not None:
                self._event(generation, "reused", estimate=asdict(estimate), rejected_artifacts=invalid)
                return SynthesizedAudio(complete, complete.parent / "complete.json",
                                        generation, key, True, len(valid), 0, 0, 0)
            if generation is None:
                generation = new_directory(self.root / key)
                with (generation / "script.txt").open("xb") as stream:
                    stream.write(text.encode("utf-8"))
                write_json(generation / "plan.json", plan)
            self._event(generation, "started", estimate=asdict(estimate), rejected_artifacts=invalid)
            try:
                if estimate.missing_segments:
                    self.provider.check_ready()
                    self._check_budget(self._usage(), estimate.conservative_units)
                for descriptor, segment in zip(plan["segments"], segments):
                    index = descriptor["index"]
                    if index in valid:
                        continue
                    attempt = new_directory(generation / "segments" / f"{index:05d}")
                    with (attempt / "text.txt").open("xb") as stream:
                        stream.write(segment.encode("utf-8"))
                    self._reserve(descriptor, generation, attempt)
                    try:
                        path = attempt / "audio.wav"
                        self.provider.synthesize(segment, config, path)
                        audio = _wav_record(path, segment=True)
                        write_json(attempt / "complete.json", {"segment": descriptor, "audio": audio})
                        valid[index] = path, audio
                    except (Exception, KeyboardInterrupt) as exc:
                        reason = str(exc) if isinstance(exc, (TTSError, AudioError)) else type(exc).__name__
                        write_json(attempt / "error.json", {"timestamp": utc_now(), "type": type(exc).__name__,
                                                            "reason": reason})
                        raise
                assembled = new_directory(generation / "assembled")
                complete = assembled / "audio.wav"
                concatenate_wav([valid[i][0] for i in range(len(segments))], complete)
                write_json(assembled / "complete.json", {
                    "audio": _wav_record(complete), "segments": self._segment_records(generation, valid),
                    "script_sha256": plan["script_sha256"], "completed_at": utc_now(),
                    "semantic_verification": "not_performed",
                })
                self._event(generation, "completed", estimate=asdict(estimate))
                return SynthesizedAudio(complete, assembled / "complete.json", generation, key,
                                        False, estimate.reused_segments, estimate.missing_segments,
                                        estimate.characters, estimate.conservative_units)
            except (Exception, KeyboardInterrupt) as exc:
                reason = str(exc) if isinstance(exc, (TTSError, AudioError)) else type(exc).__name__
                self._event(generation, "failed", error_type=type(exc).__name__, reason=reason)
                raise
