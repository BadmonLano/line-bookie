#!/usr/bin/env python3
"""
slate.py — REGULAR-SEASON backtest. The real validation set.

A playoff series is 4-7 games. That is not enough to tell a good model from a lucky one.
This pulls a team's whole regular season (or just its head-to-head games vs one opponent),
forward-predicts every game with weights only, and reports the one number that actually
matters: does the model DISCRIMINATE, or is it printing the same score every night?

Usage:
  python slate.py mavericks                 # all 82 Mavs games
  python slate.py mavericks heat            # only Mavs-vs-Heat meetings
  python slate.py mavericks --season 2026 --sims 4000
  python slate.py mavericks --refresh       # re-pull boxes (otherwise cached)

Cache: kalshi/backtest/slate_<folder>_<season>.json   (pull once, iterate on the model freely)
"""

import json
import math
import statistics
import sys
import time
import urllib.error
import urllib.request

import jengine as sim
import jgame
import teamabbr as TA

BACKTEST_DIR = sim.KALSHI_DIR / "backtest"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"}
SITE = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"


# ── fetch ────────────────────────────────────────────────────────────────────
def _get(url, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=25) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except (urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError, TimeoutError) as e:
            if i == tries - 1:
                print(f"    fetch failed: {url[:90]} ({e})")
                return None
            time.sleep(1.5 * (i + 1))
    return None


def fetch_schedule(espn_team_id, season, seasontype=2):
    d = _get(f"{SITE}/teams/{espn_team_id}/schedule?season={season}&seasontype={seasontype}")
    return (d or {}).get("events") or []


def _completed(ev):
    for c in ev.get("competitions") or []:
        st = ((c.get("status") or {}).get("type") or {})
        if st.get("completed"):
            return True
    return False


def _opponent_ids(ev):
    out = set()
    for c in ev.get("competitions") or []:
        for cm in c.get("competitors") or []:
            tid = (cm.get("team") or {}).get("id")
            if tid:
                out.add(str(tid))
    return out


def parse_summary(event_id):
    """-> {'date','home_abbr','away_abbr','home_score','away_score','box':{ABBR:[rows]}}"""
    d = _get(f"{SITE}/summary?event={event_id}")
    if not d:
        return None
    comp = (((d.get("header") or {}).get("competitions") or [{}])[0])
    home_abbr = away_abbr = None
    hs = as_ = None
    for cm in comp.get("competitors") or []:
        ab = ((cm.get("team") or {}).get("abbreviation") or "").upper()
        try:
            sc = float(cm.get("score"))
        except (TypeError, ValueError):
            sc = None
        if cm.get("homeAway") == "home":
            home_abbr, hs = ab, sc
        else:
            away_abbr, as_ = ab, sc
    if not home_abbr or not away_abbr:
        return None

    box = {}
    for blk in ((d.get("boxscore") or {}).get("players") or []):
        ab = ((blk.get("team") or {}).get("abbreviation") or "").upper()
        stats = (blk.get("statistics") or [{}])[0]
        labels = stats.get("names") or []
        rows = []
        for a in stats.get("athletes") or []:
            nm = ((a.get("athlete") or {}).get("displayName") or "").strip()
            if not nm:
                continue
            vals = a.get("stats") or []
            row = {"name": nm, "dnp": bool(a.get("didNotPlay"))}
            for i, lab in enumerate(labels):
                row[lab] = vals[i] if i < len(vals) else None
            rows.append(row)
        if ab and rows:
            box[ab] = rows
    if len(box) < 2:
        return None
    return {"date": (comp.get("date") or d.get("gameInfo", {}).get("date") or "")[:10],
            "event_id": str(event_id), "home_abbr": home_abbr, "away_abbr": away_abbr,
            "home_score": hs, "away_score": as_, "box": box}


