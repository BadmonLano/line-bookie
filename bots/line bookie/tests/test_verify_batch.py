"""Offline verification-batch tests. No live orders, paid calls, or network."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import json
import os
import random
import socket
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SOC = ROOT / "soccer" / "micro"
if str(SOC) not in sys.path:
    sys.path.insert(0, str(SOC))


class SocketGuard(unittest.TestCase):
    def setUp(self):
        self._socket = socket.socket
        self._cc = socket.create_connection

        def blocked(*a, **k):
            raise OSError("network disabled in verify-batch tests")

        socket.socket = blocked
        socket.create_connection = blocked
        # Sibling suites mutate sys.path and leave empty ModuleType stubs
        # (especially soccer policy isolation of sc_match/sc_model).
        for path in (str(ROOT), str(SOC)):
            if path in sys.path:
                sys.path.remove(path)
            sys.path.insert(0, path)
        live = {
            "sc_common": SOC / "sc_common.py",
            "sc_match": SOC / "sc_match.py",
            "sc_model": SOC / "sc_model.py",
            "sc_engine": SOC / "sc_engine.py",
            "sc_flow": SOC / "sc_flow.py",
            "sc_coach": SOC / "sc_coach.py",
            "sc_card": SOC / "sc_card.py",
            "sc_share": SOC / "sc_share.py",
        }
        for name, path in live.items():
            mod = sys.modules.get(name)
            have = Path(getattr(mod, "__file__", "") or "").resolve() if mod is not None else None
            want = path.resolve()
            if have != want:
                sys.modules.pop(name, None)

    def tearDown(self):
        socket.socket = self._socket
        socket.create_connection = self._cc


class TaxonomyTests(SocketGuard):
    def test_dixon_coles_is_benchmark_not_rules(self):
        import line_bookie as LB; LE = LB.layer_eval
        packet = {
            "sim": {"benchmarks": {"dixon_coles": {
                "status": "ok", "p_home": 0.5, "p_draw": 0.25, "p_away": 0.25,
                "lambda_home": 1.4, "lambda_away": 1.1, "target": "goals_not_xg",
            }}},
            "rules_effect": {
                "games": 4, "margin_home_with_rules": 3.2,
                "margin_home_without": 2.1, "delta_home": 1.1,
            },
        }
        rules = LE.extract_rules(packet)
        bench = LE.extract_benchmark(packet)
        self.assertEqual(rules["kind"], "timeout_rules_paired_margin")
        self.assertNotIn("dixon", str(rules.get("kind")).lower())
        self.assertEqual(bench["kind"], "dixon_coles_goals_timedecay")
        self.assertTrue(bench["not_coaching_rules"])
        layers = LE.extract_layers(packet)
        self.assertEqual(layers["rules"]["kind"], "timeout_rules_paired_margin")
        self.assertEqual(layers["independent_benchmark"]["kind"], "dixon_coles_goals_timedecay")


class ZoneUnitTests(SocketGuard):
    @lb_test_sandbox.needs('basketball/data/teams/celtics/players/jayson_tatum.json')
    def test_tatum_per_game_fga_not_season_evidence_without_conversion(self):
        import shot_context as SC
        tatum = json.loads((ROOT / "basketball" / "data" / "teams" / "celtics" / "players" / "jayson_tatum.json").read_text(encoding="utf-8"))
        # Freeze the original early-season GP unit fixture; live data grows nightly.
        tatum["season_stats"]["averages"]["gp"] = 5
        info = SC.inspect_player(tatum)
        zones = info["zones"]
        self.assertTrue(zones["present"])
        self.assertEqual(zones["attempt_units"], "per_game_season_average")
        self.assertLess(zones["per_game_attempts"], 40)
        self.assertGreater(zones["per_game_attempts"], 15)
        gp = zones.get("gp")
        self.assertIsNotNone(gp)
        share, meta = SC.three_attempt_share(tatum.get("season_stats") or tatum)
        self.assertIsNone(share)
        self.assertFalse(meta.get("engine_apply"))
        self.assertIsNotNone(meta.get("season_attempts"))
        # 21.8 * gp=5 ~= 109, below 150 season-evidence threshold
        self.assertLess(meta["season_attempts"], 150)
        self.assertIn("below_evidence_threshold", meta.get("reason") or "")

    def test_statsbomb_schema_ingest_does_not_fit(self):
        import shot_context as SC
        events = [{
            "type": {"name": "Shot"},
            "shot": {"statsbomb_xg": 0.12, "outcome": {"name": "Saved"}, "body_part": {"name": "Right Foot"}},
            "location": [102, 40], "period": 1, "minute": 22,
        }, {"type": {"name": "Pass"}}]
        out = SC.ingest_statsbomb_events(events, source_meta={"match_id": "fixture"})
        self.assertEqual(out["n_shots"], 1)
        self.assertEqual(out["n_with_measured_xg"], 1)
        self.assertFalse(out["fitted_current_leagues"])


class TopUpPathTests(SocketGuard):
    def test_sim_proposals_top_up_rebuilds_joints_or_stays_disabled(self):
        import line_bookie as LB; SP = LB.sim_proposals
        seeds = []

        def extend(row):
            seeds.append(row["stream_seed"])
            n = int(row["n"])
            return {
                "n": n,
                "score_pairs": [[112, 104]] * n,
                "player_runs": {"home": {"Tatum": [[28]] * n}, "away": {"Bridges": [[18]] * n}},
            }

        base_pairs = [[110, 100]] * 20
        players = {"keys": ["pts"], "home": {"Tatum": [[22]] * 20}, "away": {"Bridges": [[14]] * 20}}
        packet = {
            "game_key": "nba:verify-topup",
            "seed": 7,
            "run_budget_cpu_cap": 10,
            "run_budget_extend": extend,
            "score_pairs": base_pairs,
            "player_runs": players,
            "box_home": [{"name": "Tatum", "pts": 28, "min": 36, "tpm": 3, "ast": 5, "reb": 8}],
            "box_away": [{"name": "Bridges", "pts": 18, "min": 34, "tpm": 2, "ast": 3, "reb": 5}],
            "coached_mc": {"box_home": [{"name": "Tatum", "pts": 27, "min": 35}],
                           "box_away": [{"name": "Bridges", "pts": 17, "min": 33}],
                           "score_pairs": [[111, 101]] * 20,
                           "player_runs": players},
            "coached_game": {"lines_home": [{"name": "Tatum", "pts": 29, "min": 36}],
                             "lines_away": [{"name": "Bridges", "pts": 16, "min": 32}]},
        }
        old = os.environ.get("LB_RUN_BUDGET_CPU_CAP")
        os.environ["LB_RUN_BUDGET_CPU_CAP"] = "0"
        try:
            idle = SP.build({k: v for k, v in packet.items() if k not in ("run_budget_cpu_cap", "run_budget_extend")})
            self.assertTrue(idle.get("adaptive_top_up", {}).get("default_disabled"))
            live = SP.build(packet)
        finally:
            if old is None:
                os.environ.pop("LB_RUN_BUDGET_CPU_CAP", None)
            else:
                os.environ["LB_RUN_BUDGET_CPU_CAP"] = old
        top = live["adaptive_top_up"]
        self.assertEqual(top["cpu_cap"], 10)
        self.assertFalse(top["default_disabled"])
        self.assertEqual(top["raw"]["status"], "completed")
        self.assertGreater(top["raw"]["n_after"], top["raw"]["n_before"])
        self.assertTrue(seeds)
        self.assertEqual(len(set(seeds)), len(seeds))
        self.assertGreater(live["joint_eval_layers"]["n_raw"], 20)


class AdoptionChainTests(SocketGuard):
    def test_chair_persists_adoption_before_market_and_autopsy_keeps_it(self):
        import line_bookie as LB; CG = LB.chair_gateway
        import line_bookie as LB; PS = LB.projection_sheet
        import line_bookie as LB; autopsy = LB.autopsy
        order = []

        def fake_market(packet):
            order.append("market")
            return []

        home = [{"name": "Tatum", "pts": 31, "reb": 8, "ast": 6, "tpm": 4, "stl": 1, "blk": 1, "min": 37}]
        away = [{"name": "Bridges", "pts": 22, "reb": 5, "ast": 4, "tpm": 3, "stl": 1, "blk": 0, "min": 35}]
        adopted_box = {
            "home_score": 114, "away_score": 109,
            "team_score": {"home": 114, "away": 109},
            "home": [{"name": "Tatum", "pts": 33, "reb": 9, "ast": 7, "tpm": 5, "stl": 1, "blk": 1, "min": 38}],
            "away": [{"name": "Bridges", "pts": 20, "reb": 6, "ast": 3, "tpm": 2, "stl": 2, "blk": 0, "min": 34}],
        }
        with tempfile.TemporaryDirectory() as td:
            packet = {
                "game_key": "nba:bos-cha-verify",
                "dir": td,
                "home_score": {"mean": 111},
                "away_score": {"mean": 107},
                "box_home": home,
                "box_away": away,
                "coached_mc": {"home_score": 112, "away_score": 108, "box_home": home, "box_away": away},
                "coached_game": {"home_score": 115, "away_score": 110, "lines_home": home, "lines_away": away},
                "adopted_projection": {"adopted": adopted_box, "source": "agent_final"},
                "prediction_lock": {"sha256": "fp-verify-adopt", "prediction": {
                    "as_of": "2026-11-06T00:00:00+00:00",
                    "cutoff": {"tip": "2026-11-07T00:00:00+00:00", "date": "2026-11-07"},
                }},
            }
            import line_bookie as LB
            from readiness_fixture import fresh_fixture
            fresh_fixture(packet)
            with mock.patch.object(CG, "market_rows", side_effect=fake_market), \
                    mock.patch.object(LB, "market_rows", side_effect=fake_market):
                result = CG.evaluate(packet)
            self.assertIn("adopted_persist", result["adoption_workflow"]["steps"])
            self.assertEqual(result["adoption_workflow"]["steps"][0], "adopted_persist")
            self.assertIn("market_lookup", result["adoption_workflow"]["steps"])
            self.assertLess(result["adoption_workflow"]["steps"].index("adopted_persist"),
                            result["adoption_workflow"]["steps"].index("market_lookup"))
            self.assertEqual(order, ["market"])
            loaded = result["adopted_projection"]
            self.assertEqual(loaded.get("status"), "recorded")
            self.assertTrue(loaded.get("immutable"))
            self.assertEqual((loaded.get("adopted") or {}).get("home_score"), 114)
            self.assertTrue(list(Path(td).glob("adopted_projection_r*.json")))
            self.assertTrue(list(Path(td).glob("proposal_revision_r*.json")))
            receipt = {"status": "validated", "dry_run": True, "requested_count": 1, "filled_count": 0}
            cls = PS.classify_receipt(receipt)
            self.assertNotEqual(cls["status"], "placed")
            truth = {
                "score": {"home": 117, "away": 111},
                "home": [{"name": "Tatum", "pts": 34, "reb": 10, "ast": 5, "tpm": 4, "stl": 2, "blk": 0, "min": 39}],
                "away": [{"name": "Bridges", "pts": 21, "reb": 4, "ast": 6, "tpm": 3, "stl": 0, "blk": 1, "min": 36}],
            }
            out = autopsy.attach_analysis({}, dict(packet, adopted_projection=loaded), truth, [])
            layers = (out.get("layer_comparison") or {}).get("layers") or {}
            self.assertIn("final_agent_adopted", layers)
            fin_ad = layers.get("final_agent_adopted") or {}
            body = fin_ad.get("adopted") if isinstance(fin_ad.get("adopted"), dict) else fin_ad
            self.assertNotEqual(fin_ad.get("status"), "missing")
            ev = out.get("layer_eval") or {}
            this = ev.get("this_game") or ev
            self.assertNotEqual((this.get("layers") or {}).get("final_agent", {}).get("status"), "missing")
            _ = body
            measured = (out.get("layer_comparison") or {}).get("measured") or {}
            self.assertTrue(measured.get("raw_mc_player_errors"))


class SoccerEngineTests(SocketGuard):
    def test_knockout_et_freeze_and_first_scorer_regulation(self):
        import sc_engine as E
        import sc_match as SM
        row_h = {"name": "Striker", "on": 0, "off": None, "g": 1, "a": 1, "min": 0, "tkl": 5, "int": 2, "offs": 1, "sh": 4, "pos": "F"}
        row_a = {"name": "Winger", "on": 0, "off": None, "g": 1, "a": 0, "min": 0, "tkl": 4, "int": 1, "offs": 0, "sh": 3, "pos": "M"}
        hs = SimpleNamespace(goals=1, box={"Striker": row_h}, stats={"goals": 1, "shots": 12, "sot": 5}, key="home")
        as_ = SimpleNamespace(goals=1, box={"Winger": row_a}, stats={"goals": 1, "shots": 9, "sot": 3}, key="away")
        snap = E.snapshot_regulation(hs, as_, [hs, as_], 92)
        self.assertEqual(snap["score"], [1, 1])
        self.assertEqual(snap["boxes"]["home"]["Striker"]["g"], 1)
        self.assertEqual(snap["boxes"]["home"]["Striker"]["a"], 1)
        row_h["g"] = 2
        row_h["a"] = 2
        row_h["min"] = 120
        row_a["min"] = 108
        hs.goals = 2
        r = {
            "home": {"goals": 2, "stats": {"goals": 2, "shots": 18, "sot": 8},
                     "box": [dict(row_h)]},
            "away": {"goals": 1, "stats": {"goals": 1, "shots": 11, "sot": 4},
                     "box": [dict(row_a)]},
            "reg": snap["score"],
            "reg_stats": snap["stats"],
            "reg_boxes": snap["boxes"],
            "glog": [{"min": 22, "side": "home", "player": "Striker", "assist": "Mid"},
                     {"min": 97, "side": "home", "player": "Striker", "assist": "Fullback"}],
            "ancillary_settlement_scope": "regulation",
        }
        # restore regulation ancillary onto snap boxes
        snap["boxes"]["home"]["Striker"]["tkl"] = 5
        snap["boxes"]["home"]["Striker"]["int"] = 2
        snap["boxes"]["home"]["Striker"]["offs"] = 1
        snap["boxes"]["away"]["Winger"]["tkl"] = 4
        snap["boxes"]["away"]["Winger"]["int"] = 1
        snap["boxes"]["away"]["Winger"]["offs"] = 0
        r["reg_boxes"] = snap["boxes"]
        out = SM.apply_regulation_settlement(r)
        self.assertEqual(out["settlement_scope"], "regulation")
        self.assertEqual(out["home"]["goals"], 1)
        self.assertEqual(out["away"]["goals"], 1)
        self.assertEqual(out["home"]["box"][0]["g"], 1)
        self.assertEqual(out["home"]["box"][0]["a"], 1)
        self.assertEqual(out["home"]["box"][0]["min"], 92)
        self.assertEqual(out["home"]["box"][0]["tkl"], 5)
        self.assertEqual(out["home"]["box_full"][0]["g"], 2)
        self.assertEqual([e["min"] for e in out["glog"]], [22])
        self.assertTrue(any(e["min"] >= 91 for e in out["glog_full"]))
        first = min(out["glog"], key=lambda e: e["min"])
        self.assertEqual(first["player"], "Striker")
        self.assertLess(first["min"], 91)

    def test_pick_xi_samples_learned_start_probability(self):
        import sc_model as M
        players = []
        for i in range(28):
            if i == 0:
                pos = "G"
            elif i < 10:
                pos = "D"
            elif i < 20:
                pos = "M"
            else:
                pos = "F"
            pstart = 0.95 if i in (0, 1, 2, 3) else 0.03
            p = {"name": f"P{i}", "pos": pos,
                 "share": 0.2, "xg90": 0.1, "xa90": 0.1, "out": None, "p_play": 1.0,
                 "_learned_xi": {"method": "learned_start_rate", "p_start": pstart}}
            players.append(p)
        club = {"players": players, "formation": "4-3-3"}
        hits = 0
        n = 40
        for i in range(n):
            xi, bench, form = M.pick_xi(club, random.Random(1000 + i))
            names = {p["name"] for p in xi}
            self.assertEqual(len(xi), 11)
            self.assertTrue(any(p.get("_xi_source") == "learned_dated_rates_sampled" for p in xi))
            if "P1" in names:
                hits += 1
        low_hits = 0
        for i in range(n):
            xi, _, _ = M.pick_xi(club, random.Random(2000 + i))
            if "P27" in {p["name"] for p in xi}:
                low_hits += 1
        self.assertGreater(hits, low_hits)
        self.assertGreaterEqual(hits, 15)


class WeekdayTests(SocketGuard):
    def test_jan31_2026_is_saturday_not_friday(self):
        import soccer_dixon_coles as DC
        info = DC.describe_cutoff_et("2026-02-01T00:00:00Z")
        self.assertEqual(info["weekday_et"], "Saturday")
        self.assertIn("Jan 31", info["label_et"])
        self.assertNotIn("Friday", info["label_et"])
        end = DC.describe_cutoff_et("2026-06-01T00:00:00Z")
        self.assertEqual(end["weekday_et"], "Sunday")


if __name__ == "__main__":
    unittest.main()
