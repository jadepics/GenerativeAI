"""Piccole utilità per conservazione e verifica degli artefatti locali."""

import hashlib
import json
import os
import shutil
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path: Path, data: object) -> None:
    """Scrive un nuovo record; un record precedente non viene sovrascritto."""
    temporary = path.with_name(path.name + ".partial-" + uuid4().hex)
    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.link(temporary, path)
    temporary.unlink()


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def new_directory(parent: Path) -> Path:
    parent.mkdir(parents=True, exist_ok=True)
    path = parent / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f") + "_" + uuid4().hex)
    path.mkdir()
    return path


def copy_file(source: Path, destination: Path) -> dict:
    with source.open("rb") as incoming, destination.open("xb") as outgoing:
        shutil.copyfileobj(incoming, outgoing)
    return file_record(destination)


def file_record(path: Path) -> dict:
    return {"path": str(path.resolve()), "sha256": sha256_file(path), "size_bytes": path.stat().st_size}


@contextmanager
def cache_lock(root: Path):
    """Lock locale tra processi, rilasciato dal sistema anche dopo un arresto."""
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".lock").open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise RuntimeError("Cache audio occupata da un altro processo") from None
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise RuntimeError("Cache audio occupata da un altro processo") from None
            try:
                yield
            finally:
                fcntl.flock(stream, fcntl.LOCK_UN)
