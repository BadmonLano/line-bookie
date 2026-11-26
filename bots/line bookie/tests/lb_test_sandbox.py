"""Line Bookie test sandbox (2026-11-13). Imported FIRST by every tests\test_*.py and runner script, before
line_bookie is imported, so no test can write a live ledger, lock, stop file, heartbeat, inbox or bus.

Every sink env var below is forced to one temp dir per process unless LB_TEST_SANDBOX=1 is already set by a parent
(the isolated runners set it after pointing the same vars at their own sandbox). LB_ORDERS_LOCK=1 blocks real
order sends; LB_RECONCILE_WAIT_S=0 keeps reconcile tests fast.
"""
import atexit
import os
import shutil
import tempfile

SINKS = {
    "LB_BET_REASONS": "sink_bet_reasons.jsonl",
    "LB_CADENCE_LOG": "sink_cadence.jsonl",
    "LB_CADENCE_LEDGER": "sink_cadence_ledger.jsonl",
    "LB_CADENCE_STOP": "sink_cadence.stop",
    "LB_CADENCE_LOCK": "sink_cadence.lock",
    "LB_HEARTBEAT": "sink_line_bookie_heartbeat.json",
    "LB_BOOKIE_LOG": "sink_bookie.log",
    "LB_AGENT_TICKETS": "sink_tickets.jsonl",
    "LB_ADAPTIVE_STATE": "lb_adaptive_none.json",
    "LB_ADAPTIVE_LOG": "sink_adaptive_log.jsonl",
    "LB_INTAKE_DIR": "intake",
    "LB_RECEIPT_DIR": "receipts",
    "BB_PACKETS": "bb_packets",
    "LB_LEG_POOL": "leg_pool.json",
    "LB_KALSHI_LOG_DIR": "kalshi_logs",
    "LB_INTAKE_IDS": "intake_ids.jsonl",
    "LB_PARLAY_GRADED": "parlay_graded.jsonl",
    "LB_SIM_TIMELOG": "sim_run_times.jsonl",
    "LB_VERIFY_OUT": "verify",
    "LB_OWNER_INBOX": "owner_inbox",
    "LB_AGENT_INBOX": "agent_inbox",
    "LB_AGENT_BUS_DIR": "bot_logs",
    "LB_RELOAD_MARKER": "state/reload_marker.json",
    "LB_LAST_GOOD_DIR": "state/last_good",
    "LB_MEETING_FILE": "json_relay/line_bookie_meeting.json",
    "LB_MEETING_RESPONSE": "json_relay/line_bookie_meeting_response.json",
    "LB_MEETING_STATE": "state/meeting_state.json",
    "LB_MEETING_DONE": "done_meeting",
    "LB_RELAY_DIR": "relay",
}
FLAGS = {"LB_ORDERS_LOCK": "1", "LB_RECONCILE_WAIT_S": "0", "BB_NO_SLIDER_LOG": "1", "BB_NO_CONFIDENCE_LOG": "1"}

SANDBOX = os.environ.get("LB_TEST_SANDBOX_DIR")


def apply(root=None, force=False):
    """Point every sink at root (a new temp dir by default). Returns the sandbox dir."""
    global SANDBOX
    if os.environ.get("LB_TEST_SANDBOX") == "1" and SANDBOX and not force:
        for k, v in FLAGS.items():
            os.environ.setdefault(k, v)
        for k, rel in SINKS.items():
            os.environ.setdefault(k, os.path.join(SANDBOX, rel))
        return SANDBOX
    root = root or tempfile.mkdtemp(prefix="lb-test-sandbox-")
    for k, rel in SINKS.items():
        os.environ[k] = os.path.join(root, rel)
    os.environ.update(FLAGS)
    os.environ["LB_TEST_SANDBOX"] = "1"
    os.environ["LB_TEST_SANDBOX_DIR"] = root
    SANDBOX = root
    if root.startswith(tempfile.gettempdir()):
        atexit.register(shutil.rmtree, root, True)
    return root


apply()


def _guard_network():
    """No test may reach Kalshi or any host (2026-11-13: a combo test reached the real accept endpoint through a
    stubbed module path). LB_TEST_ALLOW_NETWORK=1 opts out for a deliberate live probe."""
    if os.environ.get("LB_TEST_ALLOW_NETWORK") == "1":
        return
    import socket
    if getattr(socket.socket, "_lb_guard", False):
        return
    _Real = socket.socket

    class GuardedSocket(_Real):
        _lb_guard = True

        def connect(self, *a, **k):
            raise AssertionError("NETWORK FORBIDDEN in Line Bookie tests")

        def connect_ex(self, *a, **k):
            raise AssertionError("NETWORK FORBIDDEN in Line Bookie tests")

    def _deny(*a, **k):
        raise AssertionError("NETWORK FORBIDDEN in Line Bookie tests")
    socket.socket = GuardedSocket
    socket.create_connection = _deny


_guard_network()


# ── public repo: tests that read synced sport data skip on a fresh clone ──────────────────────────
def needs(*rel, why="synced sport data (see SETUP.md step 5)"):
    """unittest skip decorator: skip unless every path (relative to bots/line bookie) exists.
    A fresh clone ships no rosters, game logs or packets; run the data sync and these tests run too."""
    import unittest as _ut
    from pathlib import Path as _P
    root = _P(__file__).resolve().parents[1]
    missing = [r for r in rel if not (root / r).exists()]
    return _ut.skipIf(bool(missing), f"needs {why}: missing {missing[0] if missing else ''}")


def needs_module(name):
    import importlib.util as _iu
    import unittest as _ut
    return _ut.skipIf(_iu.find_spec(name) is None, f"optional dependency {name} not installed")
