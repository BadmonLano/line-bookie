# -*- coding: utf-8 -*-
r"""
sc_match.py - set up a fixture and run it (2026-10-17).

prepare(league, home, away, ...) loads both clubs, the league model, tunables, context
(derby / race / cup / rest / travel) and any confirmed pre-kickoff lineups.
monte_carlo(prep, n, dials, rules) -> expectation summary (W/D/L, goals, xG, shots, SOT,
corners, cards, possession, top scorelines, per-player means, anytime scorer %).
single(prep, dials, rules, seed) -> one full match (events + box score) for the coached card.
Mashups across leagues use the home club's league model and a neutral-ish home edge.
"""
import random
import copy
import json
import hashlib
import statistics as S
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C
import sc_engine as E
import sc_model as M
import sc_narr as N


def _cross_scale(club_league, lm_home):
    """Relative strength of a league for inter-league games (EPL = 1). Phase 4c: calibrated coefficients from
    sc_strength (one Poisson model linking leagues through European + cup ties, gamma from the 2025-26
    backtest); light tiers are rated in the EPL frame (1.0). Fallback: the old hand-set table."""
    LV = {"epl": 1.0, "la_liga": 0.96, "bundesliga": 0.95, "ligue_1": 0.92, "serie_a": 0.94, "mls": 0.80}
    try:
        import sc_strength as ST
        c = ST.coef(club_league)
        if c:
            return c
        anchor = ST.coef("ligue_1")                     # unlinked league (MLS): old relative gap to Ligue 1, on the new scale
        if anchor and club_league in LV:
            return anchor * LV[club_league] / LV["ligue_1"]
    except Exception:                                   # noqa: BLE001
        pass
    return LV.get(club_league, 1.0 if C.is_light(club_league) else 0.9)


REF_FILE = C.SHARED / "referees.json"       # optional, manual or a permitted source: {"refs": {name: {...}}, "assign": {event: name}}
DERBY_K = 0.12                                 # derby: share of the favourite's xG edge given back (compressed)
BOUNCE = (0.03, 8)                             # new manager: +3% attack, decaying to 0 over 8 matches


DOM_CUPS = ("FA Cup", "Carabao Cup", "Copa del Rey", "DFB-Pokal", "Coupe de France", "Coppa Italia", "US Open Cup")
EARLY_WORDS = ("QUALIFYING", "FIRST", "SECOND", "THIRD", "FOURTH", "ROUND OF 64", "ROUND OF 32", "1ST ROUND", "2ND ROUND",
               "PRELIMINARY", "CUP TIE")
LATE_WORDS = ("QUARTER", "FIFTH", "ROUND OF 16", "SIXTH")
ROT_BASE = {"early": 0.45, "late": 0.20, "dead": 0.35}


def _strength(c, league):
    r = c.get("rating") or {}
    return float(r.get("att_xg", 1.0) or 1.0) / max(0.2, float(r.get("def_xg", 1.0) or 1.0)) * _cross_scale(league, None)


def rotation(league, away_league, hc, ac, comp, label, first_leg):
    """Phase 4d: expected share of first-choice starters rested, per side.
    Domestic cups: early rounds 0.45, quarter-finals 0.20, later 0 - scaled by the strength gap (only the clear
    favourite rotates fully) and the manager's rotation habit (sc_profiles XI changes vs league mean).
    Dead European games: a 2nd leg 3+ goals ahead, or league-phase MD8 with the outcome settled (>= 18 pts / <= 3 pts)."""
    out = {"home": 0.0, "away": 0.0, "why": {}}
    lab = str(label or "").upper()
    sides = (("home", hc, league, ac, away_league), ("away", ac, away_league, hc, league))
    for side, me, lg_me, op, lg_op in sides:
        base, why = 0.0, None
        if comp in DOM_CUPS or any(k in lab for k in ("FA CUP", "CARABAO", "COPA DEL REY", "DFB-POKAL", "COUPE DE FRANCE", "COPPA ITALIA")):
            if any(w in lab for w in LATE_WORDS):
                base, why = ROT_BASE["late"], "cup quarter-final"
            elif "SEMI" in lab or "FINAL" in lab:
                base = 0.0
            else:
                base, why = ROT_BASE["early"], "early cup round"
            gap = _strength(me, lg_me) / max(0.05, _strength(op, lg_op))
            base *= 1.0 if gap >= 1.6 else 0.55 if gap >= 1.15 else 0.0     # only the favourite rotates
        elif first_leg:
            lead = (first_leg.get("home", 0) - first_leg.get("away", 0)) * (1 if side == "home" else -1)
            if lead >= 3:
                base, why = ROT_BASE["dead"], "tie all but settled"
        elif "LEAGUE PHASE MD8" in lab:
            try:
                import sc_europe as EU
                pts = EU.league_phase_points(lab.split()[0], me.get("espn_id"))
                if pts is not None and (pts >= 18 or pts <= 3):
                    base, why = ROT_BASE["dead"], "league phase settled"
            except Exception:                           # noqa: BLE001
                pass
        if base:
            habit = M.rotation_factor(me)
            out[side] = round(min(0.7, base * max(0.6, min(1.6, habit))), 3)
            out["why"][side] = why
    return out


def _matches_since(club, iso):
    d0 = C.to_et(iso)
    if not d0:
        return 99
    return sum(1 for g in club.get("schedule") or [] if g.get("completed") and (C.to_et(g.get("date")) or d0) > d0)


