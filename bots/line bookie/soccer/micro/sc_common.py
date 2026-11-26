# -*- coding: utf-8 -*-
r"""
sc_common.py - shared plumbing for the soccer sector (2026-10-17).

Paths, the league table, ET time, throttled ESPN/Understat HTTP, atomic JSON io, the
soccer config file and the .env key lookup (values never printed). Everything in the soccer
sector imports this; nothing here touches basketball\.

Layout (all under line bookie\soccer\):
  data\<league>\<club>\team.json + players\   squads, injuries, fixtures (soccer_sim.py)
  data\_shared\*.json                        priors (Understat), match stats (ESPN), cups,
                                             rules alert  (flat files only, so club counts stay right)
  config\  tunables.json targets.json settings.json recommended\
  logs\ packets\ diag\ cache\ _archive\
"""
import gzip
import json
import os
import re
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent                 # soccer\micro
BASE = HERE.parent                                      # soccer
LB = BASE.parent                                        # line bookie
DATA = Path(os.environ.get("SC_DATA") or (BASE / "data"))
SHARED = DATA / "_shared"
CONFIG = Path(os.environ.get("SC_CONFIG") or (BASE / "config"))
LOGS = Path(os.environ.get("SC_LOGS") or (BASE / "logs"))
PACKETS = Path(os.environ.get("SC_PACKETS") or (BASE / "packets"))
DIAG = BASE / "diag"
ARCHIVE = BASE / "_archive"
ASSETS = LB / "assets"
LOGO = ASSETS / "line_bookie_logo.png"

# key, ESPN slug, Understat name, label, short, season start month (Europe Aug, MLS Feb)
LEAGUES = {
    "epl":        {"espn": "eng.1", "us": "EPL",        "label": "Premier League", "short": "EPL", "start": 8, "teams": 20},
    "la_liga":    {"espn": "esp.1", "us": "La_liga",    "label": "La Liga",        "short": "LALIGA", "start": 8, "teams": 20},
    "bundesliga": {"espn": "ger.1", "us": "Bundesliga", "label": "Bundesliga",     "short": "BUNDESLIGA", "start": 8, "teams": 18},
    "ligue_1":    {"espn": "fra.1", "us": "Ligue_1",    "label": "Ligue 1",        "short": "LIGUE 1", "start": 8, "teams": 18},
    "serie_a":    {"espn": "ita.1", "us": "Serie_A",    "label": "Serie A",        "short": "SERIE A", "start": 8, "teams": 20},
    "mls":        {"espn": "usa.1", "us": None,         "label": "MLS",            "short": "MLS", "start": 2, "teams": 30},
}
LEAGUE_ORDER = ["epl", "la_liga", "bundesliga", "ligue_1", "serie_a", "mls"]
# Understat leagues used to find last-season numbers for players who moved leagues
US_EXTRA = ["RFPL"]

# cups / continental comps fetched for fixtures (ESPN slug -> label, knockout?)
CUPS = {
    "uefa.champions": ("Champions League", True), "uefa.europa": ("Europa League", True),
    "uefa.europa.conf": ("Conference League", True), "eng.fa": ("FA Cup", True),
    "eng.league_cup": ("Carabao Cup", True), "esp.copa_del_rey": ("Copa del Rey", True),
    "ger.dfb_pokal": ("DFB-Pokal", True), "fra.coupe_de_france": ("Coupe de France", True),
    "ita.coppa_italia": ("Coppa Italia", True), "usa.open": ("US Open Cup", True),
}   # Phase 4c: Liga MX / Leagues Cup / Concacaf Champions Cup / MLS Cup skipped (MLS league games stay)

ET = timezone(timedelta(hours=-4))
try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/New_York")
except Exception:                                       # noqa: BLE001
    pass

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) LineBookieSoccer/1.0"
_lock = threading.Lock()
_last = [0.0]


def now_et():
    return datetime.now(ET)


def stamp():
    return now_et().strftime("%Y%m%d_%H%M%S")


def to_et(iso):
    """'2026-10-18T14:00Z' -> aware ET datetime (None if unparsable)."""
    try:
        s = str(iso).replace("Z", "+00:00")
        if len(s) == 22 and s[16] == "+":               # 2026-10-18T14:00+00:00
            s = s[:16] + ":00" + s[16:]
        return datetime.fromisoformat(s).astimezone(ET)
    except Exception:                                   # noqa: BLE001
        return None


