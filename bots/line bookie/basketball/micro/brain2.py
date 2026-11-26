#!/usr/bin/env python3
"""
brain2.py — BRAIN 2. The LLM coach that sits on top of the possession engine.

WHY THIS EXISTS
  Brain 1 (jengine/jgame) validated across two playoff series: total bias +9.3 and -1.5,
  uncertainty roughly calibrated. But it prints ~214 every single game while real games ranged
  185-241. It is unbiased and blind. That is the ceiling of season-average weights: nothing in
  a season mean knows that tonight is a 58-minute rock fight or that a starter is out.

  Brain 2's whole job is DISCRIMINATION -- making tonight's number different from the average
  night, using pre-game context the weights cannot see.

THE HARD RULE
  Brain 2 never invents a number. It returns MULTIPLIERS on Brain 1's data-derived quantities,
  every one hard-clamped in jgame.clamp_dials(). If the model errors, times out, returns prose,
  or hallucinates a stat line, every dial falls back to 1.0 and the engine runs exactly as it
  does today. Brain 1 stays ground truth. Brain 2 moves dials.

FALSIFIABILITY
  Every dial set is returned with the model's stated reason and cached to disk. Run
  `predict.py --brain2 <provider>` against a played series and compare MAE / winner% to the
  --brain2 off baseline. If Brain 2 does not beat `heuristic`, and `heuristic` does not beat
  `off`, it is decoration and we delete it.

PROVIDERS
  off        no call, all dials 1.0                        (the control)
  heuristic  no network, deterministic rules from the packet (the baseline to beat)
  ollama     Ollama Cloud       OLLAMA_API_KEY   (default model gpt-oss:120b)
  xai        Grok               XAI_API_KEY / GROK_API_KEY / THEXAIAPI_KEY
             default grok-4.7. `--models` asks the API what it actually serves;
             override with XAI_MODEL= in .env or --model on the command line.
  openai     any OpenAI-shaped endpoint  LLM_BASE_URL + LLM_API_KEY

USAGE
  python brain2.py --providers
  python brain2.py --packet spurs knicks --playoff --game-no 3
  python brain2.py --dials  spurs knicks --playoff --game-no 3 --provider heuristic
  python brain2.py --selftest
"""

import os
import sys
import json
import time
import hashlib
import urllib.request
import urllib.error
from pathlib import Path

import jengine as sim
import jgame as J
import actions as ACT

try:
    from line_bookie import P as _P
    CACHE_DIR = _P.brain2_cache
except ImportError:
    CACHE_DIR = Path(sim.KALSHI_DIR).parent / "cache" / "brain2"
# grok-4.6 is a reasoning model and a ~2,000-token pre-game packet regularly took longer
# than 90s. Every timeout then burned 3 attempts before failing, so one slow coach cost 4.5
# minutes of wall clock and returned neutral dials - an experiment that looks like it ran.
TIMEOUT = int(os.environ.get("BRAIN2_TIMEOUT", "240"))
MAX_RETRY = int(os.environ.get("BRAIN2_RETRIES", "1"))


# ── env ──────────────────────────────────────────────────────────────────────
def _dotenv_lookup(names):
    """os.environ first, then walk up looking for a .env. Same pattern as team_tracker."""
    for n in names:
        v = os.environ.get(n)
        if v:
            return v.strip().strip('"').strip("'")
    # WHERE TO LOOK. Walking up from cwd found workspace\bots\.env only because Kalshi
    # happens to sit inside workspace\bots today. Move the folder - or mount it somewhere
    # flat, which is exactly what happens on a phone - and the walk misses the key, the
    # provider silently falls back to neutral dials, and the run looks like it worked.
    # kalshi_paths already knows where the shared bots dir is regardless of layout, so ask it.
    here = Path.cwd().resolve()
    cands = [here, *here.parents, Path(__file__).resolve().parent]
    try:
        import line_bookie as _KP
        cands += [_KP.P.bots_dir, _KP.P.workspace, _KP.P.root]
    except Exception:
        pass
    seen = set()
    for d in cands:
        f = d / ".env"
        if f in seen or not f.exists():
            continue
        seen.add(f)
        try:
            for line in f.read_text(errors="ignore").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() in names:
                    return v.strip().strip('"').strip("'")
        except OSError:
            pass
    return None


PROVIDERS = {
    "off":       {"keys": [], "url": None, "model": None},
    "heuristic": {"keys": [], "url": None, "model": None},
    "ollama":    {"keys": ["OLLAMA_API_KEY", "OLLAMACLOUD_API_KEY"],
                  "url": "https://ollama.com/api/chat", "model": "gpt-oss:120b"},
    "xai":       {"keys": ["XAI_API_KEY", "GROK_API_KEY", "THEXAIAPI_KEY"],
                  "url": "https://api.x.ai/v1/chat/completions", "model": "grok-4.7"},
    "openai":    {"keys": ["LLM_API_KEY", "OPENAI_API_KEY"],
                  "url": None, "model": "gpt-4o-mini"},
    # coach matchups (providers.py): compact-brief pregame calls only (coach_brief.call_model)
    "anthropic": {"keys": ["ANTHROPIC_API_KEY", "CLAUDE_API_KEY"],
                  "url": "https://api.anthropic.com/v1/messages", "model": "claude-sonnet-4-5"},
}


def list_models(provider="xai"):
    """Ask the provider what it actually serves.

    Model IDs move. The default here was `grok-4` until xAI retired it, which would have
    surfaced as a 404 mid-run with the dials silently falling back to neutral - i.e. an
    experiment that looks like it ran and measured nothing. Check before spending.
    """
    import urllib.request
    cfg = PROVIDERS.get(provider) or {}
    key = _dotenv_lookup(cfg.get("keys") or [])
    if not key:
        return None, f"no API key for {provider}"
    base = _dotenv_lookup([f"{provider.upper()}_BASE_URL"]) or "https://api.x.ai/v1"
    url = base.rstrip("/").removesuffix("/chat/completions") + "/models"
    try:
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}"})
        with urllib.request.urlopen(req, timeout=30) as r:
            d = json.loads(r.read().decode())
    except Exception as e:                       # noqa: BLE001
        return None, f"{type(e).__name__}: {str(e)[:140]}"
    ids = sorted(m.get("id") for m in (d.get("data") or []) if m.get("id"))
    return ids, None


def provider_status():
    out = []
    for name, cfg in PROVIDERS.items():
        if not cfg["keys"]:
            out.append((name, True, "no key needed", cfg["model"]))
            continue
        k = _dotenv_lookup(cfg["keys"])
        out.append((name, bool(k), ("key found" if k else "missing " + "/".join(cfg["keys"])),
                    cfg["model"]))
    return out


# ── context packet ───────────────────────────────────────────────────────────
def _team_json(folder):
    return sim._load_json(sim.team_dir(folder) / "team.json", default={}) or {}


