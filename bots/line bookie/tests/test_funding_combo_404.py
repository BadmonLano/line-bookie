"""Funding check: a fresh combo ticker that 404s on GET /markets/ is retried,
then skipped safely if still pending — without dropping a real cash check.
No network, no orders, no keys. Run: python tests\\test_funding_combo_404.py
"""
import os, sys, tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp())
os.environ.setdefault("LB_ROOT", str(TMP))

from kalshi_client import client, funding  # noqa: E402

TK = "KXMVECROSSCATEGORY-S2026L66I226Z3YJVEBFW-WIMO4RETP"
NOT_FOUND = client.KalshiError(f"GET /markets/{TK} -> HTTP 404: not_found: not found")
OTHER = client.KalshiError(f"GET /markets/{TK} -> HTTP 500: internal_error: boom")


def _balance(dollars, engine=0):
    return {"balance": int(round(dollars * 100)), "balance_breakdown": [{"exchange_index": engine, "balance": f"{dollars:.2f}"}]}


def setup_module():
    funding.client.LOG_DIR = TMP


setup_module()


def test_market_engine_retries_404_then_succeeds():
    hits = {"n": 0}
    sleeps = []

    def req(method, path, **kw):
        assert method == "GET" and path == f"/markets/{TK}"
        hits["n"] += 1
        if hits["n"] < 3:
            raise NOT_FOUND
        return {"market": {"exchange_index": 2}}

    with patch.object(client, "_req", req), patch.object(funding.time, "sleep", side_effect=lambda s: sleeps.append(s)):
        assert funding.market_engine(TK) == 2
    assert hits["n"] == 3
    assert sleeps == [2.0, 2.0]


def test_market_engine_non_404_fails_immediately():
    hits = {"n": 0}

    def req(method, path, **kw):
        hits["n"] += 1
        raise OTHER

    with patch.object(client, "_req", req), patch.object(funding.time, "sleep", side_effect=AssertionError("should not sleep")):
        try:
            funding.market_engine(TK)
        except client.KalshiError as e:
            assert "500" in str(e)
        else:
            raise AssertionError("expected KalshiError")
    assert hits["n"] == 1


def test_ensure_funds_ok_after_404_retries(price=38, count=2):
    hits = {"n": 0}

    def req(method, path, **kw):
        if path.startswith("/markets/"):
            hits["n"] += 1
            if hits["n"] < 4:
                raise NOT_FOUND
            return {"market": {"exchange_index": 0}}
        if path == "/portfolio/balance":
            return _balance(14.36, engine=0)
        raise AssertionError(path)

    with patch.object(client, "_req", req), patch.object(funding.time, "sleep"):
        r = funding.ensure_funds(TK, price, count, dry=True, ref="test-retry")
    assert r["ok"] is True
    assert r["engine"] == 0
    assert r.get("market_pending") is not True
    assert r["need_cents"] == funding.need_cents(price, count)
    assert r["need_cents"] <= r["balances_cents"][0]


def test_ensure_funds_skips_engine_transfer_if_combo_still_404_but_cash_covers():
    def req(method, path, **kw):
        if path.startswith("/markets/"):
            raise NOT_FOUND
        if path == "/portfolio/balance":
            return _balance(14.36, engine=0)
        raise AssertionError(path)

    with patch.object(client, "_req", req), patch.object(funding.time, "sleep"):
        r = funding.ensure_funds(TK, 38, 2, dry=True, ref="test-skip")
    assert r["ok"] is True
    assert r["engine"] is None
    assert r["market_pending"] is True
    assert r["transfers"] == []
    assert r["need_cents"] <= sum(r["balances_cents"].values())
    assert "skipped engine transfer" in r["warning"]


def test_ensure_funds_still_refuses_when_total_cash_is_short():
    def req(method, path, **kw):
        if path.startswith("/markets/"):
            raise NOT_FOUND
        if path == "/portfolio/balance":
            return _balance(0.20, engine=0)
        raise AssertionError(path)

    with patch.object(client, "_req", req), patch.object(funding.time, "sleep"):
        r = funding.ensure_funds(TK, 38, 2, dry=True, ref="test-short")
    assert r["ok"] is False
    assert r["market_pending"] is True
    assert "not enough cash" in r["reason"]
    assert r["need_cents"] > sum(r["balances_cents"].values())


if __name__ == "__main__":
    n = 0
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f(); print("ok", k); n += 1
    print(f"ALL {n} PASSED")

import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)