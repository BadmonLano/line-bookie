#!/usr/bin/env python3
"""500 uncoached sims, then one coached game. Writes the agent package. Does not message anyone."""
import json
import os
import sys
import traceback
from pathlib import Path

os.chdir(Path(__file__).resolve().parent)
sys.path.insert(0, str(Path(__file__).resolve().parent))

import jgame as J
import jengine as sim
import court as COURT
import lineup_rest as LR
import narrative
import brain2

from line_bookie import P as _P
OUT_DIR = _P.packets_basketball / "opening_night_2026"
OUT_PATH = OUT_DIR / "agent_package_20260930.json"
SIM_DIR = OUT_DIR / "sim_expectation"

GAMES = [
    {
        "key": "bos_det",
        "home": "pistons",
        "away": "celtics",
        "date": "2026-10-20",
        "tip": "3:00 PM ET",
        "away_abbr": "BOS",
        "home_abbr": "DET",
    },
    {
        "key": "phi_ny",
        "home": "knicks",
        "away": "sixers",
        "date": "2026-10-20",
        "tip": "7:00 PM ET",
        "away_abbr": "PHI",
        "home_abbr": "NY",
    },
    {
        "key": "okc_sa",
        "home": "spurs",
        "away": "thunder",
        "date": "2026-10-21",
        "tip": "9:30 PM ET Oct 20",
        "away_abbr": "OKC",
        "home_abbr": "SA",
    },
]


class CoachCallFailed(RuntimeError):
    def __init__(self, side, meta):
        self.side = side
        self.meta = meta
        super().__init__(meta.get("error") or "coach call failed")


def _names(rows):
    out = []
    for row in rows or []:
        if isinstance(row, dict):
            name = row.get("name")
        else:
            name = str(row)
        if name:
            out.append(name)
    return out


def _box_line(row):
    return {
        "name": row.get("name"),
        "MIN": row.get("min"),
        "PTS": row.get("pts"),
        "REB": row.get("reb"),
        "AST": row.get("ast"),
        "STL": row.get("stl"),
        "BLK": row.get("blk"),
        "TO": row.get("tov"),
        "FG": f"{row.get('fgm')}-{row.get('fga')}",
        "3PT": f"{row.get('tpm')}-{row.get('tpa')}",
        "FT": f"{row.get('ftm')}-{row.get('fta')}",
        "OR": row.get("oreb"),
        "FL": row.get("fl"),
        "pm": row.get("pm"),
    }


def _dist(block):
    return {
        "mean": block.get("mean"),
        "std": block.get("std"),
        "p5": block.get("p5"),
        "p95": block.get("p95"),
    }


def expectation_block(game, result, hpb, apb):
    return {
        "label": "500 uncoached possession sims. No live coach dials.",
        "sims": result.get("sims"),
        "date": game["date"],
        "tip": game["tip"],
        "home_away": {"home": game["home"], "away": game["away"]},
        "possessions_per_team": result.get("n_poss"),
        "home_score": _dist(result["home"]),
        "away_score": _dist(result["away"]),
        "margin_home_minus_away": _dist(result["margin"]),
        "total": _dist(result["total"]),
        "win_prob_home": result.get("win_prob_home"),
        "injuries_out": {
            "home": hpb.get("sat_out") or [],
            "away": apb.get("sat_out") or [],
        },
        "day_to_day_still_playing": {
            "home": hpb.get("dtd_kept") or [],
            "away": apb.get("dtd_kept") or [],
        },
        "rest": {
            "home": (result.get("minutes_home") or {}).get("rest"),
            "away": (result.get("minutes_away") or {}).get("rest"),
        },
        "box_home": [_box_line(r) for r in result.get("lines_home") or []],
        "box_away": [_box_line(r) for r in result.get("lines_away") or []],
        "coaching_goal": (
            "Win the game. This block is what the uncoached sim expects. "
            "It is not a played result and not a number to copy into a dial."
        ),
    }


def _call_view(meta, spec, side):
    return {
        "ok": not meta.get("error"),
        "spec": spec,
        "side": side,
        "model": meta.get("model"),
        "seconds": meta.get("seconds"),
        "cached": bool(meta.get("cached")),
        "error": meta.get("error"),
        "hard_fail": bool(meta.get("hard_fail")),
        "called": meta.get("called"),
        "reasoning": meta.get("reasoning"),
    }



