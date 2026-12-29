"""Controlli locali sul PDF finale di AIppunti."""

from __future__ import annotations

from pathlib import Path
import re
import unicodedata


MARKDOWN_PREFIX = re.compile(r"^\s*(?:#{1,6}\s+|[-*+]\s+|\d+[.)]\s+|>\s+)")
AIPPUNTI_FOOTER = re.compile(r"^\s*AIppunti\s*\|\s*\d+\s*$", re.MULTILINE)


def checked(value: bool, **details) -> dict:
    return {"status": "computed", "value": value, **details}


def unavailable(reason: str, **details) -> dict:
    return {"status": "unavailable", "value": None, "reason": reason, **details}


def blocked_pdf(presence: dict, reason: str, relative_path: str | None = None) -> dict:
    return {
        "artifact_path": relative_path,
        "presence": presence,
        "validity": unavailable(reason),
        "text_extractability": unavailable(reason),
        "content_preservation": unavailable(reason),
    }


def artifact_path(run_dir: Path, run: dict, kind: str) -> Path | None:
    matching = [item["path"] for item in run["artifacts"] if item["type"] == kind]
    if not matching:
        return None
    if len(matching) != 1 or not isinstance(matching[0], str) or not matching[0].strip():
        raise ValueError(f"Serve un percorso univoco per {kind}.")
    relative = Path(matching[0])
    resolved = (run_dir / relative).resolve()
    if relative.is_absolute() or not resolved.is_relative_to(run_dir):
        raise ValueError(f"Il percorso di {kind} deve rimanere nella cartella del run.")
    return resolved


def tokens(text: str) -> list[str]:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return re.findall(r"\w+", normalized)


def markdown_text(markdown: str) -> str:
    lines = []
    code_block = False
    for line in markdown.splitlines():
        if line.strip().startswith("```"):
            code_block = not code_block
            continue
        lines.append(line if code_block else MARKDOWN_PREFIX.sub("", line, count=1))
    return "\n".join(lines)


def compare_notes(run_dir: Path, run: dict, pdf_text: str) -> dict:
    try:
        notes_path = artifact_path(run_dir, run, "structured_notes")
        if notes_path is None:
            return unavailable("missing_structured_notes")
        notes = notes_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return unavailable("missing_structured_notes")
    except (OSError, ValueError, KeyError, TypeError) as error:
        return unavailable("invalid_structured_notes", detail=str(error))

    notes_tokens = tokens(markdown_text(notes))
    if not notes_tokens:
        return unavailable("empty_structured_notes")
    pdf_tokens = tokens(pdf_text)
    # Usiamo l'ordine del testo: avere le stesse parole sparse non basta.
    return checked(
        notes_tokens == pdf_tokens,
        method="normalized_token_sequence",
        notes_tokens=len(notes_tokens),
        pdf_tokens=len(pdf_tokens),
        notes_artifact=notes_path.relative_to(run_dir).as_posix(),
    )


def evaluate_pdf(run_path: Path, run: dict) -> dict:
    run_dir = run_path.resolve().parent
    try:
        pdf_path = artifact_path(run_dir, run, "final_pdf")
        if pdf_path is None:
            return blocked_pdf(checked(False, reason="pdf_not_declared"), "pdf_not_declared")
        relative = pdf_path.relative_to(run_dir).as_posix()
        if not pdf_path.is_file():
            return blocked_pdf(checked(False, reason="missing_pdf_file"), "missing_pdf_file", relative)
    except (OSError, ValueError, KeyError, TypeError) as error:
        return blocked_pdf(
            unavailable("invalid_pdf_artifact", detail=str(error)), "invalid_pdf_artifact"
        )

    presence = checked(True)
    try:
        from pypdf import PdfReader
        from pypdf.errors import PyPdfError
    except ImportError:
        return blocked_pdf(presence, "pdf_reader_unavailable", relative)

    parse_errors = (PyPdfError, ValueError, KeyError, TypeError, IndexError)
    extraction_errors = (OSError,) + parse_errors
    try:
        reader = PdfReader(pdf_path, strict=True)
        if reader.is_encrypted:
            return blocked_pdf(presence, "encrypted_pdf", relative)
        page_count = len(reader.pages)
    except OSError:
        return blocked_pdf(presence, "unreadable_pdf", relative)
    except parse_errors as error:
        result = blocked_pdf(presence, "invalid_pdf", relative)
        result["validity"] = checked(False, reason="invalid_pdf", detail=str(error))
        return result

    result = {
        "artifact_path": relative,
        "presence": presence,
        "validity": checked(True, page_count=page_count),
    }
    try:
        pages = [AIPPUNTI_FOOTER.sub("", page.extract_text() or "").strip() for page in reader.pages]
    except extraction_errors as error:
        result["text_extractability"] = unavailable("text_extraction_failed", detail=str(error))
        result["content_preservation"] = unavailable("text_extraction_failed")
        return result

    pdf_text = "\n".join(page for page in pages if page)
    result["text_extractability"] = checked(
        bool(pdf_text),
        pages_with_text=sum(bool(page) for page in pages),
        characters=len(pdf_text),
    )
    result["content_preservation"] = (
        compare_notes(run_dir, run, pdf_text) if pdf_text else unavailable("no_extractable_text")
    )
    return result
