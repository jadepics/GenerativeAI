"""Protocollo locale privato: unità, fatti, revisione e catalogo deterministico."""

import json
import re
from itertools import combinations
import unicodedata
from collections import defaultdict
from decimal import Decimal
from dataclasses import replace

from .gt_sources import subdivide
from .gt_protocol import (RULE, IDS, STRING, INTEGER, Invalid, require, structure, obj, array, digest)
from .interpretation import ProviderError


FACT = obj(statement=STRING, subject=STRING, condition=STRING, quantity=STRING,
           value=STRING, measure=STRING, start=INTEGER, end=INTEGER)
UNIT = obj(context=STRING, facts=array(FACT))
EXTRACT = obj(units=array(UNIT), gaps=IDS)
REVIEW = obj(issues=array(obj(target=STRING, reason=STRING)),
             scores=array(obj(id=STRING, importance={"type":"integer", "minimum":1, "maximum":5})),
             conflicts=array(obj(left=STRING, right=STRING)))
FIELDS = """
Per ogni fatto confronta i campi con statement e fonte originale alle coordinate indicate.
subject = entità osservata con identificativo, condition = condizioni della misura o prova,
quantity = nome della grandezza, value = valore decimale esatto, measure = unità originale.
Esempio "In prova A il resistore R2 ha resistenza 10 ohm": corretto
(R2, prova A, resistenza, 10, ohm). Errati (R2, prova A, 10, 10, ohm) e
(R2, prova B, resistenza, 10, V). Mantieni stabili i nomi a parità di significato.
Sono validi nomi come concentrazione di CO2 e temperatura T2. Non scambiare
identificativi, valori, unità e grandezze. Usa ? nei campi non applicabili o ignoti.
Per "La membrana è permeabile" usa (membrana, ?, ?, ?, ?), mai valori inventati.
"""
INSTRUCTIONS = """Estrai solo dalle evidenze originali, indipendentemente da ogni richiesta.
Organizza informazioni strettamente correlate in units con context (ambito autonomo, includi
condizioni e identificativi). facts contiene asserzioni atomiche autonome, definizioni,
proprietà, vincoli, esempi, formule e relazioni. Unifica localmente solo equivalenze certe
con identico riferimento. Mantieni separati fatti incompatibili, dubbi e condizioni diverse.
Per ogni ID scrivi nello statement tutto e solo il suo fatto. Deve essere comprensibile
da solo, senza context, altri fatti o campi: esplicita soggetto, prova, condizioni e
qualificatori indispensabili attestati. Non copiare le altre affermazioni autonome
della stessa unità. Non inventare ciò che manca. Conserva interi definizioni, formule
e nessi causali con ipotesi, termini, cause ed effetti necessari a una singola relazione.
Esempio sintetico, non evidenza: "In prova P il carrello di massa 3 kg percorre 8 m
in 2 s. La velocità media è 4 m/s." Errato: ripetere la prima frase per tre ID.
Corretto, quattro statement distinti: "In prova P il carrello ha massa 3 kg.";
"In prova P lo spazio percorso dal carrello è 8 m."; "In prova P il tragitto del
carrello dura 2 s."; "In prova P la velocità media del carrello è 4 m/s."
Riporta la velocità solo se attestata, senza calcolarla.
Per misure ESATTE riferite
a un soggetto univoco indica subject, condition, quantity, value decimale e measure con unità
sensibile alle maiuscole. Usa ? per dati incerti o non applicabili. Per stime, intervalli,
disuguaglianze e quantità senza contesto certo usa value=?. Non correggere errori scientifici.
start e end inclusivi: per PDF pagine relative da 1 al numero ricevuto, per script usa
righe numerate o caratteri assoluti secondo unit. In gaps localizza le parti illeggibili.
Esamina contenuto di grafici, assi, confronti, valori, unità, diagrammi, immagini, tabelle,
direzioni e formule, condizioni e relazioni. Non basta menzionare le figure. Distingui stime
visive approssimative da valori esatti. Non inventare numeri o scale.""" + FIELDS
AUDIT = FIELDS + """Per ciascun ID verifica i cinque campi, inclusi soggetto, prova, grandezza,
valore e unità rispetto alla fonte e alla frase. Segnala ogni discordanza in issues.
Per ogni ID leggi lo statement isolato: verifica atomicità, autonomia semantica e
fedeltà alla fonte. Identifica soggetto, condizioni e qualificatori indispensabili
mancanti. Segnala affermazioni estranee anche tra testi diversi: se il tempo è un fatto
separato, non ripeterlo nello spazio salvo sia condizione necessaria a identificarlo.
Confronta anche statement identici tra ID diversi: la coincidenza da sola non è errore.
Preserva gli elementi inseparabili di definizioni, formule e relazioni causali.
Indica tutti gli ID da riscrivere, ciascuno con motivo e contenuto da preservare.
Usa missing solo per fatti realmente assenti, non per riscrivere un fatto presente.
Rispetta i rilievi strutturali obbligatori, anche se lo statement è corretto.
Verifica la proposta sulle fonti originali, incluse figure e formule. Controlla
omissioni, invenzioni, fedeltà, coordinate, autonomia, errori originali, condizioni,
perdita di contesto, duplicati e incoerenze. Non rettificare scientificamente.
Per ogni problema indica target (ID fatto, missing per omissioni, gaps per lacune) e reason.
Se servono modifiche lascia scores e conflicts vuoti. Altrimenti issues vuoto e assegna
esattamente una importance per ID secondo message, obiettivi e vincoli: 1 marginale,
2 secondario, 3 utile, 4 importante, 5 essenziale. Considera centralità didattica e legami fra fatti. Non imporre distribuzioni o premiare
frequenza o correttezza scientifica. Segnala in conflicts una volta ogni coppia incompatibile
a parità di soggetto e condizioni, senza risolverla. Non confondere esperimenti diversi."""
FIX = """Conserva i fatti con anomalie strutturali e rettifica i campi dalla fonte.
Per un difetto di atomicità o autonomia riscrivi lo statement di ogni ID segnalato
con il solo fatto completo e fedele, conservando i campi corretti e le coordinate.
Non eliminare o duplicare il fatto. Non inventare soggetti o condizioni.
Correggi solo i problemi segnalati sui dati originali. Restituisci tutte le unità,
conserva intatti gli elementi non indicati. Aggiungi solo per missing. Le correzioni di
contesto richiedono tutti gli ID interessati."""