def store_expectation(game, exp):
    """Write the 500-sim packet the coaches digest. Not the coached game."""
    SIM_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "what": "500 uncoached sims. Score distribution and player box. The coaches digest this. Not a coached result.",
        "key": game["key"],
        "date": game["date"],
        "tip": game["tip"],
        "home": game["home"],
        "away": game["away"],
        "home_abbr": game["home_abbr"],
        "away_abbr": game["away_abbr"],
        "packet": exp,
    }
    path = SIM_DIR / (game["key"] + ".json")
    path.write_text(json.dumps(payload, indent=1, default=str), encoding="utf-8")
    print(f"  stored 500-sim packet {path}", flush=True)
    return path


def _coached_box_ok(rows, score):
    if not isinstance(rows, list) or len(rows) < 8:
        n = 0 if not isinstance(rows, list) else len(rows)
        return False, f"only {n} player lines"
    need = ("min", "pts", "reb", "ast", "stl", "blk", "tov", "fgm", "fga", "tpm", "tpa", "ftm", "fta", "oreb", "fl")
    for row in rows:
        missing = [k for k in need if k not in row]
        if missing:
            return False, "line missing " + ",".join(missing)
    pts = sum(int(r.get("pts") or 0) for r in rows)
    mins = sum(float(r.get("min") or 0) for r in rows)
    if pts != int(score):
        return False, f"player points {pts} != team score {score}"
    if mins < 200:
        return False, f"minutes sum {mins:.1f} too small to be a full game"
    return True, "ok"


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    calls = []
    real_get = brain2.get_dials

    def wrapped(packet, *args, **kwargs):
        D, meta = real_get(packet, *args, **kwargs)
        calls.append(_call_view(meta, kwargs.get("spec"), kwargs.get("side")))
        return D, meta

    brain2.get_dials = wrapped
    cfg = sim.load_teams_config()
    lg = J.league_context(list(cfg.keys()))
    package = {
        "what": "The agent package. Not sent. 500 uncoached sims, then one coached game.",
        "home_coach": "grok",
        "away_coach": "gork",
        "games": [],
        "stopped": None,
    }

    def flush():
        OUT_PATH.write_text(json.dumps(package, indent=1, default=str), encoding="utf-8")

    for game in GAMES:
        print(f"\n=== 500 uncoached  {game['away']} at {game['home']}  {game['date']} ===", flush=True)
        hpb = J.load_playbook(game["home"])
        apb = J.load_playbook(game["away"])
        if not hpb["players"] or not apb["players"]:
            package["stopped"] = f"missing players for {game['key']}"
            flush()
            print(package["stopped"])
            return 1
        narr = narrative.build_packet(game["home"], game["away"], game["date"])
        result = J.simulate_game(
            hpb, apb, lg, sims=500, seed=0, playoff=False, cup=False,
            game_date=game["date"], intensity=narr, apply_coaches=False,
        )
        if result.get("error"):
            package["stopped"] = result["error"]
            flush()
            print(result["error"])
            return 1
        card = LR.scorecard(game["home"], game["away"], result)
        LR.append_closing_line(game["home"], game["away"], game["date"], result, card)
        exp = expectation_block(game, result, hpb, apb)
        store_expectation(game, exp)
        print(
            f"  500 mean {game['away_abbr']} {result['away']['mean']} @ "
            f"{game['home_abbr']} {result['home']['mean']}  "
            f"margin {result['margin']['mean']} total {result['total']['mean']} "
            f"poss {result['n_poss']}",
            flush=True,
        )
        entry = {
            "key": game["key"],
            "date": game["date"],
            "tip": game["tip"],
            "home": game["home"],
            "away": game["away"],
            "expectation_500": {
                "home_mean": result["home"]["mean"],
                "away_mean": result["away"]["mean"],
                "home_std": result["home"]["std"],
                "away_std": result["away"]["std"],
                "home_p5": result["home"]["p5"],
                "home_p95": result["home"]["p95"],
                "away_p5": result["away"]["p5"],
                "away_p95": result["away"]["p95"],
                "margin_mean": result["margin"]["mean"],
                "margin_std": result["margin"]["std"],
                "total_mean": result["total"]["mean"],
                "total_std": result["total"]["std"],
                "possessions": result["n_poss"],
                "win_prob_home": result["win_prob_home"],
            },
            "coached_game": None,
            "api_calls": [],
        }
        before = len(calls)
        print("  asking Grok (home) and Gork (away) with the 500-sim packet", flush=True)
        try:
            dials, info = J.resolve_head_coaches(
                game["home"], game["away"],
                home_spec="xai:grok", away_spec="xai:gork",
                use_cache=False, playoff=False, cup=False,
                home_out=_names(hpb.get("sat_out")),
                away_out=_names(apb.get("sat_out")),
                rest=exp["rest"],
                game_date=game["date"],
                sim_expectation=exp,
            )
        except Exception as e:
            entry["api_calls"] = calls[before:]
            entry["pregame_error"] = f"{type(e).__name__}: {e}"
            package["games"].append(entry)
            package["stopped"] = entry["pregame_error"]
            flush()
            print(entry["pregame_error"])
            return 1
        entry["api_calls"] = calls[before:]
        entry["home_staff"] = info.get("home_staff") or []
        entry["away_staff"] = info.get("away_staff") or []
        entry["pregame"] = info.get("coach_calls") or {}
        hard = bool(info.get("hard_fail")) or any(
            (c.get("hard_fail") for c in entry["api_calls"])
        )
        failed = [c for c in entry["api_calls"] if not c.get("ok")]
        if failed:
            entry["coached_game"] = None
            entry["coached_skipped"] = "pregame coach call failed; no coached score"
            package["games"].append(entry)
            flush()
            err = failed[0].get("error")
            print(f"  PREGAME FAILED {err}", flush=True)
            if hard:
                package["stopped"] = f"hard API failure on {game['key']}: {err}"
                flush()
                return 2
            continue

        def on_error(side, meta):
            raise CoachCallFailed(side, meta)

        print("  one coached game", flush=True)
        court_before = len(calls)
        try:
            court = COURT.Court(
                hpb, apb, lg, playoff=False, cup=False, game_date=game["date"],
                seed=20261020, dials=dials, quiet=True,
            )
            played = court.play(COURT.make_coach(
                "xai:grok", "xai:gork",
                on_error=on_error,
                packet_extra={"sim_expectation": exp},
            ))
        except CoachCallFailed as e:
            entry["api_calls"] = calls[before:]
            entry["coached_game"] = None
            entry["coached_skipped"] = f"timeout coach failed ({e.side}): {e}"
            package["games"].append(entry)
            flush()
            print(f"  TIMEOUT FAILED {e.side}: {e}", flush=True)
            if e.meta.get("hard_fail"):
                package["stopped"] = f"hard API failure on {game['key']} timeout {e.side}: {e}"
                flush()
                return 2
            continue
        except Exception as e:
            entry["api_calls"] = calls[before:]
            entry["coached_game"] = None
            entry["coached_skipped"] = f"{type(e).__name__}: {e}"
            package["games"].append(entry)
            package["stopped"] = entry["coached_skipped"]
            flush()
            traceback.print_exc()
            return 1
        entry["api_calls"] = calls[before:]
        hard_to = any(c.get("hard_fail") for c in calls[court_before:])
        bad_to = [c for c in calls[court_before:] if not c.get("ok")]
        if bad_to or hard_to:
            entry["coached_game"] = None
            entry["coached_skipped"] = "a coach call during the game failed; score not used"
            package["games"].append(entry)
            flush()
            if hard_to:
                package["stopped"] = f"hard API failure during {game['key']}"
                flush()
                return 2
            continue
        ok_h, why_h = _coached_box_ok(played["lines_home"], played["score"]["home"])
        ok_a, why_a = _coached_box_ok(played["lines_away"], played["score"]["away"])
        if not (ok_h and ok_a):
            entry["api_calls"] = calls[before:]
            entry["coached_game"] = None
            entry["coached_skipped"] = f"coached box incomplete home={why_h} away={why_a}"
            package["games"].append(entry)
            package["stopped"] = entry["coached_skipped"]
            flush()
            print("  BOX INCOMPLETE " + entry["coached_skipped"], flush=True)
            return 1
        entry["coached_game"] = {
            "home_coach": "grok",
            "away_coach": "gork",
            "away_score": played["score"]["away"],
            "home_score": played["score"]["home"],
            "total": played["total"],
            "margin_home_minus_away": played["margin"],
            "winner": played["winner"],
            "quarters": played["quarters"],
            "overtimes": played["overtimes"],
            "timeouts_used": played["timeouts_used"],
            "timeout_log": played["timeout_log"],
            "lines_home": played["lines_home"],
            "lines_away": played["lines_away"],
        }
        package["games"].append(entry)
        flush()
        print(
            f"  COACHED {game['away_abbr']} {played['score']['away']} @ "
            f"{game['home_abbr']} {played['score']['home']}",
            flush=True,
        )

    package["stopped"] = None
    flush()
    print(f"\npackage {OUT_PATH}", flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
