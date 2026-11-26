# -*- coding: utf-8 -*-
r"""
sc_europe.py - European competitions + domestic cups (2026-10-17, Phase 4c).

Light tiers (data\europe\<club>, data\cups\<club>):
  europe  every UCL/UEL/UECL 2026-27 league-phase club outside the six full leagues: ESPN roster with
          domestic-league season stats (squad, key players, keeper), strength from sc_strength (ESPN
          results, cross-league scale), last-5 form, stadium + coordinates (ESPN venue -> Open-Meteo
          geocoding, city level).
  cups    lower-division / minor clubs that appear in an FA Cup, Carabao Cup, Copa del Rey, DFB-Pokal,
          Coupe de France or Coppa Italia fixture: built on demand (quick rating = strength-model
          rating if the club has ESPN results, else its tier mean, else a tier prior), cached.
Competition formats (comp_info / tie_state):
  UCL/UEL/UECL league phase: single match, 3/1/0, matchday from the comp calendar ('UCL LEAGUE PHASE MD3')
  knockout playoff, R16, QF, SF: two legs, aggregate, no away goals; 2nd leg -> extra time + pens if level
  final: one match at a neutral venue, extra time + pens
  domestic cups: one-off ties (ET + pens; FA Cup early rounds may replay - treated as one-off)
"""
import json
import math
import re
import sys
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C

ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer"
COMP = {"uefa.champions": ("UCL", "Champions League"), "uefa.europa": ("UEL", "Europa League"),
        "uefa.europa.conf": ("UECL", "Conference League")}
CUP_SHORT = {"eng.fa": "FA CUP", "eng.league_cup": "CARABAO CUP", "esp.copa_del_rey": "COPA DEL REY",
             "ger.dfb_pokal": "DFB-POKAL", "fra.coupe_de_france": "COUPE DE FRANCE", "ita.coppa_italia": "COPPA ITALIA"}
QUICK = C.SHARED / "strength" / "quick_ratings.json"
GEO = C.SHARED / "strength" / "geocode.json"
TIER_PRIOR = {2: -0.55, 3: -0.85, 4: -1.05, 5: -1.25, 6: -1.45}      # log strength vs EPL avg when no data


def slugify(name):
    t = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-zA-Z0-9]+", "_", t).strip("_").lower() or "unknown"


def full_ids():
    """ESPN id -> (league, club) for every club dir (full + light)."""
    out = {}
    for lg in C.club_leagues():
        for club in C.clubs(lg):
            tj = C.read_json(C.DATA / lg / club / "team.json", {}) or {}
            if tj.get("espn_team_id"):
                out[str(tj["espn_team_id"])] = (lg, club)
    return out


# ── squads from the ESPN roster (domestic stats) ─────────────────────────────────────────
WANTED = {"appearances": ("general", "appearances"), "starts": ("general", "starts"), "minutes": ("general", "minutes"),
          "yellow_cards": ("general", "yellowCards"), "red_cards": ("general", "redCards"), "goals": ("offensive", "totalGoals"),
          "assists": ("offensive", "goalAssists"), "shots": ("offensive", "totalShots"), "shots_on_target": ("offensive", "shotsOnTarget"),
          "goals_conceded": ("goalKeeping", "goalsConceded"), "saves": ("goalKeeping", "saves"), "shots_faced": ("goalKeeping", "shotsFaced")}


def _stats(athlete):
    cats = (((athlete.get("statistics") or {}).get("splits") or {}).get("categories")) or []
    found = {(c.get("name"), s.get("name")): s.get("value") for c in cats for s in c.get("stats") or [] if "value" in s}
    return {k: found[v] for k, v in WANTED.items() if isinstance(found.get(v), (int, float))}


