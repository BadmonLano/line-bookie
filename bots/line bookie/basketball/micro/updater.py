#!/usr/bin/env python3
r"""
updater.py - hands-off data refresh for the basketball sector (2026-10-17).

Runs INSIDE line_bookie.py / basketball.py while the owner has it open: a daemon thread ticks
every minute and runs whatever is due. No Windows scheduled task, no service. Each job runs
in its own child process (python updater.py --job NAME), so a hung or crashing job can never
take the sim or the menu down, and its console output goes to logs\updater.log only.

JOBS                     every     source (home IP = stats.nba.com, blocks datacenters)
  rollover               24h       local: Finals done (Jun-Sep) or new season -> freeze data\priors\<season>.json, switch seasons
  next_season            24h       ESPN, Jun-Sep only: next season's schedule once released -> data\schedules\<season>.json
  rules_watch            7d        official.nba.com feed: rule-change / points-of-emphasis news -> logs\rules_alert.json (alert only)
  status                 12h       ESPN: roster membership/arrived/departed, injuries, status news, schedule dates
  rosters_stats          24h       ESPN: full roster sync, coach, full schedule (pre/regular/play-in/playoffs), injuries, stats
  depth                  24h       ESPN depth charts -> data\teams\<t>\depth.json
  rookies                24h       ESPN draft + college/G League -> rookie_estimates.json (only when a no-history player appears)
  gamelogs               24h       stats.nba.com (home IP) leaguegamelog this season -> priors\gamelogs_<s>.json, form tails rebuilt
  nba_weekly             7d        stats.nba.com (home IP) nba_refresh --overwrite this season + tendencies
  pretip                 per game  ESPN: injuries + depth for both teams 90..0 min before tip (once per game)
  lineups                per game  NBA daily lineups + ESPN: confirmed starters, inactives, minutes limits
                                   35..0 min before tip, retried every 4 min until confirmed -> data\teams\<t>\pretip.json
  news                   15m/60m   news_intake: ESPN news+injuries, RSS, Grok X/web; verified -> data\\news; final sweep T-35
  autopsy                2h        ESPN finals for games with logged sims/coached runs -> logs\autopsy\ (report only, never retunes)

Failures: 3 tries with backoff (30s, 120s), then the job waits RETRY_AFTER and tries again.
Everything goes to basketball\logs\updater.log; basketball\logs\updater_status.json keeps the
last success / try / error per job. staleness() is what the sim and coach packets carry.

    python updater.py --status                 # staleness table
    python updater.py --job status [--dry]     # one job now (dry = read-only pulls, no writes)
    python updater.py --due                    # run everything due now, then exit
    python updater.py --loop                   # foreground loop (same thing the menu thread does)
"""
import json
import os
import subprocess
import sys
import threading
import time
import traceback
HALT = threading.Event()   # set by Background.stop(): run_job starts nothing new after a stop
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
LOGS = BASE / "logs"
STATUS_FILE = Path(os.environ.get("KALSHI_UPDATER_STATUS") or (LOGS / "updater_status.json"))
LOG_FILE = LOGS / "updater.log"
CONFIG_FILE = BASE / "config.json"

H = 3600
JOBS = {
    #  name           interval  stale_after  home_ip  timeout   what
    "rollover":      (24 * H,   48 * H,      False,   10 * 60,  "new season -> freeze priors snapshot, switch season"),
    "status":        (12 * H,   36 * H,      False,   20 * 60,  "ESPN roster membership, injuries, status news, schedule dates"),
    "rosters_stats": (24 * H,   60 * H,      False,   90 * 60,  "ESPN full roster sync + schedule + season stats + game logs"),
    "depth":         (24 * H,   48 * H,      False,   15 * 60,  "ESPN depth charts"),
    "rookies":       (24 * H,   72 * H,      False,   20 * 60,  "rookie estimates for no-history players"),
    "gamelogs":      (24 * H,   60 * H,      True,    15 * 60,  "stats.nba.com league game logs + form tails"),
    "nba_weekly":    (7 * 24 * H, 10 * 24 * H, True,  60 * 60,  "stats.nba.com advanced/synergy/shooting/clutch + tendencies"),
    "next_season":   (24 * H,   72 * H,      False,   30 * 60,  "next season's schedule once released (Jun-Sep)"),
    "rules_watch":   (7 * 24 * H, 10 * 24 * H, False, 5 * 60,   "official rule-change news -> alert only (never edits the engine)"),
    "autopsy":       (2 * H,    12 * H,      False,   20 * 60,  "real finals vs logged sims/coached runs -> logs\\autopsy (recommend only)"),
    "recent_minutes": (12 * H,  48 * H,      False,   20 * 60,  "ESPN box minutes this season (preseason incl.) -> data\\priors\\recent_minutes_<season>.json"),
    "playbooks":     (7 * 24 * H, 10 * 24 * H, True,  20 * 60,  "stats.nba.com shot zones/tracking/clutch/1Q -> playbook fields (+ derived PnR coverage)"),
    "shadow":        (20 * 60,  24 * H,      False,   30 * 60,  "game day: quiet 400-sim uncoached MC for every game -> logs\\shadow (autopsy baseline)"),
    "roles":         (24 * H,   48 * H,      False,   10 * 60,  "player roles + attributes from usage/play types/clutch (local rebuild, shrunk) -> data\\_roles"),
    "roles_tracking": (7 * 24 * H, 10 * 24 * H, True, 20 * 60,  "stats.nba.com player tracking (speed, touches, drives, boards, hustle), then roles rebuild"),
    "running":       (24 * H,   60 * H,      True,    20 * 60,  "stats.nba.com per-date SpeedDistance (miles, speed) -> data\\_roles\\nba_running_<season>.json (fatigue meter)"),
    "refs":          (30 * 60,  24 * H,      False,   5 * 60,   "official.nba.com tonight's referee crews (posted ~9 AM ET) -> data\\referees\\assignments.json"),
    "news":          (60 * 60,  6 * H,       False,   25 * 60,  "news_intake: ESPN news/injuries + RSS + Grok X/web search, verified -> data\\news (15 min inside 3 h of a tip, final sweep T-35)"),
}
ORDER = ["rollover", "status", "rosters_stats", "depth", "rookies", "gamelogs", "nba_weekly", "next_season", "rules_watch",
         "autopsy", "recent_minutes", "playbooks", "roles", "roles_tracking", "running", "refs", "news", "shadow"]       # shadow last: lowest priority
