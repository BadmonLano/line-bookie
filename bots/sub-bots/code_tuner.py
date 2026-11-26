"""code_tuner.py - Line Bookie observer (public build).

OBSERVES Line Bookie and writes findings for your agent. It never edits, deploys or rolls back any code, never
imports line_bookie or kalshi_client, and never touches comms/orders or comms/pending.

Each pass (CODE_TUNER_INTERVAL_S, default 1800 s):
  1 source delta   sha256 of line_bookie.py and every module it imports; a change since the last pass writes one
                   "source_delta" packet listing the files (gate files flagged). Hashes live in bots/tuner/.
  2 config drift   AST-reads TUNABLE_DEFAULTS from line_bookie.py and compares config/bookie_tunables.json:
                   a key missing from config, a null or wrong-typed value, and agent_execution_enabled differing
                   from its code default are findings. Plain value tuning is not.
  3 patch feed     new settled games, rejected / errored receipts and confirmed LEARNINGS.md notes become 0..2
                   patch REQUESTS (bots/bot_logs/code_requests.json + an inbox packet). Your agent authors any
                   patch; the owner reviews it. The tuner never writes code.

  python bots/sub-bots/code_tuner.py           loop
  python bots/sub-bots/code_tuner.py --once    one pass, print what it found
"""
import ast
import glob
import hashlib
import json
import os
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _lb_layout as LAY  # noqa: E402

BOT = "code_tuner"
EST = LAY.EST
BOTS_DIR = LAY.BOTS
BOT_LOGS = LAY.BOT_LOGS
JSON_RELAY = LAY.JSON_RELAY
INBOX = LAY.INBOX
LB_DIR = LAY.LB_DIR
TUNER_DIR = os.path.join(BOTS_DIR, "tuner")
STATE_FILE = os.path.join(TUNER_DIR, "code_tuner_state.json")
LB_FEED_STATE = os.path.join(TUNER_DIR, "line_bookie_feed_state.json")
CODE_REQUESTS_FILE = os.path.join(BOT_LOGS, "code_requests.json")
INTERVAL_S = int(LAY.env("CODE_TUNER_INTERVAL_S", "1800") or 1800)
LB_FEED_ENABLED = (LAY.env("CODE_TUNER_LB_FEED", "1") or "1") != "0"

# Directory bots resolve to bots/<dir>/<entry point>; the entry point is what gets hashed and AST-read.
_DIRECTORY_BOT_ENTRYPOINTS: dict = {
    "line_bookie": "line_bookie.py",
}
_DIRECTORY_BOT_DIRS: dict = {
    "line_bookie": "line bookie",
}
SUB_BOTS = ("security_warden", "log_janitor", "code_tuner", "heartbeat_writer")

# Line Bookie surface for agent-authored patches (code_tuner OBSERVES; never edits these).
LINE_BOOKIE_SURFACE = {
    "dir": "bots\\line bookie",
    "entry": ["line_bookie.py", "kalshi_client/"],
    "sim_minutes": ["basketball\\micro\\recent_minutes.py", "basketball\\micro\\lineup_rest.py",
                    "basketball\\micro\\lineups.py", "basketball\\micro\\fatigue.py",
                    "basketball\\micro\\oncourt.py", "basketball\\micro\\player_sim.py",
                    "basketball\\micro\\roster_adjust.py", "basketball\\micro\\depth_charts.py",
                    "soccer\\micro\\sc_fatigue.py", "soccer\\micro\\sc_squad.py", "soccer\\micro\\soccer_sim.py"],
    "coach_logic": ["basketball\\micro\\staff.py", "basketball\\micro\\coach_brief.py",
                    "basketball\\micro\\coached_card.py", "basketball\\micro\\coachpack.py",
                    "basketball\\micro\\jgame.py", "basketball\\micro\\gameflow.py",
                    "basketball\\micro\\crunch.py", "basketball\\micro\\playbooks.py",
                    "soccer\\micro\\sc_coach.py", "soccer\\micro\\sc_staff.py", "soccer\\micro\\sc_gamestate.py"],
    "logs": ["logs\\cadence.jsonl", "logs\\cadence_ledger.jsonl", "logs\\bookie.log",
             "logs\\kalshi\\agent_exec.jsonl", "logs\\kalshi\\order_attempts.json", "logs\\agent_tickets.jsonl",
             "logs\\kalshi\\orders.jsonl", "logs\\kalshi\\combos.jsonl", "logs\\kalshi\\intake_ids.jsonl",
             "basketball\\data\\teams\\<slug>\\LEARNINGS.md", "soccer\\data\\<league>\\<club>\\LEARNINGS.md",
             "comms\\relay\\receipt_<id>.json", "comms\\relay\\event_*.json", "comms\\inbox\\", "comms\\pending\\",
             "comms\\orders\\", "comms\\done\\"],
}

