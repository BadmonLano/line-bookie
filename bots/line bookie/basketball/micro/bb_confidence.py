r"""bb_confidence.py - per-game CONFIDENCE score for basketball packets (2026-10-30).

score 0-100 = weighted mean of components (each 0-1):
  injury_news  rotation minutes that are uncertain (questionable/doubtful/day-to-day), unverified/withheld news
  h2h_sample   effective number of recency-weighted head-to-head meetings (bb_h2h)
  agreement    coached MC vs raw sim (win prob + margin): coaches and sim pointing the same way
  variance     sim clarity: |margin mean| / margin sd (a coin-flip game scores low)
  minutes      sim minutes vs last-5 clean minutes for the top rotation (recent_form.min_gap_clean)
  market       sim_bias flags vs the market (a flagged total/margin lowers confidence)
fade flag      score below the DYNAMIC cut: 25th percentile of logged scores once 20+ exist (floor 35), else 45.
Adaptive       grade() reads basketball autopsies, logs hit/miss per game, then (15+ graded) nudges each
               component weight inside weight_bounds by how well it separated hits from misses, and moves
               the H2H decay toward the value whose weighted margin best predicted the graded margins.
Log            basketball\logs\bb_confidence.jsonl (one row per packet build) -> autopsy grades confidence vs results.
Config         config\bb_coach.json confidence / h2h. Adapted values in state\bb_coach_adapt.json. Never raises."""
import json
import os
import statistics
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
LB = HERE.parents[1]
CFG = LB / "config" / "bb_coach.json"
ADAPT = LB / "state" / "bb_coach_adapt.json"
LOG = BASE / "logs" / "bb_confidence.jsonl"
GRADED = BASE / "logs" / "bb_confidence_graded.jsonl"
AUTOPSY = BASE / "logs" / "autopsy" / "games"
COMPS = ("injury_news", "h2h_sample", "agreement", "variance", "minutes", "market")


def _j(p, d):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return d


def cfg():
    c = (_j(CFG, {}) or {}).get("confidence") or {}
    ad = _j(ADAPT, {}) or {}
    w = dict(c.get("weights") or {k: 1.0 for k in COMPS})
    lo, hi = c.get("weight_bounds") or [0.5, 1.5]
    for k, m in (ad.get("conf_weight_mult") or {}).items():
        if k in w:
            w[k] = round(w[k] * min(hi, max(lo, float(m))), 3)
    c["weights_live"] = w
    return c


def _m(x):
    return x.get("mean") if isinstance(x, dict) else x


def _sd(x):
    return x.get("std") if isinstance(x, dict) else None


def _clip(x):
    return max(0.0, min(1.0, float(x)))


