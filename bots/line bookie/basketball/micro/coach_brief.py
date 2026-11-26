#!/usr/bin/env python3
r"""
coach_brief.py - the COMPACT pre-tip coach (2026-10-17). Replaces the ~12.6k-token JSON
packet with a ~500-token briefing, a fixed list of levers, pre-set timeout rules and a strict
reply format. Pregame: 1 model call per coach (+1 only to repair a malformed reply). Single mode
(default since 2026-11-12) then adds one live call at EVERY timeout of the one coached game (about 6-12
per game), all inside the per-game coaching deadline (coach_matchup.game_deadline_seconds).

  briefing   GAME / JOB / ROSTER (name|S/B|slot|min|usg|ts|form|plays|tags|status|backup)
             OUT / REST / THREATS (+ your D on their main play) / YOUR EDGES / THEIR EDGES
             LEVERS / TIMEOUT rules / REPLY format
  levers     max 4: minutes <p> +-1..6 | start <p> for <q> | feature <p> | fade <p> |
             run <play> | avoid <play> | pace up|down | lock_in | ride_it_out
             -> bounded engine multipliers (actions.py pulls, jgame.clamp_dials bounds)
  timeouts   max 3 rules: "down N" or "run N" (opponent N-0 run) -> one lever
             (feature/fade/run/avoid/lock_in). The ENGINE fires them.
  2026-11-12 TIMEOUT REVISION (the one real coached game): on EVERY timeout (coach rule or engine run
             response) the coach of the team taking it gets a live call (timeout_revision) with the game
             state (score, clock, quarter, possessions, team/player fouls, bonus, on-floor + minutes, box so
             far with hot/cold, timeouts left, current plan). Its reply (same lever schema + rotation /
             foul_trouble / closing) REPLACES that side's active dials from then on. A failed or timed-out
             non-Grok call falls back to Grok once (logged in the call record / coach_identity);
             a Grok failure keeps the current plan and is logged as coach_failure (never a silent Ollama). Reserve rule: the last 2 timeouts are kept for the final 5:00 of Q4 + OT,
             enforced by realgame.RealCourt.timeout_allowed and stated in both briefs.
             Coach identity per side comes from providers.coach_matchup() (provider, model, persona).
  replies    validated + clipped. Unknown players/plays dropped with a note. Malformed JSON:
             one repair retry, then neutral dials with a failure flag. Never raises.

Providers (spec): heuristic (offline rules), stub (tests: set STUB = fn(side, system, user,
attempt) -> text), xai:grok / xai:gork / ollama / openai (live, brain2's endpoints and keys).
Grok and Gork get the identical system text; Gork's starts with "Enter gork mode.".
"""
import json
import os
import re
import statistics
import time
from datetime import datetime
from pathlib import Path

import jengine as sim
import jgame as J
import actions as ACT
import roster_adjust as RA

LOG = Path(__file__).resolve().parent.parent / "logs" / "coach.log"
STUB = None                     # tests: fn(side, system, user, attempt) -> reply text

PT_CODE = {"Transition": "Trans", "Isolation": "Iso", "PRBallHandler": "PnR-BH", "PRRollman": "Roll",
           "Postup": "Post", "Spotup": "Spot", "Handoff": "DHO", "Cut": "Cut", "OffScreen": "OffScr",
           "OffRebound": "Putback", "Misc": "Misc"}
CODE_PT = {v.lower(): k for k, v in PT_CODE.items()}
CODE_PT.update({k.lower(): k for k in PT_CODE})
CODE_PT.update({"pnr": "PRBallHandler", "pick and roll": "PRBallHandler", "roll man": "PRRollman",
                "rollman": "PRRollman", "spot up": "Spotup", "post up": "Postup", "handoff": "Handoff",
                "off screen": "OffScreen", "putbacks": "OffRebound", "iso": "Isolation"})
LEVERS = ("minutes", "start", "feature", "fade", "run", "avoid", "pace", "lock_in", "ride_it_out", "late")
TIMEOUT_LEVERS = ("feature", "fade", "run", "avoid", "lock_in", "late")
LATE_CALLS = ("never_foul", "foul_early", "no_hold", "no_two_for_one", "close_with")
MAX_LEVERS, MAX_RULES, MAX_DELTA = 4, 3, 6

GORK_PREFIX = "Enter gork mode."
SYSTEM_V1 = """You coach one NBA team in a calibrated possession simulator that already prices talent, home court, rest and injuries. Job: rotation/minutes, who to feature, plays vs this defense, timeout rules. Pull a lever only when a briefing number justifies it; default ride_it_out. Use only names and plays from the briefing.
Plays: Trans Iso PnR-BH Roll Post Spot DHO Cut OffScr Putback Misc.
Reply ONE JSON object, nothing else:
{"levers":[max 4],"timeouts":[max 3],"why":"<=20 words"}
lever = {"do":"minutes","player":P,"delta":-6..6} | {"do":"start","player":P,"for":STARTER} | {"do":"feature"|"fade","player":P} | {"do":"run"|"avoid","play":PLAY} | {"do":"pace","dir":"up"|"down"} | {"do":"lock_in"} | {"do":"ride_it_out"} | {"do":"late","call":"never_foul"|"foul_early"|"no_hold"|"no_two_for_one"|"close_with","players":[5 names, close_with only]}
timeout = {"if":"down N"|"run N"|"late N","do":"feature"|"fade"|"run"|"avoid"|"lock_in"|"late",...}; down N = trailing by N+, run N = opponent N-0 run, late N = last 2:00 of the 4th within N. Each fires once, at a timeout.
Late game is automatic (trailing team fouls only when it can still win, capped; 2-for-1; hold for last shot; closers): use "late" only to override."""   # kept for reference / rollback (2026-10-30)

