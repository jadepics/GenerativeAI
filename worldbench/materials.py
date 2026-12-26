"""Preparazione deterministica a partire dalle decisioni dell'interprete."""

from dataclasses import asdict, dataclass
from pathlib import Path

from .artifacts import (copy_file, file_record, new_directory, sha256_file,
                        utc_now, write_json)
from .audio import AudioError, add_white_noise
from .audio_cache import AudioCache
from .config import Settings
from .interpretation import Interpretation, SourceOperation, ExperimentError
from .tts import AzureSpeechTTS, TTSError, TTSProvider


class MaterialPreparationError(RuntimeError):
    """Preparazione fallita. Gli intermedi sono conservati."""


@dataclass(frozen=True)
class PreparedMaterials:
    directory: Path
    manifest_path: Path
    attachments: tuple[Path, ...]


def _noise_parameters(interpretation: Interpretation) -> dict[int, SourceOperation]:
    checked = Interpretation.from_dict(interpretation.to_dict(), interpretation.scenario)
    return {op.source_index: op for op in checked.private.operations if op.kind == "add_noise"}


def _pdf_diagnostic(path: Path) -> dict:
    """Controlli superficiali; preserva anche documenti intenzionalmente problematici."""
    with path.open("rb") as stream:
        header = stream.read(1024)
        stream.seek(max(0, path.stat().st_size - 2048))
        trailer = stream.read()
    return {"pdf_header_found": b"%PDF-" in header, "pdf_eof_found": b"%%EOF" in trailer,
            "full_pdf_validation": "not_performed"}


def prepare_materials(interpretation: Interpretation, settings: Settings,
                      *, provider: TTSProvider | None = None,
                      force_regenerate: bool = False) -> PreparedMaterials:
    """Crea una preparazione nuova e conserva originali, derivati e provenienza."""
    provider = provider if provider is not None else AzureSpeechTTS(settings.azure_key)
    directory = new_directory(settings.data_root / "preparations")
    private = directory / "private"
    public = directory / "attachments"
    private.mkdir()
    public.mkdir()
    write_json(private / "interpretation.json", interpretation.to_dict())
    write_json(private / "started.json", {"timestamp": utc_now(), "scenario_id": interpretation.scenario.scenario_id,
                                          "status": "running"})
    attachments = []
    records = []
    cache = AudioCache(settings.data_root / "audio_cache", provider, settings.monthly_limit)
    try:
        snrs = _noise_parameters(interpretation)
        originals = []
        scripts = {}
        estimated_keys = set()
        estimated_characters = estimated_units = 0
        # Copia e valida tutte le fonti e stima il consumo prima della prima API.
        for index, source in enumerate(interpretation.scenario.sources):
            folder = private / f"source_{index:03d}"
            folder.mkdir()
            attachment_folder = public / f"source_{index:03d}"
            attachment_folder.mkdir()
            name = Path(source.file).name
            original = folder / name
            original_record = copy_file(source.resolved_path, original)
            if sha256_file(source.resolved_path) != original_record["sha256"]:
                raise MaterialPreparationError(f"Fonte {index} modificata durante la copia")
            record = {"source_index": index, "file": source.file, "resolved_path": str(source.resolved_path),
                      "role": source.role, "original": original_record}
            records.append(record)
            write_json(folder / "original.json", record)
            originals.append((folder, attachment_folder, original))
            if source.role == "audio_script":
                # La decodifica preserva gli a capo originali; l'eventuale BOM è un marcatore di codifica.
                try:
                    script = original.read_bytes().decode("utf-8-sig")
                except UnicodeError:
                    raise MaterialPreparationError(f"Fonte {index}: script non UTF-8") from None
                scripts[index] = script
                estimate = cache.estimate(script, settings.speech, force_regenerate=force_regenerate)
                duplicate = not force_regenerate and estimate.cache_key in estimated_keys
                write_json(folder / "estimate.json", {**asdict(estimate), "shared_within_preparation": duplicate})
                if not duplicate:
                    estimated_characters += estimate.characters
                    estimated_units += estimate.conservative_units
                estimated_keys.add(estimate.cache_key)
        write_json(private / "estimate.json", {"characters": estimated_characters,
                                                "conservative_units": estimated_units})
        cache.check_budget(estimated_units)

        for index, (folder, attachment_folder, original) in enumerate(originals):
            source = interpretation.scenario.sources[index]
            record = records[index]
            name = original.name
            if source.role == "document":
                attachment = attachment_folder / name
                record["document_check"] = _pdf_diagnostic(original)
                record["attachment"] = copy_file(original, attachment)
            else:
                audio = cache.synthesize(scripts[index], settings.speech, force_regenerate=force_regenerate)
                record["synthesis"] = {
                    "provider": provider.name, "config": asdict(settings.speech),
                    "cache_key": audio.cache_key, "generation": str(audio.generation_dir),
                    "manifest": file_record(audio.manifest_path),
                    "plan": file_record(audio.generation_dir / "plan.json"),
                    "clean_audio": file_record(audio.path),
                    "reused_audio": audio.reused_audio, "reused_segments": audio.reused_segments,
                    "synthesized_segments": audio.synthesized_segments,
                    "characters_sent": audio.characters_sent, "conservative_units": audio.conservative_units,
                    "semantic_verification": "not_performed",
                }
                write_json(folder / "synthesis.json", record["synthesis"])
                final = audio.path
                stem = Path(name).stem
                if index in snrs:
                    final = folder / "noisy.wav"
                    record["noise"] = add_white_noise(audio.path, final, snrs[index].snr_db, settings.noise_seed)
                    record["noise"]["origin"] = snrs[index].origin
                    record["noise"]["artifact"] = file_record(final)
                    write_json(folder / "noise.json", record["noise"])
                attachment = attachment_folder / (stem + ".wav")
                record["attachment"] = copy_file(final, attachment)
            attachments.append(attachment)
            write_json(folder / "complete.json", record)
        manifest_path = private / "complete.json"
        write_json(manifest_path, {"status": "completed", "timestamp": utc_now(),
                                   "scenario_id": interpretation.scenario.scenario_id,
                                   "sources": records})
        return PreparedMaterials(directory, manifest_path, tuple(attachments))
    except (Exception, KeyboardInterrupt) as exc:
        detail = str(exc) if isinstance(exc, (MaterialPreparationError, AudioError, TTSError, ExperimentError)) else type(exc).__name__
        write_json(private / "failed.json", {"status": "failed", "timestamp": utc_now(),
                                             "error_type": type(exc).__name__, "reason": detail, "sources": records})
        if isinstance(exc, KeyboardInterrupt):
            raise
        raise MaterialPreparationError(f"Preparazione interrotta in {directory}: {detail}") from exc
