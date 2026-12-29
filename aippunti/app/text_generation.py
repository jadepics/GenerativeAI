"""Formato condiviso per le richieste di testo ai provider LLM."""
from .groq_gateway import ProviderError


def request_text(gateway, *, provider: str, model: str, instructions: str,
                 user_content: str, max_tokens: int) -> dict:
    if provider == "gemini":
        return gateway.generate(model=model, instructions=instructions,
                                source_text=user_content, max_tokens=max_tokens)
    return gateway.chat(
        model=model,
        messages=[
            {"role": "system", "content": instructions},
            {"role": "user", "content": user_content},
        ],
        max_tokens=max_tokens,
    )


def response_text(result: dict) -> str:
    choice = (result.get("choices") or [{}])[0]
    if choice.get("finish_reason") == "length":
        raise ProviderError("Il modello ha raggiunto il limite di output prima di completare il testo")
    content = (choice.get("message") or {}).get("content")
    if not isinstance(content, str) or not content.strip():
        raise ProviderError("Il modello non ha restituito un testo valido")
    return content
