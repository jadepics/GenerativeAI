"""Accesso privato alla fase scientifica da GT preliminare già pubblicata."""
from dataclasses import replace
from email.utils import parsedate_to_datetime
from pathlib import Path
import math
import re
import os
import time

from .artifacts import cache_lock, read_json, new_directory
from .config import _read_env
from .gemini import GeminiProvider
from .gt_batches import Pause, Monitor, Limits
from .gt_budget import plan, usage
from .gt_science import ForecastReady, STAGES, VERSION
from .gt_protocol import digest
from .gt_science import verify_science
from .langsearch import LangSearch, settings

ENV = Path(__file__).with_name(".env")
ROOT = ENV.parent / "results" / "langsearch"


def configuration(path=ENV):
    local = _read_env(path)
    cfg = settings(path)
    for name, default in dict(COUNT="5", MODE="text", LENGTH="3000", RPS="1",
                              SCENARIO_REQUESTS="0", SCENARIO_TOKENS="0").items():
        key = "LANGSEARCH_"+name
        cfg[name] = os.environ.get(key, local.get(key, default))
    for name in ("REQUESTS", "TOKENS", "SCENARIO_REQUESTS", "SCENARIO_TOKENS"):
        if int(cfg[name]) < 0:
            raise ValueError("Tetto negativo")
    return cfg


def delay(value):
    if not value:
        return 0
    try:
        seconds = float(value)
        if math.isfinite(seconds) and seconds >= 0:
            return seconds
    except (ValueError, TypeError):
        try:
            return max(0, parsedate_to_datetime(value).timestamp()-time.time())
        except (ValueError, TypeError, OverflowError, AttributeError):
            pass
    raise Pause("Retry-After non interpretabile")


class ScientificSearch(LangSearch):
    def __init__(self, root, cfg, scenario, *, send=False, retention=False):
        super().__init__(root/"production", cfg, send=send, retention=retention)
        if not isinstance(scenario, str) or not scenario.strip():
            raise ValueError("Scenario mancante")
        self.scenario = digest(scenario)
        self.transient = False
        self.to_gemini = False

    def attempt(self, query):
        # search mantiene il lock durante le attese per serializzare i tentativi.
        prior = max(self.folder.glob("*/start.json"), default=None)
        if prior and (prior.parent/"end.json").exists():
            last = read_json(prior.parent/"end.json")
            if last["retry_after"]:
                try:
                    wait = float(last["retry_after"]) + read_json(prior)["epoch"] + last["seconds"] - time.time()
                    if not math.isfinite(wait):
                        raise Pause("Intervallo provider non valido")
                except ValueError:
                    wait = delay(last["retry_after"])
                if wait > 120:
                    raise Pause("Retry-After ancora attivo")
                if wait > 0:
                    time.sleep(wait)
        for retry in range(3):
            try:
                result = super().attempt(query)
            except RuntimeError as exc:
                raise Pause(str(exc)) from exc
            error = result["error"]
            if not error:
                return result
            if error in ("auth", "forbidden"):
                raise PermissionError("Accesso LangSearch negato")
            if retry == 2 or error not in ("network", "timeout", "temporary", "rate"):
                raise Pause("LangSearch: " + error)
            last = max(self.folder.glob("*/end.json"))
            wait = max(30 * (retry+1), delay(read_json(last)["retry_after"]))
            if wait > 120:
                raise Pause("Attesa provider superiore a 120 secondi")
            time.sleep(wait)


def scientific_id(path, root):
    if path.is_symlink() or path.parent.is_symlink() or path.resolve().parent.parent != (root/"runs").resolve() or path.name != "complete.json":
        raise ValueError("Percorso GT incompatibile")
    record = read_json(path)
    if digest(record) != (path.parent/"sha256").read_text():
        raise ValueError("GT danneggiata")
    if record["value"]["scientific_check"] != "not_performed":
        raise ValueError("Occorre una GT preliminare")
    scenario = record["value"]["scenario"]
    if not isinstance(scenario, str) or not scenario.strip() or Path(scenario).name != scenario:
        raise ValueError("Scenario non valido")
    # Le identità dell'estrazione sono SHA256, quelle scientifiche usano l'ID dichiarato.
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}",scenario) or re.fullmatch(r"[a-fA-F0-9]{64}",scenario):
        raise ValueError("Identità riservata o non valida")
    return scenario