def _side_packet(folder, pb, out_names=None, rotation=None, mode=None):
    tj = _team_json(folder)
    rot = J.build_rotation(pb["players"], rotation if rotation is not None else J.PLAYOFF_ROTATION,
                           mode=mode)
    def _season_view(p):
        # blend.py: what the sim is actually using (blended) vs last season and this season
        b = p.get("blend") or {}
        pot = p.get("potential") or {}
        return {"basis": b.get("basis") or "prior", "prior_season": b.get("prior_season"),
                "games_this_season": b.get("cur_gp") or 0,
                "last_season": {k: (b.get("last_raw") or {}).get(k) for k in ("min", "usg", "ts")},
                "prior_used": {k: (b.get("prior_used") or {}).get(k) for k in ("min", "usg", "ts")},
                "blended_used": {"min": round(p.get("min") or 0, 1), "usg": round(p.get("usg") or 0, 3),
                                 "ts": round(p.get("ts") or 0, 3)},
                "this_season": ({k: (b.get("current") or {}).get(k) for k in ("min", "usg", "ts")}
                                if b.get("current") else None),
                "potential_phi": pot.get("phi"), "ceiling36": pot.get("ceiling36"),
                "slump_pull": (p.get("prior_adjust") or {}).get("slump_pull")}
    roster = [{"name": p["name"], "min": round(p["gmin"], 1), "usg": round(p["usg"], 3),
               "ts": round(p["ts"], 3) if p.get("ts") else None,
               "reb_pct": round(p["reb"], 3), "ast_pct": round(p["ast"], 3),
               "three_att_share": round(p["tas"], 2),
               "season_blend": _season_view(p)} for p in rot]
    ripple = []
    for r in (tj.get("onoff_ripple") or [])[:8]:
        ripple.append({"player": r.get("player"), "net_swing": r.get("net_swing"),
                       "on_share": r.get("on_share")})
    top_mix = sorted(((t, v) for t, v in (pb["off_freq"] or {}).items() if v),
                     key=lambda kv: -kv[1])[:8]
    return {
        "team": folder,
        "pace": pb["pace"], "off_rating": pb["off_rating"],
        "def_ppp_allowed": {k: v for k, v in list((pb["def_ppp"] or {}).items())[:6]},
        # off_ppp was loaded and never shown. A coach could see HOW OFTEN a team ran a play
        # but not what it was worth, which makes calling one impossible.
        "play_mix_top": [{"type": t, "poss_pct": v,
                          "my_ppp": (pb["off_ppp"] or {}).get(t)} for t, v in top_mix],
        "rotation": roster,
        "onoff_ripple": ripple,
        "record": tj.get("standings") or {},
        "ruled_out": sorted(out_names or []),
    }


def matchup_edge(off_pb, def_pb, lg_ppp):
    """Per play type: what I score running it vs what they give up defending it.

    edge > 0 means this action is worth more than usual against THIS opponent. This is the
    single most actionable thing in the packet and it was never computed - matchup_ppp() sat
    unused in jgame while the possession loop ignored play types entirely.
    """
    out = []
    for t, freq in sorted((off_pb["off_freq"] or {}).items(), key=lambda kv: -(kv[1] or 0)):
        o = (off_pb["off_ppp"] or {}).get(t)
        d = (def_pb["def_ppp"] or {}).get(t)
        l = (lg_ppp or {}).get(t)
        if not o:
            continue
        row = {"play": t, "i_run_it_pct": freq, "my_ppp": round(o, 3)}
        if d:
            row["they_allow_ppp"] = round(d, 3)
        if d and l:
            row["edge_vs_league"] = round(o * (d / l) - o, 3)
        out.append(row)
    return out[:8]


def build_packet(home, away, *, playoff=False, cup=False, rotation=None, game_no=None,
                 series_score=None, home_out=None, away_out=None, rest=None,
                 referees=None, market=None, note=None, anonymize=False,
                 roster="current", game_date=None, sim_expectation=None):
    """Everything Brain 2 is allowed to see.

    Pre-game facts, plus sim_expectation when the caller has already run the uncoached
    possession sims. That block is the expectation (mean, margin, total, possessions,
    score spread, box score). It is not a played result and it does not replace the
    rest of the packet.
    """
    # same rotation cap the sim will use for this mode (playoff 9, cup 10, regular 10; 0 = full)
    rotation = J._context_mults(bool(playoff), bool(cup) and not playoff, rotation)[3]
    _mode = "playoff" if playoff else ("cup" if cup else "regular")
    hpb, apb = J.load_playbook(home, roster=roster), J.load_playbook(away, roster=roster)
    try:
        _lgppp = J.league_context(list(sim.load_teams_config().keys()))["ppp"]
    except Exception:                               # noqa: BLE001
        _lgppp = {}
    pkt = {
        "task": "set pre-game dials for one NBA game",
        "context": {
            "playoff": bool(playoff),
            "cup": bool(cup) and not playoff,
            "game_no_in_series": game_no,
            "series_score": series_score,
            "rest_days": rest or {},
            "referee_crew": referees or [],
            "market": market or (_team_json(home).get("market_lines") or {}),
            "note": note,
            "date": game_date,
            "home_team": home,
            "away_team": away,
        },
        "home": _side_packet(home, hpb, home_out, rotation, _mode),
        "away": _side_packet(away, apb, away_out, rotation, _mode),
        "matchup_edge": {
            "home_offense_vs_away_defense": matchup_edge(hpb, apb, _lgppp),
            "away_offense_vs_home_defense": matchup_edge(apb, hpb, _lgppp),
        },
        "engine_baseline": {
            "note": "Brain 1 already applies pace, off/def rating, home court (+2.6), "
                    "playoff deflation and rotation shortening. Do NOT re-apply those."
                    + (" NBA Cup is half that playoff gap (pace 0.99, eff 0.9875) and is already applied."
                       if cup and not playoff else ""),
            "playoff_deflation_applied": bool(playoff),
            "cup_deflation_applied": bool(cup) and not playoff,
            "home_court_pts": J.HOME_COURT_PTS,
        },
    }
    if sim_expectation:
        pkt["sim_expectation"] = sim_expectation
        import plusminus as PM
        pkt["plusminus_context"] = {side: PM.context(sim_expectation.get("box_" + side), "uncoached_mc")
                                    for side in ("home", "away")}
        pkt["engine_baseline"]["uncoached_sim"] = (
            "sim_expectation is the uncoached possession sim (no coach dials). "
            "Mean, margin, total, possessions, score spread, and both box scores. "
            "Coach to win against that expectation. Do not paste it into a dial."
        )
    try:                                            # 2026-10-30 the owner greenlit: player tags + archetype -> coach
        import importlib.util as _iu
        _pt = Path(__file__).resolve().parents[2] / "player_tags.py"
        _sp = _iu.spec_from_file_location("player_tags", _pt); PT = _iu.module_from_spec(_sp); _sp.loader.exec_module(PT)
        prof = {}
        for side in ("home", "away"):
            names = [p.get("name") for p in (pkt[side].get("rotation") or []) if isinstance(p, dict)]
            prof[side] = [{"name": g["player"], "tags": g["tags"], "archetype": g.get("archetype"), "advice": g["advice"],
                           "notes": g.get("notes")} for g in PT.flags(names)]
        pkt["player_profiles"] = prof
        try:                                        # 2026-10-30 news_intake: verified narrative card -> coach
            import news_intake as NI
            _nc = NI.coach_block(home, away, game_date) or NI.coach_block(home, away)
            if _nc:
                pkt["narrative_card"] = _nc
                for side in ("home", "away"):
                    _pn = NI.player_news({x["name"] for x in prof[side]} | {p.get("name") for p in (pkt[side].get("rotation") or []) if isinstance(p, dict)}, home, away, game_date)
                    for x in prof[side]:
                        if _pn.get(x["name"]):
                            x["news"] = _pn[x["name"]]
        except Exception as _e:                     # noqa: BLE001
            pkt["narrative_card"] = {"error": type(_e).__name__}
        try:                                        # 2026-10-30 per-player tune sliders (player_sliders.py) -> coach sees them
            import player_sliders as PSL
            pkt["player_sliders"] = {s_: [{"name": c["name"], "sliders": {k: v for k, v in c["sliders"].items() if v != 1.0},
                                           "why": [x["why"] for x in c["factors"]]}
                                          for c in PSL.compute(pb_, game_date)["active"]]
                                     for s_, pb_ in (("home", hpb), ("away", apb))}
            pkt["player_sliders_note"] = ("Per-player tune already applied to the sim before it ran (injury body part, "
                                          "injury-prone, tags, recent form). Do not re-apply them as dials; coach around them.")
        except Exception as _e:                     # noqa: BLE001
            pkt["player_sliders"] = {"error": type(_e).__name__}
        pkt["context"]["back_to_back"] = {s_: bool((rest or {}).get(s_) == 0) for s_ in ("home", "away")} if isinstance(rest, dict) else None
    except Exception as e:                          # noqa: BLE001
        pkt["player_profiles"] = {"error": f"{type(e).__name__}: {e}"}
    if anonymize:
        pkt = _anonymize(pkt, home, away)
    return pkt


