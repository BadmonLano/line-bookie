r"""
sc_fatigue.py - fatigue, player load, travel and running data (2026-10-18, approved by the owner).

Switches (config\settings.json):
  "fatigue": {"legs": bool, "load": bool, "travel": bool, "subs": bool}   engine pieces (backtest decides)
  "data_sources": {"running": bool}   UEFA public running data (UCL/UEL/UECL); default off for public drops
Env FATIGUE_OFF=legs,load,... forces pieces off (backtests / ablations).

  load      per player, from ESPN lineups (league + cups + Europe) dated before kickoff: rest days, minutes in
            the last 7 / 14 days (starter ~ STARTER_MIN, sub ~ SUB_MIN; ESPN lineups carry no sub minute), scaled by
            running intensity when running data is on (km per 90 vs the position average), else 1.0 x position.
            -> p["load"] = {rest, m7, m14, f0, inj_mult, rot}
  travel    great-circle miles + time zones between home and away venues for every league and Europe
            (MLS keeps its own table), plus the European-away hangover for the next domestic match.
  running   compstats.uefa.com season totals (distance covered, minutes, top speed) -> data\_shared\running.json
    python sc_fatigue.py running      fetch UEFA running data (needs data_sources.running true)
    python sc_fatigue.py show <league> <club>
"""
import json
import math
import os
import sys
from datetime import timedelta
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C

PIECES = ("legs", "load", "travel", "subs")
DEFAULT_ON = {"legs": False, "load": False, "travel": True, "subs": False, "load_xi": False}   # backtest gate 2026-10-19
STARTER_MIN, SUB_MIN = 84, 22
RUN_FILE = C.SHARED / "running.json"
POS_KM90 = {"G": 5.6, "D": 10.2, "M": 11.2, "F": 10.4}        # fallback position averages (public UEFA ranges)
# per-player load -> effects (small, capped)
F0_REST = {2: 0.035, 3: 0.02}                                # rest days <= 2 / == 3
F0_CAP = 0.05
# travel
TRAV_K, TRAV_CAP = 0.004, 0.02                               # -0.4% per 1000 mi, cap -2%
TZ_K, TZ_CAP = 0.004, 0.012                                  # -0.4% per hour of time-zone shift, cap -1.2%
HANGOVER = 0.985                                             # next domestic match <= 4 days after a European away


def on(piece):
    off = {x.strip() for x in (os.environ.get("FATIGUE_OFF") or "").split(",") if x.strip()}
    if piece in off or "all" in off:
        return False
    if piece in {x.strip() for x in (os.environ.get("FATIGUE_ON") or "").split(",")}:
        return True
    cfg = C.settings().get("fatigue") or {}
    return bool(cfg.get(piece, DEFAULT_ON.get(piece, False)))


# ── lineups index: player -> [(date_iso, minutes_est, comp_slug)] ────────────────────────────
@lru_cache(maxsize=1)
def _index():
    idx = {}
    for f in C.SHARED.glob("lineups_*.json"):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:                                    # noqa: BLE001
            continue
        for ev, g in (d or {}).items():
            date = g.get("date")
            if not date:
                continue
            for side in ("home", "away"):
                for r in ((g.get(side) or {}).get("pl") or []):
                    try:
                        pid, name, _pos, _j, starter, came_on = r[:6]
                    except Exception:                        # noqa: BLE001
                        continue
                    mins = STARTER_MIN if starter == 1 else (SUB_MIN if came_on else 0)
                    if not mins:
                        continue
                    rec = (date, mins, g.get("slug"), str(ev))
                    for k in (str(pid), "n:" + C.norm(name)):
                        idx.setdefault(k, []).append(rec)
    for k in idx:
        idx[k] = sorted(set(idx[k]))
    return idx


@lru_cache(maxsize=1)
def _running():
    if not C.source_on("running"):
        return {}
    d = C.read_json(RUN_FILE, {}) or {}
    return d.get("players") or {}


def _run_rec(p):
    r = _running().get("n:" + C.norm(p.get("name", "")))
    return r if r and (r.get("min") or 0) >= 180 and r.get("km") else None


def intensity(p):
    """km per 90 vs the position average (0.85..1.2); 1.0 without running data. Used only for reporting / the
    km estimate; the load itself is a ratio to the player's own norm."""
    r = _run_rec(p)
    if not r:
        return 1.0
    return max(0.85, min(1.2, (r["km"] * 90.0 / r["min"]) / POS_KM90.get(p.get("pos"), 10.5)))