def pull_slate(folder, season, opponent_folder=None, refresh=False, limit=None):
    cfg = sim.load_teams_config()
    meta = cfg.get(folder)
    if not meta:
        print(f"unknown team folder: {folder}")
        print("  available: " + ", ".join(sorted(cfg)))
        return None
    path = BACKTEST_DIR / f"slate_{folder}_{season}.json"
    cached = {} if refresh else (sim._load_json(path, default={}) or {})
    games = {g["event_id"]: g for g in (cached.get("games") or []) if g.get("event_id")}

    evs = fetch_schedule(meta["espn_team_id"], season, 2)
    done = [e for e in evs if _completed(e)]
    print(f"  {folder}: {len(done)} completed regular-season games on ESPN "
          f"({len(games)} already cached)")

    opp_id = None
    if opponent_folder:
        om = cfg.get(opponent_folder)
        if not om:
            print(f"unknown opponent folder: {opponent_folder}")
            print("  available: " + ", ".join(sorted(cfg)))
            return None
        opp_id = str(om["espn_team_id"])
        done = [e for e in done if opp_id in _opponent_ids(e)]
        print(f"  filtered to {len(done)} meetings vs {opponent_folder}")

    if limit:
        done = done[:limit]

    new = 0
    for e in done:
        eid = str(e.get("id") or "")
        if not eid or eid in games:
            continue
        g = parse_summary(eid)
        if g:
            games[eid] = g
            new += 1
            if new % 10 == 0:
                print(f"    pulled {new} boxes...")
        time.sleep(0.25)
    if new:
        BACKTEST_DIR.mkdir(parents=True, exist_ok=True)
        allg = sorted(games.values(), key=lambda g: g.get("date") or "")
        path.write_text(json.dumps({"team": folder, "season": season, "games": allg}, indent=1))
        print(f"  pulled {new} new boxes -> {path}")

    out = sorted(games.values(), key=lambda g: g.get("date") or "")
    if opp_id:
        keep = {(cfg[opponent_folder].get("abbrev") or "").upper()}
        keep |= {a for a in ("GS", "NY", "SA", "UTAH", "NO", "WSH")}
        want = (cfg[opponent_folder].get("abbrev") or "").upper()
        wants = {want} | TA.variants(want)
        out = [g for g in out if wants & {g["home_abbr"], g["away_abbr"]}]
    return out


# ── measure ──────────────────────────────────────────────────────────────────
def _minutes(s):
    if s is None:
        return 0.0
    s = str(s).strip()
    if ":" in s:
        mm, _, ss = s.partition(":")
        try:
            return int(mm) + int(ss) / 60.0
        except ValueError:
            return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def _game_minutes(rows):
    tot = sum(_minutes(r.get("MIN")) for r in (rows or [])
              if not r.get("dnp") and _minutes(r.get("MIN")) > 0)
    return (tot / 5.0) if tot else 48.0


