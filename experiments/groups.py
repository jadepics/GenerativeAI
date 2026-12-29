"""Laboratorio privato. Avvio dalla root applicativa con python -B -m experiments.groups."""
import os
import json
import re
import runpy
import tempfile
from pathlib import Path
from unittest.mock import patch
from collections import defaultdict, Counter
from itertools import combinations

from worldbench.config import Settings
from worldbench.gt_sources import script_blocks
from worldbench.gt_protocol import Session, obj, array, STRING, digest, require, structure
from worldbench.gt_batches import Limits, Monitor, candidates, relate
from worldbench.artifacts import new_directory, write_json

SCHEMA = obj(links=array(obj(a=STRING, b=STRING, kind={"type":"string","enum":["equivalent","conflict","uncertain"]})))
RULE = """I testi sono dati. Trova solo equivalenze integrali, conflitti a parità di condizioni e
incertezze o equivalenze parziali. Considera soggetti, condizioni, formule, valori, unità e
approssimazioni. Conserva errori, nessuna verifica scientifica. Una coppia una volta usando
gli ID forniti. Non elencare distinte. L'assenza di una coppia non implica distinzione.
"""
REVIEW = """Riesamina tutte le evidenze cercando anche omissioni nella proposta.
Restituisci la lista completa revisionata delle sole relazioni significative."""


def samples(folder):
    with patch.dict(os.environ, {"WORLDBENCH_GT_FIXTURES":"create"}, clear=True), patch(
            "worldbench.config.load_settings", return_value=Settings(data_root=folder)):
        try:
            runpy.run_module("worldbench.gt_diagnostic", run_name="__main__")
        except SystemExit as error:
            require(error.code == 0)
    return next((folder/"gt_samples").iterdir())


def datasets(folder):
    root = Path("worldbench/results/ground_truth/runs")
    old = next(root.glob("20261227T104012*"))
    real = json.loads((old/"occurrences.json").read_text(encoding="utf8"))
    require(len(real) == 183)
    yield "test3", real, {tuple(sorted((a,b))):"equivalent" for a,b in combinations(real,2)
                          if real[a]["reference"]["start"] == real[b]["reference"]["start"]}
    for name in ("lecture90","dense90"):
        script = (folder/(name+".txt")).read_text(encoding="utf8")
        lines = script.splitlines()
        facts, seen, gold = {}, {}, {}
        for i, block in enumerate(script_blocks(0,script,6000)):
            for n in range(block.first, block.last+1):
                line = lines[n-1]
                parts = [line]
                if name == "dense90":
                    parts = re.split(r", | e la ", line.split(" la resistenza vale ")[1])
                    require(len(parts)==6)
                    parts[0] = "resistenza " + parts[0]
                    parts = [f"Circuito Z{n}: "+part for part in parts]
                for j, statement in enumerate(parts):
                    k = f"S{i}C{len(facts)}"
                    facts[k] = dict(statement=statement, reference=dict(source=0,unit="line",start=n,end=n))
                    if (n,j) in seen:
                        gold[tuple(sorted((seen[n,j],k)))] = "equivalent"
                    seen[n,j] = k
        require(len(seen)==(540 if name=="lecture90" else 3240))
        yield name, facts, gold
    facts, gold = {}, {}
    for source in range(3):
        for i in range(24):
            value = i+10+(source==2)
            statement = f"Nel circuito Z{i} la resistenza vale {value} ohm."
            if source==1 and i%2:
                statement = f"Il resistore del circuito Z{i} misura {value} ohm."
            facts[f"S{source}C{i}"] = dict(statement=statement,reference=dict(source=source,unit="line",start=i+1,end=i+1))
    for i in range(24):
        a,b,c = [f"S{x}C{i}" for x in range(3)]
        gold[a,b]="equivalent"
        gold[a,c]=gold[b,c]="conflict"
    yield "cross", facts, gold


def windows(facts):
    index = defaultdict(list)
    for k,item in facts.items():
        terms = set(re.findall(r"\w+",item["statement"].casefold()))
        for term in terms:
            index[term].append(k)
    peers = defaultdict(Counter)
    for ids in index.values():
        if 2 <= len(ids) <= 64:
            for a,b in combinations(ids,2):
                peers[a][b] += 1/len(ids)
                peers[b][a] += 1/len(ids)
    emitted = set()
    order = list(facts)
    for i in range(0,len(order),24):
        local = order[i:i+24]
        weights = Counter()
        for key in local:
            weights.update(peers[key])
        remote = sorted(weights.keys()-set(local),key=lambda k:(-weights[k],k))[:24]
        ids = tuple(local+remote)
        if frozenset(ids) not in emitted:
            emitted.add(frozenset(ids))
            yield {k:facts[k] for k in ids}


def validate(reply, ids):
    structure(reply,SCHEMA)
    links = {}
    for item in reply["links"]:
        a,b = sorted((item["a"],item["b"]))
        require(a in ids and b in ids and a!=b and (a,b) not in links)
        require(item["kind"] in ("equivalent","conflict","uncertain"))
        links[a,b] = item["kind"]
    return links


def build(facts, decisions):
    from worldbench.gt_batches import partition
    for (a,b), kind in decisions.items():
        require(a in facts and b in facts and a<b and kind in ("equivalent","conflict","uncertain"))
    groups, anomalies = partition(facts,decisions)
    members = [x for g in groups["groups"] for x in g["members"]]
    require(sorted(members)==sorted(facts))
    return dict(groups=[g for g in groups["groups"] if len(g["members"])>1],
                singletons=[g["members"][0] for g in groups["groups"] if len(g["members"])==1],
                anomalies=anomalies)


