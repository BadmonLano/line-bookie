# -*- coding: utf-8 -*-
r"""
sc_squad.py - current squads, transfer windows, signing usage, attendance (2026-10-17, Phase 4b).

Why: ESPN's /teams/<id>/roster can be stale (e.g. Moussa Diaby still listed at Leverkusen), and
Understat only knows who played. The current squad is rebuilt from ESPN MATCHDAY SQUADS (starters +
bench of every completed match this season, league + cups) cross-checked against the ESPN roster and
Understat:
  keep     on the ESPN roster and (in a matchday squad this season, or injured/suspended, or with the
           club last season, or the club has played < 3 matches)
  add      in a matchday squad for the club this season but missing from the roster (new signing /
           academy call-up)
  drop     on the roster but in no matchday squad this season while the club has played >= 3, not
           injured, not with the club last season (Understat/ESPN), or seen in another club's squad
Last season's numbers stay only as the prior for players still at the club (sc_model rates whoever
is in squad_current.json).
Transfer windows: arrivals = current-squad players whose last club (last season's Understat team /
matchday squads) was elsewhere; departures = last season's regulars for the club not in the current
squad. Signing usage = starts / apps / est. minutes for the club since arriving.
Attendance: per home match (ESPN gameInfo), for sc_atmos.

  python sc_squad.py fetch [lg|all]     ESPN summaries for completed matches (cached, incremental)
  python sc_squad.py build [lg|all]     write data\<lg>\<club>\squad_current.json + transfers.json
  python sc_squad.py audit              stale counts (roster vs current squad) for all clubs
"""
import re
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C
import sc_data as D

ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer"


def seasons(league):
    import sc_model as M
    return M.season_pair(league)


def sum_file(league, season):
    return C.SHARED / f"summaries_{league}_{season}.json"


_SHOT = re.compile(r"^(Attempt (missed|saved|blocked)|Goal!)[^.]*\.?\s*(.*)$")
_WHO = re.compile(r"^(.*?) \(([^)]+)\)\s*(.*)$")


