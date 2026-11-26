"""security_warden.py - Line Bookie guard (public build).

Watches the Line Bookie ecosystem and REPORTS. It never restarts a bot, never edits code, never touches Kalshi,
comms/orders or comms/pending, and holds no Kalshi key. Findings go to <root>/inbox as
"security_warden - <finding>_<stamp>.md" packets for your agent, to bots/bot_logs/security_warden.json, and
(optional) to a one-line Telegram ping when TELEGRAM_TOKEN + TELEGRAM_CHAT_ID are set.

Layers (each pass, every WARDEN_INTERVAL_S, default 300 s):
  1 heartbeat      Line Bookie heartbeat age vs its active hours; a user stop is not an outage; scheduler stop
                   and tick-error streaks are reported. Sub-bot heartbeats too.
  2 gate integrity the confirmation gate is intact: kalshi_client/confirm.py still says PUBLIC_BUILD = True,
                   client.py still calls _gate before every write, and the gate files' hashes match the
                   baseline taken on first run (a change is CRITICAL until you re-baseline with --rebaseline).
  3 exec audit     agent_exec.jsonl outcomes in the last WARDEN_EXEC_WINDOW_H: kill-switch refusals, unconfirmed
                   outcomes (reconcile_failed) and a failure ratio. Read only.
  4 confirm queue  tickets in comms/pending waiting longer than WARDEN_PENDING_REMIND_MIN get one reminder
                   packet for the owner (the agent cannot confirm them).
  5 secret leak    logs, comms and inbox files scanned for key-shaped strings (xAI / OpenAI / Anthropic keys,
                   GitHub tokens, Telegram bot tokens, PEM private keys). Only the file and pattern name are
                   reported, never the match.
  6 skills         skills/line-bookie, betting-machine and betting-dna exist and still carry the confirmation rule.
  7 heartbeat_writer  runs inside the warden loop when WARDEN_RUN_HEARTBEAT_WRITER is on (default on).

  python bots/sub-bots/security_warden.py              loop
  python bots/sub-bots/security_warden.py --once       one pass, print findings, exit
  python bots/sub-bots/security_warden.py --rebaseline record the current gate-file hashes as trusted
"""
import hashlib
import os
import re
import sys
import time
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _lb_layout as LAY  # noqa: E402

BOT = "security_warden"
BOT_LOGS = LAY.BOT_LOGS
LINE_BOOKIE_DIR = LAY.LB_DIR
EST = LAY.EST
INTERVAL_S = int(LAY.env("WARDEN_INTERVAL_S", "300") or 300)
EXEC_WINDOW_H = float(LAY.env("WARDEN_EXEC_WINDOW_H", "6") or 6)
PENDING_REMIND_MIN = int(LAY.env("WARDEN_PENDING_REMIND_MIN", "15") or 15)
COOLDOWN_S = int(LAY.env("WARDEN_ALERT_COOLDOWN_S", "3600") or 3600)
STATE_FILE = os.path.join(BOT_LOGS, "security_warden_state.json")
FINDINGS_FILE = os.path.join(BOT_LOGS, "security_warden.json")
BASELINE_FILE = os.path.join(BOT_LOGS, "warden_gate_baseline.json")

# heartbeat thresholds (minutes). Line Bookie beats after every ~60 s tick while it runs.
HEARTBEAT_THRESHOLDS_MIN = {"line_bookie": 20, "heartbeat_writer": 30, "log_janitor": 26 * 60, "code_tuner": 90}
HEARTBEAT_FILE_ALIASES_WARDEN = {}

GATE_FILES = ("kalshi_client/confirm.py", "kalshi_client/client.py", "kalshi_client/orders.py")

SECRET_PATTERNS = {
    "xai_key": re.compile(r"xai-[A-Za-z0-9]{20,}"),
    "openai_key": re.compile(r"sk-(?:proj-)?[A-Za-z0-9_-]{20,}"),
    "anthropic_key": re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}"),
    "github_token": re.compile(r"(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})"),
    "telegram_bot_token": re.compile(r"\b[0-9]{8,10}:AA[A-Za-z0-9_-]{30,}"),
    "private_key_pem": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
}
SCAN_DIRS = ("logs", "comms")
SCAN_EXTS = (".json", ".jsonl", ".log", ".md", ".txt")

