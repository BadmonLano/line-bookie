# -*- coding: utf-8 -*-
r"""
autopsy.py - compare every logged sim / coached result with the real game (2026-10-17).

After a real game ends, the updater's 'autopsy' job (isolated child process, every 2h):
  1. finds games that tipped 3h..10d ago with something logged for them:
       packets\games\*\sim.json (+ coached.json next to it), logs\closing_lines.jsonl,
       logs\coach_sides.jsonl
  2. pulls the final from ESPN's game summary (score, quarters, every player's MIN/PTS/REB/AST)
  3. writes logs\autopsy\games\<date>_<AWAY>@<HOME>_<event>.json: per logged run the errors on
     winner, margin, total, quarters and the top players' PTS/REB/AST/MIN
  4. rebuilds the rolling report logs\autopsy\report.json + report.md: bias by team, player and
     stat, margin spread (does the p5-p95 band hold?), Brier and log-loss on the winner,
     coached-vs-real, and RECOMMENDATIONS ONLY. Nothing here ever changes the engine.
  5. updates coach memory (memory.py) from the coached runs.
short_line() is what the menu and the agent's packet show.
Env (tests): BB_AUTOPSY_DIR (output root), BB_PACKETS (packet root), BB_AUTOPSY_SUMMARY_FILE
(read a saved ESPN summary instead of fetching: for offline tests).
"""
import json
import math
import os
import statistics
import unicodedata
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
OUT = Path(os.environ.get("BB_AUTOPSY_DIR") or (BASE / "logs" / "autopsy"))
PACKETS = Path(os.environ.get("BB_PACKETS") or (BASE / "packets" / "games"))
CLOSING = BASE / "logs" / "closing_lines.jsonl"
SIDES = Path(os.environ.get("BB_COACH_SIDES") or (BASE / "logs" / "coach_sides.jsonl"))
ESPN_SUM = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary?event={eid}"
TOP_N = 5
MIN_GAMES_FOR_ADVICE = 10


