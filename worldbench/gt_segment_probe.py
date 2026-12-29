"""Sonde GT sintetiche. Offline salvo consenso esplicito per la singola prova."""
import argparse
import json
import os
import re
import time
from dataclasses import replace
from pathlib import Path

from .artifacts import new_directory, read_json, write_json
from .config import Settings, load_settings
from .gemini import GeminiProvider
from .gt_batches import Limits, Monitor
from .gt_protocol import Session, require
from .gt_segments import EXTRACTION_PER_POINT, REVIEW_PER_POINT, adaptive, forecast, generate, leaves, weight
from .gt_sources import script_blocks





def budget(root, limits):
    logs = list((root / "ledger").glob("*/start.json"))
    used = unknown = 0
    for log in logs:
        result = log.parent / "result.json"
        tokens = read_json(result)["tokens"] if result.exists() else None
        total = (tokens or {}).get("total_token_count")
        unknown += int(total is None)
        used += read_json(log)["reserve"] if total is None else total
    return dict(requests_left=limits.requests-len(logs), tokens_left=limits.tokens-used,
                unknown_attempts=unknown)


def sample(folder, name):
    stem = "lecture30" if name == "ordinary" else "dense90"
    script = (folder / (stem+".txt")).read_text(encoding="utf8")
    block = next(adaptive(script_blocks(0, script, 6000)))
    require(block.first == 1 and block.last == (12 if name == "ordinary" else 8)
            and weight(block) == 48)
    expected = {}
    for i, line in enumerate(script.splitlines()[:block.last], 1):
        numbers = list(map(int, re.findall(r"(?<!\w)\d+", line)))
        if name == "ordinary":
            trial, mass, distance, speed = numbers
            require(trial == i and distance == speed*5 and "cinque secondi" in line)
            values = dict(massa=f"{mass} kg", distanza=f"{distance} m",
                          durata="5 s", velocita=f"{speed} m/s")
        else:
            require(numbers == list(range(i,i+6)) and f"Z{i} " in line)
            values = dict(zip(["resistenza","corrente","massa","durata","temperatura","capacita"],
                              [f"{v} {u}" for v,u in zip(numbers, ["ohm","mA","g","s","K","nF"])]))
        for field, value in values.items():
            expected[f"{i}.{field}"] = value
    request = read_json(folder / (stem+".json"))["instruction"]
    return block, expected, dict(message=request, objectives=[request], constraints=[])


class Probe(Session):
    def ask(self, task, prompt, schema, pdf, check):
        size = len(prompt.encode()) + len(json.dumps(schema).encode())
        self.estimate = dict(input_est=round((len(prompt)+len(json.dumps(schema)))/3),
                             output_est=48*(REVIEW_PER_POINT if task=="review_units" else EXTRACTION_PER_POINT),
                             reservation=size+self.cfg.max_tokens)
        return super().ask(task,prompt,schema,pdf,check)


class Meter(Monitor):
    def record(self, task, path=None, row=None):
        if row is not None:
            row.update(self.session.estimate)
            tokens = row["tokens"] or {}
            for key, field in (("input","prompt_token_count"),("output","candidates_token_count")):
                actual = tokens.get(field)
                row[key] = actual
                row[key+"_delta"] = actual-row[key+"_est"] if actual is not None else None
            row["candidate_margin"] = (None if row["output"] is None
                                       else self.session.cfg.max_tokens-row["output"])
            total = tokens.get("total_token_count")
            row["total_delta"] = (total-row["input_est"]-row["output_est"]
                                  if total is not None else None)
        super().record(task,path,row)


def sheet(data, block, reviewed, expected):
    facts = {}
    for key, _, node in leaves(data,[block],reviewed):
        for i, unit in enumerate(node["proposal"]["units"]):
            for j, fact in enumerate(unit["facts"]):
                facts[f"{key}.U{i}F{j}"] = dict(context=unit["context"], fact=fact,
                                              matches=[], errors=[], invented=[], duplicate=False)
    return dict(expected=expected, extracted=len(facts), facts=facts,
                split="children" in data["segments"][0])


