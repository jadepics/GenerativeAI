"""Private experimental REST client."""
import json
import os
import time
import http.client
from urllib.parse import urlsplit

from .config import _read_env
from .artifacts import cache_lock, new_directory, write_json, read_json, utc_now
from .gt_protocol import digest, publish, recover


def settings(path):
    values = _read_env(path)
    return {k: os.getenv("LANGSEARCH_"+k, values.get("LANGSEARCH_"+k, v))
            for k,v in dict(API_KEY="", TIMEOUT="20", COUNT="1", MODE="snippet",
                            LENGTH="1000", RPS="1", TPM="1000000", REQUESTS="0",
                            TOKENS="0", RESERVE="20000").items()}


def parse(body):
    if body.get("error") or str(body.get("code",200)) not in ("0","200"):
        raise ValueError()
    hits = body["data"]["webPages"]["value"]
    if not isinstance(hits,list):
        raise ValueError()
    results = []
    for hit in hits:
        if not isinstance(hit,dict) or urlsplit(hit["url"]).scheme not in ("http","https"):
            raise ValueError()
        for field in ("name","snippet","text"):
            if not isinstance(hit.get(field,""),str):
                raise ValueError()
        parts = hit.get("highlights",[])
        if not isinstance(parts,list) or not all(isinstance(p,str) for p in parts):
            raise ValueError()
        results.append(dict(url=hit["url"], title=hit.get("name",""),
                            text=hit.get("text") or "\n".join(parts) or hit.get("snippet",""),
                            metadata=hit))
    return dict(error="", results=results)


