"""Un'unica chiamata Gemini Developer API per tentativo, senza tool o fallback."""

import math
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from .config import Settings
from .interpretation import Generation, ProviderError, RESPONSE_SCHEMA

SDK_VERSION = "3.12.0"
API_VERSION = "v1beta"
MAX_WAIT = 30


def _retry_delay(error: Exception, details: dict) -> float | None:
    hints = []
    headers = getattr(getattr(error, "response", None), "headers", {})
    header = headers.get("Retry-After") or headers.get("retry-after")
    if header is not None:
        try:
            delay = float(header)
        except ValueError:
            try:
                delay = (parsedate_to_datetime(header) - datetime.now(timezone.utc)).total_seconds()
            except (ValueError, TypeError, OverflowError):
                return math.inf
        hints.append(delay)
    for item in details.get("details", []) or []:
        if isinstance(item, dict) and item.get("@type", "").endswith("RetryInfo"):
            value = item.get("retryDelay", "")
            if not isinstance(value, str) or not re.fullmatch(r"[0-9]+(?:[.][0-9]+)?s", value):
                return math.inf
            hints.append(float(value[:-1]))
    if any(not math.isfinite(v) for v in hints):
        return math.inf
    return max(hints) if hints else None


def _diagnostics(exc: Exception) -> dict:
    """Solo estratti canonici e identificativi strutturati, mai il payload grezzo."""
    payload = getattr(exc, "details", None)
    info = payload.get("error", payload) if isinstance(payload, dict) else {}
    if not isinstance(info, dict):
        info = {}
    headers = getattr(getattr(exc, "response", None), "headers", None) or {}
    fields = {}
    message = info.get("message") or getattr(exc, "message", None)
    if isinstance(message, str):
        # Consentire solo frasi note; eventuali suffissi possono contenere dati privati.
        for phrase in ("The model is overloaded", "The service is currently unavailable",
                       "Service unavailable", "The model is currently unavailable",
                       "This model is currently experiencing high demand",
                       "The model is currently experiencing high demand",
                       "The service is currently overloaded", "Internal error encountered",
                       "Resource exhausted", "Deadline exceeded", "Invalid API key",
                       "API key not valid", "Too many requests"):
            if re.match(re.escape(phrase) + r"(?:[.,:!]|$)", message.strip(), re.I):
                fields["provider_message"] = phrase
                break
    status = info.get("status")
    if status in ("UNAVAILABLE", "INTERNAL", "DEADLINE_EXCEEDED", "RESOURCE_EXHAUSTED",
                  "UNAUTHENTICATED", "PERMISSION_DENIED", "INVALID_ARGUMENT"):
        fields["provider_status"] = status
    candidates = [info.get("requestId"), info.get("request_id"), getattr(exc,"request_id",None)]
    for detail in info.get("details", []) or []:
        if isinstance(detail, dict) and detail.get("@type") == "type.googleapis.com/google.rpc.RequestInfo":
            candidates.append(detail.get("requestId"))
    for name in ("X-Request-Id", "X-Goog-Request-Id", "X-Goog-Request-ID"):
        candidates.append(headers.get(name) or headers.get(name.lower()))
    for value in candidates:
        if isinstance(value,str) and re.fullmatch(
                r"(?:req(?:uest)?[-_])?[0-9a-fA-F]{1,64}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}",value):
            fields["request_id"] = value
            break
    raw = headers.get("Retry-After") or headers.get("retry-after")
    if isinstance(raw,str):
        if re.fullmatch(r"[0-9]{1,10}(?:[.][0-9]{1,6})?",raw.strip()):
            fields["retry_after"] = raw.strip()
        elif re.fullmatch(r"[A-Za-z]{3}, \d{2} [A-Za-z]{3} \d{4} \d{2}:\d{2}:\d{2} GMT",raw):
            try:
                fields["retry_after"] = parsedate_to_datetime(raw).isoformat()
            except (TypeError, ValueError, OverflowError):
                pass
    return fields


def classify_error(exc: Exception) -> ProviderError:
    error = _classify_error(exc)
    error.diagnostics = _diagnostics(exc)
    return error