def extras(league, hc, ac, when, ctx0, comp=None, event=None, neutral=False, live=True):
    """Phase 4b context modules -> dict used by side_params / engine / packet. Never raises."""
    ex = {"notes": {}, "atmos": None, "wx": None, "mood": {}, "mgr": {}, "pitch": None, "ref": None}
    try:
        import sc_atmos as A
        import sc_venues as V
        vh, va = V.get(hc["club"]) or {}, V.get(ac["club"]) or {}
        tzd = abs((vh.get("utc") or 0) - (va.get("utc") or 0))
        closed = None
        try:
            import re
            import sc_news as NW
            for a in (C.read_json(NW.news_file(league), {}) or {}).get("items", [])[:120]:
                h = (a.get("headline") or "") + " " + (a.get("desc") or "")
                if hc["name"] in " ".join(a.get("teams") or []) and re.search(A.CLOSED_RX, h, re.I):
                    closed = "closed stadium" if "closed" in h.lower() else "partial stadium / boycott"
                    break
        except Exception:                               # noqa: BLE001
            pass
        ex["atmos"] = A.matchday(league, hc, ac, ctx0, comp, neutral, ctx0.get("travel_mi", 0), tzd, closed)
        ex["notes"]["atmos"] = ex["atmos"].get("note")
        ex["pitch"] = {"surface": vh.get("surface"), "dims": vh.get("dims"), "roof": vh.get("roof"), "stadium": vh.get("stadium"),
                       "away_surface": va.get("surface")}
    except Exception as e:                              # noqa: BLE001
        ex["atmos_error"] = f"{type(e).__name__}: {e}"
    if live:
        try:
            import sc_wx as X
            w = X.kickoff(hc["club"], when, event)
            ex["wx"] = {"wx": w["wx"], "fx": w["fx"]}
            ex["notes"]["wx"] = w["fx"].get("note")
        except Exception as e:                          # noqa: BLE001
            ex["wx_error"] = f"{type(e).__name__}"
        try:
            import sc_news as NW
            notes = []
            for side, c in (("home", hc), ("away", ac)):
                for pl in c["players"]:
                    mult, act = NW.player_mood(c["league"], c["club"], pl["name"])
                    pl["mood"] = mult
                    if act:
                        ex["mood"][pl["name"]] = {"mult": round(mult, 4), "flags": [{k: f.get(k) for k in ("trigger", "status", "headline", "url", "date")} for f in act]}
                        if abs(mult - 1) >= 0.012 and pl.get("share", 0) >= 0.3:
                            import lb_mood as LM
                            notes.append(LM.note(pl["name"], act[-1]))
                mc = NW.manager_change(c["league"], c["club"])
                if mc:
                    k = _matches_since(c, mc.get("date"))
                    if k < BOUNCE[1]:
                        ex["mgr"][side] = {"bounce": round(1 + BOUNCE[0] * (1 - k / BOUNCE[1]), 4), "matches_since": k, "headline": mc.get("headline")}
                        notes.append(f"{c['abbr']} new-manager bounce ({k} games in)")
            ex["notes"]["mood"] = notes
        except Exception as e:                          # noqa: BLE001
            ex["mood_error"] = f"{type(e).__name__}"
    else:
        for c in (hc, ac):
            for pl in c["players"]:
                pl["mood"] = 1.0
    try:
        rf = C.read_json(REF_FILE, {}) or {}
        nm = (rf.get("assign") or {}).get(str(event)) if event else None
        if nm and nm in (rf.get("refs") or {}):
            r = rf["refs"][nm]
            ex["ref"] = {"name": nm, "cards": min(1.15, max(0.85, float(r.get("cards_mult", 1.0)))),
                         "fouls": min(1.10, max(0.90, float(r.get("fouls_mult", 1.0)))),
                         "pens": min(1.25, max(0.80, float(r.get("pens_mult", 1.0)))), "source": rf.get("source")}
    except Exception:                                   # noqa: BLE001
        pass
    return ex


