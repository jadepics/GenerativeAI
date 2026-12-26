"""Ground Truth privata preliminare per una preparazione completata."""

import time
from dataclasses import asdict, replace
from pathlib import Path

from .artifacts import cache_lock, new_directory, read_json, write_json, utc_now
from .config import Settings
from .gemini import API_VERSION, GeminiProvider
from .gt_sources import inspect_sources, subdivide
from .gt_protocol import (ANALYSIS, CHECK, LOCAL, MERGE, REVIEW, RULE, TASKS, Invalid,
                          Session, digest, publish, recover, require, structure)
from .interpretation import ProviderError
from .materials import PreparedMaterials


def local_check(data, block):
    structure(data, LOCAL)
    for fact in data["facts"]:
        require(block.first <= fact["start"] <= fact["end"] <= block.last, "Riferimento fuori segmento")


def consolidate(groups, facts):
    structure(groups, MERGE)
    ids = [key for group in groups["groups"] for key in group["members"]]
    require(sorted(ids) == sorted(facts), "Consolidamento incompleto o duplicato")
    concepts = {}
    for group in groups["groups"]:
        members = group["members"]
        require(members)
        key = members[0]
        links = group["conflicts"]
        require(key not in links and len(set(links)) == len(links))
        refs = [facts[m]["reference"] for m in members]
        concepts[key] = dict(id=key, statement=facts[key]["statement"], conflicts=links,
                             references=[r for i, r in enumerate(refs) if r not in refs[:i]],
                             members=members)
    for key, concept in concepts.items():
        for target in concept["conflicts"]:
            require(target in concepts and key in concepts[target]["conflicts"], "Conflitto non reciproco")
    return concepts


def unpack(data, blocks):
    require(len(data["segments"]) == len(blocks))
    facts = {}
    for n, (part, block) in enumerate(zip(data["segments"], blocks)):
        local_check(part, block)
        if block.error:
            require(part == {"facts": [], "gaps": [block.error]})
        for i, fact in enumerate(part["facts"]):
            ref = dict(source=block.source, unit=block.unit, start=fact["start"], end=fact["end"])
            facts[f"S{n}C{i}"] = dict(statement=fact["statement"], reference=ref)
    return facts


