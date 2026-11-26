# -*- coding: utf-8 -*-
r"""
sc_news.py - reported news for the narrative layer (2026-10-17, Phase 4b).
Source: ESPN soccer news API per league (reputable outlet, headline + description + URL + tagged
athletes/teams). Rumour headlines are skipped by lb_mood.classify.
  fetch                 data\_shared\news_<lg>.json (last ~100 items per league)
  moods                 mood flags per player -> data\_shared\mood_flags.json, each new flag logged to
                        logs\mood.jsonl (headline, URL, trigger, polarity, status)
  managers              new-manager detection (appointed / takes charge / interim) -> manager_changes.json
Behaviour check uses ESPN matchday squads (sc_squad summaries): minutes in the club's last 2 matches
vs the player's season baseline.
"""
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import lb_mood as L
import sc_common as C

ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer"
FLAGS = C.SHARED / "mood_flags.json"
MGR = C.SHARED / "manager_changes.json"
MGR_RX = re.compile(r"\b(appoint(s|ed)|names? .* (new )?(manager|head coach|coach)|takes? charge|new (manager|head coach|boss)|"
                    r"hires?|interim (manager|coach|boss)|replaces? .* as (manager|coach))\b", re.I)
SACK_RX = re.compile(r"\b(sack(s|ed)|fire(s|d)|dismiss(es|ed)|part(s|ed) ways|relieved of (his )?duties)\b", re.I)


def news_file(lg):
    return C.SHARED / f"news_{lg}.json"


def fetch(leagues=None):
    out = {}
    for lg in leagues or C.LEAGUE_ORDER:
        try:
            d = C.get_json(f"{ESPN}/{C.LEAGUES[lg]['espn']}/news?limit=100", throttle=0.4)
        except Exception as e:                          # noqa: BLE001
            out[lg] = f"error {type(e).__name__}"
            continue
        old = {a["id"]: a for a in (C.read_json(news_file(lg), {}) or {}).get("items", [])}
        for a in d.get("articles") or []:
            cats = a.get("categories") or []
            old[str(a.get("id") or a.get("headline"))] = {
                "id": str(a.get("id") or a.get("headline")), "headline": a.get("headline"), "desc": a.get("description"),
                "published": a.get("published"), "url": ((a.get("links") or {}).get("web") or {}).get("href"),
                "athletes": [c.get("description") for c in cats if c.get("type") == "athlete"],
                "teams": [c.get("description") for c in cats if c.get("type") == "team"], "outlet": "ESPN"}
        items = sorted(old.values(), key=lambda x: x.get("published") or "", reverse=True)[:300]
        C.write_json(news_file(lg), {"fetched": C.now_et().isoformat(), "items": items}, indent=None)
        out[lg] = len(items)
    return out


def _player_index(lg):
    import sc_squad as Q
    idx = {}
    for club in C.clubs(lg):
        sq = Q.current_squad(lg, club) or (C.read_json(C.DATA / lg / club / "team.json", {}) or {}).get("squad") or []
        for p in sq:
            idx[C.norm(p.get("name"))] = (club, p.get("name"))
    return idx


def _minutes(lg, club_id, name):
    """(recent per-match minutes over the club's last 2 matches, season baseline per match) from matchday squads."""
    import sc_squad as Q
    import sc_model as M
    cur = M.season_pair(lg)[1]
    recs = sorted([r for r in Q.load_summaries(lg, cur).values() if club_id in (r.get("home", {}).get("id"), r.get("away", {}).get("id"))],
                  key=lambda r: r.get("date") or "")
    mins = []
    k = C.norm(name)
    for r in recs:
        side = "home" if r["home"]["id"] == club_id else "away"
        m = 0.0
        for p in r[side]["players"]:
            if C.norm(p["name"]) == k:
                m = (75.0 if p["out"] else 90.0) if p["st"] else (22.0 if p["in"] else 0.0)
        mins.append(m)
    if len(mins) < 4:
        return None, None
    base = sum(mins[:-2]) / max(1, len(mins) - 2)
    return sum(mins[-2:]) / 2.0, base


