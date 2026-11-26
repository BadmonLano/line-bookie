r"""Line Bookie ticket hygiene + Kalshi balance backoff (2026-10-27, goat_20261027_autopsy_ticket_hygiene).
No network, no orders, no keys. Run: python tests\test_ticket_hygiene.py   (or pytest)"""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import json, os, sys, tempfile, threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp())
os.environ["LB_ROOT"] = str(TMP)

import line_bookie as LB                              # noqa: E402
AT = AU = PL = LB
from kalshi_client import client as KC, account as KA   # noqa: E402

LB.agent_tickets_LOG = TMP / "agent_tickets.jsonl"
LB.agent_tickets.LOG = LB.agent_tickets_LOG


def _reset():
    LB.agent_tickets_LOG.write_text("", encoding="utf-8")


def _rc(rid, tk, status="validated", dry=True, **kw):
    req = {"id": rid, "legs": [{"ticker": tk, "side": "yes", "price_c": 40}], "limit_price_cents": 40, "count": 5, **kw}
    return {"id": rid, "type": "order", "status": status, "dry_run": dry, "received": req, "stake_usd": 2.0}


# (1) duplicates ---------------------------------------------------------------
def test_same_id_logged_once_even_concurrently():
    _reset()
    rc = _rc("goat_20261026_ah-c1-hou-sengunpra30", "KXNBAGAME-26OCT26ATLHOU-HOU")
    ts = [threading.Thread(target=AT.log_ticket, args=(rc,)) for _ in range(8)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert len(AT.rows()) == 1


def test_idempotency_key_dedupes_different_ids():
    _reset()
    AT.log_ticket(_rc("a1", "KXNBAGAME-26OCT26ATLHOU-HOU", idempotency_key="hou-c1"))
    AT.log_ticket(_rc("a1_r1", "KXNBAGAME-26OCT26ATLHOU-HOU", idempotency_key="hou-c1"))
    assert len(AT.rows()) == 1 and AT.rows()[0]["idempotency_key"] == "hou-c1"


def test_dedupe_rows_and_compact_fix_old_dup():
    _reset()
    row = {"id": "dup1", "ts": "2026-10-26T20:14:58", "legs": [{"ticker": "KXNBAGAME-26OCT26ATLHOU-HOU"}]}
    AT._rewrite([row, dict(row, ts="2026-10-26T20:15:03"), {"kind": "self_review"}, {"kind": "self_review"}])
    out = AT.compact()
    assert out["before"] == 4 and out["after"] == 3            # self_review rows (no id) kept


def test_intake_claims_file_and_key_once():
    OI = LB
    OI.IDS = TMP / "intake_ids.jsonl"
    assert OI._claim_key("k1") and not OI._claim_key("k1")
    f = TMP / "o.json"; f.write_text("{}")
    c = OI._claim_file(f)
    assert c is not None and not f.exists() and OI._claim_file(f) is None
    assert OI.idem_key({"id": "x y", "idempotency_key": None}) == "x_y"
    assert OI.idem_key({"id": "a", "idempotency_key": "K"}) == "K"


# (2) CLV ------------------------------------------------------------------------
def test_clv_from_snapshot_and_trade_fallback():
    AU._mk = lambda tk: {"result": "yes"}
    tip = datetime(2026, 10, 26, 23, 0, tzinfo=timezone.utc)
    t = {"id": "x", "count": 5, "stake_usd": 2.0, "legs": [
        {"ticker": "A", "side": "yes", "entry_price_c": 40, "close_yes_bid_c": 44, "close_yes_ask_c": 46},
        {"ticker": "B", "side": "no", "entry_price_c": 30}]}
    g = AU.grade_ticket(t, tip, trade_close=lambda tk, tp, side: 35 if tk == "B" else None)
    a, b = g["graded_legs"]
    assert (a["close_c"], a["clv_c"], a["close_src"]) == (45, 5, "pre_tip_snapshot")
    assert (b["close_c"], b["clv_c"], b["close_src"]) == (35, 5, "last_trade_pre_tip")


def test_settlement_99_1_is_never_a_close():
    assert AU._snap_close({"close_yes_bid_c": 99, "close_yes_ask_c": 99}) is None
    assert AU._snap_close({"close_yes_bid_c": 0, "close_yes_ask_c": 1}) is None


def test_snapshot_game_stamps_open_legs_only():
    _reset()
    AT.log_ticket(_rc("mc-s1-mobley-blk2", "KXNBABLK-26OCT26MINCLE-CLEEMOBLEY4-2"))
    AT.log_ticket(_rc("bgtest-was-ml", "KXNBAGAME-26OCT26MINCLE-CLE"))
    g = {"key": "nba:1", "home_abbr": "CLE", "away_abbr": "MIN"}
    n = AT.snapshot_game(g, None, quote=lambda tk: (44, 46, None, "active"))
    assert n == 1
    assert AT.snapshot_game(g, None, quote=lambda tk: (44, 46, None, "active")) == 0     # idempotent
    snapped = [r for r in AT.rows() if r["id"] == "mc-s1-mobley-blk2"][0]["legs"][0]
    assert snapped["close_yes_bid_c"] == 44


# (3) test tickets ------------------------------------------------------------------
def test_test_tickets_never_graded_as_real():
    _reset()
    AT.log_ticket(_rc("bgtest-was-ml", "KXNBAGAME-26OCT26WASCHA-WAS"))
    AT.log_ticket(_rc("wc-s1-was-ml", "KXNBAGAME-26OCT26WASCHA-WAS"))
    p = AT.tickets_for({"key": "nba:2", "home_abbr": "CHA", "away_abbr": "WAS"})
    assert [t["id"] for t in p["live"]] == ["wc-s1-was-ml"] and [t["id"] for t in p["test"]] == ["bgtest-was-ml"]
    assert AT.rows()[0]["tag"] == "test"


def test_parlay_ledger_skips_tests():
    LB.GRADED = TMP / "pg.jsonl"
    PL.GRADED = LB.GRADED
    PL.GRADED.write_text(json.dumps({"id": "bgtest-x", "win": True, "combo": False, "pnl_per_contract": 0.6, "brier": None}) + "\n"
                         + json.dumps({"id": "real", "win": False, "combo": False, "pnl_per_contract": -0.4, "brier": None}) + "\n")
    r = PL.report()
    assert r["graded"] == 1 and r["wins"] == 0


# (4) the agent's block singles -----------------------------------------------------------
def test_block_singles_with_null_game_key_match():
    _reset()
    for rid, tk in [("mc-s1-mobley-blk2", "KXNBABLK-26OCT26MINCLE-CLEEMOBLEY4-2"),
                    ("mc-s2-mcdaniels-blk2", "KXNBABLK-26OCT26MINCLE-MINJMCDANIELS3-2"),
                    ("mc-c1-cle-mobley", "KXNBAGAME-26OCT26MINCLE-CLE"),
                    ("wc-s2-davis-blk2", "KXNBABLK-26OCT26WASCHA-WASADAVIS23-2")]:
        AT.log_ticket(_rc(rid, tk))
    pkt = {"kalshi": {"event_code": "26OCT26MINCLE", "game_winner": [{"ticker": "KXNBAGAME-26OCT26MINCLE-CLE"}]}}
    mc = AT.tickets_for({"key": "nba:3"}, pkt)["live"]
    assert sorted(t["id"] for t in mc) == ["mc-c1-cle-mobley", "mc-s1-mobley-blk2", "mc-s2-mcdaniels-blk2"]
    wc = AT.tickets_for({"key": "nba:4", "home_abbr": "CHA", "away_abbr": "WAS"})["live"]
    assert [t["id"] for t in wc] == ["wc-s2-davis-blk2"]


# (5) balance 429s ---------------------------------------------------------------------
def test_backoff_exponential_with_jitter_and_retry_after():
    assert 0.5 <= KC._backoff(0, rnd=lambda: 0.0) <= 1.0
    assert KC._backoff(3, rnd=lambda: 1.0) == 8.0
    assert KC._backoff(10, rnd=lambda: 1.0) == KC.BACKOFF_CAP
    assert KC._backoff(0, retry_after=7, rnd=lambda: 0.0) == 7


def test_balance_cached_and_stale_on_429():
    KA.CACHE = TMP / "balance_cache.json"; KA._MEM.clear()
    calls = []
    real_get = KC.get

    def fake_get(path, params=None, signed=True):
        calls.append(path)
        if len(calls) > 1:
            raise KC.KalshiError("GET /portfolio/balance failed after 3 tries (HTTP 429 rate limited)")
        return {"balance": 46}
    KC.get = fake_get
    try:
        assert KA.balance_info(now=1000)["source"] == "live"
        assert KA.balance_info(now=1010) == {"balance_usd": 0.46, "age_s": 10.0, "source": "cache"}
        assert len(calls) == 1                                  # no API call inside the TTL
        s = KA.balance_info(now=1100)                           # past TTL, API 429s -> stale value
        assert s["source"] == "stale" and s["balance_usd"] == 0.46
        try:
            KA.balance_info(now=1000 + KA.BALANCE_STALE_S + 5)
            assert False, "should raise when nothing usable"
        except KC.KalshiError:
            pass
    finally:
        KC.get = real_get
        KA._MEM.clear()


# (6) V2 order read shape (lb_feed_intake_20261027_183119) ---------------------------------
def test_normalize_no_buy_echoed_as_sell_yes():
    raw = {"order_id": "00000000-0000-4000-8000-000000000001", "ticker": "KXNBATOTAL-26OCT27BKNBOS-223",
           "side": "yes", "action": "sell", "status": "resting", "outcome_side": "no", "book_side": "ask",
           "yes_price_dollars": "0.5300", "no_price_dollars": "0.4700",
           "remaining_count_fp": "4.00", "fill_count_fp": "0.00"}
    o = KC.normalize_order(raw)
    assert o["side"] == "no" and o["action"] == "buy"
    assert o["no_price"] == 47 and o["yes_price"] == 53
    assert o["remaining_count"] == 4 and o["fill_count"] == 0


def test_echo_keeps_a_real_sell():
    KC._ECHO["sell-1"] = {"side": "yes", "action": "sell", "price_cents": 60, "ticker": "T"}
    o = KC.normalize_order({"order_id": "sell-1", "outcome_side": "no", "side": "yes", "action": "sell",
                            "status": "resting"})
    assert o["side"] == "yes" and o["action"] == "sell" and o["yes_price"] == 60 and o["no_price"] == 40


def test_get_normalizes_order_and_list_without_network():
    real = KC._req

    def fake(method, path, params=None, body=None, tries=3, signed=True, write=False):
        if path.endswith("/oid"):
            return {"order": {"order_id": "oid", "outcome_side": "no", "side": "yes", "action": "sell",
                              "status": "resting", "no_price_dollars": "0.4700", "remaining_count_fp": "4.00"}}
        return {"orders": [{"order_id": "oid2", "outcome_side": "yes", "side": "yes", "action": "buy",
                            "status": "resting", "yes_price_dollars": "0.4000", "remaining_count_fp": "2.00"}]}
    KC._req = fake
    try:
        one = KC.get("/portfolio/orders/oid")["order"]
        assert one["side"] == "no" and one["no_price"] == 47 and one["remaining_count"] == 4
        row = KC.get("/portfolio/orders", {"status": "resting"})["orders"][0]
        assert row["side"] == "yes" and row["action"] == "buy" and row["yes_price"] == 40 and row["remaining_count"] == 2
        bal = KC.get("/portfolio/balance")
        assert "orders" in bal and bal["orders"][0]["order_id"] == "oid2"   # non-order path is not rewritten
    finally:
        KC._req = real


if __name__ == "__main__":
    n = 0
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f(); print("ok", k); n += 1
    print(f"ALL {n} PASSED")