def season_label(league, d=None):
    """Season label for a date: Europe '2026-27', MLS '2026'."""
    d = d or now_et()
    if league == "mls":
        return str(d.year)
    y = d.year if d.month >= 7 else d.year - 1
    return f"{y}-{str(y + 1)[2:]}"


def us_year(league, d=None):
    """Understat season year (2025 = 2025-26)."""
    d = d or now_et()
    return d.year if d.month >= 7 else d.year - 1


def http(url, headers=None, timeout=25, throttle=0.35, retries=2):
    """GET -> bytes (gzip handled). Raises on final failure."""
    h = {"User-Agent": UA, "Accept": "application/json,text/plain,*/*", "Accept-Encoding": "gzip"}
    h.update(headers or {})
    err = None
    for i in range(retries + 1):
        with _lock:
            wait = throttle - (time.time() - _last[0])
            if wait > 0:
                time.sleep(wait)
            _last[0] = time.time()
        try:
            req = urllib.request.Request(url, headers=h)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                b = r.read()
                if r.headers.get("Content-Encoding") == "gzip" or b[:2] == b"\x1f\x8b":
                    b = gzip.decompress(b)
                return b
        except urllib.error.HTTPError as e:
            err = e
            if e.code in (400, 401, 403, 404):
                break
        except Exception as e:                          # noqa: BLE001
            err = e
        time.sleep(1.0 + i)
    raise err


def get_json(url, headers=None, **kw):
    return json.loads(http(url, headers, **kw).decode("utf-8", "replace"))


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:                                   # noqa: BLE001
        return default


