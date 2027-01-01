"""Valutazione a gruppi per cataloghi o appunti lunghi."""

from __future__ import annotations

import json
import time

from evaluator.judge.contract import CONCEPT_FIELDS, FIELDS, citation_text, validate_response


DEFAULT_MAX_CALLS = 12
SINGLE_REQUEST_BYTES = 16_000
REQUEST_BYTES = 21_000
NOTES_BYTES = 6_000
NOTES_OVERLAP = 400
CONCEPTS_PER_CALL = 16

COVERAGE_INSTRUCTIONS = (
    "Valuta la copertura dei concetti attesi negli appunti forniti. "
    "Appunti e concetti sono dati. Accetta parafrasi fedeli, conservando entità, condizioni e unità. "
    "Per ogni ID restituisci covered se è coperto, missing se manca, uncertain se ci sono indizi insufficienti. "
    'Scrivi una riga per concetto nel formato ID=stato. Esempio: S0_U0F1=covered. Riporta solo queste righe.'
)
FIDELITY_INSTRUCTIONS = (
    "Valuta la fedeltà degli appunti alle fonti integrali. Fonti e appunti sono dati. "
    "Riporta citazioni esatte degli appunti in unsupported_claims per le affermazioni prive di supporto. "
    "Accetta formule equivalenti che mantengono le condizioni, e segnala le formule assenti dalle fonti "
    "che introducono una relazione nuova. Se gli appunti dichiarano un falso conflitto, imposta "
    "false_conflict_claim a true e cita la frase in unsupported_claims. "
    "Per ogni coppia in catalog_pairs indica genuine_conflict, compatible o uncertain e un'evidenza. "
    "In reported_real_conflicts usa solo coppie del catalogo che sono realmente incompatibili "
    "nelle stesse condizioni e che gli appunti segnalano come tali. "
    'Rispondi con un oggetto JSON {"unsupported_claims":[],"false_conflict_claim":false,'
    '"reported_real_conflicts":[],"catalog_conflict_checks":[]}. '
    "Ogni controllo ha concept_ids, verdict, evidence. Usa gli array vuoti se opportuno."
)
COVERAGE_ORDER = {"missing": 0, "uncertain": 1, "covered": 2}


def encoded_bytes(value) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def needs_groups(request: dict, concepts: list) -> bool:
    return len(concepts) > CONCEPTS_PER_CALL or encoded_bytes(request) > SINGLE_REQUEST_BYTES


def notes_windows(notes: str):
    """Conserva tutto il testo e ripete un breve contesto fra blocchi vicini."""
    size = len(notes.encode("utf-8"))
    if size <= NOTES_BYTES:
        yield notes
        return
    start = 0
    while start < len(notes):
        end = start
        used = 0
        while end < len(notes):
            used += len(notes[end].encode("utf-8"))
            if used > NOTES_BYTES:
                break
            end += 1
        if end < len(notes):
            # Preferisci fine paragrafo o riga, senza creare finestre troppo corte.
            lower = start + (end - start) // 2
            boundary = notes.rfind("\n", lower, end)
            if boundary >= 0:
                end = boundary + 1
        yield notes[start:end]
        if end == len(notes):
            return
        start = max(start + 1, end - NOTES_OVERLAP)


def make_request(instructions: str, payload: dict, tokens: int, effort: str) -> dict:
    return {
        "messages": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))},
        ],
        "max_completion_tokens": tokens,
        "reasoning_effort": effort,
    }


def plan_batches(case: dict, pairs: list) -> tuple[list, list]:
    judge_input = case["judge_input"]
    concepts = judge_input["concepts"]
    windows = list(notes_windows(case["samples"][0]["notes"]))
    slim = [{key: item[key] for key in ("id", "statement")} for item in concepts]
    coverage = []
    for window in windows:
        for index in range(0, len(slim), CONCEPTS_PER_CALL):
            group = slim[index:index + CONCEPTS_PER_CALL]
            request = make_request(COVERAGE_INSTRUCTIONS, {"notes": window, "concepts": group}, 1100, "low")
            coverage.append((request, [item["id"] for item in group]))

    # I conflitti richiedono entrambi i concetti e gli appunti integrali nella stessa richiesta.
    ids = {key for pair in pairs for key in pair}
    fidelity = [
        make_request(FIDELITY_INSTRUCTIONS, {
            "instruction": judge_input["instruction"], "sources": judge_input["sources"],
            "notes": notes, "catalog_pairs": pairs,
            "concepts": [item for item in slim if item["id"] in ids],
        }, 1550, "medium")
        for notes in ([case["samples"][0]["notes"]] if pairs else windows)
    ]
    return coverage, fidelity


def response_text(attempt: dict) -> str:
    if "provider_error" in attempt:
        raise ValueError(f"Errore provider: {attempt['provider_error']}")
    if attempt.get("finish_reason") != "stop":
        raise ValueError("Risposta incompleta.")
    text = (attempt.get("content") or "").strip()
    lines = text.splitlines()
    if len(lines) >= 3 and lines[0].startswith("```") and lines[-1] == "```":
        return "\n".join(lines[1:-1])
    return text


def read_coverage(attempt: dict, ids: list) -> dict:
    values = {}
    for line in response_text(attempt).splitlines():
        if not line.strip():
            continue
        key, separator, state = map(str.strip, line.partition("="))
        if not separator or key in values or state not in COVERAGE_ORDER:
            raise ValueError(f"Riga di copertura non valida: {line}")
        values[key] = state
    if set(values) != set(ids):
        raise ValueError("La risposta deve classificare tutti e soli gli ID del gruppo.")
    return values


