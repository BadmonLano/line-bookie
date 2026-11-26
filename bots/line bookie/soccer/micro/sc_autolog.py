# -*- coding: utf-8 -*-
r"""
sc_autolog.py - automatic pre-kickoff logging, grading and the stamp report (2026-10-18, approved by the owner).

Run by the soccer updater (job "autolog", every 15 min, while the menu is open). No restarts, no service.
  1. LOG     every fixture in EPL / La Liga / Bundesliga / Ligue 1 / Serie A / MLS (league games) and our clubs'
             Champions League / Europa League ties, kickoff 15 min .. 36 h ahead: one "prematch_auto" row
             (1X2, xG, goals, top scores, BTTS, O2.5, scorers, XI, props card, Kalshi/Polymarket) appended to
             logs\predictions\prematch_<kickoff date>.jsonl. Same format as the hand-logged rows. One per event.
             The confirmed-lineup re-run (sc_autorerun, kind prematch_confirmed_auto) still fires from the lineups job.
  2. CLOSE   0..20 min before kickoff: a Kalshi/Polymarket snapshot -> logs\predictions\closing_<date>.jsonl.
  3. GRADE   2.5 h after kickoff: ESPN summary final score -> RPS / log loss for the model (last row before kickoff;
             every row is graded too) and the market (closing snapshot, else the market on the last row,
             de-vigged) -> logs\predictions\graded.jsonl (one line per event).
  4. STAMP   logs\predictions\stamp_report.json + stamp_report.txt: per league n, RPS model / Kalshi / Polymarket,
             edge, ECE (3-way, 10 bins). Loose for now; nominal target 100 games (The owner decides).
    python sc_autolog.py [--log | --grade | --report | --dry]
"""
import json
import math
import sys
from datetime import timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C

KIND = "prematch_auto"
PRED = C.LOGS / "predictions"
GRADED = PRED / "graded.jsonl"
REPORT_J = PRED / "stamp_report.json"
REPORT_T = PRED / "stamp_report.txt"
AHEAD_H = 36
MIN_LEAD_MIN = 15
GRADE_AFTER_H = 2.5
COMPS_OK = {None, "Champions League", "Europa League", "Conference League"}   # 2026-10-18: every UEFA tie
STAMP_TARGET = 100
MAX_PER_TICK = 6                       # sims per tick; the rest are picked up next tick (15 min)


def _log(msg):
    C.log(f"autolog: {msg}", "updater.log")


def _rows(path):
    return C.read_jsonl(path) if path.exists() else []


def _logged(ev, day):
    p = PRED / f"prematch_{day}.jsonl"
    return any(str(r.get("event")) == str(ev) and r.get("kind") == KIND for r in _rows(p))


def upcoming(hours=AHEAD_H, start=None):
    import sc_match as SM
    now = start or C.now_et()
    out, seen = [], set()
    ours = [lg for lg in C.leagues_present() if lg != "europe"]
    # 2026-10-18 (approved): every UCL / UEL / UECL fixture, incl. ties between two European-only clubs
    for lg in ours + ["europe"]:
        try:
            fx = SM.fixtures(lg, days=2, start=now)
        except Exception as e:                          # noqa: BLE001
            _log(f"fixtures {lg}: {type(e).__name__}"); continue
        for f in fx:
            ev = str(f["event"])
            if ev in seen or f.get("comp") not in COMPS_OK:
                continue
            if lg == "europe" and f.get("comp") is None:
                continue
            mins = (f["date"] - now).total_seconds() / 60
            if mins < 0 or mins > hours * 60:
                continue
            seen.add(ev)
            out.append(f)
    return sorted(out, key=lambda f: f["date"])