def prepare(league, home, away, when=None, comp=None, knockout=False, away_league=None, event=None, lineups=True,
            live=True, neutral=False, first_leg=None, label=None):
    away_league = away_league or league
    hc, ac = M.load_club(league, home), M.load_club(away_league, away)
    _eu = any(w in str(comp or "") for w in ("Champions", "Europa", "Conference"))   # 2026-10-22: pick_xi European weighting
    hc["_euro"] = ac["_euro"] = _eu
    lm = M.league_model(league)
    tune = E.tunables(league)
    when = when or C.now_et()
    ctx0 = N.context(league, hc, ac, when, comp, knockout)
    ex = extras(league, hc, ac, when, ctx0, comp, event, neutral, live)
    ctx = N.context(league, hc, ac, when, comp, knockout, ex["notes"]) if any(ex["notes"].values()) else ctx0
    ctx["extras"] = ex
    if neutral:
        ctx["neutral"] = True                           # one-off final: no home edge
    if first_leg:
        ctx["first_leg"] = {"home": int(first_leg.get("home", 0)), "away": int(first_leg.get("away", 0))}
        knockout = True                                 # 2nd leg: aggregate decides, ET + pens if level
    if label:
        ctx["comp_label"] = label
    try:
        rt = rotation(league, away_league, hc, ac, comp, label, ctx.get("first_leg"))
        if rt["home"] or rt["away"]:
            ctx["rotation"] = rt
            note = "; ".join(f"{c['abbr']} rotation ~{int(rt[s] * 100)}% ({rt['why'][s]})" for s, c in (("home", hc), ("away", ac)) if rt[s])
            ctx["line"] = (ctx.get("line") or "CONTEXT:") + "; " + note
    except Exception:                                   # noqa: BLE001
        pass
    lu = {}
    if lineups and event:
        for side, c in (("home", hc), ("away", ac)):
            pt = c.get("lineup") or {}
            if str(pt.get("event_id")) == str(event) and pt.get("xi"):
                lu[side] = pt
    mash = away_league != league
    try:                                                # injury risk (box build): per-player hazard + status chance to play
        import sc_injury as INJ
        INJ.annotate(league, hc, when); INJ.annotate(away_league, ac, when)
    except Exception:                                   # noqa: BLE001
        pass
    try:                                                # fatigue build 2026-10-18: per-player load, travel, legs/subs flags
        import sc_fatigue as FT
        FT.annotate(hc, when); FT.annotate(ac, when)
        ctx["fat_legs"], ctx["fat_subs"] = FT.on("legs"), FT.on("subs")
        if FT.on("travel") and not neutral:
            mi, tz = FT.travel(hc, ac)
            ctx["fat_travel"] = {"mi": 0.0 if league == "mls" else mi, "tz": tz,      # MLS keeps its own mileage term
                                 "hang_home": FT.hangover(hc, when, comp), "hang_away": FT.hangover(ac, when, comp)}
    except Exception:                                   # noqa: BLE001
        pass
    xi_sampling = {"status": "unavailable"}
    try:
        import sys as _sysxi
        from pathlib import Path as _Pxi
        _rootxi = str(_Pxi(__file__).resolve().parents[2] / 'basketball' / 'micro')
        if _rootxi not in _sysxi.path:
            _sysxi.path.insert(0, _rootxi)
        import minutes_uncertainty as MU
        xi_sampling = {"home": MU.prepare_soccer_club(hc, when), "away": MU.prepare_soccer_club(ac, when)}
        for side, club in (("home", hc), ("away", ac)):
            by = {r.get("name"): r for r in (xi_sampling[side].get("players") or [])}
            for p in club.get("players") or []:
                if p.get("name") in by:
                    p["_learned_xi"] = by[p["name"]]
    except Exception as _xi_ex:  # noqa: BLE001
        xi_sampling = {"status": "unavailable", "reason": f"{type(_xi_ex).__name__}: {_xi_ex}"[:200]}
    return {"league": league, "away_league": away_league, "home": hc, "away": ac, "lm": lm, "tune": tune,
            "ctx": ctx, "when": when, "comp": comp, "knockout": knockout, "lineups": lu, "event": event,
            "first_leg": ctx.get("first_leg"), "neutral": bool(neutral), "label": label,
            "mashup": mash, "lm_away": M.league_model(away_league) if mash else lm,
            "xi_sampling": xi_sampling}


def side_params(prep, dials=None):
    dials = dials or {}
    hc, ac, lm, tune, ctx = prep["home"], prep["away"], prep["lm"], prep["tune"], prep["ctx"]
    ch = dict(ctx, opp_dials=dials.get("away"))
    ca = dict(ctx, opp_dials=dials.get("home"))
    hp = E.side_params(hc, ac, True, lm, tune, ch, dials.get("home"), ctx["rest"].get("home"), 0)
    ap = E.side_params(ac, hc, False, lm, tune, ca, dials.get("away"), ctx["rest"].get("away"), ctx.get("travel_mi", 0))
    if prep.get("mashup"):
        rh, ra = _cross_scale(prep["league"], lm), _cross_scale(prep["away_league"], lm)
        for k in ("X", "S"):
            hp[k] *= (rh / ra) ** (0.5 if k == "X" else 0.25)
            ap[k] *= (ra / rh) ** (0.5 if k == "X" else 0.25)
    E.apply_extras(hp, ap, ctx, lm, tune)
    try:                                                # 2026-10-23: missing stars lower the team rating
        ms = missing_stars(prep)
        ctx["missing"] = ms
        for side, pp, op in (("home", hp, ap), ("away", ap, hp)):
            m = ms[side]
            if m["att_mult"] != 1.0 or m["def_mult"] != 1.0:
                pp["X"] *= m["att_mult"]; pp["S"] *= m["att_mult"] ** 0.5
                op["X"] *= m["def_mult"]
                pp.setdefault("mods", {})["missing_star"] = m["att_mult"]
                op.setdefault("mods", {})["opp_missing_def"] = m["def_mult"]
    except Exception:                                   # noqa: BLE001
        pass
    try:                                                # 2026-10-30: head-to-head layer (sc_h2h.py, config\h2h.json)
        import sc_h2h as H2H
        if "_h2h_xi" not in prep:
            prep["_h2h_xi"] = _typical(prep)
        H2H.apply(prep, hp, ap, prep["_h2h_xi"])
    except Exception as _e:                             # noqa: BLE001 - never break a sim for it
        ctx["h2h"] = {"error": type(_e).__name__}
    ft = ctx.get("fat_travel")
    if ft:
        import sc_fatigue as FT
        ma = FT.travel_mult(ft["mi"], ft["tz"], ft["hang_away"]); mh = FT.travel_mult(0, 0, ft["hang_home"])
        ap["X"] *= ma; ap["S"] *= ma ** 0.5; hp["X"] *= mh; hp["S"] *= mh ** 0.5
    return hp, ap


