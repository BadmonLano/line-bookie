"""Offline plus/minus regressions. Run under the isolated, no-network write-guard harness."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import copy
import json
import os
import sys
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "basketball" / "micro"))
import line_bookie as LB
import jgame as J
import court as C
import plusminus as PM
import coach_brief as CB
import coachpack as CP
import brain2 as B2
import autopsy as A


class PlusMinusUnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="pm-unit-")
        self.addCleanup(self.tmp.cleanup)
        self.cover = patch.object(LB, "COVER", Path(self.tmp.name) / "coverage.jsonl")
        self.cover.start()
        self.addCleanup(self.cover.stop)

    def test_exact_stints_and_team_invariant(self):
        h = {n: {"pm": 0} for n in "abcdef"}
        a = {n: {"pm": 0} for n in "uvwxyz"}
        PM.credit(h, a, "abcde", "uvwxy", 3, True)
        PM.credit(h, a, "fbcde", "zvwxy", 2, False)
        self.assertEqual(h["a"]["pm"], 3)
        self.assertEqual(h["f"]["pm"], -2)
        self.assertEqual(a["u"]["pm"], -3)
        self.assertEqual(a["z"]["pm"], 2)
        self.assertEqual(sum(r["pm"] for r in h.values()), 5)
        self.assertEqual(sum(r["pm"] for r in a.values()), -5)

    def test_invalid_floor_refused_not_silently_undercredited(self):
        box = {n: {} for n in "abcde"}
        with self.assertRaises(ValueError):
            PM.credit(box, box, "aabcd", "abcde", 2, True)
        self.assertTrue(all(not x for x in box.values()))

    def test_context_is_small_bounded_and_noncausal(self):
        ctx = PM.context([{"name": "x", "pm": 1000}, {"name": "y", "pm": -1000}])
        self.assertEqual(ctx["weight"], .05)
        self.assertEqual(ctx["automatic_dial_weight"], 0)
        self.assertEqual([r["context_value"] for r in ctx["players"]], [.05, -.05])
        self.assertIn("NOT proof", ctx["note"])
        self.assertIn("from pm alone", ctx["note"])

    def test_missing_pm_unknown_not_clean_zero(self):
        rows = PM.context([{"name": "x"}, {"name": "y", "pm": float("nan")}])["players"]
        self.assertTrue(all(r["pm"] is None and r["context_value"] is None for r in rows))

    def test_legacy_samples_indices_preserved(self):
        self.assertEqual(J.PR_KEYS[:7], ("pts", "reb", "ast", "tpm", "stl", "blk", "min"))
        self.assertEqual(J.PR_KEYS[7], "pm")

    def test_signed_actual_pm_and_fg_parsing(self):
        self.assertEqual(LB.learnings__num("-12"), -12)
        self.assertEqual(LB.learnings__num("+8"), 8)
        self.assertEqual(LB.learnings__num("5-10"), 5)
        self.assertIsNone(LB.learnings__num("--"))

    def test_actual_box_canonical_pm(self):
        comp = {"competitors": [{"team": {"id": "1"}, "homeAway": "home"}]}
        doc = {"boxscore": {"players": [{"team": {"id": "1"}, "statistics": [{"labels": ["MIN", "+/-"], "athletes": [{"athlete": {"displayName": "x"}, "stats": ["20", "-12"]}]}]}]}}
        self.assertEqual(LB.learnings__box(doc, comp)["home"][0]["pm"], -12)

    def test_sim_vs_actual_layers_include_pm(self):
        p = {"box_home": [{"name": "x", "pm": 4}], "box_away": []}
        out = LB.autopsy_layers_build(p, {"home": [{"name": "x", "pm": -2}]})
        e = out["measured"]["raw_mc_player_errors"][0]["measured"]["pm"]
        self.assertEqual(e, {"predicted": 4, "actual": -2, "error": -6})
        self.assertIn("not proof", " ".join(out["caveats"]))

    def test_micro_autopsy_pm_and_missing(self):
        out = A._players([{"name": "x", "pm": 3}], [{"name": "x", "pm": -4}])[0]
        self.assertEqual((out["sim_pm"], out["real_pm"], out["err_pm"]), (3, -4, 7))
        missing = A._players([{"name": "x"}], [{"name": "x"}])[0]
        self.assertIsNone(missing["err_pm"])

    def test_micro_parse_actual_signed_pm(self):
        d = {"header": {"competitions": [{"status": {"type": {"completed": True}}, "competitors": [
            {"homeAway": "home", "team": {"abbreviation": "BOS"}, "score": "100"},
            {"homeAway": "away", "team": {"abbreviation": "NYK"}, "score": "101"}]}]},
            "boxscore": {"players": [{"team": {"abbreviation": "BOS"}, "statistics": [{"labels": ["MIN", "PTS", "+/-"], "athletes": [
                {"athlete": {"displayName": "x"}, "stats": ["20", "8", "-8"]}]}]}]}}
        self.assertEqual(A.parse_final(d)["home"]["players"][0]["pm"], -8)

    def test_players_table_preserves_box_coached_and_sample_pm(self):
        data = {"keys": list(J.PR_KEYS), "players": {"x": [[1,2,3,0,0,0,20,-4], [3,2,3,0,0,0,22,2]]}}
        pkt = {"box_home": [{"name": "x", "pts": 2, "pm": -1}], "coached_game": {"lines_home": [{"name": "x", "pm": 3}]}}
        with patch.object(LB, "combo_price_load", return_value=data):
            LB.stack_nba(pkt, "celtics", "knicks")
        r = pkt["players_table"]["home"][0]
        self.assertEqual((r["sim_box_mean"]["pm"], r["coached_game_line"]["pm"], r["sim_mean"]["pm"]), (-1, 3, -1))
        self.assertNotIn("pm", r["sim_probs"])

    def test_legacy_players_table_missing_samples_pm_not_fabricated(self):
        with patch.object(LB, "combo_price_load", return_value={"players": {"x": [[1,2,3,0,0,0]]}}):
            pkt = {"box_home": [{"name": "x"}]}
            LB.stack_nba(pkt, "a", "b")
        self.assertIsNone(pkt["players_table"]["home"][0]["sim_mean"]["pm"])

    def test_side_by_side_player_comparison_keeps_pm(self):
        import gameflow as GF
        rows=GF._key_lines([{"name":"x","pts":10,"pm":-3}], [{"name":"x","pts":12,"pm":2}], [])
        self.assertEqual((rows[0]["sim_pm"],rows[0]["coached_pm"]),(-3,2))

    def test_expectation_box_and_prompts_carry_pm(self):
        self.assertEqual(CP._box_line({"name": "x", "pm": -3})["pm"], -3)
        self.assertIn(PM.NOTE, B2.SYSTEM_ACTIONS)
        self.assertIn(PM.NOTE, B2.SYSTEM_GROK)
        self.assertEqual(B2.SYSTEM_GORK, B2.GORK_PREFIX + "\n\n" + B2.SYSTEM_ACTIONS)

    def test_pm_alone_never_moves_heuristic_dials(self):
        pkt = {"context": {}, "home": {"rotation": [{"name": "x", "usg": .2}], "ruled_out": []},
               "away": {"rotation": [], "ruled_out": []}, "plusminus_context": PM.context([{"name": "x", "pm": -999}])}
        self.assertFalse(J.dials_active(B2.get_dials(pkt, provider="heuristic")[0]))


@lb_test_sandbox.needs('basketball/data/teams/celtics/players', 'basketball/data/teams/knicks/players')
class AuthenticSimTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.h = J.load_playbook("celtics")
        cls.a = J.load_playbook("knicks")
        cls.lg = J.league_context(list(J.sim.load_teams_config()))
        cls.events = []
        cls.result = J.simulate_game(cls.h, cls.a, cls.lg, sims=50, seed=731, game_date="2026-11-06",
                                    apply_coaches=False, pm_observer=cls.events.append)
        assert "error" not in cls.result, cls.result

    def test_authentic_50_games_every_pm_equals_independent_stint_replay(self):
        r = self.result; keys = r["player_runs"]["keys"]; pi = keys.index("pm")
        replay = defaultdict(int)
        for e in self.events:
            sign = 1 if e["home_scored"] else -1
            for side in ("home", "away"):
                for n in e[side + "_five"]:
                    replay[e["run"], side, n] += e["points"] * sign * (1 if side == "home" else -1)
        for side in ("home", "away"):
            for name, runs in r["player_runs"][side].items():
                for i, row in enumerate(runs):
                    self.assertEqual(row[pi], replay[i, side, name], (i, side, name))

    def test_authentic_50_games_team_pm_invariant(self):
        r = self.result; pi = r["player_runs"]["keys"].index("pm")
        for i, (h, a) in enumerate(r["score_pairs"]):
            for side in ("home", "away"):
                total = sum(rows[i][pi] for rows in r["player_runs"][side].values())
                self.assertEqual(total, 5 * (h-a) * (1 if side == "home" else -1))

    def test_raw_coached_boxes_and_compact_coach_context(self):
        r = self.result
        pkt = {"home": "celtics", "away": "knicks", "home_score": r["home"], "away_score": r["away"],
               "box_home": r["lines_home"], "box_away": r["lines_away"], "date": "2026-11-06",
               "win_prob_home": r["win_prob_home"], "possessions_per_team": r["n_poss"]}
        c = CB.context("celtics", "knicks", True, pkt, self.h, self.a)
        self.assertTrue(c["plusminus_context"]["home"]["players"])
        self.assertTrue(all(x["pm"] is not None for x in c["plusminus_context"]["home"]["players"]))
        self.assertIn("+/- SUPPORTING CONTEXT", CB.render(c))
        expectation = {"box_home": r["lines_home"], "box_away": r["lines_away"]}
        b = B2.build_packet("celtics", "knicks", game_date="2026-11-06", sim_expectation=expectation)
        self.assertEqual(b["plusminus_context"]["home"]["automatic_dial_weight"], 0)

    def test_coached_mc_samples_preserve_pm(self):
        r=J.simulate_game(self.h,self.a,self.lg,sims=3,seed=123,game_date="2026-11-06",
                          dials={"home":{"usage_mult":{"Jayson Tatum":1.05}}},apply_coaches=True)
        pi=r["player_runs"]["keys"].index("pm")
        for i,(h,a) in enumerate(r["score_pairs"]):
            self.assertEqual(sum(v[i][pi] for v in r["player_runs"]["home"].values()),5*(h-a))
        self.assertTrue(all("pm" in row for row in r["lines_home"]))

    def test_endgame_intentional_fts_and_foulup3_are_counted_once(self):
        def endgame(T,score,side,shoot,ft2,foul_up3,rng,stats,**kw):
            score["h"] += ft2("h")
            score["a"] += foul_up3("a")
            return score
        with patch.object(J.CR,"endgame",endgame),patch.object(J.CR,"ON",True):
            r=J.simulate_game(self.h,self.a,self.lg,sims=2,seed=41,game_date="2026-11-06",apply_coaches=False)
        pi=r["player_runs"]["keys"].index("pm")
        for i,(h,a) in enumerate(r["score_pairs"]):
            self.assertEqual(sum(v[i][pi] for v in r["player_runs"]["home"].values()),5*(h-a))

    def test_forced_ot_foulout_credits_replacement_not_original_starter(self):
        import oncourt as OC
        import floor as F
        n = self.result["n_poss"]; events=[]; targets={}; calls=[0]
        class DelayedChance(float):
            def __new__(cls):
                obj = super().__new__(cls, 0); obj.calls=0; return obj
            def __ge__(self, x):
                self.calls += 1
                return self.calls > n
            def __gt__(self, x):
                return False
            def __mul__(self, x):
                return self
        def defplan(roster, np, keys, **kw):
            if "fl" not in keys: return []
            name = F.Floor(roster).on[0]
            targets[name] = True
            return [(name, "fl", DelayedChance())]
        original = OC.SideModel.lineup
        def lineup(sm, a, b):
            return dict(original(sm, a, b), tov=0, oreb=0)
        home_names={p["name"] for p in self.h["players"]}
        def shot(L, who, st, em, rng):
            calls[0] += 1
            pts = 0 if calls[0] <= 2*n else (2 if who in home_names else 0)
            st["fga"] += 1; st["pts"] += pts; st["fgm"] += bool(pts)
            return pts, bool(pts), False, 0
        with patch.dict(os.environ, {"KALSHI_GARBAGE": "0", "LB_MINUTES_UNCERTAINTY": "0"}),              patch.object(J.CR, "ON", False), patch.object(J, "BONUS_NONSHOOT", 0),              patch.object(J, "_def_plan", defplan), patch.object(J, "_apply_shot", shot), patch.object(OC.SideModel, "lineup", lineup):
            r=J.simulate_game(self.h,self.a,self.lg,sims=1,seed=19,game_date="2026-11-06",apply_coaches=False,pm_observer=events.append)
        self.assertEqual(r["ot_mean"]["share"], 1)
        ot=[e for e in events if e["ot"]]
        self.assertGreater(len(ot), 6)
        first,last=ot[0]["away_five"],ot[-1]["away_five"]
        gone=next(name for name in first if name in targets)
        self.assertNotIn(gone,last)
        replacement=next(name for name in last if name not in first)
        runs=r["player_runs"]; pi=runs["keys"].index("pm")
        self.assertLess(runs["away"][replacement][0][pi],0)
        for name,rows in runs["away"].items():
            expected=sum((-e["points"] if e["home_scored"] else e["points"]) for e in events if name in e["away_five"])
            self.assertEqual(rows[0][pi],expected)
        self.assertEqual(sum(v[0][pi] for v in runs["away"].values()), -5*(r["score_pairs"][0][0]-r["score_pairs"][0][1]))

    def test_authentic_featured_game_pm_and_timeout_context(self):
        court=C.Court(self.h,self.a,self.lg,dials=J.clamp_dials(None),seed=81,game_date="2026-11-06",quiet=True)
        events=[]; original=court._pm
        def pm(side,pts):
            events.append((side,pts,{k: tuple(court.floor[k].on) for k in ("home","away")}))
            return original(side,pts)
        court._pm=pm
        r=court.play(None)
        for side in ("home","away"):
            self.assertEqual(sum(x["pm"] for x in r["lines_"+side]),5*r["margin"]*(1 if side=="home" else -1))
            for row in r["lines_"+side]:
                expected=sum(p*(1 if sd==side else -1) for sd,p,f in events if row["name"] in f[side])
                self.assertEqual(row["pm"],expected)
        seen=[]
        court.call_timeout("home",lambda side,state: (seen.append(state) or ("no change",None)))
        self.assertIn("plusminus_context",seen[0])

    def test_forced_featured_ot_ticks_and_substitutes_actual_floor(self):
        court=C.Court(self.h,self.a,self.lg,dials=J.clamp_dials(None),seed=82,quiet=True)
        court.cz_on=False
        sub_checks=[]
        for side in ("home","away"):
            original=court.floor[side].maybe_sub
            def sub(locked=(),side=side,original=original):
                if court.quarter>4: sub_checks.append(side)
                return original(locked=locked)
            court.floor[side].maybe_sub=sub
        def possession(side):
            pts=2 if court.quarter>4 and side=="home" else 0
            court.box[side][court.floor[side].on[0]]["pts"] += pts
            return pts,"fixture"
        court.possession=possession
        r=court.play(None)
        self.assertEqual(r["overtimes"],1)
        self.assertTrue(sub_checks)
        self.assertGreater(court.floor["home"].total_poss,4*(court.n_poss//4))
        self.assertEqual(sum(x["pm"] for x in r["lines_home"]),5*r["margin"])


if __name__=="__main__":
    unittest.main()