def _row(f, kind=KIND):
    import sc_flow as F, sc_markets as K, sc_model as M
    pkt = F.run_sim(f["league"], f["home"], f["away"], f["away_league"], f["event"], f["date"], f["comp"], f["knockout"],
                    first_leg=f.get("first_leg"), neutral=f.get("neutral"), label=f.get("comp_label"), slug=f.get("slug"))
    try:
        mk = K.odds(f["league"], pkt["home_name"], pkt["away_name"], f["date"], f["comp"])
    except Exception as e:                              # noqa: BLE001
        mk = {"error": type(e).__name__}
    mc = pkt["sim"]; m = mc["mean"]; prep = pkt["_prep"]
    xi = {}
    for s in ("home", "away"):
        try:
            x, _b, form = M.pick_xi(prep[s], lineup=prep["lineups"].get(s))
            xi[s] = {"formation": form, "players": [p["name"] for p in x]}
        except Exception:                               # noqa: BLE001
            xi[s] = None
    absent = {}
    for s in ("home", "away"):
        absent[s] = [{"name": p["name"], "why": p.get("out")} for p in (prep[s].get("players") or []) if p.get("out")]
        absent[s + "_status"] = [{"name": p["name"], "status": p.get("status"), "p_play": p.get("p_play")}
                                 for p in (prep[s].get("players") or []) if not p.get("out") and p.get("status_tag")]
    return {"ts": C.now_et().isoformat(), "kind": kind, "auto": True, "league": f["league"], "comp": f.get("comp"),
            "event": str(f["event"]), "kickoff_et": pkt["kickoff_et"], "kickoff_iso": f["date"].isoformat(),
            "home": pkt["home_name"], "away": pkt["away_name"], "abbr": [pkt["home_abbr"], pkt["away_abbr"]],
            "slug": f.get("slug") or C.LEAGUES.get(f["league"], {}).get("espn"),
            "lineups_confirmed": pkt["lineups"], "sims": mc["sims"],
            "p": [mc["home_win"], mc["draw"], mc["away_win"]], "xg": [m["home_xg"], m["away_xg"]],
            "goals": [m["home_goals"], m["away_goals"]], "top5": mc["top_scores"][:5], "btts": mc["btts"], "over25": mc["over25"],
            "scorers": {s: [(r["name"], r["anytime"]) for r in sorted(mc["players"][s], key=lambda r: -r["anytime"])[:4]]
                        for s in ("home", "away")},
            "props": mc.get("props"), "injury_risk": mc.get("injury_risk"),
            "player_props": {s: [{k: r.get(k) for k in ("name", "pos", "min", "sh", "sot", "tkl", "int", "fc", "yc", "sv", "anytime")}
                                 for r in sorted(mc["players"][s], key=lambda r: -(r.get("min") or 0))[:14]] for s in ("home", "away")},
            "xi": xi, "absent": absent, "formations": pkt.get("formations"), "context": pkt.get("context"),
            "sim_card": pkt.get("card"), "market": mk, "market_prior": mc.get("market_prior"), "packet": pkt.get("path")}


def log_due(dry=False, limit=MAX_PER_TICK):
    now = C.now_et()
    done = 0
    for f in upcoming():
        day = f["date"].strftime("%Y%m%d")
        if _logged(f["event"], day) or (f["date"] - now).total_seconds() < MIN_LEAD_MIN * 60:
            continue
        if dry:
            print(f"would log {f['league']} {f['event']} {f['home']} v {f['away']} {f['date']}"); continue
        if done >= limit:
            break
        try:
            rec = _row(f)
        except Exception as e:                          # noqa: BLE001
            _log(f"{f['event']} {f['home']} v {f['away']}: sim failed {type(e).__name__}: {e}"); continue
        if C.now_et() >= f["date"]:
            _log(f"{f['event']}: finished after kickoff, dropped"); continue
        C.append_jsonl(PRED / f"prematch_{day}.jsonl", rec)
        _log(f"logged {f['league']} {rec['home']} v {rec['away']} {rec['p']}")
        done += 1
    return done


def closing_snap():
    import sc_markets as K
    now = C.now_et()
    n = 0
    for f in upcoming(hours=0.34):
        day = f["date"].strftime("%Y%m%d")
        p = PRED / f"closing_{day}.jsonl"
        if any(str(r.get("event")) == str(f["event"]) for r in _rows(p)):
            continue
        rows = [r for r in _rows(PRED / f"prematch_{day}.jsonl") if str(r.get("event")) == str(f["event"])]
        if not rows:
            continue
        h, a = rows[-1]["home"], rows[-1]["away"]
        try:
            mk = K.odds(f["league"], h, a, f["date"], f.get("comp"))
        except Exception as e:                          # noqa: BLE001
            mk = {"error": type(e).__name__}
        C.append_jsonl(p, {"ts": now.isoformat(), "event": str(f["event"]), "league": f["league"], "home": h, "away": a,
                           "mins_to_ko": round((f["date"] - now).total_seconds() / 60, 1), "market": mk})
        try:                                            # 2026-10-23: full closing market -> logs\closing_lines.jsonl
            import sc_market_prior as MPR
            MPR.log_closing(f, h, a)
        except Exception as e:                          # noqa: BLE001
            _log(f"closing_lines {f['event']}: {type(e).__name__}")
        n += 1
    return n