def indexed(data):
    return {f"U{i}F{j}": (unit["context"], fact)
            for i, unit in enumerate(data["units"]) for j, fact in enumerate(unit["facts"])}


def check_units(data, block):
    structure(data, EXTRACT)
    for unit in data["units"]:
        require(unit["facts"], "Unità senza fatti")
        for f in unit["facts"]:
            require(block.first <= f["start"] <= f["end"] <= block.last, "Riferimento fuori segmento")


def field_issues(facts):
    issues = []
    for key, (_, fact) in facts.items():
        quantity = tidy(fact["quantity"])
        value = tidy(fact["value"])
        if re.fullmatch(r"[+\-−]?(?:\d+(?:[.,]\d*)?|[.,]\d+)(?:[eE][+\-]?\d+)?", quantity):
            issues.append(dict(target=key, reason="quantity numerica: indicare la grandezza dalla fonte"))
        if value != "?" and not re.fullmatch(r"[+-]?[0-9]+(?:[.][0-9]+)?", value):
            issues.append(dict(target=key, reason="value deve essere decimale o ?"))
    return issues


def check_review(data, ids):
    structure(data, REVIEW)
    if data["issues"]:
        require(not data["scores"] and not data["conflicts"])
        require(all(issue["target"] in set(ids) | {"missing","gaps"} for issue in data["issues"]))
        return
    require(sorted(s["id"] for s in data["scores"]) == sorted(ids), "Punteggi mancanti o duplicati")
    seen = set()
    for link in data["conflicts"]:
        a,b = sorted((link["left"],link["right"]))
        require(a in ids and b in ids and a != b and (a,b) not in seen)
        seen.add((a,b))


def preserve(old, new, targets):
    remaining = list(indexed(new).values())
    for key, fact in indexed(old).items():
        if key not in targets:
            require(fact in remaining, "Modifica fuori bersaglio")
            remaining.remove(fact)
    if "missing" not in targets:
        require(len(remaining) <= len(targets & indexed(old).keys()))
    if "gaps" not in targets:
        require(old["gaps"] == new["gaps"])


