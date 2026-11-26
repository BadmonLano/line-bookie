# -*- coding: utf-8 -*-
r"""
sc_autopsy.py - real results vs logged soccer runs (2026-10-17). Report + recommend only.

For every sim / coached / shadow run in logs\sim_log.jsonl whose match has finished, pulls the
ESPN final (summary) and scores: 3-way Brier, goals error, total goals, shots, xG vs goals.
  logs\autopsy\games\<date>_<HOME>-v-<AWAY>.json    per match
  logs\autopsy\games_index.json                     compact list (tune backtest input)
  logs\autopsy\report.json + report.md               per league: n, Brier, goal/home/draw bias,
                                                     coached vs uncoached, Grok vs Gork record
Coach memory (sc_memory) is updated for coached runs. When a league has >= MIN_GAMES matches
and a clear bias, one small knob proposal is routed via sc_tune.route (never applied here).
2026-10-31 owner: goal_scale is refit nightly and applied via sc_tune.apply guards (refit_goal_scale).
"""
import os
import sys
from collections import defaultdict
from datetime import timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C
import sc_data as D
import sc_engine as E
import sc_memory as MEM

AUT = C.LOGS / "autopsy"
MIN_GAMES = 10


# W/D/L pick (2026-10-25): sim never picked draws. Draw when it is the top outcome, or when home/away are
# within DRAW_MARGIN and p_draw >= DRAW_MIN. Backtest on 100 graded matches (Oct 18-24): 52 -> 54 hits.
# Env: SC_DRAW_PICK=0 turns it off; SC_DRAW_MARGIN (0.10), SC_DRAW_MIN (0.27).
def _env_f(k, d):
    try:
        return float(os.environ.get(k, d))
    except ValueError:
        return d


def wdl_pick(ph, pd, pa):
    """'home' / 'draw' / 'away'."""
    if os.environ.get("SC_DRAW_PICK", "1").strip().lower() not in ("0", "false", "off", "no"):
        if pd >= max(ph, pa) or (abs(ph - pa) <= _env_f("SC_DRAW_MARGIN", 0.10) and pd >= _env_f("SC_DRAW_MIN", 0.27)):
            return "draw"
    return "home" if ph >= pa else "away"


def _result(hg, ag):
    return "home" if hg > ag else "draw" if hg == ag else "away"


def _brier(ph, pd, pa, hg, ag):
    o = (1, 0, 0) if hg > ag else (0, 1, 0) if hg == ag else (0, 0, 1)
    return sum((a - b) ** 2 for a, b in zip((ph, pd, pa), o))


def _rps(ph, pd, pa, hg, ag):
    """Ranked probability score for the ordered 3-way outcome (home, draw, away); lower is better."""
    o = (1, 0, 0) if hg > ag else (0, 1, 0) if hg == ag else (0, 0, 1)
    c1, c2 = ph - o[0], (ph + pd) - (o[0] + o[1])
    return (c1 ** 2 + c2 ** 2) / 2.0


def _logloss(ph, pd, pa, hg, ag):
    import math
    p = ph if hg > ag else pd if hg == ag else pa
    return -math.log(max(1e-4, p))


def _actual_xg(row):
    """Understat xG for the finished match (Europe only), or None."""
    try:
        import sc_model as M
        us = C.LEAGUES[row["league"]]["us"]
        if not us:
            return None
        cur = M.season_pair(row["league"])[1]
        d = C.read_json(D.us_file(us, int(cur[:4])), {}) or {}
        hn, an = row.get("home_name") or row.get("home"), row.get("away_name") or row.get("away")
        for x in d.get("dates") or []:
            if x.get("done") and str(x.get("dt") or "")[:10] in (row["date"],):
                titles = [x["h"], x["a"]]
                if M.match_team(str(hn).replace("_", " "), titles) == x["h"] and M.match_team(str(an).replace("_", " "), titles) == x["a"]:
                    return float(x["hxg"]), float(x["axg"])
    except Exception:                               # noqa: BLE001
        return None
    return None


