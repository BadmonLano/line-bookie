#!/usr/bin/env python3
"""
predict.py — FORWARD prediction vs a real game. No peeking.

Runs the possession engine using ONLY the weights (team pace + off_rating + play-type mix,
player usage x minutes, TS/reb/ast rates) and compares the result to what actually happened in
a specific game of a saved series. Unlike boxmatch.py — which feeds the sim the real minutes and
real possessions — this predicts everything: pace, score, winner, and the box.

This is the honest test of "do the weights get the outcome".

Reads the saved series pull (kalshi/backtest/<a>_<b>_<season>.json). READ-ONLY.

Usage:
  python predict.py spurs knicks --game 3 [--season 2026] [--sims 10000]
  python predict.py spurs knicks --all                    # every game in the series
  python predict.py spurs knicks --all --brain2 heuristic  # with the Brain 2 coach
  python predict.py spurs knicks --ab off,heuristic,xai:grok,xai:gork
  python predict.py spurs knicks --all --home-coach xai:grok --away-coach xai:gork
  ...add --anonymize on ANY llm run over games that have already been played

COACH SPEC:  <provider>[:<persona>]   e.g.  xai:grok  xai:gork  ollama:gork  heuristic  off
  grok = the analyst. gork = the PLACEBO ARM (vibes, no numbers). If gork scores as well as
  grok, the model's reasoning is not what moved the number and you are paying for tone.
"""

import os
import sys
import unicodedata
from pathlib import Path

import jengine as sim
import jgame
import brain2
import teamabbr as TA

try:
    from line_bookie import P as _P
    BACKTEST_DIR = _P.backtest
except ImportError:
    BACKTEST_DIR = sim.KALSHI_DIR / "backtest"


def _pkey(name):
    t = unicodedata.normalize("NFKD", name or "")
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    for ch in (".", "'", "’"):
        t = t.replace(ch, "")
    for ch in ("-", ","):
        t = t.replace(ch, " ")
    return " ".join(w for w in t.split() if w not in ("jr", "sr", "ii", "iii", "iv", "v")).strip()


def _minutes(s):
    if s is None:
        return 0.0
    s = str(s).strip()
    if ":" in s:
        mm, _, ss = s.partition(":")
        try:
            return int(mm) + int(ss) / 60.0
        except ValueError:
            return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def _mma(s):
    if s and "-" in str(s):
        a, _, b = str(s).partition("-")
        try:
            return float(a), float(b)
        except ValueError:
            return 0.0, 0.0
    return 0.0, 0.0


def _int(s):
    try:
        return float(str(s))
    except (ValueError, TypeError):
        return 0.0


def _game_minutes(players):
    """Actual game length from the box: a team's total minutes / 5. >48 => overtime."""
    tot = sum(_minutes(r.get("MIN")) for r in (players or [])
              if not r.get("dnp") and _minutes(r.get("MIN")) > 0)
    return (tot / 5.0) if tot else 48.0


def _actual_lines(players):
    out = {}
    for r in players or []:
        if r.get("dnp"):
            continue
        m = _minutes(r.get("MIN"))
        if m <= 0:
            continue
        fgm, fga = _mma(r.get("FG"))
        tpm, tpa = _mma(r.get("3PT"))
        out[_pkey(r.get("name"))] = {
            "name": r.get("name"), "min": m, "pts": _int(r.get("PTS")),
            "reb": _int(r.get("REB")), "ast": _int(r.get("AST")),
            "fga": fga, "tpm": tpm,
        }
    return out


def _cmp_team(label, actual_pts, pred, act_lines, pred_lines, top=9):
    print(f"\n  {label}   actual {actual_pts:.0f}  |  predicted {pred['mean']:.1f} "
          f"(p5 {pred['p5']}/p95 {pred['p95']})   diff {pred['mean']-actual_pts:+.1f}")
    pl = {_pkey(r["name"]): r for r in pred_lines}
    print(f"    {'player':<21}{'MIN':>4} | {'PTS a/p':>11} {'REB a/p':>10} {'AST a/p':>10} {'FGA a/p':>10}")
    rows = sorted(act_lines.values(), key=lambda x: -x["pts"])
    ghost = 0.0
    seen = set()
    for a in rows[:top]:
        k = _pkey(a["name"])
        seen.add(k)
        p = pl.get(k)
        if not p:
            print(f"    {a['name'][:20]:<21}{a['min']:>4.0f} | {a['pts']:>4.0f}/  --")
            continue
        print(f"    {a['name'][:20]:<21}{a['min']:>4.0f} | {a['pts']:>4.0f}/{p['pts']:>5.1f} "
              f"{a['reb']:>4.0f}/{p['reb']:>4.1f} {a['ast']:>4.0f}/{p['ast']:>4.1f} "
              f"{a['fga']:>4.0f}/{p['fga']:>4.1f}")
    # points the sim gave to players who did NOT play this game
    for k, p in pl.items():
        if k not in act_lines:
            ghost += p["pts"]
    if ghost > 1:
        print(f"    [sim spread {ghost:.0f} pts onto players who did NOT play this game "
              f"-> the rotation/minutes gap]")


