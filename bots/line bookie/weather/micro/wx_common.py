#!/usr/bin/env python3
r"""wx_common.py - shared helpers for the Line Bookie weather sector.
Paths are relative to weather\ (this file lives in weather\micro\). Free public sources only, no keys."""
import gzip, json, math, sqlite3, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

WX = Path(__file__).resolve().parent.parent
DATA, CACHE, LOGS, DIAG, CONFIG = WX / "data", WX / "cache", WX / "logs", WX / "diag", WX / "config"
for _d in (DATA, CACHE, LOGS, DIAG, CONFIG, LOGS / "autopsy", LOGS / "market"):
    _d.mkdir(exist_ok=True)
DB_PATH = CACHE / "wx.sqlite"
ENS_DB_PATH = CACHE / "wx_ens.sqlite"
STATIONS_PATH = DATA / "stations.json"
UA = {"User-Agent": "LineBookie-weather/1.0 (research; contact via github)"}
KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
UTC = timezone.utc


def log(msg, name="weather"):
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOGS / f"{name}.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def _backoff(i, pause, e=None, cap=120.0):
    """2026-10-27: exponential backoff with full jitter; honors Retry-After (seconds or HTTP date) on 429/503."""
    import random
    base = pause * (2 ** i) * (4 if getattr(e, "code", None) == 429 else 1)
    ra = None
    try:
        h = e.headers.get("Retry-After") if e is not None and getattr(e, "headers", None) else None
        if h:
            try:
                ra = float(h)
            except ValueError:
                from email.utils import parsedate_to_datetime
                ra = (parsedate_to_datetime(h) - datetime.now(timezone.utc)).total_seconds()
    except Exception:
        ra = None
    wait = min(cap, base) * (0.5 + random.random() * 0.5)
    if ra is not None and ra > 0:
        wait = max(wait, min(ra, 300.0)) + random.random()
    return wait


def get_json(url, params=None, tries=4, timeout=60, pause=1.5):
    if params:
        url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params, safe=",:")
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (400, 404):
                try:
                    return {"_error": e.code, "_body": e.read().decode("utf-8", "ignore")[:300]}
                except Exception:
                    return {"_error": e.code}
            if i < tries - 1:
                time.sleep(_backoff(i, pause, e))
        except Exception as e:
            last = e
            time.sleep(pause * (2 ** i))
    raise RuntimeError(f"GET failed after {tries}: {url[:120]} :: {last}")


def get_text(url, params=None, tries=4, timeout=120):
    if params:
        url = url + "?" + urllib.parse.urlencode(params, doseq=True)
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
                return r.read().decode("utf-8", "ignore")
        except Exception:
            time.sleep(2 * (2 ** i))
    raise RuntimeError(f"GET text failed: {url[:120]}")


def db(path=DB_PATH):
    c = sqlite3.connect(path, timeout=60)
    c.execute("PRAGMA journal_mode=WAL")
    return c


def stations():
    return json.loads(STATIONS_PATH.read_text(encoding="utf-8"))


def series_map():
    """series ticker -> (station code, kind 'high'|'low')"""
    out = {}
    for code, s in stations()["stations"].items():
        for t in s.get("series_high", []):
            out[t] = (code, "high")
        for t in s.get("series_low", []):
            out[t] = (code, "low")
    return out


def lst_offset_hours(tz):
    """Local STANDARD time offset (no DST) - Kalshi/NWS CLI climate day runs midnight-midnight LST."""
    return ZoneInfo(tz).utcoffset(datetime(2025, 1, 15)).total_seconds() / 3600.0


def lst_day_window_utc(day, tz):
    """[start, end) UTC of the LST climate day for a date (datetime.date)."""
    off = lst_offset_hours(tz)
    start = datetime(day.year, day.month, day.day, tzinfo=UTC) - timedelta(hours=off)
    return start, start + timedelta(hours=24)


def local_to_utc(day, hour, tz):
    """Wall-clock local time (DST-aware) on a date -> UTC datetime."""
    return datetime(day.year, day.month, day.day, hour, tzinfo=ZoneInfo(tz)).astimezone(UTC)


def norm_cdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def gz(obj):
    return gzip.compress(json.dumps(obj, separators=(",", ":")).encode())


def ungz(b):
    return json.loads(gzip.decompress(b).decode())


def kalshi_fee(p, coef=0.07):
    """Kalshi per-contract fee (taker 0.07, maker ~0.0175 on fee-bearing series), rounded up to the cent."""
    return math.ceil(coef * p * (1 - p) * 100 - 1e-9) / 100.0