def components(pkg):
    out, why = {}, {}
    # injury / news certainty
    unc, tot = 0.0, 0.0
    tags = (pkg.get("bb_hard_filter") or {}).get("bet_tags") or {}
    dtd = {n for s in ("home", "away") for n in ((pkg.get("day_to_day_still_playing") or {}).get(s) or [])}
    for s in ("home", "away"):
        for r in pkg.get(f"box_{s}") or []:
            if not isinstance(r, dict):
                continue
            mn = float(r.get("min") or 0); tot += mn
            if r.get("name") in dtd:
                unc += mn
    skips = sum(1 for s in tags.values() for t in s if t.get("tag") in ("skip", "lean_pass"))
    nn = pkg.get("narrative_news") or {}
    unv = int(nn.get("unverified_count") or 0) if isinstance(nn, dict) else 0
    share = unc / tot if tot else 0.0
    out["injury_news"] = _clip(1 - 2.5 * share - 0.08 * skips - 0.03 * min(unv, 5))
    why["injury_news"] = f"uncertain min share {share:.2f}, unknown/long-injury tags {skips}, unverified news {unv}"
    # h2h sample
    h = (pkg.get("bb_h2h") or {}).get("home_pov") or {}
    ne = float(h.get("n_eff") or 0)
    out["h2h_sample"] = _clip(0.3 + 0.7 * ne / (ne + 2.0)) if ne else 0.3
    why["h2h_sample"] = f"n={h.get('n', 0)} n_eff={ne}"
    # sim vs coach agreement
    exp = pkg.get("expectation") or {}
    mc = pkg.get("coached_mc") or {}
    swp, cwp = exp.get("win_prob_home", pkg.get("win_prob_home")), mc.get("win_prob_home")
    sm = _m(exp.get("margin_home_minus_away") or pkg.get("margin_home_minus_away"))
    cm = _m(mc.get("margin_home_minus_away"))
    if swp is not None and cwp is not None:
        dwp = abs(cwp - swp); dm = abs((cm or 0) - (sm or 0)) if cm is not None and sm is not None else 0
        flip = (sm is not None and cm is not None and sm * cm < 0 and abs(sm) > 1 and abs(cm) > 1)
        out["agreement"] = _clip(1 - dwp / 0.15 * 0.6 - dm / 8 * 0.4 - (0.3 if flip else 0))
        why["agreement"] = f"wp delta {dwp:.3f}, margin delta {dm:.1f}" + (", sides flip" if flip else "")
    else:
        out["agreement"] = 0.5; why["agreement"] = "no coached MC yet (neutral 0.5)"
    # variance / clarity
    sd = _sd(exp.get("margin_home_minus_away") or pkg.get("margin_home_minus_away")) or 13.0
    z = abs(sm or 0) / sd if sd else 0
    out["variance"] = _clip(z / 0.6)
    why["variance"] = f"|margin| {abs(sm or 0):.1f} / sd {sd:.1f} = z {z:.2f}"
    # minutes certainty
    gaps = []
    for s in ("home", "away"):
        for r in sorted([x for x in (pkg.get("recent_form") or {}).get(s) or [] if isinstance(x, dict)],
                        key=lambda r: -(r.get("sim_min") or 0))[:7]:
            g = r.get("min_gap_clean")
            if isinstance(g, (int, float)):
                gaps.append(abs(g))
    ag = statistics.mean(gaps) if gaps else None
    out["minutes"] = _clip(1 - ag / 8) if ag is not None else 0.6
    why["minutes"] = f"avg |sim - last5 clean| {ag:.1f} min" if ag is not None else "no recent logs (0.6)"
    # market
    fl = len((pkg.get("sim_bias") or {}).get("flags") or [])
    out["market"] = _clip(1 - 0.35 * fl)
    why["market"] = f"{fl} sim-vs-market flag(s)"
    return out, why


def fade_cut(c=None):
    c = c or cfg()
    rows = [r for r in _rows(LOG) if isinstance(r.get("score"), (int, float))]
    if len(rows) >= int(c.get("min_logged_for_pctile", 20)):
        xs = sorted(r["score"] for r in rows[-200:])
        q = xs[int(len(xs) * float(c.get("fade_pctile", 0.25)))]
        return round(max(float(c.get("fade_floor", 35)), q), 1), f"dynamic p{int(100 * float(c.get('fade_pctile', .25)))} of {len(xs)}"
    return float(c.get("fade_below_default", 45)), "default (too few logged games)"


def score(pkg, log=True):
    c = cfg()
    comp, why = components(pkg)
    w = c["weights_live"]
    s = round(100 * sum(comp[k] * w.get(k, 1) for k in comp) / sum(w.get(k, 1) for k in comp), 1)
    cut, how = fade_cut(c)
    exp = pkg.get("expectation") or {}
    sm = _m(exp.get("margin_home_minus_away") or pkg.get("margin_home_minus_away"))
    cm = _m((pkg.get("coached_mc") or {}).get("margin_home_minus_away"))
    lean = sm if sm is not None else cm                     # scoreboard: sim beats coach on spreads -> sim side
    blk = {"score": s, "fade": s < cut, "fade_cut": cut, "fade_cut_basis": how,
           "lean_home_margin": round(lean, 1) if lean is not None else None,
           "pick": None if lean is None else ("home" if lean > 0 else "away"),
           "components": {k: round(v, 3) for k, v in comp.items()}, "why": why, "weights": w,
           "read": ("LOW confidence: fade or pass this game's sides/totals; props only with their own review" if s < cut
                    else "normal confidence: read the coach block, weight spreads/totals to the sim")}
    if log and not os.environ.get('BB_NO_CONFIDENCE_LOG'):
        try:
            LOG.parent.mkdir(parents=True, exist_ok=True)
            with LOG.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "event_id": pkg.get("event_id"),
                                    "date": pkg.get("date"), "home": pkg.get("home_abbr"), "away": pkg.get("away_abbr"),
                                    "score": s, "fade": blk["fade"], "cut": cut, "pick": blk["pick"],
                                    "lean_home_margin": blk["lean_home_margin"],
                                    "h2h_w_margin": ((pkg.get("bb_h2h") or {}).get("home_pov") or {}).get("w_margin"),
                                    "components": blk["components"]}) + "\n")
        except OSError:
            pass
    return blk