def _key(s):
    t = unicodedata.normalize("NFKD", str(s or ""))
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    for x in (" jr", " sr", " iii", " ii", " iv"):
        t = t.replace(x, "")
    return "".join(c for c in t if c.isalnum())


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ── real game ─────────────────────────────────────────────────────────────────────────────
def fetch_summary(event_id):
    f = os.environ.get("BB_AUTOPSY_SUMMARY_FILE")
    if f:
        return json.loads(Path(f).read_text(encoding="utf-8"))
    req = urllib.request.Request(ESPN_SUM.format(eid=event_id), headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def parse_final(summary, home_abbr=None):
    """{'final': bool, 'home'/'away': {'abbr', 'pts', 'quarters', 'players': [...]}} or None."""
    import teamabbr as TA
    comp = ((summary.get("header") or {}).get("competitions") or [{}])[0]
    st = ((comp.get("status") or {}).get("type") or {})
    out = {"final": bool(st.get("completed")), "status": st.get("description"),
           "season_type": ((summary.get("header") or {}).get("season") or {}).get("type")}
    for c in comp.get("competitors") or []:
        side = c.get("homeAway")
        qs = [int(_num(l.get("displayValue")) or 0) for l in c.get("linescores") or []]
        out[side] = {"abbr": TA.canon((c.get("team") or {}).get("abbreviation")), "pts": int(_num(c.get("score")) or 0),
                     "quarters": qs, "players": []}
    for p in (summary.get("boxscore") or {}).get("players") or []:
        ab = TA.canon((p.get("team") or {}).get("abbreviation"))
        side = "home" if out.get("home", {}).get("abbr") == ab else "away"
        st0 = (p.get("statistics") or [{}])[0]
        lab = st0.get("labels") or []
        ix = {k: lab.index(k) for k in ("MIN", "PTS", "REB", "AST") if k in lab}
        pm_ix = next((i for i, k in enumerate(lab) if str(k).lower() in ("+/-", "pm", "plusminus", "plus_minus")), None)
        for a in st0.get("athletes") or []:
            s = a.get("stats") or []
            if a.get("didNotPlay") or not s:
                continue
            row = {"name": (a.get("athlete") or {}).get("displayName"), "starter": bool(a.get("starter"))}
            for k, i in ix.items():
                row[k.lower()] = _num(s[i]) if i < len(s) else None
            row["pm"] = _num(s[pm_ix]) if pm_ix is not None and pm_ix < len(s) else None
            if (row.get("min") or 0) > 0:
                out[side]["players"].append(row)
    if "home" not in out or "away" not in out:
        return None
    return out


# ── what was logged ───────────────────────────────────────────────────────────────────────
def _read(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def logged_runs(date, home, away):
    """Every sim / coached result logged for this game: packets first, then the jsonl logs
    for runs whose packet is gone."""
    sims, coached, stamps, seeds = [], [], set(), set()
    if PACKETS.exists():
        for d in sorted(PACKETS.iterdir()):
            s = _read(d / "sim.json") if d.is_dir() else None
            if not s or s.get("date") != date or s.get("home") != home or s.get("away") != away:
                continue
            s["_dir"] = str(d)
            sims.append(s)
            stamps.add(d.name[:15])
            c = _read(d / "coached.json")
            if c and c.get("ok"):
                c["_dir"] = str(d)
                c["_sim_margin"] = (s.get("margin_home_minus_away") or {}).get("mean")
                coached.append(c)
                seeds.add(((c.get("sides") or {}).get("seed"), c.get("home_score"), c.get("away_score")))
    for path, kind in ((CLOSING, "closing"), (SIDES, "sides")):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for ln in lines:
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if kind == "closing":
                t = r.get("teams") or {}
                if r.get("date") != date or t.get("home") != home or t.get("away") != away:
                    continue
                try:
                    st = datetime.fromisoformat(r["timestamp"]).strftime("%Y%m%d_%H%M%S")
                except (KeyError, ValueError):
                    st = None
                if st in stamps:
                    continue
                m = r.get("sim_means") or {}
                sims.append({"source": "closing_lines", "made_at": r.get("timestamp"),
                             "home_score": {"mean": m.get("home")}, "away_score": {"mean": m.get("away")},
                             "total": {"mean": m.get("total")}, "margin_home_minus_away": {"mean": m.get("margin")},
                             "win_prob_home": None})
            else:
                if r.get("date") != date or r.get("home") != home or r.get("away") != away or not r.get("ok"):
                    continue
                if (r.get("seed"), r.get("home_score"), r.get("away_score")) in seeds:
                    continue
                coached.append({"source": "coach_sides", "made_at": r.get("at"), "provider": r.get("provider"),
                                "sides": {"grok_side": r.get("grok_side"), "seed": r.get("seed")},
                                "home_score": r.get("home_score"), "away_score": r.get("away_score"),
                                "_levers": r.get("levers"), "_sim_margin": r.get("sim_margin_home"),
                                "_mc_margin": r.get("mc_margin_home")})
    # shadow sims (shadow.py): the quiet 400-sim pre-game record for every game, listed FIRST so a
    # user's own packet sim stays the scoring run when one exists
    try:
        import shadow as SH
        sims[:0] = SH.load_for(date, home, away)
    except Exception:                                # noqa: BLE001
        pass
    return sims, coached


# ── comparison ────────────────────────────────────────────────────────────────────────────
def _brier_ll(p, home_won):
    if p is None:
        return None, None
    p = min(0.999, max(0.001, float(p)))
    y = 1.0 if home_won else 0.0
    return round((p - y) ** 2, 4), round(-(y * math.log(p) + (1 - y) * math.log(1 - p)), 4)


def _players(pred_rows, act_rows):
    pm = {_key(r.get("name")): r for r in pred_rows or []}
    top = sorted(act_rows, key=lambda r: -(r.get("pts") or 0))[:TOP_N]
    names = [r["name"] for r in top]
    for r in sorted(pred_rows or [], key=lambda r: -(r.get("pts") or 0))[:3]:
        if _key(r.get("name")) not in {_key(n) for n in names}:
            names.append(r.get("name"))
    am = {_key(r.get("name")): r for r in act_rows}
    out = []
    for nm in names:
        p, a = pm.get(_key(nm)) or {}, am.get(_key(nm)) or {}
        row = {"name": nm, "in_sim": bool(p), "played": bool(a)}
        for k in ("min", "pts", "reb", "ast", "pm"):
            pv, av = _num(p.get(k)) if p else (None if k == "pm" else 0.0), _num(a.get(k)) if a else (None if k == "pm" else 0.0)
            row[f"sim_{k}"], row[f"real_{k}"] = (round(pv, 1) if pv is not None else None), av
            row[f"err_{k}"] = round(pv - av, 1) if pv is not None and av is not None else None
        out.append(row)
    return out


def _quarters_err(pred_q, act):
    if not pred_q:
        return None
    out = []
    for i in range(min(4, len(pred_q))):
        try:
            pt = float(pred_q[i]["home"]) + float(pred_q[i]["away"])
            at = act["home"]["quarters"][i] + act["away"]["quarters"][i]
            out.append(round(pt - at, 1))
        except (IndexError, KeyError, TypeError, ValueError):
            out.append(None)
    return out


def compare(game, act, sims, coached):
    hp, ap = act["home"]["pts"], act["away"]["pts"]
    margin, total, home_won = hp - ap, hp + ap, hp > ap
    rec = {"event_id": game.get("event_id"), "date": game["date"], "home": game["home"], "away": game["away"],
           "home_abbr": act["home"]["abbr"], "away_abbr": act["away"]["abbr"],
           "season_type": game.get("season_type") or act.get("season_type"),
           "made_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "actual": {"home": hp, "away": ap, "margin_home": margin, "total": total,
                      "winner": "home" if home_won else "away",
                      "quarters": [{"home": h, "away": a} for h, a in zip(act["home"]["quarters"], act["away"]["quarters"])],
                      "players": {"home": act["home"]["players"], "away": act["away"]["players"]}},
           "sims": [], "coached": []}
    for s in sims:
        pm = _num((s.get("margin_home_minus_away") or {}).get("mean"))
        pt = _num((s.get("total") or {}).get("mean"))
        b, ll = _brier_ll(s.get("win_prob_home"), home_won)
        mrow = s.get("margin_home_minus_away") or {}
        band = None
        if mrow.get("p5") is not None and mrow.get("p95") is not None:
            band = bool(float(mrow["p5"]) <= margin <= float(mrow["p95"]))
        r = {"source": s.get("source") or "packet", "made_at": s.get("made_at"), "dir": s.get("_dir"),
             "sims": s.get("sims"), "win_prob_home": s.get("win_prob_home"),
             "pred_home": _num((s.get("home_score") or {}).get("mean")), "pred_away": _num((s.get("away_score") or {}).get("mean")),
             "pred_margin_home": pm, "pred_total": pt, "margin_sd": _num(mrow.get("std")),
             "err_margin_home": round(pm - margin, 1) if pm is not None else None,
             "err_total": round(pt - total, 1) if pt is not None else None,
             "winner_hit": (pm > 0) == home_won if pm is not None else None,
             "brier": b, "logloss": ll, "margin_in_p5_p95": band,
             "quarters_err_total": _quarters_err(s.get("quarters_mean"), act)}
        if r["pred_home"] is not None:
            r["err_home_pts"], r["err_away_pts"] = round(r["pred_home"] - hp, 1), round(r["pred_away"] - ap, 1)
        if s.get("box_home") or s.get("box_away"):
            r["players"] = {"home": _players(s.get("box_home"), act["home"]["players"]),
                            "away": _players(s.get("box_away"), act["away"]["players"])}
        rec["sims"].append(r)
    for c in coached:
        ch, ca = c.get("home_score"), c.get("away_score")
        if ch is None or ca is None:
            continue
        cm = ch - ca
        levers = c.get("_levers") or {s: (v or {}).get("lever_text") for s, v in (c.get("coaches") or {}).items()}
        mc_m = c.get("_mc_margin")
        if mc_m is None:
            mc_m = (((c.get("comparison") or {}).get("margin_home") or {}).get("coached"))
        r = {"source": c.get("source") or "packet", "made_at": c.get("made_at"), "dir": c.get("_dir"),
             "provider": c.get("provider"), "sides": c.get("sides"), "levers": levers, "rules": c.get("rules"),
             "final_home": ch, "final_away": ca, "err_margin_home": cm - margin, "err_total": ch + ca - total,
             "winner_hit": (cm > 0) == home_won, "sim_margin_home": c.get("_sim_margin"), "mc_margin_home": mc_m,
             "quarters_err_total": _quarters_err(c.get("quarters"), act),
             # 2026-11-13 coach memory in single mode: the coached game's own margin + who sat in each seat
             "brief": c.get("brief"), "coached_margin_home": cm,
             "seats": {s: {f: ((c.get("coach_identity") or {}).get(s) or ((c.get("sides") or {}).get("seats") or {}).get(s) or {}).get(f)
                           for f in ("provider", "model", "persona")} for s in ("home", "away")}}
        if c.get("lines_home") or c.get("lines_away"):
            r["players"] = {"home": _players(c.get("lines_home"), act["home"]["players"]),
                            "away": _players(c.get("lines_away"), act["away"]["players"])}
        from line_bookie import realgame_coach_scorecard
        r["coach_scorecard"] = realgame_coach_scorecard(c, {"home": hp, "away": ap})
        rec["coached"].append(r)
    return rec


def game_path(rec):
    return OUT / "games" / f"{rec['date']}_{rec['away_abbr']}@{rec['home_abbr']}_{rec.get('event_id') or 'manual'}.json"


def autopsy_game(game, write=True):
    """game: {'event_id','date','home','away',...}. Returns the record, or None (not final /
    nothing logged)."""
    sims, coached = logged_runs(game["date"], game["home"], game["away"])
    if not sims and not coached:
        return None
    act = parse_final(fetch_summary(game["event_id"]))
    if not act or not act.get("final"):
        return None
    rec = compare(game, act, sims, coached)
    if write:
        p = game_path(rec)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec, indent=1, default=str), encoding="utf-8")
        tmp.replace(p)
        rec["_path"] = str(p)
        try:
            import memory as MEM
            MEM.update_from_autopsy(rec)
        except Exception:                            # noqa: BLE001
            pass
    return rec