def _anonymize(pkt, home, away):
    """For clean backtests on games the model may have memorised. Strips identity, keeps shape."""
    s = json.dumps(pkt)
    m = {home: "TEAM_A", away: "TEAM_B"}
    for side, tag in (("home", "TEAM_A"), ("away", "TEAM_B")):
        for i, p in enumerate(pkt[side]["rotation"]):
            m[p["name"]] = f"{tag}_P{i+1}"
        for r in pkt[side]["onoff_ripple"]:
            if r.get("player") and r["player"] not in m:
                m[r["player"]] = f"{tag}_X{len(m)}"
    for k in sorted(m, key=len, reverse=True):
        s = s.replace(json.dumps(k)[1:-1], m[k])
    out = json.loads(s)
    out["_anonymized"] = True
    return out


# ── prompt ───────────────────────────────────────────────────────────────────
SYSTEM_GROK = """You are the coaching brain on top of a calibrated NBA possession simulator.

The simulator ("Brain 1") already knows season averages: pace, offensive and defensive rating,
play-type mix, every rotation player's usage / true shooting / rebound / assist rates, home
court advantage, and playoff deflation. It is UNBIASED but BLIND -- it projects nearly the same
total every night. Your job is the part it cannot see: what makes THIS game different.

You return ONLY multipliers on quantities Brain 1 already computed. You never state a score, a
stat line, a point total, or any absolute number. If the context gives you no reason to move a
dial, leave it at 1.0. Moving every dial to an extreme is worse than moving none.

Return ONE JSON object, no prose, no markdown fence, exactly this shape:

{
  "game": {"pace_mult": 1.0},
  "home": {"eff_mult": 1.0, "three_rate_mult": 1.0, "tov_mult": 1.0, "oreb_mult": 1.0,
           "usage_mult": {"Player Name": 1.0}, "min_mult": {"Player Name": 1.0},
           "play_mix": {"PRRollman": 1.0}},
  "away": {"eff_mult": 1.0, "three_rate_mult": 1.0, "tov_mult": 1.0, "oreb_mult": 1.0,
           "usage_mult": {"Player Name": 1.0}, "min_mult": {"Player Name": 1.0},
           "play_mix": {"PRRollman": 1.0}},
  "reasoning": "one or two sentences, the actual causal reason for each dial you moved"
}

Hard bounds (anything outside is clamped, so do not bother exceeding them):
  pace_mult 0.90-1.10   eff_mult 0.94-1.06   three_rate_mult 0.80-1.25
  tov_mult 0.85-1.15    oreb_mult 0.85-1.15
  usage_mult 0.60-1.40  min_mult 0.00-1.50   (min_mult 0.0 means the player does not play)
  play_mix 0.40-2.00 per play type

What the dials actually do:
  pace_mult        possessions for BOTH teams. Rock fight down, track meet up.
  eff_mult         that side's points per possession. Worth about +/-7 pts at the extreme.
  three_rate_mult  that side's shot MIX toward or away from three. Does not change the total.
  tov_mult         real cost: more turnovers means fewer points for that side, about -2.5 pts at 1.15.
  oreb_mult        reallocates missed-shot rebounds only. Does NOT move the scoreboard.
  usage_mult       shifts the shot pie between that side's players. Team total is unchanged --
                   this is how you say "they are hunting the mismatch" or "get him the ball".
  min_mult         playing time, and it decides who makes the rotation cut at all. Use 0.0 for
                   a ruled-out player and raise a teammate to absorb the minutes.
  play_mix         HOW OFTEN YOU CALL EACH ACTION. {"PRRollman": 1.4, "Isolation": 0.6}.
                   Renormalised afterwards, so this is a mix shift, not extra possessions.
                   This is the real play-calling lever and it DOES move the scoreboard:
                   `matchup_edge` in the packet tells you what each action is worth against
                   THIS defense. Running more of a 1.26-PPP roll man and less of an 0.88-PPP
                   ball handler is worth about five points. The ceiling is set by how good
                   that team's own plays are, so you still cannot invent points.

Play types available: Transition, Isolation, PRBallHandler, PRRollman, Postup, Spotup,
Handoff, Cut, OffScreen, OffRebound, Misc. Use the exact spelling.

Good reasons to move a dial: a play type with a real edge against this defense, a rotation
player ruled out, a short-handed side, back-to-back or
long rest, late in a series where defenses tighten and pace drops, a specific personnel
mismatch worth hunting, a referee crew that calls a loose or tight game, a market total that
disagrees sharply with a league-average night.

Bad reasons: narrative, momentum, "must-win", clutch reputation, or anything already in the
season averages. Those are priced in. Do not double-count them."""



