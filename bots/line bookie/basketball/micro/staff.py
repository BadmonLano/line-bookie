#!/usr/bin/env python3
"""
staff.py - the bench behind the coach. Deterministic, free, instant.

WHY THESE ARE FUNCTIONS AND NOT MORE LLMs
  The obvious move is to make each staff role its own model - an analytics guy, a scout, a
  trainer - and have them talk to the coach. Do not. Five models passing opinions to each
  other multiplies cost, latency and failure modes, and every hop is a chance to invent a
  number that nobody can trace. Everything in this file is arithmetic over data we already
  have, so it is reproducible, auditable, and costs nothing.

  Exactly one staff role genuinely needs a model: the ADVANCE SCOUT, because summarising
  unstructured game history into "here is what he keeps doing" is pattern-finding, not
  arithmetic. That one lives in brain2 as its own call. Everything else is here.

THE DESK
  analytics()   four factors, both sides, with the deltas that actually decide games
  scout()       what the opponent has actually DONE to you this series - built from the
                games, not asserted. This is the thing series.py's docstring claimed to
                provide and never did.
  trainer()     minutes load and who is running on fumes
  bench()       five-man lineup net ratings, straight out of team.json - the single best
                piece of data in the whole folder that nothing was reading
  live_report() the in-game picture at a timeout: both benches' leaders, shooting splits,
                pace so far, and what each side has been running
"""

import json
import unicodedata

import jengine as sim
import jgame as J

FOUR_FACTOR_WEIGHTS = {"efg_pct": 0.40, "tov_pct": 0.25, "oreb_pct": 0.20, "ft_rate": 0.15}


def _norm(s):
    t = unicodedata.normalize("NFKD", s or "")
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    for ch in (".", "'", "’"):
        t = t.replace(ch, "")
    for ch in ("-", ","):
        t = t.replace(ch, " ")
    return " ".join(w for w in t.split()
                    if w not in ("jr", "sr", "ii", "iii", "iv", "v"))


def _scheme(folder, side="offensive"):
    return sim._load_json(
        sim.team_dir(folder) / "playbook" / f"{side}_scheme.json", default={}) or {}


# ── analytics ────────────────────────────────────────────────────────────────
def analytics(folder, opp):
    """Four factors for both teams plus the gap. Dean Oliver's weights are on each row so a
    coach can see which gap is worth chasing - a 3-point eFG edge beats a 3-point OREB edge
    by about 2:1, and that ordering is not obvious from the raw numbers."""
    a = (_scheme(folder) or {}).get("four_factors") or {}
    b = (_scheme(opp) or {}).get("four_factors") or {}
    if not a and not b:
        return None
    rows = []
    for k in ("efg_pct", "tov_pct", "oreb_pct", "ts_pct", "ast_pct"):
        mine, theirs = a.get(k), b.get(k)
        if mine is None and theirs is None:
            continue
        row = {"factor": k, "mine": mine, "theirs": theirs}
        if mine is not None and theirs is not None:
            d = mine - theirs
            # turnovers are the one factor where lower is better
            row["edge"] = round(-d if k == "tov_pct" else d, 4)
        if k in FOUR_FACTOR_WEIGHTS:
            row["decides_games_weight"] = FOUR_FACTOR_WEIGHTS[k]
        rows.append(row)
    return {"note": "tov_pct edge is sign-flipped so positive always means good for you",
            "four_factors": rows}


# ── scout ────────────────────────────────────────────────────────────────────
def scout(history, folder, opp):
    """What the OPPONENT has actually done to you, derived from the games played.

    Every line here is counted, not asserted. If the series has not happened yet it returns
    None rather than inventing tendencies, which is the failure mode this whole project keeps
    guarding against.
    """
    if not history:
        return None
    plays, scorers, tos, dials, margins = {}, {}, [], [], []
    for h in history:
        me = "home" if h["home"] == folder else "away"
        them = "away" if me == "home" else "home"
        for p, n in (h.get("play_counts", {}).get(them) or {}).items():
            if p:
                plays[p] = plays.get(p, 0) + n
        for r in (h["lines_away"] if me == "home" else h["lines_home"]):
            e = scorers.setdefault(r["name"], {"pts": 0, "fga": 0, "fgm": 0, "g": 0})
            e["pts"] += r["pts"]; e["fga"] += r["fga"]; e["fgm"] += r["fgm"]; e["g"] += 1
        for t in h.get("timeout_log", []):
            if t["side"] == them:
                tos.append({"game": h["game_no"], "q": t["q"], "clock": t["clock"],
                            "outscored_by": t.get("outscored_by")})
        d = (h.get("pregame_dials") or {}).get(opp)
        if d:
            dials.append({"game": h["game_no"], "dials": d})
        margins.append(h["score"][them] - h["score"][me])

    tot = sum(plays.values()) or 1
    mix = sorted(plays.items(), key=lambda kv: -kv[1])[:6]
    top = sorted(scorers.items(), key=lambda kv: -kv[1]["pts"])[:5]
    return {
        "games_seen": len(history),
        "their_scoring_margin_vs_you": margins,
        "what_they_actually_run": [
            {"play": p, "share": round(n / tot, 3)} for p, n in mix],
        "who_hurts_you": [
            {"name": n, "ppg": round(v["pts"] / v["g"], 1),
             "fg": f"{v['fgm']}-{v['fga']}",
             "fg_pct": round(100 * v["fgm"] / v["fga"]) if v["fga"] else None}
            for n, v in top],
        "when_he_calls_timeout": tos[-6:],
        "his_pregame_dials": dials[-3:],
        "note": "counted from the games played, not asserted. empty means it has not happened.",
    }


