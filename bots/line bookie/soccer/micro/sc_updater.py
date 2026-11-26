# -*- coding: utf-8 -*-
r"""
sc_updater.py - hands-off data refresh for the soccer sector (2026-10-17).

Runs inside the soccer menu (line_bookie.py -> Soccer, or soccer.py menu) as a daemon thread that
ticks every minute; no scheduled task, no service. Each job runs in its own child process
(python sc_updater.py --job NAME) so a hung job can never take the menu down. Output goes to
soccer\logs\updater.log; soccer\logs\updater_status.json keeps last success / try / error.

JOBS          every   what
  squads      24h     soccer_sim fetch: squads, player season stats, injuries, league fixtures (all 5 leagues)
  injuries    6h      ESPN team rosters -> data\<lg>\<club>\injuries_live.json (status + injuries)
  fixtures    12h     soccer_sim refresh (league calendar incl. next season once ESPN lists it)
                      + cups / Champions League / Europa / Conference / CONCACAF / domestic cups
  matches     6h      ESPN match stats this season (form, standings, suspensions, team ratings)
  understat   24h     Understat this season (player + team xG); last season only if missing (frozen)
  rollover    24h     season over -> freeze priors (last season's files are never refetched)
  lineups     per match  ESPN confirmed XI 75..0 min before kickoff, retried every 5 min -> pretip.json
  rules_watch 7d      ESPN soccer news for law / rule changes (IFAB, VAR, subs) -> logs\rules_alert.json (alert only)
  colors      7d      ESPN team colours for cards
  autopsy     2h      finals vs logged sims (report + recommend only, never retunes)
  shadow      20m     match days: quiet 400-sim run for every fixture -> logs\shadow (autopsy baseline)
  mdsquads    12h     ESPN match summaries (matchday squads, commentary) -> squad_current.json, transfers.json,
                      profiles_<lg>.json (shot/set-piece/keeper/rotation profiles)            [Phase 4b]
                      + lineups_<key>.json slot codes -> formations.json (usual formation, roles)   [formations]
  news        3h      ESPN news -> mood flags (logs\mood.jsonl), new-manager detection        [Phase 4b]
  weather     1h      Open-Meteo forecast at the ground ~24h and ~2h before kickoff           [Phase 4b]
  strength    24h     ESPN results (UEFA comps + qualifying, 6 domestic cups, lower tiers, every European
                      domestic league ESPN carries) -> cross-league strength ratings; weekly backtest [Phase 4c]
  roles       24h     low priority: new lineups (slot codes) + ESPN core season stats (current season, entries
                      older than 7 days refetched -> weekly per player) + ages -> formations.json, styles.json,
                      roles.json (roles, instructions, attributes, keeper styles, multi-position). Immediate
                      rebuild on a transfer (mdsquads), a new manager (news) or a long injury return (injuries).
                                                                                              [roles phase]
  euro_tables 24h     UCL/UEL/UECL league-phase tables (ESPN standings) -> European objectives in context
  autolog     15m     pre-kickoff prediction row for every fixture (6 leagues + UCL/UEL), closing market snapshot,
                      grade finals vs ESPN + Kalshi/Polymarket -> logs\predictions\graded.jsonl, stamp_report.txt
                                                                                              [autolog 2026-10-18]
  europe      24h     light tier: UCL/UEL/UECL club rosters (ESPN, domestic stats), venues; cup minnows in
                      upcoming FA Cup / Carabao / Copa del Rey / DFB-Pokal / Coupe de France / Coppa Italia ties
                      get a quick rating (cached)                                             [Phase 4c]

    python sc_updater.py --status | --job NAME | --due | --loop
"""
import json
import os
import subprocess
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C