# ── rolling report ────────────────────────────────────────────────────────────────────────
def _m(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.mean(xs), 3) if xs else None


def _mae(xs):
    xs = [abs(x) for x in xs if x is not None]
    return round(statistics.mean(xs), 2) if xs else None


def build_report(write=True):
    files = sorted((OUT / "games").glob("*.json")) if (OUT / "games").exists() else []
    recs = [r for r in (_read(f) for f in files) if r]
    main, pre = [], []
    team, player, stat, qerr, cmp_c = {}, {}, {}, [], []
    for r in recs:
        # the scoring run = the latest full packet sim (else the latest of anything)
        ss = sorted(r.get("sims") or [], key=lambda s: (s.get("source") == "packet", str(s.get("made_at"))))
        if ss:
            s = ss[-1]
            row = dict(s, date=r["date"], home=r["home"], away=r["away"], season_type=r.get("season_type"))
            (pre if str(r.get("season_type")) in ("1", "Preseason") else main).append(row)
            for side in ("home", "away"):
                e = s.get(f"err_{side}_pts")
                if e is not None:
                    team.setdefault(r[side], []).append(e)
                for p in (s.get("players") or {}).get(side) or []:
                    for k in ("pts", "reb", "ast", "min", "pm"):
                        e = p.get(f"err_{k}")
                        if e is not None and p.get("played"):
                            player.setdefault(p["name"], {}).setdefault(k, []).append(e)
                            stat.setdefault(k, []).append(e)
            if s.get("quarters_err_total"):
                qerr.append(s["quarters_err_total"])
        for c in r.get("coached") or []:
            cmp_c.append(c)

    def block(rows):
        if not rows:
            return {"n": 0}
        bl = [x["brier"] for x in rows if x.get("brier") is not None]
        return {"n": len(rows),
                "winner_hit_rate": _m([1.0 if x.get("winner_hit") else 0.0 for x in rows if x.get("winner_hit") is not None]),
                "brier": _m(bl), "brier_coin": 0.25, "logloss": _m([x.get("logloss") for x in rows]),
                "margin_bias_home": _m([x.get("err_margin_home") for x in rows]),
                "margin_mae": _mae([x.get("err_margin_home") for x in rows]),
                "margin_err_sd": round(statistics.pstdev([x["err_margin_home"] for x in rows if x.get("err_margin_home") is not None]), 2)
                if sum(1 for x in rows if x.get("err_margin_home") is not None) > 1 else None,
                "pred_margin_sd": _m([x.get("margin_sd") for x in rows]),
                "margin_in_p5_p95": _m([1.0 if x["margin_in_p5_p95"] else 0.0 for x in rows if x.get("margin_in_p5_p95") is not None]),
                "total_bias": _m([x.get("err_total") for x in rows]), "total_mae": _mae([x.get("err_total") for x in rows])}

    rep = {"built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "games": len(recs),
           "regular_and_playoffs": block(main), "preseason": block(pre),
           "by_team_pts_bias": {t: {"n": len(v), "bias": _m(v)} for t, v in sorted(team.items(), key=lambda kv: -abs(_m(kv[1]) or 0))},
           "by_stat_player_bias": {k: {"n": len(v), "bias": _m(v), "mae": _mae(v)} for k, v in stat.items()},
           "by_player": sorted(({"name": n, **{k: {"n": len(v), "bias": _m(v)} for k, v in d.items()}} for n, d in player.items()),
                               key=lambda x: -abs((x.get("pts") or {}).get("bias") or 0))[:25],
           "quarter_total_bias": [_m([q[i] for q in qerr if len(q) > i]) for i in range(4)] if qerr else None,
           "coached": {"n": len(cmp_c),
                       "winner_hit_rate": _m([1.0 if c.get("winner_hit") else 0.0 for c in cmp_c]),
                       "margin_mae": _mae([c.get("err_margin_home") for c in cmp_c]),
                       "total_bias": _m([c.get("err_total") for c in cmp_c])}}
    try:
        rep["injury_recheck"] = injury_recheck_status(recs, spawn=write)
    except Exception as e:                              # noqa: BLE001
        rep["injury_recheck"] = {"line": f"Injury-risk recheck: error {type(e).__name__}"}
    rep["recommendations"] = recommend(rep)
    prop = suggest(rep)
    rep["suggested_proposal"] = prop
    if write:
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / "report.json").write_text(json.dumps(rep, indent=1), encoding="utf-8")
        (OUT / "report.md").write_text(report_md(rep), encoding="utf-8")
        if prop:
            rep["routed"] = route(prop, rep)
    return rep


