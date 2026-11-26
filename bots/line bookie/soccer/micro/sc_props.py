"""Soccer prop markets (2026-10-18).

Per-player per-90 rates the engine needs for props it didn't track before (tackles, interceptions, fouls committed and
drawn, offsides, saves), league calibration constants, goal-type shares, and the prop builder that turns Monte Carlo
counts into probabilities + fair lines for the packet, the agent and the owner.

Sources: ESPN season stats (pstats_<lg>_<season>.json: this season weight 1.0, last 0.6), ESPN commentary in the
match summaries (shots with location / body / situation, fouls, free kicks won, cards, keeper saves). Rates shrink to
the player's role-group mean with 600 pseudo-minutes. Nothing here changes team totals: tackles / interceptions /
offsides are drawn per player from these rates after the match, fouls and saves are tagged on events that already
happen in the engine.

  python sc_props.py targets      real per-team-match league numbers (this season) + goal-type shares (two seasons)
  python sc_props.py show NAME    a player's per-90 prop rates
"""
import json, math, sys
from collections import defaultdict
from functools import lru_cache
import sc_common as C

K_MIN = 600.0
RATE_KEYS = {"tkl": "totalTackles", "int": "interceptions", "fc": "foulsCommitted", "fd": "foulsSuffered", "off": "offsides",
             "sh": "totalShots"}
POS_GROUP = {"G": "GK", "D": "D", "M": "M", "F": "F"}
# engine-side calibration (sim per-team-match / real), refit by fit_cal() against targets(); 1.0 = raw rates
CAL_FILE = C.CONFIG / "props_cal.json" if hasattr(C, "CONFIG") else None


def _cfg_dir():
    return getattr(C, "CONFIG", None) or (C.DATA.parent / "config")


@lru_cache(maxsize=1)
def cal():
    p = _cfg_dir() / "props_cal.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:                                   # noqa: BLE001
        return {}


def cal_mult(league, key):
    return float(((cal().get("leagues") or {}).get(league) or {}).get(key, 1.0))


@lru_cache(maxsize=1)
def _rates():
    """norm name -> {tkl, int, fc, fd, off, sh (per 90), min, grp}; group means for shrinkage."""
    import os, sc_roles as R
    if os.environ.get("PROPS_PRIOR_ONLY"):          # backtests: last season only (no peek at this season's totals)
        import sc_squad as Q
        st_all = defaultdict(lambda: defaultdict(float))
        for lg in C.LEAGUE_ORDER:
            ss = Q.seasons(lg)
            for s_ in ss[:-1][-1:]:
                pl = (C.read_json(R.stats_file(lg, s_), {}) or {}).get("players") or {}
                for pid, row in pl.items():
                    if row.get("_err"):
                        continue
                    o = st_all[pid]
                    for k, v in row.items():
                        if not k.startswith("_") and k != "name":
                            o[k] += float(v or 0.0)
                    o["_name"] = row.get("name")
    else:
        st_all = R._agg_stats()
    raw, grp_sum = {}, defaultdict(lambda: defaultdict(float))
    try:
        roles = R.data()
    except Exception:                                   # noqa: BLE001
        roles = {}
    for pid, st in st_all.items():
        m = float(st.get("minutes") or 0.0)
        if m < 1:
            continue
        g = (roles.get(pid) or {}).get("group")
        g = {"GK": "GK", "CB": "D", "FB": "D", "DM": "M", "CM": "M", "AM": "M", "W": "F", "ST": "F"}.get(g) or \
            ("GK" if st.get("saves", 0) > 0 and st.get("totalShots", 0) == 0 else "M")
        raw[pid] = (st, m, g)
        if m >= 450:
            for k, src in RATE_KEYS.items():
                grp_sum[g][k] += float(st.get(src) or 0.0)
            grp_sum[g]["_m"] += m
    mean = {g: {k: 90.0 * v[k] / v["_m"] for k in RATE_KEYS} for g, v in grp_sum.items() if v["_m"] > 0}
    out = {}
    for pid, (st, m, g) in raw.items():
        mu = mean.get(g) or mean.get("M") or {k: 1.0 for k in RATE_KEYS}
        r = {k: 90.0 * (float(st.get(src) or 0.0) + mu[k] * K_MIN / 90.0) / (m + K_MIN) for k, src in RATE_KEYS.items()}
        r.update(min=round(m), grp=g)
        out[C.norm(st.get("_name") or "")] = r
    return out, mean


