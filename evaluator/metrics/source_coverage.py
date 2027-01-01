"""Rileva le fonti effettivamente consegnate agli appunti finali."""

from pathlib import Path

from evaluator.judge.run_inputs import read_run_request

ARTIFACT_TYPES = {"audio": "raw_transcription", "document": "document_extraction"}


def evaluate_source_coverage(run_path: Path, run: dict) -> dict:
    try:
        request = read_run_request(run_path, run["run_id"])
    except FileNotFoundError:
        return {"status": "unavailable", "reason": "missing_events_log"}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        return {"status": "unavailable", "reason": "invalid_or_missing_request_event", "detail": str(error)}

    entries = [item for item in run["artifacts"] if item["type"] == "structured_notes"]
    if not entries:
        return {"status": "unavailable", "reason": "missing_structured_notes"}
    if len(entries) != 1:
        return {"status": "unavailable", "reason": "ambiguous_structured_notes"}
    used = entries[0].get("source_artifacts")
    if used is None:
        return {"status": "unavailable", "reason": "missing_source_artifacts"}

    try:
        inputs = request["input_sources"]
        if not isinstance(inputs, list) or not isinstance(used, dict):
            raise ValueError("Lista di fonti o mappa degli artefatti non valida.")
        requested = {item["source_id"]: ARTIFACT_TYPES[item["kind"]] for item in inputs}
        if len(requested) != len(inputs) or not all(isinstance(key, str) and key.strip() for key in requested):
            raise ValueError("ID delle fonti richieste assenti o duplicati.")
        bindings = {(item.get("source_id"), item["path"], item["type"]) for item in run["artifacts"]}
        for source_id, relative_path in used.items():
            path = Path(relative_path)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError(f"{source_id}: percorso dell'artefatto fuori dal run.")
            if (source_id, relative_path, requested.get(source_id)) not in bindings:
                raise ValueError(f"{source_id}: fonte usata non associata a un artefatto del run.")
    except (KeyError, TypeError, ValueError) as error:
        return {"status": "unavailable", "reason": "invalid_source_artifacts", "detail": str(error)}

    return {
        "status": "computed",
        "requested": list(requested),
        "used": [source_id for source_id in requested if source_id in used],
        "not_used": [source_id for source_id in requested if source_id not in used],
    }
