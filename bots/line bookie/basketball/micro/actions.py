#!/usr/bin/env python3
"""
actions.py - the coach calls basketball. This file turns that into dials.

THE PROBLEM WITH DIALS
  Brain 2 has been asking a model to emit twelve multipliers. It works, but it is the wrong
  interface twice over. A model reasons better about "hunt the roll man" than about
  {"play_mix": {"PRRollman": 1.35}}, and a log of twelve numbers tells you nothing about what
  the coach was thinking. Worse, free-form dials let a model spray every knob at once and
  call it a game plan.

  So: the coach picks ACTIONS from a fixed vocabulary. A compiler that lives here - not in the
  model - turns them into bounded dials. Three things fall out of that:

    1. The model reasons in basketball and the log reads like a game plan.
    2. Every clamp guarantee survives, because the model never touches a dial directly. The
       worst a bad call can do is a legal, in-bounds adjustment.
    3. The action->number mapping is OURS, auditable in one file, and identical for grok and
       gork - so the comparison stays honest.

WHAT IS DELIBERATELY NOT HERE
  foul_to_stop_the_clock, hack-a-shooter, intentional fouls: the engine has no free throws as
  a distinct event and no foul counts, so a foul action would be theatre. Not offered.
  Adding it means adding an FT event to the possession loop first.
"""

import jgame as J

BOUND = J.PLAY_DIAL_BOUNDS[0], J.PLAY_DIAL_BOUNDS[1]


def _bump(d, side_key, key, val, mult=True):
    tgt = d.setdefault(side_key, {}) if side_key else d
    if isinstance(tgt.get(key), dict) or isinstance(val, dict):
        sub = tgt.setdefault(key, {})
        for k, v in val.items():
            sub[k] = sub.get(k, 1.0) * v
    else:
        tgt[key] = (tgt.get(key, 1.0) * val) if mult else val


# ── the vocabulary ───────────────────────────────────────────────────────────
# Each entry: (what it means, how hard it pulls). Emphasis is optional and scales the pull;
# it is itself clamped so "emphasis": 99 does not become a cheat code.
ACTIONS = {
    # -- play calling ---------------------------------------------------------
    "run_play":        {"args": ("play",),   "doc": "call this action more often"},
    "stop_running":    {"args": ("play",),   "doc": "get away from this action"},
    # -- personnel ------------------------------------------------------------
    "feature":         {"args": ("player",), "doc": "more shots for him"},
    "take_him_out_of_it": {"args": ("player",), "doc": "fewer shots for him"},
    "play_him_more":   {"args": ("player",), "doc": "more minutes"},
    "bench":           {"args": ("player",), "doc": "he does not play the rest of the way"},
    # -- tempo ----------------------------------------------------------------
    "push_pace":       {"args": (), "doc": "more possessions for both teams"},
    "slow_it_down":    {"args": (), "doc": "fewer possessions, shorten the game"},
    # -- shot profile ---------------------------------------------------------
    "hunt_threes":     {"args": (), "doc": "shift the shot mix out to the line"},
    "attack_the_rim":  {"args": (), "doc": "shift the shot mix inside"},
    # -- care ------------------------------------------------------------------
    "value_the_ball":  {"args": (), "doc": "fewer turnovers"},
    "gamble_for_more": {"args": (), "doc": "accept turnovers to create"},
    "crash_the_glass": {"args": (), "doc": "chase offensive boards"},
    "get_back":        {"args": (), "doc": "give up the offensive glass to set the defense"},
    # -- defense ---------------------------------------------------------------
    "lock_in":         {"args": (), "doc": "tighten up defensively - THEY score less"},
    "sell_out_offense": {"args": (), "doc": "trade defense for your own offense"},
    # -- execution -------------------------------------------------------------
    "execute":         {"args": (), "doc": "cleaner sets, small efficiency gain"},
    "ride_it_out":     {"args": (), "doc": "no change - a real and often correct call"},
}

_PULL = {                       # base strength before emphasis
    "run_play": 1.35, "stop_running": 0.70,
    "feature": 1.20, "take_him_out_of_it": 0.78, "play_him_more": 1.20,
    "push_pace": 1.05, "slow_it_down": 0.955,
    "hunt_threes": 1.15, "attack_the_rim": 0.87,
    "value_the_ball": 0.90, "gamble_for_more": 1.10,
    "crash_the_glass": 1.12, "get_back": 0.90,
    "lock_in": 1.04, "sell_out_offense": 0.965,
    "execute": 1.025,
}


def _emph(a, lo=0.5, hi=1.6):
    e = a.get("emphasis")
    try:
        e = float(e)
    except (TypeError, ValueError):
        return 1.0
    return max(lo, min(hi, e))