SEASON_DAYS = 120          # baseline window: this season's appearances, up to ~4 months back
BASE_MIN_DAYS = 21         # need 3 weeks of season before the own-norm baseline is trusted
R_F0 = 0.03                # starting fatigue per +100% over the player's own 7-day norm (cap F0_CAP)
R_ROT = 0.5                # extra rest chance per +100% over own 7-day norm (cap 0.5), only on <= 3.5 days rest
R_INJ = 0.12               # injury hazard +12% at 2x own 14-day norm (cap)


def player_load(p, when):
    """Load = recent load vs the player's OWN season norm (2026-10-18).
    km mode (data_sources.running + UEFA record): season km per game and per 90 are the baseline; recent km =
      recent minutes x his own km per 90 (UEFA publishes season totals, not per match).
    minutes mode (no running data): the same baseline-vs-recent on minutes x position (STARTER_MIN / SUB_MIN).
    -> rest days, m7 / m14 (estimated minutes), r7 / r14 (ratio to own norm), f0, inj_mult, rot."""
    idx = _index()
    recs = idx.get(str(p.get("espn_id"))) or idx.get("n:" + C.norm(p.get("name", ""))) or []
    cut = when - timedelta(hours=6)
    past = []
    for date, mins, slug, ev in recs:
        d = C.to_et(date)
        if d and d < cut and (when - d).days <= SEASON_DAYS:
            past.append((d, mins))
    if not past:
        return None
    rr = _run_rec(p)
    km90 = (rr["km"] * 90.0 / rr["min"]) if rr else POS_KM90.get(p.get("pos"), 10.5)
    unit = km90 / 90.0                                         # km per minute (own, or position estimate)
    last = max(d for d, _ in past)
    first = min(d for d, _ in past)
    rest = round((when - last).total_seconds() / 86400.0, 1)
    m7 = sum(m for d, m in past if (when - d).days < 7)
    m14 = sum(m for d, m in past if (when - d).days < 14)
    span = max(BASE_MIN_DAYS, (when - first).days)
    games = len(past)
    base_tot = sum(m for _, m in past)
    norm7 = base_tot * unit * 7.0 / span                        # own km per 7 days this season
    norm14 = norm7 * 2
    r7 = (m7 * unit / norm7) if norm7 > 0 else 1.0
    r14 = (m14 * unit / norm14) if norm14 > 0 else 1.0
    trusted = (when - first).days >= BASE_MIN_DAYS and games >= 3
    f0 = 0.0
    if rest <= 2.5:
        f0 += F0_REST[2]
    elif rest <= 3.5:
        f0 += F0_REST[3]
    if trusted:
        f0 += R_F0 * max(0.0, r7 - 1.0)
    f0 = round(min(F0_CAP, f0), 4)
    inj = 1.0 + (R_INJ * min(1.0, max(0.0, r14 - 1.0)) if trusted else 0.0)
    rot = min(0.5, R_ROT * max(0.0, r7 - 1.0)) if (trusted and rest <= 3.5) else 0.0
    return {"rest": rest, "m7": round(m7), "m14": round(m14), "r7": round(r7, 2), "r14": round(r14, 2),
            "km_game": round(base_tot * unit / games, 2), "km90": round(km90, 2), "mode": "km" if rr else "minutes",
            "f0": f0, "inj_mult": round(inj, 3), "rot": round(rot, 3)}


def meter_pre(p):
    """pre-match fatigue meter 0-100 (same scale as sc_engine.meter: 100 = output -25%)."""
    ld = p.get("load_info") or p.get("load") or {}
    return int(min(100, round(100 * (ld.get("f0") or 0.0) / 0.25)))


def annotate(club, when):
    """p['load_info'] always (meter / packets / cards); p['load'] (used by the engine) only when the 'load'
    switch is on. None when no appearances on file. Never raises."""
    if not when:
        return
    use = on("load")
    xi = on("load_xi")
    for p in club.get("players") or []:
        try:
            li = player_load(p, when)
        except Exception:                                    # noqa: BLE001
            li = None
        if li is not None:
            li["xi"] = xi                                    # projected-XI lean (off: backtest 8.182 -> 8.178 of 11)
        p["load_info"] = li
        p["load"] = li if use else None


