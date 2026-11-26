"""sub_bots_supervisor.py - starts and babysits the Line Bookie sub-bots (public build).

Line Bookie calls start_all() when you open the menu or run --headless (the same way the Perps and Meme Sniper
engines boot their sub-bots): each sub-bot runs as a child process logging to bots/bot_logs/<name>.console.log,
is restarted with a 5 s backoff growing to 60 s if it crashes, and all of them stop when Line Bookie exits.

Run it on its own too:  python bots/sub-bots/sub_bots_supervisor.py      (Ctrl+C stops all)
                        Start Sub-Bots.bat                                (same, Windows)

Settings (bots/.env):
  LB_SUB_BOTS=off                turn the whole thing off (Line Bookie runs on alone)
  LB_SUB_BOTS_COMPONENTS=a,b     only start these (names below); unset = all

The sub-bots observe and report. None of them imports kalshi_client, places, confirms or cancels an order, or
touches comms/orders or comms/pending. Only the owner confirms tickets.
"""
import os
import signal
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _lb_layout as LAY  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
COMPONENTS = [  # (name, script). heartbeat_writer runs inside security_warden's loop.
    ("security_warden", os.path.join(HERE, "security_warden.py")),
    ("log_janitor", os.path.join(HERE, "log_janitor.py")),
    ("code_tuner", os.path.join(HERE, "code_tuner.py")),
]
LAUNCHER_LOG = os.path.join(LAY.BOT_LOGS, "sub_bots_launcher.log")
LAUNCHER_HB = os.path.join(LAY.BOT_LOGS, "sub_bots_launcher_heartbeat.json")


def _log(msg):
    try:
        os.makedirs(LAY.BOT_LOGS, exist_ok=True)
        with open(LAUNCHER_LOG, "a", encoding="utf-8") as f:
            f.write(f"{LAY.now_iso()} {msg}\n")
    except OSError:
        pass


def enabled():
    return (LAY.env("LB_SUB_BOTS", "on") or "on").strip().lower() not in ("off", "0", "false", "no")


class Child:
    def __init__(self, name, script):
        self.name, self.script = name, script
        self.proc = None
        self.restarts = 0
        self.started = 0.0
        self.next_start = 0.0
        self.state = "pending"
        self.log = None

    def start(self):
        if not os.path.exists(self.script):
            self.state = "missing"
            return
        os.makedirs(LAY.BOT_LOGS, exist_ok=True)
        self.log = open(os.path.join(LAY.BOT_LOGS, f"{self.name}.console.log"), "a", encoding="utf-8")
        self.log.write(f"\n==== start {LAY.now_iso()} (restart #{self.restarts}) ====\n")
        self.log.flush()
        env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8", WORKSPACE_DIR=LAY.ROOT)
        self.proc = subprocess.Popen([sys.executable, self.script], cwd=HERE, stdout=self.log,
                                     stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env)
        self.started = time.time()
        self.state = "running"
        _log(f"started {self.name} pid={self.proc.pid}")

    def poll(self):
        if self.state in ("missing", "stopped"):
            return
        if self.proc and self.proc.poll() is None:
            return
        if self.proc is not None:
            rc = self.proc.returncode
            _log(f"{self.name} exited rc={rc}")
            self.proc = None
            if self.log:
                self.log.close()
                self.log = None
            if time.time() - self.started > 300:
                self.restarts = 0          # it ran a while; reset the backoff
            self.restarts += 1
            self.next_start = time.time() + min(60, 5 * self.restarts)
            self.state = f"crashed rc={rc}"
        if time.time() >= self.next_start:
            self.start()

    def stop(self, timeout=15.0):
        p = self.proc
        if p and p.poll() is None:
            try:
                if os.name != "nt":
                    p.send_signal(signal.SIGINT)
                else:
                    p.terminate()
                p.wait(timeout=timeout)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
        if self.log:
            self.log.close()
            self.log = None
        self.state = "stopped"


def start_all(quiet=False):
    """Start the sub-bots and a supervisor thread. Returns stop_all(reason). Never raises into the caller's path."""
    if not enabled():
        _log("LB_SUB_BOTS=off: not starting")
        return lambda reason="": None
    only = [s.strip() for s in (LAY.env("LB_SUB_BOTS_COMPONENTS", "") or "").split(",") if s.strip()]
    children = [Child(n, p) for n, p in COMPONENTS if not only or n in only]
    LAY.save_json(LAUNCHER_HB, {"started_at": LAY.now_iso(), "pid": os.getpid(), "components": [c.name for c in children]})
    _log("start: " + (", ".join(c.name for c in children) or "(none)"))
    if not quiet:
        print("[line bookie] sub-bots: " + (", ".join(c.name for c in children) or "none")
              + " (logs: bots/bot_logs/<name>.console.log)", flush=True)
    halt = threading.Event()
    stopped = threading.Event()

    def _supervise():
        while not halt.is_set():
            for c in children:
                c.poll()
            hb = LAY.load_json(LAUNCHER_HB, {}) or {}
            hb["last_update"] = LAY.now_iso()
            hb["states"] = {c.name: c.state for c in children}
            try:
                LAY.save_json(LAUNCHER_HB, hb)
            except OSError:
                pass
            halt.wait(2)

    def stop_all(reason="user_stopped"):
        if stopped.is_set():
            return
        stopped.set()
        halt.set()
        for c in children:
            c.stop()
        hb = LAY.load_json(LAUNCHER_HB, {}) or {}
        hb.update({"stop_reason": reason, "stopped_at": LAY.now_iso()})
        LAY.save_json(LAUNCHER_HB, hb)
        _log(f"stopped all ({reason})")

    threading.Thread(target=_supervise, name="sub_bots_supervisor", daemon=True).start()
    return stop_all


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--help" in argv or "-h" in argv:
        print(__doc__)
        return 0
    stop = start_all()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("stopping sub-bots...", flush=True)
    finally:
        stop("user_stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
