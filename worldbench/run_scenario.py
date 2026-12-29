"""Prepara uno scenario WorldBench e lo consegna alla CLI di AIppunti."""
import argparse
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

from .artifacts import new_directory, read_json, utc_now, write_json
from .config import Settings, load_settings
from .interpretation import LLMProvider
from .materials import PreparedMaterials
from .preparation import prepare_from_json
from .tts import TTSProvider

ROOT = Path(__file__).resolve().parents[1]


def _data_root(path: Path) -> Path:
    root = path.resolve()
    if os.name != "nt":
        return root
    # Cache e preparazioni possono superare il limite Windows dei percorsi ordinari.
    name = str(root)
    if name.startswith("\\\\?\\"):
        return root
    if name.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + name[2:])
    return Path("\\\\?\\" + name)


def _request_data(prepared: PreparedMaterials, public: Path, output: Path) -> dict:
    interpretation = read_json(prepared.directory / "private" / "interpretation.json")
    attachments = []
    for path in prepared.attachments:
        source = path.resolve(strict=True)
        if not source.is_relative_to(public) or not source.is_file():
            raise ValueError("Allegato WorldBench fuori dalla directory pubblica della preparazione")
        attachments.append(str(source))
    return {
        "message": interpretation["public"]["message"],
        "attachments": attachments,
        "output_dir": str(output),
    }


def _read_aippunti_run(output: Path) -> dict:
    manifests = list(output.glob("run_*/run.json"))
    if len(manifests) != 1:
        raise ValueError(f"Atteso un solo manifest AIppunti, trovati {len(manifests)}")
    manifest_path = manifests[0]
    if manifest_path.resolve() != manifest_path:
        raise ValueError("Manifest AIppunti fuori dalla directory di consegna")
    manifest = read_json(manifest_path)
    if not isinstance(manifest, dict) or manifest.get("run_id") != manifest_path.parent.name:
        raise ValueError("Manifest AIppunti senza un run_id valido")
    return {
        "run_id": manifest["run_id"],
        "status": manifest.get("status"),
        "manifest_path": str(manifest_path),
    }


def run_scenario(scenario_path: str | Path, settings: Settings, *,
                 llm: LLMProvider | None = None, tts: TTSProvider | None = None,
                 aippunti_command: tuple[str, ...] | None = None) -> Path:
    """Registra una consegna privata e restituisce il percorso del suo handoff.json."""
    scenario = Path(scenario_path).expanduser().resolve()
    settings = replace(settings, data_root=_data_root(settings.data_root))
    handoff = new_directory(settings.data_root / "handoffs").resolve()
    started = {"scenario_path": str(scenario), "started_at": utc_now()}
    write_json(handoff / "started.json", started)
    record = {**started, "status": "failed", "aippunti": None}
    stage = "preparation"
    try:
        prepared = prepare_from_json(scenario, settings, llm=llm, tts=tts)
        manifest = read_json(prepared.manifest_path)
        record.update(scenario_id=manifest["scenario_id"], preparation=str(prepared.directory.resolve()),
                      preparation_manifest=str(prepared.manifest_path.resolve()))
        stage = "request"
        preparation = prepared.directory.resolve()
        public = preparation / "attachments"
        if public.resolve() != public or not public.is_dir():
            raise ValueError("Directory degli allegati pubblici non valida")
        output = handoff / "aippunti"
        output.mkdir()
        request = handoff / "richiesta.json"
        write_json(request, _request_data(prepared, public, output))
        record.update(request_path=str(request), output_dir=str(output))

        stage = "launch"
        environment = {name: value for name, value in os.environ.items()
                       if not name.startswith(("WORLDBENCH_", "AZURE_SPEECH_"))}
        environment.update(AIPPUNTI_INPUT_ROOTS=str(public), AIPPUNTI_OUTPUT_ROOTS=str(output))
        command = aippunti_command or (sys.executable, str(ROOT / "run_aippunti.py"))
        process = subprocess.run([*command, "--request", str(request)], cwd=ROOT, env=environment)
        record["exit_code"] = process.returncode

        stage = "result"
        result = _read_aippunti_run(output)
        record["aippunti"] = result
        expected = {0: "completed", 1: "failed", 3: "partial"}
        if process.returncode not in expected or result["status"] != expected[process.returncode]:
            raise ValueError("Lo stato AIppunti e il codice di uscita non concordano")
        record["status"] = result["status"]
    except KeyboardInterrupt:
        record.update(status="cancelled", error={"stage": stage, "message": "Esecuzione interrotta"})
    except Exception as exc:
        record["error"] = {"stage": stage, "type": type(exc).__name__, "message": str(exc)}
    record["finished_at"] = utc_now()
    manifest_path = handoff / "handoff.json"
    write_json(manifest_path, record)
    return manifest_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepara uno scenario WorldBench e avvia AIppunti")
    parser.add_argument("scenario", type=Path, help="Percorso del JSON dello scenario")
    args = parser.parse_args()
    try:
        manifest = run_scenario(args.scenario, load_settings())
        result = read_json(manifest)
    except (OSError, ValueError) as exc:
        print(f"Errore WorldBench: {exc}", file=sys.stderr)
        return 2
    print(f"handoff.json: {manifest}")
    if result["aippunti"]:
        print(f"run_id AIppunti: {result['aippunti']['run_id']}")
    print(f"status WorldBench: {result['status']}")
    if "error" in result:
        print(f"motivo: {result['error']['message']}", file=sys.stderr)
    return {"completed": 0, "partial": 3, "cancelled": 130}.get(result["status"], 1)


if __name__ == "__main__":
    raise SystemExit(main())
