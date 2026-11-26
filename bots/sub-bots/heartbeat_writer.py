"""heartbeat_writer.py - the agent's wake-up brief for Line Bookie (public build).

Rewrites <root>/HEARTBEAT.md every HEARTBEAT_WRITER_INTERVAL_S (default 300 s) so your SI agent boots into a
fresh, factual brief: is the bookie running, how many packets are waiting, how many tickets are waiting for the
owner's confirmation, what the last 24 h of agent orders looked like, and the sub-bots' own heartbeats.

Read only. It never copies, moves or executes a packet, never writes a ticket and never touches Kalshi.
A missing source writes "unknown", never a guess.

  python bots/sub-bots/heartbeat_writer.py            loop
  python bots/sub-bots/heartbeat_writer.py --once     one brief, then exit
"""
import json
import os
import sys
import time
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _lb_layout as LAY  # noqa: E402

BOT = "heartbeat_writer"
WORKSPACE = LAY.ROOT
HEARTBEAT_PATH = os.path.join(LAY.ROOT, "HEARTBEAT.md")
HEARTBEAT_HARD_CAP = 6000
INTERVAL_S = int(LAY.env("HEARTBEAT_WRITER_INTERVAL_S", "300") or 300)
SUB_BOT_NAMES = ("security_warden", "log_janitor", "code_tuner")


def _age_str(ts):
    try:
        secs = time.time() - float(ts)
    except (TypeError, ValueError):
        return ""
    if secs < 90:
        return f"{int(secs)}s"
    if secs < 5400:
        return f"{int(secs // 60)}m"
    if secs < 172800:
        return f"{secs / 3600:.1f}h"
    return f"{secs / 86400:.1f}d"


def summarize_line_bookie_inbox(folder=None):
    """Read-only pointer; never copy, retire or execute owned sports packets.
    count = sports game packets (game_package / packet_update); by_kind/total = every Line Bookie packet kind
    (slate_package, autopsy, day_learning, meeting_response, ...) so nothing on the bus is invisible."""
    folder = folder or os.path.join(WORKSPACE, "bots", "line bookie", "comms", "inbox")
    count, invalid, oldest = 0, 0, None
    by_kind = {}
    try:
        names = os.listdir(folder)
    except OSError as ex:
        return {"count": None, "error": type(ex).__name__, "path": folder}
    for name in names:
        if not name.endswith(".json"):
            continue
        path = os.path.join(folder, name)
        try:
            with open(path, encoding="utf-8-sig") as fp:
                packet = json.load(fp)
            if not isinstance(packet, dict):
                raise ValueError("packet_not_object")
            k = str(packet.get("kind") or "unknown")
            by_kind[k] = by_kind.get(k, 0) + 1
            sports = str(packet.get("game_key") or "").startswith(("nba:", "soccer:")) or packet.get("sector") in ("basketball", "soccer")
            if packet.get("kind") not in ("game_package", "packet_update") or not sports:
                continue
            count += 1
            mtime = os.path.getmtime(path)
            oldest = mtime if oldest is None else min(oldest, mtime)
        except (OSError, ValueError, TypeError):
            invalid += 1
    return {"count": count, "invalid": invalid, "oldest_age": _age_str(oldest) if oldest is not None else "", "path": folder,
            "by_kind": by_kind, "total": sum(by_kind.values())}


def line_bookie_rotation_line(summary=None):
    summary = summarize_line_bookie_inbox() if summary is None else summary
    n = summary.get("count")
    label = "UNKNOWN (read error)" if n is None else str(n)
    return ("LINE BOOKIE OWNED BUS: " + label + " sports packets waiting; read bots/line bookie/comms/inbox oldest first via "
            "skills/betting-machine/SKILL.md (read-only; never move or edit them)."
            + (" Invalid: " + str(summary.get("invalid")) + "." if summary.get("invalid") else "")
            + (" Oldest " + str(summary.get("oldest_age")) + "." if summary.get("oldest_age") else "")
            + (" All packets " + str(summary.get("total")) + " (" + ", ".join(f"{k} {v}" for k, v in sorted((summary.get("by_kind") or {}).items())) + ")." if summary.get("total") else ""))


def _pending_names(folder=None):
    folder = folder or LAY.LB_PENDING
    return sorted(n for n in os.listdir(folder) if n.endswith(".json") and not n.startswith("."))


def pending_line(folder=None):
    folder = folder or LAY.LB_PENDING
    try:
        names = _pending_names(folder)
    except OSError:
        return "CONFIRM QUEUE: unknown (comms/pending unreadable)"
    if not names:
        return "CONFIRM QUEUE: empty"
    oldest = min(os.path.getmtime(os.path.join(folder, n)) for n in names)
    return (f"CONFIRM QUEUE: {len(names)} ticket(s) waiting for the owner's yes/no (oldest {_age_str(oldest)}). "
            "Show the owner each ticket and ask \"Place this bet? yes/no\"; on yes run python line_bookie.py confirm <id> --yes, "
            "on no run python line_bookie.py confirm <id> --no.")