MISS_ATT_K, MISS_ATT_CAP = 0.6, 0.12          # attack: lose 60% of the out players' share of squad xG+xA output, max -12%
MISS_DEF_K, MISS_DEF_CAP = 0.25, 0.05         # defence: out D/GK minutes share -> opponent xG up, max +5%


def missing_stars(prep):
    """Team ratings come from results with the stars playing; the typical XI is picked from fit players, so an
    absence was never priced. Importance = minutes share x (xG90 + xA90) vs the squad (attack), and minutes share
    of the D/GK group (defence, keeper counts double). Out flags come from injuries_live.json / squad_current.json
    via load_club (r['out'])."""
    out = {}
    val = lambda p: float(p.get("share") or 0) * (float(p.get("xg90") or 0) + float(p.get("xa90") or 0))
    for side in ("home", "away"):
        pl = prep[side].get("players") or []
        tot = sum(val(p) for p in pl if p.get("pos") != "G") or 1.0
        outs = [p for p in pl if p.get("out")]
        lost = sum(val(p) for p in outs if p.get("pos") != "G") / tot
        dtot = sum(float(p.get("share") or 0) for p in pl if p.get("pos") in ("D", "G")) or 1.0
        dlost = sum(float(p.get("share") or 0) * (2.0 if p.get("pos") == "G" else 1.0)
                    for p in outs if p.get("pos") in ("D", "G")) / dtot
        stars = sorted(((val(p) / tot, p["name"]) for p in outs if p.get("pos") != "G"), reverse=True)
        out[side] = {"att_mult": round(1 - min(MISS_ATT_CAP, MISS_ATT_K * lost), 4),
                     "def_mult": round(1 + min(MISS_DEF_CAP, MISS_DEF_K * dlost), 4),
                     "lost_att_share": round(lost, 3), "lost_def_share": round(dlost, 3),
                     "out": [f"{n} {round(w * 100, 1)}%" for w, n in stars[:4] if w >= 0.01]}
    return out


def _typical(prep):
    out = {}
    for side in ("home", "away"):
        xi, _b, _f = M.pick_xi(prep[side], None, None, prep["lineups"].get(side))
        out[side] = xi
    return out


def single(prep, dials=None, rules=None, seed=None):
    hp, ap = side_params(prep, dials)
    rng = random.Random(seed)
    res = E.sim_match((prep["home"], hp), (prep["away"], ap), prep["lm"], prep["tune"], rng, prep["knockout"],
                      prep["lineups"], prep["ctx"]["rest"], dict(prep["ctx"], single=True), _typical(prep), rules)
    return E.normalise_poss(res)


FG_BUCKETS = ((1, 15), (16, 30), (31, 45), (46, 60), (61, 75), (76, 200))
BOOK_PTS = (10, 25)                              # booking points: yellow 10, red 25 (second yellow counts 10 + 25)


REGULATION_ET_START = 91.0


def apply_regulation_settlement(r):
    """Align team scores, team stats, player boxes, and the goal log to regulation when ET was played.

    Knockout winner and extra-time extras stay on the raw result. Monte Carlo
    settlement (W/D/L, totals, player props) uses this regulation view.
    """
    if not r:
        return r
    if not r.get("reg"):
        r.setdefault("settlement_scope", "full")
        r.setdefault("ancillary_settlement_scope", "full")
        return r
    hg, ag = r["reg"]
    r["home"] = dict(r["home"])
    r["away"] = dict(r["away"])
    for _sd, _goals in (("home", hg), ("away", ag)):
        _rs = (r.get("reg_stats") or {}).get(_sd) or {}
        st = dict(r[_sd].get("stats") or {})
        for _k in ("goals", "shots", "sot", "xg", "corners", "fouls", "yc", "rc"):
            if _k in _rs:
                st[_k] = _rs[_k]
        if "goals" not in st:
            st["goals"] = _goals
        r[_sd]["stats"] = st
        r[_sd]["goals"] = _goals
        boxed = (r.get("reg_boxes") or {}).get(_sd)
        if boxed:
            r[_sd]["box_full"] = list(r[_sd].get("box") or [])
            r[_sd]["box"] = list(boxed.values()) if isinstance(boxed, dict) else list(boxed)
    if r.get("glog") is not None:
        r["glog_full"] = list(r.get("glog") or [])
        r["glog"] = [e for e in r["glog_full"] if float(e.get("min") or 0) < REGULATION_ET_START]
    r["settlement_scope"] = "regulation"
    scope = r.get("ancillary_settlement_scope")
    if scope != "regulation":
        r["ancillary_settlement_scope"] = scope or "unavailable_et_exclude_from_regulation"
        if str(r["ancillary_settlement_scope"]).startswith("unavailable"):
            for side in ("home", "away"):
                for row in r[side].get("box") or []:
                    for k in ("tkl", "int", "offs"):
                        if isinstance(row, dict):
                            row.pop(k, None)
    return r