STATUS_FILE = C.LOGS / "updater_status.json"
RULES_FILE = C.LOGS / "rules_alert.json"
H = 3600
JOBS = {  # name: (interval s, stale after s, timeout s, what)
    "squads":      (24 * H, 60 * H, 3 * H, "ESPN squads + season stats + injuries + league fixtures"),
    "injuries":    (6 * H, 24 * H, 20 * 60, "ESPN rosters: status + injuries"),
    "fixtures":    (12 * H, 36 * H, 40 * 60, "league calendar + cups / European / CONCACAF fixtures"),
    "matches":     (6 * H, 24 * H, 20 * 60, "ESPN match stats this season"),
    "understat":   (24 * H, 72 * H, 20 * 60, "Understat xG this season"),
    "rollover":    (24 * H, 72 * H, 5 * 60, "season over -> freeze priors"),
    "rules_watch": (7 * 24 * H, 10 * 24 * H, 5 * 60, "law / rule change news -> alert only"),
    "colors":      (7 * 24 * H, 30 * 24 * H, 5 * 60, "team colours"),
    "autopsy":     (2 * H, 12 * H, 20 * 60, "finals vs logged sims (recommend only)"),
    "shadow":      (20 * 60, 24 * H, 30 * 60, "match-day 400-sim shadow runs"),
    "mdsquads":    (12 * H, 48 * H, 40 * 60, "matchday squads + commentary -> current squads, transfers, profiles"),
    "news":        (3 * H, 24 * H, 10 * 60, "ESPN news -> mood flags + new managers"),
    "weather":     (1 * H, 6 * H, 10 * 60, "kickoff forecasts (24h / 2h)"),
    "strength":    (24 * H, 72 * H, 40 * 60, "cross-league strength ratings (ESPN results)"),
    "europe":      (24 * H, 72 * H, 40 * 60, "European club rosters + cup minnow quick ratings"),
    "euro_tables": (24 * H, 72 * H, 10 * 60, "UCL / UEL / UECL league-phase tables (ESPN standings)"),
    "autolog":     (15 * 60, 6 * H, 60 * 60, "auto pre-kickoff logging + grading + stamp report"),
    "roles":       (24 * H, 72 * H, 90 * 60, "player roles / attributes / keeper styles / positions (ESPN, low priority)"),
    "refs":        (12 * H, 48 * H, 60 * 60, "referee history + assignments (ESPN officials) -> referees.json"),
    "running":     (24 * H, 8 * 24 * H, 20 * 60, "UEFA compstats running data (km, top speed) after each UCL/UEL/UECL matchday"),
}
ORDER = ["rollover", "matches", "understat", "fixtures", "strength", "europe", "euro_tables", "injuries", "squads", "mdsquads", "news",
         "weather", "refs", "roles", "running", "colors", "rules_watch", "autopsy", "autolog", "shadow"]
NOT_SIM_DATA = {"autolog", "rules_watch", "colors", "autopsy", "shadow", "rollover", "weather"}
BACKOFF = (30, 120)
LINEUP_WINDOW = (75, 0)
FROZEN_FILE = C.SHARED / "frozen.json"


def log(msg):
    C.log(msg, "updater.log")


def load_status():
    return C.read_json(STATUS_FILE, {}) or {}


def save_status(st):
    C.write_json(STATUS_FILE, st)


# ── jobs (run in the child) ──────────────────────────────────────────────────────────────
def _soccer_sim(args, timeout):
    return subprocess.run([sys.executable, str(HERE / "soccer_sim.py"), *args], cwd=str(HERE),
                          capture_output=True, text=True, timeout=timeout)


def _owner_enforce(tag):
    """Phase 4d guard: after any roster/squad rebuild, every player belongs to exactly one club."""
    try:
        import sc_owner as O
        log(f"owner {tag}: {O.enforce(verify=True)} guard_ok {O.guard_ok()}")
    except Exception as e:                              # noqa: BLE001
        log(f"owner {tag}: failed {e!r}")


def job_squads():
    r = _soccer_sim(["fetch"], JOBS["squads"][2] - 60)
    log("squads: " + (r.stdout or "")[-600:].replace("\n", " | "))
    _owner_enforce("squads")
    return r.returncode == 0


def job_fixtures():
    r = _soccer_sim(["refresh"], 30 * 60)
    log("fixtures league: " + (r.stdout or "")[-300:].replace("\n", " | "))
    import sc_data as D
    log(f"fixtures cups: {D.fetch_cups()}")
    return r.returncode == 0


def _low_priority():
    """roles phase: background data jobs never compete with sims."""
    try:
        if os.name == "nt":
            import ctypes
            ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x00004000)  # BELOW_NORMAL
        else:
            os.nice(10)
    except Exception:                                   # noqa: BLE001
        pass


def _roles_rebuild(why):
    try:
        import sc_roles as R
        log(f"roles rebuild ({why}): {R.build()}")
    except Exception as e:                              # noqa: BLE001
        log(f"roles rebuild ({why}) failed: {e!r}")


