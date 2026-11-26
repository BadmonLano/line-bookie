#!/usr/bin/env python3
"""
series.py - a 7-game playoff series where the coaches REMEMBER.

THE POINT
  Every test so far treated each game as a fresh universe: same inputs, same dials, no idea
  what happened last time. Real coaches do not work that way. They walk into Game 4 carrying
  Game 3 - what got run on them, who they leaned on too hard, what the other guy took away.

  This runs games 1..7 with that baggage. Before each game each coach receives:
      - the series score, and how each previous game actually went
      - THEIR OWN past dials and what those dials produced   (did it work?)
      - the opponent's observed tendencies                    (what is he doing to me?)
      - cumulative minutes load on their rotation             (who is running on fumes?)
      - the pre-game narrative for this game, if one is on file
  and returns dials for their own team only. Then the game is played on a real clock in
  court.py, with timeouts where each coach can adjust again mid-game.

TWO RUNS, AND THE DIFFERENCE BETWEEN THEM IS THE EXPERIMENT
  --blind    (default) coaches see only what a coach could know before tip-off.
  --oracle   coaches are ALSO shown what actually happened in the real game.

  --oracle is not a better simulation, it is a different question. Blind asks "how close do
  they get". Oracle asks "given the answer, do they steer toward it, and how?" If oracle
  barely beats blind, the coaches are not really using information - they are decorating.

HONEST LIMITS
  - One game per matchup is ONE SAMPLE (spread on a total is about +/-20). A series result
    here is a story, not a forecast. Run --repeat N to see how unstable it is.
  - The engine anchors team scoring to off_rating, so a coach can reshuffle who shoots much
    more easily than he can change how much the team scores. eff_mult (+/-6%) and tov_mult
    are the only dials that really move a scoreboard. Do not expect coaching to swing 20.

USAGE
  python series.py spurs knicks --home-coach xai:grok --away-coach xai:gork
  python series.py spurs knicks --home-coach xai:grok --away-coach xai:gork --oracle
  python series.py spurs knicks --home-coach heuristic --away-coach heuristic --quiet
  python series.py spurs knicks --home-coach xai:grok --away-coach xai:gork --scout xai:grok

ONE GAME AT A TIME
  A full series is 7 games x 2 coaches x ~8 stoppages and takes a while. --game N plays a
  SINGLE game, loading everything that happened before it from the saved series file, then
  writes the result back. So you can watch Game 3, read it, and only then run Game 4 - and
  the coaches carry the same baggage they would have in one long run.

  python series.py spurs knicks --game 1 --home-coach xai:grok --away-coach xai:gork
  python series.py spurs knicks --game 2 ...        # picks up from the saved state
  python series.py spurs knicks --standings         # where the series is, no games played
  python series.py spurs knicks --reset             # wipe it and start over
"""

import os
import sys
import json
import glob
import unicodedata
from pathlib import Path

import jengine as sim
import jgame as J
import court as C
import staff

try:
    import brain2
except ImportError:
    brain2 = None

try:
    from line_bookie import P
    SERIES_DIR = P.series
    NARRATIVE_DIR = P.narratives
except ImportError:
    SERIES_DIR = Path("series")
    NARRATIVE_DIR = Path("narratives")

# NBA Finals / conference finals 2-2-1-1-1: which games are at the higher seed's building
HOME_GAMES = {1, 2, 5, 7}


def _norm(s):
    t = unicodedata.normalize("NFKD", s or "")
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    for ch in (".", "'", "’"):
        t = t.replace(ch, "")
    for ch in ("-", ","):
        t = t.replace(ch, " ")
    return " ".join(w for w in t.split()
                    if w not in ("jr", "sr", "ii", "iii", "iv", "v"))


# ── narrative ────────────────────────────────────────────────────────────────
def load_narrative(a, b, season, game_no):
    """Pre-game context for one game: venue, crowd, who is in the building, storyline.

    PRE-GAME ONLY. A narrative that mentions how the game went leaks the answer straight into
    the blind run and quietly turns it into the oracle run. The loader strips nothing - it is
    on whoever writes the file. Each entry should carry a source and a date so we can tell a
    reported fact from a vibe someone typed.
    """
    for name in (f"{a}_{b}_{season}.json", f"{b}_{a}_{season}.json"):
        f = NARRATIVE_DIR / name
        if f.exists():
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return None
            return (d.get("games") or {}).get(str(game_no))
    return None


