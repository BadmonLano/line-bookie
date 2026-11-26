# -*- coding: utf-8 -*-
r"""
style.py - team-vs-team style matchups (2026-10-17). Small, bounded nudges on top of what the
engine already prices (team pace product, per-play-type off/def PPP matchup, player rebound
rates on the floor). Free public data only: stats.nba.com team synergy (offense AND what each
defense allows, already on disk in playbook\*.json) and ESPN heights on the player files.

  pace    transition matchup: a running team against a defense that gives up a lot of
          transition gets a few more possessions (and two walk-it-up teams a few fewer).
          The base hp*ap/lg pace product is unchanged; this only adds the interaction.
          Bound +-PACE_CAP.
  size    minutes-weighted height of each top-8 rotation: the taller side wins a slightly
          bigger share of offensive rebounds (oreb_mult). Bound +-SIZE_CAP. Player rebound
          rates already carry most of this, so the term is deliberately small.
  mix     defense allowed by play type: a defense that sees a play type more than the league
          (opponent poss share) pulls the offense's mix toward it, (share/lg)^MIX_ALPHA,
          bound [1-MIX_CAP, 1+MIX_CAP]. The engine then prices that play against this defense.
  shot    (2026-10-17, playbooks.py shot zones) the defense's allowed 3PA share tilts the
          offense's three-attempt rate, (opp3/lg)^K_THREE, bound +-THREE_CAP; a rim-heavy
          offense against a defense that lets the rim through (opp rim FG% above league) gets
          a small efficiency edge, bound +-RIM_CAP.
  pnr     derived PnR coverage vs the offense's PnR load: drop is beaten by pull-up shooting,
          switch by isolation scoring, aggressive (hedge/blitz) by the roll man. eff x (1 +
          K_PNR x PnR-share/lg x q), q = z-score of that skill / 2 (+-1), bound +-PNR_CAP.
Applied to the dials AFTER the coaches' clamp, identically in jgame.simulate_game and
court.Court, so the Monte Carlo and the featured game see the same matchup.
KALSHI_STYLE=0 turns it off.
"""
import os
import re
import statistics

ON = os.environ.get("KALSHI_STYLE", "1") != "0"
K_PACE, PACE_CAP = 0.05, 0.015
K_SIZE, SIZE_CAP = 0.010, 0.03          # per inch of rotation height difference
MIX_ALPHA, MIX_CAP = 0.30, 0.10
TOP_N = 8
K_THREE, THREE_CAP = 0.35, 0.03
K_RIM, RIM_CAP = 0.25, 0.008
K_PNR, PNR_CAP = 0.010, 0.010
SCALE = 1.0                             # tunables.json style_scale (tune.py): 0 = off, 1 = as built


def height_in(h):
    """'6\' 11"' -> 83.0; numbers pass through; None if unknown."""
    if h is None:
        return None
    if isinstance(h, (int, float)):
        return float(h) if 60 <= h <= 100 else None
    m = re.match(r"\s*(\d)\s*'\s*(\d{1,2})", str(h))
    return float(int(m.group(1)) * 12 + int(m.group(2))) if m else None


def _rot_height(pb):
    rows = sorted([p for p in (pb.get("players") or []) if p.get("height_in")],
                  key=lambda p: -(p.get("min") or 0))[:TOP_N]
    w = sum((p.get("min") or 0) for p in rows)
    if not rows or w <= 0:
        return None
    return sum(p["height_in"] * (p.get("min") or 0) for p in rows) / w