# ── trainer ──────────────────────────────────────────────────────────────────
def trainer(history, folder, heavy_per_game=36.0):
    if not history:
        return None
    load, games = {}, 0
    for h in history:
        me = "home" if h["home"] == folder else "away"
        games += 1
        for r in (h["lines_home"] if me == "home" else h["lines_away"]):
            load[r["name"]] = load.get(r["name"], 0.0) + (r["min"] or 0)
    rows = sorted(load.items(), key=lambda kv: -kv[1])
    return {
        "games": games,
        "minutes": [{"name": n, "total": round(m, 1), "per_game": round(m / games, 1),
                     "heavy": (m / games) >= heavy_per_game} for n, m in rows[:10]],
        "note": f"heavy = averaging {heavy_per_game}+ minutes across the series",
    }


# ── bench ────────────────────────────────────────────────────────────────────
def bench(folder, min_minutes=40, top=6):
    """Five-man lineup net ratings from team.json.

    This is the best unused data in the folder. It is the only thing on disk that says which
    COMBINATION works, as opposed to which individuals are good, and nothing was reading it.
    """
    tj = sim._load_json(sim.team_dir(folder) / "team.json", default={}) or {}
    lu = tj.get("lineups") or []
    keep = [l for l in lu if (l.get("min") or 0) >= min_minutes]
    keep.sort(key=lambda l: -(l.get("net_rating") or -999))
    if not keep:
        return None
    def _row(l):
        return {"unit": l.get("players"), "min": l.get("min"), "gp": l.get("gp"),
                "net": l.get("net_rating"), "off": l.get("off_rating"),
                "def": l.get("def_rating")}
    return {
        "best_units": [_row(l) for l in keep[:top]],
        "worst_units": [_row(l) for l in keep[-3:]] if len(keep) > top else [],
        "note": (f"five-man units with {min_minutes}+ minutes together this season, "
                 "sorted by net rating"),
    }


# ── live ─────────────────────────────────────────────────────────────────────
def live_report(court, side):
    """The picture at a timeout. Previously the coach saw his own top five scorers and
    nothing else - not the opponent, not shooting, not what either side was running."""
    other = "away" if side == "home" else "home"

    def _lines(which, n=6):
        out = []
        for nm, st in court.box[which].items():
            if st["fga"] or st["pts"]:
                out.append({
                    "name": nm, "pts": st["pts"], "reb": st["reb"], "ast": st["ast"],
                    "fg": f"{int(st['fgm'])}-{int(st['fga'])}",
                    "fg_pct": round(100 * st["fgm"] / st["fga"]) if st["fga"] else None,
                    "3p": f"{int(st['tpm'])}-{int(st['tpa'])}",
                })
        return sorted(out, key=lambda x: -x["pts"])[:n]

    def _mix(which):
        pc = court.play_counts.get(which) or {}
        tot = sum(pc.values()) or 1
        return [{"play": p, "share": round(n / tot, 2)}
                for p, n in sorted(pc.items(), key=lambda kv: -kv[1])[:5] if p]

    def _shooting(which):
        fga = sum(s["fga"] for s in court.box[which].values())
        fgm = sum(s["fgm"] for s in court.box[which].values())
        tpa = sum(s["tpa"] for s in court.box[which].values())
        tpm = sum(s["tpm"] for s in court.box[which].values())
        return {"fg": f"{int(fgm)}-{int(fga)}",
                "fg_pct": round(100 * fgm / fga) if fga else None,
                "3p": f"{int(tpm)}-{int(tpa)}",
                "3p_pct": round(100 * tpm / tpa) if tpa else None}

    played = max(1, court.poss_no)
    return {
        "you": _lines(side), "them": _lines(other),
        "your_shooting": _shooting(side), "their_shooting": _shooting(other),
        "you_have_been_running": _mix(side),
        "they_have_been_running": _mix(other),
        "possessions_played": court.poss_no,
        "possessions_left": max(0, 2 * court.n_poss - court.poss_no),
        "pace_note": f"{played} of {2*court.n_poss} possessions gone",
    }