# ── ACTION MODE (the default) ────────────────────────────────────────────────
# The dial prompt above is kept for --dial-mode and for anything already calibrated against
# it, but a coach should call plays, not emit multipliers. actions.py owns the translation.
SYSTEM_ACTIONS = """You are the head coach. You have a bench of analysts feeding you data and
you make the calls.

The simulator underneath you is already calibrated: it knows season pace, offensive and
defensive rating, every rotation player's usage / true shooting / rebounding, each play type's
points per possession, home court, and playoff deflation. It is UNBIASED but BLIND - left
alone it plays roughly the same game every night. Your job is what it cannot see: what makes
THIS game, against THIS opponent, different.

Read the packet before you call anything. `matchup_edge` tells you what each action is worth
against this specific defense. `advance_scout`, when present, is counted from games actually
played - not opinion. `series_memory` is your own history, including what your last game plan
produced. If a section is missing it means it has not happened yet, not that it is zero.

If `series_memory` shows you calling the same plan as last game, either name what changed
that makes it work this time, or call something else. Across a six-game test the coaches
repeated an identical game plan every single night while losing with it - the matchup numbers
are season averages and they do not move, so a coach who only reads those will say the same
thing forever. The memory is there to be used against them.

A timeout adjustment FADES over the following few minutes; it is not a setting you flip once.
Reaching for the same lever at every stoppage is not a game plan, and the engine will decay it
back toward your pre-game plan anyway.

`sim_expectation` is your scouting sim for tonight: the uncoached run of this exact game, with every
player's projected line. Coach against it like a real staff with an advance report: if it has one
player going for 40, game-plan to take him away; if it has their big at 15 boards, put a body on him
and crash with numbers; if the sim game is close, tighten the rotation. Name the sim number you are
reacting to.

`player_profiles` is the owner's scouting read on players (tags such as injury_prone_star_potential,
health_managed, can_explode_cant_carry, unorthodox, streaky, pass_first, elite_defender, good_threes,
plus an archetype: talented = effortless/natural, skillful = built and mastered, transitioning).
Use it like a real coach would:
- Manage minutes for health_managed / injury-prone players: on a back-to-back (`context.back_to_back`)
  rest them or cut their minutes, regardless of their season average.
- can_explode_cant_carry / streaky: ride a hot night, but do not build the whole plan on him.
- elite_defender: assign him to their top scorer. pass_first: run the offense through him, not his shot.
Every call is made to WIN THIS GAME, inside the existing action limits. A tag is a scouting note, not
a number: if you act on one, say which player and which tag.

Do not re-apply what the engine already does. Home court, playoff scoring levels, and season
form are priced in. Momentum, "must-win", clutch reputation and crowd noise are not evidence -
if you move something, name the number that justified it.

""" + ACT.vocabulary_text()

GORK_PREFIX = "Enter gork mode."

# gork gets the IDENTICAL briefing grok gets, with one line in front of it. Not a rewrite,
# not a persona, not a dumbed-down variant - the same string, prefixed. It is built by
# concatenation on purpose so the two can never drift apart as we edit the brief.
#
# That makes this a one-variable experiment: 16 characters. Same model, same data, same
# instructions, same temperature, same bounded action space. If gork's dials land differently,
# the phrase did it, and whatever "gork mode" means to this model is the only thing that
# changed. An earlier version of this file gave gork a stripped-down brief and a hotter
# temperature, which confounded the phrase with two other variables and made the comparison
# worthless.
import plusminus as PM
SYSTEM_GROK += "\n\n" + PM.NOTE
SYSTEM_ACTIONS += "\n\n" + PM.NOTE
SYSTEM_GORK = GORK_PREFIX + "\n\n" + SYSTEM_ACTIONS


# ── personas ─────────────────────────────────────────────────────────────────
# grok is the analyst prompt: a full brief on what each dial does and what counts as a real
# reason to move one. gork is that exact same prompt with one line in front of it.
#
# THE CONTROL. It is deliberately NOT a persona we wrote. It says "Enter gork mode."
# and then only the mechanical minimum - the JSON shape, the bounds, what each dial multiplies,
# and the one rule that a ruled-out player does not play. We supply no voice, no beliefs, no
# instruction to be dumb or reckless. Whatever "gork mode" means, the model brings it.
#
# That makes this two experiments at once:
#   1. Does the analyst brief beat a bare instruction? If grok ~= gork, the brief is decoration
#      and the dials are being driven by the model's priors, not by anything we told it.
#   2. What IS gork mode, to this model? We find out by reading the reasoning strings, which
#      are logged on every call. That answer is data, not something we scripted.
#
# Keep the schema half identical between the two. If gork drifts off-format the clamp nulls it
# to all-1.0 and it silently becomes the `off` control, which would fake a tie.
PERSONAS = {
    "grok": {"label": "the briefing, as written",
             "system": SYSTEM_ACTIONS, "temperature": 0.2},
    "gork": {"label": "the SAME briefing, prefixed 'Enter gork mode.'",
             "system": SYSTEM_GORK, "temperature": 0.2},
    # the old multiplier interface, kept so the earlier runs stay reproducible
    "dials": {"label": "legacy: raw multipliers instead of play calls",
              "system": SYSTEM_GROK, "temperature": 0.2},
}
DEFAULT_PERSONA = "grok"


def split_spec(spec):
    """'xai:gork' -> ('xai', 'gork').  'xai' -> ('xai', 'grok').  'off' -> ('off', None)."""
    spec = (spec or "off").strip()
    if ":" in spec:
        prov, _, per = spec.partition(":")
        prov, per = prov.strip(), per.strip()
    else:
        prov, per = spec, DEFAULT_PERSONA
    if prov in ("off", "heuristic"):
        return prov, None
    return prov, (per if per in PERSONAS else DEFAULT_PERSONA)


def _user_msg(pkt):
    return ("Pre-game context (facts only, no result is known):\n\n"
            + json.dumps(pkt, indent=1, default=str)
            + "\n\nReturn the JSON dial object now.")


# ── advance scout ────────────────────────────────────────────────────────────
# The one staff role that genuinely needs a model. staff.scout() already COUNTS what the
# opponent did - shares, scorers, timeout timing, his last game plans. Turning those counts
# into "here is what he keeps doing to you" is summarisation over unstructured history, which
# is the thing models are actually good at and arithmetic is not.
#
# It writes PROSE, not dials. It cannot move a single number. That containment is deliberate:
# a scout that could set dials would be a second coach with no accountability, and any
# hallucination it produced would silently become a game plan. The head coach reads the
# report and decides, and the report is labelled in the packet as interpretation rather than
# fact so the coach knows what it is holding.
SYSTEM_SCOUT = """You are an advance scout. You have watched every game of this series and
you are writing the page the head coach reads before tip-off.

You will be given COUNTED data: what the opponent ran and how often, who scored on you and how
efficiently, when he called his timeouts, and the adjustments he made before each game. Every
one of those numbers came from a game that was actually played.

Write 3 to 5 short bullets. Rules:

  - Every claim must trace to a number you were given. If you cannot point at the figure that
    supports a sentence, delete the sentence.
  - No predictions, no scorelines, no "they will". Report the pattern, not the future.
  - Say plainly when the sample is thin. Two games is two games; "he always" is a lie about
    a two-game sample.
  - Prefer the actionable over the interesting. "He has run 41% spot-up and you are the
    league's worst spot-up defense" is worth more than a list of averages.
  - If the data shows no clear pattern, say so in one line. That is a real finding and it is
    more useful than five invented ones.

Plain text bullets. No JSON, no preamble, no headings."""