def roster(slug, tid, league_key, team_key):
    r = C.get_json(f"{ESPN}/{slug}/teams/{tid}/roster")
    squad = []
    for a in r.get("athletes") or []:
        pos = a.get("position") or {}
        ab = (pos.get("abbreviation") or "").upper()
        gk = ab in ("G", "GK") or (pos.get("displayName") or "").lower() == "goalkeeper"
        st = a.get("status") or {}
        ss = _stats(a)
        ss.update({"source": f"espn_roster_{slug}", "season_display": (r.get("season") or {}).get("displayName")
                   if isinstance(r.get("season"), dict) else None})
        squad.append({"name": a.get("displayName"), "slug": slugify(a.get("displayName")), "espn_player_id": str(a.get("id")),
                      "current_team": team_key, "league": league_key, "position": "G" if gk else (ab[:1] if ab[:1] in "DMF" else "M"),
                      "position_name": pos.get("displayName"), "goalkeeper": gk, "jersey": a.get("jersey"), "age": a.get("age"),
                      "status": {"id": st.get("id"), "name": st.get("name"), "type": st.get("type")},
                      "injuries": [{"status": (i or {}).get("status"), "type": ((i or {}).get("type") or {}).get("description")
                                    if isinstance((i or {}).get("type"), dict) else (i or {}).get("type")} for i in a.get("injuries") or []],
                      "on_current_roster": True, "season_stats": ss})
    return squad


def key_players(squad, n=3):
    rows = [p for p in squad if not p.get("goalkeeper")]
    rows.sort(key=lambda p: -((p["season_stats"].get("goals") or 0) + 0.7 * (p["season_stats"].get("assists") or 0)
                              + 0.05 * (p["season_stats"].get("shots") or 0)))
    gks = sorted([p for p in squad if p.get("goalkeeper")], key=lambda p: -(p["season_stats"].get("starts") or p["season_stats"].get("appearances") or 0))
    return [p["name"] for p in rows[:n]], (gks[0]["name"] if gks else None)


# ── venue + coordinates ──────────────────────────────────────────────────────────────────
def geocode(city, country=None):
    cache = C.read_json(GEO, {}) or {}
    k = f"{city}|{country}"
    if k in cache:
        return cache[k]
    out = None
    try:
        from urllib.parse import quote
        d = C.get_json(f"https://geocoding-api.open-meteo.com/v1/search?name={quote(city)}&count=5&language=en&format=json")
        res = d.get("results") or []
        if country:
            cn = {"england": "united kingdom", "scotland": "united kingdom", "wales": "united kingdom",
                  "northern ireland": "united kingdom", "czech republic": "czechia", "turkey": "türkiye"}.get(country.lower(), country.lower())
            res = [x for x in res if cn in (x.get("country") or "").lower() or (x.get("country") or "").lower() in cn]
        if res:
            out = {"lat": round(res[0]["latitude"], 3), "lon": round(res[0]["longitude"], 3), "tz": res[0].get("timezone"),
                   "country": res[0].get("country"), "source": "open-meteo geocoding (city level)"}
    except Exception:                                   # noqa: BLE001
        out = None
    cache[k] = out
    C.write_json(GEO, cache)
    return out


CITY_FALLBACK = {   # clubs with no ESPN home fixture on file yet: home city (used only for coordinates)
    "kairat_almaty": ("Almaty", "Kazakhstan"), "lincoln_red_imps": ("Gibraltar", "Gibraltar"),
    "inter_d_escaldes": ("Andorra la Vella", "Andorra"), "iberia_1999": ("Tbilisi", "Georgia"),
    "jablonec": ("Jablonec nad Nisou", "Czechia"), "kauno_zalgiris": ("Kaunas", "Lithuania"),
    "red_star_belgrade": ("Belgrade", "Serbia"), "borac_banja_luka": ("Banja Luka", "Bosnia and Herzegovina"),
}


def _city(c):
    return re.split(r"[/(]", c or "")[0].strip() or None


