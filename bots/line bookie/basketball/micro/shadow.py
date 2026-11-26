# -*- coding: utf-8 -*-
r"""
shadow.py - quiet background "shadow sims" (2026-10-17).

On game day, every NBA game (all 30 teams, regardless of followed_teams) gets one uncoached
Monte Carlo at SIMS (400) possession sims. No API calls, no packet folder, no card, no odds, no
owner inbox, no agent packet, nothing on the menus. 2026-10-23: market_prior.hook (soft market prior +
tuning) runs on each sim, and one market+sim row per game goes to closing_lines.jsonl (BB_CLOSING_FROM_SHADOW=0 = off). It is the
pre-game record the autopsy compares against (autopsy.logged_runs reads it, source 'shadow').

Queue: logs\shadow\<date>\queue.json lists today's events; each run of the updater job
'shadow' (isolated child, low CPU priority) sims up to PER_RUN games still pending whose tip is
>= LEAD_MIN minutes away (pre-tip lineups land 35..0 min before tip, so a shadow run inside
90 min of tip picks them up when they exist). A failed game is marked failed (retried next
run, MAX_TRIES) and never stops the others; the job itself can never touch anything else.
Output: logs\shadow\<date>\<AWAY>@<HOME>_<event>.json + logs\shadow\shadow_runs.jsonl.
BB_SHADOW_DIR = other root (tests).
"""
import json
import os
import sys
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
ROOT = Path(os.environ.get("BB_SHADOW_DIR") or (BASE / "logs" / "shadow"))
SIMS = 400
PER_RUN = 4
MAX_TRIES = 3
WINDOW_MIN = (240, 10)        # sim when tip is 240..10 minutes away (after the morning data jobs)


def low_priority():
    """Drop this process to below-normal / nice 10. Never raises."""
    try:
        if os.name == "nt":
            import ctypes
            ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x00004000)
        else:
            os.nice(10)
        return True
    except Exception:                                # noqa: BLE001
        return False


def _et_day(dt):
    import lineup_rest as LR
    return LR.et_day(dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"))


def _save(p, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=1, default=str), encoding="utf-8")
    os.replace(tmp, p)