def local(session, block, scenario=None, proposal=None):
    relative = replace(block, first=1, last=block.last-block.first+1) if block.pdf else block
    base = RULE + INSTRUCTIONS + json.dumps(block.model_metadata(), ensure_ascii=False)
    require(len(base) < 400000, "Segmento oltre contesto")
    if scenario is None:
        session.correction = 0
        return session.ask("units",base,EXTRACT,block.pdf,lambda d:check_units(d,relative))
    for cycle in range(session.cycles+1):
        ids = indexed(proposal)
        anomalies = field_issues(ids)
        session.correction = cycle
        review = base + AUDIT + json.dumps(dict(scenario=scenario, proposal=proposal, ids=list(ids), structural_issues=anomalies,
                                      cycle=cycle),ensure_ascii=False)
        require(len(review)<400000,"Revisione oltre contesto")
        report = session.ask("review_units",review,REVIEW,block.pdf,lambda d:check_review(d,ids))
        if anomalies:
            reported = {issue["target"] for issue in report["issues"]}
            required = [issue for issue in anomalies if issue["target"] not in reported]
            report = dict(issues=report["issues"] + required, scores=[], conflicts=[])
        if not report["issues"]:
            return dict(proposal=proposal, review=report)
        require(cycle < session.cycles,"Revisione locale non risolta")
        targets = {issue["target"] for issue in report["issues"]}
        def verify(data):
            check_units(data,relative)
            preserve(proposal,data,targets)
            if anomalies:
                require(len(indexed(data)) >= len(ids), "Fatto perso nella correzione strutturale")
        prompt = base + FIX + json.dumps(dict(original=proposal,issues=report["issues"],ids=list(ids),
                                              cycle=cycle+1),ensure_ascii=False)
        session.correction = cycle+1
        require(len(prompt) < 400000, "Correzione oltre contesto")
        proposal = session.ask("repair_units",prompt,EXTRACT,block.pdf,verify)


def halves(block):
    require(block.first < block.last, "Segmento indivisibile")
    a,b = subdivide(block)
    require(a.first==block.first and b.last==block.last and a.last+1==b.first
            and a.first<=a.last and b.first<=b.last and (block.pdf or a.text+b.text==block.text))
    return a,b


def split_marker(folder, block):
    """La directory di fase identifica già modello, fonti, richiesta e prompt."""
    from pathlib import Path
    if not isinstance(folder,Path) or block.first >= block.last:
        return None
    return folder / ("split_" + digest(block.metadata()) + ".json")


def split_recorded(marker, block):
    if not marker or not marker.is_file():
        return False
    from .artifacts import read_json
    try:
        return read_json(marker) == dict(split=digest(block.metadata()))
    except (OSError,ValueError):
        return False


def generate(session, blocks, scenario=None, prior=None):
    def visit(block, node):
        if node and "children" in node:
            return dict(children=[visit(child, part) for child,part in zip(halves(block),node["children"])])
        if block.error:
            return dict(error=block.error)
        marker = split_marker(getattr(session,"folder",None),block)
        if split_recorded(marker,block):
            return dict(children=[visit(child,None) for child in halves(block)])
        try:
            proposal = node["proposal"] if node else local(session,block)
            return dict(proposal=proposal) if scenario is None else local(session,block,scenario,proposal)
        except (Invalid, ProviderError) as error:
            if block.first >= block.last or str(error) not in ("risposta_troncata","Risposta incompleta o incoerente"):
                raise
            if marker and not marker.exists():
                from .artifacts import write_json
                marker.parent.mkdir(parents=True,exist_ok=True)
                write_json(marker,dict(split=digest(block.metadata())))
            return dict(children=[visit(child,None) for child in halves(block)])
    parts = []
    total = 0
    for i, block in enumerate(blocks):
        parts.append(visit(block,prior["segments"][i] if prior else None))
        total += sum(len(indexed(leaf["proposal"])) for _,_,leaf in
                     leaves(dict(segments=[parts[-1]]),[block],prior is not None) if "proposal" in leaf)
        if session.monitor:
            from .artifacts import write_json, new_directory
            if getattr(session.monitor,"reforecast",None):
                write_json(new_directory(session.monitor.run / "progress") / "residual.json",
                           session.monitor.reforecast())
            write_json(new_directory(session.monitor.run / "progress") / "segment.json",
                       dict(phase="review" if prior else "extract", completed=len(parts),
                            remaining=len(blocks)-len(parts), facts=total, next_base_calls=(len(blocks)-len(parts))+(len(blocks) if not prior else 0)+2,
                            output_estimate=sum(weight(b) for b in blocks[i+1:]) *
                            (REVIEW_PER_POINT if prior else EXTRACTION_PER_POINT + REVIEW_PER_POINT)
                            + (REVIEW_PER_POINT*total if not prior else 0)+500))
    return dict(segments=parts)


