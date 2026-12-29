"""Client Workers AI per la generazione degli appunti."""
import os
import re

import httpx

from .groq_gateway import ProviderError


class CloudflareNotesGateway:
    def __init__(self, timeout: int):
        account_id = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
        if not re.fullmatch(r"[a-fA-F0-9]{32}", account_id):
            raise ProviderError("Imposta un CLOUDFLARE_ACCOUNT_ID valido in aippunti/.env")
        self.api_token = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
        if not self.api_token or self.api_token == "INSERISCI_IL_TOKEN":
            raise ProviderError("CLOUDFLARE_API_TOKEN assente in aippunti/.env")
        self.url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1/chat/completions"
        self.timeout = timeout

    def chat(self, *, model: str, messages: list[dict], max_tokens: int) -> dict:
        try:
            response = httpx.post(
                self.url,
                headers={"Authorization": f"Bearer {self.api_token}"},
                json={"model": model, "messages": messages, "max_tokens": max_tokens},
                timeout=self.timeout,
            )
        except httpx.RequestError as exc:
            raise ProviderError(f"Errore di rete verso Cloudflare: {type(exc).__name__}") from None
        if response.status_code != 200:
            reason = {
                401: "Token Cloudflare non valido",
                403: "Accesso negato a Cloudflare Workers AI",
                429: "Quota o capacità Cloudflare Workers AI raggiunta",
            }.get(response.status_code, "Richiesta a Cloudflare Workers AI non riuscita")
            raise ProviderError(f"{reason} (HTTP {response.status_code})", status_code=response.status_code)
        try:
            data = response.json()
        except ValueError:
            raise ProviderError("Risposta Cloudflare non JSON") from None
        choices = data.get("choices") if isinstance(data, dict) else None
        if (not isinstance(choices, list) or not choices or not isinstance(choices[0], dict)
                or not isinstance(choices[0].get("message"), dict)):
            raise ProviderError("Risposta Cloudflare senza un risultato per gli appunti")
        return data
