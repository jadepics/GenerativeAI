"""Accesso privato alla fase scientifica da GT preliminare già pubblicata."""
from dataclasses import replace
from email.utils import parsedate_to_datetime
from pathlib import Path
import math
import os
import time

from .artifacts import cache_lock, read_json
from .config import _read_env
from .gemini import GeminiProvider
from .gt_batches import Pause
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


def verify_preliminary(path, settings_gt, *, monitor, send=False, retention=False,
                       public_queries=(), **selection):
    """Solo query pubbliche approvate puntualmente, anche per gli approfondimenti."""
    if send is not True or retention is not True:
        raise PermissionError("Richiesti consenso agli invii e diritti di conservazione")
    root = settings_gt.data_root / "ground_truth"
    if path.resolve().parent.parent != (root/"runs").resolve() or monitor.root.resolve() != root.resolve():
        raise ValueError("Percorso GT o registro Gemini incompatibile")
    scenario = read_json(path)["value"]["scenario"]
    if isinstance(public_queries, str):
        raise ValueError("Specificare una raccolta di query")
    if monitor.scenario and monitor.scenario != scenario:
        raise ValueError("Registro Gemini di altro scenario")
    config = replace(settings_gt.gemini, max_tokens=settings_gt.gt_output_tokens)
    provider = ScientificSearch(ROOT, configuration(), scenario, send=send, retention=retention)
    provider.public_queries = frozenset(public_queries)
    with cache_lock(root/"execution"):
        return verify_science(path, gemini=GeminiProvider(replace(settings_gt, gemini=config)), config=config,
                              monitor=monitor, search=provider, **selection)