OFFSEASON_ONLY = {"next_season"}            # never stale outside Jun-Sep
NOT_SIM_DATA = {"next_season", "rules_watch", "autopsy", "shadow", "refs", "news"}   # shown in the status table, never a sim/packet STALE flag
BACKOFF = (30, 120)
RETRY_AFTER = 2 * H
PRETIP_WINDOW_MIN = (90, 0)          # refresh when tip is 90..0 minutes away
PRETIP_SLOTS = (("p90", 90, 31), ("p30", 30, 0))   # 2026-10-20: two passes, ~T-90 and ~T-30
LINEUPS_WINDOW_MIN = (35, 0)         # confirmed starters/inactives: 35..0 minutes before tip
LINEUPS_RETRY_MIN = 4                # until the feed says Confirmed
PRETIP_STALE_MIN = 120               # a sim inside 2h of tip without a pre-tip refresh is flagged


# ── small io ────────────────────────────────────────────────────────────────────────────
def _now():
    return datetime.now(timezone.utc)


def _iso(d=None):
    return (d or _now()).isoformat(timespec="seconds")


def _parse(v):
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def log(msg):
    LOGS.mkdir(parents=True, exist_ok=True)
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [updater] {msg}"
    with LOG_FILE.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


_LOCK = threading.Lock()


def load_status():
    try:
        return json.loads(STATUS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"jobs": {}, "pretip": {}}


def save_status(st):
    with _LOCK:
        STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATUS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, indent=1, default=str), encoding="utf-8")
        os.replace(tmp, STATUS_FILE)


def load_config():
    try:
        c = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        c = {}
    c.setdefault("updater", {}).setdefault("enabled", True)
    a = c.setdefault("auto_runs", {})
    a.setdefault("enabled", False); a.setdefault("hours_ahead", 3); a.setdefault("sims", 1000)
    a.setdefault("send_to_agent", False)
    k = c.setdefault("coach", {})
    k.setdefault("sides", "coin_flip"); k.setdefault("grok_spec", "xai:grok"); k.setdefault("gork_spec", "xai:gork")
    c.setdefault("coach_brief", "compact")          # compact | legacy (old 12.6k-token packet)
    # autopsy tuning: agent_inbox set (path, or "agent" = the shared inbox) -> tuning packets go to the
    # agent; empty -> Recommended tunes queue in the menu (never auto-applied)
    c.setdefault("tuning", {}).setdefault("agent_inbox", "")
    # team selector: "all" or a list of team folders. Followed teams get coached games, cards, odds,
    # owner-inbox items and agent packets. Data updates and shadow sims stay league-wide.
    c.setdefault("followed_teams", "all")
    k.setdefault("matchup", "gork")                 # providers.py: gork | grok_claude | grok_openai | claude_claude | openai_openai
    return c


def followed(cfg=None):
    """set of followed team folders, or None = all teams."""
    v = (cfg or load_config()).get("followed_teams", "all")
    if v in (None, "all", "", []) or not isinstance(v, list):
        return None
    return set(v)


def is_followed(*folders, cfg=None):
    """True when any of these teams is followed (a game is followed if either side is)."""
    f = followed(cfg)
    return f is None or any(x in f for x in folders)


def save_config(c):
    tmp = CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(c, indent=1), encoding="utf-8")
    os.replace(tmp, CONFIG_FILE)


# ── season / schedule helpers (no network) ─────────────────────────────────────────────
def _micro_path():
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))


def current_season(now=None):
    now = now or datetime.now()
    y = now.year if now.month >= 10 else now.year - 1
    return f"{y}-{str(y + 1)[-2:]}"


def last_completed(now=None):
    y = int(current_season(now)[:4]) - 1
    return f"{y}-{str(y + 1)[-2:]}"


def all_games(season_type=None):
    """Every scheduled game once, from the 30 team.json files: event_id, home, away, tip (UTC)."""
    _micro_path()
    import jengine as sim
    import teamabbr as TA
    cfg = sim.load_teams_config()
    ab = TA.expand({(m.get("abbrev") or "").upper(): f for f, m in cfg.items()})
    out = {}
    for g in _next_season_games():
        if season_type and g.get("season_type") != season_type:
            continue
        out[g["event_id"]] = g
    for f in cfg:
        tj = sim._load_json(sim.team_dir(f) / "team.json", default={})
        for g in tj.get("schedule") or []:
            if season_type and g.get("season_type") != season_type:
                continue
            opp = ab.get(str(g.get("opponent") or "").upper())
            if not opp or (g.get("event_id") in out and out[g.get("event_id")].get("source") != "next_season"):
                continue
            home, away = (f, opp) if g.get("home_away") == "home" else (opp, f)
            out[g.get("event_id")] = {"event_id": g.get("event_id"), "home": home, "away": away,
                                     "tip": _parse(g.get("date")), "season_type": g.get("season_type"),
                                     "completed": bool(g.get("completed")), "short": g.get("short_name")}
    return sorted(out.values(), key=lambda g: g["tip"] or _now())


def schedules_dir():
    _micro_path()
    import jengine as sim
    return Path(sim.KALSHI_DIR) / "schedules"


def _next_season_games():
    """Games from data/schedules/<season>.json for seasons not yet current (next_season job).
    team.json rows win on the same event id once the season flips and ESPN serves it by default."""
    out = []
    try:
        cur = current_season()
        for fp in sorted(schedules_dir().glob("20??-??.json")):
            if fp.stem <= cur:
                continue
            blob = json.loads(fp.read_text(encoding="utf-8"))
            for g in blob.get("games") or []:
                out.append(dict(g, tip=_parse(g.get("tip")), completed=bool(g.get("completed")),
                                source="next_season"))
    except Exception:                          # noqa: BLE001
        pass
    return out


def next_season_label(now=None):
    y = int(current_season(now)[:4]) + 1
    return f"{y}-{str(y + 1)[-2:]}"