# 2026-10-30 owner: sport-specific coach logic is the standard. This is the BASKETBALL head coach only
# (soccer has its own in soccer\, football is not started). Same reply schema as V1, so validate() is unchanged.
SYSTEM = """You are the head coach of one NBA team inside a data-backed possession simulator (not yet accuracy-validated). The sim already prices talent, home court, rest, injuries and the opponent; it ran first and its numbers are in the briefing. Your job is to game-plan against it like a real NBA staff. Pull a lever only when a briefing number or a verified storyline justifies it; default ride_it_out. Use only names and plays from the briefing.
Think in this order:
1 AVAILABILITY: OUT players are already removed (hard filter: out or suspended). Day-to-day players are playing; plan their minutes from the injury type (legs: fewer minutes/boards; hand: shooting) and name the backup who absorbs his shots.
2 TEMPO: pace up when you have the transition/depth/fatigue edge or are the underdog needing variance; pace down to protect a talent edge, a thin bench, a back-to-back or tired legs (FATIGUE meter).
3 ROTATION: stagger stars so one is always on the floor; 8-9 deep in the regular season; shorten late in close games; add a starter's minutes only within the delta range; back-to-back or heavy legs -> trim, never pile on.
4 DEFENSE vs their main play (THREATS, THEIR EDGES): drop vs a non-shooting roller, switch vs PnR guards when your wings can guard, blitz/show a single star handler, zone vs a weak shooting group, help off their worst shooter; "fade" their hot hand = take him out of it; "avoid"/"run" map the play types. lock_in when your D on their main play is worse than league.
5 MATCHUP HUNTING: "run" your best edge play (YOUR EDGES), "feature" the player who wins his matchup (size vs an undersized center = boards and Roll/Post; a slow big in space = PnR-BH/Iso).
6 IN-GAME: this is ONE real clocked game. Your timeout rules tell the engine WHEN to call a timeout: "run N" = stop an N-0 run, "down N" = trailing by N+, "late N" = last 2:00 within N (the engine also calls one on an 8-0 run). At EVERY timeout you get a live call with the game state and may revise the whole plan. Each team keeps its last 2 timeouts for the final 5:00 of the 4th quarter and OT; the engine refuses an earlier timeout that would leave fewer than 2. Foul trouble and fouled-out players are handled by the engine; plan the backup.
7 NARRATIVE: CTX and NEWS lines (chemistry, star-out pressure, revenge/rivalry, injury-driven coaching calls, motivation) are context a TV watcher would see; use them to choose WHO and WHICH play, never to invent numbers. H2H: the most recent meeting matters most.
8 LATE GAME is automatic (trailing team fouls only when it can still win, 2-for-1, hold for the last shot, closers); use "late" only to override.
Plays: Trans Iso PnR-BH Roll Post Spot DHO Cut OffScr Putback Misc.
Reply ONE JSON object, nothing else:
{"levers":[max 4],"timeouts":[max 3],"why":"<=20 words"}
lever = {"do":"minutes","player":P,"delta":-6..6} | {"do":"start","player":P,"for":STARTER} | {"do":"feature"|"fade","player":P} | {"do":"run"|"avoid","play":PLAY} | {"do":"pace","dir":"up"|"down"} | {"do":"lock_in"} | {"do":"ride_it_out"} | {"do":"late","call":"never_foul"|"foul_early"|"no_hold"|"no_two_for_one"|"close_with","players":[5 names, close_with only]}
timeout = {"if":"down N"|"run N"|"late N","do":"feature"|"fade"|"run"|"avoid"|"lock_in"|"late",...}; down N = trailing by N+, run N = opponent N-0 run, late N = last 2:00 of the 4th within N. Each fires once, at a timeout. Player agents inherit real rates; instructions change opportunity, never grant new skill. A revised timeout plan replaces your active dials until your next timeout; late-game instructions persist. Hot/cold responses alter shot choice only, never an automatic accuracy bonus. The coached result is this one game, not an average. Missing profile fields remain explicit priors/unavailable."""

TIMEOUT_SYSTEM = """You are the head coach of one NBA team, live, in a TIMEOUT of a clocked possession simulator. You made a pregame plan; the game state below is real for this game. Revise the plan for the rest of the game, or keep it (send the same levers). Your reply REPLACES your active plan from this possession on. Use only names and plays listed.
Rules: player agents keep their real rates (instructions change opportunity, never skill). Each team keeps its last 2 timeouts for the final 5:00 of the 4th quarter and OT; before that the engine refuses a timeout that would leave fewer than 2, so plan your timeout rules around it.
Plays: Trans Iso PnR-BH Roll Post Spot DHO Cut OffScr Putback Misc.
Reply ONE JSON object, nothing else:
{"levers":[max 4],"timeouts":[max 3],"rotation":[max 3 {"player":P,"delta":-6..6}],"foul_trouble":"sit"|"ride","closing":[5 names or empty],"why":"<=25 words"}
lever = {"do":"minutes","player":P,"delta":-6..6} | {"do":"feature"|"fade","player":P} | {"do":"run"|"avoid","play":PLAY} | {"do":"pace","dir":"up"|"down"} | {"do":"lock_in"} | {"do":"ride_it_out"} | {"do":"late","call":"never_foul"|"foul_early"|"no_hold"|"no_two_for_one"}
timeout = {"if":"down N"|"run N"|"late N","do":"feature"|"fade"|"run"|"avoid"|"lock_in"|"late",...}
rotation delta = minutes added/removed over the REST of the game. foul_trouble: sit = bench players at the foul threshold (2 in Q1, 3 in Q2, 4 in Q3, 5 in Q4), ride = one more foul allowed. closing = your 5 closers for the last 3:00."""
SPORT = "basketball"
SYSTEM_GORK = GORK_PREFIX + "\n\n" + SYSTEM


def system_for(persona):
    return SYSTEM_GORK if persona == "gork" else SYSTEM


def tokens(text):
    try:
        import tiktoken
        return len(tiktoken.get_encoding("o200k_base").encode(text))
    except Exception:                               # noqa: BLE001
        return round(len(text) / 4)


def log(msg):
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except OSError:
        pass


# ── league reference (cached per process) ───────────────────────────────────────────────
_LG = {}


def _league():
    if _LG:
        return _LG
    cfg = sim.load_teams_config()
    rows, allow = [], {}
    for f in cfg:
        pb = J.load_playbook(f)
        rows += [p for p in pb["players"] if (p.get("min") or 0) >= 15]
        for t, v in team_def(f).items():
            allow.setdefault(t, []).append(v)
    _LG["rows"] = rows
    _LG["sorted"] = {k: sorted(float(p.get(k) or 0) for p in rows) for k in ("ts", "usg", "ast", "reb", "tas", "tov", "drtg")}
    _LG["allow"] = {t: statistics.mean(v) for t, v in allow.items() if v}
    return _LG


def team_def(folder):
    """Opponent PPP allowed per play type: player-level synergy defense (what the engine uses)
    + team-level extra (Transition/Cut/OffRebound/Misc; briefing only)."""
    d = sim._load_json(sim.team_dir(folder) / "playbook" / "defensive_scheme.json", default={}) or {}
    out = {}
    for src in (d.get("opponent_play_types_extra") or {}, d.get("opponent_play_types") or {}):
        for t, v in src.items():
            if isinstance(v, dict) and v.get("ppp") is not None:
                out[t] = float(v["ppp"])
    return out


def _pct(k, v):
    xs = _league()["sorted"][k]
    if not xs:
        return 0.5
    v = float(v or 0)
    return sum(1 for x in xs if x <= v) / len(xs)


def _tags(p):
    t = []
    if _pct("ts", p.get("ts")) > .8: t.append("+eff")
    if _pct("ts", p.get("ts")) < .2: t.append("-eff")
    if _pct("usg", p.get("usg")) > .85: t.append("+creator")
    if _pct("ast", p.get("ast")) > .85: t.append("+passer")
    if _pct("reb", p.get("reb")) > .85: t.append("+boards")
    if _pct("tas", p.get("tas")) > .8 and (p.get("split3") or 1) >= 1: t.append("+3pt")
    if _pct("tov", p.get("tov")) > .85: t.append("-TO")
    if p.get("drtg") and _pct("drtg", p["drtg"]) < .2: t.append("+D")
    if p.get("drtg") and _pct("drtg", p["drtg"]) > .85: t.append("-D")
    if (p.get("ft_rate") or 0) > .4: t.append("+FT")
    return " ".join(t[:3]) or "-"


def _plays(p, n=2):
    f, q = p.get("pt_freq") or {}, p.get("pt_ppp") or {}
    top = sorted(((k, v) for k, v in f.items() if v), key=lambda kv: -kv[1])[:n]
    return " ".join(f"{PT_CODE.get(k, k)} {v * 100:.0f}/{float(q.get(k) or 0) * 100:.0f}" for k, v in top) or "-"