def parse_comment(text):
    """ESPN (Opta-style) commentary line -> compact event or None.
    shot: {k:'shot', p, team, res(goal|saved|missed|blocked|post), body(R|L|H|O), loc(close|six|box|out),
           sit(open|corner|fk|dfk|pen|fast|set), ast, at(cross|through|head|cutback|set|None)}"""
    t = (text or "").strip()
    if t.startswith("Goal!") or t.startswith("Attempt"):
        res = "goal" if t.startswith("Goal!") else ("saved" if "saved" in t[:16] else "blocked" if "blocked" in t[:16] else "missed")
        body = t.split(". ", 1)[1] if t.startswith("Goal!") and ". " in t else t[t.find(". ") + 2:] if ". " in t else t
        if t.startswith("Goal!"):                       # 'Goal! A 1, B 0. Player (Team) ...'
            parts = t.split(". ")
            body = ". ".join(parts[1:]) if len(parts) > 1 else t
        m = _WHO.match(body)
        if not m:
            return None
        who, team, rest = m.group(1), m.group(2), m.group(3)
        low = rest.lower()
        b = "H" if low.startswith("header") else "R" if "right footed" in low else "L" if "left footed" in low else "O"
        loc = ("close" if "very close range" in low else "six" if "six yard box" in low else
               "out" if ("outside the box" in low or "more than 35 yards" in low or "long range" in low) else "box")
        if "penalty" in low and ("converts the penalty" in low or "penalty saved" in low or "penalty missed" in low or "from the penalty spot" in low):
            sit = "pen"
        elif "direct free kick" in low:
            sit = "dfk"
        elif "following a corner" in low:
            sit = "corner"
        elif "set piece situation" in low or "following a free kick" in low:
            sit = "set"
        elif "fast break" in low:
            sit = "fast"
        else:
            sit = "open"
        if "hits the" in low and ("post" in low or "bar" in low):
            res = "post" if res != "goal" else res
        ast = at = None
        am = re.search(r"Assisted by (.+?)(?: with | following |\.|$)", rest)
        if am:
            ast = am.group(1).strip()
            at = ("cross" if "with a cross" in low else "through" if "through ball" in low else "head" if "headed pass" in low
                  else "cutback" if "cutback" in low else "set" if sit in ("corner", "set") else "pass")
        return {"k": "shot", "p": who, "team": team, "res": res, "body": b, "loc": loc, "sit": sit, "ast": ast, "at": at}
    if t.startswith("Penalty") or "penalty" in t[:40].lower():
        m = re.search(r"Penalty conceded by (.+?) \(([^)]+)\)(.*)", t)
        if m:
            return {"k": "pen_conc", "p": m.group(1), "team": m.group(2), "hand": "hand" in m.group(3).lower()}
        m = re.search(r"Penalty .*?\. (.+?) \(([^)]+)\) draws a foul", t)
        if m:
            return {"k": "pen_won", "p": m.group(1), "team": m.group(2)}
    if t.startswith("Handball by"):
        m = _WHO.match(t[len("Handball by "):])
        return {"k": "hand", "p": m.group(1), "team": m.group(2)} if m else None
    if t.startswith("Corner,"):
        m = re.match(r"Corner, ([^.]+)\. Conceded by (.+?)\.?$", t)
        return {"k": "corner", "team": m.group(1)} if m else None
    if t.startswith("Foul by"):
        m = _WHO.match(t[len("Foul by "):])
        return {"k": "foul", "p": m.group(1), "team": m.group(2)} if m else None
    if " wins a free kick" in t:
        m = _WHO.match(t)
        return {"k": "fk_won", "p": m.group(1), "team": m.group(2), "att": "attacking half" in t} if m else None
    if t.startswith("Substitution,"):
        m = re.match(r"Substitution, ([^.]+)\. (.+?) replaces (.+?)(?: because of an injury)?\.?$", t)
        return {"k": "sub", "team": m.group(1), "on": m.group(2), "off": m.group(3), "inj": "injury" in t} if m else None
    if " is shown the yellow card" in t or " is shown the red card" in t:
        m = _WHO.match(t)
        return {"k": "card", "p": m.group(1), "team": m.group(2), "c": "R" if "red card" in t else "Y",
                "why": t.split(" for ")[-1].rstrip(".") if " for " in t else None} if m else None
    if t.startswith("VAR") or "VAR Decision" in t:
        return {"k": "var", "txt": t[:120]}
    return None


def _pos(abbr):
    a = str(abbr or "").upper().split("-")[0]
    if a in ("G", "GK"):
        return "G"
    if a in ("CD", "CB", "LB", "RB", "LWB", "RWB", "SW", "D"):
        return "D"
    if a in ("DM", "CM", "AM", "LM", "RM", "M", "CDM", "CAM"):
        return "M"
    if a in ("F", "CF", "ST", "LW", "RW", "LF", "RF", "SS"):
        return "F"
    return ""


def _compact(league, season, mrow, d):
    gi = d.get("gameInfo") or {}
    ven = gi.get("venue") or {}
    comp = ((d.get("header") or {}).get("competitions") or [{}])[0]
    rec = {"id": mrow["id"], "date": mrow.get("date"), "neutral": bool(comp.get("neutralSite")),
           "att": int(gi.get("attendance") or 0),
           "venue": {"id": ven.get("id"), "name": ven.get("fullName"), "city": (ven.get("address") or {}).get("city"),
                     "country": (ven.get("address") or {}).get("country")}}
    for r in d.get("rosters") or []:
        side = r.get("homeAway")
        if side not in ("home", "away"):
            continue
        pl = []
        for p in r.get("roster") or []:
            a = p.get("athlete") or {}
            st = {s.get("name"): s.get("value") for s in p.get("stats") or []}
            pl.append({"id": a.get("id"), "name": a.get("displayName"), "pos": _pos((p.get("position") or {}).get("abbreviation")),
                       "st": bool(p.get("starter")), "in": bool(p.get("subbedIn")), "out": bool(p.get("subbedOut")),
                       "app": int(st.get("appearances") or 0),
                       **({"saves": int(st.get("saves") or 0), "ga": int(st.get("goalsConceded") or 0), "sf": int(st.get("shotsFaced") or 0)}
                          if ((p.get("position") or {}).get("abbreviation") or "")[:1] == "G" else {})})
        rec[side] = {"id": str((r.get("team") or {}).get("id")), "name": ((r.get("team") or {}).get("displayName")),
                     "formation": r.get("formation"), "players": pl}
    ev = []
    for x in d.get("commentary") or []:
        e = parse_comment(x.get("text"))
        if e:
            e["min"] = ((x.get("time") or {}).get("displayValue") or "").replace("'", "")
            ev.append(e)
    rec["ev"] = ev
    rec["v"] = 2
    return rec


