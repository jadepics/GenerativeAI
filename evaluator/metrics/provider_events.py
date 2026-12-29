"""Riassume chiamate, durate e retry da un events.jsonl salvato da AIppunti."""

import argparse
from datetime import datetime
import json
from pathlib import Path


CALL_EVENTS = {
    "provider_call_started": "started",
    "provider_call_completed": "succeeded",
    "provider_call_failed": "failed",
}
RUN_BOUNDARIES = ("run_started", "run_finished")
TOOL_END_EVENTS = {"tool_completed", "tool_failed"}


def empty_counts() -> dict[str, int]:
    return {"started": 0, "succeeded": 0, "failed": 0}


def record_duration(groups: dict, key: str, duration: object) -> None:
    stats = groups.setdefault(key, {"total_ms": 0, "measured_events": 0, "missing_events": 0})
    if type(duration) is int and duration >= 0:
        stats["total_ms"] += duration
        stats["measured_events"] += 1
    else:
        stats["missing_events"] += 1


def recorded_duration(total_ms: int, measured_events: int, missing_events: int) -> dict:
    result = {
        "status": "computed" if measured_events else "unavailable",
        "value": total_ms if measured_events else None,
        "unit": "ms",
        "measured_events": measured_events,
        "missing_events": missing_events,
    }
    if not measured_events:
        result["reason"] = "no_recorded_durations"
    return result


def elapsed_run(boundaries: dict) -> dict:
    unavailable = {"status": "unavailable", "value": None, "unit": "ms"}
    if any(len(boundaries[name]) != 1 for name in RUN_BOUNDARIES):
        return {**unavailable, "reason": "missing_or_ambiguous_run_timestamps"}

    times = [boundaries[name][0] for name in RUN_BOUNDARIES]
    try:
        start, end = [
            datetime.fromisoformat(time.replace("Z", "+00:00")) for time in times
            if isinstance(time, str)
        ]
        if start.utcoffset() is None or end.utcoffset() is None or end < start:
            raise ValueError("Timestamp privi di fuso o in ordine inverso.")
    except ValueError:
        return {**unavailable, "reason": "invalid_run_timestamps"}

    return {"status": "computed", "value": round((end - start).total_seconds() * 1000), "unit": "ms"}


def summarize_provider_calls(events_path: Path) -> dict:
    """Riepiloga i tentativi registrati nel log."""
    totals = empty_counts()
    by_purpose = {}
    last_error = None
    boundaries = {name: [] for name in RUN_BOUNDARIES}
    provider_times = {}
    tool_times = {}
    retries = {"scheduled": 0, "started": 0, "by_purpose": {}}

    with events_path.open(encoding="utf-8") as log:
        for line_number, line in enumerate(log, start=1):
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError as error:
                raise ValueError(f"{events_path.name}, riga {line_number}: JSON non valido.") from error

            if not isinstance(event, dict) or not isinstance(event.get("event"), str):
                raise ValueError(f"{events_path.name}, riga {line_number}: tipo di evento mancante.")

            kind = event["event"]
            if kind in boundaries:
                boundaries[kind].append(event.get("timestamp"))
                continue
            if kind in TOOL_END_EVENTS:
                tool = event.get("tool")
                record_duration(tool_times, tool if isinstance(tool, str) and tool else "unknown",
                                event.get("duration_ms"))
                continue

            counter = CALL_EVENTS.get(kind)
            if counter is None and kind != "provider_retry":
                continue

            purpose = event.get("purpose") or "unknown"
            if not isinstance(purpose, str):
                raise ValueError(f"{events_path.name}, riga {line_number}: fase non valida.")

            # Un retry programmato può fermarsi prima del tentativo successivo.
            attempt = event.get("attempt")
            retry_key = None
            if kind == "provider_retry":
                retry_key = "scheduled"
            elif counter == "started" and type(attempt) is int and attempt > 1:
                retry_key = "started"
            if retry_key is not None:
                retries[retry_key] += 1
                retry_counts = retries["by_purpose"].setdefault(purpose, {"scheduled": 0, "started": 0})
                retry_counts[retry_key] += 1
            if counter is None:
                continue

            if purpose not in by_purpose:
                by_purpose[purpose] = empty_counts()
            totals[counter] += 1
            by_purpose[purpose][counter] += 1

            if counter in {"succeeded", "failed"}:
                record_duration(provider_times, purpose, event.get("duration_ms"))
            if counter == "failed":
                last_error = {
                    "purpose": purpose,
                    "model": event.get("model"),
                    "http_status": event.get("http_status"),
                    "line": line_number,
                }

    provider_totals = {
        key: sum(stats[key] for stats in provider_times.values())
        for key in ("total_ms", "measured_events", "missing_events")
    }
    # Il tempo del tool può includere quello del provider.
    durations = {
        "run": elapsed_run(boundaries),
        "provider_attempts": recorded_duration(**provider_totals),
        "provider_by_purpose": {
            name: recorded_duration(**stats) for name, stats in provider_times.items()
        },
        "tools": {name: recorded_duration(**stats) for name, stats in tool_times.items()},
    }
    return {
        "totals": totals, "by_purpose": by_purpose, "last_error": last_error,
        "durations": durations, "retries": retries,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events_path", type=Path, help="Percorso del file events.jsonl.")
    args = parser.parse_args()
    try:
        summary = summarize_provider_calls(args.events_path)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