def finals_done(now=None):
    """True once this season's postseason is fully played (Jun-Sep): every stored 'Postseason'
    game of the current season is completed and none is still scheduled."""
    now = now or datetime.now()
    if now.month not in (6, 7, 8, 9):
        return False
    season = current_season(now)
    start = _parse(f"{int(season[:4]) + 1}-04-01T00:00:00+00:00")
    post = [g for g in all_games() if (g.get("season_type") or "").lower().startswith("post")
            and g["tip"] and g["tip"] >= start]
    return bool(post) and all(g["completed"] for g in post)


def regular_games_played(season=None):
    season = season or current_season()
    start = _parse(f"{season[:4]}-10-01T00:00:00+00:00")
    return sum(1 for g in all_games("Regular Season")
               if g["completed"] or (g["tip"] and start <= g["tip"] < _now() - timedelta(hours=4)))


# ── jobs (run in the child process) ────────────────────────────────────────────────────
def _tt():
    _micro_path()
    import team_tracker as T
    return T


def job_rollover(dry=False):
    st = load_status()
    cur, last = current_season(), last_completed()
    _micro_path()
    import blend as BL
    # 1) right after the Finals (Jun-Sep): freeze the season that just ended, before summer
    #    roster/stat syncs can touch the player files. The Oct 1 rule below is the fallback.
    early = BL.PRIOR_DIR / f"{cur}.json"
    early_msg = ""
    try:
        if not early.exists() and finals_done():
            if dry:
                early_msg = f"; Finals done -> would freeze {early.name} now"
            else:
                BL.snapshot(cur, quiet=True, allow_current=True)
                st = load_status(); st["frozen_after_finals"] = {"season": cur, "at": _iso()}; save_status(st)
                early_msg = f"; Finals done -> froze {early.name}"
    except Exception as e:                      # noqa: BLE001
        early_msg = f"; finals check failed ({type(e).__name__}: {e})"
    snap = BL.PRIOR_DIR / f"{last}.json"
    seen = st.get("season")
    msg = f"season now {cur} (stored {seen}); prior snapshot {last} {'exists' if snap.exists() else 'MISSING'}" + early_msg
    if dry:
        return msg + (" -> would freeze" if not snap.exists() else "") + (" -> would switch" if seen != cur else "")
    if not snap.exists():
        BL.snapshot(last)                   # only completed-season stats are frozen (never the current)
        msg += f"; froze {snap.name}"
    if seen != cur:
        st = load_status(); st["season"] = cur; st["season_switched_at"] = _iso(); save_status(st)
        msg += f"; switched {seen} -> {cur} (nba_refresh/gamelogs now use {cur} once it has games)"
    return msg


def job_status(dry=False, teams="all"):
    import asyncio
    T = _tt()
    if dry:
        async def _d():
            inj = await T.fetch_league_injuries()
            cfg = T.load_teams_config()
            k = teams.split(",")[0] if teams and teams != "all" and teams.split(",")[0] in cfg else next(iter(cfg))
            r = await T.fetch_verified_roster(k, cfg[k])
            return f"injuries {len(inj or {})} players listed; {k} roster ok={r.get('ok')} n={len(r.get('roster') or [])}"
        return asyncio.run(_d())
    for t in (teams.split(",") if teams != "all" else ["all"]):
        asyncio.run(T.run_status_once(t))
    return f"status pass {teams} done"


def job_rosters_stats(dry=False):
    import asyncio
    T = _tt()
    if dry:
        async def _d():
            cfg = T.load_teams_config()
            k = next(iter(cfg))
            sch = await T.fetch_team_schedule(cfg[k]["espn_team_id"], cfg[k].get("display_name", ""))
            return f"{k}: schedule {len(sch)} games from ESPN (dry, nothing written)"
        return asyncio.run(_d())
    res = asyncio.run(T.run_once("all")) or []
    bad = [r.get("team") for r in res if not r.get("ok")]
    if bad and len(bad) > len(res) // 2:
        raise RuntimeError(f"{len(bad)}/{len(res)} teams failed: {bad[:6]}")
    return f"{len(res) - len(bad)}/{len(res)} teams synced" + (f"; failed {bad}" if bad else "")


def job_depth(dry=False, teams=None):
    _micro_path()
    import depth_charts as DC
    import jengine as sim
    folders = teams.split(",") if teams else list(sim.load_teams_config().keys())
    if dry:
        b = DC.fetch_team(folders[0])
        return f"{folders[0]} depth fetched, starters {b.get('starters')} (dry, not saved)"
    ok, failed = DC.refresh(folders, quiet=True)
    if failed and len(failed) > len(folders) // 2:
        raise RuntimeError(f"depth failed for {len(failed)}: {failed[:4]}")
    return f"depth {len(ok)} ok, {len(failed)} failed {[f for f, _ in failed]}"


def job_rookies(dry=False):
    _micro_path()
    import rookie_estimates as RE
    have = set(RE.load().keys()) if hasattr(RE, "load") else set()
    tg = RE.targets()
    new = [f"{t}/{s}" for t, s, _ in tg if f"{t}/{s}" not in have]
    if dry or not new:
        return f"{len(tg)} no-history players, {len(new)} without an estimate" + (f": {new[:6]}" if new else "")
    RE.build()
    return f"rebuilt rookie_estimates for {len(tg)} ({len(new)} new: {new[:6]})"


def _leaguegamelog(season):
    import asyncio
    T = _tt()
    js = asyncio.run(T.nba_stats_get("leaguegamelog", {
        "Counter": 0, "Direction": "ASC", "LeagueID": "00", "PlayerOrTeam": "P",
        "Season": season, "SeasonType": "Regular Season", "Sorter": "DATE"}, retries=3, timeout=200.0))
    rs = (js or {}).get("resultSets") or []
    if not rs:
        raise RuntimeError("leaguegamelog: empty response (blocked? stats.nba.com needs the home IP)")
    hd, rows = rs[0]["headers"], rs[0]["rowSet"]
    ix = {h: i for i, h in enumerate(hd)}
    return [[r[ix["PLAYER_ID"]], r[ix["PLAYER_NAME"]], r[ix["TEAM_ABBREVIATION"]], r[ix["GAME_DATE"]],
             r[ix["MIN"]], r[ix["PTS"]]] for r in rows]


