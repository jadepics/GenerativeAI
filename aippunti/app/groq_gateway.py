"""Adapter per l'SDK ufficiale Groq: catalogo, chat e trascrizione."""
from __future__ import annotations

import os
from pathlib import Path

from groq import APIConnectionError, APIStatusError, Groq

BASE_URL = "https://api.groq.com"


class ProviderError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class GroqGateway:
    def __init__(self, *, api_key: str | None = None, timeout: int = 75):
        api_key = api_key or os.getenv("GROQ_API_KEY", "")
        if not api_key or api_key.startswith("gsk_INSERISCI"):
            raise ProviderError("GROQ_API_KEY assente: crea aippunti/.env e inserisci la tua chiave Groq")
        # L'engine applica e registra i retry entro il proprio limite di chiamate.
        self.client = Groq(api_key=api_key, base_url=BASE_URL, timeout=timeout, max_retries=0)

    @staticmethod
    def _request(execute, **kwargs) -> dict:
        try:
            response = execute(**kwargs)
        except APIStatusError as exc:
            status = exc.status_code
            if status == 403 and isinstance(exc.body, dict) and exc.body.get("error_code") in (1010, "1010"):
                raise ProviderError("Cloudflare ha bloccato l'accesso a Groq (HTTP 403, errore 1010)",
                                    status_code=status) from None
            # Il corpo dell'errore potrebbe contenere dati della richiesta.
            description = {
                400: "Richiesta non accettata (parametri, modello o tool calling)",
                401: "Chiave Groq non valida o revocata",
                403: "Accesso negato al modello o al progetto Groq",
                404: "Endpoint o modello non disponibile",
                413: "Audio oltre il limite di dimensione del provider",
                429: "Quota Groq esaurita o rate limit raggiunto",
                500: "Errore interno Groq",
                502: "Gateway Groq temporaneamente indisponibile",
                503: "Servizio Groq temporaneamente indisponibile",
                504: "Timeout del provider Groq",
            }.get(status, "Errore HTTP da Groq")
            raise ProviderError(f"{description} (HTTP {status})", status_code=status) from None
        except APIConnectionError as exc:
            raise ProviderError(f"Errore di rete o timeout verso Groq: {type(exc).__name__}") from None
        try:
            # Mantiene i campi originali per il tool calling e gli artefatti STT grezzi.
            result = response.json()
        except ValueError:
            raise ProviderError("Risposta Groq non JSON") from None
        if not isinstance(result, dict):
            raise ProviderError("Risposta Groq con struttura inattesa")
        return result

    def list_models(self) -> dict:
        return self._request(self.client.models.with_raw_response.list)

    def chat(self, *, model: str, messages: list[dict], tools: list[dict] | None = None,
             max_tokens: int = 1000) -> dict:
        options = {}
        if tools:
            options = {"tools": tools, "tool_choice": "auto"}
        return self._request(self.client.chat.completions.with_raw_response.create,
                             model=model, messages=messages, max_completion_tokens=max_tokens, **options)

    def transcribe(self, *, path: Path, model: str) -> dict:
        with path.open("rb") as audio:
            return self._request(self.client.audio.transcriptions.with_raw_response.create,
                                 file=(f"audio{path.suffix.lower()}", audio), model=model,
                                 response_format="verbose_json")