# ── travel ──────────────────────────────────────────────────────────────────────────────
def _hav(a, b):
    p = math.radians
    d = math.sin(p(b[0] - a[0]) / 2) ** 2 + math.cos(p(a[0])) * math.cos(p(b[0])) * math.sin(p(b[1] - a[1]) / 2) ** 2
    return 3959 * 2 * math.asin(math.sqrt(d))


def travel(hc, ac):
    """-> (miles, tz_hours) for the away team; (0, 0) when a venue is unknown."""
    try:
        import sc_venues as V
        vh, va = V.get(hc["club"]) or {}, V.get(ac["club"]) or {}
        if vh.get("lat") is None or va.get("lat") is None:
            return 0.0, 0
        return round(_hav((va["lat"], va["lon"]), (vh["lat"], vh["lon"]))), abs((vh.get("utc") or 0) - (va.get("utc") or 0))
    except Exception:                                        # noqa: BLE001
        return 0.0, 0


def hangover(club, when, comp):
    """True when this is a domestic match <= 4 days after a European AWAY match."""
    if comp or not when:
        return False
    try:
        import sc_data as D
        cid = str(club.get("espn_id"))
        for f in D.cup_fixtures():
            if not str(f.get("slug") or "").startswith("uefa."):
                continue
            if str((f.get("away") or {}).get("id")) != cid:
                continue
            d = C.to_et(f.get("date"))
            if d and timedelta(hours=6) < (when - d) <= timedelta(days=4):
                return True
    except Exception:                                        # noqa: BLE001
        return False
    return False


def travel_mult(miles, tz, hang):
    m = 1.0 - min(TRAV_CAP, TRAV_K * (miles or 0) / 1000.0) - min(TZ_CAP, TZ_K * (tz or 0))
    return m * (HANGOVER if hang else 1.0)


# ── running data (UEFA public compstats) ──────────────────────────────────────────────────
COMPS = {"UCL": 1, "UEL": 14, "UECL": 2019}


def _get(url):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch_running(season_year=None):
    if not C.source_on("running"):
        return {"ok": False, "why": "data_sources.running is off"}
    sy = season_year or (C.now_et().year + (1 if C.now_et().month >= 7 else 0))
    rows, report = {}, {}
    for short, cid in COMPS.items():
        n, off = 0, 0
        try:
            while off < 8000:
                page = _get(f"https://compstats.uefa.com/v1/player-ranking?competitionId={cid}&seasonYear={sy}"
                            f"&stats=distance_covered,minutes_played_official,top_speed&limit=100&offset={off}&order=DESC")
                if not page:
                    break
                for r in page:
                    st = {s["name"]: s.get("value") for s in r.get("statistics") or []}
                    pid = str(r.get("playerId"))
                    cur = rows.setdefault(pid, {"km": 0.0, "min": 0, "top": 0.0, "comps": []})
                    cur["km"] += float(st.get("distance_covered") or 0)
                    cur["min"] += int(float(st.get("minutes_played_official") or 0))
                    cur["top"] = max(cur["top"], float(st.get("top_speed") or 0))
                    cur["comps"].append(short)
                    n += 1
                off += 100
            report[short] = n
        except Exception as e:                               # noqa: BLE001
            report[short] = f"error {type(e).__name__}"
    ids = list(rows)
    names = {}
    for i in range(0, len(ids), 50):
        try:
            for pl in _get("https://comp.uefa.com/v2/players?playerIds=" + ",".join(ids[i:i + 50]) + "&limit=50&offset=0"):
                names[str(pl.get("id"))] = pl.get("internationalName")
        except Exception:                                    # noqa: BLE001
            pass
    out = {"n:" + C.norm(names[k]): dict(v, name=names[k], uefa_id=k) for k, v in rows.items() if names.get(k)}
    C.write_json(RUN_FILE, {"updated": C.now_et().isoformat(), "season_year": sy, "source": "compstats.uefa.com",
                            "report": report, "players": out})
    _running.cache_clear()
    return {"ok": True, "players": len(out), "report": report}


def main(argv):
    if argv and argv[0] == "running":
        print(fetch_running())
    elif len(argv) >= 3 and argv[0] == "show":
        import sc_model as M
        club = M.load_club(argv[1], argv[2])
        annotate(club, C.now_et())
        for p in sorted(club["players"], key=lambda q: -((q.get("load") or {}).get("m7") or 0))[:20]:
            print(p["name"], p.get("load"))
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
