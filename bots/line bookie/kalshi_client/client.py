r"""client.py - signed GET/POST/DELETE with retries + 429 backoff. Logs to line bookie\logs\kalshi\client.log
(status codes and paths only; never headers, keys or bodies with secrets)."""
import json
import os
import random
import time
from datetime import datetime
from pathlib import Path

import httpx

from . import auth
from . import confirm as _confirm

BASE = "https://api.elections.kalshi.com"
PREFIX = "/trade-api/v2"
def _kalshi_log_dir():
    return Path(os.environ["LB_KALSHI_LOG_DIR"]) if os.environ.get("LB_KALSHI_LOG_DIR") else Path(__file__).resolve().parents[1] / "logs" / "kalshi"
LOG_DIR = _kalshi_log_dir()


def log(msg, file="client.log"):
    d = _kalshi_log_dir()
    d.mkdir(parents=True, exist_ok=True)
    with (d / file).open("a", encoding="utf-8") as fh:
        fh.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n")


class KalshiError(Exception):
    pass


class KalshiOutcomeUnknown(KalshiError):
    """2026-11-13 retry idempotency: a WRITE whose outcome is unknown (network error / timeout / 5xx).
    The order may have landed. Callers must reconcile (resting orders, fills, positions by client_order_id)
    before any resend. orders.place_agent does this; never blind-resend on this error."""
    pass


class ConfirmationRequired(KalshiError):
    """Public build: a money-moving write had no matching per-ticket user confirmation. Raised BEFORE any network
    call, so nothing was sent (this is never an "outcome unknown")."""
    pass


def _gate(method, path, body):
    """Public per-ticket confirmation gate (kalshi_client/confirm.py). Nothing is sent without it."""
    try:
        return _confirm.check_write(method, path, body)
    except _confirm.ConfirmationRequired as e:
        log(f"{method} {path} refused: no user confirmation (public gate)")
        raise ConfirmationRequired(str(e)) from None


def _why(r):
    """Kalshi's own error text (code: message) so receipts carry the exact reason."""
    try:
        e = r.json().get("error") or {}
        return ": ".join(x for x in (e.get("code"), e.get("message"), e.get("details")) if x) or r.text[:200]
    except ValueError:
        return r.text[:200]


BACKOFF_BASE = 1.0      # seconds; 2026-10-27: exponential with full jitter on 429/5xx (was linear 1s, 2s)
BACKOFF_CAP = 20.0


def _backoff(i, retry_after=0.0, rnd=random.random):
    """Wait before retry i (0-based): max(Retry-After, full-jitter exponential up to BACKOFF_CAP)."""
    exp = min(BACKOFF_CAP, BACKOFF_BASE * (2 ** i))
    return max(float(retry_after or 0), exp * (0.5 + 0.5 * rnd()))


_PUBLIC_GET = ("/markets", "/events", "/series", "/exchange", "/multivariate_event_collections", "/historical")


def _keys_ready():
    st = auth.status()
    return bool(st.get("key_id") and st.get("private_key"))


def _req(method, path, params=None, body=None, tries=3, signed=True, write=False, _gated=False):
    """write=True (POST/PUT/DELETE): 429 is retried (Kalshi did not act on it); 5xx and network errors are NOT,
    because the order may have gone through - the caller reads resting/positions before resending.
    Public build: every POST/PUT/DELETE passes the per-ticket confirmation gate first (_gated=True only when the
    caller already ran it on the same write, e.g. _v2_order). The gate runs before any network call."""
    if str(method).upper() != "GET" and not _gated:
        _gate(method, path, body)
    if signed and not _keys_ready():
        if str(method).upper() == "GET" and str(path).startswith(_PUBLIC_GET):
            signed = False           # public market data works without keys (read-only; no account data)
        else:
            raise KalshiError(f"{method} {path}: Kalshi keys missing (set KALSHI_API_KEY_ID and KALSHI_PRIVATE_KEY_PATH in bots/.env)")
    full = PREFIX + path
    data = json.dumps(body) if body is not None else None
    last = None
    for i in range(tries):
        try:
            h = auth.headers(method, full) if signed else {}
            r = httpx.request(method, BASE + full, params=params, content=data, headers=h, timeout=15)
        except httpx.HTTPError as e:
            log(f"{method} {path} net error {type(e).__name__}")
            last = f"network error {type(e).__name__}"
            if write:
                raise KalshiOutcomeUnknown(f"{method} {path} -> {last} (outcome unknown: read resting/positions before resending)")
            time.sleep(_backoff(i)); continue
        if r.status_code == 429 or (r.status_code >= 500 and not write):
            last = f"HTTP {r.status_code}" + (" rate limited" if r.status_code == 429 else "")
            try:
                wait = float(r.headers.get("Retry-After") or 0)
            except ValueError:
                wait = 0
            w = _backoff(i, wait)
            log(f"{method} {path} -> {r.status_code}, retry in {w:.1f}s")
            if i < tries - 1:
                time.sleep(w)
            continue
        if r.status_code in (200, 201, 204):
            return r.json() if r.content else {}
        why = _why(r)
        log(f"{method} {path} -> {r.status_code}: {why[:160]}")
        if write and r.status_code >= 500:                   # 2026-11-13: a 5xx on a write may still have landed
            raise KalshiOutcomeUnknown(f"{method} {path} -> HTTP {r.status_code}: {why} (outcome unknown: read resting/positions before resending)")
        raise KalshiError(f"{method} {path} -> HTTP {r.status_code}: {why}")
    raise KalshiError(f"{method} {path} failed after {tries} tries ({last})")