def _form(name, folder):
    for pf in (sim.team_dir(folder) / "players").glob("*.json"):
        d = sim._load_json(pf, default={})
        if d.get("name") != name or not d.get("on_current_roster"):
            continue
        r = RA.recent_role(d)
        if not r:
            return "n/a"
        gl = sorted((g for g in d.get("game_logs") or [] if str(g.get("date")) >= RA.season_start()),
                    key=lambda g: g["date"])[-5:]
        pts = statistics.mean(float(g.get("pts") or 0) for g in gl)
        return f"L5 {pts:.0f}p {r['recent_mpg']:.0f}m"
    return "n/a"


# ── context (shared by the brief text and the heuristic coach) ──────────────────────────
def context(you, opp, is_home, pkt, you_pb, opp_pb):
    c = _context(you, opp, is_home, pkt, you_pb, opp_pb)
    import plusminus as PM
    c["plusminus_context"] = {side: PM.context(pkt.get("box_" + side), "uncoached_mc")
                              for side in ("home", "away")}
    # STAFF line (staff.py single-game desk, no model calls, ~30-40 tokens). KALSHI_STAFF=0 = off.
    yp, op = c.pop("_pb")
    pk = c.pop("_pkt")
    if os.environ.get("KALSHI_STAFF", "1") != "0":
        try:
            import staff as STF
            c["staff"] = STF.staff_line(c, pk, yp, op)
        except Exception:                            # noqa: BLE001
            c["staff"] = ""
    try:                                             # 2026-10-30 H2H, day-to-day plan, verified news (basketball coach inputs)
        import bb_h2h as H2
        c["h2h"] = H2.brief_line(you, c["ya"], c["oa"], pk.get("date"))
    except Exception:                                # noqa: BLE001
        c["h2h"] = ""
    try:
        import bb_hard_filter as HF
        rows = [p for p in yp.get("players") or [] if str(p.get("injury_status") or "").lower() not in ("", "active")]
        c["dtd_plan"] = ("DAY-TO-DAY " + c["ya"] + " (playing; injury type decides): " + "; ".join(
            f"{_last(p['name'])} {HF.bet_tag(p)['why']}" for p in rows[:5])) if rows else ""
    except Exception:                                # noqa: BLE001
        c["dtd_plan"] = ""
    try:
        import news_intake as NI
        nb = NI.coach_block(pk.get("home"), pk.get("away"), pk.get("date")) or {}
        v = nb.get("verified") or []
        c["news"] = ("NEWS (verified): " + " | ".join(f"{i['kind']}: {str(i['claim'])[:90]}" for i in v[:3])) if v else ""
    except Exception:                                # noqa: BLE001
        c["news"] = ""
    try:                                             # MARKET section: what they are up against (not an order)
        import market_prior as MP
        yb, ob = (pk.get("box_home"), pk.get("box_away")) if is_home else (pk.get("box_away"), pk.get("box_home"))
        c["market"] = MP.coach_section(pk, c["ya"], c["oa"], is_home, yb, ob)
    except Exception:                                # noqa: BLE001
        c["market"] = ""
    return c


def _context(you, opp, is_home, pkt, you_pb, opp_pb):
    cfg = sim.load_teams_config()
    o = pkt.get("options") or {}
    mode = o.get("mode", "regular")
    rot_n = J._context_mults(mode == "playoff", mode == "cup", o.get("rotation"))[3]
    import narrative as NR
    def _capped(folder, players):
        # returner minutes caps (narrative item 5) so the brief's minutes match the engine
        try:
            caps = NR.returner_caps(folder, pkt.get("date"))
        except Exception:                            # noqa: BLE001
            caps = {}
        return [dict(p, min_cap=min(float(caps[p["name"]]), float(p.get("min_cap") or 99.0)))
                if p.get("name") in caps else p for p in players]
    rot = J.build_rotation(_capped(you, you_pb["players"]), rot_n, mode=mode)
    orot = J.build_rotation(_capped(opp, opp_pb["players"]), rot_n, mode=mode)
    dep = you_pb.get("depth") or {"slots": {}}
    lg = _league()
    my_def, opp_def = team_def(you), team_def(opp)

    def backup(p):
        sl = (dep.get("slots") or {}).get(p.get("depth_slot") or "") or []
        nxt = [e["name"] for e in sl if e.get("name") != p["name"]]
        return nxt[0] if nxt else None

    roster = []
    for p in rot:
        st = str(p.get("injury_status") or "Active")
        roster.append({"name": p["name"], "start": bool(p.get("depth_start")), "slot": p.get("depth_slot"),
                       "rank": p.get("depth_rank"), "min": round(p["gmin"], 1), "usg": p["usg"], "ts": p.get("ts") or 0,
                       "form": _form(p["name"], you), "plays": _plays(p, 2 if (p.get("usg") or 0) >= .18 else 1), "tags": _tags(p),
                       "status": "ok" if st.lower() == "active" else st, "backup": backup(p)})
    try:                                                # fatigue meter 0-100 (bb_load, 2026-10-19)
        import bb_load as BL
        if BL.meter_on():
            b2b = bool(isinstance(pkt.get("rest"), dict) and ((pkt["rest"].get("home" if is_home else "away") or {}).get("back_to_back")))
            for r in roster:
                L = BL.player_load(r["name"], pkt.get("date"), b2b=b2b)
                if L:
                    r["fat"] = L["meter"]
                    r["fat_end"] = round(BL.live(L["meter"], L["rate"], r["min"]))
    except Exception:                                   # noqa: BLE001
        pass

    def edges(pb_off, def_tbl):
        out = []
        f = pb_off.get("off_freq") or {}
        for t, fr in sorted(f.items(), key=lambda kv: -(kv[1] or 0))[:5]:
            mine = (pb_off.get("off_ppp") or {}).get(t)
            if not mine:
                continue
            allow, l = def_tbl.get(t), lg["allow"].get(t)
            row = {"play": t, "freq": fr, "ppp": float(mine), "allow": allow,
                   "edge": round(float(mine) * (allow / l) - float(mine), 3) if allow and l else None}
            out.append(row)
        return out

    threats = []
    for p in sorted(orot, key=lambda p: -(p["usg"] * p["gmin"]))[:4]:
        f = p.get("pt_freq") or {}
        k = max(f, key=lambda t: f[t] or 0) if f else None
        threats.append({"name": p["name"], "min": round(p["gmin"]), "usg": p["usg"], "play": k,
                        "ppp": (p.get("pt_ppp") or {}).get(k) if k else None,
                        "your_d": my_def.get(k) if k else None, "lg": lg["allow"].get(k) if k else None})
    sim_home, sim_away = pkt["home_score"]["mean"], pkt["away_score"]["mean"]
    rest = (pkt.get("rest") or {}).get("home" if is_home else "away") or {}
    orest = (pkt.get("rest") or {}).get("away" if is_home else "home") or {}
    return {"you": you, "opp": opp, "ya": cfg[you]["abbrev"], "oa": cfg[opp]["abbrev"], "is_home": is_home,
            "date": pkt["date"], "mode": mode, "you_pts": sim_home if is_home else sim_away,
            "opp_pts": sim_away if is_home else sim_home,
            "win": pkt["win_prob_home"] if is_home else 1 - pkt["win_prob_home"],
            "poss": pkt.get("possessions_per_team"), "roster": roster,
            "out_you": [s["name"] for s in you_pb.get("sat_out") or []],
            "out_opp": [s["name"] for s in opp_pb.get("sat_out") or []],
            "out_rows": [r for r in you_pb.get("full_players") or [] if r["name"] in {s["name"] for s in you_pb.get("sat_out") or []}],
            "b2b_you": bool(isinstance(rest, dict) and rest.get("applied")),
            "b2b_opp": bool(isinstance(orest, dict) and orest.get("applied")),
            "threats": threats, "my_edges": edges(you_pb, opp_def), "their_edges": edges(opp_pb, my_def),
            "names": [r["name"] for r in roster], "gmin": {r["name"]: r["min"] for r in roster},
            "depth": dep,
            # ~15 tokens, context only except the home-opener edge already in the sim numbers
            "ctx": NR.context_brief(pkt, pkt.get("home_abbr") or "", pkt.get("away_abbr") or ""),
            "_pb": (you_pb, opp_pb), "_pkt": pkt}