MIN_GAMES_TO_SUGGEST = int(os.environ.get("BB_TUNE_MIN_SUGGEST", str(MIN_GAMES_FOR_ADVICE)))


def suggest(rep):
    """A bounded proposal.json for tune.py from the scored regular/playoff games, or None.
    Only engine knobs (tunables.json); never overrides or roster data."""
    try:
        import tunables as TUN
        knobs = (TUN.load().get("knobs") or {})
    except Exception:                                # noqa: BLE001
        return None
    b = rep["regular_and_playoffs"]
    if (b.get("n") or 0) < MIN_GAMES_TO_SUGGEST:
        return None
    ch, frm, exp, why = {}, {}, {}, []
    tb = b.get("total_bias")
    k = knobs.get("k_scale")
    if tb is not None and abs(tb) >= 2.0 and k:
        step = min(float(k["max_step"]), abs(tb) / 230.0)
        new = round(max(float(k["min"]), min(float(k["max"]), float(k["value"]) - math.copysign(step, tb))), 4)
        if new != float(k["value"]):
            ch["k_scale"], frm["k_scale"] = new, float(k["value"])
            moved = (float(k["value"]) - new) * 230.0
            exp["total_bias"] = f"{tb:+.1f} -> {tb - moved:+.1f}"
            why.append(f"totals {tb:+.1f} over {b['n']} games")
    mb = b.get("margin_bias_home")
    h = knobs.get("home_court_pts")
    if mb is not None and abs(mb) >= 1.0 and h:
        d = min(float(h["max_step"]), abs(mb))
        new = round(max(float(h["min"]), min(float(h["max"]), float(h["value"]) - math.copysign(d, mb))), 3)
        if new != float(h["value"]):
            ch["home_court_pts"], frm["home_court_pts"] = new, float(h["value"])
            exp["margin_bias_home"] = f"{mb:+.1f} -> {mb - (float(h['value']) - new):+.1f}"
            why.append(f"home margin {mb:+.1f}")
    if not ch:
        return None
    pid = "tune_" + datetime.now(timezone(timedelta(hours=-4))).strftime("%Y%m%d_%H%M%S")
    return {"id": pid, "source": "autopsy", "made_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "games": b["n"], "changes": ch, "from": frm, "expected": exp,
            "summary": ", ".join(f"{kk} {frm[kk]} -> {vv}" for kk, vv in ch.items()) + f" ({'; '.join(why)})",
            "reason": "; ".join(why)}