def norms(pbs):
    """League means from every team's playbook: transition share on offense, opponent share
    allowed per play type on defense, rotation height."""
    off_tr, dfreq, hts = [], {}, []
    for pb in pbs:
        v = (pb.get("off_freq") or {}).get("Transition")
        if v:
            off_tr.append(v)
        for t, s in (pb.get("def_freq") or {}).items():
            if s:
                dfreq.setdefault(t, []).append(s)
        h = _rot_height(pb)
        if h:
            hts.append(h)
    sch = {}
    for pb in pbs:
        sc = pb.get("scheme") or {}
        sp, op, tr = sc.get("shot_profile") or {}, sc.get("opp_shot_profile") or {}, sc.get("tracking") or {}
        ff, fp = pb.get("off_freq") or {}, pb.get("off_ppp") or {}
        vals = {"rim_share": sp.get("rim_share"), "opp_three_share": op.get("three_share"),
                "opp_rim_fg": op.get("rim_fg"), "pu_efg": tr.get("pu_efg"), "iso_ppp": fp.get("Isolation"),
                "roll_ppp": fp.get("PRRollman"),
                "pnr_share": (ff.get("PRBallHandler") or 0) + (ff.get("PRRollman") or 0) or None}
        for k, v in vals.items():
            if v is not None:
                sch.setdefault(k, []).append(float(v))
    scheme = {k: {"mean": statistics.mean(v), "sd": statistics.pstdev(v) or 1e-9}
              for k, v in sch.items() if len(v) >= 10}
    return {"off_trans": statistics.mean(off_tr) if off_tr else None,
            "def_freq": {t: statistics.mean(v) for t, v in dfreq.items() if v},
            "height": statistics.mean(hts) if hts else None, "scheme": scheme}


def _scheme_terms(off, dfn, sn):
    """(three_rate_mult, eff_mult, notes) for one offense vs one defense from playbook scheme data."""
    so, sd = off.get("scheme") or {}, dfn.get("scheme") or {}
    tm, em, notes = 1.0, 1.0, []
    if not sn or not so or not sd:
        return tm, em, notes
    op = sd.get("opp_shot_profile") or {}
    lg3 = (sn.get("opp_three_share") or {}).get("mean")
    if op.get("three_share") and lg3:
        tm = _clip((op["three_share"] / lg3) ** K_THREE, 1 - THREE_CAP, 1 + THREE_CAP)
    sp = so.get("shot_profile") or {}
    lr, lf = (sn.get("rim_share") or {}).get("mean"), (sn.get("opp_rim_fg") or {}).get("mean")
    if sp.get("rim_share") and op.get("rim_fg") and lr and lf:
        x = (sp["rim_share"] - lr) * (op["rim_fg"] - lf) / (lr * lf)
        rim = _clip(K_RIM * x, -RIM_CAP, RIM_CAP)
        em *= 1 + rim
        if abs(rim) >= 0.002:
            notes.append(f"rim {'edge' if rim > 0 else 'wall'} {rim * 100:+.1f}%")
    cov = str(sd.get("pnr_coverage") or "")
    skill = {"drop": ("pu_efg", (so.get("tracking") or {}).get("pu_efg")),
             "switch": ("iso_ppp", (off.get("off_ppp") or {}).get("Isolation"))}.get(cov)
    if cov.startswith("aggressive"):
        skill = ("roll_ppp", (off.get("off_ppp") or {}).get("PRRollman"))
    ff = off.get("off_freq") or {}
    ps = (ff.get("PRBallHandler") or 0) + (ff.get("PRRollman") or 0)
    lps = (sn.get("pnr_share") or {}).get("mean")
    if skill and skill[1] is not None and sn.get(skill[0]) and ps and lps:
        z = (float(skill[1]) - sn[skill[0]]["mean"]) / sn[skill[0]]["sd"]
        q = _clip(z / 2.0, -1.0, 1.0)
        pn = _clip(K_PNR * (ps / lps) * q, -PNR_CAP, PNR_CAP)
        em *= 1 + pn
        if abs(pn) >= 0.002:
            notes.append(f"vs {cov.split(' ')[0]} PnR {pn * 100:+.1f}%")
    return tm, em, notes


def _clip(x, lo, hi):
    return max(lo, min(hi, x))


