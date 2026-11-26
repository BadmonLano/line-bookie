"""Offline fixtures for projection sheets and autopsy layer comparisons. No sends."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import socket
import sys
import tempfile
import unittest
from pathlib import Path

R = Path(__file__).resolve().parents[1]


def deny(*a, **k):
    raise AssertionError("NETWORK/TELEGRAM FORBIDDEN")


class SheetAndAutopsy(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="lb-sheet-")
        self.sock = socket.socket
        socket.socket = deny
        socket.create_connection = deny
        sys.path.insert(0, str(R))

    def tearDown(self):
        socket.socket = self.sock
        while str(R) in sys.path:
            sys.path.remove(str(R))
        self.tmp.cleanup()

    def packet(self):
        return {
            "home": "celtics", "away": "hornets", "date": "2026-11-06",
            "prediction_lock": {"sha256": "abc123lockedprediction", "phase": "before_send_to_agent_market_lookup",
                                "prediction": {"schema": "line-bookie-prediction-lock/v2"}},
            "box_home": [{"name": "Tatum", "min": 34, "pts": 24.2, "ast": 5}],
            "box_away": [{"name": "Ball", "min": 31, "pts": 16.1, "ast": 7}],
            "home_score": {"mean": 112.4}, "away_score": {"mean": 108.1},
            "coached_mc": {"box_home": [{"name": "Tatum", "min": 33, "pts": 23.0, "ast": 5}],
                           "box_away": [{"name": "Ball", "min": 30, "pts": 15.4, "ast": 6.5}],
                           "home_score": {"mean": 111.0}, "away_score": {"mean": 107.0}},
            "coached_game": {"lines_home": [{"name": "Tatum", "min": 36, "pts": 31, "ast": 6}],
                             "lines_away": [{"name": "Ball", "min": 28, "pts": 12, "ast": 8}],
                             "home_score": 118, "away_score": 104},
        }

    def test_proposal_sheet_both_teams_and_not_mean_label(self):
        import line_bookie as LB; PS = LB.projection_sheet
        proposal = {"candidates": [{"player": "Tatum", "team_side": "home", "stat": "pts", "desired_threshold": 15}]}
        sheet = PS.build_proposal_sheet(self.packet(), proposal)
        self.assertEqual(sheet["status"], "proposal")
        self.assertEqual(sheet["layers"]["raw_mc"]["home"][0]["name"], "Tatum")
        self.assertEqual(sheet["layers"]["raw_mc"]["away"][0]["name"], "Ball")
        self.assertTrue(sheet["layers"]["one_coached_game"]["not_the_mean"])
        self.assertIn("NOT the mean", sheet["one_coached_game_disclaimer"])
        self.assertEqual(sheet["selected_legs"][0]["layer_values"]["raw_mc"], 24.2)
        self.assertEqual(sheet["prediction_lock"]["sha256"], "abc123lockedprediction")
        self.assertFalse(sheet["regenerate_after_odds"])

    def test_missing_projection_explicit_warning(self):
        import line_bookie as LB; PS = LB.projection_sheet
        sheet = PS.build_proposal_sheet({"home": "x"}, {"candidates": []})
        self.assertEqual(sheet["status"], "missing_projection")
        self.assertIn("Do not invent", sheet["warning"])

    def test_receipt_placed_partial_rejected_no_fake_confirm(self):
        import line_bookie as LB; PS = LB.projection_sheet
        pkt = self.packet()
        placed = PS.build_receipt_sheet(pkt, {"status": "filled", "filled_count": 2, "requested_count": 2, "id": "ord1"})
        self.assertEqual(placed["status"], "placed")
        partial = PS.build_receipt_sheet(pkt, {"status": "filled", "filled_count": 1, "requested_count": 4, "id": "ord2"})
        self.assertEqual(partial["status"], "partial")
        self.assertIn("partial", partial["warning"].lower())
        rejected = PS.build_receipt_sheet(pkt, {"status": "rejected", "reason": "insufficient funds"})
        self.assertEqual(rejected["status"], "rejected")
        none = PS.build_receipt_sheet(pkt, None)
        self.assertEqual(none["status"], "no_receipt")
        self.assertIn("Do not treat this as confirmed", none["warning"])
        self.assertEqual(placed["prediction_lock"]["sha256"], "abc123lockedprediction")

    def test_autopsy_keeps_every_layer_and_separates_hypotheses(self):
        import line_bookie as LB; AL = LB.autopsy_layers
        report = AL.build(self.packet(), actual={
            "home": [{"name": "Tatum", "min": 28, "pts": 18, "ast": 4}],
            "away": [{"name": "Ball", "min": 30, "pts": 20, "ast": 9}],
            "score": {"home": 109, "away": 111},
        }, tickets=[{"id": "t1", "won": False}], adopted={"source": "chair_proposal"})
        layers = report["layers"]
        self.assertIn("raw_mc", layers)
        self.assertIn("coached_mc", layers)
        self.assertTrue(layers["one_coached_game"]["not_the_mean"])
        self.assertEqual(layers["final_agent_adopted"]["source"], "chair_proposal")
        self.assertEqual(layers["bets"][0]["id"], "t1")
        self.assertEqual(layers["actual"]["home"][0]["pts"], 18)
        self.assertTrue(report["measured"]["raw_mc_player_errors"])
        self.assertTrue(all(h["confidence"] == "hypothesis_not_causal_proof" for h in report["hypotheses"]))
        self.assertIn("not proven causes", " ".join(report["caveats"]))

    def test_live_chair_gateway_attaches_sheet_without_sending(self):
        import line_bookie as LB; chair_gateway = LB.chair_gateway
        packet = self.packet()
        packet["game_key"] = "nba:test"
        from readiness_fixture import fresh_fixture
        fresh_fixture(packet)
        row = chair_gateway.evaluate(packet)
        self.assertIn("projection_sheet", row)
        self.assertEqual(row["projection_sheet"]["mode"], "proposal")
        self.assertEqual(row["projection_sheet"]["prediction_lock"]["sha256"], "abc123lockedprediction")


if __name__ == "__main__":
    unittest.main(verbosity=2)
