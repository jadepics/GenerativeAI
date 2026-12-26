"""Prova manuale di un singolo scenario, senza TTS o preparazione."""

import os

from .config import load_settings
from .interpretation_cache import interpret_cached
from .scenario_input import load_scenario


def main() -> None:
    path = os.environ.get("WORLDBENCH_SMOKE_SCENARIO")
    if not path:
        raise SystemExit("Indicare WORLDBENCH_SMOKE_SCENARIO nel processo")
    result = interpret_cached(load_scenario(path), load_settings())
    print("Origine:", "cache" if result.reused else "generata")
    print("Tentativi:", len(result.attempts))
    print("Record privato:", result.version / "complete.json")


if __name__ == "__main__":
    main()
