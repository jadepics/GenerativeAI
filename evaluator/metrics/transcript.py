"""Legge le trascrizioni salvate da AIppunti e calcola WER e CER."""

from __future__ import annotations

import json
from pathlib import Path

from evaluator.metrics.stt import cer, wer


DEMO_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "stt_demo"


def read_transcript(run_path: Path, run: dict,
                    selected_path: Path | None = None) -> tuple[Path, str]:
    run_dir = run_path.resolve().parent
    transcripts = [
        (run_dir / artifact["path"]).resolve()
        for artifact in run["artifacts"]
        if artifact["type"] == "raw_transcription"
    ]
    if selected_path is None:
        if len(transcripts) != 1:
            raise ValueError("Seleziona una trascrizione quando il run contiene piu risultati STT.")
        transcript_path = transcripts[0]
    else:
        transcript_path = selected_path.resolve()
        if transcript_path not in transcripts:
            raise ValueError("La trascrizione selezionata non compare nel manifest del run.")

    if not transcript_path.is_relative_to(run_dir):
        raise ValueError("Il percorso della trascrizione deve rimanere nella cartella del run.")

    artifact = json.loads(transcript_path.read_text(encoding="utf-8"))
    hypothesis = artifact["provider_response"]["text"]
    if not isinstance(hypothesis, str):
        raise ValueError("Il campo provider_response.text non contiene una stringa.")
    return transcript_path, hypothesis


def valuta_stt(run_path: Path, reference_path: Path) -> tuple[float, float]:
    run = json.loads(run_path.read_text(encoding="utf-8"))
    _, hypothesis = read_transcript(run_path, run)
    reference = reference_path.read_text(encoding="utf-8")
    return wer(reference, hypothesis), cer(reference, hypothesis)


if __name__ == "__main__":
    word_rate, char_rate = valuta_stt(
        DEMO_DIR / "run" / "run.json",
        DEMO_DIR / "reference.txt",
    )
    print(f"WER: {word_rate:.6f}")
    print(f"CER: {char_rate:.6f}")
