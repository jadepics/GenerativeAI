"""Associa gli artefatti di una consegna WorldBench alla stessa esecuzione AIppunti."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from evaluator.worldbench_input import GroundTruth, json_digest, read_json_object

STATUSES = {0: "completed", 1: "failed", 3: "partial"}


@dataclass(frozen=True)
class WorldBenchHandoff:
    path: Path
    scenario_id: str
    run_id: str
    run_status: str
    run_path: Path
    request_path: Path
    preparation_path: Path
    preparation_sha256: str
    message: str


def handoff_path(root: Path, value: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Percorso assente nell'handoff WorldBench.")
    return (root / value).resolve()


def read_handoff(path: Path) -> WorldBenchHandoff:
    path = path.resolve()
    data = read_json_object(path)
    aippunti = data.get("aippunti")
    if not isinstance(aippunti, dict):
        raise ValueError("L'handoff WorldBench non contiene una run AIppunti.")
    scenario_id = data["scenario_id"]
    run_id = aippunti["run_id"]
    status = aippunti["status"]
    if not all(isinstance(item, str) and item.strip() for item in (scenario_id, run_id)):
        raise ValueError("ID di scenario o run assente nell'handoff WorldBench.")
    exit_code = data["exit_code"]
    if type(exit_code) is not int or data["status"] != status or STATUSES.get(exit_code) != status:
        raise ValueError("L'handoff contiene stati WorldBench e AIppunti incoerenti.")

    root = path.parent
    run_path = handoff_path(root, aippunti["manifest_path"])
    output_dir = handoff_path(root, data["output_dir"])
    if run_path.name != "run.json" or run_path.parent.name != run_id or run_path.parent.parent != output_dir:
        raise ValueError("Il percorso del manifest non corrisponde alla run indicata dall'handoff.")
    request_path = handoff_path(root, data["request_path"])
    preparation_path = handoff_path(root, data["preparation_manifest"])
    preparation_dir = handoff_path(root, data["preparation"])
    if preparation_path != (preparation_dir / "private" / "complete.json").resolve():
        raise ValueError("L'handoff indica un manifest di preparazione inatteso.")

    preparation = read_json_object(preparation_path)
    if preparation["status"] != "completed" or preparation["scenario_id"] != scenario_id:
        raise ValueError("La preparazione WorldBench non appartiene allo scenario dell'handoff.")
    request = read_json_object(request_path)
    if handoff_path(request_path.parent, request["output_dir"]) != output_dir:
        raise ValueError("La directory di output della richiesta non coincide con l'handoff.")
    attachments = request["attachments"]
    sources = preparation["sources"]
    if not isinstance(attachments, list) or not isinstance(sources, list):
        raise ValueError("La richiesta o la preparazione non contengono una lista di fonti.")
    expected = [handoff_path(preparation_dir, source["attachment"]["path"]) for source in sources]
    if [handoff_path(request_path.parent, item) for item in attachments] != expected:
        raise ValueError("Gli allegati della richiesta non coincidono con la preparazione WorldBench.")
    message = request["message"]
    if not isinstance(message, str) or not message.strip():
        raise ValueError("Il messaggio della richiesta WorldBench è assente.")

    return WorldBenchHandoff(path, scenario_id, run_id, status, run_path, request_path,
                             preparation_path, json_digest(preparation), message)


def check_handoff_ground_truth(handoff: WorldBenchHandoff, ground_truth: GroundTruth) -> None:
    if not ground_truth.digest_verified:
        raise ValueError("Con --handoff la Ground Truth deve essere accompagnata dal file sha256.")
    if ground_truth.scenario_id != handoff.scenario_id:
        raise ValueError("La Ground Truth non appartiene allo scenario dell'handoff WorldBench.")
    if (ground_truth.catalog.get("manifest") != handoff.preparation_sha256
            or ground_truth.catalog.get("message") != handoff.message):
        raise ValueError("La Ground Truth appartiene a una preparazione o richiesta diversa dall'handoff.")
