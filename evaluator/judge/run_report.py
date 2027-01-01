"""Valutazione semantica e completezza per i run associati a WorldBench."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Callable

from evaluator.judge.contract import RUBRIC_VERSION, validate_response
from evaluator.judge.long_run import DEFAULT_MAX_CALLS, grouped_attempt, needs_groups
from evaluator.judge.pilot import MODEL, build_request, call_groq
from evaluator.judge.run_inputs import build_run_case
from evaluator.worldbench_input import GroundTruth, json_digest, read_json_object

VERDICTS = ("genuine_conflict", "compatible", "uncertain")
METRIC_NAMES = ("completeness_simple", "completeness_weighted")


@dataclass(frozen=True)
class RunJudgeOptions:
    preparation_path: Path | None = None
    response_path: Path | None = None
    ask: Callable[[dict], dict] | None = None
    max_calls: int = DEFAULT_MAX_CALLS


def request_online_judge(request: dict, env_file: Path) -> dict:
    try:
        from dotenv import dotenv_values
        from groq import Groq
    except ImportError:
        return {"provider_error": {"type": "missing_judge_dependencies"}}
    api_key = dotenv_values(env_file).get("GROQ_API_KEY")
    if not api_key or api_key.startswith("gsk_INSERISCI"):
        return {"provider_error": {"type": "missing_groq_key"}}
    with Groq(api_key=api_key, base_url="https://api.groq.com", timeout=60, max_retries=0) as client:
        return call_groq(client, request)


def catalog_pairs(concepts: list) -> list:
    return [list(pair) for pair in sorted({
        tuple(sorted((concept["id"], other)))
        for concept in concepts for other in concept["conflicts"]
    })]


def build_run_request(case: dict, pairs: list) -> dict:
    request = build_request(case)
    if not pairs:
        return request

    user = request["messages"][1]
    packet = json.loads(user["content"])
    packet["catalog_pairs"] = pairs
    user["content"] = json.dumps(packet, ensure_ascii=False)
    request["messages"][0]["content"] += (
        " Per ogni coppia in catalog_pairs restituisci un esito in catalog_conflict_checks. "
        "Usa genuine_conflict se le fonti indicano fatti incompatibili nelle stesse condizioni, "
        "compatible se sono compatibili e uncertain se mancano evidenze. "
        "In reported_real_conflicts includi una di queste coppie solo se è un conflitto genuino "
        "e gli appunti lo segnalano effettivamente."
    )
    schema = request["response_format"]["json_schema"]["schema"]
    fields = {
        "concept_ids": {"type": "array", "items": {"type": "string"}},
        "verdict": {"type": "string", "enum": list(VERDICTS)},
        "evidence": {"type": "string"},
    }
    schema["properties"]["catalog_conflict_checks"] = {
        "type": "array",
        "items": {"type": "object", "properties": fields,
                  "required": list(fields), "additionalProperties": False},
    }
    schema["required"].append("catalog_conflict_checks")
    return request


def load_replay(path: Path, report: dict, packet: dict, pairs: list) -> dict:
    saved = read_json_object(path)
    saved = saved.get("judge", saved)
    for field in ("run_id", "export_sha256"):
        if saved[field] != report[field]:
            raise ValueError(f"{field} della risposta salvata non coincide.")
    if "request_sha256" in saved:
        if saved["request_sha256"] != report["request_sha256"]:
            raise ValueError("Gli input della risposta salvata sono diversi.")
    else:
        messages = saved["request"]["messages"]
        user, = (message for message in messages if message["role"] == "user")
        original = json.loads(user["content"])
        if "catalog_pair" in original:
            if [original.pop("catalog_pair")] != pairs:
                raise ValueError("La coppia di conflitto della risposta salvata è diversa.")
            original["catalog_pairs"] = pairs
        if original != packet:
            raise ValueError("Appunti o fonti della risposta salvata sono diversi.")
    report["model"] = saved.get("model")
    report["rubric_version"] = saved.get("rubric_version", saved.get("rubric"))
    return saved["attempt"]


def read_catalog_checks(answer: dict, pairs: list) -> list:
    if "catalog_conflict_check" in answer and len(pairs) == 1:
        checks = [{**answer.pop("catalog_conflict_check"), "concept_ids": pairs[0]}]
    else:
        checks = answer.pop("catalog_conflict_checks", [])
    if set(answer) != {"A"} or not isinstance(checks, list):
        raise ValueError("I campi della risposta del Judge non coincidono con il contratto.")
    verified = {}
    for check in checks:
        if (set(check) != {"concept_ids", "verdict", "evidence"}
                or check["verdict"] not in VERDICTS
                or not isinstance(check["evidence"], str) or not check["evidence"].strip()
                or not isinstance(check["concept_ids"], list)
                or not all(isinstance(item, str) for item in check["concept_ids"])):
            raise ValueError("Controllo dei conflitti incompleto.")
        key = tuple(sorted(check["concept_ids"]))
        if key in verified:
            raise ValueError("Il Judge ha valutato due volte la stessa coppia.")
        verified[key] = {**check, "concept_ids": list(key)}
    if set(verified) != {tuple(pair) for pair in pairs}:
        raise ValueError("La risposta deve valutare tutte e sole le coppie del catalogo.")
    return [verified[tuple(pair)] for pair in pairs]


def completeness(result: dict, concepts: list) -> dict:
    """Conta una volta ogni ID del catalogo. Gli incerti restano nel totale."""
    importance = {concept["id"]: concept["importance"] for concept in concepts}
    covered = result["covered_concepts"]
    simple = len(covered), len(importance)
    weighted = sum(importance[key] for key in covered), sum(importance.values())
    counts = {"covered": len(covered), "missing": len(result["missing_concepts"]),
              "uncertain": len(result["uncertain_concepts"])}
    return {
        name: {"status": "computed", "value": numerator / denominator, "unit": "ratio",
               "numerator": numerator, "denominator": denominator, "concept_counts": counts}
        for name, (numerator, denominator) in zip(METRIC_NAMES, (simple, weighted))
    }


def unavailable(report: dict, reason: str, detail: str | None = None) -> tuple[dict, dict]:
    report.update(status="unavailable", reason=reason)
    if detail is not None:
        report["detail"] = detail
    return report, {
        name: {"status": "unavailable", "value": None, "unit": "ratio", "reason": reason}
        for name in METRIC_NAMES
    }


def evaluate_run_judge(run_path: Path, run: dict, request_path: Path, ground_truth: GroundTruth,
                       options: RunJudgeOptions) -> tuple[dict, dict]:
    report = {
        "scope": "run", "source": "saved_response" if options.response_path else "provider",
        "run_id": run["run_id"], "export_sha256": ground_truth.sha256,
        "rubric_version": RUBRIC_VERSION if options.response_path is None else None,
        "model": MODEL, "evidence_mode": "source_text",
    }
    try:
        case = build_run_case(run_path, run, ground_truth.catalog, ground_truth.transcripts,
                              request_path, options.preparation_path)
    except FileNotFoundError as error:
        return unavailable(report, "missing_judge_input", str(error))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        return unavailable(report, "invalid_judge_input", str(error))

    concepts = case["judge_input"]["concepts"]
    if not concepts:
        return unavailable(report, "no_expected_concepts")
    pairs = catalog_pairs(concepts)
    request = build_run_request(case, pairs)
    packet = json.loads(request["messages"][1]["content"])
    report["request_sha256"] = json_digest(packet)
    if options.response_path:
        try:
            attempt = load_replay(options.response_path, report, packet, pairs)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            return unavailable(report, "saved_judge_response_mismatch", str(error))
    else:
        if options.ask is None:
            return unavailable(report, "judge_provider_unavailable")
        if needs_groups(request, concepts):
            attempt = grouped_attempt(case, pairs, options.ask, options.max_calls, read_catalog_checks)
        else:
            attempt = options.ask(request)

    report["attempt"] = attempt
    fidelity_incomplete = False
    if attempt.get("strategy") == "grouped":
        report["strategy"] = "grouped"
        if "reason" in attempt:
            return unavailable(report, attempt["reason"], attempt.get("detail"))
        report["fidelity"] = attempt["fidelity"]
        fidelity_incomplete = attempt["fidelity"]["status"] != "computed"
    report["model"] = attempt.get("response_model") or report["model"]
    if "provider_error" in attempt:
        return unavailable(report, "judge_provider_error")
    if attempt.get("finish_reason") != "stop":
        return unavailable(report, "incomplete_judge_response")
    try:
        answer = json.loads(attempt["content"])
        checks = read_catalog_checks(answer, [] if fidelity_incomplete else pairs)
        result = validate_response(answer["A"], {item["id"] for item in concepts},
                                   case["samples"][0]["notes"])
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        return unavailable(report, "invalid_judge_response", str(error))

    reported_pairs = {tuple(pair) for pair in result["reported_real_conflicts"]}
    inconsistent_pairs = [
        check["concept_ids"] for check in checks
        if check["verdict"] != "genuine_conflict" and tuple(check["concept_ids"]) in reported_pairs
    ]
    report["result"] = result
    if fidelity_incomplete:
        # Le liste vuote usate durante la validazione non rappresentano esiti osservati.
        for key in ("reported_real_conflicts", "false_conflict_claim", "unsupported_claims"):
            report["result"][key] = None
        report.update(status="partial", reason=report["fidelity"]["reason"])
        return report, completeness(result, concepts)
    report["catalog_conflict_checks"] = checks
    report["conflict_validation"] = {
        "consistent": not inconsistent_pairs,
        "inconsistent_pairs": inconsistent_pairs,
    }
    if inconsistent_pairs:
        report.update(status="partial", reason="catalog_conflict_verdict_inconsistent")
    else:
        report["status"] = "computed"
    return report, completeness(result, concepts)
