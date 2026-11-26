"""sc_autorerun.py <league> <event> - automatic re-run when confirmed lineups post (approved 2026-10-18, the owner).

Started (detached) by the updater's lineups job right after it writes both clubs' pretip.json. Runs the normal
menu flow (N-sim + coached game) and appends ONE new pre-match row, kind "prematch_confirmed_auto", to
logs/predictions/prematch_<kickoff date>.jsonl. Earlier rows are never touched.
Never logs after kickoff: the kickoff is checked before the run and again before writing; a run that finishes
after kickoff is dropped (noted in updater.log only). One row per event (lock + existing-row check)."""
import json, os, sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import sc_common as C

KIND = "prematch_confirmed_auto"


def _log(msg):
    C.log(f"autorerun: {msg}", "updater.log")


def _done(path, ev):
    if not path.exists():
        return False
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if str(r.get("event")) == str(ev) and r.get("kind") == KIND:
            return True
    return False


def run(league, ev):
    import sc_match as SM, sc_flow as F, sc_markets as K, sc_model as M
    f = next((x for x in SM.fixtures(league, 2, start=C.now_et() - __import__("datetime").timedelta(hours=3))
              if str(x["event"]) == str(ev)), None)
    if not f:
        _log(f"{league} {ev}: fixture not found"); return 1
    out = C.LOGS / "predictions" / f"prematch_{f['date'].strftime('%Y%m%d')}.jsonl"
    lock = C.LOGS / "predictions" / f".autorerun_{ev}.lock"
    if _done(out, ev):
        _log(f"{ev}: already logged"); return 0
    if C.now_et() >= f["date"]:
        _log(f"{ev}: kickoff passed, not run"); return 0
    lock.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY); os.close(fd)
    except FileExistsError:
        _log(f"{ev}: another run in progress"); return 0
    try:
        pkt = F.run_sim(f["league"], f["home"], f["away"], f["away_league"], f["event"], f["date"], f["comp"], f["knockout"],
                        first_leg=f.get("first_leg"), neutral=f.get("neutral"), label=f.get("comp_label"), slug=f.get("slug"))
        if not all((pkt.get("lineups") or {}).get(s) for s in ("home", "away")):
            _log(f"{ev}: lineups not both confirmed in the sim, not logged"); return 0
        try:
            co = F.coach_match(pkt)
        except Exception as e:                          # noqa: BLE001
            co = None; _log(f"{ev}: coached game failed {type(e).__name__}")
        try:
            mk = K.odds(f["league"], pkt["home_name"], pkt["away_name"], f["date"], f["comp"])
        except Exception as e:                          # noqa: BLE001
            mk = {"error": type(e).__name__}
        if C.now_et() >= f["date"]:
            _log(f"{ev}: finished after kickoff, dropped (never logged as pre-match)"); return 0
        mc = pkt["sim"]; m = mc["mean"]; prep = pkt["_prep"]
        xi = {}
        for s in ("home", "away"):
            x, _b, form = M.pick_xi(prep[s], lineup=prep["lineups"].get(s))
            xi[s] = {"formation": form, "players": [p["name"] for p in x]}
        rec = {"ts": C.now_et().isoformat(), "kind": KIND, "auto": True, "league": league, "event": str(ev),
               "kickoff_et": pkt["kickoff_et"], "home": pkt["home_name"], "away": pkt["away_name"],
               "abbr": [pkt["home_abbr"], pkt["away_abbr"]], "lineups_confirmed": pkt["lineups"], "sims": mc["sims"],
               "p": [mc["home_win"], mc["draw"], mc["away_win"]], "xg": [m["home_xg"], m["away_xg"]],
               "goals": [m["home_goals"], m["away_goals"]], "top5": mc["top_scores"][:5], "btts": mc["btts"], "over25": mc["over25"],
               "scorers": {s: [(r["name"], r["anytime"]) for r in sorted(mc["players"][s], key=lambda r: -r["anytime"])[:4]] for s in ("home", "away")},
               "xi": xi, "formations": pkt.get("formations"), "sim_card": pkt.get("card"), "market": mk, "packet": pkt["path"]}
        if co:
            mt = co["match"]
            rec["coached"] = {"coaches": co.get("coaches"), "score": mt["score"],
                              "scorers": {s: F._scorers_txt(mt, s) for s in ("home", "away")},
                              "shape": {s: [mt[s].get("formation"), mt[s].get("formation_end")] for s in ("home", "away")},
                              "card": co.get("card")}
            rec["coached_packet"] = co.get("path")
        C.append_jsonl(out, rec)
        _log(f"{ev}: logged {KIND} {rec['p']}")
        return 0
    finally:
        try:
            lock.unlink()
        except OSError:
            pass


def spawn(league, ev):
    """Detached child so the lineups job returns at once (Windows: no console, survives the job)."""
    import subprocess
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000   # DETACHED | NEW_PROCESS_GROUP | NO_WINDOW
    else:
        kw["start_new_session"] = True
    subprocess.Popen([sys.executable, "-B", str(HERE / "sc_autorerun.py"), league, str(ev)], cwd=str(HERE),
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, **kw)


if __name__ == "__main__":
    sys.exit(run(sys.argv[1], sys.argv[2]))
