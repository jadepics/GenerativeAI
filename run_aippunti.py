#!/usr/bin/env python3
"""Prepara l'ambiente locale di AIppunti o avvia la sua CLI."""
from __future__ import annotations

import os
import subprocess
import sys
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent
APP = ROOT / "aippunti"
ENVIRONMENT = ROOT / ".venv"
VENV_PYTHON = (ENVIRONMENT / "Scripts" / "python.exe" if os.name == "nt"
               else ENVIRONMENT / "bin" / "python")


def setup() -> int:
    if sys.version_info < (3, 10):
        print("Installa Python 3.10 o successivo per configurare AIppunti.", file=sys.stderr)
        return 2
    try:
        if not VENV_PYTHON.is_file():
            venv.EnvBuilder(with_pip=True).create(ENVIRONMENT)
        subprocess.run(
            [str(VENV_PYTHON), "-m", "pip", "install", "-r", str(ROOT / "requirements.txt")],
            check=True,
        )
        env_path = APP / ".env"
        template = (APP / ".env.example").read_bytes()
        try:
            with env_path.open("xb") as configuration:
                configuration.write(template)
        except FileExistsError:
            pass
        else:
            print("Creato aippunti/.env. Inserisci lì le chiavi API personali.")
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"Configurazione AIppunti non riuscita: {exc}", file=sys.stderr)
        return 1
    print("Ambiente AIppunti pronto.")
    return 0


def main(args: list[str]) -> int:
    if args == ["--setup"]:
        return setup()
    if not VENV_PYTHON.is_file():
        launcher = "py -3" if os.name == "nt" else "python3"
        print(f"Ambiente mancante. Esegui {launcher} run_aippunti.py --setup dalla root.",
              file=sys.stderr)
        return 2
    command = [str(APP / "check_groq.py")] if args == ["--check-groq"] else [str(APP / "main.py"), *args]
    try:
        return subprocess.run([str(VENV_PYTHON), *command]).returncode
    except OSError as exc:
        print(f"Impossibile avviare l'ambiente AIppunti: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
