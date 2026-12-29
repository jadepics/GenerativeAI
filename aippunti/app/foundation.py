"""Filesystem, contratti pubblici e metadati delle run AIppunti.

La validazione dei percorsi limita I TOOL applicativi; non è una sandbox OS.
Le convenzioni dei percorsi relativi rimangono provvisorie, da concordare col gruppo.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class RequestError(ValueError):
    """Richiesta mancante, malformata o contraria ai vincoli."""


def _roots_from_env(name: str, default: Path) -> tuple[Path, ...]:
    raw = os.getenv(name, "").strip()
    if not raw:
        return (default.resolve(),)
    roots = tuple(Path(p).expanduser().resolve() for p in raw.split(os.pathsep) if p.strip())
    if not roots:
        raise RequestError(f"Nessuna directory valida in {name}")
    return roots


@dataclass(frozen=True)
class Policy:
    app_dir: Path
    input_roots: tuple[Path, ...]
    output_roots: tuple[Path, ...]
    extensions: frozenset[str]

    @classmethod
    def from_environment(cls, app_dir: Path) -> "Policy":
        app_dir = app_dir.resolve()
        extension_list = os.getenv("AIPPUNTI_ALLOWED_EXTENSIONS", ".mp3,.pdf,.wav,.m4a")
        extensions = frozenset(x.strip().lower() for x in extension_list.split(",") if x.strip())
        return cls(
            app_dir=app_dir,
            input_roots=_roots_from_env("AIPPUNTI_INPUT_ROOTS", app_dir / "materials"),
            output_roots=_roots_from_env("AIPPUNTI_OUTPUT_ROOTS", app_dir / "results"),
            extensions=extensions,
        )


def _within(path: Path, roots: tuple[Path, ...]) -> bool:
    return any(path == root or path.is_relative_to(root) for root in roots)


@dataclass(frozen=True)
class InputFile:
    source_id: str
    path: Path
    size_bytes: int
    sha256: str
    kind: str


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class Request:
    message: str
    attachments: tuple[InputFile, ...]
    output_dir: Path


def load_request(path: Path, policy: Policy) -> Request:
    try:
        raw: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RequestError(f"Impossibile leggere il JSON della richiesta: {exc}") from exc
    if not isinstance(raw, dict):
        raise RequestError("La richiesta deve essere un oggetto JSON")
    required = {"message", "attachments", "output_dir"}
    if not required.issubset(raw):
        raise RequestError(f"Campi richiesti: {', '.join(sorted(required))}")
    if not isinstance(raw["message"], str) or not raw["message"].strip():
        raise RequestError("'message' deve contenere una richiesta non vuota")
    if not isinstance(raw["attachments"], list) or not raw["attachments"]:
        raise RequestError("'attachments' deve essere una lista non vuota")
    if not isinstance(raw["output_dir"], str) or not raw["output_dir"].strip():
        raise RequestError("'output_dir' deve essere una directory non vuota")

    raw_output_dir = Path(raw["output_dir"]).expanduser()
    output_dir = (raw_output_dir if raw_output_dir.is_absolute() else policy.app_dir / raw_output_dir).resolve()
    if not _within(output_dir, policy.output_roots):
        raise RequestError("output_dir esterna alle directory autorizzate")

    inputs: list[InputFile] = []
    seen: set[Path] = set()
    for index, value in enumerate(raw["attachments"], start=1):
        if not isinstance(value, str) or not value.strip():
            raise RequestError(f"Allegato {index}: percorso non valido")
        source_ref = Path(value).expanduser()
        source = (source_ref if source_ref.is_absolute() else policy.app_dir / source_ref).resolve()
        if not _within(source, policy.input_roots):
            raise RequestError(f"Allegato {index}: percorso fuori dalle directory autorizzate")
        if not source.is_file():
            raise RequestError(f"Allegato {index}: file inesistente o illeggibile")
        if source.suffix.lower() not in policy.extensions:
            raise RequestError(f"Allegato {index}: formato non supportato ({source.suffix})")
        if not os.access(source, os.R_OK):
            raise RequestError(f"Allegato {index}: file non leggibile")
        if source in seen:
            raise RequestError(f"Allegato {index}: file duplicato")
        seen.add(source)
        suffix = source.suffix.lower()
        if suffix not in {".mp3", ".wav", ".m4a", ".pdf"}:
            raise RequestError(f"Allegato {index}: formato non implementato nella versione 2 ({suffix})")
        inputs.append(InputFile(
            source_id=f"source_{index:03d}", path=source,
            size_bytes=source.stat().st_size, sha256=_hash_file(source),
            kind="document" if suffix == ".pdf" else "audio",
        ))
    return Request(raw["message"].strip(), tuple(inputs), output_dir)


class RunStore:
    """Persistenza append-only degli output di ogni run."""

    def __init__(self, output_dir: Path):
        output_dir.mkdir(parents=True, exist_ok=True)
        for _ in range(10):
            run_id = f"run_{datetime.now(timezone.utc):%Y%m%dT%H%M%S}_{uuid.uuid4().hex[:10]}"
            candidate = output_dir / run_id
            try:
                candidate.mkdir(mode=0o700, exist_ok=False)
                break
            except FileExistsError:
                continue
        else:
            raise RuntimeError("Impossibile creare un identificativo di run univoco")
        self.path = candidate
        self.run_id = run_id
        (self.path / "artifacts").mkdir(mode=0o700)
        self.events_path = self.path / "events.jsonl"
        self.events_path.touch(mode=0o600)
        self.manifest_path = self.path / "run.json"
        self._data: dict[str, Any] = {
            "run_id": run_id, "status": "running", "started_at": utc_now(),
            "finished_at": None, "artifacts": [], "error": None,
        }
        self._write_manifest()
        self.event("run_started")

    def _write_manifest(self) -> None:
        temp = self.path / ".run.json.tmp"
        with temp.open("w", encoding="utf-8") as file:
            json.dump(self._data, file, ensure_ascii=False, indent=2)
            file.write("\n")
        temp.replace(self.manifest_path)

    def event(self, event_type: str, **fields: Any) -> None:
        # Gli input grezzi, i prompt costruiti e la chiave API NON vanno negli eventi.
        event = {"event": event_type, "timestamp": utc_now(), "run_id": self.run_id, **fields}
        with self.events_path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")

    @staticmethod
    def _safe_filename(filename: str) -> None:
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", filename) or filename.startswith("."):
            raise ValueError("Nome artefatto non consentito")
        if filename in {"run.json", "events.jsonl"}:
            raise ValueError("Nome riservato")

    def save_bytes(self, filename: str, content: bytes, artifact_type: str, *, root: bool = False,
                   metadata: dict[str, Any] | None = None) -> Path:
        self._safe_filename(filename)
        destination = (self.path if root else self.path / "artifacts") / filename
        with destination.open("xb") as file:
            file.write(content)
        entry: dict[str, Any] = {"type": artifact_type, "path": destination.relative_to(self.path).as_posix()}
        if metadata:
            entry.update(metadata)
        self._data["artifacts"].append(entry)
        self._write_manifest()
        self.event("artifact_created", artifact_type=artifact_type, path=entry["path"])
        return destination

    def save_text(self, filename: str, content: str, artifact_type: str, *, root: bool = False,
                  metadata: dict[str, Any] | None = None) -> Path:
        return self.save_bytes(filename, content.encode("utf-8"), artifact_type, root=root, metadata=metadata)

    def save_json(self, filename: str, content: dict[str, Any], artifact_type: str,
                  *, metadata: dict[str, Any] | None = None) -> Path:
        return self.save_text(filename, json.dumps(content, ensure_ascii=False, indent=2, default=str) + "\n",
                              artifact_type, metadata=metadata)

    def finish(self, status: str, error: dict[str, str] | None = None) -> None:
        if status not in {"completed", "partial", "failed", "cancelled"}:
            raise ValueError("Stato finale non valido")
        self._data["status"] = status
        self._data["finished_at"] = utc_now()
        self._data["error"] = error
        self.event("run_finished", status=status, error=error)
        self._write_manifest()


def run_artifacts(output_dir: Path, kind: str):
    """Legge snapshot dei manifest. Gli artefatti registrati sono immutabili."""
    manifests = []
    for path in output_dir.glob("run_*/run.json"):
        try:
            if path.resolve() != path:
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RuntimeError):
            continue
        if (isinstance(data, dict) and data.get("run_id") == path.parent.name
                and data.get("status") in ("running", "completed", "partial", "failed", "cancelled")
                and isinstance(data.get("started_at"), str) and isinstance(data.get("artifacts"), list)):
            manifests.append((data["started_at"], path.parent, data["artifacts"]))

    for _, folder, entries in sorted(manifests, key=lambda manifest: manifest[:2], reverse=True):
        for entry in reversed(entries):
            if isinstance(entry, dict) and entry.get("type") == kind:
                yield folder, entry


def find_transcriptions(output_dir: Path, hashes: set[str],
                        models: tuple[str, ...]) -> dict[str, tuple[dict, str, str]]:
    """Seleziona le trascrizioni originali già registrate e compatibili."""
    found = {}
    pending = set(hashes)
    for folder, entry in run_artifacts(output_dir, "raw_transcription"):
        if entry.get("reused_from"):
            continue
        relative = entry.get("path")
        if not isinstance(relative, str) or not re.fullmatch(r"artifacts/stt_\d+\.json", relative):
            continue
        path = folder / relative
        try:
            if path.resolve() != path:
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RuntimeError):
            continue
        if not isinstance(data, dict) or data.get("model") not in models:
            continue
        digest = data.get("source_sha256")
        response = data.get("provider_response")
        text = response.get("text") if isinstance(response, dict) else None
        if isinstance(digest, str) and digest in pending and isinstance(text, str) and text.strip():
            found[digest] = (data, folder.name, relative)
            pending.remove(digest)
            if not pending:
                return found
    return found


def execute(request_file: Path, policy: Policy, gateway: Any = None, *,
            resume: bool = False) -> tuple[Path, str]:
    """Entry point backend; il gateway finto consente test senza chiamate API."""
    try:
        request = load_request(request_file, policy)
    except RequestError as exc:
        run = RunStore(policy.output_roots[0])
        run.event("request_rejected", error_type="RequestError", reason=str(exc))
        run.finish("failed", {"type": "RequestError", "message": str(exc)})
        return run.manifest_path, "failed"

    run = RunStore(request.output_dir)
    run.event("request_validated", message=request.message,
              input_sources=[{"source_id": item.source_id, "name": item.path.name,
                              "size_bytes": item.size_bytes, "sha256": item.sha256, "kind": item.kind}
                             for item in request.attachments])
    try:
        from .engine import Engine
        engine = Engine(request, policy.app_dir, run, gateway=gateway)
        status = engine.resume_from_transcriptions() if resume else engine.run()
        if status not in {"completed", "partial", "failed"}:
            raise RuntimeError("Stato dell'engine non valido")
        run.finish(status, engine.last_error)
    except Exception as exc:
        # Evitare leak di credenziali in messaggi eccezione provenienti dai provider.
        secret = os.getenv("GROQ_API_KEY", "")
        detail = str(exc).replace(secret, "[REDACTED]") if secret else str(exc)
        run.event("engine_failed", error_type=type(exc).__name__, detail=detail[:750])
        run.finish("failed", {"type": type(exc).__name__, "message": detail[:750]})
    return run.manifest_path, run._data["status"]