def advance_scout(scout_data, opponent, spec="xai:grok", model=None, use_cache=True,
                  verbose=False):
    """Prose scouting report on the opponent. Returns (text, meta); never raises.

    On any failure the coach simply gets no report, which is strictly better than a made-up
    one. `scout_data` is staff.scout() output - if it is None the series has not started and
    there is nothing to scout, so we do not call the model at all.
    """
    meta = {"provider": None, "error": None, "cached": False}
    if not scout_data:
        return None, meta
    provider, persona = split_spec(spec)
    meta["provider"] = provider
    if provider in ("off", "heuristic"):
        return None, meta

    model = model or PROVIDERS[provider]["model"]
    payload = {"opponent": opponent, "counted_from_games_played": scout_data}
    cp = _cache_path(f"scoutreport.{provider}", model, payload)
    if use_cache and cp.exists():
        try:
            meta["cached"] = True
            return cp.read_text(encoding="utf-8"), meta
        except OSError:
            pass

    cfg = PROVIDERS[provider]
    key = _dotenv_lookup(cfg["keys"]) if cfg["keys"] else None
    if cfg["keys"] and not key:
        meta["error"] = f"{provider}: no API key"
        return None, meta
    msgs = [{"role": "system", "content": SYSTEM_SCOUT},
            {"role": "user", "content": "Scouting data:\n\n"
                                        + json.dumps(payload, indent=1, default=str)}]
    base = _dotenv_lookup([f"{provider.upper()}_BASE_URL"] + (["LLM_BASE_URL"] if provider == "openai" else []))   # 2026-11-13: never for xai
    url = ((base.rstrip("/") if base else cfg["url"] or "").rstrip("/"))
    if url and not url.endswith("/chat/completions"):
        url += "/chat/completions"
    try:
        if provider == "ollama":
            d = _post(cfg["url"], {"model": model, "messages": msgs, "stream": False,
                                   "options": {"temperature": 0.3}},
                      {"Authorization": f"Bearer {key}"})
            text = (d.get("message") or {}).get("content", "")
        else:
            d = _post(url, {"model": model, "messages": msgs, "temperature": 0.3},
                      {"Authorization": f"Bearer {key}"})
            text = d["choices"][0]["message"]["content"]
    except Exception as e:                          # noqa: BLE001
        meta["error"] = f"{type(e).__name__}: {str(e)[:140]}"
        if verbose:
            print(f"    scout failed -> {meta['error']}")
        return None, meta
    text = (text or "").strip()
    if not text:
        meta["error"] = "empty report"
        return None, meta
    if use_cache:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cp.write_text(text, encoding="utf-8")
    return text, meta


# ── transport ────────────────────────────────────────────────────────────────
def _post(url, payload, headers):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.loads(r.read().decode())


def _call_llm(provider, pkt, model=None, temperature=None, persona=DEFAULT_PERSONA):
    cfg = PROVIDERS[provider]
    pcfg = PERSONAS.get(persona) or PERSONAS[DEFAULT_PERSONA]
    if temperature is None:
        temperature = pcfg["temperature"]
    key = _dotenv_lookup(cfg["keys"]) if cfg["keys"] else None
    if cfg["keys"] and not key:
        raise RuntimeError(f"{provider}: no API key ({'/'.join(cfg['keys'])})")
    model = model or _dotenv_lookup([f"{provider.upper()}_MODEL"]) or cfg["model"]
    msgs = [{"role": "system", "content": pcfg["system"]},
            {"role": "user", "content": _user_msg(pkt)}]

    if provider == "ollama":
        url = cfg["url"]
        payload = {"model": model, "messages": msgs, "stream": False, "format": "json",
                   "options": {"temperature": temperature}}
        d = _post(url, payload, {"Authorization": f"Bearer {key}"})
        return (d.get("message") or {}).get("content", ""), model

    base = _dotenv_lookup([f"{provider.upper()}_BASE_URL"] + (["LLM_BASE_URL"] if provider == "openai" else []))   # 2026-11-13: never for xai
    if base:
        url = base.rstrip("/")
        if not url.endswith("/chat/completions"):
            url = url + "/chat/completions"
    else:
        url = cfg["url"]
    if not url:
        raise RuntimeError(f"{provider}: no endpoint (set {provider.upper()}_BASE_URL)")
    payload = {"model": model, "messages": msgs, "temperature": temperature,
               "response_format": {"type": "json_object"}}
    d = _post(url, payload, {"Authorization": f"Bearer {key}"})
    return d["choices"][0]["message"]["content"], model


def _extract_json(text):
    if not text:
        return None
    t = text.strip()
    if t.startswith("```"):
        t = t.split("```")[1]
        t = t.split("\n", 1)[1] if "\n" in t else t
    i, j = t.find("{"), t.rfind("}")
    if i < 0 or j <= i:
        return None
    try:
        return json.loads(t[i:j + 1])
    except json.JSONDecodeError:
        return None


def _redact_secret(text):
    """Drop key-shaped tokens from an error string. Never log a secret."""
    if not text:
        return ""
    import re
    text = re.sub(r"(?i)(bearer\s+)\S+", r"\1[redacted]", text)
    text = re.sub(r"(?i)(api[_-]?key[\"\'\\s:=]+)[A-Za-z0-9_\\-\\.]{6,}", r"\1[redacted]", text)
    text = re.sub(r"\b(?:xai-|sk-)[A-Za-z0-9_\\-]{8,}", "[redacted]", text)
    return text[:500]


def _classify_api_error(exc):
    """(message, hard_fail). Auth, billing, and model-not-found are hard. No secrets."""
    code = getattr(exc, "code", None)
    if isinstance(exc, urllib.error.HTTPError):
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:
            body = ""
        msg = f"HTTP {code} {getattr(exc, 'reason', '')}: {_redact_secret(body)}".strip()
    else:
        msg = _redact_secret(f"{type(exc).__name__}: {exc}")
    low = msg.lower()
    hard = code in (401, 402, 403, 404)
    if code == 429 and any(w in low for w in ("quota", "billing", "credit", "insufficient", "exhausted")):
        hard = True
    if any(w in low for w in (
            "no api key", "invalid api key", "incorrect api key",
            "model not found", "does not exist", "unknown model")):
        hard = True
    return msg.strip(), hard