def compile_actions(actions, side="home"):
    """actions -> a dial fragment for ONE side. Never raises; unknown calls are reported.

    Returns (dials_for_that_side, game_level_dials, notes). jgame.clamp_dials still runs
    afterwards, so this cannot produce an out-of-bounds value even if the pulls were wrong.
    """
    out, game, notes, unknown = {}, {}, [], []
    for a in (actions or []):
        if not isinstance(a, dict):
            continue
        call = str(a.get("call") or "").strip()
        if call not in ACTIONS:
            if call:
                unknown.append(call)
            continue
        k = _PULL.get(call, 1.0)
        e = _emph(a)
        # scale the DEVIATION from 1.0 by emphasis, so emphasis never flips a call's sign
        pull = 1.0 + (k - 1.0) * e

        if call in ("run_play", "stop_running"):
            play = a.get("play")
            if not play:
                notes.append(f"{call} with no play named - ignored"); continue
            _bump(out, None, "play_mix", {str(play): pull})
            notes.append(f"{'more' if pull > 1 else 'less'} {play}")
        elif call in ("feature", "take_him_out_of_it"):
            who = a.get("player")
            if not who:
                notes.append(f"{call} with no player named - ignored"); continue
            _bump(out, None, "usage_mult", {str(who): pull})
            notes.append(f"{'feature' if pull > 1 else 'de-emphasise'} {who}")
        elif call == "play_him_more":
            who = a.get("player")
            if not who:
                notes.append("play_him_more with no player - ignored"); continue
            _bump(out, None, "min_mult", {str(who): pull})
            notes.append(f"more minutes for {who}")
        elif call == "bench":
            who = a.get("player")
            if not who:
                notes.append("bench with no player - ignored"); continue
            out.setdefault("min_mult", {})[str(who)] = 0.0
            notes.append(f"bench {who}")
        elif call in ("push_pace", "slow_it_down"):
            game["pace_mult"] = game.get("pace_mult", 1.0) * pull
            notes.append("push the pace" if pull > 1 else "slow it down")
        elif call in ("hunt_threes", "attack_the_rim"):
            _bump(out, None, "three_rate_mult", pull)
            notes.append("hunt threes" if pull > 1 else "attack the rim")
        elif call in ("value_the_ball", "gamble_for_more"):
            _bump(out, None, "tov_mult", pull)
            notes.append("value the ball" if pull < 1 else "gamble for more")
        elif call in ("crash_the_glass", "get_back"):
            _bump(out, None, "oreb_mult", pull)
            notes.append("crash the glass" if pull > 1 else "get back on defense")
        elif call in ("lock_in", "sell_out_offense"):
            _bump(out, None, "def_mult", pull)
            notes.append("lock in defensively" if pull > 1 else "sell out for offense")
        elif call == "execute":
            _bump(out, None, "eff_mult", pull)
            notes.append("cleaner execution")
        elif call == "ride_it_out":
            notes.append("no change")
    if unknown:
        notes.append("not in the vocabulary, ignored: " + ", ".join(sorted(set(unknown))))
    return out, game, notes


def describe(actions):
    _, _, notes = compile_actions(actions)
    return "; ".join(notes) if notes else "no change"


# ── the text the model is given ──────────────────────────────────────────────
def vocabulary_text(play_types=None):
    plays = ", ".join(play_types or J.PLAY_TYPES)
    lines = [
        "You do not set numbers. You CALL PLAYS. Return a list of actions and the simulator",
        "converts them into bounded adjustments - so you can reason about basketball and stop",
        "thinking about multipliers.",
        "",
        '{"actions": [{"call": "run_play", "play": "PRRollman", "emphasis": 1.2},',
        '             {"call": "feature", "player": "Victor Wembanyama"},',
        '             {"call": "lock_in"}],',
        ' "reasoning": "one or two sentences - the actual basketball reason"}',
        "",
        "emphasis is optional, 0.5 to 1.6, and scales how hard the call pulls. It cannot flip",
        "a call's direction and it cannot exceed the engine's bounds.",
        "",
        "THE VOCABULARY",
    ]
    for name, spec in ACTIONS.items():
        args = ("  needs: " + ", ".join(spec["args"])) if spec["args"] else ""
        lines.append(f"  {name:<21} {spec['doc']}{args}")
    lines += [
        "",
        f"play names: {plays}",
        "",
        "Two or three calls is a game plan. Ten is noise - the pulls multiply and you will end",
        "up clamped anyway. 'ride_it_out' is a real answer; the baseline is already calibrated,",
        "so change something only when the packet gives you a reason.",
        "",
        "Not available: fouling. The engine has no free throws as a separate event, so an",
        "intentional-foul call would do nothing. Do not ask for it.",
    ]
    return "\n".join(lines)