def _classify_error(exc: Exception) -> ProviderError:
    code = getattr(exc, "code", None)
    payload = getattr(exc, "details", {})
    info = payload.get("error", payload) if isinstance(payload, dict) else {}
    if not isinstance(info, dict):
        info = {}
    delay = _retry_delay(exc, info)
    if code == 429:
        evidence = str(info).lower()
        if (re.search(r"perday|permonth|per_day|per_month|daily|monthly|per day|per month|limit[:=] *0\b", evidence)
                or any(str(v.get("quotaValue")) == "0" for item in info.get("details", []) or []
                       if isinstance(item, dict) for v in item.get("violations", []) if isinstance(v, dict))):
            return ProviderError("quota_esaurita", code=429)
        if delay is None and not re.search(r"perminute|per_minute|per minute|persecond|rate.limit", evidence):
            return ProviderError("quota_indeterminata", code=429)
        reason = "rate_limit"
    elif code in (408, 500, 502, 503, 504):
        reason = "servizio_temporaneo"
    elif isinstance(exc, (TimeoutError, ConnectionError)) or any(
        cls.__name__ in {"TimeoutException", "NetworkError", "RemoteProtocolError"}
        and cls.__module__.split(".")[0] in {"httpx", "httpx2"} for cls in type(exc).__mro__
    ):
        reason = "rete_o_timeout"
    else:
        return ProviderError({400: "richiesta_non_valida", 401: "autenticazione", 403: "accesso_negato",
                              404: "modello_non_disponibile"}.get(code, "errore_non_transitorio"),
                             code=code if type(code) is int else None)
    return ProviderError(reason, transient=True, delay=delay, code=code)


class GeminiProvider:
    name = "google-gemini"
    version = SDK_VERSION

    def __init__(self, settings: Settings):
        self.settings = settings

    def generate(self, prompt: str) -> Generation:
        return self.structured(prompt, RESPONSE_SCHEMA)

    def structured(self, prompt, schema, pdf=None) -> Generation:
        if self.settings.free_tier_confirmed is not True or not self.settings.gemini_key.strip():
            raise ProviderError("verificare_piano_gratuito_e_chiave")
        try:
            from google import genai
            from google.genai import types
        except ImportError:
            raise ProviderError("installare_worldbench_requirements") from None
        if genai.__version__ != SDK_VERSION:
            raise ProviderError("versione_sdk_incompatibile")
        cfg = self.settings.gemini
        try:
            http = types.HttpOptions(
                api_version=API_VERSION, base_url="https://generativelanguage.googleapis.com",
                timeout=cfg.timeout_ms, retry_options=types.HttpRetryOptions(attempts=1),
            )
            with genai.Client(vertexai=False, api_key=self.settings.gemini_key, http_options=http) as client:
                response = client.models.generate_content(
                    model=cfg.model, contents=prompt if pdf is None else [prompt, types.Part.from_bytes(data=pdf, mime_type="application/pdf")],
                    config=types.GenerateContentConfig(
                        temperature=cfg.temperature, max_output_tokens=cfg.max_tokens,
                        response_mime_type="application/json", response_json_schema=schema,
                        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
                    ),
                )
        except Exception as exc:
            error = classify_error(exc)
            error.diagnostics["timeout_ms"] = cfg.timeout_ms
            raise error from None

        usage = response.usage_metadata
        tokens = {name: getattr(usage, name) for name in (
            "prompt_token_count", "candidates_token_count", "cached_content_token_count", "tool_use_prompt_token_count", "thoughts_token_count", "total_token_count"
        ) if type(getattr(usage, name, None)) is int}
        def unusable(reason):
            error = ProviderError(reason)
            error.tokens = tokens or None
            error.model_version = response.model_version
            return error

        candidates = response.candidates or []
        if not candidates or candidates[0].finish_reason not in ("STOP", "MAX_TOKENS"):
            raise unusable("risposta_bloccata_o_non_disponibile")
        if pdf is not None or schema is not RESPONSE_SCHEMA:
            if candidates[0].finish_reason != "STOP":
                raise unusable("risposta_troncata")
        return Generation(response.text or "", response.model_version, tokens or None)
