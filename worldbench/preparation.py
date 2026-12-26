"""Collegamento tra caricatore, interprete e materiali."""

from pathlib import Path

from .artifacts import write_json
from .config import Settings
from .interpretation import LLMProvider
from .interpretation_cache import interpret_cached
from .materials import PreparedMaterials, prepare_materials
from .scenario_input import load_scenario
from .tts import TTSProvider


def prepare_from_json(path: str | Path, settings: Settings, *, llm: LLMProvider | None = None,
                      tts: TTSProvider | None = None, regenerate_interpretation: bool = False,
                      regenerate_audio: bool = False) -> PreparedMaterials:
    scenario = load_scenario(path)
    result = interpret_cached(scenario, settings, provider=llm, regenerate=regenerate_interpretation)
    prepared = prepare_materials(result.interpretation, settings, provider=tts,
                                 force_regenerate=regenerate_audio)
    write_json(prepared.directory / "private" / "interpretation_origin.json",
               {"version": str(result.version), "reused": result.reused, "attempts": list(result.attempts)})
    return prepared