class LangSearch:
    def __init__(self, folder, cfg, *, send=False, retention=False, experimental=False):
        self.folder, self.cfg = folder, cfg
        self.send, self.retention = send, retention
        self.experimental = experimental
        count, length = int(cfg["COUNT"]), int(cfg["LENGTH"])
        mode = cfg["MODE"]
        if mode not in ("snippet","text","highlights","both") or not 1 <= count <= 50 or length <= 0:
            raise ValueError("Parametri ricerca")
        if not 0 < float(cfg["TIMEOUT"]) < float("inf") or not 0 < int(cfg["RPS"]) <= 5:
            raise ValueError("Timeout o frequenza")
        if not 0 < int(cfg["TPM"]) <= 1000000 or int(cfg["RESERVE"]) <= 0:
            raise ValueError("TPM o riserva")
        contents = {}
        if mode in ("text","both"):
            contents["text"] = dict(maxCharacters=length)
        if mode in ("highlights","both"):
            contents["highlights"] = True
        self.identity = dict(provider="langsearch-v1", count=count, contents=contents)

    def search(self, query, *, retry_after_attempts=0):
        if not self.send or not (self.retention or self.experimental or getattr(self,"transient",False) is True):
            raise PermissionError("Invio e conservazione richiedono consenso")
        if not isinstance(query,str) or not query.strip():
            raise ValueError("Query")
        with cache_lock(self.folder.parent/"dispatch"), cache_lock(self.folder):
            if self.experimental:
                records = sorted(self.folder.glob("*/start.json"))
                if len(records) != retry_after_attempts:
                    raise RuntimeError("Registro cambiato")
                if records:
                    prior = records[-1].parent/"end.json"
                    if self.cfg.get("PROBE") == "binary":
                        if len(records) != 2 or not prior.exists() or read_json(prior).get("error") != "":
                            raise RuntimeError("Serve una connessione riuscita al secondo tentativo")
                    elif not prior.exists() or read_json(prior).get("error") != "network":
                        raise RuntimeError("Ultimo tentativo senza errore di rete")
            return self.attempt(query)

    def attempt(self, query):
        cfg = self.cfg
        key = cfg["API_KEY"].strip()
        if not key:
            raise ValueError("Configurazione mancante")
        params = dict(query=query, count=self.identity["count"])
        if self.identity["contents"]:
            params["contents"] = self.identity["contents"]
        records = sorted(self.folder.glob("*/start.json"))
        if hasattr(self, "scenario"):
            records = sorted(self.folder.parent.glob("*/*/start.json"), key=lambda p:p.parent.name)
        used = 0
        scoped = []
        minute = 0
        for path in records:
            start = read_json(path)
            end = path.parent/"end.json"
            if not end.exists() and path.parent.parent == self.folder and not hasattr(self, "scenario"):
                raise RuntimeError("Tentativo interrotto")
            result = read_json(end) if end.exists() else dict(total=None, error="interrupted", retry_after=None)
            charge = result["total"] if result["total"] is not None else start["reserve"]
            used += charge
            if start.get("scenario") is not None and start.get("scenario") == getattr(self,"scenario",None):
                scoped.append(charge)
            if time.time()-start["epoch"] < 60:
                minute += charge
            if path.parent.parent == self.folder and not hasattr(self,"scenario") and (result["error"] in ("quota","rate","rate_or_quota") or result["retry_after"]):
                raise RuntimeError("Sospensione provider")
        reserve = int(cfg["RESERVE"])
        if hasattr(self,"scenario"):
            if len(scoped) >= int(cfg["SCENARIO_REQUESTS"]) or sum(scoped)+reserve > int(cfg["SCENARIO_TOKENS"]):
                raise RuntimeError("Budget scenario insufficiente")
        if len(records) >= int(cfg["REQUESTS"]) or used + reserve > int(cfg["TOKENS"]) or reserve > int(cfg["TPM"]):
            raise RuntimeError("Budget insufficiente")
        wait = 0
        if records:
            last = read_json(records[-1])
            wait = max(0,last["epoch"] + 1/int(cfg["RPS"]) - time.time())
            if minute + reserve > int(cfg["TPM"]):
                wait = max(wait,60-(time.time()-last["epoch"]))
            if wait > 120 and hasattr(self,"scenario"):
                raise RuntimeError("Attesa eccessiva")
            if wait:
                time.sleep(wait)
        folder = new_directory(self.folder)
        write_json(folder/"start.json",dict(epoch=time.time(),utc=utc_now(),params=params,reserve=reserve,scenario=getattr(self,"scenario",None)))
        row = dict(id=folder.name, http=None, error="network", total=None, input=None, output=None,
                   provider_id=None, retry_after=None, wait=wait, count=None, cache=False)
        started = time.monotonic()
        try:
            conn = http.client.HTTPSConnection("api.langsearch.com",timeout=float(cfg["TIMEOUT"]))
            try:
                conn.request("POST","/v1/web-search",json.dumps(params).encode(),
                             {"Authorization":"Bearer "+key,"Content-Type":"application/json"})
                response = conn.getresponse()
                status = row["http"] = response.status
                row["retry_after"] = response.getheader("Retry-After")
                raw = response.read()
                if len(key) >= 8 and (key.encode() in raw or key in (row["retry_after"] or "")):
                    row["retry_after"] = None
                    row["error"] = "unsafe"
                    raise ValueError("Risposta non sicura")
            finally:
                conn.close()
            row["seconds"] = time.monotonic()-started
            if status != 200:
                row["error"] = {400:"invalid",401:"auth",403:"forbidden",429:"rate_or_quota",
                                402:"quota",408:"timeout"}.get(status,"temporary" if status>=500 else "http")
                try:
                    failure = json.loads(raw)
                    row["provider_id"] = failure.get("log_id")
                    row["code"] = failure.get("code")
                    message = str(failure.get("message","")).lower()
                    if status == 429:
                        if "daily" in message or "tpd" in message:
                            row["error"] = "quota"
                        elif "per minute" in message or "per second" in message:
                            row["error"] = "rate"
                except (ValueError, AttributeError):
                    pass
            else:
                row["error"] = "json"
                body = json.loads(raw)
                row["error"] = "structure"
                usage = body.get("usage") or {}
                row["provider_id"] = body.get("log_id", body.get("request_id"))
                for name in ("input","output","total"):
                    n = usage.get(name+"_tokens")
                    if type(n) is int and n >= 0:
                        row[name] = n
                if row["total"] is None and None not in (row["input"],row["output"]):
                    row["total"] = row["input"] + row["output"]
                data = parse(body)
                row["count"] = len(data["results"])
                row["empty_text"] = sum(not h["text"].strip() for h in data["results"])
                row["error"] = ""
                return data
        except TimeoutError:
            row["error"] = "timeout"
        except (OSError,http.client.HTTPException,ValueError,KeyError,TypeError,AttributeError):
            pass
        finally:
            row.setdefault("seconds", time.monotonic()-started)
            row["usage_present"] = row["total"] is not None
            if not self.experimental:
                # Campi del servizio non fidati: mai salvare stringhe arbitrarie.
                import re
                value = row["provider_id"]
                if not isinstance(value,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,120}",value):
                    row["provider_id"] = None
                if not str(row.get("code","")).isdigit():
                    row.pop("code",None)
                hint = row["retry_after"]
                if hint and not (re.fullmatch(r"[0-9.]+",hint) or re.fullmatch(
                        r"[A-Za-z]{3}, [0-9]{2} [A-Za-z]{3} [0-9]{4} [0-9:]{8} GMT", hint)):
                    row["retry_after"] = "invalid"
            if self.experimental:
                row["provider_id"] = None
                row.pop("code", None)
                row["policy"] = "metrics_only"
            write_json(folder/"end.json",row)
        return dict(error=row["error"],results=[])