def route(prop, rep):
    """Send once per new evidence: agent inbox if configured, else Recommended tunes queue."""
    sig_f = OUT / "last_suggestion.json"
    sig = {"changes": prop["changes"], "games": prop["games"]}
    last = _read(sig_f) or {}
    if last.get("changes") == sig["changes"] and int(last.get("games") or 0) >= sig["games"]:
        return {"routed": "unchanged"}
    import tune as TU
    findings = {k: rep.get(k) for k in ("games", "regular_and_playoffs", "by_stat_player_bias", "quarter_total_bias",
                                        "recommendations")}
    findings["teams_top"] = dict(list((rep.get("by_team_pts_bias") or {}).items())[:5])
    res = TU.route_proposal(prop, findings)
    sig_f.write_text(json.dumps(sig), encoding="utf-8")
    return res


def recommend(rep):
    """Text only. Nothing is applied."""
    b = rep["regular_and_playoffs"]
    n = b.get("n") or 0
    if n < MIN_GAMES_FOR_ADVICE:
        return [f"{n} regular/playoff game(s) scored; recommendations start at {MIN_GAMES_FOR_ADVICE}. No change."]
    out = []
    tb = b.get("total_bias")
    if tb is not None and abs(tb) >= 3:
        out.append(f"Totals run {tb:+.1f} vs real over {n} games: consider scaling oncourt K by ~{-tb / 230:+.1%} "
                   f"(oncourt.K_EMPIRICAL); re-run diag calibration first.")
    mb = b.get("margin_bias_home")
    if mb is not None and abs(mb) >= 1.5:
        out.append(f"Home margin bias {mb:+.1f}: consider HOME_COURT_PTS {'-' if mb > 0 else '+'}{abs(mb) / 2:.1f}.")
    band = b.get("margin_in_p5_p95")
    if band is not None and band < 0.8:
        out.append(f"Only {band:.0%} of real margins inside the sim's p5-p95 band (expect ~90%): spread too narrow.")
    if b.get("brier") is not None and b["brier"] > 0.25:
        out.append(f"Winner Brier {b['brier']:.3f} is worse than a coin (0.25).")
    for t, v in list(rep["by_team_pts_bias"].items())[:3]:
        if v["n"] >= 5 and abs(v["bias"] or 0) >= 4:
            out.append(f"{t}: points off by {v['bias']:+.1f} over {v['n']} games; check its ratings/minutes.")
    for p in rep["by_player"][:5]:
        mn = p.get("min") or {}
        if mn.get("n", 0) >= 4 and abs(mn.get("bias") or 0) >= 5:
            out.append(f"{p['name']}: minutes off by {mn['bias']:+.1f} over {mn['n']} games; check role/overrides.")
    return out or ["No change recommended."]


