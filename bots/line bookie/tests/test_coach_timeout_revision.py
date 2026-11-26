"""2026-11-12 coach timeout revision: reserve rule, revision replaces plan, failure fallback, single coached game output."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import copy, json, os, sys, tempfile, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "basketball" / "micro"))
os.environ["LB_ORDERS_LOCK"] = "1"; os.environ["BB_NO_SLIDER_LOG"] = "1"; os.environ["BB_NO_CONFIDENCE_LOG"] = "1"
TMP = tempfile.TemporaryDirectory(prefix="lb-coachrev-")
os.environ["BB_COACH_SIDES"] = str(Path(TMP.name) / "coach_sides.jsonl")
os.environ["LB_CARDS_ROOT"] = TMP.name
import jgame as J, realgame as R, coach_brief as CB, providers as PV
CB.LOG = Path(TMP.name) / "coach.log"   # keep test notes out of the real basketball\logs\coach.log

REVISED = {"levers": [{"do": "pace", "dir": "up"}, {"do": "lock_in"}], "timeouts": [{"if": "run", "n": 10, "lever": {"do": "lock_in"}}],
           "rotation": [], "foul_trouble": "ride", "closing": [], "why": "test revision"}


@lb_test_sandbox.needs('basketball/data/teams/celtics/players', 'basketball/data/teams/knicks/players')
class Engine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.h = J.load_playbook("celtics"); cls.a = J.load_playbook("knicks"); cls.lg = J.league_context(["celtics", "knicks"])
        rules = {s: [{"if": "run", "n": 6, "lever": {"do": "lock_in"}}, {"if": "down", "n": 3, "lever": {"do": "lock_in"}}] for s in R.SIDES}
        cls.rules = rules

    def court(self, coach):
        g = R.RealCourt(self.h, self.a, self.lg, seed=731, quiet=True, game_date="2026-11-10", rules=copy.deepcopy(self.rules), timeout_coach=coach)
        return g

    def test_reserve_rule_engine(self):
        g = self.court(None)
        g.quarter, g.clock = 2, 400.
        g.timeouts["home"] = 3; self.assertTrue(g.timeout_allowed("home"))
        g.timeouts["home"] = 2; self.assertFalse(g.timeout_allowed("home"))
        g.quarter, g.clock = 4, 301.; self.assertFalse(g.timeout_allowed("home"))
        g.clock = 300.; self.assertTrue(g.timeout_allowed("home"))
        g.quarter, g.clock, g.timeouts["home"] = 5, 290., 1; self.assertTrue(g.timeout_allowed("home"))
        g.timeouts["home"] = 0; self.assertFalse(g.timeout_allowed("home"))

    def test_reserve_holds_through_a_full_game(self):
        seen = []
        def coach(side, st):
            seen.append(st); return {"ok": True, "plan": copy.deepcopy(REVISED), "call": {"model": "t"}}
        g = self.court(coach); r = g.play()
        self.assertTrue(r["timeout_calls"])
        for t in r["timeout_calls"]:
            late = t["quarter"] > 4 or (t["quarter"] == 4 and int(t["clock"].split(":")[0]) * 60 + int(t["clock"].split(":")[1]) <= 300)
            if not late:
                self.assertGreaterEqual(t["timeouts_left"], R.RESERVE_TIMEOUTS, t)
        st = seen[0]
        for k in ("score", "clock", "quarter", "possessions", "team_fouls", "bonus", "players", "timeouts_remaining", "plan", "foul_trouble", "reserve_rule"):
            self.assertIn(k, st)

    def test_revision_replaces_plan(self):
        def coach(side, st):
            return {"ok": True, "plan": copy.deepcopy(REVISED), "call": {"model": "t", "seconds": 0.1}}
        g = self.court(coach); r = g.play()
        t = r["timeout_calls"][0]
        self.assertTrue(t["ok"]); self.assertEqual(t["new_plan"]["why"], "test revision"); self.assertNotEqual(t["old_plan"], t["new_plan"])
        side = t["side"]
        self.assertEqual(r["final_plans"][side]["why"], "test revision")
        self.assertTrue(any(d["action"] == "timeout_revision" and d["status"] == "accepted" for d in r["decision_log"]))
        g2 = self.court(None); g2.quarter, g2.clock = 1, 600.
        g2.apply_plan("home", copy.deepcopy(REVISED))
        self.assertEqual(g2.policy_rules["home"], REVISED["timeouts"]); self.assertEqual(g2.foul_policy["home"], "ride")
        self.assertIsNone(g2.timeout_expiry["home"]); self.assertEqual(g2.plans["home"]["why"], "test revision")

    def test_failure_keeps_plan_and_logs(self):
        def coach(side, st):
            raise TimeoutError("model timed out")
        g = self.court(coach); before = copy.deepcopy(g.plans); r = g.play()
        self.assertTrue(r["timeout_calls"]); self.assertTrue(all(not t["ok"] and t["kept"] == "current_plan" for t in r["timeout_calls"]))
        self.assertTrue(r["coach_failures"]); self.assertIn("TimeoutError", r["coach_failures"][0]["error"])
        self.assertEqual(r["final_plans"], before)
        self.assertTrue(any(d["action"] == "coach_failure" for d in r["decision_log"]))

    def test_mc_has_no_live_calls(self):
        mc = R.monte_carlo(self.h, self.a, self.lg, sims=3, seed=1, rules=self.rules, game_date="2026-11-10")
        self.assertEqual(mc["featured_replay"]["timeout_calls"], [])


class Brief(unittest.TestCase):
    def test_reserve_rule_in_briefs(self):
        self.assertIn("last 2 timeouts", CB.SYSTEM); self.assertIn("last 2 timeouts", CB.TIMEOUT_SYSTEM)

    def test_timeout_revision_failure_has_no_fallback(self):
        calls = []
        def boom(side, system, user):
            calls.append(1); raise RuntimeError("down")
        CB.STUB_TIMEOUT = boom
        st = {"team": "home", "quarter": 2, "clock": "5:00", "score": {"you": 40, "opp": 44}, "margin": -4, "possessions": 90, "trigger": "t",
              "opp_run_since_last_timeout": 8, "timeouts_remaining": {"you": 5, "opp": 6}, "reserve_rule": "r", "team_fouls": {"you": 2, "opp": 3},
              "bonus": {"you_shoot_bonus": False, "opp_shoots_bonus": False}, "foul_trouble": [], "fouled_out": [], "foul_policy": "sit",
              "players": [], "opp_top": [], "plan": {"levers": [{"do": "ride_it_out"}], "timeouts": []}}
        r = CB.timeout_revision(st, {"provider": "stub", "model": "m", "persona": "grok"}, ["A B"])
        self.assertFalse(r["ok"]); self.assertEqual(len(calls), 1); self.assertEqual(r["call"]["provider"], "stub")
        CB.STUB_TIMEOUT = lambda s, sy, u: "not json"
        self.assertFalse(CB.timeout_revision(st, {"provider": "stub", "model": "m", "persona": "gork"}, ["A B"])["ok"])
        CB.STUB_TIMEOUT = lambda s, sy, u: json.dumps({"levers": [{"do": "feature", "player": "A B"}], "timeouts": [{"if": "late 3", "do": "lock_in"}],
                                                       "rotation": [{"player": "A B", "delta": 3}], "foul_trouble": "ride", "closing": []})
        ok = CB.timeout_revision(st, {"provider": "stub", "model": "m", "persona": "grok"}, ["A B"])
        self.assertTrue(ok["ok"]); self.assertEqual(ok["plan"]["rotation"], [{"player": "A B", "delta": 3}]); self.assertEqual(ok["plan"]["foul_trouble"], "ride")
        CB.STUB_TIMEOUT = None


class Identity(unittest.TestCase):
    def test_default_and_coin_flip(self):
        m = PV.coach_matchup({"grok_side": "home"}, config={})
        self.assertEqual((m["home"]["persona"], m["home"]["model"], m["away"]["persona"]), ("grok", "grok-4.7", "gork"))
        f = PV.coach_matchup({"grok_side": "away"}, config={})
        self.assertEqual((f["home"]["persona"], f["away"]["persona"]), ("gork", "grok"))
        self.assertEqual(PV.coach_line("away", "DET", m["away"]), "AWAY: DET coached by Gork (grok-4.7)")

    def test_config_swap_bedrock(self):
        m = PV.coach_matchup({"grok_side": "home"}, config={"away": {"provider": "bedrock", "model": "anthropic.claude-sonnet", "persona": "claude"}}, check_ready=False)   # identity swap only; no AWS keys in a fresh clone
        self.assertEqual(PV.coach_line("away", "DET", m["away"]), "AWAY: DET coached by Claude (anthropic.claude-sonnet)")


class SingleGame(unittest.TestCase):
    SRC = ROOT / "basketball" / "packets" / "games" / "20261112_182726_DET_at_WAS" / "sim.json"

    def test_single_coached_game_output(self):
        if not self.SRC.exists():
            self.skipTest("DET@WAS fixture packet not present")
        import gameflow as GF
        pkt = json.loads(self.SRC.read_text(encoding="utf-8")); pkt["dir"] = tempfile.mkdtemp(dir=TMP.name)
        CB.STUB = lambda side, system, user, attempt: json.dumps({"levers": [{"do": "ride_it_out"}], "timeouts": [{"if": "run 6", "do": "lock_in"}], "why": "stub"})
        CB.STUB_TIMEOUT = lambda s, sy, u: json.dumps({"levers": [{"do": "lock_in"}], "timeouts": [], "why": "stub rev"})
        try:
            out = GF._coach_game_single(pkt, provider="stub", sides={"how": "fixed", "seed": 0, "grok_side": "home", "grok": "WAS", "gork": "DET"})
        finally:
            CB.STUB = None; CB.STUB_TIMEOUT = None
        self.assertTrue(out["ok"], out.get("error")); self.assertEqual(out["layer"], "COACHED_GAME")
        self.assertIsInstance(out["home_score"], int); self.assertIsInstance(out["away_score"], int)
        self.assertIsNone(out["coached_mc"]); self.assertNotIn("mc", out)
        self.assertFalse((Path(pkt["dir"]) / "coached_mc_runs.json").exists())
        self.assertEqual(out["coach_identity"]["away"]["line"], "AWAY: DET coached by Gork (stub)")
        self.assertEqual(out["coach_identity"]["home"]["line"], "HOME: WAS coached by Grok (stub)")
        hdr = json.loads(Path(out["decision_log"]["path"]).read_text(encoding="utf-8"))["header"]
        self.assertIn("coached by Gork", hdr["away_coach"]); self.assertIn("last 2 timeouts", hdr["reserve_rule"])
        self.assertTrue(all(c.get("phase") in ("pregame", "timeout") for c in out["calls"]))
        self.assertTrue(str(out.get("card", "")).endswith(".png"))


if __name__ == "__main__":
    unittest.main()
