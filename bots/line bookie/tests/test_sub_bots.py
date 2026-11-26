"""Public build: the sub-bots observe and report; they can never place, confirm or cancel an order.
Offline. Every write goes to a temp dir. code_tuner is only AST-read (test_code_tuner_never_auto_deploy checks
it is never imported)."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401
import ast
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SUB = ROOT.parent / "sub-bots"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
BOTS = ["security_warden", "heartbeat_writer", "log_janitor", "code_tuner", "sub_bots_supervisor",
        "agent_ack", "agent_anomaly", "_lb_layout"]


def _imports(path):
    tree = ast.parse(path.read_text("utf-8"))
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            out |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.module:
            out.add(n.module)
    return out


class SubBotLayoutTests(unittest.TestCase):
    def test_all_sub_bots_ship(self):
        for b in BOTS:
            self.assertTrue((SUB / f"{b}.py").is_file(), b)
        self.assertTrue((SUB / "Start Sub-Bots.bat").is_file())
        self.assertTrue((SUB / "README.md").is_file())

    def test_no_sub_bot_imports_the_kalshi_client_or_line_bookie(self):
        for b in BOTS:
            mods = _imports(SUB / f"{b}.py")
            self.assertFalse(any(m.startswith(("kalshi_client", "line_bookie", "orders", "client")) for m in mods), (b, mods))

    def test_no_sub_bot_writes_orders_or_pending(self):
        for b in BOTS:
            src = (SUB / f"{b}.py").read_text("utf-8")
            for bad in ("comms\", \"orders", "place_agent", "confirm_pending", "human_confirm(", "owner_approve(", "ask_yes_no(", "grant("):
                self.assertNotIn(bad, src, (b, bad))

    def test_supervisor_runs_only_the_observers(self):
        tree = ast.parse((SUB / "sub_bots_supervisor.py").read_text("utf-8"))
        comp = next(n for n in tree.body if isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "COMPONENTS" for t in n.targets))
        names = [e.elts[0].value for e in comp.value.elts]
        self.assertEqual(names, ["security_warden", "log_janitor", "code_tuner"])

    def test_line_bookie_starts_sub_bots_outermost_only(self):
        import line_bookie as LB
        self.assertIsNone(LB._sub_bots_start())          # unittest loaded -> never spawns
        src = Path(LB.__file__).read_text("utf-8")
        self.assertIn("'unittest' in sys.modules", src)
        self.assertIn("os.environ.get('LB_SUPERVISED')", src)


class WardenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(SUB))
        import security_warden
        cls.W = security_warden

    def _copy_gate(self, td):
        for rel in self.W.GATE_FILES:
            dst = Path(td) / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / rel, dst)

    def test_gate_intact_then_flip_is_critical(self):
        with tempfile.TemporaryDirectory() as td:
            self._copy_gate(td)
            base = os.path.join(td, "baseline.json")
            self.assertEqual(self.W.check_gate(td, base), [])
            self.assertEqual(self.W.check_gate(td, base), [])
            p = Path(td) / "kalshi_client/confirm.py"
            p.write_text(p.read_text("utf-8").replace("PUBLIC_BUILD = True", "PUBLIC_BUILD = False"), "utf-8")
            keys = {k for sev, k, _ in self.W.check_gate(td, base) if sev == "CRITICAL"}
            self.assertIn("gate_disabled", keys)
            self.assertIn("gate_files_changed", keys)

    def test_secret_scan_reports_file_not_value(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "logs").mkdir()
            fake = "xai-" + "A" * 40
            (Path(td) / "logs" / "x.log").write_text("key=" + fake, "utf-8")
            with patch.object(self.W.LAY, "INBOX", td + "/none"), patch.object(self.W.LAY, "OWNER_INBOX", td + "/none"), \
                    patch.object(self.W, "BOT_LOGS", td + "/none"):
                out = self.W.check_secrets(td)
            self.assertEqual([k for _, k, _ in out], ["secret_in_file"])
            self.assertNotIn(fake, out[0][2])

    def test_pending_reminder_points_at_owner_confirm(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "ticket_1.json"
            p.write_text("{}")
            old = time.time() - 3600
            os.utime(p, (old, old))
            out = self.W.check_pending(td, remind_min=15)
            self.assertEqual(out[0][1], "tickets_waiting")
            self.assertIn("yes/no", out[0][2])
            self.assertIn("confirm <id> --yes", out[0][2])

    def test_exec_alerts(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "agent_exec.jsonl"
            from datetime import datetime
            now = datetime.now().isoformat(timespec="seconds")
            p.write_text("\n".join(json.dumps({"ts": now, "outcome": o, "packet_id": f"t{i}"}) for i, o in
                                   enumerate(["refused_kill_switch", "reconcile_failed", "sent"])), "utf-8")
            keys = {k: s for s, k, _ in self.W.check_exec(6, str(p))}
            self.assertEqual(keys.get("exec_reconcile_failed"), "CRITICAL")
            self.assertEqual(keys.get("exec_refused_kill_switch"), "HIGH")


class JanitorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(SUB))
        import log_janitor
        cls.J = log_janitor

    def test_ledgers_and_owned_folders_protected(self):
        lb = self.J._LB_DIR
        for rel in ("logs/kalshi/agent_exec.jsonl", "logs/agent_tickets.jsonl", "comms/pending/t.json",
                    "comms/orders/o.json", "comms/inbox/p.json", "kalshi_client/confirm.py"):
            self.assertTrue(self.J.is_protected(os.path.join(lb, rel)), rel)
        self.assertFalse(self.J.is_protected(os.path.join(lb, "logs", "bookie.log")))

    def test_comms_rotate_zips_verifies_then_deletes(self):
        with tempfile.TemporaryDirectory() as td:
            comms = Path(td) / "comms"
            (comms / "done" / "packets").mkdir(parents=True)
            old = time.time() - 30 * 86400
            for n in ("a.json", "b_autopsy.json", ".gitkeep"):
                f = comms / "done" / "packets" / n
                f.write_text("{}")
                os.utime(f, (old, old))
            with patch.object(self.J, "_LB_DIR", td), patch.object(self.J, "_ARCHIVE", os.path.join(td, "archive")), \
                    patch.object(self.J.LAY, "BOT_LOGS", os.path.join(td, "bl")):
                out = self.J.lb_comms_rotate(days=14, dry_run=False)
            self.assertEqual(out["deleted"], 1)
            self.assertTrue(os.path.exists(out["zip"]))
            self.assertTrue((comms / "done" / "packets" / "b_autopsy.json").exists())
            self.assertTrue((comms / "done" / "packets" / ".gitkeep").exists())


class HeartbeatWriterTests(unittest.TestCase):
    def test_pending_line_tells_owner(self):
        sys.path.insert(0, str(SUB))
        import heartbeat_writer as H
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(H.pending_line(td), "CONFIRM QUEUE: empty")
            (Path(td) / ".gitkeep").write_text("")
            self.assertEqual(H.pending_line(td), "CONFIRM QUEUE: empty", ".gitkeep is not a ticket")
            (Path(td) / "t.json").write_text("{}")
            line = H.pending_line(td)
            self.assertIn("1 ticket(s)", line)
            self.assertIn("Place this bet? yes/no", line)
            self.assertIn("confirm <id> --yes", line)

    def test_inbox_count_skips_dotfiles_and_parked_count_matches_queue(self):
        sys.path.insert(0, str(SUB))
        import heartbeat_writer as H
        with tempfile.TemporaryDirectory() as td:
            inbox, pend = Path(td) / "inbox", Path(td) / "pending"
            inbox.mkdir(); pend.mkdir()
            (inbox / ".gitkeep").write_text("")
            (pend / ".gitkeep").write_text("")
            with patch.object(H.LAY, "INBOX", str(inbox)), patch.object(H.LAY, "LB_PENDING", str(pend)):
                text = H.assemble()
                self.assertNotIn("AGENT INBOX", text, ".gitkeep is not a packet")
                self.assertIn("CONFIRM QUEUE: empty", text)
                self.assertNotIn("still waiting; see CONFIRM QUEUE", text.replace("(0 still waiting; see CONFIRM QUEUE)", ""))


class SkillRuleTests(unittest.TestCase):
    def test_shipped_skills_state_the_yes_no_rule(self):
        sys.path.insert(0, str(SUB))
        import security_warden as W
        self.assertEqual([f for f in W.check_skills() if f[1].startswith("skill_")], [])


class CodeTunerStaticTests(unittest.TestCase):
    def test_tuner_has_no_write_path_to_code(self):
        src = (SUB / "code_tuner.py").read_text("utf-8")
        tree = ast.parse(src)
        fns = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
        for bad in ("deploy_fix", "rollback", "apply_patch", "write_source"):
            self.assertNotIn(bad, fns)
        self.assertNotIn("os.execv", src)


if __name__ == "__main__":
    unittest.main()
