#!/usr/bin/env python3
r"""
news_intake.py - always-on narrative + news intake for Line Bookie (2026-10-30, the owner greenlit).

Pulls outside items that can move a game, VERIFIES each one, and files them into the existing structure.
Runs as the 'news' job inside updater.py --due (the loop's background updater, every 5 min tick):
  cadence  15 min when any tip is 0..3 h away, 60 min otherwise, plus a FINAL sweep at ~T-35 per game.

Sources (all free / already paid):
  espn_news      site.api.espn.com NBA news API (tier trusted)
  espn_injuries  injury_sync.fetch(force) (tier trusted)
  rss            ESPN / CBS / Yahoo / RotoWire RSS (tier reported)
  grok           xAI Responses API with x_search + web_search, same XAI_API_KEY brain2 uses
                 (once per game per GROK_MIN_GAP, always on the final sweep). Local Ollama (qwen3) fallback
                 classifies headlines when Grok is unreachable (no search).
Kinds: injury, status, trash_talk, feud, pregame, role, lineup, coach_comment, rest, b2b, trade, signing,
       motivation (revenge / return), soccer: manager, congestion, derby.

Verification (every item, before anything uses it):
  freshness   dynamic window = KIND_BASE_H[kind] + hours_to_tip (closer to tip = tighter), tunable in
              data\news\news_config.json; older -> 'stale'
  corroborate 2+ distinct source domains, OR one trusted-tier source
  roster      every named player must be on the team the item says, per the live ESPN roster
              (same build as logs\espn_roster_live_<YYYYMMDD>.json); mismatch -> unverified (roster_mismatch)
  dedupe      cluster key = kind + players + team + day; sources merged
  status      verified | unverified | stale.  Only VERIFIED flows to sim inputs, coaches and packets;
              unverified stays visible in cards, labeled.

Outputs (add-only, nothing removed):
  basketball\data\news\items_<ETdate>.json            every item + verify trail
  basketball\data\news\cards\<ETdate>_<away>_at_<home>.json   per-game narrative card (verified / unverified / stale)
  basketball\data\news\injury_overlay.json           verified status changes -> injury_sync.fetch() overlay
                                                      (so player_sliders + injury_prone pick them up)
  basketball\logs\news\news_<ETdate>.log             daily human log
  state\narrative_items.jsonl                        verified directional items -> graded by model_scoreboard.build()
  soccer\data\_shared\news\...                        same shape for soccer fixtures

    python news_intake.py --run [--final] [--dry]   one pass
    python news_intake.py --card lakers warriors    print tonight's card
    python news_intake.py --grade                   grade narrative items vs autopsy rows
"""
import json, os, re, sys, hashlib, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
BB = HERE.parent
LB = BB.parent
NEWS = BB / "data" / "news"
CARDS = NEWS / "cards"
OVERLAY = NEWS / "injury_overlay.json"
CFG = NEWS / "news_config.json"
STATE = NEWS / "_state.json"
LOGD = BB / "logs" / "news"
GRADE_ITEMS = LB / "state" / "narrative_items.jsonl"
SOC = LB / "soccer" / "data" / "_shared" / "news"
ET = ZoneInfo("America/New_York")
UA = {"User-Agent": "Mozilla/5.0 (LineBookie news intake)"}

DEFAULT_CFG = {
    "_note": "Thresholds are starting points; grade() adjusts kind_weight from autopsy results. Edit freely.",
    "kind_base_h": {"injury": 30, "status": 30, "lineup": 20, "rest": 30, "b2b": 30, "role": 72, "coach_comment": 48,
                     "pregame": 36, "trash_talk": 336, "feud": 336, "motivation": 720, "trade": 504, "signing": 504,
                     "manager": 336, "congestion": 168, "derby": 720, "other": 36},
    "grok_min_gap_min": 60, "grok_window_h": 12, "grok_max_games_per_run": 14, "grok_parallel": 4, "rss_trusted_domains": [],
    "trusted_domains": ["espn.com", "nba.com", "apnews.com", "theathletic.com", "nytimes.com", "rotowire.com",
                        "cbssports.com", "usatoday.com", "bleacherreport.com", "si.com", "yahoo.com", "premierleague.com",
                        "bbc.co.uk", "bbc.com", "skysports.com", "mlssoccer.com"],
    "trusted_x": ["ShamsCharania", "ChrisBHaynes", "TheSteinLine", "JakeLFischer", "wojespn", "Underdog__NBA", "NBA",
                  "FabrizioRomano", "David_Ornstein", "UnderdogNBA"],
    "kind_weight": {}}

KIND_RE = [
    ("trash_talk", r"trash[- ]?talk|jaw(ed|ing)|chirp|talk(ed|ing)? (smack|trash)|barb|taunt|words with|heated exchange|got into it"),
    ("feud", r"\bfeud|beef|rival(ry)?|bad blood|grudge|altercation|ejected|technical foul"),
    ("trade", r"\btrade[ds]?\b|acquire[ds]?|dealt to"),
    ("signing", r"\bsign(s|ed|ing)\b|contract|extension|waive[ds]?|two-way"),
    ("rest", r"\brest(ed|ing)?\b|load management|maintenance"),
    ("b2b", r"back-to-back|back to back|second night"),
    ("lineup", r"starting lineup|\bstart(s|ing)?\b|to start|out of the lineup|bench(ed)?|\bstarter"),
    ("injury", r"injur|out for|\bout\b|questionable|doubtful|probable|day-to-day|sprain|strain|surgery|mri|soreness|ruled out|will miss|return(s|ing)? from"),
    ("role", r"\brole\b|minutes (limit|restriction)|usage|rotation|primary ball|point guard duties"),
    ("coach_comment", r"\bcoach\b.*\bsaid|said .*coach|told reporters|postgame|pregame|shootaround"),
    ("motivation", r"revenge|return(s|ing)? to|homecoming|former team|first time back|milestone|record"),
    ("manager", r"\bmanager\b|sacked|appointed|head coach|interim"),
    ("congestion", r"fixture congestion|midweek|three games in|rotation|squad rotation"),
    ("derby", r"\bderby\b|clasico|clásico"),
]
# 2026-10-30 chair fix: bare "out" matched non-injury headlines (Lendeborg media-training story -> Out overlay)
STATUS_WORDS = [("out", r"ruled out|\b(is|are|was|be|been|remains?|listed|sits?|sitting|will be|to be)\s+out\b|\bout\s+(for|tonight|friday|saturday|sunday|monday|tuesday|wednesday|thursday|vs\.?|against|indefinitely|with)\b|will miss|won't play|sidelined|inactive"), ("doubtful", r"doubtful"),
                ("questionable", r"questionable|game-time decision|day-to-day"), ("probable", r"probable"),
                ("available", r"available|cleared|will play|return(s|ing)? (tonight|vs|against)|upgraded to available")]


