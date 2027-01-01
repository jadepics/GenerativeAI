"""Confronti locali su candidati globali e analisi a gruppi."""

import json
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass


from .artifacts import cache_lock, new_directory, read_json, write_json
from .gt_protocol import STRING, IDS, RULE, Invalid, array, obj, require
from .interpretation import ProviderError


@dataclass(frozen=True)
class Limits:
    neighbors: int = 4
    posting: int = 24
    batch: int = 32
    characters: int = 24000
    requests: int = 40
    tokens: int = 200000
    rpm: int = 4

    def __post_init__(self):
        require(all(type(x) is int and x > 0 for x in vars(self).values()))


LABELS = ("equivalent", "distinct", "conflict", "uncertain")
PROMPTS = {
    "relations": """Classifica ogni coppia una volta con il suo id locale.
equivalent solo per identico significato, entità, condizioni, unità, valori e approssimazioni.
Condivisione di termini o numeri insufficiente. distinct per fatti diversi o condizioni diverse,
conflict per incompatibilità nelle stesse condizioni, uncertain per ambiguità o equivalenza parziale.
Mantieni errori delle fonti senza controllo scientifico.""",
    "importance": """Valuta solo gli ID del gruppo secondo richiesta pubblica, obiettivi,
vincoli, centralità e relazioni. 1 marginale, 2 secondario, 3 utile, 4 importante, 5 essenziale.
Nessuna distribuzione imposta. Ignora frequenza e correttezza scientifica.""",
    "expected": """Ricava comportamenti attesi osservabili dalla richiesta e dai vincoli.
Non prescrivere strategie salvo obblighi espliciti. Distingui difficoltà intenzionali e assenze.""",
}
SCHEMAS = {
    "relations": obj(items=array(obj(id=STRING, label={"type": "string", "enum": list(LABELS)}))),
    "importance": obj(items=array(obj(id=STRING, importance={"type": "integer", "minimum": 1, "maximum": 5}))),
    "expected": obj(behaviors=IDS),
}