def venue(comp_slug, tid, dom=None, key=None, slugs=None):
    """Home venue from the club's ESPN schedules (European comp, domestic league, UEFA qualifying):
    stadium, city, country + Open-Meteo coordinates (city level)."""
    slugs = slugs or [comp_slug, dom, "uefa.champions_qual", "uefa.europa_qual", "uefa.europa.conf_qual"]
    for slug in [s for s in slugs if s]:
        try:
            d = C.get_json(f"{ESPN}/{slug}/teams/{tid}/schedule")
        except Exception:                               # noqa: BLE001
            continue
        for e in d.get("events") or []:
            c = (e.get("competitions") or [{}])[0]
            home = [t for t in c.get("competitors") or [] if t.get("homeAway") == "home"]
            if not home or str((home[0].get("team") or {}).get("id")) != str(tid) or c.get("neutralSite"):
                continue
            v = c.get("venue") or {}
            ad = v.get("address") or {}
            if not v.get("fullName"):
                continue
            city = _city(ad.get("city"))
            g = (geocode(city, ad.get("country")) if city else None) or geocode(v["fullName"], ad.get("country"))
            if not g and key in CITY_FALLBACK:
                g = geocode(*CITY_FALLBACK[key])
            return {"stadium": v.get("fullName"), "city": city, "country": ad.get("country"),
                    "lat": (g or {}).get("lat"), "lon": (g or {}).get("lon"), "tz": (g or {}).get("tz"),
                    "roof": "open", "surface": "grass", "dims": [105, 68], "coord_source": (g or {}).get("source"),
                    "venue_source": f"espn schedule {slug}"}
    if key in CITY_FALLBACK:
        city, country = CITY_FALLBACK[key]
        g = geocode(city, country)
        return {"stadium": None, "city": city, "country": country, "lat": (g or {}).get("lat"), "lon": (g or {}).get("lon"),
                "tz": (g or {}).get("tz"), "roof": "open", "surface": "grass", "dims": [105, 68],
                "coord_source": (g or {}).get("source"), "venue_source": "home city (no ESPN home fixture yet)"}
    return None


def _write_colors(rows):
    f = C.SHARED / "colors.json"
    col = C.read_json(f, {}) or {}
    for tid, (color, alt, abbr, name) in rows.items():
        if color and tid not in col:
            col[tid] = {"color": color, "alt": alt, "abbr": abbr, "name": name}
    C.write_json(f, col)


# ── light club builder ───────────────────────────────────────────────────────────────────
def build_europe(only=None):
    import sc_strength as ST
    P = ST.participants()
    have = full_ids()
    comps_of = {}
    for short, ids in P["comps"].items():
        for t in ids:
            comps_of.setdefault(t, []).append(short)
    made, colors, errs = [], {}, []
    for tid, t in P["teams"].items():
        colors[tid] = (t.get("color"), t.get("alt"), t.get("abbr"), t.get("name"))
        if tid in have and have[tid][0] != "europe":
            continue                                   # club already modelled at full detail
        key = slugify(t.get("name"))
        if only and key not in only:
            continue
        comp_slug = next(s for s, (sh, _) in COMP.items() if sh == comps_of[tid][0])
        dom = t.get("league_slug") if t.get("league_slug") and not str(t.get("league_slug")).startswith("uefa.") else None
        squad = []
        for slug in [s for s in (dom, comp_slug) if s]:
            try:
                squad = roster(slug, tid, "europe", key)
                if squad:
                    src = slug
                    break
            except Exception as e:                      # noqa: BLE001
                errs.append(f"{t.get('name')} roster {slug}: {type(e).__name__}")
        kp, gk = key_players(squad) if squad else ([], None)
        old = C.read_json(C.DATA / "europe" / key / "team.json", {}) or {}
        ven = old.get("venue") if (old.get("venue") or {}).get("lat") is not None else venue(comp_slug, tid, dom, key)
        doc = {"team_key": key, "league": "europe", "tier": "light", "display_name": t.get("name"), "abbrev": t.get("abbr"),
               "espn_team_id": tid, "espn_slug": t.get("slug"), "domestic_league": dom, "domestic_league_name": t.get("league_name"),
               "comps": comps_of.get(tid, []), "squad": squad, "roster": [{"name": p["name"], "position": p["position"]} for p in squad],
               "roster_size": len(squad), "roster_source": src if squad else None, "key_players": kp, "keeper": gk,
               "venue": ven, "schedule": [], "roster_last_synced": datetime.now(timezone.utc).isoformat(),
               "note": "light tier: ESPN roster + domestic stats; strength from sc_strength (ESPN results, EPL frame)"}
        C.write_json(C.DATA / "europe" / key / "team.json", doc)
        made.append(key)
    _write_colors(colors)
    return {"light_clubs": len(made), "errors": errs[:10], "full_detail": sum(1 for t in P["teams"] if t in have and have[t][0] != "europe")}