def leaves(data, blocks, reviewed):
    def descend(node, block, key):
        if "children" in node:
            require(not block.error and len(node["children"])==2 and block.first<block.last)
            for i,(child,part) in enumerate(zip(halves(block),node["children"])):
                yield from descend(part,child,key+str(i))
            return
        if block.error:
            require(node==dict(error=block.error))
        else:
            local_block = replace(block,first=1,last=block.last-block.first+1) if block.pdf else block
            check_units(node["proposal"],local_block)
            if reviewed:
                facts = indexed(node["proposal"])
                require(not field_issues(facts), "Metadati quantitativi non validati")
                check_review(node["review"],facts)
                require(not node["review"]["issues"])
        yield key,block,node
    require(len(data["segments"])==len(blocks))
    for i,(node,block) in enumerate(zip(data["segments"],blocks)):
        yield from descend(node,block,f"S{i}_")


def tidy(text):
    return " ".join(unicodedata.normalize("NFC", text).split())


def numeric(fact):
    if any("?" in fact[k] for k in ("subject","condition","quantity","measure")):
        return None
    if not re.fullmatch(r"[+-]?[0-9]{1,24}(?:[.][0-9]{1,12})?",fact["value"]):
        return None
    # Solo misure letterali: distinguere approssimazioni e intervalli anche se
    # la proposta ha erroneamente valorizzato un attributo numerico.
    if re.search(r"≈|[<>≤≥±~]|\b(?:circa|stima|da circa|almeno|oltre|quasi)\b", fact["statement"], re.I):
        return None
    return Decimal(fact["value"])


def canonical_unit(measure):
    """Equivalenze ortografiche, mai conversioni o cambi del caso SI."""
    unit = tidy(measure)
    return {"chilogrammo":"kg", "chilogrammi":"kg", "secondo":"s", "secondi":"s",
            "metro":"m", "metri":"m"}.get(unit,unit)


def signature_of(context, fact):
    unit = canonical_unit(fact["measure"])
    return tuple(tidy(x) for x in (context, fact["subject"], fact["condition"], fact["quantity"], unit))


def comparison_key(signature, value):
    """Rimuove solo la misura esplicita, mantenendo i qualificatori residui."""
    context, subject, condition, quantity, unit = signature
    if any(not x or "?" in x for x in signature):
        return None
    if re.search(r"\b(?:ignot[aoei]|sconosciut[aoei]|incert[aoei]|indeterminat[aoei]|"
                 r"ambigu[aoei]|oppure|o|unknown|n/?d|non (?:not|indicat|specificat|definit)[aoei])\b|[|]",
                 condition, re.I):
        return None
    if re.search(r"≈|[<>≤≥±~]|\b(?:circa|stima|almeno|oltre|quasi)\b", context, re.I):
        return None

    # Mantieni numeri di prova e parametri sperimentali. Una sola misura identificabile.
    pattern = r"(?<![\w.,+-])([+-]?[0-9]{1,24}(?:[.,][0-9]{1,12})?)\s+([^\s,;:()\[\]]+)"
    matches = [m for m in re.finditer(pattern, context)
               if canonical_unit(m[2].removesuffix(".")) == unit]
    if len(matches) > 1:
        return None
    if matches:
        m = matches[0]
        if Decimal(m[1].replace(",", ".")) != value:
            return None
        before = context[:m.start()].rstrip()
        if re.search(r"\b(?:a|con|sotto|sopra|dopo|prima di|da|tra|fra|per|entro|fino a)$", before, re.I):
            return None
        # Un separatore strutturato evita collisioni con testo letterale della fonte.
        end = m.start(2) + len(m[2].removesuffix("."))
        context = (before, context[end:])
    return (context, subject, condition, quantity, unit)


CATALOG_VERSION = 16


def mean_importance(scores):
    count = len(scores)
    require(count and all(type(x) is int and 1 <= x <= 5 for x in scores))
    return (2*sum(scores)+count)//(2*count)


