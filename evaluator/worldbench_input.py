"""Legge lo script di riferimento dal complete.json esportato da WorldBench."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path


@dataclass(frozen=True)
class GroundTruth:
    scenario_id: str
    transcripts: dict[int, str]
    sha256: str
    digest_verified: bool
    status: str | None
    speech_verified: bool | None
    scientific_check: str | None
    catalog: dict


def read_json_object(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path.name}: atteso un oggetto JSON.")
    return data


def json_digest(record: dict) -> str:
    canonical = json.dumps(record, sort_keys=True, ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def read_ground_truth(path: Path) -> GroundTruth:
    record = read_json_object(path)
    if not isinstance(record.get("identity"), dict):
        raise ValueError("Ground Truth WorldBench: atteso un record complete.json.")
    value = record.get("value")
    if not isinstance(value, dict) or "transcript" not in value:
        raise ValueError("Ground Truth WorldBench: campo value.transcript mancante.")
    scenario = value.get("scenario")
    if not isinstance(scenario, str) or not scenario.strip():
        raise ValueError("Ground Truth WorldBench: scenario non valido.")

    items = value["transcript"]
    if items is None:
        items = []
    if not isinstance(items, list):
        raise ValueError("Ground Truth WorldBench: transcript deve essere una lista o null.")
    transcripts = {}
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Ground Truth WorldBench: voce transcript non valida.")
        source = item.get("source")
        text = item.get("text")
        if type(source) is not int or source < 0 or source in transcripts or not isinstance(text, str):
            raise ValueError("Ground Truth WorldBench: indice fonte o testo non valido in transcript.")
        transcripts[source] = text

    sha256 = json_digest(record)
    # Il file con il digest può mancare se è stato copiato solo complete.json.
    marker = path.with_name("sha256")
    try:
        expected = marker.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        verified = False
    else:
        if expected != sha256:
            raise ValueError("Ground Truth WorldBench: digest sha256 diverso da quello esportato.")
        verified = True

    return GroundTruth(
        scenario, transcripts, sha256, verified, value.get("status"),
        value.get("speech_verified"), value.get("scientific_check"), value,
    )
