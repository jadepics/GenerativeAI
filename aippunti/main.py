"""AIppunti: python main.py [--request richiesta.json]."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from app.foundation import Policy, execute


def main() -> int:
    parser = argparse.ArgumentParser(description="AIppunti V2 - appunti agentici da audio/PDF")
    parser.add_argument("--request", default=None, help="Percorso JSON alternativo")
    args = parser.parse_args()
    app_dir = Path(__file__).resolve().parent
    try:
        from dotenv import load_dotenv
        load_dotenv(app_dir / ".env")
    except ImportError:
        print("Dipendenza assente: esegui python -m pip install -r ../requirements.txt", file=sys.stderr)
        return 2
    request_file = Path(args.request).expanduser() if args.request else app_dir / "richiesta.json"
    if not request_file.is_absolute():
        request_file = (Path.cwd() / request_file).resolve()
    try:
        manifest, status = execute(request_file, Policy.from_environment(app_dir))
    except Exception as exc:
        print(f"Errore prima della creazione della run: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(f"run.json: {manifest}")
    print(f"status: {status}")
    if status != "completed":
        import json
        try:
            error = json.loads(manifest.read_text(encoding="utf-8")).get("error")
            if error:
                print(f"motivo: {error.get('message', error)}")
        except (OSError, ValueError):
            pass
    return 0 if status == "completed" else (3 if status == "partial" else 1)


if __name__ == "__main__":
    raise SystemExit(main())