# ── domestic cups: on-demand quick ratings ───────────────────────────────────────────────
def quick_rating(tid, name=None, league_slug=None):
    """-> {att, def, source} in the EPL frame. Strength-model rating if the club has >= 5 ESPN results,
    else the mean of its tier (league slug), else a tier prior. Cached in quick_ratings.json."""
    import sc_strength as ST
    R = ST.ratings()
    cache = C.read_json(QUICK, {}) or {}
    t = (R.get("teams") or {}).get(str(tid))
    if t and t.get("n", 0) >= 5:
        out = {"att": t["att"], "def": t["def"], "source": f"strength model ({t['n']} ESPN results, {t['league']})", "form": t.get("form")}
    else:
        L = league_slug or (t or {}).get("league")
        tm = (R.get("tier_mean_logstr") or {}).get(L)
        if tm is None:
            tier = ST.LOWER.get(L) or (5 if L in (None, "cup-only") else 3)
            tm, src = TIER_PRIOR.get(tier, -1.45), f"tier prior (tier {tier})"
        else:
            src = f"tier mean ({L})"
        if t and t.get("n"):                              # a few results: shrink them onto the tier mean
            w = t["n"] / (t["n"] + 5.0)
            lg_ = w * (math.log(t["att"]) - math.log(t["def"])) + (1 - w) * tm
            src += f" + {t['n']} results"
        else:
            lg_ = tm
        out = {"att": round(math.exp(lg_ / 2), 4), "def": round(math.exp(-lg_ / 2), 4), "source": src, "form": (t or {}).get("form")}
    out["name"] = name or (t or {}).get("name"); out["built"] = C.now_et().isoformat()
    cache[str(tid)] = out
    C.write_json(QUICK, cache)
    return out


def synthetic_squad(team_key, abbr, n=20):
    """No ESPN roster (non-league / amateur side): position-template squad so the engine can run."""
    shape = ["G"] * 2 + ["D"] * 7 + ["M"] * 7 + ["F"] * 4
    return [{"name": f"{abbr} {pos}{i + 1}", "slug": f"{team_key}_{pos.lower()}{i + 1}", "espn_player_id": None, "position": pos,
             "goalkeeper": pos == "G", "age": 26, "status": {"name": "Active"}, "injuries": [], "season_stats": {},
             "synthetic": True} for i, pos in enumerate(shape[:n])]


def ensure_cup_club(tid, name, abbr=None, cup_slug=None, force=False):
    """Create data\\cups\\<club> for a minor club in a domestic-cup fixture (cached; refreshed after 7 days)."""
    have = full_ids()
    if str(tid) in have and have[str(tid)][0] != "cups":
        return have[str(tid)]
    key = slugify(name)
    f = C.DATA / "cups" / key / "team.json"
    old = C.read_json(f, {}) or {}
    if old and not force and (C.now_et() - (C.to_et(old.get("built")) or C.now_et() - timedelta(days=99))).days < 7:
        return ("cups", key)
    import sc_strength as ST
    t = (ST.ratings().get("teams") or {}).get(str(tid)) or {}
    lslug = t.get("league")
    squad = []
    for slug in [s for s in (lslug, cup_slug) if s and s not in ("cup-only", "uefa-only")]:
        try:
            squad = roster(slug, tid, "cups", key)
            if squad:
                break
        except Exception:                               # noqa: BLE001
            continue
    synth = not squad
    if synth:
        squad = synthetic_squad(key, (abbr or name[:3]).upper())
    qr = quick_rating(tid, name, lslug)
    kp, gk = key_players(squad) if not synth else ([], None)
    doc = {"team_key": key, "league": "cups", "tier": "quick", "display_name": name, "abbrev": abbr or name[:3].upper(),
           "espn_team_id": str(tid), "domestic_league": lslug, "squad": squad, "roster": [{"name": p["name"], "position": p["position"]} for p in squad],
           "roster_size": len(squad), "synthetic_squad": synth, "quick_rating": qr, "key_players": kp, "keeper": gk,
           "venue": (old.get("venue") if (old.get("venue") or {}).get("lat") is not None and not force
                     else venue(cup_slug, tid, key=key, slugs=_cup_venue_slugs(lslug, cup_slug))),
           "schedule": [], "built": C.now_et().isoformat()}
    C.write_json(f, doc)
    return ("cups", key)