def overlap_groups(rows, segments, declared, blocks):
    groups = defaultdict(list)
    clauses = defaultdict(set)
    lines = {(b.source,i):line for b in blocks if b.unit=="line"
             for i,line in enumerate(b.text.splitlines(),b.first)}
    for key,row in rows.items():
        ref = tuple(sorted(row["reference"].items()))
        clauses[ref].update(re.findall(r"\w+",tidy(row["fact"]["statement"])))
    for key,row in rows.items():
        fact = row["fact"]
        text = tidy(fact["statement"]).rstrip(".")
        subject, condition, quantity, unit = signature_of(row["context"],fact)[1:]
        if numeric(fact) is None or any(not x or "?" in x for x in (subject,condition,quantity,unit)):
            continue
        if comparison_key(signature_of(condition,fact),numeric(fact)) is None:
            continue
        if not all(re.search(r"(?<!\w)"+re.escape(x)+r"(?!\w)",text) for x in (subject,condition)):
            continue
        ref = tuple(sorted(row["reference"].items()))
        groups[ref,text,subject,condition,fact["value"],unit].append(key)
    matches = {}
    for identity,group in groups.items():
        ref,text = identity[:2]
        # Non ignorare qualificatori che non sono presenti nelle asserzioni alla fonte.
        contexts = {tidy(rows[key]["context"]) for key in group}
        if len(contexts)>1:
            pos = dict(ref)
            original = lines.get((pos["source"],pos["start"]),"") if pos["unit"]=="line" else ""
            allowed = clauses[ref] | set(re.findall(r"\w+",original))
            allowed.update("Dati dati relativi alla sul e una di in".split())
            if any(set(re.findall(r"\w+",c)) - allowed for c in contexts):
                continue
        if len(group)<2 or len({segments[k] for k in group})!=len(group):
            continue
        labels = {tidy(rows[key]["fact"]["quantity"]) for key in group}
        if len(labels)>1:
            longest = max(labels,key=len)
            if not all((label==longest or longest.startswith(label+" ")) and
                       re.search(r"(?<!\w)"+re.escape(label)+r"(?!\w)",text) for label in labels):
                continue
        if any(tuple(sorted(pair)) in declared for pair in combinations(group,2)):
            continue
        for key in group:
            matches[key] = group[0]
    return matches


def catalog(data, blocks):
    concepts, gaps, rows = {}, [], {}
    segments = {}
    occurrences = {}
    declared = set()
    for segment, block, node in leaves(data,blocks,True):
        plan = node.get("proposal",{})
        details = [block.error] if block.error else plan["gaps"]
        if details or not plan.get("units"):
            gaps.append(dict(source=block.source, unit=block.unit, first=block.first,last=block.last,
                             details=details or ["Nessun fatto: verificare copertura"]))
        if block.error:
            continue
        scores = {x["id"]:x["importance"] for x in node["review"]["scores"]}
        counts = defaultdict(int)
        for key,(context,fact) in indexed(plan).items():
            offset = block.first-1 if block.pdf else 0
            ref = dict(source=block.source,unit=block.unit,start=fact["start"]+offset,end=fact["end"]+offset)
            # Coordinate assolute anche per PDF. La stessa riga può contenere più fatti.
            content = tuple(sorted((k,v) for k,v in fact.items() if k not in ("start","end")))
            occurrence = (context, content, tuple(sorted(ref.items())))
            # Abbinamento uno a uno tra segmenti, senza fondere ripetizioni interne ambigue.
            segments[segment+key] = segment
            occurrences[segment+key] = (occurrence, counts[occurrence])
            counts[occurrence] += 1
            rows[segment+key] = dict(context=context, fact=fact, reference=ref, importance=scores[key])
        for pair in node["review"]["conflicts"]:
            declared.add(tuple(sorted((segment+pair["left"],segment+pair["right"]))))
    blocked = {occurrences[x] for pair in declared for x in pair}
    overlap = overlap_groups(rows,segments,declared,blocks)
    owners, keys = {}, {}
    readings = defaultdict(lambda:defaultdict(set))
    for key,row in rows.items():
        f = row["fact"]
        value = numeric(f)
        signature = signature_of(row["context"], f)
        claim = tidy(f["statement"])
        if value is not None:
            # Sostituire soltanto un valore esplicito seguito dalla sua unità.
            literal = r"(?<![\w.,+-])" + re.escape(f["value"]) + r"\s+" + re.escape(f["measure"]) + r"(?!\w)"
            claim = re.sub(literal, lambda match: format(value.normalize(), "f")+" "+signature[-1], claim)
        identity = (signature,claim,value if value is not None else f["value"])
        if occurrences[key] in blocked or any("?" in word for word in signature) or not row["context"].strip("?"):
            identity = ("occurrence", occurrences[key])
        if key in overlap:
            identity = ("overlap",overlap[key])
        owner = owners[key] = keys.setdefault(identity,key)
        concept = concepts.setdefault(owner,dict(id=owner,statement=f["statement"],context=row["context"],
                                    references=[],members=[],evidence=[],conflicts=[],importance=5))
        concept["members"].append(key)
        concept["evidence"].append(row)
        if row["reference"] not in concept["references"]:
            concept["references"].append(row["reference"])
        if value is not None:
            comparison = comparison_key(signature, value)
            if comparison is not None:
                readings[comparison][value].add(owner)
    links = {tuple(sorted((owners[a],owners[b]))) for a,b in declared}
    for values in readings.values():
        for left,right in combinations(values.values(),2):
            links.update(tuple(sorted((a,b))) for a in left for b in right)
    for a,b in sorted(links):
        require(a!=b)
        concepts[a]["conflicts"].append(b)
        concepts[b]["conflicts"].append(a)
    require(sum(len(c["members"]) for c in concepts.values())==len(rows))
    for concept in concepts.values():
        concept["importance"] = mean_importance([v["importance"] for v in concept["evidence"]])
        concept["score_disagreement"] = len({v["importance"] for v in concept["evidence"]}) > 1
    return concepts,gaps


