# -*- coding: utf-8 -*-
r"""
sc_injury_news.py - free soccer injury / availability source (2026-10-18, approved by the owner).

ESPN's soccer injury feed is empty for every club, so team news comes from two free public pages (no keys):
  fpl            Fantasy Premier League bootstrap-static (EPL only): club-reported status + chance of playing
                 + news text ("Hamstring injury - Expected back 1 Nov"). Updated from press conferences.
  transfermarkt  league injury pages (all six leagues): currently injured players + injury.
Status mapping (same tiers as basketball): FPL i / 0% -> Out, 25% -> Doubtful, 50% -> Questionable,
75% -> Probable, s -> Out (suspended). Transfermarkt listed -> Out. Players who left / are on loan (FPL u/n) skipped.
FPL wins over Transfermarkt when both list a player (it carries Doubtful/Questionable).
Toggle: config/settings.json data_sources.injury_news (default off -> ESPN only, public drops).
Any failure -> {} for that source; the updater keeps ESPN-only data. Never raises.
    python sc_injury_news.py [league]    -> prints a per-club summary
"""
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C

FPL = "https://fantasy.premierleague.com/api/bootstrap-static/"
TM = {"epl": "premier-league/verletztespieler/wettbewerb/GB1", "la_liga": "laliga/verletztespieler/wettbewerb/ES1",
      "bundesliga": "bundesliga/verletztespieler/wettbewerb/L1", "ligue_1": "ligue-1/verletztespieler/wettbewerb/FR1",
      "serie_a": "serie-a/verletztespieler/wettbewerb/IT1", "mls": "major-league-soccer/verletztespieler/wettbewerb/MLS1"}
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"
_STOP = {"fc", "cf", "afc", "sc", "ac", "as", "club", "de", "the", "ud", "rc", "1", "calcio", "cfc", "sv", "vfl", "vfb", "tsg",
         "us", "ssc", "acf", "rcd", "ca", "cd", "sd", "ogc", "losc", "stade", "olympique", "hotspur", "albion", "wanderers"}
_ALIAS = {"man utd": "manchester united", "man city": "manchester city", "spurs": "tottenham", "nott m forest": "nottingham forest",
          "wolves": "wolverhampton", "newcastle": "newcastle united", "inter": "inter milan", "internazionale": "inter milan",
          "psg": "paris saint germain", "atletico": "atletico madrid", "leverkusen": "bayer leverkusen"}


def enabled():
    return C.source_on("injury_news")