def _props_tally(r, hg, ag, pc, PK, first_sc, last_sc, tm):
    """props (2026-10-18): one sim's counts into the Monte Carlo counters."""
    for side in ("home", "away"):
        st = r[side]["stats"]
        for row in r[side]["box"]:
            if row.get("on") is None and not row.get("min"):
                continue
            d = pc[side][row["name"]]
            skip_anc = str(r.get("ancillary_settlement_scope") or "").startswith("unavailable")
            for k in PK:
                if skip_anc and k in ("tkl", "int", "offs"):
                    continue
                d[k][row.get(k, 0)] += 1
            d["_pos"][row.get("pos")] += 1
        tm[f"{side}_corners"][st.get("corners", 0)] += 1
        tm[f"{side}_shots"][st.get("shots", 0)] += 1
        tm[f"{side}_sot"][st.get("sot", 0)] += 1
        bp = BOOK_PTS[0] * st.get("yc", 0) + BOOK_PTS[1] * st.get("rc", 0)
        tm[f"{side}_book"][bp] += 1
        tm[f"{side}_cards"][st.get("yc", 0) + st.get("rc", 0)] += 1
        if not str(r.get("ancillary_settlement_scope") or "").startswith("unavailable"):
            tm[f"{side}_offs"][sum(row.get("offs", 0) for row in r[side]["box"])] += 1
    h, a = r["home"]["stats"], r["away"]["stats"]
    tm["corners"][h.get("corners", 0) + a.get("corners", 0)] += 1
    tm["book"][BOOK_PTS[0] * (h.get("yc", 0) + a.get("yc", 0)) + BOOK_PTS[1] * (h.get("rc", 0) + a.get("rc", 0))] += 1
    tm["cards"][h.get("yc", 0) + a.get("yc", 0) + h.get("rc", 0) + a.get("rc", 0)] += 1
    tm["shots"][h.get("shots", 0) + a.get("shots", 0)] += 1
    tm["sot"][h.get("sot", 0) + a.get("sot", 0)] += 1
    ht = r.get("ht") or [0, 0]
    h1, a1 = ht
    h2, a2 = hg - h1, ag - a1
    res1 = "H" if h1 > a1 else "A" if a1 > h1 else "D"
    resf = "H" if hg > ag else "A" if ag > hg else "D"
    tm["ht_res"][res1] += 1
    tm["ht_score"][f"{h1}-{a1}"] += 1
    tm["htft"][f"{res1}/{resf}"] += 1
    tm["g1"][h1 + a1] += 1; tm["g2"][h2 + a2] += 1
    tm["btts1"][bool(h1 and a1)] += 1; tm["btts2"][bool(h2 and a2)] += 1
    gl = sorted(r.get("glog") or [], key=lambda e: float(e.get("min") or 0))
    if gl:
        f, l = gl[0], gl[-1]
        mn = float(f.get("min") or 0)
        b = next((f"{x}-{y}" if y < 200 else f"{x}+" for x, y in FG_BUCKETS if x <= mn < y + 1), "76+")
        tm["fg_time"][b] += 1
        tm["fg_team"][f["side"]] += 1
        if not f.get("og"):
            first_sc[(f["side"], f["player"])] += 1
        if not l.get("og"):
            last_sc[(l["side"], l["player"])] += 1
    else:
        tm["fg_time"]["none"] += 1; tm["fg_team"]["none"] += 1
    ty = Counter()
    for e in gl:
        if e.get("og"):
            ty["own goal"] += 1
        else:
            if e.get("pen"):
                ty["penalty"] += 1
            if e.get("body") == "H":
                ty["header"] += 1
            if e.get("loc") == "out":
                ty["outside box"] += 1
            if e.get("sit") in ("corner", "set", "dfk"):
                ty["set piece"] += 1
    for k in ("outside box", "header", "penalty", "set piece", "own goal"):
        tm["type_" + k][ty[k]] += 1


def _props_out(pc, PK, first_sc, last_sc, tm, n, pl):
    """Probabilities + fair lines for every prop (packet / the agent / owner)."""
    import sc_props as PRP
    out = {"players": {}, "keepers": {}, "team": {}, "match": {}, "note": "fair = 1/p, no margin; line = the x.5 closest to 50/50"}
    for side in ("home", "away"):
        rows = {}
        kp = {}
        for name, d in pc[side].items():
            pos = d["_pos"].most_common(1)[0][0] if d["_pos"] else None
            nn = sum(d["sh"].values()) or n
            if pos == "G":
                kp[name] = {"saves": PRP.ladder(d["sv"], n, 8), "clean_sheet": None}
                continue
            if sum(c for v, c in d["sh"].items()) < 0.05 * n:
                continue
            rows[name] = {"pos": pos,
                          "shots": PRP.ladder(d["sh"], n, 5), "sot": PRP.ladder(d["sot"], n, 4),
                          "tackles": PRP.ladder(d["tkl"], n, 5), "interceptions": PRP.ladder(d["int"], n, 4),
                          "fouls": PRP.ladder(d["fc"], n, 4), "fouled": PRP.ladder(d["fd"], n, 4),
                          "offsides": PRP.ladder(d["offs"], n, 3),
                          "card": PRP.yes(sum(c for v, c in d["yc"].items() if v >= 1) / n),
                          "red": PRP.yes(sum(c for v, c in d["rc"].items() if v >= 1) / n),
                          "anytime": PRP.yes(sum(c for v, c in d["g"].items() if v >= 1) / n),
                          "brace": PRP.yes(sum(c for v, c in d["g"].items() if v >= 2) / n),
                          "first": PRP.yes(first_sc[(side, name)] / n), "last": PRP.yes(last_sc[(side, name)] / n),
                          "assist": PRP.yes(sum(c for v, c in d["a"].items() if v >= 1) / n),
                          "score_or_assist": None}
        out["players"][side] = dict(sorted(rows.items(), key=lambda kv: -kv[1]["anytime"]["p"]))
        conc = tm.get("cs_" + side)
        out["keepers"][side] = kp
        for k in ("corners", "shots", "sot", "cards", "book", "offs"):
            out["team"][f"{side}_{k}"] = PRP.ladder(tm[f"{side}_{k}"], n, {"corners": 10, "shots": 25, "sot": 10, "cards": 6, "book": 100, "offs": 6}[k],
                                                    5 if k == "book" else 1)
    for k, mx in (("corners", 16), ("cards", 9), ("book", 150), ("shots", 40), ("sot", 16)):
        out["match"][k] = PRP.ladder(tm[k], n, mx, 5 if k == "book" else 1)
    out["match"]["ht_result"] = {k: PRP.yes(tm["ht_res"][k] / n) for k in ("H", "D", "A")}
    out["match"]["ht_score"] = [(sc, round(c / n, 4)) for sc, c in tm["ht_score"].most_common(8)]
    out["match"]["htft"] = {k: PRP.yes(c / n) for k, c in sorted(tm["htft"].items(), key=lambda kv: -kv[1])}
    out["match"]["goals_1h"] = PRP.ladder(tm["g1"], n, 4); out["match"]["goals_2h"] = PRP.ladder(tm["g2"], n, 5)
    out["match"]["btts_1h"] = PRP.yes(tm["btts1"][True] / n); out["match"]["btts_2h"] = PRP.yes(tm["btts2"][True] / n)
    out["match"]["first_goal_time"] = {k: PRP.yes(tm["fg_time"][k] / n) for k in [f"{x}-{y}" if y < 200 else f"{x}+" for x, y in FG_BUCKETS] + ["none"]}
    out["match"]["first_goal_team"] = {k: PRP.yes(tm["fg_team"][k] / n) for k in ("home", "away", "none")}
    out["match"]["goal_types"] = {k: {"any": PRP.yes(sum(c for v, c in tm["type_" + k].items() if v >= 1) / n),
                                      "mean": round(sum(v * c for v, c in tm["type_" + k].items()) / n, 3)}
                                  for k in ("outside box", "header", "penalty", "set piece", "own goal")}
    # keepers: clean sheets from the team goal counters are in the main sim (btts / scores); saves ladder above
    return out


