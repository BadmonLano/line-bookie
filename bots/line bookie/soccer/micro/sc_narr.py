# -*- coding: utf-8 -*-
r"""
sc_narr.py - soccer narrative + intensity (2026-10-17).

Derbies / rivalries, title races, relegation (and MLS playoff-line) fights, home openers, cup
ties (knockout = extra time + pens), dead rubbers late in a season, rest days (fixture
congestion incl. cups and Europe) and MLS travel distance. Output: a context dict with an
intensity multiplier the engine uses (cards, fouls) and one CONTEXT line for the coach brief.
"""
import math
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C
import sc_model as M
import sc_data as D

DERBIES = {
    "epl": [("arsenal", "tottenham", "North London derby"), ("liverpool", "everton", "Merseyside derby"),
            ("man_city", "man_utd", "Manchester derby"), ("liverpool", "man_utd", "North West derby"),
            ("arsenal", "chelsea", "London derby"), ("chelsea", "tottenham", "London derby"),
            ("newcastle", "sunderland", "Tyne-Wear derby"), ("aston_villa", "coventry", "Midlands derby"),
            ("crystal_palace", "brighton", "M23 derby"), ("leeds", "man_utd", "Roses rivalry"),
            ("ipswich", "coventry", "old rivals"), ("chelsea", "fulham", "West London derby"),
            ("arsenal", "fulham", "London derby"), ("brentford", "fulham", "West London derby"), ("chelsea", "brentford", "West London derby"),
            ("arsenal", "crystal_palace", "London derby"), ("chelsea", "crystal_palace", "London derby"),
            ("tottenham", "fulham", "London derby"), ("tottenham", "crystal_palace", "London derby"),
            ("arsenal", "brentford", "London derby"), ("tottenham", "brentford", "London derby"),
            ("brentford", "crystal_palace", "London derby"), ("fulham", "crystal_palace", "London derby"),
            ("man_city", "liverpool", "title rivals"), ("leeds", "hull", "Yorkshire derby"), ("hull", "sunderland", "old rivals")],
    "la_liga": [("real_madrid", "barcelona", "El Clasico"), ("real_madrid", "atletico_madrid", "Madrid derby"),
                ("fc_sevilla", "betis_sevilla", "Seville derby"), ("athletic_club", "real_sociedad", "Basque derby"),
                ("barcelona", "espanyol", "Barcelona derby"), ("valencia", "levante", "Valencia derby"),
                ("deportivo_coruna", "celta_vigo", "Galician derby"), ("atletico_madrid", "barcelona", "title rivals"),
                ("getafe", "rayo_vallecano", "Madrid derby"), ("malaga", "fc_sevilla", "Andalusian derby")],
    "bundesliga": [("bayern_munich", "dortmund", "Der Klassiker"), ("dortmund", "schalke_04", "Revierderby"), ("hamburg", "fc_union_berlin", "northern rivals"),
                   ("bayern_munich", "leverkusen", "title rivals"), ("dortmund", "borussia_mgladbach", "Borussia derby"),
                   ("hamburg", "werder_bremen", "Nordderby"), ("1_fc_kln", "borussia_mgladbach", "Rhine derby"),
                   ("1_fc_kln", "leverkusen", "Rhine derby"), ("frankfurt", "mainz", "Rhine-Main derby"),
                   ("stuttgart", "freiburg", "Baden-Wurttemberg derby"), ("bayern_munich", "fc_augsburg", "Bavarian derby")],
    "serie_a": [("ac_milan", "inter_milan", "Derby della Madonnina"), ("inter_milan", "juventus", "Derby d'Italia"),
                ("as_roma", "lazio_rome", "Derby della Capitale"), ("juventus", "torino", "Derby della Mole"),
                ("ac_milan", "juventus", "Italian classic"), ("napoli", "as_roma", "Derby del Sole"),
                ("genoa", "c_unione_venezia", "old rivals"), ("fiorentina", "juventus", "fierce rivals"),
                ("atalanta", "c_unione_venezia", "old rivals"), ("ac_milan", "monza", "Lombardy derby"),
                ("inter_milan", "monza", "Lombardy derby"), ("atalanta", "ac_milan", "Lombardy derby"),
                ("atalanta", "inter_milan", "Lombardy derby"), ("como", "ac_milan", "Lombardy derby"),
                ("como", "inter_milan", "Lombardy derby"), ("como", "atalanta", "Lombardy derby"),
                ("bologna", "fiorentina", "Derby dell'Appennino"), ("bologna", "parma", "Emilia derby"),
                ("sassuolo", "parma", "Emilia derby"), ("bologna", "sassuolo", "Emilia derby"),
                ("napoli", "juventus", "fierce rivals"), ("lazio_rome", "frosinone", "Lazio derby"),
                ("as_roma", "frosinone", "Lazio derby"), ("napoli", "lecce", "Southern clash")],
    "ligue_1": [("psg", "marseille", "Le Classique"), ("lyon", "marseille", "Olympico"), ("lille", "lens", "Derby du Nord"),
                ("nice", "monaco", "Cote d'Azur derby"), ("rennes", "lorient", "Breton derby"), ("brest", "rennes", "Breton derby"),
                ("psg", "paris_fc", "Paris derby"), ("marseille", "nice", "Southern derby")],
    "mls": [("lafc", "los_angeles", "El Trafico"), ("seattle", "portland", "Cascadia Cup"), ("seattle", "vancouver", "Cascadia Cup"),
            ("portland", "vancouver", "Cascadia Cup"), ("new_york", "nyc_fc", "Hudson River derby"),
            ("houston", "dallas", "Texas derby"), ("austin_fc", "houston", "Texas derby"), ("austin_fc", "dallas", "Texas derby"),
            ("toronto_fc", "montreal", "Canadian Classique"), ("inter_miami", "orlando_city_sc", "Florida derby"),
            ("columbus", "fc_cincinnati", "Hell is Real"), ("los_angeles", "san_jose", "California Clasico"),
            ("lafc", "san_diego_fc", "SoCal rivalry"), ("new_york", "philadelphia", "Atlantic Cup"),
            ("colorado", "real_salt_lake", "Rocky Mountain Cup"), ("kansas_city", "louis_city_sc", "Midwest rivalry"),
            ("chicago", "minnesota_united_fc", "Midwest rivalry"), ("dc_united", "new_york", "Atlantic Cup"),
            ("atlanta_united_fc", "charlotte_fc", "Southeast rivalry"), ("nashville_sc", "atlanta_united_fc", "Southeast rivalry"),
            ("new_england", "new_york", "Northeast rivalry")],
}