def report_md(rep):
    b, p, c = rep["regular_and_playoffs"], rep["preseason"], rep["coached"]
    f = lambda v, fmt="{:+.1f}": (fmt.format(v) if isinstance(v, (int, float)) else "n/a")
    L = [f"# Line Bookie autopsy report ({rep['games']} games)", "",
         f"Regular+playoffs: {b.get('n', 0)} games | winner {f(b.get('winner_hit_rate'), '{:.0%}')} | "
         f"Brier {f(b.get('brier'), '{:.3f}')} | log-loss {f(b.get('logloss'), '{:.3f}')} | "
         f"margin bias {f(b.get('margin_bias_home'))} MAE {f(b.get('margin_mae'), '{:.1f}')} | "
         f"total bias {f(b.get('total_bias'))} MAE {f(b.get('total_mae'), '{:.1f}')} | "
         f"in p5-p95 {f(b.get('margin_in_p5_p95'), '{:.0%}')}",
         f"Preseason: {p.get('n', 0)} games | total bias {f(p.get('total_bias'))} | margin MAE {f(p.get('margin_mae'), '{:.1f}')}",
         f"Coached finals: {c['n']} | winner {f(c.get('winner_hit_rate'), '{:.0%}')} | margin MAE {f(c.get('margin_mae'), '{:.1f}')}",
         (rep.get("injury_recheck") or {}).get("line") or "Injury-risk recheck: n/a",
         "", "## Player stat bias (sim minus real, top players)"]
    for k, v in rep["by_stat_player_bias"].items():
        L.append(f"- {k.upper()}: {f(v['bias'])} (MAE {f(v['mae'], '{:.1f}')}, n {v['n']})")
    L += ["", "## Teams (points, sim minus real)"]
    L += [f"- {t}: {f(v['bias'])} (n {v['n']})" for t, v in list(rep["by_team_pts_bias"].items())[:10]]
    L += ["", "## Players (largest PTS bias)"]
    for x in rep["by_player"][:10]:
        L.append(f"- {x['name']}: " + ", ".join(f"{k} {f(v['bias'])}" for k, v in x.items() if k != "name"))
    if rep.get("quarter_total_bias"):
        L += ["", "Quarter total bias Q1-Q4: " + ", ".join(f(v) for v in rep["quarter_total_bias"])]
    L += ["", "## Recommendations (never applied automatically)"] + [f"- {r}" for r in rep["recommendations"]]
    return "\n".join(L) + "\n"