def moods(today=None):
    today = today or datetime.now(timezone.utc)
    book = C.read_json(FLAGS, {}) or {}
    seen = {f["news_id"] + "|" + k for k, fl in book.items() for f in fl}
    new = 0
    for lg in C.LEAGUE_ORDER:
        idx = _player_index(lg)
        for a in (C.read_json(news_file(lg), {}) or {}).get("items", []):
            if not L.classify(a.get("headline"), a.get("desc")):
                continue
            names = [n for n in a.get("athletes") or [] if C.norm(n) in idx]
            if not names:                               # headline mention of a squad player
                hl = C.norm(a.get("headline"))
                names = [v[1] for k, v in idx.items() if len(k.split()) >= 2 and k in hl][:1]
            names = [n for n in names if L.classify(a.get("headline"), "", n)]   # flag must be about that player
            fl = L.classify(a.get("headline"), "", names[0]) if names else None
            for nm in names[:1]:
                club, full = idx[C.norm(nm)]
                key = f"{lg}/{club}/{C.norm(full)}"
                if (a["id"] + "|" + key) in seen:
                    continue
                tj = C.read_json(C.DATA / lg / club / "team.json", {}) or {}
                rec, base = _minutes(lg, str(tj.get("espn_team_id")), full)
                status = L.confirm(fl, rec, base)
                row = {"player": full, "league": lg, "club": club, "trigger": fl["trigger"], "polarity": fl["polarity"],
                       "strength": fl["strength"], "status": status, "date": a.get("published"),
                       "confirmed_at": a.get("published"), "headline": a.get("headline"), "url": a.get("url"),
                       "source": a.get("outlet"), "news_id": a["id"], "min_recent": rec, "min_base": base,
                       "logged": C.now_et().isoformat()}
                book.setdefault(key, []).append(row)
                L.log_flag(C.LOGS / "mood.jsonl", row)
                new += 1
    # prune expired
    for k in list(book):
        book[k] = [f for f in book[k] if L._age_days(f.get("confirmed_at") or f.get("date"), today) <= L.LIFE_DAYS + 1]
        if not book[k]:
            del book[k]
    C.write_json(FLAGS, book)
    return {"new_flags": new, "active_players": len(book)}


def player_mood(lg, club, name, today=None):
    fl = (C.read_json(FLAGS, {}) or {}).get(f"{lg}/{club}/{C.norm(name)}") or []
    return L.effect(fl, today)


def managers():
    out = C.read_json(MGR, {}) or {}
    for lg in C.LEAGUE_ORDER:
        teams = {}
        for club in C.clubs(lg):
            tj = C.read_json(C.DATA / lg / club / "team.json", {}) or {}
            teams[C.norm(tj.get("display_name") or club)] = (club, tj)
        for a in (C.read_json(news_file(lg), {}) or {}).get("items", []):
            h = a.get("headline") or ""
            if L.RUMOUR.search(h) or h.strip().endswith("?") or not MGR_RX.search(h):
                continue
            for t in a.get("teams") or []:
                hit = teams.get(C.norm(t))
                if hit:
                    out[f"{lg}/{hit[0]}"] = {"date": a.get("published"), "headline": h, "url": a.get("url"),
                                             "coach_now": (hit[1].get("coach") or {}).get("name") if isinstance(hit[1].get("coach"), dict) else hit[1].get("coach")}
    C.write_json(MGR, out)
    return {"changes": len(out)}


def manager_change(lg, club):
    return (C.read_json(MGR, {}) or {}).get(f"{lg}/{club}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "help"
    if cmd == "fetch":
        print(fetch())
    elif cmd == "moods":
        print(moods())
    elif cmd == "managers":
        print(managers())
    elif cmd == "all":
        print(fetch(), moods(), managers())
    else:
        print(__doc__)
