"""Client della Gemini Developer API per il generatore degli appunti."""
import os

import httpx

from .groq_gateway import ProviderError


class GeminiNotesGateway:
    def __init__(self, timeout: int):
        self.api_key = os.getenv("GEMINI_API_KEY", "").strip()
        if not self.api_key or self.api_key == "INSERISCI_LA_TUA_CHIAVE":
            raise ProviderError("GEMINI_API_KEY assente in aippunti/.env")
        self.timeout = timeout

    def generate(self, *, model: str, instructions: str, source_text: str,
                 max_tokens: int) -> dict:
        try:
            response = httpx.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                headers={"x-goog-api-key": self.api_key},
                json={
                    "systemInstruction": {"parts": [{"text": instructions}]},
                    "contents": [{"role": "user", "parts": [{"text": source_text}]}],
                    "generationConfig": {"maxOutputTokens": max_tokens},
                },
                timeout=self.timeout,
            )
        except httpx.RequestError as exc:
            raise ProviderError(f"Errore di rete verso Gemini: {type(exc).__name__}") from None
        if response.status_code != 200:
            message = "Quota o limite Gemini raggiunto" if response.status_code == 429 else "Richiesta Gemini non riuscita"
            raise ProviderError(f"{message} (HTTP {response.status_code})", status_code=response.status_code)
        try:
            data = response.json()
            candidate = (data.get("candidates") or [{}])[0]
            parts = (candidate.get("content") or {}).get("parts", [])
            content = "".join(part.get("text", "") for part in parts if not part.get("thought"))
            usage = data.get("usageMetadata") or {}
        except (ValueError, TypeError, AttributeError):
            raise ProviderError("Risposta Gemini non valida") from None
        if candidate.get("finishReason") != "STOP" or not content.strip():
            raise ProviderError("Gemini non ha restituito una bozza completa")
        return {
            "model": data.get("modelVersion") or model,
            "choices": [{"message": {"content": content}}],
            "usage": {
                "prompt_tokens": usage.get("promptTokenCount"),
                "completion_tokens": usage.get("candidatesTokenCount"),
                "total_tokens": usage.get("totalTokenCount"),
            },
        }
