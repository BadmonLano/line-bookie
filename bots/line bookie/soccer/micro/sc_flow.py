# -*- coding: utf-8 -*-
r"""
sc_flow.py - the soccer flow (2026-10-17), same steps as basketball:
  sim  ->  "Hand to coaches?"  ->  "Send to agent?"  ->  "Send to owner inbox?"  ->  "Share to X"

run_sim()      N-sim expectation -> packets\<season>\<date>_<HOME>-v-<AWAY>\sim_<stamp>.json + sim card
coach_match()  coin flip -> Grok/Gork (or the chosen matchup) briefs + replies -> coached N-sim +
               one featured coached match -> coached_<stamp>.json + COACHED MATCH card + share link
send_to_agent  the agent game package (JSON, includes Kalshi/Polymarket odds - agent only)
send_to_owner  owner inbox .md + copied card PNGs
Logs: logs\sim_log.jsonl (every sim, autopsy input), logs\coach_sides.jsonl (coin flips).
Env overrides for diag: SC_PACKETS, SC_LOGS, SC_CARDS_DIR, SC_AGENT_INBOX, SC_OWNER_INBOX.
"""
import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C
import sc_match as SM
import sc_model as M
import sc_coach as CO
import sc_card as CARD
import sc_share as SH


def agent_inbox():
    try:                                            # manual menu run on this thread -> its isolated test folder
        from line_bookie import _INBOX_TLS
        if getattr(_INBOX_TLS, "inbox", None):
            return Path(_INBOX_TLS.inbox)
    except Exception:                               # noqa: BLE001
        pass
    if os.environ.get("SC_AGENT_INBOX"):
        return Path(os.environ["SC_AGENT_INBOX"])
    try:
        from line_bookie import P
        return Path(P.inbox)
    except Exception:                               # noqa: BLE001
        return C.LB.parent.parent / "inbox"


def owner_inbox():
    return Path(os.environ.get("SC_OWNER_INBOX") or (C.LB.parent.parent / "owner_inbox"))


def _pkt_dir(pkt):
    return C.PACKETS / pkt["season"] / f"{pkt['date']}_{pkt['home_abbr']}-v-{pkt['away_abbr']}"


def _trim_mc(mc, players=8):
    out = {k: v for k, v in mc.items() if k != "players"}
    out["players"] = {s: sorted(mc["players"][s], key=lambda r: -(r["xg"] + r["a"]))[:players] for s in ("home", "away")}
    return out


def _detail(prep):
    """Phase 4b packet block: atmosphere, weather, mood, new manager, early-season form, transfers,
    set pieces + takers, keepers, referee. Never raises."""
    ex = prep["ctx"].get("extras") or {}
    out = {"atmos": None, "weather": None, "mood": ex.get("mood") or {}, "new_manager": ex.get("mgr") or {},
           "referee": ex.get("ref") or {"status": "unavailable (no permitted public source; engine neutral)"},
           "pitch": ex.get("pitch")}
    at = ex.get("atmos") or {}
    if at:
        c = at.get("club") or {}
        out["atmos"] = {"note": at.get("note"), "home_mult": at.get("home_mult"), "card_home": at.get("card_home"),
                        "card_away": at.get("card_away"), "club_edge": c.get("edge"), "crowd": c.get("crowd"),
                        "fill": c.get("fill"), "avg_att": c.get("att"), "parts": at.get("parts")}
    w = ex.get("wx") or {}
    if w:
        out["weather"] = {"note": (w.get("fx") or {}).get("note"), "flags": (w.get("fx") or {}).get("flags"),
                          "temp_c": (w.get("wx") or {}).get("temp"), "rain_mmh": (w.get("wx") or {}).get("rain"),
                          "wind_kmh": (w.get("wx") or {}).get("wind"), "source": (w.get("wx") or {}).get("source")}
    for side in ("home", "away"):
        c = prep[side]
        blk = {}
        try:
            blk["early_form"] = M.early_form(c["league"], c)
        except Exception:                               # noqa: BLE001
            blk["early_form"] = None
        try:
            import sc_squad as Q
            t = Q.transfers(c["league"], c["club"])
            blk["transfers"] = {"window": t.get("window"), "arrivals": t.get("arrivals", [])[:8], "departures": t.get("departures", [])[:8]}
        except Exception:                               # noqa: BLE001
            blk["transfers"] = None
        try:
            import sc_profiles as PR
            tp = PR.team(c["league"], c["espn_id"]) or {}
            blk["set_pieces"] = {k: tp.get(k) for k in ("corners_f", "corners_a", "sp_sh_f", "sp_g_f", "sp_g_a", "sp_conv_f",
                                                         "sp_conv_a", "dfk_sh", "dfk_g", "head_g", "hand_pen", "corner_takers",
                                                         "dfk_takers", "pen_takers", "rot", "rot_short", "first_sub", "subs_pm")} if tp else None
            xi, _b, _f = M.pick_xi(c)
            gk = next((p for p in xi if p["pos"] == "G"), None)
            blk["keeper"] = PR.keeper(c["league"], gk["name"]) if gk else None
        except Exception:                               # noqa: BLE001
            pass
        out[side] = blk
    return out


