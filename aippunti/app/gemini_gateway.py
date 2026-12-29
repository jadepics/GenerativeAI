"""Client della Gemini Developer API per orchestrazione e appunti."""
import os

import httpx

from .groq_gateway import ProviderError


class GeminiNotesGateway:
    def __init__(self, timeout: int):
        self.api_key = os.getenv("GEMINI_API_KEY", "").strip()
        if not self.api_key or self.api_key == "INSERISCI_LA_TUA_CHIAVE":
            raise ProviderError("GEMINI_API_KEY assente in aippunti/.env")
        self.timeout = timeout

    def chat(self, *, model: str, messages: list[dict], tools: list[dict],
             max_tokens: int) -> dict:
        # L'endpoint ufficiale compatibile conserva il protocollo tool calling della v2.
        return self._post(
            "openai/chat/completions",
            {"Authorization": f"Bearer {self.api_key}"},
            {"model": model, "messages": messages, "tools": tools, "tool_choice": "auto",
             "max_completion_tokens": max_tokens, "reasoning_effort": "low"},
        )

    def _post(self, endpoint: str, headers: dict, body: dict) -> dict:
        try:
            response = httpx.post(
                f"https://generativelanguage.googleapis.com/v1beta/{endpoint}",
                headers=headers, json=body, timeout=self.timeout,
            )
        except httpx.RequestError as exc:
            raise ProviderError(f"Errore di rete verso Gemini: {type(exc).__name__}") from None
        if response.status_code != 200:
            message = "Quota o limite Gemini raggiunto" if response.status_code == 429 else "Richiesta Gemini non riuscita"
            raise ProviderError(f"{message} (HTTP {response.status_code})", status_code=response.status_code)
        try:
            data = response.json()
        except ValueError:
            raise ProviderError("Risposta Gemini non JSON") from None
        if not isinstance(data, dict):
            raise ProviderError("Risposta Gemini non valida")
        return data

    def generate(self, *, model: str, instructions: str, source_text: str,
                 max_tokens: int) -> dict:
        data = self._post(
            f"models/{model}:generateContent",
            {"x-goog-api-key": self.api_key},
            {
                "systemInstruction": {"parts": [{"text": instructions}]},
                "contents": [{"role": "user", "parts": [{"text": source_text}]}],
                "generationConfig": {"maxOutputTokens": max_tokens},
            },
        )
        try:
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
