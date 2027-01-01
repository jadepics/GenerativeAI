"""Offline by default. Public synthetic queries only."""
import argparse
import statistics
import math
from collections import Counter
from pathlib import Path

from .langsearch import LangSearch, settings, digest, recover, publish, read_json, write_json, new_directory
from .gt_science import validate_results
from .gt_evidence import POLICY, bibliography, validate_bibliography

ROOT = Path(__file__).resolve().parent/"results"/"langsearch"
QUERY = "SI definition of the metre BIPM"
CASES = """
metre SI definition|speed of light|BIPM SI
mole SI definition|fixed Avogadro constant|BIPM SI
planet definition solar system|IAU criteria|IAU 2006
chemical element definition|atomic number|IUPAC Gold Book
ideal gas law equation|PV=nRT ideal|OpenStax Chemistry
Newton second law momentum|force rate of change|OpenStax Physics
Ohm law conditions|linear regime|OpenStax Physics
Beer Lambert law concentration|absorbance proportional under conditions|IUPAC
Moon visible light origin|reflected not intrinsic sunlight|NASA Moon
sound propagation vacuum|requires medium|OpenStax Physics
whale biological classification|mammal not fish|NOAA
seasons Earth cause|tilt not mainly distance|NASA seasons
water boiling point pressure|100 C approximately at 1 atm|NIST WebBook
pendulum period amplitude|small angle approximation|MIT OCW
Hardy Weinberg equilibrium assumptions|random mating and other assumptions|OpenStax Biology
normal approximation binomial conditions|depends on tails and parameters|NIST handbook
Hubble constant measurement methods|method dependent tension|ESA Planck
Pluto classification debate|distinguish conventions|IAU
dark matter particle identity|unresolved|CERN
continental drift plate tectonics mechanisms|multiple forces|USGS
""".strip().splitlines()
EXTRACT = ["Python pathlib documentation", "site:mit.edu pendulum lecture HTML",
           "PLOS ONE open access ecology article", "BIPM SI brochure filetype:pdf",
           "quadratic formula derivation university", "NIST physical constants table",
           "ideal gas validity conditions university"]


def quota(tokens, before, after, rounding):
    delta = after-before
    if not 0 <= before <= after <= 100 or rounding <= 0 or delta <= rounding or not tokens:
        return None
    return [100*tokens/(delta+rounding),100*tokens/(delta-rounding)]


def report(root, useful=None):
    rows = [read_json(p) if p.exists() else dict(error="interrupted",total=None)
            for p in (s.parent/"end.json" for s in root.glob("*/start.json"))]
    known = [r for r in rows if r["total"] is not None]
    durations = sorted(r["seconds"] for r in rows if "seconds" in r)
    tokens = sum(r["total"] for r in known)
    hits = sum(r["count"] or 0 for r in known)
    def ratio(a,b):
        return a/b if b else None
    return dict(input_tokens=sum(r.get("input") or 0 for r in rows),
                output_tokens=sum(r.get("output") or 0 for r in rows),
                success_rate=ratio(sum(not r["error"] for r in rows),len(rows)),
                timeout_rate=ratio(sum(r["error"]=="timeout" for r in rows),len(rows)),
                attempts=len(rows), success=sum(not r["error"] for r in rows),
                errors=dict(Counter(r["error"] for r in rows if r["error"])),
                empty=sum(r.get("count")==0 for r in rows),
                without_text=sum(r.get("empty_text",0) for r in rows),
                unknown=len(rows)-len(known), tokens=tokens,
                per_search=ratio(tokens,len(known)), per_result=ratio(tokens,hits),
                per_useful=ratio(tokens,useful) if len(known)==len(rows) else None,
                wait=sum(r.get("wait",0) for r in rows), seconds=sum(durations),
                latency=[min(durations),statistics.mean(durations),statistics.median(durations),
                         max(durations),durations[math.ceil(.95*len(durations))-1]
                         if len(durations)>=20 else None] if durations else [])