def score(form):
    covered, wrong, invented = set(), set(), set()
    for key, item in form["facts"].items():
        require(any(item[k] for k in ("matches","errors","invented","duplicate")), key)
        covered.update(item["matches"])
        wrong.update(item["errors"])
        invented.update(item["invented"])
    expected = set(form["expected"])
    require((covered | wrong) <= expected)
    return dict(expected=len(expected), extracted=len(form["facts"]), correct=len(covered),
                omitted_count=len(expected-covered-wrong), erroneous_count=len(wrong),
                invented_count=len(invented),
                omitted=sorted(expected-covered-wrong), erroneous=sorted(wrong),
                invented=sorted(invented), conflicting=sorted(covered & wrong))


class OfflineResume:
    cycles = 2

    def __init__(self, folder):
        self.folder = folder

    def ask(self, task, prompt, schema, pdf, check):
        from .gt_protocol import digest, recover, structure
        require(task in ("units", "review_units") and pdf is None)
        key = dict(task=task, prompt=prompt, schema=schema, pdf=None)
        path = self.folder / "calls" / digest(key)[:20]
        requests = list(path.glob("*/request.json"))
        require(requests and all(read_json(f)==key for f in requests), "Richiesta incompatibile")
        if task == "review_units":
            self.reserve = len(prompt.encode()) + len(json.dumps(schema).encode()) + 8192
            raise ReviewReady
        def validate(data):
            structure(data,schema)
            check(data)
        value = recover(path,key,validate)
        require(value is not None, "Checkpoint non valido")
        self.origin = dict(run=self.folder.name, checkpoint=path.name,
                           digest=digest(read_json(path/"complete.json")))
        return value


class ReviewReady(Exception):
    """Fine della verifica locale del prompt."""


def resume(folder, block, expected, scenario, cfg):
    from .gt_segments import local
    require(read_json(folder/"reference.json")==dict(source=block.metadata(),expected=expected,
                                                     scenario=scenario),"Fonte o scenario incompatibile")
    metrics = read_json(folder/"metrics.json")
    require(metrics["output_limit"]==cfg.max_tokens and
            all(row["model"]==cfg.model for row in metrics["calls"]))
    config = folder/"probe_config.json"
    if config.exists():
        from dataclasses import asdict
        require(read_json(config)==asdict(cfg),"Configurazione diversa")
    else:
        # Unico checkpoint storico verificato prima della registrazione della configurazione.
        require(folder.name=="20261228T021852625984_14d0140c5a004c949174b38a8243c24d"
                and cfg==replace(Settings().gemini,max_tokens=8192,retries=0))
    probe = OfflineResume(folder)
    proposal = local(probe,block)
    initial = dict(segments=[dict(proposal=proposal)])
    require(sheet(initial,block,False,expected)==read_json(folder/"initial.json"))
    try:
        local(probe,block,scenario,proposal)
    except ReviewReady:
        return initial,probe.origin,probe.reserve
    raise ValueError("Revisione non identificata")