def run_sim(league, home, away, away_league=None, event=None, when=None, comp=None, knockout=False,
            sims=None, seed=None, card=True, first_leg=None, neutral=False, label=None, slug=None):
    prep = SM.prepare(league, home, away, when, comp, knockout, away_league, event, neutral=neutral,
                      first_leg=first_leg, label=label)
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from line_bookie import readiness_capture
    readiness_sources = readiness_capture("soccer", home, away, league, prep["away_league"], event=event)
    sims = int(sims or C.settings().get("sims") or 1000)
    mc = SM.monte_carlo(prep, sims, seed=seed, keep_runs=True)
    _runs = mc.pop("_runs", None)
    try:                                    # 2026-10-22: scorer odds by expected start/minutes
        import sc_scorer_wt as SW
        SW.adjust(mc, prep, slug)
    except Exception as _e:                 # noqa: BLE001 - never break a sim for it
        mc["scorer_weight"] = {"error": type(_e).__name__}
    # Sim-first: do not apply current market odds to predicted soccer distributions.
    when = prep["when"]
    pkt = {"kind": "soccer_sim", "sector": "soccer", "league": league, "away_league": prep["away_league"],
           "season": C.season_label(league, when), "date": when.strftime("%Y-%m-%d"), "kickoff_et": when.strftime("%Y-%m-%d %H:%M ET"),
           "event": event, "comp": comp, "knockout": prep["knockout"], "mashup": prep["mashup"],
           "comp_label": label, "first_leg": prep.get("first_leg"), "neutral": bool(neutral), "slug": slug,
           "home": home, "away": away, "home_name": prep["home"]["name"], "away_name": prep["away"]["name"],
           "home_abbr": prep["home"]["abbr"], "away_abbr": prep["away"]["abbr"],
           "home_id": prep["home"]["espn_id"], "away_id": prep["away"]["espn_id"],
           "context": {k: prep["ctx"].get(k) for k in ("tags", "line", "intensity", "derby", "rest", "travel_mi", "matchweek",
                                                        "stakes", "objectives", "dead_rubber")},
           "detail": _detail(prep),
           "lineups": {s: bool(prep["lineups"].get(s)) for s in ("home", "away")},
           "formations": {s: ((prep["lineups"].get(s) or {}).get("formation") or prep[s].get("formation")) for s in ("home", "away")},
           "data": {"home_synced": prep["home"].get("synced"), "away_synced": prep["away"].get("synced")},
           "readiness_sources": readiness_sources, "tunables": prep["tune"], "sims": sims, "sim": mc, "created": C.now_et().isoformat()}
    d = _pkt_dir(pkt)
    pkt["dir"] = str(d)
    if card:
        r = CARD.render_sim(pkt, mc)
        pkt["card"] = (r["paths"] or [None])[0]
        pkt["card_error"] = r["error"]
        if pkt["card"]:
            pkt["share_sim"] = SH.write(Path(pkt["card"]).parent, SH.caption_sim(pkt, mc), "share_sim.url")
    if _runs:                               # 2026-10-26 sidecar: per-run samples (combo_price / packet_extras read it)
        try:
            import json as _j
            gkey = str(event or f"{pkt.get('home_abbr')}-v-{pkt.get('away_abbr')}-{pkt.get('date')}")
            rp = d / f"runs_{C.stamp()}_{gkey}.json"
            if rp.exists():
                rp = d / f"runs_{C.stamp()}_{gkey}_{id(pkt)}.json"
            tmp = rp.with_suffix(rp.suffix + ".tmp")
            tmp.write_text(_j.dumps({"keys": ["g", "sh", "sot", "a"], "game_key": gkey,
                                    "row": "[hg, ag, ht_h, ht_a, first_scorer side|name|OG|None, {home:{name:[g,sh,sot,a]}, away:{...}}]",
                                    "runs": _runs}, separators=(",", ":")), encoding="utf-8")
            tmp.replace(rp)
            pkt["runs_path"] = str(rp)
            pkt["game_key"] = gkey
        except Exception as _e:             # noqa: BLE001
            pkt["runs_error"] = type(_e).__name__
    pkt["path"] = str(C.write_json(d / f"sim_{C.stamp()}.json", pkt))
    C.append_jsonl(C.LOGS / "sim_log.jsonl", {
        "ts": pkt["created"], "kind": "sim", "league": league, "event": event, "date": pkt["date"], "home": home, "away": away,
        "comp": comp, "comp_label": label, "slug": slug,
        "home_abbr": pkt["home_abbr"], "away_abbr": pkt["away_abbr"], "p_home": mc["home_win"], "p_draw": mc["draw"],
        "p_away": mc["away_win"], "xg_home": mc["mean"]["home_xg"], "xg_away": mc["mean"]["away_xg"],
        "g_home": mc["mean"]["home_goals"], "g_away": mc["mean"]["away_goals"], "shots_home": mc["mean"]["home_shots"],
        "shots_away": mc["mean"]["away_shots"], "packet": pkt["path"]})
    pkt["_prep"] = prep
    return pkt


