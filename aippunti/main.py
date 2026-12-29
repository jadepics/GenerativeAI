"""AIppunti: python main.py [--request richiesta.json]."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from app.foundation import Policy, execute


def main() -> int:
    parser = argparse.ArgumentParser(description="AIppunti V2 - appunti agentici da audio/PDF")
    parser.add_argument("--request", default=None, help="Percorso JSON alternativo")
    parser.add_argument("--resume", action="store_true", help="Riprendi da trascrizioni, segmenti audio e appunti salvati")
    parser.add_argument("--ask", metavar="DOMANDA", help="Fai una domanda a una lezione già elaborata")
    parser.add_argument("--run", metavar="PERCORSO", help="Cartella della run o percorso del suo run.json")
    parser.add_argument("--retrieve-only", action="store_true", help="Mostra i passaggi trovati con la ricerca locale")
    args = parser.parse_args()
    if args.ask is not None and (not args.run or args.resume or args.request is not None):
        parser.error("--ask richiede --run e si usa separatamente da --request e --resume")
    if args.ask is None and (args.run or args.retrieve_only):
        parser.error("--run e --retrieve-only si usano con --ask")
    app_dir = Path(__file__).resolve().parent
    try:
        from dotenv import load_dotenv
        load_dotenv(app_dir / ".env")
    except ImportError:
        print("Dipendenza assente: esegui python -m pip install -r ../requirements.txt", file=sys.stderr)
        return 2
    if args.ask is not None:
        from app.groq_gateway import ProviderError
        from app.rag import ask_lesson

        try:
            answer = ask_lesson(Policy.from_environment(app_dir), Path(args.run), args.ask,
                                retrieve_only=args.retrieve_only)
        except (ValueError, OSError, ProviderError) as exc:
            print(f"Impossibile rispondere alla domanda: {exc}", file=sys.stderr)
            return 1
        print(answer)
        return 0
    request_file = Path(args.request).expanduser() if args.request else app_dir / "richiesta.json"
    if not request_file.is_absolute():
        request_file = (Path.cwd() / request_file).resolve()
    try:
        manifest, status = execute(request_file, Policy.from_environment(app_dir), resume=args.resume)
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