def _num(x):
    return f"{x * 100:.0f}" if isinstance(x, (int, float)) else "na"


def _last(n):
    parts = [x for x in str(n or "").split() if x.lower().strip(".") not in ("jr", "sr", "ii", "iii", "iv")]
    return parts[-1] if parts else "-"


def render(c):
    ln = [f"GAME {c['ya']} ({'home' if c['is_home'] else 'away'}) vs {c['oa']} {c['date']} {c['mode']} | "
          f"sim {c['ya']} {c['you_pts']:.0f}-{c['opp_pts']:.0f}, win {c['win'] * 100:.0f}%, poss {c['poss']}"]
    if c.get("ctx"):
        ln.append(c["ctx"])
    has_form = any(r["form"] != "n/a" for r in c["roster"])
    ln.append(f"ROSTER {c['ya']} name|slot(S=starter)|min|usg|ts|" + ("form|" if has_form else "") +
              "top plays freq%/ppp*100|tags|backup (starters)")
    for r in c["roster"]:
        st = "" if r["status"] == "ok" else f" ({r['status']})"
        slot = ("S " if r["start"] else "") + ((r["slot"] or "") + str(r["rank"] or "") if r["slot"] else "-")
        ln.append(f"{r['name']}{st}|{slot}|{r['min']:.0f}|{r['usg'] * 100:.0f}|{r['ts'] * 100:.0f}|" +
                  (f"{r['form']}|" if has_form else "") +
                  f"{r['plays']}|{r['tags']}|{_last(r['backup']) if r['backup'] and r['start'] else '-'}")
    try:                                                # box prototype 2026-10-18: roles / tracking attributes
        import bb_roles as BR
        rr = []
        for r in sorted(c["roster"], key=lambda r: -r["min"])[:8]:
            v = BR.by_name(r["name"])
            if not v:
                continue
            A = v["attributes"]
            top = sorted(((k, x) for k, x in A.items()), key=lambda kx: -kx[1])[:2]
            ce = (v["clutch_eff"] - 1) * 100
            tops = ", ".join("%s %d" % (k.replace("_", " "), x) for k, x in top)
            rr.append(f"{_last(r['name'])} {v['role']} ({tops}"
                      + (f", clutch {ce:+.0f}%" if abs(ce) >= 2 else "") + (", heavy legs Q4" if v["fade_z"] >= 1.5 else "") + ")")
        if rr:
            ln.append("ROLES " + c["ya"] + ": " + "; ".join(rr))
    except Exception:                                   # noqa: BLE001
        pass
    fr = [r for r in c["roster"] if r.get("fat") is not None]
    if fr:
        fr.sort(key=lambda r: -r.get("fat_end", 0))
        ln.append(f"FATIGUE {c['ya']} meter 0-100 pre>end-of-minutes (100=gassed): " +
                  ", ".join(f"{_last(r['name'])} {r['fat']:.0f}>{r['fat_end']}" for r in fr[:8]))
    rest = ("you b2b" if c["b2b_you"] else "") + (" opp b2b" if c["b2b_opp"] else "")
    ln.append(f"OUT {c['ya']}: {', '.join(c['out_you']) or 'none'} | OUT {c['oa']}: {', '.join(c['out_opp']) or 'none'}"
              + (f" | REST: {rest.strip()}" if rest.strip() else ""))
    if c.get("h2h"):                                   # 2026-10-30 most recent meeting weighted highest (bb_h2h.py)
        ln.append(c["h2h"])
    if c.get("dtd_plan"):
        ln.append(c["dtd_plan"])
    if c.get("news"):
        ln.append(c["news"])
    ln.append("THREATS name|min|usg|main play ppp|your D allows (league), all ppp*100")
    for t in c["threats"]:
        ln.append(f"{t['name']}|{t['min']}|{t['usg'] * 100:.0f}|{PT_CODE.get(t['play'], t['play'] or '-')} {_num(t['ppp'])}|"
                  f"{_num(t['your_d'])} ({_num(t['lg'])})")
    fe = lambda rows: ", ".join(f"{PT_CODE.get(r['play'], r['play'])} {r['freq'] * 100:.0f}/{r['ppp'] * 100:.0f} "
                                f"{('%+d' % round(r['edge'] * 100)) if r['edge'] is not None else 'na'}"
                                for r in rows[:4]) or "none"
    ln.append(f"YOUR EDGES (play freq/ppp edge-vs-their-D): " + fe(c["my_edges"]))
    ln.append(f"THEIR EDGES (vs your D): " + fe(c["their_edges"]))
    if c.get("plusminus_context"):
        import plusminus as PM
        ln.append("+/- SUPPORTING CONTEXT (weight .05, clipped +/-20, context value <=.05; automatic dial weight 0): " + PM.NOTE)
        for side, block in c["plusminus_context"].items():
            ln.append(side + " simulated +/-: " + "; ".join(
                f"{r['name']} {r['pm']:+g} (weak context {r['context_value']:+g})" if r['pm'] is not None
                else f"{r['name']} unknown" for r in block["players"]))
    if c.get("market"):                               # market expectations (market_prior.py, BB_COACH_MARKET)
        ln.append(c["market"])
    if c.get("staff"):
        ln.append(c["staff"])
    if c.get("memory"):
        ln.append(c["memory"])
    return "\n".join(ln)


# ── reply validation ────────────────────────────────────────────────────────────────────
def _player(name, names):
    if not name:
        return None
    s = str(name).strip().lower()
    for n in names:
        if n.lower() == s:
            return n
    hit = [n for n in names if s and (s in n.lower() or n.lower().split()[-1] == s.split()[-1])]
    return hit[0] if len(hit) == 1 else None


def _play(p):
    return CODE_PT.get(str(p or "").strip().lower())


