# -*- coding: utf-8 -*-
r"""
sc_calib.py - per-league calibration against real 2025-26 averages (2026-10-17).

  python sc_calib.py targets            build config\targets.json from the ESPN match stats +
                                        Understat xG of last season (MLS: 2025 regular season)
  python sc_calib.py check [league] [n] simulate a round-robin sample with neutral context and
                                        compare to the targets (writes diag\calibration_<stamp>.json)
  python sc_calib.py fit|refine [league] multiplicative knob fit (xg/goal/home/shot/SOT/corner/foul/
                                        card/red/draw) -> config\tunables.json (old file archived)

Targets are per team per match unless noted. Tolerances: goals 3%, home/draw/away 2.5 pts,
shots/SOT/corners/fouls 5%, yellows 7%, reds 25% (rare event), xG 4%.
"""
import json
import math
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C
import sc_data as D
import sc_engine as E
import sc_match as SM
import sc_model as M

TARGETS_FILE = C.CONFIG / "targets.json"
TOL = {"goals_pg": ("rel", 0.03), "home_win": ("abs", 0.025), "draw": ("abs", 0.025), "away_win": ("abs", 0.025),
       "shots": ("rel", 0.05), "sot": ("rel", 0.05), "corners": ("rel", 0.05), "fouls": ("rel", 0.05),
       "yc": ("rel", 0.07), "rc": ("rel", 0.25), "xg": ("rel", 0.04)}


def _season_targets(lg, season):
    rows = M._league_rows(lg, season)
    if not rows:
        return None
    n = len(rows)
    sides = [m[s] for m in rows for s in ("home", "away")]
    mean = lambda k: sum(x[k] for x in sides if x.get(k) is not None) / max(1, sum(1 for x in sides if x.get(k) is not None))
    hw = sum(m["home"]["goals"] > m["away"]["goals"] for m in rows) / n
    dr = sum(m["home"]["goals"] == m["away"]["goals"] for m in rows) / n
    t = {"matches": n, "goals_pg": sum(m["home"]["goals"] + m["away"]["goals"] for m in rows) / n,
         "home_goals": sum(m["home"]["goals"] for m in rows) / n, "away_goals": sum(m["away"]["goals"] for m in rows) / n,
         "home_win": hw, "draw": dr, "away_win": 1 - hw - dr, "shots": mean("shots"), "sot": mean("sot"),
         "corners": mean("corners"), "fouls": mean("fouls"), "yc": mean("yc"), "rc": mean("rc")}
    us = C.LEAGUES[lg]["us"]
    if us:
        d = C.read_json(D.us_file(us, int(season[:4])), {}) or {}
        done = [x for x in d.get("dates", []) if x.get("done")]
        if done:
            t["xg"] = sum(float(x["hxg"]) + float(x["axg"]) for x in done) / len(done) / 2
            t["xg_home"] = sum(float(x["hxg"]) for x in done) / len(done)
            t["xg_away"] = sum(float(x["axg"]) for x in done) / len(done)
    return t


BLEND_KEYS = ("goals_pg", "home_goals", "away_goals", "shots", "sot", "corners", "fouls", "yc", "rc", "xg", "xg_home", "xg_away")


