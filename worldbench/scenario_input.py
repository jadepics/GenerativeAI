"""Caricamento e validazione del JSON sperimentale di WorldBench."""

import json
import re
import stat
from pathlib import Path
from uuid import uuid4

from .models import Scenario, ScenarioSource, SourceRole

_SCENARIO_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,80}")
_RESERVED_ID = re.compile(r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", re.IGNORECASE)
_ROLES_BY_SUFFIX: dict[str, SourceRole] = {".pdf": "document", ".txt": "audio_script"}
_INFERABLE_SUFFIXES = {".pdf"}


class ScenarioInputError(ValueError):
    """Impossibile caricare uno scenario."""


class ScenarioFormatError(ScenarioInputError):
    """JSON o campi dello scenario non validi."""


class SourceAvailabilityError(ScenarioInputError):
    """Una fonte dichiarata non è disponibile come file."""


def _validate_fields(
    data: dict, location: str, required: set[str], optional: set[str]
) -> None:
    if missing := required - data.keys():
        raise ScenarioFormatError(f"{location}: campi obbligatori mancanti: {', '.join(sorted(missing))}")
    if unknown := data.keys() - required - optional:
        raise ScenarioFormatError(f"{location}: campi non riconosciuti: {', '.join(sorted(unknown))}")


def _load_source(data: object, index: int, base_dir: Path) -> ScenarioSource:
    location = f"sources[{index}]"
    if not isinstance(data, dict):
        raise ScenarioFormatError(f"{location}: atteso un oggetto JSON")
    _validate_fields(data, location, {"file"}, {"role"})

    reference = data["file"]
    if not isinstance(reference, str) or not reference.strip() or "\x00" in reference:
        raise ScenarioFormatError(f"{location}.file: attesa una stringa di percorso valida e non vuota")
    role = data.get("role")
    if "role" in data and role not in _ROLES_BY_SUFFIX.values():
        raise ScenarioFormatError(f"{location}.role: atteso 'document' o 'audio_script'")

    path = Path(reference)
    if not path.is_absolute():
        if path.anchor:
            raise ScenarioFormatError(f"{location}.file: percorso con radice o unità incompleta")
        path = base_dir / path
    try:
        resolved = path.resolve(strict=True)
        mode = resolved.stat().st_mode
    except FileNotFoundError as exc:
        raise SourceAvailabilityError(f"{location}.file: file inesistente ({reference!r})") from exc
    except (OSError, RuntimeError) as exc:
        raise SourceAvailabilityError(f"{location}.file: file non accessibile ({reference!r}): {exc}") from exc
    if stat.S_ISDIR(mode):
        raise SourceAvailabilityError(f"{location}.file: il percorso indica una directory ({reference!r})")
    if not stat.S_ISREG(mode):
        raise SourceAvailabilityError(f"{location}.file: il percorso non indica un file regolare ({reference!r})")

    suffix = path.suffix.lower()
    expected_role = _ROLES_BY_SUFFIX.get(suffix)
    if expected_role is None:
        raise ScenarioFormatError(f"{location}.file: estensione non supportata ({suffix or 'assente'})")
    if "role" not in data and suffix not in _INFERABLE_SUFFIXES:
        raise ScenarioFormatError(f"{location}.role: indicare esplicitamente '{expected_role}' per {suffix}")
    if "role" in data and role != expected_role:
        raise ScenarioFormatError(f"{location}.role: {role!r} incompatibile con {suffix}; atteso '{expected_role}'")
    return ScenarioSource(reference, resolved, expected_role)


def load_scenario(path: str | Path) -> Scenario:
    """Legge un input UTF-8 e risolve le fonti rispetto alla cartella del JSON."""
    scenario_file = Path(path).absolute()
    try:
        data = json.loads(scenario_file.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ScenarioFormatError(
            f"{scenario_file}: JSON non valido alla riga {exc.lineno}, colonna {exc.colno}: {exc.msg}"
        ) from exc
    except UnicodeError as exc:
        raise ScenarioFormatError(f"{scenario_file}: il JSON deve essere codificato in UTF-8") from exc
    except OSError as exc:
        raise ScenarioInputError(f"{scenario_file}: impossibile leggere il JSON: {exc}") from exc

    if not isinstance(data, dict):
        raise ScenarioFormatError("scenario: atteso un oggetto JSON")
    _validate_fields(data, "scenario", {"instruction", "sources"}, {"scenario_id"})

    instruction = data["instruction"]
    if not isinstance(instruction, str) or not instruction.strip():
        raise ScenarioFormatError("instruction: attesa una stringa non vuota")
    if not isinstance(data["sources"], list):
        raise ScenarioFormatError("sources: atteso un array")

    if "scenario_id" in data:
        scenario_id = data["scenario_id"]
        if (
            not isinstance(scenario_id, str)
            or not _SCENARIO_ID.fullmatch(scenario_id)
            or _RESERVED_ID.fullmatch(scenario_id)
        ):
            raise ScenarioFormatError(
                "scenario_id: usare 1–81 lettere ASCII, cifre, trattini o underscore, "
                "iniziando con lettera o cifra ed evitando i nomi riservati da Windows"
            )
    else:
        scenario_id = f"scenario_{uuid4().hex}"

    sources = tuple(
        _load_source(source, index, scenario_file.parent)
        for index, source in enumerate(data["sources"])
    )
    return Scenario(scenario_id, instruction, sources)