def _inactives(pb_players, box_side, rotation):
    """Rotation players with no line in this box = did not play. Stands in for the pre-game
    injury report, which is what you would actually have. Not a peek at the result."""
    played = {_pkey(r.get("name")) for r in (box_side or [])
              if not r.get("dnp") and _minutes(r.get("MIN")) > 0}
    rot = jgame.build_rotation(pb_players, rotation if rotation is not None else jgame.PLAYOFF_ROTATION)
    return [p["name"] for p in rot if _pkey(p["name"]) not in played]


def _rest_days(boxes, gi):
    """Days off before game gi, from the series schedule. Known pre-game."""
    if gi < 2:
        return {}
    try:
        import datetime as _dt
        d0 = _dt.date.fromisoformat((boxes[gi - 2].get("date") or "")[:10])
        d1 = _dt.date.fromisoformat((boxes[gi - 1].get("date") or "")[:10])
        r = max(0, (d1 - d0).days - 1)
        return {"home": r, "away": r}
    except (ValueError, TypeError, IndexError):
        return {}


def _series_score(boxes, gi, hf, af, a2f):
    """Wins for each side BEFORE game gi. Known pre-game."""
    w = {hf: 0, af: 0}
    for prev in boxes[:gi - 1]:
        bx, ha, aa = prev.get("box") or {}, prev.get("home_abbr"), prev.get("away_abbr")
        hp = sum(_f0(r.get("PTS")) for r in (bx.get(ha) or []))
        ap = sum(_f0(r.get("PTS")) for r in (bx.get(aa) or []))
        win = a2f.get((ha or "").upper()) if hp > ap else a2f.get((aa or "").upper())
        if win in w:
            w[win] += 1
    return f"{hf} {w[hf]} - {w[af]} {af}"


def _f0(x):
    try:
        return float(x)
    except (ValueError, TypeError):
        return 0.0


def _coach_dials(pkt, home_spec, away_spec, model):
    """TRUE LLM vs LLM: each coach only controls his OWN team.

    Both see the same pre-game packet; we keep the home coach's `home` block and the away
    coach's `away` block and throw the rest away, so neither can dial the opponent. Pace is
    the one shared quantity, so it is the AVERAGE of what the two asked for - both influence
    tempo, neither owns it. That is the actual argument two coaches are having.
    """
    dh, mh = brain2.get_dials(pkt, spec=home_spec, model=model)
    da, ma = brain2.get_dials(pkt, spec=away_spec, model=model)
    pace = (dh["game"]["pace_mult"] + da["game"]["pace_mult"]) / 2.0
    return ({"game": {"pace_mult": pace}, "home": dh["home"], "away": da["away"]},
            {"home": mh, "away": ma, "pace_home": dh["game"]["pace_mult"],
             "pace_away": da["game"]["pace_mult"]})


