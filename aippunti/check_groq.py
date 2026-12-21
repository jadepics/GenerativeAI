"""Controllo non-generativo della connessione e dei modelli disponibili su Groq.

Esegue GET /models. Non trascrive audio e non crea chat completion.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from app.groq_gateway import GroqGateway, ProviderError


def main() -> int:
    from dotenv import load_dotenv
    app_dir = Path(__file__).resolve().parent
    load_dotenv(app_dir / ".env")
    api_key = os.getenv("GROQ_API_KEY", "")
    if not api_key or api_key.startswith("gsk_INSERISCI"):
        print("ERRORE: imposta GROQ_API_KEY in aippunti/.env")
        return 2
    try:
        data = GroqGateway(api_key=api_key, timeout=20).list_models()
    except ProviderError as exc:
        print(f"ERRORE: {exc}")
        return 1
    available = {m.get("id") for m in data.get("data", []) if isinstance(m, dict)}
    catalog = json.loads((app_dir / "config" / "models.json").read_text(encoding="utf-8"))
    configured = os.getenv("AIPPUNTI_ORCHESTRATOR_MODEL", "openai/gpt-oss-120b")
    print("Connessione Groq: OK")
    print(f"Modello orchestratore: {configured} -> {'OK' if configured in available else 'NON DISPONIBILE'}")
    for role, models in (("STT", catalog["stt_models"]), ("Appunti", catalog["notes_models"])):
        for model in models:
            print(f"Modello {role}: {model} -> {'OK' if model in available else 'NON DISPONIBILE'}")
    return 0 if configured in available else 1


if __name__ == "__main__":
    raise SystemExit(main())
