"""Genera evaluation.json dai file di un run già salvato."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from uuid import uuid4

from evaluator.judge.long_run import DEFAULT_MAX_CALLS, pace_grouped_requests
from evaluator.judge.run_report import RunJudgeOptions, evaluate_run_judge, request_online_judge
from evaluator.judge.saved_report import SavedJudgeInput, read_saved_judge
from evaluator.metrics.pdf_checks import artifact_path, evaluate_pdf
from evaluator.metrics.provider_events import summarize_provider_calls
from evaluator.metrics.source_coverage import evaluate_source_coverage
from evaluator.metrics.transcript import read_transcript
from evaluator.metrics.stt import cer, wer
from evaluator.worldbench_handoff import WorldBenchHandoff, check_handoff_ground_truth, read_handoff
from evaluator.worldbench_input import read_ground_truth


AUDIO_EXTENSIONS = {".wav", ".mp3", ".m4a"}


def report_path(source: Path, report_dir: Path) -> str:
    """Riferimento relativo al report, assoluto quando i volumi sono diversi."""
    source = source.resolve()
    try:
        return Path(os.path.relpath(source, report_dir.resolve())).as_posix()
    except ValueError:
        return source.as_posix()


def count_request_audio(request_path: Path | None, *, allow_empty: bool = False) -> int | None:
    if request_path is None:
        # Senza la richiesta non sappiamo se il run prevedeva audio.
        return None

    request = json.loads(request_path.read_text(encoding="utf-8"))
    attachments = request["attachments"]
    if not isinstance(attachments, list) or (not attachments and not allow_empty) or not all(
        isinstance(path, str) and path.strip() for path in attachments
    ):
        raise ValueError("La richiesta deve elencare gli allegati usati da AIppunti.")

    extensions = {Path(path).suffix.lower() for path in attachments}
    if not extensions <= AUDIO_EXTENSIONS | {".pdf"}:
        raise ValueError("La richiesta contiene un formato di allegato sconosciuto.")
    return sum(Path(path).suffix.lower() in AUDIO_EXTENSIONS for path in attachments)


def metrics_without_value(status: str, reason: str) -> dict:
    return {
        name: {"status": status, "value": None, "unit": "ratio", "reason": reason}
        for name in ("wer", "cer")
    }


def evaluate_stt(
    run: dict,
    run_path: Path,
    reference_path: Path | None,
    has_audio: bool | None,
    selected_transcript: Path | None = None,
    *,
    reference_text: str | None = None,
    reference_reason: str = "missing_reference",
) -> tuple[dict, list, Path | None]:
    has_transcript = any(
        artifact["type"] == "raw_transcription" for artifact in run["artifacts"]
    )

    if has_audio is False:
        if has_transcript:
            return metrics_without_value("unavailable", "request_run_mismatch"), [], None
        return metrics_without_value("not_applicable", "no_audio_input"), [], None

    if not has_transcript:
        reason = "missing_transcript" if has_audio else "missing_input_context"
        return metrics_without_value("unavailable", reason), [], None

    if reference_text is None and (reference_path is None or not reference_path.is_file()):
        return metrics_without_value("unavailable", reference_reason), [], None

    transcript_path = None
    try:
        transcript_path, hypothesis = read_transcript(run_path, run, selected_transcript)
        if reference_text is None:
            reference_text = reference_path.read_text(encoding="utf-8")
        word_rate, char_rate = wer(reference_text, hypothesis), cer(reference_text, hypothesis)
    except FileNotFoundError:
        reason = "missing_transcript" if transcript_path is None else "missing_reference"
        return metrics_without_value("unavailable", reason), [], transcript_path
    except (OSError, ValueError, KeyError, TypeError) as error:
        errors = [{"stage": "stt", "message": str(error)}]
        return metrics_without_value("unavailable", "invalid_stt_input"), errors, transcript_path

    metrics = {
        "wer": {"status": "computed", "value": word_rate, "unit": "ratio"},
        "cer": {"status": "computed", "value": char_rate, "unit": "ratio"},
    }
    return metrics, [], transcript_path


def evaluate_provider_calls(run_path: Path, report_dir: Path) -> dict:
    events_path = run_path.resolve().with_name("events.jsonl")
    log_path = report_path(events_path, report_dir)
    try:
        summary = summarize_provider_calls(events_path)
    except FileNotFoundError:
        return {
            "status": "unavailable",
            "value": None,
            "reason": "missing_events_log",
            "events_log": log_path,
        }
    except (OSError, ValueError) as error:
        return {
            "status": "unavailable",
            "value": None,
            "reason": "unreadable_events_log" if isinstance(error, OSError) else "invalid_events_log",
            "detail": str(error),
            "events_log": log_path,
        }

    return {"status": "computed", "value": summary, "events_log": log_path}


def build_evaluation(
    run_path: Path,
    reference_path: Path | None,
    output_path: Path,
    scenario_id: str | None = None,
    *,
    request_path: Path | None = None,
    recording_path: Path | None = None,
    selected_transcript: Path | None = None,
    evaluation_id: str | None = None,
    ground_truth_path: Path | None = None,
    saved_judge: SavedJudgeInput | None = None,
    run_judge: RunJudgeOptions | None = None,
    handoff: WorldBenchHandoff | None = None,
) -> dict:
    if run_judge is not None and (saved_judge is not None or not request_path or not ground_truth_path):
        raise ValueError("Il Judge di run richiede --request e --ground-truth ed è distinto dalla calibrazione.")
    run = json.loads(run_path.read_text(encoding="utf-8"))
    if handoff is not None:
        if (run_path.resolve() != handoff.run_path
                or request_path is None or request_path.resolve() != handoff.request_path
                or run["run_id"] != handoff.run_id or run["status"] != handoff.run_status):
            raise ValueError("Il manifest o la richiesta non coincidono con l'handoff WorldBench.")
        scenario_id = handoff.scenario_id
    audio_count = count_request_audio(request_path, allow_empty=handoff is not None)
    if audio_count is None and recording_path is not None:
        audio_count = 1

    ground_truth_info = None
    ground_truth = None
    reference_text = None
    reference_reason = "missing_reference"
    if ground_truth_path is not None:
        if reference_path is not None:
            raise ValueError("Passa un solo riferimento: --reference oppure --ground-truth.")
        ground_truth = read_ground_truth(ground_truth_path)
        if handoff is not None:
            check_handoff_ground_truth(handoff, ground_truth)
        if scenario_id is not None and scenario_id != ground_truth.scenario_id:
            raise ValueError("Lo scenario richiesto non coincide con quello della Ground Truth.")
        scenario_id = ground_truth.scenario_id

        transcript_count = len(ground_truth.transcripts)
        if audio_count is not None and audio_count == 0 and transcript_count:
            raise ValueError("La richiesta non contiene audio, ma la Ground Truth contiene script.")
        reference_source = None
        # Per più audio serve la mappatura delle fonti. L'ordine da solo non basta.
        if transcript_count > 1 or (audio_count is not None and audio_count > 1):
            reference_reason = "ambiguous_ground_truth_transcript"
        elif not transcript_count:
            reference_reason = "missing_ground_truth_transcript"
        else:
            source, text = next(iter(ground_truth.transcripts.items()))
            if text.strip():
                reference_source, reference_text = source, text
            else:
                reference_reason = "empty_ground_truth_transcript"

        if audio_count is None:
            audio_count = transcript_count
        ground_truth_info = {
            "path": report_path(ground_truth_path, output_path.parent),
            "sha256": ground_truth.sha256,
            "digest_verified": ground_truth.digest_verified,
            "status": ground_truth.status,
            "speech_verified": ground_truth.speech_verified,
            "scientific_check": ground_truth.scientific_check,
            "reference_source": reference_source,
        }

    has_audio = None if audio_count is None else audio_count > 0
    metrics, errors, transcript_path = evaluate_stt(
        run, run_path, reference_path, has_audio, selected_transcript,
        reference_text=reference_text, reference_reason=reference_reason,
    )
    judge = None
    if saved_judge is not None:
        # La risposta salvata appartiene a un caso di calibrazione.
        if run.get("synthetic") is not True:
            raise ValueError("Questa risposta del pilot puo essere collegata solo a un run sintetico.")
        if scenario_id is not None and scenario_id != saved_judge.case_id:
            raise ValueError("Lo scenario richiesto non coincide con il caso del Judge.")
        notes_path = artifact_path(run_path.resolve().parent, run, "structured_notes")
        if notes_path is None:
            raise ValueError("Il run sintetico deve dichiarare l'artefatto structured_notes.")
        judge = read_saved_judge(saved_judge, notes_path.read_text(encoding="utf-8"))
        judge["inputs"] = {
            "pilot": report_path(saved_judge.pilot_path, output_path.parent),
            "fixture": report_path(saved_judge.fixture_path, output_path.parent),
            "notes": report_path(notes_path, output_path.parent),
        }
        scenario_id = saved_judge.case_id
    if run_judge is not None:
        judge, judge_metrics = evaluate_run_judge(run_path, run, request_path, ground_truth, run_judge)
        judge["inputs"] = {
            "preparation": report_path(run_judge.preparation_path, output_path.parent)
            if run_judge.preparation_path else None,
            "saved_response": report_path(run_judge.response_path, output_path.parent)
            if run_judge.response_path else None,
        }
        metrics.update(judge_metrics)

    scope = "judge_run" if run_judge else "judge_calibration" if saved_judge else "stt"
    return {
        "schema_version": 1,
        "evaluation_id": evaluation_id or str(uuid4()),
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
        "scenario_id": scenario_id,
        "run_id": run["run_id"],
        "run_status": run["status"],
        "status": "completed",
        "scope": scope,
        "inputs": {
            "run_manifest": report_path(run_path, output_path.parent),
            "request": report_path(request_path, output_path.parent) if request_path else None,
            **({
                "handoff": report_path(handoff.path, output_path.parent),
                "preparation_manifest": report_path(handoff.preparation_path, output_path.parent),
            } if handoff is not None else {}),
            "has_audio": has_audio,
            "recording": report_path(recording_path, output_path.parent) if recording_path else None,
            "stt_artifact": report_path(transcript_path, output_path.parent) if transcript_path else None,
            "reference_transcript": (
                report_path(reference_path, output_path.parent) if reference_path else None
            ),
        },
        **({"ground_truth": ground_truth_info} if ground_truth_info is not None else {}),
        "normalization": {
            "lowercase": True,
            "collapse_whitespace": True,
            "preserve_punctuation": True,
            "cer_includes_internal_spaces": True,
        },
        "metrics": metrics,
        **({"judge": judge} if judge is not None else {}),
        "pdf": evaluate_pdf(run_path, run),
        "source_coverage": evaluate_source_coverage(run_path, run),
        "agentic": {"provider_calls": evaluate_provider_calls(run_path, output_path.parent)},
        "errors": errors,
    }


def write_evaluation(report: dict, output_path: Path) -> None:
    contents = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
    with output_path.open("x", encoding="utf-8") as file:
        file.write(contents + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--run", type=Path, help="Percorso di run.json.")
    inputs.add_argument("--handoff", type=Path, help="Consegna WorldBench con scenario, richiesta e run.")
    parser.add_argument("--request", type=Path, help="Richiesta originale inviata ad AIppunti.")
    references = parser.add_mutually_exclusive_group()
    references.add_argument("--reference", type=Path, help="Trascrizione di riferimento in formato TXT.")
    references.add_argument("--ground-truth", type=Path, help="File complete.json di WorldBench.")
    parser.add_argument("--output", required=True, type=Path, help="Percorso di evaluation.json.")
    parser.add_argument("--scenario-id", help="Identificativo dello scenario, se disponibile.")
    parser.add_argument("--judge-pilot", type=Path, help="Report pilot.json con la risposta salvata.")
    parser.add_argument("--judge-fixture", type=Path, help="JSON con il caso annotato.")
    parser.add_argument("--judge-case", help="ID del caso annotato.")
    parser.add_argument("--judge-sample", help="ID della variante annotata.")
    judge_mode = parser.add_mutually_exclusive_group()
    judge_mode.add_argument("--judge", action="store_true", help="Valuta gli appunti con Groq, a gruppi se serve.")
    judge_mode.add_argument("--judge-response", type=Path, help="Rileggi una risposta Judge già salvata.")
    parser.add_argument("--judge-max-calls", type=int, default=DEFAULT_MAX_CALLS,
                        help=f"Tetto delle chiamate del Judge online (default {DEFAULT_MAX_CALLS}).")
    parser.add_argument("--judge-preparation", type=Path, help="Manifest privato WorldBench per legare gli audio.")
    parser.add_argument("--judge-env-file", type=Path, default=Path("aippunti/.env"),
                        help="File locale con la chiave Groq per --judge.")
    args = parser.parse_args()
    if args.judge_max_calls < 1:
        parser.error("--judge-max-calls deve essere almeno 1.")

    handoff = None
    if args.handoff is not None:
        if any(value is not None for value in (args.request, args.scenario_id, args.judge_preparation)):
            parser.error("--handoff fornisce già richiesta, scenario e preparazione.")
        try:
            handoff = read_handoff(args.handoff)
        except (OSError, ValueError, KeyError, TypeError) as error:
            parser.error(str(error))
        args.run = handoff.run_path
        args.request = handoff.request_path
        args.scenario_id = handoff.scenario_id

    judge_args = (args.judge_pilot, args.judge_fixture, args.judge_case, args.judge_sample)
    if any(value is not None for value in judge_args) and not all(judge_args):
        parser.error("--judge-pilot, --judge-fixture, --judge-case e --judge-sample vanno usati insieme.")
    saved_judge = SavedJudgeInput(*judge_args) if all(judge_args) else None

    run_judge = None
    if args.judge or args.judge_response:
        if not args.request or not args.ground_truth or saved_judge:
            parser.error("Il Judge di run richiede --request e --ground-truth senza le opzioni del pilot.")
        run_judge = RunJudgeOptions(
            preparation_path=handoff.preparation_path if handoff else args.judge_preparation,
            response_path=args.judge_response,
            ask=pace_grouped_requests(lambda request: request_online_judge(request, args.judge_env_file))
            if args.judge else None,
            max_calls=args.judge_max_calls,
        )
    elif args.judge_preparation:
        parser.error("--judge-preparation va usato con --judge o --judge-response.")

    def evaluate():
        return build_evaluation(
            args.run, args.reference, args.output, args.scenario_id,
            request_path=args.request, ground_truth_path=args.ground_truth,
            saved_judge=saved_judge, run_judge=run_judge, handoff=handoff,
        )

    try:
        if args.judge:
            # Riserva il report prima di una chiamata con quota, anche per invocazioni simultanee.
            with args.output.open("x", encoding="utf-8") as file:
                file.write('{"status": "running", "scope": "judge_run"}\n')
                file.flush()
                report = evaluate()
                contents = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
                file.seek(0)
                file.write(contents + "\n")
                file.truncate()
        else:
            write_evaluation(evaluate(), args.output)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))

    print(f"evaluation.json: {args.output.resolve()}")


if __name__ == "__main__":
    main()