def fetch(league, season=None, max_new=4000, force_v=2):
    """Summaries for completed league matches of `season` (default: prior + current).
    Records older than parser version `force_v` are refetched."""
    out = {}
    for s in ([season] if season else list(seasons(league))):
        f = sum_file(league, s)
        have = C.read_json(f, {}) or {}
        rows = [m for m in D.load_matches(league, s) if m.get("completed")
                and (str(m["id"]) not in have or (have[str(m["id"])].get("v") or 1) < force_v)]
        slug = C.LEAGUES[league]["espn"]
        n = err = 0
        for m in rows[:max_new]:
            try:
                d = C.get_json(f"{ESPN}/{slug}/summary?event={m['id']}", throttle=0.25)
                have[str(m["id"])] = _compact(league, s, m, d)
                n += 1
            except Exception as e:                      # noqa: BLE001
                err += 1
                C.log(f"summary {league} {m['id']}: {type(e).__name__}", "updater.log")
            if n and n % 50 == 0:
                C.write_json(f, have, indent=None)
        C.write_json(f, have, indent=None)
        out[s] = {"new": n, "errors": err, "total": len(have)}
    return out


_STOP = {"fc", "afc", "cf", "sc", "ac", "as", "ssc", "the", "club", "de", "and", "&", "04", "1", "stade", "olympique",
         "sv", "vfb", "vfl", "tsg", "rc", "ud", "cd", "rcd", "ca", "cfc", "football", "calcio", "us", "hsc", "osc", "aj"}
_SIDE_IX = {}


def _toks(name):
    return {t for t in re.split(r"[^a-z0-9]+", C.norm(name or "")) if t and t not in _STOP}


def side_index(rec):
    """{commentary team name: 'home'|'away'} for one summary. ESPN commentary often uses a different team name
    from the summary header ('Bournemouth' v 'AFC Bournemouth', 'Inter Milan' v 'Internazionale', 'Bayer 04
    Leverkusen' v 'Bayer Leverkusen'): exact name, then who the named player plays for, then name tokens."""
    key = (rec.get("id"), rec.get("date"))
    ix = _SIDE_IX.get(key)
    if ix is not None:
        return ix
    H, A = rec.get("home") or {}, rec.get("away") or {}
    ix = {H.get("name"): "home", A.get("name"): "away"}
    roster = {"home": {p.get("name") for p in H.get("players") or []}, "away": {p.get("name") for p in A.get("players") or []}}
    votes = defaultdict(lambda: {"home": 0, "away": 0})
    teams = set()
    for e in rec.get("ev") or []:
        t = e.get("team")
        if not t or t in ix:
            continue
        teams.add(t)
        pl = e.get("p")
        if pl in roster["home"] and pl not in roster["away"]:
            votes[t]["home"] += 1
        elif pl in roster["away"] and pl not in roster["home"]:
            votes[t]["away"] += 1
    for t in teams:
        v = votes[t]
        if v["home"] != v["away"]:
            ix[t] = "home" if v["home"] > v["away"] else "away"
            continue
        th, ta, tt = _toks(H.get("name")), _toks(A.get("name")), _toks(t)
        sh = len(tt & th) + any(a.startswith(b) or b.startswith(a) for a in tt for b in th if min(len(a), len(b)) >= 4)
        sa = len(tt & ta) + any(a.startswith(b) or b.startswith(a) for a in tt for b in ta if min(len(a), len(b)) >= 4)
        if sh != sa:
            ix[t] = "home" if sh > sa else "away"
    left = [t for t in teams if t not in ix]
    if len(left) == 1 and len(set(v for k, v in ix.items() if k in teams)) == 1:
        ix[left[0]] = "away" if [v for k, v in ix.items() if k in teams][0] == "home" else "home"
    if len(_SIDE_IX) > 50000:
        _SIDE_IX.clear()
    _SIDE_IX[key] = ix
    return ix