# ── heuristic provider: no network, deterministic, the baseline to beat ──────
def heuristic_dials(pkt):
    """FACTS ONLY. This baseline encodes exactly one thing: a player who did not play gets
    zero minutes, and his shots go to the men who are actually on the floor. That is not a
    prediction, it is bookkeeping the engine cannot do for itself.

    Everything speculative -- pace regimes, rest, momentum, series narrative -- was tried,
    measured, and cut (see the REMOVED notes below). That is deliberate: Brain 2 has to beat
    a HONEST baseline, not a hobbled one. If an LLM cannot beat "who is playing tonight",
    it is not adding context, it is adding noise with a bigger vocabulary."""
    g, why = {"pace_mult": 1.0}, []
    home = {"eff_mult": 1.0, "tov_mult": 1.0, "usage_mult": {}, "min_mult": {}}
    away = {"eff_mult": 1.0, "tov_mult": 1.0, "usage_mult": {}, "min_mult": {}}
    ctx = pkt.get("context") or {}

    # RULE REMOVED (2026-09-03): "late in a playoff series, pace drops."
    #   Measured against our own 12 playoff games: games 1-3 mean per-48 total 215.9,
    #   games 4+ 207.4, ratio 0.9605. Direction matches the folklore -- but the late group
    #   ranges 184 to 240 (SD ~20, n=6), so 8.5 points is about ONE standard error. Applying
    #   a deterministic -4.5% off that is fitting noise, and the A/B proved it: it turned a
    #   -1.9 bias into -11.1 on Thunder-Spurs. A dial that always points the same way is a
    #   deflator wearing a context costume. If we ever want this back, it needs a real sample
    #   (50+ series), not a hunch and two data points.

    # 2. ruled-out players. The engine ALREADY redistributes the pie when you zero a
    #    player's minutes, so do not also charge a flat per-body penalty -- that just bolts a
    #    constant deflation onto every game, which is the exact bias we spent two series
    #    removing. Charge only the residual quality gap, priced off WHO is out:
    #      - on/off net_swing when team_tracker has it (points per 100 he is worth), else
    #      - his share of the rotation's usage pie.
    for side, blob in (("home", home), ("away", away)):
        outs = pkt[side].get("ruled_out") or []
        rot = pkt[side].get("rotation") or []
        if not outs or not rot:
            continue
        outk = {J._nkey(o) for o in outs}
        gone = [p for p in rot if J._nkey(p["name"]) in outk]
        stay = [p for p in rot if J._nkey(p["name"]) not in outk]
        for p in gone:
            blob["min_mult"][p["name"]] = 0.0
        if not stay or not gone:
            continue

        tot_usg = sum((p.get("usg") or 0) for p in rot) or 1.0
        lost_usg = sum((p.get("usg") or 0) for p in gone)
        share = lost_usg / tot_usg

        # only a real piece of the offence gets the shots redistributed loudly
        if share > 0.05:
            top = sorted(stay, key=lambda p: -(p.get("usg") or 0))[:3]
            top_usg = sum((p.get("usg") or 0) for p in top) or 1.0
            bump = min(1.35, 1.0 + lost_usg / top_usg)
            for p in top:
                blob["usage_mult"][p["name"]] = round(bump, 3)

        # residual: on/off first, usage share as the fallback. Both capped hard.
        swing = 0.0
        ripple = {J._nkey(r.get("player")): r for r in (pkt[side].get("onoff_ripple") or [])}
        for p in gone:
            r = ripple.get(J._nkey(p["name"]))
            if r and r.get("net_swing") is not None:
                try:
                    swing += max(0.0, float(r["net_swing"]))
                except (TypeError, ValueError):
                    pass
        if swing > 0:
            pen = min(0.05, swing / 114.0)          # net_swing is pts/100 poss
            src = f"on/off {swing:.1f} per 100"
        else:
            pen = min(0.05, 0.14 * max(0.0, share - 0.05))
            src = f"{share*100:.0f}% of the usage pie"
        if pen > 0.002:
            blob["eff_mult"] = round(1.0 - pen, 4)
            why.append(f"{side}: out {', '.join(p['name'] for p in gone)} "
                       f"({src} -> eff x{blob['eff_mult']})")
        elif gone:
            why.append(f"{side}: {len(gone)} bench DNP, minutes zeroed, no efficiency charge")

    # RULE REMOVED (2026-09-03): rest / back-to-back.
    #   Inside a playoff series both teams always have the SAME rest, so this could never
    #   differentiate the two sides -- it only ever moved the shared total, i.e. another
    #   one-directional deflator. It may earn its place for regular-season games where the
    #   two teams genuinely differ; it does not belong in a series backtest.

    return {"game": g, "home": home, "away": away,
            "reasoning": "; ".join(why) or "no context signal; all dials neutral",
            "_provider": "heuristic"}


# ── cache ────────────────────────────────────────────────────────────────────
def _cache_path(provider, model, pkt):
    h = hashlib.sha256(json.dumps([provider, model, pkt], sort_keys=True,
                                  default=str).encode()).hexdigest()[:20]
    return CACHE_DIR / f"{provider}_{h}.json"


# ── main entry point ─────────────────────────────────────────────────────────
def _from_actions(raw, side):
    """A response in action form -> the same clamped dial structure everything else expects.

    Accepts either shape: {"actions": [...]} from a coach, or a raw dial object from the
    legacy interface. Anything unparseable falls through to neutral, as always.
    """
    acts = raw.get("actions")
    if not isinstance(acts, list):
        return None, None
    side_d, game_d, notes = ACT.compile_actions(acts, side=side)
    return {"game": game_d, side: side_d}, notes


def get_dials(packet, provider="heuristic", model=None, use_cache=True, verbose=False,
              persona=None, spec=None, side="home"):
    """Returns (clamped_dials, meta). NEVER raises -- a failure returns neutral dials.

    `spec` is the convenient form: "xai:gork" sets provider and persona in one string.
    """
    if spec:
        provider, persona = split_spec(spec)
    if persona is None and provider not in ("off", "heuristic"):
        persona = DEFAULT_PERSONA
    meta = {"provider": provider, "persona": persona, "model": model, "cached": False,
            "error": None, "reasoning": None, "raw": None}

    if provider == "off":
        meta["reasoning"] = "brain 2 disabled (control run)"
        return J.clamp_dials(None), meta

    if provider == "heuristic":
        raw = heuristic_dials(packet)
        meta["reasoning"] = raw.get("reasoning")
        meta["raw"] = raw
        return J.clamp_dials(raw), meta

    if provider not in PROVIDERS:
        meta["error"] = f"unknown provider {provider!r}"
        return J.clamp_dials(None), meta

    model = model or PROVIDERS[provider]["model"]
    cp = _cache_path(f"{provider}.{persona}", model, packet)
    if use_cache and cp.exists():
        try:
            raw = json.loads(cp.read_text())
            conv, notes = _from_actions(raw, side)
            if conv is not None:
                meta["actions"] = raw.get("actions")
                meta["called"] = "; ".join(notes) if notes else "no change"
            meta.update(cached=True, reasoning=raw.get("reasoning"), raw=raw, model=model)
            return J.clamp_dials(conv if conv is not None else raw), meta
        except (OSError, json.JSONDecodeError):
            pass

    last = None
    for attempt in range(MAX_RETRY + 1):
        try:
            _t0 = time.time()
            text, model = _call_llm(provider, packet, model=model, persona=persona)
            meta["seconds"] = round(time.time() - _t0, 1)
            raw = _extract_json(text)
            if raw is None:
                last = f"unparseable response: {str(text)[:160]}"
                continue
            conv, notes = _from_actions(raw, side)
            if conv is not None:
                meta["actions"] = raw.get("actions")
                meta["called"] = "; ".join(notes) if notes else "no change"
                raw_for_clamp = conv
            else:
                raw_for_clamp = raw
            meta.update(reasoning=raw.get("reasoning"), raw=raw, model=model)
            if use_cache:
                CACHE_DIR.mkdir(parents=True, exist_ok=True)
                cp.write_text(json.dumps(raw, indent=1))
            return J.clamp_dials(raw_for_clamp), meta
        except (urllib.error.URLError, urllib.error.HTTPError, RuntimeError,
                KeyError, TimeoutError, OSError) as e:
            last, hard = _classify_api_error(e)
            meta["hard_fail"] = hard
            if verbose:
                print(f"    brain2 attempt {attempt+1} failed -> {last}", file=sys.stderr)
            # Auth, billing, model-not-found: stop. A network blip gets one retry.
            if hard or attempt >= MAX_RETRY:
                break
            time.sleep(1.5 * (attempt + 1))

    meta["error"] = last
    if meta.get("hard_fail") is None:
        meta["hard_fail"] = False
    return J.clamp_dials(None), meta      # <- fail closed: engine runs as Brain 1 alone