def _final(row):
    slug = row.get("slug") or C.LEAGUES[row["league"]]["espn"]     # Phase 4c: European / cup games use the comp slug
    if not slug:
        return None
    if row.get("event"):
        try:
            f = D.final(slug, row["event"])
            if f.get("completed") and (f.get("home") or {}).get("goals") is not None:
                return f
        except Exception:                           # noqa: BLE001
            pass
    if row.get("slug") or C.is_light(row["league"]):
        return None
    tid = str((C.read_json(C.DATA / row["league"] / row["home"] / "team.json", {}) or {}).get("espn_team_id") or "")
    for m in D.load_matches(row["league"], C.season_label(row["league"], C.to_et(row["date"] + "T12:00Z"))):
        # Phase 4d: match on the ESPN team id (our short codes can differ from ESPN's abbreviation)
        if m.get("completed") and m["date"][:10] in (row["date"],) and (str(m["home"].get("id")) == tid or m["home"].get("abbr") == row.get("home_abbr")):
            return {"completed": True, "home": {"goals": m["home"]["goals"], "shots": m["home"].get("shots")},
                    "away": {"goals": m["away"]["goals"], "shots": m["away"].get("shots")}}
    return None


def run(lookback_days=10, now=None):
    now = now or C.now_et()
    lo, today = (now - timedelta(days=lookback_days)).strftime("%Y-%m-%d"), now.strftime("%Y-%m-%d")
    rows = [r for r in C.read_jsonl(C.LOGS / "sim_log.jsonl") if r.get("date") and lo <= r["date"] <= today]
    by = defaultdict(list)
    for r in rows:
        if r.get("league") in C.LEAGUES and r.get("home") and r.get("away"):
            by[(r["league"], r["date"], r["home"], r["away"])].append(r)
    idx = {(g["league"], g["date"], g["home"], g["away"]): g for g in C.read_json(AUT / "games_index.json", []) or []}
    done = 0
    for key, runs in by.items():
        if key in idx:
            continue
        f = _final(runs[-1])
        if not f:
            continue
        hg, ag = f["home"]["goals"], f["away"]["goals"]
        scored = []
        for r in runs:
            axg = _actual_xg(r)
            scored.append({"kind": r["kind"], "brier": round(_brier(r["p_home"], r["p_draw"], r["p_away"], hg, ag), 4),
                           "rps": round(_rps(r["p_home"], r["p_draw"], r["p_away"], hg, ag), 4),
                           "logloss": round(_logloss(r["p_home"], r["p_draw"], r["p_away"], hg, ag), 4),
                           "xg_err": round(abs(r["xg_home"] - axg[0]) + abs(r["xg_away"] - axg[1]), 3) if axg and r.get("xg_home") is not None else None,
                           "goals_err": round((r["g_home"] - hg) + (r["g_away"] - ag), 3),
                           "home_err": round(r["g_home"] - hg, 3), "away_err": round(r["g_away"] - ag, 3),
                           "p_draw": r["p_draw"], "coaches": r.get("coaches"), "grok_side": r.get("grok_side"),
                           "levers": r.get("levers"), "p": (r["p_home"], r["p_draw"], r["p_away"]),
                           "pick": wdl_pick(r["p_home"], r["p_draw"], r["p_away"]),
                           "hit": wdl_pick(r["p_home"], r["p_draw"], r["p_away"]) == _result(hg, ag)})
            if r["kind"] == "coached":
                from line_bookie import realgame_coach_scorecard
                packet = C.read_json(Path(r['packet']),{}) if r.get('packet') else {}
                scored[-1]['coach_scorecard'] = realgame_coach_scorecard(packet, {'home':hg,'away':ag})
            if r["kind"] == "coached" and r.get("grok_side"):
                res = lambda side: ("won" if (hg > ag) == (side == "home") and hg != ag else "drew" if hg == ag else "lost")
                for side in ("home", "away"):
                    persona = "grok" if r["grok_side"] == side else "gork"
                    MEM.remember(persona, f"{r['league']}/{r[side]}", r["date"], (r.get("levers") or {}).get(side, []),
                                 f"{res(side)} {hg}-{ag}", r.get("event"))
        g = {"league": key[0], "date": key[1], "home": key[2], "away": key[3], "home_abbr": runs[-1].get("home_abbr"),
             "comp": next((r.get("comp") for r in runs if r.get("comp")), None),
             "comp_label": next((r.get("comp_label") for r in runs if r.get("comp_label")), None),
             "away_abbr": runs[-1].get("away_abbr"), "actual": {"home": hg, "away": ag}, "runs": scored}
        C.write_json(AUT / "games" / f"{key[1]}_{g['home_abbr']}-v-{g['away_abbr']}.json", g)
        idx[key] = g
        done += 1
    C.write_json(AUT / "games_index.json", list(idx.values()))
    rep = report(list(idx.values()))
    recs = recommend(rep)
    try:
        refit = refit_goal_scale(rep, list(idx.values()), now)
    except Exception as e:                                       # noqa: BLE001 - refit never breaks the autopsy
        refit = {"error": f"{type(e).__name__}: {e}"}
    return {"new": done, "total": len(idx), "recommended": recs, "goal_refit": refit}