# ── the baggage ──────────────────────────────────────────────────────────────
def build_memory(history, folder, opp_folder):
    """Everything this coach carries into the next game."""
    mine, load = [], {}
    for h in history:
        me = "home" if h["home"] == folder else "away"
        them = "away" if me == "home" else "home"
        mine.append({
            "game": h["game_no"],
            "venue": "home" if me == "home" else "away",
            "result": "WON" if h["winner"] == folder else "LOST",
            "score": f"{h['score'][me]}-{h['score'][them]}",
            "my_dials_that_game": h["pregame_dials"].get(folder),
            "what_it_produced": {
                "my_points": h["score"][me],
                "their_points": h["score"][them],
                "my_top_scorers": [f"{r['name']} {r['pts']}"
                                   for r in (h["lines_home"] if me == "home"
                                             else h["lines_away"])[:3]],
                "their_top_scorers": [f"{r['name']} {r['pts']}"
                                      for r in (h["lines_away"] if me == "home"
                                                else h["lines_home"])[:3]],
            },
            "my_timeouts": [t for t in h["timeout_log"] if t["side"] == me],
        })
        for r in (h["lines_home"] if me == "home" else h["lines_away"]):
            load[r["name"]] = round(load.get(r["name"], 0) + (r["min"] or 0), 1)

    wins = sum(1 for h in history if h["winner"] == folder)
    losses = len(history) - wins
    return {
        "series_record": f"{wins}-{losses}",
        "games_played": len(history),
        "my_games": mine,
        "cumulative_minutes_this_series": dict(
            sorted(load.items(), key=lambda kv: -kv[1])[:10]),
        "self_check": ("You have lost the last two. Whatever you have been doing is not "
                       "working - change something real."
                       if len(mine) >= 2 and all(g["result"] == "LOST" for g in mine[-2:])
                       else None),
    }


def build_pregame_packet(folder, opp, game_no, series_score, memory, narrative,
                         playoff, rotation, is_home, oracle=None, history=None,
                         scout_spec=None, model=None, cup=False):
    pkt = brain2.build_packet(folder, opp, playoff=playoff, cup=cup, rotation=rotation,
                              game_no=game_no, series_score=series_score,
                              roster="historical")
    pkt["you_are_coaching"] = folder
    pkt["venue"] = "your building" if is_home else "on the road"
    pkt["series_memory"] = memory
    desk = staff.pregame_desk(folder, opp, history=history)
    if desk:
        pkt["your_staff"] = desk
    # the one LLM on the staff. Prose only - it cannot touch a dial - and it is labelled as
    # interpretation so the coach does not read it as measured fact.
    if scout_spec and history:
        raw_counts = staff.scout(history, folder, opp)
        report, smeta = brain2.advance_scout(raw_counts, opp, spec=scout_spec, model=model)
        if report:
            pkt["scouting_report"] = {
                "author": f"advance scout ({scout_spec})",
                "status": "INTERPRETATION of the counted data in your_staff.advance_scout, "
                          "written by a model. Treat the counts as fact and this as opinion.",
                "report": report,
            }
    if narrative:
        pkt["pre_game_narrative"] = narrative
    if oracle:
        pkt["ORACLE"] = {
            "warning": "This is what ACTUALLY happened in this game. You would not normally "
                       "have it. Use it, and say in your reasoning how it changed your dials.",
            **oracle,
        }
    return pkt


# ── one game ─────────────────────────────────────────────────────────────────
def play_game(hpb, apb, lg, game_no, *, playoff, rotation, seed, dials,
              home_coach, away_coach, model, quiet, slow, cup=False):
    ct = C.Court(hpb, apb, lg, playoff=playoff, cup=cup, rotation=rotation, seed=seed,
                 dials=dials, quiet=quiet, slow=slow)
    if not quiet:
        print("\n" + "=" * 78)
        print(f"  GAME {game_no}   {apb['folder'].upper()} at {hpb['folder'].upper()}"
              f"    {ct.n_poss} poss/team")
        print("=" * 78)
    res = ct.play(C.make_coach(home_coach, away_coach, model))
    if not quiet:
        ct.scoreboard()
    res["game_no"] = game_no
    return res


# ── resume: play one game at a time ──────────────────────────────────────────
def _state_path(a, b, season, oracle, seed):
    return SERIES_DIR / f"{a}_{b}_{season}_{'oracle' if oracle else 'blind'}_seed{seed}.json"


