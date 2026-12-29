"""Ground Truth privata preliminare per una preparazione completata."""

import os
import time
from dataclasses import asdict, replace
from pathlib import Path

from .artifacts import cache_lock, new_directory, read_json, write_json, utc_now
from .config import Settings
from .gt_batches import batches, Limits, Monitor, Pause, expected, PROMPTS, SCHEMAS
from .gemini import API_VERSION, GeminiProvider
from .gt_sources import check_coverage, inspect_sources, subdivide
from .gt_protocol import (ANALYSIS, CHECK, LOCAL, MERGE, REVIEW, RULE, TASKS, Invalid,
                          Session, digest, publish, recover, require, structure)
from .interpretation import ProviderError
from .materials import PreparedMaterials
from .gt_segments import check_atomic, CATALOG_VERSION, DENSITY_LIMIT, EXTRACTION_PER_POINT, adaptive, weight, forecast, REVIEW as SEGMENT_REVIEW, EXTRACT, AUDIT, FIX, INSTRUCTIONS, catalog, export_atomic, generate, leaves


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


def check_analysis(data, concepts):
    structure(data, ANALYSIS)
    require(sorted(score["id"] for score in data["scores"]) == sorted(concepts))


def lookup(root, identity, force, check):
    bucket = root / digest(identity)
    checkpoint = None
    versions = sorted((bucket / "versions").glob("*"), reverse=True)
    if not force:
        for folder in versions:
            data = recover(folder, identity, check)
            if data is not None:
                return folder.name, data, None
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
    return None, None, checkpoint


def stage(root, identity, force, generate, check, event):
    bucket = root / digest(identity)
    with cache_lock(bucket):
        version, data, checkpoint = lookup(root, identity, force, check)
        if version:
            write_json(event, dict(version=version, reused=True, time=utc_now()))
            return version, data
        folder = new_directory(bucket / "versions")
        write_json(folder / "identity.json", identity)
        write_json(event, dict(version=folder.name, reused=False, time=utc_now()))
        checkpoint = checkpoint or bucket / "work" / folder.name[-12:]
        write_json(folder / "checkpoint.json", {"id": checkpoint.name})
        value = generate(checkpoint)
        check(value)
        publish(folder, identity, value)
        return folder.name, value


def preliminary(prepared, settings, **options):
    with cache_lock(settings.data_root / "ground_truth" / "execution"):
        return _preliminary(prepared,settings,**options)


