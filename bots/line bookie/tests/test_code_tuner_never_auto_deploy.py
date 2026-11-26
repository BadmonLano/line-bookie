from __future__ import annotations

import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import ast
import sys
import unittest
from pathlib import Path

TUNER = Path(__file__).resolve().parents[2] / "sub-bots" / "code_tuner.py"


class TestCodeTunerNeverAutoDeploy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = TUNER.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source)

    def _const_dict(self, name):
        for node in self.tree.body:
            value = None
            if isinstance(node, ast.Assign):
                names = [t.id for t in node.targets if isinstance(t, ast.Name)]
                if name in names:
                    value = node.value
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == name:
                value = node.value
            if isinstance(value, ast.Dict):
                found = {}
                for k, v in zip(value.keys, value.values):
                    if isinstance(k, ast.Constant) and isinstance(v, ast.Constant):
                        found[k.value] = v.value
                return found
            if isinstance(value, (ast.Set, ast.List, ast.Tuple)):
                return {elt.value for elt in value.elts if isinstance(elt, ast.Constant)}
        return None

    def test_tuner_file_exists(self):
        self.assertTrue(TUNER.is_file(), str(TUNER))

    def test_never_auto_deploy_contains_canonical_and_historic_names(self):
        found = self._const_dict("NEVER_AUTO_DEPLOY")
        self.assertIsNotNone(found, "NEVER_AUTO_DEPLOY assignment not found")
        self.assertIn("line_bookie.py", found)
        self.assertIn("kalshi_bot.py", found)
        self.assertIn("pattern_engine.py", found)

    def test_forbids_auto_deploy_helper_exists_and_uses_set(self):
        fn = None
        for node in self.tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == "forbids_auto_deploy":
                fn = node
                break
        self.assertIsNotNone(fn, "forbids_auto_deploy missing")
        used = [n.id for n in ast.walk(fn) if isinstance(n, ast.Name)]
        self.assertIn("NEVER_AUTO_DEPLOY", used)

    def test_no_deploy_fix_or_rollback_functions(self):
        fns = {n.name for n in ast.walk(self.tree) if isinstance(n, ast.FunctionDef)}
        self.assertNotIn("deploy_fix", fns)
        self.assertNotIn("rollback", fns)

    def test_directory_entrypoint_discovers_canonical_line_bookie(self):
        found = self._const_dict("_DIRECTORY_BOT_ENTRYPOINTS")
        self.assertIsNotNone(found, "_DIRECTORY_BOT_ENTRYPOINTS assignment not found")
        self.assertEqual(found.get("line_bookie"), "line_bookie.py")
        self.assertNotEqual(found.get("line_bookie"), "bookie.py")
        disc = next(n for n in self.tree.body if isinstance(n, ast.FunctionDef) and n.name == "discover_bots")
        used = [n.id for n in ast.walk(disc) if isinstance(n, ast.Name)]
        self.assertIn("_DIRECTORY_BOT_ENTRYPOINTS", used)

    def test_does_not_import_or_execute_tuner(self):
        self.assertFalse(any(name == "code_tuner" or name.endswith(".code_tuner") for name in sys.modules))


if __name__ == "__main__":
    unittest.main()