def job_roles():
    _low_priority()
    import sc_formation as FM, sc_roles as R
    log(f"roles: lineups {[ (r['key'], r['new']) for r in FM.fetch_all()]}")
    log(f"roles: stats {[ (r['league'], r['season'], r['new']) for r in R.fetch_all(refresh_days=7, pause=0.35)]}")
    a = C.read_json(R.AGES, {}) or {}
    if not a.get("fetched") or (C.now_et() - C.to_et(a["fetched"])).days >= 7:
        log(f"roles: ages {R.fetch_ages()}")
    log(f"roles: formations {FM.build()}")
    try:
        import sc_gamestate as GS
        log(f"roles: styles {GS.build_styles()}")
    except Exception as e:                              # noqa: BLE001
        log(f"roles: styles failed {e!r}")
    log(f"roles: build {R.build()}")
    return True


def job_injuries():
    n = 0
    ages = {}
    inj_now = {}
    news = {}
    try:                                                # 2026-10-18: ESPN soccer injuries are empty -> FPL + Transfermarkt
        import sc_injury_news as IN
        if IN.enabled():
            news, meta = IN.fetch()
            log(f"injuries: team news {sum(len(c) for lg in news.values() for c in lg.values())} players "
                f"{meta.get('rows')} errors {meta.get('errors') or None}")
    except Exception as e:                              # noqa: BLE001
        log(f"injuries: team news failed {type(e).__name__}, ESPN only"); news = {}
    for lg in C.leagues_present():
        slug = C.LEAGUES[lg]["espn"]
        for club in C.clubs(lg):
            tj = C.read_json(C.DATA / lg / club / "team.json", {}) or {}
            tid = tj.get("espn_team_id")
            if not tid:
                continue
            try:
                d = C.get_json(f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/teams/{tid}/roster")
            except Exception as e:                  # noqa: BLE001
                log(f"injuries {lg}/{club}: {type(e).__name__}")
                continue
            pl = {}
            for a in d.get("athletes") or []:
                if a.get("id"):
                    ages[str(a["id"])] = {"name": a.get("displayName"), "age": a.get("age"), "dob": a.get("dateOfBirth"),
                                          "h_in": a.get("height"), "w_lb": a.get("weight")}
                st = a.get("status") or {}
                inj = a.get("injuries") or []
                if inj or (st.get("type") and st.get("type") != "active"):
                    pl[C.norm(a.get("displayName"))] = {"name": a.get("displayName"), "status": st.get("name") or st.get("type"),
                                                        "injuries": inj}
            for k, v in (news.get(lg, {}).get(club) or {}).items():      # free team-news source (2026-10-18)
                if k not in pl or not (pl[k].get("injuries") or pl[k].get("status")):
                    pl[k] = v
            C.write_json(C.DATA / lg / club / "injuries_live.json", {"synced": C.now_et().isoformat(), "players": pl,
                                                                    "sources": ["espn"] + (["injury_news"] if news else [])})
            for a in d.get("athletes") or []:
                if a.get("id") and C.norm(a.get("displayName")) in pl and (a.get("injuries") or []):
                    inj_now[str(a["id"])] = a.get("displayName")
            n += 1
    log(f"injuries: {n} clubs")
    try:                                                # roles phase: ages for free + long injury returns -> rebuild
        import sc_roles as R
        if ages:
            old = (C.read_json(R.AGES, {}) or {}).get("players") or {}
            old.update(ages)
            C.write_json(R.AGES, {"fetched": C.now_et().isoformat(), "players": old}, indent=None)
        back = R.track_injuries(inj_now)
        if back:
            _roles_rebuild(f"injury returns {len(back)}")
    except Exception as e:                              # noqa: BLE001
        log(f"injuries roles hook failed: {e!r}")
    return True


def job_autolog():
    import sc_autolog as AL
    r = AL.job()
    try:                                    # 2026-10-23: stat-level autopsy right after grading
        import sc_match_autopsy as MA
        n = MA.run()
        if n:
            log(f"match autopsy: {n} new")
    except Exception as e:                  # noqa: BLE001
        log(f"match autopsy failed {type(e).__name__}: {e}")
    return r


def job_matches():
    import sc_data as D
    for lg in C.leagues_present():
        s = C.season_label(lg)
        months = None
        if (D.match_file(lg, s)).exists():
            d = C.now_et()
            prev = (d.replace(day=1) - timedelta(days=1))
            months = [prev.strftime("%Y%m"), d.strftime("%Y%m")]
        log(f"matches {lg} {s}: {D.fetch_matches(lg, s, months)}")
    try:                                                # 2026-10-18: calibration targets follow the season (blend)
        import sc_calib as CAL
        CAL.build_targets()
        log("matches: calibration targets rebuilt (prior + this season blend)")
    except Exception as e:                              # noqa: BLE001
        log(f"matches: targets rebuild failed {type(e).__name__}: {e}")
    return True


def job_euro_tables():
    import sc_europe as EU
    log(f"euro_tables: {EU.fetch_tables()}")
    return True


def frozen():
    return C.read_json(FROZEN_FILE, {}) or {}


def job_understat():
    import sc_data as D
    import sc_model as M
    fz = frozen()
    for lg in C.leagues_present():
        us = C.LEAGUES[lg]["us"]
        if not us:
            continue
        prior, cur = M.season_pair(lg)
        yp, yc = int(prior[:4]), int(cur[:4])
        if not D.us_file(us, yp).exists():
            log(f"understat {us} {yp} (prior): {D.fetch_understat(us, yp)}")
        if fz.get(lg) == cur:
            continue                                # season finished and frozen
        log(f"understat {us} {yc}: {D.fetch_understat(us, yc)}")
    for us in C.US_EXTRA:
        y = C.us_year("epl") - (0 if C.now_et().month >= 7 else 0)
        if not D.us_file(us, y - 1).exists():
            log(f"understat {us} {y - 1}: {D.fetch_understat(us, y - 1)}")
    return True


def job_rollover():
    """Season over -> mark it frozen (its files become next season's fixed prior)."""
    import sc_model as M
    fz = frozen()
    changed = False
    for lg in C.leagues_present():
        cur = C.season_label(lg)
        if M.season_over(lg) and fz.get(lg) != cur:
            fz[lg] = cur; changed = True
            log(f"rollover: {lg} {cur} frozen as next season's prior")
    if changed:
        C.write_json(FROZEN_FILE, fz)
    return True


RULE_WORDS = ("ifab", "law change", "rule change", "new rule", "rules change", "var change", "handball rule",
              "offside rule", "substitution rule", "concussion sub", "eight-second", "8-second", "sin bin")


def job_rules_watch():
    hits = []
    for lg in C.leagues_present():
        try:
            d = C.get_json(f"https://site.api.espn.com/apis/site/v2/sports/soccer/{C.LEAGUES[lg]['espn']}/news?limit=50")
        except Exception:                           # noqa: BLE001
            continue
        for a in d.get("articles") or []:
            txt = f"{a.get('headline', '')} {a.get('description', '')}".lower()
            if any(w in txt for w in RULE_WORDS):
                hits.append({"league": lg, "headline": a.get("headline"), "published": a.get("published"),
                             "link": ((a.get("links") or {}).get("web") or {}).get("href")})
    C.write_json(RULES_FILE, {"checked": C.now_et().isoformat(), "hits": hits[:10]})
    log(f"rules_watch: {len(hits)} hits")
    return True


def rules_alert(days=21):
    blob = C.read_json(RULES_FILE, {}) or {}
    for h in blob.get("hits") or []:
        d = C.to_et(h.get("published"))
        if d and (C.now_et() - d).days <= days:
            return h
    return None


def job_colors():
    import sc_data as D
    log(f"colors: {D.fetch_colors()}")
    return True


def job_autopsy():
    import sc_autopsy as AU
    log(f"autopsy: {AU.run()}")
    return True


def job_strength():
    import sc_strength as ST
    ST.participants(refresh=True)
    for s in ST.slugs_needed():
        r = ST.fetch_slug(s)
        if r.get("errors"):
            log(f"strength fetch {s}: {r}")
    bt = C.read_json(ST.BACKTEST, {}) or {}
    if not bt or (C.now_et() - (C.to_et(bt.get("built")) or C.now_et() - timedelta(days=30))).days >= 7:
        b = ST.backtest()
        log(f"strength backtest: gamma {b.get('gamma')} model {b.get('model')} base {b.get('baseline_base_rates')}")
    log(f"strength: {ST.build()}")
    return True


def job_europe():
    import sc_europe as EU
    log(f"europe: {EU.build_europe()}")
    log(f"europe cups: {EU.scan_cups()}")
    _owner_enforce("europe")
    try:   # a menu that was already open has the old job list in memory: refresh league-phase tables here too
        t = EU.TABLES.stat().st_mtime if EU.TABLES.exists() else 0
        if time.time() - t > 20 * H:
            log(f"euro_tables (via europe): {EU.fetch_tables()}")
    except Exception as e:                              # noqa: BLE001
        log(f"euro_tables (via europe) failed: {e}")
    return True


def job_shadow():
    import sc_shadow as SH
    log(f"shadow: {SH.run()}")
    return True


def job_lineups(league, event, home, away, away_league=None, slug=None):
    import sc_data as D
    lu = D.lineup(slug or C.LEAGUES[league]["espn"], event)      # Phase 4c: European / cup ties use the comp slug
    ok = False
    for side, club, lg in (("home", home, league), ("away", away, away_league or league)):
        x = lu.get(side) or {}
        if len(x.get("xi") or []) >= 10:
            C.write_json(C.DATA / lg / club / "pretip.json", {"event_id": str(event), "source": "ESPN match summary confirmed XI", "synced": C.now_et().isoformat(),
                                                                 "formation": x.get("formation"), "xi": x["xi"], "bench": x.get("bench", []),
                                                                 "codes": x.get("codes") or {}})
            ok = True
    log(f"lineups {league} {event}: {'confirmed' if ok else 'not yet'}")
    both = all(len(((lu.get(sd) or {}).get("xi") or [])) >= 10 for sd in ("home", "away"))
    if both and not os.environ.get("SC_NO_AUTORERUN"):   # approved 2026-10-18: auto re-run on confirmed XIs (never after KO)
        try:
            import sc_autorerun as AR
            AR.spawn(league, event)
            log(f"lineups {league} {event}: auto re-run started")
        except Exception as e:                          # noqa: BLE001
            log(f"lineups {league} {event}: auto re-run failed to start {e!r}")
    return ok


def job_mdsquads():
    import sc_squad as Q
    import sc_profiles as PR
    for lg in C.LEAGUE_ORDER:
        log(f"mdsquads {lg}: fetch {Q.fetch(lg, max_new=800)}")
        r = Q.build(lg)
        log(f"mdsquads {lg}: build dropped {sum(v['dropped'] for v in r.values())} added {sum(v['added'] for v in r.values())}")
        if sum(v['added'] for v in r.values()):          # roles phase: transfer in -> his stats now, roles rebuilt below
            try:
                import sc_roles as R, sc_squad as QQ
                log(f"mdsquads {lg}: new-player stats {R.fetch_stats(lg, QQ.seasons(lg)[-1], max_new=200)}")
            except Exception as e:                      # noqa: BLE001
                log(f"mdsquads {lg}: new-player stats failed {e!r}")
        log(f"mdsquads {lg}: profiles {PR.build(lg)}")
    _owner_enforce("mdsquads")
    try:                                                # formations: lineups (slot codes) -> usual formation + roles
        import sc_formation as FM
        log(f"formations: fetch {FM.fetch_all()} build {FM.build()}")
        try:                                       # formations 3-6: manager late-game styles (park / chase habits)
            import sc_gamestate as GS
            log(f"styles: {GS.build_styles()}")
        except Exception as e:                     # noqa: BLE001
            log(f"styles failed: {e}")
        _roles_rebuild("matchday")
    except Exception as e:                              # noqa: BLE001
        log(f"formations: failed {e!r}")
    return True


def job_news():
    import sc_news as NW
    mc = C.SHARED / "manager_changes.json"
    m0 = mc.stat().st_mtime if mc.exists() else None
    log(f"news: {NW.fetch()} moods {NW.moods()} managers {NW.managers()}")
    if mc.exists() and mc.stat().st_mtime != m0:         # roles phase: new manager -> formations reset + roles now
        try:
            import sc_formation as FM
            log(f"news: manager change -> formations {FM.build()}")
        except Exception as e:                          # noqa: BLE001
            log(f"news: formations failed {e!r}")
        _roles_rebuild("new manager")
    return True


def job_weather():
    import sc_match as SM
    import sc_wx as X
    n = 0
    for lg in C.club_leagues():
        for fx in SM.fixtures(lg, days=2):
            hrs = (fx["date"] - C.now_et()).total_seconds() / 3600
            if 22.5 <= hrs <= 25.5 or 1.0 <= hrs <= 3.0:
                X.kickoff(fx["home"], fx["date"], fx.get("event"), refresh=True)
                n += 1
    log(f"weather: pulled {n}")
    return True


def job_running():
    """sc_fatigue.py running. UEFA publishes season totals after each matchday (Tue-Thu), so daily catches
    each update within a day. A no-op success while data_sources.running is off."""
    import sc_fatigue as F
    r = F.fetch_running()
    log(f"running: {str(r)[:300]}")
    return bool(r.get("ok")) or r.get("why") == "data_sources.running is off"


# cross-process lock: the soccer menu thread and the Line Bookie companion tick (basketball updater
# runs `sc_updater.py --due`) must never run jobs at the same time.
LOCK_FILE = C.LOGS / "updater.lock"


def _lock_acquire(stale_s=4 * H):
    try:
        if LOCK_FILE.exists():
            d = C.read_json(LOCK_FILE, {}) or {}
            age = _age(d.get("ts"))
            if d.get("pid") != os.getpid() and age is not None and age < stale_s:
                return False
        C.write_json(LOCK_FILE, {"pid": os.getpid(), "ts": C.now_et().isoformat()})
        return True
    except Exception:                                   # noqa: BLE001
        return True


def _lock_release():
    try:
        d = C.read_json(LOCK_FILE, {}) or {}
        if d.get("pid") == os.getpid():
            LOCK_FILE.unlink()
    except Exception:                                   # noqa: BLE001
        pass


def job_refs():
    """2026-10-23: referee term (sc_refs) - history from ESPN officials, incremental cache."""
    import sc_refs as RF
    o = RF.build(verbose=False)
    log(f"refs: {len(o['refs'])} referees, {len(o['assign'])} assigned")
    return True


RUNNERS = {"euro_tables": job_euro_tables, "roles": job_roles, "mdsquads": job_mdsquads, "news": job_news, "weather": job_weather, "squads": job_squads, "injuries": job_injuries, "fixtures": job_fixtures, "matches": job_matches,
           "understat": job_understat, "rollover": job_rollover, "rules_watch": job_rules_watch, "colors": job_colors,
           "autopsy": job_autopsy, "shadow": job_shadow, "strength": job_strength, "europe": job_europe,
           "autolog": job_autolog, "running": job_running, "refs": job_refs}


# ── parent side ──────────────────────────────────────────────────────────────────────────
def run_job(job, extra=None, quiet=True):
    """Child process with retries. Never raises. -> (ok, msg)."""
    timeout = JOBS.get(job, (0, 0, 30 * 60))[2]
    st = load_status()
    rec = st.setdefault(job, {})
    rec["last_try"] = C.now_et().isoformat()
    save_status(st)
    msg = ""
    for i in range(1 if job == "lineups" else len(BACKOFF) + 1):
        try:
            r = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--child", job, *(extra or [])],
                               cwd=str(HERE), capture_output=True, text=True, timeout=timeout)
            if r.returncode == 0:
                st = load_status(); rec = st.setdefault(job, {})
                rec.update(last_ok=C.now_et().isoformat(), error=None)
                save_status(st)
                return True, "ok"
            msg = (r.stderr or r.stdout or "")[-300:]
        except subprocess.TimeoutExpired:
            msg = f"timeout {timeout}s"
        log(f"{job}: try {i + 1} failed: {msg.strip()[:200]}")
        if job == "lineups":
            break
        if i < len(BACKOFF):
            time.sleep(BACKOFF[i] if not quiet else min(BACKOFF[i], 30))
    st = load_status(); st.setdefault(job, {})["error"] = msg.strip()[:300]
    save_status(st)
    return False, msg