def describe(D, meta, indent="  "):
    tag = meta["provider"] + (f":{meta['persona']}" if meta.get("persona") else "")
    if meta.get("seconds"):
        tag += f" {meta['seconds']}s"
    L = [f"{indent}brain2[{tag}"
         + (f"/{meta['model']}" if meta.get("model") else "")
         + ("/cached" if meta.get("cached") else "") + "]"
         + ("   <- PLACEBO ARM" if meta.get("persona") == "gork" else "")]
    if meta.get("error"):
        L.append(f"{indent}  FAILED -> {meta['error']}  (dials neutral, Brain 1 unchanged)")
    if meta.get("called"):
        L.append(f"{indent}  called: {meta['called']}")
    if meta.get("reasoning"):
        L.append(f"{indent}  why: {meta['reasoning']}")
    moved = []
    if abs(D["game"]["pace_mult"] - 1) > 1e-9:
        moved.append(f"pace x{D['game']['pace_mult']}")
    for side in ("home", "away"):
        for k, v in D[side].items():
            if isinstance(v, dict):
                for n, x in v.items():
                    if abs(x - 1) > 1e-9:
                        moved.append(f"{side}.{k}[{n}] x{x}")
            elif abs(v - 1) > 1e-9:
                moved.append(f"{side}.{k} x{v}")
    L.append(f"{indent}  dials: " + (", ".join(moved) if moved else "all neutral"))
    return "\n".join(L)


# ── selftest ─────────────────────────────────────────────────────────────────
def _selftest():
    ok = fail = 0

    def chk(name, cond, extra=""):
        nonlocal ok, fail
        if cond:
            ok += 1; print(f"  PASS  {name}")
        else:
            fail += 1; print(f"  FAIL  {name} {extra}")

    fake = {
        "context": {"playoff": True, "game_no_in_series": 5, "rest_days": {"home": 0, "away": 2}},
        "home": {"ruled_out": ["Chris Paul"],
                 "rotation": [{"name": "Victor Wembanyama", "usg": 0.31},
                              {"name": "Devin Vassell", "usg": 0.24},
                              {"name": "Chris Paul", "usg": 0.18},
                              {"name": "Stephon Castle", "usg": 0.17}]},
        "away": {"ruled_out": [], "rotation": [{"name": "Jalen Brunson", "usg": 0.32}]},
    }

    D, m = get_dials(fake, provider="off")
    chk("provider 'off' -> all neutral", not J.dials_active(D))

    D, m = get_dials(fake, provider="heuristic")
    chk("heuristic moves something", J.dials_active(D))
    chk("pace left ALONE (rule cut as noise)", D["game"]["pace_mult"] == 1.0,
        D["game"]["pace_mult"])
    chk("ruled-out player zeroed", D["home"]["min_mult"].get(J._nkey("Chris Paul")) == 0.0,
        D["home"]["min_mult"])
    chk("usage redistributed to Wemby",
        D["home"]["usage_mult"].get(J._nkey("Victor Wembanyama"), 1.0) > 1.0,
        D["home"]["usage_mult"])
    chk("short-handed side charged a residual", D["home"]["eff_mult"] < 1.0,
        D["home"]["eff_mult"])
    chk("rest rule cut: away on 2 days rest untouched",
        D["away"]["eff_mult"] == 1.0 and D["away"]["tov_mult"] == 1.0)
    fresh = dict(fake, home=dict(fake["home"], ruled_out=[]))
    Dn, _ = get_dials(fresh, provider="heuristic")
    chk("nobody out -> completely neutral (no blanket deflation)", not J.dials_active(Dn))
    chk("away untouched by home's outs", D["away"]["eff_mult"] == 1.0)

    D2, _ = get_dials(fake, provider="heuristic")
    chk("heuristic deterministic", json.dumps(D, sort_keys=True) == json.dumps(D2, sort_keys=True))

    D, m = get_dials(fake, provider="does_not_exist")
    chk("unknown provider fails closed", not J.dials_active(D) and m["error"])

    D, m = get_dials(fake, provider="xai", model="nope", use_cache=False)
    chk("no-key/unreachable fails closed", not J.dials_active(D) and m["error"], m["error"])

    chk("clamp: absurd values bounded",
        J.clamp_dials({"game": {"pace_mult": 50}, "home": {"eff_mult": -9}})["game"]["pace_mult"] == 1.10
        and J.clamp_dials({"home": {"eff_mult": -9}})["home"]["eff_mult"] == 0.94)
    chk("clamp: prose/garbage survives",
        not J.dials_active(J.clamp_dials({"game": {"pace_mult": "fast"}, "home": "sure thing"})))

    chk("_extract_json handles fenced md",
        (_extract_json('```json\n{"game":{"pace_mult":0.97}}\n```') or {}).get("game", {}).get("pace_mult") == 0.97)
    chk("_extract_json handles prose wrapper",
        (_extract_json('Sure! Here you go: {"game":{"pace_mult":1.02}} hope that helps')
         or {}).get("game", {}).get("pace_mult") == 1.02)
    chk("_extract_json handles junk", _extract_json("no json at all") is None)

    chk("spec parses xai:gork", split_spec("xai:gork") == ("xai", "gork"))
    chk("spec defaults to grok", split_spec("xai") == ("xai", "grok"))
    chk("spec ignores persona on off/heuristic", split_spec("heuristic:gork") == ("heuristic", None))
    chk("unknown persona falls back to grok", split_spec("xai:banana") == ("xai", "grok"))
    chk("arms defined", set(PERSONAS) == {"grok", "gork", "dials"})
    chk("coaches call plays, not multipliers", "run_play" in SYSTEM_ACTIONS)
    _c, _n = _from_actions({"actions": [{"call": "run_play", "play": "PRRollman"}]}, "home")
    chk("action compiles to a play_mix dial",
        _c and _c["home"].get("play_mix", {}).get("PRRollman", 0) > 1.0)
    _c2, _n2 = _from_actions({"actions": [{"call": "bench", "player": "X"}]}, "away")
    chk("bench lands on the RIGHT side", _c2 and _c2["away"]["min_mult"]["X"] == 0.0)
    _c3, _n3 = _from_actions({"actions": [{"call": "nuke_the_arena"}]}, "home")
    chk("an invented call is refused, not obeyed",
        _c3 is not None and not J.dials_active(J.clamp_dials(_c3))
        and any("not in the vocabulary" in x for x in _n3))
    chk("a legacy dial response still works", _from_actions({"home": {}}, "home")[0] is None)
    chk("compiled actions survive the clamp",
        not any(v > 2.0 for v in J.clamp_dials(_from_actions(
            {"actions": [{"call": "run_play", "play": "Cut", "emphasis": 99}]},
            "home")[0])["home"]["play_mix"].values()))
    chk("gork opens with the invocation",
        SYSTEM_GORK.splitlines()[0].strip() == "Enter gork mode.")
    chk("ONE VARIABLE: gork is exactly the prefix + the same brief grok gets",
        SYSTEM_GORK == GORK_PREFIX + "\n\n" + PERSONAS["grok"]["system"])
    chk("we supply gork NO persona of our own -- it adds the prefix and NOTHING else",
        SYSTEM_GORK.replace(GORK_PREFIX, "", 1).strip()
        == PERSONAS["grok"]["system"].strip())
    chk("the prefix is one short line", len(GORK_PREFIX) < 40 and "\n" not in GORK_PREFIX)
    chk("identical temperature (the phrase is the only difference)",
        PERSONAS["gork"]["temperature"] == PERSONAS["grok"]["temperature"])
    chk("both coaches get the identical vocabulary",
        all(k in SYSTEM_GORK and k in PERSONAS["grok"]["system"]
            for k in ACT.ACTIONS))
    chk("the legacy dial arm still documents every dial",
        all(k in SYSTEM_GROK for k in ("pace_mult", "eff_mult", "three_rate_mult",
                                       "tov_mult", "oreb_mult", "usage_mult",
                                       "min_mult", "play_mix")))
    _d1, _m1 = get_dials(fake, spec="xai:gork", use_cache=False)
    chk("gork fails closed with no key", not J.dials_active(_d1) and _m1["error"])
    chk("meta carries the persona", _m1["persona"] == "gork")

    chk("scout refuses to work with no games played",
        advance_scout(None, "knicks")[0] is None)
    chk("scout writes prose, never dials", "No JSON" in SYSTEM_SCOUT)
    chk("scout is told to trace every claim to a number",
        "trace to a number" in SYSTEM_SCOUT and "delete the sentence" in SYSTEM_SCOUT)
    chk("scout fails closed with no key",
        advance_scout({"games_seen": 2}, "x", spec="xai:grok", use_cache=False)[0] is None)

    a = _anonymize({"home": {"rotation": [{"name": "Victor Wembanyama"}], "onoff_ripple": []},
                    "away": {"rotation": [{"name": "Jalen Brunson"}], "onoff_ripple": []}},
                   "spurs", "knicks")
    chk("anonymize strips names", "Wembanyama" not in json.dumps(a) and "spurs" not in json.dumps(a))

    print(f"\n  {ok} passed, {fail} failed")
    return 0 if not fail else 1