def _injury_out(prep, inj_ct, xi_ct, n):
    """Packet block 'injury_risk': per side, players by in-game injury chance (model, per 90 on the pitch) with the
    share of sims he left injured, his start share (status chance to play), and the match-level expectation."""
    try:
        import sc_injury as INJ
    except Exception:                                   # noqa: BLE001
        return None
    out = {"note": "in-game injury exit chance per 90 on the pitch (Opta injury subs, ESPN commentary 2025-27); "
                   "sim_exit = share of sims he went off injured; start = share of sims he started (status chance to play)",
           "scale": INJ.INJ_SCALE}
    tot = 0.0
    for sd in ("home", "away"):
        rows = INJ.risk_table(prep[sd])
        for r_ in rows:
            r_["sim_exit"] = round(inj_ct[(sd, r_["name"])] / n, 4)
            r_["start"] = round(xi_ct[(sd, r_["name"])] / n, 3)
        rows = [r_ for r_ in rows if r_["start"] > 0 or r_["sim_exit"] > 0 or (r_.get("p_play") or 1) < 1]
        out[sd] = rows[:14]
        tot += sum(c for (s_, _nm), c in inj_ct.items() if s_ == sd) / n
    out["exits_per_match"] = round(tot, 3)
    return out


def monte_carlo(prep, n=1000, dials=None, rules=None, seed=None, keep_runs=False, audit_path=None):
    hp, ap = side_params(prep, dials)
    effective_seed = seed if seed is not None else random.SystemRandom().randrange(2**31)
    rng = random.Random(effective_seed)
    typ = _typical(prep)
    W = Counter(); scores = Counter()
    agg = defaultdict(list)
    pl = {"home": defaultdict(lambda: defaultdict(float)), "away": defaultdict(lambda: defaultdict(float))}
    et = pens = 0
    PK = ("sh", "sot", "tkl", "int", "fc", "fd", "yc", "rc", "a", "g", "sv", "offs")
    pc = {"home": defaultdict(lambda: defaultdict(Counter)), "away": defaultdict(lambda: defaultdict(Counter))}
    first_sc, last_sc = Counter(), Counter()
    tm = defaultdict(Counter)                   # team / match prop counters
    inj_ct, xi_ct = Counter(), Counter()
    runs = []
    decision_runs = []
    profile_completeness = None
    featured_replay = None
    from collections import Counter as AuditCounter
    audit_counts = AuditCounter()
    audit_file = Path(audit_path) if audit_path else None
    if audit_file:
        audit_file.parent.mkdir(parents=True,exist_ok=True)
        audit_file.write_text('',encoding='utf-8')
    for _ in range(n):
        r = E.sim_match((prep["home"], hp), (prep["away"], ap), prep["lm"], prep["tune"], rng, prep["knockout"],
                        prep["lineups"], prep["ctx"]["rest"], prep["ctx"], typ, rules, want_events=(_ == 0))
        audit = {"run_id": _, "seed_family": effective_seed, "decisions": r.get("decision_log",[])}
        audit_counts.update((d['action'],d['effect'],d['status']) for d in audit['decisions'])
        if audit_file:
            with audit_file.open('a',encoding='utf-8') as f:
                f.write(json.dumps(audit,default=str)+'\n')
        else:
            decision_runs.append(audit)
        if profile_completeness is None:
            profile_completeness = r.get("profile_completeness")
        E.normalise_poss(r)
        for _sd in ("home", "away"):                    # injury risk: in-sim injury exits and who did not make the XI
            for _row in r[_sd].get("box") or []:
                if _row.get("inj"):
                    inj_ct[(_sd, _row["name"])] += 1
                if _row.get("start"):
                    xi_ct[(_sd, _row["name"])] += 1
        if featured_replay is None:
            featured_replay = copy.deepcopy(r)
        r = apply_regulation_settlement(r)
        hg, ag = r["home"]["goals"], r["away"]["goals"]
        if r.get("reg"):                                # 2026-10-28: knockout tie went to ET -> W/D/L, scorelines, totals
            hg, ag = r["reg"]                           # player boxes/glog now match regulation too
        W["home" if hg > ag else "away" if ag > hg else "draw"] += 1
        if prep["knockout"]:
            W["adv_" + r["winner"]] += 1
            if r.get("agg"):
                W["agg_level"] += r["agg"]["home"] == r["agg"]["away"] or bool(r["pens"])
            et += r["et"]; pens += bool(r["pens"])
        scores[(hg, ag)] += 1
        _props_tally(r, hg, ag, pc, PK, first_sc, last_sc, tm)
        if keep_runs:                                   # 2026-10-26 per-run samples (exact joint_p for player legs)
            _gl = sorted(r.get("glog") or [], key=lambda e: float(e.get("min") or 0))
            _fs = (None if not _gl else ("OG" if _gl[0].get("og") else f"{_gl[0]['side']}|{_gl[0]['player']}"))
            runs.append([hg, ag, *(r.get("ht") or [0, 0]), _fs,
                         {_sd: {row["name"]: [row.get("g", 0), row.get("sh", 0), row.get("sot", 0), row.get("a", 0)]
                                for row in r[_sd]["box"] if row.get("g") or row.get("sh") or row.get("a")} for _sd in ("home", "away")}])
        for side in ("home", "away"):
            st = r[side]["stats"]
            for k in ("goals", "shots", "sot", "xg", "corners", "fouls", "yc", "rc", "poss"):
                agg[f"{side}_{k}"].append(st[k])
            for row in r[side]["box"]:
                d = pl[side][row["name"]]
                for k in ("min", "g", "a", "sh", "sot", "kp", "xg", "yc", "tkl", "int", "fc", "fd", "sv", "offs", "pm"):
                    d[k] += row.get(k, 0)
                d["scored"] += row["g"] > 0
                d["pos"] = row["pos"]
    mean = {k: round(S.mean(v), 3) for k, v in agg.items()}
    sd = {k: round(S.pstdev(v), 3) for k, v in agg.items() if k.endswith("goals")}

    def players(side):
        rows = []
        for name, d in pl[side].items():
            rows.append({"name": name, "pm": round(d["pm"] / n, 3), "pos": d.get("pos"), "min": round(d["min"] / n, 1), "g": round(d["g"] / n, 3),
                         "a": round(d["a"] / n, 3), "sh": round(d["sh"] / n, 2), "sot": round(d["sot"] / n, 2),
                         "kp": round(d["kp"] / n, 2), "xg": round(d["xg"] / n, 3), "yc": round(d["yc"] / n, 3),
                         "tkl": round(d["tkl"] / n, 2), "int": round(d["int"] / n, 2), "fc": round(d["fc"] / n, 2),
                         "fd": round(d["fd"] / n, 2), "sv": round(d["sv"] / n, 2), "offs": round(d["offs"] / n, 2),
                         "anytime": round(d["scored"] / n, 3)})
        return sorted(rows, key=lambda r: -r["min"])
    import sc_realgame as RG
    out = {"engine": RG.VERSION, "layer": "COACHED_MC" if rules else "RAW_BASELINE",
           "decision_runs": decision_runs, "featured_replay": featured_replay,
           "seed_family": {"seed": effective_seed, "count": n, "stream": "sequential_mutable_events"},
           "decision_artifact": {"path": str(audit_file), "runs": n, "sha256": hashlib.sha256(audit_file.read_bytes()).hexdigest()} if audit_file else None,
           "mechanism_inventory": [dict(action=a,effect=e,status=s,count=c) for (a,e,s),c in audit_counts.items()],
           "profile_completeness": profile_completeness, "sims": n, "home_win": round(W["home"] / n, 4), "draw": round(W["draw"] / n, 4), "away_win": round(W["away"] / n, 4),
           "mean": mean, "sd": sd, "top_scores": [(f"{h}-{a}", round(c / n, 3)) for (h, a), c in scores.most_common(6)],
           "score_dist": {f"{h}-{a}": c for (h, a), c in scores.items()},   # 2026-10-26 combos: full scoreline counts
           "btts": round(sum(c for (h, a), c in scores.items() if h and a) / n, 3),
           "over25": round(sum(c for (h, a), c in scores.items() if h + a >= 3) / n, 3),
           "players": {"home": players("home"), "away": players("away")},
           **({"_runs": runs} if keep_runs else {}),
           "props": _props_out(pc, PK, first_sc, last_sc, tm, n, pl),
           "injury_risk": _injury_out(prep, inj_ct, xi_ct, n),
           "params": {"home": {k: round(v, 3) for k, v in hp.items() if isinstance(v, float)},
                      "away": {k: round(v, 3) for k, v in ap.items() if isinstance(v, float)}}}
    if prep["knockout"]:
        out.update({"adv_home": round(W["adv_home"] / n, 4), "adv_away": round(W["adv_away"] / n, 4),
                    "extra_time": round(et / n, 3), "penalties": round(pens / n, 3)})
        if prep.get("first_leg"):
            out["first_leg"] = prep["first_leg"]
    try:
        import sys as _sysdc
        from pathlib import Path as _Pdc
        _rootdc = str(_Pdc(__file__).resolve().parents[2] / 'basketball' / 'micro')
        if _rootdc not in _sysdc.path:
            _sysdc.path.insert(0, _rootdc)
        import soccer_dixon_coles as DC
        import shot_context as SHC
        out["benchmarks"] = {"dixon_coles": DC.predict_from_prep(prep)}
        out["shot_context"] = SHC.inspect_soccer_match(prep.get("home"), prep.get("away"))
        out["xi_sampling"] = prep.get("xi_sampling")
        # Never rewrite engine W/D/L with the benchmark.
        out["benchmark_ensembled"] = False
    except Exception as _dc_ex:  # noqa: BLE001
        out["benchmarks"] = {"dixon_coles": {"status": "unavailable", "reason": f"{type(_dc_ex).__name__}: {_dc_ex}"[:200]}}
    return out


