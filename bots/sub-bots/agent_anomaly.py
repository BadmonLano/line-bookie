"""agent_anomaly.py - the anomaly channel (agent_anomaly_v1).

Absence-is-signal: when a bot observes something that should have happened and did not (a stale feed, a refused
order, an unconfirmed outcome), it emits ONE structured anomaly here instead of a log line nobody reads.
Line Bookie emits tick_error_streak, stale_feed, kill_switch_refused, order_outcome_unknown and friends.

A library, not a bot. Import:
    from agent_anomaly import emit_anomaly, read_anomalies, close_anomaly

  - append-only jsonl bus (bots/bot_logs/agent_anomalies.jsonl), file-locked
  - dedupe by key inside a window (critical 10 min, else 1 h): repeats bump a count instead of new lines
  - critical or money-impact anomalies ALSO drop a packet in <root>/inbox for your agent
"""

import os
import json
import time
import contextlib
from datetime import datetime, timezone
import sys

SCHEMA = "agent_anomaly_v1"

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _lb_layout import BOT_LOGS as _BUS_DIR, INBOX
ANOMALY_BUS = os.path.join(_BUS_DIR, "agent_anomalies.jsonl")

VALID_SEVERITY = {"info", "warn", "critical"}
VALID_STATUS = {"open", "closed"}

# Dedupe windows: how long a same-keyed OPEN anomaly suppresses a duplicate emit.
# critical re-fires sooner (an ongoing money/security absence should keep surfacing).
_WINDOW_S = {"info": 3600, "warn": 3600, "critical": 600}


def _now_iso():
    return datetime.now(timezone.utc).astimezone().isoformat()


def _norm(v):
    return str(v).strip().lower().replace(" ", "_") if v is not None else ""


def make_dedupe_key(anomaly_type, surface="", entity="", source_pipe=""):
    """dedupe_key = anomaly_type|surface|entity|source_pipe (normalized)."""
    return "|".join(_norm(x) for x in (anomaly_type, surface, entity, source_pipe))


@contextlib.contextmanager
def _bus_lock(bus, timeout=5.0):
    """Cross-platform exclusive lock on a per-bus lockfile so concurrent writers
    can't interleave or both pass the dedupe check. Windows msvcrt / POSIX fcntl;
    spin-retry then best-effort so a lock hiccup never drops a real anomaly."""
    lockpath = bus + ".lock"
    os.makedirs(os.path.dirname(bus), exist_ok=True)
    f = open(lockpath, "a+")
    acquired = False
    deadline = time.time() + timeout
    try:
        try:
            import msvcrt
            while True:
                try:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    acquired = True
                    break
                except OSError:
                    if time.time() >= deadline:
                        break
                    time.sleep(0.05)
        except ImportError:
            import fcntl
            while True:
                try:
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except OSError:
                    if time.time() >= deadline:
                        break
                    time.sleep(0.05)
        yield acquired
    finally:
        try:
            if acquired:
                try:
                    import msvcrt
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                except ImportError:
                    import fcntl
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            f.close()
        except Exception:
            pass


