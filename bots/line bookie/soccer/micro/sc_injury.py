"""sc_injury.py - injury risk (box build 2026-10-18, not deployed; show the owner first).

1. In-game injury hazard per player (per 90 on the pitch), fitted on ESPN commentary (Opta 'because of an injury'
   substitutions) 2025-26 + 2026-27, 6 leagues: 90,952 player-matches, 1,946 injury exits = 0.029 per player-90,
   about 0.65 per match (the old engine used 0.26). Features (point-in-time, from our summaries + lineups):
     injury exits in the last 365 days (log1p), back from a 2+ match absence, rest <= 3 days, 4+ matches in 14 days,
     goalkeeper. Age and minutes load were tested and did not raise risk in our data (survivor effect), so unused.
2. Pre-game status -> chance to play and minutes. ESPN's soccer injury feed is empty for all 116 clubs, so these
   only act when a status is present (overrides / a future source). Values are FPL-style priors, NOT calibrated
   (no soccer status history exists in our data); NBA-calibrated numbers are in basketball/injury_risk.py.
"""
import math, datetime as dt
from functools import lru_cache
import sc_common as C

MODEL = C.read_json(C.CONFIG / "injury_model.json", {}).get("soccer") or {}
INJ_SCALE = 1.0          # league base-rate knob (1.0 = the real Opta rate; 0.4 would give ~1 per 4 matches)
SINGLE_SCALE = 0.5       # the single coached game: half the hazard and a per-player cap, so a star's exit is rare
SINGLE_CAP90 = 0.02
STATUS = {               # status -> (chance to play, minutes multiplier if he plays). PRIORS, uncalibrated for soccer.
    "doubtful": (0.25, 0.75), "questionable": (0.5, 0.85), "50-50": (0.5, 0.85), "fitness test": (0.5, 0.85),
    "knock": (0.75, 0.9), "probable": (0.9, 0.95), "day-to-day": (0.6, 0.9), "75%": (0.75, 0.9), "25%": (0.25, 0.75)}


def status_play(p):
    """(p_play, min_mult, label) for a non-out status; (1, 1, None) when nothing applies."""
    st = str(p.get("status") or "").lower()
    texts = [st] + [str((i or {}).get("status") or (i or {}).get("type") or "").lower() if isinstance(i, dict) else str(i).lower()
                    for i in (p.get("injuries") or [])]
    for t in texts:
        for k, v in STATUS.items():
            if k in t:
                return v[0], v[1], k
    return 1.0, 1.0, None


def _d(s):
    return dt.datetime.fromisoformat(str(s).replace("Z", "+00:00")).date()


@lru_cache(maxsize=16)
def _league_hist(league, _key):
    """player key -> [(date, played_minutes, injury_exit)], team id -> sorted match dates (all seasons we hold)."""
    import sc_squad as Q
    ph, td = {}, {}
    for s in Q.seasons(league):
        for r in Q.load_summaries(league, s).values():
            if not r.get("ev"):
                continue
            day = _d(r["date"])
            inj = {e["off"] for e in r["ev"] if e["k"] == "sub" and e.get("inj")}
            subin = {e["on"] for e in r["ev"] if e["k"] == "sub"}
            for sd in ("home", "away"):
                t = r[sd]; td.setdefault(str(t["id"]), set()).add(day)
                for p in t["players"]:
                    played = bool(p.get("st")) or p["name"] in subin
                    for k in {str(p.get("id") or ""), C.norm(p["name"])} - {""}:
                        ph.setdefault(k, []).append((day, played, p["name"] in inj))
    return ph, {k: sorted(v) for k, v in td.items()}


def features(league, team_id, p, when):
    key = (C.today_iso() if hasattr(C, "today_iso") else str(dt.date.today()))
    ph, td = _league_hist(league, key)
    day = (when.date() if hasattr(when, "date") else when) if when else dt.date.today()
    H = [h for h in (ph.get(str(p.get("espn_id") or "")) or ph.get(C.norm(p["name"])) or []) if h[0] < day]
    inj365 = sum(1 for h in H if h[2] and (day - h[0]).days <= 365)
    tdates = [x for x in td.get(str(team_id), []) if x < day]
    played = {h[0] for h in H if h[1]}
    miss = 0
    for x in reversed(tdates[-6:]):
        if x in played:
            break
        miss += 1
    rest = (day - tdates[-1]).days if tdates else None
    n14 = sum(1 for x in tdates if (day - x).days <= 14)
    return {"inj365": inj365, "returning": miss >= 2 and bool(H), "missed": miss, "rest": rest, "n14": n14}


def hazard90(p, f):
    b = dict(zip(MODEL.get("names") or [], MODEL.get("coef") or []))
    if not b:
        return 0.012 * 95 / 90 * INJ_SCALE
    x = (b["const"] + b["gk"] * (p.get("pos") == "G") + b["log1p_injury_offs_365d"] * math.log1p(f["inj365"])
         + b["returning_after_2plus_missed"] * f["returning"] + b["rest_le3d"] * (f["rest"] is not None and f["rest"] <= 3)
         + b["4plus_matches_14d"] * (f["n14"] >= 4))
    return math.exp(x) * INJ_SCALE


def annotate(league, club, when):
    """Sets p['inj90'], p['inj_f'] and status p_play / min_mult on each player of a loaded club."""
    for p in club.get("players") or []:
        try:
            f = features(league, club.get("espn_id"), p, when)
        except Exception:                               # noqa: BLE001
            f = {"inj365": 0, "returning": False, "missed": 0, "rest": None, "n14": 0}
        p["inj90"] = hazard90(p, f); p["inj_f"] = f
        if not p.get("out"):
            pp, mm, lab = status_play(p)
            p["p_play"], p["min_mult"], p["status_tag"] = pp, mm, lab
    return club


def risk_table(club, xi_names=None, top=None):
    rows = []
    for p in club.get("players") or []:
        if p.get("out"):
            continue
        h = p.get("inj90")
        if h is None:
            continue
        rows.append({"name": p["name"], "pos": p.get("pos"), "p_exit_90": round(1 - math.exp(-h), 4),
                     "x_base": round(h / (math.exp(MODEL["coef"][0] + (MODEL["coef"][1] if p.get("pos") == "G" else 0)) * INJ_SCALE), 2) if MODEL else None,
                     "why": [w for w, c in (("injury exits last 365d: %d" % (p.get("inj_f") or {}).get("inj365", 0), (p.get("inj_f") or {}).get("inj365")),
                                            ("back from %d missed" % (p.get("inj_f") or {}).get("missed", 0), (p.get("inj_f") or {}).get("returning")),
                                            ("rest %s d" % (p.get("inj_f") or {}).get("rest"), ((p.get("inj_f") or {}).get("rest") or 9) <= 3),
                                            ("%d matches in 14 d" % (p.get("inj_f") or {}).get("n14", 0), (p.get("inj_f") or {}).get("n14", 0) >= 4)) if c],
                     "p_play": p.get("p_play", 1.0), "status": p.get("status_tag"), "xi": (p["name"] in xi_names) if xi_names else None})
    rows.sort(key=lambda r: -r["p_exit_90"])
    return rows[:top] if top else rows