LINE_BOOKIE_DELTA_GLOBS = [
    "line_bookie.py", "providers.py", "bb_menu.py", "box_cards.py",
    "kalshi_client\\*.py", "shared\\*.py",
    "basketball\\basketball.py", "basketball\\micro\\*.py",
    "soccer\\soccer.py", "soccer\\micro\\*.py",
    "weather\\micro\\*.py", "tools\\*.py",
]
GATE_FILES = ("kalshi_client/confirm.py", "kalshi_client/client.py", "kalshi_client/orders.py")

HEARTBEAT_FILE_ALIASES = {}

# Protective auto-deploy latch. The tuner has no deploy or rollback path at all; this set keeps the canonical
# Line Bookie main (and two historic names) excluded so a future deploy path cannot ship them.
NEVER_AUTO_DEPLOY = {
    "kalshi_bot.py",
    "pattern_engine.py",
    "line_bookie.py",
}


def forbids_auto_deploy(name: str) -> bool:
    """True if the basename is excluded from auto-deploy (Line Bookie main included)."""
    base = os.path.basename(str(name).replace("\\", "/"))
    return base in NEVER_AUTO_DEPLOY


# ── helpers ────────────────────────────────────────────────────────────────────────────────────────────
def _now_iso() -> str:
    return datetime.now(EST).isoformat()


def _short_ts() -> str:
    return datetime.now(EST).strftime("%Y%m%d_%H%M%S")


def load_json(path, default):
    return LAY.load_json(path, default)


def save_json(path, data):
    LAY.save_json(path, data)


def log_tune(msg: str):
    LAY.log(BOT, msg)


def _lb_jsonl(path: str) -> list:
    return LAY.read_jsonl(path, 50_000_000)


def _resolve_bot_heartbeat_path(bot_name: str) -> str:
    """Mirror of security_warden._resolve_bot_heartbeat_path()."""
    if bot_name == "line_bookie":
        return os.path.join(BOTS_DIR, "line bookie", "logs", "line_bookie_heartbeat.json")
    aliased = HEARTBEAT_FILE_ALIASES.get(bot_name)
    if aliased:
        return os.path.join(BOT_LOGS, aliased)
    return os.path.join(BOT_LOGS, f"{bot_name}_heartbeat.json")


def discover_bots() -> dict:
    """Line Bookie (directory bot) plus the sub-bots. name -> {path, heartbeat}."""
    out = {}
    for name, entry in _DIRECTORY_BOT_ENTRYPOINTS.items():
        p = os.path.join(BOTS_DIR, _DIRECTORY_BOT_DIRS.get(name, name), entry)
        if os.path.exists(p):
            out[name] = {"path": p, "heartbeat": _resolve_bot_heartbeat_path(name)}
    for name in SUB_BOTS:
        p = os.path.join(LAY.SUB_BOTS, f"{name}.py")
        if os.path.exists(p):
            out[name] = {"path": p, "heartbeat": _resolve_bot_heartbeat_path(name)}
    return out


def line_bookie_module_paths() -> list:
    out = []
    for pat in LINE_BOOKIE_DELTA_GLOBS:
        out += glob.glob(os.path.join(LB_DIR, *pat.split("\\")))
    return sorted(set(p for p in out if "__pycache__" not in p))