def _now():
    return datetime.now(timezone.utc)


def _parse(v):
    if not v:
        return None
    try:
        s = str(v).strip().replace("Z", "+00:00")
        d = datetime.fromisoformat(s)
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime
        return parsedate_to_datetime(str(v)).astimezone(timezone.utc)
    except Exception:                                   # noqa: BLE001
        return None


def norm(s):
    import unicodedata
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z]", "", s.lower().replace(" jr", "").replace(" iii", "").replace(" ii", ""))


def _wj(p, o):
    p.parent.mkdir(parents=True, exist_ok=True)
    t = p.with_suffix(p.suffix + ".tmp"); t.write_text(json.dumps(o, indent=1, default=str, ensure_ascii=False), encoding="utf-8"); os.replace(t, p)


def _rj(p, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def cfg():
    c = _rj(CFG)
    if not isinstance(c, dict):
        c = {}
    out = json.loads(json.dumps(DEFAULT_CFG))
    for k, v in c.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k].update(v)
        else:
            out[k] = v
    if not CFG.exists():
        _wj(CFG, out)
    return out


def _log(day, msg):
    LOGD.mkdir(parents=True, exist_ok=True)
    with (LOGD / f"news_{day}.log").open("a", encoding="utf-8") as fh:
        fh.write(f"{datetime.now(ET):%H:%M:%S} {msg}\n")


def _get(url, timeout=20):
    import httpx
    return httpx.get(url, timeout=timeout, follow_redirects=True, headers=UA)


def _domain(u):
    try:
        d = urlparse(u).netloc.lower()
        return d[4:] if d.startswith("www.") else d
    except Exception:                                   # noqa: BLE001
        return ""


def _tier(domain, cf):
    d = (domain or "").lower()
    if d.startswith("x.com/") or d.startswith("twitter.com/"):
        h = d.split("/", 1)[1].split("/")[0].lower()
        return "trusted" if h in {x.lower() for x in cf["trusted_x"]} else "reported"
    return "trusted" if any(d == t or d.endswith("." + t) for t in cf["trusted_domains"]) else "reported"


def _src_key(url):
    d = _domain(url)
    if d in ("x.com", "twitter.com"):
        parts = urlparse(url).path.strip("/").split("/")
        return f"x.com/{parts[0]}" if parts and parts[0] else d
    return d


# ── teams / slate / live roster ─────────────────────────────────────────────────────────
def teams():
    import jengine as sim
    return sim.load_teams_config()


def slate(now=None, ahead_h=30):
    import updater as U
    now = now or _now()
    out = []
    for g in U.all_games():
        t = g.get("tip")
        if not t or g.get("completed"):
            continue
        h = (t - now).total_seconds() / 3600
        if -0.1 <= h <= ahead_h:
            out.append(dict(g, hours_to_tip=round(h, 2), et_date=t.astimezone(ET).date().isoformat()))
    return out


def live_roster(max_age_h=6):
    """norm name -> {name, team(abbr), folder, inj}. Same file + shape as the espn_roster_live check."""
    day = datetime.now(ET).strftime("%Y%m%d")
    f = BB / "logs" / f"espn_roster_live_{day}.json"
    tc = teams()
    import teamabbr as TA
    ab2f = {TA.canon(v["abbrev"]): k for k, v in tc.items()}
    if f.exists() and (time.time() - f.stat().st_mtime) < max_age_h * 3600:
        r = _rj(f, {})
        if r:
            for v in r.values():
                v["folder"] = v.get("folder") or ab2f.get(TA.canon(v.get("team")))
            return r
    out = {}
    for folder, v in tc.items():
        if not v.get("active", True):
            continue
        try:
            d = _get(f"https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/{v['espn_team_id']}/roster").json()
        except Exception:                               # noqa: BLE001
            continue
        for a in d.get("athletes") or []:
            out[norm(a.get("displayName"))] = {"name": a.get("displayName"), "team": v["abbrev"], "folder": folder,
                                               "inj": [i.get("status") for i in a.get("injuries") or []]}
    if len(out) > 300:
        _wj(f, out)
    return out


# ── collectors ──────────────────────────────────────────────────────────────────────────
def _kind(text):
    t = (text or "").lower()
    for k, rx in KIND_RE:
        if re.search(rx, t):
            return k
    return "pregame"


def _status_word(text):
    t = (text or "").lower()
    for w, rx in STATUS_WORDS:
        if re.search(rx, t):
            return w
    return None


def _tag(text, roster, tc):
    """players + team folders mentioned in text (full-name match against the live roster, team nickname/city)."""
    t = " " + (text or "") + " "
    tn = norm(t)
    players = [v["name"] for k, v in roster.items() if len(k) > 6 and k in tn and re.search(re.escape(v["name"].split()[-1]), t)]
    folders = set()
    for f, v in tc.items():
        dn = v["display_name"]; nick = dn.split()[-1]
        if re.search(rf"\b{re.escape(nick)}\b", t) or dn in t:
            folders.add(f)
    return players, sorted(folders)


