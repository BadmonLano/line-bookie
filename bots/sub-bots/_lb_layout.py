"""_lb_layout.py - shared paths and helpers for the Line Bookie sub-bots (public build).

Every sub-bot imports this, so they all agree on where things live:

  <root>/                  repo root (WORKSPACE_DIR in the environment or bots/.env wins)
  <root>/bots/line bookie  the bookie (LB_ROOT overrides)
  <root>/bots/bot_logs     the shared bus Line Bookie already writes (acks, anomalies) + sub-bot logs and heartbeats
  <root>/inbox             packets for your SI agent ("<sub-bot> - <subject>_<stamp>.md")
  <root>/owner_inbox       notes for the owner

The sub-bots OBSERVE, CLEAN and REPORT. None of them imports kalshi_client, holds a Kalshi key, writes a
ticket or touches comms/orders or comms/pending. Every order still needs the user's typed confirmation.
"""
import json
import os
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

EST = ZoneInfo("America/New_York")
SUB_BOTS = os.path.dirname(os.path.abspath(__file__))
BOTS_DIR = os.path.dirname(SUB_BOTS)


def _env_file_value(key, root):
    for f in (os.path.join(root, "bots", ".env"), os.path.join(root, ".env")):
        try:
            with open(f, encoding="utf-8-sig") as fh:
                for ln in fh:
                    if ln.strip().startswith(key + "="):
                        v = ln.split("=", 1)[1].strip().strip('"').strip("'")
                        if v:
                            return v
        except OSError:
            pass
    return ""


def _resolve_root():
    env = (os.environ.get("WORKSPACE_DIR") or "").strip()
    if env:
        return os.path.abspath(os.path.expanduser(env))
    root = os.path.dirname(BOTS_DIR)
    v = _env_file_value("WORKSPACE_DIR", root)
    return os.path.abspath(os.path.expanduser(v)) if v else root


ROOT = _resolve_root()
BOTS = os.path.join(ROOT, "bots")
LB_DIR = os.path.abspath(os.environ.get("LB_ROOT") or os.path.join(BOTS, "line bookie"))
BOT_LOGS = os.path.join(BOTS, "bot_logs")
JSON_RELAY = os.path.join(BOTS, "json_relay")
INBOX = os.path.join(ROOT, "inbox")
OWNER_INBOX = os.path.join(ROOT, "owner_inbox")
SKILLS = os.path.join(ROOT, "skills")
ARCHIVE = os.path.join(ROOT, "archive")

LB_HEARTBEAT = os.path.join(LB_DIR, "logs", "line_bookie_heartbeat.json")
LB_AGENT_EXEC = os.path.join(LB_DIR, "logs", "kalshi", "agent_exec.jsonl")
LB_TUNABLES = os.path.join(LB_DIR, "config", "bookie_tunables.json")
LB_PENDING = os.path.join(LB_DIR, "comms", "pending")


def env(key, default=""):
    """Environment first, then bots/.env. A blank value counts as unset. Values are never printed."""
    v = os.environ.get(key)
    if v is not None and str(v).strip():
        return str(v).strip()
    return _env_file_value(key, ROOT) or default


def now_iso():
    return datetime.now(EST).isoformat(timespec="seconds")


def stamp():
    return datetime.now(EST).strftime("%Y%m%d_%H%M%S")


def load_json(path, default=None):
    try:
        with open(path, encoding="utf-8-sig") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, default=str)
    os.replace(tmp, path)


def read_jsonl(path, max_bytes=2_000_000):
    out = []
    try:
        size = os.path.getsize(path)
        with open(path, encoding="utf-8", errors="ignore") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
                fh.readline()
            for ln in fh:
                ln = ln.strip()
                if ln:
                    try:
                        out.append(json.loads(ln))
                    except ValueError:
                        pass
    except OSError:
        pass
    return out


def tunable(key, default=None):
    t = load_json(LB_TUNABLES, {}) or {}
    v = t.get(key, default)
    return v.get("value", default) if isinstance(v, dict) else v


def log(bot, msg):
    line = f"{datetime.now(EST):%Y-%m-%d %H:%M:%S} [{bot}] {msg}"
    print(line, flush=True)
    try:
        os.makedirs(BOT_LOGS, exist_ok=True)
        with open(os.path.join(BOT_LOGS, f"{bot}.log"), "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def beat(bot, **extra):
    """Atomic heartbeat bots/bot_logs/<bot>_heartbeat.json."""
    save_json(os.path.join(BOT_LOGS, f"{bot}_heartbeat.json"),
              dict(extra, bot=bot, ts=now_iso(), epoch=int(time.time()), pid=os.getpid()))


def write_packet(bot, subject, body, severity="info", kind="report", dedupe_key="", folder=None, summary=""):
    """One markdown packet for the agent, with the shared envelope front-matter. Returns its path."""
    folder = folder or INBOX
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"{bot} - {subject}_{stamp()}.md")
    head = ["---", f"kind: {kind}", f"severity: {severity}", f"dedupe_key: {dedupe_key or bot + ':' + subject}",
            f"source_skill: {bot}", f"summary: {summary or subject}", "auto_resume: false", f"ts: {now_iso()}", "---", ""]
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write("\n".join(head) + body.rstrip() + "\n")
    os.replace(tmp, path)
    return path


def notify(text):
    """Optional one-line Telegram ping (TELEGRAM_TOKEN + TELEGRAM_CHAT_ID in bots/.env). Blank = off. Never raises."""
    tok, chat = env("TELEGRAM_TOKEN"), env("TELEGRAM_CHAT_ID")
    if not (tok and chat) or env("SUB_BOTS_TELEGRAM", "on").lower() == "off":
        return False
    try:
        import httpx
        httpx.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                   data={"chat_id": chat, "text": text[:3500]}, timeout=10)
        return True
    except Exception:
        return False


def utc_now():
    return datetime.now(timezone.utc)
