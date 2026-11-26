r"""funding.py - one Kalshi balance for every market (2026-10-28).

Kalshi API orders only spend cash on the market's exchange index (engine 0-3); the website moves cash
automatically, the API does not. Before each real order: read the market's exchange_index
(GET /markets/{ticker}), read per-engine balances (GET /portfolio/balance -> balance_breakdown), and if the
target engine is short of cost + fees + buffer, move just the shortfall from the engine(s) holding cash with
POST /portfolio/intra_exchange_instance_transfer (event_contract -> event_contract, amount in centicents).
Every transfer (and every dry-run would-be transfer) is logged to logs\kalshi\transfers.jsonl.
dry=True never moves money: it returns the plan only."""
import json
import math
import os
import time
import uuid
from datetime import datetime

from . import client

BUFFER_CENTS = int(os.environ.get("LB_FUND_BUFFER_CENTS", "5"))
FEE_RATE = 0.07                       # Kalshi taker fee: ceil(0.07 * C * P * (1-P)) dollars; makers pay less


def _log(row):
    client.LOG_DIR.mkdir(parents=True, exist_ok=True)
    row["ts"] = datetime.now().isoformat(timespec="seconds")
    with (client.LOG_DIR / "transfers.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, default=str) + "\n")


def fee_cents(price_cents, count):
    p = int(price_cents) / 100
    return math.ceil(FEE_RATE * int(count) * p * (1 - p) * 100)


def need_cents(price_cents, count):
    """cost + worst-case taker fee + buffer, in cents."""
    return int(price_cents) * int(count) + fee_cents(price_cents, count) + BUFFER_CENTS


MARKET_LOOKUP_TRIES = 5
MARKET_LOOKUP_TOTAL_S = 10.0
# sleeps after each 404 except the last: 2+2+3+3 = 10s, 5 tries
_MARKET_LOOKUP_SLEEPS = (2.0, 2.0, 3.0, 3.0)


def market_not_found(err):
    """True when GET /markets/{ticker} missed (fresh combo tickers often 404 briefly)."""
    s = str(err).lower()
    return "404" in s or "not_found" in s or "not found" in s


def market_engine(ticker, tries=MARKET_LOOKUP_TRIES, sleeps=_MARKET_LOOKUP_SLEEPS):
    """GET /markets/{ticker} for exchange_index.

    A brand-new combo ticker can 404 for a few seconds after create/RFQ. Retry
    with a short backoff (default 5 tries over ~10s) instead of failing immediately.
    Non-404 errors still raise on the first try.
    """
    last = None
    n = max(1, int(tries))
    for i in range(n):
        try:
            m = client._req("GET", f"/markets/{ticker}") or {}
            m = m.get("market", m)
            ei = m.get("exchange_index")
            if ei is None:
                raise client.KalshiError(f"market {ticker} has no exchange_index")
            return int(ei)
        except client.KalshiError as e:
            last = e
            if (not market_not_found(e)) or i >= n - 1:
                raise
            delay = sleeps[i] if i < len(sleeps) else (sleeps[-1] if sleeps else 2.0)
            time.sleep(delay)
    raise last


def engine_balances():
    """{engine: cents} from a live (uncached) balance read."""
    d = client._req("GET", "/portfolio/balance") or {}
    out = {}
    for b in d.get("balance_breakdown") or []:
        out[int(b["exchange_index"])] = int(round(float(b.get("balance") or 0) * 100, 4))   # dollars string -> cents (floor below)
    if not out:
        out[0] = int(d.get("balance") or 0)
    return {k: int(v) for k, v in out.items()}


def plan(engine, need, bal):
    """Moves [(src, cents)] covering need on engine, richest source first. None if total cash is short."""
    short = need - bal.get(engine, 0)
    if short <= 0:
        return []
    moves = []
    for src, c in sorted(((k, v) for k, v in bal.items() if k != engine and v > 0), key=lambda x: -x[1]):
        take = min(c, short)
        moves.append((src, take)); short -= take
        if short <= 0:
            return moves
    return None


def _balances_or_fail(ticker, need, dry, ref, pending_err=None):
    """Live balance read used by both the normal and market-pending paths. Real cash check stays intact."""
    try:
        bal = engine_balances()
    except client.KalshiError as e:
        r = {"ok": False, "ticker": ticker, "reason": f"funding check failed: {e}"}
        if pending_err is not None:
            r["market_pending"] = True
            r["market_error"] = str(pending_err)
        _log(dict(r, ref=ref, dry_run=dry)); return None, r
    return bal, None


def ensure_funds(ticker, price_cents, count, dry=False, ref=None, wait_s=8.0):
    """Make sure `ticker`'s engine can pay for count @ price_cents. Returns a report dict with ok True/False.

    If a freshly created combo still 404s on GET /markets/ after retries, skip the
    engine transfer (no exchange_index yet) but still require total cash >= need.
    That must not cancel an otherwise-good RFQ. Insufficient cash, transfer
    failures, and non-404 market errors still refuse.
    """
    need = need_cents(price_cents, count)
    try:
        eng = market_engine(ticker)
    except client.KalshiError as e:
        if not market_not_found(e):
            r = {"ok": False, "ticker": ticker, "reason": f"funding check failed: {e}"}
            _log(dict(r, ref=ref, dry_run=dry)); return r
        bal, fail = _balances_or_fail(ticker, need, dry, ref, pending_err=e)
        if fail:
            return fail
        total = sum(bal.values())
        if total < need:
            r = {"ok": False, "ticker": ticker, "need_cents": need, "balances_cents": bal,
                 "market_pending": True, "reason": f"not enough cash on any engine: need {need}c, total {total}c"}
            _log(dict(r, ref=ref, dry_run=dry)); return r
        r = {"ok": True, "ticker": ticker, "engine": None, "need_cents": need, "balances_cents": bal,
             "dry_run": dry, "transfers": [], "market_pending": True,
             "warning": "combo market not visible yet after retries; skipped engine transfer, total cash covers need"}
        _log(dict(r, ref=ref)); return r
    bal, fail = _balances_or_fail(ticker, need, dry, ref)
    if fail:
        return fail
    rep = {"ok": True, "ticker": ticker, "engine": eng, "need_cents": need, "balances_cents": bal, "dry_run": dry}
    mv = plan(eng, need, bal)
    if mv is None:
        rep.update(ok=False, reason=f"not enough cash on any engine: need {need}c, total {sum(bal.values())}c")
        _log(dict(rep, ref=ref)); return rep
    if not mv:
        rep["transfers"] = []; return rep
    rep["transfers"] = []
    for src, cents in mv:
        t = {"from_engine": src, "to_engine": eng, "cents": cents}
        if dry:
            t["status"] = "would_transfer"
        else:
            body = {"source": "event_contract", "destination": "event_contract", "amount": int(cents) * 100,
                    "source_exchange_shard": int(src), "destination_exchange_shard": int(eng),
                    "client_transfer_id": str(uuid.uuid4())}
            try:
                r = client._req("POST", "/portfolio/intra_exchange_instance_transfer", body=body, tries=4, write=True) or {}
                t.update(status="sent", transfer_id=r.get("transfer_id"), client_transfer_id=body["client_transfer_id"])
            except client.KalshiError as e:
                t.update(status="error", error=str(e))
                rep.update(ok=False, reason=f"transfer failed: {e}")
        rep["transfers"].append(t)
        _log(dict(t, ref=ref, ticker=ticker, need_cents=need, dry_run=dry))
        if not rep["ok"]:
            return rep
    if not dry:                                       # transfers are async: wait until the target engine has it
        end = time.time() + wait_s
        while True:
            time.sleep(1.1)                           # balance endpoint: 1 call/s on basic tier
            try:
                b2 = engine_balances()
            except client.KalshiError:
                b2 = {}
            if b2.get(eng, 0) >= need or time.time() > end:
                rep["balances_after_cents"] = b2
                if b2.get(eng, 0) < need:
                    rep["warning"] = "transfer not visible yet; order may still be refused"
                break
    return rep