def run(a, b, season, game_no, sims, do_all=False, playoff=True, rotation=None,
        provider="off", model=None, quiet=False, use_inactives=True,
        home_coach=None, away_coach=None, anonymize=False):
    path = BACKTEST_DIR / f"{a}_{b}_{season}.json"
    if not path.exists():
        alt = BACKTEST_DIR / f"{b}_{a}_{season}.json"
        path = alt if alt.exists() else path
    data = sim._load_json(path)
    if not data or not data.get("actual_box"):
        print(f"no saved series at {path}\nrun:  python backtest_series.py {a} {b} --season {season}")
        return 1
    boxes = data["actual_box"]
    cfg = sim.load_teams_config()
    a2f, ALIAS = {}, {"GSW": "GS", "NYK": "NY", "SAS": "SA", "UTA": "UTAH", "NOP": "NO", "WAS": "WSH"}
    for folder, meta in cfg.items():
        ab = (meta.get("abbrev") or "").upper()
        if ab:
            a2f[ab] = folder
            if ab in ALIAS:
                a2f[ALIAS[ab]] = folder
    TA.expand(a2f)   # all spellings (NO/NOP, UTAH/UTA, BRK/BKN, PHO/PHX...)

    lg = jgame.league_context(list(cfg.keys()))
    pbs = {}

    def pb(folder):
        if folder not in pbs:
            # Past series (saved box scores). Keep the 2025-26 minutes roster.
            pbs[folder] = jgame.load_playbook(folder, roster="historical")
        return pbs[folder]

    targets = range(1, len(boxes) + 1) if do_all else [game_no]
    scoreboard = []

    if quiet:
        _p = lambda *x, **k: None
    else:
        _p = print
    _p("=" * 84)
    _p(f"  FORWARD PREDICTION vs ACTUAL — {a} vs {b} ({season})")
    _p(f"  weights only: team pace/off_rating/play-mix + player usage. NO game data used.")
    _p(f"  mode: {'playoff-deflated, rotation ' + str(jgame._context_mults(True, False, rotation)[3] or 'full') if playoff else 'regular season, rotation ' + str(jgame._context_mults(False, False, rotation)[3] or 'full')}")
    if home_coach or away_coach:
        _p(f"  brain 2: COACH vs COACH -- home {home_coach or 'off'} | away {away_coach or 'off'}")
    else:
        _p(f"  brain 2: {provider}" + (f" ({model})" if model else ""))
    if (provider != "off" or home_coach or away_coach) and use_inactives:
        _p("  [inactives taken from the box as a stand-in for the pre-game injury report]")
    if provider != "off" or home_coach or away_coach:
        if anonymize:
            _p("  [ANONYMIZED: team and player identities stripped from the LLM packet]")
        else:
            _p("  [WARNING: real names sent to the LLM. These games are already played -- the")
            _p("   model may REMEMBER the result. Use --anonymize for an uncontaminated read.]")
    _p("=" * 84)

    for gi in targets:
        if gi < 1 or gi > len(boxes):
            _p(f"  game {gi} out of range"); continue
        box = boxes[gi - 1]
        ha, aa = box.get("home_abbr"), box.get("away_abbr")
        hf, af = a2f.get((ha or "").upper()), a2f.get((aa or "").upper())
        if not hf or not af:
            _p(f"  G{gi}: could not map teams"); continue
        bx = box.get("box") or {}
        h_act = _actual_lines(bx.get(ha))
        a_act = _actual_lines(bx.get(aa))
        h_pts = sum(v["pts"] for v in h_act.values())
        a_pts = sum(v["pts"] for v in a_act.values())
        gm = max(_game_minutes(bx.get(ha)), _game_minutes(bx.get(aa)))
        is_ot = gm > 49.5
        # BUG FIX: only rescale for real overtime. This used to divide by gm on EVERY game,
        # so any box whose minutes did not sum to a clean 240 (a partial pull, a short box)
        # silently inflated the "actual" total and blew up the series MAE.
        ot_scale = (48.0 / gm) if (is_ot and gm) else 1.0

        dials, dmeta, cmeta = None, None, None
        if provider != "off" or home_coach or away_coach:
            h_out = _inactives(pb(hf)["players"], bx.get(ha), rotation) if use_inactives else []
            a_out = _inactives(pb(af)["players"], bx.get(aa), rotation) if use_inactives else []
            pkt = brain2.build_packet(
                hf, af, playoff=playoff, rotation=rotation, game_no=gi,
                series_score=_series_score(boxes, gi, hf, af, a2f),
                home_out=h_out, away_out=a_out, rest=_rest_days(boxes, gi),
                anonymize=anonymize, roster="historical")
            if home_coach or away_coach:
                dials, cmeta = _coach_dials(pkt, home_coach or "off", away_coach or "off", model)
            else:
                dials, dmeta = brain2.get_dials(pkt, spec=provider, model=model)

        # jgame coaches by default. This backtest already applies dials when --brain2
        # or --home-coach/--away-coach is set, so do not call the model again here.
        # --brain2 off (no coach specs) stays uncoached and is not labeled Grok/Gork.
        # A single --brain2 provider is not relabeled as the two head coaches.
        r = jgame.simulate_game(pb(hf), pb(af), lg, sims=sims, seed=gi,
                                playoff=playoff, rotation=rotation, dials=dials,
                                apply_coaches=bool(home_coach or away_coach),
                                home_coach=home_coach or "xai:grok",
                                away_coach=away_coach or "xai:gork")
        if "error" in r:
            _p(f"  G{gi}: {r['error']}"); continue

        pred_win = hf if r["margin"]["mean"] > 0 else af
        act_win = hf if h_pts > a_pts else af
        ok = pred_win == act_win
        tot_a, tot_p = h_pts + a_pts, r["total"]["mean"]
        mar_a, mar_p = h_pts - a_pts, r["margin"]["mean"]
        scoreboard.append((gi, ok, tot_p - tot_a * ot_scale, mar_p - mar_a * ot_scale))

        ot_tag = f"   [OVERTIME: {gm:.0f}-min game]" if is_ot else ""
        _p(f"\n  --- GAME {gi}  ({(box.get('date') or '')[:10]})  {af} @ {hf} ---{ot_tag}")
        _p(f"  ACTUAL     {hf} {h_pts:.0f}  -  {af} {a_pts:.0f}     (total {tot_a:.0f}, margin {mar_a:+.0f})")
        if is_ot:
            _p(f"  per-48     total {tot_a*ot_scale:.0f}  (the sim projects a 48-min game, so compare to this)")
        _p(f"  PREDICTED  {hf} {r['home']['mean']:.1f}  -  {af} {r['away']['mean']:.1f}     "
              f"(total {tot_p:.1f}, margin {mar_p:+.1f})")
        _p(f"  winner: predicted {pred_win} ({r['win_prob_home']*100:.0f}% {hf}) | actual {act_win}"
              f"   -> {'HIT' if ok else 'MISS'}")
        if is_ot:
            _p(f"  error: total {tot_p-tot_a*ot_scale:+.1f} (vs per-48)   raw {tot_p-tot_a:+.1f}   "
                  f"margin {mar_p-mar_a*ot_scale:+.1f}")
        else:
            _p(f"  error: total {tot_p-tot_a:+.1f}   margin {mar_p-mar_a:+.1f}")
        if cmeta and not quiet:
            _p(f"  COACHES   pace: home asked x{cmeta['pace_home']}, away asked "
               f"x{cmeta['pace_away']} -> using x{round(dials['game']['pace_mult'], 4)}")
            for side in ("home", "away"):
                m = cmeta[side]
                who = hf if side == "home" else af
                tag = m["provider"] + (f":{m['persona']}" if m.get("persona") else "")
                _p(f"    {who} coach [{tag}]"
                   + ("  <- PLACEBO" if m.get("persona") == "gork" else ""))
                if m.get("error"):
                    _p(f"      FAILED -> {m['error']}")
                if m.get("reasoning"):
                    _p(f"      \"{m['reasoning']}\"")
        elif dmeta and not quiet:
            _p(brain2.describe(dials or {}, dmeta, indent="  ") if dials else "")
        if not quiet:
            _cmp_team(hf, h_pts, r["home"], h_act, r["lines_home"])
            _cmp_team(af, a_pts, r["away"], a_act, r["lines_away"])

    summary = None
    if len(scoreboard) > 1:
        hits = sum(1 for _, ok, _, _ in scoreboard if ok)
        mt = sum(abs(t) for _, _, t, _ in scoreboard) / len(scoreboard)
        mm = sum(abs(m) for _, _, _, m in scoreboard) / len(scoreboard)
        bt = sum(t for _, _, t, _ in scoreboard) / len(scoreboard)
        bm = sum(m for _, _, _, m in scoreboard) / len(scoreboard)
        spread = (max(t for _, _, t, _ in scoreboard) - min(t for _, _, t, _ in scoreboard))
        label = (f"{home_coach or 'off'} vs {away_coach or 'off'}"
                 if (home_coach or away_coach) else provider)
        summary = {"provider": label, "n": len(scoreboard), "hits": hits,
                   "total_mae": mt, "total_bias": bt, "margin_mae": mm, "margin_bias": bm,
                   "err_spread": spread}
        _p("\n" + "=" * 84)
        _p(f"  SERIES: winner {hits}/{len(scoreboard)} | total MAE {mt:.1f} (bias {bt:+.1f}) | "
           f"margin MAE {mm:.1f} (bias {bm:+.1f})")
        _p(f"  (OT games compared per-48 so extra periods don't read as model error)")
    _p("=" * 84)
    return summary if quiet else 0