def _lever(raw, names, notes, allowed=LEVERS):
    if isinstance(raw, str):
        parts = raw.strip().split()
        raw = {"do": parts[0] if parts else ""}
        if len(parts) > 1:
            raw["dir" if raw["do"] == "pace" else "player"] = " ".join(parts[1:])
    if not isinstance(raw, dict):
        notes.append(f"lever not an object: {str(raw)[:40]}"); return None
    do = str(raw.get("do") or raw.get("call") or "").strip().lower().replace(" ", "_")
    if do in ("pace_up", "pace_down"):
        raw = dict(raw, dir=do.split("_")[1]); do = "pace"
    if do not in allowed:
        notes.append(f"lever '{do}' not allowed here, ignored"); return None
    if do in ("ride_it_out", "lock_in"):
        return {"do": do}
    if do == "late":
        call = str(raw.get("call") or raw.get("plan") or "").strip().lower().replace(" ", "_")
        if call not in LATE_CALLS:
            notes.append(f"late call {call!r} unknown, ignored"); return None
        if call == "close_with":
            pl = [q for q in (_player(x, names) for x in (raw.get("players") or [])) if q]
            pl = list(dict.fromkeys(pl))[:5]
            if len(pl) < 5:
                notes.append(f"close_with needs 5 known players, got {len(pl)}; ignored"); return None
            return {"do": "late", "call": call, "players": pl}
        return {"do": "late", "call": call}
    if do == "pace":
        d = str(raw.get("dir") or raw.get("value") or "").lower()
        if d not in ("up", "down"):
            notes.append(f"pace needs up/down, got {d!r}"); return None
        return {"do": "pace", "dir": d}
    if do in ("run", "avoid"):
        pl = _play(raw.get("play"))
        if not pl:
            notes.append(f"unknown play {raw.get('play')!r} ({do}) ignored"); return None
        return {"do": do, "play": pl}
    p = _player(raw.get("player"), names)
    if not p:
        notes.append(f"unknown player {raw.get('player')!r} ({do}) ignored"); return None
    if do == "minutes":
        try:
            dl = float(raw.get("delta"))
        except (TypeError, ValueError):
            notes.append(f"minutes {p}: delta {raw.get('delta')!r} not a number"); return None
        if abs(dl) > MAX_DELTA:
            notes.append(f"minutes {p}: delta {dl:+.0f} clipped to +-{MAX_DELTA}")
        dl = max(-MAX_DELTA, min(MAX_DELTA, round(dl)))
        if abs(dl) < 1:
            notes.append(f"minutes {p}: delta 0 ignored"); return None
        return {"do": "minutes", "player": p, "delta": int(dl)}
    if do == "start":
        q = _player(raw.get("for"), names)
        if not q or q == p:
            notes.append(f"start {p} for {raw.get('for')!r}: unknown/same player, ignored"); return None
        return {"do": "start", "player": p, "for": q}
    return {"do": do, "player": p}


_RULE = re.compile(r"(down|trail\w*|run|late)\D*(\d+)", re.I)


def validate(obj, names):
    """Raw reply object -> ({levers, timeouts, why}, notes). Clips, never raises."""
    notes = []
    if not isinstance(obj, dict):
        return None, ["reply is not a JSON object"]
    raw_l = obj.get("levers")
    if raw_l is None and isinstance(obj.get("actions"), list):
        raw_l = obj["actions"]; notes.append("used 'actions' as levers")
    if not isinstance(raw_l, list):
        return None, ["no 'levers' list"]
    levers, seen = [], set()
    for r in raw_l:
        lv = _lever(r, names, notes)
        if not lv:
            continue
        key = json.dumps(lv, sort_keys=True)
        if key in seen:
            notes.append(f"duplicate lever dropped: {lv['do']}"); continue
        seen.add(key); levers.append(lv)
    if len(levers) > 1:
        levers = [l for l in levers if l["do"] != "ride_it_out"]
    if len(levers) > MAX_LEVERS:
        notes.append(f"{len(levers)} levers, kept the first {MAX_LEVERS}"); levers = levers[:MAX_LEVERS]
    rules = []
    for r in obj.get("timeouts") or []:
        if not isinstance(r, dict):
            notes.append("timeout rule not an object, ignored"); continue
        m = _RULE.search(str(r.get("if") or ""))
        if not m:
            notes.append(f"timeout rule if={r.get('if')!r} not 'down N'/'run N', ignored"); continue
        g1 = m.group(1).lower()
        kind = "run" if g1 == "run" else ("late" if g1 == "late" else "down")
        n = int(m.group(2))
        lo, hi = (6, 20) if kind == "run" else ((1, 10) if kind == "late" else (3, 30))
        if not lo <= n <= hi:
            notes.append(f"timeout {kind} {n} clipped to {lo}-{hi}"); n = max(lo, min(hi, n))
        lv = _lever(r, names, notes, allowed=TIMEOUT_LEVERS)
        if not lv:
            continue
        rules.append({"if": kind, "n": n, "lever": lv})
    if len(rules) > MAX_RULES:
        notes.append(f"{len(rules)} timeout rules, kept {MAX_RULES}"); rules = rules[:MAX_RULES]
    why = str(obj.get("why") or obj.get("reasoning") or "")[:200]
    return {"levers": levers or [{"do": "ride_it_out"}], "timeouts": rules, "why": why}, notes


# ── levers -> bounded engine dials ──────────────────────────────────────────────────────
_ACT = {"feature": "feature", "fade": "take_him_out_of_it", "run": "run_play", "avoid": "stop_running",
        "lock_in": "lock_in", "ride_it_out": "ride_it_out"}


def _mul(a, b):
    """Multiply two side-dial fragments (numbers and per-key dicts)."""
    out = dict(a)
    for k, v in (b or {}).items():
        if isinstance(v, dict):
            sub = dict(out.get(k) or {})
            for kk, vv in v.items():
                sub[kk] = sub.get(kk, 1.0) * vv
            out[k] = sub
        else:
            out[k] = out.get(k, 1.0) * v
    return out


def lever_dials(levers, gmin):
    """[levers] -> (side_dials_raw, game_dials_raw, describe list)."""
    side, game, desc = {}, {}, []
    for lv in levers:
        do = lv["do"]
        if do == "minutes":
            m = max(1.0, float(gmin.get(lv["player"]) or 1.0))
            side = _mul(side, {"min_mult": {lv["player"]: (m + lv["delta"]) / m}})
            desc.append(f"minutes {lv['player']} {lv['delta']:+d}")
        elif do == "start":
            mp, mq = float(gmin.get(lv["player"]) or 10), float(gmin.get(lv["for"]) or 30)
            if mq > mp:
                side = _mul(side, {"min_mult": {lv["player"]: mq / max(1, mp), lv["for"]: mp / max(1, mq)}})
            desc.append(f"start {lv['player']} for {lv['for']}")
        elif do == "late":
            lt = dict(side.get("late") or {})
            if lv["call"] == "close_with":
                lt["close_with"] = list(lv["players"])
            else:
                lt[lv["call"]] = True
            side = dict(side, late=lt)
            desc.append(describe(lv))
        elif do == "pace":
            game["pace_mult"] = game.get("pace_mult", 1.0) * (ACT._PULL["push_pace"] if lv["dir"] == "up" else ACT._PULL["slow_it_down"])
            desc.append(f"pace {lv['dir']}")
        else:
            a = {"call": _ACT[do]}
            if lv.get("player"):
                a["player"] = lv["player"]
            if lv.get("play"):
                a["play"] = lv["play"]
            sd, gd, _ = ACT.compile_actions([a])
            side = _mul(side, sd)
            for k, v in gd.items():
                game[k] = game.get(k, 1.0) * v
            desc.append(f"{do}{' ' + (lv.get('player') or PT_CODE.get(lv.get('play'), lv.get('play') or '')) if do not in ('lock_in', 'ride_it_out') else ''}")
    return side, game, desc


