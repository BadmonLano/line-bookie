"""Bounded order-intake auto-retry (2026-11-12).
No network, no real orders, no keys. Run: python tests\\test_intake_auto_retry.py
"""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import json, os, sys, tempfile, time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp())
os.environ["LB_ROOT"] = str(TMP)
os.environ["LB_INTAKE_DIR"] = str(TMP / "orders")
os.environ["LB_RECEIPT_DIR"] = str(TMP / "relay")
os.environ["LB_INTAKE_IDS"] = str(TMP / "intake_ids.jsonl")
(TMP / "orders").mkdir()
(TMP / "relay").mkdir()

import line_bookie as LB  # noqa: E402


def _rc(status, reason=None, **kw):
    out = {"id": "t1", "type": "order", "status": status, "at": "2026-11-12T22:00:00-05:00", **kw}
    if reason is not None:
        out["reason"] = reason
    return out


def test_classifies_transient_vs_hard():
    assert LB.intake_transient_failure(_rc("error", "no quote at or under max price"))
    assert LB.intake_transient_failure(_rc("error", "GET /markets/X -> HTTP 404: not_found: not found"))
    assert LB.intake_transient_failure(_rc("error", "funding check failed: GET /markets/X -> HTTP 404: not_found: not found"))
    assert LB.intake_transient_failure(_rc("error", "network error ReadTimeout"))
    assert LB.intake_transient_failure(_rc("error", "RFQ expired with no maker"))
    assert not LB.intake_transient_failure(_rc("accepted", None, result={"ok": True, "price": 0.32}))
    assert not LB.intake_transient_failure(_rc("error", "not enough cash on any engine: need 77c, total 10c"))
    assert not LB.intake_transient_failure(_rc("rejected", "risk limit bankroll_cap: ..."))
    assert not LB.intake_transient_failure(_rc("rejected", "duplicated_legs: Green 15+ already guarantees 10+"))
    assert not LB.intake_transient_failure(_rc("rejected", "KXNBAPTS-x: market status is closed"))
    assert not LB.intake_transient_failure(_rc("rejected", "dead leg: Dillon Brooks"))
    assert not LB.intake_transient_failure(_rc("rejected", "no edge at the 34c limit (p_model 0.30 vs 34c)"))
    assert not LB.intake_transient_failure(_rc("refused", "agent_execution_enabled is false"))


def test_reprice_stops_on_hit_leg_and_never_raises_limit():
    live = {
        "joint_p": 0.50,
        "live": [{"ticker": "A", "player": "Brooks", "cur": 10, "need": 10, "locked": True, "live_p": 1.0}],
    }
    req = {"id": "t1", "type": "order", "legs": [{"ticker": "A", "side": "yes"}], "limit_price_cents": 38, "count": 2}
    with patch.object(LB, "live_check", return_value=live):
        _, hard = LB.intake_reprice_for_retry(req, 38, 2)
    assert hard and "already hit" in hard["reason"]

    live2 = {
        "joint_p": 0.50,
        "live": [{"ticker": "A", "player": "Brooks", "cur": 5, "need": 10, "live_p": 0.7},
                 {"ticker": "B", "player": "White", "cur": 9, "need": 15, "live_p": 0.8},
                 {"ticker": "C", "player": "Booker", "cur": 1, "need": 2, "live_p": 0.75}],
    }
    req = {"id": "t1", "type": "order", "legs": [{"ticker": "A"}, {"ticker": "B"}, {"ticker": "C"}], "limit_price_cents": 38, "count": 2, "p_model": 0.5}

    class _M:
        def market(self, tk):
            return {"status": "active"}
        def yes_ask(self, m):
            return 50
    with patch.object(LB, "live_check", return_value=live2), patch.object(LB, "M", _M()):
        out, hard = LB.intake_reprice_for_retry(req, 38, 2)
    assert hard is None
    assert out["limit_price_cents"] <= 38
    assert out["count"] == 2
    assert out["p_model"] == round(0.50 * LB.LIVE_P_HAIRCUT, 4)

    live3 = dict(live2, joint_p=0.10)  # p_model 0.085 < fair 16c and orig 38c
    with patch.object(LB, "live_check", return_value=live3), patch.object(LB, "M", _M()):
        _, hard = LB.intake_reprice_for_retry(req, 38, 2)
    assert hard and "no edge" in hard["reason"]