def fixtures(league, days=7, start=None, include_recent=False):
    """Upcoming league fixtures for the next `days` (from team.json schedules) + cup ties for our clubs.

    include_recent also keeps kicked-off and completed fixtures for 36h so settle can still see them.
    Default stays upcoming-only (2h lookback, completed skipped) so menus and sims do not pick finished games.
    """
    start = start or C.now_et()
    td = __import__("datetime").timedelta
    lookback = td(hours=36) if include_recent else td(hours=2)
    seen, out = set(), []
    ids = {}
    for club in C.clubs(league):
        tj = C.read_json(C.DATA / league / club / "team.json", {}) or {}
        ids[str(tj.get("espn_team_id"))] = club
    for club in C.clubs(league):
        tj = C.read_json(C.DATA / league / club / "team.json", {}) or {}
        for g in tj.get("schedule") or []:
            if g.get("home_away") != "home" or g.get("event_id") in seen:
                continue
            if g.get("completed") and not include_recent:
                continue
            d = C.to_et(g.get("date"))
            if not d or d < start - lookback or (d - start).days > days:
                continue
            opp = ids.get(str(g.get("opponent_espn_id")))
            if not opp:
                continue
            seen.add(g.get("event_id"))
            row = {"league": league, "event": g.get("event_id"), "date": d, "home": club, "away": opp,
                   "away_league": league, "label": g.get("short_name") or g.get("name"), "comp": None, "knockout": False}
            if include_recent:
                row["completed"] = bool(g.get("completed"))
            out.append(row)
    allids = {}
    for lg in C.club_leagues():
        for club in C.clubs(lg):
            tj = C.read_json(C.DATA / lg / club / "team.json", {}) or {}
            allids[str(tj.get("espn_team_id"))] = (lg, club)
    import sc_data as D
    cups = D.cup_fixtures()
    for f in cups:
        if f.get("completed") and not include_recent:
            continue
        h, a = allids.get(str((f.get("home") or {}).get("id"))), allids.get(str((f.get("away") or {}).get("id")))
        d = C.to_et(f.get("date"))
        floor = start - lookback if include_recent else start
        if not (h and a and d) or d < floor or (d - start).days > days or h[0] != league:
            continue
        try:
            import sc_europe as EU
            ci = EU.comp_info(f, cups)
        except Exception:                               # noqa: BLE001
            ci = {"label": (f.get("comp") or "CUP").upper(), "knockout": bool(f.get("knockout"))}
        row = {"league": h[0], "event": f["id"], "date": d, "home": h[1], "away": a[1], "away_league": a[0],
               "label": f"{f.get('name')} ({ci['label']})", "comp": f.get("comp"), "comp_label": ci["label"],
               "knockout": bool(ci.get("knockout")), "first_leg": ci.get("first_leg"), "neutral": bool(ci.get("neutral")),
               "leg": ci.get("leg"), "slug": f.get("slug")}
        if include_recent:
            row["completed"] = bool(f.get("completed"))
        out.append(row)
    return sorted(out, key=lambda x: x["date"])


