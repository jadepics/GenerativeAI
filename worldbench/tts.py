"""Azure Speech REST in tempo reale, con interfaccia minima per i test offline."""

import re
from http.client import HTTPException
from pathlib import Path
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.sax.saxutils import escape, quoteattr

from .audio import SAMPLE_RATE, SAMPLE_WIDTH, write_pcm_wav, inspect_wav, AudioError
from .config import SpeechConfig

MAX_SEGMENT_SECONDS = 600
MAX_ACCEPTED_SEGMENT_SECONDS = 590
MAX_SSML_BYTES = 64_000  # margine conservativo anche rispetto al limite WebSocket
SEGMENTATION_VERSION = "natural_boundaries_v1"
AZURE_PROVIDER = "azure_speech_rest"
REST_OUTPUT_FORMAT = "raw-16khz-16bit-mono-pcm"


class TTSError(RuntimeError):
    """Generazione TTS interrotta."""


class TTSQuotaError(TTSError):
    """Limite locale raggiunto oppure Azure ha limitato le richieste."""


class TTSProvider(Protocol):
    name: str

    def check_ready(self) -> None: ...

    def synthesize(self, text: str, config: SpeechConfig, destination: Path) -> None: ...


def build_ssml(text: str, config: SpeechConfig) -> bytes:
    if not text.strip():
        raise TTSError("Lo script o il segmento non contiene testo da sintetizzare")
    if any(not (ord(c) in (9, 10, 13) or 32 <= ord(c) <= 0xD7FF
                or 0xE000 <= ord(c) <= 0xFFFD or 0x10000 <= ord(c) <= 0x10FFFF) for c in text):
        raise TTSError("Lo script contiene caratteri incompatibili con XML/SSML")
    content = escape(text, {"\r": "&#13;"})
    if config.rate_percent:
        content = f'<prosody rate="{config.rate_percent:+d}%">{content}</prosody>'
    body = (f'<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" '
            f'xml:lang={quoteattr(config.language)}><voice name={quoteattr(config.voice)}>'
            f'{content}</voice></speak>').encode("utf-8")
    if len(body) > MAX_SSML_BYTES:
        raise TTSError("Segmento SSML troppo grande")
    return body


def segment_script(text: str, config: SpeechConfig) -> tuple[str, ...]:
    """Mantiene tutti i caratteri e cerca preferibilmente confini naturali."""
    if not text.strip():
        raise TTSError("Script vuoto")
    segments = []
    start = 0
    limit = config.chunk_chars
    last_nonspace = len(text.rstrip()) - 1
    while start < len(text):
        end = min(start + limit, len(text))
        if end < len(text):
            window = text[start:end]
            for pattern in (r"(?:\r?\n){2,}", r"[.!?…][\s]+", r"\s+"):
                candidates = [m.end() for m in re.finditer(pattern, window)
                              if m.end() >= max(1, limit // 2)]
                if candidates:
                    end = start + candidates[-1]
                    break
            # Accoda gli spazi finali al segmento precedente, quando rientrano nel limite.
            if end > last_nonspace and len(text) - start <= limit:
                end = len(text)
        segment = text[start:end]
        # Se il resto contiene solo spazi, sposta l'ultimo carattere pronunciabile
        # nel segmento finale, se entrambi i segmenti restano validi.
        if end < len(text) and end > last_nonspace:
            if start < last_nonspace and len(text) - last_nonspace <= limit:
                end = last_nonspace
                segment = text[start:end]
        build_ssml(segment, config)
        segments.append(segment)
        start = end
    return tuple(segments)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class AzureSpeechTTS:
    name = AZURE_PROVIDER

    def __init__(self, key: str):
        self._key = key

    def check_ready(self) -> None:
        if not self._key.strip():
            raise TTSError("AZURE_SPEECH_KEY mancante: inserirla nel .env locale")
        if "\r" in self._key or "\n" in self._key:
            raise TTSError("AZURE_SPEECH_KEY non valida")

    def synthesize(self, text: str, config: SpeechConfig, destination: Path) -> None:
        self.check_ready()
        if len(text) > config.chunk_chars:
            raise TTSError("Segmento oltre il limite di caratteri configurato")
        request = Request(
            f"https://{config.region}.tts.speech.microsoft.com/cognitiveservices/v1",
            data=build_ssml(text, config), method="POST",
            headers={"Ocp-Apim-Subscription-Key": self._key,
                     "Content-Type": "application/ssml+xml",
                     "X-Microsoft-OutputFormat": REST_OUTPUT_FORMAT,
                     "User-Agent": "WorldBench"},
        )
        max_bytes = MAX_SEGMENT_SECONDS * SAMPLE_RATE * SAMPLE_WIDTH
        try:
            with build_opener(_NoRedirect()).open(request, timeout=120) as response:
                if response.status != 200:
                    raise TTSError(f"Azure Speech HTTP {response.status}")
                mime = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                if not (mime.startswith("audio/") or mime == "application/octet-stream"):
                    raise TTSError("Azure Speech non ha restituito un contenuto audio")
                pcm = response.read(max_bytes + 1)
                expected = response.headers.get("Content-Length")
                if expected is not None and int(expected) != len(pcm):
                    raise TTSError("Risposta Azure incompleta o oltre il limite")
                if len(pcm) >= MAX_ACCEPTED_SEGMENT_SECONDS * SAMPLE_RATE * SAMPLE_WIDTH:
                    raise TTSError("Risposta al limite di durata Azure: possibile troncamento")
                if pcm.startswith(b"RIFF"):
                    raise TTSError("Azure Speech ha restituito un contenitore anziché PCM grezzo")
        except HTTPError as exc:
            if exc.code in (402, 429):
                raise TTSQuotaError(f"Azure Speech HTTP {exc.code}: quota o capacità non disponibile") from None
            raise TTSError(f"Azure Speech HTTP {exc.code}") from None
        except (URLError, OSError, ValueError, HTTPException, TimeoutError) as exc:
            raise TTSError(f"Errore di trasporto Azure Speech ({type(exc).__name__})") from None
        try:
            write_pcm_wav(destination, pcm)
            inspect_wav(destination)
        except (OSError, AudioError) as exc:
            raise TTSError("Risposta Azure non salvabile come WAV PCM valido") from exc