def _http_text(url):
    return C.http(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9", "Accept": "*/*"}, timeout=25).decode("utf-8", "replace")


def _ctoks(s):
    n = C.norm(s)
    n = _ALIAS.get(n, n)
    return {w for w in n.split() if w not in _STOP and len(w) > 2}


def club_of(league, name):
    """Source club name -> our club key in that league (token overlap on display name / key)."""
    t = _ctoks(name)
    best, sc = None, 0
    for club in C.clubs(league):
        tj = C.read_json(C.DATA / league / club / "team.json", {}) or {}
        ours = _ctoks(tj.get("display_name") or club) | _ctoks(club.replace("_", " "))
        s = len(t & ours)
        if s > sc:
            best, sc = club, s
    return best


def _roster(league, club):
    try:
        import sc_squad as Q
        sq = Q.current_squad(league, club) or []
    except Exception:                                   # noqa: BLE001
        sq = []
    if not sq:
        tj = C.read_json(C.DATA / league / club / "team.json", {}) or {}
        sq = tj.get("squad") or tj.get("roster") or []
    return [p.get("name") for p in sq if p.get("name")]


def match_player(names, full, short=None):
    """Our roster name for a source player, or None. full = 'First Last', short = FPL web name."""
    nf = C.norm(full)
    by = {C.norm(n): n for n in names}
    if nf in by:
        return by[nf]
    ft = set(nf.split())
    for k, n in by.items():                             # ours is a subset of theirs (Gabriel Martinelli Silva)
        kt = set(k.split())
        if kt and (kt <= ft or ft <= kt):
            return n
    if short:
        ns = C.norm(short).replace(".", " ").split()
        last = ns[-1] if ns else ""
        hits = [n for k, n in by.items() if last and last in k.split()]
        if len(hits) == 1:
            return hits[0]
    last = nf.split()[-1] if nf else ""
    hits = [n for k, n in by.items() if last and k.split() and k.split()[-1] == last]
    return hits[0] if len(hits) == 1 else None


def _fpl_status(e):
    st, ch = e.get("status"), e.get("chance_of_playing_next_round")
    if st in ("u", "n"):
        return None
    if st == "s":
        return "Out (suspended)"
    if st == "i" or ch == 0:
        return "Out"
    if st == "d":
        return {25: "Doubtful", 50: "Questionable", 75: "Probable"}.get(ch, "Questionable")
    return None


def fpl():
    """[(club_name, full, short, status, note)] for EPL."""
    d = json.loads(_http_text(FPL))
    tm = {t["id"]: t["name"] for t in d.get("teams") or []}
    out = []
    for e in d.get("elements") or []:
        st = _fpl_status(e)
        if st:
            out.append((tm.get(e.get("team")), f"{e.get('first_name', '')} {e.get('second_name', '')}".strip(),
                        e.get("web_name"), st, (e.get("news") or "").strip()))
    return out


def transfermarkt(league):
    from bs4 import BeautifulSoup
    path = TM.get(league)
    if not path:
        return []
    s = BeautifulSoup(_http_text("https://www.transfermarkt.com/" + path), "html.parser")
    t = s.find("table", class_="items")
    out = []
    for r in (t.find("tbody").find_all("tr", recursive=False) if t and t.find("tbody") else []):
        links = [a for a in r.find_all("a") if a.get("href")]
        pl = next((a.get("title") or a.get_text(strip=True) for a in links if "/profil/spieler/" in a["href"]), None)
        club = next((a.get("title") for a in links if "/startseite/verein/" in a["href"] and a.get("title")), None)
        tds = [td.get_text(" ", strip=True) for td in r.find_all("td", recursive=False)]
        injury = next((x for x in tds[1:] if x and "€" not in x and not re.match(r"^[\d./-]+$", x)), "injury")
        dates = re.findall(r"\b\d{2}/\d{2}/\d{4}\b|\b[A-Z][a-z]{2} \d{1,2}, \d{4}\b", " ".join(tds))
        if pl and club:
            out.append((club, pl, None, "Out", f"{injury}" + (f" - since {dates[0]}" if dates else "")
                        + (f", expected back {dates[1]}" if len(dates) > 1 else "")))
    return out


def fetch(leagues=None):
    """{league: {club: {norm name: {name, status, injuries, src, note}}}}, per-source counts / errors."""
    leagues = leagues or C.leagues_present()
    res, meta = {}, {"errors": {}, "rows": {}}

    def add(lg, rows, src, overwrite):
        n = 0
        for club_name, full, short, st, note in rows:
            club = club_of(lg, club_name or "")
            if not club:
                continue
            nm = match_player(_roster(lg, club), full, short)
            if not nm:
                continue
            slot = res.setdefault(lg, {}).setdefault(club, {})
            k = C.norm(nm)
            if k in slot and not overwrite:
                continue
            slot[k] = {"name": nm, "status": st, "injuries": [], "src": src, "note": note}
            n += 1
        meta["rows"][f"{src}:{lg}"] = n

    for lg in leagues:
        if lg not in TM:
            continue
        try:
            add(lg, transfermarkt(lg), "transfermarkt", False)
        except Exception as e:                          # noqa: BLE001
            meta["errors"][f"transfermarkt:{lg}"] = type(e).__name__
    if "epl" in leagues:
        try:
            add("epl", fpl(), "fpl", True)
        except Exception as e:                          # noqa: BLE001
            meta["errors"]["fpl"] = type(e).__name__
    return res, meta


if __name__ == "__main__":
    lgs = sys.argv[1:] or None
    r, m = fetch(lgs)
    for lg, clubs in r.items():
        for club, pl in sorted(clubs.items()):
            print(f"{lg}/{club}: " + "; ".join(f"{v['name']} [{v['status']}] {v['note'][:50]} ({v['src']})" for v in pl.values()))
    print(json.dumps(m))