def job_gamelogs(dry=False):
    cur = current_season()
    n = regular_games_played(cur)
    if n == 0 and not dry:
        return f"skip: no {cur} regular-season games played yet (tails stay on prior seasons)"
    season = cur if n else last_completed()
    rows = _leaguegamelog(season)
    if dry:
        return f"leaguegamelog {season}: {len(rows)} player-game rows (dry, not saved)"
    _micro_path()
    import form as FORM
    pdir = Path(FORM.TAILS_FILE).parent
    tmp = pdir / f"gamelogs_{season}.tmp"
    tmp.write_text(json.dumps({"season": season, "fetched_at": _iso(), "rows": rows}), encoding="utf-8")
    os.replace(tmp, pdir / f"gamelogs_{season}.json")
    FORM.build_tails()
    return f"gamelogs_{season}.json {len(rows)} rows; form tails rebuilt"


def job_nba_weekly(dry=False):
    cur = current_season()
    n = regular_games_played(cur)
    season = cur if n else last_completed()
    if not n and not dry:
        return f"skip: {cur} has no games yet; {season} NBA.com data already loaded (run with --force-season to redo)"
    args = [sys.executable, str(HERE / "nba_refresh.py"), "--season", season, "--overwrite"]
    if dry:
        args.append("--dry")
    r = subprocess.run(args, cwd=str(HERE), capture_output=True, text=True, timeout=JOBS["nba_weekly"][3])
    tail = (r.stdout or "").strip().splitlines()[-3:]
    if r.returncode != 0:
        raise RuntimeError(f"nba_refresh exit {r.returncode}: {' | '.join(tail)}")
    if not dry:
        subprocess.run([sys.executable, str(HERE / "nba_refresh.py"), "--tendencies-only"], cwd=str(HERE),
                       capture_output=True, text=True, timeout=600)
        # team defensive Transition/Cut/OffRebound/Misc (coach briefing only; engine untouched)
        subprocess.run([sys.executable, str(HERE / "team_tracker.py"), "--def-extra"], cwd=str(HERE),
                       capture_output=True, text=True, timeout=600)
    return f"nba_refresh {season} {'dry' if dry else 'overwrite'}: {' | '.join(tail)}"


def job_next_season(dry=False):
    """Jun-Sep: once ESPN has next season's regular-season schedule, pull all 30 teams into
    data/schedules/<next>.json (all_games() serves it, so the menu can sim opening night before
    the Oct 1 season switch). Nothing in team.json is touched."""
    import asyncio
    now = datetime.now()
    if now.month not in (6, 7, 8, 9) and not dry:
        return f"skip: outside the Jun-Sep window (season {current_season()})"
    nxt = next_season_label(now)
    espn_year = int(nxt[:4]) + 1                # ESPN labels a season by the year it ends
    T = _tt()
    import teamabbr as TA
    cfg = T.load_teams_config()
    ab = TA.expand({(m.get("abbrev") or "").upper(): f for f, m in cfg.items()})

    async def _run():
        k0 = next(iter(cfg))
        probe = await T.fetch_team_schedule(cfg[k0]["espn_team_id"], cfg[k0].get("display_name", ""), season_year=espn_year)
        reg = [g for g in probe if (g.get("season_type") or "") == "Regular Season"]
        if not reg:
            return None, f"{nxt} schedule not released yet ({k0}: 0 regular-season games)"
        if dry:
            return None, f"{nxt} schedule IS out ({k0}: {len(reg)} regular-season games); dry, not saved"
        games, bad = {}, []
        for f, meta in cfg.items():
            try:
                sch = await T.fetch_team_schedule(meta["espn_team_id"], meta.get("display_name", ""), season_year=espn_year)
            except Exception:                   # noqa: BLE001
                sch = []
            if not sch:
                bad.append(f); continue
            for g in sch:
                opp = ab.get(str(g.get("opponent") or "").upper())
                if not opp or not g.get("event_id") or g["event_id"] in games:
                    continue
                home, away = (f, opp) if g.get("home_away") == "home" else (opp, f)
                games[g["event_id"]] = {"event_id": g["event_id"], "home": home, "away": away, "tip": g.get("date"),
                                        "season_type": g.get("season_type"), "completed": bool(g.get("completed")),
                                        "short": g.get("short_name")}
        return games, bad

    games, info = asyncio.run(_run())
    if games is None:
        return info
    if len(info) > len(cfg) // 2:
        raise RuntimeError(f"next-season schedule: {len(info)}/{len(cfg)} teams empty: {info[:6]}")
    d = schedules_dir(); d.mkdir(parents=True, exist_ok=True)
    rows = sorted(games.values(), key=lambda g: g["tip"] or "")
    fp = d / f"{nxt}.json"
    tmp = fp.with_suffix(".tmp")
    tmp.write_text(json.dumps({"season": nxt, "espn_season": espn_year, "fetched_at": _iso(), "games": rows},
                              indent=1), encoding="utf-8")
    os.replace(tmp, fp)
    n_reg = sum(1 for g in rows if g["season_type"] == "Regular Season")
    return f"{fp.name}: {len(rows)} games ({n_reg} regular season)" + (f"; empty teams {info}" if info else "")


RULES_FEEDS = ("https://official.nba.com/feed/",)
RULES_KEYWORDS = ("rule change", "rules change", "rule changes", "playing rule", "rule book", "rulebook",
                  "competition committee", "board of governors", "points of emphasis", "areas of focus",
                  "new rule", "rules for", "approves", "approved")
RULES_ALERT_FILE = LOGS / "rules_alert.json"
RULES_ALERT_DAYS = 30                       # an alert shows on cards / packets this long after the post