# ── assemble ─────────────────────────────────────────────────────────────────
def assistants(folder):
    """Franchise assistant coaches stored on disk for this team.

    Reads sports/basketball/<folder>/coaches/assistant_*.json. Returns an empty list when
    that folder has no assistant files. Does not invent names, roles, or dials. The human
    head coach on file is not included: the sim head coach is Grok (home) or Gork (away).
    """
    cdir = sim.team_dir(folder) / "coaches"
    if not cdir.is_dir():
        return []
    out = []
    for path in sorted(cdir.glob("assistant_*.json")):
        row = sim._load_json(path, default={}) or {}
        name = str(row.get("name") or "").strip()
        if not name:
            continue
        item = {"name": name, "role": row.get("role") or "Assistant Coach"}
        if row.get("source"):
            item["source"] = row.get("source")
        out.append(item)
    return out


def pregame_desk(folder, opp, history=None):
    """Everything the desk has for this coach before tip-off. Empty sections are omitted
    rather than sent as nulls - a coach reading 'None' learns nothing and pays tokens.

    bench_staff is always present, even as an empty list, so a later fill has a place.
    Those names do not set dials.
    """
    out = {}
    for k, v in (("analytics", analytics(folder, opp)),
                 ("advance_scout", scout(history or [], folder, opp)),
                 ("training_staff", trainer(history or [], folder)),
                 ("lineup_data", bench(folder))):
        if v:
            out[k] = v
    out["bench_staff"] = assistants(folder)
    return out


# ── single-game staff (2026-10-17, phase 3) ──────────────────────────────────────────
# Real inputs for ONE game, no model calls, no series history needed. Built from the coach
# brief context (coach_brief.context), the playbooks (playbooks.py fields) and the packet's
# fatigue / pre-tip minutes caps. staff_line() is the compact STAFF line in the coach brief
# (~30-40 tokens per side); single_game() is the long form for the packet / agent.
_PT = {"Transition": "Trans", "Isolation": "Iso", "PRBallHandler": "PnR-BH", "PRRollman": "Roll",
       "Postup": "Post", "Spotup": "Spot", "Handoff": "DHO", "Cut": "Cut", "OffScreen": "OffScr",
       "OffRebound": "Putback", "Misc": "Misc"}


def _last(n):
    parts = [x for x in str(n or "").split() if x.lower().strip(".") not in ("jr", "sr", "ii", "iii", "iv")]
    return parts[-1] if parts else "-"


def advance_scout(c, opp_pb):
    """Top threats, the play types they lean on, their defensive weakness."""
    thr = [_last(t["name"]) for t in (c.get("threats") or [])[:2]]
    ff = opp_pb.get("off_freq") or {}
    leans = [_PT.get(t, t) for t, _ in sorted(ff.items(), key=lambda kv: -(kv[1] or 0))[:2]]
    d = _scheme(c["opp"], "defensive")
    weak = None
    best = max((e for e in (c.get("my_edges") or []) if e.get("edge") is not None),
               key=lambda e: e["edge"], default=None)
    if best and best["edge"] > 0.02:
        weak = f"{_PT.get(best['play'], best['play'])} leaks {best['allow'] * 100:.0f}"
    mt = d.get("matchup_tendencies") or []
    if not weak and mt:
        weak = mt[0].split(" (")[0]
    if not weak:                                     # shot zones they allow most vs league
        vs = (d.get("opp_shot_profile") or {}).get("vs_league") or {}
        k = max((x for x in ("rim_share", "three_share", "mid_share") if vs.get(x) is not None),
                key=lambda x: vs[x], default=None)
        if k and vs[k] >= 0.01:
            weak = f"allows {k.split('_')[0]} +{vs[k] * 100:.0f}"
    cov = d.get("pnr_coverage")
    return {"threats": thr, "leans_on": leans, "weakness": weak,
            "pnr_coverage": cov if cov and cov != "mixed" else None}