def _file_hash(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        h.update(fh.read())
    return h.hexdigest()


# ── 1 source delta ─────────────────────────────────────────────────────────────────────────────────────
def source_delta(state: dict) -> list:
    cur = {}
    for p in line_bookie_module_paths():
        try:
            cur[os.path.relpath(p, LB_DIR).replace("\\", "/")] = _file_hash(p)
        except OSError:
            pass
    prev = state.get("hashes")
    state["hashes"] = cur
    if prev is None:
        return []
    changed = sorted(k for k in cur if prev.get(k) != cur[k])
    added = sorted(k for k in cur if k not in prev)
    removed = sorted(k for k in prev if k not in cur)
    return [("changed", k) for k in changed if k not in added] + [("added", k) for k in added] + [("removed", k) for k in removed]


def write_source_delta_packet(rows: list):
    gate = [k for _, k in rows if k in GATE_FILES]
    body = ["# Line Bookie source changed", ""]
    body += [f"- {what}: bots/line bookie/{k}" + ("  (CONFIRMATION GATE FILE)" if k in GATE_FILES else "") for what, k in rows[:80]]
    body += ["", "Run the offline suite (python run_isolated_unittest_suite.py) and the gate tests before the next live session."]
    if gate:
        body += ["A gate file changed: check that PUBLIC_BUILD is still True and run tests/test_public_confirmation_gate.py."]
    return LAY.write_packet(BOT, "source_delta_line_bookie", "\n".join(body) + "\n", severity="high" if gate else "info",
                            kind="source_delta", dedupe_key=f"{BOT}:source_delta:{_short_ts()}",
                            summary=f"{len(rows)} Line Bookie file(s) changed" + (" incl. gate files" if gate else ""))


# ── 2 config drift ─────────────────────────────────────────────────────────────────────────────────────
def _cd_lb_defaults(path=None) -> dict:
    """AST literal of line_bookie.py TUNABLE_DEFAULTS (never imports Line Bookie)."""
    path = path or os.path.join(LB_DIR, "line_bookie.py")
    with open(path, "r", encoding="utf-8-sig") as f:
        tree = ast.parse(f.read())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "TUNABLE_DEFAULTS" for t in node.targets):
            return ast.literal_eval(node.value)
    return {}


def _cd_line_bookie(defaults: dict, config: dict) -> list:
    """Structural drift only: a code default never written to config, a null / wrong-typed config value, and the
    agent-execution switch differing from its code default. Plain value tuning is the point of tunables."""
    val = lambda x: x.get("value") if isinstance(x, dict) else x  # noqa: E731
    out = []
    for k, d in defaults.items():
        dv = val(d)
        if k not in config:
            out.append({"key": k, "kind": "missing_in_config", "code_default": dv, "config": None})
            continue
        cv = val(config[k])
        if dv is not None and cv is None:
            out.append({"key": k, "kind": "null_in_config", "code_default": dv, "config": cv})
        elif dv is not None and cv is not None and type(dv) is not type(cv) and not (
                isinstance(dv, (int, float)) and isinstance(cv, (int, float)) and not isinstance(cv, bool)):
            out.append({"key": k, "kind": "type_mismatch", "code_default": dv, "config": cv})
    if "agent_execution_enabled" in defaults and val(config.get("agent_execution_enabled")) is not val(defaults["agent_execution_enabled"]):
        out.append({"key": "agent_execution_enabled", "kind": "kill_switch_differs",
                    "code_default": val(defaults["agent_execution_enabled"]), "config": val(config.get("agent_execution_enabled"))})
    return out


def config_drift(state: dict) -> list:
    try:
        findings = _cd_line_bookie(_cd_lb_defaults(), load_json(LAY.LB_TUNABLES, {}) or {})
    except (OSError, SyntaxError, ValueError) as e:
        log_tune(f"config_drift: cannot read: {type(e).__name__}")
        return []
    sig = hashlib.sha256(json.dumps(findings, sort_keys=True, default=str).encode()).hexdigest()[:16]
    if sig == state.get("drift_sig"):
        return []
    state["drift_sig"] = sig
    return findings


def write_drift_packet(findings: list):
    sev = "high" if any(f["kind"] == "kill_switch_differs" for f in findings) else "medium"
    body = ["# Line Bookie config drift", "", "| key | kind | code default | config |", "|---|---|---|---|"]
    body += [f"| {f['key']} | {f['kind']} | {f['code_default']!r} | {f['config']!r} |" for f in findings[:60]]
    body += ["", "agent_execution_enabled differing is a note, not a bypass: every order still needs the owner's typed confirmation."]
    return LAY.write_packet(BOT, "config_drift_line_bookie", "\n".join(body) + "\n", severity=sev, kind="config_drift",
                            dedupe_key=f"{BOT}:config_drift:line_bookie", summary=f"{len(findings)} config drift finding(s)")


# ── 3 patch feed ───────────────────────────────────────────────────────────────────────────────────────
def _lb_section_lines(md: str, header: str) -> list:
    lines, on = [], False
    for ln in md.splitlines():
        if ln.startswith("## "):
            on = ln.strip().lower().startswith(header.lower())
            continue
        if on:
            t = ln.strip()
            if t and not t.startswith("(") and not t.startswith("|---"):
                lines.append(t)
    return lines