def espn_news(roster, tc):
    out = []
    try:
        d = _get("https://site.api.espn.com/apis/site/v2/sports/basketball/nba/news?limit=100").json()
    except Exception as e:                              # noqa: BLE001
        return out, f"espn_news {type(e).__name__}"
    name2f = {v["display_name"]: k for k, v in tc.items()}
    for a in d.get("articles") or []:
        cats = a.get("categories") or []
        if not any(c.get("type") == "league" and c.get("description") == "NBA" for c in cats) and \
                not any(c.get("type") == "team" and c.get("description") in name2f for c in cats):
            continue
        text = f"{a.get('headline','')}. {a.get('description','')}"
        pl, fo = _tag(text, roster, tc)
        fo = sorted(set(fo) | {name2f[c["description"]] for c in cats if c.get("type") == "team" and c.get("description") in name2f})
        pl = sorted(set(pl) | {c.get("description") for c in cats if c.get("type") == "athlete" and c.get("description")})
        url = ((a.get("links") or {}).get("web") or {}).get("href") or "https://www.espn.com/nba/"
        out.append({"source": "espn_news", "url": url, "src_key": "espn.com", "headline": a.get("headline"),
                    "text": a.get("description"), "published": a.get("published"), "players": pl, "teams": fo,
                    "byline": a.get("byline")})
    return out, None


def espn_injuries(tc):
    import injury_sync as IS
    out = []
    # 2026-10-30 chair fix: read the RAW ESPN feed. IS.fetch() layers our own overlay on top, so a bad overlay
    # row came back as an 'ESPN' source next run and re-verified itself (circular).
    c = IS._fetch(force=True)
    for folder, pl in (c.get("teams") or {}).items():
        for name, v in pl.items():
            out.append({"source": "espn_injuries", "url": "https://www.espn.com/nba/injuries", "src_key": "espn.com",
                        "headline": f"{name} {v.get('status')}", "text": v.get("short"), "published": v.get("date"),
                        "players": [name], "teams": [folder], "kind": "injury", "status_word": str(v.get("status") or "").lower(),
                        "espn_status": True})
    return out


RSS = [("https://www.espn.com/espn/rss/nba/news", "espn.com"), ("https://www.cbssports.com/rss/headlines/nba/", "cbssports.com"),
       ("https://sports.yahoo.com/nba/rss/", "yahoo.com"), ("https://www.rotowire.com/rss/news.php?sport=NBA", "rotowire.com")]


def rss(roster, tc, feeds=RSS):
    import xml.etree.ElementTree as ET_
    out, errs = [], []
    for url, dom in feeds:
        try:
            root = ET_.fromstring(_get(url).content)
        except Exception as e:                          # noqa: BLE001
            errs.append(f"{dom} {type(e).__name__}"); continue
        for it in root.iter("item"):
            title = (it.findtext("title") or "").strip()
            desc = re.sub(r"<[^>]+>", " ", it.findtext("description") or "").strip()[:400]
            pl, fo = _tag(f"{title}. {desc}", roster, tc)
            if not (pl or fo):
                continue
            out.append({"source": "rss", "url": it.findtext("link") or url, "src_key": dom, "headline": title, "text": desc,
                        "published": it.findtext("pubDate"), "players": pl, "teams": fo})
    return out, errs


def _xai_key():
    import brain2
    return brain2._dotenv_lookup(["XAI_API_KEY", "GROK_API_KEY", "THEXAIAPI_KEY"])


def _xai_model():
    try:
        import brain2
        return brain2._dotenv_lookup(["XAI_MODEL"]) or "grok-4.7"
    except Exception:                                   # noqa: BLE001
        return "grok-4.7"


GROK_PROMPT = """You are a sports news verifier for {league}. Game: {away} at {home}, tip {tip} ET.
Search X and the web for items from the last {hours} hours (or ongoing storylines) that could affect THIS game:
trash talk / feuds between players, injury updates and status changes, lineup and role changes, coach comments,
rest / back-to-back notes, trades or signings, revenge or return games, motivation spots{soccer}.
Return ONLY a JSON array (no prose). Each element:
{{"kind": one of [injury,status,trash_talk,feud,pregame,role,lineup,coach_comment,rest,b2b,trade,signing,motivation,manager,congestion,derby],
 "team": team name the item is about, "players": [full player names], "claim": one factual sentence,
 "status_word": out|doubtful|questionable|probable|available|null,
 "direction": up|down|null (expected effect on the player's or team's output tonight, null if unclear),
 "stat": pts|reb|ast|min|team_pts|null,
 "published": ISO time of the earliest source, "sources": [exact URLs you actually saw, including x.com post URLs]}}
Never invent sources. Max 12 items. Empty array if nothing."""


def _json_array(txt):
    m = re.search(r"\[.*\]", txt or "", re.S)
    if not m:
        return []
    try:
        v = json.loads(m.group(0))
        return v if isinstance(v, list) else []
    except ValueError:
        return []