def rates(name, pos=None):
    out, mean = _rates()
    r = out.get(C.norm(name or ""))
    if r:
        return r
    g = POS_GROUP.get(pos or "M", "M")
    mu = dict(mean.get(g) or mean.get("M") or {})
    mu.update(min=0, grp=g)
    return mu


# ── real targets ───────────────────────────────────────────────────────────────────────
def targets():
    """Per team-match (this season) + goal-type shares (two seasons) from ESPN."""
    import sc_squad as Q
    out = {}
    for lg in C.LEAGUE_ORDER:
        ss = Q.seasons(lg)
        cur = ss[-1]
        # season stats: team-match totals from player sums (each match has 2 teams)
        pl = (C.read_json(C.SHARED / f"pstats_{lg}_{cur}.json", {}) or {}).get("players") or {}
        tot = defaultdict(float)
        for row in pl.values():
            if row.get("_err"):
                continue
            for k, src in RATE_KEYS.items():
                tot[k] += float(row.get(src) or 0.0)
            tot["min"] += float(row.get("minutes") or 0.0)
        team_matches = tot["min"] / 990.0 if tot["min"] else 0     # 11 x 90 per team-match
        t = {k: round(tot[k] / team_matches, 3) for k in RATE_KEYS} if team_matches else {}
        # commentary: goal types, saves, first goal, half-time
        g = defaultdict(float); n = 0; sv = 0.0; sot = 0.0; ht = defaultdict(float); fg = []
        for s in ss[-2:]:
            for rec in Q.load_summaries(lg, s).values():
                n += 1
                gl = []
                for e in rec.get("ev") or []:
                    if e.get("k") == "shot":
                        if e.get("res") in ("goal", "saved"):
                            sot += s == cur
                        if e.get("res") == "goal":
                            g["all"] += 1; g["out"] += e.get("loc") == "out"; g["head"] += e.get("body") == "H"
                            g["pen"] += e.get("sit") == "pen"; g["set"] += e.get("sit") in ("corner", "set", "dfk")
                            try:
                                gl.append(float(str(e.get("min")).split("+")[0]))
                            except ValueError:
                                pass
                if gl:
                    fg.append(min(gl))
                for side in ("home", "away"):
                    for p in (rec.get(side) or {}).get("players") or []:
                        sv += (p.get("saves") or 0) if s == cur else 0
        n_cur = len(Q.load_summaries(lg, cur)) or 1
        out[lg] = {"team_match": t, "saves_pm": round(sv / n_cur, 3), "sot_pm": round(sot / n_cur, 3),
                   "goal_share": {k: round(g[k] / g["all"], 4) for k in ("out", "head", "pen", "set")} if g["all"] else {},
                   "first_goal_mean": round(sum(fg) / len(fg), 1) if fg else None, "no_goal_share": round(1 - len(fg) / n, 3) if n else None,
                   "matches": n}
    return out


# ── prop builder ───────────────────────────────────────────────────────────────────────
def _ge(counts, n, k):
    return sum(c for v, c in counts.items() if v >= k) / n


def ladder(counts, n, kmax=None, step=1):
    """{'k+': P(X >= k)} for k = step..kmax plus the fair line (the x.5 closest to 50/50) with over/under probabilities
    and fair odds. step 5 for booking points (10 / 25 per card)."""
    if not counts:
        return {}
    top = max(counts)
    kmax = kmax or max(1, min(top, 12))
    ks = list(range(step, kmax + 1, step))
    lad = {f"{k}+": round(_ge(counts, n, k), 4) for k in ks}
    cand = list(range(step, max(step, top + step) + 1, step))
    best = min(cand, key=lambda k: abs(_ge(counts, n, k) - 0.5))
    po = _ge(counts, n, best)
    mean = sum(v * c for v, c in counts.items()) / n
    return {"mean": round(mean, 3), "ladder": lad, "line": best - 0.5, "over": round(po, 4), "under": round(1 - po, 4),
            "fair_over": round(1 / po, 2) if po > 0 else None, "fair_under": round(1 / (1 - po), 2) if po < 1 else None}


def yes(p):
    p = max(0.0, min(1.0, p))
    return {"p": round(p, 4), "fair": round(1 / p, 2) if p > 0 else None}


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["targets"]:
        print(json.dumps(targets(), indent=1))
    elif a[:1] == ["show"]:
        print(json.dumps(rates(" ".join(a[1:])), indent=1))
    else:
        print(__doc__)
