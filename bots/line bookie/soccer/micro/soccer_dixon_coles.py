"""Time-decayed Dixon-Coles benchmark from local completed fixtures.

Fits a single goals model (not three thin variants). Local shared match files
have regulation goals, shots, and sot, but no measured xG; the target is
explicitly goals_not_xg. Predictions are a labeled benchmark and are not
ensembled into the match engine unless independent held-out evidence is
supplied and actually justifies it.

Scope: one domestic league per fit, matches with date strictly before as_of.
"""
import json
import math
from datetime import datetime, timezone
from pathlib import Path

XI = 0.005  # time-decay: half-life ln(2)/0.005 ≈ 138.6 days
MAX_GOALS = 10
RHO_BOUNDS = (-0.2, 0.2)
PROMOTED_K = 8
MIN_TRAIN = 40
DEFAULT_SHARED = Path(__file__).resolve().parents[2] / "soccer" / "data" / "_shared"


def parse_dt(value):
    if value in (None, "", "unknown"):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    text = text.replace(" ET", "").strip()
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        try:
            dt = datetime.strptime(text[:10], "%Y-%m-%d")
        except ValueError:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def parse_day(value):
    dt = parse_dt(value)
    return dt.date() if dt else None


def describe_cutoff_et(value):
    """Label a cutoff in America/New_York without inventing the weekday."""
    dt = parse_dt(value)
    if dt is None:
        return None
    utc = dt.astimezone(timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        et = utc.astimezone(ZoneInfo("America/New_York"))
    except Exception:
        et = utc
    return {
        "utc": utc.isoformat(),
        "et": et.isoformat(),
        "weekday_et": et.strftime("%A"),
        "label_et": et.strftime("%A, %b %d, %Y, %-I:%M %p ET") if False else et.strftime("%A, %b %d, %Y, %I:%M %p ET").replace(" 0", " "),
    }


def _horizon(rows):
    if not rows:
        return {"n": 0, "first": None, "last": None}
    dates = sorted(r["date"] for r in rows if r.get("date") is not None)
    if not dates:
        return {"n": 0, "first": None, "last": None}
    return {"n": len(dates), "first": dates[0].isoformat(), "last": dates[-1].isoformat()}


def _lfact(n):
    return math.lgamma(n + 1)


def poisson_logpmf(k, lam):
    if lam <= 0:
        return -1e12 if k else 0.0
    return -lam + k * math.log(lam) - _lfact(k)


def tau(hg, ag, lam, mu, rho):
    """Dixon-Coles low-score correction. Neutral (1) outside 0-0/1-0/0-1/1-1."""
    if hg == 0 and ag == 0:
        return 1.0 - lam * mu * rho
    if hg == 0 and ag == 1:
        return 1.0 + lam * rho
    if hg == 1 and ag == 0:
        return 1.0 + mu * rho
    if hg == 1 and ag == 1:
        return 1.0 - rho
    return 1.0


def match_files(league, shared=None):
    shared = Path(shared or DEFAULT_SHARED)
    return sorted(shared.glob(f"matches_{league}_*.json"))


def load_completed(league, shared=None, as_of=None):
    cutoff = parse_dt(as_of)
    rows = []
    leaked = 0
    files = []
    for path in match_files(league, shared):
        files.append(path.name)
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for m in doc.get("matches") or []:
            if not m.get("completed"):
                continue
            home, away = m.get("home") or {}, m.get("away") or {}
            try:
                hg = int(home.get("goals"))
                ag = int(away.get("goals"))
            except (TypeError, ValueError):
                continue
            when = parse_dt(m.get("date"))
            if when is None:
                continue
            if cutoff is not None and when >= cutoff:
                leaked += 1
                continue
            rows.append({
                "id": m.get("id"),
                "date": when,
                "home": home.get("abbr") or home.get("name"),
                "away": away.get("abbr") or away.get("name"),
                "home_name": home.get("name"),
                "away_name": away.get("name"),
                "home_id": str(home.get("id") or ""),
                "away_id": str(away.get("id") or ""),
                "hg": hg,
                "ag": ag,
                "home_shots": home.get("shots"),
                "away_shots": away.get("shots"),
                "home_sot": home.get("sot"),
                "away_sot": away.get("sot"),
                "measured_xg": False,
            })
    return rows, leaked, files


def _weight(match, as_of, xi=XI):
    end = parse_dt(as_of) or max((m["date"] for m in [match]), default=match["date"])
    days = max(0.0, (end - match["date"]).total_seconds() / 86400.0)
    return math.exp(-xi * days)


def _aliases(match):
    keys = []
    for side in ("home", "away"):
        keys.append(match[side])
        name = match.get(f"{side}_name")
        if name:
            keys.append(name)
        tid = match.get(f"{side}_id")
        if tid:
            keys.append(tid)
    return keys


def fit(league, as_of, shared=None, xi=XI, max_sweeps=25):
    """Fit time-decayed Dixon-Coles on completed goals before as_of."""
    rows, leaked, files = load_completed(league, shared=shared, as_of=as_of)
    if len(rows) < MIN_TRAIN:
        return {
            "status": "insufficient_data",
            "league": league,
            "as_of": str(as_of) if as_of is not None else None,
            "n_train": len(rows),
            "leaked_excluded": leaked,
            "files": files,
            "target": "goals_not_xg",
            "measured_xg": False,
            "reason": f"need at least {MIN_TRAIN} completed pre-cutoff fixtures",
        }
    teams = sorted({r["home"] for r in rows} | {r["away"] for r in rows})
    alias = {}
    for r in rows:
        for side, key in (("home", r["home"]), ("away", r["away"])):
            alias[key] = key
            if r.get(f"{side}_name"):
                alias[r[f"{side}_name"]] = key
            if r.get(f"{side}_id"):
                alias[str(r[f"{side}_id"])] = key
    scored = {t: 0.0 for t in teams}
    conceded = {t: 0.0 for t in teams}
    n_team = {t: 0.0 for t in teams}
    w_home = w_away = 0.0
    hg_w = ag_w = 0.0
    for r in rows:
        w = _weight(r, as_of, xi)
        scored[r["home"]] += w * r["hg"]
        conceded[r["home"]] += w * r["ag"]
        scored[r["away"]] += w * r["ag"]
        conceded[r["away"]] += w * r["hg"]
        n_team[r["home"]] += w
        n_team[r["away"]] += w
        w_home += w
        w_away += w
        hg_w += w * r["hg"]
        ag_w += w * r["ag"]
    league_avg = (hg_w + ag_w) / max(2.0 * ((w_home + w_away) / 2.0), 1e-9)
    league_avg = max(league_avg, 0.2)
    att = {}
    deff = {}
    for t in teams:
        sr = scored[t] / max(n_team[t], 1e-9)
        cr = conceded[t] / max(n_team[t], 1e-9)
        raw_att = math.log(max(0.25, sr) / league_avg)
        raw_def = math.log(max(0.25, cr) / league_avg)
        shrink = n_team[t] / (n_team[t] + PROMOTED_K)
        att[t] = shrink * raw_att
        deff[t] = shrink * raw_def
    home_adv = math.log(max(0.25, hg_w / max(w_home, 1e-9)) / max(0.25, ag_w / max(w_away, 1e-9)))
    rho = -0.04

    def recenter():
        ma = sum(att.values()) / len(teams)
        md = sum(deff.values()) / len(teams)
        for t in teams:
            att[t] -= ma
            deff[t] -= md

    def lambdas(r):
        lam = math.exp(att[r["home"]] + deff[r["away"]] + home_adv)
        mu = math.exp(att[r["away"]] + deff[r["home"]])
        return max(0.05, min(8.0, lam)), max(0.05, min(8.0, mu))

    def loglik():
        total = 0.0
        for r in rows:
            w = _weight(r, as_of, xi)
            lam, mu = lambdas(r)
            t = tau(r["hg"], r["ag"], lam, mu, rho)
            if t <= 1e-12:
                return -1e15
            total += w * (math.log(t) + poisson_logpmf(r["hg"], lam) + poisson_logpmf(r["ag"], mu))
        return total

    recenter()
    last = loglik()
    for _ in range(max_sweeps):
        # Independent-Poisson IPF updates, then a 1-D rho search.
        for t in teams:
            num = den = 0.0
            for r in rows:
                w = _weight(r, as_of, xi)
                if r["home"] == t:
                    num += w * r["hg"]
                    den += w * math.exp(deff[r["away"]] + home_adv)
                if r["away"] == t:
                    num += w * r["ag"]
                    den += w * math.exp(deff[r["home"]])
            if den > 0 and num > 0:
                raw = math.log(num / den)
                shrink = n_team[t] / (n_team[t] + PROMOTED_K)
                att[t] = shrink * raw
        for t in teams:
            num = den = 0.0
            for r in rows:
                w = _weight(r, as_of, xi)
                if r["away"] == t:
                    num += w * r["hg"]
                    den += w * math.exp(att[r["home"]] + home_adv)
                if r["home"] == t:
                    num += w * r["ag"]
                    den += w * math.exp(att[r["away"]])
            if den > 0 and num > 0:
                raw = math.log(num / den)
                shrink = n_team[t] / (n_team[t] + PROMOTED_K)
                deff[t] = shrink * raw
        recenter()
        h_num = h_den = 0.0
        for r in rows:
            w = _weight(r, as_of, xi)
            h_num += w * r["hg"]
            h_den += w * math.exp(att[r["home"]] + deff[r["away"]])
        if h_den > 0 and h_num > 0:
            home_adv = math.log(h_num / h_den)
        now = loglik()
        if now - last < 1e-4:
            last = now
            break
        last = now
    best_rho, best_ll = rho, last
    for cand in (x / 100.0 for x in range(int(RHO_BOUNDS[0] * 100), int(RHO_BOUNDS[1] * 100) + 1)):
        rho = cand
        ll = loglik()
        if ll > best_ll:
            best_ll, best_rho = ll, cand
    rho = best_rho
    last = best_ll

    promoted = [t for t in teams if n_team[t] < PROMOTED_K]
    return {
        "status": "ok",
        "league": league,
        "as_of": parse_dt(as_of).isoformat() if parse_dt(as_of) else None,
        "n_train": len(rows),
        "leaked_excluded": leaked,
        "files": files,
        "teams": teams,
        "alias": alias,
        "att": {k: round(v, 6) for k, v in att.items()},
        "def": {k: round(v, 6) for k, v in deff.items()},
        "home_adv": round(home_adv, 6),
        "rho": round(rho, 6),
        "xi": xi,
        "half_life_days": round(math.log(2) / xi, 1) if xi else None,
        "loglik": round(last, 3),
        "target": "goals_not_xg",
        "measured_xg": False,
        "promoted_or_sparse": promoted,
        "n_team_weight": {k: round(v, 3) for k, v in n_team.items()},
        "scope": f"{league} domestic completed fixtures in {', '.join(files)} with date < as_of",
        "schema": "dixon_coles_goals_timedecay_v1",
    }


_FIT_CACHE = {}


def fit_cached(league, as_of, shared=None, xi=XI):
    key = (league, str(parse_day(as_of)), str(shared or DEFAULT_SHARED), xi)
    if key not in _FIT_CACHE:
        _FIT_CACHE[key] = fit(league, as_of, shared=shared, xi=xi)
    return _FIT_CACHE[key]


def score_matrix(lam, mu, rho, max_goals=MAX_GOALS):
    """Nonnegative probabilities, DC-corrected, renormalized, leftover tail on the rim."""
    grid = []
    total = 0.0
    for i in range(max_goals + 1):
        row = []
        for j in range(max_goals + 1):
            p = math.exp(poisson_logpmf(i, lam) + poisson_logpmf(j, mu)) * tau(i, j, lam, mu, rho)
            p = max(0.0, p)
            row.append(p)
            total += p
        grid.append(row)
    if total <= 0:
        raise ValueError("degenerate_score_matrix")
    grid = [[p / total for p in row] for row in grid]
    return grid


def summarize_matrix(grid):
    p_home = p_draw = p_away = 0.0
    eh = ea = 0.0
    tail = 0.0
    n = len(grid) - 1
    for i, row in enumerate(grid):
        for j, p in enumerate(row):
            eh += i * p
            ea += j * p
            if i > j:
                p_home += p
            elif i == j:
                p_draw += p
            else:
                p_away += p
            if i == n or j == n:
                tail += p
    s = p_home + p_draw + p_away
    return {
        "p_home": p_home / s,
        "p_draw": p_draw / s,
        "p_away": p_away / s,
        "lambda_home": eh,
        "lambda_away": ea,
        "tail_mass_at_cap": tail,
        "sum": s,
    }


def resolve_team(model, name):
    if not model or model.get("status") != "ok":
        return None
    if name in (model.get("att") or {}):
        return name
    return (model.get("alias") or {}).get(name)


def predict_pair(model, home, away):
    if not model or model.get("status") != "ok":
        return {"status": (model or {}).get("status") or "unavailable", "reason": (model or {}).get("reason")}
    h = resolve_team(model, home)
    a = resolve_team(model, away)
    missing = [x for x, y in ((home, h), (away, a)) if y is None]
    att = model["att"]
    deff = model["def"]
    notes = []
    if h is None:
        h_att = h_def = 0.0
        notes.append(f"home_{home}_shrunk_to_league_mean")
    else:
        h_att, h_def = att[h], deff[h]
        if h in (model.get("promoted_or_sparse") or []):
            notes.append(f"home_{h}_promoted_shrinkage")
    if a is None:
        a_att = a_def = 0.0
        notes.append(f"away_{away}_shrunk_to_league_mean")
    else:
        a_att, a_def = att[a], deff[a]
        if a in (model.get("promoted_or_sparse") or []):
            notes.append(f"away_{a}_promoted_shrinkage")
    lam = math.exp(h_att + a_def + model["home_adv"])
    mu = math.exp(a_att + h_def)
    lam = max(0.05, min(8.0, lam))
    mu = max(0.05, min(8.0, mu))
    grid = score_matrix(lam, mu, model["rho"])
    summ = summarize_matrix(grid)
    return {
        "status": "ok",
        "kind": "dixon_coles_goals_timedecay",
        "target": "goals_not_xg",
        "measured_xg": False,
        "home": home,
        "away": away,
        "resolved_home": h,
        "resolved_away": a,
        "lambda_home": round(lam, 4),
        "lambda_away": round(mu, 4),
        "p_home": round(summ["p_home"], 6),
        "p_draw": round(summ["p_draw"], 6),
        "p_away": round(summ["p_away"], 6),
        "rho": model["rho"],
        "as_of": model.get("as_of"),
        "n_train": model.get("n_train"),
        "scope": model.get("scope"),
        "notes": notes,
        "unseen_teams": missing,
        "tail_mass_at_cap": round(summ["tail_mass_at_cap"], 6),
        "ensembled": False,
    }


def predict(league, home, away, as_of, shared=None):
    model = fit_cached(league, as_of, shared=shared)
    out = predict_pair(model, home, away)
    out["league"] = league
    out["files"] = model.get("files")
    out["leaked_excluded"] = model.get("leaked_excluded")
    return out


def predict_from_prep(prep, shared=None):
    if not prep:
        return {"status": "unavailable", "reason": "no_prep"}
    home = (prep.get("home") or {})
    away = (prep.get("away") or {})
    return predict(
        prep.get("league"),
        home.get("abbr") or home.get("name"),
        away.get("abbr") or away.get("name"),
        prep.get("when"),
        shared=shared,
    )


def evaluate_heldout(league, train_as_of, shared=None, end_as_of=None):
    """Temporal holdout: fit before train_as_of, score completed matches in [train_as_of, end_as_of)."""
    model = fit(league, train_as_of, shared=shared)
    rows, leaked, files = load_completed(league, shared=shared, as_of=end_as_of)
    start = parse_dt(train_as_of)
    held = [r for r in rows if start is None or r["date"] >= start]
    if model.get("status") != "ok":
        return {"status": model.get("status"), "reason": model.get("reason"), "n_heldout": len(held)}
    train_rows, _, _ = load_completed(league, shared=shared, as_of=train_as_of)
    if not held:
        return {
            "status": "insufficient_heldout",
            "n_heldout": 0,
            "model_n_train": model["n_train"],
            "data_horizon": {
                "train": _horizon(train_rows),
                "heldout": _horizon(held),
                "train_cutoff": describe_cutoff_et(train_as_of),
                "holdout_end": describe_cutoff_et(end_as_of),
            },
        }
    ll = 0.0
    brier = 0.0
    mae = 0.0
    rps = 0.0
    for r in held:
        pred = predict_pair(model, r["home"], r["away"])
        outcome = "home" if r["hg"] > r["ag"] else "away" if r["ag"] > r["hg"] else "draw"
        probs = {k: pred[f"p_{k}"] for k in ("home", "draw", "away")}
        ll += math.log(max(probs[outcome], 1e-12))
        brier += sum((probs[k] - (1.0 if k == outcome else 0.0)) ** 2 for k in ("home", "draw", "away"))
        mae += abs(pred["lambda_home"] - r["hg"]) + abs(pred["lambda_away"] - r["ag"])
        # Ranked probability score on (home, draw, away) order H/D/A
        obs = [1.0 if outcome == k else 0.0 for k in ("home", "draw", "away")]
        pc = pd = 0.0
        acc = 0.0
        for i, k in enumerate(("home", "draw", "away")):
            pc += probs[k]
            pd += obs[i]
            acc += (pc - pd) ** 2
        rps += acc
    n = len(held)
    return {
        "status": "ok",
        "league": league,
        "train_as_of": str(train_as_of),
        "end_as_of": str(end_as_of) if end_as_of else None,
        "n_train": model["n_train"],
        "n_heldout": n,
        "leaked_after_end": leaked,
        "logloss": round(-ll / n, 6),
        "brier_three_way": round(brier / n, 6),
        "mae_goals_per_team": round(mae / (2 * n), 6),
        "rps": round(rps / n, 6),
        "target": "goals_not_xg",
        "measured_xg": False,
        "scope": model.get("scope"),
        "files": files,
        "no_future_leakage": True,
        "claim": None,
        "ensembled": False,
        "data_horizon": {
            "train": _horizon(train_rows),
            "heldout": _horizon(held),
            "train_cutoff": describe_cutoff_et(train_as_of),
            "holdout_end": describe_cutoff_et(end_as_of),
        },
    }


def maybe_ensemble(sim_probs, bench, heldout=None):
    """Refuse to blend unless held-out evidence shows the bench improves the sim."""
    if not heldout or heldout.get("status") != "ok":
        return {
            "ensembled": False,
            "reason": "no_heldout_evidence_of_improvement",
            "sim_probs": sim_probs,
            "benchmark": bench,
        }
    # A caller may pass heldout comparison {sim_brier, bench_brier}. Require bench strictly better.
    if heldout.get("bench_brier") is None or heldout.get("sim_brier") is None:
        return {"ensembled": False, "reason": "heldout_lacks_paired_sim_vs_bench_brier"}
    if heldout["bench_brier"] >= heldout["sim_brier"]:
        return {"ensembled": False, "reason": "benchmark_not_better_than_sim_on_heldout"}
    return {
        "ensembled": False,
        "reason": "improvement_exists_but_automatic_blend_is_disabled_until_a_predeclared_protocol",
        "note": "Do not silently rewrite engine probabilities.",
    }