def atomic_content(concept):
    """Proiezione letterale del solo fatto. Nessuna riscrittura del contesto libero."""
    fact = concept["evidence"][0]["fact"]
    statement = concept["statement"]
    parts = [statement]

    def include(field):
        label = fact[field].strip()
        if not label or label == "?":
            return
        # Identificativi e simboli sono sensibili al caso. Evitare A dentro AB o 1 dentro 10.
        pattern = r"(?<!\w)" + re.escape(tidy(label)) + r"(?!\w)"
        if not any(re.search(pattern, tidy(part)) for part in parts):
            parts.append(label)

    include("subject")
    include("condition")
    # Una misura ellittica senza predicato autonomo richiede il nome della grandezza.
    if fact["value"] != "?" and fact["measure"] != "?":
        reading = re.escape(fact["value"]) + r"\s*" + re.escape(fact["measure"])
        if re.fullmatch(r"(?i:vale |misura |risulta )?" + reading + r"[.]?", tidy(statement)):
            include("quantity")
    return " \u2014 ".join(parts)


def check_atomic(run, preview, checks):
    from .artifacts import write_json
    seen = set()
    for item in preview["expected_concepts"]:
        key = item["id"]
        if (key in seen or not item["content"].strip() or not item["sources"]
                or type(item["importance"]) is not int or not 1 <= item["importance"] <= 5):
            checks.append(dict(id=key, severity="error", reason="ID ripetuto o concetto non valido"))
        seen.add(key)
    summary = {level:sum(x["severity"]==level for x in checks)
               for level in ("info","warning","error")}
    write_json(run/"atomic_checks.json",dict(projection=3,checks=checks,summary=summary))
    require(not summary["error"],"Errori strutturali nella proiezione atomica")


