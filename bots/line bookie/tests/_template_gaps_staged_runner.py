import json
import sys
import traceback
from pathlib import Path

ST = Path(__file__).resolve().parent
sys.path.insert(0, str(ST))
sys.path.insert(0, str(ST / "basketball" / "micro"))
sys.path.insert(0, str(ST / "soccer" / "micro"))
sys.path.insert(0, str(ST / "weather" / "micro"))
out = {"ok": True, "errors": []}


def step(name, fn):
    try:
        out[name] = fn()
    except Exception as ex:
        out["ok"] = False
        out["errors"].append("%s: %s: %s" % (name, type(ex).__name__, ex))
        traceback.print_exc()


def help_import():
    import importlib
    import line_bookie as A
    B = importlib.import_module("line_bookie")
    return {"same": A is B, "root": str(A.ROOT), "exec": False}


def nba():
    import jgame
    teams = ST / "basketball" / "data" / "teams"
    if not (teams / "celtics" / "team.json").is_file():
        return {"skipped": "celtics fixture missing"}
    hpb = jgame.load_playbook("celtics", roster="current")
    apb = jgame.load_playbook("hornets", roster="current")
    lg = jgame.league_context(["celtics", "hornets"])
    result = jgame.simulate_game(
        hpb, apb, lg, sims=2, seed=7, game_date="2026-11-06", apply_coaches=False
    )
    keys = ((result.get("player_runs") or {}).get("keys") or [])
    return {"error": result.get("error"), "keys_head": keys[:6], "has_min": "min" in keys}


def soccer():
    import soccer_dixon_coles as DC
    import sc_flow
    mat = DC.score_matrix(1.2, 1.0, -0.1)
    summary = DC.summarize_matrix(mat)
    return {
        "matrix_rows": len(mat),
        "p_home": summary.get("p_home") if isinstance(summary, dict) else None,
        "summary_keys": sorted(summary)[:12] if isinstance(summary, dict) else type(summary).__name__,
        "sc_flow": getattr(sc_flow, "__file__", ""),
    }


def weather():
    import wx_packets as WP
    C = WP.sim_cfg()
    return {"keys": sorted(list(C))[:12], "has_clip": "prob_clip" in C}


def app_flow():
    import line_bookie as LB
    folder = ST / "pkt"
    folder.mkdir()
    adopted = LB.adoption_persist(
        folder,
        {"box_home": [{"name": "Tatum", "pts": 25}], "box_away": [{"name": "Ball", "pts": 18}]},
        source="agent",
        note="staged",
    )
    loaded = LB.adoption_load(folder)
    prop = LB.persist_proposal(
        folder,
        {"parlays": [{"size": 2, "legs": [{"player": "Tatum", "stat": "pts", "desired_threshold": 20}]}]},
        source="agent",
    )
    pkt = {
        "game_key": "nba:TEST",
        "dir": str(folder),
        "box_home": [{"name": "Tatum", "pts": 24.2, "min": 34}],
        "box_away": [{"name": "Ball", "pts": 18.0, "min": 30}],
        "prediction_lock": {"sha256": "abc123lockedprediction"},
    }
    req = {
        "id": "staged-dry",
        "type": "order",
        "packet": pkt,
        "proposal": {
            "candidates": [{"player": "Tatum", "team_side": "home", "stat": "pts", "desired_threshold": 20}]
        },
    }
    dry = {
        "id": "staged-dry",
        "status": "resting",
        "count": 2,
        "dry_run": True,
        "received": req,
        "result": {"ok": True, "order": {"status": "resting", "remaining_count": 2}},
    }
    LB.attach_locked_sheet(dry, req)
    filled = {
        "id": "staged-fill",
        "status": "filled",
        "count": 2,
        "filled_count": 2,
        "remaining_count": 0,
        "dry_run": False,
        "received": req,
        "result": {"ok": True, "order": {"status": "filled", "remaining_count": 0}},
    }
    info_dry = LB.classify_receipt(dry)
    info_fill = LB.classify_receipt(filled)
    autopsy = {
        "kind": "autopsy",
        "game_key": "nba:TEST",
        "tickets_graded": [],
        "sim_vs_actual": {},
        "summary": {},
    }
    actual = {
        "home": 109,
        "away": 111,
        "box": {
            "home": [{"name": "Tatum", "pts": 18, "min": 28}],
            "away": [{"name": "Ball", "pts": 20, "min": 30}],
        },
    }
    LB.attach_analysis(autopsy, pkt, actual, [])
    return {
        "adopt_rev": adopted.get("revision"),
        "loaded_pts": loaded["adopted"]["box_home"][0]["pts"],
        "proposal_in_folder": Path(prop["path"]).is_file() and str(prop["path"]).startswith(str(folder)),
        "sheet_status": (dry.get("projection_sheet") or {}).get("status"),
        "both_layers": bool(((dry.get("projection_sheet") or {}).get("layers") or {}).get("raw_mc")),
        "dry_status": info_dry.get("status"),
        "filled_status": info_fill.get("status"),
        "filled_is_filled": bool((info_fill.get("fill_exposure") or {}).get("filled"))
        or info_fill.get("status") == "placed",
        "autopsy_layers": "layer_comparison" in autopsy,
        "lock_free": LB.lock_owner() is None,
        "stop_rc": LB.request_stop(),
    }


step("import", help_import)
step("nba", nba)
step("soccer", soccer)
step("weather", weather)
step("app_flow", app_flow)
print(json.dumps(out))
if not out["ok"]:
    raise SystemExit(1)