def describe(lv):
    if lv["do"] == "late":
        return "late " + lv["call"] + (" " + "/".join(_last(n) for n in lv["players"]) if lv.get("players") else "")
    if lv["do"] == "minutes":
        return f"minutes {lv['player']} {lv['delta']:+d}"
    if lv["do"] == "start":
        return f"start {lv['player']} for {lv['for']}"
    if lv["do"] == "pace":
        return f"pace {lv['dir']}"
    tgt = lv.get("player") or PT_CODE.get(lv.get("play"), lv.get("play"))
    return lv["do"] + (f" {tgt}" if tgt else "")


# ── providers ───────────────────────────────────────────────────────────────────────────
def heuristic_reply(c):
    """Offline baseline: facts only. Starter out -> backup +4; clear play edge -> run/avoid;
    opponent's top threat play is a weak spot -> lock_in. Rules: run 10 -> lock_in, down 12 -> feature top usage."""
    lv = []
    for r in c.get("out_rows") or []:
        if r.get("depth_start"):
            sl = (c["depth"].get("slots") or {}).get(r.get("depth_slot") or "") or []
            nxt = next((e["name"] for e in sl if e.get("name") in c["names"]), None)
            if nxt:
                lv.append({"do": "minutes", "player": nxt, "delta": 4})
    good = [e for e in c["my_edges"] if e["edge"] is not None and e["freq"] >= .08]
    if good:
        b = max(good, key=lambda e: e["edge"])
        if b["edge"] >= .03:
            lv.append({"do": "run", "play": PT_CODE[b["play"]]})
        w = min(good, key=lambda e: e["edge"])
        if w["edge"] <= -.04:
            lv.append({"do": "avoid", "play": PT_CODE[w["play"]]})
    t = c["threats"][0] if c["threats"] else None
    if t and t.get("your_d") and t.get("lg") and t["your_d"] - t["lg"] >= .04:
        lv.append({"do": "lock_in"})
    if c.get("b2b_you") and not c.get("b2b_opp") and len(lv) < 4:   # 2026-10-30 basketball: tired legs -> slow it down
        lv.append({"do": "pace", "dir": "down"})
    top = max(c["roster"], key=lambda r: r["usg"] * r["min"])["name"] if c["roster"] else None
    rules = [{"if": "run 10", "do": "lock_in"}] + ([{"if": "down 12", "do": "feature", "player": top}] if top else [])
    return json.dumps({"levers": lv[:4] or [{"do": "ride_it_out"}], "timeouts": rules, "why": "heuristic: facts only"})


def _post_t(url, payload, headers, timeout):
    import urllib.request
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def _known_provider(prov):
    """True for any real coach transport: brain2's (xai/anthropic/ollama cloud) or the open registry (providers.REGISTRY)."""
    if prov in ("off", "heuristic", "stub", None, ""):
        return False
    import brain2
    if prov in brain2.PROVIDERS:
        return True
    try:
        import providers as PV
        return prov in PV.REGISTRY
    except Exception:                                # noqa: BLE001
        return False


def call_model(provider, system, user, model=None, temperature=0.2, timeout=None, seat=None):
    """timeout=None: brain2's transport (BRAIN2_TIMEOUT). A number: per-call socket timeout (timeout revisions).
    2026-11-13: OpenAI + every registry-only provider (Gemini, DeepSeek, Mistral, Groq, Together, OpenRouter,
    Bedrock, local Ollama, Custom) go through providers.call; xai / anthropic / ollama cloud keep this transport."""
    import brain2
    try:
        import providers as PV
        if provider in PV.REGISTRY and (provider == "openai" or provider not in brain2.PROVIDERS):
            return PV.call(provider, system, user, model=model, temperature=temperature, timeout=timeout or brain2.TIMEOUT, seat=seat)
    except ImportError:
        pass
    if timeout:
        class _B:                                    # same endpoints/keys, own timeout
            PROVIDERS, _dotenv_lookup = brain2.PROVIDERS, staticmethod(brain2._dotenv_lookup)
            _post = staticmethod(lambda u, p, h: _post_t(u, p, h, timeout))
        brain2 = _B
    cfg = brain2.PROVIDERS[provider]
    key = brain2._dotenv_lookup(cfg["keys"]) if cfg["keys"] else None
    if cfg["keys"] and not key:
        raise RuntimeError(f"{provider}: no API key ({'/'.join(cfg['keys'])})")
    if provider == "openai":                         # coach matchups: the real OpenAI key first
        key = brain2._dotenv_lookup(["OPENAI_API_KEY"]) or key
    model = model or brain2._dotenv_lookup([f"{provider.upper()}_MODEL"]) or cfg["model"]
    if provider == "anthropic":                      # Messages API (not OpenAI-compatible)
        d = brain2._post(cfg["url"], {"model": model, "max_tokens": 1024, "temperature": temperature,
                                      "system": system + "\nReply with ONLY the JSON object.",
                                      "messages": [{"role": "user", "content": user}]},
                         {"x-api-key": key, "anthropic-version": "2023-06-01"})
        return "".join(b.get("text", "") for b in d.get("content") or [] if b.get("type") == "text"), model
    msgs = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    if provider == "ollama":
        d = brain2._post(cfg["url"], {"model": model, "messages": msgs, "stream": False, "format": "json",
                                      "options": {"temperature": temperature}}, {"Authorization": f"Bearer {key}"})
        return (d.get("message") or {}).get("content", ""), model
    # 2026-11-13 seat safety: the generic LLM_BASE_URL only applies to the generic 'openai' transport; xAI uses
    # XAI_BASE_URL or its default endpoint, so a stray LLM_BASE_URL can never receive the xAI key.
    base = brain2._dotenv_lookup([f"{provider.upper()}_BASE_URL"] + (["LLM_BASE_URL"] if provider == "openai" else []))
    if provider == "openai" and not base:
        base = "https://api.openai.com/v1"
    url = (base.rstrip("/") + ("" if base.rstrip("/").endswith("/chat/completions") else "/chat/completions")) if base else cfg["url"]
    if not url:
        raise RuntimeError(f"{provider}: no endpoint")
    try:
        import providers as PV
        if not PV.base_url_ok(url):
            raise RuntimeError(f"{provider}: endpoint refused (https:// only)")
    except ImportError:
        pass
    d = brain2._post(url, {"model": model, "messages": msgs, "temperature": temperature,
                           "response_format": {"type": "json_object"}}, {"Authorization": f"Bearer {key}"})
    return d["choices"][0]["message"]["content"], model