def matchup(home_pb, away_pb, lg):
    """{'pace_mult', 'home': {'oreb_mult', 'play_mix'}, 'away': {...}, 'notes'}; neutral when
    data is missing or the switch is off."""
    neutral = {"pace_mult": 1.0, "home": {"oreb_mult": 1.0, "play_mix": {}},
               "away": {"oreb_mult": 1.0, "play_mix": {}}, "notes": [], "on": ON}
    nm = (lg or {}).get("style") or {}
    if not ON or not nm:
        return neutral
    out = neutral
    # pace: transition interaction
    lo_tr, ld = nm.get("off_trans"), (nm.get("def_freq") or {}).get("Transition")
    trs = []
    for off, dfn in ((home_pb, away_pb), (away_pb, home_pb)):
        o = (off.get("off_freq") or {}).get("Transition")
        d = (dfn.get("def_freq") or {}).get("Transition")
        if o and d and lo_tr and ld:
            trs.append((o / lo_tr) * (d / ld) - 1.0)
    if trs:
        out["pace_mult"] = round(_clip(1.0 + K_PACE * statistics.mean(trs), 1 - PACE_CAP, 1 + PACE_CAP), 4)
        out["notes"].append(f"transition matchup pace x{out['pace_mult']:.3f}")
    # size
    hh, ha = _rot_height(home_pb), _rot_height(away_pb)
    if hh and ha:
        d = hh - ha
        m = _clip(K_SIZE * d, -SIZE_CAP, SIZE_CAP)
        out["home"]["oreb_mult"], out["away"]["oreb_mult"] = round(1 + m, 4), round(1 - m, 4)
        out["height_diff_in"] = round(d, 2)
        if abs(d) >= 0.5:
            out["notes"].append(f"size {'home' if d > 0 else 'away'} +{abs(d):.1f} in (oreb x{1 + abs(m):.3f})")
    # play mix toward what this defense allows
    lgd = nm.get("def_freq") or {}
    for side, off, dfn in (("home", home_pb, away_pb), ("away", away_pb, home_pb)):
        mix = {}
        for t in (off.get("off_freq") or {}):
            s, l = (dfn.get("def_freq") or {}).get(t), lgd.get(t)
            if s and l:
                mix[t] = round(_clip((s / l) ** MIX_ALPHA, 1 - MIX_CAP, 1 + MIX_CAP), 4)
        out[side]["play_mix"] = mix
    # shot zones + PnR coverage (playbooks.py)
    for side, off, dfn in (("home", home_pb, away_pb), ("away", away_pb, home_pb)):
        tm, em, nts = _scheme_terms(off, dfn, nm.get("scheme") or {})
        out[side]["three_rate_mult"], out[side]["eff_mult"] = round(tm, 4), round(em, 4)
        out["notes"] += [f"{side} {n}" for n in nts]
    return out


def apply(D, home_pb, away_pb, lg):
    """Multiply the matchup into already-clamped dials in place. Returns the matchup dict."""
    try:
        m = matchup(home_pb, away_pb, lg)
        if SCALE != 1.0:
            sc = lambda x: 1.0 + (x - 1.0) * SCALE
            m["pace_mult"] = sc(m["pace_mult"])
            for s in ("home", "away"):
                m[s]["oreb_mult"] = sc(m[s]["oreb_mult"])
                for k in ("three_rate_mult", "eff_mult"):
                    if k in m[s]:
                        m[s][k] = sc(m[s][k])
                m[s]["play_mix"] = {t: sc(v) for t, v in m[s]["play_mix"].items()}
    except Exception as e:                           # noqa: BLE001 - never break a sim for it
        return {"error": f"{type(e).__name__}: {e}"}
    D["game"]["pace_mult"] = float(D["game"].get("pace_mult", 1.0)) * m["pace_mult"]
    for s in ("home", "away"):
        D[s]["oreb_mult"] = float(D[s].get("oreb_mult", 1.0)) * m[s]["oreb_mult"]
        for k in ("three_rate_mult", "eff_mult"):
            if k in m[s]:
                D[s][k] = float(D[s].get(k, 1.0)) * m[s][k]
        if m[s]["play_mix"]:
            pm = dict(D[s].get("play_mix") or {})
            for t, v in m[s]["play_mix"].items():
                pm[t] = float(pm.get(t, 1.0)) * v
            D[s]["play_mix"] = pm
    return m