def _iter_bus(bus):
    if not os.path.exists(bus):
        return
    try:
        with open(bus, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except Exception:
                    continue
    except Exception:
        return


def _current_state(bus):
    """Fold the append-only bus into the latest record per dedupe_key (emits +
    closures + repeats collapse to current status/repeat_count)."""
    state = {}
    for rec in _iter_bus(bus):
        k = rec.get("dedupe_key")
        if not k:
            continue
        prev = state.get(k)
        if rec.get("_op") == "close":
            if prev:
                prev = dict(prev)
                prev["status"] = "closed"
                prev["closed_ts"] = rec.get("ts")
                state[k] = prev
            continue
        if rec.get("_op") == "repeat":
            if prev:
                prev = dict(prev)
                prev["repeat_count"] = rec.get("repeat_count", prev.get("repeat_count", 1))
                prev["last_seen_ts"] = rec.get("ts")
                state[k] = prev
            continue
        state[k] = rec  # a fresh emit (re-opens if it was closed)
    return state


def _recent_open(bus, dedupe_key, window_s):
    st = _current_state(bus).get(dedupe_key)
    if not st or st.get("status") != "open":
        return None
    ref = st.get("last_seen_ts") or st.get("ts", "")
    try:
        age = time.time() - datetime.fromisoformat(ref).timestamp()
    except Exception:
        return st  # can't parse -> treat as recent (suppress) to be safe
    return st if age < window_s else None


def emit_anomaly(*, anomaly_type, severity, summary, expected, observed,
                 context=None, suggested_action=None, related_paths=None,
                 money_impact=False, ack_of=None, source="agent",
                 dedupe_key=None, bus=ANOMALY_BUS, inbox=INBOX):
    """Emit ONE structured anomaly a bot actually observed.

    observed may legitimately be None/"" /"missing" - that IS the signal. Returns the
    record written, the suppressed-existing record (deduped), or None on failure.
    Within its severity window a same-keyed OPEN anomaly is collapsed (repeat_count
    bumps, no new line spam). critical OR money_impact ALSO drops an inbox packet.
    """
    if severity not in VALID_SEVERITY:
        raise ValueError(f"invalid severity {severity!r} (want {sorted(VALID_SEVERITY)})")
    ctx = context or {}
    ded = dedupe_key or make_dedupe_key(
        anomaly_type, ctx.get("surface", ""), ctx.get("ticker") or ctx.get("entity", ""),
        ctx.get("source_pipe", ""))
    window = _WINDOW_S.get(severity, 3600)
    rec = {
        "schema": SCHEMA, "ts": _now_iso(), "source": source,
        "anomaly_type": anomaly_type, "severity": severity,
        "summary": (summary or "")[:200], "expected": expected, "observed": observed,
        "context": ctx, "dedupe_key": ded, "suggested_action": suggested_action,
        "related_paths": related_paths or [], "money_impact": bool(money_impact),
        "ack_of": ack_of, "status": "open", "repeat_count": 1,
    }
    try:
        os.makedirs(os.path.dirname(bus), exist_ok=True)
        with _bus_lock(bus):
            existing = _recent_open(bus, ded, window)
            if existing is not None:
                # collapse: bump repeat_count via an append-only repeat record
                rc = int(existing.get("repeat_count", 1)) + 1
                with open(bus, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"schema": SCHEMA, "ts": _now_iso(),
                                        "dedupe_key": ded, "_op": "repeat",
                                        "repeat_count": rc}, default=str) + "\n")
                existing = dict(existing)
                existing["repeat_count"] = rc
                return existing
            with open(bus, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, default=str) + "\n")
        # critical / money-path also becomes an inbox-visible item for the agent to triage
        if severity == "critical" or money_impact:
            try:
                os.makedirs(inbox, exist_ok=True)
                ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                fp = os.path.join(inbox, f"agent_anomaly - anomaly_{_norm(anomaly_type)}_{ts}.json")
                with open(fp, "w", encoding="utf-8") as f:
                    json.dump(rec, f, indent=2, default=str)
            except Exception:
                pass  # bus line already landed; inbox packet is best-effort
        return rec
    except Exception:
        return None


def read_anomalies(*, status="open", anomaly_type=None, severity=None,
                   since_ts=None, bus=ANOMALY_BUS):
    """Return current-state anomalies (folded from the append-only bus), oldest-first."""
    out = []
    for rec in _current_state(bus).values():
        if status is not None and rec.get("status") != status:
            continue
        if anomaly_type is not None and rec.get("anomaly_type") != anomaly_type:
            continue
        if severity is not None and rec.get("severity") != severity:
            continue
        if since_ts is not None and rec.get("ts", "") < since_ts:
            continue
        out.append(rec)
    return sorted(out, key=lambda r: r.get("ts", ""))


def close_anomaly(dedupe_key, *, note="", bus=ANOMALY_BUS):
    """Mark an anomaly closed (append-only closure record). A later re-observation of
    the same key re-opens it (a fresh emit). Returns True if written."""
    try:
        os.makedirs(os.path.dirname(bus), exist_ok=True)
        with _bus_lock(bus):
            with open(bus, "a", encoding="utf-8") as f:
                f.write(json.dumps({"schema": SCHEMA, "ts": _now_iso(),
                                    "dedupe_key": dedupe_key, "_op": "close",
                                    "note": note}, default=str) + "\n")
        return True
    except Exception:
        return False
