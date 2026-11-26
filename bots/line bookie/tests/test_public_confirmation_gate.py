"""Public build gate: Line Bookie never writes to Kalshi without the owner's yes for that ticket.

Covers the transport gate, the agent path, the menu path, order intake, the scheduler's orders lane, the chair,
the (disabled) auto-retry, boot recovery, and the yes/no confirm CLI (confirm <id> --yes / --no, deny, expiry,
single use, unknown ids, risk limits). No network: httpx is replaced by a recorder that
fails the test on any write that reaches it. Run: python -m unittest tests.test_public_confirmation_gate -v
"""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import importlib  # noqa: E402
import line_bookie as LB  # noqa: E402

client = confirm = orders = combos = None


def _fresh_kalshi():
    """Other suites stub kalshi_client.* in sys.modules; the gate is tested against the real modules."""
    global client, confirm, orders, combos
    for m in [k for k in list(sys.modules) if k == "kalshi_client" or k.startswith("kalshi_client.")]:
        del sys.modules[m]
    confirm = importlib.import_module("kalshi_client.confirm")
    client = importlib.import_module("kalshi_client.client")
    orders = importlib.import_module("kalshi_client.orders")
    combos = importlib.import_module("kalshi_client.combos")


class _Resp:
    def __init__(self, code=200, body=None):
        self.status_code = code
        self._b = body if body is not None else {}
        self.content = json.dumps(self._b).encode()
        self.text = self.content.decode()
        self.headers = {}

    def json(self):
        return self._b


class Recorder:
    """Stands in for httpx.request. GETs get canned empty answers; any write is recorded."""

    def __init__(self, write_resp=None):
        self.calls = []
        self.write_resp = write_resp

    def __call__(self, method, url, **kw):
        self.calls.append((method, url))
        if method != "GET":
            if self.write_resp is None:
                raise AssertionError(f"WRITE REACHED THE NETWORK: {method} {url}")
            return _Resp(201, self.write_resp)
        if "/portfolio/positions" in url:
            return _Resp(200, {"market_positions": [], "cursor": ""})
        if "/portfolio/orders" in url or "/historical/orders" in url:
            return _Resp(200, {"orders": [], "cursor": ""})
        if "/portfolio/fills" in url:
            return _Resp(200, {"fills": [], "cursor": ""})
        if "/portfolio/balance" in url:
            return _Resp(200, {"balance": 100000})
        return _Resp(200, {})

    @property
    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]


