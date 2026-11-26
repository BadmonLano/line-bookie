"""2026-11-12 live betting unlock: live-game eligibility. Offline, sockets forbidden, writes sandboxed."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import sys, tempfile, shutil, socket, json, unittest, os
from pathlib import Path
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace, ModuleType
ROOT = Path(__file__).resolve().parents[1]
TEMP = tempfile.TemporaryDirectory(prefix="lb-live-"); BOX = Path(TEMP.name)
(BOX / "config").mkdir(); shutil.copy2(ROOT / "config" / "risk_limits.json", BOX / "config" / "risk_limits.json")
def forbidden(*a, **kw): raise AssertionError("NETWORK/EXECUTION FORBIDDEN")
socket.socket = forbidden; socket.create_connection = forbidden
kc = ModuleType("kalshi_client")
kc.client = SimpleNamespace(KalshiError=RuntimeError, get=forbidden, post=forbidden)
kc.markets = SimpleNamespace(market=forbidden, yes_bid=lambda m: m.get("yes_bid"), yes_ask=lambda m: m.get("yes_ask"))
kc.account = SimpleNamespace(balance=forbidden, positions=forbidden, resting_orders=forbidden)
kc.orders = SimpleNamespace(place_agent=forbidden, place=forbidden, agent_enabled=lambda: False)
kc.combos = SimpleNamespace(sports_collection=forbidden, collection=forbidden, create=forbidden, rfq=forbidden)
sys.modules.setdefault("kalshi_client", kc)
sys.modules.setdefault("bookie_odds", ModuleType("bookie_odds"))
os.environ["LB_ROOT"] = str(BOX)
os.environ["LB_LEG_POOL"] = str(BOX / "state" / "leg_pool.json")
import line_bookie as LB
PRUNE = LB.leg_pool.prune  # the real function (other suite modules monkeypatch LB.prune in the shared process)
T = datetime(2026, 11, 12, 19, 0, tzinfo=timezone.utc)
TK = "KXNBAPTS-26NOV12DETWAS-DETCCUNNINGHAM2-25"
def line(tk=TK, q=.7, p=50): return dict(ticker=tk, label="Cade Cunningham points", status="open", sim_p=q, kalshi_ask=p, strike=25)
def packet(tip): return dict(game_key="nba:DETWAS", tip=tip.isoformat(), lines=[line()])

class LiveEligibility(unittest.TestCase):
    def setUp(self):
        self._lc, self._M, self._g = LB.live_check, LB.M, LB.live_window_games
        os.environ["LB_ROOT"] = str(BOX); os.environ["LB_LEG_POOL"] = str(BOX / "state" / "leg_pool.json")
    def tearDown(self):
        LB.live_check, LB.M, LB.live_window_games = self._lc, self._M, self._g

    def stub(self, joint=.6, status="active", ask=40, bid=38):
        LB.live_check = lambda legs, now=None: {"joint_p": joint, "legs": legs, "any_live": True}
        LB.M = SimpleNamespace(market=lambda t: {"ticker": t, "status": status, "yes_ask": ask, "yes_bid": bid},
                               yes_ask=lambda m: m.get("yes_ask"), yes_bid=lambda m: m.get("yes_bid"))

    # boundary: in-game candidates are re-priced, not blocked
    def test_pregame_unchanged_no_live_call(self):
        def boom(c): raise AssertionError("live re-price must not run pregame")
        x = LB.sports_boundary.decision(packet(T + timedelta(minutes=10)), risk_check=lambda c: None, current=T, live=boom)
        self.assertIsNotNone(x["recommendation"]); self.assertNotIn("in_game", x)
    def test_in_game_candidate_is_live_repriced(self):
        rp = lambda c: dict(c, p_model=.55, price_c=41, live_repriced=True)
        x = LB.sports_boundary.decision(packet(T - timedelta(minutes=20)), risk_check=lambda c: None, current=T, live=rp)
        self.assertTrue(x["in_game"]); r = x["recommendation"]
        self.assertTrue(r["live_repriced"]); self.assertEqual((r["p_model"], r["price_c"]), (.55, 41))
    def test_in_game_closed_market_blocks_candidate_only(self):
        def closed(c): raise LB.LiveReject("market closed")
        x = LB.sports_boundary.decision(packet(T - timedelta(minutes=20)), risk_check=lambda c: None, current=T, live=closed)
        self.assertIsNone(x["recommendation"]); self.assertEqual(x["attempts"][0]["block"], "live_reprice: market closed")
    def test_in_game_without_repricer_refuses(self):
        x = LB.sports_boundary.decision(packet(T), risk_check=lambda c: None, current=T)
        self.assertEqual(x["attempts"][0]["block"], "in_game_live_reprice_required")
    def test_combo_joint_replaced_by_live_joint(self):
        seen = {}
        def rp(c): seen["in"] = c["p_model"]; return dict(c, p_model=.3)
        pk = packet(T - timedelta(minutes=5)); pk["lines"] = [line(), line("KXNBAREB-26NOV12DETWAS-DETATHOMPSON9-8", .7)]
        def risk(c):
            if not c.get("combo"): raise ValueError("single_not_selected")
        x = LB.sports_boundary.decision(pk, risk_check=risk, validate=lambda l: "COL", joint=lambda l: {"joint_p": .5, "unsupported": []},
                                        quote=lambda l: {"fresh": True, "status": "open", "price_c": 20}, current=T, live=rp)
        combos = [a for a in x["attempts"] if a.get("candidate", {}).get("combo")]
        if combos:
            self.assertEqual(seen["in"], .5); self.assertEqual(combos[0]["candidate"]["p_model"], .3)

    # live_reprice itself
    def test_live_reprice_open_market(self):
        self.stub(joint=.6, ask=40)
        c = LB.live_reprice({"ticker": TK, "side": "yes", "p_model": .7, "price_c": 50})
        self.assertEqual(c["p_model"], round(.6 * LB.LIVE_P_HAIRCUT, 4)); self.assertEqual(c["price_c"], 40)
        self.assertTrue(c["live_repriced"]); self.assertEqual(c["live_market_status"], "active")
    def test_live_reprice_no_side_uses_bid(self):
        self.stub(bid=38); self.assertEqual(LB.live_reprice({"ticker": TK, "side": "no"})["price_c"], 62)
    def test_live_reprice_closed_market_rejects(self):
        for st in ("closed", "settled", "finalized"):
            self.stub(status=st)
            with self.assertRaises(LB.LiveReject): LB.live_reprice({"ticker": TK, "side": "yes"})
    def test_live_reprice_no_ask_rejects(self):
        self.stub(ask=None)
        with self.assertRaises(LB.LiveReject): LB.live_reprice({"ticker": TK, "side": "yes"})
    def test_live_reprice_dead_leg_propagates(self):
        def dead(legs, now=None): raise LB.LiveReject("leg dead")
        LB.live_check = dead
        with self.assertRaises(LB.LiveReject): LB.live_reprice({"ticker": TK, "side": "yes"})
    def test_live_reprice_no_joint_rejects(self):
        self.stub(joint=None)
        with self.assertRaises(LB.LiveReject): LB.live_reprice({"ticker": TK, "side": "yes"})

    # leg pool no longer drops at tip
    def _pool(self, tip):
        LB.leg_pool__save({"games": {}, "legs": {TK: {"ticker": TK, "tip": tip.isoformat(), "edge_c": 5}}})
    def test_prune_keeps_live_game_and_flags(self):
        now = datetime.now(LB.ET); self._pool(now - timedelta(minutes=30))
        g = {"DETWAS": {"away": "DET", "home": "WAS", "state": "in", "period": 2, "clock": 300.0}}
        self.assertEqual(PRUNE(now, games=g), 0); self.assertTrue(LB.leg_pool__load()["legs"][TK]["live"])
    def test_prune_drops_final_game(self):
        now = datetime.now(LB.ET); self._pool(now - timedelta(hours=2))
        g = {"DETWAS": {"away": "DET", "home": "WAS", "state": "post", "period": 4, "clock": 0.0}}
        self.assertEqual(PRUNE(now, games=g), 1)
    def test_prune_no_live_data_falls_back_to_4h(self):
        now = datetime.now(LB.ET)
        LB.live_window_games = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("espn down"))
        self._pool(now - timedelta(hours=1)); self.assertEqual(PRUNE(now), 0)
        self._pool(now - timedelta(hours=5)); self.assertEqual(PRUNE(now), 1)
    def test_prune_keeps_pregame(self):
        now = datetime.now(LB.ET); self._pool(now + timedelta(hours=1)); self.assertEqual(PRUNE(now, games={}), 0)

    # intake: slate-window gate removed, live_check is the in-game gate
    def test_intake_lock_has_no_window_gate(self):
        import inspect
        src = inspect.getsource(LB._lock_and_cap)
        self.assertNotIn("window_open(", src); self.assertIn("live_check(legs)", src)


class LiveScoreboardUrl(unittest.TestCase):
    def test_live_scoreboard_url_not_shadowed(self):
        import line_bookie as LB
        self.assertIsInstance(LB.LIVE_SB_URL, str)
        self.assertIn("{d}", LB.LIVE_SB_URL)


class LivePlayerBoxReprice(unittest.TestCase):
    """live_check uses the live PLAYER box (stat, minutes, fouls), not just the score."""
    def setUp(self):
        import line_bookie as LB
        self.LB = LB
        self.saved = {k: getattr(LB, k) for k in ("live_window_games", "live_window__box", "_event_markets", "combo_price_load", "M")}
        G = {"DALMIN": {"id": "1", "away": "DAL", "home": "MIN", "state": "in", "period": 3, "clock": 360.0, "score": {"away": 70, "home": 75}, "detail": "6:00 - 3rd"}}
        LB.live_window_games = lambda day=None: G
        self.box = {"Anthony Edwards": {"dnp": False, "ejected": False, "PTS": "30", "MIN": "28", "PF": "2"},
                    "Rudy Gobert": {"dnp": False, "ejected": False, "REB": "6", "MIN": "25", "PF": "2"}}
        LB.live_window__box = lambda gid: self.box
        LB._event_markets = lambda ev: [{"ticker": "X-MIN", "yes_sub_title": "Minnesota"}, {"ticker": "X-DAL", "yes_sub_title": "Dallas"}]
        n = LB.bookie_odds_norm
        LB.combo_price_load = lambda h, a: {"keys": ["pts", "reb", "ast", "tpm", "stl", "blk", "min", "pm"],
            "players": {n("Anthony Edwards"): [[28, 5, 4, 3, 1, 0, 36, 5]] * 50, n("Rudy Gobert"): [[12, 12, 1, 0, 0, 2, 30, 3]] * 50}}
        subs = {"KXNBAPTS-26NOV12DALMIN-MINAEDWARDS5-25": "Anthony Edwards: 25+", "KXNBAREB-26NOV12DALMIN-MINRGOBERT27-8": "Rudy Gobert: 8+"}
        class _M:
            market = staticmethod(lambda tk: {"yes_sub_title": subs[tk], "status": "active", "yes_ask": 50, "yes_bid": 48})
            yes_ask = staticmethod(lambda m: m.get("yes_ask")); yes_bid = staticmethod(lambda m: m.get("yes_bid"))
        LB.M = _M
        import kalshi_client.markets as KM
        from unittest.mock import patch
        self._p = [patch.object(KM, "market", _M.market), patch.object(KM, "yes_ask", _M.yes_ask), patch.object(KM, "yes_bid", _M.yes_bid)]
        for x in self._p: x.start()
    def tearDown(self):
        for x in self._p: x.stop()
        for k, v in self.saved.items(): setattr(self.LB, k, v)
    def test_hit_leg_locked_and_open_leg_priced_from_player_minutes(self):
        lc = self.LB.live_check([{"ticker": "KXNBAPTS-26NOV12DALMIN-MINAEDWARDS5-25", "side": "yes"}, {"ticker": "KXNBAREB-26NOV12DALMIN-MINRGOBERT27-8", "side": "yes"}])
        self.assertEqual([x["ticker"] for x in lc["locked"]], ["KXNBAPTS-26NOV12DALMIN-MINAEDWARDS5-25"])
        gob = [x for x in lc["live"] if not x.get("locked")][0]
        self.assertEqual((gob["cur"], gob["min_played"]), (6.0, 25.0))
        self.assertEqual(lc["joint_p"], 1.0)   # 6 + 12 x 5.6/30 = 8.24 >= 8 in every run
    def test_foul_trouble_cuts_remaining_minutes(self):
        self.box["Rudy Gobert"]["PF"] = "5"   # 6 + 12 x 3.4/30 = 7.3 < 8 -> dead
        with self.assertRaises(self.LB.LiveReject):
            self.LB.live_check([{"ticker": "KXNBAREB-26NOV12DALMIN-MINRGOBERT27-8", "side": "yes"}])
    def test_reprice_refuses_all_locked(self):
        with self.assertRaises(self.LB.LiveReject):
            self.LB.live_reprice({"ticker": "KXNBAPTS-26NOV12DALMIN-MINAEDWARDS5-25", "side": "yes"})


if __name__ == "__main__":
    unittest.main()