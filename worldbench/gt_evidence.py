"""Confine di persistenza per i contenuti di ricerca."""
import re
import unicodedata
from urllib.parse import urlsplit

from .gt_protocol import digest, require
from .artifacts import sha256_bytes

POLICY = "selective-1"


def fragments(result):
    for hit in result["results"]:
        yield hit["text"]
        for field in ("text","snippet","highlights","summary","content","description"):
            value = hit["metadata"].get(field)
            if isinstance(value, str):
                yield value
            elif isinstance(value,list):
                yield from (x for x in value if isinstance(x,str))


def normalized(value):
    return " ".join(re.findall(r"\w+", unicodedata.normalize("NFKC",value).casefold()))


def guard_reply(reply, sources):
    """Rifiuta copie prima della scrittura anche in campi diversi."""
    def strings(value):
        if isinstance(value, dict):
            for item in value.values():
                yield from strings(item)
        elif isinstance(value, list):
            for item in value:
                yield from strings(item)
        elif isinstance(value,str):
            yield value

    combined = " ".join(normalized(x) for x in strings(reply))
    for source in sources:
        raw = normalized(source)
        if len(raw) >= 8:
            require(raw not in combined, "Riproduzione della fonte")
        words = raw.split()
        for i in range(len(words)-7):
            require(" ".join(words[i:i+8]) not in combined, "Estratto esteso della fonte")
        if len(raw) >= 48:
            require(not any(combined[i:i+48] in raw for i in range(len(combined)-47)),
                    "Riproduzione testuale estesa")


def bibliography(result):
    """Lista positiva: mai copiare il dizionario del provider in blocco."""
    rows = []
    for item in result["results"]:
        text = item["text"].strip()
        metadata = dict(characters=len(text), sha256=sha256_bytes(item["text"].encode("utf-8")))
        for key in ("datePublished","dateLastCrawled","dateModified","publishedDate","date","year"):
            value = item["metadata"].get(key)
            if type(value) is int and 0 < value <= 9999:
                metadata[key] = value
            elif isinstance(value,str) and re.fullmatch(r"[0-9T:Z.+ /-]{4,40}",value):
                metadata[key] = value
        url = item["url"].split("#")[0]
        try:
            link = urlsplit(url)
            if link.scheme not in ("https","http") or not link.hostname or link.username is not None:
                url = ""
        except ValueError:
            url = ""
        title = item["title"]
        # Un provider può collocare frammenti anche in un titolo o nel link al testo.
        for name, field in (("url", url), ("title", title)):
            try:
                guard_reply(field, fragments(dict(results=[item])))
            except ValueError:
                if name == "url":
                    url = ""
                else:
                    title = ""
        rows.append(dict(url=url,title=title,metadata=metadata))
    return dict(policy=POLICY, results=rows)


def validate_bibliography(value):
    require(value["policy"] == POLICY and isinstance(value["results"],list))
    for item in value["results"]:
        require(item.keys() == {"url","title","metadata"})
        require(isinstance(item["url"],str) and isinstance(item["title"],str))
        require(type(item["metadata"]["characters"]) is int)
        require(re.fullmatch("[0-9a-f]{64}",item["metadata"]["sha256"]) is not None)


def hits_for(summary, acquired, evidence):
    hits = []
    for item in summary["results"]:
        if not item["url"] or not item["metadata"]["characters"]:
            hits.append(dict(result=item, decision="rejected", reason="URL o testo indisponibile"))
            continue
        identity = dict(policy=POLICY,url=item["url"],sha256=item["metadata"]["sha256"])
        key = digest(identity)
        evidence.setdefault(key,dict(identity=identity,acquired=acquired,title=item["title"],
                                     metadata=item["metadata"]))
        hits.append(dict(id=key,title=item["title"],metadata=item["metadata"]))
    return hits
