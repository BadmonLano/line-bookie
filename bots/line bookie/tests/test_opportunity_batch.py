"""Offline opportunity-batch tests: receipt sheets, adoption, minutes, joints.

Patches external sinks and execution. Socket deny. No live relay files, no bets.
"""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import json
import os
import random
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

R = Path(__file__).resolve().parents[1]


def deny(*a, **k):
    raise AssertionError("NETWORK FORBIDDEN")


class OpportunityBatch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="lb-opp-")
        self.d = Path(self.tmp.name)
        self.sock = socket.socket
        socket.socket = deny
        socket.create_connection = deny
        sys.path.insert(0, str(R))
        sys.path.insert(0, str(R / "basketball" / "micro"))
        sys.path.insert(0, str(R / "soccer" / "micro"))

    def tearDown(self):
        socket.socket = self.sock
        for p in (str(R), str(R / "basketball" / "micro"), str(R / "soccer" / "micro")):
            while p in sys.path:
                sys.path.remove(p)
        self.tmp.cleanup()

    def _packet(self):
        return {
            "home": "celtics", "away": "hornets", "date": "2026-11-06",
            "game_key": "nba:2026-11-06:celtics:hornets",
            "dir": str(self.d / "pkt"),
            "packet_dir": str(self.d / "pkt"),
            "prediction_lock": {"sha256": "abc123lockedprediction", "phase": "before_send_to_agent_market_lookup",
                                "prediction": {"schema": "line-bookie-prediction-lock/v2"}},
            "box_home": [{"name": "Tatum", "min": 34, "pts": 24.2, "ast": 5, "reb": 8}],
            "box_away": [{"name": "Ball", "min": 31, "pts": 16.1, "ast": 7, "reb": 5}],
            "home_score": {"mean": 112.4}, "away_score": {"mean": 108.1},
            "coached_mc": {"box_home": [{"name": "Tatum", "min": 33, "pts": 23.0, "ast": 5, "reb": 7}],
                           "box_away": [{"name": "Ball", "min": 30, "pts": 15.4, "ast": 6.5, "reb": 5}],
                           "home_score": {"mean": 111.0}, "away_score": {"mean": 107.0},
                           "score_pairs": [[114, 108], [109, 111], [120, 101], [110, 110]],
                           "player_runs": {"keys": ["pts", "reb", "ast", "tpm", "stl", "blk"],
                                           "home": {"Tatum": [[28, 8, 6, 3, 1, 0], [18, 6, 4, 1, 0, 1],
                                                              [31, 9, 5, 4, 2, 0], [22, 7, 5, 2, 1, 1]]},
                                           "away": {"Ball": [[20, 5, 8, 2, 1, 0], [12, 4, 6, 1, 2, 0],
                                                             [17, 6, 7, 3, 0, 0], [15, 5, 9, 1, 1, 0]]}}},
            "score_pairs": [[113, 107], [108, 110], [119, 102], [111, 109]],
            "player_runs": {"keys": ["pts", "reb", "ast", "tpm", "stl", "blk"],
                            "home": {"Tatum": [[27, 8, 5, 2, 1, 0], [19, 7, 4, 1, 0, 0],
                                               [30, 9, 6, 4, 1, 1], [21, 6, 5, 2, 0, 0]]},
                            "away": {"Ball": [[19, 5, 8, 2, 1, 0], [14, 4, 7, 1, 1, 0],
                                              [16, 5, 6, 2, 0, 1], [15, 6, 8, 1, 2, 0]]}},
            "samples_coherent": True,
            "coached_game": {"lines_home": [{"name": "Tatum", "min": 36, "pts": 31, "ast": 6, "reb": 9}],
                             "lines_away": [{"name": "Ball", "min": 28, "pts": 12, "ast": 8, "reb": 4}],
                             "home_score": 118, "away_score": 104},
        }

    def test_receipt_status_distinguishes_fill_from_acceptance(self):
        import line_bookie as LB; PS = LB.projection_sheet
        resting = PS.classify_receipt({"status": "resting", "count": 4, "result": {"ok": True, "order": {"status": "resting", "remaining_count": 4}}})
        self.assertEqual(resting["status"], "accepted_unfilled")
        self.assertTrue(resting["accepted"])
        self.assertEqual(resting["fill_exposure"]["filled_count"], 0)
        self.assertFalse(resting["fill_exposure"]["filled"])
        filled = PS.classify_receipt({"status": "filled", "filled_count": 3, "requested_count": 3})
        self.assertEqual(filled["status"], "placed")
        self.assertTrue(filled["fill_exposure"]["filled"])
        partial = PS.classify_receipt({"status": "filled", "filled_count": 1, "count": 4})
        self.assertEqual(partial["status"], "partial")
        rejected = PS.classify_receipt({"status": "refused", "reason": "agent_execution_enabled is false"})
        self.assertEqual(rejected["status"], "rejected")
        self.assertFalse(rejected["accepted"])

    def test_attach_sheet_before_notify_never_resims(self):
        import line_bookie as LB; PS = LB.projection_sheet
        pkt = self._packet()
        request = {
            "id": "ord-sheet-1",
            "type": "order",
            "packet": pkt,
            "proposal": {"candidates": [{"player": "Tatum", "team_side": "home", "stat": "pts", "desired_threshold": 20}]},
            "updated_projection": {"box_home": [{"name": "Tatum", "pts": 99}]},
            "resim": {"home_score": 200},
        }
        rc = {"id": "ord-sheet-1", "status": "resting", "count": 2,
              "result": {"ok": True, "order": {"status": "resting", "remaining_count": 2}},
              "received": request}
        PS.attach_locked_sheet(rc, request)
        sheet = rc["projection_sheet"]
        self.assertEqual(sheet["status"], "accepted_unfilled")
        self.assertFalse(sheet["regenerate_after_odds"])
        tatum = sheet["layers"]["raw_mc"]["home"][0]
        self.assertEqual(tatum["pts"], 24.2)
        self.assertNotEqual(tatum["pts"], 99)
        captured = []

        def fake_send(msg, **k):
            captured.append(msg)
            return True

        import line_bookie as LB; TG = LB.tg_notify
        import line_bookie as LB
        with mock.patch.object(TG, "send", fake_send), mock.patch.object(LB, "send", fake_send):
            TG.order_alert(rc)
        self.assertTrue(captured)
        self.assertIn("Locked prediction", captured[0])
        self.assertIn("Acceptance=", captured[0])

    def test_order_intake_persists_sheet_without_execution_or_relay(self):
        import importlib
        os.environ["LB_INTAKE_DIR"] = str(self.d / "orders")
        os.environ["LB_RECEIPT_DIR"] = str(self.d / "receipts")
        os.environ["LB_BET_REASONS"] = str(self.d / "bet_reasons.jsonl")
        (self.d / "orders").mkdir()
        (self.d / "receipts").mkdir()
        socket.socket = self.sock
        try:
            import line_bookie as LB
            risk_limits = LB.risk_limits
            OI = LB.order_intake
        finally:
            socket.socket = deny
            socket.create_connection = deny
        pkt = self._packet()
        req = {
            "id": "bgtest-sheet-persist",
            "type": "order",
            "packet": pkt,
            "proposal": {"candidates": [{"player": "Tatum", "team_side": "home", "stat": "pts", "desired_threshold": 15}]},
            "legs": [{"ticker": "KXFAKE-GAME", "side": "yes"}],
        }
        canned = {
            "id": "bgtest-sheet-persist", "type": "order", "status": "resting", "count": 2,
            "result": {"ok": True, "order": {"status": "resting", "remaining_count": 2}},
            "received": req, "dry_run": True, "ticker": "KXFAKE-GAME",
        }
        req_path = self.d / "orders" / "bgtest-sheet-persist.json"
        req_path.write_text(json.dumps(req), encoding="utf-8")
        place = mock.Mock(side_effect=AssertionError("execution forbidden"))
        import line_bookie as LB
        with mock.patch.object(OI, "handle", return_value=dict(canned)), \
                mock.patch.object(LB, "handle", return_value=dict(canned)), \
                mock.patch.object(OI, "_remember", lambda *a, **k: None), \
                mock.patch.object(LB, "_remember", lambda *a, **k: None), \
                mock.patch.object(LB, "log_ticket", lambda *a, **k: None), \
                mock.patch.object(LB, "orders") as lb_orders:
            if hasattr(lb_orders, "place_agent"):
                lb_orders.place_agent = place
            rc = OI.process(req_path, dry=True, write=True)
        self.assertIsNotNone(rc)
        self.assertIn("projection_sheet", rc)
        self.assertEqual(rc["projection_sheet"]["status"], "accepted_unfilled")
        receipt_files = list((self.d / "receipts").glob("receipt_*.json"))
        self.assertTrue(receipt_files)
        saved = json.loads(receipt_files[0].read_text(encoding="utf-8"))
        self.assertEqual(saved["projection_sheet"]["prediction_lock"]["sha256"], "abc123lockedprediction")
        live_relay = R / "comms" / "relay"
        for f in receipt_files:
            self.assertNotEqual(f.resolve(), (live_relay / f.name).resolve() if live_relay.exists() else f)
            self.assertTrue(str(f).startswith(str(self.d)))
        place.assert_not_called()

    def test_adoption_immutable_revisions_and_missing(self):
        import line_bookie as LB; AD = LB.adoption
        import line_bookie as autopsy
        folder = self.d / "pkt"
        folder.mkdir()
        self.assertEqual(AD.load(folder)["status"], "missing")
        first = AD.persist(folder, {"box_home": [{"name": "Tatum", "pts": 25}]}, source="agent", note="final box")
        second = AD.persist(folder, {"box_home": [{"name": "Tatum", "pts": 27}]}, source="user", note="adjusted")
        self.assertEqual(first["revision"], 1)
        self.assertEqual(second["revision"], 2)
        self.assertEqual(second["parent_sha256"], first["sha256"])
        self.assertTrue(Path(first["path"]).is_file())
        self.assertTrue(Path(second["path"]).is_file())
        self.assertEqual(AD.load(folder)["adopted"]["box_home"][0]["pts"], 27)
        rev1 = json.loads(Path(first["path"]).read_text(encoding="utf-8"))
        self.assertEqual(rev1["adopted"]["box_home"][0]["pts"], 25)
        with self.assertRaises(ValueError):
            AD.persist(folder, None, source="agent")
        p1 = AD.persist_proposal(folder, {"parlays": [{"size": 2, "legs": [1]}]}, source="agent")
        p2 = AD.persist_proposal(folder, {"parlays": [{"size": 3, "legs": [1, 2, 3]}]}, source="user")
        self.assertEqual(p2["parent_sha256"], p1["sha256"])
        pkt = self._packet()
        pkt["dir"] = str(folder)
        out = {"kind": "autopsy", "game_key": pkt["game_key"], "tickets_graded": [],
               "sim_vs_actual": {}, "summary": {}}
        actual = {"home": 109, "away": 111, "box": {"home": [{"name": "Tatum", "pts": 18, "min": 28}],
                                                     "away": [{"name": "Ball", "pts": 20, "min": 30}]}}
        autopsy.attach_analysis(out, pkt, actual, [{"id": "t1", "won": False, "status": "filled"}])
        self.assertEqual(out["kind"], "autopsy")
        self.assertIn("layer_comparison", out)
        self.assertEqual(out["layer_comparison"]["layers"]["final_agent_adopted"]["adopted"]["box_home"][0]["pts"], 27)
        self.assertIn("raw_mc", out["layer_comparison"]["layers"])
        self.assertIn("coached_mc", out["layer_comparison"]["layers"])
        self.assertTrue(out["layer_comparison"]["layers"]["one_coached_game"]["not_the_mean"])
        self.assertIn("forward_grade", out)
        self.assertIn("this_game", out["forward_grade"])
        import line_bookie as LB; chair = LB.chair_gateway
        from readiness_fixture import fresh_fixture
        row = chair.evaluate(fresh_fixture({"home": "x", "game_key": "nba:test"}))
        self.assertEqual(row.get("adopted_projection", {}).get("status"), "missing")
        self.assertFalse(row.get("adopted_projection", {}).get("synthesized", True))

    @lb_test_sandbox.needs('basketball/data/teams/celtics/team.json', 'basketball/data/teams/hornets/team.json')
    def test_provenance_hashes_real_files_and_does_not_claim_summary_repro(self):
        import line_bookie as LB; PL = LB.prediction_lock
        sim = {
            "dir": str(self.d),
            "home": "celtics",
            "away": "hornets",
            "date": "2026-11-06",
            "tip": "2026-11-06T19:00:00-05:00",
            "box_home": [{"name": "Tatum", "pts": 24}],
            "box_away": [{"name": "Ball", "pts": 16}],
            "data_freshness": {"ok": False, "stale": ["injuries"], "ages_h": {"injuries": 12, "gamelogs": 1},
                               "checked_at": "2026-11-06T12:00:00-05:00"},
        }
        pred = PL.payload(sim)
        man = pred["input_manifest"]
        self.assertEqual(man["reproducibility"], "content_hashed")
        self.assertTrue(man["content"]["files"])
        self.assertIn("does not by itself reproduce", man["note"])
        self.assertEqual(man["tip"], sim["tip"])
        self.assertEqual(pred["freshness"]["readiness"], "stale_inputs")
        self.assertNotEqual(pred["freshness"]["readiness"], "ready")
        self.assertNotEqual(pred["freshness"]["as_of_status"], "current")

    @lb_test_sandbox.needs('basketball/data/teams/celtics/players/jayson_tatum.json', 'basketball/data/teams/hornets/team.json', 'soccer/data/epl/arsenal/team.json')
    def test_playbook_accounting_reads_local_json_only(self):
        """Prior 'no playbooks' skip was a sandbox/glob artifact (teams/ nested)."""
        celtics = R / "basketball" / "data" / "teams" / "celtics" / "team.json"
        hornets = R / "basketball" / "data" / "teams" / "hornets" / "team.json"
        arsenal = R / "soccer" / "data" / "epl" / "arsenal" / "team.json"
        self.assertTrue(celtics.is_file())
        self.assertTrue(hornets.is_file())
        self.assertTrue(arsenal.is_file())
        for path in (celtics, hornets, arsenal):
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertIsInstance(data, dict)
            self.assertTrue(data.get("roster") or data.get("squad"))
        tatum = json.loads((R / "basketball" / "data" / "teams" / "celtics" / "players" / "jayson_tatum.json").read_text(encoding="utf-8"))
        checked = 0
        for row in tatum.get("game_logs") or []:
            try:
                fgm, tpm, ftm, pts = float(row["fgm"]), float(row["tpm"]), float(row["ftm"]), float(row["pts"])
            except (KeyError, TypeError, ValueError):
                continue
            expect = (fgm - tpm) * 2 + tpm * 3 + ftm
            self.assertEqual(expect, pts, msg=f"Tatum {row.get('date')} pts accounting {expect} != {pts}")
            checked += 1
        self.assertGreaterEqual(checked, 1)

    def test_minutes_learned_cutoff_constraints_and_soccer_fallback(self):
        import minutes_uncertainty as MU
        player = {
            "name": "Star",
            "role": "starter",
            "game_logs": [
                {"date": "2026-10-20", "min": 36},
                {"date": "2026-10-22", "min": 34},
                {"date": "2026-10-25", "min": 38},
                {"date": "2026-10-28", "min": 0, "status": "DNP"},
                {"date": "2026-11-07", "min": 48},
            ],
        }
        learned = MU.learn_player(player, "2026-11-06")
        self.assertEqual(learned["method"], "learned_shrinkage")
        self.assertEqual(learned["n"], 4)
        self.assertEqual(learned["leaked_excluded"], 1)
        self.assertGreater(learned["p_dnp"], 0)
        missing = MU.learn_player({"name": "New", "role": "bench"}, "2026-11-06")
        self.assertEqual(missing["method"], "fallback_not_learned")
        no_asof = MU.learn_player(player, None)
        self.assertEqual(no_asof["method"], "fallback_not_learned")
        roster = [
            {"name": "Star", "role": "starter", "min_cap": 26},
            {"name": "OutMan", "injury_status": "Out"},
            {"name": "Bench", "role": "bench"},
        ]
        learned_rows = [
            MU.learn_player(player, "2026-11-06"),
            {"name": "OutMan", "method": "fallback_not_learned", "mean": 16, "sd": 4, "p_dnp": 0},
            {"name": "Bench", "method": "fallback_not_learned", "mean": 16, "sd": 4, "p_dnp": 0},
        ]
        a = MU.sample_team(random.Random(7), learned_rows, roster)
        b = MU.sample_team(random.Random(7), learned_rows, roster)
        c = MU.sample_team(random.Random(8), learned_rows, roster)
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)
        self.assertEqual(a["OutMan"], 0)
        self.assertLessEqual(a["Star"], 26)
        uncapped = [{"name": f"P{i}", "role": "bench"} for i in range(10)]
        rows = [{"name": f"P{i}", "mean": 24, "sd": 3, "p_dnp": 0} for i in range(10)]
        filled = MU.sample_team(random.Random(3), rows, uncapped)
        self.assertAlmostEqual(sum(filled.values()), 240.0, places=1)
        soccer = MU.learn_soccer_player({
            "name": "Saka",
            "season_stats": {"starts": 7, "appearances": 7, "minutes": 598},
        }, "2026-11-06")
        self.assertEqual(soccer["method"], "fallback_not_learned")
        self.assertIsNone(soccer["p_start"])
        dated = MU.learn_soccer_player({
            "name": "Saka",
            "game_logs": [
                {"date": "2026-10-01", "start": True, "min": 90},
                {"date": "2026-10-08", "start": False, "min": 20},
                {"date": "2026-11-10", "start": True, "min": 90},
            ],
        }, "2026-11-06")
        self.assertEqual(dated["method"], "learned_start_rate")
        self.assertEqual(dated["n"], 2)
        self.assertEqual(dated["leaked_excluded"], 1)

    def test_joint_aligned_runs_not_multiplied_and_budget_honesty(self):
        import line_bookie as LB; JE = LB.joint_eval
        import line_bookie as LB; RB = LB.run_budget
        import line_bookie as LB; sim_proposals = LB.sim_proposals
        pkt = self._packet()
        legs = [
            {"player": "Tatum", "team_side": "home", "stat": "pts", "desired_threshold": 20, "comparison": "at_least", "game_key": pkt["game_key"]},
            {"player": "Ball", "team_side": "away", "stat": "ast", "desired_threshold": 8, "comparison": "at_least", "game_key": pkt["game_key"]},
        ]
        raw = JE.evaluate_legs(legs, pkt, layer="raw", packet=pkt)
        self.assertEqual(raw["method"], "aligned_run_count_not_multiplied_marginals")
        self.assertEqual(raw["n_valid"], 4)
        # Runs 0,2,3 Tatum>=20 and Ball ast>=6: (27,8) (30,6) (21,8) -> 3 hits; run 1 is 19/7 miss
        self.assertEqual(raw["hits"], 2)
        self.assertFalse(raw["market_used"])
        m1 = JE.evaluate_legs([legs[0]], pkt, layer="raw", packet=pkt)["p"]
        m2 = JE.evaluate_legs([legs[1]], pkt, layer="raw", packet=pkt)["p"]
        self.assertNotAlmostEqual(raw["p"], m1 * m2)
        mixed = JE.evaluate_legs(legs + [{"player": "Tatum", "stat": "pts", "desired_threshold": 20, "game_key": "nba:other"}], pkt, packet=pkt)
        self.assertEqual(mixed["status"], "unavailable")
        self.assertEqual(mixed["reason"], "multi_game_runs_not_matched")
        bad = JE.evaluate_legs([
            {"player": "Tatum", "team_side": "home", "stat": "pts", "desired_threshold": 25, "comparison": "at_least"},
            {"player": "Tatum", "team_side": "home", "stat": "pts", "desired_threshold": 15, "comparison": "at_most"},
        ], pkt, packet=pkt)
        self.assertEqual(bad["status"], "rejected")
        zero = RB.diagnose(0, 1000)
        self.assertEqual(zero["status"], "uncertain_upper_bound")
        self.assertGreater(zero["interval"]["high"], 0)
        self.assertEqual(zero["p_hat"], 0)
        one = RB.diagnose(1, 1000)
        self.assertEqual(one["status"], "insufficient_precision")
        plan = RB.batch_plan(1000, RB.recommended_n(0.001), cpu_cap=0)
        self.assertEqual(plan["extra_allowed"], 0)
        self.assertFalse(plan["will_execute"])
        built = sim_proposals.build(pkt, {"regular_combo_min_legs": {"value": 2}, "regular_combo_max_legs": {"value": 2},
                                          "lottery_combo_min_legs": {"value": 15}, "lottery_combo_max_legs": {"value": 15}})
        self.assertTrue(built["parlays"] or built["status"] == "INSUFFICIENT_EVIDENCE")
        if built.get("parlays"):
            joint = built["parlays"][0].get("joint_from_runs") or {}
            self.assertIn("raw", joint)
            self.assertNotEqual(joint["raw"].get("method"), "product_of_marginals")

    def test_soccer_ancillary_regulation_or_excluded(self):
        import importlib
        socket.socket = self.sock
        try:
            SM = importlib.import_module("sc_match")
        finally:
            socket.socket = deny
            socket.create_connection = deny
        r = {
            "home": {"goals": 2, "stats": {"goals": 2, "shots": 18},
                     "box": [{"name": "Striker", "g": 2, "tkl": 9, "int": 4, "offs": 2, "min": 120}]},
            "away": {"goals": 2, "stats": {"goals": 2, "shots": 11},
                     "box": [{"name": "Winger", "g": 1, "tkl": 7, "int": 3, "offs": 1, "min": 108}]},
            "reg": [1, 1],
            "reg_stats": {"home": {"goals": 1, "shots": 12}, "away": {"goals": 1, "shots": 9}},
            "reg_boxes": {"home": {"Striker": {"name": "Striker", "g": 1, "tkl": 5, "int": 2, "offs": 1, "min": 90}},
                          "away": {"Winger": {"name": "Winger", "g": 0, "tkl": 4, "int": 1, "offs": 0, "min": 90}}},
            "ancillary_settlement_scope": "regulation",
        }
        out = SM.apply_regulation_settlement(r)
        self.assertEqual(out["settlement_scope"], "regulation")
        self.assertEqual(out["ancillary_settlement_scope"], "regulation")
        self.assertEqual(out["home"]["box"][0]["tkl"], 5)
        r2 = {
            "home": {"goals": 2, "stats": {"goals": 2}, "box": [{"name": "Striker", "tkl": 9, "int": 4, "offs": 2}]},
            "away": {"goals": 1, "stats": {"goals": 1}, "box": [{"name": "Winger", "tkl": 8, "int": 3, "offs": 1}]},
            "reg": [1, 0],
            "reg_boxes": {"home": {"Striker": {"name": "Striker", "tkl": 9, "int": 4, "offs": 2}},
                          "away": {"Winger": {"name": "Winger", "tkl": 8, "int": 3, "offs": 1}}},
        }
        out2 = SM.apply_regulation_settlement(r2)
        self.assertTrue(str(out2["ancillary_settlement_scope"]).startswith("unavailable"))
        self.assertNotIn("tkl", out2["home"]["box"][0])

    @lb_test_sandbox.needs('basketball/data/teams/celtics/players/jayson_tatum.json')
    def test_real_tatum_logs_no_future_leak_when_cutoff_applied(self):
        import minutes_uncertainty as MU
        tatum = json.loads((R / "basketball" / "data" / "teams" / "celtics" / "players" / "jayson_tatum.json").read_text(encoding="utf-8"))
        as_of = "2026-10-26"
        rec = MU.learn_player(tatum, as_of)
        self.assertIn(rec["method"], ("learned_shrinkage", "shrinkage_sparse"))
        kept, leaked = MU.historical_logs(tatum, as_of)
        self.assertTrue(all(str(r.get("date")) < as_of for r in kept))
        self.assertGreaterEqual(leaked, 0)
        if leaked:
            self.assertTrue(any(str(r.get("date")) >= as_of for r in tatum.get("game_logs") or []))


if __name__ == "__main__":
    unittest.main(verbosity=2)