def grok_game(home_name, away_name, tip_et, league="NBA", hours=48, soccer=False):
    """One Responses-API call with x_search + web_search. Returns (items, usage, error). Never prints the key."""
    import httpx
    key = _xai_key()
    if not key:
        return [], None, "no XAI key"
    body = {"model": _xai_model(), "tools": [{"type": "x_search"}, {"type": "web_search"}],
            "input": [{"role": "user", "content": GROK_PROMPT.format(
                league=league, home=home_name, away=away_name, tip=tip_et, hours=hours,
                soccer=", manager news, fixture congestion, derbies" if soccer else "")}]}
    try:
        r = httpx.post("https://api.x.ai/v1/responses", json=body, timeout=180,
                       headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        if r.status_code != 200:
            return [], None, f"grok http {r.status_code}"
        j = r.json()
        txt = "".join(c.get("text", "") for o in j.get("output", []) if o.get("type") == "message" for c in o.get("content", []))
        return _json_array(txt), (j.get("usage") or {}).get("server_side_tool_usage_details"), None
    except Exception as e:                              # noqa: BLE001
        return [], None, f"grok {type(e).__name__}"


def ollama_classify(items):
    """Fallback when Grok is down: local Ollama tags direction/stat on headlines (no search, no new facts)."""
    import httpx
    base = (os.environ.get("OLLAMA_BASE_URL") or os.environ.get("OLLAMA_URL") or os.environ.get("OLLAMA_LOCAL_URL")
            or "http://localhost:11434")                # OLLAMA_BASE_URL; the old names still work
    if not items:
        return 0
    try:
        tags = httpx.get(base + "/api/tags", timeout=5).json().get("models") or []
        model = os.environ.get("NEWS_OLLAMA_MODEL") or (tags[0]["name"] if tags else None)
        if not model:
            return 0
    except Exception:                                   # noqa: BLE001
        return 0
    n = 0
    for it in items[:25]:
        if it.get("direction") is not None:
            continue
        q = (f"Headline: {it.get('headline')}\n{(it.get('text') or '')[:300]}\nFor the named player/team's NEXT game, "
             'reply JSON only: {"direction":"up|down|null","stat":"pts|reb|ast|min|team_pts|null"} /no_think')
        try:
            r = httpx.post(base + "/api/generate", json={"model": model, "prompt": q, "stream": False, "format": "json"}, timeout=60)
            v = json.loads(r.json().get("response") or "{}")
            if v.get("direction") in ("up", "down"):
                it["direction"], it["stat"], it["direction_by"] = v["direction"], v.get("stat"), f"ollama:{model}"
                n += 1
        except Exception:                               # noqa: BLE001
            continue
    return n


# ── verify ──────────────────────────────────────────────────────────────────────────────
def _cluster_key(it, day):
    pl = ",".join(sorted(norm(p) for p in it.get("players") or []))
    tm = ",".join(sorted(it.get("teams") or []))
    k = it.get("kind")
    if k in ("trash_talk", "feud"):
        k = "trash_talk"                                # one storyline, either word
    if not pl:
        pl = hashlib.md5(re.sub(r"\W", "", (it.get("headline") or "").lower())[:60].encode()).hexdigest()[:8]
    return f"{k}|{pl}|{tm}|{day if k in ('injury', 'status', 'lineup', 'rest', 'b2b') else ''}"


def verify(raw, games, roster, cf, now=None):
    """raw items -> clustered, verified items. Each output item carries verify{} with every check."""
    now = now or _now()
    by_f = {}
    for g in games:
        for side in ("home", "away"):
            by_f.setdefault(g[side], []).append(g)
    clusters = {}
    for it in raw:
        it.setdefault("kind", _kind(f"{it.get('headline','')} {it.get('text','')}"))
        if it["kind"] in ("injury", "status") and not it.get("status_word"):
            it["status_word"] = _status_word(f"{it.get('headline','')} {it.get('text','')}")
        # attach to games via teams or players' live team
        fos = set(it.get("teams") or [])
        for p in it.get("players") or []:
            r = roster.get(norm(p))
            if r and r.get("folder"):
                fos.add(r["folder"])
        it["teams"] = sorted(fos)
        gs = {g["event_id"]: g for f in fos for g in by_f.get(f, [])}
        if not gs:
            continue
        pub = _parse(it.get("published"))
        day = (pub or now).astimezone(ET).date().isoformat()
        k = _cluster_key(it, day)
        c = clusters.setdefault(k, {"id": hashlib.md5(k.encode()).hexdigest()[:12], "kind": it["kind"], "players": set(),
                                    "teams": set(), "claims": [], "sources": {}, "published": None, "games": {},
                                    "status_word": None, "direction": None, "stat": None, "espn_status": False,
                                    "team_claims": {}})
        c["players"] |= set(it.get("players") or []); c["teams"] |= fos; c["games"].update(gs)
        if it.get("claim_team"):
            for p in it.get("players") or []:
                c["team_claims"][p] = it["claim_team"]
        if it.get("headline") and len(c["claims"]) < 4 and it["headline"] not in c["claims"]:
            c["claims"].append(it["headline"] if not it.get("text") or it["source"] != "grok" else it["text"])
        for u in (it.get("urls") or [it.get("url")]):
            if u:
                sk = it.get("src_key") if it["source"] != "grok" else _src_key(u)
                c["sources"].setdefault(sk, {"url": u, "via": it["source"], "tier": _tier(sk, cf)})
        if it["source"] in ("espn_news", "espn_injuries"):
            c["sources"]["espn.com"]["tier"] = "trusted"
        if pub and (c["published"] is None or pub > c["published"]):
            c["published"] = pub
        c["status_word"] = c["status_word"] or it.get("status_word")
        c["espn_status"] = c["espn_status"] or bool(it.get("espn_status"))
        if it.get("direction") in ("up", "down") and not c["direction"]:
            c["direction"], c["stat"] = it["direction"], it.get("stat")
    out = []
    for k, c in clusters.items():
        g0 = min(c["games"].values(), key=lambda g: g["hours_to_tip"])
        htt = max(0.0, g0["hours_to_tip"])
        win_h = float(cf["kind_base_h"].get(c["kind"], cf["kind_base_h"]["other"])) + htt
        age_h = (now - c["published"]).total_seconds() / 3600 if c["published"] else None
        fresh = age_h is not None and age_h <= win_h
        n_src = len(c["sources"])
        trusted = any(s["tier"] == "trusted" for s in c["sources"].values())
        mism, unknown = [], []
        for p in c["players"]:
            r = roster.get(norm(p))
            if not r:
                unknown.append(p); continue
            claimed = c["team_claims"].get(p)
            if claimed and r.get("folder") and claimed != r["folder"]:
                mism.append(f"{p}: item says {claimed}, ESPN roster {r['team']}")
            elif r.get("folder") not in c["teams"]:
                mism.append(f"{p}: ESPN roster {r['team']} not in item teams")
        roster_ok = not mism and (not unknown or not c["players"] or len(unknown) < len(c["players"]))
        corrob = n_src >= 2 or trusted
        status = "stale" if not fresh else ("verified" if corrob and roster_ok else "unverified")
        why = [] if status == "verified" else (["older than window"] if not fresh else []) + \
            ([] if corrob else ["single non-trusted source"]) + ([f"roster_mismatch: {m}" for m in mism]) + \
            ([f"not on any live roster: {', '.join(unknown)}"] if unknown and not roster_ok else [])
        out.append({"id": c["id"], "kind": c["kind"], "status": status, "why_not": why,
                    "players": sorted(c["players"]), "teams": sorted(c["teams"]), "claim": c["claims"][0] if c["claims"] else "",
                    "also": c["claims"][1:], "status_word": c["status_word"], "direction": c["direction"], "stat": c["stat"],
                    "published": c["published"].isoformat() if c["published"] else None,
                    "games": sorted(c["games"]),
                    "player_teams": {p: (roster.get(norm(p)) or {}).get("folder") for p in c["players"]},
                    "verify": {"age_h": None if age_h is None else round(age_h, 1), "window_h": round(win_h, 1),
                               "sources": n_src, "trusted": trusted, "roster_ok": roster_ok, "unknown_players": unknown},
                    "sources": [dict(v, key=sk) for sk, v in c["sources"].items()]})
    out.sort(key=lambda x: ({"verified": 0, "unverified": 1, "stale": 2}[x["status"]], x["kind"]))
    return out


# ── write ───────────────────────────────────────────────────────────────────────────────
def _card_path(day, home, away):
    return CARDS / f"{day}_{away}_at_{home}.json"


def write_outputs(items, games, mode, day, dry=False, extra=None):
    tc = teams()
    cards = {}
    for g in games:
        mine = [i for i in items if g["event_id"] in i["games"]]
        cards[g["event_id"]] = {
            "game": {"event_id": g["event_id"], "home": g["home"], "away": g["away"],
                     "tip_et": g["tip"].astimezone(ET).isoformat(timespec="minutes"), "hours_to_tip": g["hours_to_tip"]},
            "generated_at": datetime.now(ET).isoformat(timespec="seconds"), "pass": mode,
            "verified": [i for i in mine if i["status"] == "verified"],
            "unverified": [dict(i, label="UNVERIFIED - context only, not used by sim/coach/packets") for i in mine if i["status"] == "unverified"],
            "stale_count": sum(1 for i in mine if i["status"] == "stale"),
            "rule": "Only 'verified' items flow to sim inputs, coaches and packets. Narrative is context + graded; no intensity change here."}
    if dry:
        return cards
    for eid, cd in cards.items():
        g = cd["game"]
        _wj(_card_path(g["tip_et"][:10], g["home"], g["away"]), cd)
    prev = _rj(NEWS / f"items_{day}.json", {}) or {}
    _wj(NEWS / f"items_{day}.json", {"updated": datetime.now(ET).isoformat(timespec="seconds"), "pass": mode,
                                      "counts": {s: sum(1 for i in items if i["status"] == s) for s in ("verified", "unverified", "stale")},
                                      "runs": int(prev.get("runs") or 0) + 1, "extra": extra or {}, "items": items})
    # injury overlay: verified status words not already the ESPN injury row
    ov = {"updated": _now().isoformat(timespec="seconds"), "teams": {}}
    for i in items:
        if i["status"] != "verified" or i["kind"] not in ("injury", "status", "lineup", "rest") or not i.get("status_word"):
            continue
        if str(i.get("status_word")).strip().lower() in ("null", "none", "n/a", ""):
            continue                                     # 2026-10-31 chair fix: Grok "null" status -> "Null" overlay row (Scoot Henderson starting)
        if any(s.get("via") == "espn_injuries" for s in i["sources"]) and len(i["sources"]) == 1:
            continue                                     # ESPN feed already has it
        # 2026-10-30 chair fix: a keyword-matched (rss / espn_news) Out/Doubtful with one source is not enough to
        # zero a player in the sim; needs the ESPN injury row, a Grok structured claim, or 2+ distinct sources.
        if str(i.get("status_word")).lower() in ("out", "doubtful") and len(i["sources"]) < 2 and \
                not any(s.get("via") in ("espn_injuries", "grok") for s in i["sources"]):
            continue
        for p in i["players"]:
            for f in [(i.get("player_teams") or {}).get(p)] if (i.get("player_teams") or {}).get(p) else []:
                ov["teams"].setdefault(f, {})[p] = {"status": i["status_word"].title(), "date": i["published"],
                                                   "short": ("[news_intake verified] " + i["claim"])[:200], "news_id": i["id"]}
    _wj(OVERLAY, ov)
    # graded tracking
    have = set()
    if GRADE_ITEMS.exists():
        have = {json.loads(l).get("key") for l in GRADE_ITEMS.read_text(encoding="utf-8").splitlines() if l.strip()}
    with GRADE_ITEMS.open("a", encoding="utf-8") as fh:
        for i in items:
            if i["status"] != "verified":
                continue
            for eid in i["games"]:
                key = f"{i['id']}|{eid}"
                if key in have:
                    continue
                g = next((x for x in games if x["event_id"] == eid), None)
                if not g:
                    continue
                fh.write(json.dumps({"key": key, "sport": "nba", "kind": i["kind"], "players": i["players"], "teams": i["teams"],
                                     "direction": i.get("direction"), "stat": i.get("stat"), "status_word": i.get("status_word"),
                                     "claim": i["claim"], "event_id": eid, "home": tc[g["home"]]["abbrev"], "away": tc[g["away"]]["abbrev"],
                                     "day": g["et_date"], "logged_at": _now().isoformat(timespec="seconds")}) + "\n")
    return cards


# ── readers (sim / coach / packets) ─────────────────────────────────────────────────────
def card_for(home, away, day=None, verified_only=False):
    """Latest card for a matchup (folders). day = ET date; default newest. Never raises."""
    try:
        pat = f"{day or '*'}_{away}_at_{home}.json"
        fs = sorted(CARDS.glob(pat))
        if not fs:
            return None
        c = _rj(fs[-1], None)
        if c and verified_only:
            c = {k: v for k, v in c.items() if k != "unverified"}
            c["unverified_count"] = len(_rj(fs[-1], {}).get("unverified") or [])
        return c
    except Exception:                                   # noqa: BLE001
        return None


def coach_block(home, away, day=None):
    """Compact verified-only block for brain2 / packets."""
    c = card_for(home, away, day)
    if not c:
        return None
    return {"verified": [{"kind": i["kind"], "players": i["players"], "claim": i["claim"], "status_word": i.get("status_word"),
                          "direction": i.get("direction"), "stat": i.get("stat"), "sources": len(i["sources"]),
                          "published": i["published"]} for i in c.get("verified") or []],
            "unverified_count": len(c.get("unverified") or []), "generated_at": c.get("generated_at"), "pass": c.get("pass"),
            "note": "news_intake verified narrative (2+ sources or trusted tier, live ESPN roster checked). Context for the "
                    "game plan; injuries already flow into the sliders. Unverified items are withheld."}


def player_news(names, home, away, day=None):
    c = card_for(home, away, day) or {}
    out = {}
    for i in c.get("verified") or []:
        for p in i["players"]:
            if p in names:
                out.setdefault(p, []).append(f"{i['kind']}: {i['claim']}")
    return out


# ── soccer (same thought process, different storylines) ─────────────────────────────────
SOC_LEAGUES = {"epl": "eng.1", "la_liga": "esp.1", "serie_a": "ita.1", "bundesliga": "ger.1", "ligue_1": "fra.1", "mls": "usa.1"}


def soccer_pass(cf, mode, dry=False, grok_budget=3):
    now = _now(); day = datetime.now(ET).date().isoformat()
    fixtures, raw = [], []
    for lg, code in SOC_LEAGUES.items():
        try:
            sb = _get(f"https://site.api.espn.com/apis/site/v2/sports/soccer/{code}/scoreboard").json()
        except Exception:                               # noqa: BLE001
            continue
        for ev in sb.get("events") or []:
            t = _parse(ev.get("date"))
            if not t or ev.get("status", {}).get("type", {}).get("completed"):
                continue
            h = (t - now).total_seconds() / 3600
            if not (-0.1 <= h <= 30):
                continue
            comp = (ev.get("competitions") or [{}])[0]
            side = {c.get("homeAway"): c.get("team", {}) for c in comp.get("competitors") or []}
            fixtures.append({"event_id": ev["id"], "league": lg, "code": code, "tip": t, "hours_to_tip": round(h, 2),
                             "et_date": t.astimezone(ET).date().isoformat(),
                             "home": side.get("home", {}).get("displayName"), "away": side.get("away", {}).get("displayName"),
                             "home_id": side.get("home", {}).get("id"), "away_id": side.get("away", {}).get("id")})
        if not any(f["league"] == lg for f in fixtures):
            continue
        try:
            for a in (_get(f"https://site.api.espn.com/apis/site/v2/sports/soccer/{code}/news?limit=50").json().get("articles") or []):
                raw.append({"source": "espn_news", "league": lg, "url": ((a.get("links") or {}).get("web") or {}).get("href") or "",
                            "src_key": "espn.com", "headline": a.get("headline"), "text": a.get("description"), "published": a.get("published"),
                            "cats": [c.get("description") for c in a.get("categories") or [] if c.get("type") in ("team", "athlete")]})
        except Exception:                               # noqa: BLE001
            pass
    st = _rj(STATE, {}) or {}
    gl = st.setdefault("grok_soccer", {})
    cards, verified_n = [], 0
    for fx in fixtures:
        names = {fx["home"], fx["away"]}
        mine = [dict(r) for r in raw if names & set(r["cats"]) or any(n and n in (r["headline"] or "") for n in names)]
        last = _parse(gl.get(fx["event_id"]))
        due = (mode == "final" and 0.3 <= fx["hours_to_tip"] <= 0.8) or (fx["hours_to_tip"] <= cf["grok_window_h"] and
                                                                      (not last or (now - last).total_seconds() > cf["grok_min_gap_min"] * 60 * 2))
        if due and grok_budget > 0 and not dry:
            gi, _u, err = grok_game(fx["home"], fx["away"], fx["tip"].astimezone(ET).strftime("%Y-%m-%d %H:%M"), league=fx["league"], soccer=True)
            grok_budget -= 1; gl[fx["event_id"]] = now.isoformat()
            for x in gi:
                urls = [u for u in x.get("sources") or [] if isinstance(u, str) and u.startswith("http")]
                if urls:
                    mine.append({"source": "grok", "urls": urls, "headline": x.get("claim"), "text": x.get("claim"),
                                 "published": x.get("published"), "kind": x.get("kind"), "players": x.get("players") or [],
                                 "direction": x.get("direction"), "stat": x.get("stat"), "cats": [x.get("team")]})
        items = {}
        for r in mine:
            k = r.get("kind") or _kind(f"{r['headline']} {r.get('text') or ''}")
            pub = _parse(r.get("published"))
            key = f"{k}|{','.join(sorted(norm(p) for p in r.get('players') or [])) or norm((r['headline'] or '')[:40])}"
            c = items.setdefault(key, {"kind": k, "claim": r["headline"], "players": r.get("players") or [], "sources": {}, "published": pub,
                                       "direction": r.get("direction"), "stat": r.get("stat")})
            for u in r.get("urls") or [r.get("url")]:
                if u:
                    sk = _src_key(u) if r["source"] == "grok" else "espn.com"
                    c["sources"][sk] = {"url": u, "tier": "trusted" if sk == "espn.com" else _tier(sk, cf)}
        out = []
        for k, c in items.items():
            win = float(cf["kind_base_h"].get(c["kind"], 36)) + max(0, fx["hours_to_tip"])
            age = (now - c["published"]).total_seconds() / 3600 if c["published"] else None
            fresh = age is not None and age <= win
            ok = len(c["sources"]) >= 2 or any(s["tier"] == "trusted" for s in c["sources"].values())
            s = "stale" if not fresh else ("verified" if ok else "unverified")
            out.append({"kind": c["kind"], "status": s, "claim": c["claim"], "players": c["players"], "direction": c["direction"],
                        "stat": c["stat"], "published": c["published"].isoformat() if c["published"] else None,
                        "verify": {"age_h": None if age is None else round(age, 1), "window_h": round(win, 1), "sources": len(c["sources"]),
                                   "roster_check": "soccer: team-level only (gap)"}, "sources": list(c["sources"].values())})
        verified_n += sum(1 for o in out if o["status"] == "verified")
        cd = {"fixture": {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in fx.items()},
              "generated_at": datetime.now(ET).isoformat(timespec="seconds"), "pass": mode,
              "verified": [o for o in out if o["status"] == "verified"],
              "unverified": [dict(o, label="UNVERIFIED - context only") for o in out if o["status"] == "unverified"],
              "stale_count": sum(1 for o in out if o["status"] == "stale")}
        cards.append(cd)
        if not dry:
            _wj(SOC / "cards" / f"{fx['et_date']}_{fx['league']}_{norm(fx['away'])}_at_{norm(fx['home'])}.json", cd)
    if not dry:
        _wj(STATE, st)
    return {"fixtures": len(fixtures), "verified": verified_n}


# ── main pass ───────────────────────────────────────────────────────────────────────────
def run(mode="regular", dry=False, games=None, only_event=None):
    cf = cfg()
    now = _now()
    day = datetime.now(ET).date().isoformat()
    tc = teams()
    games = games or slate(now)
    if only_event:
        games = [g for g in games if g["event_id"] == only_event] or games
    if not games:
        _log(day, f"{mode}: no NBA games in the next 30 h")
    roster = live_roster()
    raw, errs = [], []
    n1, e = espn_news(roster, tc); raw += n1; errs += [e] if e else []
    try:
        raw += espn_injuries(tc)
    except Exception as e_:                             # noqa: BLE001
        errs.append(f"espn_injuries {type(e_).__name__}")
    n3, e3 = rss(roster, tc); raw += n3; errs += e3
    st = _rj(STATE, {}) or {}
    gl = st.setdefault("grok", {})
    grok_calls, grok_err, used = 0, None, {}
    ab = {k: v["display_name"] for k, v in tc.items()}
    todo = []
    for g in sorted(games, key=lambda x: x["hours_to_tip"]):
        if len(todo) >= cf["grok_max_games_per_run"] or g["hours_to_tip"] > cf["grok_window_h"]:
            continue
        last = _parse(gl.get(g["event_id"]))
        final = mode == "final" and (only_event is None or g["event_id"] == only_event)
        if mode == "final" and not final:
            continue
        if not final and last and (now - last).total_seconds() < cf["grok_min_gap_min"] * 60:
            continue
        if not dry:
            todo.append(g)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=max(1, int(cf.get("grok_parallel") or 4))) as ex:
        res = list(ex.map(lambda g: (g, grok_game(ab[g["home"]], ab[g["away"]], g["tip"].astimezone(ET).strftime("%Y-%m-%d %H:%M"))), todo))
    gcache = st.setdefault("grok_items", {})           # Grok finds carry between runs (re-verified every pass)
    live_ids = {g["event_id"] for g in games}
    for eid in list(gcache):
        if eid not in live_ids:
            gcache.pop(eid, None)
    fresh_ids = set()
    for g, (gi, usage, err) in res:
        grok_calls += 1
        if err:
            grok_err = err; continue
        gcache[g["event_id"]] = gi; fresh_ids.add(g["event_id"])
    res = [(g, (gcache[g["event_id"]], None, None)) for g in games if g["event_id"] in gcache]
    for g, (gi, usage, err) in res:
        gl[g["event_id"]] = now.isoformat()
        for k, v in (usage or {}).items():
            if isinstance(v, int):
                used[k] = used.get(k, 0) + v
        name2f = {v["display_name"].lower(): k for k, v in tc.items()}
        nick2f = {v["display_name"].split()[-1].lower(): k for k, v in tc.items()}
        for x in gi:
            urls = [u for u in x.get("sources") or [] if isinstance(u, str) and u.startswith("http")]
            if not urls:
                continue
            tm = str(x.get("team") or "").lower()
            f = name2f.get(tm) or next((nick2f[w] for w in reversed(tm.split()) if w in nick2f), None)
            players = [p for p in x.get("players") or [] if isinstance(p, str)]
            raw.append({"source": "grok", "urls": urls, "headline": x.get("claim"), "text": x.get("claim"),
                        "published": x.get("published"), "kind": x.get("kind") if x.get("kind") in dict(KIND_RE) or
                        x.get("kind") in ("injury", "status", "pregame") else None,
                        "players": players, "teams": [f] if f else [g["home"], g["away"]],
                        "claim_team": f if len(players) == 1 else None,
                        "status_word": x.get("status_word"), "direction": x.get("direction"), "stat": x.get("stat")})
    if grok_err:
        errs.append(grok_err)
        n = ollama_classify([r for r in raw if r["source"] != "espn_injuries"])
        errs.append(f"ollama fallback tagged {n}")
    items = verify(raw, games, roster, cf, now)
    cards = write_outputs(items, games, mode, day, dry=dry, extra={"grok_calls": grok_calls, "grok_tool_usage": used, "errors": errs})
    if not dry:
        st["last_run"] = now.isoformat(); st["last_mode"] = mode; _wj(STATE, st)
    cnt = {s: sum(1 for i in items if i["status"] == s) for s in ("verified", "unverified", "stale")}
    try:
        sc = soccer_pass(cf, mode, dry=dry)
    except Exception as e_:                             # noqa: BLE001
        sc = {"error": type(e_).__name__}
    msg = (f"{mode}: {len(games)} NBA games, raw {len(raw)} -> {cnt['verified']} verified / {cnt['unverified']} unverified / "
           f"{cnt['stale']} stale; grok calls {grok_calls}; soccer {sc}; errors {errs or 'none'}")
    _log(day, msg)
    for i in items:
        if i["status"] == "verified":
            _log(day, f"  VERIFIED [{i['kind']}] {', '.join(i['players']) or ','.join(i['teams'])}: {i['claim'][:140]} "
                      f"({i['verify']['sources']} src{' trusted' if i['verify']['trusted'] else ''})")
    return msg