def candidates(facts, limits):
    # Indici globali. Le liste frequenti sono campionate lungo tutto il catalogo.
    postings = defaultdict(list)
    profiles = {}
    for key, fact in facts.items():
        text = " ".join(fact["statement"].casefold().split())
        words = re.findall(r"\w+|[=<>+*/^%-]", text)
        terms = set(words)
        technical = {w for w in terms if not w.isalpha()}
        # Le parole lunghe condividono prefissi anche con flessioni diverse.
        terms.update("prefix:" + w[:5] for w in words if len(w) >= 7 and w.isalpha())
        context = set(zip(words, words[1:]))
        profiles[key] = text, terms, technical, context
        for term in terms | context | {("exact", text, "")}:
            postings[term].append(key)
    selected = set()
    # Il contesto locale integra la ricerca globale anche con lessico disgiunto.
    order = list(facts)
    selected.update(tuple(sorted(pair)) for pair in zip(order, order[1:]))
    exact = defaultdict(list)
    for k, profile in profiles.items():
        exact[profile[0]].append(k)
    grams = {k: set(zip(t, t[1:], t[2:])) for k,(t,*_) in profiles.items()}
    for key, (text, terms, technical, context) in profiles.items():
        choices = set()
        for term in terms | context | {("exact", text, "")}:
            pool = postings[term]
            step = max(1, (len(pool) + limits.posting - 1) // limits.posting)
            choices.update(pool[::step])
            choices.add(pool[-1])
        choices.discard(key)
        if len(exact[text]) <= limits.posting:
            selected.update(tuple(sorted((key, k))) for k in exact[text] if k != key)
        ranks = []
        for other in sorted(choices):
            value, tokens, units, pairs = profiles[other]
            overlap = sum(1 / len(postings[w]) for w in sorted(terms & tokens))
            ranks.append((other, overlap, len(context & pairs), len(technical & units),
                          len(grams[key] & grams[other]) / max(1, len(grams[key] | grams[other]))))
        # I segnali rari consentono una rosa più stretta di quelli generici.
        breadth = limits.neighbors if len(choices) >= limits.posting else min(limits.neighbors, len(ranks))
        for column in range(1, 5):
            best = sorted(ranks, key=lambda row: -row[column])[:breadth]
            for row in best:
                if row[column] > 0:
                    selected.add(tuple(sorted((key, row[0]))))
    return sorted(selected)


def partition(facts, relations):
    groups = {k: {k} for k in facts}
    for (a, b), label in sorted(relations.items()):
        require(a in facts and b in facts and a < b and label in LABELS)
        if label != "equivalent" or groups[a] is groups[b]:
            continue
        if all(relations.get(tuple(sorted((x, y)))) == "equivalent"
               for x in groups[a] for y in groups[b]):
            merged = groups[a] | groups[b]
            for member in merged:
                groups[member] = merged
    owners = {k: min(group) for k, group in groups.items()}
    catalog = {k: dict(members=sorted(groups[k]), conflicts=[]) for k in sorted(set(owners.values()))}
    anomalies = []
    for (a, b), label in relations.items():
        if label == "conflict" and a == owners[a] and b == owners[b]:
            catalog[a]["conflicts"].append(b)
            catalog[b]["conflicts"].append(a)
        if label in ("conflict", "uncertain") or label == "equivalent" and owners[a] != owners[b]:
            anomalies.append(dict(pair=[a, b], label=label))
    return dict(groups=list(catalog.values())), anomalies


class Pause(RuntimeError):
    pass


class Monitor:
    scenario = None
    grant = None
    reforecast = None

    def __init__(self, root, run, limits):
        self.root, self.run, self.limits = root, run, limits
        self.rows = []
        self.waits = []
        self.timings = {}
        self.reuse = []
        self.start = time.monotonic()

    def timed(self, name, function, *args):
        start = time.monotonic()
        try:
            return function(*args)
        finally:
            self.timings[name] = self.timings.get(name, 0) + time.monotonic() - start

    def reserve(self, task, attempt):
        folder = self.root / "ledger"
        self.wait_seconds = 0.0
        while True:
            with cache_lock(folder):
                logs = list(folder.glob("*/start.json"))
                used = 0
                starts = []
                for log in logs:
                    request = read_json(log)
                    starts.append(request["start"])
                    result = log.parent / "result.json"
                    tokens = read_json(result)["tokens"] if result.exists() else None
                    actual = (tokens or {}).get("total_token_count")
                    used += request["reserve"] if actual is None else actual
                if len(logs) >= self.limits.requests or used + self.reserve_tokens > self.limits.tokens:
                    raise Pause("Limite cumulativo locale di richieste o token raggiunto")
                if self.scenario:
                    from .gt_budget import usage
                    spent = usage(self.root,self.scenario)
                    if (not self.grant or spent["requests"] >= self.grant["requests"]
                            or spent["tokens"] + self.reserve_tokens > self.grant["tokens"]):
                        raise Pause("Autorizzazione scenario assente o insufficiente")
                now = time.time()
                recent = sorted(t for t in starts if t + 60 > now)
                if len(recent) < self.limits.rpm:
                    path = new_directory(folder)
                    write_json(path / "start.json", dict(start=time.time(), reserve=self.reserve_tokens,
                               run=self.run.name, scenario=self.scenario, task=task, attempt=attempt, rpm_wait_seconds=self.wait_seconds))
                    return path
                delay = recent[-self.limits.rpm] + 60 - now

            # Nessun lock del registro durante la pausa. Anche un concorrente può prenotare.
            before = time.monotonic()
            try:
                time.sleep(delay)
            finally:
                elapsed = time.monotonic() - before
                self.wait_seconds += elapsed
                self.waits.append((task, elapsed))
                write_json(new_directory(self.run / "progress") / "rpm.json",
                           dict(task=task, attempt=attempt, planned=delay, seconds=elapsed))

    def record(self, task, path=None, row=None):
        if path:
            write_json(path / "result.json", {k:v for k,v in row.items() if k != "response"})
        self.rows.append((task, row))
        write_json(new_directory(self.run / "progress") / "event.json",
                   dict(task=task, reused=row is None, elapsed=time.monotonic()-self.start,
                        requests=sum(r is not None for _,r in self.rows)))

    def report(self, *, science_status=None):
        def totals(rows, phase=None):
            sent = [row for _, row in rows if row]
            result = dict(requests=len(sent), reused=len(rows)-len(sent),
                          retries=sum(r["attempt"] > 1 for r in sent),
                          errors=sum("error" in r for r in sent),
                          corrections=sum(bool(r.get("correction")) and r["attempt"] == 1 and not r["task"].startswith("review") for r in sent),
                          seconds=sum(r["seconds"] for r in sent))
            for field in ("prompt_token_count", "candidates_token_count", "total_token_count"):
                values = [r["tokens"][field] for r in sent if field in (r["tokens"] or {})]
                result[field] = sum(values) if values or not sent else None
                result[field + "_unknown"] = len(sent)-len(values)
            result["rpm_wait_seconds"] = sum(t for name, t in self.waits if phase is None or name == phase)
            return result
        for name in ("extraction", "relations", "analysis", "expected"):
            event = self.run / (name + ".json")
            if event.exists() and read_json(event).get("reused"):
                self.reuse.append(name)
        elapsed = time.monotonic() - self.start
        from .gt_budget import usage
        write_json(self.run / "usage.json", dict(ledger=usage(self.root), scenario=self.scenario,
                   scenario_spent=usage(self.root,self.scenario) if self.scenario else None,
                   stage_seconds=self.timings, reused_stages=self.reuse, elapsed=elapsed, partial=(science_status == "suspended" if science_status else (self.run / "failed.json").exists()),
                   **({"science_status":science_status} if science_status else {}),
                   total=totals(self.rows), phases={t: totals([(name,r) for name,r in self.rows if name == t], t)
                                                   for t in sorted({name for name,_ in self.rows + self.waits})}))

def batches(records, limits):
    batch = {}
    size = 0
    for key, value in records.items():
        weight = len(json.dumps(value, ensure_ascii=False))
        if batch and (len(batch) >= limits.batch or size + weight > limits.characters):
            yield batch
            batch, size = {}, 0
        batch[key] = value
        size += weight
    if batch:
        yield batch


def judged(session, phase, records, context):
    """Corregge solo gli ID in sospeso. Il validatore vede anche i distinct."""
    if not records:
        return {}
    schema = SCHEMAS[phase]
    base = RULE + PROMPTS[phase]
    current = {}
    pending = records
    feedback = []
    for cycle in range(session.cycles + 1):
        request = dict(context=context, requested=pending, issues=feedback, cycle=cycle)
        if cycle:
            request["correct_only_requested"] = True
        if phase == "relations":
            request["evidence"] = {i: context["catalog"][i] for pair in pending.values() for i in pair}
            request["context"] = {}
        prompt = base + " Rispondi con items, un record per chiave di requested, usando come id la chiave, senza ID estranei. " + json.dumps(request, ensure_ascii=False)
        require(len(prompt) <= 400000, "Gruppo oltre contesto")
        session.correction = cycle
        reply = session.ask(phase, prompt, schema, None, lambda d: None)
        counts = Counter(x["id"] for x in reply["items"])
        for item in reply["items"]:
            key = item["id"]
            if key in pending and counts[key] == 1:
                current[key] = item
        bad = set(records) - current.keys()
        if set(counts) - pending.keys():
            feedback = ["ID estranei rifiutati"]
            if not bad:
                if cycle == session.cycles:
                    raise Invalid("ID non richiesto")
                pending = {k: records[k] for k in counts if k in pending}
                for key in pending:
                    current.pop(key, None)
                continue
        if not bad:
            review = base + """ Verifica separatamente ogni decisione inclusi distinct.
Restituisci errors con soli ID locali problematici, lista vuota se valido. """ + json.dumps(
                dict(context=request["context"], evidence=request.get("evidence", {}),
                     records=records, proposal=current, cycle=cycle), ensure_ascii=False)
            if phase == "relations":
                evidence = {i: context["catalog"][i] for pair in records.values() for i in pair}
                review = review.replace(json.dumps(request["evidence"], ensure_ascii=False),
                                        json.dumps(evidence, ensure_ascii=False), 1)
            require(len(review) <= 400000, "Gruppo oltre contesto")
            def verify(data):
                require(set(data["errors"]) <= records.keys())
            feedback = session.ask("review_" + phase, review, obj(errors=IDS), None, verify)["errors"]
            if not feedback:
                return current
            bad = set(feedback)
            for key in bad:
                del current[key]
        pending = {k: records[k] for k in sorted(bad)}
    raise Invalid("Verifiche pendenti: " + str(list(pending)[:10]))


def process(session, phase, records, context, limits):
    def solve(group):
        try:
            return judged(session, phase, group, context)
        except (Invalid, ProviderError) as error:
            if len(group) == 1 or str(error) not in ("risposta_troncata", "Risposta incompleta o incoerente",
                                                    "Gruppo oltre contesto"):
                raise
            rows = list(group.items())
            mid = len(rows)//2
            return {**solve(dict(rows[:mid])), **solve(dict(rows[mid:]))}
    results = {}
    weights = records
    if phase == "relations":
        weights = {k: [context["catalog"][a], context["catalog"][b]] for k,(a,b) in records.items()}
    for keys in batches(weights, limits):
        batch = {k: records[k] for k in keys}
        results.update(solve(batch))
        if getattr(session, "monitor", None):
            write_json(new_directory(session.monitor.run / "progress") / "batch.json",
                       dict(phase=phase, validated=len(results), pending=len(records)-len(results),
                            remaining_base_calls=2*((len(records)-len(results)+limits.batch-1)//limits.batch)))
    require(results.keys() == records.keys())
    return results


def relate(session, facts, pairs, limits):
    records = {str(n): list(pair) for n, pair in enumerate(pairs)}
    decisions = process(session, "relations", records, dict(catalog=facts), limits)
    return {pair: decisions[str(i)]["label"] for i, pair in enumerate(pairs)}


def evaluate(session, inputs, limits):
    concepts = inputs["concepts"]
    context = {k: v for k, v in inputs.items() if k != "concepts"}
    terms = Counter(w for c in concepts.values() for w in set(re.findall(r"\w+", c["statement"].lower())))
    context["themes"] = sorted(terms, key=lambda w: (-terms[w], w))[:40]
    context["lesson"] = [c["statement"][:200] for i,c in enumerate(concepts.values())
                         if i % max(1,(len(concepts)+19)//20) == 0]
    compact = {k: dict(statement=c["statement"], conflicts=c["conflicts"]) for k,c in concepts.items()}
    scores = process(session, "importance", compact, context, limits)
    return dict(scores=[scores[k] for k in concepts], behaviors=[])


def expected(session, context):
    schema = SCHEMAS["expected"]
    prompt = RULE + PROMPTS["expected"] + json.dumps(context, ensure_ascii=False)
    for n in range(session.cycles + 1):
        session.correction = n
        proposal = session.ask("expected", prompt, schema, None, lambda d: None)
        check = prompt + " Verifica solo la proposta. Elenca eventuali problemi in errors. " + json.dumps(proposal)
        errors = session.ask("review_expected", check, obj(errors=IDS), None, lambda d: None)["errors"]
        if not errors:
            return proposal
        prompt += " Correggi " + json.dumps([proposal, errors])
    raise Invalid("Comportamenti non validati")