def coach_match(pkt, matchup=None, seed=None, sims=None):
    prep = pkt.get("_prep") or SM.prepare(pkt["league"], pkt["home"], pkt["away"], C.to_et(pkt.get("kickoff_et")) or None,
                                          pkt.get("comp"), pkt.get("knockout"), pkt.get("away_league"), pkt.get("event"),
                                          neutral=bool(pkt.get("neutral")), first_leg=pkt.get("first_leg"), label=pkt.get("comp_label"))
    co = CO.coach_both(prep, pkt["sim"], matchup)
    sims = int(sims or C.settings().get("coach_sims") or 600)
    cmc = SM.monte_carlo(prep, sims, co["dials"], co["rules"], seed=seed,
                         audit_path=_pkt_dir(pkt) / f"realgame_decisions_{C.stamp()}.jsonl")
    # Coached distribution stays model/coach-derived before market lookup.
    match = cmc["featured_replay"]  # disclosed run 0 from same policy and distribution
    coaches = {"home": co["home"]["coach"], "away": co["away"]["coach"]}
    out = {"kind": "soccer_coached", "ok": True, "league": pkt["league"], "date": pkt["date"], "season": pkt["season"],
           "home_abbr": pkt["home_abbr"], "away_abbr": pkt["away_abbr"], "coaches": coaches,
           "sides": co["sides"], "matchup": co["matchup"],
           "coaching": {s: {"coach": co[s]["coach"], "spec": co[s]["spec"], "persona": co[s]["persona"], "ok": co[s]["ok"],
                            "levers": [CO.describe(x) for x in co[s]["levers"]], "rules": [CO.describe_rule(r) for r in co[s]["rules"]],
                            "why": co[s]["why"], "brief_tokens": co[s]["brief_tokens"], "notes": co[s]["notes"],
                            "fallback": co[s].get("fallback"), "brief": co[s]["brief"]} for s in ("home", "away")},
           "dials": co["dials"], "coached_sim": _trim_mc(cmc),
           "match": {"score": {"home": match["home"]["goals"], "away": match["away"]["goals"]}, "winner": match["winner"],
                     "et": match["et"], "pens": match["pens"], "events": match["events"],
                     "home": match["home"], "away": match["away"]},
           "created": C.now_et().isoformat()}
    from line_bookie import realgame_coach_scorecard
    out['engine'] = cmc['engine']; out['layer'] = 'COACHED_MC'
    out['featured_run'] = {'layer':'FEATURED_REPLAY','run_id':0,'seed_family':cmc['seed_family']}
    out['call_effects'] = SM.audit_calls(prep,cmc,co['dials'],co['rules'])
    out['decision_artifact'] = cmc.get('decision_artifact')
    out['mechanism_inventory'] = cmc.get('mechanism_inventory')
    out['coach_scorecard'] = realgame_coach_scorecard(out)
    r = CARD.render_coached(pkt, match, coaches)
    out["card"] = (r["paths"] or [None])[0]
    out["card_error"] = r["error"]
    if out["card"]:
        out["share"] = SH.write(Path(out["card"]).parent, SH.caption_coached(pkt, match, coaches))
    out["path"] = str(C.write_json(_pkt_dir(pkt) / f"coached_{C.stamp()}.json", out))
    C.append_jsonl(C.LOGS / "sim_log.jsonl", {
        "ts": out["created"], "kind": "coached", "league": pkt["league"], "event": pkt.get("event"), "date": pkt["date"],
        "comp": pkt.get("comp"), "comp_label": pkt.get("comp_label"), "slug": pkt.get("slug"),
        "home": pkt["home"], "away": pkt["away"], "home_abbr": pkt["home_abbr"], "away_abbr": pkt["away_abbr"],
        "p_home": cmc["home_win"], "p_draw": cmc["draw"], "p_away": cmc["away_win"],
        "xg_home": cmc["mean"]["home_xg"], "xg_away": cmc["mean"]["away_xg"], "g_home": cmc["mean"]["home_goals"],
        "g_away": cmc["mean"]["away_goals"], "grok_side": co["sides"]["grok_side"], "coaches": coaches,
        "levers": {s: out["coaching"][s]["levers"] for s in ("home", "away")}, "packet": out["path"]})
    return out


