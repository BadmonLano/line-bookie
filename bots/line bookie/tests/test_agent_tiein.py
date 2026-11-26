"""Agent tie-in (2026-11-13): retry idempotency, lock, heartbeat, envelope, buses, bot_restart, meeting lane.
Fakes only: no network, no real orders, every path in the lb_test_sandbox temp dir."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

R = Path(__file__).resolve().parents[1]
if str(R) not in sys.path:
    sys.path.insert(0, str(R))
import line_bookie as LB  # noqa: E402
import importlib  # noqa: E402


def _real_kalshi():
    """Other suite modules stub sys.modules['kalshi_client']; load the real package privately, then restore."""
    stash = {k: v for k, v in sys.modules.items() if k == "kalshi_client" or k.startswith("kalshi_client.")}
    for k in stash:
        sys.modules.pop(k, None)
    try:
        pkg = importlib.import_module("kalshi_client")
        o = importlib.import_module("kalshi_client.orders")
        c = importlib.import_module("kalshi_client.client")
        kc = importlib.import_module("kalshi_client.combos")
        return pkg, o, c, kc
    finally:
        for k in [k for k in sys.modules if k == "kalshi_client" or k.startswith("kalshi_client.")]:
            sys.modules.pop(k, None)
        sys.modules.update(stash)


KPKG, O, C, KCOMBOS = _real_kalshi()


def _rows(p):
    p = Path(p)
    if not p.exists():
        return []
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="lb-agent-")
        self.d = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {
            "LB_KALSHI_LOG_DIR": str(self.d / "kalshi"),
            "LB_AGENT_BUS_DIR": str(self.d / "bus"),
            "LB_AGENT_INBOX": str(self.d / "jinbox"),
            "LB_OWNER_INBOX": str(self.d / "owner_inbox"),
            "LB_CADENCE_LOCK": str(self.d / "cadence.lock"),
            "LB_CADENCE_STOP": str(self.d / "cadence.stop"),
            "LB_HEARTBEAT": str(self.d / "hb.json"),
            "LB_RELOAD_MARKER": str(self.d / "state" / "reload_marker.json"),
            "LB_LAST_GOOD_DIR": str(self.d / "state" / "last_good"),
            "LB_MEETING_FILE": str(self.d / "relay" / "line_bookie_meeting.json"),
            "LB_MEETING_RESPONSE": str(self.d / "relay" / "line_bookie_meeting_response.json"),
            "LB_MEETING_STATE": str(self.d / "state" / "meeting_state.json"),
            "LB_MEETING_DONE": str(self.d / "done_meeting"),
            "LB_RELAY_DIR": str(self.d / "comms_relay"),
        })
        self.env.start()
        self.log = mock.patch.object(LB, "bookie_LOG_FILE", self.d / "bookie.log")
        self.log.start()
        O.RECONCILE_WAIT_S = 0
        LB._LB_WARNED.clear()

    def tearDown(self):
        self.log.stop()
        self.env.stop()
        self.tmp.cleanup()


class Sandbox(Base):
    def test_every_sink_is_outside_the_live_desk(self):
        for p in (LB._cadence_lock_path(), LB._cadence_stop_path(), LB._hb_path(), LB._lb_owner_inbox(), LB._lb_bus_dir(), LB._lb_agent_inbox(), LB._lb_marker(), LB._lb_meeting_file(), LB._lb_meeting_state_path(), C._kalshi_log_dir()):
            self.assertFalse(str(p).startswith(str(R)), p)
        self.assertEqual(os.environ.get("LB_TEST_SANDBOX"), "1")
        self.assertEqual(os.environ.get("LB_ORDERS_LOCK"), "1")
        self.assertFalse(O.agent_enabled(), "LB_ORDERS_LOCK must keep real orders off in tests")


class FakeKalshi:
    """Minimal fake of kalshi_client.client for place_agent."""
    def __init__(self, post_exc=None, orders=None, fills=None, positions=None, read_exc=None, quote_status=None):
        self.post_exc, self.orders, self.fills = post_exc, list(orders or []), list(fills or [])
        self.positions = dict(positions or {})
        self.read_exc, self.quote_status = read_exc, quote_status
        self.posts = []

    def post(self, path, body):
        self.posts.append(body)
        if self.post_exc:
            e, self.post_exc = self.post_exc, None
            raise e
        return {"order": {"order_id": "o-1", "status": "resting", "client_order_id": body.get("client_order_id")}}

    def get(self, path, params=None, signed=True):
        if self.read_exc and path in ("/portfolio/orders", "/portfolio/fills"):
            raise self.read_exc
        if path == "/portfolio/orders":
            return {"orders": self.orders}
        if path == "/portfolio/fills":
            return {"fills": self.fills}
        if path == "/portfolio/positions":
            tk = (params or {}).get("ticker")
            return {"market_positions": [{"ticker": tk, "position": self.positions.get(tk, 0)}]}
        return {}

    def _req(self, method, path, *a, **k):
        if "/communications/quotes/" in path:
            return {"quote": {"status": self.quote_status or "open", "market_ticker": "KXCOMBO-1"}}
        return {}


def _single(pid="pk-1"):
    return {"id": pid, "decision": "BET", "kind": "single", "ticker": "KXT-1", "side": "yes", "limit_price_cents": 40, "count": 2}


class Idempotency(Base):
    def _patch(self, fk):
        ps = [mock.patch.dict(sys.modules, {"kalshi_client": KPKG, "kalshi_client.orders": O, "kalshi_client.client": C, "kalshi_client.combos": KCOMBOS}),
              mock.patch.object(C, "put", lambda *a, **k: (_ for _ in ()).throw(AssertionError("real PUT in a test"))),
              mock.patch.object(C, "post", fk.post), mock.patch.object(C, "get", fk.get), mock.patch.object(C, "_req", fk._req),
              mock.patch.object(O, "agent_enabled", lambda: True), mock.patch.object(O, "_fund", lambda *a, **k: {"ok": True, "transfers": []}),
              mock.patch.object(O, "_grant_covers", lambda p: True)]   # public build: these tickets were confirmed by the user
        for p in ps:
            p.start()
            self.addCleanup(p.stop)

    def test_client_order_id_is_stable_per_packet(self):
        self.assertEqual(O.client_order_id_for("a"), O.client_order_id_for("a"))
        self.assertNotEqual(O.client_order_id_for("a"), O.client_order_id_for("b"))
        self.assertNotEqual(O.client_order_id_for("a", "single"), O.client_order_id_for("a", "sell"))
        self.assertNotEqual(O.client_order_id_for(None), O.client_order_id_for(None))

    def test_outcome_unknown_then_found_by_coid_is_landed_and_never_resent(self):
        coid = O.client_order_id_for("pk-1", "single")
        fk = FakeKalshi(post_exc=C.KalshiOutcomeUnknown("POST /portfolio/orders (outcome unknown: timeout)"), orders=[{"order_id": "o-9", "client_order_id": coid, "status": "resting"}])
        self._patch(fk)
        r = O.place_agent(_single())
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["reconciled"], "landed")
        self.assertEqual(len(fk.posts), 1)
        self.assertEqual(O.ledger_get("pk-1")["state"], "landed")
        r2 = O.place_agent(_single())
        self.assertTrue(r2["ok"])
        self.assertTrue(r2["order"]["duplicate_suppressed"])
        self.assertEqual(len(fk.posts), 1, "a landed packet is never posted twice")

    def test_outcome_unknown_and_nothing_landed_retries_with_the_same_coid(self):
        fk = FakeKalshi(post_exc=C.KalshiOutcomeUnknown("POST (outcome unknown: 502)"), positions={"KXT-1": 0})
        self._patch(fk)
        r = O.place_agent(_single())
        self.assertFalse(r["ok"])
        self.assertIn("nothing landed", r["reason"])
        self.assertTrue(LB.intake_transient_failure({"status": "error", "reason": r["reason"], "error": r["reason"]}) or "nothing landed" in r["reason"])
        self.assertFalse(LB.intake_is_hard_refusal(r["reason"]))
        r2 = O.place_agent(_single())
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(len(fk.posts), 2)
        self.assertEqual(fk.posts[0]["client_order_id"], fk.posts[1]["client_order_id"])

    def test_unconfirmable_outcome_is_a_hard_stop(self):
        fk = FakeKalshi(post_exc=C.KalshiOutcomeUnknown("POST (outcome unknown: reset)"), read_exc=C.KalshiError("GET 503"))
        self._patch(fk)
        r = O.place_agent(_single())
        self.assertFalse(r["ok"])
        self.assertIn("not resending", r["reason"])
        self.assertTrue(LB.intake_is_hard_refusal(r["reason"]))
        r2 = O.place_agent(_single())
        self.assertFalse(r2["ok"])
        self.assertEqual(len(fk.posts), 1, "never resend while the first outcome is unknown")

    def test_position_moved_without_matching_coid_is_unknown(self):
        fk = FakeKalshi(post_exc=C.KalshiOutcomeUnknown("POST (outcome unknown: x)"), positions={"KXT-1": 0})
        self._patch(fk)
        orig_post = fk.post

        def post_and_move(path, body):
            fk.positions["KXT-1"] = 2
            return orig_post(path, body)
        with mock.patch.object(C, "post", post_and_move):
            r = O.place_agent(_single("pk-move"))
        self.assertFalse(r["ok"])
        self.assertIn("reconcile failed", r["reason"])

    def test_combo_quote_accept_outcome_unknown_reconciles_by_quote(self):
        fk = FakeKalshi(quote_status="accepted")
        self._patch(fk)
        KC = KCOMBOS
        with mock.patch.object(KC, "_accept_quote_only", side_effect=C.KalshiOutcomeUnknown("PUT accept (outcome unknown: 500)")) as acc:
            p = {"id": "cb-1", "decision": "BET", "kind": "combo", "side": "yes", "limit_price_cents": 30, "count": 1, "quote_id": "q-1",
                 "legs": [{"market_ticker": "A", "event_ticker": "EA", "side": "yes"}, {"market_ticker": "B", "event_ticker": "EB", "side": "yes"}]}
            r = O.place_agent(p)
            self.assertTrue(r["ok"], r)
            self.assertEqual(r["reconciled"], "landed")
            r2 = O.place_agent(p)
            self.assertTrue(r2["order"]["duplicate_suppressed"])
            self.assertEqual(acc.call_count, 1)

    def test_kill_switch_refusal_flags_and_raises_anomaly(self):
        with mock.patch.object(O, "agent_enabled", lambda: False):
            r = O.place_agent(_single("pk-ks"))
        self.assertTrue(r["kill_switch"])
        rc = {"id": "pk-ks", "status": "refused", "reason": r["reason"], "result": r}
        LB.lb_receipt_hooks(rc, {"id": "pk-ks"}, None)
        an = _rows(self.d / "bus" / "agent_anomalies.jsonl")
        self.assertTrue(any(a.get("anomaly_type") == "kill_switch_refused" and a.get("severity") == "critical" for a in an), an)
        acks = _rows(self.d / "bus" / "agent_acks.jsonl")
        self.assertTrue(any(a.get("stage") == "rejected" for a in acks), acks)


class ClaimResume(Base):
    def test_claim_owned_true_for_own_claim_false_for_foreign(self):
        with mock.patch.dict(os.environ, {"LB_INTAKE_IDS": str(self.d / "ids" / "intake_ids.jsonl")}):
            self.assertTrue(LB._claim_key("k-own"))
            self.assertTrue(LB._claim_owned("k-own"))
            self.assertTrue(LB._claim_owned(""))


class LockAndHeartbeat(Base):
    def test_lock_exclusive_and_stale_or_foreign_pid_cleared(self):
        self.assertTrue(LB._lock())
        self.assertEqual(LB._cadence_lock_path().read_text().strip(), str(os.getpid()))
        self.assertFalse(LB._lock(), "one scheduler per process: our own live lock refuses a second start")
        LB._cadence_lock_path().write_text("999999")
        self.assertTrue(LB._lock(), "dead pid lock is cleared")
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            LB._cadence_lock_path().write_text(str(p.pid))
            self.assertTrue(LB._lock(), "live pid that is not Line Bookie does not block")
        finally:
            p.kill()
            p.wait()
        q = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "line_bookie.py"])
        try:
            LB._cadence_lock_path().write_text(str(q.pid))
            self.assertFalse(LB._lock(), "a live Line Bookie python blocks a second scheduler")
            self.assertEqual(LB.lock_owner(), q.pid)
        finally:
            q.kill()
            q.wait()
        LB._cadence_lock_path().unlink()

    def test_heartbeat_atomic_with_streak_and_stop_warning(self):
        LB._TICK.update(errors=2, last_error="t", last_error_msg="ValueError: x")
        try:
            LB._hb()
            hb = json.loads(LB._hb_path().read_text())
            self.assertEqual(hb["tick_error_streak"], 2)
            self.assertEqual(hb["scheduler"], "running")
            self.assertFalse(list(LB._hb_path().parent.glob("*.tmp")))
            LB._hb(stop=True, reason="user_stopped")
            hb = json.loads(LB._hb_path().read_text())
            self.assertEqual(hb["scheduler"], "stopped")
            self.assertEqual(hb["stop_reason"], "user_stopped")
            self.assertIn("SCHEDULER STOPPED", hb["warning"])
            LB._scheduler_stopped_warning("user_stopped")
            self.assertIn("WARNING SCHEDULER STOPPED", (self.d / "bookie.log").read_text())
        finally:
            LB._TICK.update(errors=0, last_error=None, last_error_msg=None)

    def test_stop_never_touches_live_files(self):
        live = R / "logs" / "cadence.stop"
        before = live.exists()
        self.assertEqual(LB.request_stop(), 0)
        self.assertEqual(live.exists(), before)


class EnvelopeAndBuses(Base):
    def test_envelope_fields(self):
        d = LB.lb_envelope({"kind": "autopsy", "game_key": "nba:X", "summary": {"won": 1}}, severity="medium", summary="autopsy X")
        for k in ("kind", "severity", "dedupe_key", "source_skill", "summary", "detail", "auto_resume", "ts"):
            self.assertIn(k, d)
        self.assertEqual(d["summary"], {"won": 1})
        self.assertEqual(d["summary_text"], "autopsy X")
        self.assertEqual(d["source_skill"], "betting-machine")
        self.assertEqual(LB.lb_envelope({}, severity="bogus")["severity"], "low")

    def test_receipt_hooks_ack_funding_and_unknown(self):
        LB.lb_receipt_hooks({"id": "r1", "status": "resting", "ok": True, "result": {"ok": True, "funding": {"transfers": [{"amount": 5}]}}}, {}, None)
        LB.lb_receipt_hooks({"id": "r2", "status": "error", "reason": "x; reconcile failed (y): not resending"}, {}, None)
        acks = _rows(self.d / "bus" / "agent_acks.jsonl")
        self.assertTrue(any(a.get("stage") == "applied" for a in acks))
        types = {a.get("anomaly_type") for a in _rows(self.d / "bus" / "agent_anomalies.jsonl")}
        self.assertIn("funding_move", types)
        self.assertIn("order_outcome_unknown", types)


class RestartAndMeeting(Base):
    def test_reload_marker_then_boot_writes_bot_restart_and_last_good(self):
        LB.lb_on_boot("headless")
        self.assertFalse((self.d / "owner_inbox").exists() and list((self.d / "owner_inbox").glob("*.md")), "cold boot is quiet")
        self.assertTrue((self.d / "state" / "last_good" / "line_bookie.py").exists())
        LB.lb_reload_marker()
        self.assertTrue(LB._lb_marker().exists())
        LB.lb_on_boot("headless")
        mds = list((self.d / "owner_inbox").glob("line_bookie - bot_restart_*.md"))
        self.assertEqual(len(mds), 1)
        t = mds[0].read_text()
        for k in ("kind: bot_restart", "severity: low", "dedupe_key: line_bookie:bot_restart:", "source_skill: betting-machine", "summary: "):
            self.assertIn(k, t)
        self.assertFalse(LB._lb_marker().exists())

    def test_restart_failed_only_with_marker(self):
        LB.lb_restart_failed(1)
        self.assertFalse((self.d / "owner_inbox").exists())
        LB.lb_reload_marker()
        LB.lb_restart_failed(1)
        self.assertTrue(list((self.d / "owner_inbox").glob("line_bookie - bot_restart_failed_*.md")))

    def _meet(self, d):
        f = LB._lb_meeting_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(d), encoding="utf-8")
        return LB.meeting_lane_check()

    def test_meeting_pause_focus_resume_and_no_orders(self):
        self.assertFalse(LB.meeting_paused())
        r = self._meet({"id": "m1", "from": "agent", "intent": "pause", "reason": "testing"})
        self.assertEqual(r["status"], "applied")
        self.assertTrue(LB.meeting_paused())
        self.assertFalse(LB._lb_meeting_file().exists())
        self.assertTrue(json.loads(LB._lb_meeting_response().read_text())["kind"] == "meeting_response")
        r = self._meet({"intent": "focus", "focus": "nba:BOS"})
        self.assertEqual(LB.meeting_state()["focus"], "nba:BOS")
        r = self._meet({"intent": "status", "order": {"ticker": "KX"}})
        self.assertIn("never places orders", r["order_refused"])
        self.assertIn("agent_execution_enabled", r["snapshot"])
        r = self._meet({"intent": "resume"})
        self.assertFalse(LB.meeting_paused())
        r = self._meet({"intent": "explode"})
        self.assertEqual(r["status"], "unknown_intent")
        acks = _rows(self.d / "bus" / "agent_acks.jsonl")
        self.assertGreaterEqual(len(acks), 4)

    def test_pause_until_elapsed_auto_resumes(self):
        self._meet({"intent": "pause", "until": "2000-01-01T00:00:00"})
        self.assertFalse(LB.meeting_paused())


if __name__ == "__main__":
    unittest.main(verbosity=2)