class _Env(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _fresh_kalshi()

    def setUp(self):
        self.p_lb = [patch.object(LB, "orders", orders), patch.object(LB, "client", client), patch.object(LB, "combos", combos),
                     patch.object(LB, "_kc_confirm", confirm)]
        for p in self.p_lb:
            p.start()
        self.td = tempfile.TemporaryDirectory(prefix="lb-gate-")
        self.d = Path(self.td.name)
        self.env = patch.dict(os.environ, {"LB_KALSHI_LOG_DIR": str(self.d / "k"), "LB_INTAKE_DIR": str(self.d / "orders"),
                                           "LB_RECEIPT_DIR": str(self.d / "relay"), "LB_INTAKE_IDS": str(self.d / "ids.jsonl"),
                                           "LB_PENDING_DIR": str(self.d / "pending")})
        self.env.start()
        os.environ.pop("LB_ORDERS_LOCK", None)           # prove the gate holds even with the test lock off
        self.rec = Recorder()
        self.p_http = patch.object(client.httpx, "request", self.rec)
        self.p_http.start()
        self.p_auth = patch.object(client.auth, "headers", lambda *a, **k: {})
        self.p_auth.start()
        self.p_keys = patch.object(client, "_keys_ready", lambda: True)
        self.p_keys.start()
        self.p_on = patch.object(orders, "agent_enabled", lambda: True)   # kill switch ON: the gate still holds
        self.p_on.start()
        self.p_fund = patch.object(orders, "_fund", lambda *a, **k: {"ok": True})
        self.p_fund.start()
        orders.client.LOG_DIR = self.d / "k"
        confirm.revoke()

    def tearDown(self):
        confirm.revoke()
        for p in (self.p_fund, self.p_on, self.p_auth, self.p_keys, self.p_http, self.env, *self.p_lb):
            p.stop()
        os.environ["LB_ORDERS_LOCK"] = "1"
        self.td.cleanup()


def _yes(t):
    """The owner said yes to this ticket in chat (what `confirm <id> --yes` records)."""
    return confirm.owner_approve(t)


SINGLE = {"packet_id": "gate-s1", "decision": "BET", "ticker": "KXNBAGAME-26NOV13BOSNYK-BOS", "side": "yes",
          "limit_price_cents": 40, "count": 2}


class TransportGate(_Env):
    def test_public_build_is_hardcoded(self):
        self.assertIs(confirm.PUBLIC_BUILD, True)

    def test_order_post_without_grant_is_refused_before_network(self):
        with self.assertRaises(client.ConfirmationRequired):
            client.post("/portfolio/orders", {"ticker": "X", "side": "yes", "action": "buy", "count": 1, f"yes_price": 40})
        self.assertEqual(self.rec.writes, [])

    def test_every_money_write_shape_is_gated(self):
        for m, path, body in (("PUT", "/communications/quotes/q1/accept", {"accepted_side": "no"}),
                              ("PUT", "/communications/rfqs/r1/quotes/q1/accept", {"accepted_side": "no"}),
                              ("POST", "/portfolio/events/orders", {"ticker": "X"}),
                              ("POST", "/portfolio/events/orders/o1/amend", {}),
                              ("POST", "/portfolio/events/orders/o1/decrease", {}),
                              ("DELETE", "/portfolio/events/orders/o1", None),
                              ("POST", "/portfolio/intra_exchange_instance_transfer", {"amount": 1})):
            with self.assertRaises(client.ConfirmationRequired, msg=path):
                client._req(m, path, body=body, write=True)
        self.assertEqual(self.rec.writes, [])

    def test_fake_yes_callback_cannot_mint_a_grant(self):
        r = orders.place("KXA", "yes", 40, 1, confirm=lambda t: True)
        self.assertFalse(r["ok"])
        self.assertEqual(self.rec.writes, [])

    def test_no_pin_or_code_left(self):
        src = (ROOT / "kalshi_client" / "confirm.py").read_text(encoding="utf-8")
        for gone in ("human_confirm", "isatty", "secrets", "pin"):
            self.assertNotIn(gone, src.lower() if gone == "pin" else src, gone)
        self.assertFalse(hasattr(confirm, "human_confirm"))

    def test_prompt_yes_approves_anything_else_is_a_no(self):
        for ans, ok in (("yes", True), ("y", True), (" YES ", True), ("no", False), ("n", False), ("", False), ("sure", False)):
            confirm.revoke()
            self.assertIs(confirm.ask_yes_no({"ticker": "X", "count": 1}, input_fn=lambda _: ans, out=lambda *_: None), ok, ans)
            self.assertEqual(confirm.active_grant() is not None, ok, ans)

    def test_prompt_eof_is_a_no(self):
        def eof(_):
            raise EOFError
        self.assertFalse(confirm.ask_yes_no({"ticker": "X"}, input_fn=eof, out=lambda *_: None))
        self.assertIsNone(confirm.active_grant())

    def test_combo_and_rfq_writes_are_gated(self):
        for m, path, body in (("POST", "/multivariate_event_collections/COL", {"selected_markets": []}),
                              ("POST", "/communications/rfqs", {"market_ticker": "KXC"}),
                              ("DELETE", "/communications/rfqs/r1", None)):
            with self.assertRaises(client.ConfirmationRequired, msg=path):
                client._req(m, path, body=body, write=True)
        self.assertEqual(self.rec.writes, [])

    def test_approved_quote_allows_create_and_rfq_without_spending_the_grant(self):
        self.rec.write_resp = {"ok": True}
        _yes({"kind": "quote", "action": "quote", "legs": [{"ticker": "A"}, {"ticker": "B"}], "count": 1})
        client._req("POST", "/multivariate_event_collections/COL", body={}, write=True)
        client._req("POST", "/communications/rfqs", body={}, write=True)
        self.assertEqual(len(self.rec.writes), 2)
        self.assertIsNotNone(confirm.active_grant())

    def test_grant_does_not_cover_a_bigger_or_different_order(self):
        for body in ({"ticker": "KXA", "side": "yes", "action": "buy", "count": 5, "yes_price": 40},
                     {"ticker": "KXB", "side": "yes", "action": "buy", "count": 1, "yes_price": 40},
                     {"ticker": "KXA", "side": "no", "action": "buy", "count": 1, "no_price": 40},
                     {"ticker": "KXA", "side": "yes", "action": "buy", "count": 1, "yes_price": 55}):
            self.assertTrue(_yes({"ticker": "KXA", "side": "yes", "count": 1, "price_cents": 40}))
            with self.assertRaises(client.ConfirmationRequired, msg=str(body)):
                client.post("/portfolio/orders", body)
        self.assertEqual(self.rec.writes, [])

    def test_grant_is_one_shot(self):
        self.rec.write_resp = {"order_id": "o1", "remaining_count": 1, "fill_count": 0}
        _yes({"ticker": "KXA", "side": "yes", "count": 1, "price_cents": 40})
        body = {"ticker": "KXA", "side": "yes", "action": "buy", "count": 1, "type": "limit", "yes_price": 40}
        client.post("/portfolio/orders", body)
        with self.assertRaises(client.ConfirmationRequired):
            client.post("/portfolio/orders", body)
        self.assertEqual(len(self.rec.writes), 1)


class AgentAndMenuPaths(_Env):
    def test_agent_packet_without_confirmation_is_parked(self):
        r = orders.place_agent(dict(SINGLE))
        self.assertFalse(r["ok"])
        self.assertTrue(r.get("awaiting_confirmation"))
        self.assertEqual(self.rec.calls, [], "nothing at all reaches Kalshi before the user says yes")

    def test_agent_packet_fake_yes_is_parked(self):
        r = orders.place_agent(dict(SINGLE), confirm=lambda t: True)
        self.assertTrue(r.get("awaiting_confirmation"))
        self.assertEqual(self.rec.writes, [])

    def test_agent_packet_prompt_no_is_parked(self):
        r = orders.place_agent(dict(SINGLE), confirm=lambda t: confirm.ask_yes_no(t, input_fn=lambda _: "no", out=lambda *_: None))
        self.assertTrue(r.get("awaiting_confirmation"))
        self.assertEqual(self.rec.writes, [])

    def test_agent_packet_sends_once_after_owner_yes(self):
        self.rec.write_resp = {"order_id": "o1", "remaining_count": 2, "fill_count": 0}
        r = orders.place_agent(dict(SINGLE), confirm=_yes)
        self.assertTrue(r["ok"], r)
        self.assertEqual(len(self.rec.writes), 1)
        self.assertIsNone(confirm.active_grant(), "grant consumed")

    def test_grant_for_another_ticket_does_not_cover_this_one(self):
        _yes(dict(SINGLE, packet_id="other", id="other"))
        r = orders.place_agent(dict(SINGLE))
        self.assertTrue(r.get("awaiting_confirmation"))
        self.assertEqual(self.rec.writes, [])

    def test_combo_quote_accept_needs_confirmation(self):
        r = orders.place_agent({"packet_id": "gate-c1", "decision": "BET", "quote_id": "q1", "side": "yes",
                                "legs": [{"market_ticker": "A", "event_ticker": "EA"}, {"market_ticker": "B", "event_ticker": "EB"}],
                                "limit_price_cents": 20, "count": 1})
        self.assertTrue(r.get("awaiting_confirmation"))
        self.assertEqual(self.rec.writes, [])

    def test_menu_combo_accept_with_fake_yes_never_sends(self):
        r = combos.accept("r1", "q1", "yes", 0.2, 1, "KXCOMBO", confirm=lambda t: True)
        self.assertFalse(r["ok"])
        self.assertEqual(self.rec.writes, [])

    def test_menu_cancel_with_fake_yes_never_sends(self):
        r = orders.cancel("o1", confirm=lambda t: True)
        self.assertFalse(r["ok"])
        self.assertEqual(self.rec.writes, [])

    def test_boot_recovery_reads_only_and_never_resends(self):
        orders._ledger_put("gate-boot", kind="single", ticker="KXA", side="yes", client_order_id="c1", state="sending",
                           baseline_position=0, limit_price_cents=40, count=1, pid=999999)
        with patch.object(orders, "_pid_alive", lambda pid: False):
            out = orders.recover_unfinished()
        self.assertEqual(out["checked"], 1)
        self.assertEqual(self.rec.writes, [], "boot recovery may read Kalshi, never write")
        self.assertTrue(all(c[0] == "GET" for c in self.rec.calls))
        r = orders.place_agent({"packet_id": "gate-boot", "decision": "BET", "ticker": "KXA", "side": "yes", "limit_price_cents": 40, "count": 1})
        self.assertTrue(r.get("awaiting_confirmation"), "a recovered 'clear' ticket still needs a new confirmation")
        self.assertEqual(self.rec.writes, [])


class IntakeSchedulerChair(_Env):
    def setUp(self):
        super().setUp()
        (self.d / "orders").mkdir()
        self.patches = [patch.object(LB, "_market", lambda tk: {"ticker": tk, "title": tk, "status": "active", "yes_bid": 38, "yes_ask": 40}),
                        patch.object(LB, "check", lambda *a, **k: {"ok": True}),
                        patch.object(LB, "stake_zone", lambda: {"min_usd": None, "max_usd": None}),
                        patch.object(LB, "_lock_and_cap", lambda *a, **k: None),
                        patch.object(LB, "_injury_gate", lambda *a, **k: None),
                        patch.object(LB, "attach_locked_sheet", lambda *a, **k: None),
                        patch.object(LB, "lb_receipt_hooks", lambda *a, **k: None),
                        patch.object(LB, "order_alert", lambda *a, **k: None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        super().tearDown()

    def _drop(self, rid="gate-i1", **kw):
        req = dict({"id": rid, "type": "order", "legs": [{"ticker": "KXA", "side": "yes"}], "limit_price_cents": 40, "count": 2, "p_model": 0.6}, **kw)
        (self.d / "orders" / f"{rid}.json").write_text(json.dumps(req), encoding="utf-8")
        return req

    def test_intake_parks_order_in_pending(self):
        self._drop()
        rcs = LB.once(dry=False)
        self.assertEqual([r["status"] for r in rcs], ["awaiting_confirmation"])
        self.assertTrue((self.d / "pending" / "gate-i1.json").exists())
        self.assertEqual(self.rec.writes, [])
        self.assertFalse(LB._seen("gate-i1"), "a parked ticket is not burned; it can still be confirmed")

    def test_intake_sell_close_amend_cancel_are_parked(self):
        with patch.object(LB.account, "positions", lambda: [{"ticker": "KXA", "position": 5}]), \
                patch.object(LB, "_order", lambda oid: {"ticker": "KXA", "side": "yes", "status": "resting", "remaining_count": 1, "yes_price": 40}):
            for i, req in enumerate(({"type": "sell", "ticker": "KXA", "side": "yes", "limit_price_cents": 50, "count": 1},
                                     {"type": "close", "ticker": "KXA", "limit_price_cents": 50},
                                     {"type": "amend", "order_id": "o1", "limit_price_cents": 41},
                                     {"type": "decrease", "order_id": "o1", "reduce_by": 1},
                                     {"type": "cancel", "order_id": "o1"})):
                rc = LB.handle(dict(req, id=f"gate-w{i}"), dry=False)
                self.assertEqual(rc["status"], "awaiting_confirmation", req)
        self.assertEqual(self.rec.writes, [])

    def test_no_auto_retry_in_public_build(self):
        self._drop("gate-r1")
        calls = []
        real = orders.place_agent

        def spy(p, confirm=None):
            calls.append(p.get("id"))
            return real(p, confirm=confirm)
        with patch.object(orders, "place_agent", spy):
            LB.once(dry=False)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.rec.writes, [])

    def test_scheduler_orders_lane_never_sends(self):
        self._drop("gate-cad")
        with patch.object(LB, "slate_tunables", lambda: {"agent_execution_enabled": True}), \
                patch.object(LB, "ROOT", self.d), patch.object(LB, "watch", lambda: None):
            (self.d / "comms" / "orders").mkdir(parents=True)
            (self.d / "comms" / "orders" / "marker.json").write_text("{}")
            LB._orders_inner()
        self.assertTrue((self.d / "pending" / "gate-cad.json").exists())
        self.assertEqual(self.rec.writes, [])

    def _park(self, rid="gate-i1", **kw):
        self._drop(rid, **kw)
        LB.once(dry=False)
        self.assertTrue((self.d / "pending" / f"{rid}.json").exists())

    def _receipt(self, rid="gate-i1"):
        return json.loads((self.d / "relay" / f"receipt_{rid}.json").read_text(encoding="utf-8"))

    def test_confirm_list_sends_nothing(self):
        self._park()
        self.assertEqual(LB.confirm_cli([]), 0)
        self.assertTrue((self.d / "pending" / "gate-i1.json").exists())
        self.assertEqual(self.rec.writes, [])

    def test_confirm_yes_sends_exactly_one(self):
        self._park()
        self.rec.write_resp = {"order_id": "o9", "remaining_count": 2, "fill_count": 0}
        with patch.object(LB, "record", lambda rc: None):
            out = LB.confirm_pending(["gate-i1"], approve=True, out=lambda *_: None)
        self.assertEqual(out[0]["status"], "resting", out)
        self.assertEqual(len(self.rec.writes), 1)
        self.assertFalse((self.d / "pending" / "gate-i1.json").exists())
        self.assertIsNone(confirm.active_grant(), "no grant is left behind")
        rc = self._receipt()
        self.assertEqual(rc["status"], "resting", "the receipt holds the final status")
        self.assertIn("awaiting_confirmation", [h.get("status") for h in rc.get("history", [])])

    def test_confirm_yes_is_single_use(self):
        self._park()
        self.rec.write_resp = {"order_id": "o9", "remaining_count": 2, "fill_count": 0}
        with patch.object(LB, "record", lambda rc: None):
            LB.confirm_pending(["gate-i1"], approve=True, out=lambda *_: None)
            again = LB.confirm_pending(["gate-i1"], approve=True, out=lambda *_: None)
        self.assertEqual(again, [])
        self.assertEqual(len(self.rec.writes), 1, "a second yes for the same id sends nothing")

    def test_confirm_yes_needs_exactly_one_id(self):
        self._park("gate-a")
        self._park("gate-b")
        self.assertEqual(LB.confirm_pending(None, approve=True, out=lambda *_: None), [])
        self.assertEqual(LB.confirm_cli(["--yes"]), 2)
        self.assertEqual(self.rec.writes, [])
        self.assertTrue((self.d / "pending" / "gate-a.json").exists() and (self.d / "pending" / "gate-b.json").exists())

    def test_confirm_no_declines_and_writes_receipt(self):
        self._park()
        self.assertEqual(LB.confirm_cli(["gate-i1", "--no"]), 0)
        self.assertFalse((self.d / "pending" / "gate-i1.json").exists())
        self.assertEqual(self._receipt()["status"], "declined")
        self.assertTrue(LB._seen("gate-i1"))
        self.assertEqual(self.rec.writes, [])

    def test_deny_alias(self):
        self._park()
        self.assertEqual(LB.deny_cli(["gate-i1"]), 0)
        self.assertEqual(self._receipt()["status"], "declined")
        self.assertEqual(self.rec.writes, [])

    def test_unknown_id_sends_nothing(self):
        self._park()
        msgs = []
        self.assertEqual(LB.confirm_pending(["nope"], approve=True, out=msgs.append), [])
        self.assertEqual(LB.confirm_cli(["nope", "--yes"]), 1)
        self.assertTrue(any("unknown id" in m for m in msgs), msgs)
        self.assertEqual(self.rec.writes, [])
        self.assertTrue((self.d / "pending" / "gate-i1.json").exists())

    def test_expired_ticket_is_never_sent(self):
        self._park()
        old = __import__("time").time() - 3 * 3600
        os.utime(self.d / "pending" / "gate-i1.json", (old, old))
        with patch.object(LB, "pending_expiry_min", lambda: 60.0):
            out = LB.confirm_pending(["gate-i1"], approve=True, out=lambda *_: None)
        self.assertEqual(out, [])
        self.assertEqual(self.rec.writes, [])
        self.assertFalse((self.d / "pending" / "gate-i1.json").exists())
        self.assertEqual(self._receipt()["status"], "expired")

    def test_risk_limits_still_block_an_approved_ticket(self):
        self._park()
        def blocked(*a, **k):
            raise LB.RiskReject("max_open_exposure: over the cap")
        with patch.object(LB, "check", blocked):
            out = LB.confirm_pending(["gate-i1"], approve=True, out=lambda *_: None)
        self.assertNotIn(out[0]["status"], ("resting", "filled"), out)
        self.assertEqual(self.rec.writes, [])
        self.assertTrue((self.d / "pending" / "gate-i1.json").exists(), "a blocked ticket stays parked")
        self.assertIsNone(confirm.active_grant())

    def test_kill_switch_blocks_an_approved_ticket(self):
        self._park()
        with patch.object(orders, "agent_enabled", lambda: False):
            out = LB.confirm_pending(["gate-i1"], approve=True, out=lambda *_: None)
        self.assertNotIn(out[0]["status"], ("resting", "filled"), out)
        self.assertEqual(self.rec.writes, [])

    def test_menu_prompt_no_keeps_it_pending(self):
        self._park()
        out = LB.confirm_pending(input_fn=lambda _: "no", out=lambda *_: None)
        self.assertEqual(out[0]["status"], "awaiting_confirmation")
        self.assertTrue((self.d / "pending" / "gate-i1.json").exists())
        self.assertEqual(self.rec.writes, [])

    def test_menu_prompt_yes_sends_one(self):
        self._park()
        self.rec.write_resp = {"order_id": "o9", "remaining_count": 2, "fill_count": 0}
        with patch.object(LB, "record", lambda rc: None):
            out = LB.confirm_pending(input_fn=lambda _: "yes", out=lambda *_: None)
        self.assertEqual(out[0]["status"], "resting", out)
        self.assertEqual(len(self.rec.writes), 1)

    def test_dry_run_does_not_burn_the_id(self):
        self._drop("gate-d1")
        rcs = LB.once(dry=True)
        self.assertEqual([r["status"] for r in rcs], ["validated"], rcs)
        self.assertFalse(LB._seen("gate-d1"), "a dry run never burns the id")
        self.assertEqual(self.rec.writes, [])

    def test_quote_ticket_is_parked_and_sends_nothing(self):
        with patch.object(LB, "validate_combo", lambda legs: ("KXCOL", [{"market_ticker": l["ticker"], "event_ticker": "E" + l["ticker"], "side": "yes"} for l in legs])), \
                patch.object(LB, "_combo_size_check", lambda *a, **k: "regular", create=True):
            rc = LB.handle({"id": "gate-q1", "type": "quote", "legs": [{"ticker": "KXA", "side": "yes"}, {"ticker": "KXB", "side": "yes"}], "contracts": 1}, dry=False)
        self.assertEqual(rc["status"], "awaiting_confirmation", rc)
        self.assertEqual(self.rec.writes, [], "no combo create and no RFQ before your yes")

    def test_chair_is_suggest_confirm_in_public_build(self):
        cfg = json.loads((ROOT / "config" / "chair_workflow.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["mode"], "suggest_confirm")
        src = (ROOT / "line_bookie.py").read_text(encoding="utf-8")
        self.assertIn("if _kc_confirm.PUBLIC_BUILD:\n        mode = 'suggest_confirm'", src)

    def test_public_defaults(self):
        t = json.loads((ROOT / "config" / "bookie_tunables.json").read_text(encoding="utf-8-sig"))
        # public build ships automated (scheduler + agent execution + coach auto); the per-ticket gate is the brake
        self.assertIs(t["agent_execution_enabled"]["value"], True)
        self.assertIs(t["cadence_enabled"]["value"], True)
        self.assertIs(t["coach_mode_enabled"]["value"], True)
        self.assertEqual(t["coach_provider"]["value"], "auto")
        self.assertIs(t["lane_weather"]["value"], True)
        self.assertIs(confirm.PUBLIC_BUILD, True)
        self.assertEqual(confirm.GRANT_TTL_S, 180)
        self.assertLessEqual(t["lottery_combo_max_legs"]["value"], 15)
        self.assertLessEqual(t["regular_combo_max_legs"]["value"], 6)
        fav = json.loads((ROOT / "config" / "favorites.json").read_text(encoding="utf-8"))
        self.assertEqual((fav["nba"], fav["soccer"]), ([], []))
        for k in ("agent_execution_enabled", "cadence_enabled", "coach_mode_enabled"):
            self.assertIs(LB.TUNABLE_DEFAULTS[k]["value"], True, k)
            self.assertIs(LB.TUNABLE_DEFAULTS[k]["value"], t[k]["value"], k)
        self.assertEqual(LB.TUNABLE_DEFAULTS["coach_provider"]["value"], "auto")

    def test_coach_auto_live_only_with_a_key(self):
        with patch.object(LB, "slate_tunables", lambda: {"coach_provider": "auto"}), patch.object(LB, "_env", lambda: {}), \
                patch.dict(os.environ, {"XAI_API_KEY": "", "GROK_API_KEY": "", "THEXAIAPI_KEY": "", "OLLAMA_URL": "", "OLLAMA_BASE_URL": "", "OLLAMA_LOCAL_URL": ""}):
            self.assertEqual(LB._coach_mode(None), "heuristic")
        with patch.object(LB, "slate_tunables", lambda: {"coach_provider": "auto"}), patch.object(LB, "_env", lambda: {"XAI_API_KEY": "x"}), \
                patch.dict(os.environ, {"XAI_API_KEY": "", "GROK_API_KEY": "", "THEXAIAPI_KEY": "", "OLLAMA_URL": "", "OLLAMA_BASE_URL": "", "OLLAMA_LOCAL_URL": ""}):
            self.assertEqual(LB._coach_mode(None), "live")
        self.assertEqual(LB._coach_mode("off"), "heuristic")

    def test_manual_menu_inbox_is_thread_local(self):
        import threading
        base = LB.agent_inbox_dir()
        seen = {}
        with tempfile.TemporaryDirectory() as td:
            LB._INBOX_TLS.inbox = Path(td)
            try:
                t = threading.Thread(target=lambda: seen.setdefault("other", LB.agent_inbox_dir()))
                t.start(); t.join()
                self.assertEqual(LB.agent_inbox_dir(), Path(td))
            finally:
                LB._INBOX_TLS.inbox = None
        self.assertEqual(seen["other"], base)          # the scheduler thread never sees the menu's test folder
        self.assertEqual(LB.agent_inbox_dir(), base)
        src = (ROOT / "line_bookie.py").read_text(encoding="utf-8")
        body = src[src.index("def slate_build("):src.index("def _build(")]
        self.assertNotIn("P.inbox =", body)
        self.assertNotIn("os.environ[", body)
        self.assertIn("inbox = None if dest == '2' else ROOT / 'diag' / 'slate_test'", src)

    def test_parked_ticket_is_surfaced(self):
        calls = []
        with patch.object(LB, "lb_write_report", lambda *a, **k: calls.append(a)), patch.object(LB, "bookie_log", lambda m: calls.append(m)):
            LB._surface_pending({"id": "t1"}, {"id": "t1", "limit_price_cents": 40, "count": 2})
        self.assertTrue(any(isinstance(c, tuple) and c[0] == "confirm_needed" for c in calls), calls)
        self.assertTrue(any(isinstance(c, str) and "t1" in c for c in calls), calls)


class DryRunRisk(_Env):
    def test_dry_run_without_a_readable_account_skips_account_rules(self):
        def boom():
            raise RuntimeError("no key")
        with patch.object(LB, "risk_limits_context", boom):
            LB._RISK_TLS.dry = True
            try:
                info = LB.check({"p_model": 0.9}, 40, 2, [{"ticker": "KXA"}])
            finally:
                LB._RISK_TLS.dry = False
            self.assertIn("skipped_account_rules", info)
            with self.assertRaises(LB.RiskReject):          # a real send still fails closed
                LB.check({"p_model": 0.9}, 40, 2, [{"ticker": "KXA"}])


if __name__ == "__main__":
    unittest.main(verbosity=2)