def _age(iso):
    d = C.to_et(iso) if iso else None
    return (C.now_et() - d).total_seconds() if d else None


def due_jobs():
    st = load_status()
    out = []
    for j in ORDER:
        iv = JOBS[j][0]
        rec = st.get(j) or {}
        a_ok, a_try = _age(rec.get("last_ok")), _age(rec.get("last_try"))
        if a_ok is None or a_ok >= iv:
            if a_try is None or a_try >= (2 * H if rec.get("error") else 60):
                out.append(j)
    return out


def due_lineups():
    import sc_match as SM
    st = load_status()
    done = st.get("lineups_done") or {}
    now = C.now_et()
    out = []
    for lg in C.club_leagues():
        for fx in SM.fixtures(lg, days=1, start=now - timedelta(hours=2)):
            mins = (fx["date"] - now).total_seconds() / 60
            last = _age((done.get(str(fx["event"])) or {}).get("try"))
            if LINEUP_WINDOW[1] <= mins <= LINEUP_WINDOW[0] and not (done.get(str(fx["event"])) or {}).get("ok") \
                    and (last is None or last >= 300):
                out.append(fx)
    return out


def staleness():
    st = load_status()
    out = {}
    for j, (iv, stale, _t, what) in JOBS.items():
        a = _age((st.get(j) or {}).get("last_ok"))
        out[j] = {"age_h": None if a is None else round(a / 3600, 1), "stale": a is None or a > stale,
                  "error": (st.get(j) or {}).get("error"), "what": what, "sim_data": j not in NOT_SIM_DATA}
    return out


