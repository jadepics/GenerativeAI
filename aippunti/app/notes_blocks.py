"""Suddivisione del testo e riuso degli appunti intermedi."""
import hashlib
import json
import re
from pathlib import Path

from .foundation import RunStore, run_artifacts


def fingerprint(*values: str) -> str:
    payload = json.dumps(values, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def split_text(text: str, limit: int):
    """Preferisce paragrafi, poi fine frase e spazi, entro la dimensione richiesta."""
    start = 0
    while len(text) - start > limit:
        end = start + limit
        earliest = start + limit // 2
        for separator in ("\n\n", "\n", ". ", " "):
            position = text.rfind(separator, earliest, end)
            if position >= 0:
                end = position + len(separator)
                break
        yield text[start:end]
        start = end
    if start < len(text):
        yield text[start:]


class NotesCheckpoints:
    def __init__(self, run: RunStore):
        self.run = run
        self.entries = list(run_artifacts(run.path.parent, "notes_checkpoint"))
        self.count = 0
        self.current: dict[str, tuple[str, str]] = {}

    @staticmethod
    def _read(folder: Path, entry: dict) -> str | None:
        relative = entry.get("path")
        if not isinstance(relative, str) or not re.fullmatch(r"artifacts/notes_checkpoint_\d+\.md", relative):
            return None
        path = folder / relative
        try:
            if path.resolve() != path:
                return None
            content = path.read_bytes().decode("utf-8")
        except (OSError, ValueError, RuntimeError):
            return None
        if content.strip() and fingerprint(content) == entry.get("content_fingerprint"):
            return content
        return None

    def preferred_model(self, plan: str, models: tuple[str, ...]) -> str | None:
        for folder, entry in self.entries:
            model = entry.get("model")
            if entry.get("plan") == plan and model in models and self._read(folder, entry) is not None:
                return model
        return None

    def get_or_generate(self, key: str, metadata: dict, generate) -> tuple[str, str]:
        if key in self.current:
            return self.current[key]
        reused_from = None
        content = None
        for folder, entry in self.entries:
            if entry.get("fingerprint") == key:
                content = self._read(folder, entry)
                if content is not None:
                    reused_from = entry.get("reused_from") or {"run_id": folder.name, "path": entry["path"]}
                    break
        if content is None:
            content = generate()

        self.count += 1
        name = f"notes_checkpoint_{self.count:04d}.md"
        metadata = {**metadata, "fingerprint": key, "content_fingerprint": fingerprint(content)}
        if reused_from:
            metadata["reused_from"] = reused_from
        path = self.run.save_bytes(name, content.encode("utf-8"), "notes_checkpoint", metadata=metadata)
        relative = path.relative_to(self.run.path).as_posix()
        self.run.event("notes_checkpoint_reused" if reused_from else "notes_checkpoint_saved",
                       checkpoint=relative, stage=metadata["stage"], block=metadata.get("block"),
                       reused_from=reused_from)
        self.current[key] = (content, relative)
        return content, relative