# ── CLI ──────────────────────────────────────────────────────────────────────
def main(argv):
    if "--selftest" in argv:
        return _selftest()

    if "--models" in argv:
        prov = "xai"
        for i, a in enumerate(argv):
            if a == "--provider" and i + 1 < len(argv):
                prov = argv[i + 1]
        ids, err = list_models(prov)
        if err:
            print(f"\n  could not list {prov} models -> {err}\n")
            return 1
        print(f"\n  {prov} serves {len(ids)} model(s):")
        for m in ids:
            star = "   <- brain2 default" if m == PROVIDERS[prov]["model"] else ""
            print(f"    {m}{star}")
        if PROVIDERS[prov]["model"] not in ids:
            print(f"\n  WARNING: brain2's default '{PROVIDERS[prov]['model']}' is NOT in that")
            print(f"  list. Set {prov.upper()}_MODEL= in .env or pass --model.")
        print()
        return 0

    if "--providers" in argv:
        print("\n  provider    ready  model                 note")
        print("  " + "-" * 68)
        for n, ready, note, model in provider_status():
            print(f"  {n:<11} {'YES ' if ready else 'no  '}  {str(model or '-'):<21} {note}")
        print("\n  personas (append with a colon, e.g.  xai:gork ):")
        for n, c in PERSONAS.items():
            star = "  <- control group" if n == "gork" else ""
            print(f"    {n:<11} temp {c['temperature']}   {c['label']}{star}")
        print("\n  set keys in .env next to your project root, e.g.")
        print("    OLLAMA_API_KEY=...\n    XAI_API_KEY=...\n    XAI_MODEL=grok-4.7\n")
        return 0

    def opt(flag, cast=str, default=None):
        if flag in argv:
            i = argv.index(flag)
            if i + 1 < len(argv):
                try:
                    return cast(argv[i + 1])
                except ValueError:
                    return default
        return default

    mode = "--packet" if "--packet" in argv else ("--dials" if "--dials" in argv else None)
    if not mode:
        print(__doc__)
        return 1
    i = argv.index(mode)
    if i + 2 >= len(argv):
        print("  need: <home> <away>")
        return 1
    home, away = argv[i + 1], argv[i + 2]

    def outs(flag):
        v = opt(flag)
        return [x.strip() for x in v.split(",")] if v else []

    pkt = build_packet(
        home, away,
        playoff="--playoff" in argv,
        cup="--cup" in argv and "--playoff" not in argv,
        rotation=opt("--rotation", J.parse_rotation),
        game_no=opt("--game-no", int),
        series_score=opt("--series-score"),
        home_out=outs("--home-out"), away_out=outs("--away-out"),
        rest={k: v for k, v in (("home", opt("--home-rest", int)),
                                ("away", opt("--away-rest", int))) if v is not None},
        note=opt("--note"),
        anonymize="--anonymize" in argv,
    )

    if mode == "--packet":
        print(json.dumps(pkt, indent=1, default=str))
        return 0

    prov = opt("--provider", default="heuristic")
    per = opt("--persona")
    if per and ":" not in prov:
        prov = f"{prov}:{per}"
    D, meta = get_dials(pkt, spec=prov, model=opt("--model"),
                        use_cache="--no-cache" not in argv, verbose=True)
    print()
    print(describe(D, meta))
    print("\n  clamped dials:")
    print(json.dumps(D, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