def _preliminary(prepared: PreparedMaterials, settings: Settings, *, provider=None,
                regenerate_extraction=False, regenerate_analysis=False, cycles=2,
                chars=6000, pages=6, intentional_unreadable=(), supervision=False,
                estimate_only=False, authorized=False, limits=Limits(), factor="1.25", approval=None, ceilings=None) -> Path:
    """Restituisce il percorso del record privato. Nessuna esecuzione di AIppunti."""
    require(type(cycles) is int and cycles >= 0 and type(chars) is int and chars > 0
            and type(pages) is int and 1 <= pages <= 1000)
    root = settings.data_root / "ground_truth"
    require(not root.resolve().is_relative_to(prepared.directory.resolve()), "GT nella preparazione")
    require(not prepared.directory.resolve().is_relative_to(root.resolve()), "Directory GT sovrapposta")
    run = new_directory(root / "runs")
    start = time.monotonic()
    monitor = Monitor(root, run, limits)


    def session_at(folder):
        session = Session(folder, provider, config, cycles)
        session.monitor = monitor
        return session

    try:
        manifest_hash = digest(read_json(prepared.manifest_path))
        sources, blocks, transcripts, plan = inspect_sources(prepared, chars, pages)
        require(not any(b.pdf and len(b.pdf) > 12_000_000 for b in blocks), "Superato limite locale PDF")
        require(all(type(i) is int and 0 <= i < len(sources) for i in intentional_unreadable))
        config = replace(settings.gemini, max_tokens=settings.gt_output_tokens)
        blocks = list(adaptive(blocks, scripts=transcripts))
        for t in transcripts or []:
            if t["text"].strip():
                check_coverage([b for b in blocks if b.source==t["source"]],len(t["text"]),
                               t["text"].splitlines(keepends=True))
        count = sum(not block.error for block in blocks)
        estimate = dict(blocks=len(blocks), calls_without_cache_or_corrections=2 * count + 2,
                        script_characters=sum(len(b.text) for b in blocks),
                        pdf_bytes=sum(len(b.pdf or b"") for b in blocks))
        estimate.update(limits=asdict(limits), local_only=True,
                        density_limit=DENSITY_LIMIT, output_limit=config.max_tokens, base_output_capacity=(2*count+2)*config.max_tokens,
                        possible_extra_calls=2*cycles*(count+1),
                        note="Due invii per segmento più due per i comportamenti. Esclusi retry e suddivisioni.",
                        segments=[dict(source=b.source, first=b.first,last=b.last,unit=b.unit,
                                  density=weight(b),estimated_output=weight(b)*EXTRACTION_PER_POINT) for b in blocks])
        estimated = sum(weight(b) for b in blocks)
        # Euristica locale in caratteri, senza chiamate countTokens o accesso alle chiavi.
        estimate["density_proxy"] = estimated
        from .gt_budget import remaining, plan as quote
        kind = provider if provider is not None else GeminiProvider
        require(config.model == "gemini-3.5-flash-lite", "Modello GT non approvato")
        common = dict(provider=kind.name, sdk=kind.version, api=API_VERSION,
                      settings=asdict(config), cycles=cycles, algorithm=13, validation=4, coordinates=2, rule=RULE)
        identity = dict(common, sources=sources, segmentation=dict(chars=chars, pages=pages, density_limit=DENSITY_LIMIT, version=3),
                        blocks=[b.metadata() for b in blocks], extract=INSTRUCTIONS, schema=EXTRACT)
        decisions = plan["private"]
        request = dict(message=plan["public"]["message"], objectives=decisions["objectives"],
                       constraints=decisions["constraints"])
        def analysis_identity(version, extraction):
            return dict(common, extraction=version, content=digest(extraction), request=request,
                            review=AUDIT, repair=FIX, schema=SEGMENT_REVIEW, original=EXTRACT)

        def behavior_identity(gaps):
            context = dict(roles=[source["role"] for source in sources], message=plan["public"]["message"],
                      decisions=plan["private"], instruction=plan["scenario"]["instruction"],
                      gaps=gaps, intentional_unreadable=list(intentional_unreadable))
            return dict(common, context=context, task=PROMPTS["expected"], schema=SCHEMAS["expected"])

        scenario = digest(dict(identity=identity, plan=plan, unreadable=list(intentional_unreadable)))
        completed_stages = {}
        def inspect_budget(consent=None):
            first = lookup(root/"extractions",identity,regenerate_extraction,
                           lambda d:list(leaves(d,blocks,False)))
            first = completed_stages.get("extract",first)
            second = (None,None,None)
            gaps = [dict(source=x.source, unit=x.unit, first=x.first, last=x.last,
                         details=[x.error]) for x in blocks if x.error]
            if first[1] is not None:
                second = lookup(root/"analyses",analysis_identity(*first[:2]),regenerate_analysis,
                                lambda d:list(leaves(d,blocks,True)))
                second = completed_stages.get("review",second)
                if second[1] is not None:
                    _,gaps = catalog(second[1],blocks)
                else:
                    gaps = [dict(source=b.source,unit=b.unit,first=b.first,last=b.last,
                                 details=node["proposal"]["gaps"] or ["Nessun fatto: verificare copertura"])
                            for _,b,node in leaves(first[1],blocks,False) if not b.error and
                            (node["proposal"]["gaps"] or not node["proposal"]["units"])] + gaps
            key = behavior_identity(gaps)
            last = lookup(root/"expectations",key,regenerate_analysis,
                          lambda d:structure(d,SCHEMAS["expected"]))
            last = completed_stages.get("expected",last)
            work = remaining(blocks,config,cycles,first,second,last,request,key["context"])
            return quote(root,scenario,work,limits,factor,consent,ceilings if consent or estimate_only else None)

        report = inspect_budget(approval)
        estimate["adaptive_budget"] = report
        estimate["full_forecast"] = forecast(blocks)
        estimate.update(estimate["full_forecast"])
        estimate["base_calls_over_limit"] = report["required"]["requests"] > limits.requests
        estimate["output_over_budget"] = report["work"]["output_tokens"] > limits.tokens
        estimate.update(projected_input_tokens=report["work"]["input_tokens"],
                        projected_output_tokens=report["work"]["output_tokens"],
                        projected_total_tokens=report["residual_tokens"],
                        remaining_quota_checked=True,
                        nominal_minimum_minutes_rpm=max(0,(report["work"]["requests"]-1)//limits.rpm),
                        estimated_total_above_limit=report["above_general"])
        write_json(run / "estimate.json", estimate)
        if estimate_only or approval:
            return run / "estimate.json"
        if provider is None or isinstance(provider, GeminiProvider):
            require(authorized is True, "Invio delle fonti da autorizzare")
        # I doppi di test isolati non hanno credenziali; i provider reali richiedono il grant.
        if report["grant"] or provider is None or isinstance(provider, GeminiProvider):
            monitor.scenario = scenario
            monitor.grant = report["grant"]
            if report["work"]["requests"] and not monitor.grant:
                raise Pause("Serve autorizzazione esplicita sul preventivo dello scenario")
        if provider is None or isinstance(provider, GeminiProvider):
            provider = GeminiProvider(replace(settings, gemini=config))
        monitor.reforecast = inspect_budget
        def progress():
            write_json(new_directory(run/"progress")/"residual.json",inspect_budget())

        version, extraction = monitor.timed("extract", stage,
            root / "extractions", identity, regenerate_extraction,
            lambda folder: generate(session_at(folder), blocks),
            lambda d:list(leaves(d, blocks, False)), run / "extraction.json")
        completed_stages["extract"] = (version,extraction,None)
        progress()
        analysis_key = analysis_identity(version,extraction)
        revision, analysis = monitor.timed("review", stage, root / "analyses", analysis_key, regenerate_analysis,
                       lambda folder: generate(session_at(folder), blocks, request, extraction),
                       lambda d:list(leaves(d, blocks, True)), run / "analysis.json")
        completed_stages["review"] = (revision,analysis,None)
        progress()
        concepts, gaps = catalog(analysis, blocks)
        readable = {r["source"] for c in concepts.values() for r in c["references"]}
        write_json(run / "catalog.json", dict(concepts=list(concepts.values()), algorithm=CATALOG_VERSION))
        for source in sources:
            i = source["index"]
            if i not in readable and not any(g["source"] == i for g in gaps):
                gaps.append(dict(source=i, details=["Nessun concetto acquisito"]))

        behavior_key = behavior_identity(gaps)
        inputs = behavior_key["context"]
        write_json(run / "coverage.json", dict(gaps=gaps, intentional=list(intentional_unreadable)))
        if sources and not concepts and set(range(len(sources))) - set(intentional_unreadable):
            raise Invalid("Nessuna fonte leggibile")
        context = inputs
        behavior_version, behavior = monitor.timed("expected", stage, root / "expectations", behavior_key, regenerate_analysis,
                            lambda folder: expected(session_at(folder), context),
                            lambda d: structure(d, SCHEMAS["expected"]), run / "expected.json")
        completed_stages["expected"] = (behavior_version,behavior,None)
        progress()
        result = dict(status="partial" if gaps else "review_pending" if supervision else "preliminary",
                      definitive=False, scientific_check="not_performed", semantic_check="same_model",
                      scenario=plan["scenario"]["scenario_id"], sources=sources, transcript=transcripts,
                      speech_verified=False, gaps=gaps, absence=not sources, extraction=version,
                      analysis=revision, behaviors_version=behavior_version, concepts=list(concepts.values()), expected=behavior["behaviors"],
                      intentional_unreadable=list(intentional_unreadable), supervision=supervision,
                      experiment=inputs["decisions"], message=inputs["message"],
                      manifest=digest(read_json(prepared.manifest_path)), time=utc_now(),
                      seconds=time.monotonic() - start)

        require(manifest_hash == digest(read_json(prepared.manifest_path)), "Manifest modificato")
        require(read_json(prepared.manifest_path.parent / "interpretation.json") == plan,
                "Interpretazione cambiata durante la generazione")
        for source, binding in zip(sources,plan["scenario"]["sources"]):
            source["file"] = Path(binding["file"]).name
        result["atomic_compatibility"] = "pending_person3"
        result["confidence_limits"] = ["same_model", "local_semantic_review", "no_science_check"]
        result["score_policy"] = "mean_half_up_keep_all"
        result["segment_map"] = [dict(source=b.source,unit=b.unit,first=b.first,last=b.last,
                                   overlap=bool(i and blocks[i-1].source==b.source and
                                   blocks[i-1].unit==b.unit and blocks[i-1].last>=b.first))
                                   for i,b in enumerate(blocks)]
        result["scientific_evidence"] = []
        result["private_units"] = analysis["segments"]
        result["speech_anomalies"] = "not_assessed"
        offset = 1
        result["reference_manifest"] = []
        for t in transcripts or []:
            result["reference_manifest"].append(dict(source=t["source"],first=offset,
                                                      last=offset+len(t["text"])-1))
            offset += len(t["text"])+1
        # Il riferimento deve essere risolvibile dalla preview, anche con due omonimi.
        bindings = {src["index"]: Path(os.path.relpath(
            prepared.directory / "private" / f"source_{src['index']:03d}" / src["file"], run)).as_posix()
            for src in sources if src["role"]=="document"}
        checks = []
        preview = export_atomic(result, bindings, checks=checks)
        check_atomic(run,preview,checks)
        write_json(run / "atomic_preview.json", preview)
        if transcripts:
            with (run / "reference_transcript.txt").open("x", encoding="utf8", newline="") as stream:
                stream.write("\n".join(t["text"] for t in transcripts))
        publish(run, dict(extraction=version, analysis=revision, expected=behavior_version), result)
        return run / "complete.json"
    except (Exception, KeyboardInterrupt) as exc:
        if isinstance(exc, Pause) and monitor.reforecast:
            progress()
        write_json(run / "failed.json", dict(status="paused" if isinstance(exc, Pause) else "failed", error=type(exc).__name__,
                   reason=str(exc) if isinstance(exc, (Invalid, ProviderError)) else "Controllare artefatti",
                   seconds=time.monotonic() - start))
        raise
    finally:
        monitor.report()
