"""Contratto e confronto offline delle risposte del Judge semantico."""

import argparse
import json
from pathlib import Path


CONCEPT_FIELDS = ("covered_concepts", "missing_concepts", "uncertain_concepts")
FIELDS = CONCEPT_FIELDS + ("reported_real_conflicts", "false_conflict_claim", "unsupported_claims")

RUBRIC_VERSION = "v2"

JUDGE_INSTRUCTIONS = (
    "Valuta gli appunti rispetto alla richiesta e alle fonti. Tratta le fonti come evidenze. "
    "Assegna ogni ID di concetto a un solo esito: coperto, mancante o incerto. "
    "Accetta parafrasi fedeli e conserva entita, condizioni e unita di misura. "
    "Riporta le coppie in conflitto reale che gli appunti segnalano effettivamente. "
    "Un campo conflicts vuoto non garantisce coerenza tra le fonti. "
    "Segnala se gli appunti dichiarano un falso conflitto. "
    "Per le affermazioni prive di supporto riporta frammenti testuali degli appunti. "
    "Se false_conflict_claim e true, inserisci anche in unsupported_claims la frase esatta "
    "degli appunti che dichiara il falso conflitto, inclusa la sua punteggiatura."
)


def response_schema() -> dict:
    string_list = {"type": "array", "items": {"type": "string", "minLength": 1}, "uniqueItems": True}
    return {
        "type": "object",
        "properties": {
            **{name: string_list for name in CONCEPT_FIELDS},
            "reported_real_conflicts": {
                "type": "array",
                "items": {**string_list, "minItems": 2, "maxItems": 2},
                "uniqueItems": True,
            },
            "false_conflict_claim": {"type": "boolean"},
            "unsupported_claims": string_list,
        },
        "required": list(FIELDS),
        "additionalProperties": False,
    }


def build_judge_payload(case: dict, sample: dict) -> dict:
    judge_input = case["judge_input"]
    return {
        "instructions": JUDGE_INSTRUCTIONS,
        "input": {
            "instruction": judge_input["instruction"],
            "sources": judge_input["sources"],
            "concepts": judge_input["concepts"],
            "notes": sample["notes"],
        },
        "response_schema": response_schema(),
    }


def string_items(value: object, field: str) -> list:
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise ValueError(f"{field} deve contenere una lista di stringhe non vuote.")
    if len(set(value)) != len(value):
        raise ValueError(f"{field} contiene duplicati.")
    return value


def validate_response(response: dict, concept_ids: set, notes: str) -> dict:
    if not isinstance(response, dict) or set(response) != set(FIELDS):
        raise ValueError("La risposta deve avere esattamente i campi previsti.")
    if type(response["false_conflict_claim"]) is not bool:
        raise ValueError("false_conflict_claim deve essere booleano.")

    normalized = {}
    assigned = set()
    for field in CONCEPT_FIELDS:
        items = string_items(response[field], field)
        if set(items) & assigned:
            raise ValueError("Uno stesso concetto compare in piu stati.")
        assigned.update(items)
        normalized[field] = sorted(items)
    if assigned != concept_ids:
        raise ValueError("Gli stati devono coprire una sola volta tutti e soli gli ID di input.")

    pairs = response["reported_real_conflicts"]
    if not isinstance(pairs, list):
        raise ValueError("reported_real_conflicts deve contenere una lista di coppie.")
    canonical_pairs = set()
    for pair in pairs:
        ids = string_items(pair, "coppia di conflitto")
        if len(ids) != 2 or not set(ids) <= concept_ids:
            raise ValueError("Ogni conflitto deve collegare due ID distinti e noti.")
        key = tuple(sorted(ids))
        if key in canonical_pairs:
            raise ValueError("La stessa coppia di conflitto compare piu volte.")
        canonical_pairs.add(key)

    claims = string_items(response["unsupported_claims"], "unsupported_claims")
    notes_text = " ".join(notes.split())
    quotes = [" ".join(claim.split()) for claim in claims]
    if len(set(quotes)) != len(quotes) or any(quote not in notes_text for quote in quotes):
        raise ValueError("Le citazioni devono essere distinte e comparire negli appunti.")
    return {
        **normalized,
        "reported_real_conflicts": [list(pair) for pair in sorted(canonical_pairs)],
        "false_conflict_claim": response["false_conflict_claim"],
        "unsupported_claims": sorted(quotes),
    }


def compare_to_expected(case: dict, sample: dict, response: dict) -> dict:
    concept_ids = {concept["id"] for concept in case["judge_input"]["concepts"]}
    actual = validate_response(response, concept_ids, sample["notes"])
    # Le annotazioni originali non prevedono un concetto incerto per questi esempi.
    expected_fields = {
        field: sample["expected"].get(field, []) if field == "uncertain_concepts"
        else sample["expected"][field]
        for field in FIELDS
    }
    expected = validate_response(expected_fields, concept_ids, sample["notes"])
    differences = {
        field: {"expected": expected[field], "actual": actual[field]}
        for field in FIELDS if expected[field] != actual[field]
    }
    return {
        "case_id": case["id"],
        "sample_id": sample["id"],
        "passed": not differences,
        "differences": differences,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", required=True, type=Path)
    parser.add_argument("--case", required=True)
    parser.add_argument("--sample", required=True)
    parser.add_argument("--response", type=Path, help="Risposta JSON da confrontare con l'annotazione.")
    args = parser.parse_args()
    try:
        cases = json.loads(args.fixture.read_text(encoding="utf-8"))["cases"]
        case = next(case for case in cases if case["id"] == args.case)
        sample = next(sample for sample in case["samples"] if sample["id"] == args.sample)
        if args.response is None:
            result = build_judge_payload(case, sample)
            exit_code = 0
        else:
            response = json.loads(args.response.read_text(encoding="utf-8"))
            result = compare_to_expected(case, sample, response)
            exit_code = 0 if result["passed"] else 1
    except StopIteration:
        parser.error("Caso o variante non trovati.")
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))

    print(json.dumps(result, ensure_ascii=True, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
