# -*- coding: utf-8 -*-
r"""
sc_profiles.py - player + team detail from ESPN (Opta-style) commentary (2026-10-17, Phase 4b).
Source: ESPN match summaries cached by sc_squad (last season + this season, league matches).
(Understat shot-level pages are disallowed by understat.com/robots.txt, so they are NOT fetched.)

player  shot mix (open play / corner / set piece / direct FK / penalty / fast break), body (R/L/head),
        location (six-yard / box / outside), conversion per type, weak-foot share + weak-foot
        conversion vs strong foot, assist types given (cross / through ball / headed / cutback / set
        piece), corner deliveries, DFK attempts, pens taken/scored, handballs, pens conceded, fouls
team    corners for/against, set-piece shots + goals for/against, DFK attempts + goals, header goals,
        handball pens conceded, takers (corners, DFK, pens), shots in the box share, XI rotation
        (changes per match, after short rest), sub habits (first-sub minute, subs per match)
keeper  save% (saves / shots on target faced, non-pen) shrunk to the league mean (k = 40 SOT)
league  late-goal rates by score state and minute, 10-man effect (goal-rate ratio after a red),
        handball-pen base rate, set-piece share of goals -> engine targets
  python sc_profiles.py build      -> data\_shared\profiles_<lg>.json
"""
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C

SIT = ("open", "corner", "set", "dfk", "pen", "fast")


def _mn(s):
    try:
        s = str(s or "0")
        if "+" in s:
            a, b = s.split("+")
            return float(a) + float(b or 0) / 100.0
        return float(s)
    except ValueError:
        return 0.0


def _blank_p():
    return {"sh": 0, "g": 0, "sit": defaultdict(lambda: [0, 0]), "body": defaultdict(lambda: [0, 0]),
            "loc": defaultdict(lambda: [0, 0]), "ast": defaultdict(int), "corner_del": 0, "hand": 0, "pen_conc": 0,
            "hand_pen": 0, "fouls": 0, "team": None}