def test_process_retries_transient_then_writes_one_receipt():
    inbox = Path(os.environ["LB_INTAKE_DIR"])
    relay = Path(os.environ["LB_RECEIPT_DIR"])
    req = {"id": "lb-retry-1", "type": "order", "combo": True, "legs": [{"ticker": "A", "side": "yes"}, {"ticker": "B", "side": "yes"}], "limit_price_cents": 34, "count": 2, "side": "yes"}
    fp = inbox / "lb-retry-1.json"
    fp.write_text(json.dumps(req), encoding="utf-8")
    seq = [
        _rc("error", "no quote at or under max price"),
        dict(_rc("accepted"), result={"ok": True, "price": 0.32}, quote_id="q1"),
    ]

    def fake_handle(r, dry, resume=False):
        return seq.pop(0)

    with patch.object(LB, "handle", fake_handle), patch.object(LB, "intake_reprice_for_retry", side_effect=lambda r, lim, n: (r, None)), patch.object(LB.time, "sleep"):
        rc = LB.process(fp, dry=False, write=True)
    assert rc["status"] == "accepted"
    assert rc["attempt_count"] == 2
    assert rc["attempts"][0]["reason"] == "no quote at or under max price"
    receipts = list(relay.glob("receipt_*.json"))
    assert len(receipts) == 1
    saved = json.loads(receipts[0].read_text(encoding="utf-8"))
    assert saved["attempt_count"] == 2 and saved["status"] == "accepted"
    assert not fp.exists()
    assert seq == []  # both tries used


def test_process_does_not_retry_hard_refusal():
    inbox = Path(os.environ["LB_INTAKE_DIR"])
    relay = Path(os.environ["LB_RECEIPT_DIR"])
    for p in relay.glob("receipt_*.json"):
        p.unlink()
    req = {"id": "lb-retry-hard", "type": "order", "legs": [{"ticker": "A", "side": "yes"}, {"ticker": "B", "side": "yes"}], "limit_price_cents": 34, "count": 2}
    fp = inbox / "lb-retry-hard.json"
    fp.write_text(json.dumps(req), encoding="utf-8")
    calls = {"n": 0}

    def fake_handle(r, dry, resume=False):
        calls["n"] += 1
        return _rc("rejected", "duplicated_legs: 15+ already guarantees 10+", id=r.get("id", "t1"))

    with patch.object(LB, "handle", fake_handle), patch.object(LB.time, "sleep", side_effect=AssertionError("no sleep on hard refuse")):
        rc = LB.process(fp, dry=False, write=True)
    assert rc["status"] == "rejected"
    assert rc["attempt_count"] == 1
    assert calls["n"] == 1
    assert Path(rc["_receipt"]).is_file()
    assert rc["id"] == "lb-retry-hard"


def test_process_stops_after_max_tries():
    inbox = Path(os.environ["LB_INTAKE_DIR"])
    for p in Path(os.environ["LB_RECEIPT_DIR"]).glob("receipt_*.json"):
        p.unlink()
    req = {"id": "lb-retry-max", "type": "order", "legs": [{"ticker": "A", "side": "yes"}, {"ticker": "B", "side": "yes"}], "limit_price_cents": 34, "count": 2}
    fp = inbox / "lb-retry-max.json"
    fp.write_text(json.dumps(req), encoding="utf-8")
    calls = {"n": 0}

    def fake_handle(r, dry, resume=False):
        calls["n"] += 1
        return _rc("error", "no quote at or under max price")

    with patch.object(LB, "handle", fake_handle), patch.object(LB, "intake_reprice_for_retry", side_effect=lambda r, lim, n: (r, None)), patch.object(LB.time, "sleep"):
        rc = LB.process(fp, dry=False, write=True)
    assert rc["status"] == "error"
    assert rc["attempt_count"] == LB.INTAKE_RETRY_MAX == 3
    assert calls["n"] == 3
    assert "no quote" in rc["reason"]


if __name__ == "__main__":
    n = 0
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f(); print("ok", k); n += 1
    print(f"ALL {n} PASSED")