# ── grading ───────────────────────────────────────────────────────────────────────────────
def rps(p, o):
    c1 = p[0] - (o == 0); c2 = p[0] + p[1] - (o in (0, 1))
    return (c1 * c1 + c2 * c2) / 2


def ll(p, o):
    return -math.log(max(1e-9, p[o]))


def mkt3(m):
    """{home,draw,away:{mid}} -> de-vigged [h,d,a] or None."""
    if not isinstance(m, dict):
        return None
    try:
        v = [float((m.get(k) or {}).get("mid")) for k in ("home", "draw", "away")]
    except (TypeError, ValueError):
        return None
    s = sum(v)
    return [x / s for x in v] if s > 0 and all(x > 0 for x in v) else None


def _ko(r):
    if r.get("kickoff_iso"):
        return C.to_et(r["kickoff_iso"])
    try:
        import datetime as dt
        return dt.datetime.strptime(r["kickoff_et"].replace(" ET", ""), "%Y-%m-%d %H:%M").replace(tzinfo=C.ET)
    except Exception:                                   # noqa: BLE001
        return None


def espn_final(slug, ev):
    d = C.get_json(f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/summary?event={ev}")
    comp = ((d.get("header") or {}).get("competitions") or [{}])[0]
    st = (comp.get("status") or {}).get("type") or {}
    if not st.get("completed"):
        return None
    sc = {c.get("homeAway"): int(c.get("score") or 0) for c in comp.get("competitors") or []}
    return {"home": sc.get("home"), "away": sc.get("away"), "detail": st.get("detail") or st.get("description")}


def grade_due():
    graded = {str(r.get("event")) for r in _rows(GRADED)}
    by_ev = {}
    for p in sorted(PRED.glob("prematch_*.jsonl")):
        for r in _rows(p):
            if r.get("event") and r.get("p"):
                by_ev.setdefault(str(r["event"]), []).append(r)
    now, n = C.now_et(), 0
    for ev, rows in by_ev.items():
        if ev in graded:
            continue
        ko = _ko(rows[0])
        if not ko or now < ko + timedelta(hours=GRADE_AFTER_H):
            continue
        pre = [r for r in rows if C.to_et(r["ts"]) and C.to_et(r["ts"]) < ko]
        if not pre:
            continue
        slug = next((r.get("slug") for r in pre if r.get("slug")), None) or C.LEAGUES.get(pre[0]["league"], {}).get("espn") or "all"  # 2026-10-29: cup/europe rows have no slug; ESPN summary accepts "all"
        try:
            fin = espn_final(slug, ev)
        except Exception as e:                          # noqa: BLE001
            _log(f"grade {ev}: ESPN {type(e).__name__}"); continue
        if not fin:
            if now > ko + timedelta(hours=12):
                _log(f"grade {ev}: not final 12h after kickoff (postponed?)")
            continue
        o = 0 if fin["home"] > fin["away"] else (1 if fin["home"] == fin["away"] else 2)
        main = pre[-1]
        close = [c for c in _rows(PRED / f"closing_{ko.strftime('%Y%m%d')}.jsonl") if str(c.get("event")) == ev]
        cm = (close[-1]["market"] if close else None) or main.get("market") or {}
        mk = {k: mkt3(cm.get(k)) for k in ("kalshi", "polymarket")}
        top = [s for s, _ in (main.get("top5") or [])]
        res = {"event": ev, "league": main["league"], "comp": main.get("comp"), "kickoff_et": main.get("kickoff_et"),
               "home": main["home"], "away": main["away"], "score": f"{fin['home']}-{fin['away']}", "outcome": "HDA"[o],
               "graded": now.isoformat(), "model_kind": main.get("kind"), "p": main["p"],
               "rps": round(rps(main["p"], o), 4), "ll": round(ll(main["p"], o), 4),
               "market_src": "closing" if close else "last_row",
               "kalshi": mk["kalshi"], "polymarket": mk["polymarket"],
               "rps_kalshi": round(rps(mk["kalshi"], o), 4) if mk["kalshi"] else None,
               "rps_poly": round(rps(mk["polymarket"], o), 4) if mk["polymarket"] else None,
               "score_rank": (top.index(f"{fin['home']}-{fin['away']}") + 1) if f"{fin['home']}-{fin['away']}" in top else None,
               "over25_p": main.get("over25"), "over25": fin["home"] + fin["away"] > 2,
               "btts_p": main.get("btts"), "btts": fin["home"] > 0 and fin["away"] > 0,
               "rows": [{"ts": r["ts"], "kind": r.get("kind"), "p": r["p"], "rps": round(rps(r["p"], o), 4)} for r in pre]}
        C.append_jsonl(GRADED, res)
        _log(f"graded {ev} {res['home']} {res['score']} {res['away']} rps {res['rps']} kalshi {res['rps_kalshi']}")
        n += 1
    return n


def ece(rows, bins=10):
    pts = [(r["p"][k], 1.0 if "HDA"[k] == r["outcome"] else 0.0) for r in rows for k in range(3)]
    if not pts:
        return None
    tot = 0.0
    for b in range(bins):
        g = [x for x in pts if b / bins <= x[0] < (b + 1) / bins or (b == bins - 1 and x[0] == 1.0)]
        if g:
            tot += len(g) / len(pts) * abs(sum(x[0] for x in g) / len(g) - sum(x[1] for x in g) / len(g))
    return round(tot, 4)


def report():
    G = _rows(GRADED)
    out = {"updated": C.now_et().isoformat(), "target_games": STAMP_TARGET, "note": "loose; the owner decides the stamp", "leagues": {}}

    def summ(rows):
        k = [r for r in rows if r.get("rps_kalshi") is not None]
        pm = [r for r in rows if r.get("rps_poly") is not None]
        mean = lambda xs: round(sum(xs) / len(xs), 4) if xs else None   # noqa: E731
        return {"n": len(rows), "rps": mean([r["rps"] for r in rows]), "ll": mean([r["ll"] for r in rows]),
                "n_kalshi": len(k), "rps_model_on_kalshi": mean([r["rps"] for r in k]), "rps_kalshi": mean([r["rps_kalshi"] for r in k]),
                "edge_kalshi": round(mean([r["rps_kalshi"] - r["rps"] for r in k]), 4) if k else None,
                "n_poly": len(pm), "rps_poly": mean([r["rps_poly"] for r in pm]),
                "edge_poly": round(mean([r["rps_poly"] - r["rps"] for r in pm]), 4) if pm else None,
                "beat_kalshi": sum(1 for r in k if r["rps"] < r["rps_kalshi"]), "ece": ece(rows),
                "progress": f"{len(rows)}/{STAMP_TARGET}"}
    for lg in sorted({r["league"] for r in G}):
        out["leagues"][lg] = summ([r for r in G if r["league"] == lg])
    out["all"] = summ(G)
    C.write_json(REPORT_J, out)
    lines = [f"LINE BOOKIE SOCCER - STAMP REPORT  ({C.now_et().strftime('%a %b %d %I:%M %p')} ET)",
             "edge = market RPS minus ours (positive = we beat it). Lower RPS is better.", "",
             f"{'league':<12}{'n':>5}{'RPS':>8}{'Kalshi':>8}{'edgeK':>8}{'Poly':>8}{'edgeP':>8}{'ECE':>7}  progress"]
    for lg, s in list(out["leagues"].items()) + [("ALL", out["all"])]:
        f = lambda v: "-" if v is None else f"{v:.4f}"   # noqa: E731
        lines.append(f"{lg:<12}{s['n']:>5}{f(s['rps']):>8}{f(s['rps_kalshi']):>8}{f(s['edge_kalshi']):>8}"
                     f"{f(s['rps_poly']):>8}{f(s['edge_poly']):>8}{f(s['ece']):>7}  {s['progress']}")
    REPORT_T.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def job():
    """Updater entry: snapshot closers, log what's due, grade finals, refresh the report. Never raises."""
    for name, fn in (("closing", closing_snap), ("log", log_due), ("grade", grade_due), ("report", report)):
        try:
            r = fn()
            if name != "report" and r:
                _log(f"{name}: {r}")
        except Exception as e:                          # noqa: BLE001
            _log(f"{name} failed {type(e).__name__}: {e}")
    return True


if __name__ == "__main__":
    a = sys.argv[1:]
    if "--dry" in a:
        log_due(dry=True)
    elif "--log" in a:
        print(log_due(limit=int(a[a.index("--log") + 1]) if len(a) > a.index("--log") + 1 else 50))
    elif "--grade" in a:
        print(grade_due()); print(REPORT_T.read_text() if report() else "")
    elif "--report" in a:
        report(); print(REPORT_T.read_text())
    else:
        job()