def job_rules_watch(dry=False):
    """Weekly, isolated: read the official NBA officiating feed, flag rule-change style posts.
    Writes logs/rules_alert.json ONLY. Never edits the engine; a human decides what changes."""
    import re
    import urllib.request
    import email.utils
    items, errs = [], []
    for url in RULES_FEEDS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 line-bookie rules_watch"})
            xml = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "replace")
        except Exception as e:                  # noqa: BLE001
            errs.append(f"{url}: {type(e).__name__}"); continue
        for blk in re.findall(r"<item>(.*?)</item>", xml, flags=re.S):
            g = lambda tag: (re.search(rf"<{tag}>(.*?)</{tag}>", blk, flags=re.S) or [None, ""])[1]
            title = re.sub(r"<!\[CDATA\[|\]\]>", "", g("title")).strip()
            desc = re.sub(r"<[^>]+>|<!\[CDATA\[|\]\]>", " ", g("description"))
            text = f"{title} {desc}".lower().replace("&#8217;", "'")
            hit = [k for k in RULES_KEYWORDS if k in text]
            if not hit:
                continue
            try:
                when = email.utils.parsedate_to_datetime(g("pubDate").strip()).astimezone(timezone.utc)
            except Exception:                   # noqa: BLE001
                when = None
            items.append({"title": title.replace("&#8217;", "'").replace("&#8211;", "-"), "link": g("link").strip(),
                          "published": when.isoformat(timespec="seconds") if when else None, "matched": hit[:3],
                          "feed": url})
    if errs and not items and len(errs) == len(RULES_FEEDS):
        raise RuntimeError("rules feeds unreachable: " + "; ".join(errs))
    if dry:
        return f"{len(items)} rule-style posts: " + " | ".join(i["title"] for i in items[:4])
    try:
        prev = json.loads(RULES_ALERT_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        prev = {}
    seen = set(prev.get("seen") or [])
    new = [i for i in items if i["link"] not in seen]
    blob = {"checked_at": _iso(), "note": "alert only; the engine is never edited automatically",
            "items": items, "new_this_check": [i["link"] for i in new],
            "seen": sorted(seen | {i["link"] for i in items}), "errors": errs}
    LOGS.mkdir(parents=True, exist_ok=True)
    tmp = RULES_ALERT_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(blob, indent=1), encoding="utf-8")
    os.replace(tmp, RULES_ALERT_FILE)
    for i in new:
        log(f"RULES ALERT: {i['title']} ({i['published']}) {i['link']}")
    return f"{len(items)} rule-style posts, {len(new)} new" + (f"; feed errors {errs}" if errs else "")


