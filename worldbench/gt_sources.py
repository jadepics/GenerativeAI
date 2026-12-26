"""Evidenze originali, contesto sovrapposto e coordinate a base uno."""

from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from .artifacts import file_record, read_json, sha256_bytes
from .materials import PreparedMaterials


@dataclass
class Evidence:
    source: int
    unit: str
    first: int
    last: int
    text: str = ""
    pdf: bytes | None = None
    error: str = ""

    def model_metadata(self):
        data = self.metadata()
        if self.pdf is not None:
            data.update(first=1, last=self.last - self.first + 1, page_count=self.last - self.first + 1)
        return data

    def metadata(self):
        return dict(source=self.source, unit=self.unit, first=self.first, last=self.last,
                    text=self.text, pdf_hash=sha256_bytes(self.pdf) if self.pdf else None,
                    error=self.error)


def script_blocks(index, script, limit):
    lines = script.splitlines(keepends=True)
    start = 0
    while start < len(lines):
        end = start
        size = 0
        boundary = None
        while end < len(lines) and size + len(lines[end]) <= limit:
            size += len(lines[end])
            end += 1
            if size >= limit // 2 and lines[end - 1].rstrip().endswith((".", "!", "?", ":")):
                boundary = end
        if end == start:
            # Intervallo di caratteri assoluto per righe eccezionalmente lunghe.
            offset = sum(map(len, lines[:start]))
            line = lines[start]
            for pos in range(0, len(line), limit):
                lo = max(0, pos - min(200, limit // 8))
                part = line[lo:pos + limit]
                yield Evidence(index, "character", offset + lo + 1, offset + lo + len(part), part)
            start += 1
            continue
        if end < len(lines) and boundary:
            end = boundary
        lo = start - 1 if start and len(lines[start - 1]) <= limit // 4 else start
        text = "".join(f"{i + 1}: {lines[i]}" for i in range(lo, end))
        yield Evidence(index, "line", lo + 1, end, text)
        start = end


def pdf_blocks(index, path, pages):
    from pypdf import PdfReader, PdfWriter
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(BytesIO(path.read_bytes()), strict=True)
        count = len(reader.pages)
    except (PyPdfError, ValueError, OSError, KeyError, IndexError, TypeError, RecursionError, NotImplementedError):
        yield Evidence(index, "page", 0, 0, error="PDF non decodificabile")
        return
    if not count:
        yield Evidence(index, "page", 0, 0, error="PDF senza pagine")
    start = 0
    while start < count:
        end = min(start + pages, count)
        lo = start - 1 if start and pages > 1 else start
        while True:
            try:
                writer = PdfWriter()
                for number in range(lo, end):
                    writer.add_page(reader.pages[number])
                stream = BytesIO()
                writer.write(stream)
                data = stream.getvalue()
                if len(data) <= 12_000_000:
                    yield Evidence(index, "page", lo + 1, end, pdf=data)
                    break
            except (PyPdfError, ValueError, OSError, KeyError, IndexError, TypeError, RecursionError, NotImplementedError):
                pass
            if lo < start:
                lo = start
            elif end > start + 1:
                end = start + (end - start) // 2
            else:
                yield Evidence(index, "page", start + 1, end, error="Pagina illeggibile o oltre limite locale")
                break
        start = end


def check_coverage(parts, length, lines=None):
    offsets = [0]
    for line in lines or []:
        offsets.append(offsets[-1] + len(line))
    covered = 0
    for part in parts:
        start, end = part.first - 1, part.last
        if lines is not None and part.unit == "line":
            if not 0 <= start < end < len(offsets):
                raise ValueError("Intervallo righe non valido")
            start, end = offsets[start], offsets[end]
        if not 0 <= start <= covered < end <= length:
            raise ValueError("Copertura incoerente")
        covered = end
    if covered != length:
        raise ValueError("Copertura incompleta")


def inspect_sources(prepared: PreparedMaterials, chars, pages):
    private = prepared.directory / "private"
    if prepared.manifest_path.resolve() != (private / "complete.json").resolve():
        raise ValueError("Manifest inatteso")
    manifest = read_json(prepared.manifest_path)
    plan = read_json(private / "interpretation.json")
    if private.is_symlink() or prepared.manifest_path.is_symlink():
        raise ValueError("Preparazione privata non valida")
    scenario = plan["scenario"]
    if (manifest["status"] != "completed" or manifest["scenario_id"] != scenario["scenario_id"]
            or len(manifest["sources"]) != len(scenario["sources"])):
        raise ValueError("Preparazione incoerente")
    if prepared.attachments and len(prepared.attachments) != len(manifest["sources"]):
        raise ValueError("Numero di allegati incoerente")
    blocks, transcripts, sources = [], [], []
    for i, item in enumerate(manifest["sources"]):
        folder = private / f"source_{i:03d}"
        binding = scenario["sources"][i]
        path = folder / Path(binding["file"]).name
        if (folder.is_symlink() or path.is_symlink() or item["source_index"] != i or any(item[k] != v for k, v in binding.items())
                or item != read_json(folder / "complete.json")
                or path.resolve().parent != folder.resolve() or item["original"] != file_record(path)):
            raise ValueError(f"Originale o manifest alterato: {i}")
        attachment = Path(item["attachment"]["path"])
        expected = prepared.directory / "attachments" / folder.name
        if (attachment.resolve().parent != expected.resolve() or expected.is_symlink()
                or attachment.is_symlink() or not attachment.is_file()
                or file_record(attachment) != item["attachment"]
                or (prepared.attachments and prepared.attachments[i].resolve() != attachment.resolve())):
            raise ValueError(f"Allegato mancante o alterato: {i}")
        if item["role"] == "document":
            reference = item["original"]
        else:
            reference = item["noise"]["artifact"] if "noise" in item else item["synthesis"]["clean_audio"]
        if reference["sha256"] != item["attachment"]["sha256"]:
            raise ValueError("Trasformazione incoerente")
        sources.append(dict(index=i, role=item["role"], sha256=item["original"]["sha256"]))
        if item["role"] == "audio_script":
            text = path.read_bytes().decode("utf-8-sig")
            transcripts.append(dict(source=i, text=text))
            if text.strip():
                parts = list(script_blocks(i, text, chars))
                check_coverage(parts, len(text), text.splitlines(keepends=True))
                blocks.extend(parts)
            else:
                blocks.append(Evidence(i, "line", 0, 0, error="Script vuoto"))
        elif item["role"] == "document":
            parts = list(pdf_blocks(i, path, pages))
            if parts and parts[0].first:
                from pypdf import PdfReader
                check_coverage(parts, len(PdfReader(BytesIO(path.read_bytes()), strict=True).pages))
            elif not parts:
                raise ValueError("PDF senza esito")
            blocks.extend(parts)
        else:
            raise ValueError("Ruolo sconosciuto")
        if file_record(path) != item["original"]:
            raise ValueError("Originale cambiato durante la lettura")
    return sources, blocks, transcripts or None, plan


def subdivide(block):
    middle = (block.first + block.last) // 2
    if block.pdf:
        from pypdf import PdfReader, PdfWriter
        pages = PdfReader(BytesIO(block.pdf)).pages
        for lo, hi in ((block.first, middle), (middle + 1, block.last)):
            writer = PdfWriter()
            for i in range(lo, hi + 1):
                writer.add_page(pages[i - block.first])
            stream = BytesIO()
            writer.write(stream)
            yield Evidence(block.source, block.unit, lo, hi, pdf=stream.getvalue())
    else:
        cut = middle - block.first + 1
        if block.unit == "line":
            cut = sum(map(len, block.text.splitlines(keepends=True)[:cut]))
        yield Evidence(block.source, block.unit, block.first, middle, block.text[:cut])
        yield Evidence(block.source, block.unit, middle + 1, block.last, block.text[cut:])
