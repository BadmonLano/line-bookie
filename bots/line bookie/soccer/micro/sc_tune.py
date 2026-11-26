# -*- coding: utf-8 -*-
r"""
sc_tune.py - guarded per-league tuning for soccer (2026-10-17). Same rules as basketball.

    python sc_tune.py status
    python sc_tune.py pending                       # Recommended tunes queue
    python sc_tune.py apply <proposal.json | id> [--by menu|owner|agent]
    python sc_tune.py reject <id>
    python sc_tune.py rollback <change id>

A proposal: {"id", "league", "changes": {"goal_scale": 0.97}, "reason"}. Only knobs in
config\tunables.json (sc_engine.KNOBS), at most 3 per change, each inside min/max and within its
max step of the current value. apply: validate -> back up tunables.json -> fast calibration of
CURRENT vs CANDIDATE (same seeds, in memory) + backtest on autopsied matches (3-way Brier +
goals MAE) -> keep only if calibration stays inside tolerance (or improves) and the backtest does
not get worse; otherwise nothing is written. Every step is logged (logs\autopsy\tune_log.jsonl)
and noted to the owner inbox. Autopsy proposals go to the agent inbox when settings.json
tune_agent_inbox is set, else to logs\autopsy\recommended\pending\ (menu: Recommended tunes).
Nothing is applied unattended.
"""
import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C
import sc_engine as E

AUT = C.LOGS / "autopsy"
BACKUPS, LOG = AUT / "tunables_backups", AUT / "tune_log.jsonl"
PENDING, DONE = AUT / "recommended" / "pending", AUT / "recommended" / "archive"
MAX_KNOBS = 3


def _log(rec):
    C.append_jsonl(LOG, dict(rec, ts=C.now_et().isoformat()))


def validate(prop):
    lg = prop.get("league")
    if lg not in C.LEAGUES or C.is_light(lg):
        return False, f"unknown or light league {lg!r}"
    ch = prop.get("changes") or {}
    if not ch or len(ch) > MAX_KNOBS:
        return False, f"1..{MAX_KNOBS} knobs per change"
    cur = E.tunables(lg)
    for k, v in ch.items():
        if k not in E.KNOBS:
            return False, f"{k} is not a tunable"
        d, lo, hi, step = E.KNOBS[k]
        try:
            v = float(v)
        except (TypeError, ValueError):
            return False, f"{k}: not a number"
        if not lo <= v <= hi:
            return False, f"{k}={v} outside [{lo}, {hi}]"
        if abs(v - cur[k]) > step + 1e-9:
            return False, f"{k}: step {abs(v - cur[k]):.3f} > max {step}"
    return True, "ok"


def _score(rows):
    import sc_calib as CAL
    s = 0.0
    for r in rows:
        kind, tol = CAL.TOL[r["metric"]]
        err = abs(r["sim"] - r["target"]) / (r["target"] if kind == "rel" else 1.0)
        s += err / tol
    return s


def _backtest(league, tune, sims=150):
    """3-way Brier + goals MAE on autopsied matches of this league (re-simmed, neutral seeds)."""
    import sc_match as SM
    # 2026-10-31 chair fix: league games only (cup/Europe opponents have no squad -> empty XI crashed _penalty max())
    games = [g for g in C.read_json(AUT / "games_index.json", []) or [] if g.get("league") == league and not g.get("comp")][-20:]
    if len(games) < 5:
        return None
    br = mae = 0.0
    used = 0
    for i, g in enumerate(games):
        p = SM.prepare(league, g["home"], g["away"], lineups=False)
        if not (p.get("home") or {}).get("players") or not (p.get("away") or {}).get("players"):
            continue
        p["tune"] = dict(tune)
        mc = SM.monte_carlo(p, sims, seed=900 + i)
        hg, ag = g["actual"]["home"], g["actual"]["away"]
        o = (1, 0, 0) if hg > ag else (0, 1, 0) if hg == ag else (0, 0, 1)
        br += sum((a - b) ** 2 for a, b in zip((mc["home_win"], mc["draw"], mc["away_win"]), o))
        mae += abs(mc["mean"]["home_goals"] - hg) + abs(mc["mean"]["away_goals"] - ag)
        used += 1
    n = used
    if n < 5:
        return None
    return {"n": n, "brier": br / n, "goals_mae": mae / n, "score": br / n + 0.25 * mae / n}


def evaluate(league, tune, sims=40):
    import sc_calib as CAL
    r = CAL.check(league, sims, 4, tune, seed=4242)
    ok, rows = CAL.compare(league, r)
    return {"calib_ok": ok, "calib_score": round(_score(rows), 3), "rows": rows, "backtest": _backtest(league, tune)}


def load_proposal(arg):
    p = Path(arg)
    if p.exists():
        return C.read_json(p, {}), p
    for d in (PENDING, AUT / "proposals"):
        q = d / f"{arg}.json"
        if q.exists():
            return C.read_json(q, {}), q
    return None, None


def _owner_note(title, lines):
    try:
        import sc_flow as F
        box = F.owner_inbox()
        box.mkdir(parents=True, exist_ok=True)
        p = box / f"line_bookie - soccer_tune_{C.stamp()}.md"
        p.write_text(f"# {title}\n\n" + "\n".join(f"- {x}" for x in lines) + "\n", encoding="utf-8")
    except Exception:                               # noqa: BLE001
        pass