def build_line_bookie_patch_requests(state: dict) -> list:
    """Collect NEW post-game evidence since the last pass. Returns 0..2 request rows (requests, never code)."""
    seen_settle = set(state.get("settle_keys", []))
    seen_receipts = set(state.get("receipt_files", []))
    seen_notes = set(state.get("note_hashes", []))
    minutes_ev, coach_ev, general_ev = [], [], []

    # 1) settled games
    new_settles = []
    for r in _lb_jsonl(os.path.join(LB_DIR, "logs", "cadence.jsonl")):
        if r.get("step") == "settle" and str(r.get("status")) in ("sent", "done", "ok"):
            k = str(r.get("key") or "")
            if k and k not in seen_settle:
                seen_settle.add(k)
                new_settles.append(k)

    # 2) receipts with rejected / error
    ws = os.path.dirname(BOTS_DIR)
    bad = []
    for d in (os.path.join(LB_DIR, "comms", "relay"), os.path.join(LB_DIR, "comms", "done", "failed"),
              os.path.join(ws, "inbox_results", "failed")):
        try:
            names = [n for n in os.listdir(d) if n.startswith("receipt_") and n.endswith(".json")]
        except OSError:
            continue
        for n in names:
            if n in seen_receipts:
                continue
            seen_receipts.add(n)
            rc = load_json(os.path.join(d, n), {}) or {}
            st = str(rc.get("status") or "").lower()
            if st in ("rejected", "error"):
                why = str(rc.get("error") or rc.get("reason") or rc.get("why") or "")[:160]
                bad.append(f"{n}: {st} {why}")

    # 3) LEARNINGS.md hypotheses + projection adjustments
    notebook_roots = [os.path.join(LB_DIR, "basketball", "data", "teams"), os.path.join(LB_DIR, "soccer", "data"),
                      os.path.join(LB_DIR, "weather", "locations")]
    for root, _dirs, files in (item for base in notebook_roots for item in os.walk(base)):
        if "LEARNINGS.md" not in files:
            continue
        try:
            with open(os.path.join(root, "LEARNINGS.md"), encoding="utf-8", errors="ignore") as fh:
                md = fh.read()
        except OSError:
            continue
        team = os.path.relpath(root, LB_DIR)
        for sec in ("Hypotheses", "Projection adjustments vs sim", "Coach notes"):
            for ln in _lb_section_lines(md, "## " + sec):
                h = hashlib.sha256(f"{team}|{sec}|{ln}".encode("utf-8")).hexdigest()[:16]
                if h in seen_notes:
                    continue
                seen_notes.add(h)
                low = ln.lower()
                if sec == "Hypotheses" and not any(w in low for w in ("confirmed", "testing")):
                    continue
                if sec == "Projection adjustments vs sim" and "active n" in low:
                    continue
                item = f"[{team}] {sec}: {ln[:220]}"
                if sec == "Coach notes" or any(w in low for w in ("coach", "rotation", "timeout", "pace", "crunch", "sub ")):
                    coach_ev.append(item)
                elif any(w in low for w in ("min", "minutes", "rest", "b2b", "back-to-back", "load", "bench", "starter")):
                    minutes_ev.append(item)
                else:
                    general_ev.append(item)

    state["settle_keys"] = sorted(seen_settle)[-2000:]
    state["receipt_files"] = sorted(seen_receipts)[-5000:]
    state["note_hashes"] = sorted(seen_notes)[-20000:]

    rows = []
    ts = _short_ts()
    base = f"New settled games: {len(new_settles)} ({', '.join(new_settles[:8])}). Receipt rejects/errors: {len(bad)}."
    surf = LINE_BOOKIE_SURFACE
    if minutes_ev or (new_settles and general_ev):
        rows.append({
            "id": f"lb_feed_minutes_{ts}", "bot": "line_bookie", "priority": "medium",
            "requested_at": _now_iso(), "source": "code_tuner.line_bookie_patch_feed",
            "target": "sim_minutes_management", "resolved": False,
            "description": "Line Bookie sim: tune minutes management from post-game outcomes + team LEARNINGS",
            "reasoning": base + " Agent learnings flag minutes/rotation drift vs the sim box.",
            "data_backing": "\n".join((minutes_ev + general_ev)[:40]),
            "proposed_change": "Review + patch (agent authors, owner reviews): " + ", ".join(surf["sim_minutes"]),
            "tuner_suggestion": "Compare sim minutes vs the actual box. Fold confirmed hypotheses / active projection "
                                "adjustments into minutes priors; keep the sim deterministic per seed.",
        })
    if coach_ev:
        rows.append({
            "id": f"lb_feed_coach_{ts}", "bot": "line_bookie", "priority": "medium",
            "requested_at": _now_iso(), "source": "code_tuner.line_bookie_patch_feed",
            "target": "coach_logic", "resolved": False,
            "description": "Line Bookie coaches: revise coach logic with the data (rotation/minutes plans vs outcomes)",
            "reasoning": base + " Coaches have a plan but not the data; agent notes show where it broke.",
            "data_backing": "\n".join(coach_ev[:40]),
            "proposed_change": "Review + patch (agent authors, owner reviews): " + ", ".join(surf["coach_logic"]),
            "tuner_suggestion": "Feed per-team LEARNINGS (on/off pairings, rest, crunch usage) into coach briefs; "
                                "coach memory still only via autopsy.",
        })
    if bad and not rows:
        rows.append({
            "id": f"lb_feed_intake_{ts}", "bot": "line_bookie", "priority": "low",
            "requested_at": _now_iso(), "source": "code_tuner.line_bookie_patch_feed",
            "target": "order_intake", "resolved": False,
            "description": "Line Bookie order intake: receipts rejected/errored",
            "reasoning": base, "data_backing": "\n".join(bad[:40]),
            "proposed_change": "Review line_bookie.py order-intake / kalshi_client\\ / line_bookie.py combo_price section",
            "tuner_suggestion": "Check field mismatches vs AGENT_INTERFACE.md before touching code. Never loosen the "
                                "confirmation gate.",
        })
    elif bad:
        rows[0]["data_backing"] += "\n\nReceipt rejects/errors:\n" + "\n".join(bad[:20])
    return rows