def audit_calls(prep,mc,dials=None,rules=None,max_calls=3):
    """Actual-sub call removal on recorded run 0; primary forecast never changes."""
    base=mc['featured_replay']
    chosen=[d for d in base.get('decision_log',[]) if d['effect']=='transition_changed' and
            d['action'] in ('card_protection_sub','sub_pace','sub_protect')][:max_calls]
    effects=[]
    for call in chosen:
        p=copy.deepcopy(prep);p['ctx']['disabled_realgame_calls']=[call['call_id']]
        alt=monte_carlo(p,1,dials,rules,seed=mc['seed_family']['seed'])['featured_replay']
        suppressed=any(d.get('call_id')==call['call_id'] and d['status']=='rejected' for d in alt.get('decision_log',[]))
        delta={s:base[s]['goals']-alt[s]['goals'] for s in ('home','away')}
        effects.append(dict(call_id=call['call_id'],action=call['action'],disabled_verified=suppressed,
            goals_delta_with_minus_without=delta,
            classification='score_moving_in_this_model_rollout' if suppressed and any(delta.values()) else
                           'no_score_change_in_this_model_rollout' if suppressed else 'unmeasured_suppression_not_reached'))
    return dict(run_id=0,sampled_calls=effects,label='single_seed_call_removal_sensitivity_not_real_world_causality',
                uncertainty='not_estimated_from_one_run',rng_limit='event draws diverge after removed call')