def pregame(c, spec, persona, side, model=None, seat=None, timeout=None, deadline=None):
    """One coach, one call (+1 repair). Returns a result dict; never raises.
    timeout = per-call socket timeout (None: brain2.TIMEOUT); deadline = epoch seconds after which no call is made
    (2026-11-13 per-game coaching deadline): the coach then keeps neutral levers and deadline_reached is set."""
    import brain2
    try:                                            # coach memory: last game's levers + how it went (~20 tokens)
        import memory as MEM
        _mp = (seat or {}).get("provider") or str(spec or "").split(":", 1)[0] or None
        _mm = model or (seat or {}).get("model")
        c = dict(c, memory=MEM.line_for(persona, c["you"], provider=_mp, model=_mm))
    except Exception:                               # noqa: BLE001
        pass
    user = render(c)
    system = system_for(persona)
    res = {"side": side, "team": c["ya"], "spec": spec, "persona": persona, "ok": False, "calls": [],
           "levers": [{"do": "ride_it_out"}], "timeouts": [], "why": None, "notes": [], "error": None,
           "hard_fail": False, "neutral": True, "brief": user, "system_tokens": tokens(system), "brief_tokens": tokens(user)}
    prov = (spec or "heuristic").split(":")[0]
    want_model = model
    res["provider"], res["model_requested"] = prov, model
    msg = user
    for attempt in (1, 2):
        t0 = time.time()
        call_timeout = timeout
        if deadline is not None and prov not in ("heuristic", "stub"):
            left = deadline - t0
            if left <= 5:
                res["calls"].append({"attempt": attempt, "ok": False, "error": "coach deadline reached before the pregame call",
                                     "seconds": 0.0, "model": want_model, "provider": prov, "skipped": "deadline"})
                res.update(error="coach deadline reached before the pregame call", deadline_reached=True)
                break
            call_timeout = min(float(timeout or left), left)
        try:
            if prov == "heuristic":
                text, model = heuristic_reply(c), "heuristic"
            elif prov == "stub":
                text, model = STUB(side, system, msg, attempt), "stub"
            elif _known_provider(prov):
                text, model = call_model(prov, system, msg, model=want_model, seat=seat, timeout=call_timeout)
            else:
                raise RuntimeError(f"unknown provider {prov!r}")
        except Exception as e:                      # noqa: BLE001
            m, hard = brain2._classify_api_error(e) if prov not in ("stub", "heuristic") else (f"{type(e).__name__}: {e}", False)
            res["calls"].append({"attempt": attempt, "ok": False, "error": m, "seconds": round(time.time() - t0, 1), "model": want_model, "provider": prov})
            res.update(error=m, hard_fail=hard)
            if hard or attempt == 2:
                break
            continue
        call = {"attempt": attempt, "model": model, "provider": prov, "seconds": round(time.time() - t0, 1),
                "in_tokens": tokens(system) + tokens(msg), "out_tokens": tokens(str(text)), "reply": str(text)[:1500]}
        obj = brain2._extract_json(text)
        val, notes = validate(obj, c["names"]) if obj is not None else (None, ["malformed JSON"])
        call["ok"] = val is not None
        res["calls"].append(call)
        if val is not None:
            res.update(ok=True, neutral=False, error=None, notes=notes, **val)
            break
        res["notes"] += notes
        res["error"] = "malformed reply: " + "; ".join(notes)
        msg = (user + "\n\nYOUR LAST REPLY WAS INVALID (" + "; ".join(notes)[:160] +
               "). Reply with ONLY the JSON object in the format above.")
    if not res["ok"]:
        res["levers"], res["timeouts"] = [{"do": "ride_it_out"}], []
        res["failure"] = res["error"]
    # coach matchups: ANY failed non-Grok coach (Claude, OpenAI, Gemini, Bedrock, ...) falls back to Grok (xAI) and says so
    if not res["ok"] and not res.get("deadline_reached") and prov not in ("xai", "stub", "heuristic") and os.environ.get("KALSHI_COACH_FALLBACK", "1") != "0":
        fb = "xai:" + (persona if persona in ("grok", "gork") else "grok")
        log(f"{c['ya']} ({spec} {want_model or ''}) FAILED ({res.get('error')}) -> fallback {fb}")
        r2 = pregame(c, fb, persona, side, timeout=timeout, deadline=deadline)
        r2["fallback"] = {"from": spec, "to": fb, "error": res.get("error")}
        r2["calls"] = res["calls"] + r2["calls"]
        return r2
    for n in res["notes"]:
        log(f"{c['ya']} ({spec}) note: {n}")
    if res.get("failure"):
        log(f"{c['ya']} ({spec}) FAILED -> neutral: {res['failure']}")
    return res


# ── live timeout revision (2026-11-12) ───────────────────────────────────────────────────
def render_timeout_state(st):
    """Live state -> compact text (~400-700 tokens)."""
    you = st["score"]["you"]; opp = st["score"]["opp"]
    L = [f"TIMEOUT {st['team'].upper()} | Q{st['quarter']} {st['clock']} | score you {you} - opp {opp} ({st['margin']:+d}) | possessions {st['possessions']}",
         f"trigger: {st['trigger']} | opponent run since your last timeout: {st['opp_run_since_last_timeout']}",
         f"timeouts left: you {st['timeouts_remaining']['you']}, opp {st['timeouts_remaining']['opp']} | {st['reserve_rule']}",
         f"team fouls this period: you {st['team_fouls']['you']}, opp {st['team_fouls']['opp']} | you shoot bonus: {st['bonus']['you_shoot_bonus']} | opp shoots bonus: {st['bonus']['opp_shoots_bonus']}",
         f"foul trouble: {', '.join(st['foul_trouble']) or 'none'} | fouled out: {', '.join(st['fouled_out']) or 'none'} | foul policy: {st['foul_policy']}",
         "ROSTER name|on|min/plan|stint|pts reb ast|fg 3p|pf|form"]
    for r in st["players"]:
        L.append(f"{r['name']}|{'ON' if r['on'] else 'bench'}|{r['min']}/{r['plan_min']}|{r['stint_min']}|{r['pts']} {r['reb']} {r['ast']}|{r['fg']} {r['tp']}|{r['pf']}|{r['form']}")
    L.append("OPP TOP: " + "; ".join(f"{r['name']} {r['pts']}p {r['pf']}pf" for r in st["opp_top"]))
    p = st.get("plan") or {}
    L.append("CURRENT PLAN levers: " + ", ".join(describe(l) for l in p.get("levers") or []) +
             " | timeout rules: " + (", ".join(f"{r['if']} {r['n']} -> {describe(r['lever'])}" for r in p.get("timeouts") or []) or "none") +
             (f" | closing: {'/'.join(p['closing'])}" if p.get("closing") else ""))
    return "\n".join(L)


def validate_revision(obj, names):
    """Timeout reply -> (plan, notes). Same lever/timeout validation as pregame + rotation/foul_trouble/closing."""
    plan, notes = validate(obj, names)
    if plan is None:
        return None, notes
    rot = []
    for r in (obj.get("rotation") or [])[:3]:
        if not isinstance(r, dict):
            continue
        p = _player(r.get("player"), names)
        try:
            d = max(-MAX_DELTA, min(MAX_DELTA, int(round(float(r.get("delta"))))))
        except (TypeError, ValueError):
            d = 0
        if p and d:
            rot.append({"player": p, "delta": d})
        else:
            notes.append(f"rotation {r!r} ignored")
    plan["rotation"] = rot
    ft = str(obj.get("foul_trouble") or "sit").lower()
    plan["foul_trouble"] = ft if ft in ("sit", "ride") else "sit"
    cl = [q for q in (_player(x, names) for x in (obj.get("closing") or [])) if q]
    cl = list(dict.fromkeys(cl))[:5]
    if cl and len(cl) < 5:
        notes.append(f"closing needs 5 known players, got {len(cl)}; ignored"); cl = []
    plan["closing"] = cl
    return plan, notes


STUB_TIMEOUT = None   # tests: fn(side, system, user) -> reply text (or raise)


