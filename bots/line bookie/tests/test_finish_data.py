"""Finish-data integration tests. Offline; no live orders or paid calls."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import json
import os
import socket
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class SocketGuard(unittest.TestCase):
    def setUp(self):
        self._socket = socket.socket
        self._cc = socket.create_connection

        def blocked(*a, **k):
            raise OSError("network disabled in finish-data tests")

        socket.socket = blocked
        socket.create_connection = blocked

    def tearDown(self):
        socket.socket = self._socket
        socket.create_connection = blocked if False else self._cc


class MinutesLearningTests(SocketGuard):
    @lb_test_sandbox.needs('basketball/data/teams/celtics/players/jayson_tatum.json')
    def test_tatum_player_file_logs_are_dated_before_nov6(self):
        import minutes_uncertainty as MU
        tatum = json.loads((ROOT / "basketball" / "data" / "teams" / "celtics" / "players" / "jayson_tatum.json").read_text(encoding="utf-8"))
        rec = MU.learn_player(tatum, "2026-11-06")
        self.assertIn(rec["method"], ("learned_shrinkage", "shrinkage_sparse"))
        self.assertGreaterEqual(rec["n"], 5)
        self.assertEqual(rec.get("reason"), None)

    @lb_test_sandbox.needs('basketball/data/teams/celtics/players/jayson_tatum.json')
    def test_stripped_roster_plus_priors_learns_instead_of_declaring_absent(self):
        import minutes_uncertainty as MU
        tatum = json.loads((ROOT / "basketball" / "data" / "teams" / "celtics" / "players" / "jayson_tatum.json").read_text(encoding="utf-8"))
        stripped = {"name": "Jayson Tatum", "role": "starter", "min": 36, "nba_id": tatum.get("nba_player_id")}
        none = MU.prepare_game([stripped], [], as_of="2026-11-06", attach_shared_priors=False)
        self.assertEqual(none["home"][0]["method"], "fallback_not_learned")
        both = MU.prepare_game([stripped], [], as_of="2026-11-06", home_players=[tatum], attach_shared_priors=True)
        rec = both["home"][0]
        self.assertIn(rec["method"], ("learned_shrinkage", "shrinkage_sparse"))
        self.assertGreaterEqual(rec["n"], 70)
        file_only = MU.prepare_game([stripped], [], as_of="2026-11-06", home_players=[tatum], attach_shared_priors=False)
        self.assertGreaterEqual(file_only["home"][0]["n"], 5)
        self.assertLess(file_only["home"][0]["n"], rec["n"])

    def test_cutoff_still_excludes_future_dates_and_dedupes(self):
        import minutes_uncertainty as MU
        rows = [
            {"date": "2026-10-20", "min": 38, "pts": 13, "source": "file"},
            {"date": "2026-10-20", "min": 38, "pts": 13, "source": "stats.nba.com leaguegamelog", "season": "2026-27"},
            {"date": "2026-10-30", "min": 35},
            {"date": "2026-11-08", "min": 40},
        ]
        merged = MU.merge_dated_logs(rows[:1], rows[1:])
        self.assertEqual([r["date"] for r in merged], ["2026-10-20", "2026-10-30", "2026-11-08"])
        kept, leaked = MU.historical_logs({"game_logs": merged}, "2026-11-06")
        self.assertEqual(len(kept), 2)
        self.assertEqual(leaked, 1)

    @lb_test_sandbox.needs('basketball/data/teams/celtics/players/jayson_tatum.json')
    def test_holdout_reports_mae_without_accuracy_claim(self):
        import minutes_uncertainty as MU
        tatum = json.loads((ROOT / "basketball" / "data" / "teams" / "celtics" / "players" / "jayson_tatum.json").read_text(encoding="utf-8"))
        enriched = MU.enrich_player_with_shared_logs(tatum, MU.load_prior_gamelogs()["index"])
        out = MU.evaluate_minutes_holdout(enriched, "2026-10-01", "2026-11-06")
        self.assertFalse(out["accuracy_improvement_claimed"])
        self.assertFalse(out["causal_claim"])
        if out["status"] == "ok":
            self.assertGreaterEqual(out["n_train"], 70)
            self.assertGreaterEqual(out["n_heldout"], 5)
            self.assertIsInstance(out["mae_minutes"], float)


class MinutesConventionTests(SocketGuard):
    def test_unrounded_regulation_sum_is_exactly_240_published_may_differ(self):
        n_poss = 199
        trips = {"A": 221, "B": 210, "C": 198, "D": 187, "E": 179}
        self.assertEqual(sum(trips.values()), 5 * n_poss)
        unrounded = {nm: 48.0 * v / n_poss for nm, v in trips.items()}
        self.assertAlmostEqual(sum(unrounded.values()), 240.0, places=9)
        published = {nm: round(v, 1) for nm, v in unrounded.items()}
        self.assertGreater(abs(sum(published.values()) - 240.0), 1e-9)
        self.assertTrue(abs(sum(unrounded.values()) - 240.0) < 1e-9)

    def test_foul_replacement_and_ot_clock_are_zero_sum_or_exposed(self):
        n_poss = 200
        per = 48.0 / n_poss
        planned = {nm: 48.0 for nm in ("A", "B", "C", "D", "E")}
        self.assertAlmostEqual(sum(planned.values()), 240.0, places=9)
        adj = {"A": -10, "F": 10}  # foul-out replacement of 10 trips
        actual = dict(planned)
        actual["A"] = actual.get("A", 0) + adj["A"] * per
        actual["F"] = actual.get("F", 0) + adj["F"] * per
        self.assertAlmostEqual(sum(actual.values()), 240.0, places=9)
        ot_poss = int(round(n_poss * 5 / 48))
        ot_unrounded = 5 * ot_poss * per
        self.assertGreater(abs(ot_unrounded - 25.0), 0.0)  # discrete clock vs 5x5 wall-clock
        self.assertAlmostEqual(ot_unrounded, ot_poss * 48.0 / n_poss * 5, places=9)


class ShotAndXgTests(SocketGuard):
    @lb_test_sandbox.needs('basketball/data/_public/shotchartdetail_tatum_2023-24.json')
    def test_shotchartdetail_sample_is_dated_and_not_applied_as_tas_shrink(self):
        import shot_context as SC
        path = ROOT / "basketball" / "data" / "_public" / "shotchartdetail_tatum_2023-24.json"
        self.assertTrue(path.exists())
        payload = json.loads(path.read_text(encoding="utf-8"))
        rows = headers = None
        for block in payload.get("resultSets") or []:
            if block.get("name") == "Shot_Chart_Detail":
                headers, rows = block.get("headers"), block.get("rowSet")
        out = SC.ingest_shot_chart_rows(rows, headers=headers, source_meta={
            "url": "https://stats.nba.com/stats/shotchartdetail",
            "player_id": 1628369, "season": "2023-24", "historical_only": True,
        })
        self.assertGreaterEqual(out["n_shots"], 1000)
        self.assertEqual(out["n_with_date"], out["n_shots"])
        self.assertEqual(out["n_with_xy"], out["n_shots"])
        self.assertFalse(out["engine_apply"])
        self.assertTrue(out["not_current_feed"])
        self.assertEqual(out["date_min"], "2023-10-25")

    def test_statsbomb_historical_xg_is_not_current_epl(self):
        import shot_context as SC
        events = [{
            "type": {"name": "Shot"},
            "shot": {"statsbomb_xg": 0.22, "outcome": {"name": "Goal"}},
            "location": [108, 40], "period": 1, "minute": 12,
        }]
        out = SC.validate_historical_xg(events, source_meta={"competition": "Premier League 2015/2016"})
        self.assertEqual(out["n_with_measured_xg"], 1)
        self.assertTrue(out["historical_only"])
        self.assertTrue(out["not_current_epl"])
        self.assertFalse(out["represented_as_live_current"])
        self.assertFalse(out["engine_apply"])


class PossessionCoverageTests(SocketGuard):
    def test_pbpstats_archive_without_lineups_does_not_train(self):
        import lineup_impact as LI
        rows = [{
            "ENDTIME": "00:02", "EVENTS": "x", "FG2A": 1, "FG2M": 1, "FG3A": 0, "FG3M": 0,
            "GAMEDATE": "2023-11-03", "GAMEID": "22300001", "OPPONENT": "IND",
            "PERIOD": 4, "STARTSCOREDIFFERENTIAL": -5, "STARTTIME": "00:07",
            "STARTTYPE": "Off Timeout", "TURNOVERS": 0,
        }]
        out = LI.ingest_pbpstats_table(rows, source_meta={"file": "fixture"})
        self.assertEqual(out["n_dated"], 1)
        self.assertEqual(out["n_with_five_on_five"], 0)
        self.assertFalse(out["trained"])
        self.assertFalse(out["validation_relaxed"])
        self.assertFalse(out["on_off_used_as_rapm"])
        self.assertIn("five_on_five_off_def_lineups_absent", out["shortfall"])


class ForwardCorpusTests(SocketGuard):
    def test_classify_eligible_legacy_unusable_and_no_retro_promotion(self):
        import line_bookie as LB; FC = LB.forward_corpus
        import line_bookie as LB; FG = LB.forward_grading
        eligible = FC.classify_document({
            "prediction_lock": {"sha256": "abc", "locked_at": "2026-10-01T00:00:00+00:00",
                                "prediction": {"as_of": "2026-10-01T00:00:00+00:00",
                                               "cutoff": {"tip": "2026-10-02T00:00:00+00:00", "date": "2026-10-02"}}},
            "truth": {"home": 110, "away": 104},
        }, Path("comms/done/packets/real.json"))
        self.assertEqual(eligible["status"], FG.ELIGIBLE)
        self.assertEqual(eligible["truth"], "present")
        legacy = FC.classify_document({"sim_vs_actual": {"actual": {"home": 1}}}, Path("comms/done/packets/autopsy.json"))
        self.assertEqual(legacy["status"], FG.LEGACY)
        retro = FC.classify_document({
            "forecast_kind": "current_run_retro",
            "prediction_lock": {"prediction": {"as_of": "2026-10-01T00:00:00+00:00"}},
            "truth": {"home": 1},
        }, Path("logs/verify/fake.json"))
        self.assertEqual(retro["status"], FG.UNUSABLE)

        box = FC.classify_document(
            {"sim_vs_actual": {"actual_box": {"home": 110, "away": 101}}},
            Path("comms/done/packets/autopsy_box.json"),
        )
        self.assertEqual(box["status"], FG.LEGACY)
        kalshi = FC.classify_document(
            {"outcome": "error", "ticker": "KXNBATOTAL-26OCT27BKNBOS-223", "kind": "single"},
            Path("logs/kalshi/agent_exec.jsonl"),
        )
        self.assertIsNone(kalshi)
        soccer = FC.classify_document({
            "p": [0.5, 0.25, 0.25],
            "score": "1-0",
            "outcome": "H",
            "kickoff_et": "2026-10-18 15:00 ET",
            "rows": [{"ts": "2026-10-18T04:27:26-04:00", "kind": "prematch", "p": [0.5, 0.25, 0.25]}],
        }, Path("soccer/logs/predictions/graded.jsonl"))
        self.assertEqual(soccer["status"], FG.ELIGIBLE)
        self.assertEqual(soccer["actual_three_way"], "home")
        game = FC.classify_document({
            "event_id": "1",
            "date": "2026-10-12",
            "made_at": "2026-10-20T12:51:45+00:00",
            "actual": {"home": 100, "away": 98},
            "sims": [{"home": 102}],
        }, Path("basketball/logs/autopsy/games/sample.json"))
        self.assertEqual(game["status"], FG.UNUSABLE)

        noscore = FC.classify_document({
            "p": [0.5, 0.25, 0.25],
            "kickoff_et": "2026-10-18 15:00 ET",
            "ts": "2026-10-18T04:27:26-04:00",
            "kind": "prematch",
        }, Path("soccer/logs/predictions/prematch_20261018.jsonl"))
        self.assertIsNone(noscore)
        retro_named = FC.classify_document({
            "p": [0.5, 0.25, 0.25],
            "score": "1-0",
            "outcome": "H",
            "kickoff_et": "2026-10-18 15:00 ET",
            "ts": "2026-10-18T04:27:26-04:00",
            "kind": "RETRO_prematch",
            "retro": True,
        }, Path("soccer/logs/predictions/RETRO_prematch_20261021.jsonl"))
        self.assertEqual(retro_named["status"], FG.UNUSABLE)


class AdaptiveDefaultTests(SocketGuard):
    def test_adaptive_cpu_cap_default_remains_disabled(self):
        import line_bookie as LB; JE = LB.joint_eval
        old = os.environ.get("LB_RUN_BUDGET_CPU_CAP")
        os.environ.pop("LB_RUN_BUDGET_CPU_CAP", None)
        try:
            self.assertEqual(JE.resolve_cpu_cap(), 0)
        finally:
            if old is not None:
                os.environ["LB_RUN_BUDGET_CPU_CAP"] = old


if __name__ == "__main__":
    unittest.main()
