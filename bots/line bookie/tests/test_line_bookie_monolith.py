"""Canonical line_bookie.py contract tests. No daemon start, no live file writes."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import json
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

R = Path(__file__).resolve().parents[1]
if str(R) not in sys.path:
    sys.path.insert(0, str(R))


class SocketGuard(unittest.TestCase):
    def setUp(self):
        self._sock = socket.socket
        self._cc = getattr(socket, "create_connection", None)
        def deny(*a, **k):
            raise AssertionError("NETWORK FORBIDDEN")
        socket.socket = lambda *a, **k: (_ for _ in ()).throw(AssertionError("NETWORK FORBIDDEN"))
        socket.create_connection = deny
        os.environ["BB_NO_SLIDER_LOG"] = "1"
        self.tmp = tempfile.TemporaryDirectory(prefix="lb-mono-")
        self.d = Path(self.tmp.name)
        os.environ["LB_BET_REASONS"] = str(self.d / "bet_reasons.jsonl")

    def tearDown(self):
        socket.socket = self._sock
        if self._cc is not None:
            socket.create_connection = self._cc
        self.tmp.cleanup()


class ImportAndCli(SocketGuard):
    def test_import_has_no_loop_side_effects(self):
        import line_bookie as LB
        self.assertTrue(callable(LB.cli))
        self.assertTrue(callable(LB.autopsy_run))
        self.assertTrue(callable(LB.attach_analysis))
        lock = LB._cadence_lock_path()
        self.assertFalse(str(lock).startswith(str(R)), "tests must use the sandbox cadence.lock")
        if lock.exists():
            owner = LB.lock_owner()
            self.assertNotEqual(owner, os.getpid())
        else:
            self.assertIsNone(LB.lock_owner())

    def test_help_status_stop_do_not_start_runtime(self):
        import line_bookie as LB
        live_stop = R / "logs" / "cadence.stop"
        before = live_stop.exists()
        self.assertFalse(str(LB._cadence_stop_path()).startswith(str(R)), "tests must use the sandbox cadence.stop")
        self.assertEqual(LB.cli(["--help"]), 0)
        self.assertEqual(LB.cli(["--status"]), 0)
        self.assertEqual(LB.cli(["--stop"]), 0)
        self.assertIsNone(LB.lock_owner())
        self.assertEqual(live_stop.exists(), before, "--stop in a test must never touch the live logs\\cadence.stop")

    def test_unknown_command_is_nonzero(self):
        import line_bookie as LB
        self.assertEqual(LB.cli(["--not-a-real-flag"]), 2)


class AdaptersRouteMain(SocketGuard):
    def test_legacy_modules_are_thin_reexports(self):
        if str(R) not in sys.path:
            sys.path.insert(0, str(R))
        import line_bookie as LB
        self.assertEqual(sorted(p.name for p in R.glob("*.py")), ["line_bookie.py"])
        self.assertIs(LB.autopsy.run, LB.autopsy_run)
        self.assertIs(LB.autopsy.attach_analysis, LB.attach_analysis)
        self.assertIs(LB.cadence.plan, LB.plan)
        self.assertIs(LB.cadence.run, LB.cadence_run)
        self.assertIs(LB.order_intake.process, LB.process)
        self.assertIs(LB.risk_limits.log_decision, LB.log_decision)
        self.assertIs(LB.adoption.persist, LB.adoption_persist)


class SchedulerSynthetic(SocketGuard):
    def test_request_stop_without_running_loop(self):
        import line_bookie as LB
        sp = LB._cadence_stop_path()
        self.assertFalse(str(sp).startswith(str(R)))
        self.assertEqual(LB.request_stop(), 0)
        self.assertFalse(sp.exists() and LB.lock_owner() is None and sp.read_text().strip() == str(os.getpid()))


class AutopsyAndAdoption(SocketGuard):
    def test_proposal_adopt_receipt_and_autopsy_report(self):
        import line_bookie as LB
        folder = self.d / "pkt"
        folder.mkdir()
        adopted = LB.adoption_persist(folder, {"box_home": [{"name": "Tatum", "pts": 25}]}, source="agent", note="test")
        self.assertEqual(adopted["revision"], 1)
        loaded = LB.adoption_load(folder)
        self.assertEqual(loaded["adopted"]["box_home"][0]["pts"], 25)
        prop = LB.persist_proposal(folder, {"parlays": [{"size": 2, "legs": [{"player": "Tatum", "stat": "pts", "desired_threshold": 20}]}]}, source="agent")
        self.assertTrue(Path(prop["path"]).is_file())
        self.assertTrue(str(prop["path"]).startswith(str(folder)))
        pkt = {
            "game_key": "nba:TEST",
            "dir": str(folder),
            "box_home": [{"name": "Tatum", "pts": 24.2, "min": 34}],
            "box_away": [{"name": "Ball", "pts": 18.0, "min": 30}],
            "prediction_lock": {"sha256": "abc123lockedprediction", "path": str(self.d / "lock.json")},
        }
        rc = {
            "id": "bgtest-mono",
            "status": "resting",
            "count": 2,
            "received": {
                "id": "bgtest-mono",
                "type": "order",
                "packet": pkt,
                "proposal": {"candidates": [{"player": "Tatum", "team_side": "home", "stat": "pts", "desired_threshold": 20}]},
            },
            "dry_run": True,
        }
        LB.attach_locked_sheet(rc, rc["received"])
        self.assertIn("projection_sheet", rc)
        self.assertEqual(rc["projection_sheet"]["status"], "accepted_unfilled")
        out = {"kind": "autopsy", "game_key": "nba:TEST", "tickets_graded": [], "sim_vs_actual": {}, "summary": {}}
        actual = {"home": 109, "away": 111, "box": {"home": [{"name": "Tatum", "pts": 18, "min": 28}], "away": [{"name": "Ball", "pts": 20, "min": 30}]}}
        LB.attach_analysis(out, pkt, actual, [])
        self.assertIn("layer_comparison", out)
        # must not write into a live packet folder
        for f in folder.glob("proposal_revision_r*.json"):
            self.assertTrue(str(f).startswith(str(self.d)))


class SimsAvailable(SocketGuard):
    def test_sim_engines_remain_separate_and_importable(self):
        import line_bookie as LB  # noqa: F401
        micro = R / "basketball" / "micro"
        self.assertTrue((micro / "jgame.py").is_file())
        sys.path.insert(0, str(micro))
        import jgame
        self.assertTrue(hasattr(jgame, "simulate_game"))
        self.assertTrue((R / "soccer" / "micro" / "soccer_dixon_coles.py").is_file())
        self.assertTrue((R / "basketball" / "micro" / "minutes_uncertainty.py").is_file())
        self.assertTrue((R / "basketball" / "micro" / "shot_context.py").is_file())
        self.assertTrue((R / "basketball" / "micro" / "lineup_impact.py").is_file())
        # do not call simulate_game here (would write sliders if date is set)


if __name__ == "__main__":
    unittest.main(verbosity=2)
