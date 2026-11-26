"""Template-gap checks: portable installer, staged declared package, extras isolation."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

R = Path(__file__).resolve().parents[1]
ADAPTER_NAMES = {
    "adaptive_edge", "adoption", "agent_tickets", "always_bet", "autopsy", "autopsy_layers",
    "autoreload", "bet_card", "bookie", "bookie_odds", "bookie_packet", "cadence",
    "chair_gateway", "combo_price", "context_ablation", "context_more", "forecast_provenance",
    "forward_corpus", "forward_grading", "injury_prone", "joint_eval", "layer_eval", "learn",
    "learnings", "leg_pool", "lineup_lock", "live_window", "model_scoreboard", "odds_api",
    "order_intake", "packet_extras", "packet_nba_extras", "packet_stack", "parlay_ledger",
    "pass_grading", "player_tags", "prediction_lock", "projection_sheet", "risk_limits",
    "run_budget", "sample_store", "sim_proposals", "slate", "slips", "soccer_proposals",
    "sports_boundary", "sports_coverage", "sports_policy", "tg_notify", "paths", "kalshi_paths",
}
SITECUSTOMIZE = (
    "import socket\n"
    "_Real = socket.socket\n"
    "class GuardedSocket(_Real):\n"
    "    def connect(self, *a, **k):\n"
    "        raise AssertionError('NETWORK FORBIDDEN')\n"
    "    def connect_ex(self, *a, **k):\n"
    "        raise AssertionError('NETWORK FORBIDDEN')\n"
    "socket.socket = GuardedSocket\n"
    "def _deny(*a, **k):\n"
    "    raise AssertionError('NETWORK FORBIDDEN')\n"
    "socket.create_connection = _deny\n"
)
DUP_PROBE = (
    "import sys\n"
    "class W:\n"
    "    def find_spec(self, name, path, target=None):\n"
    "        if name == 'line_bookie':\n"
    "            print('SECOND_LOAD')\n"
    "        return None\n"
    "sys.meta_path.insert(0, W())\n"
)


def build_declared_package(dest: Path):
    dest.mkdir(parents=True)
    shutil.copy2(R / "line_bookie.py", dest / "line_bookie.py")
    if (R / "kalshi_client").is_dir():
        shutil.copytree(
            R / "kalshi_client",
            dest / "kalshi_client",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
    (dest / "config").mkdir()
    for name in ("bookie_tunables.json", "risk_limits.json"):
        if (R / "config" / name).is_file():
            shutil.copy2(R / "config" / name, dest / "config" / name)
    bb_src, bb_dst = R / "basketball", dest / "basketball"
    (bb_dst / "micro").mkdir(parents=True)
    for p in (bb_src / "micro").glob("*.py"):
        shutil.copy2(p, bb_dst / "micro" / p.name)
    for team in ("celtics", "hornets"):
        src = bb_src / "data" / "teams" / team
        if src.is_dir():
            shutil.copytree(src, bb_dst / "data" / "teams" / team, ignore=shutil.ignore_patterns("__pycache__"))
    sc_src = R / "soccer" / "micro"
    if sc_src.is_dir():
        (dest / "soccer" / "micro").mkdir(parents=True)
        for p in sc_src.glob("*.py"):
            shutil.copy2(p, dest / "soccer" / "micro" / p.name)
    wx_src = R / "weather"
    if (wx_src / "micro").is_dir():
        (dest / "weather" / "micro").mkdir(parents=True)
        for p in (wx_src / "micro").glob("*.py"):
            shutil.copy2(p, dest / "weather" / "micro" / p.name)
    cfg = wx_src / "config" / "wx_sim_config.json"
    if cfg.is_file():
        (dest / "weather" / "config").mkdir(parents=True, exist_ok=True)
        shutil.copy2(cfg, dest / "weather" / "config" / "wx_sim_config.json")
    # coach/sim-timelog live inside line_bookie.py as subcommands
    leaked = [p.name for p in dest.glob("*.py") if p.stem in ADAPTER_NAMES]
    if leaked:
        raise RuntimeError("staged package included adapters: " + ", ".join(leaked))
    return dest


def adapter_imports_in(path: Path):
    found = []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except SyntaxError:
        return found
    for n in ast.walk(tree):
        mods = []
        if isinstance(n, ast.Import):
            mods = [a.name.split(".")[0] for a in n.names]
        elif isinstance(n, ast.ImportFrom) and n.module:
            mods = [n.module.split(".")[0]]
        for top in mods:
            if top in ADAPTER_NAMES:
                found.append(top)
    return sorted(set(found))


class TemplateGaps(unittest.TestCase):
    def test_install_autostart_dry_run_quotes_paths_with_spaces(self):
        raw = (R / "Install Autostart.bat").read_text(encoding="utf-8", errors="replace")
        self.assertNotIn(r"C:\Users\someone\AppData\Local\Programs\Python", raw)
        self.assertIn("line_bookie.py", raw)
        self.assertIn("%LocalAppData%", raw)
        self.assertIn(".venv", raw, "launchers prefer the repo .venv when it exists")
        if os.name != "nt":
            self.skipTest("running a .bat needs Windows (static checks above still ran)")
        tmp = Path(tempfile.mkdtemp(prefix="lb install dir "))
        try:
            installer = tmp / "Install Autostart.bat"
            shutil.copy2(R / "Install Autostart.bat", installer)
            outdir = tmp / "startup folder"
            outdir.mkdir()
            cmd = '"%s" --dry-run "%s"' % (installer, outdir)
            cp = subprocess.run(cmd, shell=True, capture_output=True, text=True)
            self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
            gen = outdir / "Line Bookie Loop.bat"
            self.assertTrue(gen.is_file(), cp.stdout + cp.stderr)
            text = gen.read_text(encoding="utf-8", errors="replace")
            self.assertNotIn(r"C:\Users\someone\AppData\Local\Programs\Python", text)
            self.assertIn("line_bookie.py", text)
            self.assertIn("%LocalAppData%", text)
            self.assertIn("cd /d", text)
            self.assertIn("--headless", text)
            self.assertIn('cd /d "', text)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_supervise_uses_canonical_child_not_alias(self):
        import inspect
        import line_bookie as LB
        self.assertEqual(Path(LB.__file__).resolve(), (R / "line_bookie.py").resolve())
        try:
            src = inspect.getsource(LB.supervise)
        except OSError:
            text = (R / "line_bookie.py").read_text(encoding="utf-8")
            start = text.find("def supervise(")
            src = text[start:start+800]
        self.assertIn("line_bookie.py", src)
        self.assertNotIn("bookie.py", src.replace("line_bookie.py", ""))

    def test_staged_declared_package_sims_commands_and_app_flow(self):
        tmp = Path(tempfile.mkdtemp(prefix="lb-declared-pkg-"))
        try:
            staged = build_declared_package(tmp / "pkg")
            self.assertEqual(sorted(p.name for p in staged.glob("*.py")), ["line_bookie.py"])
            self.assertFalse((staged / "paths.py").exists())
            self.assertFalse((staged / "kalshi_paths.py").exists())
            hidden = []
            for p in staged.rglob("*.py"):
                if p.name in {"line_bookie.py", "sitecustomize.py", "_staged_runner.py"}:
                    continue
                rel = p.relative_to(staged).as_posix()
                for name in adapter_imports_in(p):
                    if name == "autopsy" and "basketball/micro" in rel:
                        continue
                    src = p.read_text(encoding="utf-8", errors="replace")
                    if "from line_bookie import %s" % name in src:
                        continue
                    hidden.append("%s:%s" % (rel, name))
            self.assertEqual(hidden, [], "retained sims still import missing adapters: " + ", ".join(hidden))

            env = dict(os.environ)
            env["PYTHONPATH"] = str(staged)
            env["PYTHONNOUSERSITE"] = "1"
            env["BB_NO_SLIDER_LOG"] = "1"
            env["BB_NO_CONFIDENCE_LOG"] = "1"
            env["LB_BET_REASONS"] = str(tmp / "sink_bet_reasons.jsonl")
            env["LB_CADENCE_LOG"] = str(tmp / "sink_cadence.jsonl")
            env["LB_CADENCE_LEDGER"] = str(tmp / "sink_cadence_ledger.jsonl")
            env["LB_AGENT_TICKETS"] = str(tmp / "sink_tickets.jsonl")
            env["BB_PACKETS"] = str(tmp / "bb_packets")
            env["LB_LEG_POOL"] = str(tmp / "leg_pool.json")
            env["LB_KALSHI_LOG_DIR"] = str(tmp / "kalshi_logs")
            env["LB_INTAKE_IDS"] = str(tmp / "intake_ids.jsonl")
            env["LB_PARLAY_GRADED"] = str(tmp / "parlay_graded.jsonl")
            env["LB_SIM_TIMELOG"] = str(tmp / "sim_run_times.jsonl")
            env["LB_VERIFY_OUT"] = str(tmp / "verify")
            for k in ("LB_CADENCE_STOP", "LB_CADENCE_LOCK", "LB_HEARTBEAT", "LB_BOOKIE_LOG"):  # 2026-11-13: --stop never live
                env[k] = str(tmp / ("sink_" + k.lower()))
            py = sys.executable
            for args, want in ((["--help"], 0), (["--status"], 0), (["--plan"], 0), (["--stop"], 0), (["--not-a-real-flag"], 2)):
                cp = subprocess.run(
                    [py, "-B", str(staged / "line_bookie.py"), *args],
                    cwd=str(staged),
                    env=env,
                    capture_output=True,
                    text=True,
                )
                # -I ignores PYTHONPATH/sitecustomize; use -B only so sitecustomize can load
                self.assertEqual(cp.returncode, want, args[0] + "\n" + cp.stdout + cp.stderr)

            (staged / "sitecustomize.py").write_text(SITECUSTOMIZE + DUP_PROBE, encoding="utf-8")
            env["PYTHONPATH"] = str(staged)
            cp = subprocess.run(
                [py, "-B", str(staged / "line_bookie.py"), "--help"],
                cwd=str(staged),
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
            self.assertNotIn("SECOND_LOAD", cp.stdout + cp.stderr)

            shutil.copy2(Path(__file__).with_name("_template_gaps_staged_runner.py"), staged / "_staged_runner.py")
            cp = subprocess.run(
                [py, "-B", str(staged / "_staged_runner.py")],
                cwd=str(staged),
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(cp.returncode, 0, cp.stdout + "\n" + cp.stderr)
            lines = [ln for ln in cp.stdout.splitlines() if ln.startswith("{")]
            self.assertTrue(lines, cp.stdout + cp.stderr)
            payload = json.loads(lines[-1])
            self.assertTrue(payload.get("ok"), payload)
            self.assertEqual(Path(payload["import"]["root"]), staged)
            self.assertTrue(payload["import"]["same"])
            if payload.get("nba") and not payload["nba"].get("skipped"):
                self.assertIsNone(payload["nba"].get("error"), payload["nba"])
                self.assertTrue(payload["nba"].get("has_min"), payload["nba"])
            self.assertIn("soccer", payload)
            self.assertIn("weather", payload)
            flow = payload["app_flow"]
            self.assertEqual(flow["adopt_rev"], 1)
            self.assertEqual(flow["loaded_pts"], 25)
            self.assertTrue(flow["proposal_in_folder"])
            self.assertEqual(flow["sheet_status"], "accepted_unfilled")
            self.assertTrue(flow["both_layers"])
            self.assertEqual(flow["dry_status"], "accepted_unfilled")
            self.assertTrue(flow["filled_is_filled"] or flow["filled_status"] == "placed")
            self.assertNotEqual(flow["dry_status"], flow["filled_status"])
            self.assertTrue(flow["autopsy_layers"])
            self.assertTrue(flow["lock_free"])
            self.assertEqual(flow["stop_rc"], 0)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_desk_root_is_exactly_one_python_file(self):
        self.assertEqual(sorted(p.name for p in R.glob("*.py")), ["line_bookie.py"])
        self.assertEqual(list(R.glob("*.pyw")), [])
        self.assertEqual(list(R.glob("*.pyd")), [])
        self.assertFalse((R / "paths.py").exists())
        self.assertFalse((R / "kalshi_paths.py").exists())
        leftovers = []
        sb = R / "sub_bots"
        if sb.is_dir():
            leftovers = [p.name for p in sb.glob("*.py")]
        self.assertEqual(leftovers, [])

    def test_start_headless_and_coach_bats_use_canonical(self):
        for name in ("Start Line Bookie.bat", "Line Bookie Headless.bat", "Coach Mode.bat"):
            raw = (R / name).read_text(encoding="utf-8", errors="replace")
            self.assertIn("line_bookie.py", raw, name)
            self.assertNotIn("coach_mode.py", raw, name)
            self.assertNotIn(r"C:\Users\someone\AppData\Local\Programs\Python", raw, name)
            self.assertIn("%LocalAppData%", raw, name)
        coach = (R / "Coach Mode.bat").read_text(encoding="utf-8", errors="replace")
        self.assertIn("line_bookie.py coach", coach)


if __name__ == "__main__":
    unittest.main(verbosity=2)
