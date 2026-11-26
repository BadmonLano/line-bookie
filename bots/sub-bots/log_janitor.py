"""log_janitor.py - Line Bookie log retention (public build).

Keeps logs from growing forever without ever touching the betting record. Runs once a day (default 04:30 ET,
JANITOR_RUN_AT) or on demand. Every action is logged to bots/bot_logs/log_janitor.log.

  - trims Line Bookie text logs and noisy jsonl logs to their last N lines (the cut lines are appended to
    <root>/archive/logs/<name>.<YYYYMM>, never thrown away)
  - prunes cache folders (verify 30 d, odds_api 30 d, context_cache 14 d, bet_cards 45 d, cards/<day> 45 d)
  - rotates comms/done, comms/relay and comms/_archive files older than 14 d into ONE dated zip under
    <root>/archive/line_bookie_comms, verifies the zip (CRC + every member present), and only then deletes
    the originals. Autopsy packets stay live.
  - trims the sub-bots' own logs in bots/bot_logs

NEVER touched: the ledgers in LB_PROTECTED_FILES (agent tickets, orders, fills, grades, intake ids, ...) and
comms/inbox, comms/orders, comms/pending, comms/cards, comms/teach, state, weather, history.

  python bots/sub-bots/log_janitor.py              daily loop
  python bots/sub-bots/log_janitor.py --once       one run now
  python bots/sub-bots/log_janitor.py --dry-run    print what would change, change nothing
"""
import os
import shutil
import sys
import time
import zipfile
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _lb_layout as LAY  # noqa: E402

BOT = "log_janitor"
EST = LAY.EST
_LB_DIR = LAY.LB_DIR
_ARCHIVE = LAY.ARCHIVE
RUN_AT = LAY.env("JANITOR_RUN_AT", "04:30") or "04:30"
COMMS_DAYS = int(LAY.env("JANITOR_COMMS_DAYS", "14") or 14)
DRY = False

LB_PROTECTED_FILES = frozenset([
    "agent_tickets.jsonl", "cadence.jsonl", "cadence_ledger.jsonl", "chair_decisions.jsonl",
    "pass_grades.jsonl", "parlay_ledger.jsonl", "parlay_graded.jsonl", "cards.jsonl",
    "bet_reasons.jsonl", "intake_ids.jsonl", "agent_exec.jsonl", "order_attempts.json",
    "orders.jsonl", "transfers.jsonl", "combos.jsonl", "order_echo.jsonl", "balance_cache.json",
    "line_bookie_heartbeat.json", "cadence.lock", "cadence.stop", "line_bookie_meeting_state.json",
    "lb_config.json", "config.json", "tunables.json", "bookie_tunables.json", "confirm_grants.jsonl",
])
LB_PROTECTED_DIRS = ("/logs/kalshi/claims", "/comms/inbox", "/comms/orders", "/comms/pending", "/comms/cards",
                     "/comms/teach", "/state", "/weather", "/history", "/config", "/kalshi_client", "/.git")


def log(msg):
    LAY.log(BOT, ("[dry-run] " if DRY else "") + msg)


def is_protected(path):
    """Line Bookie ledgers / state: never trimmed, pruned or rotated."""
    p = os.path.abspath(path).replace("\\", "/")
    if os.path.basename(p) in LB_PROTECTED_FILES:
        return True
    lb = os.path.abspath(_LB_DIR).replace("\\", "/")
    if p.lower().startswith(lb.lower() + "/"):
        rel = p[len(lb):].lower()
        return any(rel.startswith(d) for d in LB_PROTECTED_DIRS)
    return False


def _archive_path(name):
    d = os.path.join(_ARCHIVE, "logs")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, f"{name}.{datetime.now(EST):%Y%m}")


def trim_lines(path, keep_lines):
    if not os.path.exists(path):
        return 0
    if is_protected(path):
        log(f"{os.path.basename(path)}: protected ledger, never trimmed")
        return 0
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = f.readlines()
    cut = len(lines) - keep_lines
    if cut <= 0:
        return 0
    if DRY:
        log(f"{os.path.basename(path)}: would trim {cut} of {len(lines)} lines")
        return cut
    with open(_archive_path(os.path.basename(path)), "a", encoding="utf-8") as f:
        f.writelines(lines[:cut])
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.writelines(lines[cut:])
    os.replace(tmp, path)
    log(f"{os.path.basename(path)}: {len(lines)} -> {keep_lines} lines (archived {cut})")
    return cut


def prune_old_files(dirpath, days_old, label=None):
    if not os.path.isdir(dirpath) or is_protected(dirpath + "/x"):
        return 0
    cutoff = time.time() - days_old * 86400
    n = 0
    for fn in os.listdir(dirpath):
        fp = os.path.join(dirpath, fn)
        if os.path.isfile(fp) and not is_protected(fp) and os.path.getmtime(fp) < cutoff:
            n += 1
            if not DRY:
                os.remove(fp)
    if n:
        log(f"{label or dirpath}: {'would remove' if DRY else 'removed'} {n} files older than {days_old}d")
    return n


