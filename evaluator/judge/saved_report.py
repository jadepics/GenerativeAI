"""Riuso delle risposte del Judge durante la calibrazione."""

from dataclasses import dataclass
import json
from pathlib import Path

from evaluator.judge.contract import build_judge_payload, compare_to_expected, validate_response


@dataclass(frozen=True)
class SavedJudgeInput:
    pilot_path: Path
    fixture_path: Path
    case_id: str
    sample_id: str


def unique_record(records: list, key: str, identifier: str) -> dict:
    matches = [record for record in records if record.get(key) == identifier]
    if len(matches) != 1:
        raise ValueError(f"Serve una sola voce con {key}={identifier}.")
    return matches[0]


def read_saved_judge(source: SavedJudgeInput, notes: str) -> dict:
    """Rilegge la risposta e controlla che appartenga alle note di questo caso."""
    fixture = json.loads(source.fixture_path.read_text(encoding="utf-8"))
    case = unique_record(fixture["cases"], "id", source.case_id)
    sample = unique_record(case["samples"], "id", source.sample_id)
    if notes.rstrip("\r\n") != sample["notes"].rstrip("\r\n"):
        raise ValueError("Le note del run non coincidono con la variante annotata.")

    pilot = json.loads(source.pilot_path.read_text(encoding="utf-8"))
    record = unique_record(pilot["cases"], "case_id", source.case_id)
    if record.get("status") != "compared" or record.get("finish_reason") != "stop":
        raise ValueError("Non risulta una risposta completa e confrontabile per il caso.")
    variant = unique_record(record["variants"], "sample_id", source.sample_id)
    alias = variant["alias"]

    user_message = unique_record(record["request"]["messages"], "role", "user")
    sent = json.loads(user_message["content"])
    expected_input = build_judge_payload(case, sample)["input"]
    for field in ("instruction", "sources", "concepts"):
        if sent.get(field) != expected_input[field]:
            raise ValueError(f"Il campo {field} della fixture differisce dalla richiesta salvata.")
    if sent.get("variants", {}).get(alias) != expected_input["notes"]:
        raise ValueError("L'alias salvato non corrisponde agli appunti della variante.")

    answer = json.loads(record["content"])[alias]
    concept_ids = {concept["id"] for concept in expected_input["concepts"]}
    normalized = validate_response(answer, concept_ids, notes)
    comparison = compare_to_expected(case, sample, normalized)
    return {
        "status": "computed",
        "scope": "fixture_calibration",
        "source": "saved_response",
        "model": record.get("response_model") or pilot.get("model"),
        "rubric_version": pilot.get("rubric_version"),
        "response_id": record.get("response_id"),
        "alias": alias,
        "result": normalized,
        "comparison": comparison,
    }