def ev_side(rec, e):
    return side_index(rec).get(e.get("team"))


def load_summaries(league, season):
    return C.read_json(sum_file(league, season), {}) or {}


# ── squads ───────────────────────────────────────────────────────────────────────────────
def _club_index(league):
    idx = {}
    for club in C.clubs(league):
        tj = C.read_json(C.DATA / league / club / "team.json", {}) or {}
        idx[str(tj.get("espn_team_id"))] = (club, tj)
    return idx


def _us_teams_by_player(year):
    """norm(name) -> set of Understat team titles (all leagues we hold for that year)."""
    out = defaultdict(set)
    if year is None:
        return out
    for us in [C.LEAGUES[k]["us"] for k in C.LEAGUE_ORDER if C.LEAGUES[k]["us"]] + C.US_EXTRA:
        for p in (C.read_json(D.us_file(us, year), {}) or {}).get("players", []):
            for t in str(p.get("team") or "").split(","):
                if t.strip() and (p.get("min") or 0) > 0:
                    out[C.norm(p["name"])].add(t.strip())
    return out


def _md_squads(league, season):
    """team id -> {player key -> agg} from matchday squads; key = espn id (or norm name)."""
    out = defaultdict(dict)
    for rec in load_summaries(league, season).values():
        for side in ("home", "away"):
            t = rec.get(side)
            if not t:
                continue
            for p in t["players"]:
                k = str(p.get("id") or C.norm(p.get("name")))
                a = out[t["id"]].setdefault(k, {"id": p.get("id"), "name": p.get("name"), "pos": p.get("pos"), "squads": 0,
                                                 "starts": 0, "apps": 0, "min_est": 0.0, "first": rec.get("date"), "last": rec.get("date")})
                a["squads"] += 1
                a["starts"] += p["st"]
                a["apps"] += 1 if (p["st"] or p["in"] or p.get("app")) else 0
                a["min_est"] += (75.0 if p["out"] else 90.0) if p["st"] else (22.0 if p["in"] else 0.0)
                d = rec.get("date") or ""
                a["first"] = min(a["first"] or d, d); a["last"] = max(a["last"] or d, d)
    return out


def _team_matches(league, season):
    n = defaultdict(int)
    for rec in load_summaries(league, season).values():
        for side in ("home", "away"):
            if rec.get(side):
                n[rec[side]["id"]] += 1
    return n


def window_label(d_iso):
    d = C.to_et(d_iso) if d_iso else C.now_et()
    if d is None:
        d = C.now_et()
    return f"summer {d.year}" if d.month >= 6 else f"winter {d.year}"


def _owner_blocks(pid, league, club):
    try:
        import sc_owner as O
        return O.blocks_add(pid, league, club)
    except Exception:                                   # noqa: BLE001
        return False


