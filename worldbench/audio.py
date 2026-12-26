"""Controlli WAV, ricomposizione e rumore bianco a SNR misurato."""

import math
import os
import random
import sys
import wave
from array import array
from pathlib import Path
from uuid import uuid4

CHANNELS, SAMPLE_WIDTH, SAMPLE_RATE = 1, 2, 16000
BLOCK_FRAMES = 65536
SNR_TOLERANCE_DB = 0.25


class AudioError(ValueError):
    """Audio o parametri incompatibili con l'elaborazione."""


def _format(reader: wave.Wave_read) -> tuple[int, int, int]:
    return reader.getnchannels(), reader.getsampwidth(), reader.getframerate()


def inspect_wav(path: Path, *, internal: bool = True) -> dict:
    """Verifica intestazioni e presenza di tutti i campioni dichiarati."""
    try:
        with path.open("rb") as stream:
            header = stream.read(12)
            if (len(header) != 12 or header[:4] != b"RIFF" or header[8:] != b"WAVE"
                    or int.from_bytes(header[4:8], "little") + 8 != path.stat().st_size):
                raise AudioError("Intestazione RIFF non valida o file troncato")
            stream.seek(0)
            with wave.open(stream, "rb") as reader:
                channels, width, rate = _format(reader)
                frames = reader.getnframes()
                if width != 2 or reader.getcomptype() != "NONE" or frames <= 0 or rate <= 0 or channels <= 0:
                    raise AudioError("Richiesto WAV PCM 16 bit non vuoto")
                if internal and (channels, width, rate) != (CHANNELS, SAMPLE_WIDTH, SAMPLE_RATE):
                    raise AudioError("Formato interno richiesto: mono, 16 kHz, PCM 16 bit")
                read = 0
                has_signal = False
                while block := reader.readframes(BLOCK_FRAMES):
                    read += len(block)
                    has_signal = has_signal or any(block)
                if read != frames * channels * width:
                    raise AudioError("Campioni WAV incompleti")
    except (OSError, EOFError, wave.Error) as exc:
        raise AudioError("Impossibile leggere il WAV o formato incompatibile") from exc
    return {"channels": channels, "sample_width": width, "sample_rate": rate,
            "frames": frames, "duration_seconds": frames / rate, "has_signal": has_signal}


def write_pcm_wav(path: Path, pcm: bytes) -> None:
    if not pcm or len(pcm) % SAMPLE_WIDTH:
        raise AudioError("Risposta PCM vuota o con campioni incompleti")
    with path.open("xb") as stream, wave.open(stream, "wb") as writer:
        writer.setparams((CHANNELS, SAMPLE_WIDTH, SAMPLE_RATE, 0, "NONE", "not compressed"))
        writer.writeframes(pcm)


def concatenate_wav(segments: list[Path], destination: Path) -> dict:
    if not segments:
        raise AudioError("Nessun segmento audio da ricomporre")
    expected_frames = sum(inspect_wav(path)["frames"] for path in segments)
    with destination.open("xb") as stream, wave.open(stream, "wb") as writer:
        writer.setparams((CHANNELS, SAMPLE_WIDTH, SAMPLE_RATE, 0, "NONE", "not compressed"))
        for path in segments:
            with wave.open(str(path), "rb") as reader:
                while block := reader.readframes(BLOCK_FRAMES):
                    writer.writeframesraw(block)
    result = inspect_wav(destination)
    if result["frames"] != expected_frames:
        raise AudioError("Numero di campioni ricomposti non corrispondente")
    return result


def validate_snr(value: float) -> float:
    if type(value) not in (int, float):
        raise AudioError("SNR deve essere numerico e finito")
    try:
        value = float(value)
    except OverflowError:
        raise AudioError("SNR non rappresentabile") from None
    if not math.isfinite(value):
        raise AudioError("SNR deve essere numerico e finito")
    return value


def _samples(path: Path):
    with wave.open(str(path), "rb") as reader:
        while block := reader.readframes(BLOCK_FRAMES):
            samples = array("h")
            samples.frombytes(block)
            if sys.byteorder != "little":
                samples.byteswap()
            yield samples


def add_white_noise(source: Path, destination: Path, snr_db: float, seed: int) -> dict:
    """Tre passaggi a memoria limitata; scala segnale e rumore insieme per evitare clipping."""
    snr_db = validate_snr(snr_db)
    if type(seed) is not int:
        raise AudioError("Il seed deve essere un intero")
    if destination.exists():
        raise FileExistsError(destination)
    info = inspect_wav(source, internal=False)
    rng = random.Random(seed)
    signal_power = noise_power = 0.0
    for samples in _samples(source):
        signal_power += sum(x * x for x in samples)
        noise_power += sum(rng.gauss(0, 1) ** 2 for _ in samples)
    if signal_power <= 0 or noise_power <= 0:
        raise AudioError("SNR indefinito per audio silenzioso o rumore nullo")
    try:
        noise_scale = math.sqrt(signal_power / noise_power) * 10 ** (-snr_db / 20)
    except OverflowError:
        raise AudioError("SNR non realizzabile in PCM 16 bit") from None
    if not math.isfinite(noise_scale) or noise_scale <= 0:
        raise AudioError("SNR non realizzabile in PCM 16 bit")

    rng = random.Random(seed)
    peak = 0.0
    for samples in _samples(source):
        peak = max(peak, max(abs(x + noise_scale * rng.gauss(0, 1)) for x in samples))
    if not math.isfinite(peak):
        raise AudioError("SNR non realizzabile in PCM 16 bit")
    # La stessa attenuazione vale per entrambi i termini e per il riferimento pulito.
    # Include il picco del pulito per evitare overflow del riferimento quantizzato.
    scale = 32767 / peak if peak > 32767 else 1.0
    temporary = destination.with_name(destination.name + ".partial-" + uuid4().hex)
    rng = random.Random(seed)
    measured_signal = measured_noise = 0
    with temporary.open("xb") as stream, wave.open(stream, "wb") as writer:
        writer.setparams((info["channels"], 2, info["sample_rate"], 0, "NONE", "not compressed"))
        for samples in _samples(source):
            mixed = array("h")
            for x in samples:
                sample = round(scale * (x + noise_scale * rng.gauss(0, 1)))
                reference = round(scale * x)
                if not -32768 <= sample <= 32767:
                    raise AudioError("Overflow inatteso durante la perturbazione")
                mixed.append(sample)
                measured_signal += reference * reference
                measured_noise += (sample - reference) ** 2
            if sys.byteorder != "little":
                mixed.byteswap()
            writer.writeframesraw(mixed.tobytes())
    if measured_signal == 0 or measured_noise == 0:
        raise AudioError("SNR non misurabile dopo quantizzazione")
    actual = 10 * math.log10(measured_signal / measured_noise)
    if abs(actual - snr_db) > SNR_TOLERANCE_DB:
        raise AudioError(f"SNR richiesto non ottenibile in PCM: misurato {actual:.3f} dB")
    result = inspect_wav(temporary, internal=False)
    if result != info:
        raise AudioError("La perturbazione ha alterato i parametri WAV")
    # Pubblicazione senza overwrite, anche se il destinatario compare durante il calcolo.
    os.link(temporary, destination)
    temporary.unlink()
    return {"type": "white_gaussian_noise", "algorithm": "gaussian_global_scale_v1",
            "target_snr_db": snr_db, "actual_snr_db": actual, "seed": seed,
            "normalization_scale": scale, "snr_tolerance_db": SNR_TOLERANCE_DB,
            "reference": "originale attenuato e quantizzato con la stessa scala"}