def queue_patch_requests(rows: list):
    reqs = load_json(CODE_REQUESTS_FILE, [])
    if isinstance(reqs, dict):
        reqs = [reqs]
    reqs.extend(rows)
    save_json(CODE_REQUESTS_FILE, reqs[-500:])
    for r in rows:
        LAY.write_packet(BOT, r["id"], f"# Patch request: {r['description']}\n\n{r['reasoning']}\n\n## Evidence\n{r['data_backing']}\n\n"
                                       f"## Proposed\n{r['proposed_change']}\n\n{r['tuner_suggestion']}\n\n"
                                       "The tuner never writes code. Draft the patch, show the owner, run the tests.\n",
                         kind="patch_request", dedupe_key=f"{BOT}:{r['id']}", summary=r["description"])


# ── loop ───────────────────────────────────────────────────────────────────────────────────────────────
def run_pass(verbose=False):
    os.makedirs(TUNER_DIR, exist_ok=True)
    state = load_json(STATE_FILE, {}) or {}
    out = {}
    rows = source_delta(state)
    if rows:
        write_source_delta_packet(rows)
    out["source_delta"] = len(rows)
    drift = config_drift(state)
    if drift:
        write_drift_packet(drift)
    out["config_drift"] = len(drift)
    if LB_FEED_ENABLED:
        fstate = load_json(LB_FEED_STATE, {}) or {}
        reqs = build_line_bookie_patch_requests(fstate)
        fstate["last_pass"] = _now_iso()
        save_json(LB_FEED_STATE, fstate)
        if reqs:
            queue_patch_requests(reqs)
        out["patch_requests"] = len(reqs)
    state["last_pass"] = _now_iso()
    save_json(STATE_FILE, state)
    LAY.beat(BOT, interval_s=INTERVAL_S, bots=sorted(discover_bots()))
    log_tune("pass: " + ", ".join(f"{k}={v}" for k, v in out.items()))
    if verbose:
        print(json.dumps(out, indent=1))
    return out


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--help" in argv or "-h" in argv:
        print(__doc__)
        return 0
    if "--once" in argv:
        run_pass(verbose=True)
        return 0
    log_tune(f"online: observer only, every {INTERVAL_S}s (never edits or deploys code)")
    while True:
        try:
            run_pass()
        except Exception as e:
            log_tune(f"pass error: {type(e).__name__}: {e}")
        time.sleep(INTERVAL_S)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:      # the supervisor stops us with Ctrl+C / SIGINT
        LAY.log(BOT, "stopped")
        sys.exit(0)