def build_targets():
    """Calibration targets = prior season blended with this season so far, weight n / (n + M.BLEND_K)
    (2026-10-18). Result shares (home / draw / away) stay on the larger prior sample until this season
    dominates. Rebuilt daily by the updater's matches job, so the blend follows the season."""
    out = {}
    for lg in C.LEAGUE_ORDER:
        prior, cur = M.season_pair(lg)
        tp, tc = _season_targets(lg, prior), _season_targets(lg, cur)
        if not tp and not tc:
            continue
        tp = tp or tc
        w = M.blend_weight(tc["matches"] if tc else 0, tp["matches"] if tp is not tc else 0)
        t = dict(tp)
        if tc and w > 0:
            wf = (tc["matches"] / (tc["matches"] + M.BLEND_K_FAST)) if tp is not tc else 1.0
            for k in BLEND_KEYS:
                if k in tp and k in tc:
                    wk = wf if k in M.FAST_KEYS else w
                    t[k] = (1 - wk) * tp[k] + wk * tc[k]
            t["blend_w_fast"] = round(wf, 4)
            if w >= 0.5:                                # results: only once this season carries most of the weight
                for k in ("home_win", "draw", "away_win"):
                    t[k] = (1 - w) * tp[k] + w * tc[k]
        t.update({"season": prior, "current": cur, "matches": tp["matches"], "cur_matches": tc["matches"] if tc else 0,
                  "blend_w": w, "prior_goals_pg": tp["goals_pg"], "cur_goals_pg": tc["goals_pg"] if tc else None})
        t = {k: (round(v, 4) if isinstance(v, float) else v) for k, v in t.items()}
        out[lg] = t
    C.write_json(TARGETS_FILE, {"built": C.now_et().isoformat(), "source": "ESPN match stats + Understat xG",
                                "note": "per team per match unless noted; prior season blended with this season (w = n/(n+150); sot, yc, rc n/(n+40)); MLS has no xG",
                                "leagues": out})
    return out


def targets():
    return (C.read_json(TARGETS_FILE, {}) or {}).get("leagues") or build_targets()


def sample_pairs(league, opp_per_club=6, seed=11):
    rng = random.Random(seed)
    cl = C.clubs(league)
    pairs = []
    for h in cl:
        others = [a for a in cl if a != h]
        rng.shuffle(others)
        pairs += [(h, a) for a in others[:opp_per_club]]
    return pairs


def neutral_prep(league, h, a):
    p = SM.prepare(league, h, a, lineups=False, live=False)
    at = dict(((p["ctx"].get("extras") or {}).get("atmos")) or {})
    # Phase 4b: calibrate with the club-level home factor + referee crowd lean only (no derby/European/trip
    # parts, weather, mood, manager bounce); club factors are normalised to geometric mean 1 per league.
    if at and not at.get("neutral"):
        f = (at.get("parts") or {}).get("club", 1.0)
        at.update({"home_mult": f, "away_mult": 1.0 / f})
    for side in ("home", "away"):
        for pl in (p.get(side) or {}).get("players", []) if isinstance(p.get(side), dict) else []:
            pl.pop("mood", None)
    p["ctx"] = {"intensity": 1.0, "rest": {"home": None, "away": None}, "travel_mi": 0, "line": "", "tags": [],
                "extras": {"atmos": at} if at else {}}
    return p


def check(league, sims=60, opp_per_club=6, tune=None, seed=5):
    pairs = sample_pairs(league, opp_per_club)
    tot = {"home_win": 0, "draw": 0, "away_win": 0, "hg": 0, "ag": 0, "shots": 0, "sot": 0, "corners": 0,
           "fouls": 0, "yc": 0, "rc": 0, "xg": 0, "xg_h": 0, "xg_a": 0}
    n = 0
    for i, (h, a) in enumerate(pairs):
        p = neutral_prep(league, h, a)
        if tune:
            p["tune"] = dict(tune)
        mc = SM.monte_carlo(p, sims, seed=seed + i)
        m = mc["mean"]
        tot["home_win"] += mc["home_win"]; tot["draw"] += mc["draw"]; tot["away_win"] += mc["away_win"]
        tot["hg"] += m["home_goals"]; tot["ag"] += m["away_goals"]
        for k in ("shots", "sot", "corners", "fouls", "yc", "rc", "xg"):
            tot[k] += (m[f"home_{k}"] + m[f"away_{k}"]) / 2
        tot["xg_h"] += m["home_xg"]; tot["xg_a"] += m["away_xg"]
        n += 1
    r = {k: v / n for k, v in tot.items()}
    r["goals_pg"] = r["hg"] + r["ag"]
    return r


def compare(league, r, t=None):
    t = t or targets().get(league, {})
    rows, ok_all = [], True
    for k, (kind, tol) in TOL.items():
        if k not in t:
            continue
        sim, tgt = r.get(k), t[k]
        err = (sim - tgt) / tgt if kind == "rel" else (sim - tgt)
        ok = abs(err) <= tol
        ok_all &= ok
        rows.append({"metric": k, "target": round(tgt, 3), "sim": round(sim, 3),
                     "err": f"{err * 100:+.1f}%" if kind == "rel" else f"{err * 100:+.1f} pts", "ok": ok})
    return ok_all, rows


