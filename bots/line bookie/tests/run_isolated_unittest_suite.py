"""Isolated unittest runner for Line Bookie TestCase modules (not weather/ticket scripts)."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

DESK = Path(__file__).resolve().parents[1]
MODULES = [
    "test_all12_batch",
    "test_chair_gateway_integration",
    "test_finish_data",
    "test_foundations_batch",
    "test_line_bookie_monolith",
    "test_line_bookie_template_gaps",
    "test_opportunity_batch",
    "test_projection_and_autopsy_layers",
    "test_sim_first_integration",
    "test_soccer_sports_policy_integration",
    "test_sports_boundary_integration",
    "test_sports_coverage_offline",
    "test_verify_batch",
    "test_basketball_plusminus",
    "test_agent_review_fixes",
    "test_packet_readiness",
    "test_realgame",
    "test_weather_sensor",
    "test_cadence_catchup",
    "test_live_eligibility",
    "test_cards_logs",
    "test_coach_timeout_revision",
    "test_box_cards",
    "test_console_resize",
    "test_grok_review_fixes",
    "test_agent_tiein",
    "test_lb_review_fixes_1113",
    "test_public_confirmation_gate",
    "test_standards_fixes",
    "test_code_tuner_never_auto_deploy",
    "test_sub_bots",
    "test_v102_fixes",
]
SITECUSTOMIZE = """import socket
_Real = socket.socket
class GuardedSocket(_Real):
    def connect(self, *a, **k):
        raise AssertionError('NETWORK FORBIDDEN')
    def connect_ex(self, *a, **k):
        raise AssertionError('NETWORK FORBIDDEN')
socket.socket = GuardedSocket
def _deny(*a, **k):
    raise AssertionError('NETWORK FORBIDDEN')
socket.create_connection = _deny
"""
BOOT = """import sys
import unittest
from pathlib import Path
desk = Path(r"%DESK%")
sys.path.insert(0, str(desk))
sys.path.insert(0, str(desk / "tests"))
import lb_test_sandbox  # sinks every live path before line_bookie loads (2026-11-13)
import line_bookie  # real module before later tests stub paths
unittest.main(module=None, argv=["unittest", %MODS%, "-v"], verbosity=2)
"""


def main():
    sandbox = Path(tempfile.mkdtemp(prefix="lb-unittest-"))
    (sandbox / "tmp").mkdir()
    (sandbox / "sitecustomize.py").write_text(SITECUSTOMIZE, encoding="utf-8")
    mods = ", ".join('"%s"' % m for m in MODULES)
    (sandbox / "run_suite_boot.py").write_text(
        BOOT.replace("%DESK%", str(DESK)).replace("%MODS%", mods),
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(sandbox)
    env["PYTHONNOUSERSITE"] = "1"
    env["LB_ORDERS_LOCK"] = "1"
    env["BB_NO_SLIDER_LOG"] = "1"
    env["BB_NO_CONFIDENCE_LOG"] = "1"
    env["TEMP"] = env["TMP"] = env["TMPDIR"] = str(sandbox / "tmp")
    env["LB_BET_REASONS"] = str(sandbox / "sink_bet_reasons.jsonl")
    env["LB_CADENCE_LOG"] = str(sandbox / "sink_cadence.jsonl")
    env["LB_CADENCE_LEDGER"] = str(sandbox / "sink_cadence_ledger.jsonl")
    env["LB_CADENCE_STOP"] = str(sandbox / "sink_cadence.stop")
    env["LB_AGENT_TICKETS"] = str(sandbox / "sink_tickets.jsonl")
    env["LB_ADAPTIVE_STATE"] = str(sandbox / "lb_adaptive_none.json")
    env["LB_INTAKE_DIR"] = str(sandbox / "intake")
    env["LB_RECEIPT_DIR"] = str(sandbox / "receipts")
    env["BB_PACKETS"] = str(sandbox / "bb_packets")
    env["LB_LEG_POOL"] = str(sandbox / "leg_pool.json")
    env["LB_KALSHI_LOG_DIR"] = str(sandbox / "kalshi_logs")
    env["LB_INTAKE_IDS"] = str(sandbox / "intake_ids.jsonl")
    env["LB_PARLAY_GRADED"] = str(sandbox / "parlay_graded.jsonl")
    env["LB_SIM_TIMELOG"] = str(sandbox / "sim_run_times.jsonl")
    env["LB_VERIFY_OUT"] = str(sandbox / "verify")
    lb_test_sandbox.apply(str(sandbox / "lbs"), force=True)  # lock / stop / heartbeat / bookie.log / inboxes / buses
    for k in list(lb_test_sandbox.SINKS) + list(lb_test_sandbox.FLAGS) + ["LB_TEST_SANDBOX", "LB_TEST_SANDBOX_DIR"]:
        env.setdefault(k, os.environ[k])
    cp = subprocess.run(
        [sys.executable, "-B", str(sandbox / "run_suite_boot.py")],
        cwd=str(DESK),
        env=env,
        capture_output=True,
        text=True,
    )
    print(cp.stdout)
    print(cp.stderr)
    text = cp.stderr + "\n" + cp.stdout
    summary = {
        "sandbox": str(sandbox),
        "returncode": cp.returncode,
        "ran_line": next((ln for ln in text.splitlines() if ln.startswith("Ran ")), None),
        "failed_line": next((ln for ln in text.splitlines() if "FAILED" in ln or ln.strip() == "OK"), None),
    }
    print(json.dumps(summary))
    shutil.rmtree(sandbox, ignore_errors=True)
    raise SystemExit(cp.returncode)


if __name__ == "__main__":
    main()
