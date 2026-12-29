"""Preventivo privato e autorizzazioni cumulative per scenario GT."""
from decimal import Decimal
from math import ceil
import json

from .artifacts import read_json, write_json, new_directory
from .gt_protocol import Session, digest, require
from .gt_segments import local, weight, forecast, EXTRACTION_PER_POINT, REVIEW_PER_POINT, halves, split_recorded, split_marker
from .gt_batches import expected


def allowance(n, tokens, largest, factor="1.25"):
    k = Decimal(str(factor))
    require(k.is_finite() and k >= 1, "Margine insufficiente")
    reserve = max(26000, largest) if n else 0
    return dict(requests=ceil(k*n), tokens=1000*ceil(k*tokens/1000)+reserve, reserve=reserve)


def usage(root, scenario=None):
    known = held = unknown = calls = 0
    for log in (root/"ledger").glob("*/start.json"):
        start = read_json(log)
        if scenario is not None and start.get("scenario") != scenario:
            continue
        calls += 1
        result = log.parent/"result.json"
        tokens = read_json(result)["tokens"] if result.exists() else None
        total = (tokens or {}).get("total_token_count")
        if total is None:
            held += start["reserve"]
            unknown += 1
        else:
            known += total
    return dict(requests=calls,tokens=known+held,reported=known,held=held,unknown=unknown)


class Missing(Exception):
    pass


class Inspect(Session):
    """Riproduce solo la lettura delle richieste. Nessun provider."""
    def ask(self, task, prompt, schema, pdf, check):
        if self.folder:
            value = self.cached(task,prompt,schema,pdf,check)
            if value is not None:
                return value
        self.reservation = len(prompt.encode()) + len(json.dumps(schema).encode()) + self.cfg.max_tokens + len(pdf or b"")
        self.task = task
        raise Missing


def remaining(blocks, cfg, cycles, extraction, analysis, behavior, request, context):
    pending = []
    reused = []
    reader = Inspect(None,None,cfg,cycles)

    def visit(block, node=None, in_review=False):
        if block.error:
            return dict(error=block.error)
        if node and "children" in node:
            return dict(children=[visit(b,n) for b,n in zip(halves(block),node["children"])])
        reader.folder = analysis[2] if in_review else extraction[2]
        if node is None and split_recorded(split_marker(reader.folder,block),block):
            for child in halves(block):
                visit(child,in_review=in_review)
            return
        try:
            proposal = node["proposal"] if node else local(reader,block)
        except Missing:
            pending.append((block,True,True,reader.reservation))
            return None
        reused.append("units")
        reader.folder = analysis[2]
        if split_recorded(split_marker(reader.folder,block),block):
            for child in halves(block):
                visit(child,in_review=True)
            return
        try:
            result = local(reader,block,request,proposal)
            reused.append("review_units")
            return result
        except Missing:
            pending.append((block,reader.task=="repair_units",True,reader.reservation))
            return None

    if analysis[1] is None:
        for i,b in enumerate(blocks):
            visit(b,extraction[1]["segments"][i] if extraction[1] else None)
    else:
        reused.extend(["units", "review_units"] * sum(not b.error for b in blocks))
    global_calls = 0
    largest = 0
    if behavior[1] is None:
        reader.folder = behavior[2]
        try:
            expected(reader,context)
            reused.extend(["expected","review_expected"])
        except Missing:
            global_calls = 2 if reader.task=="expected" else 1
            largest = reader.reservation + (2000 if global_calls==2 else 0)
            if global_calls == 1:
                reused.append("expected")
    else:
        reused.extend(["expected","review_expected"])
    incoming = outgoing = calls = 0
    for b,extract,review,reserve in pending:
        point = weight(b)
        full = forecast([b],behaviors=False)
        base = (full["projected_input_tokens"]-EXTRACTION_PER_POINT*point)//2
        incoming += (base if extract else 0) + base + EXTRACTION_PER_POINT*point
        outgoing += point*(REVIEW_PER_POINT + (EXTRACTION_PER_POINT if extract else 0))
        calls += 1 + int(extract)
        # Proposta JSON futura: tre byte per token, 2000 byte per audit, ID e schema.
        # Prima di ogni tentativo il monitor usa invece le dimensioni effettive.
        largest = max(largest,reserve + (3*EXTRACTION_PER_POINT*point+2000 if extract else 0))
    if pending and all(x[1] for x in pending):
        incoming = forecast([x[0] for x in pending],behaviors=False)["projected_input_tokens"]
    return dict(requests=calls+global_calls, input_tokens=incoming+800*global_calls,
                output_tokens=outgoing+250*global_calls, largest=largest,
                visual_uncalibrated=any(x[0].pdf for x in pending),
                cache_hits=len(reused), expected_calls=global_calls)


def plan(root, scenario, work, limits, factor, approve=None, ceilings=None):
    spent = usage(root)
    own = usage(root,scenario)
    n = work["requests"]
    t = work["input_tokens"] + work["output_tokens"]
    extra = allowance(n,t,work["largest"],factor)
    if ceilings is not None:
        require(type(ceilings) is dict and set(ceilings)=={"requests","tokens"},
                "Indicare entrambi i tetti cumulativi")
        for key,cap in ceilings.items():
            require(type(cap) is int and cap > own[key] and
                    spent[key]+cap-own[key] <= getattr(limits,key), "Tetto fuori margine")
        extra = dict(requests=ceilings["requests"]-own["requests"],
                     tokens=ceilings["tokens"]-own["tokens"], reserve=extra["reserve"])
    required = {key:spent[key]+extra[key] for key in ("requests","tokens")}
    folder = root/"permissions"/scenario
    files = sorted(folder.glob("*/grant.json"))
    grant = read_json(files[-1]) if files else None
    if grant:
        require(grant["scenario"]==scenario and digest(grant["proposal"])==grant["approval"],
                "Autorizzazione danneggiata")
        for field in ("tokens","requests"):
            require(grant[field]==grant["proposal"]["scenario_used"][field]+grant["proposal"]["additional"][field],
                    "Tetto scenario incoerente")
    proposal = dict(scenario=scenario, work=work, factor=str(factor), additional=extra,
                    baseline=spent, scenario_used=own, required=required,
                    limits=vars(limits), previous=files[-1].parent.name if files else None)
    if ceilings is not None:
        proposal.update(mode="explicit", ceilings=dict(ceilings))
    code = digest(proposal)
    if approve:
        require(approve==code and n>0,"Preventivo cambiato o vuoto")
        grant = dict(scenario=scenario, approval=code, baseline=own, proposal=proposal,
                     requests=own["requests"]+extra["requests"],tokens=own["tokens"]+extra["tokens"])
        write_json(new_directory(folder)/"grant.json",grant)
    left = {key:grant[key]-own[key] if grant else 0 for key in ("requests","tokens")}
    return dict(**proposal, approval_code=code, grant=grant, grant_left=left,
                forecast_complete=not work["visual_uncalibrated"],
                forecast_within_grant=(None if work["visual_uncalibrated"] else
                                      left["requests"]>=n and left["tokens"]>=max(t,extra["reserve"])),
                general_left={key:getattr(limits,key)-spent[key] for key in left},
                residual_tokens=t, above_general=any(required[k]>getattr(limits,k) for k in required))
