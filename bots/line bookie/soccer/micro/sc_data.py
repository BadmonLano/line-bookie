# -*- coding: utf-8 -*-
r"""
sc_data.py - soccer data fetchers (2026-10-17). Writes flat files into soccer\data\_shared\.

  understat <lg> <year>     Understat league JSON (teams xG history, player xG/xA/shots/KP)
                            EPL, La Liga, Bundesliga, Ligue 1 (+ Serie A, RFPL for transfers)
  matches <lg> <season>     ESPN monthly scoreboards -> per-match team stats (shots, SOT,
                            corners, fouls, possession, cards, goals with minutes)
  cups                      ESPN fixtures for cups + European/CONCACAF comps (this month + 2)
  lineup <slug> <event>     ESPN summary -> starters/bench/formation (pre-kickoff lineups)
  final <slug> <event>      ESPN summary -> final score + team stats (autopsy)

Season keys: Europe '2025-26' (Understat year 2025), MLS '2025'.
"""
import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C

ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer"


# ── Understat ────────────────────────────────────────────────────────────────────────────
def us_file(us_name, year):
    return C.SHARED / f"understat_{us_name}_{year}.json"


def fetch_understat(us_name, year):
    if not C.source_on("understat"):
        return {"skipped": "data_sources.understat is false (ESPN-only mode)"}
    url = f"https://understat.com/getLeagueData/{us_name}/{year}"
    hdr = {"X-Requested-With": "XMLHttpRequest", "Referer": f"https://understat.com/league/{us_name}/{year}"}
    d = C.get_json(url, hdr, throttle=1.0)
    teams = {}
    for t in (d.get("teams") or {}).values():
        teams[t["title"]] = [{k: h.get(k) for k in ("h_a", "xG", "xGA", "npxG", "npxGA", "scored", "missed",
                                                     "result", "date", "deep", "deep_allowed")}
                             | {"ppda": (h.get("ppda") or {}), "ppda_allowed": (h.get("ppda_allowed") or {})}
                             for h in t.get("history", [])]
    players = []
    for p in d.get("players") or []:
        players.append({"id": p.get("id"), "name": p.get("player_name"), "team": p.get("team_title"),
                        "pos": p.get("position"), "games": int(p.get("games") or 0), "min": int(p.get("time") or 0),
                        "g": int(p.get("goals") or 0), "npg": int(p.get("npg") or 0), "a": int(p.get("assists") or 0),
                        "xg": float(p.get("xG") or 0), "npxg": float(p.get("npxG") or 0), "xa": float(p.get("xA") or 0),
                        "sh": int(p.get("shots") or 0), "kp": int(p.get("key_passes") or 0),
                        "yc": int(p.get("yellow_cards") or 0), "rc": int(p.get("red_cards") or 0)})
    dates = [{"id": x.get("id"), "done": bool(x.get("isResult")), "dt": x.get("datetime"),
              "h": (x.get("h") or {}).get("title"), "a": (x.get("a") or {}).get("title"),
              "hg": (x.get("goals") or {}).get("h"), "ag": (x.get("goals") or {}).get("a"),
              "hxg": (x.get("xG") or {}).get("h"), "axg": (x.get("xG") or {}).get("a")} for x in d.get("dates") or []]
    out = {"source": "understat", "league": us_name, "year": year, "fetched": C.now_et().isoformat(),
           "teams": teams, "players": players, "dates": dates}
    C.write_json(us_file(us_name, year), out, indent=None)
    return {"players": len(players), "teams": len(teams), "results": sum(1 for x in dates if x["done"])}


# ── ESPN match stats ─────────────────────────────────────────────────────────────────────
def match_file(league, season):
    return C.SHARED / f"matches_{league}_{season}.json"


def season_months(league, season):
    if league == "mls":
        y = int(season)
        return [f"{y}{m:02d}" for m in range(2, 13)]
    y = int(season[:4])
    return [f"{y}{m:02d}" for m in range(7, 13)] + [f"{y + 1}{m:02d}" for m in range(1, 7)]