def _pearson(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    mx, my = statistics.mean(xs), statistics.mean(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    return (num / (dx * dy)) if (dx and dy) else None


def run(folder, opponent, season, sims, refresh, limit, verbose):
    games = pull_slate(folder, season, opponent, refresh, limit)
    if not games:
        print("no games. (cross-conference pairs only meet 1-2x a year; "
              "drop the opponent to run the full 82.)")
        return 1

    cfg = sim.load_teams_config()
    alias = {"GSW": "GS", "NYK": "NY", "SAS": "SA", "UTA": "UTAH", "NOP": "NO", "WAS": "WSH"}
    a2f = {}
    for f, m in cfg.items():
        ab = (m.get("abbrev") or "").upper()
        if ab:
            a2f[ab] = f
            if ab in alias:
                a2f[alias[ab]] = f
    TA.expand(a2f)   # all spellings (NO/NOP, UTAH/UTA, BRK/BKN, PHO/PHX...)

    lg = jgame.league_context(list(cfg.keys()))
    pbs = {}

    def pb(f):
        if f not in pbs:
            pbs[f] = jgame.load_playbook(f)
        return pbs[f]

    scope = f"{folder} vs {opponent}" if opponent else f"{folder} — full slate"
    print("=" * 88)
    print(f"  REGULAR-SEASON BACKTEST — {scope} ({season})")
    print(f"  weights only. no playoff deflation. full roster. {sims} sims/game.")
    print("=" * 88)

    pt, at, pm, am, hits, skipped, ots = [], [], [], [], 0, 0, 0
    unmapped, no_score, engine_err = set(), 0, 0
    for i, g in enumerate(games, 1):
        hf, af = a2f.get(g["home_abbr"]), a2f.get(g["away_abbr"])
        if not hf or not af:
            skipped += 1
            for ab, f in ((g["home_abbr"], hf), (g["away_abbr"], af)):
                if not f:
                    unmapped.add(ab)
            continue
        bx = g.get("box") or {}
        gm = max(_game_minutes(bx.get(g["home_abbr"])), _game_minutes(bx.get(g["away_abbr"])))
        is_ot = gm > 49.5
        k = 48.0 / gm if gm else 1.0
        if is_ot:
            ots += 1
        hs, as_ = g.get("home_score"), g.get("away_score")
        if hs is None or as_ is None:
            skipped += 1
            no_score += 1
            continue

        r = jgame.simulate_game(pb(hf), pb(af), lg, sims=sims, seed=i, playoff=False)
        if "error" in r:
            skipped += 1
            engine_err += 1
            if engine_err == 1:
                print(f"  [engine] {hf} vs {af}: {r['error']}")
            continue

        a_tot, a_mar = (hs + as_) * k, (hs - as_) * k
        p_tot, p_mar = r["total"]["mean"], r["margin"]["mean"]
        pt.append(p_tot); at.append(a_tot); pm.append(p_mar); am.append(a_mar)
        ok = (p_mar > 0) == (hs > as_)
        hits += 1 if ok else 0

        if verbose:
            tag = " OT" if is_ot else "   "
            print(f"  {g['date']}  {af:>13} @ {hf:<13}{tag} "
                  f"act {a_tot:5.1f} ({a_mar:+5.1f})  pred {p_tot:5.1f} ({p_mar:+5.1f})  "
                  f"{'HIT ' if ok else 'MISS'}")

    if unmapped:
        print(f"\n  !! {len(unmapped)} abbrev(s) not in _TEAMS_CONFIG.json -> those games were "
              f"DROPPED: {', '.join(sorted(unmapped))}")
    if no_score:
        print(f"  !! {no_score} game(s) had no final score in the header")
    if engine_err:
        print(f"  !! {engine_err} game(s) failed in the engine (missing playbook/player data)")

    n = len(pt)
    if n < 2:
        print(f"\n  only {n} usable game(s) — not enough to conclude anything.")
        return 0

    tbias = statistics.mean(p - a for p, a in zip(pt, at))
    tmae = statistics.mean(abs(p - a) for p, a in zip(pt, at))
    mbias = statistics.mean(p - a for p, a in zip(pm, am))
    mmae = statistics.mean(abs(p - a) for p, a in zip(pm, am))
    # the baseline that matters: predict the mean every time
    at_bar, am_bar = statistics.mean(at), statistics.mean(am)
    tmae0 = statistics.mean(abs(at_bar - a) for a in at)
    mmae0 = statistics.mean(abs(am_bar - a) for a in am)
    rt, rm = _pearson(pt, at), _pearson(pm, am)

    print("\n" + "=" * 88)
    print(f"  {n} games   ({ots} went to OT, scaled to per-48;  {skipped} skipped)")
    print("-" * 88)
    print(f"  TOTAL    bias {tbias:+6.1f}   MAE {tmae:5.1f}   "
          f"| predict-the-mean MAE {tmae0:5.1f}   -> {'BEATS' if tmae < tmae0 else 'LOSES TO'} baseline "
          f"({(tmae0 - tmae) / tmae0 * 100:+.1f}%)")
    print(f"  MARGIN   bias {mbias:+6.1f}   MAE {mmae:5.1f}   "
          f"| predict-the-mean MAE {mmae0:5.1f}   -> {'BEATS' if mmae < mmae0 else 'LOSES TO'} baseline "
          f"({(mmae0 - mmae) / mmae0 * 100:+.1f}%)")
    print(f"  WINNER   {hits}/{n} = {hits / n * 100:.1f}%   (home team won "
          f"{sum(1 for x in am if x > 0)}/{n} = {sum(1 for x in am if x > 0) / n * 100:.1f}%)")
    print("-" * 88)
    print("  DISCRIMINATION — does the model move WITH the game, or print the same score?")
    print(f"    predicted total  spread: SD {statistics.pstdev(pt):5.2f}   "
          f"actual SD {statistics.pstdev(at):5.2f}")
    print(f"    predicted margin spread: SD {statistics.pstdev(pm):5.2f}   "
          f"actual SD {statistics.pstdev(am):5.2f}")
    print(f"    corr(pred,actual) total  r = {rt:+.3f}" if rt is not None else "    corr total  n/a")
    print(f"    corr(pred,actual) margin r = {rm:+.3f}" if rm is not None else "    corr margin n/a")
    print("=" * 88)
    if rm is None:
        print("  VERDICT: the model emitted the SAME margin every game. Zero discrimination —")
        print("           it is a league-average generator, not a game predictor.")
    elif True:
        if rm < 0.15:
            print("  VERDICT: no discrimination. The weights know the league, not the game.")
        elif rm < 0.35:
            print("  VERDICT: weak but real signal. Worth keeping; not worth betting alone.")
        else:
            print("  VERDICT: the weights carry real per-game signal.")
    return 0


def main(argv):
    args = [x for x in argv[1:] if not x.startswith("--")]
    if not args:
        print(__doc__)
        return 1
    season, sims, limit = 2026, 4000, None
    for flag, cast in (("--season", int), ("--sims", int), ("--limit", int)):
        if flag in argv:
            try:
                v = cast(argv[argv.index(flag) + 1])
                if flag == "--season": season = v
                elif flag == "--sims": sims = v
                else: limit = v
            except (IndexError, ValueError):
                pass
    return run(args[0], args[1] if len(args) > 1 else None, season, sims,
               "--refresh" in argv, limit, "--quiet" not in argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv))