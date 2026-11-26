# -*- coding: utf-8 -*-
r"""
tune.py - guarded engine tuning from the autopsy (2026-10-17).

    python line_bookie.py basketball tune --status
    python line_bookie.py basketball tune --apply <proposal.json | proposal id> [--by agent|owner|menu]
    python line_bookie.py basketball tune --rollback <change id>
    python line_bookie.py basketball tune --pending            # Recommended tunes queue (no agent configured)

A proposal: {"id": "...", "changes": {"k_scale": 0.99}, "reason": "..."}; only knobs in
config\tunables.json, at most MAX_KNOBS per change, each inside its min/max and within max_step
of the current value. Anything else (overrides.json, roster data, unknown keys) is refused.

--apply, in order:
  1. validate against tunables.json bounds and steps
  2. back up tunables.json -> logs\autopsy\tunables_backups\<id>_before.json
  3. evaluate CURRENT and CANDIDATE knobs in two isolated child processes (same seeds):
     fast calibration (league pairs: total, FGA, REB, FTA, AST within TOL of the targets) and a
     quick backtest on recent autopsied games (margin MAE + 0.5 x total MAE + 10 x Brier)
  4. keep the candidate only if calibration passes and the backtest score does not get worse;
     otherwise tunables.json is restored from the backup (auto-rollback)
  5. log to logs\autopsy\tune_log.jsonl, write a short note to the owner inbox, and archive any
     pending recommendation this change addresses
--rollback <id> restores the file saved before that change (itself logged and noted).

Routing of autopsy proposals (route_proposal): config.json tuning.agent_inbox set -> a tuning
packet in the agent's inbox (The agent runs this CLI); not set -> logs\autopsy\recommended\pending\
(menu: Recommended tunes). Nothing is applied unattended when no agent is configured.
Env (tests): BB_TUNABLES, BB_AUTOPSY_DIR, BB_OWNER_INBOX, BB_TUNE_AGENT_INBOX, BB_TUNE_MIN_GAMES,
BB_TUNE_CALIB_SIMS, BB_TUNE_BT_SIMS.
"""
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
AUT = Path(os.environ.get("BB_AUTOPSY_DIR") or (BASE / "logs" / "autopsy"))
BACKUPS, LOG, PROPS = AUT / "tunables_backups", AUT / "tune_log.jsonl", AUT / "proposals"
PENDING, ARCHIVE = AUT / "recommended" / "pending", AUT / "recommended" / "archive"
ET = timezone(timedelta(hours=-4))
MAX_KNOBS = 3
TOL = {"total": (230.0, 3.0), "fga": (88.1, 1.0), "reb": (44.5, 1.0), "fta": (24.8, 0.8), "ast": (25.5, 1.0)}   # total +-3 ~ +-1.3% K
MIN_GAMES = int(os.environ.get("BB_TUNE_MIN_GAMES", "5"))
CALIB_SIMS = int(os.environ.get("BB_TUNE_CALIB_SIMS", "150"))
BT_SIMS = int(os.environ.get("BB_TUNE_BT_SIMS", "300"))
BT_MAX_GAMES = 20


def _tun_file():
    import tunables as TUN
    return Path(os.environ.get("BB_TUNABLES") or TUN.FILE)


def _now():
    return datetime.now(ET)


def _stamp():
    return _now().strftime("%Y%m%d_%H%M%S")


def _read(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write(p, obj):
    p = Path(p); p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1, default=str), encoding="utf-8")
    os.replace(tmp, p)


def _log(rec):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, default=str) + "\n")


# ── validation ──────────────────────────────────────────────────────────────────────────
def validate(prop, blob):
    """(ok, errors, normalised changes {knob: (old, new)})"""
    knobs = blob.get("knobs") or {}
    ch = prop.get("changes") if isinstance(prop, dict) else None
    errs, out = [], {}
    if not isinstance(ch, dict) or not ch:
        return False, ["proposal has no 'changes' object"], {}
    extra = set(prop) - {"id", "changes", "reason", "source", "made_at", "findings", "expected", "summary", "by",
                         "from", "last_attempt", "games"}
    if extra:
        errs.append(f"unknown proposal fields: {sorted(extra)}")
    if len(ch) > MAX_KNOBS:
        errs.append(f"{len(ch)} knobs in one change (max {MAX_KNOBS})")
    for k, v in ch.items():
        if k not in knobs:
            errs.append(f"{k}: not a tunable knob (only {', '.join(knobs)}; overrides/roster are never tunable)")
            continue
        try:
            v = float(v)
        except (TypeError, ValueError):
            errs.append(f"{k}: value {v!r} is not a number"); continue
        spec = knobs[k]
        old = float(spec["value"])
        if not (float(spec["min"]) - 1e-9 <= v <= float(spec["max"]) + 1e-9):
            errs.append(f"{k}: {v} outside [{spec['min']}, {spec['max']}]")
        if abs(v - old) > float(spec["max_step"]) + 1e-9:
            errs.append(f"{k}: step {v - old:+.4f} exceeds max_step {spec['max_step']}")
        if abs(v - old) < 1e-12:
            errs.append(f"{k}: no change (already {old})")
        out[k] = (old, round(v, 6))
    return not errs, errs, out


# ── evaluation (child process) ──────────────────────────────────────────────────────────
def _games_for_backtest():
    files = sorted((AUT / "games").glob("*.json"), reverse=True) if (AUT / "games").exists() else []
    recs = [r for r in (_read(f) for f in files) if r and r.get("actual")]
    main = [r for r in recs if str(r.get("season_type")) not in ("1", "Preseason")]
    use = main if len(main) >= MIN_GAMES else recs
    return use[:BT_MAX_GAMES]


def evaluate(tun_path):
    """Runs INSIDE a child with BB_TUNABLES=tun_path set before jgame is imported."""
    import jengine as sim
    import jgame as J
    import math
    cfg = sim.load_teams_config(); teams = sorted(cfg); lg = J.league_context(teams)
    half = len(teams) // 2
    pairs = [(teams[i], teams[i + half]) for i in range(half)] + [(teams[i + half], teams[(i + 1) % half]) for i in range(half)]
    agg = {k: [] for k in ("fga", "reb", "fta", "ast")}
    tot = []
    for h, a in pairs:
        r = J.simulate_game(J.load_playbook(h), J.load_playbook(a), lg, sims=CALIB_SIMS, seed=11,
                            apply_coaches=False, game_date="2026-10-23")
        tot.append(r["total"]["mean"])
        for side in ("home", "away"):
            for k in agg:
                agg[k].append(sum((l.get(k) or 0) for l in r["lines_" + side]))
    calib = {"total": round(statistics.mean(tot), 2), **{k: round(statistics.mean(v), 2) for k, v in agg.items()}}
    errs_m, errs_t, briers = [], [], []
    games = _games_for_backtest()
    for g in games:
        try:
            r = J.simulate_game(J.load_playbook(g["home"]), J.load_playbook(g["away"]), lg, sims=BT_SIMS, seed=5,
                                apply_coaches=False, game_date=g["date"])
        except Exception:                            # noqa: BLE001
            continue
        a = g["actual"]
        errs_m.append(abs(r["margin"]["mean"] - a["margin_home"]))
        errs_t.append(abs(r["total"]["mean"] - a["total"]))
        p = min(0.999, max(0.001, r["win_prob_home"])); y = 1.0 if a["margin_home"] > 0 else 0.0
        briers.append((p - y) ** 2)
    bt = {"n": len(errs_m)}
    if errs_m:
        bt.update(margin_mae=round(statistics.mean(errs_m), 3), total_mae=round(statistics.mean(errs_t), 3),
                  brier=round(statistics.mean(briers), 4))
        bt["score"] = round(bt["margin_mae"] + 0.5 * bt["total_mae"] + 10 * bt["brier"], 4)
    import tunables as TUN
    return {"tunables": str(tun_path), "applied": TUN.APPLIED, "calib": calib, "backtest": bt}


def _eval_child(tun_path, out):
    out = Path(out); out.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, BB_TUNABLES=str(tun_path), PYTHONIOENCODING="utf-8")
    p = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--eval", str(tun_path), "--out", str(out)],
                         cwd=str(HERE), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         encoding="utf-8", errors="replace")
    return p, out


def _collect(p, out, timeout=1800):
    try:
        log, _ = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill(); return {"error": "eval timeout"}
    return _read(out) or {"error": "eval failed: " + (log or "")[-400:]}


def calib_ok(c):
    bad = {k: c.get(k) for k, (t, tol) in TOL.items() if c.get(k) is None or abs(c[k] - t) > tol}
    return not bad, bad


# ── apply / rollback ────────────────────────────────────────────────────────────────────
def _owner_note(title, lines):
    try:
        import gameflow as GF
        box = GF.owner_inbox()
    except Exception:                                # noqa: BLE001
        box = Path(os.environ.get("BB_OWNER_INBOX") or (BASE / "packets" / "owner_inbox"))
    box.mkdir(parents=True, exist_ok=True)
    p = box / f"line_bookie - basketball tune_{_stamp()}.md"
    p.write_text(f"# {title}\n\n" + "\n".join(f"- {x}" for x in lines) + "\n", encoding="utf-8")
    return str(p)


def load_proposal(arg):
    p = Path(arg)
    for cand in (p, BASE / p, PROPS / f"{arg}.json", PENDING / f"{arg}.json"):
        if cand.is_file():
            return _read(cand), cand
    return None, None


def apply(arg, by="cli"):
    prop, src = load_proposal(arg) if not isinstance(arg, dict) else (arg, None)
    if not prop:
        print(f"  no proposal found for {arg!r}"); return 2
    tf = _tun_file()
    blob = _read(tf)
    if not blob:
        print(f"  tunables file missing: {tf}"); return 2
    cid = f"{_stamp()}_{prop.get('id') or 'manual'}"
    ok, errs, ch = validate(prop, blob)
    rec = {"id": cid, "at": _now().isoformat(timespec="seconds"), "by": by, "proposal_id": prop.get("id"),
           "proposal_file": str(src) if src else None, "changes": {k: {"from": o, "to": n} for k, (o, n) in ch.items()},
           "reason": prop.get("reason")}
    if not ok:
        rec.update(decision="refused", errors=errs); _log(rec)
        print("  REFUSED: " + "; ".join(errs)); return 3
    BACKUPS.mkdir(parents=True, exist_ok=True)
    bk = BACKUPS / f"{cid}_before.json"
    shutil.copy2(tf, bk)
    cand = json.loads(json.dumps(blob))
    for k, (o, n) in ch.items():
        cand["knobs"][k]["value"] = n
    cand["updated_at"] = _now().isoformat(timespec="seconds"); cand["last_change"] = cid
    cpath = AUT / "tunables_candidate.json"
    _write(cpath, cand)
    print(f"  {cid}: evaluating current vs candidate ({', '.join(f'{k} {o}->{n}' for k, (o, n) in ch.items())}) ...")
    pa, oa = _eval_child(bk, AUT / "evals" / f"{cid}_before.json")
    pb, ob = _eval_child(cpath, AUT / "evals" / f"{cid}_after.json")
    old, new = _collect(pa, oa), _collect(pb, ob)
    rec.update(backup=str(bk), eval_before=old, eval_after=new)
    why = None
    if old.get("error") or new.get("error"):
        why = f"evaluation failed ({old.get('error') or new.get('error')})"
    else:
        cok, bad = calib_ok(new["calib"])
        nb, ob_ = new["backtest"], old["backtest"]
        if not cok:
            why = f"calibration out of tolerance: {bad}"
        elif nb.get("n", 0) < min(MIN_GAMES, max(1, ob_.get("n", 0))) or "score" not in nb:
            why = f"not enough autopsied games to backtest ({nb.get('n', 0)} < {MIN_GAMES})"
        elif nb["score"] > ob_["score"] + 1e-9:
            why = f"backtest error got worse ({ob_['score']} -> {nb['score']})"
    if why:
        shutil.copy2(bk, tf)                         # auto-rollback (file restored byte for byte)
        rec.update(decision="rolled_back", reason_rejected=why)
        _log(rec)
        note = _owner_note(f"Line Bookie tune rolled back ({cid})",
                           [f"by {by}: " + ", ".join(f"{k} {o} -> {n}" for k, (o, n) in ch.items()), f"why: {why}",
                            "tunables.json unchanged"])
        _mark_attempt(prop, why)
        print(f"  ROLLED BACK: {why}\n  note {note}"); return 1
    _write(tf, cand)
    rec.update(decision="applied")
    _log(rec)
    archived = archive_addressed(ch, f"applied by {by} ({cid})")
    note = _owner_note(f"Line Bookie tune applied ({cid})",
                       [f"by {by}: " + ", ".join(f"{k} {o} -> {n}" for k, (o, n) in ch.items()),
                        f"calibration {new['calib']}",
                        f"backtest score {old['backtest'].get('score')} -> {new['backtest'].get('score')} "
                        f"({new['backtest'].get('n')} games)",
                        f"undo: python line_bookie.py basketball tune --rollback {cid}"])
    print(f"  APPLIED {cid}  backtest {old['backtest'].get('score')} -> {new['backtest'].get('score')}"
          + (f"  archived {len(archived)} recommendation(s)" if archived else "") + f"\n  note {note}")
    return 0


def rollback(cid, by="cli"):
    bk = BACKUPS / f"{cid}_before.json"
    if not bk.is_file():
        print(f"  no backup for change {cid}"); return 2
    tf = _tun_file()
    rid = f"{_stamp()}_rollback"
    shutil.copy2(tf, BACKUPS / f"{rid}_before.json")
    shutil.copy2(bk, tf)
    _log({"id": rid, "at": _now().isoformat(timespec="seconds"), "by": by, "decision": "rollback", "of": cid,
          "backup": str(BACKUPS / f"{rid}_before.json")})
    note = _owner_note(f"Line Bookie tune rollback of {cid}", [f"by {by}", f"tunables.json restored to before {cid}",
                                                                 f"undo: tune --rollback {rid}"])
    print(f"  rolled back {cid} (as {rid})\n  note {note}")
    return 0


# ── recommendations queue / agent routing ───────────────────────────────────────────────
def agent_inbox():
    v = os.environ.get("BB_TUNE_AGENT_INBOX")
    if v is None:
        try:
            import updater as UP
            v = (UP.load_config().get("tuning") or {}).get("agent_inbox") or ""
        except Exception:                            # noqa: BLE001
            v = ""
    if str(v).lower() in ("agent", "default"):
        from line_bookie import P
        v = str(P.inbox)
    return Path(v) if v else None


def _knobs(p):
    return set((p.get("changes") or {}).keys())


def archive(path, why):
    ARCHIVE.mkdir(parents=True, exist_ok=True)
    item = _read(path) or {}
    item["archived"] = {"at": _now().isoformat(timespec="seconds"), "why": why}
    _write(ARCHIVE / Path(path).name, item)
    try:
        Path(path).unlink()                          # moved: the archive copy is written first
    except OSError:
        pass


def archive_addressed(changes, why):
    """Applied knobs leave the pending list (moved to archive)."""
    done = []
    for p in sorted(PENDING.glob("*.json")) if PENDING.exists() else []:
        it = _read(p) or {}
        if _knobs(it) & set(changes):
            archive(p, why); done.append(p.name)
    return done


def refresh_pending():
    """Archive items already addressed by hand (tunables already at/past the target)."""
    blob = _read(_tun_file()) or {}
    cur = {k: float(v["value"]) for k, v in (blob.get("knobs") or {}).items()}
    for p in sorted(PENDING.glob("*.json")) if PENDING.exists() else []:
        it = _read(p) or {}
        ch = it.get("changes") or {}
        base = it.get("from") or {}
        done = True
        for k, tgt in ch.items():
            o = base.get(k)
            if k not in cur or o is None:
                done = False; break
            moved = (cur[k] - o) * (float(tgt) - o)
            if not (moved > 0 and abs(cur[k] - o) >= abs(float(tgt) - o) - 1e-9):
                done = False; break
        if done and ch:
            archive(p, "addressed by hand (tunables already at the target)")


def _mark_attempt(prop, why):
    pid = prop.get("id")
    p = PENDING / f"{pid}.json" if pid else None
    if p and p.is_file():
        it = _read(p) or {}
        it["last_attempt"] = {"at": _now().isoformat(timespec="seconds"), "result": "rolled back", "why": why}
        _write(p, it)


def route_proposal(prop, findings):
    """Agent configured -> tuning packet in its inbox; else -> recommended\\pending (menu)."""
    PROPS.mkdir(parents=True, exist_ok=True)
    _write(PROPS / f"{prop['id']}.json", prop)
    inbox = agent_inbox()
    if inbox:
        inbox.mkdir(parents=True, exist_ok=True)
        pkt = {"from": "line_bookie", "sector": "basketball", "kind": "tuning_packet",
               "made_at": _now().isoformat(timespec="seconds"),
               "findings": findings, "proposal": prop, "proposal_file": str(PROPS / f"{prop['id']}.json"),
               "bounds": {k: {x: v[x] for x in ("value", "min", "max", "max_step", "what")}
                          for k, v in ((_read(_tun_file()) or {}).get("knobs") or {}).items()},
               "how_to": {
                   "apply": f'python line_bookie.py basketball tune --apply "{PROPS / (prop["id"] + ".json")}" --by agent',
                   "edit_first": "you may write your own proposal.json with the same shape (changes within bounds/max_step, max 3 knobs) and --apply it",
                   "rollback": "python line_bookie.py basketball tune --rollback <change id from the tune output or logs\\autopsy\\tune_log.jsonl>",
                   "status": "python line_bookie.py basketball tune --status",
                   "guard": "the CLI validates bounds, backs up tunables.json, runs a fast calibration + backtest on autopsied games, and auto-rolls back if error gets worse"}}
        p = inbox / f"line_bookie - basketball_tuning_{_stamp()}.json"
        _write(p, pkt)
        return {"routed": "agent", "path": str(p)}
    PENDING.mkdir(parents=True, exist_ok=True)
    for q in sorted(PENDING.glob("*.json")):          # a newer proposal on the same knob supersedes
        if _knobs(_read(q) or {}) & _knobs(prop):
            archive(q, f"superseded by {prop['id']}")
    item = dict(prop, findings=findings)
    _write(PENDING / f"{prop['id']}.json", item)
    return {"routed": "pending", "path": str(PENDING / f"{prop['id']}.json")}


def list_pending():
    refresh_pending()
    return [(p, _read(p) or {}) for p in sorted(PENDING.glob("*.json"))] if PENDING.exists() else []


def status():
    blob = _read(_tun_file()) or {}
    print(f"  tunables {_tun_file()}  (last change {blob.get('last_change')})")
    for k, v in (blob.get("knobs") or {}).items():
        print(f"    {k:<15} {v['value']:<7} [{v['min']}, {v['max']}] step {v['max_step']}  {v.get('what', '')}")
    print(f"  agent inbox: {agent_inbox() or 'not configured -> Recommended tunes queue'}")
    pend = list_pending()
    print(f"  pending recommendations: {len(pend)}")
    for p, it in pend:
        print(f"    {p.stem}: {it.get('summary')}  expected: {it.get('expected')}")
    try:
        lines = LOG.read_text(encoding="utf-8").splitlines()[-5:]
        for ln in lines:
            r = json.loads(ln)
            print(f"    log {r['id']} {r['decision']} {r.get('changes') or r.get('of')}")
    except OSError:
        pass
    return 0


def main(argv):
    if "--eval" in argv:
        i = argv.index("--eval"); out = argv[argv.index("--out") + 1]
        _write(out, evaluate(argv[i + 1])); return 0
    by = argv[argv.index("--by") + 1] if "--by" in argv else "cli"
    if "--apply" in argv:
        return apply(argv[argv.index("--apply") + 1], by=by)
    if "--rollback" in argv:
        return rollback(argv[argv.index("--rollback") + 1], by=by)
    if "--pending" in argv or "--status" in argv or not argv:
        return status()
    print(__doc__); return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