def lb_comms_rotate(days=COMMS_DAYS, dest_dir=None, dry_run=None):
    """comms/done, comms/relay and comms/_archive files older than `days` go into ONE verified zip; originals are
    deleted only after the zip checks out. Autopsy packets stay live. Returns a summary dict."""
    dry_run = DRY if dry_run is None else dry_run
    comms = os.path.join(_LB_DIR, "comms")
    out = {"files": 0, "bytes": 0, "zip": None, "deleted": 0, "skipped_autopsy": 0}
    if not os.path.isdir(comms):
        return out
    cutoff = time.time() - days * 86400
    picks = []
    for top in ("done", "relay", "_archive"):
        for dp, _dn, fns in os.walk(os.path.join(comms, top)):
            for fn in fns:
                fp = os.path.join(dp, fn)
                try:
                    if os.path.getmtime(fp) >= cutoff:
                        continue
                except OSError:
                    continue
                if fn.startswith("."):          # .gitkeep and friends keep the folders
                    continue
                if "autopsy" in fn.lower():
                    out["skipped_autopsy"] += 1
                    continue
                if not is_protected(fp):
                    picks.append(fp)
    out["files"] = len(picks)
    out["bytes"] = sum(os.path.getsize(p) for p in picks if os.path.exists(p))
    if not picks or dry_run:
        if picks:
            log(f"lb_comms_rotate: would zip {len(picks)} files older than {days}d")
        return out
    dest_dir = dest_dir or os.path.join(_ARCHIVE, "line_bookie_comms")
    os.makedirs(dest_dir, exist_ok=True)
    zp = os.path.join(dest_dir, f"lb_comms_older{days}d_{datetime.now(EST):%Y%m%d_%H%M%S}.zip")
    with zipfile.ZipFile(zp, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for p in picks:
            z.write(p, arcname=os.path.relpath(p, comms))
    with zipfile.ZipFile(zp) as z:
        bad = z.testzip()
        names = {n.replace("\\", "/") for n in z.namelist()}
    want = {os.path.relpath(p, comms).replace("\\", "/") for p in picks}
    out["zip"] = zp
    if bad is not None or not want <= names:
        log(f"lb_comms_rotate: zip verify FAILED ({bad!r}); originals kept: {zp}")
        return out
    for p in picks:
        try:
            os.remove(p)
            out["deleted"] += 1
        except OSError as e:
            log(f"lb_comms_rotate: could not delete {os.path.basename(p)}: {e}")
    for top in ("done", "relay", "_archive"):
        root = os.path.join(comms, top)
        for dp, _dn, _fn in sorted(os.walk(root), key=lambda w: -len(w[0])):
            if dp != root and not os.listdir(dp):
                try:
                    os.rmdir(dp)
                except OSError:
                    pass
    log(f"lb_comms_rotate: {out['deleted']} files ({out['bytes'] / 1e6:.1f} MB) older than {days}d -> {os.path.basename(zp)}")
    return out


def lb_retention():
    L = os.path.join(_LB_DIR, "logs")
    if os.path.isdir(L):
        for name, keep in (("bookie.log", 5000), ("autoreload.log", 2000), ("line_bookie.log", 2000),
                           (os.path.join("kalshi", "client.log"), 3000), ("tg_notify.jsonl", 3000),
                           ("warmup_refresh.jsonl", 3000), (os.path.join("kalshi", "packet_coverage.jsonl"), 5000),
                           ("sim_run_times.jsonl", 3000)):
            trim_lines(os.path.join(L, name), keep)
        for sub, days in (("verify", 30), ("odds_api", 30), ("context_cache", 14), ("bet_cards", 45)):
            prune_old_files(os.path.join(L, sub), days, label=f"line bookie {sub}")
        cards = os.path.join(L, "cards")
        if os.path.isdir(cards):
            cutoff = time.time() - 45 * 86400
            for day in os.listdir(cards):
                dp = os.path.join(cards, day)
                if os.path.isdir(dp) and os.path.getmtime(dp) < cutoff:
                    if not DRY:
                        shutil.rmtree(dp, ignore_errors=True)
                    log(f"line bookie cards/{day}: {'would remove' if DRY else 'removed'} (older than 45d)")
    lb_comms_rotate()


def sub_bot_retention():
    if not os.path.isdir(LAY.BOT_LOGS):
        return
    for fn in os.listdir(LAY.BOT_LOGS):
        if fn.endswith(".log"):
            trim_lines(os.path.join(LAY.BOT_LOGS, fn), 3000)
    for fn in ("agent_acks.jsonl", "agent_anomalies.jsonl"):
        trim_lines(os.path.join(LAY.BOT_LOGS, fn), 20000)
    for d in (os.path.join(LAY.ROOT, "inbox_results", "done"), os.path.join(LAY.ROOT, "inbox_results", "failed")):
        prune_old_files(d, 30)


def run_once():
    for step in (lb_retention, sub_bot_retention):
        try:
            step()
        except Exception as e:
            log(f"{step.__name__} error: {type(e).__name__}: {e}")
    if not DRY:
        LAY.beat(BOT, run_at=RUN_AT)


def main(argv=None):
    global DRY
    argv = sys.argv[1:] if argv is None else argv
    if "--help" in argv or "-h" in argv:
        print(__doc__)
        return 0
    DRY = "--dry-run" in argv
    if DRY or "--once" in argv:
        run_once()
        return 0
    log(f"online: daily retention at {RUN_AT} ET; ledgers protected")
    last_day = None
    while True:
        now = datetime.now(EST)
        if now.strftime("%H:%M") >= RUN_AT and last_day != now.date():
            run_once()
            last_day = now.date()
        LAY.beat(BOT, run_at=RUN_AT, last_run=str(last_day))
        time.sleep(60)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:      # the supervisor stops us with Ctrl+C / SIGINT
        LAY.log(BOT, "stopped")
        sys.exit(0)