def _cup_venue_slugs(lslug, cup_slug):
    """Domestic league schedules first (cup ties can be moved), then the cup itself."""
    import sc_strength as ST
    dom = lslug if lslug not in (None, "cup-only", "uefa-only") else None
    cc = (dom or cup_slug or "").split(".")[0]
    same = [s for s in [f"{cc}.1"] + list(ST.LOWER) if s.startswith(cc + ".") and s != dom]
    return [dom] + same + [cup_slug]


def scan_cups(days=21, force=False):
    """Build quick-rated cup clubs for every upcoming domestic-cup fixture involving an unknown club."""
    import sc_data as D
    made = []
    now = C.now_et()
    for f in D.cup_fixtures():
        if f.get("slug") not in CUP_SHORT or f.get("completed"):
            continue
        d = C.to_et(f.get("date"))
        if not d or (d - now).days > days:
            continue
        have = full_ids()
        for s in ("home", "away"):
            t = f.get(s) or {}
            if str(t.get("id")) not in have or have[str(t.get("id"))][0] == "cups":
                made.append(ensure_cup_club(t.get("id"), t.get("name"), t.get("abbr"), f.get("slug"), force))
    return {"cup_clubs": len(made), "clubs": made[:20]}


# ── competition formats, labels, ties ────────────────────────────────────────────────────
def _stage(f):
    s = (f.get("stage") or "").lower()
    if "league" in s or "group" in s:
        return "league"
    if "playoff" in s or "play-off" in s or "knockout-round" in s:
        return "playoff"
    if "16" in s:
        return "r16"
    if "quarter" in s:
        return "qf"
    if "semi" in s:
        return "sf"
    if "final" in s:
        return "final"
    if "qual" in s:
        return "qual"
    return s or "round"


STAGE_LABEL = {"league": "LEAGUE PHASE", "playoff": "KNOCKOUT PLAYOFF", "r16": "ROUND OF 16", "qf": "QUARTER-FINAL",
               "sf": "SEMI-FINAL", "final": "FINAL", "qual": "QUALIFYING"}


def matchday(f, fixtures):
    """League-phase matchday number: rank of this fixture's match week among the comp's league-phase weeks."""
    same = sorted({(C.to_et(x["date"]) - timedelta(days=C.to_et(x["date"]).weekday())).date()
                   for x in fixtures if x.get("slug") == f.get("slug") and _stage(x) == "league" and C.to_et(x.get("date"))})
    wk = (C.to_et(f["date"]) - timedelta(days=C.to_et(f["date"]).weekday())).date()
    return same.index(wk) + 1 if wk in same else None


def first_leg(f, fixtures):
    """For a two-legged tie: the earlier meeting of the same pair in the same comp + stage."""
    pair = {str(f["home"]["id"]), str(f["away"]["id"])}
    prev = [x for x in fixtures if x.get("slug") == f.get("slug") and x["id"] != f["id"] and _stage(x) == _stage(f)
            and {str(x["home"]["id"]), str(x["away"]["id"])} == pair and (x.get("date") or "") < (f.get("date") or "")]
    return sorted(prev, key=lambda x: x["date"])[-1] if prev else None


def league_phase_points(short, team_id, fixtures=None):
    """Points so far in the UCL/UEL/UECL league phase (completed matches in fixtures_cups.json)."""
    import sc_data as D
    slug = next((s for s, (sh, _) in COMP.items() if sh == short), None)
    if not slug:
        return None
    pts = n = 0
    for f in fixtures if fixtures is not None else D.cup_fixtures():
        if f.get("slug") != slug or not f.get("completed") or _stage(f) != "league":
            continue
        for s, o in (("home", "away"), ("away", "home")):
            if str(f[s]["id"]) == str(team_id):
                g, ga = f[s].get("goals") or 0, f[o].get("goals") or 0
                pts += 3 if g > ga else 1 if g == ga else 0; n += 1
    return pts if n else None