def _load(p, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def today_games(now=None):
    import updater as UP
    now = now or datetime.now(timezone.utc)
    day = _et_day(now)
    return day, [g for g in UP.all_games() if g.get("tip") and _et_day(g["tip"]) == day
                 and g.get("season_type") in ("Preseason", "Regular Season", "Play-In", "Postseason")]


def _build_locked(fn):
    """Hold roster_adjust.BUILD_LOCK (2026-11-13): shadow sims set the same RA globals as gameflow builds."""
    import functools

    @functools.wraps(fn)
    def run(*a, **k):
        import gameflow as GF                       # creates RA.BUILD_LOCK
        with GF.BUILD_LOCK:
            return fn(*a, **k)
    return run


@_build_locked
def sim_one(g, sims=SIMS, seed=7):
    import jengine as sim
    import jgame as J
    import roster_adjust as RA
    day = _et_day(g["tip"])
    RA.GAME_DATE = day
    pre = g.get("season_type") == "Preseason"
    if hasattr(RA, "PRESEASON_GAME"):
        RA.PRESEASON_GAME = pre
    cfg = sim.load_teams_config()
    hpb, apb = J.load_playbook(g["home"]), J.load_playbook(g["away"])
    lg = J.league_context(list(cfg))
    try:
        import narrative
        narr = narrative.build_packet(g["home"], g["away"], day)
    except Exception:                                # noqa: BLE001
        narr = None
    rot = getattr(J, "PRESEASON_ROTATION", None) if pre else None
    r = J.simulate_game(hpb, apb, lg, sims=int(sims), seed=seed, playoff=g.get("season_type") == "Postseason",
                        rotation=rot, intensity=narr, game_date=day, apply_coaches=False)
    if r.get("error"):
        raise RuntimeError(r["error"])
    import copy
    import gameflow as GF
    rec = {"source": "shadow", "forecast_kind": "independent", "made_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "event_id": g["event_id"], "date": day, "tip": g["tip"].isoformat(), "season_type": g.get("season_type"),
           "home": g["home"], "away": g["away"], "home_abbr": cfg[g["home"]]["abbrev"],
           "away_abbr": cfg[g["away"]]["abbrev"], "sims": r.get("sims"), "seed": seed, "rotation": rot,
           "win_prob_home": r.get("win_prob_home"), "possessions_per_team": r.get("n_poss"),
           "home_score": GF._dist(r["home"]), "away_score": GF._dist(r["away"]),
           "margin_home_minus_away": GF._dist(r["margin"]), "total": GF._dist(r["total"]),
           "score_pairs": r.get("score_pairs"), "player_runs": r.get("player_runs"),     # 2026-10-26 combos
           "quarters_mean": r.get("quarters_mean"),
           "box_home": GF._box(r.get("lines_home")), "box_away": GF._box(r.get("lines_away")),
           "out": {"home": [s["name"] for s in hpb.get("sat_out") or []],
                   "away": [s["name"] for s in apb.get("sat_out") or []]},
           "market_prior": r.get("market_prior")}
    try:                                             # labeled legacy benchmark only; does not replace the independent record
        import market_prior as MP
        informed = MP.hook(copy.deepcopy(r), g["home"], g["away"], cfg[g["home"]]["abbrev"], cfg[g["away"]]["abbrev"], day, tip=g["tip"],
                           home_name=cfg[g["home"]].get("display_name"), away_name=cfg[g["away"]].get("display_name"))
        if informed.get("market_prior"):
            rec["legacy_market_informed"] = {
                "forecast_kind": "legacy_market_informed",
                "market_prior": informed.get("market_prior"),
                "win_prob_home": informed.get("win_prob_home"),
                "home_score": GF._dist(informed["home"]),
                "away_score": GF._dist(informed["away"]),
                "margin_home_minus_away": GF._dist(informed["margin"]),
                "total": GF._dist(informed["total"]),
                "score_pairs": informed.get("score_pairs"),
                "player_runs": informed.get("player_runs"),
                "box_home": GF._box(informed.get("lines_home")),
                "box_away": GF._box(informed.get("lines_away")),
            }
    except Exception:                                # noqa: BLE001
        pass
    return rec


def run(dry=False, now=None, per_run=PER_RUN):
    low_priority()
    now = now or datetime.now(timezone.utc)
    day, games = today_games(now)
    if not games:
        return f"{day}: no games"
    qf = ROOT / day / "queue.json"
    q = _load(qf, {"date": day, "games": {}})
    for g in games:
        q["games"].setdefault(str(g["event_id"]), {"state": "pending", "tries": 0,
                                                   "game": f"{g['away']}@{g['home']}"})
    done, failed, skipped = [], [], 0
    lo, hi = WINDOW_MIN[1], WINDOW_MIN[0]
    for g in games:
        if len(done) + len(failed) >= per_run:
            break
        e = q["games"][str(g["event_id"])]
        if e["state"] == "done" or e["tries"] >= MAX_TRIES:
            continue
        mins = (g["tip"] - now).total_seconds() / 60.0
        if not (lo <= mins <= hi):
            skipped += 1
            continue
        e["tries"] += 1
        try:
            rec = sim_one(g)
            if not dry:
                _save(ROOT / day / f"{rec['away_abbr']}@{rec['home_abbr']}_{g['event_id']}.json", rec)
                with (ROOT / "shadow_runs.jsonl").open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({k: rec[k] for k in ("made_at", "event_id", "date", "home", "away", "sims",
                                                             "win_prob_home")} |
                                        {"margin": rec["margin_home_minus_away"].get("mean"),
                                         "total": rec["total"].get("mean")}) + "\n")
                try:                                 # real market lines -> closing_lines.jsonl (BB_CLOSING_FROM_SHADOW)
                    import market_prior as MP
                    MP.log_closing(rec)
                except Exception:                    # noqa: BLE001
                    pass
            e.update(state="done", at=rec["made_at"])
            done.append(f"{rec['away_abbr']}@{rec['home_abbr']}")
        except Exception as ex:                      # noqa: BLE001 - one game never stops the queue
            e.update(state="failed", error=f"{type(ex).__name__}: {ex}"[:200])
            failed.append(e["game"])
            traceback.print_exc()
    if not dry:
        _save(qf, q)
    left = sum(1 for e in q["games"].values() if e["state"] != "done" and e["tries"] < MAX_TRIES)
    return (f"{day}: shadow {len(done)} done ({', '.join(done) or '-'}), {len(failed)} failed, "
            f"{left} left in queue" + (f", {skipped} outside the window" if skipped else ""))


def load_for(date, home, away):
    """Shadow records for one game (autopsy)."""
    d = ROOT / str(date)
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.glob("*.json")):
        if p.name == "queue.json":
            continue
        r = _load(p, None)
        if r and r.get("home") == home and r.get("away") == away:
            out.append(r)
    return out


if __name__ == "__main__":
    sys.path.insert(0, str(HERE))
    print(run(dry="--dry" in sys.argv))