EXEC_SUCCESS = ("sent", "accepted", "reconciled_landed", "placed", "filled", "resting", "ok", "sell_filled", "cancel_filled")
EXEC_FAIL = ("error", "reconcile_failed", "rejected", "order_failed", "exception", "sell_failed", "cancel_failed")
EXEC_ALERTS = {
    "refused_kill_switch": ("HIGH", "an agent ticket you confirmed was refused by the kill switch (agent_execution_enabled is "
                                    "false in config/bookie_tunables.json). That is the safe default; turn it on only when ready."),
    "reconcile_failed": ("CRITICAL", "an order's outcome could not be confirmed after a network/5xx error and was NOT resent. "
                                     "Check Kalshi resting orders and fills for its client_order_id before doing anything."),
}


def _resolve_bot_heartbeat_path(bot_name: str) -> str:
    if bot_name == "line_bookie":
        return os.path.join(LINE_BOOKIE_DIR, "logs", "line_bookie_heartbeat.json")
    aliased = HEARTBEAT_FILE_ALIASES_WARDEN.get(bot_name)
    if aliased:
        return os.path.join(BOT_LOGS, aliased)
    return os.path.join(BOT_LOGS, f"{bot_name}_heartbeat.json")


def _lb_in_active_hours(now_dt=None) -> bool:
    """Line Bookie's own active_hours ('HH:MM-HH:MM' ET, wraps midnight; blank = 24/7)."""
    try:
        v = LAY.tunable("active_hours", "") or ""
        if not str(v).strip():
            return True
        a, b = [x.strip() for x in str(v).split("-", 1)]
        now_dt = now_dt or datetime.now(EST)
        cur = now_dt.hour * 60 + now_dt.minute
        sa = int(a[:2]) * 60 + int(a[3:5])
        sb = int(b[:2]) * 60 + int(b[3:5])
        return sa <= cur < sb if sa <= sb else (cur >= sa or cur < sb)
    except Exception:
        return True


def _lb_stop_requested() -> bool:
    if os.path.exists(os.path.join(LINE_BOOKIE_DIR, "logs", "cadence.stop")):
        return True
    hb = LAY.load_json(_resolve_bot_heartbeat_path("line_bookie"), {}) or {}
    return hb.get("scheduler") == "stopped" and hb.get("stop_reason") == "user_stopped"


# ── layers ──────────────────────────────────────────────────────────────────────────────────────────────
def check_heartbeats(now=None):
    now = now or time.time()
    out = []
    p = _resolve_bot_heartbeat_path("line_bookie")
    hb = LAY.load_json(p, None)
    if hb is None:
        out.append(("INFO", "line_bookie_no_heartbeat", "Line Bookie has no heartbeat yet (not started, or first run)."))
    elif not _lb_stop_requested():
        age_min = (now - os.path.getmtime(p)) / 60
        if hb.get("scheduler") == "running" and _lb_in_active_hours() and age_min > HEARTBEAT_THRESHOLDS_MIN["line_bookie"]:
            out.append(("HIGH", "line_bookie_stale", f"Line Bookie heartbeat is {age_min:.0f} min old while its scheduler "
                                                     f"says running (threshold {HEARTBEAT_THRESHOLDS_MIN['line_bookie']} min)."))
        streak = int(hb.get("tick_error_streak") or 0)
        if streak >= 3:
            out.append(("HIGH" if streak >= 10 else "WARN", "line_bookie_tick_errors",
                        f"Line Bookie tick error streak {streak}; last error: {str(hb.get('last_tick_error_msg') or hb.get('last_tick_error') or '')[:160]}"))
        if hb.get("scheduler") == "stopped" and hb.get("stop_reason") not in (None, "", "user_stopped"):
            out.append(("HIGH", "line_bookie_scheduler_stopped", f"Line Bookie scheduler stopped: {hb.get('stop_reason')}"))
    for name in ("heartbeat_writer", "log_janitor", "code_tuner"):
        hp = _resolve_bot_heartbeat_path(name)
        if os.path.exists(hp) and (now - os.path.getmtime(hp)) / 60 > HEARTBEAT_THRESHOLDS_MIN[name]:
            out.append(("WARN", f"{name}_stale", f"sub-bot {name} heartbeat is stale; is it still running?"))
    return out


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        h.update(fh.read())
    return h.hexdigest()


