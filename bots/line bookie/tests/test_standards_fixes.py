"""Regression tests for the standards fix pass (heartbeat paths, build-mode path, quote gates, router stub).

All runtime paths used here are temp sandboxes. No live state/leg_pool/logs/client/claims
writes, no network, no agent invocation, no start loops.
"""
from __future__ import annotations

import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import ast
import os
import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import line_bookie  # noqa: E402

class HeartbeatAndBuildModeTests(unittest.TestCase):
    def test_heartbeat_paths_are_real_not_quoted_literals(self):
        expected = line_bookie.ROOT / "logs" / "line_bookie_heartbeat.json"
        self.assertEqual(line_bookie._HB, expected)
        self.assertEqual(line_bookie._HB_FILE, expected)
        self.assertNotIn('"', str(line_bookie._HB))
        self.assertNotIn("ROOT.parent", str(line_bookie._HB))
        self.assertEqual(line_bookie._HB.name, "line_bookie_heartbeat.json")
        self.assertEqual(line_bookie._HB.parent.name, "logs")

        tree = ast.parse(Path(line_bookie.__file__).read_text(encoding="utf-8"))
        found = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id in {"_HB", "_HB_FILE", "_BM_PY"}:
                        found[target.id] = node.value
        for name in ("_HB", "_HB_FILE", "_BM_PY"):
            self.assertIn(name, found)
            val = found[name]
            self.assertIsInstance(val, ast.BinOp, f"{name} must be path-join math, not Path('...')")
            if isinstance(val, ast.Call) and val.args and isinstance(val.args[0], ast.Constant):
                self.fail(f"{name} still assigned from a string literal: {val.args[0].value!r}")

    @unittest.skipUnless(os.name == "nt", "quote characters are legal in POSIX file names; the old bug was Windows-only")
    def test_old_quoted_path_is_malformed_and_would_fail(self):
        old = Path('ROOT.parent / "bot_logs" / "line_bookie_heartbeat.json"')
        self.assertIn('"', str(old))
        self.assertIn("ROOT.parent", str(old))
        self.assertNotEqual(old, line_bookie.ROOT.parent / "bot_logs" / "line_bookie_heartbeat.json")
        tmp = Path(tempfile.mkdtemp(prefix="std-oldhb-"))
        try:
            target = tmp / str(old)
            with self.assertRaises(OSError):
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("nope", encoding="utf-8")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_heartbeat_write_reaches_expected_sandbox(self):
        tmp = Path(tempfile.mkdtemp(prefix="std-hb-"))
        try:
            hb = tmp / "bot_logs" / "line_bookie_heartbeat.json"
            old = line_bookie._HB
            line_bookie._HB = hb
            try:
                line_bookie._hb()
            finally:
                line_bookie._HB = old
            self.assertTrue(hb.is_file(), "heartbeat must be written to the real path")
            data = json.loads(hb.read_text(encoding="utf-8"))
            self.assertEqual(data.get("bot"), "line_bookie")
            self.assertEqual(data.get("stage"), "cadence_run")
            self.assertTrue(any('"' in p.name for p in tmp.rglob("*")) is False)
            # must not have created a quoted-literal filename
            names = [p.name for p in tmp.rglob("*")]
            self.assertNotIn('ROOT.parent / "bot_logs" / "line_bookie_heartbeat.json"', names)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_build_mode_path_and_sandbox_load(self):
        expected = line_bookie.ROOT.parent.parent / "config" / "build_mode.py"
        self.assertEqual(line_bookie._BM_PY, expected)
        self.assertNotIn('"', str(line_bookie._BM_PY))
        self.assertNotIn("ROOT.parent", str(line_bookie._BM_PY))
        tmp = Path(tempfile.mkdtemp(prefix="std-bm-"))
        try:
            bm = tmp / "config" / "build_mode.py"
            bm.parent.mkdir(parents=True, exist_ok=True)
            bm.write_text("MARKER = 'sandbox-bm'\n", encoding="utf-8")
            old = line_bookie._BM_PY
            line_bookie._BM_PY = bm
            try:
                mod = line_bookie._build_mode()
            finally:
                line_bookie._BM_PY = old
            self.assertEqual(mod.MARKER, "sandbox-bm")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class QuoteGateTests(unittest.TestCase):
    def _legs(self):
        return [
            {"ticker": "KXNBA-AAA-YES", "side": "yes"},
            {"ticker": "KXNBA-BBB-YES", "side": "yes"},
        ]

    def _patches(self):
        vl = self._legs()
        return (
            patch.object(line_bookie, "validate_combo", return_value=("PARLAY", vl)),
            patch.object(line_bookie, "_lock_and_cap", return_value=None),
            patch.object(line_bookie, "_combo_size_check", return_value="parlay"),
            patch.object(line_bookie, "_joint_p", return_value=0.25),
            patch.object(line_bookie.combos, "create", side_effect=AssertionError("combos.create must not run"), create=True),
            patch.object(line_bookie.combos, "request_quote", side_effect=AssertionError("request_quote must not run"), create=True),
        )

    def test_quote_dry_run_does_not_create_combo_or_rfq(self):
        req = {"id": "std_fix_quote_dry_001", "type": "quote", "legs": self._legs()}
        patches = self._patches()
        with contextlib.ExitStack() as stack:
            mocked = [stack.enter_context(p) for p in patches]
            rc = line_bookie.handle(req, dry=True)
        self.assertEqual(rc["status"], "validated")
        self.assertTrue(rc["dry_run"])
        mocked[4].assert_not_called()
        mocked[5].assert_not_called()

    def test_quote_refused_when_kill_switch_off(self):
        req = {"id": "std_fix_quote_refuse_001", "type": "quote", "legs": self._legs()}
        patches = self._patches() + (
            patch.object(line_bookie.orders, "agent_enabled", return_value=False),
        )
        with contextlib.ExitStack() as stack:
            mocked = [stack.enter_context(p) for p in patches]
            rc = line_bookie.handle(req, dry=False)
        self.assertEqual(rc["status"], "refused")
        self.assertEqual(rc["reason"], "agent_execution_enabled is false")
        mocked[4].assert_not_called()
        mocked[5].assert_not_called()


class RouterStubTests(unittest.TestCase):
    def test_router_route_remains_unused(self):
        with self.assertRaises(NotImplementedError) as ctx:
            line_bookie.router_route("nba", {"hello": "no"})
        self.assertIn("slate_build/send_to_agent", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