def timeout_revision(state, coach, names, timeout_s=120, deadline=None):
    """One live call for the coach of the team taking the timeout. coach = {provider, model, persona, label}.
    Returns {'ok', 'plan', 'notes', 'error', 'call'}; never raises. A failed non-Grok call falls back to Grok once (logged); a Grok failure keeps the plan."""
    prov, model, persona = coach.get("provider") or "heuristic", coach.get("model"), coach.get("persona") or "grok"
    system = (GORK_PREFIX + "\n\n" + TIMEOUT_SYSTEM) if persona == "gork" else TIMEOUT_SYSTEM
    user = render_timeout_state(state)
    call = {"coach": coach.get("label") or persona.title(), "persona": persona, "provider": prov, "model": model,
            "in_tokens": tokens(system) + tokens(user)}
    t0 = time.time()
    try:
        if prov == "stub":
            text = STUB_TIMEOUT(state["team"], system, user)
        elif prov == "heuristic":
            p = state.get("plan") or {}
            text = json.dumps({"levers": p.get("levers") or [{"do": "ride_it_out"}], "timeouts": [
                {"if": f"{r['if']} {r['n']}", **r["lever"]} for r in p.get("timeouts") or []], "why": "heuristic: keep plan"})
        else:
            if not _known_provider(prov):
                raise RuntimeError(f"unknown provider {prov!r}")
            try:
                text, model = call_model(prov, system, user, model=model, timeout=timeout_s, seat=coach)
            except Exception as e1:                  # noqa: BLE001
                # 2026-11-13: a failed non-Grok timeout call falls back to Grok (xAI) once, logged + recorded
                if prov in ("xai",) or os.environ.get("KALSHI_COACH_FALLBACK", "1") == "0":
                    raise
                if deadline is not None and deadline - time.time() <= 5:   # 2026-11-13: no fallback past the game deadline
                    raise
                import brain2
                err1 = brain2._classify_api_error(e1)[0]
                fbp = persona if persona in ("grok", "gork") else "grok"
                log(f"TIMEOUT {state['team']} ({prov}:{model}) FAILED ({err1}) -> fallback xai:{fbp}")
                call["fallback"] = {"from": f"{prov}:{model}", "to": f"xai:{fbp}", "error": err1}
                fsys = (GORK_PREFIX + "\n\n" + TIMEOUT_SYSTEM) if fbp == "gork" else TIMEOUT_SYSTEM
                text, model = call_model("xai", fsys, user, model=None,
                                         timeout=timeout_s if deadline is None else max(1.0, min(timeout_s, deadline - time.time())))
                call["provider"] = "xai"
            call["model"] = model
    except Exception as e:                           # noqa: BLE001
        call["seconds"] = round(time.time() - t0, 1)
        err = f"{type(e).__name__}: {e}"
        try:
            import brain2
            err = brain2._classify_api_error(e)[0] if prov not in ("stub", "heuristic") else err
        except Exception:                            # noqa: BLE001
            pass
        log(f"TIMEOUT {state['team']} ({prov}:{model}) coach_failure -> plan kept: {err}")
        return {"ok": False, "plan": None, "notes": [], "error": err, "call": call}
    call["seconds"] = round(time.time() - t0, 1)
    call["out_tokens"] = tokens(str(text))
    call["reply"] = str(text)[:1200]
    try:
        import brain2
        obj = brain2._extract_json(text)
    except Exception:                                # noqa: BLE001
        try:
            obj = json.loads(text)
        except Exception:                            # noqa: BLE001
            obj = None
    plan, notes = validate_revision(obj, names) if isinstance(obj, dict) else (None, ["malformed JSON"])
    if plan is None:
        log(f"TIMEOUT {state['team']} ({prov}:{model}) invalid reply -> plan kept: {notes}")
        return {"ok": False, "plan": None, "notes": notes, "error": "invalid reply: " + "; ".join(notes)[:200], "call": call}
    return {"ok": True, "plan": plan, "notes": notes, "error": None, "call": call}


# ── engine-side timeout rules ───────────────────────────────────────────────────────────
def rule_coach(rules, base, gmin):
    """Court coach_fn that fires each pre-set rule once. base = clamped pre-game dials."""
    fired = {"home": set(), "away": set()}
    log_ = []

    def check(side, margin, run, late=False):
        for i, r in enumerate(rules.get(side) or []):
            if i in fired[side]:
                continue
            if r["if"] == "late":
                if late and abs(margin) <= r["n"]:
                    return i, r
                continue
            if (r["if"] == "down" and margin <= -r["n"]) or (r["if"] == "run" and run >= r["n"]):
                return i, r
        return None, None

    def fn(side, state):
        try:
            mm, ss = str(state.get("clock") or "9:99").split(":")
            late = int(state.get("quarter") or 0) >= 4 and int(mm) * 60 + int(ss) <= 120
        except ValueError:
            late = False
        i, r = check(side, state["margin_for_you"], state["opponent_outscored_you_by_since_last_timeout"], late)
        if r is None:
            return "no rule met", None
        fired[side].add(i)
        if r["lever"]["do"] == "late":                  # late-game plan, not a dial (court.Court.late)
            sd, _g, _d = lever_dials([r["lever"]], gmin.get(side) or {})
            log_.append({"side": side, "rule": f"{r['if']} {r['n']}", "lever": describe(r["lever"]),
                         "q": state["quarter"], "clock": state["clock"]})
            return f"RULE {r['if']} {r['n']} -> {describe(r['lever'])}", {"late": sd.get("late") or {}}
        sd, _g, _d = lever_dials([r["lever"]], gmin.get(side) or {})
        lever = J.clamp_dials({side: sd})[side]
        merged = _mul({k: v for k, v in base[side].items()}, lever)
        log_.append({"side": side, "rule": f"{r['if']} {r['n']}", "lever": describe(r["lever"]),
                     "q": state["quarter"], "clock": state["clock"]})
        return f"RULE {r['if']} {r['n']} -> {describe(r['lever'])}", merged
    fn.check, fn.fired, fn.log = check, fired, log_
    return fn


def make_court(hpb, apb, lg, dials, rules, gmin, **kw):
    """A Court whose timeout trigger also fires when a pending rule's condition is met."""
    import court as COURT
    coach = rule_coach(rules, J.clamp_dials(dials), gmin)

    class RuleCourt(COURT.Court):
        def want_timeout(self, side):
            if super().want_timeout(side):
                return True
            if self.timeouts[side] <= 0 or self.poss_no - self.last_to[side] < COURT.TIMEOUT_COOLDOWN_POSS:
                return False
            other = "away" if side == "home" else "home"
            i, _ = coach.check(side, self.score[side] - self.score[other], self.since_to[side])
            return i is not None and self.clock > 25

        def _late_hook(self, side):                     # 'late N' rules fire in the last 2:00 of the 4th
            other = "away" if side == "home" else "home"
            i, _ = coach.check(side, self.score[side] - self.score[other], self.since_to[side], late=True)
            return i is not None

        def want_late_timeout(self, side):
            other = "away" if side == "home" else "home"
            d = self.score[side] - self.score[other]
            return (self.timeouts[side] > 0 and not self.cz.get("late_to_" + side) and self._late_hook(side))
    return RuleCourt(hpb, apb, lg, dials=dials, **kw), coach
