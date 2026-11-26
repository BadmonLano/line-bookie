"""Run ticket_hygiene + weather standalone scripts in an isolated subprocess.

Socket guard is a real socket.socket subclass. All outputs go under a temp dir.
Does not start loops, place bets, or enable autostart.
"""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import json
import os
import re
import runpy
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

DESK = Path(__file__).resolve().parents[1]


def install_guard():
    real = socket.socket

    class GuardedSocket(real):
        def connect(self, *a, **k):
            raise AssertionError("NETWORK FORBIDDEN")

        def connect_ex(self, *a, **k):
            raise AssertionError("NETWORK FORBIDDEN")

    socket.socket = GuardedSocket

    def _deny(*a, **k):
        raise AssertionError("NETWORK FORBIDDEN")

    socket.create_connection = _deny


BOOT = r'''
import runpy, socket, sys
_Real = socket.socket
class GuardedSocket(_Real):
    def connect(self, *a, **k):
        raise AssertionError("NETWORK FORBIDDEN")
    def connect_ex(self, *a, **k):
        raise AssertionError("NETWORK FORBIDDEN")
socket.socket = GuardedSocket
def _deny(*a, **k):
    raise AssertionError("NETWORK FORBIDDEN")
socket.create_connection = _deny
target = sys.argv[1]
try:
    runpy.run_path(target, run_name="__main__")
except SystemExit as e:
    code = e.code
    if code is None:
        raise SystemExit(0)
    if isinstance(code, int):
        raise SystemExit(code)
    raise SystemExit(1)
'''


def run_script(script: Path, sandbox: Path):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(sandbox)
    env["PYTHONNOUSERSITE"] = "1"
    env["BB_NO_SLIDER_LOG"] = "1"
    env["BB_NO_CONFIDENCE_LOG"] = "1"
    env["TEMP"] = str(sandbox / "tmp")
    env["TMP"] = str(sandbox / "tmp")
    env["TMPDIR"] = str(sandbox / "tmp")
    (sandbox / "tmp").mkdir(exist_ok=True)
    env["LB_BET_REASONS"] = str(sandbox / "sink_bet_reasons.jsonl")
    env["LB_CADENCE_LOG"] = str(sandbox / "sink_cadence.jsonl")
    env["LB_CADENCE_LEDGER"] = str(sandbox / "sink_cadence_ledger.jsonl")
    env["LB_AGENT_TICKETS"] = str(sandbox / "sink_tickets.jsonl")
    env["LB_ADAPTIVE_STATE"] = str(sandbox / "lb_adaptive_none.json")
    env["LB_INTAKE_DIR"] = str(sandbox / "intake")
    env["LB_RECEIPT_DIR"] = str(sandbox / "receipts")
    env["LB_LEG_POOL"] = str(sandbox / "leg_pool.json")
    env["LB_KALSHI_LOG_DIR"] = str(sandbox / "kalshi_logs")
    env["LB_INTAKE_IDS"] = str(sandbox / "intake_ids.jsonl")
    env["LB_PARLAY_GRADED"] = str(sandbox / "parlay_graded.jsonl")
    env["LB_SIM_TIMELOG"] = str(sandbox / "sim_run_times.jsonl")
    env["LB_VERIFY_OUT"] = str(sandbox / "verify")
    boot = sandbox / "extras_boot.py"
    boot.write_text(BOOT, encoding="utf-8")
    cp = subprocess.run(
        [sys.executable, "-B", str(boot), str(script)],
        cwd=str(DESK),
        env=env,
        capture_output=True,
        text=True,
    )
    return {
        "script": script.name,
        "returncode": cp.returncode,
        "stdout": cp.stdout,
        "stderr": cp.stderr,
    }


def parse_ticket(text):
    oks = re.findall(r"^ok (test_\w+)", text, re.M)
    failed = []
    if "AssertionError" in text or "Error" in text and "ALL " not in text:
        failed = re.findall(r"(AssertionError.*)", text)
    m = re.search(r"ALL (\d+) PASSED", text)
    return {
        "kind": "ticket_hygiene",
        "passed": len(oks),
        "failed": 0 if m and int(m.group(1)) == len(oks) else max(0, 15 - len(oks)),
        "skipped": 0,
        "names": oks,
        "all_line": m.group(0) if m else None,
        "expected": 15,
    }


def parse_weather_rules(text):
    oks = re.findall(r"^ok  (.+?) ->", text, re.M)
    fails = re.findall(r"^FAIL (.+?) ->", text, re.M)
    return {
        "kind": "weather_rules",
        "passed": len(oks),
        "failed": len(fails),
        "skipped": 0,
        "ok_names": oks,
        "fail_names": fails,
        "all_ok": "ALL OK" in text,
    }


def parse_wx_cal(text):
    m = re.search(r"(\d+) passed, (\d+) failed", text)
    fail_names = re.findall(r"^FAIL (.+)$", text, re.M)
    return {
        "kind": "wx_calibration",
        "passed": int(m.group(1)) if m else 0,
        "failed": int(m.group(2)) if m else 0,
        "skipped": 0,
        "fail_names": fail_names,
        "summary_line": m.group(0) if m else None,
    }


def main():
    sandbox = Path(tempfile.mkdtemp(prefix="lb-extras-"))
    report = {"sandbox": str(sandbox), "results": []}
    try:
        ticket = run_script(DESK / "tests" / "test_ticket_hygiene.py", sandbox / "ticket")
        (sandbox / "ticket").mkdir(exist_ok=True)
        # run_script already mkdir via write boot - ensure order: create dirs first
    except Exception as ex:
        report["error"] = str(ex)
        print(json.dumps(report, indent=2))
        return 1
    finally:
        pass
    return report, sandbox


if __name__ == "__main__":
    sandbox = Path(tempfile.mkdtemp(prefix="lb-extras-"))
    (sandbox / "ticket").mkdir()
    (sandbox / "wxrules").mkdir()
    (sandbox / "wxcal").mkdir()
    ticket = run_script(DESK / "tests" / "test_ticket_hygiene.py", sandbox / "ticket")
    wxr = run_script(DESK / "tests" / "test_weather_rules.py", sandbox / "wxrules")
    wxc = run_script(DESK / "tests" / "test_wx_calibration.py", sandbox / "wxcal")
    report = {
        "sandbox": str(sandbox),
        "ticket_hygiene": {**parse_ticket(ticket["stdout"] + "\n" + ticket["stderr"]), "returncode": ticket["returncode"], "stdout": ticket["stdout"], "stderr": ticket["stderr"][-2000:]},
        "weather_rules": {**parse_weather_rules(wxr["stdout"] + "\n" + wxr["stderr"]), "returncode": wxr["returncode"], "stdout": wxr["stdout"], "stderr": wxr["stderr"][-2000:]},
        "wx_calibration": {**parse_wx_cal(wxc["stdout"] + "\n" + wxc["stderr"]), "returncode": wxc["returncode"], "stdout": wxc["stdout"], "stderr": wxc["stderr"][-2000:]},
    }
    print(json.dumps(report, indent=2))
    bad = any(report[k]["returncode"] != 0 or report[k].get("failed", 0) for k in ("ticket_hygiene", "weather_rules", "wx_calibration"))
    shutil.rmtree(sandbox, ignore_errors=True)
    raise SystemExit(1 if bad else 0)