def short_line():
    """One line for the menu / the agent's packet, or None."""
    rep = _read(OUT / "report.json")
    if not rep or not rep.get("games"):
        return None
    b = rep["regular_and_playoffs"] if rep["regular_and_playoffs"].get("n") else rep["preseason"]
    tag = "" if rep["regular_and_playoffs"].get("n") else " preseason"
    f = lambda v, fmt: fmt.format(v) if isinstance(v, (int, float)) else "n/a"
    return (f"Autopsy {b.get('n', 0)}{tag} games: winner {f(b.get('winner_hit_rate'), '{:.0%}')}, "
            f"Brier {f(b.get('brier'), '{:.3f}')}, margin MAE {f(b.get('margin_mae'), '{:.1f}')}, "
            f"total bias {f(b.get('total_bias'), '{:+.1f}')}")


def last_game_line(home, away):
    """Short autopsy of the most recent finished meeting of these teams, or None."""
    files = sorted((OUT / "games").glob("*.json"), reverse=True) if (OUT / "games").exists() else []
    for fp in files:
        r = _read(fp)
        if r and {r.get("home"), r.get("away")} == {home, away}:
            a = r["actual"]
            s = (r.get("sims") or [{}])[-1]
            return (f"{r['date']} {r['away_abbr']} {a['away']} @ {r['home_abbr']} {a['home']}: sim margin "
                    f"{s.get('pred_margin_home') if s.get('pred_margin_home') is not None else 'n/a'} vs real {a['margin_home']:+d}")
    return None