def load_state(a, b, season, oracle, seed):
    f = _state_path(a, b, season, oracle, seed)
    if not f.exists():
        return None
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def save_state(state, a, b, season, oracle, seed):
    SERIES_DIR.mkdir(parents=True, exist_ok=True)
    f = _state_path(a, b, season, oracle, seed)
    f.write_text(json.dumps(state, indent=1, default=str), encoding="utf-8")
    return f


def standings(a, b, season=2026, oracle=False, seed=0):
    st = load_state(a, b, season, oracle, seed)
    if not st:
        print(f"\n  no saved {'oracle' if oracle else 'blind'} series for {a} vs {b} "
              f"(seed {seed}). --game 1 starts it.\n")
        return 0
    w = st.get("wins") or {}
    print("\n" + "=" * 70)
    print(f"  {a.upper()} {w.get(a,0)} - {w.get(b,0)} {b.upper()}"
          f"   ({'oracle' if oracle else 'blind'}, seed {seed})")
    print("=" * 70)
    for g in st.get("games", []):
        print(f"  G{g['game_no']}  {g['away']} {g['score']['away']} @ "
              f"{g['home']} {g['score']['home']}   -> {g['winner']}")
    nxt = len(st.get("games", [])) + 1
    if max(w.values() or [0]) >= 4:
        print("\n  series over.")
    else:
        print(f"\n  next: --game {nxt}")
    print()
    return 0