def parse_event(e):
    c = (e.get("competitions") or [{}])[0]
    st = (e.get("status") or {}).get("type") or {}
    row = {"id": e.get("id"), "date": e.get("date"), "name": e.get("shortName") or e.get("name"),
           "season_type": (e.get("season") or {}).get("slug"), "status": st.get("name"),
           "completed": bool(st.get("completed")), "detail": st.get("detail"),
           "neutral": bool(c.get("neutralSite"))}
    ids = {}
    for t in c.get("competitors") or []:
        s = {x.get("name"): x.get("displayValue") for x in t.get("statistics") or []}
        f = lambda k: (float(s[k]) if s.get(k) not in (None, "") else None)
        side = t.get("homeAway")
        tm = t.get("team") or {}
        ids[tm.get("id")] = side
        row[side] = {"id": tm.get("id"), "name": tm.get("displayName"), "abbr": tm.get("abbreviation"),
                     "goals": int(t.get("score") or 0) if t.get("score") not in (None, "") else None,
                     "shots": f("totalShots"), "sot": f("shotsOnTarget"), "corners": f("wonCorners"),
                     "fouls": f("foulsCommitted"), "poss": f("possessionPct"), "yc": 0, "rc": 0, "goals_log": [],
                     "cards_log": []}
    for x in c.get("details") or []:
        ty = (x.get("type") or {}).get("text", "")
        side = ids.get((x.get("team") or {}).get("id"))
        if side not in ("home", "away"):
            continue
        if ty in ("Yellow Card", "Red Card"):
            row[side]["yc" if ty == "Yellow Card" else "rc"] += 1
            who = [a.get("displayName") for a in x.get("athletesInvolved") or []]
            row[side]["cards_log"].append({"min": (x.get("clock") or {}).get("displayValue"), "by": who[0] if who else None,
                                           "card": "Y" if ty == "Yellow Card" else "R"})
        elif x.get("scoringPlay"):
            who = [a.get("displayName") for a in x.get("athletesInvolved") or []]
            row[side]["goals_log"].append({"min": (x.get("clock") or {}).get("displayValue"),
                                           "by": who[0] if who else None, "pen": bool(x.get("penaltyKick")),
                                           "og": bool(x.get("ownGoal"))})
    return row


def fetch_matches(league, season, months=None):
    slug = C.LEAGUES[league]["espn"]
    old = C.read_json(match_file(league, season), {}) or {}
    rows = {m["id"]: m for m in old.get("matches", [])}
    today = C.now_et().strftime("%Y%m")
    for ym in months or season_months(league, season):
        if ym > today:
            break
        try:
            d = C.get_json(f"{ESPN}/{slug}/scoreboard?dates={ym}&limit=500")
        except Exception as e:                          # noqa: BLE001
            C.log(f"matches {league} {ym}: {type(e).__name__}", "updater.log")
            continue
        for e in d.get("events") or []:
            r = parse_event(e)
            if r.get("home") and r.get("away"):
                rows[r["id"]] = r
    ms = sorted(rows.values(), key=lambda r: r["date"] or "")
    C.write_json(match_file(league, season), {"league": league, "season": season, "fetched": C.now_et().isoformat(),
                                              "matches": ms}, indent=None)
    return {"matches": len(ms), "completed": sum(1 for m in ms if m["completed"])}


def load_matches(league, season):
    return (C.read_json(match_file(league, season), {}) or {}).get("matches", [])


# ── cups / European comps fixtures ───────────────────────────────────────────────────────
CUPS_FILE = C.SHARED / "fixtures_cups.json"


def fetch_cups(months_ahead=2):
    d0 = C.now_et().date()
    months = []
    for i in range(-1, months_ahead + 1):
        y, m = d0.year, d0.month + i
        while m > 12:
            y, m = y + 1, m - 12
        while m < 1:
            y, m = y - 1, m + 12
        months.append(f"{y}{m:02d}")
    out, errs = {}, []
    for slug, (label, ko) in C.CUPS.items():
        for ym in months:
            try:
                d = C.get_json(f"{ESPN}/{slug}/scoreboard?dates={ym}&limit=300")
            except Exception as e:                      # noqa: BLE001
                errs.append(f"{slug}:{ym}:{type(e).__name__}")
                continue
            for e in d.get("events") or []:
                r = parse_event(e)
                if not (r.get("home") and r.get("away")):
                    continue
                stage = (e.get("season") or {}).get("slug") or ""
                r.update({"comp": label, "slug": slug,
                          "knockout": ko and "league-phase" not in stage and "group" not in stage, "stage": stage})
                out[r["id"]] = r
    rows = sorted(out.values(), key=lambda r: r["date"] or "")
    C.write_json(CUPS_FILE, {"fetched": C.now_et().isoformat(), "fixtures": rows, "errors": errs[:20]}, indent=None)
    return {"fixtures": len(rows), "errors": len(errs)}


