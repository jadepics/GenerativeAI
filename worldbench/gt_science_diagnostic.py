"""CLI privata. Soltanto run --send può usare servizi esterni."""
import argparse
import json
from pathlib import Path

from .artifacts import read_json
from .config import load_settings
from .gt_batches import Limits, Monitor
from .gt_budget import usage
from . import gt_langsearch
from .gt_langsearch import science_budget, scientific_id, verify_preliminary
from .gt_protocol import digest
from .gt_science import STAGES


def status(root, path, scenario):
    original = digest(read_json(path))
    versions = root/"science"/"versions"
    latest = next((p.parent for p in sorted(versions.glob("*/origin.json"), reverse=True)
                   if read_json(p)["original"] == original), None)
    ledger = dict(general=usage(root), scenario=usage(root,scenario))
    for label, scope in (("general", None), ("scenario", digest(scenario))):
        totals = dict(requests=0, known=0, held=0, unknown=0)
        for log in gt_langsearch.ROOT.glob("*/*/start.json"):
            start = read_json(log)
            if scope and start.get("scenario") != scope:
                continue
            end = log.parent/"end.json"
            total = read_json(end)["total"] if end.exists() else None
            totals["requests"] += 1
            if total is None:
                totals["held"] += start["reserve"]
                totals["unknown"] += 1
            else:
                totals["known"] += total
        ledger["search_"+label] = totals
    grant = max((root/"permissions"/scenario).glob("*/grant.json"), default=None)
    if grant:
        record = read_json(grant)
        ledger["remaining"] = {k:record[k]-ledger["scenario"][k] for k in ("requests","tokens")}
    if latest:
        ledger["version"] = str(latest)
        ledger["files"] = [str(p.relative_to(latest)) for p in latest.rglob("*.json")]
    return ledger


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("action", choices=["quote","approve","run","status"])
    parser.add_argument("path",type=Path)
    parser.add_argument("--stage",choices=STAGES)
    parser.add_argument("--cycle",type=int,default=1)
    parser.add_argument("--general",type=int,nargs=2,metavar=("REQUESTS","TOKENS"))
    parser.add_argument("--scenario",type=int,nargs=2,metavar=("REQUESTS","TOKENS"))
    parser.add_argument("--code")
    parser.add_argument("--query",action="append",default=[])
    parser.add_argument("--transient",action="store_true",help="Solo con diritti di uso transitorio verificati")
    parser.add_argument("--to-gemini",action="store_true",help="Consenso specifico al trattamento delle fonti da Gemini")
    parser.add_argument("--retention",action="store_true")
    parser.add_argument("--send",action="store_true")
    args = parser.parse_args()
    settings = load_settings()
    root = settings.data_root/"ground_truth"
    scenario = scientific_id(args.path,root)
    if args.send != (args.action=="run") or bool(args.code) != (args.action=="approve"):
        parser.error("Separare preventivo, approvazione con codice e run con --send")
    if args.action == "status":
        print(json.dumps(status(root,args.path,scenario),indent=2))
        return
    if not args.general:
        parser.error("Specificare i limiti cumulativi Gemini --general")
    limits = Limits(requests=args.general[0],tokens=args.general[1])
    options = dict(public_queries=args.query, retention=args.retention,
                   transient=args.transient, to_gemini=args.to_gemini,
                   stop_after=args.stage, cycle=args.cycle)
    if args.action=="run":
        if args.scenario:
            parser.error("Rimuovere i tetti di scenario proposti prima di inviare")
        monitor = Monitor(root,root,limits)
        monitor.scenario = scenario
        print(verify_preliminary(args.path,settings,monitor=monitor,send=True,**options))
    else:
        caps = dict(zip(("requests","tokens"),args.scenario)) if args.scenario else None
        result = science_budget(args.path,settings,limits,approve=args.code,ceilings=caps,**options)
        print(json.dumps(result,indent=2))


if __name__ == "__main__":
    main()