_ECHO = {}
_ECHO_LOADED = False


def _cents(v):
    try:
        return int(round(float(v) * 100))
    except (TypeError, ValueError):
        return None


def _count(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return int(f) if abs(f - round(f)) < 1e-9 else f


def _load_echo():
    """What we sent (order_echo) plus agent_exec sends. Last write wins."""
    global _ECHO_LOADED
    if _ECHO_LOADED:
        return
    _ECHO_LOADED = True
    for name in ("order_echo.jsonl", "agent_exec.jsonl"):
        try:
            lines = (LOG_DIR / name).read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for ln in lines:
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            oid, side = r.get("order_id"), r.get("side")
            if oid and side in ("yes", "no"):
                _ECHO[oid] = {"side": side, "action": r.get("action") or "buy",
                              "price_cents": r.get("price_cents", r.get("max_price_cents")),
                              "ticker": r.get("ticker")}


def remember_order(oid, side, action, price_cents, ticker=None):
    """Record the side we sent. Kalshi's GET echoes a NO buy as sell/yes."""
    if not oid or side not in ("yes", "no"):
        return
    row = {"order_id": oid, "side": side, "action": action or "buy", "price_cents": price_cents, "ticker": ticker}
    _ECHO[oid] = row
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with (LOG_DIR / "order_echo.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
    except OSError as e:                                     # 2026-11-13: logged, not silent (order path)
        log(f"order_echo write failed for {oid}: {type(e).__name__}: {e}")


def normalize_order(o):
    """2026-10-27 field fix vs AGENT_INTERFACE amend/exposure.
    GET dropped yes_price/no_price/remaining_count (now yes_price_dollars / remaining_count_fp).
    A NO buy came back side=yes action=sell, so amend filled the wrong side and a null price.
    Echo (what we sent) wins. Else a non-buy legacy pair becomes buy + outcome_side."""
    if not isinstance(o, dict):
        return o
    o = dict(o)
    if o.get("yes_price") is None and o.get("yes_price_dollars") not in (None, ""):
        o["yes_price"] = _cents(o["yes_price_dollars"])
    if o.get("no_price") is None and o.get("no_price_dollars") not in (None, ""):
        o["no_price"] = _cents(o["no_price_dollars"])
    if o.get("remaining_count") is None and o.get("remaining_count_fp") not in (None, ""):
        o["remaining_count"] = _count(o["remaining_count_fp"])
    if o.get("fill_count") is None and o.get("fill_count_fp") not in (None, ""):
        o["fill_count"] = _count(o["fill_count_fp"])
    _load_echo()
    echo = _ECHO.get(o.get("order_id"))
    oc = o.get("outcome_side")
    if echo and echo.get("side") in ("yes", "no"):
        o["side"] = echo["side"]
        o["action"] = echo.get("action") or "buy"
        pc = echo.get("price_cents")
        if pc is not None and o.get(f"{o['side']}_price") is None:
            o[f"{o['side']}_price"] = int(pc)
            other = "no" if o["side"] == "yes" else "yes"
            if o.get(f"{other}_price") is None:
                o[f"{other}_price"] = 100 - int(pc)
    elif oc in ("yes", "no") and not (o.get("action") == "buy" and o.get("side") == oc):
        o["side"] = oc
        o["action"] = "buy"
    return o


def _normalize_get(path, r):
    if not isinstance(r, dict) or not str(path).startswith("/portfolio/orders"):
        return r
    if isinstance(r.get("order"), dict):
        r = dict(r, order=normalize_order(r["order"]))
    if isinstance(r.get("orders"), list):
        r = dict(r, orders=[normalize_order(x) if isinstance(x, dict) else x for x in r["orders"]])
    return r


def get(path, params=None, signed=True):
    return _normalize_get(path, _req("GET", path, params=params, signed=signed))


def _v2_order(body):
    """2026-10-27: legacy POST /portfolio/orders is 410 -> translate to V2 /portfolio/events/orders (YES-book bid/ask)."""
    side = body.get("side"); act = body.get("action", "buy"); n = body.get("count")
    pc = body.get(f"{side}_price")
    if pc is None and body.get(f"{side}_price_dollars") is not None:
        pc = round(float(body[f"{side}_price_dollars"]) * 100)
    pc = int(pc); yes_c = pc if side == "yes" else 100 - pc
    book = "bid" if (side == "yes") == (act == "buy") else "ask"
    v2 = {"ticker": body["ticker"], "side": book, "count": str(n), "price": f"{yes_c/100:.4f}",
          "time_in_force": body.get("time_in_force") or "good_till_canceled", "self_trade_prevention_type": "taker_at_cross",
          "client_order_id": body.get("client_order_id") or ""}
    if body.get("expiration_ts"):
        v2["expiration_time"] = int(body["expiration_ts"])
    _gate("POST", "/portfolio/orders", body)                 # public gate on the V1 shape (ticker/side/price/count)
    r = _req("POST", "/portfolio/events/orders", body=v2, tries=4, write=True, _gated=True) or {}
    rem = float(r.get("remaining_count") or 0); fill = float(r.get("fill_count") or 0)
    st = "executed" if rem == 0 and fill > 0 else ("resting" if rem > 0 else "canceled")
    out = {"order": {"order_id": r.get("order_id"), "client_order_id": r.get("client_order_id"), "ticker": body["ticker"],
                     "side": side, "action": act, "status": st, "fill_count": fill, "remaining_count": rem,
                     f"{side}_price": pc, "average_fill_price": r.get("average_fill_price")}, "v2": r}
    remember_order(out["order"].get("order_id"), side, act, pc, body.get("ticker"))
    return out


def post(path, body):
    if path == "/portfolio/orders" and isinstance(body, dict) and body.get("ticker"):
        return _v2_order(body)
    import re as _re
    m = _re.fullmatch(r"/portfolio/orders/([^/]+)/(amend|decrease)", path)
    if m:                                                    # 2026-10-27: V1 amend/decrease are 410 -> V2
        oid, kind = m.groups(); b = dict(body or {})
        if kind == "amend":
            sd = b.get("side"); act = b.get("action", "buy"); pc = int(b.get(f"{sd}_price"))
            b = {"ticker": b["ticker"], "side": "bid" if (sd == "yes") == (act == "buy") else "ask",
                 "price": f"{(pc if sd == 'yes' else 100 - pc)/100:.4f}", "count": str(b["count"])}
        else:
            b = {k: str(v) for k, v in b.items()}
        return _req("POST", f"/portfolio/events/orders/{oid}/{kind}", body=b, params={"market_ticker": _order_ticker(oid)}, tries=4, write=True)
    return _req("POST", path, body=body, tries=4, write=True)   # only 429 is retried (not acted on)


def put(path, body):
    return _req("PUT", path, body=body, tries=4, write=True)    # only 429 is retried


def _order_ticker(oid):
    return ((_req("GET", f"/portfolio/orders/{oid}") or {}).get("order") or {}).get("ticker")


def delete(path):
    import re as _re
    m = _re.fullmatch(r"/portfolio/orders/([^/]+)", path)
    if m:                                                    # 2026-10-27: V1 cancel is 410 -> V2 (auto-route by ticker)
        oid = m.group(1)
        return _req("DELETE", f"/portfolio/events/orders/{oid}", params={"market_ticker": _order_ticker(oid)}, tries=4, write=True)
    return _req("DELETE", path, tries=4, write=True)