def build(league):
    import sc_model as M
    prior_s, cur_s = seasons(league)
    yp = int(prior_s[:4]) if league != "mls" else None
    yc = int(cur_s[:4]) if league != "mls" else None
    idx = _club_index(league)
    md_cur, md_pri = _md_squads(league, cur_s), _md_squads(league, prior_s)
    nm_cur = _team_matches(league, cur_s)
    us_p, us_c = _us_teams_by_player(yp), _us_teams_by_player(yc)
    # where else has each player been in a matchday squad this season (any league we hold)
    elsewhere = defaultdict(set)
    for lg in C.LEAGUE_ORDER:
        try:
            cs = seasons(lg)[1]
        except Exception:                               # noqa: BLE001
            continue
        for tid, pl in _md_squads(lg, cs).items():
            for k in pl:
                elsewhere[k].add(tid)
    report = {}
    for tid, (club, tj) in idx.items():
        name = tj.get("display_name") or club
        roster = tj.get("squad") or tj.get("roster") or []
        cur, pri = md_cur.get(tid, {}), md_pri.get(tid, {})
        cur_by_name = {C.norm(v["name"]): k for k, v in cur.items()}
        pri_names = {C.norm(v["name"]) for v in pri.values()}
        us_title_p = M.match_team(name, sorted({t for s in us_p.values() for t in s})) if us_p else None
        us_title_c = M.match_team(name, sorted({t for s in us_c.values() for t in s})) if us_c else None
        played = nm_cur.get(tid, 0)
        keep, drop, add = [], [], []
        seen = set()
        for p in roster:
            k = str(p.get("espn_player_id") or "")
            nn = C.norm(p.get("name"))
            in_md = k in cur or nn in cur_by_name
            if in_md:
                seen.add(k if k in cur else cur_by_name[nn])
            with_last = (nn in pri_names) or (us_title_p and us_title_p in us_p.get(nn, set()))
            with_now_us = us_title_c and us_title_c in us_c.get(nn, set())
            other_now = [t for t in elsewhere.get(k, set()) if t != tid]
            other_us = [t for t in us_c.get(nn, set()) if t != us_title_c]
            st = str((p.get("status") or {}).get("name") if isinstance(p.get("status"), dict) else p.get("status") or "").lower()
            hurt = bool(p.get("injuries")) or any(w in st for w in ("injur", "out", "suspend"))
            reason = None
            if k and _owner_blocks(k, league, club):
                reason = "owned by another club (player_owner.json)"
            elif (other_now or other_us) and not in_md and not with_now_us:
                reason = "in another club's squad this season"
            elif played >= 3 and not in_md and not with_now_us and not hurt and not with_last:
                reason = f"no matchday squad in {played} matches, not at club last season"
            (drop if reason else keep).append({"name": p.get("name"), "id": k, "pos": p.get("position"), "why": reason})
        for k, v in cur.items():
            if k in seen or C.norm(v["name"]) in {C.norm(p.get("name")) for p in roster}:
                continue
            if _owner_blocks(k, league, club):          # Phase 4d guard: owned by another club (ESPN / enforce)
                continue
            pos = v["pos"] if v["pos"] in ("G", "D", "M", "F") else None
            if pos is None:
                u = M.find_us(v["name"], yc or yp, name) if (yc or yp) else None
                up = str((u or {}).get("pos") or "")
                pos = "G" if "GK" in up else (up[:1] if up[:1] in ("D", "M", "F") else "M")
            add.append({"name": v["name"], "id": v["id"], "pos": pos, "squads": v["squads"], "starts": v["starts"]})
        # transfers: arrivals (current squad, not with the club last season), departures (last season regulars gone)
        cur_names = {C.norm(x["name"]) for x in keep + add}
        arrivals = []
        for x in keep + add:
            nn = C.norm(x["name"])
            if nn in pri_names or (us_title_p and us_title_p in us_p.get(nn, set())):
                continue
            k = str(x.get("id") or "")
            u = cur.get(k) or cur.get(cur_by_name.get(nn, ""), {}) or {}
            frm = sorted(us_p.get(nn, set()))
            arrivals.append({"name": x["name"], "from": frm[0] if frm else None, "window": window_label(u.get("first") or None),
                             "squads": u.get("squads", 0), "starts": u.get("starts", 0), "apps": u.get("apps", 0),
                             "min_est": round(u.get("min_est", 0.0)), "since": u.get("first")})
        departures = []
        regular = {C.norm(v["name"]): v for v in pri.values() if v["apps"] >= 8}
        if us_title_p:
            for nn, ts in us_p.items():
                if us_title_p in ts and nn not in regular:
                    regular[nn] = {"name": nn.title(), "apps": None}
        cur_last = {n.split()[-1] for n in cur_names if n}
        seen_last = set()
        for nn, v in sorted(regular.items(), key=lambda kv: -len(kv[0])):
            last = nn.split()[-1] if nn else nn
            if nn in cur_names or last in cur_last or last in seen_last:
                continue
            seen_last.add(last)
            to = sorted(us_c.get(nn, set()))
            departures.append({"name": v["name"], "to": to[0] if to else None})
        squad = [p for p in roster if not any(C.norm(p.get("name")) == C.norm(d["name"]) for d in drop)]
        for a in add:
            squad.append({"name": a["name"], "espn_player_id": a["id"], "position": a["pos"], "age": None,
                          "status": "Active", "added_from": "matchday squads", "season_stats": {}})
        cdir = C.DATA / league / club
        C.write_json(cdir / "squad_current.json", {"built": C.now_et().isoformat(), "source": "ESPN matchday squads + roster + Understat",
                                                   "club_matches": played, "squad": squad, "dropped": drop, "added": add})
        C.write_json(cdir / "transfers.json", {"built": C.now_et().isoformat(), "window": window_label(None),
                                               "arrivals": arrivals, "departures": sorted(departures, key=lambda d: d["name"])[:25]})
        report[club] = {"roster": len(roster), "dropped": len(drop), "added": len(add), "arrivals": len(arrivals),
                        "departures": len(departures), "drop_names": [d["name"] for d in drop]}
    return report