def compare(first, second):
    def ordered(value):
        def fingerprint(h):
            if "text" in h:
                return digest(h["text"]),bool(h["text"].strip())
            return h["metadata"]["sha256"],bool(h["metadata"]["characters"])
        return {h["url"]: (i,*fingerprint(h))
                for i,h in enumerate(value["results"])}
    a,b = ordered(first),ordered(second)
    shared = a.keys() & b.keys()
    union = a.keys() | b.keys()
    return dict(overlap=len(shared)/len(union) if union else None,
                added=len(b.keys()-shared), lost=len(a.keys()-shared),
                moved=sum(a[u][0]!=b[u][0] for u in shared),
                changed=sum(a[u][1]!=b[u][1] for u in shared),
                availability=sum(a[u][2]!=b[u][2] for u in shared))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("test", choices=["binary","connect","modes","quota","quality","extract","repeat"])
    parser.add_argument("--compare")
    parser.add_argument("--session",default="first")
    parser.add_argument("--experimental", action="store_true")
    parser.add_argument("--send",action="store_true")
    parser.add_argument("--rights-confirmed",action="store_true")
    parser.add_argument("--before",type=float)
    parser.add_argument("--after",type=float)
    parser.add_argument("--resolution",type=float,default=1)
    parser.add_argument("--useful",type=int)
    parser.add_argument("--retry-network", action="store_true")
    args = parser.parse_args()
    binary = args.test == "binary"
    if binary and (not args.experimental or args.session != "first" or args.compare):
        parser.error("binary richiede --experimental nella sessione originale")
    if args.retry_network and not (args.send and args.experimental and args.test == "connect"):
        parser.error("--retry-network richiede connect --experimental --send")
    cfg = settings(Path(__file__).with_name(".env"))
    if args.experimental:
        if args.test not in ("connect","binary") or args.rights_confirmed:
            parser.error("Solo connect senza conservazione dei risultati")
        cfg.update(COUNT="1",MODE="snippet",TIMEOUT="20",RPS="1",RESERVE="20000")
        if binary:
            cfg.update(MODE="text", COUNT="5", LENGTH="3000", PROBE="binary")
        if args.retry_network or binary:
            import os
            for name in ("REQUESTS", "TOKENS"):
                cfg[name] = os.environ.get("LANGSEARCH_"+name, "0")
        else:
            cfg.update(REQUESTS="1", TOKENS="20000")
    root = ROOT/digest(["connect" if binary else args.test,args.session])
    queries = dict(quality=[x.split("|")[0] for x in CASES],extract=EXTRACT).get(args.test,[QUERY])
    if binary:
        queries = ["Binary search algorithm time complexity and prerequisites"]
    plans = [(q,cfg) for q in queries]
    if args.test=="modes":
        plans = [(QUERY,dict(cfg,MODE=m,LENGTH=l,COUNT=n)) for m,l,n in
                 [("snippet","1000","1"),("text","1000","1"),("highlights","1000","1"),
                  ("both","1000","1"),("text","2000","1"),("text","1000","3")]]
    jobs = []
    for query, options in plans:
        client = LangSearch(root,options,send=args.send,retention=args.rights_confirmed, experimental=args.experimental)
        identity = dict(query=query,provider=client.identity,policy=POLICY)
        folder = root/"cache"/digest(identity)
        cached = None if args.experimental else recover(folder,identity,validate_bibliography)
        if args.compare and cached is not None:
            previous = ROOT/digest([args.test,args.compare])
            prior = recover(previous/"cache"/digest(identity),identity,validate_bibliography)
            if prior is not None:
                print(compare(prior,cached), report(previous))
        jobs.append((client,identity,folder,cached))
    missing = sum(j[-1] is None for j in jobs)
    info = report(root,args.useful)
    print({k:v for k,v in cfg.items() if k!="API_KEY"}, "pending",missing,
          "reserve",missing*int(cfg["RESERVE"]), "cache",len(jobs)-missing,info)
    if args.before is not None and args.after is not None:
        print("interval",quota(None if info["unknown"] else info["tokens"],
                               args.before,args.after,args.resolution))
    if args.test=="quality":
        print(CASES)
    if args.experimental:
        held = info["tokens"] + info["unknown"]*int(cfg["RESERVE"])
        print("Disponibili", int(cfg["REQUESTS"])-info["attempts"], int(cfg["TOKENS"])-held)
    if args.retry_network and not info["attempts"]:
        parser.error("Nessun tentativo precedente")
    if not args.send:
        return
    if binary and info["attempts"] != 2:
        raise SystemExit("Richiesti esattamente due tentativi precedenti")
    if args.test=="connect" and info["attempts"] and missing and not args.retry_network:
        raise SystemExit("Tentativo già registrato")
    run = new_directory(root/"history")
    write_json(run/"plan.json",dict(cache=[j[-1] is not None for j in jobs],
               before=args.before,after=args.after,resolution=args.resolution))
    for client,identity,folder,cached in jobs:
        if cached is not None:
            continue
        if args.experimental:
            data = client.search(identity["query"], retry_after_attempts=info["attempts"] if (args.retry_network or binary) else 0)
        else:
            data = client.search(identity["query"])
        if data["error"]:
            raise SystemExit(data["error"])
        if args.experimental:
            validate_results(data)
            if binary:
                import unicodedata
                for i, hit in enumerate(data["results"], 1):
                    content = hit["metadata"].get("text","")
                    print(i, "caratteri", len(content))
                    for field in (hit["title"],hit["url"],content):
                        print("".join(c if unicodedata.category(c)[0]!="C" else " " for c in field))
                print("Controllare per fonte caso peggiore e precondizione di ordinamento compatibile.")
                continue
            print("valid", len(data["results"]), "snippet", any(h["text"].strip() for h in data["results"]))
            continue
        folder.mkdir(parents=True,exist_ok=True)
        validate_results(data)
        summary = bibliography(data)
        validate_bibliography(summary)
        publish(folder,identity,summary)
    print(report(root))


if __name__ == "__main__":
    main()
