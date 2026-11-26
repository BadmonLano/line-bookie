r"""card_store.py - where Line Bookie card PNGs are saved (2026-11-12, owner: "somewhere in logs").

  logs\cards\<YYYYMMDD>\<AWAY>_at_<HOME>\<kind>_<HHMMSS>.png     (timestamped; reruns never overwrite)
  logs\cards.jsonl                                               one line per save: at, game, kind, path, packet_time

kind: raw_sim | coached_game | proposal_sheet | receipt_sheet. <YYYYMMDD> is the game's slate date.
Roots (first set wins): LB_CARDS_ROOT, LB_ROOT, BB_PACKETS\_logs_root (test sandboxes), else the bot folder.
"""
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

def _now():
    return datetime.now().astimezone()   # box clock is America/New_York
BOT = Path(__file__).resolve().parents[2]


def root():
    for k in ("LB_CARDS_ROOT", "LB_ROOT"):
        if os.environ.get(k):
            return Path(os.environ[k])
    if os.environ.get("BB_PACKETS"):
        return Path(os.environ["BB_PACKETS"]) / "_logs_root"
    return BOT


def _clean(s):
    return re.sub(r"[^A-Za-z0-9]+", "", str(s or "")).upper() or "X"


def _day(date):
    s = re.sub(r"[^0-9]", "", str(date or ""))[:8]
    return s if len(s) == 8 else _now().strftime("%Y%m%d")


def card_path(away, home, kind, date=None, now=None):
    now = now or _now()
    d = root() / "logs" / "cards" / _day(date) / f"{_clean(away)}_at_{_clean(home)}"
    d.mkdir(parents=True, exist_ok=True)
    base = f"{kind}_{now.strftime('%H%M%S')}"
    p, i = d / f"{base}.png", 2
    while p.exists():
        p, i = d / f"{base}_{i}.png", i + 1
    return p


def record(path, away, home, kind, packet_time=None, **extra):
    """Append one logs\\cards.jsonl line. Never raises."""
    try:
        f = root() / "logs" / "cards.jsonl"
        f.parent.mkdir(parents=True, exist_ok=True)
        row = {"at": _now().isoformat(timespec="seconds"), "game": f"{_clean(away)}_at_{_clean(home)}",
               "kind": kind, "path": str(path), "packet_time": packet_time}
        row.update({k: v for k, v in extra.items() if v is not None})
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, default=str) + "\n")
        return row
    except Exception:                                # noqa: BLE001
        return None