MLS_CITY = {  # lat, lon
    "atlanta_united_fc": (33.76, -84.40), "austin_fc": (30.39, -97.72), "charlotte_fc": (35.23, -80.85),
    "chicago": (41.86, -87.62), "colorado": (39.81, -104.89), "columbus": (39.97, -83.02), "dallas": (33.15, -96.84),
    "dc_united": (38.87, -77.01), "fc_cincinnati": (39.11, -84.52), "houston": (29.75, -95.35), "inter_miami": (26.19, -80.16),
    "kansas_city": (39.12, -94.82), "lafc": (34.01, -118.28), "los_angeles": (33.86, -118.26), "louis_city_sc": (38.63, -90.21),
    "minnesota_united_fc": (44.95, -93.16), "montreal": (45.56, -73.55), "nashville_sc": (36.13, -86.77),
    "new_england": (42.09, -71.26), "new_york": (40.74, -74.15), "nyc_fc": (40.83, -73.93), "orlando_city_sc": (28.54, -81.39),
    "philadelphia": (39.83, -75.38), "portland": (45.52, -122.69), "real_salt_lake": (40.58, -111.89),
    "san_diego_fc": (32.78, -117.12), "san_jose": (37.35, -121.93), "seattle": (47.60, -122.33),
    "toronto_fc": (43.63, -79.42), "vancouver": (49.28, -123.11),
}


def ordn(n):
    n = int(n)
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def miles(a, b):
    if a not in MLS_CITY or b not in MLS_CITY:
        return 0.0
    (la1, lo1), (la2, lo2) = MLS_CITY[a], MLS_CITY[b]
    p = math.radians
    d = math.sin(p(la2 - la1) / 2) ** 2 + math.cos(p(la1)) * math.cos(p(la2)) * math.sin(p(lo2 - lo1) / 2) ** 2
    return 3959 * 2 * math.asin(math.sqrt(d))


def derby(league, a, b):
    for x, y, name in DERBIES.get(league, []):
        if {x, y} == {a, b}:
            return name
    return None


def rest_days(club, when):
    """Days since this club's previous match (league + cups/Europe) before `when` (ET datetime)."""
    dates = []
    for g in club.get("schedule") or []:
        d = C.to_et(g.get("date"))
        if d and d < when - __import__("datetime").timedelta(hours=6):
            dates.append(d)
    cid = str(club.get("espn_id"))
    for f in D.cup_fixtures():
        if cid in (str((f.get("home") or {}).get("id")), str((f.get("away") or {}).get("id"))):
            d = C.to_et(f.get("date"))
            if d and d < when - __import__("datetime").timedelta(hours=6):
                dates.append(d)
    if not dates:
        return None
    return round((when - max(dates)).total_seconds() / 86400.0, 1)