def extract(session, blocks):
    def read_block(block):
        if block.error:
            return dict(facts=[], gaps=[block.error])
        try:
            relative = replace(block, first=1, last=block.last - block.first + 1) if block.pdf else block
            part = session.reviewed("extract", block.model_metadata(), LOCAL,
                                    lambda data: local_check(data, relative), block.pdf)
            if not block.pdf:
                return part
            offset = block.first - 1
            return dict(facts=[dict(f, start=f["start"] + offset, end=f["end"] + offset)
                               for f in part["facts"]],
                        gaps=[f"Pagine originali {block.first}-{block.last}, coordinate locali da 1: {gap}"
                              for gap in part["gaps"]])
        except (Invalid, ProviderError) as exc:
            if block.first >= block.last or str(exc) not in {
                "risposta_troncata", "Risposta incompleta o incoerente"
            }:
                raise
            halves = list(subdivide(block))
            require([(h.first, h.last) for h in halves] == [
                (block.first, (block.first + block.last) // 2),
                ((block.first + block.last) // 2 + 1, block.last)])
            require(block.pdf or "".join(h.text for h in halves) == block.text)
            children = [read_block(child) for child in halves]
            return {key: children[0][key] + children[1][key] for key in ("facts", "gaps")}

    parts = [read_block(block) for block in blocks]
    data = dict(segments=parts)
    facts = unpack(data, blocks)
    # Il catalogo globale può produrre più JSON di un singolo segmento.
    session.use_global_budget()
    data["integration"] = session.reviewed(
        "merge", facts, MERGE, lambda d: consolidate(d, facts)
    ) if facts else {"groups": []}
    return data


def check_analysis(data, concepts):
    structure(data, ANALYSIS)
    require(sorted(score["id"] for score in data["scores"]) == sorted(concepts))


def stage(root, identity, force, generate, check, event):
    bucket = root / digest(identity)
    with cache_lock(bucket):
        versions = sorted((bucket / "versions").glob("*"), reverse=True)
        if not force:
            for folder in versions:
                data = recover(folder, identity, check)
                if data is not None:
                    write_json(event, dict(version=folder.name, reused=True, time=utc_now()))
                    return folder.name, data
        folder = new_directory(bucket / "versions")
        write_json(folder / "identity.json", identity)
        write_json(event, dict(version=folder.name, reused=False, time=utc_now()))
        checkpoint = bucket / "work" / folder.name[-12:]
        if not force:
            for old in versions:
                if (old / "complete.json").exists() or not (old / "checkpoint.json").is_file():
                    continue
                try:
                    prior = read_json(old / "checkpoint.json")["id"]
                    if len(prior) != 12 or any(c not in "0123456789abcdef" for c in prior):
                        continue
                except (OSError, KeyError, TypeError, ValueError):
                    continue
                if not (old / "sha256").exists():
                    checkpoint = bucket / "work" / prior
                    break
        write_json(folder / "checkpoint.json", {"id": checkpoint.name})
        value = generate(checkpoint)
        check(value)
        publish(folder, identity, value)
        return folder.name, value


def preliminary(prepared: PreparedMaterials, settings: Settings, *, provider=None,
                regenerate_extraction=False, regenerate_analysis=False, cycles=2,
                chars=6000, pages=6, intentional_unreadable=(), supervision=False,
                estimate_only=False, authorized=False) -> Path:
    """Restituisce il percorso del record privato. Nessuna esecuzione di AIppunti."""
    require(type(cycles) is int and cycles >= 0 and type(chars) is int and chars > 0
            and type(pages) is int and 1 <= pages <= 1000)
    root = settings.data_root / "ground_truth"
    require(not root.resolve().is_relative_to(prepared.directory.resolve()), "GT nella preparazione")
    require(not prepared.directory.resolve().is_relative_to(root.resolve()), "Directory GT sovrapposta")
    run = new_directory(root / "runs")
    start = time.monotonic()
    try:
        manifest_hash = digest(read_json(prepared.manifest_path))
        sources, blocks, transcripts, plan = inspect_sources(prepared, chars, pages)
        require(not any(b.pdf and len(b.pdf) > 12_000_000 for b in blocks), "Superato limite locale PDF")
        require(all(type(i) is int and 0 <= i < len(sources) for i in intentional_unreadable))
        count = sum(not block.error for block in blocks)
        estimate = dict(blocks=len(blocks), calls_without_cache_or_corrections=2 * count + (4 if count else 2),
                        script_characters=sum(len(b.text) for b in blocks),
                        pdf_bytes=sum(len(b.pdf or b"") for b in blocks))
        write_json(run / "estimate.json", estimate)
        if estimate_only:
            return run / "estimate.json"
        if provider is None or isinstance(provider, GeminiProvider):
            require(authorized is True, "Invio delle fonti da autorizzare")
            provider = GeminiProvider(settings)
        config = settings.gemini
        require(config.model == "gemini-3.5-flash-lite", "Modello GT non approvato")
        global_config = replace(config, max_tokens=max(config.max_tokens, 32768))
        common = dict(global_settings=asdict(global_config), provider=provider.name, sdk=provider.version, api=API_VERSION,
                      settings=asdict(config), cycles=cycles, algorithm=4, validation=2, coordinates=2, review_version=2,
                      rule=RULE, review=CHECK, review_schema=REVIEW)
        identity = dict(common, sources=sources, segmentation=dict(chars=chars, pages=pages, version=1),
                        blocks=[b.metadata() for b in blocks], extract=TASKS["extract"],
                        merge=TASKS["merge"], local=LOCAL, integration=MERGE)

        def verify(data):
            consolidate(data["integration"], unpack(data, blocks))

        version, extraction = stage(
            root / "extractions", identity, regenerate_extraction,
            lambda folder: extract(Session(folder, provider, config, cycles), blocks),
            verify, run / "extraction.json")
        concepts = consolidate(extraction["integration"], unpack(extraction, blocks))
        gaps = [dict(source=b.source, unit=b.unit, first=b.first, last=b.last, details=part["gaps"])
                for b, part in zip(blocks, extraction["segments"]) if part["gaps"]]
        for block, segment in zip(blocks, extraction["segments"]):
            if not segment["facts"] and not segment["gaps"]:
                gaps.append(dict(source=block.source, unit=block.unit, first=block.first,
                                 last=block.last, details=["Segmento senza concetti: verificare copertura"]))
        readable = {ref["source"] for item in concepts.values() for ref in item["references"]}
        for source in sources:
            i = source["index"]
            if i not in readable and not any(g["source"] == i for g in gaps):
                gaps.append(dict(source=i, details=["Nessun concetto acquisito"]))

        inputs = dict(concepts=concepts, roles=[source["role"] for source in sources], message=plan["public"]["message"],
                      decisions=plan["private"], instruction=plan["scenario"]["instruction"],
                      gaps=gaps, intentional_unreadable=list(intentional_unreadable))
        write_json(run / "coverage.json", dict(gaps=gaps, intentional=list(intentional_unreadable)))
        if sources and not concepts and set(range(len(sources))) - set(intentional_unreadable):
            raise Invalid("Nessuna fonte leggibile")
        analysis_key = dict(common, extraction=version, content=digest(extraction), inputs=inputs,
                            task=TASKS["analysis"], schema=ANALYSIS)

        def analyze(folder):
            session = Session(folder, provider, config, cycles)
            session.use_global_budget()
            return session.reviewed("analysis", inputs, ANALYSIS, lambda d: check_analysis(d, concepts))

        revision, analysis = stage(root / "analyses", analysis_key, regenerate_analysis, analyze,
                                   lambda d: check_analysis(d, concepts), run / "analysis.json")
        for score in analysis["scores"]:
            concepts[score["id"]]["importance"] = score["importance"]
        facts = unpack(extraction, blocks)
        for concept in concepts.values():
            concept["evidence"] = [facts[m] for m in concept["members"]]
        result = dict(status="partial" if gaps else "review_pending" if supervision else "preliminary",
                      definitive=False, scientific_check="not_performed", semantic_check="same_model",
                      scenario=plan["scenario"]["scenario_id"], sources=sources, transcript=transcripts,
                      speech_verified=False, gaps=gaps, absence=not sources, extraction=version,
                      analysis=revision, concepts=list(concepts.values()), expected=analysis["behaviors"],
                      intentional_unreadable=list(intentional_unreadable), supervision=supervision,
                      experiment=inputs["decisions"], message=inputs["message"],
                      manifest=digest(read_json(prepared.manifest_path)), time=utc_now(),
                      seconds=time.monotonic() - start)

        require(manifest_hash == digest(read_json(prepared.manifest_path)), "Manifest modificato")
        require(read_json(prepared.manifest_path.parent / "interpretation.json") == plan,
                "Interpretazione cambiata durante la generazione")
        publish(run, dict(extraction=version, analysis=revision), result)
        return run / "complete.json"
    except (Exception, KeyboardInterrupt) as exc:
        write_json(run / "failed.json", dict(error=type(exc).__name__,
                   reason=str(exc) if isinstance(exc, (Invalid, ProviderError)) else "Controllare artefatti",
                   seconds=time.monotonic() - start))
        raise
