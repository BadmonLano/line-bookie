r"""sim_runlog.py - run today's soccer/NBA sims through the normal pipelines and append one row per
game per run to logs\sim_run_times.jsonl (time-of-day experiment). Append-only; never edits sim logic.
  python tools\sim_runlog.py soccer [league ...]     python tools\sim_runlog.py nba
  python tools\sim_runlog.py log <row-json>         (helper: append a row)
"""
import json, os, sys, datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo
ET = ZoneInfo("America/New_York")
ROOT = Path(__file__).resolve().parents[1]
LOG = ROOT / "logs" / "sim_run_times.jsonl"

def log_row(row):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, default=str) + "\n")

def _now(): return dt.datetime.now(ET)

def draw_pick(ph, pd, pa):
    m = float(os.environ.get("SC_DRAW_MARGIN", 0.10)); mn = float(os.environ.get("SC_DRAW_MIN", 0.27))
    if pd >= max(ph, pa) or (abs(ph - pa) <= m and pd >= mn): return "DRAW"
    return "HOME" if ph >= pa else "AWAY"

def soccer(leagues):
    sys.path.insert(0, str(ROOT / "soccer" / "micro")); os.chdir(ROOT / "soccer" / "micro")
    import sc_match as SM, sc_flow as F
    simlog = ROOT / "soccer" / "logs" / "sim_log.jsonl"
    today = _now().date(); out = []
    fx = sorted([(lg, f) for lg in leagues for f in SM.fixtures(lg, 1) if f["date"].date() == today],
                key=lambda t: t[1]["date"])
    for lg, f in fx:
        mins = round((f["date"] - _now()).total_seconds() / 60)
        if mins <= 0: print("skip started", lg, f["home"], f["away"]); continue
        t0 = _now()
        try:
            pkt = F.run_sim(lg, f["home"], f["away"], event=f["event"], when=f["date"], comp=f["comp"])
            last = json.loads(simlog.read_text(encoding="utf-8").strip().splitlines()[-1])
            ph, pd, pa = last["p_home"], last["p_draw"], last["p_away"]
            pick = draw_pick(ph, pd, pa)
            mc = pkt.get("mc", {}) if isinstance(pkt, dict) else {}
            top = mc.get("top_score") or mc.get("modal_score") or mc.get("top_scores")
            row = {"run_ts_et": t0.isoformat(), "sport": "soccer", "league": lg,
                   "matchup": f"{last['away_abbr']}@{last['home_abbr']}", "home": f["home"], "away": f["away"],
                   "kickoff_et": f["date"].isoformat(), "min_before_kickoff": mins,
                   "pick": {"HOME": last["home_abbr"], "AWAY": last["away_abbr"], "DRAW": "DRAW"}[pick],
                   "p_home": ph, "p_draw": pd, "p_away": pa,
                   "proj_score": f"{last['home_abbr']} {last['g_home']:.2f}-{last['g_away']:.2f} {last['away_abbr']}",
                   "top_score": top if isinstance(top, (str, list)) else None,
                   "xg": [last.get("xg_home"), last.get("xg_away")],
                   "seed": (pkt.get("seed") or mc.get("seed")) if isinstance(pkt, dict) else None,
                   "sims": (mc.get("sims") or mc.get("n")), "packet": last.get("packet")}
            log_row(row); out.append(row)
            print("OK", row["matchup"], row["pick"], f"H{ph:.2f} D{pd:.2f} A{pa:.2f}", row["proj_score"], flush=True)
        except Exception as e:
            print("FAIL", lg, f["home"], f["away"], type(e).__name__, str(e)[:200], flush=True)
    return out

def nba(sims=400):
    sys.path.insert(0, str(ROOT / "basketball" / "micro")); os.chdir(ROOT / "basketball" / "micro")
    import gameflow as GF
    today = _now().date().isoformat()
    for g in sorted(GF.games_on(today), key=lambda x: str(x["tip"])):
        tip = g["tip"]
        tipd = tip if isinstance(tip, dt.datetime) else dt.datetime.fromisoformat(str(tip).replace("Z", "+00:00"))
        tipd = tipd.astimezone(ET); mins = round((tipd - _now()).total_seconds() / 60)
        if mins <= 0 or g.get("completed"): print("skip", g["away"], g["home"]); continue
        t0 = _now()
        try:
            p = GF.run_sim(g["home"], g["away"], sims=sims, mode="regular", rotation=None, injuries="live",
                           neutral=False, game_date=today, event_id=g["event_id"], tip=g["tip"], seed=0,
                           log_closing=None, cards=True)
            row = {"run_ts_et": t0.isoformat(), "sport": "nba", "league": "nba",
                   "matchup": f"{g['away']}@{g['home']}", "kickoff_et": tipd.isoformat(), "min_before_kickoff": mins,
                   "seed": 0, "sims": sims}
            for k in ("p_home", "home_win", "home_win_pct", "win_prob_home", "avg_home", "avg_away",
                      "score_home", "score_away", "proj_home", "proj_away", "home_pts", "away_pts", "spread", "total", "path"):
                if isinstance(p, dict) and k in p and not isinstance(p[k], (dict, list)): row[k] = p[k]
            row["_keys"] = sorted(p.keys())[:80] if isinstance(p, dict) else None
            log_row(row); print("OK", json.dumps(row, default=str)[:900], flush=True)
        except Exception as e:
            print("FAIL", g["away"], g["home"], type(e).__name__, str(e)[:200], flush=True)

if __name__ == "__main__":
    a = sys.argv[1:]
    if a and a[0] == "soccer": soccer(a[1:] or ["epl", "la_liga", "bundesliga", "ligue_1", "mls"])
    elif a and a[0] == "nba": nba(int(a[1]) if len(a) > 1 else 400)
    elif a and a[0] == "log": log_row(json.loads(a[1]))
    else: print(__doc__)