def cup_fixtures():
    return (C.read_json(CUPS_FILE, {}) or {}).get("fixtures", [])


# ── lineups + finals (ESPN summary) ──────────────────────────────────────────────────────
def summary(slug, event_id):
    return C.get_json(f"{ESPN}/{slug}/summary?event={event_id}")


def lineup(slug, event_id):
    d = summary(slug, event_id)
    out = {}
    for r in d.get("rosters") or []:
        side = r.get("homeAway")
        xi, bench, codes = [], [], {}
        for p in r.get("roster") or []:
            nm = (p.get("athlete") or {}).get("displayName")
            (xi if p.get("starter") else bench).append(nm)
            if p.get("starter") and nm:
                codes[nm] = (p.get("position") or {}).get("abbreviation")     # slot code (CD-L, LM, AM-R ...)
        if side:
            out[side] = {"team_id": (r.get("team") or {}).get("id"), "formation": r.get("formation"),
                         "xi": [x for x in xi if x], "bench": [x for x in bench if x], "codes": codes}
    return out


def final(slug, event_id):
    d = summary(slug, event_id)
    comp = ((d.get("header") or {}).get("competitions") or [{}])[0]
    st = ((comp.get("status") or {}).get("type") or {})
    res = {"completed": bool(st.get("completed")), "status": st.get("name")}
    for t in comp.get("competitors") or []:
        res[t.get("homeAway")] = {"id": (t.get("team") or {}).get("id"), "goals": int(t.get("score") or 0)
                                  if str(t.get("score") or "").isdigit() else None}
    for t in (d.get("boxscore") or {}).get("teams") or []:
        side = "home" if (t.get("team") or {}).get("id") == (res.get("home") or {}).get("id") else "away"
        s = {x.get("name"): x.get("displayValue") for x in t.get("statistics") or []}
        for k, n in (("shots", "totalShots"), ("sot", "shotsOnTarget"), ("corners", "wonCorners"),
                     ("poss", "possessionPct"), ("yc", "yellowCards"), ("rc", "redCards")):
            try:
                res.setdefault(side, {})[k] = float(s.get(n))
            except (TypeError, ValueError):
                pass
    return res


# ── team colours (cards) ─────────────────────────────────────────────────────────────────
COLORS_FILE = C.SHARED / "colors.json"


def fetch_colors():
    out = C.read_json(COLORS_FILE, {}) or {}
    for lg, meta in C.LEAGUES.items():
        if not meta.get("espn"):
            continue                                    # light tiers: colours come from sc_europe
        try:
            d = C.get_json(f"{ESPN}/{meta['espn']}/teams")
        except Exception:                               # noqa: BLE001
            continue
        for sp in d.get("sports") or []:
            for L in sp.get("leagues") or []:
                for t in L.get("teams") or []:
                    t = t.get("team") or {}
                    out[str(t.get("id"))] = {"color": t.get("color"), "alt": t.get("alternateColor"),
                                             "abbr": t.get("abbreviation"), "name": t.get("displayName")}
    C.write_json(COLORS_FILE, out)
    return {"teams": len(out)}


def main(argv):
    cmd = argv[0] if argv else "help"
    if cmd == "understat":
        print(fetch_understat(argv[1], int(argv[2])))
    elif cmd == "matches":
        print(fetch_matches(argv[1], argv[2]))
    elif cmd == "cups":
        print(fetch_cups())
    elif cmd == "colors":
        print(fetch_colors())
    elif cmd == "lineup":
        print(lineup(argv[1], argv[2]))
    elif cmd == "final":
        print(final(argv[1], argv[2]))
    elif cmd == "all":                                  # first build: last season + current
        for lg in C.LEAGUE_ORDER:
            us = C.LEAGUES[lg]["us"]
            if us:
                for y in (2025, 2026):
                    print(lg, y, fetch_understat(us, y), flush=True)
            seasons = ["2025", "2026"] if lg == "mls" else ["2025-26", "2026-27"]
            for s in seasons:
                print(lg, s, fetch_matches(lg, s), flush=True)
        for us in C.US_EXTRA:
            print(us, 2025, fetch_understat(us, 2025), flush=True)
        print("cups", fetch_cups(), flush=True)
        print("colors", fetch_colors(), flush=True)
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