def build(league):
    import sc_model as M
    import sc_squad as Q
    prior, cur = M.season_pair(league)
    P = defaultdict(_blank_p)
    T = defaultdict(lambda: {"corners_f": 0, "corners_a": 0, "sp_sh_f": 0, "sp_g_f": 0, "sp_sh_a": 0, "sp_g_a": 0,
                             "dfk_sh": 0, "dfk_g": 0, "head_g": 0, "g": 0, "sh": 0, "box_sh": 0, "hand_pen": 0,
                             "matches": 0, "rot": [], "rot_short": [], "first_sub": [], "subs": [],
                             "corner_takers": defaultdict(int), "dfk_takers": defaultdict(int), "pen_takers": defaultdict(int),
                             "fouls": 0})
    K = defaultdict(lambda: {"saves": 0, "ga": 0, "sot": 0, "pen_ga": 0, "matches": 0, "team": None})
    late = defaultdict(lambda: [0, 0.0])          # (state, minute bucket) -> [goals, team-minutes]
    red = {"before": [0, 0.0], "after_10": [0, 0.0], "after_11": [0, 0.0]}
    lg_hand_pen = lg_matches = 0
    sp_goals = all_goals = 0
    for season in (prior, cur):
        recs = sorted(Q.load_summaries(league, season).values(), key=lambda r: r.get("date") or "")
        last_xi, last_date = {}, {}
        for r in recs:
            if not (r.get("home") and r.get("away")):
                continue
            lg_matches += 1
            name2side = {r["home"].get("name"): "home", r["away"].get("name"): "away"}
            tid = {"home": r["home"]["id"], "away": r["away"]["id"]}
            gk = {}
            for side in ("home", "away"):
                T[tid[side]]["matches"] += 1
                xi = {p["name"] for p in r[side]["players"] if p["st"]}
                for p in r[side]["players"]:
                    if p["pos"] == "G" and p["st"]:
                        gk[side] = p["name"]
                        k = K[p["name"]]; k["team"] = tid[side]; k["matches"] += 1
                        k["saves"] += p.get("saves") or 0; k["ga"] += p.get("ga") or 0
                if tid[side] in last_xi:
                    ch = len(xi - last_xi[tid[side]])
                    T[tid[side]]["rot"].append(ch)
                    d0, d1 = C.to_et(last_date[tid[side]]), C.to_et(r.get("date"))
                    if d0 and d1 and (d1 - d0).days <= 4:
                        T[tid[side]]["rot_short"].append(ch)
                last_xi[tid[side]] = xi; last_date[tid[side]] = r.get("date")
            score = {"home": 0, "away": 0}
            men = {"home": 11, "away": 11}
            subs = {"home": [], "away": []}
            prev_min = 0.0
            evs = r.get("ev") or []
            for e in evs:
                side = Q.ev_side(r, e)            # roles phase: commentary team names resolved (was exact-name only)
                if side is None:
                    continue
                o = "away" if side == "home" else "home"
                mn = _mn(e.get("min"))
                # exposure accounting for late-goal / red-card rates (per team-minute)
                dt = max(0.0, min(mn, 95.0) - prev_min)
                if dt:
                    for s_ in ("home", "away"):
                        diff = score[s_] - score["away" if s_ == "home" else "home"]
                        st = "lead" if diff > 0 else "trail" if diff < 0 else "level"
                        hi = max(0.0, min(mn, 95.0) - max(prev_min, 75.0))
                        late[(st, "0-74")][1] += dt - hi; late[(st, "75+")][1] += hi
                        key = "before" if men["home"] == men["away"] == 11 else ("after_10" if men[s_] < men["away" if s_ == "home" else "home"] else
                                                                                   "after_11" if men[s_] > men["away" if s_ == "home" else "home"] else "before")
                        red[key][1] += dt
                    prev_min = min(mn, 95.0)
                k = e["k"]
                if k == "shot":
                    p = P[e["p"]]; p["team"] = tid[side]
                    goal = e["res"] == "goal"
                    p["sh"] += 1; p["g"] += goal
                    p["sit"][e["sit"]][0] += 1; p["sit"][e["sit"]][1] += goal
                    p["body"][e["body"]][0] += 1; p["body"][e["body"]][1] += goal
                    p["loc"][e["loc"]][0] += 1; p["loc"][e["loc"]][1] += goal
                    t = T[tid[side]]; ta = T[tid[o]]
                    t["sh"] += 1; t["box_sh"] += e["loc"] != "out"
                    if e["sit"] in ("corner", "set", "dfk"):
                        t["sp_sh_f"] += 1; ta["sp_sh_a"] += 1
                    if e["sit"] == "dfk":
                        t["dfk_sh"] += 1; t["dfk_g"] += goal; t["dfk_takers"][e["p"]] += 1
                    if e["sit"] == "pen":
                        t["pen_takers"][e["p"]] += 1
                    if e.get("ast"):
                        P[e["ast"]]["ast"][e.get("at") or "pass"] += 1; P[e["ast"]]["team"] = tid[side]
                        if e["sit"] == "corner":
                            P[e["ast"]]["corner_del"] += 1; t["corner_takers"][e["ast"]] += 1
                    if e["res"] in ("goal", "saved") and e["sit"] != "pen":
                        K[gk.get(o, "?")]["sot"] += 1
                    if goal:
                        score[side] += 1
                        all_goals += 1
                        t["g"] += 1
                        if e["body"] == "H":
                            t["head_g"] += 1
                        if e["sit"] in ("corner", "set", "dfk"):
                            t["sp_g_f"] += 1; ta["sp_g_a"] += 1; sp_goals += 1
                        if e["sit"] == "pen":
                            K[gk.get(o, "?")]["pen_ga"] += 1
                        st = "lead" if score[side] - 1 > score[o] else "trail" if score[side] - 1 < score[o] else "level"
                        late[(st, "75+" if mn >= 75 else "0-74")][0] += 1
                        key = "before" if men[side] == men[o] else ("after_10" if men[side] < men[o] else "after_11")
                        red[key][0] += 1
                elif k == "corner":
                    T[tid[side]]["corners_f"] += 1; T[tid[o]]["corners_a"] += 1
                elif k == "foul":
                    P[e["p"]]["fouls"] += 1; T[tid[side]]["fouls"] += 1
                elif k == "hand":
                    P[e["p"]]["hand"] += 1
                elif k == "pen_conc":
                    P[e["p"]]["pen_conc"] += 1
                    if e.get("hand"):
                        P[e["p"]]["hand_pen"] += 1; T[tid[side]]["hand_pen"] += 1; lg_hand_pen += 1
                elif k == "card" and e.get("c") == "R":
                    men[side] -= 1
                elif k == "sub":
                    subs[side].append(mn)
            for side in ("home", "away"):
                if subs[side]:
                    T[tid[side]]["first_sub"].append(min(subs[side])); T[tid[side]]["subs"].append(len(subs[side]))
    # summarise
    sot_all = sum(k["sot"] for k in K.values()); ga_np = sum(max(0, k["ga"] - k["pen_ga"]) for k in K.values())
    lg_save = 1 - ga_np / max(1, sot_all) if sot_all else 0.70
    keepers = {}
    for nm, k in K.items():
        if nm == "?" or not k["sot"]:
            continue
        sv = 1 - max(0, k["ga"] - k["pen_ga"]) / max(1, k["sot"])
        shr = (sv * k["sot"] + lg_save * 40) / (k["sot"] + 40)
        keepers[C.norm(nm)] = {"name": nm, "team": k["team"], "sot": k["sot"], "save": round(sv, 3), "save_shr": round(shr, 3),
                               "stop": round((1 - lg_save) / max(0.05, 1 - shr), 3)}      # >1 = concedes fewer than average
    players = {}
    for nm, p in P.items():
        if not p["sh"] and not sum(p["ast"].values()) and not p["hand"] and not p["fouls"]:
            continue
        foot = {b: v[0] for b, v in p["body"].items() if b in ("R", "L")}
        tot_f = sum(foot.values())
        strong = max(foot, key=foot.get) if foot else None
        weak = ("L" if strong == "R" else "R") if strong else None
        players[C.norm(nm)] = {
            "name": nm, "team": p["team"], "sh": p["sh"], "g": p["g"],
            "mix": {s: round(p["sit"][s][0] / p["sh"], 3) for s in SIT if p["sh"] and p["sit"][s][0]},
            "conv": {s: [p["sit"][s][0], p["sit"][s][1]] for s in SIT if p["sit"][s][0]},
            "head_share": round(p["body"]["H"][0] / p["sh"], 3) if p["sh"] else 0.0,
            "head_g": p["body"]["H"][1], "box_share": round(1 - p["loc"]["out"][0] / p["sh"], 3) if p["sh"] else None,
            "strong": strong, "weak_share": round(foot.get(weak, 0) / tot_f, 3) if tot_f >= 8 else None,
            "weak_conv": [p["body"][weak][0], p["body"][weak][1]] if weak else None,
            "strong_conv": [p["body"][strong][0], p["body"][strong][1]] if strong else None,
            "ast_types": dict(p["ast"]), "corner_del": p["corner_del"], "hand": p["hand"], "hand_pen": p["hand_pen"],
            "pen_conc": p["pen_conc"], "fouls": p["fouls"]}
    teams = {}
    for tid, t in T.items():
        n = max(1, t["matches"])
        top = lambda d: sorted(d.items(), key=lambda kv: -kv[1])[:2]
        teams[tid] = {"matches": t["matches"], "corners_f": round(t["corners_f"] / n, 2), "corners_a": round(t["corners_a"] / n, 2),
                      "sp_sh_f": round(t["sp_sh_f"] / n, 2), "sp_g_f": t["sp_g_f"], "sp_sh_a": round(t["sp_sh_a"] / n, 2), "sp_g_a": t["sp_g_a"],
                      "sp_conv_f": round(t["sp_g_f"] / max(1, t["sp_sh_f"]), 3), "sp_conv_a": round(t["sp_g_a"] / max(1, t["sp_sh_a"]), 3),
                      "dfk_sh": t["dfk_sh"], "dfk_g": t["dfk_g"], "head_g": t["head_g"], "goals": t["g"],
                      "box_share": round(t["box_sh"] / max(1, t["sh"]), 3), "hand_pen": t["hand_pen"],
                      "rot": round(sum(t["rot"]) / max(1, len(t["rot"])), 2), "rot_short": round(sum(t["rot_short"]) / len(t["rot_short"]), 2) if t["rot_short"] else None,
                      "n_short": len(t["rot_short"]),
                      "first_sub": round(sum(t["first_sub"]) / len(t["first_sub"]), 1) if t["first_sub"] else None,
                      "subs_pm": round(sum(t["subs"]) / len(t["subs"]), 2) if t["subs"] else None,
                      "corner_takers": top(t["corner_takers"]), "dfk_takers": top(t["dfk_takers"]), "pen_takers": top(t["pen_takers"])}
    lg = {"matches": lg_matches, "save": round(lg_save, 3), "hand_pen_pm": round(lg_hand_pen / max(1, lg_matches), 4),
          "sp_goal_share": round(sp_goals / max(1, all_goals), 3), "goals_parsed": all_goals,
          "late": {f"{k[0]}|{k[1]}": {"g": v[0], "min": round(v[1]), "per90": round(90 * v[0] / max(1.0, v[1]), 3)} for k, v in late.items()},
          "red": {k: {"g": v[0], "min": round(v[1]), "per90": round(90 * v[0] / max(1.0, v[1]), 3)} for k, v in red.items()}}
    out = {"league": league, "built": C.now_et().isoformat(), "seasons": [prior, cur], "source": "ESPN commentary (Opta-style)",
           "league_stats": lg, "players": players, "teams": teams, "keepers": keepers}
    C.write_json(C.SHARED / f"profiles_{league}.json", out, indent=None)
    return {"players": len(players), "teams": len(teams), "keepers": len(keepers), "matches": lg_matches}


