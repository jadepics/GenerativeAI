"""Configurazione locale di WorldBench, indipendente da AIppunti."""

import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


@dataclass(frozen=True)
class SpeechConfig:
    region: str = "germanywestcentral"
    voice: str = "it-IT-ElsaNeural"
    language: str = "it-IT"
    rate_percent: int = 0
    chunk_chars: int = 1200

    def __post_init__(self):
        if not re.fullmatch(r"[a-z0-9]+", self.region):
            raise ValueError("AZURE_SPEECH_REGION non valida")
        if not re.fullmatch(r"[a-z]{2,3}(?:-[A-Za-z0-9]+)+", self.language):
            raise ValueError("WORLDBENCH_TTS_LANGUAGE non valida")
        if not re.fullmatch(r"[A-Za-z0-9-]+Neural", self.voice) or not self.voice.startswith(self.language + "-"):
            raise ValueError("WORLDBENCH_TTS_VOICE: scegliere una voce Neural standard della lingua configurata")
        if type(self.rate_percent) is not int or not -30 <= self.rate_percent <= 30:
            raise ValueError("WORLDBENCH_TTS_RATE_PERCENT deve essere un intero tra -30 e 30")
        if type(self.chunk_chars) is not int or not 1 <= self.chunk_chars <= 1500:
            raise ValueError("WORLDBENCH_TTS_CHUNK_CHARS deve essere un intero tra 1 e 1500")


@dataclass(frozen=True)
class GeminiConfig:
    model: str = "gemini-3.5-flash-lite"
    temperature: float = 1.0
    max_tokens: int = 4096
    timeout_ms: int = 30000
    retries: int = 2
    default_snr: float = 10.0

    def __post_init__(self):
        if not re.fullmatch(r"gemini-[a-z0-9.-]+", self.model):
            raise ValueError("Modello Gemini non valido")
        if not 0 <= self.temperature <= 2 or not math.isfinite(self.default_snr) or abs(self.default_snr) > 60:
            raise ValueError("Temperatura o SNR predefinito non valido")
        for value, low, high in ((self.max_tokens, 1, 65536), (self.timeout_ms, 1, 300000),
                                 (self.retries, 0, 10)):
            if type(value) is not int or not low <= value <= high:
                raise ValueError("Configurazione Gemini fuori intervallo")


@dataclass(frozen=True)
class Settings:
    gemini: GeminiConfig = field(default_factory=GeminiConfig)
    gemini_key: str = field(default="", repr=False)
    free_tier_confirmed: bool = False
    speech: SpeechConfig = field(default_factory=SpeechConfig)
    azure_key: str = field(default="", repr=False)
    data_root: Path = BASE_DIR / "results"
    monthly_limit: int = 450_000
    noise_seed: int = 42
    gt_output_tokens: int = 8192

    def __post_init__(self):
        if type(self.gt_output_tokens) is not int or not 1 <= self.gt_output_tokens <= 65536:
            raise ValueError("Limite output GT fuori intervallo")
        if type(self.monthly_limit) is not int or not 0 <= self.monthly_limit <= 500_000:
            raise ValueError("WORLDBENCH_TTS_MONTHLY_LIMIT deve essere tra 0 e 500000")
        if type(self.noise_seed) is not int:
            raise ValueError("WORLDBENCH_NOISE_SEED deve essere un intero")


def _read_env(path: Path) -> dict[str, str]:
    values = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            name, sep, value = line.partition("=")
            if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name.strip()):
                raise ValueError("Riga non valida nel .env di WorldBench")
            value = value.strip()
            if value.startswith(("'", '"')):
                if len(value) < 2 or not value.endswith(value[0]):
                    raise ValueError("Virgolette non valide nel .env di WorldBench")
                value = value[1:-1]
            else:
                value = value.split(" #", 1)[0].strip()
            values[name.strip()] = value
    return values


def load_settings(env_file: Path | None = None) -> Settings:
    """Ambiente di processo > .env del componente > default, senza alterare os.environ."""
    values = _read_env(env_file if env_file is not None else BASE_DIR / ".env")

    def get(name: str, default: str) -> str:
        return os.environ.get(name, values.get(name, default))

    def integer(name: str, default: int) -> int:
        try:
            return int(get(name, str(default)))
        except ValueError:
            raise ValueError(f"{name}: atteso un intero") from None

    root = Path(get("WORLDBENCH_DATA_ROOT", "results")).expanduser()
    confirmed = get("WORLDBENCH_GEMINI_FREE_CONFIRMED", "false").lower()
    if confirmed not in ("true", "false"):
        raise ValueError("WORLDBENCH_GEMINI_FREE_CONFIRMED: usare true o false")
    return Settings(
        gt_output_tokens=integer("WORLDBENCH_GT_OUTPUT_TOKENS", 8192),
        gemini_key=get("GEMINI_API_KEY", ""),
        free_tier_confirmed=confirmed == "true",
        gemini=GeminiConfig(
            model=get("WORLDBENCH_GEMINI_MODEL", "gemini-3.5-flash-lite"),
            temperature=float(get("WORLDBENCH_GEMINI_TEMPERATURE", "1")),
            max_tokens=integer("WORLDBENCH_GEMINI_MAX_TOKENS", 4096),
            timeout_ms=integer("WORLDBENCH_GEMINI_TIMEOUT_MS", 30000),
            retries=integer("WORLDBENCH_GEMINI_RETRIES", 2),
            default_snr=float(get("WORLDBENCH_DEFAULT_SNR_DB", "10")),
        ),
        speech=SpeechConfig(
            region=get("AZURE_SPEECH_REGION", "germanywestcentral"),
            voice=get("WORLDBENCH_TTS_VOICE", "it-IT-ElsaNeural"),
            language=get("WORLDBENCH_TTS_LANGUAGE", "it-IT"),
            rate_percent=integer("WORLDBENCH_TTS_RATE_PERCENT", 0),
            chunk_chars=integer("WORLDBENCH_TTS_CHUNK_CHARS", 1200),
        ),
        azure_key=get("AZURE_SPEECH_KEY", ""),
        data_root=(root if root.is_absolute() else BASE_DIR / root).resolve(),
        monthly_limit=integer("WORLDBENCH_TTS_MONTHLY_LIMIT", 450_000),
        noise_seed=integer("WORLDBENCH_NOISE_SEED", 42),
    )