def _rows(p):
    out = []
    try:
        for ln in Path(p).read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(ln))
            except ValueError:
                pass
    except OSError:
        pass
    return out


def grade():
    """Night close: grade logged confidence vs autopsy results; adapt weights + H2H decay. Returns a short line."""
    logged = {}
    for r in _rows(LOG):
        if r.get("event_id"):
            logged[str(r["event_id"])] = r                       # latest build per game wins
    done = {str(r.get("event_id")) for r in _rows(GRADED)}
    new = 0
    for eid, r in logged.items():
        if eid in done:
            continue
        f = next(iter(AUTOPSY.glob(f"*_{eid}.json")), None) if AUTOPSY.exists() else None
        if not f:
            continue
        a = (_j(f, {}) or {}).get("actual") or {}
        if a.get("margin_home") is None:
            continue
        hit = None if r.get("pick") is None else ((a["margin_home"] > 0) == (r["pick"] == "home"))
        with GRADED.open("a", encoding="utf-8") as g:
            g.write(json.dumps(dict(r, actual_margin_home=a["margin_home"], hit=hit,
                                    graded_at=datetime.now().isoformat(timespec="seconds"))) + "\n")
        new += 1
    G = [r for r in _rows(GRADED) if r.get("hit") is not None]
    c = (_j(CFG, {}) or {})
    cc, hc = c.get("confidence") or {}, c.get("h2h") or {}
    ad = _j(ADAPT, {}) or {}
    msg = f"confidence graded +{new} (total {len(G)})"
    if len(G) >= int(cc.get("min_graded_to_adapt", 15)):
        lo, hi = cc.get("weight_bounds") or [0.5, 1.5]
        mult = dict(ad.get("conf_weight_mult") or {})
        for k in COMPS:
            hv = [r["components"].get(k) for r in G if r["hit"] and k in (r.get("components") or {})]
            mv = [r["components"].get(k) for r in G if not r["hit"] and k in (r.get("components") or {})]
            if len(hv) >= 5 and len(mv) >= 5:
                sep = statistics.mean(hv) - statistics.mean(mv)       # >0: component separates hits from misses
                mult[k] = round(min(hi, max(lo, float(mult.get(k, 1.0)) * (1 + max(-0.1, min(0.1, sep))))), 3)
        ad["conf_weight_mult"] = mult
        hi_hit = [r for r in G if r["score"] >= statistics.median(x["score"] for x in G)]
        msg += f", high-half hit {sum(r['hit'] for r in hi_hit)}/{len(hi_hit)}"
    H = [r for r in _rows(GRADED) if r.get("h2h_w_margin") is not None and r.get("actual_margin_home") is not None]
    if len(H) >= int(hc.get("min_graded_to_adapt", 10)):
        try:
            import bb_h2h as H2
            lo, hi = hc.get("decay_bounds") or [0.35, 0.85]
            best, err_best = None, None
            for k in [round(lo + 0.05 * i, 2) for i in range(int((hi - lo) / 0.05) + 1)]:
                errs = []
                for r in H[-60:]:
                    f = next(iter(AUTOPSY.glob(f"*_{r['event_id']}.json")), None)
                    rec = _j(f, {}) if f else {}
                    if not rec.get("home"):
                        continue
                    w = H2.weighted(rec["home"], rec.get("away_abbr"), rec.get("date"), decay=k)
                    if w["w_margin"] is not None:
                        errs.append(abs(w["w_margin"] - r["actual_margin_home"]))
                if errs and (err_best is None or statistics.mean(errs) < err_best):
                    best, err_best = k, statistics.mean(errs)
            if best is not None:
                old = float(ad.get("h2h_decay") or hc.get("decay", 0.6))
                ad["h2h_decay"] = round(old + 0.5 * (best - old), 3)       # half-step toward the best decay
                msg += f", h2h decay {old}->{ad['h2h_decay']}"
        except Exception as e:                                         # noqa: BLE001
            msg += f", h2h adapt error {type(e).__name__}"
    ad["updated_at"] = datetime.now().isoformat(timespec="seconds")
    try:
        ADAPT.parent.mkdir(parents=True, exist_ok=True)
        ADAPT.write_text(json.dumps(ad, indent=1), encoding="utf-8")
    except OSError:
        pass
    return msg


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "grade":
        print(grade())
    else:
        print(__doc__)