def _comp_short(g):
    lab = str(g.get("comp_label") or g.get("comp") or "")
    return lab.split(" ")[0] if lab[:2] in ("UC", "UE") else (g.get("comp") or "CUP")


def report(games):
    """Per league (league games only: these drive tuning) + per competition (UCL/UEL/UECL/each cup)."""
    out = {"built": C.now_et().isoformat(), "leagues": {}, "comps": {}}
    groups = [("leagues", lg, [g for g in games if g["league"] == lg and not g.get("comp")]) for lg in C.LEAGUE_ORDER]
    comps = sorted({_comp_short(g) for g in games if g.get("comp")})
    groups += [("comps", c, [g for g in games if g.get("comp") and _comp_short(g) == c]) for c in comps]
    for bucket, lg, G in groups:
        if not G:
            continue
        def pick(g, kind):
            r = [x for x in g["runs"] if x["kind"] == kind]
            return r[-1] if r else None
        L = {"n": len(G)}
        for kind in ("sim", "shadow", "coached"):
            R = [pick(g, kind) for g in G if pick(g, kind)]
            if R:
                xe = [r["xg_err"] for r in R if r.get("xg_err") is not None]
                L[kind] = {"n": len(R), "brier": round(sum(r["brier"] for r in R) / len(R), 4),
                           "rps": round(sum(r.get("rps", 0) for r in R) / len(R), 4),
                           "logloss": round(sum(r.get("logloss", 0) for r in R) / len(R), 4),
                           "xg_mae": round(sum(xe) / len(xe), 3) if xe else None,
                           "goals_bias": round(sum(r["goals_err"] for r in R) / len(R), 3),
                           "home_bias": round(sum(r["home_err"] for r in R) / len(R), 3),
                           "away_bias": round(sum(r["away_err"] for r in R) / len(R), 3),
                           "draw_pred": round(sum(r["p_draw"] for r in R) / len(R), 3)}
                # W/D/L hit rate, re-scored with the current pick rule (older rows have no stored pick)
                hits = [wdl_pick(*r["p"]) == _result(g["actual"]["home"], g["actual"]["away"])
                        for g in G for r in [pick(g, kind)] if r and r.get("p")]
                if hits:
                    L[kind]["wdl_hits"] = sum(hits); L[kind]["wdl_n"] = len(hits)
                    L[kind]["wdl_hit_rate"] = round(sum(hits) / len(hits), 3)
        L["draw_actual"] = round(sum(1 for g in G if g["actual"]["home"] == g["actual"]["away"]) / len(G), 3)
        rec = {"grok": [0, 0, 0], "gork": [0, 0, 0]}
        for g in G:
            c = pick(g, "coached")
            if c and c.get("grok_side"):
                hg, ag = g["actual"]["home"], g["actual"]["away"]
                for persona, side in (("grok", c["grok_side"]), ("gork", "away" if c["grok_side"] == "home" else "home")):
                    i = 1 if hg == ag else (0 if (hg > ag) == (side == "home") else 2)
                    rec[persona][i] += 1
        L["coach_record_wdl"] = rec
        out[bucket][lg] = L
    C.write_json(AUT / "report.json", out)
    md = ["# Soccer autopsy", ""]
    for lg, L in list(out["leagues"].items()) + list(out["comps"].items()):
        b = L.get("sim") or L.get("shadow") or {}
        md.append(f"- {(C.LEAGUES.get(lg) or {}).get('label', lg)}: {L['n']} matches, RPS {b.get('rps')}, Brier {b.get('brier')}, log-loss {b.get('logloss')}, "
                  f"xG error {b.get('xg_mae')}, goals bias {b.get('goals_bias')}, W/D/L picks {b.get('wdl_hits')}/{b.get('wdl_n')}, "
                  f"draws pred {b.get('draw_pred')} vs actual {L['draw_actual']}; Grok {L['coach_record_wdl']['grok']} Gork {L['coach_record_wdl']['gork']} (W-D-L)")
    (AUT / "report.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    return out


def recommend(rep):
    import sc_tune as T
    routed = []
    for lg, L in rep["leagues"].items():
        b = L.get("shadow") or L.get("sim")
        if not b or b["n"] < MIN_GAMES:
            continue
        cur = E.tunables(lg)
        ch, why = {}, []
        if abs(b["goals_bias"]) > 0.3 and not _refit_on():   # nightly refit owns goal_scale when on
            st = E.KNOBS["goal_scale"][3]
            ch["goal_scale"] = round(cur["goal_scale"] + (-st if b["goals_bias"] > 0 else st), 4); why.append(f"goals bias {b['goals_bias']:+.2f}/match")
        hb = b["home_bias"] - b["away_bias"]
        if abs(hb) > 0.3:
            st = E.KNOBS["home_adv"][3]
            ch["home_adv"] = round(cur["home_adv"] + (-st if hb > 0 else st), 4); why.append(f"home-vs-away bias {hb:+.2f}")
        dd = L["draw_actual"] - b["draw_pred"]
        if abs(dd) > 0.08 and b["n"] >= 2 * MIN_GAMES:
            ch["draw_pull"] = round(min(0.5, max(0.0, cur["draw_pull"] + (0.05 if dd > 0 else -0.05))), 4); why.append(f"draws {dd:+.2f}")
        if ch:
            routed.append((lg, T.route({"league": lg, "changes": ch, "reason": "; ".join(why) + f" over {b['n']} matches"})))
    return routed


REFIT_STATE = AUT / "goal_refit_state.json"
REFIT_MIN_N, REFIT_MIN_BIAS, REFIT_GAIN = 6, 0.10, 0.5


def _refit_on():
    return bool(C.settings().get("goal_scale_nightly_refit", True))


def refit_goal_scale(rep, games, now=None, force=False, dry=False):
    """2026-10-31 the owner (lb_chair_soccer_goal_scale_20261031_0240): once a night, adaptively refit goal_scale per
    league from the autopsy goals bias (sim runs ~0.27 goals/match low). Step = GAIN x relative bias, shrunk by
    n/(n+20), clamped to the knob's max step and bounds; applied through sc_tune.apply (calibration + backtest
    guard, backup, rollback id). Leagues with too few games borrow the pooled bias at half weight."""
    import sc_tune as T
    now = now or C.now_et(); d = now.strftime("%Y-%m-%d")
    st = C.read_json(REFIT_STATE, {}) or {}
    if not _refit_on() and not force:
        return {"skipped": "off"}
    # 2026-10-31 fix: per-league progress is saved as it goes; the 20-min autopsy child timeout killed the run before
    # the old end-of-run write, so it re-ran (and re-backtested EPL/La Liga) every tick and never reached MLS.
    if st.get("date") == d and st.get("complete", True) and not force:
        return {"skipped": "already ran today", "last": st.get("results")}
    prev = dict(st.get("results") or {}) if (st.get("date") == d and not force) else {}
    def _save(done=False):
        if not dry:
            C.write_json(REFIT_STATE, {"date": d, "at": now.isoformat(), "pooled": pooled, "results": res, "complete": done})
    lg_games = {lg: [g for g in games if g["league"] == lg and not g.get("comp")] for lg in rep.get("leagues", {})}
    def kind_rows(G):
        out = []
        for g in G:
            r = [x for x in g["runs"] if x["kind"] in ("shadow", "sim")]
            if r:
                out.append((r[-1]["goals_err"], g["actual"]["home"] + g["actual"]["away"]))
        return out
    pool = [x for G in lg_games.values() for x in kind_rows(G)]
    pooled = (sum(e for e, _ in pool) / len(pool), sum(a for _, a in pool) / len(pool), len(pool)) if pool else None
    res = {}
    for lg, G in lg_games.items():
        _save()
        if lg in prev:
            res[lg] = prev[lg]; continue
        rows = kind_rows(G)
        if len(rows) >= REFIT_MIN_N:
            bias, act, n, w = sum(e for e, _ in rows) / len(rows), sum(a for _, a in rows) / len(rows), len(rows), 1.0
        elif pooled and pooled[2] >= MIN_GAMES:
            bias, act, n, w = pooled[0], pooled[1], pooled[2], 0.5
        else:
            res[lg] = {"skip": f"n={len(rows)}"}; continue
        if abs(bias) < REFIT_MIN_BIAS:
            res[lg] = {"skip": f"bias {bias:+.2f} small", "n": n}; continue
        try:
            cur = E.tunables(lg)["goal_scale"]
        except Exception as e:                                   # noqa: BLE001
            res[lg] = {"skip": f"tunables: {e}"}; continue
        _, lo, hi, step = E.KNOBS["goal_scale"]
        sim_total = max(0.5, act + bias)
        rel = -bias / sim_total * REFIT_GAIN * w * n / (n + 20)
        new = round(max(lo, min(hi, cur + max(-step, min(step, cur * rel)))), 4)
        if abs(new - cur) < 0.005:
            res[lg] = {"skip": "step < 0.005", "bias": round(bias, 3), "n": n}; continue
        prop = {"id": f"refit_{C.stamp()}_{lg}", "league": lg, "changes": {"goal_scale": new},
                "reason": f"nightly goal_scale refit: bias {bias:+.2f}/match over {n} ({'league' if w == 1 else 'pooled'}), {cur} -> {new}"}
        if dry:
            res[lg] = {"would": new, "from": cur, "bias": round(bias, 3), "n": n}; continue
        ok, msg = T.apply(prop, by="nightly_refit")
        res[lg] = {"applied": ok, "msg": msg, "from": cur, "to": new, "bias": round(bias, 3), "n": n}
        _save()
    _save(done=True)
    return res


def latest_line(league):
    rep = C.read_json(AUT / "report.json", {}) or {}
    L = (rep.get("leagues") or {}).get(league)
    if not L:
        return None
    b = L.get("sim") or L.get("shadow") or {}
    return (f"Autopsy ({L['n']} matches): RPS {b.get('rps')}, Brier {b.get('brier')}, log-loss {b.get('logloss')}, "
            f"xG error {b.get('xg_mae')}, goals bias {b.get('goals_bias')}")


if __name__ == "__main__":
    print(run())