# ── league-phase tables (2026-10-18): ESPN standings, refreshed daily by the updater ──────────
TABLES = C.SHARED / "euro_tables.json"
STANDINGS = "https://site.api.espn.com/apis/v2/sports/soccer/{slug}/standings"
EURO_LINES = {"top 8": 8, "playoff spots": 24}       # 1-8 straight to the R16, 9-24 knockout playoff, 25-36 out
LP_MATCHDAYS = 8


def fetch_tables(slugs=None):
    """UCL / UEL / UECL league-phase tables -> euro_tables.json {short: {season, updated, rows[pos, id, name, p, w, d, l, gf, ga, gd, pts]}}."""
    import json as _json
    import urllib.request as _u
    out = C.read_json(TABLES, {}) or {}
    res = {}
    for slug, (short, name) in COMP.items():
        if slugs and slug not in slugs:
            continue
        try:
            req = _u.Request(STANDINGS.format(slug=slug), headers={"User-Agent": "Mozilla/5.0 (line_bookie soccer)"})
            d = _json.load(_u.urlopen(req, timeout=25))
        except Exception as e:                          # noqa: BLE001
            res[short] = f"error {type(e).__name__}"
            continue
        rows = []

        def walk(x):
            if isinstance(x, dict):
                st = x.get("standings")
                if isinstance(st, dict):
                    for e in st.get("entries") or []:
                        v = {s.get("name"): s.get("value") for s in e.get("stats") or []}
                        tm = e.get("team") or {}
                        rows.append({"id": str(tm.get("id")), "name": tm.get("displayName"), "abbr": tm.get("abbreviation"),
                                     "p": int(v.get("gamesPlayed") or 0), "w": int(v.get("wins") or 0), "d": int(v.get("ties") or 0),
                                     "l": int(v.get("losses") or 0), "gf": int(v.get("pointsFor") or 0), "ga": int(v.get("pointsAgainst") or 0),
                                     "gd": int(v.get("pointDifferential") or 0), "pts": int(v.get("points") or 0),
                                     "rank": int(v.get("rank") or 0) or None})
                for vv in x.values():
                    walk(vv)
            elif isinstance(x, list):
                for vv in x:
                    walk(vv)
        walk(d)
        if not rows:
            res[short] = "no rows"
            continue
        rows.sort(key=lambda r: (r["rank"] or 99, -r["pts"], -r["gd"], -r["gf"]))
        for i, r in enumerate(rows):
            r["pos"] = i + 1
        season = ((d.get("seasons") or [{}])[0] or {}).get("displayName") or (d.get("season") or {}).get("displayName")
        out[short] = {"slug": slug, "comp": name, "season": season, "updated": C.now_et().isoformat(), "rows": rows}
        res[short] = len(rows)
    C.write_json(TABLES, out)
    return res


def table(short):
    return ((C.read_json(TABLES, {}) or {}).get(short) or {}).get("rows") or []


def short_for(comp):
    """'Champions League' / 'UEFA Champions League' / 'UCL ...' -> 'UCL' (None for domestic cups)."""
    c = str(comp or "")
    for slug, (short, name) in COMP.items():
        if name.lower() in c.lower() or c.upper().startswith(short):
            return short
    return None