def tick():
    if not _lock_acquire():
        log("tick skipped: another soccer updater holds the lock"); return
    try:
        _tick()
    finally:
        _lock_release()


def _tick():
    for j in due_jobs():
        run_job(j)
    for fx in due_lineups():
        ok, _ = run_job("lineups", [fx["league"], str(fx["event"]), fx["home"], fx["away"], fx.get("away_league") or fx["league"],
                                    fx.get("slug") or (C.LEAGUES[fx["league"]].get("espn") or "")])
        st = load_status()
        st.setdefault("lineups_done", {})[str(fx["event"])] = {"try": C.now_et().isoformat(), "ok": ok}
        save_status(st)


class _Skip(Exception):
    pass


class Background:
    """In-process updater the soccer menu starts (daemon thread, dies with the window)."""
    def __init__(self, tick_s=60):
        self.tick_s, self.thread, self.stop = tick_s, None, threading.Event()
        self.running = None

    def start(self):
        if os.environ.get("SC_NO_UPDATER") == "1" or not C.settings().get("updater_enabled", True):
            log("soccer background updater disabled in settings.json"); return self
        if self.thread and self.thread.is_alive():
            return self
        self.thread = threading.Thread(target=self._loop, daemon=True, name="soccer-updater")
        self.thread.start()
        log("soccer background updater started")
        return self

    def _loop(self):
        while not self.stop.is_set():
            got = _lock_acquire()
            try:
                if not got:
                    raise _Skip()
                for j in due_jobs():
                    if self.stop.is_set():
                        return
                    self.running = j
                    run_job(j)
                for fx in due_lineups():
                    self.running = "lineups"
                    ok, _ = run_job("lineups", [fx["league"], str(fx["event"]), fx["home"], fx["away"]])
                    st = load_status()
                    st.setdefault("lineups_done", {})[str(fx["event"])] = {"try": C.now_et().isoformat(), "ok": ok}
                    save_status(st)
            except _Skip:
                pass
            except Exception as e:                  # noqa: BLE001
                log(f"background tick error: {type(e).__name__}: {e}")
            finally:
                if got:
                    _lock_release()
            self.running = None
            self.stop.wait(self.tick_s)