def apply(arg, by="cli"):
    prop, src = load_proposal(arg) if isinstance(arg, str) else (arg, None)
    if not prop:
        return False, "proposal not found"
    ok, why = validate(prop)
    if not ok:
        _log({"event": "refused", "id": prop.get("id"), "why": why, "by": by})
        return False, f"refused: {why}"
    lg = prop["league"]
    cur = E.tunables(lg)
    cand = dict(cur, **{k: float(v) for k, v in prop["changes"].items()})
    a, b = evaluate(lg, cur), evaluate(lg, cand)
    bt_ok = not (a["backtest"] and b["backtest"]) or b["backtest"]["score"] <= a["backtest"]["score"] + 1e-6
    keep = (b["calib_ok"] or b["calib_score"] <= a["calib_score"]) and bt_ok
    cid = f"{C.stamp()}_{lg}"
    rec = {"event": "applied" if keep else "rolled_back", "id": cid, "proposal": prop.get("id"), "league": lg,
           "changes": prop["changes"], "by": by, "before": {k: a[k] for k in ("calib_ok", "calib_score", "backtest")},
           "after": {k: b[k] for k in ("calib_ok", "calib_score", "backtest")}}
    if keep:
        BACKUPS.mkdir(parents=True, exist_ok=True)
        if E.TUNABLES_FILE.exists():
            shutil.copy2(E.TUNABLES_FILE, BACKUPS / f"{cid}_before.json")
        blob = C.read_json(E.TUNABLES_FILE, {}) or {"leagues": {}}
        L = blob.setdefault("leagues", {}).setdefault(lg, {})
        for k, v in prop["changes"].items():
            d, lo, hi, step = E.KNOBS[k]
            L[k] = {"value": round(float(v), 4), "min": lo, "max": hi, "step": step}
        blob["updated"] = C.now_et().isoformat()
        C.write_json(E.TUNABLES_FILE, blob)
    _log(rec)
    if src and src.parent == PENDING:
        DONE.mkdir(parents=True, exist_ok=True)
        os.replace(src, DONE / f"{'applied' if keep else 'rejected_by_check'}_{src.name}")
    _owner_note(f"Line Bookie soccer tune {'applied' if keep else 'rolled back'} ({lg})",
                [f"changes: {prop['changes']}", f"reason: {prop.get('reason')}",
                 f"calibration score {a['calib_score']} -> {b['calib_score']} (pass {b['calib_ok']})",
                 f"backtest {a['backtest'] and round(a['backtest']['score'], 4)} -> {b['backtest'] and round(b['backtest']['score'], 4)}",
                 f"change id {cid} (rollback: python soccer.py tune rollback {cid})"])
    return keep, f"{rec['event']} {cid}: calib {a['calib_score']} -> {b['calib_score']}"


def rollback(cid, by="cli"):
    b = BACKUPS / f"{cid}_before.json"
    if not b.exists():
        return False, "no backup for that change id"
    if E.TUNABLES_FILE.exists():
        C.archive(E.TUNABLES_FILE, "tunables_pre_rollback")
    shutil.copy2(b, E.TUNABLES_FILE)
    _log({"event": "rollback", "id": cid, "by": by})
    _owner_note("Line Bookie soccer tune rolled back", [f"change {cid} restored by {by}"])
    return True, f"restored tunables from before {cid}"


def route(prop):
    """Autopsy proposal -> agent inbox (if configured) or the Recommended tunes queue."""
    prop.setdefault("id", f"rec_{C.stamp()}_{prop.get('league')}")
    agent = C.settings().get("tune_agent_inbox")
    if agent:
        C.write_json(Path(agent) / f"line_bookie - soccer_tuning_{prop['id']}.json", dict(prop, kind="tuning_proposal",
                     how="python soccer.py tune apply <file> --by agent"))
        return "agent"
    for p in PENDING.glob("*.json") if PENDING.exists() else []:     # one pending per league+knobs
        old = C.read_json(p, {}) or {}
        if old.get("league") == prop.get("league") and set(old.get("changes", {})) == set(prop.get("changes", {})):
            DONE.mkdir(parents=True, exist_ok=True)
            os.replace(p, DONE / f"superseded_{p.name}")
    C.write_json(PENDING / f"{prop['id']}.json", prop)
    return "pending"


def list_pending():
    return [C.read_json(p, {}) | {"_file": str(p)} for p in sorted(PENDING.glob("*.json"))] if PENDING.exists() else []


def reject(pid):
    p = PENDING / f"{pid}.json"
    if not p.exists():
        return False, "not pending"
    DONE.mkdir(parents=True, exist_ok=True)
    os.replace(p, DONE / f"rejected_{p.name}")
    _log({"event": "rejected", "id": pid})
    return True, "archived as rejected"


def status():
    rows = C.read_jsonl(LOG)[-5:]
    return {"tunables": E.TUNABLES_FILE.exists(), "pending": len(list_pending()), "recent": rows}


def main(argv):
    cmd = argv[0] if argv else "status"
    by = argv[argv.index("--by") + 1] if "--by" in argv else "cli"
    if cmd == "apply" and len(argv) > 1:
        print(apply(argv[1], by))
    elif cmd == "rollback" and len(argv) > 1:
        print(rollback(argv[1], by))
    elif cmd == "reject" and len(argv) > 1:
        print(reject(argv[1]))
    elif cmd == "pending":
        for p in list_pending():
            print(f"  {p.get('id')}  {p.get('league')}  {p.get('changes')}  {p.get('reason')}")
    else:
        print(json.dumps(status(), indent=1, default=str))


if __name__ == "__main__":
    main(sys.argv[1:])