def _ab(a, b, season, sims, playoff, rotation, providers, model, anonymize=False):
    """The falsification test. Same games, same seeds, only Brain 2 changes.
    If a provider does not beat 'off' here, it is decoration."""
    rows = []
    for prov in providers:
        r = run(a, b, season, 1, sims, do_all=True, playoff=playoff, rotation=rotation,
                provider=prov, model=model, quiet=True, anonymize=anonymize)
        if r:
            rows.append(r)
    if not rows:
        print("  nothing to compare"); return 1
    base = next((r for r in rows if r["provider"] == "off"), rows[0])
    print("\n" + "=" * 84)
    print(f"  BRAIN 2 A/B — {a} vs {b} ({season}), {rows[0]['n']} games, {sims} sims, same seeds")
    print("  MODE: each coach sims the WHOLE game alone (sets dials for BOTH teams) and is")
    print("        scored against what really happened. They are not playing each other.")
    print("        For that:  --home-coach xai:grok --away-coach xai:gork")
    print(f"  packet: {'ANONYMIZED' if anonymize else 'REAL NAMES (model may recall the result)'}")
    print("=" * 84)
    print(f"  {'coach':<24}{'winner':>8}{'tot MAE':>9}{'vs off':>8}{'tot bias':>10}"
          f"{'mar MAE':>9}{'err range':>11}")
    print("  " + "-" * 88)
    for r in rows:
        d = r["total_mae"] - base["total_mae"]
        star = "  <- placebo" if "gork" in r["provider"] else ""
        print(f"  {r['provider']:<24}{r['hits']}/{r['n']:<6}{r['total_mae']:>9.1f}"
              f"{d:>+8.1f}{r['total_bias']:>+10.1f}{r['margin_mae']:>9.1f}{r['err_spread']:>11.1f}{star}")
    print("  " + "-" * 88)
    print("  tot MAE lower is better. 'vs off' negative = Brain 2 helped.")
    print("  'err range' is the spread of per-game total errors: it SHRINKS when the model")
    print("  starts telling games apart, which is the whole point of Brain 2.")
    if any("gork" in r["provider"] for r in rows):
        g = next(r for r in rows if "gork" in r["provider"])
        k = next((r for r in rows if "grok" in r["provider"]), None)
        if k:
            gap = g["total_mae"] - k["total_mae"]
            print("")
            n = g["n"]
            if gap > 1.0:
                print(f"  grok's dials tracked the outcome {gap:.1f} MAE better than gork's.")
                print("  Same brief, same temperature, same data. The only difference is the")
                print("  line 'Enter gork mode.' -- so that phrase is what moved the dials.")
            elif gap < -1.0:
                print(f"  'Enter gork mode.' BEAT the plain brief by {-gap:.1f} MAE. Sit with that.")
            else:
                print(f"  grok and gork are within {abs(gap):.1f} MAE. The phrase changed how it")
                print("  TALKS but not where the dials landed.")
            if n < 15:
                print(f"  n={n} games, per-game errors run +/-20. Nothing here is significant yet.")
    print("=" * 84)
    return 0


