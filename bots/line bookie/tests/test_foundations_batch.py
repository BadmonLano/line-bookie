"""Offline foundations-batch tests: sample accounting, provenance, forward grading.

No network, no live logs/orders, no coaching calls. Temporary directories only.
"""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import hashlib
import json
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

R = Path(__file__).resolve().parents[1]


def deny(*a, **k):
    raise AssertionError("NETWORK FORBIDDEN")


class FoundationsBatch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="lb-foundations-")
        self.d = Path(self.tmp.name)
        self.sock = socket.socket
        socket.socket = deny
        socket.create_connection = deny
        sys.path.insert(0, str(R))
        sys.path.insert(0, str(R / "basketball" / "micro"))
        sys.path.insert(0, str(R / "soccer" / "micro"))

    def tearDown(self):
        socket.socket = self.sock
        while str(R) in sys.path:
            sys.path.remove(str(R))
        micro = str(R / "basketball" / "micro")
        smicro = str(R / "soccer" / "micro")
        while micro in sys.path:
            sys.path.remove(micro)
        while smicro in sys.path:
            sys.path.remove(smicro)
        self.tmp.cleanup()

    def test_publish_score_samples_default_coherent(self):
        import jgame as J
        hs, aws = [110, 100, 130], [105, 98, 120]
        pub = J.publish_score_samples(hs, aws, scale=1.0)
        self.assertTrue(pub["calibration"]["coherent"])
        self.assertFalse(pub["calibration"]["applied"])
        self.assertEqual(pub["score_pairs"], [[110, 105], [100, 98], [130, 120]])
        self.assertEqual(pub["home_scores"], hs)
        labeled = J.publish_score_samples(hs, aws, scale=0.95)
        self.assertFalse(labeled["calibration"]["coherent"])
        self.assertTrue(labeled["calibration"]["applied"])
        raw_tot = [a + b for a, b in zip(hs, aws)]
        cal_tot = [a + b for a, b in labeled["score_pairs"]]
        self.assertLess(max(cal_tot) - min(cal_tot), max(raw_tot) - min(raw_tot) + 1e-9)
        self.assertEqual(
            [h - a for h, a in labeled["score_pairs"]],
            [h - a for h, a in zip(hs, aws)],
        )

    def test_expected_margin_seed_independent(self):
        import jgame as J
        H = {"oc": {"rating_ppp": 1.16}}
        A = {"oc": {"rating_ppp": 1.10}}
        mu = J.expected_regulation_margin(H, A, 100, home_pts_bonus=2.0)
        self.assertAlmostEqual(mu, 8.0)
        self.assertEqual(mu, J.expected_regulation_margin(H, A, 100, 2.0))

    def test_prediction_lock_manifest_and_immutability(self):
        import line_bookie as LB; PL = LB.prediction_lock
        sim = {
            "dir": str(self.d),
            "event_id": "t",
            "date": "2026-11-06",
            "tip": "2026-11-06T19:00:00-05:00",
            "home": "celtics",
            "away": "hornets",
            "sims": 1000,
            "seed": 7,
            "options": {"sims": 1000, "seed": 7, "mode": "regular"},
            "box_home": [{"name": "A", "pts": 22, "min": 34, "reb": 5, "ast": 4}],
            "box_away": [{"name": "B", "pts": 18, "min": 30, "reb": 6, "ast": 3}],
            "score_pairs": [[110, 104], [108, 107]],
            "player_runs": {"keys": ["pts"], "home": {"A": [[22], [19]]}, "away": {"B": [[18], [21]]}},
            "samples_coherent": True,
            "data_freshness": {"ok": False, "stale": ["injuries"], "ages_h": {"injuries": 80.0, "gamelogs": 1.0},
                               "checked_at": "2026-11-06T12:00:00-05:00"},
            "stale": True,
        }
        co = {"lines_home": [{"name": "A", "pts": 24}], "lines_away": [{"name": "B", "pts": 16}],
              "mc": {"box_home": [{"name": "A", "pts": 23}], "box_away": [{"name": "B", "pts": 17}],
                     "runs_artifact": {"path": "sidecar.json", "sha256": "abc", "n": 2}}}
        locked = PL.persist(sim, co)
        again = PL.persist(sim, co)
        self.assertEqual(locked["sha256"], again["sha256"])
        self.assertEqual(locked["locked_at"], again["locked_at"])
        pred = locked["prediction"]
        self.assertEqual(pred["schema"], "line-bookie-prediction-lock/v2")
        self.assertTrue(pred["box_home"])
        self.assertTrue(pred["coached_mc"]["box_away"])
        self.assertEqual(pred["freshness"]["as_of_status"], "stale")
        self.assertEqual(pred["freshness"]["readiness"], "stale_inputs")
        self.assertEqual(pred["freshness"]["statuses"]["injuries"], "stale")
        self.assertEqual(pred["freshness"]["statuses"]["gamelogs"], "current")
        self.assertEqual(pred["provenance"]["forecast_kind"], "independent")
        self.assertTrue(pred["sample_manifest"]["raw_score_pairs_sha256"])
        self.assertEqual(pred["sample_manifest"]["raw_score_pairs_n"], 2)
        self.assertTrue(pred["input_manifest"]["sha256"])
        path = Path(locked["path"])
        bad = json.loads(path.read_text(encoding="utf-8"))
        bad["prediction"]["box_home"][0]["pts"] = 999
        path.write_text(json.dumps(bad), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "tampered"):
            PL.persist(sim, co)

    def test_legacy_unknown_as_of_is_honest(self):
        import line_bookie as LB; PL = LB.prediction_lock
        sim = {"dir": str(self.d / "legacy"), "box_home": [], "box_away": []}
        (self.d / "legacy").mkdir()
        pred = PL.payload(sim)
        self.assertEqual(pred["freshness"]["as_of_status"], "unknown")
        self.assertEqual(pred["freshness"]["as_of_honesty"], "legacy_or_unchecked")
        self.assertEqual(pred["as_of"], "unknown")

    def test_soccer_lock_keeps_sim_and_phase(self):
        import line_bookie as LB; PL = LB.prediction_lock
        sim = {"dir": str(self.d), "league": "epl", "home": "A", "away": "B",
               "sim": {"home_win": 0.4, "draw": 0.3, "away_win": 0.3, "score_dist": {"1-0": 10}}}
        locked = PL.persist_soccer(sim, {"match": {"score": [1, 0]}})
        self.assertEqual(locked["phase"], "before_soccer_market_lookup")
        self.assertEqual(locked["prediction"]["sim"]["home_win"], 0.4)
        self.assertEqual(locked["prediction"]["schema"], "line-bookie-soccer-prediction-lock/v2")
        path = Path(locked["path"])
        bad = json.loads(path.read_text(encoding="utf-8"))
        bad["prediction"]["sim"]["home_win"] = 999
        path.write_text(json.dumps(bad), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "tampered"):
            PL.persist_soccer(sim, {"match": {"score": [1, 0]}})

    def test_sample_store_roundtrip_and_tamper(self):
        import line_bookie as LB; SS = LB.sample_store
        result = {"sims": 2, "score_pairs": [[110, 100], [99, 101]],
                  "player_runs": {"keys": ["pts"], "home": {"A": [[20], [18]]}},
                  "samples_coherent": True}
        art = SS.write_runs(self.d, "coached_mc_runs.json", result, "coached_mc")
        loaded = SS.load_joint_samples({"mc": {"runs_artifact": art}}, layer="coached_mc")
        self.assertEqual(loaded["score_pairs"], result["score_pairs"])
        self.assertEqual(loaded["player_runs"], result["player_runs"])
        Path(art["path"]).write_text('{"tampered": true}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "tampered"):
            SS.load_joint_samples({"mc": {"runs_artifact": art}}, layer="coached_mc")

    def test_freshness_annotation_never_claims_false_current(self):
        import line_bookie as LB; FP = LB.forecast_provenance
        unknown = FP.annotate_freshness({})
        self.assertEqual(unknown["as_of_status"], "unknown")
        self.assertNotEqual(unknown["readiness"], "ready")
        stale = FP.annotate_freshness({"ok": False, "stale": ["injuries"], "ages_h": {"injuries": 40}})
        self.assertEqual(stale["statuses"]["injuries"], "stale")
        self.assertEqual(stale["readiness"], "stale_inputs")
        self.assertNotEqual(stale["readiness"], "ready")
        self.assertNotEqual(stale["as_of_status"], "current")
        current = FP.annotate_freshness({"ok": True, "stale": [], "ages_h": {"injuries": 0.5}})
        self.assertEqual(current["as_of_status"], "current")
        self.assertEqual(current["readiness"], "ready")

    def _import_soccer(self, name):
        import importlib
        socket.socket = self.sock
        try:
            return importlib.import_module(name)
        finally:
            socket.socket = deny
            socket.create_connection = deny

    def test_regulation_settlement_aligns_player_boxes(self):
        SM = self._import_soccer("sc_match")
        r = {
            "home": {"goals": 3, "stats": {"goals": 3, "shots": 18},
                     "box": [{"name": "Striker", "g": 2, "sh": 6, "min": 120}]},
            "away": {"goals": 2, "stats": {"goals": 2, "shots": 11},
                     "box": [{"name": "Winger", "g": 1, "sh": 4, "min": 108}]},
            "reg": [1, 1],
            "reg_stats": {"home": {"goals": 1, "shots": 12}, "away": {"goals": 1, "shots": 9}},
            "reg_boxes": {"home": {"Striker": {"name": "Striker", "g": 1, "sh": 4, "min": 90}},
                          "away": {"Winger": {"name": "Winger", "g": 0, "sh": 3, "min": 90}}},
            "glog": [{"min": 22, "side": "home", "player": "Striker"},
                     {"min": 97, "side": "home", "player": "Striker"}],
        }
        out = SM.apply_regulation_settlement(r)
        self.assertEqual(out["settlement_scope"], "regulation")
        self.assertEqual(out["home"]["goals"], 1)
        self.assertEqual(out["home"]["stats"]["shots"], 12)
        self.assertEqual(out["home"]["box"][0]["g"], 1)
        self.assertEqual(out["home"]["box"][0]["min"], 90)
        self.assertEqual(out["home"]["box_full"][0]["g"], 2)
        self.assertEqual([e["min"] for e in out["glog"]], [22])
        full = SM.apply_regulation_settlement({"home": {"goals": 1}, "away": {"goals": 0}})
        self.assertEqual(full["settlement_scope"], "full")

    def test_snapshot_regulation_minutes(self):
        E = self._import_soccer("sc_engine")
        row = {"name": "Striker", "on": 0, "off": None, "g": 1}
        hs = SimpleNamespace(goals=1, box={"Striker": row}, stats={"shots": 10}, key="home")
        as_ = SimpleNamespace(goals=1, box={}, stats={"shots": 8}, key="away")
        snap = E.snapshot_regulation(hs, as_, [hs, as_], 92)
        self.assertEqual(snap["score"], [1, 1])
        self.assertEqual(snap["boxes"]["home"]["Striker"]["min"], 92)
        self.assertEqual(snap["end_min"], 92.0)
        row["g"] = 2
        self.assertEqual(snap["boxes"]["home"]["Striker"]["g"], 1)

    def test_forward_grading_split_and_honest_metrics(self):
        import line_bookie as LB; FG = LB.forward_grading
        rows = [
            FG.classify_example({"as_of": "unknown", "date": "2026-10-01"}),
            FG.classify_example({"as_of": "2026-11-06", "date": "2026-10-01",
                                 "source_as_of": "2026-11-06", "constructed_from_current_files": True}),
            FG.classify_example({"as_of": "2026-11-05T12:00:00-05:00", "tip": "2026-11-05T19:00:00-05:00",
                                 "date": "2026-11-05"}, actual={"score": [2, 1]}),
            FG.classify_soccer_fixture(
                {"name": "A", "roster_last_synced": "2026-11-06", "schedule_window": {"as_of": "2026-11-06"},
                 "schedule": []},
                {"date": "2026-10-20", "completed": True, "score": [1, 0]},
            ),
        ]
        # Attach truth+probs only on the eligible classified row for metrics.
        for row in rows:
            if row["status"] == FG.ELIGIBLE:
                row["prob"] = 0.7
                row["actual_binary"] = True
        report = FG.evaluate(rows, min_n=30)
        self.assertGreaterEqual(report["legacy"], 1)
        self.assertGreaterEqual(report["unusable"], 1)
        self.assertGreaterEqual(report["eligible"], 1)
        self.assertEqual(report["metrics"]["status"], "insufficient_eligible_forward_examples")
        self.assertIn("brier", report["metrics"])
        tiny = FG.evaluate([{
            "status": FG.ELIGIBLE, "truth": "present", "prob": 0.25, "actual_binary": False
        }], min_n=1)
        self.assertAlmostEqual(tiny["metrics"]["brier"], 0.0625)

    def test_soccer_completed_as_of_cutoff(self):
        import line_bookie as LB; FG = LB.forward_grading
        docs = [{
            "name": "Fulham",
            "roster_last_synced": "2026-11-06",
            "schedule_window": {"as_of": "2026-11-06"},
            "schedule": [
                {"date": "2026-10-20", "completed": True, "home": "A", "away": "B", "score": [1, 0]},
                {"date": "2026-11-07", "completed": False, "home": "A", "away": "C"},
            ],
        }]
        rows = FG.iter_soccer_completed(docs, as_of="2026-10-25")
        # The Oct 20 game loaded from a Nov 6 file is retrospective, not a pretip forward test.
        self.assertTrue(any(r["status"] == FG.UNUSABLE for r in rows))
        honest = FG.iter_soccer_completed([{
            "name": "Archive",
            "schedule_window": {"as_of": "2026-10-19"},
            "roster_last_synced": "2026-10-19",
            "schedule": [{"date": "2026-10-20", "completed": True, "score": [2, 1], "kickoff": "2026-10-20T15:00:00+00:00"}],
        }], as_of="2026-10-19")
        self.assertEqual(honest[0]["status"], FG.UNUSABLE)  # fixture date after requested as_of
        pretip = FG.iter_soccer_completed([{
            "name": "Archive",
            "schedule_window": {"as_of": "2026-10-19"},
            "roster_last_synced": "2026-10-19",
            "schedule": [{"date": "2026-10-19", "completed": True, "score": [2, 1],
                          "kickoff": "2026-10-19T19:00:00+00:00"}],
        }], as_of="2026-10-19T12:00:00+00:00")
        self.assertEqual(pretip[0]["status"], FG.ELIGIBLE)

    def test_shadow_keeps_independent_primary(self):
        import inspect
        import shadow
        src = inspect.getsource(shadow.sim_one)
        self.assertIn('forecast_kind": "independent"', src)
        self.assertIn("legacy_market_informed", src)
        self.assertIn("copy.deepcopy(r)", src)
        self.assertNotIn("r = MP.hook(r,", src)

    def test_optional_real_playbook_accounting(self):
        """Inspect real local playbooks without importing the engine (no fetch/side effects).

        The previous skip looked at basketball/data/*/team.json; actual files live under
        basketball/data/teams/<slug>/team.json, so the skip was a path artifact.
        """
        teams = R / "basketball" / "data" / "teams"
        names = [p.name for p in teams.iterdir() if p.is_dir() and (p / "team.json").exists()] if teams.is_dir() else []
        if len(names) < 2:
            self.skipTest("no local NBA playbook folders")
        for name in names[:2]:
            doc = json.loads((teams / name / "team.json").read_text(encoding="utf-8"))
            self.assertTrue(doc.get("roster") or doc.get("display_name"))
        tatum = teams / "celtics" / "players" / "jayson_tatum.json"
        if tatum.is_file():
            rows = json.loads(tatum.read_text(encoding="utf-8")).get("game_logs") or []
            checked = 0
            for row in rows:
                try:
                    fgm, tpm, ftm, pts = float(row["fgm"]), float(row["tpm"]), float(row["ftm"]), float(row["pts"])
                except (KeyError, TypeError, ValueError):
                    continue
                self.assertEqual((fgm - tpm) * 2 + tpm * 3 + ftm, pts)
                checked += 1
            self.assertGreaterEqual(checked, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