# ── the series ───────────────────────────────────────────────────────────────
def run_series(a, b, season=2026, *, home_coach="xai:grok", away_coach="xai:gork",
               model=None, playoff=True, cup=False, rotation=None, oracle=False, seed=0,
               quiet=False, slow=False, save=True, scout_spec=None, only_game=None):
    cfg = sim.load_teams_config()
    lg = J.league_context(list(cfg.keys()))
    # Replay of a past series. Keep the 2025-26 minutes roster.
    pbs = {a: J.load_playbook(a, roster="historical"), b: J.load_playbook(b, roster="historical")}
    for k, pb in pbs.items():
        if not pb["players"]:
            print(f"  no player data for {k}"); return None

    # Always load the real series so the SUMMARY can score us. Only --oracle passes any of
    # it into a coach's packet. Scoring the run is not leakage; telling the coach is.
    real = _load_real_series(a, b, season)

    print("\n" + "#" * 78)
    print(f"#  {a.upper()} vs {b.upper()}  -  best of 7, {season}")
    print(f"#  coaches:  {a} = {home_coach}   |   {b} = {away_coach}")
    ctx = "nba cup" if cup else ("playoff" if playoff else "regular")
    print(f"#  sim context: {ctx}   pace/eff from jgame (cup is half the playoff gap)")
    print(f"#  mode:     {'ORACLE (coaches shown the real result)' if oracle else 'BLIND'}")
    print(f"#  scout:    {scout_spec or 'none (counted data only, no LLM report)'}")
    print(f"#  {a} hosts games {sorted(HOME_GAMES)}")
    print("#" * 78)

    # resume: everything that already happened is the coaches' baggage
    history, wins = [], {a: 0, b: 0}
    if only_game:
        prior = load_state(a, b, season, oracle, seed)
        if prior:
            history = [g for g in prior.get("games", []) if g["game_no"] < only_game]
            for g in history:
                wins[g["winner"]] = wins.get(g["winner"], 0) + 1
            if history:
                print(f"#  resumed: {len(history)} game(s) of history, "
                      f"{a} {wins[a]}-{wins[b]} {b}")
        elif only_game > 1:
            print(f"#  no saved history - playing game {only_game} as if the series "
                  f"started here")

    targets = [only_game] if only_game else range(1, 8)
    for game_no in targets:
        if not only_game and max(wins.values()) == 4:
            break
        a_home = game_no in HOME_GAMES
        hf, af = (a, b) if a_home else (b, a)
        hpb, apb = pbs[hf], pbs[af]
        hcoach = home_coach if hf == a else away_coach
        acoach = away_coach if hf == a else home_coach

        series_score = f"{a} {wins[a]} - {wins[b]} {b}"
        narrative = load_narrative(a, b, season, game_no)

        # each coach sets HIS OWN team's dials, carrying his own baggage
        dials, notes = {"game": {}, "home": {}, "away": {}}, {}
        paces = []
        for side, folder, opp, spec in (("home", hf, af, hcoach), ("away", af, hf, acoach)):
            if not spec or spec in ("off",) or brain2 is None:
                continue
            mem = build_memory(history, folder, opp)
            orc = real.get(game_no) if oracle else None
            pkt = build_pregame_packet(folder, opp, game_no, series_score, mem, narrative,
                                       playoff, rotation if not (cup and rotation is None) else J.CUP_ROTATION,
                                       is_home=(side == "home"), cup=cup,
                                       oracle=orc, history=history,
                                       scout_spec=scout_spec, model=model)
            if spec == "heuristic":
                raw = brain2.heuristic_dials(pkt)
                D = J.clamp_dials(raw)
                notes[folder] = raw.get("reasoning")
            else:
                D, meta = brain2.get_dials(pkt, spec=spec, model=model, use_cache=False,
                                           side=side)
                if meta.get("error"):
                    notes[folder] = f"[coach unreachable: {meta['error']}]"
                else:
                    _c = meta.get("called")
                    notes[folder] = ((f"CALLED: {_c}  |  " if _c else "")
                                     + (meta.get("reasoning") or ""))
            dials[side] = D[side]
            paces.append(D["game"]["pace_mult"])
        dials["game"]["pace_mult"] = (sum(paces) / len(paces)) if paces else 1.0

        if not quiet:
            print(f"\n  --- pre-game {game_no}  ({series_score}) ---")
            if narrative:
                print(f"  narrative: {narrative.get('summary', narrative)}")
            for folder, why in notes.items():
                print(f"  {folder} coach: \"{why or 'no reason given'}\"")
            print(f"  agreed pace x{dials['game']['pace_mult']:.3f}")

        res = play_game(hpb, apb, lg, game_no, playoff=playoff, cup=cup, rotation=rotation,
                        seed=seed * 100 + game_no, dials=dials,
                        home_coach=hcoach, away_coach=acoach, model=model,
                        quiet=quiet, slow=slow)
        res["pregame_dials"] = {hf: dials["home"], af: dials["away"]}
        res["pregame_notes"] = notes
        # A COACH THAT NEVER ANSWERED IS NOT A COACH.
        # When the API is unreachable brain2 fails closed to neutral dials, which is the right
        # behaviour - but the game still finishes and the summary still prints a tidy MAE. Run
        # six of these one at a time and it is very easy to bank a number that was produced by
        # nobody coaching. Count the dead calls and carry them on the record.
        _dead = sum(1 for v in notes.values() if "[coach unreachable" in str(v))
        _dead += sum(1 for t in (res.get("timeout_log") or [])
                     if "[coach unreachable" in str(t.get("note", "")))
        res["coach_failures"] = _dead
        res["series_score_before"] = series_score
        wins[res["winner"]] += 1
        history.append(res)

        print(f"\n  >>> GAME {game_no}: {res['away']} {res['score']['away']} - "
              f"{res['home']} {res['score']['home']}   |   series {a} {wins[a]}-{wins[b]} {b}")

    out = {"a": a, "b": b, "season": season, "mode": "oracle" if oracle else "blind",
           "coaches": {a: home_coach, b: away_coach}, "wins": wins, "games": history}

    if only_game:
        done = max(wins.values()) >= 4
        print("\n" + "#" * 78)
        print(f"#  SERIES {a.upper()} {wins[a]} - {wins[b]} {b.upper()}"
              + ("   SERIES OVER" if done else f"   next: --game {only_game + 1}"))
        print("#" * 78)
        _summary(history, a, b, real)
    else:
        champ = max(wins, key=wins.get)
        print("\n" + "#" * 78)
        print(f"#  SERIES: {champ.upper()} wins {wins[champ]}-{wins[min(wins, key=wins.get)]}")
        print("#" * 78)
        _summary(history, a, b, real)

    if save:
        f = save_state(out, a, b, season, oracle, seed)
        print(f"\n  saved {f}")
    return out


