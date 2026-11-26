# -*- coding: utf-8 -*-
r"""
sc_shadow.py - quiet uncoached 400-sim runs for every fixture of the followed clubs today (ET),
league + cups (2026-10-17). No cards, no packets: one row per match in logs\shadow\<date>.json
and a 'shadow' row in logs\sim_log.jsonl (the autopsy baseline). Low priority, updater job.
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C
import sc_match as SM

SIMS, PER_RUN = 400, 12


def run(now=None, per_run=PER_RUN):
    now = now or C.now_et()
    s = C.settings()
    day = now.strftime("%Y-%m-%d")
    f = C.LOGS / "shadow" / f"{day}.json"
    done = C.read_json(f, {}) or {}
    n = 0
    for lg in C.club_leagues():                         # Phase 4c: + European / cup light tiers
        for fx in SM.fixtures(lg, days=0, start=now.replace(hour=0, minute=0, second=0)):
            if fx["date"].strftime("%Y-%m-%d") != day or str(fx["event"]) in done:
                continue
            if not (s.get("shadow_all") or C.is_followed(lg, fx["home"], s) or C.is_followed(fx["away_league"], fx["away"], s)):
                continue
            try:
                p = SM.prepare(lg, fx["home"], fx["away"], fx["date"], fx["comp"], fx["knockout"], fx["away_league"], fx["event"],
                               neutral=bool(fx.get("neutral")), first_leg=fx.get("first_leg"), label=fx.get("comp_label"))
                mc = SM.monte_carlo(p, SIMS, seed=7)
            except Exception as e:                  # noqa: BLE001
                C.log(f"shadow {fx['label']}: {type(e).__name__}: {e}", "updater.log")
                continue
            row = {"ts": C.now_et().isoformat(), "kind": "shadow", "league": lg, "event": fx["event"], "date": day,
                   "home": fx["home"], "away": fx["away"], "home_abbr": p["home"]["abbr"], "away_abbr": p["away"]["abbr"],
                   "comp": fx.get("comp"), "comp_label": fx.get("comp_label"), "slug": fx.get("slug"),
                   "p_home": mc["home_win"], "p_draw": mc["draw"], "p_away": mc["away_win"],
                   "xg_home": mc["mean"]["home_xg"], "xg_away": mc["mean"]["away_xg"],
                   "g_home": mc["mean"]["home_goals"], "g_away": mc["mean"]["away_goals"],
                   "shots_home": mc["mean"]["home_shots"], "shots_away": mc["mean"]["away_shots"]}
            done[str(fx["event"])] = row
            C.append_jsonl(C.LOGS / "sim_log.jsonl", row)
            n += 1
            C.write_json(f, done)
            if n >= per_run:
                return {"simmed": n, "more": True}
    return {"simmed": n, "more": False}


if __name__ == "__main__":
    print(run())