# ── updater entry ─────────────────────────────────────────────────────────────────────────
def run(dry=False, now=None, lookback_days=10):
    import updater as UP
    now = now or datetime.now(timezone.utc)
    done = {p.stem.rsplit("_", 1)[-1] for p in (OUT / "games").glob("*.json")} if (OUT / "games").exists() else set()
    new, pending, errs = [], 0, []
    for g in UP.all_games():
        tip = g.get("tip")
        if not tip or not g.get("event_id") or str(g["event_id"]) in done:
            continue
        if not (now - timedelta(days=lookback_days) <= tip <= now - timedelta(hours=3)):
            continue
        import lineup_rest as LR
        date = LR.et_day(tip.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"))
        game = {"event_id": g["event_id"], "date": date, "home": g["home"], "away": g["away"],
                "season_type": g.get("season_type")}
        sims, coached = logged_runs(date, g["home"], g["away"])
        if not sims and not coached:
            continue
        try:
            rec = autopsy_game(game, write=not dry)
        except Exception as e:                       # noqa: BLE001
            errs.append(f"{g['event_id']}: {type(e).__name__}")
            continue
        if rec:
            new.append(f"{rec['away_abbr']}@{rec['home_abbr']}")
        else:
            pending += 1
    if new and not dry:
        build_report()
    conf = ""
    if not dry:                                      # 2026-10-30 grade per-game confidence vs results (bb_confidence.py)
        try:
            import bb_confidence as BC
            conf = "; " + BC.grade()
        except Exception as e:                       # noqa: BLE001
            conf = f"; confidence grade error {type(e).__name__}"
    return f"{len(new)} new autopsies ({', '.join(new) or '-'}), {pending} not final yet" + (f", errors: {'; '.join(errs)}" if errs else "") + conf


# ── injury-risk recheck (2026-10-19) ──────────────────────────────────────────────────────
# Once 100+ graded 2026-27 regular-season games exist, re-run the injury-on vs injury-off comparison on
# exactly those games (same playbooks, same seeds) and FLAG the result in this report. It never enables
# anything: config.json injury_risk.in_game stays as the owner set it. Re-runs every +25 games or 7 days.
RECHECK_SEASON_START = "2026-10-20"
RECHECK_MIN = int(os.environ.get("BB_INJ_RECHECK_MIN", "100"))
RECHECK_FILE = OUT / "injury_recheck.json"
RECHECK_RUNNING = OUT / "injury_recheck.running"


def _recheck_games(recs):
    out = []
    for r in recs:
        if str(r.get("date") or "") >= RECHECK_SEASON_START and str(r.get("season_type")) not in ("1", "Preseason") \
                and (r.get("actual") or {}).get("total") is not None:
            out.append(r)
    return out


def injury_recheck_status(recs, spawn=True):
    games = _recheck_games(recs)
    n = len(games)
    if n < RECHECK_MIN:
        return {"n": n, "line": f"Injury-risk recheck: waiting ({n}/{RECHECK_MIN} graded 2026-27 games); flag stays off"}
    cache = _read(RECHECK_FILE) or {}
    age_d = None
    try:
        age_d = (datetime.now(timezone.utc) - datetime.fromisoformat(cache["at"])).days
    except Exception:                                   # noqa: BLE001
        pass
    due = not cache or n >= int(cache.get("n") or 0) + 25 or (age_d is not None and age_d >= 7)
    running = RECHECK_RUNNING.exists() and (datetime.now().timestamp() - RECHECK_RUNNING.stat().st_mtime) < 3 * 3600
    if due and spawn and not running:
        import subprocess, sys
        RECHECK_RUNNING.parent.mkdir(parents=True, exist_ok=True)
        RECHECK_RUNNING.write_text(datetime.now().isoformat(), encoding="utf-8")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
        subprocess.Popen([sys.executable, "-c", "import autopsy; autopsy.injury_recheck_run()"], cwd=str(HERE),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
        running = True
    if not cache:
        return {"n": n, "line": f"Injury-risk recheck: {n} graded games, comparison " + ("running" if running else "pending")}
    o, i = cache["off"], cache["on"]
    better = i["brier"] < o["brier"] and i["total_mae"] <= o["total_mae"] + 0.1
    verdict = "ON LOOKS BETTER - review, then set config.json injury_risk.in_game true to enable" if better \
        else "ON NOT BETTER - keep off"
    return {"n": n, **cache, "line": (f"Injury-risk recheck ({cache['n']} graded 2026-27 games, {cache['at'][:10]}): "
                                      f"off Brier {o['brier']:.4f} total MAE {o['total_mae']:.2f} | on Brier {i['brier']:.4f} "
                                      f"total MAE {i['total_mae']:.2f} -> FLAG: {verdict} (never auto-enabled)"
                                      + (" | re-running" if running else ""))}


def injury_recheck_run(sims=300):
    """Child process: injury off vs on over the graded 2026-27 games. Writes RECHECK_FILE."""
    try:
        import jengine as sim, jgame as J, injury_risk as IR
        files = sorted((OUT / "games").glob("*.json")) if (OUT / "games").exists() else []
        games = _recheck_games([r for r in (_read(f) for f in files) if r])
        lg = J.league_context(sorted(sim.load_teams_config()))
        PB, acc = {}, {"off": [], "on": []}
        pb = lambda t: PB.setdefault(t, J.load_playbook(t))
        for g in games:
            a = g["actual"]
            y = 1.0 if a["margin_home"] > 0 else 0.0
            for tag, f in (("off", J.simulate_game), ("on", IR.simulate_with_risk)):
                try:
                    r = f(pb(g["home"]), pb(g["away"]), lg, sims=sims, seed=5, apply_coaches=False, game_date=g["date"])
                except Exception:                       # noqa: BLE001
                    continue
                p = min(.999, max(.001, r["win_prob_home"]))
                acc[tag].append(((p - y) ** 2, abs(r["total"]["mean"] - a["total"]), (p > .5) == (y == 1.0)))
        blk = lambda v: {"n": len(v), "brier": round(statistics.mean(x[0] for x in v), 4),
                         "total_mae": round(statistics.mean(x[1] for x in v), 3),
                         "winner": round(statistics.mean(1.0 if x[2] else 0.0 for x in v), 3)} if v else {"n": 0, "brier": 1, "total_mae": 99, "winner": 0}
        OUT.mkdir(parents=True, exist_ok=True)
        RECHECK_FILE.write_text(json.dumps({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "n": len(games),
                                            "off": blk(acc["off"]), "on": blk(acc["on"])}, indent=1), encoding="utf-8")
    finally:
        try:
            RECHECK_RUNNING.unlink()
        except OSError:
            pass