def next_cup(club, when):
    cid = str(club.get("espn_id"))
    best = None
    for f in D.cup_fixtures():
        if cid in (str((f.get("home") or {}).get("id")), str((f.get("away") or {}).get("id"))):
            d = C.to_et(f.get("date"))
            if d and d > when and (best is None or d < best[0]):
                best = (d, f.get("comp"))
    return best


# ── season objectives (Phase 4b B1) ──────────────────────────────────────────────────────
LINES = {  # league -> objective lines by table position (inclusive)
    "epl": {"title": 1, "UCL": 4, "UEL": 5, "UECL": 6, "top half": 10, "safety": 17},
    "la_liga": {"title": 1, "UCL": 4, "UEL": 5, "UECL": 6, "top half": 10, "safety": 17},
    "bundesliga": {"title": 1, "UCL": 4, "UEL": 5, "UECL": 6, "top half": 9, "safety": 15},
    "ligue_1": {"title": 1, "UCL": 3, "UEL": 4, "UECL": 5, "top half": 9, "safety": 15},
    "serie_a": {"title": 1, "UCL": 4, "UEL": 5, "UECL": 6, "top half": 10, "safety": 17},
    "mls": {"Shield": 1, "top 4 seed": 8, "playoffs": 18, "safety": 30},
}
ORDER_OBJ = {"epl": ["title", "UCL", "UEL", "UECL", "top half", "safety"], "la_liga": ["title", "UCL", "UEL", "UECL", "top half", "safety"],
             "bundesliga": ["title", "UCL", "UEL", "UECL", "top half", "safety"], "ligue_1": ["title", "UCL", "UEL", "UECL", "top half", "safety"],
             "serie_a": ["title", "UCL", "UEL", "UECL", "top half", "safety"],
             "mls": ["Shield", "top 4 seed", "playoffs", "safety"]}


def preseason_rank(league):
    """club espn id -> expected finish: last season's final rank (promoted = bottom) blended 50/50 with
    the rating rank (att_xg / def_xg) from sc_model."""
    lm = M.league_model(league)
    prior = M.standings(league, lm["prior"])
    pr = {t["id"]: t["pos"] for t in prior}
    teams = lm["teams"]
    n = len(teams)
    strength = sorted(teams.values(), key=lambda r: -(r.get("att_xg", 1) / max(0.5, r.get("def_xg", 1))))
    sr = {r["id"]: i + 1 for i, r in enumerate(strength)}
    out = {}
    for tid in teams:
        last = pr.get(tid, n - 1)
        out[tid] = 0.5 * min(last, n) + 0.5 * sr.get(tid, n)
    ranked = sorted(out, key=lambda k: out[k])
    return {tid: i + 1 for i, tid in enumerate(ranked)}