def main(argv):
    if argv[:1] == ["--child"]:
        job = argv[1]
        if job == "lineups":
            ok = job_lineups(*argv[2:8])
            sys.exit(0 if ok else 3)
        ok = RUNNERS[job]()
        sys.exit(0 if ok else 1)
    if argv[:1] == ["--job"] and len(argv) > 1:
        print(run_job(argv[1], argv[2:], quiet=False))
    elif argv[:1] == ["--due-only"] and len(argv) > 1:
        # 2026-10-22: Task Scheduler entry "LineBookie soccer prematch" runs `--due-only fixtures,autolog` every 30 min:
        # only those jobs, only when due, under the same lock as the menu / companion.
        want = set(argv[1].split(","))
        if not _lock_acquire():
            log("due-only skipped: another soccer updater holds the lock"); return
        try:
            for j in due_jobs():
                if j in want:
                    run_job(j)
        finally:
            _lock_release()
    elif argv[:1] == ["--due"]:
        tick()
    elif argv[:1] == ["--loop"]:
        while True:
            tick(); time.sleep(60)
    else:
        for j, s in staleness().items():
            print(f"  {j:<12} {('STALE' if s['stale'] else 'ok'):<6} age {s['age_h']}h  {s['what']}" + (f"  err: {s['error'][:60]}" if s['error'] else ""))


if __name__ == "__main__":
    main(sys.argv[1:])
