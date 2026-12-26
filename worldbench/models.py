"""Modelli interni per l'input dello sperimentatore."""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

SourceRole = Literal["document", "audio_script"]


@dataclass(frozen=True)
class ScenarioSource:
    file: str
    resolved_path: Path
    role: SourceRole


@dataclass(frozen=True)
class Scenario:
    scenario_id: str
    instruction: str
    sources: tuple[ScenarioSource, ...]