_cache = {}


def load(league):
    f = C.SHARED / f"profiles_{league}.json"
    mt = f.stat().st_mtime if f.exists() else 0
    if _cache.get(league, (None, -1))[1] != mt:
        _cache[league] = (C.read_json(f, {}) or {}, mt)
    return _cache[league][0]


def player(league, name):
    return (load(league).get("players") or {}).get(C.norm(name))


def team(league, tid):
    return (load(league).get("teams") or {}).get(str(tid))


def keeper(league, name):
    return (load(league).get("keepers") or {}).get(C.norm(name))


if __name__ == "__main__":
    for lg in (C.LEAGUE_ORDER if len(sys.argv) < 3 else [sys.argv[2]]):
        print(lg, build(lg), flush=True)


def league_means(league):
    d = load(league)
    if "_means" in d:
        return d["_means"]
    ts = [t for t in (d.get("teams") or {}).values() if (t.get("matches") or 0) >= 8]
    mean = lambda k: (sum(t[k] for t in ts if t.get(k) is not None) / max(1, len([t for t in ts if t.get(k) is not None]))) if ts else None
    d["_means"] = {"first_sub": mean("first_sub"), "subs_pm": mean("subs_pm"), "rot": mean("rot"), "rot_short": mean("rot_short")}
    return d["_means"]