def main(argv):
    args = [x for x in argv[1:] if not x.startswith("--")]
    if len(args) < 2:
        print(__doc__); return 2
    season, game_no, sims = 2026, 1, 10000
    for flag, cast in (("--season", int), ("--game", int), ("--sims", int)):
        if flag in argv:
            try:
                v = cast(argv[argv.index(flag) + 1])
                if flag == "--season": season = v
                elif flag == "--game": game_no = v
                else: sims = v
            except (IndexError, ValueError):
                pass
    rotation = None
    if "--rotation" in argv:
        try: rotation = jgame.parse_rotation(argv[argv.index("--rotation") + 1])
        except (IndexError, ValueError): pass

    def _opt(flag, default=None):
        if flag in argv:
            i = argv.index(flag)
            if i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                return argv[i + 1]
        return default

    model = _opt("--model")
    playoff = "--regular" not in argv

    if "--ab" in argv:
        provs = [x.strip() for x in (_opt("--ab") or "off,heuristic").split(",") if x.strip()]
        return _ab(args[0], args[1], season, sims, playoff, rotation, provs, model,
                   anonymize="--anonymize" in argv)

    return run(args[0], args[1], season, game_no, sims, do_all="--all" in argv,
               playoff=playoff, rotation=rotation,
               provider=_opt("--brain2", "off"), model=model,
               use_inactives="--no-inactives" not in argv,
               home_coach=_opt("--home-coach"), away_coach=_opt("--away-coach"),
               anonymize="--anonymize" in argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