def science_budget(path, settings_gt, limits, *, approve=None, ceilings=None, retention=False, transient=False, to_gemini=False,
                   public_queries=(), **selection):
    """Simula il percorso in sola cache fino alla prima chiamata mancante."""
    selection.update(transient=transient,to_gemini=to_gemini)
    root = settings_gt.data_root / "ground_truth"
    scenario = scientific_id(path,root)
    with cache_lock(root/"execution"):
        preview = dict(requests=0, largest=0, stage="completed")
        try:
            _run(path,settings_gt,None,scenario,False,retention,public_queries,selection,preview)
        except ForecastReady:
            pass
        except (Pause,PermissionError) as exc:
            preview.update(stage="blocked", reason=str(exc))
        # Il totale token effettivo è ignoto: preventivare solo la prenotazione corrente.
        work = dict(preview, input_tokens=math.ceil(preview.get("input_bytes",0)/3),
                    output_tokens=0, visual_uncalibrated=False,
                    original=digest(read_json(path)), version=VERSION)
        if approve:
            if not preview["requests"]:
                raise ValueError("Nessuna nuova prenotazione Gemini da autorizzare")
            if ceilings is None or ceilings["tokens"] < usage(root,scenario)["tokens"]+work["largest"]:
                raise ValueError("Tetti espliciti insufficienti per il prossimo invio")
        result = plan(root,scenario,work,limits,"1.25",approve,ceilings)
        result["forecast_complete"] = False
        result["forecast_within_grant"] = None
        result["next_fits"] = bool(work["requests"]) and all(
            min(result["grant_left"][key],result["general_left"][key]) >= needed
            for key,needed in (("requests",1),("tokens",work["largest"])))
        result["estimate_note"] = "Input stimato a 3 byte/token. Output ignoto escluso, riservato al limite massimo."
        result["scope"] = "Solo prossima prenotazione Gemini, esclusi output effettivi e fasi successive"
        return result


def verify_preliminary(path, settings_gt, *, monitor, send=False, retention=False, transient=False, to_gemini=False,
                       public_queries=(), **selection):
    """Solo query pubbliche approvate puntualmente, anche per gli approfondimenti."""
    selection.update(transient=transient,to_gemini=to_gemini)
    if send is not True:
        raise PermissionError("Invio non autorizzato")
    root = settings_gt.data_root / "ground_truth"
    if path.resolve().parent.parent != (root/"runs").resolve() or monitor.root.resolve() != root.resolve():
        raise ValueError("Percorso GT o registro Gemini incompatibile")
    scenario = scientific_id(path,root)
    if type(monitor) is not Monitor or monitor.scenario != scenario or type(monitor.limits) is not Limits:
        raise PermissionError("Monitor scientifico identificato obbligatorio")
    with cache_lock(root/"execution"):
        # Non fidarsi di grant o callback passati dal chiamante.
        state = plan(root,scenario,dict(requests=0,input_tokens=0,output_tokens=0,
                     largest=0,visual_uncalibrated=False),monitor.limits,"1.25")
        grant = state["grant"]
        if not grant or grant["proposal"]["work"].get("original") != digest(read_json(path)):
            raise PermissionError("Permesso scientifico mancante o di altra versione")
        if any(getattr(monitor.limits,key) > grant["proposal"]["limits"][key]
               for key in ("requests","tokens","rpm")):
            raise PermissionError("Tetti generali superiori al consenso")
        if grant["proposal"]["scenario"] != scenario:
            raise PermissionError("Permesso di altro scenario")
        meter = Monitor(root,new_directory(root/"science"/"monitor"),monitor.limits)
        meter.scenario, meter.grant = scenario, grant
        status = "suspended"
        try:
            result = _run(path,settings_gt,meter,scenario,send,retention,public_queries,selection,None)
            status = "paused" if result.name == "checkpoint.json" else "completed"
            return result
        finally:
            meter.report(science_status=status)


def _run(path, settings_gt, monitor, scenario, send, retention, public_queries, selection, preview):
    root = settings_gt.data_root / "ground_truth"
    if isinstance(public_queries, str):
        raise ValueError("Specificare una raccolta di query")

    config = replace(settings_gt.gemini, max_tokens=max(settings_gt.gt_output_tokens, 32768))
    provider = ScientificSearch(ROOT, configuration(), scenario, send=send, retention=retention)
    provider.transient = selection.pop("transient") is True
    provider.to_gemini = selection.pop("to_gemini") is True
    provider.public_queries = frozenset(public_queries)
    return verify_science(path, gemini=GeminiProvider(replace(settings_gt, gemini=config)), config=config,
                          monitor=monitor if monitor is not None else object(), search=provider,
                          preview=preview, **selection)