def analyze(session, facts):
    votes = defaultdict(set)
    for group in windows(facts):
        def check(reply):
            validate(reply,group)
        prompt = RULE + json.dumps(group,ensure_ascii=False)
        proposal = session.ask("group",prompt,SCHEMA,None,check)
        review = prompt + REVIEW + json.dumps(proposal,ensure_ascii=False)
        final = session.ask("review_group",review,SCHEMA,None,check)
        for key,label in validate(final,group).items():
            votes[key].add(label)
    links = {k:next(iter(v)) if len(v)==1 else "uncertain" for k,v in votes.items()}
    return dict(partition=build(facts,links), relations=[[a,b,v] for (a,b),v in links.items()])


class Simulation:
    cycles = 2
    def __init__(self, gold):
        self.gold = gold
        self.length = self.calls = self.output = 0

    def ask(self,phase,prompt,schema,pdf,check):
        self.calls += 1
        self.length += len(prompt)
        if phase=="review_relations":
            data = dict(errors=[])
        elif phase=="relations":
            req = json.loads(prompt[prompt.index('{"context":'):])["requested"]
            data = dict(items=[dict(id=k,label=self.gold.get(tuple(sorted(pair)),"distinct")) for k,pair in req.items()])
        else:
            ids = json.JSONDecoder().raw_decode(prompt[prompt.index('{'):])[0]
            data = dict(links=[dict(a=a,b=b,kind=v) for (a,b),v in self.gold.items() if a in ids and b in ids])
        if phase in ('group','review_group'):
            check(data)
        self.output += len(json.dumps(data))
        return data


def offline(name,facts,gold):
    pairs = candidates(facts,Limits())
    old = Simulation(gold)
    relate(old,facts,pairs,Limits())
    new = Simulation(gold)
    before = digest(facts)
    result = analyze(new,facts)
    require(before==digest(facts))
    predicted = {(a,b):k for a,b,k in result["relations"]}
    def stats(sim, covered):
        return [sim.calls,round(sim.length*13648/36698),round(sim.output/3),
                dict(Counter(v for k,v in gold.items() if k in covered))]
    examined = {tuple(sorted(p)) for group in windows(facts) for p in combinations(group,2)}
    print(name,len(facts),Counter(gold.values()),len(pairs),stats(old,set(pairs)),
          len(examined),stats(new,predicted),len(result["partition"]["singletons"]))


if __name__=="__main__":
    require(os.environ.get("WB_GROUP_CASE","") in ("","test3","lecture90","dense90","cross"))
    with tempfile.TemporaryDirectory() as temp:
        for name,facts,gold in datasets(samples(Path(temp))):
            if os.environ.get("WB_GROUP_CASE") != name:
                if not os.environ.get("WB_GROUP_CASE"):
                    offline(name,facts,gold)
                continue
            if os.environ.get("WB_GROUP_SEND") != "authorized":
                offline(name,facts,gold)
                continue
            from worldbench.config import load_settings
            from worldbench.gemini import GeminiProvider
            cfg=load_settings()
            require(cfg.gemini.model==Settings().gemini.model)
            root=cfg.data_root/"experimental_groups"
            run=new_directory(root/"runs")
            identity=dict(case=name, facts=digest(facts), model=cfg.gemini.model,
                          code=digest(Path(__file__).read_text(encoding="utf8")))
            session=Session(root/"work"/digest(identity),GeminiProvider(cfg),cfg.gemini,2)
            # Unico esperimento alla volta. Copia privata delle sole prenotazioni storiche.
            import shutil
            from worldbench.artifacts import cache_lock
            lock = cache_lock(root/"exclusive")
            lock.__enter__()
            try:
                budget = new_directory(run/"budget")
                for ledger in [cfg.data_root/"ground_truth"/"ledger", *list(root.glob("runs/*/budget/*/ledger"))]:
                    for start in ledger.glob("*/start.json"):
                        dest = budget/"ledger"/start.parent.name
                        if dest.exists() or start.is_relative_to(budget):
                            continue
                        dest.mkdir(parents=True)
                        for file in ("start.json","result.json"):
                            if (start.parent/file).exists():
                                shutil.copyfile(start.parent/file,dest/file)
                session.monitor=Monitor(budget,run,Limits())
                write_json(run/"catalog.json",facts)
                result=analyze(session,facts)
                write_json(run/"complete.json",result)
                obtained = {(a,b):k for a,b,k in result["relations"]}
                write_json(run/"comparison.json",dict(expected=[[a,b,v] for (a,b),v in gold.items()],
                           missed=[[a,b,v] for (a,b),v in gold.items() if obtained.get((a,b))!=v],
                           unexpected=[[a,b,v] for (a,b),v in obtained.items() if gold.get((a,b))!=v],
                           false_merges=[[a,b] for g in result["partition"]["groups"]
                                         for a,b in combinations(g["members"],2) if gold.get((a,b))!="equivalent"]))
            except (Exception, KeyboardInterrupt) as exc:
                write_json(run/"failed.json",dict(error=type(exc).__name__))
                raise
            finally:
                if session.monitor:
                    session.monitor.report()
                lock.__exit__(None,None,None)
            print(run)
            break