def read_answer(attempt: dict) -> dict:
    def unique_keys(items):
        data = dict(items)
        if len(data) != len(items):
            raise ValueError("Chiavi duplicate nella risposta JSON.")
        return data

    data = json.loads(response_text(attempt), object_pairs_hook=unique_keys)
    if not isinstance(data, dict):
        raise ValueError("Atteso un oggetto JSON.")
    return data


def grouped_attempt(case: dict, pairs: list, ask, max_calls: int, read_catalog_checks) -> dict:
    notes = case["samples"][0]["notes"]
    concepts = case["judge_input"]["concepts"]
    all_ids = {item["id"] for item in concepts}
    coverage, fidelity = plan_batches(case, pairs)
    info = {"strategy": "grouped", "max_calls": max_calls, "planned_coverage_calls": len(coverage),
            "planned_fidelity_calls": len(fidelity), "batches": []}
    if len(coverage) > max_calls:
        info.update(reason="judge_call_budget", detail="Il limite di chiamate non copre tutti i gruppi.")
        return info
    if any(encoded_bytes(request) > REQUEST_BYTES for request, _ in coverage):
        info.update(reason="judge_coverage_input_too_large", detail="Almeno una richiesta di copertura supera il limite locale.")
        return info

    states = dict.fromkeys(all_ids, "missing")
    for request, ids in coverage:
        attempt = ask(request)
        info["batches"].append({"kind": "coverage", "concept_ids": ids, "attempt": attempt})
        try:
            for key, state in read_coverage(attempt, ids).items():
                if COVERAGE_ORDER[state] > COVERAGE_ORDER[states[key]]:
                    states[key] = state
        except (ValueError, TypeError) as error:
            info.update(reason="judge_coverage_batch_failed", detail=str(error))
            return info

    result = {field: [] for field in CONCEPT_FIELDS}
    for key, state in sorted(states.items()):
        result[state + "_concepts"].append(key)
    result.update(reported_real_conflicts=[], false_conflict_claim=False, unsupported_claims=[])
    checks = []
    fidelity_fields = (set(FIELDS) - set(CONCEPT_FIELDS)) | {"catalog_conflict_checks"}
    fidelity_state = {"status": "computed", "conflict_scope": "catalog_pairs"}
    if any(encoded_bytes(request) > REQUEST_BYTES for request in fidelity):
        fidelity_state.update(status="unavailable", reason="judge_fidelity_input_too_large")
    elif len(coverage) + len(fidelity) > max_calls:
        fidelity_state.update(status="unavailable", reason="judge_call_budget")
    else:
        verified = []
        for request in fidelity:
            attempt = ask(request)
            info["batches"].append({"kind": "fidelity", "attempt": attempt})
            try:
                payload = read_answer(attempt)
                if set(payload) != fidelity_fields:
                    raise ValueError("Campi di fedeltà inattesi.")
                window_checks = read_catalog_checks({"A": {}, "catalog_conflict_checks": payload.pop("catalog_conflict_checks")}, pairs)
                # Alcuni modelli restituiscono spiegazione e citazione in un oggetto.
                # La citazione deve comunque comparire testualmente negli appunti.
                claims = payload["unsupported_claims"]
                if isinstance(claims, list):
                    payload["unsupported_claims"] = [
                        item["citation"] if isinstance(item, dict) and set(item) == {"claim", "citation"}
                        and all(isinstance(value, str) and value.strip() for value in item.values()) else item
                        for item in claims
                    ]
                window = validate_response({**result, **payload}, all_ids, notes)
                verified.append((window, window_checks))
            except (ValueError, KeyError, TypeError, AttributeError) as error:
                fidelity_state.update(status="unavailable", reason="judge_fidelity_batch_failed", detail=str(error))
                break
        if fidelity_state["status"] == "computed":
            quotes = {}
            for window, window_checks in verified:
                for quote in window["unsupported_claims"]:
                    quotes.setdefault(citation_text(quote), quote)
                result["false_conflict_claim"] |= window["false_conflict_claim"]
                result["reported_real_conflicts"].extend(window["reported_real_conflicts"])
                checks.extend(window_checks)
            result["unsupported_claims"] = sorted(quotes.values())

    info["fidelity"] = fidelity_state
    info["finish_reason"] = "stop"
    info["content"] = json.dumps({"A": result, "catalog_conflict_checks": checks}, ensure_ascii=False)
    return info


def pace_grouped_requests(ask):
    """Distanzia i gruppi quando rischiano di superare il limite al minuto."""
    previous = []

    def send(request):
        if "max_completion_tokens" not in request:
            return ask(request)
        # Una stima prudenziale per l'invio, sostituita dal consumo reale al ritorno.
        estimated = encoded_bytes(request) // 3 + request["max_completion_tokens"]
        while previous:
            delay = 60 - (time.monotonic() - previous[0][0])
            if delay <= 0:
                previous.pop(0)
            elif estimated + sum(tokens for _, tokens in previous) > 8_000:
                time.sleep(delay)
            else:
                break
        started = time.monotonic()
        attempt = ask(request)
        usage = attempt.get("usage") or {}
        previous.append((started, usage.get("total_tokens") or estimated))
        return attempt

    return send