def test3_request(root, settings):
    """Riproduci solo il segmento 2 del Test 3, con le istruzioni del 28 dicembre."""
    from dataclasses import asdict
    from .gemini import API_VERSION, SDK_VERSION
    from .gt_protocol import digest
    from .gt_segments import EXTRACT, RULE, INSTRUCTIONS
    from .gt_sources import Evidence

    require(settings.gemini.model=="gemini-3.1-flash-lite","Impostare il modello diagnostico 3.1")
    cfg = replace(settings.gemini,max_tokens=settings.gt_output_tokens)
    # I due run con gli statement atomici condividono la stessa identità.
    versions = sorted((root/"extractions").glob("*/versions/20261228T121616*/identity.json"))
    require(len(versions)==1,"Identità storica assente o non univoca")
    identity = read_json(versions[0])
    bucket = versions[0].parents[2]
    require(digest(identity)==bucket.name and identity["algorithm"]==13)
    original = identity["settings"]
    require(original["model"]=="gemini-3.5-flash-lite" and cfg.retries==0 and cfg.max_tokens==8192)
    require(asdict(replace(cfg,model=original["model"]))==original,"Parametri cambiati")
    require(identity["provider"]==GeminiProvider.name and identity["sdk"]==SDK_VERSION and identity["api"]==API_VERSION)
    require(identity["extract"]==INSTRUCTIONS and identity["rule"]==RULE and identity["schema"]==EXTRACT)
    meta = identity["blocks"][1]
    require(meta["pdf_hash"] is None)
    block = Evidence(**{k:v for k,v in meta.items() if k!="pdf_hash"})
    require((block.source,block.unit,block.first,block.last)==(0,"line",13,24) and weight(block)==48)
    prompt = RULE + INSTRUCTIONS + json.dumps(block.model_metadata(),ensure_ascii=False)
    key = dict(task="units",prompt=prompt,schema=EXTRACT,pdf=None)
    checkpoint = read_json(versions[0].parent/"checkpoint.json")["id"]
    require(re.fullmatch("[0-9a-f]{12}",checkpoint))
    calls = bucket/"work"/checkpoint/digest(key)[:20]
    paths = sorted(calls.glob("20261228T121629*/request.json"))
    require(len(paths)==1 and read_json(paths[0])==key,"Richiesta originale incompatibile")
    require(read_json(paths[0].parent/"attempt_1.json")["http_code"]==503)
    return replace(cfg,timeout_ms=120_000),block,read_json(paths[0])


def single_extraction(settings, limits, send):
    from dataclasses import asdict
    from .gt_protocol import digest
    from .gt_segments import check_units
    root = settings.data_root/"ground_truth"
    cfg,block,key = test3_request(root,settings)
    available = budget(root,limits)
    reservation = len(key["prompt"].encode()) + len(json.dumps(key["schema"]).encode()) + cfg.max_tokens
    estimate = dict(model=cfg.model, timeout_ms=cfg.timeout_ms, retries=cfg.retries, original_model=Settings().gemini.model, lines=[block.first,block.last], request_hash=digest(key),
                    base_calls=1, output_limit=cfg.max_tokens, reserve=reservation,
                    input_est=round((len(key["prompt"])+len(json.dumps(key["schema"])))/3),
                    output_est=weight(block)*EXTRACTION_PER_POINT, available=available)
    print(estimate,flush=True)
    if not send:
        return
    require(os.getenv("WORLDBENCH_GT_SEND")=="authorized")
    require(available["requests_left"]>=1 and available["tokens_left"]>=reservation)
    provider = GeminiProvider(replace(settings,gemini=cfg))
    run = new_directory(root/"segment_diagnostics"/"test3-second"/cfg.model)
    print(run,flush=True)
    write_json(run/"probe_config.json",asdict(cfg))
    meter = Meter(root,run,limits)
    session = Probe(run/"calls",provider,cfg,0)
    session.monitor = meter
    meter.session = session
    start = time.monotonic()
    status = "not_completed"
    try:
        # Chiamata singola: non entrare in generate, che può suddividere il blocco.
        data = session.ask(key["task"],key["prompt"],key["schema"],None,
                           lambda d:check_units(d,block))
        status = "valid"
        print("Fatti estratti",sum(len(u["facts"]) for u in data["units"]))
    finally:
        rows = [dict((k,v) for k,v in row.items() if k!="response")
                for _,row in meter.rows if row]
        if rows and rows[-1].get("error")=="invalid_json_or_schema":
            status = "invalid"
        report = dict(estimate=estimate,validation=status,calls=rows,
                      seconds=time.monotonic()-start,remaining=budget(root,limits))
        write_json(run/"metrics.json",report)
        print(report)


def main():
    from .artifacts import cache_lock
    with cache_lock(Settings().data_root / "ground_truth" / "execution"):
        _main()


