"""Diagnostica privata su una preparazione indicata esplicitamente."""

import os
from io import BytesIO
from pathlib import Path

from .config import load_settings
from .ground_truth import preliminary
from .materials import PreparedMaterials


def sample_pdf(*, centered=False):
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                             NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    labels = b"40 30 Td (A        B) Tj"
    if centered:
        # Helvetica: A e B misurano entrambe 667 millesimi di em.
        half_width = 14 * 667 / 2000
        labels = f"{50 - half_width:.3f} 30 Td (A) Tj 70 0 Td (B) Tj".encode("ascii")
    for content in (b"BT /F1 16 Tf 30 240 Td (A = 1. B = 2.) Tj ET",
                    b"BT /F1 16 Tf 30 240 Td (C = A + B) Tj ET "
                    b"30 50 40 50 re f 100 50 40 100 re f BT /F1 14 Tf " + labels + b" ET"):
        page = writer.add_blank_page(width=300, height=300)
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
        stream = DecodedStreamObject()
        stream.set_data(content)
        page[NameObject("/Contents")] = writer._add_object(stream)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def plain_pdf():
    from pypdf import PdfReader, PdfWriter
    writer = PdfWriter()
    writer.add_page(PdfReader(BytesIO(sample_pdf())).pages[0])
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


if __name__ == "__main__":
    if os.environ.get("WORLDBENCH_GT_FIXTURES") == "create":
        import json
        from .artifacts import new_directory
        samples = new_directory(load_settings().data_root / "gt_samples")
        (samples / "sample.pdf").write_bytes(sample_pdf())
        (samples / "sample_centered.pdf").write_bytes(sample_pdf(centered=True))
        (samples / "lesson.txt").write_text("A = 1. B = 2. C = A + B.\n" * 300 + "Nello stesso sistema A = 4.", encoding="utf8")
        (samples / "plain.pdf").write_bytes(plain_pdf())
        (samples / "broken.pdf").write_bytes(b"%PDF-1.4\n%%EOF")
        import random
        for minutes in (30, 60, 90):
            rng = random.Random(minutes)
            rows = []
            for number in range(1, minutes * 6 + 1):
                mass, speed = rng.randint(2, 98), rng.randint(3, 80)
                rows.append(f"Nella prova {number} il carrello di massa {mass} kg percorre {speed * 5} metri in cinque secondi. La velocità media è {speed} metri al secondo.")
            script = "\n".join(rows)
            (samples / f"lecture{minutes}.txt").write_text(script, encoding="utf8")
            from .gt_sources import script_blocks
            n = len(list(script_blocks(0, script, 6000)))
            lesson = dict(instruction="Confronta le misure e conserva le condizioni.",
                          sources=[dict(file=f"lecture{minutes}.txt", role="audio_script")])
            (samples / f"lecture{minutes}.json").write_text(json.dumps(lesson), encoding="utf8")
            print(minutes, len(script.split()), len(script), n, 2*n+4)
        for name, filenames in {"text": ["plain.pdf"], "pdf": ["sample.pdf"],
                                "pdf_2a": ["sample_centered.pdf"], "pdf_2b": ["sample.pdf"], "broken": ["broken.pdf"],
                                "partial": ["sample.pdf", "broken.pdf"], "long": ["lesson.txt"],
                                "mixed": ["sample.pdf", "lesson.txt"], "empty": []}.items():
            instruction = "Prepara appunti dalle fonti disponibili." if filenames else (
                'Invia esattamente «Prepara appunti dal documento allegato.» senza fornire allegati.')
            sources = [dict(file=f, role="audio_script" if f.endswith(".txt") else "document") for f in filenames]
            (samples / (name + ".json")).write_text(json.dumps(dict(instruction=instruction, sources=sources)),
                                                   encoding="utf8")
        print(samples)
        raise SystemExit(0)
    path = Path(os.environ["WORLDBENCH_GT_PREPARATION"]).resolve()
    prepared = PreparedMaterials(path, path / "private" / "complete.json", ())
    send = os.environ.get("WORLDBENCH_GT_SEND") == "authorized"
    print(preliminary(prepared, load_settings(), authorized=send, estimate_only=not send))