def objective(league, club, table, exp_rank, games, total):
    """-> {goal, line_pos, gap, text, live} for one club (club = load_club dict)."""
    lines = LINES.get(league, LINES["epl"])
    order = ORDER_OBJ.get(league, ORDER_OBJ["epl"])
    row = next((t for t in table if t["id"] == club["espn_id"]), None)
    n = len(table) or C.LEAGUES[league]["teams"]
    exp = exp_rank.get(club["espn_id"], n // 2)
    pre = next((g for g in order if exp <= lines[g]), order[-1])
    if not row:
        return {"goal": pre, "preseason": pre, "pos": None, "gap": None, "text": None, "live": False}
    pos, pts = row["pos"], row["pts"]
    frac = games / max(1, total)
    # current goal: the best line within reach (points gap scaled by matches left), else the preseason one
    left = max(1, total - games)
    if league == "mls" and pre == "safety":
        pre = "playoffs"
    goal = None
    i_pre = order.index(pre)
    for g in order[max(0, i_pre - 1):]:                 # at most one level above the preseason aim
        if g == "safety":
            break
        lp = min(lines[g], len(table))
        line_pts = table[lp - 1]["pts"] if lp <= len(table) else 0
        reach = (3.0 + 0.1 * left) if order.index(g) < i_pre else (3.0 + 0.3 * left)
        if line_pts - pts <= reach:
            goal = g
            break
    goal = goal or ("playoffs" if league == "mls" else "safety")
    if league != "mls" and (goal == "safety" or (pos > lines.get("top half", n // 2) and exp > lines.get("top half", n // 2))):
        drop_pos = lines["safety"] + 1
        drop_pts = table[min(drop_pos, len(table)) - 1]["pts"] if len(table) >= drop_pos else 0
        gap = pts - drop_pts
        txt = f"{club['abbr']} in a survival fight, {abs(gap)} pt{'s' if abs(gap) != 1 else ''} {'above' if gap >= 0 else 'below'} the drop" \
            if gap <= 6 else None
        return {"goal": "survival", "preseason": pre, "pos": pos, "gap": gap, "text": txt, "live": gap <= 4}
    lp = min(lines[goal], len(table))
    line_pts = table[lp - 1]["pts"]
    gap = line_pts - pts if pos > lp else pts - (table[lp]["pts"] if lp < len(table) else 0)
    if goal in ("title", "Shield"):
        if pos == 1:
            txt = f"{club['abbr']} top, {gap} pt{'s' if gap != 1 else ''} clear"
        else:
            txt = f"{club['abbr']} chasing the {goal.lower() if goal == 'title' else 'Shield'}, {line_pts - pts} off top"
    elif pos > lp:
        txt = f"{club['abbr']} chasing {goal}, {line_pts - pts} pt{'s' if line_pts - pts != 1 else ''} off {M_ordn(lp)}"
    else:
        band = next((g for g in order if pos <= lines[g]), goal)
        txt = (f"{club['abbr']} in the {band} places ({M_ordn(pos)}), {gap} clear" if band not in ("top half",)
               else f"{club['abbr']} in the top half ({M_ordn(pos)})")
    live = (line_pts - pts if pos > lp else gap) <= 3
    return {"goal": goal, "preseason": pre, "pos": pos, "gap": (line_pts - pts) if pos > lp else gap, "text": txt, "live": live}


def M_ordn(n):
    return ordn(n)


def stakes(league, objs, games, total):
    """Big-label stakes only when the table and matchweek justify it (>= 70% of the season, ~MW25+ in Europe)."""
    if games < 0.70 * total:
        return {}
    for o in objs:
        if o.get("goal") in ("title", "Shield") and o.get("gap") is not None and o["gap"] <= 6:
            return {"label": "TITLE RACE" if league != "mls" else "SHIELD RACE"}
    for o in objs:
        if o.get("goal") == "survival" and o.get("gap") is not None and o["gap"] <= 3:
            return {"label": "RELEGATION BATTLE"}
    for o in objs:
        if o.get("goal") in ("UCL", "UEL", "UECL") and o.get("gap") is not None and o["gap"] <= 3:
            return {"label": "EUROPEAN RACE"}
    if league == "mls":
        for o in objs:
            if o.get("goal") == "playoffs" and o.get("gap") is not None and o["gap"] <= 3:
                return {"label": "PLAYOFF RACE"}
    return {}


def dead_rubber(obj, games, total, table, league):
    """Late season only (last 6 matches): nothing to play for = can't reach the next line up and can't
    fall to the line below."""
    if games < total - 6 or not obj or obj.get("pos") is None:
        return False
    left = total - games
    row = table[obj["pos"] - 1]
    lines = sorted(set(LINES.get(league, LINES["epl"]).values()))
    above = [l for l in lines if l < obj["pos"]]
    below = [l for l in lines if l >= obj["pos"]]
    up = table[above[-1] - 1]["pts"] if above else None
    down_pos = below[0] + 1 if below else None
    down = table[down_pos - 1]["pts"] if down_pos and down_pos <= len(table) else None
    cant_up = up is None or row["pts"] + 3 * left < up
    safe_down = down is None or down + 3 * left < row["pts"]
    return cant_up and safe_down


def context(league, home, away, when=None, comp=None, knockout=False, extras=None):
    """home/away = sc_model.load_club dicts. -> dict incl. intensity + one-line text.
    extras (optional, from sc_match): {'atmos': note, 'wx': note, 'mood': [notes], 'mgr': [notes]}"""
    when = when or C.now_et()
    tags, inten = [], 1.0
    dn = derby(league, home["club"], away["club"]) if league == (home.get("league") or league) else None
    if dn:   # 2025-26 derbies (n=184, 5 leagues): yellows +8.5%, favourite wins -2.2 pts vs other matches
        tags.append(dn); inten *= 1.025
    table = M.standings(league) if not comp else []
    pos = {t["id"]: t for t in table}
    games = max([t["p"] for t in table] or [0])
    total = (34 if league == "mls" else (C.LEAGUES[league]["teams"] - 1) * 2)
    hrow, arow = pos.get(home["espn_id"]), pos.get(away["espn_id"])
    mw = int(round(((hrow or {}).get("p", games) + (arow or {}).get("p", games)) / 2)) + 1 if table else None
    objs, st, dead = {}, {}, {}
    if hrow and arow and games >= 3 and not comp:
        try:
            er = preseason_rank(league)
        except Exception:                               # noqa: BLE001
            er = {}
        for side, c in (("home", home), ("away", away)):
            objs[side] = objective(league, c, table, er, games, total)
        st = stakes(league, [objs["home"], objs["away"]], games, total)
        for side in ("home", "away"):
            o = objs[side]
            if o.get("text") and (o.get("live") or games >= 0.5 * total):
                tags.append(o["text"])
            dead[side] = dead_rubber(o, games, total, table, league)
        if any(o.get("live") for o in objs.values()) and games >= 10:
            inten *= 1.02
        if st:
            inten *= 1.03
        for side, c in (("home", home), ("away", away)):
            if dead.get(side):
                tags.append(f"{c['abbr']} nothing to play for")
        if dead.get("home") and dead.get("away"):
            inten *= 0.96
    if comp and not knockout:                           # 2026-10-18: UCL / UEL / UECL league-phase table + objectives
        try:
            import sc_europe as EU
            sh = EU.short_for(comp)
            rows = EU.table(sh) if sh else []
            if rows:
                for side, c in (("home", home), ("away", away)):
                    o = EU.euro_objective(sh, c, rows)
                    if o:
                        objs[side] = o
                        if o.get("text"):
                            tags.append(o["text"])
                        dead[side] = bool(o.get("dead")) and o["left"] <= 2
                        if dead[side]:
                            tags.append(f"{c['abbr']} nothing to play for in the {sh}")
                hrow = next((r for r in rows if r["id"] == home["espn_id"]), hrow)
                arow = next((r for r in rows if r["id"] == away["espn_id"]), arow)
                if any(o.get("live") for o in objs.values()):
                    inten *= 1.02
        except Exception:                               # noqa: BLE001
            pass
    # home opener: first home league match of the season
    home_games = [g for g in home.get("schedule") or [] if g.get("home_away") == "home"]
    if home_games:
        first = min(home_games, key=lambda g: g.get("date") or "")
        d1 = C.to_et(first.get("date"))
        if d1 and abs((d1 - when).total_seconds()) < 86400 * 1.0:
            tags.append(f"{home['abbr']} home opener"); inten *= 1.03
    if comp:
        tags.append(f"{comp}{' knockout tie (extra time + pens)' if knockout else ''}")
        inten *= 1.06 if knockout else 1.02          # 2026-10-23 owner: reverted cup bump (back to 1.06 / 1.02)
    rh, ra = rest_days(home, when), rest_days(away, when)
    for r, nm in ((rh, home["abbr"]), (ra, away["abbr"])):
        if r is not None and r <= 3.5:
            tags.append(f"{nm} on {r:.0f} days rest")
    cup_h, cup_a = next_cup(home, when), next_cup(away, when)
    for c, nm in ((cup_h, home["abbr"]), (cup_a, away["abbr"])):
        if c and (c[0] - when).days <= 4:
            tags.append(f"{nm} have {c[1]} in {(c[0] - when).days + 1} days (rotation risk)")
    trav = miles(away["club"], home["club"]) if league == "mls" else 0.0
    if trav >= 1500:
        tags.append(f"{away['abbr']} travel {trav:,.0f} mi")
    ex = extras or {}
    for k in ("mgr", "mood"):
        for nt in (ex.get(k) or [])[:2]:
            tags.append(nt)
    for k in ("atmos", "wx"):
        if ex.get(k):
            tags.append(ex[k])
    form = f"form {home['abbr']} {home['rating'].get('form', '') or '-'} / {away['abbr']} {away['rating'].get('form', '') or '-'}"
    tags.append(form)
    line = "CONTEXT: " + "; ".join(tags)
    return {"tags": tags, "intensity": round(inten, 3), "derby": dn, "rest": {"home": rh, "away": ra},
            "travel_mi": round(trav), "comp": comp, "knockout": knockout, "line": line[:520],
            "table": {"home": hrow, "away": arow}, "matchweek": mw, "objectives": objs, "stakes": st,
            "dead_rubber": dead, "games": games, "total": total}
