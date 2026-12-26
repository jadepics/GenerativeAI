"""Versioni private delle interpretazioni, con controllo di integrità e retry selettivi."""

import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from .artifacts import cache_lock, new_directory, sha256_bytes, utc_now, write_json
from .config import Settings
from .gemini import API_VERSION, MAX_WAIT, GeminiProvider, classify_error
from .interpretation import (Generation, Interpretation, InterpretationError, InterpretationFormatError,
                             LLMProvider, ProviderError, RESPONSE_SCHEMA, build_prompt, parse_response)
from .models import Scenario


def _digest(data: object) -> str:
    return sha256_bytes(json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False).encode())


@dataclass(frozen=True)
class InterpretationResult:
    interpretation: Interpretation
    version: Path
    reused: bool
    attempts: tuple[dict, ...]


def _recover(folder: Path, identity: dict, scenario: Scenario) -> Interpretation | None:
    try:
        record = json.loads((folder / "complete.json").read_text(encoding="utf-8"))
        if not isinstance(record, dict) or _digest(record) != (folder / "sha256").read_text(encoding="ascii"):
            return None
        if record["identity"] != identity or record["version"] != folder.name:
            return None
        # Ricalcola i default dalla risposta originaria e collega i riferimenti locali correnti.
        result = parse_response(record["response"], scenario, identity["parameters"]["default_snr"])
        saved = record["decisions"]
        sources = [{"file": item["file"], "role": item["role"]} for item in saved["scenario"]["sources"]]
        if sources != identity["sources"] or saved["scenario"]["instruction"] != scenario.instruction:
            return None
        if result.to_dict()["private"] != saved["private"] or result.public_data() != saved["public"]:
            return None
        return result
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return None


def interpret_cached(scenario: Scenario, settings: Settings, *, provider: LLMProvider | None = None,
                     regenerate: bool = False) -> InterpretationResult:
    provider = provider if provider is not None else GeminiProvider(settings)
    prompt = build_prompt(scenario)
    cfg = settings.gemini
    identity = {
        "provider": provider.name, "sdk": provider.version, "api": API_VERSION,
        "parameters": asdict(cfg), "prompt": prompt, "schema": RESPONSE_SCHEMA,
        "validation_version": 1,
    }
    # I riferimenti dichiarati distinguono anche file omonimi in directory diverse.
    # I percorsi risolti e gli ID generati non identificano la decisione semantica.
    identity["sources"] = [{"file": src.file, "role": src.role} for src in scenario.sources]
    key = _digest(identity)
    root = settings.data_root / "interpretations" / key
    with cache_lock(root):
        event = new_directory(root / "requests")
        write_json(event / "start.json", {"time": utc_now(), "scenario_id": scenario.scenario_id,
                                         "key": key, "regenerate": regenerate})
        if not regenerate:
            for folder in sorted((root / "versions").glob("*"), reverse=True):
                result = _recover(folder, identity, scenario)
                if result is not None:
                    write_json(event / "result.json", {"status": "reused", "version": folder.name, "attempts": []})
                    return InterpretationResult(result, folder, True, ())

        folder = new_directory(root / "versions")
        write_json(folder / "identity.json", identity)
        attempts = []
        for number in range(1, cfg.retries + 2):
            start = time.monotonic()
            row = {"attempt": number, "time": utc_now(), "provider": provider.name, "model": cfg.model}
            try:
                try:
                    raw = provider.generate(prompt)
                except ProviderError as error:
                    row.update(tokens=getattr(error, "tokens", None),
                               model_version=getattr(error, "model_version", None))
                    raise
                except Exception as exc:
                    raise classify_error(exc) from None
                if isinstance(raw, Generation):
                    row.update(model_version=raw.model_version, tokens=raw.tokens)
                    raw = raw.text
                result = parse_response(raw, scenario, cfg.default_snr)
            except InterpretationError as exc:
                retry = isinstance(exc, InterpretationFormatError)
                delay = min(2 ** (number - 1), MAX_WAIT)
                if isinstance(exc, ProviderError):
                    retry = exc.transient
                    row["http_code"] = exc.code
                    if exc.delay is not None:
                        delay = max(delay, exc.delay)
                retry = retry and number <= cfg.retries and delay <= MAX_WAIT
                row.update(status="error", error_type=type(exc).__name__,
                           reason=str(exc) if not isinstance(exc, ProviderError) else "errore_provider",
                           retry_seconds=delay if retry else None, duration_seconds=time.monotonic() - start)
                if isinstance(exc, ProviderError) and str(exc) in {
                    "quota_esaurita", "quota_indeterminata", "rate_limit", "rete_o_timeout",
                    "servizio_temporaneo", "autenticazione", "accesso_negato", "modello_non_disponibile",
                    "verificare_piano_gratuito_e_chiave", "installare_worldbench_requirements",
                    "versione_sdk_incompatibile", "risposta_bloccata_o_non_disponibile", "richiesta_non_valida"
                }:
                    row["reason"] = str(exc)
                attempts.append(row)
                write_json(event / f"attempt_{number}.json", row)
                if not retry:
                    write_json(event / "result.json", {"status": "failed", "version": folder.name,
                                                       "attempts": attempts})
                    if isinstance(exc, ProviderError):
                        raise ProviderError(row["reason"], code=exc.code) from None
                    raise
                time.sleep(delay)
                continue

            row.update(status="validated", duration_seconds=time.monotonic() - start)
            attempts.append(row)
            write_json(event / f"attempt_{number}.json", row)
            record = {"identity": identity, "version": folder.name, "created": utc_now(),
                      "response": raw, "decisions": result.to_dict(), "attempts": attempts}
            write_json(folder / "complete.json", record)
            with (folder / "sha256").open("x", encoding="ascii") as marker:
                marker.write(_digest(record))
            write_json(event / "result.json", {"status": "generated", "version": folder.name,
                                               "attempts": attempts})
            return InterpretationResult(result, folder, False, tuple(attempts))