# ── schedule helpers (used by updater.py) ───────────────────────────────────────────────
PREGAME_H = 3.0
FINAL_WINDOW_MIN = (40, 30)          # final sweep ~T-35


def interval_s(now=None):
    """Dynamic cadence: 15 min if any tip is 0..3 h away, else 60 min."""
    try:
        for g in slate(now, ahead_h=PREGAME_H):
            if 0 <= g["hours_to_tip"] <= PREGAME_H:
                return 15 * 60
    except Exception:                                   # noqa: BLE001
        pass
    return 60 * 60


def due_final(done, now=None):
    now = now or _now()
    hi, lo = FINAL_WINDOW_MIN
    out = []
    try:
        for g in slate(now, ahead_h=1):
            m = g["hours_to_tip"] * 60
            if lo <= m <= hi and not (done.get(g["event_id"]) or {}).get("ok"):
                out.append(g)
    except Exception:                                   # noqa: BLE001
        pass
    return out


# ── grading (autopsy) ───────────────────────────────────────────────────────────────────
def grade(rows=None):
    """Score verified narrative items against autopsy rows (state\\autopsy_rows.jsonl).
    directional item: hit when sign(actual - sim) matches direction on that player's stat.
    status 'out' item: hit when the player has no box line. Returns {by_kind, patterns} and updates kind_weight."""
    if rows is None:
        p = LB / "state" / "autopsy_rows.jsonl"
        rows = [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []
    idx = {}
    for r in rows:
        idx[(r.get("day"), r.get("home"), r.get("away"))] = r
        idx[str(r.get("game_key") or "")] = r
    items = [json.loads(l) for l in GRADE_ITEMS.read_text(encoding="utf-8").splitlines() if l.strip()] if GRADE_ITEMS.exists() else []
    acc = {}
    graded = 0
    for it in items:
        r = idx.get(f"nba:{it['event_id']}") or idx.get((it["day"], it["home"], it["away"]))
        if not r:
            continue
        box = {}
        for pl in r.get("players") or []:
            box.setdefault(norm(pl["name"]), {})[pl["stat"]] = pl
        for p in it["players"] or []:
            b = box.get(norm(p))
            if it.get("status_word") == "out" and it["kind"] in ("injury", "status"):
                acc.setdefault(f"nba:narrative:{it['kind']}_out:all", []).append(1.0 if not b else -1.0); graded += 1
            elif it.get("direction") in ("up", "down") and b:
                st_ = it.get("stat") if it.get("stat") in ("pts", "reb", "ast") else "pts"
                x = b.get(st_)
                if x and x.get("sim") is not None and x.get("actual") is not None:
                    e = (x["actual"] - x["sim"]) * (1 if it["direction"] == "up" else -1)
                    acc.setdefault(f"nba:narrative:{it['kind']}:all", []).append(e)
                    acc.setdefault(f"nba:narrative:{it['kind']}:{p}|{st_}", []).append(e); graded += 1
    import statistics as S, math
    pats = {}
    for k, v in acc.items():
        n = len(v); m = S.mean(v); sd = S.stdev(v) if n > 1 else 0.0
        t = m / (sd / math.sqrt(n)) if n > 1 and sd > 0 else 0.0
        pats[k] = {"n": n, "mean_err": round(m, 2), "sd": round(sd, 2), "t": round(t, 2), "significant": n >= 8 and abs(t) >= 2.0,
                   "hit_rate": round(sum(1 for x in v if x > 0) / n, 3)}
    cf = cfg()
    for k, v in pats.items():                           # learn per-kind weight (bounded, shrunk toward 1)
        if k.endswith(":all") and v["n"] >= 5:
            kind = k.split(":")[2]
            cf["kind_weight"][kind] = round(max(0.5, min(1.5, 1 + (v["hit_rate"] - 0.5) * min(1.0, v["n"] / 30))), 3)
    _wj(CFG, cf)
    return {"items_logged": len(items), "graded": graded, "patterns": pats, "kind_weight": cf["kind_weight"]}


if __name__ == "__main__":
    a = sys.argv[1:]
    sys.path.insert(0, str(HERE))
    if "--run" in a:
        ev = a[a.index("--event") + 1] if "--event" in a else None
        print(run("final" if "--final" in a else "regular", dry="--dry" in a, only_event=ev))
    elif "--card" in a:
        i = a.index("--card")
        print(json.dumps(card_for(a[i + 1], a[i + 2]), indent=1, ensure_ascii=False))
    elif "--grade" in a:
        print(json.dumps(grade(), indent=1))
    else:
        print(__doc__)