def fit(league, rounds=5, sims=50, opp=5):
    t = targets()[league]
    tune = E.tunables(league)
    for rd in range(rounds):
        r = check(league, sims, opp, tune, seed=100 + rd)
        has_xg = "xg" in t
        if has_xg:
            tune["xg_scale"] *= (t["xg"] / r["xg"])
            tune["goal_scale"] *= (t["goals_pg"] / r["goals_pg"]) / (t["xg"] / r["xg"])
        else:
            tune["xg_scale"] *= (t["goals_pg"] / r["goals_pg"])
        rs, rt = r["hg"] / max(0.1, r["ag"]), t["home_goals"] / t["away_goals"]
        if rs > 1.0 and rt > 1.0:
            tune["home_adv"] *= math.log(rt) / math.log(rs)
        tune["shot_scale"] *= t["shots"] / r["shots"]
        tune["sot_scale"] *= (t["sot"] / t["shots"]) / (r["sot"] / r["shots"])
        tune["corner_scale"] *= t["corners"] / r["corners"]
        tune["foul_scale"] *= t["fouls"] / r["fouls"]
        tune["card_scale"] *= (t["yc"] / r["yc"]) / (t["fouls"] / r["fouls"]) ** 0.0
        tune["red_scale"] *= (t["rc"] / max(0.01, r["rc"])) ** 0.7
        dd = t["draw"] - r["draw"]
        tune["draw_pull"] = min(0.5, max(-0.3, tune["draw_pull"] + 1.2 * dd))
        for k, (d, lo, hi, _s) in E.KNOBS.items():
            tune[k] = round(min(hi, max(lo, tune[k])), 4)
        ok, rows = compare(league, r, t)
        print(f"  {league} round {rd + 1}: " + "  ".join(f"{x['metric']} {x['err']}" for x in rows), flush=True)
    return tune


def save_tunables(new_by_league, note):
    cur = C.read_json(E.TUNABLES_FILE, {}) or {}
    if E.TUNABLES_FILE.exists():
        C.archive(E.TUNABLES_FILE, "tunables")
    leagues = cur.get("leagues", {})
    for lg, tn in new_by_league.items():
        leagues[lg] = {k: {"value": v, "min": E.KNOBS[k][1], "max": E.KNOBS[k][2], "step": E.KNOBS[k][3]} for k, v in tn.items()}
    C.write_json(E.TUNABLES_FILE, {"updated": C.now_et().isoformat(), "note": note, "leagues": leagues})


def main(argv):
    cmd = argv[0] if argv else "check"
    lgs = [argv[1]] if len(argv) > 1 and argv[1] in C.LEAGUES else C.leagues_present()
    if cmd == "targets":
        print(json.dumps(build_targets(), indent=1))
    elif cmd in ("fit", "refine"):
        new = {}
        for lg in lgs:
            new[lg] = fit(lg) if cmd == "fit" else fit(lg, rounds=3, sims=60, opp=8)
            M.league_model.cache_clear()
        save_tunables(new, "sc_calib fit vs blended targets (prior season + this season, w = n/(n+150))")
        print("saved", E.TUNABLES_FILE)
    elif cmd == "check":
        sims = int(argv[2]) if len(argv) > 2 else 100
        opp = int(argv[3]) if len(argv) > 3 else 99          # 99 = full round robin
        report = {}
        for lg in lgs:
            r = check(lg, sims, opp)
            ok, rows = compare(lg, r)
            report[lg] = {"ok": ok, "rows": rows}
            print(f"{lg}: {'PASS' if ok else 'MISS'}")
            for x in rows:
                print(f"   {x['metric']:9s} target {x['target']:<8} sim {x['sim']:<8} {x['err']:>9}  {'ok' if x['ok'] else 'MISS'}")
        C.DIAG.mkdir(parents=True, exist_ok=True)
        C.write_json(C.DIAG / f"calibration_{C.stamp()}.json", report)
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