def _goal_tag(e):
    k = e.get("kind") or ("P" if e.get("pen") else None)
    return {"P": " (P)", "header": " (header)", "DFK": " (DFK)", "corner": " (from a corner)"}.get(k, "") + (" (OG)" if e.get("og") else "")


def _scorers_txt(match, side):
    return ", ".join(f"{e['player']} {e.get('disp', '')}{_goal_tag(e)}"
                     for e in match["events"] if e["t"] == "goal" and e["side"] == side) or "-"


def _base(pkt, stamp):
    return f"line_bookie - soccer_{pkt['home_abbr']}_v_{pkt['away_abbr']}_{stamp}"


def _consensus(pkt):
    try:
        import sc_consensus as CS
        return CS.get(pkt["league"], pkt["home_name"], pkt["away_name"], pkt.get("kickoff_et"))
    except Exception as e:                          # noqa: BLE001
        return {"error": type(e).__name__}


def send_to_agent(pkt, coached=None, market=True):
    """The agent game package (JSON). Odds are added here only."""
    box = agent_inbox()
    box.mkdir(parents=True, exist_ok=True)
    st = C.stamp()
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from line_bookie import prediction_lock as PL
    prediction = PL.persist_soccer(pkt, coached)
    mk = None
    if market:
        try:
            import sc_markets as K
            mk = K.odds(pkt["league"], pkt["home_name"], pkt["away_name"], C.to_et(pkt.get("kickoff_et", "").replace(" ET", "")), pkt.get("comp"))
        except Exception as e:                      # noqa: BLE001
            mk = {"error": f"{type(e).__name__}"}
    au = None
    try:
        import sc_autopsy as AU
        au = AU.latest_line(pkt["league"])
    except Exception:                               # noqa: BLE001
        pass
    sim = pkt["sim"]
    body = {"kind": "game_package", "sector": "soccer", "from": "line_bookie", "created": C.now_et().isoformat(),
            "league": pkt["league"], "comp": pkt.get("comp"), "comp_label": pkt.get("comp_label"),
            "first_leg": pkt.get("first_leg"), "event": pkt.get("event"), "date": pkt["date"],
            "kickoff_et": pkt.get("kickoff_et"), "home": pkt["home_name"], "away": pkt["away_name"],
            "home_abbr": pkt["home_abbr"], "away_abbr": pkt["away_abbr"],
            "expectation": {"sims": sim["sims"], "home_win": sim["home_win"], "draw": sim["draw"], "away_win": sim["away_win"],
                            "goals": {"home": sim["mean"]["home_goals"], "away": sim["mean"]["away_goals"]},
                            "xg": {"home": sim["mean"]["home_xg"], "away": sim["mean"]["away_xg"]},
                            "btts": sim["btts"], "over25": sim["over25"], "top_scores": sim["top_scores"],
                            **({"advance_home": sim.get("adv_home"), "advance_away": sim.get("adv_away")} if pkt.get("knockout") else {})},
            "context": pkt.get("context"), "detail": pkt.get("detail"), "box": _trim_mc(sim)["players"],
            "coached_match": None, "prediction_lock": prediction, "market": mk, "consensus": _consensus(pkt), "autopsy": au, "packet": pkt.get("path")}
    if coached and coached.get("ok"):
        m = coached["match"]
        body["coached_match"] = {"coaches": coached["coaches"], "sides": coached["sides"],
                                 "levers": {s: coached["coaching"][s]["levers"] for s in ("home", "away")},
                                 "rules": {s: coached["coaching"][s]["rules"] for s in ("home", "away")},
                                 "final": m["score"], "pens": m.get("pens"), "et": m.get("et"),
                                 "stats": {s: m[s]["stats"] for s in ("home", "away")},
                                 "scorers": {s: _scorers_txt(m, s) for s in ("home", "away")},
                                 "coached_sim": {k: coached["coached_sim"][k] for k in ("sims", "home_win", "draw", "away_win", "mean")},
                                 "card": coached.get("card"), "packet": coached.get("path")}
    if coached:
        body["realgame_audit"] = {k: coached.get(k) for k in ("engine","layer","featured_run","decision_artifact","mechanism_inventory","coach_scorecard","call_effects")}
    from line_bookie import coach_packet_status
    body.update(coach_packet_status(coached))
    body["readiness_sources"] = pkt.get("readiness_sources") or []
    body["bet_probability_layer"] = "raw_mc"
    from line_bookie import soccer_weather_evidence
    body["soccer_weather_evidence"] = soccer_weather_evidence()
    if body.get("coached_match"):
        body["coached_match"]["note"] = "ILLUSTRATION ONLY: final score; coached_sim is the separate MC distribution"
    from line_bookie import soccer_total_bias_context
    body["soccer_totals_context"] = soccer_total_bias_context()
    try:                                            # 2026-10-26: Kalshi odds next to every line (bookie_packet.py)
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from line_bookie import bookie_packet as BP
        body["box_home"], body["box_away"] = (body.get("box") or {}).get("home"), (body.get("box") or {}).get("away")
        body.pop("box", None)
        BP.attach(body, pkt["league"], pkt["home_name"], pkt["away_name"], ("box_home", "box_away"))
    except Exception as _e:                         # noqa: BLE001
        body["kalshi"] = {"error": str(_e)}
    try:                                            # 2026-10-30: coach-first + H2H + availability + confidence
        body = _coach_first(pkt, coached, body)
    except Exception as _e:                         # noqa: BLE001 - packet still goes out unchanged
        body["coach_first_error"] = type(_e).__name__
    from line_bookie import readiness_attach
    readiness_attach(body)
    p = box / (_base(pkt, st) + ".json")
    C.write_json(p, body)
    return str(p)