def read_line_bookie_exec(window_h=24):
    """Scheduler state + agent order outcomes in the last window_h hours."""
    hb = LAY.load_json(LAY.LB_HEARTBEAT, {}) or {}
    parts = []
    if hb:
        st = hb.get("scheduler") or "unknown"
        parts.append(f"bookie {st}" + (f" (tick errors {hb.get('tick_error_streak')})" if hb.get("tick_error_streak") else ""))
        try:
            age = _age_str(os.path.getmtime(LAY.LB_HEARTBEAT))
            parts.append(f"heartbeat {age} ago")
        except OSError:
            pass
    else:
        parts.append("bookie heartbeat missing (not started yet?)")
    cutoff = datetime.now() - timedelta(hours=window_h)
    counts = {}
    for r in LAY.read_jsonl(LAY.LB_AGENT_EXEC, 300_000):
        try:
            if datetime.fromisoformat(str(r.get("ts"))[:19]) < cutoff:
                continue
        except ValueError:
            continue
        o = str(r.get("outcome") or "?")
        counts[o] = counts.get(o, 0) + 1
    if counts:
        landed = counts.get("sent", 0) + counts.get("accepted", 0) + counts.get("reconciled_landed", 0)
        try:
            queue = len(_pending_names())
        except OSError:
            queue = "?"
        parts.append(f"kalshi {landed} approved orders sent 24h, {counts.get('awaiting_confirmation', 0)} tickets filed for a yes/no 24h"
                     + f" ({queue} still waiting; see CONFIRM QUEUE)"
                     + (f", {counts.get('refused_kill_switch')} kill-switch refusals" if counts.get("refused_kill_switch") else "")
                     + (f", {counts.get('reconcile_failed')} UNCONFIRMED" if counts.get("reconcile_failed") else ""))
    return ", ".join(parts)


def sub_bot_line():
    bits = []
    for name in SUB_BOT_NAMES:
        p = os.path.join(LAY.BOT_LOGS, f"{name}_heartbeat.json")
        try:
            bits.append(f"{name} {_age_str(os.path.getmtime(p))}")
        except OSError:
            bits.append(f"{name} off")
    return "SUB-BOTS: " + ", ".join(bits)


def assemble():
    now = datetime.now(LAY.EST)
    L = []
    L.append(f"# LINE BOOKIE HEARTBEAT  -  written by heartbeat_writer  -  {now:%Y-%m-%d %H:%M} ET")
    L.append("")
    L.append("RULE: you suggest tickets; the owner says yes or no to each one in chat. Never approve a ticket the owner did not say yes to.")
    L.append("BOOKIE: " + read_line_bookie_exec())
    L.append(line_bookie_rotation_line())
    L.append(pending_line())
    L.append(sub_bot_line())
    lane = LAY.tunable("lane_weather", True)
    L.append(f"LANES: nba={LAY.tunable('lane_nba', True)} soccer={LAY.tunable('lane_soccer', True)} "
             f"weather={lane} (example lane) agent_execution_enabled={LAY.tunable('agent_execution_enabled', False)}")
    alerts = sorted(n for n in os.listdir(LAY.INBOX) if not n.startswith(".")) if os.path.isdir(LAY.INBOX) else []
    if alerts:
        L.append(f"AGENT INBOX: {len(alerts)} packet(s) in inbox/ (sub-bot reports). Newest: {alerts[-1]}")
    text = "\n".join(L) + "\n"
    if len(text) > HEARTBEAT_HARD_CAP:
        text = text[:HEARTBEAT_HARD_CAP - 20] + "\n[...trimmed]\n"
    return text


def write_once():
    text = assemble()
    tmp = HEARTBEAT_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, HEARTBEAT_PATH)
    LAY.beat(BOT, interval_s=INTERVAL_S)
    return text


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--help" in argv or "-h" in argv:
        print(__doc__)
        return 0
    if "--once" in argv:
        print(write_once())
        return 0
    LAY.log(BOT, f"online: rewriting {HEARTBEAT_PATH} every {INTERVAL_S}s (read only)")
    while True:
        try:
            write_once()
        except Exception as e:
            LAY.log(BOT, f"write error: {type(e).__name__}: {e}")
        time.sleep(INTERVAL_S)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:      # the supervisor stops us with Ctrl+C / SIGINT
        LAY.log(BOT, "stopped")
        sys.exit(0)