def rules_alert(now=None):
    """Active alert for cards / packets: newest rule-style post in the last RULES_ALERT_DAYS, else None."""
    try:
        blob = json.loads(RULES_ALERT_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    now = now or _now()
    live = [i for i in blob.get("items") or []
            if _parse(i.get("published")) and (now - _parse(i["published"])).days <= RULES_ALERT_DAYS]
    if not live:
        return None
    top = max(live, key=lambda i: i["published"])
    return {"headline": top["title"], "link": top["link"], "published": top["published"], "count": len(live),
            "note": "official rule news; check before trusting the engine's rules (alert only, nothing auto-edited)"}


def job_lineups(dry=False, teams=""):
    """teams = 'home,away|event_id'. Writes pretip.json for both (lineups.py)."""
    _micro_path()
    import lineups as LU
    tm, _, eid = str(teams or "").partition("|")
    folders = [x for x in tm.split(",") if x]
    if not folders:
        return "no teams"
    return LU.refresh(folders, event_id=eid or None, dry=dry)


def job_autopsy(dry=False):
    _micro_path()
    import autopsy as AU
    return AU.run(dry=dry)


def job_recent_minutes(dry=False):
    _micro_path()
    import recent_minutes as RM
    return RM.refresh(dry=dry)


def job_playbooks(dry=False):
    _micro_path()
    import playbooks as PB
    r = PB.run(dry=dry)
    return f"{r['season']}: files {r['files_written']}, errors {r['errors'] or 'none'}"


def job_shadow(dry=False):
    _micro_path()
    import shadow as SH
    return SH.run(dry=dry)


ROLES_MIN_GAMES = 150       # ~10 games a team before this season's tracking replaces last season's


def job_roles(dry=False, teams=""):
    """Daily roles rebuild (local). teams='trigger': only when a trade / injury return shows up."""
    _micro_path()
    import shadow as SH
    import bb_roles as BR
    SH.low_priority()
    return BR.refresh("trigger" if teams == "trigger" else "daily", dry=dry)


def job_roles_tracking(dry=False):
    """Weekly tracking pull (home IP, polite) + rebuild. Last season's tracking until this one has games."""
    _micro_path()
    import shadow as SH
    import bb_roles as BR
    SH.low_priority()
    cur = current_season()
    season = cur if regular_games_played(cur) >= ROLES_MIN_GAMES else last_completed()
    return BR.refresh("weekly", dry=dry, season=season)


def job_running(dry=False):
    """Daily per-date player distance pull (home IP, ~3 s/request). Used only when data_sources.running is on."""
    _micro_path()
    import asyncio
    import bb_load as BL
    if dry:
        return "dry: would fetch missing SpeedDistance dates for " + current_season()
    r = asyncio.run(BL.refresh(current_season(), max_days=40))
    return f"running {r['season']}: fetched {r['got']}/{r['todo']} dates, {r['days']} on file"


def job_refs(dry=False):
    """2026-10-20 gap 4: tonight's crews from official.nba.com. Not posted yet -> fail, retried in 30 min."""
    _micro_path()
    import ref_assign as RA
    ok, msg = RA.run(dry=dry)
    if not ok:
        raise RuntimeError(msg)
    return msg


def job_news(dry=False, teams=""):
    """2026-10-30 news_intake. teams='final|<event_id>' = the ~T-35 final sweep for one game."""
    _micro_path()
    import news_intake as NI
    if str(teams or "").startswith("final"):
        return NI.run("final", dry=dry, only_event=str(teams).partition("|")[2] or None)
    return NI.run("regular", dry=dry)


def _interval(job, now=None):
    """news is dynamic (15 min inside 3 h of a tip, else 60 min); every other job keeps its fixed interval."""
    if job == "news":
        try:
            _micro_path()
            import news_intake as NI
            return NI.interval_s(now)
        except Exception:                      # noqa: BLE001
            return JOBS[job][0]
    return JOBS[job][0]


def job_pretip(dry=False, teams=""):
    a = job_status(dry=dry, teams=teams) if teams else "no teams"
    b = job_depth(dry=dry, teams=teams) if teams else ""
    return f"{a}; {b}"


RUNNERS = {"rollover": job_rollover, "status": job_status, "rosters_stats": job_rosters_stats,
           "depth": job_depth, "rookies": job_rookies, "gamelogs": job_gamelogs,
           "nba_weekly": job_nba_weekly, "pretip": job_pretip, "next_season": job_next_season,
           "rules_watch": job_rules_watch, "lineups": job_lineups, "autopsy": job_autopsy,
           "recent_minutes": job_recent_minutes, "playbooks": job_playbooks, "shadow": job_shadow,
           "roles": job_roles, "roles_trigger": lambda dry=False: job_roles(dry=dry, teams="trigger"),
           "roles_tracking": job_roles_tracking, "running": job_running, "refs": job_refs, "news": job_news}
ROLE_TRIGGER_AFTER = ("status", "rosters_stats", "pretip", "lineups")   # trades / injury returns land here


def _child(job, dry, teams):
    """Child-process entry: run one job, print one RESULT line."""
    try:
        fn = RUNNERS[job]
        kw = {"dry": dry}
        if job in ("pretip", "lineups") or (job in ("status", "depth", "news") and teams):
            kw["teams"] = teams
        msg = fn(**kw)
        print("RESULT OK " + json.dumps(str(msg)))
        return 0
    except Exception as e:                      # noqa: BLE001
        traceback.print_exc()
        print("RESULT FAIL " + json.dumps(f"{type(e).__name__}: {e}"[:400]))
        return 1


# ── parent side: run with retries, record status ───────────────────────────────────────
def run_job(job, dry=False, teams=None, tries=None, backoff=BACKOFF, quiet=True):
    """Run one job in a child process with retries. Never raises. Returns (ok, message)."""
    if HALT.is_set():
        return False, "stopped"
    tries = tries or (len(backoff) + 1)
    timeout = JOBS.get(job, (0, 0, False, 30 * 60))[3]
    st = load_status()
    rec = st.setdefault("jobs", {}).setdefault(job + (":dry" if dry else ""), {})
    rec["running_since"] = _iso(); save_status(st)
    msg, ok = "", False
    for attempt in range(tries):
        if HALT.is_set():
            msg = "stopped"
            break
        cmd = [sys.executable, str(Path(__file__).resolve()), "--child", job] + (["--dry"] if dry else []) \
            + (["--teams", teams] if teams else [])
        log(f"{job}{' DRY' if dry else ''}{' ' + teams if teams else ''} attempt {attempt + 1}/{tries}")
        try:
            r = subprocess.run(cmd, cwd=str(HERE), capture_output=True, text=True, timeout=timeout,
                               encoding="utf-8", errors="replace",
                               env=dict(os.environ, PYTHONIOENCODING="utf-8"))
            out = (r.stdout or "") + (r.stderr or "")
            with LOG_FILE.open("a", encoding="utf-8") as fh:
                for ln in out.strip().splitlines()[-40:]:
                    fh.write(f"    | {ln}\n")
            res = [ln for ln in (r.stdout or "").splitlines() if ln.startswith("RESULT ")]
            if res and res[-1].startswith("RESULT OK"):
                ok, msg = True, json.loads(res[-1][len("RESULT OK "):])
            else:
                msg = json.loads(res[-1].split(" ", 2)[2]) if res else f"exit {r.returncode}, no result line"
        except subprocess.TimeoutExpired:
            msg = f"timeout after {timeout}s"
        except Exception as e:                  # noqa: BLE001
            msg = f"{type(e).__name__}: {e}"
        if ok:
            break
        log(f"{job} failed: {msg}")
        if attempt < tries - 1:
            time.sleep(backoff[min(attempt, len(backoff) - 1)])
    st = load_status()
    rec = st.setdefault("jobs", {}).setdefault(job + (":dry" if dry else ""), {})
    rec.pop("running_since", None)
    rec["last_try"] = _iso()
    rec["home_ip"] = JOBS.get(job, (0, 0, False))[2]
    if ok:
        rec.update(last_ok=_iso(), last_msg=msg, fails=0, last_error=None)
    else:
        rec.update(last_error=msg, fails=int(rec.get("fails") or 0) + 1)
    save_status(st)
    log(f"{job}{' DRY' if dry else ''} {'OK' if ok else 'FAILED'}: {msg}")
    if not quiet:
        print(f"  {job:<14} {'OK ' if ok else 'FAIL'} {msg}")
    return ok, msg


def _data_age_fallback():
    """First boot (no status file yet): read the stamps already on disk."""
    _micro_path()
    try:
        import jengine as sim
        cfg = sim.load_teams_config()
        def newest(vals):
            v = [x for x in (_parse(a) for a in vals) if x]
            return max(v) if v else None
        tj = [sim._load_json(sim.team_dir(f) / "team.json", default={}) for f in cfg]
        dj = [sim._load_json(sim.team_dir(f) / "depth.json", default={}) for f in cfg]
        rs = [t.get("roster_last_synced") for t in tj]
        ss = [t.get("status_news_last_synced") for t in tj]
        out = {"status": newest(ss), "rosters_stats": newest(rs), "depth": newest(d.get("fetched_at") for d in dj)}
        try:                                    # roles / tracking: stamps inside data\_roles (bb_roles.health)
            import bb_roles as BR
            hb = BR.health()
            if hb.get("roles_built"):
                out["roles"] = datetime.strptime(hb["roles_built"], "%Y-%m-%d %H:%M").astimezone(timezone.utc)
            if hb.get("tracking_fetched"):
                out["roles_tracking"] = datetime.strptime(hb["tracking_fetched"][:19], "%Y-%m-%dT%H:%M:%S").astimezone(timezone.utc)
        except Exception:                      # noqa: BLE001
            pass
        # rookies had no stamp here, so a never-run job read STALE even with a fresh
        # rookie_estimates.json on disk (the 'DATA STALE: rookies' on the 2026-10-17 card)
        try:
            est = Path(sim.KALSHI_DIR) / "estimates" / "rookie_estimates.json"
            if est.exists():
                out["rookies"] = datetime.fromtimestamp(est.stat().st_mtime, timezone.utc)
        except Exception:                      # noqa: BLE001
            pass
        return out
    except Exception:                          # noqa: BLE001
        return {}


def staleness(now=None):
    """{job: {age_h, stale, last_ok, last_error, home_ip, what}} + 'stale' list. Never raises."""
    now = now or _now()
    try:
        st = load_status()
    except Exception:                          # noqa: BLE001
        st = {"jobs": {}}
    fb = None
    out, stale = {}, []
    in_season = None
    for job in ORDER:
        iv, lim, home, _to, what = JOBS[job]
        rec = (st.get("jobs") or {}).get(job) or {}
        last = _parse(rec.get("last_ok"))
        src = "updater"
        if last is None:
            fb = fb if fb is not None else _data_age_fallback()
            last = fb.get(job); src = "data stamp" if last else "never"
        age = (now - last).total_seconds() / H if last else None
        s = age is None or age * H > lim
        if job in OFFSEASON_ONLY and s and datetime.now().month not in (6, 7, 8, 9):
            s = False; src += " (Jun-Sep job: not needed now)"
        if job in ("gamelogs", "nba_weekly", "roles_tracking") and s:
            if in_season is None:
                try:
                    in_season = regular_games_played() > 0
                except Exception:              # noqa: BLE001
                    in_season = True
            if not in_season:
                s = False; src += " (preseason: not needed yet)"
        out[job] = {"age_h": None if age is None else round(age, 1), "stale": s, "limit_h": lim / H,
                    "last_ok": rec.get("last_ok") or (last.isoformat() if last else None), "source": src,
                    "last_error": rec.get("last_error"), "fails": rec.get("fails") or 0,
                    "home_ip": home, "what": what, "running": bool(rec.get("running_since"))}
        if s and job not in NOT_SIM_DATA:
            stale.append(job)
    return {"jobs": out, "stale": stale, "checked_at": _iso(now), "season": st.get("season")}


def freshness_block(home=None, away=None, tip=None):
    """What a sim / coach packet carries: stale jobs + whether the pre-tip refresh ran."""
    s = staleness()
    blk = {"stale": s["stale"], "ok": not s["stale"],
           "ages_h": {k: v["age_h"] for k, v in s["jobs"].items()},
           "running": [k for k, v in s["jobs"].items() if v["running"]]}
    if tip and home and away:
        t = tip if isinstance(tip, datetime) else _parse(tip)
        if t and 0 <= (t - _now()).total_seconds() / 60 <= PRETIP_STALE_MIN:
            pt = (load_status().get("pretip") or {})
            done = any(v.get("home") == home and v.get("away") == away and v.get("ok") for v in pt.values())
            blk["pretip_refreshed"] = done
            if not done:
                blk["stale"] = blk["stale"] + ["pretip"]; blk["ok"] = False
    if blk["running"]:
        blk["note"] = "an update is running; some files may be mid-refresh"
    return blk


def due_jobs(now=None):
    now = now or _now()
    st = load_status()
    due = []
    for job in ORDER:
        iv = _interval(job, now)
        rec = (st.get("jobs") or {}).get(job) or {}
        last_ok, last_try = _parse(rec.get("last_ok")), _parse(rec.get("last_try"))
        if rec.get("running_since"):
            continue
        if last_ok and (now - last_ok).total_seconds() < iv:
            continue
        if last_try and rec.get("last_error") and (now - last_try).total_seconds() < min(iv, RETRY_AFTER):
            continue
        due.append(job)
    return due


def due_pretip(now=None):
    """Games whose next pre-tip slot (T-90..31, then T-30..0) has not run ok. Each g gets g['slot']."""
    now = now or _now()
    st = load_status()
    done = st.get("pretip") or {}
    out = []
    for g in all_games():
        if not g["tip"] or g["completed"]:
            continue
        m = (g["tip"] - now).total_seconds() / 60
        for slot, hi, lo in PRETIP_SLOTS:
            key = f"{g['event_id']}:{slot}"
            if lo <= m <= hi and not (done.get(key) or {}).get("ok"):
                out.append(dict(g, slot=slot, key=key))
                break
    return out


def due_lineups(now=None):
    now = now or _now()
    st = load_status()
    done = st.get("lineups") or {}
    hi, lo = LINEUPS_WINDOW_MIN
    out = []
    for g in all_games():
        if not g["tip"] or g["completed"]:
            continue
        m = (g["tip"] - now).total_seconds() / 60
        rec = done.get(g["event_id"]) or {}
        if rec.get("ok"):
            continue
        last = _parse(rec.get("at"))
        if last and (now - last).total_seconds() < LINEUPS_RETRY_MIN * 60:
            continue
        if lo <= m <= hi:
            out.append(g)
    return out


def run_due(quiet=True, include_heavy=True):
    """Everything due now, in ORDER, then pre-tip refreshes. Never raises."""
    ran = []
    try:
        due = due_jobs()
        for job in due:
            if not include_heavy and job in ("rosters_stats", "nba_weekly"):
                continue
            if job == "shadow":                     # lowest priority: after pre-tip + lineups below
                continue
            ran.append((job,) + run_job(job, quiet=quiet))
        _trig = any(r[0] in ROLE_TRIGGER_AFTER and r[1] for r in ran)
        for g in due_pretip():
            teams = f"{g['home']},{g['away']}"
            ok, msg = run_job("pretip", teams=teams, quiet=quiet)
            st = load_status()
            st.setdefault("pretip", {})[g.get("key") or g["event_id"]] = {"home": g["home"], "away": g["away"], "slot": g.get("slot"),
                                                         "tip": _iso(g["tip"]), "ok": ok, "at": _iso(), "msg": msg}
            st["pretip"][g["event_id"]] = dict(st["pretip"][g.get("key") or g["event_id"]])   # latest pass, for readers keyed by event id
            cut = _now() - timedelta(days=3)
            st["pretip"] = {k: v for k, v in st["pretip"].items() if (_parse(v.get("tip")) or _now()) > cut}
            save_status(st)
            ran.append(("pretip " + teams, ok, msg))
            _trig = _trig or ok
        for g in due_lineups():
            teams = f"{g['home']},{g['away']}|{g['event_id']}"
            ok, msg = run_job("lineups", teams=teams, quiet=quiet, tries=1)
            st = load_status()
            prev = (st.get("lineups") or {}).get(g["event_id"]) or {}
            st.setdefault("lineups", {})[g["event_id"]] = {
                "home": g["home"], "away": g["away"], "tip": _iso(g["tip"]), "at": _iso(), "msg": msg,
                "ok": bool(ok and str(msg).startswith("confirmed")), "tries": int(prev.get("tries") or 0) + 1}
            cut = _now() - timedelta(days=3)
            st["lineups"] = {k: v for k, v in st["lineups"].items() if (_parse(v.get("tip")) or _now()) > cut}
            save_status(st)
            ran.append(("lineups " + teams, ok, msg))
            _trig = _trig or ok
        try:                                    # 2026-10-30 news final sweep ~T-35 (once per game)
            _micro_path()
            import news_intake as NI
            for g in NI.due_final((load_status().get("news_final") or {})):
                ok, msg = run_job("news", teams=f"final|{g['event_id']}", quiet=quiet, tries=2)
                st = load_status()
                st.setdefault("news_final", {})[g["event_id"]] = {"home": g["home"], "away": g["away"], "tip": _iso(g["tip"]),
                                                                  "ok": ok, "at": _iso(), "msg": str(msg)[:300]}
                cut = _now() - timedelta(days=3)
                st["news_final"] = {k: v for k, v in st["news_final"].items() if (_parse(v.get("tip")) or _now()) > cut}
                save_status(st)
                ran.append(("news final " + g["event_id"], ok, msg))
        except Exception as e:                  # noqa: BLE001
            log(f"news final sweep error: {type(e).__name__}: {e}")
        if _trig:                               # trade / injury return: recompute roles now (cheap, local)
            ran.append(("roles_trigger",) + run_job("roles_trigger", quiet=quiet, tries=1))
        if "shadow" in due:
            # quiet shadow sims (shadow.py): own child, below-normal CPU, one try per tick; a
            # failure is only recorded in its own status row and never touches anything else
            ran.append(("shadow",) + run_job("shadow", quiet=quiet, tries=1))
    except Exception as e:                      # noqa: BLE001
        log(f"run_due error: {type(e).__name__}: {e}")
    return ran


SOCCER_EVERY_S = 10 * 60


def _soccer_companion(bg):
    """2026-10-19: the soccer updater only ran while the Soccer menu was open, so its daily jobs (squads...)
    never ran. While Line Bookie is open, start `soccer\\micro\\sc_updater.py --due` in a child process every
    10 min (no overlap: one child at a time, and the soccer side holds a lock against its own menu thread).
    config.json updater.soccer_companion=false turns it off."""
    try:
        if HALT.is_set() or not load_config()["updater"].get("soccer_companion", True):
            return
        now = time.time()
        ch = getattr(bg, "_sc_child", None)
        if ch is not None and ch.poll() is None:
            return
        if now - getattr(bg, "_sc_last", 0) < SOCCER_EVERY_S:
            return
        bg._sc_last = now
        sc = HERE.parent.parent / "soccer" / "micro" / "sc_updater.py"
        if not sc.exists():
            return
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
        bg._sc_child = subprocess.Popen([sys.executable, str(sc), "--due"], cwd=str(sc.parent),
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
    except Exception as e:                              # noqa: BLE001
        log(f"soccer companion error: {type(e).__name__}")


class Background:
    """The in-process updater the menu starts. A daemon thread; dies with the program."""
    def __init__(self, tick_s=60, on_tick=None):
        self.tick_s, self.on_tick = tick_s, on_tick
        self.thread, self.stop_ev = None, threading.Event()
        self.last_run, self.busy = [], False

    def start(self):
        HALT.clear()
        if not load_config()["updater"].get("enabled", True):
            log("background updater disabled in config.json"); return self
        if self.thread and self.thread.is_alive():
            return self
        self.thread = threading.Thread(target=self._loop, name="bb-updater", daemon=True)
        self.thread.start()
        log("background updater started (in-process, stops when the program exits)")
        return self

    def _loop(self):
        while not self.stop_ev.is_set():
            self.busy = True
            try:
                self.last_run = run_due() or self.last_run
                if self.on_tick:
                    self.on_tick()
                _soccer_companion(self)
            except Exception as e:              # noqa: BLE001
                log(f"background tick error: {e}")
            finally:
                self.busy = False
            self.stop_ev.wait(self.tick_s)

    def stop(self):
        self.stop_ev.set()
        HALT.set()                               # 2026-11-26: no new updater job starts once the loop stopped


def print_status():
    s = staleness()
    print(f"  season {s.get('season') or current_season()}   checked {datetime.now().strftime('%Y-%m-%d %H:%M')} ET")
    print(f"  {'job':<14}{'age':>8}  {'state':<7}{'home IP':<8} last error / source")
    for job, v in s["jobs"].items():
        age = "never" if v["age_h"] is None else (f"{v['age_h']:.0f}h" if v["age_h"] < 72 else f"{v['age_h'] / 24:.0f}d")
        state = "RUN" if v["running"] else ("STALE" if v["stale"] else "ok")
        print(f"  {job:<14}{age:>8}  {state:<7}{'yes' if v['home_ip'] else '':<8} {v['last_error'] or v['source']}")
    return 0


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__); return 0
    if argv[0] == "--child":
        t = argv[argv.index("--teams") + 1] if "--teams" in argv else None
        return _child(argv[1], "--dry" in argv, t)
    if argv[0] == "--status":
        return print_status()
    if argv[0] == "--job":
        names = ORDER if argv[1] == "all" else argv[1].split(",")
        t = argv[argv.index("--teams") + 1] if "--teams" in argv else None
        rc = 0
        for n in names:
            if n not in RUNNERS:
                print(f"  unknown job {n}; jobs: {', '.join(RUNNERS)}"); return 2
            ok, _ = run_job(n, dry="--dry" in argv, teams=t, quiet=False,
                            tries=1 if "--dry" in argv else None)
            rc |= (not ok)
        return int(rc)
    if argv[0] == "--due":
        for r in run_due(quiet=False):
            pass
        return 0
    if argv[0] == "--loop":
        b = Background(); b.start()
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            return 0
    print(__doc__); return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