def audit():
    """Stale = on the ESPN roster but not current (dropped by build), before vs after squad_current."""
    out = {"before": 0, "after": 0, "clubs": 0, "by_league": {}, "examples": []}
    for lg in C.LEAGUE_ORDER:
        b = a = 0
        for club in C.clubs(lg):
            sc = C.read_json(C.DATA / lg / club / "squad_current.json", {}) or {}
            dropped = sc.get("dropped") or []
            b += len(dropped)
            names = {C.norm(p.get("name")) for p in sc.get("squad") or []}
            a += sum(1 for d in dropped if C.norm(d["name"]) in names)
            out["clubs"] += 1
            out["examples"] += [f"{lg}/{club}: {d['name']} ({d['why']})" for d in dropped[:2]]
        out["by_league"][lg] = {"stale_before": b, "stale_after": a}
        out["before"] += b; out["after"] += a
    return out


def current_squad(league, club):
    sc = C.read_json(C.DATA / league / club / "squad_current.json", None)
    return sc.get("squad") if sc else None


def transfers(league, club):
    return C.read_json(C.DATA / league / club / "transfers.json", {}) or {}


def attendance(league, season):
    """home team id -> list of (attendance, neutral) for that season."""
    out = defaultdict(list)
    for rec in load_summaries(league, season).values():
        if rec.get("home"):
            out[rec["home"]["id"]].append((rec.get("att") or 0, rec.get("neutral"), (rec.get("venue") or {}).get("name")))
    return out


def main(argv):
    cmd = argv[0] if argv else "help"
    lgs = C.LEAGUE_ORDER if len(argv) < 2 or argv[1] == "all" else [argv[1]]
    if cmd == "fetch":
        for lg in lgs:
            print(lg, fetch(lg), flush=True)
    elif cmd == "build":
        for lg in lgs:
            r = build(lg)
            print(lg, {"clubs": len(r), "dropped": sum(v["dropped"] for v in r.values()), "added": sum(v["added"] for v in r.values())}, flush=True)
    elif cmd == "audit":
        import json
        print(json.dumps(audit(), indent=1, ensure_ascii=False))
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
