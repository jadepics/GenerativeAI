"""Partizionamento locale e checkpoint della trascrizione audio."""
from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import wave
from dataclasses import asdict, dataclass
from pathlib import Path

from .foundation import run_artifacts
from .groq_gateway import ProviderError


class AudioSegmentationError(RuntimeError):
    """Impossibile preparare un segmento audio locale."""


class AudioSegmentRateLimit(ProviderError):
    """La trascrizione a segmenti può riprendere quando torna disponibile la quota."""


@dataclass(frozen=True)
class AudioPlan:
    format: str
    ticks_per_second: int
    total_ticks: int
    segment_ticks: int

    @property
    def segments(self) -> int:
        return (self.total_ticks + self.segment_ticks - 1) // self.segment_ticks

    def bounds(self, index: int) -> tuple[int, int]:
        start = (index - 1) * self.segment_ticks
        return start, min(start + self.segment_ticks, self.total_ticks)


def plan_audio(path: Path, segment_seconds: int, max_bytes: int) -> AudioPlan | None:
    oversized = path.stat().st_size > max_bytes
    if path.suffix.lower() == ".wav":
        try:
            with wave.open(str(path), "rb") as audio:
                rate, frames = audio.getframerate(), audio.getnframes()
                frame_bytes = audio.getsampwidth() * audio.getnchannels()
        except (wave.Error, EOFError):
            pass
        else:
            limit = min(segment_seconds * rate, (max_bytes - 44) // frame_bytes)
            if limit < 1:
                raise AudioSegmentationError("Limite del segmento WAV insufficiente")
            return AudioPlan("pcm-wav-v1", rate, frames, limit) if frames and (oversized or frames > limit) else None

    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        if oversized:
            raise AudioSegmentationError("Installa FFmpeg e ffprobe per segmentare questo file audio")
        return None
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-protocol_whitelist", "file",
             "-select_streams", "a:0", "-show_entries", "stream=duration:format=duration",
             "-of", "json", str(path)],
            capture_output=True, check=True, timeout=30,
        )
        data = json.loads(result.stdout)
        stream = data["streams"][0]
        duration = stream.get("duration")
        if duration in (None, "N/A"):
            duration = data["format"]["duration"]
        seconds = float(duration)
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("Durata audio non valida")
    except (OSError, subprocess.SubprocessError, IndexError, KeyError, TypeError, ValueError):
        raise AudioSegmentationError(f"Impossibile determinare la durata di {path.name}") from None
    if not oversized and seconds <= segment_seconds:
        return None
    milliseconds = max(1, round(seconds * 1000))
    # FFmpeg produce PCM mono, 16 bit, 16 kHz.
    limit = min(segment_seconds * 1000, (max_bytes - 256) * 1000 // 32000)
    if limit < 1:
        raise AudioSegmentationError("Limite del segmento PCM insufficiente")
    return AudioPlan("ffmpeg-pcm-16khz-v1", 1000, milliseconds, limit)


def write_audio_segment(source: Path, destination: Path, plan: AudioPlan, index: int) -> None:
    start, end = plan.bounds(index)
    if plan.format == "pcm-wav-v1":
        with wave.open(str(source), "rb") as reader, wave.open(str(destination), "wb") as writer:
            writer.setparams(reader.getparams())
            writer.setnframes(end - start)
            reader.setpos(start)
            writer.writeframes(reader.readframes(end - start))
        return
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise AudioSegmentationError("FFmpeg non disponibile per preparare i segmenti audio")
    try:
        subprocess.run(
            [ffmpeg, "-nostdin", "-v", "error", "-ss", f"{start / 1000:.3f}",
             "-protocol_whitelist", "file", "-i", str(source), "-t", f"{(end - start) / 1000:.3f}",
             "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(destination)],
            capture_output=True, check=True, timeout=120,
        )
    except (OSError, subprocess.SubprocessError):
        raise AudioSegmentationError(f"FFmpeg non è riuscito a preparare il segmento {index}") from None


def previous_audio_model(output_dir: Path, source_hash: str, plan: AudioPlan,
                         models: tuple[str, ...]) -> str | None:
    identity = asdict(plan)
    for _, entry in run_artifacts(output_dir, "audio_partition"):
        if (entry.get("source_sha256") == source_hash and entry.get("partition") == identity
                and entry.get("model") in models):
            return entry["model"]
    return None


def saved_audio_segments(output_dir: Path, source_hash: str, plan: AudioPlan,
                         model: str) -> dict[int, tuple[dict, dict]]:
    identity = asdict(plan)
    saved = {}
    for folder, entry in run_artifacts(output_dir, "audio_segment_transcription"):
        index = entry.get("index")
        if (type(index) is not int or not 1 <= index <= plan.segments or index in saved
                or entry.get("source_sha256") != source_hash or entry.get("model") != model
                or entry.get("partition") != identity):
            continue
        relative = entry.get("path")
        if not isinstance(relative, str) or not re.fullmatch(r"artifacts/stt_segment_\d+_\d+\.json", relative):
            continue
        path = folder / relative
        try:
            if path.resolve() != path:
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RuntimeError):
            continue
        if (not isinstance(data, dict) or data.get("source_sha256") != source_hash
                or data.get("partition") != identity or data.get("model") != model
                or data.get("index") != index):
            continue
        response = data.get("provider_response")
        if isinstance(response, dict) and isinstance(response.get("text"), str):
            origin = entry.get("reused_from") or {"run_id": folder.name, "path": relative}
            saved[index] = (response, origin)
            if len(saved) == plan.segments:
                break
    return saved


def merge_audio_segments(plan: AudioPlan, responses: list[dict]) -> dict:
    """Riporta gli intervalli riconosciuti ai tempi della registrazione originale."""
    text, segments = [], []
    for index, response in enumerate(responses, start=1):
        content = response["text"].strip()
        if not content:
            continue
        text.append(content)
        start, end = (tick / plan.ticks_per_second for tick in plan.bounds(index))
        timed = []
        for item in response.get("segments") or []:
            if not isinstance(item, dict):
                continue
            first, last = item.get("start"), item.get("end")
            if type(first) not in (int, float) or type(last) not in (int, float):
                continue
            if not (math.isfinite(first) and math.isfinite(last) and first < last):
                continue
            first, last = max(start, start + first), min(end, start + last)
            if first < last:
                timed.append({"text": item.get("text") or content, "start": first, "end": last})
        segments.extend(timed or [{"text": content, "start": start, "end": end}])
    return {"text": "\n".join(text), "segments": segments, "duration": plan.total_ticks / plan.ticks_per_second}
