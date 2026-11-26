"""account.py - balance / positions / settlements / fills reads (read-only)."""
import json
import os
import time

from . import client

# 2026-10-27: balance reads were eating 429s. One cached read shared by every process (menu, scheduler,
# order intake) for BALANCE_TTL_S; on a 429/5xx after backoff, the last good value (up to BALANCE_STALE_S old)
# is served instead of failing. fresh=True skips the cache.
BALANCE_TTL_S = float(os.environ.get("KALSHI_BALANCE_TTL_S", "30"))
BALANCE_STALE_S = float(os.environ.get("KALSHI_BALANCE_STALE_S", "600"))
CACHE = client.LOG_DIR / "balance_cache.json"
_MEM = {}


def _read_cache():
    if _MEM:
        return dict(_MEM)
    try:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_cache(bal, now):
    _MEM.clear(); _MEM.update({"balance_usd": bal, "at": now})
    try:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE.with_suffix(".tmp")
        tmp.write_text(json.dumps(_MEM), encoding="utf-8")
        os.replace(tmp, CACHE)
    except OSError:
        pass


def balance_info(fresh=False, now=None):
    """{balance_usd, age_s, source: live|cache|stale}. Raises only when there is no usable value."""
    now = time.time() if now is None else now
    c = _read_cache()
    age = now - float(c.get("at") or 0) if c else None
    if not fresh and c and age is not None and age < BALANCE_TTL_S:
        return {"balance_usd": c["balance_usd"], "age_s": round(age, 1), "source": "cache"}
    try:
        d = client.get("/portfolio/balance")
    except client.KalshiError:
        if c and age is not None and age < BALANCE_STALE_S:
            client.log(f"balance: live read failed, serving cached value {age:.0f}s old")
            return {"balance_usd": c["balance_usd"], "age_s": round(age, 1), "source": "stale"}
        raise
    bal = float(d.get("balance", 0)) / 100
    _write_cache(bal, now)
    return {"balance_usd": bal, "age_s": 0.0, "source": "live"}


def balance(fresh=False):
    """Cash balance in dollars (cached, see balance_info)."""
    return balance_info(fresh=fresh)["balance_usd"]


def positions(limit=200):
    d = client.get("/portfolio/positions", {"limit": limit, "count_filter": "position"})
    return d.get("market_positions", [])


def settlements(limit=100):
    return client.get("/portfolio/settlements", {"limit": limit}).get("settlements", [])


def fills(limit=50):
    return client.get("/portfolio/fills", {"limit": limit}).get("fills", [])


def resting_orders(limit=100):
    return client.get("/portfolio/orders", {"status": "resting", "limit": limit}).get("orders", [])
