"""injury_risk.py - NBA availability + in-game injury risk (box build 2026-10-18; NOT deployed, show the owner first).

A. Pre-game status -> chance to play and minutes (calibrated): NBA official 5 PM injury reports, 77 sampled days
   2024-25 + 2025-26, joined to gamelogs (rotation players, norm >= 8 min, team played that day):
     Out 0% (n 2969)  Doubtful 2.4% (126)  Questionable 54.7% (878)  Probable 94.4% (354)  Available 94.1% (337)
     minutes when he plays vs his last-10 median: Q .94  D .90  P .97.
   ESPN's feed mostly says "Day-To-Day": the comment decides (questionable / doubtful / probable / game-time);
   plain Day-To-Day uses the Probable+Questionable mix (66%, .95).
   Before: day-to-day / questionable / doubtful kept in full role, all or nothing.
B. In-game injury exits: rotation player played < 50% of his norm and missed the team's next game (gamelogs
   2023-24..2025-26: 800 exits / 55,102 player-games = 1.45% per player-game, ~0.23 per game). Poisson fit:
   exits in the last 2 seasons (log1p) x2.42, back from 3+ missed games x3.64, back-to-back x1.02; age tested
   (no raise in our data) and not used. Latest-season log-loss .07883 -> .07792.
C. simulate_with_risk(): status mixture (each uncertain player in or out with his chance, minutes cap when in) plus
   injury-exit scenarios (a rotation player leaves at half: minutes halved), run through jgame.simulate_game with
   the coaches' dials asked once, merged by weight. The single coached game caps exits (see single_exit()).
"""
import json, math, random, re, unicodedata
from pathlib import Path
HERE = Path(__file__).resolve().parent
CFG = HERE.parent / "config"
CAL = json.loads((CFG / "nba_status_cal.json").read_text()) if (CFG / "nba_status_cal.json").exists() else {}
MODEL = (json.loads((CFG / "injury_model.json").read_text()) if (CFG / "injury_model.json").exists() else {}).get("nba") or {}
PRIORS = HERE.parent / "data" / "priors"
SINGLE_SCALE, SINGLE_CAP = 0.5, 0.012     # single coached game: half the hazard, at most 1.2% per player
MIN_SCEN_W = 0.01


def _st(k, default):
    c = CAL.get(k) or {}
    return (c.get("p_play", default[0]), c.get("min_ratio_if_play") or default[1])


def status_play(pl):
    """(p_play, min_mult, label). Out/rest/scratch are handled by jgame (off the floor)."""
    st = str(pl.get("injury_status") or "").strip().lower()
    det = pl.get("injury_detail") if isinstance(pl.get("injury_detail"), dict) else {}
    txt = " ".join(str(det.get(k) or "") for k in ("status", "type", "detail", "comment")).lower() + " " + st
    if st in ("out", "rest", "scratch", "inactive") or str(det.get("status") or "").lower() == "out":
        return 0.0, 0.0, "out"
    if "doubtful" in txt:
        return (*_st("Doubtful", (0.024, 0.90)), "doubtful")
    if "questionable" in txt or "game-time" in txt or "game time" in txt:
        return (*_st("Questionable", (0.547, 0.937)), "questionable")
    if "probable" in txt:
        return (*_st("Probable", (0.944, 0.967)), "probable")
    if "day-to-day" in txt or "day to day" in txt:
        q, p = CAL.get("Questionable") or {}, CAL.get("Probable") or {}
        nq, np_ = q.get("n", 878), p.get("n", 354)
        pp = (nq * q.get("p_play", .547) + np_ * p.get("p_play", .944)) / (nq + np_)
        mm = (nq * (q.get("min_ratio_if_play") or .937) + np_ * (p.get("min_ratio_if_play") or .967)) / (nq + np_)
        return round(pp, 3), round(mm, 3), "day-to-day"
    return 1.0, 1.0, None


def _norm(s):
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\b(jr|sr|ii|iii|iv)\b\.?", "", s); return re.sub(r"[^a-z]", "", s)


