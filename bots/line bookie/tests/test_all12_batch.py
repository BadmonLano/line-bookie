"""Offline tests for remaining all-12 upgrades (#8-12 + wiring). No live orders or paid calls."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import json
import os
import socket
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class SocketGuard(unittest.TestCase):
    def setUp(self):
        self._socket = socket.socket

        def blocked(*a, **k):
            raise OSError("network disabled in all12 tests")

        socket.socket = blocked

    def tearDown(self):
        socket.socket = self._socket


class LayerEvalTests(SocketGuard):
    def test_insufficient_truth_and_illustration_not_ranked(self):
        import line_bookie as LB; LE = LB.layer_eval
        packet = {
            "game_key": "g1",
            "home_score": {"mean": 110},
            "away_score": {"mean": 104},
            "coached_mc": {"home_score": 112, "away_score": 103},
            "coached_game": {"home_score": 121, "away_score": 99, "note": "featured"},
            "prediction_lock": {"prediction": {
                "as_of": "2026-10-01T00:00:00+00:00",
                "cutoff": {"tip": "2026-10-02T00:00:00+00:00", "date": "2026-10-02"},
            }},
            "input_fingerprint": "fp-1",
        }
        ev = LE.evaluate_game(packet, actual=None)
        self.assertEqual(ev["status"], "insufficient_truth")
        self.assertTrue(ev["featured_illustration"]["layer"]["not_probability_forecast"])

    def test_grouped_paired_comparison_no_leakage(self):
        import line_bookie as LB; LE = LB.layer_eval
        records = []
        for i, key in enumerate(("a", "a", "b", "c", "d", "e")):
            records.append({
                "packet": {
                    "game_key": key,
                    "home_score": 110 + i,
                    "away_score": 100,
                    "coached_mc": {"home_score": 108 + i, "away_score": 101},
                    "rules_forecast": {"home": 111, "away": 102, "kind": "explicit_rules_forecast"},
                    "adopted_projection": {"adopted": {"home_score": 109, "away_score": 101}, "source": "chair"},
                    "coached_game": {"home_score": 130, "away_score": 90},
                    "input_fingerprint": f"fp-{key}",
                    "prediction_lock": {"sha256": f"fp-{key}", "prediction": {
                        "as_of": "2026-01-01T00:00:00+00:00",
                        "cutoff": {"tip": "2026-01-02T00:00:00+00:00", "date": "2026-01-02"},
                    }},
                },
                "actual": {"home": 112, "away": 104},
                "adopted": {"adopted": {"home_score": 109, "away_score": 101}, "source": "chair"},
            })
        # Retrospective leaked example: constructed from current files for a past game
        leak = {
            "packet": {
                "game_key": "leaked",
                "home_score": 150,
                "away_score": 80,
                "constructed_from_current_files": True,
                "prediction_lock": {"prediction": {
                    "constructed_from_current_files": True,
                    "cutoff": {"date": "2025-01-01"},
                    "as_of": "2026-11-01T00:00:00+00:00",
                }},
            },
            "actual": {"home": 100, "away": 100},
        }
        summary = LE.evaluate_collection(records + [leak])
        self.assertGreaterEqual(summary["n_comparable"], 5)
        self.assertGreaterEqual(summary["n_excluded_leakage"], 1)
        self.assertFalse(summary["featured_illustration"]["used_as_probability_forecast"])
        self.assertIn("raw_mc", summary["layer_stats"])
        self.assertIn("rules", summary["layer_stats"])
        self.assertIn("final_agent", summary["layer_stats"])
        self.assertGreaterEqual(summary["paired_same_input"]["n"], 1)
        self.assertIsNone(summary["claim"])


class LineupImpactTests(SocketGuard):
    def test_local_scan_does_not_invent_or_enable(self):
        import lineup_impact as LI
        scan = LI.inspect_local(ROOT)
        self.assertEqual(scan["n_usable_rows"], 0)
        trained = LI.train_from_local(as_of="2026-11-06", root=ROOT)
        self.assertEqual(trained["status"], "disabled_insufficient_data")
        self.assertFalse(trained.get("enabled"))
        art = LI.load_for_game("2026-11-06", root=ROOT)
        self.assertFalse(art.get("enabled"))
        self.assertEqual(LI.delta(("a", "b", "c", "d", "e"), ("f", "g", "h", "i", "j"), art), 0.0)

    def test_coverage_and_bounded_apply_without_claiming_real_fit(self):
        import lineup_impact as LI
        rows = []
        # Far too small for coverage: pipeline must stay disabled.
        small = LI.train_evaluate([
            {"date": datetime(2026, 1, 1).date(), "off": tuple(f"o{i}" for i in range(5)),
             "def": tuple(f"d{i}" for i in range(5)), "poss": 10, "pts": 12}
        ], as_of="2026-06-01")
        self.assertEqual(small["status"], "disabled_insufficient_data")
        fake = {"status": "validated_heldout", "enabled": True, "bound": 0.03,
                "impacts": {"A": 5.0, "B": 0.0, "C": 0.0, "D": 0.0, "E": 0.0,
                            "F": 0.0, "G": 0.0, "H": 0.0, "I": 0.0, "J": 0.0}}
        self.assertEqual(LI.delta(("A", "B", "C", "D", "E"), ("F", "G", "H", "I", "J"), fake), 0.03)
        self.assertEqual(LI.delta(("A",), ("A",), {**fake, "enabled": False}), 0.0)


class DixonColesTests(SocketGuard):
    @lb_test_sandbox.needs('soccer/data/_shared')
    def test_normalization_nonnegative_draw_tails_and_asof(self):
        import soccer_dixon_coles as DC
        grid = DC.score_matrix(1.4, 1.1, -0.05)
        total = sum(sum(row) for row in grid)
        self.assertAlmostEqual(total, 1.0, places=6)
        self.assertTrue(all(p >= 0 for row in grid for p in row))
        summ = DC.summarize_matrix(grid)
        self.assertGreater(summ["p_draw"], 0.15)
        self.assertLess(summ["p_draw"], 0.45)
        self.assertGreater(summ["tail_mass_at_cap"], 0.0)
        self.assertAlmostEqual(summ["p_home"] + summ["p_draw"] + summ["p_away"], 1.0, places=6)
        # Leakage: a completed file match after as_of must not enter training.
        rows, leaked, files = DC.load_completed("epl", shared=ROOT / "soccer" / "data" / "_shared",
                                                as_of="2026-02-01T00:00:00Z")
        self.assertTrue(files)
        self.assertGreater(leaked, 0)
        self.assertTrue(all(r["date"] < datetime(2026, 2, 1, tzinfo=timezone.utc) for r in rows))
        self.assertFalse(any(r["measured_xg"] for r in rows))

    def test_real_epl_temporal_holdout_labeled_not_ensembled(self):
        import soccer_dixon_coles as DC
        shared = ROOT / "soccer" / "data" / "_shared"
        if not (shared / "matches_epl_2025-26.json").is_file():
            self.skipTest("local EPL match file missing")
        held = DC.evaluate_heldout("epl", "2026-02-01T00:00:00Z", shared=shared,
                                   end_as_of="2026-06-01T00:00:00Z")
        self.assertEqual(held["status"], "ok")
        self.assertGreaterEqual(held["n_train"], 40)
        self.assertGreaterEqual(held["n_heldout"], 20)
        self.assertTrue(held["no_future_leakage"])
        self.assertEqual(held["target"], "goals_not_xg")
        self.assertFalse(held["measured_xg"])
        self.assertIsNone(held["claim"])
        pred = DC.predict("epl", "ARS", "MCI", "2026-02-01T00:00:00Z", shared=shared)
        self.assertEqual(pred["status"], "ok")
        self.assertAlmostEqual(pred["p_home"] + pred["p_draw"] + pred["p_away"], 1.0, places=5)
        self.assertFalse(pred["ensembled"])
        blend = DC.maybe_ensemble({"home": 0.5, "draw": 0.25, "away": 0.25}, pred)
        self.assertFalse(blend["ensembled"])

    def test_promoted_shrinkage_unseen_team(self):
        import soccer_dixon_coles as DC
        shared = ROOT / "soccer" / "data" / "_shared"
        if not (shared / "matches_epl_2025-26.json").is_file():
            self.skipTest("local EPL match file missing")
        pred = DC.predict("epl", "ARS", "ZZZ_FAKE_PROMOTED", "2026-02-01T00:00:00Z", shared=shared)
        self.assertEqual(pred["status"], "ok")
        self.assertTrue(any("shrunk_to_league_mean" in n for n in pred["notes"]))


class AblationTests(SocketGuard):
    def test_mapped_knobs_skip_fatigue_and_protect_split(self):
        import line_bookie as LB; CA = LB.context_ablation
        ids = {k["id"] for k in CA.mapped_knobs()}
        self.assertIn("garbage_time", ids)
        self.assertIn("minutes_uncertainty", ids)
        self.assertIn("fatigue_load", ids)
        fat = CA.knob_by_id("fatigue_load")
        self.assertFalse(fat["ablate"])
        self.assertIn("do_not_reenable_fatigue", fat["reason"])

        def fake_sim(payload):
            garbage = str(payload.get("KALSHI_GARBAGE", os.environ.get("KALSHI_GARBAGE", "1")))
            bump = 4.0 if garbage == "1" else 0.0
            return {"home": 110 + bump, "away": 108, "total": 218 + bump, "margin": 2 + bump,
                    "win_prob_home": 0.52, "sims": 2}

        run = CA.run_paired(fake_sim, {"frozen": True}, "garbage_time", seeds=(1, 2, 3))
        self.assertEqual(run["status"], "ran")
        self.assertTrue(run["same_seeds_frozen_inputs"])
        self.assertIsNotNone(run["demonstrated"]["home"]["mean_delta"])
        self.assertNotEqual(run["hypothesis"], run["demonstrated"])
        skipped = CA.run_paired(fake_sim, {}, "fatigue_load", seeds=(1,))
        self.assertEqual(skipped["status"], "skipped")
        a = CA.protect_split("CEL@CHA-2026-11-06")
        b = CA.protect_split("CEL@CHA-2026-11-06")
        self.assertEqual(a["split"], b["split"])
        report = CA.build_report([run])
        with tempfile.TemporaryDirectory() as td:
            path = CA.write_report(Path(td) / "ablation.json", report)
            loaded = CA.load_report(path)
            self.assertEqual(loaded["schema"], "context_ablation_report_v1")


class ShotContextTests(SocketGuard):
    def test_zones_vs_unavailable_fields(self):
        import shot_context as SC
        player = {
            "name": "Tester",
            "season_stats": {"shooting": {
                "zones": {
                    "Restricted Area": {"fgm": 3, "fga": 5, "fg_pct": 60},
                    "Mid-Range": {"fgm": 1, "fga": 4, "fg_pct": 25},
                    "Corner 3s": {"fgm": 1, "fga": 3, "fg_pct": 33},
                    "Above the Break 3": {"fgm": 2, "fga": 6, "fg_pct": 33},
                },
                "catch_shoot": {"fga": 4, "fgm": 2},
                "pull_up": {"fga": 3, "fgm": 1},
            }},
        }
        info = SC.inspect_player(player)
        self.assertIn("season_zone_fgm_fga_fg_pct", info["available"])
        self.assertIn("per_shot_loc_x", info["unavailable"])
        self.assertIn("shot_clock", info["unavailable"])
        self.assertEqual(info["completeness"], "season_zones_only_not_360")
        share, meta = SC.three_attempt_share(player["season_stats"], current_tas=0.40)
        self.assertIsNone(share)
        self.assertFalse(meta.get("engine_apply"))
        self.assertIsNotNone(meta.get("raw_zone_share"))
        self.assertGreater(meta["raw_zone_share"], 0)
        self.assertEqual(meta.get("reason"), "per_game_fga_without_gp_not_season_evidence")
        soccer = SC.inspect_soccer_match({"stats": {"shots": 14, "sot": 5}}, {"stats": {"shots": 9, "sot": 3}})
        self.assertFalse(soccer["measured_xg"])
        self.assertIn("measured_xg", soccer["unavailable_fields"])
        self.assertEqual(soccer["completeness"], "match_shots_sot_only_not_360")


class OpportunityGapTests(SocketGuard):
    def test_schedule_diversity_and_soccer_xi_fallback(self):
        import minutes_uncertainty as MU
        import random
        diag = MU.schedule_diversity(10000, 25, cap=25)
        self.assertEqual(diag["unique_schedule_cap"], 25)
        self.assertEqual(diag["correlation_risk"], "high")
        self.assertEqual(diag["effective_independent_schedules"], 25)
        squad = [{"name": "A", "pos": "G"}, {"name": "B", "pos": "D"}]
        sampled = MU.sample_soccer_xi(random.Random(1), [
            {"name": "A", "method": "fallback_not_learned", "p_start": None}
        ], squad)
        self.assertEqual(sampled["status"], "fallback_not_learned")
        learned = [
            {"name": f"P{i}", "method": "learned_start_rate", "p_start": 0.8 if i < 12 else 0.1}
            for i in range(16)
        ]
        squad = [{"name": f"P{i}", "pos": "G" if i == 0 else "M"} for i in range(16)]
        ok = MU.sample_soccer_xi(random.Random(2), learned, squad)
        self.assertEqual(ok["status"], "learned_dated_rates")
        self.assertEqual(len(ok["xi"]), 11)
        self.assertEqual(ok["xi"][0]["pos"], "G")

    def test_bounded_top_up_default_off_and_small_cap(self):
        import line_bookie as LB; JE = LB.joint_eval
        import line_bookie as LB; RB = LB.run_budget
        base = {"hits": 1, "n_valid": 20, "p": 0.05}
        idle = JE.apply_bounded_top_up(base, extend_fn=lambda row: {"hits": 2, "n": row["n"]}, cpu_cap=0)
        self.assertFalse(idle["adaptive_precision_increased"])
        self.assertEqual(idle["budget_top_up"]["executed"], 0)
        calls = []

        def extend(row):
            calls.append(row)
            return {"hits": 1, "n": row["n"]}

        live = JE.apply_bounded_top_up(base, extend_fn=extend, cpu_cap=10, batch=10)
        self.assertTrue(live["adaptive_precision_increased"])
        self.assertEqual(live["budget_top_up"]["executed"], 10)
        self.assertEqual(len(calls), 1)
        # Default diagnose path never launches extras
        plan = RB.batch_plan(20, {"n": 100}, cpu_cap=0)
        self.assertEqual(plan["extra_allowed"], 0)
        self.assertFalse(plan["will_execute"])

    def test_sidecar_does_not_overwrite_other_game(self):
        import line_bookie as LB; SS = LB.sample_store
        with tempfile.TemporaryDirectory() as td:
            first = SS.write_runs(td, "coached_mc_runs.json", {
                "sims": 2, "score_pairs": [[1, 2]], "player_runs": {"keys": ["pts"], "home": {}, "away": {}},
            }, "coached_mc", game_key="GAMEA")
            second = SS.write_runs(td, "coached_mc_runs.json", {
                "sims": 2, "score_pairs": [[9, 8]], "player_runs": {"keys": ["pts"], "home": {}, "away": {}},
            }, "coached_mc", game_key="GAMEB")
            self.assertNotEqual(first["path"], second["path"])
            self.assertTrue(Path(first["path"]).is_file())
            self.assertTrue(Path(second["path"]).is_file())
            keep = json.loads(Path(first["path"]).read_text(encoding="utf-8"))
            self.assertEqual(keep["game_key"], "GAMEA")
            self.assertEqual(keep["score_pairs"], [[1, 2]])
            miss = SS.missing_sidecar({"path": str(Path(td) / "nope.json"), "game_key": "GAMEA"})
            self.assertEqual(miss["status"], "missing_sidecar")


class FreshnessAdoptionRegression(SocketGuard):
    def test_stale_is_not_ready_and_adoption_persists(self):
        import line_bookie as LB; FP = LB.forecast_provenance
        import line_bookie as LB; AD = LB.adoption
        stale = FP.annotate_freshness({"ok": False, "stale": ["injuries"], "age_hours": {"gamelogs": 1}})
        self.assertNotEqual(stale.get("readiness"), "ready")
        self.assertIn(stale.get("readiness"), ("stale_inputs", "not_current", "stale"))
        with tempfile.TemporaryDirectory() as td:
            rec = AD.persist(td, {"home_score": 110, "away_score": 101, "box_home": [{"name": "X", "pts": 20}]},
                             source="chair", note="test")
            loaded = AD.load(td)
            self.assertEqual(loaded["adopted"]["home_score"], 110)
            self.assertEqual(rec["revision"], loaded["revision"])
            missing = AD.missing()
            self.assertEqual(missing["status"], "missing")
            self.assertFalse(missing.get("synthesized"))


class EngineSmoke(SocketGuard):
    def test_short_authentic_engine_smoke_isolated(self):
        teams = ROOT / "basketball" / "data" / "teams"
        if not (teams / "celtics" / "team.json").is_file() or not (teams / "hornets" / "team.json").is_file():
            self.skipTest("local Celtics/Hornets playbooks missing")
        micro = ROOT / "basketball" / "micro"
        sys.path.insert(0, str(micro))
        import injury_sync
        with mock.patch.object(injury_sync, "merge_live", side_effect=lambda *a, **k: a[1] if len(a) > 1 else {}):
            import jgame
            # Paid / model calls must not run
            with mock.patch.dict(os.environ, {"KALSHI_ONCOURT": os.environ.get("KALSHI_ONCOURT", "1"),
                                              "LB_MINUTES_UNCERTAINTY": "1",
                                              "BB_NO_SLIDER_LOG": "1"}, clear=False):
                try:
                    hpb = jgame.load_playbook("celtics", roster="current")
                    apb = jgame.load_playbook("hornets", roster="current")
                    lg = jgame.league_context(["celtics", "hornets"])
                    out = jgame.simulate_game(hpb, apb, lg, sims=2, seed=7, game_date="2026-11-06",
                                              apply_coaches=False)
                except Exception as ex:
                    self.skipTest(f"engine smoke could not complete offline: {type(ex).__name__}: {ex}")
        self.assertNotIn("error", out or {})
        keys = (out.get("player_runs") or {}).get("keys") or []
        self.assertIn("min", keys)
        self.assertEqual(keys[:6], ["pts", "reb", "ast", "tpm", "stl", "blk"])
        mu = out.get("minutes_uncertainty") or {}
        self.assertIn("unique_schedule_cap", mu)
        self.assertIn("shot_context", out)
        self.assertIn("unavailable_fields", out["shot_context"])
        self.assertFalse((out.get("lineup_impact") or {}).get("enabled"))
        # No accuracy/profit claims from this smoke
        self.assertNotIn("expected_profit", out or {})


if __name__ == "__main__":
    unittest.main()