def euro_objective(short, club, rows=None):
    """League-phase aim for one club: top 8 (straight to the R16), playoff spots (9-24), or out (25+).
    -> {goal, pos, gap, text, live, dead}; live = within 3 pts of a line with games left; dead = nothing left
    to change (top 8 locked, or can't reach 24th). Stakes only count from MD6 on (<= 3 games left), like the
    domestic races only count late in the season."""
    rows = rows if rows is not None else table(short)
    me = next((r for r in rows if r["id"] == str(club.get("espn_id"))), None)
    if not me:
        return None
    left = max(0, LP_MATCHDAYS - me["p"])
    pos, pts = me["pos"], me["pts"]
    p8 = rows[7]["pts"] if len(rows) >= 8 else 0
    p9 = rows[8]["pts"] if len(rows) >= 9 else 0
    p24 = rows[23]["pts"] if len(rows) >= 24 else 0
    p25 = rows[24]["pts"] if len(rows) >= 25 else 0
    ab = club.get("abbr") or me.get("abbr")
    if pos <= 8:
        gap = pts - p9
        goal, txt = "top 8", f"{ab} {ordn(pos)} in the {short} league phase, {gap} pt{'s' if gap != 1 else ''} clear of 9th"
        live = gap <= 3 and 0 < left <= 3
        dead = left == 0 or gap > 3 * left
    elif pos <= 24:
        up, down = p8 - pts, pts - p25
        goal = "top 8" if up <= 3 + left else "playoff spots"
        txt = (f"{ab} {ordn(pos)} in the {short} league phase, " + (f"{up} off the top 8" if up else "level on points with 8th") if goal == "top 8"
               else f"{ab} {ordn(pos)} in the {short} league phase, {down} clear of 25th")
        live = 0 < left <= 3 and (up <= 3 or down <= 3)
        dead = left == 0 or (up > 3 * left and down > 3 * left)
    else:
        gap = p24 - pts
        goal, txt = "playoff spots", f"{ab} {ordn(pos)} in the {short} league phase, {gap} off 24th"
        live = 0 < left <= 3 and gap <= 3
        dead = left == 0 or gap > 3 * left
    return {"goal": goal, "pos": pos, "gap": None, "pts": pts, "left": left, "text": txt, "live": bool(live),
            "dead": bool(dead), "comp": short, "euro": True}


def ordn(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def comp_info(f, fixtures=None):
    """-> {comp, short, stage, label, knockout, neutral, leg, first_leg{home,away}, agg_label} for a cup/Euro fixture."""
    import sc_data as D
    fixtures = fixtures if fixtures is not None else D.cup_fixtures()
    slug = f.get("slug")
    st = _stage(f)
    if slug in COMP:
        short = COMP[slug][0]
        out = {"comp": COMP[slug][1], "short": short, "stage": st, "neutral": bool(f.get("neutral")) or st == "final"}
        if st == "league":
            md = matchday(f, fixtures)
            out.update({"knockout": False, "leg": None, "label": f"{short} LEAGUE PHASE" + (f" MD{md}" if md else "")})
        elif st == "final":
            out.update({"knockout": True, "leg": None, "neutral": True, "label": f"{short} FINAL"})
        else:
            fl = first_leg(f, fixtures)
            if fl and fl.get("completed"):
                # first-leg goals from the 2nd-leg home side's point of view
                hg = fl["home"]["goals"] if str(fl["home"]["id"]) == str(f["home"]["id"]) else fl["away"]["goals"]
                ag = fl["away"]["goals"] if str(fl["home"]["id"]) == str(f["home"]["id"]) else fl["home"]["goals"]
                out.update({"knockout": True, "leg": 2, "first_leg": {"home": int(hg or 0), "away": int(ag or 0)},
                            "label": f"{short} {STAGE_LABEL.get(st, st.upper())} 2ND LEG, AGG {int(hg or 0)}-{int(ag or 0)}"})
            elif fl:
                out.update({"knockout": True, "leg": 2, "label": f"{short} {STAGE_LABEL.get(st, st.upper())} 2ND LEG"})
            else:
                out.update({"knockout": False, "leg": 1, "label": f"{short} {STAGE_LABEL.get(st, st.upper())} 1ST LEG"})
        return out
    if slug in CUP_SHORT:
        rnd = (f.get("stage") or "").replace("-", " ").upper()
        return {"comp": f.get("comp"), "short": CUP_SHORT[slug], "stage": st, "knockout": True, "leg": None,
                "neutral": bool(f.get("neutral")), "label": f"{CUP_SHORT[slug]}" + (f" {rnd}" if rnd and rnd not in ("ROUND",) else "")}
    return {"comp": f.get("comp"), "short": (f.get("comp") or "CUP").upper(), "stage": st, "knockout": bool(f.get("knockout")),
            "leg": None, "neutral": bool(f.get("neutral")), "label": (f.get("comp") or "CUP").upper()}


def main(argv):
    cmd = argv[0] if argv else "all"
    if cmd in ("europe", "all"):
        print(build_europe(), flush=True)
    if cmd in ("cups", "all"):
        print(scan_cups(), flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
