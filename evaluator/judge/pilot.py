"""Prove del Judge sui casi annotati, a gruppi di due o con una singola variante."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path

from evaluator.judge.contract import RUBRIC_VERSION, build_judge_payload, compare_to_expected


MODEL = "openai/gpt-oss-20b"
ALIASES = ("A", "B")
MAX_CALLS = 3
MAX_COMPLETION_TOKENS = 2800
REASONING_EFFORT = "medium"


def provider_schema(schema: dict) -> dict:
    """Adatta lo schema a Groq. Il validatore locale ricontrolla i vincoli."""
    unsupported = {"uniqueItems", "minLength", "minItems", "maxItems"}
    return {
        key: provider_schema(value) if isinstance(value, dict) else value
        for key, value in schema.items() if key not in unsupported
    }


def build_request(case: dict) -> dict:
    samples = case["samples"]
    if len(samples) not in (1, 2):
        raise ValueError("Il pilot accetta una o due varianti per scenario.")
    aliases = ALIASES[:len(samples)]
    payload = build_judge_payload(case, samples[0])
    shared = {key: value for key, value in payload["input"].items() if key != "notes"}
    shared["variants"] = {alias: sample["notes"] for alias, sample in zip(aliases, samples)}
    if len(aliases) == 1:
        scope = " Valuta gli appunti A rispetto alle evidenze."
    else:
        scope = (
            " Valuta separatamente A e B rispetto alle stesse evidenze. "
            "Non trasferire fatti o esiti da una variante all'altra."
        )
    instructions = payload["instructions"] + scope + " Rispondi solo con il JSON richiesto."
    schema = provider_schema(payload["response_schema"])
    return {
        "messages": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": json.dumps(shared, ensure_ascii=False)},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": f"judge_pilot_{RUBRIC_VERSION}",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {alias: schema for alias in aliases},
                    "required": list(aliases),
                    "additionalProperties": False,
                },
            },
        },
    }


def call_groq(client, request: dict) -> dict:
    from groq import APIError

    try:
        options = {"max_completion_tokens": MAX_COMPLETION_TOKENS, "reasoning_effort": REASONING_EFFORT, **request}
        answer = client.chat.completions.create(
            model=MODEL, temperature=0, include_reasoning=False, **options,
        )
    except APIError as error:
        response = getattr(error, "response", None)
        body = getattr(error, "body", None)
        if isinstance(body, dict) and isinstance(body.get("error"), dict):
            body = body["error"]
        return {"provider_error": {
            "type": type(error).__name__,
            "http_status": getattr(error, "status_code", None),
            "code": body.get("code") if isinstance(body, dict) else None,
            "retry_after": response.headers.get("retry-after") if response is not None else None,
        }}

    choice = answer.choices[0] if answer.choices else None
    return {
        "response_id": answer.id,
        "response_model": answer.model,
        "finish_reason": choice.finish_reason if choice else None,
        "content": choice.message.content if choice else None,
        "usage": answer.usage.model_dump() if answer.usage is not None else None,
    }


def compare_batch(case: dict, content: str) -> list:
    answers = json.loads(content)
    aliases = ALIASES[:len(case["samples"])]
    if not isinstance(answers, dict) or set(answers) != set(aliases):
        raise ValueError(f"Le chiavi della risposta devono essere: {', '.join(aliases)}.")
    variants = []
    for alias, sample in zip(aliases, case["samples"]):
        try:
            comparison = compare_to_expected(case, sample, answers[alias])
        except (ValueError, KeyError, TypeError) as error:
            comparison = {"status": "invalid", "sample_id": sample["id"], "detail": str(error)}
        else:
            comparison["status"] = "matched" if comparison["passed"] else "disagreed"
        variants.append({"alias": alias, **comparison})
    return variants


def checkpoint(output: Path, pilot: dict) -> None:
    temporary = output.with_suffix(".tmp")
    temporary.write_text(json.dumps(pilot, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                         encoding="utf-8")
    temporary.replace(output)


def summarize(pilot: dict) -> dict:
    cases = pilot["cases"]
    variants = [item["status"] for case in cases for item in case.get("variants", [])]
    usage = [case["usage"] for case in cases if case.get("usage") is not None]
    return {
        "requests_attempted": len(cases),
        "requests_answered": sum("response_id" in case for case in cases),
        "variants_matched": variants.count("matched"),
        "variants_disagreed": variants.count("disagreed"),
        "variants_invalid": variants.count("invalid"),
        "variants_not_compared": pilot["variants_expected"] - len(variants),
        "requests_with_usage": len(usage),
        "tokens": {
            name: sum(row[name] for row in usage if type(row.get(name)) is int)
            if any(type(row.get(name)) is int for row in usage) else None
            for name in ("prompt_tokens", "completion_tokens", "total_tokens")
        },
    }


def run_pilot(cases: list, output: Path, ask, *, single: bool = False) -> dict:
    call_budget = 1 if single else MAX_CALLS
    variants_per_case = 1 if single else 2
    if len(cases) != call_budget or any(len(case["samples"]) != variants_per_case for case in cases):
        raise ValueError(f"Attesi {call_budget} scenari con {variants_per_case} varianti ciascuno.")
    requests = [build_request(case) for case in cases]
    pilot = {
        "model": MODEL, "rubric_version": RUBRIC_VERSION, "temperature": 0,
        "reasoning_effort": REASONING_EFFORT,
        "max_completion_tokens_per_call": MAX_COMPLETION_TOKENS,
        "call_budget": call_budget, "variants_expected": sum(len(case["samples"]) for case in cases),
        "started_at": datetime.now(timezone.utc).isoformat(),
        "status": "running", "cases": [],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as file:
        json.dump(pilot, file)

    for case, request in zip(cases, requests):
        item = {"case_id": case["id"], "status": "awaiting_response", "request": request}
        pilot["cases"].append(item)
        checkpoint(output, pilot)
        item.update(ask(request))
        item["status"] = "provider_error" if "provider_error" in item else "received"
        # Salviamo la risposta anche se il confronto successivo fallisce.
        checkpoint(output, pilot)
        if item["status"] == "provider_error":
            pilot["status"] = "stopped_provider_error"
            break

        try:
            if item["finish_reason"] != "stop":
                raise ValueError(f"Risposta interrotta: {item['finish_reason']}.")
            item["variants"] = compare_batch(case, item["content"])
            item["status"] = "compared"
        except (ValueError, KeyError, TypeError) as error:
            item["status"] = "invalid_response"
            item["comparison_error"] = str(error)
        checkpoint(output, pilot)
    else:
        pilot["status"] = "completed"

    pilot["summary"] = summarize(pilot)
    checkpoint(output, pilot)
    return pilot


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", required=True, type=Path)
    parser.add_argument("--env-file", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--single", action="store_true", help="Un solo scenario, una variante, una chiamata.")
    args = parser.parse_args()
    from dotenv import dotenv_values
    from groq import Groq

    api_key = dotenv_values(args.env_file).get("GROQ_API_KEY")
    if not api_key or api_key.startswith("gsk_INSERISCI"):
        parser.error("Chiave Groq non configurata per il pilot.")
    cases = json.loads(args.fixture.read_text(encoding="utf-8"))["cases"]
    client = Groq(api_key=api_key, base_url="https://api.groq.com", timeout=60, max_retries=0)
    pilot = run_pilot(cases, args.output, lambda request: call_groq(client, request), single=args.single)
    print(json.dumps({"status": pilot["status"], **pilot["summary"]}, indent=2))
    print(f"Pilot JSON: {args.output.resolve()}")
    return 0 if pilot["status"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