def analytics_edge(c):
    """The single biggest play-type matchup edge for you (or the biggest one against you)."""
    mine = [e for e in (c.get("my_edges") or []) if e.get("edge") is not None]
    theirs = [e for e in (c.get("their_edges") or []) if e.get("edge") is not None]
    m = max(mine, key=lambda e: e["edge"] * (e.get("freq") or 0), default=None)
    t = max(theirs, key=lambda e: e["edge"] * (e.get("freq") or 0), default=None)
    out = {}
    if m and m["edge"] >= 0.005:
        out["edge"] = f"{_PT.get(m['play'], m['play'])} {m['edge'] * 100:+.0f}"
    elif mine:                                       # no plus edge: flag the least-bad play
        b = max(mine, key=lambda e: e["edge"])
        out["edge"] = f"best {_PT.get(b['play'], b['play'])} {b['edge'] * 100:+.0f}"
    if t and t["edge"] > 0.03:
        out["watch"] = f"their {_PT.get(t['play'], t['play'])} {t['edge'] * 100:+.0f}"
    return out


def training_staff(c, pkt, you_pb):
    """Fatigue (fatigue.py brief in the packet), b2b, and minutes limits (pre-tip caps)."""
    side = "home" if c.get("is_home") else "away"
    fat = ((pkt or {}).get("fatigue") or {}).get(side)
    caps = sorted(((p["name"], p["min_cap"]) for p in (you_pb.get("players") or [])
                   if p.get("min_cap") is not None and float(p["min_cap"]) < 36), key=lambda x: x[1])
    notes = []
    if c.get("b2b_you"):
        notes.append("b2b")
    if fat:
        import re as _re
        notes.append(_re.sub(r"\s*\([^)]*\)", "", str(fat).split(";")[0])[:28])
    return {"notes": notes, "caps": [f"{_last(n)} {float(m):.0f}" for n, m in caps[:3]]}


def assistant_notes(c, opp_pb):
    """Notes the assistants would bring, filled from data (no model): offense first (their PnR
    coverage), then defense (their shot diet)."""
    d = _scheme(c["opp"], "defensive")
    o = _scheme(c["opp"], "offensive")
    notes = []
    cov = d.get("pnr_coverage")
    tip = {"drop": "pull-ups open vs their drop", "switch": "hunt mismatches vs switches",
           "aggressive (hedge/blitz)": "short roll vs their traps"}.get(cov or "")
    if tip:
        notes.append(tip)
    sp = o.get("shot_profile") or {}
    vs = sp.get("vs_league") or {}
    if vs.get("three_share", 0) >= 0.03:
        notes.append("run them off the line")
    elif vs.get("rim_share", 0) >= 0.03:
        notes.append("wall off the rim")
    return notes


def single_game(c, pkt, you_pb, opp_pb):
    out = {"advance_scout": advance_scout(c, opp_pb), "analytics": analytics_edge(c),
           "training_staff": training_staff(c, pkt, you_pb), "assistants": assistant_notes(c, opp_pb)}
    names = [a["name"] for a in assistants(c["you"])]
    if names:
        out["assistant_names"] = names[:3]
    return out


def staff_line(c, pkt, you_pb, opp_pb):
    """Compact STAFF line for the coach brief (~30-40 tokens). Never raises."""
    try:
        s = single_game(c, pkt, you_pb, opp_pb)
    except Exception:                                # noqa: BLE001
        return ""
    sc, an, tr, asst = s["advance_scout"], s["analytics"], s["training_staff"], s["assistants"]
    parts = []
    scout_bits = []
    if sc["threats"]:
        scout_bits.append("/".join(sc["threats"]))
    if sc["leans_on"]:
        scout_bits.append("run " + ",".join(sc["leans_on"]))
    if sc["weakness"]:
        scout_bits.append("D: " + sc["weakness"] + (f" ({sc['pnr_coverage'].split(' ')[0]})" if sc.get("pnr_coverage") else ""))
    if scout_bits:
        parts.append("scout " + "; ".join(scout_bits))
    if an:
        parts.append("analytics " + ", ".join(v for v in (an.get("edge"), an.get("watch")) if v))
    tb = tr["notes"] + (["caps " + ", ".join(tr["caps"])] if tr["caps"] else [])
    if tb:
        parts.append("trainer " + "; ".join(tb))
    if sc.get("pnr_coverage") and sc.get("weakness"):  # scout already named the coverage
        asst = [a for a in asst if not a.endswith(("drop", "switches", "traps"))]
    if asst:
        parts.append("asst " + asst[0])
    return ("STAFF " + " | ".join(parts)) if parts else ""