def _coach_first(pkt, coached, body):
    """Adds blocks and reorders only (never removes): coach_first + confidence on top, raw sim (expectation) below."""
    import sc_confidence as CF
    prep = pkt.get("_prep") or {}
    conf = CF.score(pkt, coached, prep)
    cf = {"order": "sim ran first -> both soccer coaches game-planned against it (config\\soccer_coach_instructions.md) -> coached sim. Read coach first; raw sim below.",
          "confidence": conf}
    if coached and coached.get("ok"):
        cs = coached["coached_sim"]
        cf.update({"coaches": coached["coaches"],
                   "plans": {s: {"levers": coached["coaching"][s]["levers"], "rules": coached["coaching"][s]["rules"],
                                 "why": coached["coaching"][s]["why"]} for s in ("home", "away")},
                   "coached": {"home_win": cs["home_win"], "draw": cs["draw"], "away_win": cs["away_win"],
                               "goals": {"home": cs["mean"]["home_goals"], "away": cs["mean"]["away_goals"]}},
                   "vs_sim": {"home_win": round(cs["home_win"] - pkt["sim"]["home_win"], 3),
                              "away_win": round(cs["away_win"] - pkt["sim"]["away_win"], 3),
                              "goals": round(cs["mean"]["home_goals"] + cs["mean"]["away_goals"]
                                             - pkt["sim"]["mean"]["home_goals"] - pkt["sim"]["mean"]["away_goals"], 2)}})
    else:
        cf["coaches"] = None
    extra = {"coach_first": cf, "confidence": conf,
             "h2h": (prep.get("ctx") or {}).get("h2h")}
    try:
        import sc_availability as AV
        extra["availability"] = {s: AV.summary(prep[s]) for s in ("home", "away")}
    except Exception as _e:                         # noqa: BLE001
        extra["availability"] = {"error": type(_e).__name__}
    head = ("kind", "sector", "from", "created", "league", "comp", "comp_label", "first_leg", "event", "date", "kickoff_et",
            "home", "away", "home_abbr", "away_abbr")
    out = {k: body[k] for k in head if k in body}
    out.update(extra)
    if "coached_match" in body:
        out["coached_match"] = body["coached_match"]
    for k, v in body.items():
        if k not in out:
            out[k] = v
    return out