def _load_real_series(a, b, season):
    """The actual box scores, keyed by game number - for --oracle and for scoring."""
    base = SERIES_DIR.parent / "backtest"
    for name in (f"{a}_{b}_{season}.json", f"{b}_{a}_{season}.json"):
        f = base / name
        if not f.exists():
            continue
        d = json.loads(f.read_text(encoding="utf-8"))
        out = {}
        for i, g in enumerate(d.get("actual_box") or [], 1):
            bx, ha, aa = g.get("box") or {}, g.get("home_abbr"), g.get("away_abbr")
            hp = sum(float(r.get("PTS") or 0) for r in (bx.get(ha) or []))
            ap = sum(float(r.get("PTS") or 0) for r in (bx.get(aa) or []))
            out[i] = {"real_home_abbr": ha, "real_away_abbr": aa,
                      "real_score": f"{aa} {ap:.0f} @ {ha} {hp:.0f}",
                      "real_total": hp + ap, "real_margin": hp - ap}
        return out
    return {}


def _summary(history, a, b, real):
    print(f"\n  {'G':<3}{'matchup':<26}{'sim':<14}{'real':<16}{'tot err':>9}{'TO':>6}")
    print("  " + "-" * 76)
    errs = []
    for h in history:
        r = real.get(h["game_no"]) if real else None
        simstr = f"{h['score']['away']}-{h['score']['home']}"
        realstr = r["real_score"] if r else "-"
        err = (h["total"] - r["real_total"]) if r else None
        if err is not None:
            errs.append(err)
        tos = sum(h["timeouts_used"].values())
        print(f"  {h['game_no']:<3}{h['away']+' @ '+h['home']:<26}{simstr:<14}"
              f"{realstr:<16}{(f'{err:+.0f}' if err is not None else '-'):>9}{tos:>6}")
    dead = [(h["game_no"], h.get("coach_failures", 0)) for h in history
            if h.get("coach_failures")]
    if errs and not dead:
        print("  " + "-" * 76)
        print(f"  total MAE vs the real series: {sum(abs(e) for e in errs)/len(errs):.1f}"
              f"   (bias {sum(errs)/len(errs):+.1f})")
    if dead:
        print("  " + "!" * 76)
        print("  COACH UNREACHABLE - THIS RESULT IS NOT A COACHED GAME.")
        for g, n in dead:
            print(f"    game {g}: {n} coach call(s) failed and fell back to neutral dials")
        print("  MAE is withheld: it would score the engine's own baseline, not the coach.")
        print("  Fix the connection and re-run these games before reading anything into them.")
        print("  " + "!" * 76)
    print("\n  Reminder: one game per matchup is one sample. Re-run with a different --seed")
    print("  before reading anything into a 4-2.")


def main(argv):
    args = [x for x in argv if not x.startswith("--")]
    if len(args) < 2:
        print(__doc__); return 2

    def opt(flag, cast=str, default=None):
        if flag in argv:
            i = argv.index(flag)
            if i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                try:
                    return cast(argv[i + 1])
                except ValueError:
                    return default
        return default

    reps = opt("--repeat", int, 1) or 1
    base_seed = opt("--seed", int, 0) or 0
    season = opt("--season", int, 2026) or 2026
    oracle = "--oracle" in argv

    if "--reset" in argv:
        f = _state_path(args[0], args[1], season, oracle, base_seed)
        if f.exists():
            f.unlink()
            print(f"  deleted {f}")
        else:
            print("  nothing saved to reset")
        return 0
    if "--standings" in argv:
        return standings(args[0], args[1], season, oracle, base_seed)
    outs = []
    for r in range(reps):
        outs.append(run_series(
            args[0], args[1], season,
            home_coach=opt("--home-coach", default="xai:grok"),
            away_coach=opt("--away-coach", default="xai:gork"),
            model=opt("--model"),
            playoff=("--regular" not in argv) and not ("--cup" in argv and "--playoff" not in argv),
            cup="--cup" in argv and "--playoff" not in argv,
            rotation=opt("--rotation", J.parse_rotation),
            oracle=oracle,
            seed=base_seed + r,
            only_game=opt("--game", int),
            quiet="--quiet" in argv,
            scout_spec=opt("--scout"),
            slow="--slow" in argv,
            save="--no-save" not in argv))
    if reps > 1:
        print("\n" + "=" * 78)
        print(f"  {reps} RUNS OF THE SAME SERIES - this is the instability, read it before")
        print("  believing any single result")
        print("=" * 78)
        for i, o in enumerate(outs):
            if o:
                w = o["wins"]
                champ = max(w, key=w.get)
                print(f"    seed {base_seed+i}: {champ} in "
                      f"{w[champ]}-{w[min(w, key=w.get)]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