def write_json(path, obj, indent=1):
    """Atomic write (tmp + os.replace)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(obj, indent=indent, ensure_ascii=False, default=str), encoding="utf-8")
    os.replace(tmp, path)
    return path


def append_jsonl(path, row):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")


def read_jsonl(path):
    out = []
    try:
        for ln in Path(path).read_text(encoding="utf-8").splitlines():
            ln = ln.strip()
            if ln:
                try:
                    out.append(json.loads(ln))
                except ValueError:
                    pass
    except OSError:
        pass
    return out


def log(msg, name="soccer.log"):
    try:
        LOGS.mkdir(parents=True, exist_ok=True)
        with (LOGS / name).open("a", encoding="utf-8") as fh:
            fh.write(f"[{now_et().strftime('%Y-%m-%d %H:%M:%S')} ET] {msg}\n")
    except OSError:
        pass


_TR = str.maketrans({"ø": "o", "Ø": "O", "æ": "ae", "Æ": "AE", "ß": "ss", "ł": "l", "Ł": "L", "đ": "d",
                    "Đ": "D", "ı": "i", "œ": "oe", "þ": "th", "ð": "d"})


def norm(s):
    """Accent/punctuation-free lowercase key for name matching."""
    s = unicodedata.normalize("NFKD", str(s or "").translate(_TR)).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def archive(path, why="replaced"):
    """Never delete: move a file into soccer\\_archive\\<stamp>_<name>."""
    path = Path(path)
    if not path.exists():
        return None
    ARCHIVE.mkdir(parents=True, exist_ok=True)
    dst = ARCHIVE / f"{stamp()}_{why}_{path.name}"
    os.replace(path, dst)
    return dst


# ── settings (followed clubs, coach sides, auto runs, provider) ──────────────────────────
SETTINGS_FILE = CONFIG / "settings.json"
DEFAULT_SETTINGS = {
    "followed": ["all"],                 # "all" or ["epl/arsenal", "mls/inter_miami", ...]
    "shadow_all": True,                  # shadow-sim every fixture of the followed leagues
    "auto_runs": False,                  # updater may run a coached match unattended
    "coach_provider": {"away": "grok", "home": "gork"},
    "sims": 1000,
    "coach_sims": 600,
    # Phase 4c: third-party data switches. Public drops must ship with understat false (ESPN-only /
    # permitted sources); the owner's live setup sets it true in config\settings.json.
    "data_sources": {"understat": False, "clubelo": False},
}


def settings():
    s = dict(DEFAULT_SETTINGS)
    s.update(read_json(SETTINGS_FILE, {}) or {})
    return s


def save_settings(s):
    write_json(SETTINGS_FILE, s)


def source_on(name):
    """data_sources switch (config/settings.json -> data_sources.<name>), default off."""
    return bool((settings().get("data_sources") or {}).get(name, False))


def apply_source_switches():
    """Understat off -> every league runs the ESPN-only path (shots/SOT xG proxy, ESPN player stats)."""
    global US_EXTRA
    if not source_on("understat"):
        for v in LEAGUES.values():
            v["us"] = None
        US_EXTRA = []


def is_followed(league, club, s=None):
    f = (s or settings()).get("followed") or ["all"]
    return "all" in f or f"{league}/{club}" in f or f"{league}/*" in f


# ── .env lookup (names only ever logged, never values) ───────────────────────────────────
def env_key(*names):
    for n in names:
        v = os.environ.get(n)
        if v:
            return v
    for p in (LB / ".env", LB.parent / ".env", LB.parent.parent / ".env"):
        try:
            for ln in p.read_text(encoding="utf-8").splitlines():
                ln = ln.strip()
                if not ln or ln.startswith("#") or "=" not in ln:
                    continue
                k, v = ln.split("=", 1)
                if k.strip().replace("export ", "") in names and v.strip().strip('"').strip("'"):
                    return v.strip().strip('"').strip("'")
        except OSError:
            continue
    return None


def leagues_present():
    return [lg for lg in LEAGUE_ORDER if (DATA / lg).is_dir()]


# Phase 4c light tiers: European-comp clubs outside the six leagues, and on-demand cup minnows
LIGHT = {"europe": "European competitions (light)", "cups": "Domestic cup clubs (quick rating)"}
for _k, _lab in LIGHT.items():          # pseudo leagues: no ESPN league feed, EPL-frame ratings, EPL tunables
    LEAGUES.setdefault(_k, {"espn": None, "us": None, "label": _lab, "short": "EUROPE" if _k == "europe" else "CUPS",
                            "start": 7, "teams": 0, "light": True})


def is_light(league):
    return bool((LEAGUES.get(league) or {}).get("light"))


def club_leagues():
    """Full leagues present + light tiers present (team selector, fixture mapping)."""
    return leagues_present() + [k for k in LIGHT if (DATA / k).is_dir()]


# ── Phase 4d: unique short codes across every club (all tiers) ─────────────────────────────
ABBR_OVERRIDE = {   # ESPN codes that clash or mislead (Bayern 'MUN', Man United 'MAN'), and resolved collisions
    "bayern_munich": "BAY", "man_utd": "MUN", "man_city": "MCI", "brest": "BST", "celtic": "CLI", "levski_sofia": "LVS",
    "sc_paderborn_07": "PAD", "monza": "MNZ", "paris_fc": "PFC", "toronto_fc": "TFC", "torreense": "TRR",
    "slovan_bratislava": "SBR", "1_fc_nurnberg": "NUR",
}
_ABBR = {"key": None, "map": {}}


def abbr_map():
    """(league, club) -> unique 3-letter code. ESPN code unless overridden; any remaining clash is resolved
    in tier order (full leagues keep theirs) with a code built from the club name. Cached by club-dir set."""
    rows = [(lg, c) for lg in club_leagues() for c in clubs(lg)]
    key = tuple(rows)
    if _ABBR["key"] == key:
        return _ABBR["map"]
    out, used = {}, set()
    for lg, c in rows:
        tj = read_json(DATA / lg / c / "team.json", {}) or {}
        code = (ABBR_OVERRIDE.get(c) or tj.get("abbrev") or c[:3]).upper()
        if code in used:
            name = re.sub(r"[^A-Z ]", "", norm(tj.get("display_name") or c).upper())
            words = [w for w in name.split() if w not in ("FC", "AFC", "SC", "AC", "AS", "CF", "SV", "VFL", "VFB", "TSG", "CLUB", "DE", "THE", "FK", "SK", "NK")] or [c.upper()]
            cands = [words[0][:3], words[0][0] + (words[1][:2] if len(words) > 1 else words[0][2:4]),
                     words[0][0] + "".join(ch for ch in words[0][1:] if ch not in "AEIOU")[:2],
                     (words[-1][:3] if len(words) > 1 else words[0][::2][:3])]
            cands += [words[0][:2] + str(i) for i in range(2, 10)]
            code = next((x for x in cands if len(x) == 3 and x not in used), code + "2")
        used.add(code)
        out[(lg, c)] = code
    _ABBR.update(key=key, map=out)
    return out


def short_code(league, club, default=None):
    return abbr_map().get((league, club)) or default or club[:3].upper()


def clubs(league):
    d = DATA / league
    if not d.is_dir():
        return []
    return sorted(p.name for p in d.iterdir() if p.is_dir() and (p / "team.json").exists())


apply_source_switches()
