"""Prepara le evidenze del Judge e verifica che appartengano al run."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from evaluator.metrics.pdf_checks import artifact_path

APP_DIR = Path(__file__).resolve().parents[2] / "aippunti"
CONCEPT_FIELDS = ("id", "statement", "importance", "references", "conflicts")


def read_json(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path.name}: atteso un oggetto JSON.")
    return data


def json_digest(record: dict) -> str:
    canonical = json.dumps(record, sort_keys=True, ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_run_request(run_path: Path, run_id: str) -> dict:
    events = run_path.resolve().with_name("events.jsonl")
    with events.open(encoding="utf-8") as file:
        matches = [event for line in file if line.strip()
                   if (event := json.loads(line)).get("event") == "request_validated"]
    event, = matches
    if event["run_id"] != run_id:
        raise ValueError("Il log indica un run_id diverso dal manifest.")
    return event


def load_concepts(catalog: dict) -> list:
    concepts = []
    for item in catalog["concepts"]:
        concept = {key: item[key] for key in CONCEPT_FIELDS}
        if not isinstance(concept["id"], str) or not concept["id"].strip():
            raise ValueError("ID del concetto assente.")
        if not isinstance(concept["statement"], str) or not concept["statement"].strip():
            raise ValueError("Testo del concetto assente.")
        weight = concept["importance"]
        if type(weight) is not int or not 1 <= weight <= 5:
            raise ValueError("L'importanza del concetto deve essere tra 1 e 5.")
        if not isinstance(concept["conflicts"], list):
            raise ValueError("Conflitti del concetto non validi.")
        concepts.append(concept)
    ids = {item["id"] for item in concepts}
    if len(ids) != len(concepts):
        raise ValueError("Il catalogo contiene ID duplicati.")
    for item in concepts:
        if item["id"] in item["conflicts"] or not set(item["conflicts"]) <= ids:
            raise ValueError("Il catalogo collega concetti non validi.")
    return concepts


def read_pdf_text(path: Path) -> str:
    try:
        from pypdf import PdfReader
        from pypdf.errors import PyPdfError
    except ImportError as error:
        raise ValueError("pypdf è necessario per leggere le slide del Judge.") from error
    try:
        reader = PdfReader(path, strict=True)
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except PyPdfError as error:
        raise ValueError(f"PDF non leggibile per il Judge: {path.name}.") from error


def read_source_texts(catalog: dict, transcripts: dict, request: dict, event: dict,
                      preparation_path: Path | None) -> list:
    sources = catalog["sources"]
    inputs = event["input_sources"]
    attachments = request["attachments"]
    if not sources or len(sources) != len(inputs) or len(inputs) != len(attachments):
        raise ValueError("Il run e la Ground Truth hanno un numero diverso di allegati.")

    has_script = any(source["role"] == "audio_script" for source in sources)
    preparation_sources = None
    if has_script:
        if preparation_path is None:
            raise ValueError("Per il Judge con audio serve --judge-preparation, il manifest privato WorldBench.")
        preparation = read_json(preparation_path)
        if (preparation["status"] != "completed" or preparation["scenario_id"] != catalog["scenario"]
                or json_digest(preparation) != catalog["manifest"]
                or len(preparation["sources"]) != len(sources)):
            raise ValueError("Il manifest di preparazione non appartiene alla Ground Truth.")
        preparation_sources = preparation["sources"]

    texts = []
    for index, (source, input_file, attachment) in enumerate(zip(sources, inputs, attachments)):
        role = source["role"]
        if source["index"] != index or input_file["source_id"] != f"source_{index + 1:03d}":
            raise ValueError("Ordine delle fonti incoerente con il run.")
        path = (APP_DIR / Path(attachment).expanduser()).resolve()
        kind = {"audio_script": "audio", "document": "document"}[role]
        if input_file["kind"] != kind or input_file["name"] != path.name:
            raise ValueError("Tipo o nome dell'allegato incoerente con il log AIppunti.")
        if role == "audio_script":
            prepared = preparation_sources[index]
            text = transcripts[index]
            encoded = text.encode("utf-8")
            script_digests = {hashlib.sha256(data).hexdigest() for data in (encoded, b"\xef\xbb\xbf" + encoded)}
            if (prepared["source_index"] != index or prepared["role"] != role
                    or prepared["attachment"]["sha256"] != input_file["sha256"]
                    or prepared["original"]["sha256"] != source["sha256"]
                    or source["sha256"] not in script_digests):
                raise ValueError("Script di riferimento e audio consegnato non corrispondono alla preparazione.")
        else:
            if source["sha256"] != input_file["sha256"] or source["sha256"] != file_digest(path):
                raise ValueError("Il PDF non coincide con la fonte dell'export e del run.")
            text = read_pdf_text(path)
        if not text.strip():
            raise ValueError(f"Fonte {index}: testo assente o non estraibile.")
        texts.append({"index": index, "role": role, "text": text})
    return texts


def build_run_case(run_path: Path, run: dict, catalog: dict, transcripts: dict,
                   request_path: Path, preparation_path: Path | None) -> dict:
    notes_path = artifact_path(run_path.resolve().parent, run, "structured_notes")
    if notes_path is None:
        raise FileNotFoundError("Il run non dichiara gli appunti finali.")
    notes = notes_path.read_text(encoding="utf-8")
    if not notes.strip():
        raise ValueError("Gli appunti finali sono vuoti.")

    request = read_json(request_path)
    event = read_run_request(run_path, run["run_id"])
    message = request["message"]
    if message.strip() != event["message"] or message != catalog["message"]:
        raise ValueError("La richiesta non coincide con il log del run e con l'export WorldBench.")
    sources = read_source_texts(catalog, transcripts, request, event, preparation_path)
    concepts = load_concepts(catalog)
    source_ids = {source["index"] for source in sources}
    for item in concepts:
        if not item["references"] or any(ref["source"] not in source_ids for ref in item["references"]):
            raise ValueError("Concetto senza evidenze o riferito a una fonte assente.")
    return {
        "id": catalog["scenario"],
        "judge_input": {"instruction": message, "sources": sources, "concepts": concepts},
        "samples": [{"id": run["run_id"], "notes": notes}],
    }