_HIST = None
def _hist():
    """norm name -> exits in the last two seasons we hold (gamelog proxy)."""
    global _HIST
    if _HIST is not None:
        return _HIST
    import statistics, collections
    ex = collections.Counter()
    for f in sorted(PRIORS.glob("gamelogs_*.json"))[-2:]:
        d = json.loads(f.read_text()); h = d["headers"]
        G = collections.defaultdict(dict); TD = collections.defaultdict(set); NM = {}
        for r in d["rows"]:
            x = dict(zip(h, r)); G[x["PLAYER_ID"]][x["GAME_DATE"]] = (x["TEAM_ABBREVIATION"], x["MIN"] or 0)
            TD[x["TEAM_ABBREVIATION"]].add(x["GAME_DATE"]); NM[x["PLAYER_ID"]] = x["PLAYER_NAME"]
        TD = {k: sorted(v) for k, v in TD.items()}
        for pid, games in G.items():
            ds = sorted(games)
            for i, day in enumerate(ds):
                prior = [games[x][1] for x in ds[max(0, i - 10):i]]
                if len(prior) < 5:
                    continue
                nm_ = statistics.median(prior)
                if nm_ < 15:
                    continue
                td = TD[games[day][0]]; j = td.index(day)
                if j + 1 < len(td) and td[j + 1] not in games and games[day][1] < 0.5 * nm_:
                    ex[_norm(NM[pid])] += 1
    _HIST = ex
    return ex


def exit_prob(pl, b2b=False):
    """In-game injury exit chance for one game (rotation player)."""
    b = dict(zip(MODEL.get("names") or [], MODEL.get("coef") or []))
    if not b:
        return 0.0145
    ret = bool(pl.get("min_cap")) and pl.get("returning", True) and str(pl.get("injury_status") or "").lower() != "active"
    x = b["const"] + b["log1p_exits_2y"] * math.log1p(_hist().get(_norm(pl.get("name")), 0)) \
        + b["returning_after_3plus_missed"] * (1.0 if pl.get("returner") or ret else 0.0) + b["back_to_back"] * (1.0 if b2b else 0.0)
    return 1 - math.exp(-math.exp(x))


def single_exit(pl, b2b=False):
    return min(exit_prob(pl, b2b) * SINGLE_SCALE, SINGLE_CAP)


def _variant(pb, absent=(), caps=None):
    q = dict(pb)
    q["players"] = []
    for player in pb["players"]:
        if player["name"] in absent:
            continue
        p = dict(player)
        if caps and p["name"] in caps:
            base = float(p.get("min") or 0.0)
            ratio = min(1.0, caps[p["name"]] / base) if base > 0 else 1.0
            p["_injury_minutes_ratio"] = ratio
            p["min_cap"] = min(float(p.get("min_cap") or 99.0), caps[p["name"]])
            p["injury_minutes_haircut"] = {"policy": "strongest_single_not_product", "status_ratio": ratio, "base_minutes": base}
        q["players"].append(p)
    return q