def _main():
    from dataclasses import asdict

    parser = argparse.ArgumentParser()
    parser.add_argument("sample", choices=["ordinary","dense","test3-second"])
    parser.add_argument("--send",action="store_true")
    parser.add_argument("--score",type=Path)
    parser.add_argument("--resume-review",type=Path)
    args = parser.parse_args()
    require(not (args.score and args.resume_review))
    require(not (args.score and args.send))
    limits = Limits(tokens=260_000)
    if args.sample=="test3-second":
        require(not args.score and not args.resume_review)
        require(not os.getenv("WORLDBENCH_GT_LIMITS"),"Rimuovere override locali prima della prova")
        config = load_settings()
        require(config.data_root.resolve()==Settings().data_root.resolve())
        return single_extraction(config,limits,args.send)
    if args.score:
        print(score(read_json(args.score)))
        return
    settings = load_settings() if args.send or args.resume_review else Settings()
    require(settings.data_root.resolve()==Settings().data_root.resolve())
    require(settings.gt_output_tokens==8192 and settings.gemini.model==Settings().gemini.model)
    settings = replace(settings, gemini=replace(settings.gemini, max_tokens=settings.gt_output_tokens))
    require(not os.getenv("WORLDBENCH_GT_LIMITS"), "Rimuovere override locali prima della prova")
    root = settings.data_root / "ground_truth"
    folder = max((settings.data_root/"gt_samples").glob("*/dense90.txt")).parent
    block, expected, scenario = sample(folder,args.sample)
    initial = None
    if args.resume_review:
        old = args.resume_review.resolve(strict=True)
        require(old.parent == (root/"segment_diagnostics"/args.sample).resolve())
        initial, origin, reservation = resume(old,block,expected,scenario,settings.gemini)
        print("Checkpoint verificato",origin,"reservation",reservation)
    estimate = dict(review_reservation=reservation) if initial else forecast([block], behaviors=False)
    available = budget(root,limits)
    print(folder.name, available, block.first, block.last, len(expected), estimate,
          "base_calls", 1 if initial else 2, "extraction_est", 0 if initial else 48*EXTRACTION_PER_POINT, "review_est", 48*REVIEW_PER_POINT,
          "output_limit", settings.gemini.max_tokens)
    if not args.send:
        return
    require(os.getenv("WORLDBENCH_GT_SEND")=="authorized")
    require(available["requests_left"]>=(1 if initial else 2) and available["tokens_left"]>=(reservation if initial else estimate["projected_total_tokens"]))
    run = new_directory(root/"segment_diagnostics"/args.sample)
    print(run,flush=True)
    monitor = Meter(root,run,limits)
    session = Probe(run/"calls",GeminiProvider(settings),settings.gemini,2)
    session.monitor = monitor
    monitor.session = session
    write_json(run/"reference.json",dict(source=block.metadata(), expected=expected, scenario=scenario))
    start = time.monotonic()
    try:
        write_json(run/"probe_config.json",asdict(settings.gemini))
        if initial:
            write_json(run/"origin.json",origin)
        else:
            initial = generate(session,[block])
        write_json(run/"initial.json",sheet(initial,block,False,expected))
        if args.resume_review:
            from .gt_segments import local
            reviewed = local(session,block,scenario,initial["segments"][0]["proposal"])
            final = dict(segments=[reviewed])
        else:
            final = generate(session,[block],scenario,initial)
        write_json(run/"final.json",sheet(final,block,True,expected))
    finally:
        rows = [dict((k,v) for k,v in row.items() if k!="response")
                for _,row in monitor.rows if row]
        report = dict(output_limit=settings.gemini.max_tokens, segment_weight=weight(block),
                      seconds=time.monotonic()-start, calls=rows, rpm_seconds=sum(t for _,t in monitor.waits),
                      forecast=estimate, unknown_usage=sum(
                          (r["tokens"] or {}).get("total_token_count") is None for r in rows),
                      repairs=sum(r["task"]=="repair_units" and r["attempt"]==1 for r in rows),
                      remaining=budget(root,limits))
        write_json(run/"metrics.json",report)
        print(report)


if __name__ == "__main__":
    main()