def send_to_owner(pkt, coached=None):
    box = owner_inbox()
    box.mkdir(parents=True, exist_ok=True)
    st = C.stamp()
    base = _base(pkt, st)
    pngs = [x for x in [(coached or {}).get("card"), pkt.get("card")] if x and Path(x).exists()]
    copied = []
    if pngs:
        cdir = box / (base + "_cards")
        cdir.mkdir(exist_ok=True)
        for p in pngs:
            dst = cdir / Path(p).name
            shutil.copy2(p, dst)
            copied.append(dst.name)
    sim = pkt["sim"]; m = sim["mean"]
    ha, aa = pkt["home_abbr"], pkt["away_abbr"]
    L = [f"# Line Bookie soccer: {pkt['home_name']} vs {pkt['away_name']}  {pkt['date']}", "",
         f"- Sim ({sim['sims']} sims): {ha} win {sim['home_win']:.0%} / draw {sim['draw']:.0%} / {aa} win {sim['away_win']:.0%}; "
         f"xG {ha} {m['home_xg']:.2f} - {aa} {m['away_xg']:.2f}; mean goals {m['home_goals']:.1f}-{m['away_goals']:.1f}.",
         "- Likely scorelines: " + ", ".join(f"{sc} {p:.0%}" for sc, p in sim["top_scores"][:5])
         + f"; BTTS {sim['btts']:.0%}, over 2.5 {sim['over25']:.0%}."]
    if pkt.get("knockout"):
        L.append(f"- To advance: {ha} {sim.get('adv_home', 0):.0%} / {aa} {sim.get('adv_away', 0):.0%} "
                 f"(extra time {sim.get('extra_time', 0):.0%}, pens {sim.get('penalties', 0):.0%}).")
    tags = (pkt.get("context") or {}).get("tags") or []
    if tags:
        L.append(f"- Context: {'; '.join(tags)}")
    cs = _consensus(pkt)
    if cs.get("consensus"):
        L.append("- Outside opinions: " + "; ".join(f"{c.get('source')}: {c.get('pick') or c.get('score')}" for c in cs["consensus"]))
    else:
        L.append("- Outside opinions: none (Forebet, Flashscore, Scores24 not usable; see packet)")
    if coached and coached.get("ok"):
        mt = coached["match"]
        extra = f" (pens {mt['pens']['home']}-{mt['pens']['away']})" if mt.get("pens") else (" (AET)" if mt.get("et") else "")
        cz = coached["coaching"]
        L.append(f"- Illustration-only coached match: FT {ha} {mt['score']['home']} - {aa} {mt['score']['away']}{extra}. "
                 f"{cz['home']['coach']} coached {ha}, {cz['away']['coach']} coached {aa} (coin flip).")
        L.append(f"- Scorers: {ha} {_scorers_txt(mt, 'home')} | {aa} {_scorers_txt(mt, 'away')}")
        L.append(f"- Levers: {ha} {', '.join(cz['home']['levers'])} | {aa} {', '.join(cz['away']['levers'])}")
    try:
        import sc_autopsy as AU
        au = AU.latest_line(pkt["league"])
        if au:
            L.append(f"- {au}")
    except Exception:                               # noqa: BLE001
        pass
    try:
        import sc_updater as UP
        ra = UP.rules_alert()
        if ra:
            L.append(f"- Rules alert: {ra.get('headline')}")
    except Exception:                               # noqa: BLE001
        pass
    L += ["", f"Cards ({len(copied)}): " + (f"folder '{base}_cards'" if copied else "none"), *[f"- {c}" for c in copied],
          "", f"Packet: {pkt.get('dir')}"]
    md = box / (base + ".md")
    tmp = md.with_suffix(".tmp")
    from line_bookie import readiness_card, readiness_text, coach_packet_status
    owner_packet = dict(pkt, sector="soccer", bet_probability_layer="raw_mc")
    owner_packet.update(coach_packet_status(coached))
    owner_packet["coached_match"] = coached or {}
    L.insert(0, readiness_text(readiness_card(owner_packet)) + "\n")
    tmp.write_text("\n".join(L) + "\n", encoding="utf-8")
    os.replace(tmp, md)
    return str(md)