def export_atomic(result, paths=None, *, checks=None):
    quantities = defaultdict(set)
    if checks is not None:
        for concept in result["concepts"]:
            fact = concept["evidence"][0]["fact"]
            if fact["quantity"] != "?":
                quantities[tidy(concept["statement"])].add(tidy(fact["quantity"]))
    seen_text = defaultdict(list)
    items = []
    for i,c in enumerate(result["concepts"],1):
        refs = []
        for ref in c["references"]:
            script = ref["unit"]!="page"
            source = dict(type="audio" if script else "slides",
                          reference="reference_transcript.txt" if script else (paths[ref["source"]] if paths is not None else result["sources"][ref["source"]]["file"]))
            if not script:
                refs.extend(dict(source,page=n) for n in range(ref["start"],ref["end"]+1))
            else:
                refs.append(source)
        distinct = {tuple(sorted(v.items())):v for v in refs}
        refs = list(distinct.values())
        text = atomic_content(c)
        if checks is not None:
            # Segnalazione privata di copertura letterale, non giudizio semantico.
            context = tidy(c["context"])
            if len(quantities[tidy(c["statement"])]) > 1:
                checks.append(dict(id=f"concept_{i:03d}", catalog_id=c["id"],
                                   severity="warning", reason="Statement identico per grandezze diverse: verificare atomicità"))
            else:
                seen_text[tidy(text)].append((i,c["id"]))
            contexts = list(dict.fromkeys([context]+[tidy(e["context"]) for e in c["evidence"] if "context" in e]))
            uncovered = [label for label in contexts if label not in tidy(text)]
            if uncovered:
                checks.append(dict(id=f"concept_{i:03d}", catalog_id=c["id"],
                                   severity="info", contexts=uncovered, reason="Controllare autonomia e qualificatori nel catalogo originale"))
        items.append(dict(id=f"concept_{i:03d}", content=text,
                          importance=c["importance"],sources=refs))
    if checks is not None:
        for group in seen_text.values():
            if len(group)>1:
                for pos,original in group:
                    checks.append(dict(id=f"concept_{pos:03d}",catalog_id=original,
                                       severity="warning",reason="Contenuto ripetuto: verificare provenienza"))
    behavior = [dict(id=f"behavior_{i:03d}", description=b) for i,b in enumerate(result["expected"],1)]
    return dict(scenario_id=result["scenario"],reference_transcript="reference_transcript.txt"
                if result["transcript"] else None, expected_concepts=items, expected_behavior=behavior)


def weight(block):
    if block.error:
        return 0
    if block.pdf:
        return 14 * (block.last-block.first+1)
    return max(1, len(block.text)//160, len(re.findall(r"(?<!\w)\d+(?:[.,]\d+)?", block.text))
               - (block.last-block.first+1 if block.unit=="line" else 0),
               len(re.findall(r"[=;:!?]",block.text)))


DENSITY_LIMIT = 51
EXTRACTION_PER_POINT = 120
REVIEW_PER_POINT = 30


def adaptive(blocks, threshold=DENSITY_LIMIT, scripts=()):
    offsets = {}
    for script in scripts or ():
        limits = [0]
        for line in script["text"].splitlines(keepends=True):
            limits.append(limits[-1] + len(line))
        offsets[script["source"]] = limits
    for block in blocks:
        if block.unit == "line" and not block.error and block.first <= block.last and weight(block) > threshold:
            lines = block.text.splitlines(keepends=True)
            require(len(lines) == block.last-block.first+1)
            lo = 0
            load = 0
            for i, line in enumerate(lines):
                item = replace(block, first=block.first+i, last=block.first+i, text=line)
                density = weight(item)
                if density > threshold and block.source in offsets:
                    if i > lo:
                        yield replace(block, first=block.first+lo, last=block.first+i-1, text="".join(lines[lo:i]))
                    first = offsets[block.source][item.first-1]+1
                    text = line.removeprefix(str(item.first)+": ")
                    require(len(text)==offsets[block.source][item.first]-first+1)
                    yield from adaptive([replace(item,unit="character",first=first,last=first+len(text)-1,
                                                 text=text)],threshold)
                    lo, load = i+1, 0
                    continue
                if i > lo and (load+density) > threshold:
                    yield replace(block, first=block.first+lo, last=block.first+i-1, text="".join(lines[lo:i]))
                    lo, load = i, 0
                load += density
            if lo < len(lines):
                yield replace(block,first=block.first+lo,text="".join(lines[lo:]))
        elif block.first < block.last and weight(block) > threshold:
            yield from adaptive(halves(block),threshold)
        else:
            yield block


def forecast(blocks, *, behaviors=True):
    count = sum(not b.error for b in blocks)
    proxy = sum(weight(b) for b in blocks)
    metadata = sum(len(json.dumps(b.model_metadata(),ensure_ascii=False)) for b in blocks if not b.error)
    overhead = 2*len(RULE+INSTRUCTIONS) + len(AUDIT) + len(json.dumps(EXTRACT)) + len(json.dumps(REVIEW)) + 400
    incoming = round((metadata*2+count*overhead)/3 + EXTRACTION_PER_POINT*proxy + (1600 if behaviors else 0))
    outgoing = (EXTRACTION_PER_POINT+REVIEW_PER_POINT)*proxy + (500 if behaviors else 0)
    return dict(projected_input_tokens=incoming, projected_output_tokens=outgoing,
                projected_total_tokens=incoming+outgoing, excludes_visual_input=any(b.pdf for b in blocks))