def gate_hashes(root=None):
    root = root or LINE_BOOKIE_DIR
    return {rel: _sha(os.path.join(root, rel)) for rel in GATE_FILES if os.path.exists(os.path.join(root, rel))}


def check_gate(root=None, baseline_file=None):
    """The confirmation gate must be intact. Any finding here is CRITICAL."""
    root = root or LINE_BOOKIE_DIR
    baseline_file = baseline_file or BASELINE_FILE
    out = []
    try:
        with open(os.path.join(root, "kalshi_client", "confirm.py"), encoding="utf-8") as fh:
            conf = fh.read()
        with open(os.path.join(root, "kalshi_client", "client.py"), encoding="utf-8") as fh:
            client = fh.read()
    except OSError as e:
        return [("CRITICAL", "gate_missing", f"confirmation gate files unreadable: {type(e).__name__}")]
    if not re.search(r"(?m)^PUBLIC_BUILD\s*=\s*True\b", conf):
        out.append(("CRITICAL", "gate_disabled", "kalshi_client/confirm.py no longer sets PUBLIC_BUILD = True"))
    if "def check_write" not in conf or "def owner_approve" not in conf or "PUBLIC_BUILD = True" not in conf:
        out.append(("CRITICAL", "gate_weakened", "kalshi_client/confirm.py lost check_write / owner_approve / PUBLIC_BUILD = True"))
    if "_gate(method, path, body)" not in client:
        out.append(("CRITICAL", "gate_bypassed", "kalshi_client/client.py no longer calls _gate before writes"))
    cur = gate_hashes(root)
    base = LAY.load_json(baseline_file, None)
    if base is None:
        LAY.save_json(baseline_file, {"taken_at": LAY.now_iso(), "hashes": cur})
    else:
        changed = sorted(k for k in cur if base.get("hashes", {}).get(k) != cur[k])
        if changed:
            out.append(("CRITICAL", "gate_files_changed", "confirmation gate files changed since the baseline: " + ", ".join(changed)
                        + ". If you made the change, review it and run security_warden.py --rebaseline."))
    return out


def check_exec(window_h=None, path=None):
    window_h = window_h or EXEC_WINDOW_H
    cutoff = datetime.now() - timedelta(hours=window_h)
    ok = bad = 0
    alerts = {}
    for r in LAY.read_jsonl(path or LAY.LB_AGENT_EXEC):
        try:
            if datetime.fromisoformat(str(r.get("ts") or r.get("at"))[:19]) < cutoff:
                continue
        except ValueError:
            continue
        o = str(r.get("outcome") or "")
        if o in EXEC_SUCCESS:
            ok += 1
        elif o in EXEC_FAIL:
            bad += 1
        if o in EXEC_ALERTS:
            alerts.setdefault(o, []).append(str(r.get("packet_id") or r.get("id") or "?"))
    out = []
    for o, ids in alerts.items():
        sev, text = EXEC_ALERTS[o]
        out.append((sev, f"exec_{o}", f"{o} x{len(ids)} in {window_h:g}h (ids {', '.join(ids[:5])}): {text}"))
    if ok + bad >= 3 and bad / (ok + bad) >= 0.5:
        out.append(("HIGH", "exec_failure_rate", f"{bad} of {ok + bad} confirmed orders failed in {window_h:g}h; read the receipts."))
    return out


def check_pending(folder=None, remind_min=None, now=None):
    folder = folder or LAY.LB_PENDING
    remind_min = PENDING_REMIND_MIN if remind_min is None else remind_min
    now = now or time.time()
    try:
        old = [n for n in os.listdir(folder) if n.endswith(".json") and (now - os.path.getmtime(os.path.join(folder, n))) / 60 >= remind_min]
    except OSError:
        return []
    if not old:
        return []
    return [("INFO", "tickets_waiting", f"{len(old)} ticket(s) have waited over {remind_min} min for your yes/no: "
             + ", ".join(sorted(old)[:8]) + ". Place this bet? yes/no: yes = python line_bookie.py confirm <id> --yes, no = confirm <id> --no.")]


def check_secrets(root=None, max_files=4000):
    root = root or LINE_BOOKIE_DIR
    out, seen = [], 0
    dirs = [os.path.join(root, d) for d in SCAN_DIRS] + [LAY.INBOX, LAY.OWNER_INBOX, BOT_LOGS]
    for base in dirs:
        for dp, _dn, fns in os.walk(base):
            for fn in fns:
                if not fn.endswith(SCAN_EXTS) or seen >= max_files:
                    continue
                seen += 1
                fp = os.path.join(dp, fn)
                try:
                    if os.path.getsize(fp) > 5_000_000:
                        continue
                    with open(fp, encoding="utf-8", errors="ignore") as fh:
                        text = fh.read()
                except OSError:
                    continue
                for name, rx in SECRET_PATTERNS.items():
                    if rx.search(text):
                        out.append(("CRITICAL", "secret_in_file", f"{name}-shaped string in {os.path.relpath(fp, LAY.ROOT)} "
                                                                  "(value not shown). Remove it and rotate the key."))
    return out


def check_skills():
    out = []
    for name in ("line-bookie", "betting-machine", "betting-dna"):
        p = os.path.join(LAY.SKILLS, name, "SKILL.md")
        if not os.path.exists(p):
            out.append(("WARN", f"skill_missing_{name}", f"skills/{name}/SKILL.md is missing"))
            continue
        with open(p, encoding="utf-8", errors="ignore") as fh:
            text = fh.read()
        low = text.lower()
        if "confirm" not in low or "--yes" not in low or "yes/no" not in low:
            out.append(("HIGH", f"skill_rule_{name}", f"skills/{name}/SKILL.md no longer states the yes/no rule (ask the owner, then confirm <id> --yes)"))
    return out


def run_pass():
    findings = []
    for layer in (check_heartbeats, check_gate, check_exec, check_pending, check_secrets, check_skills):
        try:
            findings += layer()
        except Exception as e:
            findings.append(("WARN", f"layer_error_{layer.__name__}", f"{type(e).__name__}: {e}"))
    return findings


def report(findings, now=None):
    now = now or time.time()
    state = LAY.load_json(STATE_FILE, {}) or {}
    last = state.get("last_alerted", {})
    sent = 0
    for sev, key, text in findings:
        if now - float(last.get(key, 0)) < COOLDOWN_S:
            continue
        last[key] = now
        sent += 1
        LAY.log(BOT, f"{sev} {key}: {text}")
        if sev != "INFO" or key == "tickets_waiting":
            LAY.write_packet(BOT, key, f"# {sev}: {key}\n\n{text}\n\nThe warden only reports. It never restarts, edits or sends anything.\n",
                             severity={"CRITICAL": "critical", "HIGH": "high", "WARN": "warn"}.get(sev, "info"),
                             kind="warden_finding", dedupe_key=f"{BOT}:{key}", summary=text[:160])
        if sev in ("CRITICAL", "HIGH") or key == "tickets_waiting":
            LAY.notify(f"Line Bookie warden {sev}: {text[:300]}")
    state["last_alerted"] = last
    state["last_pass"] = LAY.now_iso()
    LAY.save_json(STATE_FILE, state)
    LAY.save_json(FINDINGS_FILE, {"ts": LAY.now_iso(), "findings": [{"severity": s, "key": k, "text": t} for s, k, t in findings]})
    return sent


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--help" in argv or "-h" in argv:
        print(__doc__)
        return 0
    if "--rebaseline" in argv:
        LAY.save_json(BASELINE_FILE, {"taken_at": LAY.now_iso(), "hashes": gate_hashes()})
        print("gate baseline recorded for: " + ", ".join(GATE_FILES))
        return 0
    if "--once" in argv:
        f = run_pass()
        for sev, key, text in f:
            print(f"{sev:8} {key}: {text}")
        print(f"{len(f)} finding(s)")
        return 0
    run_hbw = LAY.env("WARDEN_RUN_HEARTBEAT_WRITER", "on").lower() != "off"
    LAY.log(BOT, f"online: {INTERVAL_S}s passes, report only (heartbeat_writer {'on' if run_hbw else 'off'})")
    while True:
        try:
            report(run_pass())
            if run_hbw:
                import heartbeat_writer
                heartbeat_writer.write_once()
            LAY.beat(BOT, interval_s=INTERVAL_S)
        except Exception as e:
            LAY.log(BOT, f"pass error: {type(e).__name__}: {e}")
        time.sleep(INTERVAL_S)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:      # the supervisor stops us with Ctrl+C / SIGINT
        LAY.log(BOT, "stopped")
        sys.exit(0)
