"""Diagnostica privata su una preparazione indicata esplicitamente."""

import os
import json
from io import BytesIO
from pathlib import Path

from .config import Settings, load_settings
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
        samples = new_directory(Settings().data_root / "gt_samples")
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
            lesson = dict(instruction="Confronta le misure e conserva le condizioni.",
                          sources=[dict(file=f"lecture{minutes}.txt", role="audio_script")])
            (samples / f"lecture{minutes}.json").write_text(json.dumps(lesson), encoding="utf8")
            from .gt_segments import adaptive, forecast
            parts = list(adaptive(script_blocks(0, script, 6000)))
            print(minutes, len(script.split()), len(script), len(parts), 2*len(parts)+2,forecast(parts))
        for name, filenames in {"text": ["plain.pdf"], "pdf": ["sample.pdf"],
                                "pdf_2a": ["sample_centered.pdf"], "pdf_2b": ["sample.pdf"], "broken": ["broken.pdf"],
                                "partial": ["sample.pdf", "broken.pdf"], "long": ["lesson.txt"],
                                "mixed": ["sample.pdf", "lesson.txt"], "empty": []}.items():
            instruction = "Prepara appunti dalle fonti disponibili." if filenames else (
                'Invia esattamente «Prepara appunti dal documento allegato.» senza fornire allegati.')
            sources = [dict(file=f, role="audio_script" if f.endswith(".txt") else "document") for f in filenames]
            (samples / (name + ".json")).write_text(json.dumps(dict(instruction=instruction, sources=sources)),
                                                   encoding="utf8")
        dense = []
        for i in range(1, 541):
            dense.append(f"Nel circuito Z{i} la resistenza vale {i} ohm, la corrente {i+1} mA, "
                         f"la massa {i+2} g, la durata {i+3} s, la temperatura {i+4} K e la capacità {i+5} nF.")
        (samples / "dense90.txt").write_text("\n".join(dense), encoding="utf8")
        (samples / "contrast.txt").write_text("A = 1. B = 7 nello stesso sistema.", encoding="utf8")
        for name, files in {"dense90": ["dense90.txt"], "cross": ["plain.pdf","contrast.txt"]}.items():
            sources = [dict(file=f, role="audio_script" if f.endswith(".txt") else "document") for f in files]
            (samples / (name+".json")).write_text(json.dumps(dict(instruction="Conserva misure e condizioni.",
                                                   sources=sources)), encoding="utf8")
        expected = {"cross": {"equivalent": ["A = 1", "A = 1"], "conflict": ["B = 2", "B = 7"]},
                    "dense90": {"quantities": 3240, "circuits": 540, "first": "Z1", "last": "Z540"}}
        (samples / "expected_private.json").write_text(json.dumps(expected), encoding="utf8")
        from .gt_sources import script_blocks
        from .gt_segments import adaptive, forecast
        parts = list(adaptive(script_blocks(0, "\n".join(dense), 6000)))
        print("dense90", len(parts), 2*len(parts)+2, forecast(parts))
        from .gt_sources import pdf_blocks
        for name in ("cross","mixed"):
            blocks = []
            for index, src in enumerate(json.loads((samples/(name+".json")).read_text(encoding="utf8"))["sources"]):
                path = samples/src["file"]
                if path.suffix==".txt":
                    blocks.extend(script_blocks(index,path.read_text(encoding="utf8"),6000))
                else:
                    blocks.extend(pdf_blocks(index,path,6))
            parts = list(adaptive(blocks))
            print(name,len(parts),2*len(parts)+2,forecast(parts))
        print(samples)
        raise SystemExit(0)
    path = Path(os.environ["WORLDBENCH_GT_PREPARATION"]).resolve()
    prepared = PreparedMaterials(path, path / "private" / "complete.json", ())
    send = os.environ.get("WORLDBENCH_GT_SEND") == "authorized"
    from .gt_batches import Limits
    limits = Limits(**json.loads(os.environ.get("WORLDBENCH_GT_LIMITS", "{}"))) if "WORLDBENCH_GT_LIMITS" in os.environ else Limits()
    approval = os.environ.get("WORLDBENCH_GT_APPROVE")
    explicit = os.environ.get("WORLDBENCH_GT_CEILINGS")
    if explicit and send:
        raise ValueError("Rimuovere i tetti proposti prima dell'invio")
    if approval and send:
        raise ValueError("Separare approvazione e invio")
    record = preliminary(prepared, load_settings(), authorized=send, estimate_only=not send,
                         limits=limits, approval=approval, ceilings=json.loads(explicit) if explicit else None, factor=os.getenv("WORLDBENCH_GT_FACTOR","1.25"))
    print(record)
    if not send:
        print(json.dumps(json.loads(record.read_text(encoding="utf8"))["adaptive_budget"],indent=2))