def scenarios(home_pb, away_pb, max_uncertain=4, top_exit=6, b2b=None):
    """[(weight, home_pb', away_pb', label)] - status mixture x (no exit | one rotation player exits at half)."""
    b2b = b2b or {}
    unc = []
    for side, pb in (("home", home_pb), ("away", away_pb)):
        for p in pb["players"]:
            pp, mm, lab = status_play(p)
            if lab and 0.0 < pp < 1.0:
                unc.append((side, p, pp, mm, lab))
    unc.sort(key=lambda u: -(u[1].get("min") or 0))
    keep, fixed = unc[:max_uncertain], unc[max_uncertain:]
    base_abs = {"home": set(), "away": set()}; base_cap = {"home": {}, "away": {}}
    for side, p, pp, mm, lab in fixed:                  # the rest: in at their minutes if likely, else out
        if pp >= 0.5:
            base_cap[side][p["name"]] = (p.get("min") or 0) * mm
        else:
            base_abs[side].add(p["name"])
    status = []
    for mask in range(1 << len(keep)):
        w = 1.0; ab = {s: set(base_abs[s]) for s in base_abs}; cp = {s: dict(base_cap[s]) for s in base_cap}; lab = []
        for i, (side, p, pp, mm, l_) in enumerate(keep):
            if mask >> i & 1:
                w *= pp; cp[side][p["name"]] = max(6.0, (p.get("min") or 0) * mm); lab.append(f"{p['name']} in")
            else:
                w *= 1 - pp; ab[side].add(p["name"]); lab.append(f"{p['name']} out")
        if w >= MIN_SCEN_W:
            status.append((w, ab, cp, lab))
    tot = sum(s[0] for s in status) or 1.0
    status = [(w / tot, ab, cp, lab) for w, ab, cp, lab in status]
    # exits: top rotation players by minutes in the most likely status scenario
    w0, ab0, cp0, _ = max(status, key=lambda s: s[0])
    ex = []
    for side, pb in (("home", home_pb), ("away", away_pb)):
        rot = sorted([p for p in pb["players"] if p["name"] not in ab0[side]], key=lambda p: -(p.get("min") or 0))[:top_exit]
        for p in rot:
            ex.append((side, p, exit_prob(p, b2b.get(side))))
    p_any = 1.0 - math.prod(1 - e[2] for e in ex)
    out = []
    for w, ab, cp, lab in status:
        out.append((w * (1 - p_any), _variant(home_pb, ab["home"], cp["home"]), _variant(away_pb, ab["away"], cp["away"]), "; ".join(lab) or "as listed"))
    for side, p, pe in ex:
        cp = {s: dict(cp0[s]) for s in cp0}
        cp[side][p["name"]] = max(4.0, min(cp[side].get(p["name"], 99.0), (p.get("min") or 0) * 0.5))
        out.append((p_any * pe / max(1e-9, sum(e[2] for e in ex)),          # exits share p_any, by each player's risk
                    _variant(home_pb, ab0["home"], cp["home"]), _variant(away_pb, ab0["away"], cp["away"]), f"{p['name']} exits injured (half his minutes)"))
    tot = sum(o[0] for o in out)
    return [(w / tot, h, a, l) for w, h, a, l in out], {"uncertain": [{"side": s, "name": p["name"], "status": l, "p_play": pp, "min_mult": mm} for s, p, pp, mm, l in unc],
                                                         "exit_risk": sorted([{"side": s, "name": p["name"], "p_exit": round(pe, 4), "single_game_p": round(single_exit(p), 4)} for s, p, pe in ex], key=lambda r: -r["p_exit"]),
                                                         "p_any_exit": round(p_any, 4)}


def simulate_with_risk(home_pb, away_pb, lg, sims=10000, b2b=None, **kw):
    """jgame.simulate_game over the scenarios; dials asked once (first call), then reused. Returns the main-scenario
    result with win prob / score summaries / player lines replaced by the weighted mixture, plus 'injury_risk'."""
    import jgame as J
    sc, info = scenarios(home_pb, away_pb, b2b=b2b)
    sc = [s for s in sc if s[0] >= 0.003] or sc[:1]      # every exit scenario stays (each run >= 200 sims, weighted)
    tot = sum(s[0] for s in sc); sc = [(w / tot, h, a, l) for w, h, a, l in sc]
    res, dials, base = [], kw.pop("dials", None), None
    for i, (w, h, a, l) in enumerate(sorted(sc, key=lambda s: -s[0])):
        n = max(200, int(round(sims * w)))
        r = J.simulate_game(h, a, lg, sims=n, dials=dials, **kw)
        if dials is None:
            dials = r.get("dials")
        res.append((w, r, l)); base = base or r
    out = dict(base)
    out["win_prob_home"] = round(sum(w * r["win_prob_home"] for w, r, _ in res), 4)
    for k in ("home", "away", "total", "margin"):
        m = sum(w * r[k]["mean"] for w, r, _ in res)
        var = sum(w * (r[k]["std"] ** 2 + (r[k]["mean"] - m) ** 2) for w, r, _ in res)
        out[k] = dict(base[k], mean=round(m, 1), std=round(var ** 0.5, 1))
    for lk in ("lines_home", "lines_away"):
        acc = {}
        for w, r, _ in res:
            for row in r[lk]:
                a_ = acc.setdefault(row["name"], {"name": row["name"]})
                for k, v in row.items():
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        a_[k] = a_.get(k, 0.0) + w * v
        out[lk] = sorted([{k: (round(v, 1) if isinstance(v, float) else v) for k, v in a_.items()} for a_ in acc.values()], key=lambda x: -x.get("pts", 0))
    info["scenarios"] = [{"w": round(w, 4), "what": l, "win_prob_home": r["win_prob_home"]} for w, r, l in res]
    out["injury_risk"] = info
    return out
