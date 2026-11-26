#!/usr/bin/env python3
r"""
gameflow.py - ONE game, end to end, for the line_bookie menu and CLI (2026-10-17).

  pick (schedule or manual) -> run_sim() -> packet + box card saved -> show
  -> "Hand this sim to the coaches?"  no: done (sim only)  yes: coach_game() -> coached box
  -> optional send_to_agent(): The agent package into the inbox (generalised coachpack).

Coaching (config coach_brief): single is the default since 2026-11-12 - one pregame plan per coach,
then ONE clocked realgame with a live model call at every timeout (coach_brief.timeout_revision).
compact and legacy are kept only as rollback paths. Seats come from providers.coach_matchup();
the per-game seeded coin flip picks which side each seat coaches (config coach.sides = coin_flip |
fixed | alternate), and basketball\logs\coach_sides.jsonl gets one line per coached game (sides,
specs, seed, result) so side bias can be checked over time.

2026-11-13 review fixes: sim + coach builds hold roster_adjust.BUILD_LOCK (the RA.GAME_DATE /
RA.PRESEASON_GAME module globals can no longer be mixed by a menu run during a scheduled run);
single-mode coaching has a per-game wall-clock deadline (coach_matchup.game_deadline_seconds,
default 360 s; pregame calls capped by pregame_call_seconds, default 60 s); past it no live call
is made, the current plan is kept and the coached box is marked UNRELIABLE. Sim and coached-game
durations go to logs\sim_run_times.jsonl (LB_SIM_TIMELOG). A failed pregame coach is labeled
COACH FAILED - RAW SIM MINUTES (status 'degraded'); it blocks only when the raw MC is missing.

Test hooks (env): BB_PACKETS (packet dir), BB_COACH_SIDES (sides log), BB_NO_CLOSING=1
(never append closing_lines.jsonl), KALSHI_INBOX (The agent inbox dir).
"""
import hashlib
import json
import os
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import jengine as sim
import jgame as J
import roster_adjust as RA
import teamabbr as TA
import updater as UP

BASE = HERE.parent
PACKETS = Path(os.environ.get("BB_PACKETS") or (BASE / "packets" / "games"))
SIDES_LOG = Path(os.environ.get("BB_COACH_SIDES") or (BASE / "logs" / "coach_sides.jsonl"))
ET = timezone(timedelta(hours=-4))
try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/New_York")
except Exception:                                   # noqa: BLE001
    pass


class CoachCallFailed(RuntimeError):
    def __init__(self, side, meta):
        self.side, self.meta = side, meta
        super().__init__(meta.get("error") or "coach call failed")


import threading as _threading
if not hasattr(RA, "BUILD_LOCK"):                   # shared with shadow.py (same module globals)
    RA.BUILD_LOCK = _threading.RLock()
BUILD_LOCK = RA.BUILD_LOCK
GAME_DEADLINE_S_DEFAULT = 360.0      # 4 same-tip games x (6 min coaching + sim) fit the T-90..T-60 window
PREGAME_CALL_S_DEFAULT = 60.0        # was brain2.TIMEOUT (240 s) per pregame attempt
DEADLINE_MSG = "coach deadline reached: current plan kept, no live call"
COACH_FALLBACK_LABEL = "COACH FAILED - RAW SIM MINUTES"


def _warn(where, ex=None):
    """Logged handling for a broad except on a sim / coach / decision path. Never raises, never changes behavior."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from line_bookie import lb_warn
        lb_warn(f"gameflow {where}", ex)
    except Exception:                               # noqa: BLE001
        try:
            sys.stderr.write(f"gameflow warn {where}: {type(ex).__name__ if ex else ''}: {ex}\n")
        except Exception:                           # noqa: BLE001
            pass


def _timelog(row):
    """Append one timing row to logs\\sim_run_times.jsonl (LB_SIM_TIMELOG overrides; tests sink it). Never raises."""
    try:
        p = Path(os.environ.get("LB_SIM_TIMELOG") or (BASE.parent / "logs" / "sim_run_times.jsonl"))
        p.parent.mkdir(parents=True, exist_ok=True)
        row = dict(row, run_ts_et=datetime.now(ET).isoformat(timespec="seconds"), sport="nba", source="gameflow")
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, default=str) + "\n")
    except Exception as ex:                         # noqa: BLE001
        _warn("timelog", ex)


def _coach_coaching_status(out):
    """'ok' | 'degraded' (pregame failure / hard_fail / deadline) | 'failed' (no game). ok stays True when the game
    was played so existing callers keep working; readiness decides whether it blocks (only if raw MC is missing)."""
    reasons = []
    if out.get("coach_failures"):
        reasons.append("pregame_coach_failures")
    if out.get("hard_fail"):
        reasons.append("pregame_hard_fail")
    if out.get("deadline_reached"):
        reasons.append("coach_deadline_reached")
    if len(out.get("timeout_coach_failures") or []) >= 2:
        reasons.append("timeout_coach_failures>=2")
    if not out.get("ok"):
        return "failed", reasons or ["coach_step_failed"]
    return ("degraded" if reasons else "ok"), reasons


# ── teams / schedule ────────────────────────────────────────────────────────────────────

def _ir_on():
    """In-game injury risk: env BB_INJURY_RISK=0/1 overrides; else config.json injury_risk.in_game (default on)."""
    v = os.environ.get("BB_INJURY_RISK")
    if v is not None:
        return v != "0"
    try:
        import json as _j
        from pathlib import Path as _P
        c = _j.loads((_P(__file__).resolve().parent.parent / "config.json").read_text(encoding="utf-8"))
        return bool((c.get("injury_risk") or {}).get("in_game", True))
    except Exception as e:                              # noqa: BLE001
        _warn("injury_risk config read (default on)", e)
        return True

def teams():
    """[(folder, abbr, display_name)] for the 30 teams, by display name."""
    cfg = sim.load_teams_config()
    return sorted(((f, m.get("abbrev"), m.get("display_name") or f) for f, m in cfg.items()),
                  key=lambda t: t[2])


def resolve_team(s):
    """folder from a folder name, abbreviation (any variant) or part of the display name."""
    s = str(s or "").strip()
    if not s:
        return None
    cfg = sim.load_teams_config()
    if s.lower() in cfg:
        return s.lower()
    for f, m in cfg.items():
        if TA.same(s, m.get("abbrev") or ""):
            return f
    hits = [f for f, m in cfg.items() if s.lower() in (m.get("display_name") or "").lower()]
    return hits[0] if len(hits) == 1 else None


def games_on(day, season_type=None):
    """Scheduled games whose ET date is `day` (date or 'YYYY-MM-DD')."""
    day = str(day)[:10]
    return [g for g in UP.all_games(season_type) if g["tip"] and g["tip"].astimezone(ET).date().isoformat() == day]


def upcoming(days=7, limit=60):
    now = datetime.now(timezone.utc)
    out = [g for g in UP.all_games() if g["tip"] and not g["completed"] and g["tip"] > now - timedelta(hours=3)
           and g["tip"] < now + timedelta(days=days)]
    return out[:limit]


def team_games(folder, limit=12):
    now = datetime.now(timezone.utc)
    return [g for g in UP.all_games() if folder in (g["home"], g["away"]) and g["tip"]
            and g["tip"] > now - timedelta(hours=3)][:limit]


def label(g):
    cfg = sim.load_teams_config()
    t = g["tip"].astimezone(ET).strftime("%a %b %d %I:%M %p ET") if g.get("tip") else "manual"
    return f"{cfg[g['away']]['abbrev']} @ {cfg[g['home']]['abbrev']}  {t}  {g.get('season_type') or ''}".strip()


def random_matchup(seed=None):
    rng = random.Random(seed)
    a, b = rng.sample(list(sim.load_teams_config()), 2)
    return {"event_id": None, "home": a, "away": b, "tip": None, "season_type": "manual", "manual": True}


# ── sim ─────────────────────────────────────────────────────────────────────────────────
def _names(rows):
    return [r.get("name") if isinstance(r, dict) else str(r) for r in rows or [] if r]


def _dist(b):
    return {k: b.get(k) for k in ("mean", "std", "p5", "p25", "p50", "p75", "p95") if k in b}


def _box(rows):
    return [{k: r.get(k) for k in ("name", "min", "pts", "reb", "ast", "stl", "blk", "tov", "fgm", "fga",
                                   "tpm", "tpa", "ftm", "fta", "oreb", "dreb", "fl", "pm")} for r in rows or []]


def _context(narr, r=None):
    """Narrative context for the packet / coach brief / the agent (item 2: context-only fields)."""
    if not isinstance(narr, dict):
        return None
    c = dict(narr.get("context") or {})
    c["intensity"] = {"home": narr.get("intensity_home"), "away": narr.get("intensity_away"),
                      "reasons": narr.get("intensity_reasons") or []}
    if r is not None:
        c["applied"] = {"intensity_home": r.get("intensity_home"), "intensity_away": r.get("intensity_away"),
                        "home_pts_bonus": r.get("home_pts_bonus")}
    return c


def _fat(f, side):
    try:
        import fatigue as FAT
        return FAT.brief((f or {}).get(side)) or None
    except Exception as e:                          # noqa: BLE001
        _warn("fatigue brief", e)
        return None


def _sliders(mr):
    """Packet view of player_sliders (only players with a non-1.0 slider)."""
    ps = (mr or {}).get("sliders") or {}
    if not ps:
        return None
    return {"team_eff_mult": ps.get("team_eff_mult"), "back_to_back": ps.get("back_to_back"),
            "injury_minutes_haircuts": ps.get("injury_minutes_haircuts") or [],
            "players": [{"name": c["name"], "sliders": {k: v for k, v in c["sliders"].items() if v != 1.0},
                         "why": [f"{x['factor']}: {x['why']}" for x in c["factors"]]} for c in ps.get("active") or []]}


def _apply_injury_mode(pb, mode):
    """live: feed + overrides (loader default). none: everyone available except override outs.
    manual: ONLY overrides.json decides who is out (feed ignored)."""
    if mode == "live":
        return pb
    keep_out = [s for s in pb.get("sat_out") or [] if str(s.get("reason", "")).startswith("override")]
    out_names = {s["name"] for s in keep_out}
    pb = dict(pb)
    pb["players"] = [p for p in pb.get("full_players") or pb["players"] if p["name"] not in out_names]
    pb["sat_out"] = keep_out if mode in ("none", "manual") else []
    pb["dtd_kept"] = []
    pb["injury_mode"] = mode
    return pb


_STYPE = {}


def season_type_of(event_id):
    """'Preseason' / 'Regular Season' / ... for a scheduled event id, or None."""
    if not event_id:
        return None
    if event_id not in _STYPE:
        try:
            for g in UP.all_games():
                _STYPE[g["event_id"]] = g.get("season_type")
        except Exception as e:                      # noqa: BLE001
            _warn("season_type lookup (preseason flag unknown)", e)
        _STYPE.setdefault(event_id, None)
    return _STYPE.get(event_id)


def run_sim(home, away, **kw):
    """Monte Carlo for one game -> packet dict (see _run_sim). Holds BUILD_LOCK so a menu sim and a scheduled
    sim/coach build never interleave the roster_adjust globals; logs the sim duration."""
    with BUILD_LOCK:
        t0 = datetime.now().timestamp()
        ok = False
        try:
            pkt = _run_sim(home, away, **kw)
            ok = True
            return pkt
        finally:
            _timelog({"row_kind": "nba_sim_timing", "matchup": f"{away}@{home}", "event_id": kw.get("event_id"),
                      "sims": kw.get("sims", 1000), "sim_seconds": round(datetime.now().timestamp() - t0, 1), "ok": ok})


def _run_sim(home, away, *, sims=1000, mode="regular", rotation=None, injuries="live", neutral=False,
             game_date=None, event_id=None, tip=None, seed=0, log_closing=None, cards=True, quiet=True):
    """Monte Carlo for one game -> packet dict saved to PACKETS/<stamp>_<away>_at_<home>/.
    Never appends closing_lines.jsonl unless log_closing is True (and BB_NO_CLOSING unset)."""
    cfg = sim.load_teams_config()
    playoff, cup = mode == "playoff", mode == "cup"
    gdate = (game_date or (tip.astimezone(ET).date().isoformat() if tip else datetime.now(ET).date().isoformat()))
    RA.GAME_DATE = gdate                            # pre-tip lineups (pretip.json) apply to this game only
    RA.PRESEASON_GAME = season_type_of(event_id) == "Preseason"
    try:                                            # team selector: cards/odds only for followed teams
        if not UP.is_followed(home, away):
            cards = False
    except Exception as e:                          # noqa: BLE001
        _warn("followed-team check", e)
    if rotation is None and RA.PRESEASON_GAME:
        rotation = getattr(J, "PRESEASON_ROTATION", 13)   # preseason nights go 14 deep (66 real boxes)
    hpb = _apply_injury_mode(J.load_playbook(home), injuries)
    apb = _apply_injury_mode(J.load_playbook(away), injuries)
    for pb, nm in ((hpb, home), (apb, away)):
        if not pb["players"]:
            raise RuntimeError(f"no playable players for {nm}")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from line_bookie import readiness_capture
    readiness_sources = readiness_capture('nba', home, away, event=event_id, day=gdate)
    lg = J.league_context(list(cfg))
    try:
        import narrative
        narr = narrative.build_packet(home, away, gdate)
    except Exception as ex:                         # noqa: BLE001
        _warn("run_sim narrative (intensity off)", ex)
        narr = None
    if _ir_on() and injuries == "live":
        # injury risk (2026-10-18): status chance-to-play mixture + in-game exit scenarios
        import injury_risk as IR
        r = IR.simulate_with_risk(hpb, apb, lg, sims=int(sims), seed=seed, playoff=playoff, cup=cup, rotation=rotation,
                                  neutral=neutral, intensity=narr, game_date=gdate, apply_coaches=False)
    else:
        r = J.simulate_game(hpb, apb, lg, sims=int(sims), seed=seed, playoff=playoff, cup=cup, rotation=rotation,
                            neutral=neutral, intensity=narr, game_date=gdate, apply_coaches=False)
    if r.get("error"):
        raise RuntimeError(r["error"])
    # Private sim-first policy: do not anchor predictions to current market odds.
    # Retain raw simulation output; market matching happens after immutable prediction lock.
    fresh = UP.freshness_block(home, away, tip)
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from line_bookie import forecast_provenance as FP
        fresh = FP.annotate_freshness(fresh)
    except Exception as ex:                         # noqa: BLE001
        _warn("run_sim freshness provenance", ex)
    card = None
    try:
        import lineup_rest as LR
        card = LR.scorecard(home, away, r)
        do_log = log_closing if log_closing is not None else bool(event_id)
        if do_log and os.environ.get("BB_NO_CLOSING", "") in ("", "0") and not neutral and injuries == "live":
            LR.append_closing_line(home, away, gdate, r, card)
    except Exception as ex:                         # noqa: BLE001
        _warn("run_sim lineup_rest scorecard / closing line", ex)
    ha, aa = cfg[home]["abbrev"], cfg[away]["abbrev"]
    stamp = datetime.now(ET).strftime("%Y%m%d_%H%M%S")
    pkt = {
        "what": f"{sims} uncoached possession sims. Expectation, not a played game.",
        "made_at": datetime.now(ET).isoformat(timespec="seconds"),
        "event_id": event_id, "date": gdate, "tip": tip.isoformat() if tip else None,
        "home": home, "away": away, "home_abbr": ha, "away_abbr": aa,
        "home_name": cfg[home].get("display_name"), "away_name": cfg[away].get("display_name"),
        "options": {"sims": sims, "mode": mode, "rotation": rotation, "injuries": injuries,
                    "neutral": neutral, "seed": seed, "manual_matchup": event_id is None},
        "sims": r.get("sims"), "possessions_per_team": r.get("n_poss"),
        "win_prob_home": r.get("win_prob_home"),
        "home_score": _dist(r["home"]), "away_score": _dist(r["away"]),
        "margin_home_minus_away": _dist(r["margin"]), "total": _dist(r["total"]),
        "score_pairs": r.get("score_pairs"), "player_runs": r.get("player_runs"),          # 2026-10-26 combos: same-run joint legs
        "spread_home": None if r["margin"].get("mean") is None else round(-float(r["margin"]["mean"]), 1),
        "injuries_out": {"home": hpb.get("sat_out") or [], "away": apb.get("sat_out") or []},
        "day_to_day_still_playing": {"home": hpb.get("dtd_kept") or [], "away": apb.get("dtd_kept") or []},
        "injury_risk": r.get("injury_risk"),
        "crunch": r.get("crunch"),                     # end-game behaviour per sim (crunch.py)
        "rest": {"home": (r.get("minutes_home") or {}).get("rest"), "away": (r.get("minutes_away") or {}).get("rest")},
        "overrides": {"home": hpb.get("overrides"), "away": apb.get("overrides")},
        "role_changes": {"home": hpb.get("role_changes") or [], "away": apb.get("role_changes") or []},
        "fatigue": {s: _fat(r.get("fatigue"), s) for s in ("home", "away")},
        "player_sliders": {s: _sliders(r.get("minutes_" + s)) for s in ("home", "away")},   # 2026-10-30 per-player tune
        "style": (r.get("style") or {}).get("notes") or [],
        "box_home": _box(r.get("lines_home")), "box_away": _box(r.get("lines_away")),
        "quarters_mean": r.get("quarters_mean"), "ot_mean": r.get("ot_mean"),
        "context": _context(narr, r),
        "line_card": _line_card(card),
        "market_prior": r.get("market_prior"),
        "readiness_sources": readiness_sources,
        "model_settings_warnings": dict(getattr(J, "MODEL_WARNINGS", {}) or {}) or None,   # defaults in use if set
        "data_freshness": fresh,
        "stale": not fresh.get("ok", True),
    }
    d = PACKETS / f"{stamp}_{aa}_at_{ha}"
    d.mkdir(parents=True, exist_ok=True)
    pkt["dir"] = str(d)
    (d / "sim.json").write_text(json.dumps(pkt, indent=1, default=str), encoding="utf-8")
    if cards:
        pkt["card"] = _card(pkt, _card_dest(pkt, "raw_sim"), kind="raw_sim")
        try:
            import box_cards as BC
            if pkt.get("score_pairs") and pkt.get("player_runs"):
                pkt["card_raw_run"] = BC.render_from_packet(pkt, kind="raw_sim_run", run=0)
        except Exception as e:                      # noqa: BLE001
            _warn("raw run card", e)
        try:
            import share
            if str(pkt["card"]).lower().endswith(".png"):
                pkt["share_url"] = share.write_share_sim(d, pkt)
        except Exception as e:                      # noqa: BLE001
            pkt["share_error"] = f"{type(e).__name__}: {e}"
        (d / "sim.json").write_text(json.dumps(pkt, indent=1, default=str), encoding="utf-8")
    return pkt


def _line_card(card):
    """Packet fix (2026-10-17): with no matching line, source_file named the playoff odds file as the
    source of a regular-season game. Now source_file is set only when a line came from it."""
    if not isinstance(card, dict):
        return card
    c = dict(card)
    if c.get("line") is None and c.get("source_file"):
        c["searched_file"] = c.pop("source_file")
        c["source_file"] = None
        c["note"] = f"no market line for this game (searched {c['searched_file']} only; nothing fetched)"
    return c


def _card_dest(pkt, kind):
    """2026-11-12 owner: cards live in logs\\cards\\<YYYYMMDD>\\<AWAY>_at_<HOME>\\<kind>_<HHMMSS>.png (not the game folder)."""
    try:
        import card_store as CS
        return CS.card_path(pkt["away_abbr"], pkt["home_abbr"], kind, pkt.get("date"))
    except Exception:                               # noqa: BLE001
        return Path(pkt["dir"]) / f"{kind}_{datetime.now(ET).strftime('%H%M%S')}.png"


def coach_model_line(coached):
    """Per team: coach label, provider spec and model actually called, e.g. 'WAS (home) Grok xai:grok / grok-4.7'."""
    bits = []
    for side in ("away", "home"):
        co = (coached.get("coaches") or {}).get(side) or {}
        models = [c.get("model") for c in (co.get("calls") or []) if c.get("model")]
        lab = (coached.get("coach_labels") or {}).get(side) or co.get("persona") or "?"
        team = co.get("team") or side.upper()
        spec = co.get("spec") or coached.get("provider") or "unknown provider"
        bits.append(f"{team} ({side}) {lab}: {spec} / {models[-1] if models else 'no model call recorded'}"
                    + ("" if co.get("ok", True) else " FAILED"))
    return "COACHES  " + "  |  ".join(bits)


def timeline_lines(coached):
    """Card/packet coaching log: pregame plan per coach, every timeout revision, timeouts left + reserve rule, failures."""
    ci = coached.get("coach_identity") or {}
    L = []
    for s in ("away", "home"):
        p = (coached.get("pregame_plans") or {}).get(s) or {}
        L.append(f"PREGAME {ci.get(s, {}).get('team', s.upper())} ({ci.get(s, {}).get('label')}): " + ", ".join(p.get("levers") or [])
                 + (" | rules: " + "; ".join(p.get("timeout_rules") or []) if p.get("timeout_rules") else "")
                 + (f" | FAILED: {p.get('failure')}" if p.get("failure") else ""))
    import coach_brief as CB
    def short(plan):
        if not plan:
            return "-"
        return ", ".join(CB.describe(l) for l in plan.get("levers") or []) + \
            ("; rot " + ",".join(f"{r['player'].split()[-1]} {r['delta']:+d}" for r in plan.get("rotation") or []) if plan.get("rotation") else "") + \
            (f"; fouls {plan.get('foul_trouble')}" if plan.get("foul_trouble") and plan.get("foul_trouble") != "sit" else "")
    for t in coached.get("timeout_calls") or []:
        team = ci.get(t["side"], {}).get("team", t["side"])
        sc = t.get("score") or {}
        head = f"TO{t['n']} Q{t['quarter']} {t['clock']} {ci.get('away', {}).get('team', 'AWAY')} {sc.get('away')}-{sc.get('home')} {ci.get('home', {}).get('team', 'HOME')} | {team} {t.get('coach')} ({t.get('model')}) {t.get('latency_s')}s, {t.get('timeouts_left')} left"
        if t.get("ok"):
            L.append(head + f" | {short(t.get('old_plan'))} -> {short(t.get('new_plan'))}")
        else:
            L.append(head + f" | COACH_FAILURE ({str(t.get('coach_failure'))[:60]}), plan kept")
    tl = coached.get("timeouts_left") or {}
    L.append(f"Timeouts left at the final horn: {ci.get('away', {}).get('team', 'AWAY')} {tl.get('away')}, {ci.get('home', {}).get('team', 'HOME')} {tl.get('home')}. Rule: {coached.get('reserve_rule')}.")
    for f in coached.get("timeout_coach_failures") or []:
        pass
    return L


def _box_unreliable(coached):
    """Card label rule (same facts as line_bookie.coach_failure_state): pregame failure / hard_fail / deadline."""
    return bool(coached.get("coach_failures") or coached.get("hard_fail") or coached.get("deadline_reached")
                or any(isinstance(v, dict) and v.get("ok") is False for v in (coached.get("coaches") or {}).values()))


def _single_game_fields(pkt, coached, c):
    ci = coached["coach_identity"]
    a, h = int(coached["away_score"]), int(coached["home_score"])
    calls = coached.get("timeout_calls") or []
    w = pkt["home_abbr"] if h > a else pkt["away_abbr"]
    c.update(coach_tags={s: f"{str(ci[s]['label']).upper()}  -  {s.upper()} COACH  -  {ci[s]['model']}" for s in ("away", "home")},
             side_tags={s: f"ONE COACHED GAME  |  coached by {ci[s]['label']} ({ci[s]['model']})" for s in ("away", "home")},
             coach_line=ci["away"]["line"] + "   |   " + ci["home"]["line"],
             chips=(("WINNER", w), ("MARGIN", f"{w} +{abs(h - a)}"), ("TOTAL", str(a + h)),
                    ("TIMEOUT CALLS", f"{sum(1 for t in calls if t.get('ok'))}/{len(calls)} ok")),
             center_sub="one real coached game, live timeout revisions",
             box_tag="ONE COACHED GAME" + (f"  |  {COACH_FALLBACK_LABEL}  |  UNRELIABLE" if _box_unreliable(coached) else ""),
             timeline=timeline_lines(coached), timeline_title="COACHING LOG (pregame plans, every timeout call, reserve rule)",
             footer_right=f"{pkt['away_abbr']} {a}  -  {pkt['home_abbr']} {h}",
             footer="Headline, line score and player box are ONE real coached game (integer final). Probabilities come from the raw 1000-sim MC, never this game.")
    if _box_unreliable(coached):
        c["footer"] = f"{COACH_FALLBACK_LABEL}: coached box UNRELIABLE, use the raw sim minutes. " + c["footer"]
    c.pop("avg_line", None)
    ex = (coached.get("extras") or {}).get("coached_dials_mc")
    if ex:
        c["avg_line"] = f"optional extra (no live calls): avg of {ex['sims']} coached-dials runs {pkt['away_abbr']} {ex['away']['mean']:.1f} - {pkt['home_abbr']} {ex['home']['mean']:.1f}"


def _card(pkt, path, coached=None, kind=None):
    """Render via the built-in box_cards pipeline (logs\\cards + cards.jsonl)."""
    try:
        import box_cards as BC
        return BC.render_from_packet(pkt, path, coached=coached, kind=kind)
    except Exception as e:                          # noqa: BLE001
        return f"card failed: {type(e).__name__}: {e}"


def _season_of(date):
    try:
        import narrative
        return narrative._season_label(date)
    except Exception:                               # noqa: BLE001
        y = int(str(date)[:4]); m = int(str(date)[5:7])
        y = y if m >= 8 else y - 1
        return f"{y}-{str(y + 1)[-2:]}"


def _opening_night(season):
    """League opening night (Eastern date of the first regular-season game of that season), or None."""
    try:
        days = sorted(g["tip"].astimezone(ET).strftime("%Y-%m-%d") for g in UP.all_games("Regular Season")
                      if g.get("tip") and _season_of(g["tip"].astimezone(ET).strftime("%Y-%m-%d")) == season)
        return days[0] if days else None
    except Exception:                               # noqa: BLE001
        return None


def _share_card(pkt, out):
    """Coached-game PNG card(s). Never raises; returns {"paths", "dir", "error", ...}."""
    try:
        import coached_card as CC
        season = _season_of(pkt["date"])
        res = CC.render_coached(pkt, out, season, _opening_night(season))
        try:
            import share
            if res.get("paths"):
                res["share_url"] = share.write_share(res["dir"], pkt, out, res.get("event"))
        except Exception as e:                      # noqa: BLE001
            res["share_error"] = f"{type(e).__name__}: {e}"
        return res
    except Exception as e:                          # noqa: BLE001
        return {"paths": [], "dir": None, "error": f"{type(e).__name__}: {e}"}


def _ctx_tags(pkt):
    c = pkt.get("context") or {}
    t = []
    if c.get("home_opener"):
        t.append("HOME OPENER")
    if c.get("ring_night"):
        t.append("RING NIGHT")
    if c.get("national_tv"):
        t.append(str(c["national_tv"]).upper())
    return t


def _rest_line(pkt):
    bits = []
    for side in ("away", "home"):
        r = (pkt.get("rest") or {}).get(side) or {}
        if isinstance(r, dict) and (r.get("b2b") or r.get("back_to_back")):
            bits.append(f"{pkt[side + '_abbr']} on a back-to-back")
    return "; ".join(bits) or "Rest checked. No back-to-back flagged."


# ── coaches ─────────────────────────────────────────────────────────────────────────────
def assign_sides(pkt, how=None, seed=None):
    """Which side Grok coaches. coin_flip: seeded by event/date/teams, recorded. fixed: Grok home.
    alternate: flips every coached game (count in coach_sides.jsonl)."""
    how = how or UP.load_config()["coach"].get("sides", "coin_flip")
    key = f"{pkt.get('event_id') or ''}|{pkt['date']}|{pkt['home']}|{pkt['away']}|{seed if seed is not None else ''}"
    s = int(hashlib.sha256(key.encode()).hexdigest()[:8], 16)
    if how == "fixed":
        grok_home = True
    elif how == "alternate":
        n = sum(1 for _ in SIDES_LOG.open(encoding="utf-8")) if SIDES_LOG.exists() else 0
        grok_home = n % 2 == 0
    else:
        how, grok_home = "coin_flip", random.Random(s).random() < 0.5
    return {"how": how, "seed": s, "grok_side": "home" if grok_home else "away",
            "grok": pkt["home_abbr"] if grok_home else pkt["away_abbr"],
            "gork": pkt["away_abbr"] if grok_home else pkt["home_abbr"]}


def coach_specs(sides, provider):
    """provider 'heuristic' (offline, no API) or 'live'. live: config coach.matchup (providers.py:
    gork = Grok vs Gork default, grok_claude, grok_openai, claude_claude, openai_openai); a matchup
    without its key, or the legacy brief (xAI-only timeout calls), falls back to Grok vs Gork."""
    if provider != "live":
        return "heuristic", "heuristic"
    c = UP.load_config()["coach"]
    g, k = c.get("grok_spec", "xai:grok"), c.get("gork_spec", "xai:gork")
    mid = c.get("matchup") or "gork"
    if mid == "open" and coach_mode() == "compact":   # 2026-11-13: per-seat registry picks (bb_menu Coach matchup)
        try:
            import providers as PV
            cm = PV.coach_matchup(sides)
            sides["matchup"] = "open"
            sides["seats"] = {s_: {f: cm[s_].get(f) for f in ("provider", "model", "persona", "base_url", "key_env", "fallback") if cm[s_].get(f)}
                              for s_ in ("home", "away")}
            return cm["home"]["spec"], cm["away"]["spec"]
        except Exception as e:                      # noqa: BLE001
            sides["matchup_fallback"] = f"open: {type(e).__name__} -> gork"
    elif mid not in ("gork", "open") and coach_mode() == "compact":
        try:
            import providers as PV
            hs, as_, info = PV.specs(mid, sides)
            sides["matchup"] = info.get("matchup_used") or mid
            if info.get("fallback"):
                sides["matchup_fallback"] = info["fallback"]
            return hs, as_
        except Exception as e:                      # noqa: BLE001
            sides["matchup_fallback"] = f"{mid}: {type(e).__name__} -> gork"
    sides["matchup"] = "gork"
    return (g, k) if sides["grok_side"] == "home" else (k, g)


def coach_labels(out):
    """{'home': 'Grok', 'away': 'Claude'} from the specs actually used (after any fallback)."""
    try:
        import providers as PV
    except Exception as e:                          # noqa: BLE001
        _warn("coach_labels providers import", e)
        PV = None
    sides = out.get("sides") or {}
    lab = {}
    for side in ("home", "away"):
        k = (out.get("coaches") or {}).get(side) or {}
        spec = k.get("spec") or out.get(side + "_spec")
        persona = k.get("persona") or ("grok" if sides.get("grok_side") == side else "gork")
        lab[side] = PV.label(spec, persona) if PV else persona.title()
    return lab


def _exp_block(pkt):
    return {"label": f"{pkt['sims']} uncoached possession sims. No coach dials.", "sims": pkt["sims"],
            "date": pkt["date"], "home_away": {"home": pkt["home"], "away": pkt["away"]},
            "possessions_per_team": pkt["possessions_per_team"], "home_score": pkt["home_score"],
            "away_score": pkt["away_score"], "margin_home_minus_away": pkt["margin_home_minus_away"],
            "total": pkt["total"], "win_prob_home": pkt["win_prob_home"],
            "injuries_out": pkt["injuries_out"], "day_to_day_still_playing": pkt["day_to_day_still_playing"],
            "rest": pkt["rest"], "box_home": pkt["box_home"], "box_away": pkt["box_away"],
            "coaching_goal": "Win the game. This block is what the uncoached sim expects. "
                             "It is not a played result and not a number to copy into a dial."}


def coach_mode():
    """config coach_brief: single (default since 2026-11-12: ONE real coached game, live timeout revisions) |
    compact (old coached-MC batch, kept for rollback) | legacy (old 12.6k-token packet)."""
    m = str((UP.load_config().get("coach_brief") or "single")).lower()
    return m if m in ("single", "compact", "legacy") else "single"


def coach_game(pkt, provider="heuristic", sides=None, seed=20261020, brief=None):
    """Coach one simulated game. provider: heuristic | live | stub (tests). live makes API calls: automated
    scheduler runs (cadence) are the intended default and call it directly; the menu asks before a live run.
    Holds BUILD_LOCK (no interleaving with another sim/coach build) and logs the coached-game duration.
    Never raises."""
    mode = brief or coach_mode()
    with BUILD_LOCK:
        t0 = datetime.now().timestamp()
        out = None
        try:
            if mode == "legacy":
                out = _coach_game_legacy(pkt, provider, sides, seed)
            elif mode == "compact":
                out = _coach_game_compact(pkt, provider, sides, seed)
            else:
                out = _coach_game_single(pkt, provider, sides, seed)
            return out
        finally:
            o = out if isinstance(out, dict) else {}
            _timelog({"row_kind": "nba_coach_timing", "matchup": f"{(pkt or {}).get('away_abbr')}@{(pkt or {}).get('home_abbr')}",
                      "event_id": (pkt or {}).get("event_id"), "brief": mode, "provider": provider,
                      "coach_seconds": round(datetime.now().timestamp() - t0, 1), "deadline_s": o.get("deadline_s"),
                      "deadline_reached": o.get("deadline_reached"), "api_calls": o.get("api_calls"),
                      "ok": o.get("ok"), "coaching_status": o.get("coaching_status")})


RESERVE_RULE_TEXT = "each team keeps its last 2 timeouts for the final 5:00 of Q4 and OT (engine-enforced)"


def coach_identity(pkt, cm):
    """Per-side coach identity for every coached output (card, packet JSON, box sheet, decision log header)."""
    import providers as PV
    out = {}
    for side in ("away", "home"):
        c = cm[side]
        team = pkt[side + "_abbr"]
        out[side] = {"team": team, "label": c.get("label"), "persona": c.get("persona"), "provider": c.get("provider"),
                     "model": c.get("model"), "line": PV.coach_line(side, team, c)}
    return out


def _coach_game_single(pkt, provider="live", sides=None, seed=20261020, coach_cfg=None, extra_mc=None):
    """2026-11-12 design: pregame plan per coach (1 call each), then ONE clocked realgame with a live
    model call at EVERY timeout (team taking it). No coached MC in the product path. Never raises."""
    import coach_brief as CB
    import providers as PV
    import realgame as RG
    import random as _r
    sides = sides or assign_sides(pkt)
    cm = coach_cfg or PV.coach_matchup(sides)
    if provider in ("stub", "heuristic"):
        cm = {**cm, "home": dict(cm["home"], provider=provider, model=provider), "away": dict(cm["away"], provider=provider, model=provider)}
    hs, as_ = cm["home"]["spec"], cm["away"]["spec"]
    sides["matchup"] = "coach_matchup"
    import time as _time
    try:
        deadline_s = float(cm.get("game_deadline_seconds") or GAME_DEADLINE_S_DEFAULT)
    except (TypeError, ValueError):
        deadline_s = GAME_DEADLINE_S_DEFAULT
    try:
        pregame_s = float(cm.get("pregame_call_seconds") or PREGAME_CALL_S_DEFAULT)
    except (TypeError, ValueError):
        pregame_s = PREGAME_CALL_S_DEFAULT
    deadline = _time.time() + deadline_s
    out = {"provider": provider, "brief": "single", "sides": sides, "home_spec": hs, "away_spec": as_,
           "ok": False, "error": None, "hard_fail": False, "calls": [], "layer": "COACHED_GAME",
           "coach_identity": coach_identity(pkt, cm), "reserve_rule": RESERVE_RULE_TEXT,
           "coached_mc": None, "coached_mc_note": "removed from the product path 2026-11-12; coach read = this one game",
           "deadline_s": deadline_s, "pregame_call_s": pregame_s, "deadline_reached": False}
    try:
        o = pkt["options"]
        mode = o["mode"]
        playoff, cup = mode == "playoff", mode == "cup"
        RA.GAME_DATE = pkt.get("date")
        RA.PRESEASON_GAME = season_type_of(pkt.get("event_id")) == "Preseason"
        hpb = _apply_injury_mode(J.load_playbook(pkt["home"]), o["injuries"])
        apb = _apply_injury_mode(J.load_playbook(pkt["away"]), o["injuries"])
        lg = J.league_context(list(sim.load_teams_config()))
        coaches, gmin, names = {}, {}, {}
        for side, you, opp, ypb, opb in (("home", pkt["home"], pkt["away"], hpb, apb), ("away", pkt["away"], pkt["home"], apb, hpb)):
            c = CB.context(you, opp, side == "home", pkt, ypb, opb)
            out.setdefault("staff", {})[side] = c.get("staff") or ""
            gmin[side], names[side] = c["gmin"], c["names"]
            k = cm[side]
            spec = f"{k['provider']}:{k['persona']}"
            r = CB.pregame(c, spec, k["persona"], side, model=k.get("model") if k["provider"] not in ("stub", "heuristic") else None,
                           seat=k if k["provider"] not in ("stub", "heuristic") else None, timeout=pregame_s, deadline=deadline)
            if r.get("deadline_reached"):
                out["deadline_reached"] = True
            coaches[side] = r
            if r.get("fallback"):                   # 2026-11-13: the card/packet must say a seat fell back to Grok
                ci = out["coach_identity"][side]
                ci["fallback"] = r["fallback"]
                ci["line"] += f" [pregame fell back to Grok: {r['fallback'].get('to')}]"
            for x in r["calls"]:
                out["calls"].append({"side": side, "spec": spec, "phase": "pregame",
                                     **{f: x.get(f) for f in ("attempt", "ok", "error", "model", "provider", "seconds", "in_tokens", "out_tokens")}})
        out["coaches"] = {s: {k: v for k, v in r.items() if k != "brief"} for s, r in coaches.items()}
        out["briefs"] = {s: r["brief"] for s, r in coaches.items()}
        fails = {s: r.get("failure") for s, r in coaches.items() if r.get("failure")}
        out["coach_failures"] = fails
        out["hard_fail"] = any(r.get("hard_fail") for r in coaches.values())
        if fails:
            out["error"] = "; ".join(f"{s}: {m}" for s, m in fails.items()) + " (neutral pregame levers used)"
        dials = {"game": {}, "home": {}, "away": {}}
        plans = {}
        for side in ("home", "away"):
            sd, gd, _ = CB.lever_dials(coaches[side]["levers"], gmin[side])
            dials[side] = sd
            for k, v in gd.items():
                dials["game"][k] = dials["game"].get(k, 1.0) * v
            coaches[side]["lever_text"] = [CB.describe(l) for l in coaches[side]["levers"]]
            out["coaches"][side]["lever_text"] = coaches[side]["lever_text"]
            plans[side] = {"levers": coaches[side]["levers"], "timeouts": coaches[side]["timeouts"], "why": coaches[side].get("why"),
                           "rotation": [], "foul_trouble": "sit", "closing": []}
        out["dials"] = J.clamp_dials(dials)
        rules = {s: coaches[s]["timeouts"] for s in ("home", "away")}
        out["rules"] = {s: [f"{r['if']} {r['n']} -> {CB.describe(r['lever'])}" for r in rules[s]] for s in rules}
        out["pregame_plans"] = {s: {"coach": out["coach_identity"][s]["line"], "levers": coaches[s]["lever_text"],
                                    "timeout_rules": out["rules"][s], "why": coaches[s].get("why"),
                                    "ok": coaches[s].get("ok"), "failure": coaches[s].get("failure")} for s in ("away", "home")}
        try:
            import narrative
            narr = narrative.build_packet(pkt["home"], pkt["away"], pkt["date"])
        except Exception as ex:                     # noqa: BLE001
            _warn("coach single narrative (intensity off)", ex)
            narr = None
        tsec = float(cm.get("timeout_call_seconds") or 120)

        def timeout_coach(side, state):
            left = deadline - _time.time()
            if left <= 5:                           # past the per-game deadline: keep the plan, no live call
                out["deadline_reached"] = True
                k = cm[side]
                return {"ok": False, "plan": None, "notes": [], "error": DEADLINE_MSG,
                        "call": {"coach": k.get("label"), "persona": k.get("persona"), "provider": k.get("provider"),
                                 "model": k.get("model"), "seconds": 0.0, "skipped": "deadline"}}
            return CB.timeout_revision(state, cm[side], names[side], timeout_s=min(tsec, left), deadline=deadline)
        run_seed = int(o.get("seed", 0) or 0)
        game = RG.RealCourt(hpb, apb, lg, seed=run_seed, dials=dials, rules=rules, gmin=gmin, coached=True, quiet=True,
                            playoff=playoff, cup=cup, rotation=o.get("rotation"), neutral=o.get("neutral", False),
                            intensity=narr, game_date=pkt["date"], timeout_coach=timeout_coach, plans=plans)
        game.rng = _r.Random(run_seed); game.rng_box = _r.Random(run_seed + 904561); game.rng_cz = _r.Random(run_seed + 7777)
        played = game.play()
        for t in played["timeout_calls"]:
            out["calls"].append({"side": t["side"], "spec": f"{t.get('provider')}:{t.get('persona')}", "phase": "timeout",
                                 "ok": t["ok"], "error": t.get("coach_failure"), "model": t.get("model"), "provider": t.get("provider"),
                                 "seconds": t.get("latency_s"), "in_tokens": t.get("in_tokens"), "out_tokens": t.get("out_tokens")})
        header = {"game": f"{pkt['away_abbr']} @ {pkt['home_abbr']}", "date": pkt["date"], "engine": RG.VERSION,
                  "away_coach": out["coach_identity"]["away"]["line"], "home_coach": out["coach_identity"]["home"]["line"],
                  "reserve_rule": RESERVE_RULE_TEXT, "seed": run_seed}
        dl = Path(pkt["dir"]) / "coached_game_decisions.json"
        dl.write_text(json.dumps({"header": header, "timeout_calls": played["timeout_calls"], "coach_failures": played["coach_failures"],
                                  "decisions": played["decision_log"]}, indent=1, default=str), encoding="utf-8")
        out["decision_log"] = {"path": str(dl), "header": header, "n_decisions": len(played["decision_log"])}
        out["timeout_calls"] = played["timeout_calls"]
        # deadline-skipped calls are not provider failures: counted separately (box is UNRELIABLE via deadline_reached)
        out["timeout_coach_failures"] = [f for f in played["coach_failures"] if not str(f.get("error") or "").startswith("coach deadline reached")]
        out["deadline_skipped_calls"] = len(played["coach_failures"]) - len(out["timeout_coach_failures"])
        out["final_plans"] = played["final_plans"]
        out["timeouts_left"] = played["timeouts_left"]
        out["mechanism_inventory"] = [dict(action=a, effect=e, count=c) for (a, e), c in
                                      __import__("collections").Counter((d["action"], d["effect"]) for d in played["decision_log"]).items()]
        out["profile_completeness"] = played.get("profile_completeness")
        out["engine"] = RG.VERSION
        out["featured_run"] = {"layer": "COACHED_GAME", "run_id": "single", "seed": run_seed,
                               "snapshot_hash": played["snapshot_hash"], "policy_hash": played["policy_hash"]}
        out["rules_fired"] = [d for d in played["decision_log"] if d["action"] in ("timeout", "timeout_revision", "coach_failure", "timeout_expired")]
        out.update(ok=True, home_score=played["score"]["home"], away_score=played["score"]["away"],
                   total=played["total"], margin_home_minus_away=played["margin"], winner=played["winner"],
                   quarters=played["quarters"], overtimes=played["overtimes"],
                   timeouts_used=played["timeouts_used"], timeout_log=played["timeout_log"],
                   fouled_out=played.get("fouled_out") or [], bonus_trips=played.get("bonus_trips"),
                   lines_home=played["lines_home"], lines_away=played["lines_away"])
        out["coach_seconds"] = round(_time.time() - (deadline - deadline_s), 1)
        want_extra = extra_mc if extra_mc is not None else bool((UP.load_config().get("coach") or {}).get("coached_dials_mc_extra", False))
        if want_extra:
            mc = RG.monte_carlo(hpb, apb, lg, sims=int(o.get("sims") or 1000), seed=run_seed, playoff=playoff, cup=cup,
                                rotation=o.get("rotation"), neutral=o.get("neutral", False), dials=dials, rules=rules, gmin=gmin,
                                intensity=narr, game_date=pkt["date"])
            out["extras"] = {"coached_dials_mc": {"label": "OPTIONAL EXTRA: pregame dials + compiled rules, NO live timeout calls; not the coach read, not a probability source",
                                                  "sims": mc["sims"], "home": mc["home"], "away": mc["away"], "win_prob_home": mc["win_prob_home"]}}
    except Exception as e:                          # noqa: BLE001
        out.update(error=f"{type(e).__name__}: {e}")
    return _finish(pkt, out)


def _persona(spec, side, sides):
    tail = str(spec or "").split(":")[-1].lower()
    if tail in ("grok", "gork"):
        return tail
    return "grok" if sides.get("grok_side") == side else "gork"


def _key_lines(sim_rows, mc_rows, lever_names, n=3):
    mc = {r["name"]: r for r in mc_rows or []}
    top = [r["name"] for r in sorted(sim_rows or [], key=lambda r: -(r.get("pts") or 0))[:n]]
    names = top + [x for x in lever_names if x not in top]
    out = []
    for nm in names:
        a = next((r for r in sim_rows or [] if r["name"] == nm), None)
        b = mc.get(nm)
        if not a or not b:
            continue
        out.append({"name": nm, **{f"sim_{k}": a.get(k) for k in ("min", "pts", "reb", "ast", "pm")},
                    **{f"coached_{k}": b.get(k) for k in ("min", "pts", "reb", "ast", "pm")}})
    return out


def _coach_game_compact(pkt, provider="heuristic", sides=None, seed=20261020):
    """One pregame call per side, compiled local policy in each MC run and stored run-0 replay."""
    import coach_brief as CB
    sides = sides or assign_sides(pkt)
    if provider == "stub":
        hs, as_ = "stub", "stub"
    else:
        hs, as_ = coach_specs(sides, provider)
    out = {"provider": provider, "brief": "compact", "sides": sides, "home_spec": hs, "away_spec": as_,
           "ok": False, "error": None, "hard_fail": False, "calls": []}
    try:
        o = pkt["options"]
        mode = o["mode"]
        playoff, cup = mode == "playoff", mode == "cup"
        RA.GAME_DATE = pkt.get("date")
        RA.PRESEASON_GAME = season_type_of(pkt.get("event_id")) == "Preseason"
        hpb = _apply_injury_mode(J.load_playbook(pkt["home"]), o["injuries"])
        apb = _apply_injury_mode(J.load_playbook(pkt["away"]), o["injuries"])
        lg = J.league_context(list(sim.load_teams_config()))
        coaches, gmin = {}, {}
        for side, spec, you, opp, ypb, opb in (("home", hs, pkt["home"], pkt["away"], hpb, apb),
                                               ("away", as_, pkt["away"], pkt["home"], apb, hpb)):
            c = CB.context(you, opp, side == "home", pkt, ypb, opb)
            out.setdefault("staff", {})[side] = c.get("staff") or ""
            gmin[side] = c["gmin"]
            seat = (sides.get("seats") or {}).get(side)
            r = CB.pregame(c, spec, _persona(spec, side, sides), side, model=(seat or {}).get("model"), seat=seat)
            coaches[side] = r
            for k in r["calls"]:
                out["calls"].append({"side": side, "spec": spec, **{x: k.get(x) for x in ("attempt", "ok", "error", "model", "seconds", "in_tokens")}})
        out["coaches"] = {s: {k: v for k, v in r.items() if k != "brief"} for s, r in coaches.items()}
        out["briefs"] = {s: r["brief"] for s, r in coaches.items()}
        fails = {s: r.get("failure") for s, r in coaches.items() if r.get("failure")}
        out["coach_failures"] = fails
        out["hard_fail"] = any(r.get("hard_fail") for r in coaches.values())
        if fails:
            out["error"] = "; ".join(f"{s}: {m}" for s, m in fails.items()) + " (neutral levers used)"
        # levers -> dials
        dials = {"game": {}, "home": {}, "away": {}}
        for side in ("home", "away"):
            sd, gd, desc = CB.lever_dials(coaches[side]["levers"], gmin[side])
            dials[side] = sd
            for k, v in gd.items():
                dials["game"][k] = dials["game"].get(k, 1.0) * v
            coaches[side]["lever_text"] = [CB.describe(l) for l in coaches[side]["levers"]]
            out["coaches"][side]["lever_text"] = coaches[side]["lever_text"]
        out["dials"] = J.clamp_dials(dials)
        rules = {s: coaches[s]["timeouts"] for s in ("home", "away")}
        out["rules"] = {s: [f"{r['if']} {r['n']} -> {CB.describe(r['lever'])}" for r in rules[s]] for s in rules}
        # 1) Main coached distribution: local in-game policies in EVERY clocked run.
        try:
            import narrative
            narr = narrative.build_packet(pkt["home"], pkt["away"], pkt["date"])
        except Exception as ex:                     # noqa: BLE001
            _warn("coach compact narrative (intensity off)", ex)
            narr = None
        sims = int(o.get("sims") or pkt.get("sims") or 1000)
        import realgame as RG
        mc = RG.monte_carlo(hpb, apb, lg, sims=sims, seed=o.get("seed", 0), playoff=playoff, cup=cup,
                             rotation=o.get("rotation"), neutral=o.get("neutral", False), dials=dials,
                             rules=rules, gmin=gmin, intensity=narr, game_date=pkt["date"],
                             audit_path=Path(pkt["dir"]) / "realgame_decisions.jsonl")
        if mc.get("error"):
            raise RuntimeError(mc["error"])
        out["mc"] = {"engine": mc.get("engine"), "layer": "COACHED_MC", "seed_family": mc.get("seed_family"), "sims": mc.get("sims"), "win_prob_home": mc.get("win_prob_home"),
                     "home_score": _dist(mc["home"]), "away_score": _dist(mc["away"]),
                     "margin_home_minus_away": _dist(mc["margin"]), "total": _dist(mc["total"]),
                     "possessions_per_team": mc.get("n_poss"),
                     "quarters_mean": mc.get("quarters_mean"), "ot_mean": mc.get("ot_mean"),
                     "box_home": _box(mc.get("lines_home")), "box_away": _box(mc.get("lines_away")),
                     "samples_coherent": mc.get("samples_coherent"),
                     "score_pair_calibration": mc.get("score_pair_calibration"),
                     "score_eff_mu": mc.get("score_eff_mu"),
                     "total_sd_scale": mc.get("total_sd_scale")}
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
            from line_bookie import sample_store as SS
            gkey = pkt.get("event_id") or pkt.get("game_key") or f"{pkt.get('away_abbr')}@{pkt.get('home_abbr')}-{pkt.get('date')}"
            out["mc"]["runs_artifact"] = SS.write_runs(pkt.get("dir"), "coached_mc_runs.json", mc, "coached_mc", game_key=gkey)
            if not out["mc"]["runs_artifact"]:
                out["mc"]["score_pairs"] = mc.get("score_pairs")
                out["mc"]["player_runs"] = mc.get("player_runs")
                out["mc"]["runs_artifact"] = {"status": "missing_sidecar", "reason": "write_returned_none", "game_key": gkey}
        except Exception as ex:                     # noqa: BLE001
            _warn("coach compact runs sidecar", ex)
            out["mc"]["runs_artifact"] = {"status": "missing_sidecar", "reason": "write_failed"}
            out["mc"]["score_pairs"] = mc.get("score_pairs")
            out["mc"]["player_runs"] = mc.get("player_runs")
        # Same-engine policy ablation: no off-engine Court estimate or cherry-picked replay.
        K = min(50, sims)
        kw = dict(playoff=playoff, cup=cup, rotation=o.get("rotation"), neutral=o.get("neutral", False),
                  intensity=narr, game_date=pkt["date"])
        control = RG.monte_carlo(hpb, apb, lg, sims=K, seed=o.get("seed", 0), dials=dials,
                                 rules={}, gmin=gmin, coached=True, **kw)
        out["rules_effect"] = RG.paired_effect(dict(score_pairs=mc["score_pairs"][:K]), control)
        out["mechanism_inventory"] = mc["mechanism_inventory"]
        out["decision_artifact"] = mc.get("decision_artifact")
        out["profile_completeness"] = mc["profile_completeness"]
        out["research_extras"] = mc["research_extras"]
        out["engine"] = RG.VERSION
        out["layer"] = "COACHED_MC"
        out["comparison_scope"] = "legacy raw baseline vs clocked coached engine; includes engine change, not pure coaching attribution"
        played = mc["featured_replay"]
        out["call_effects"] = RG.audit_calls(hpb,apb,lg,played,rules=rules,gmin=gmin,dials=dials,**kw)
        out["featured_run"] = {"layer": "FEATURED_REPLAY", "run_id": 0, "seed": played["seed"],
                               "snapshot_hash": played["snapshot_hash"], "policy_hash": played["policy_hash"]}
        out["rules_fired"] = played["decision_log"]
        out.update(ok=True, home_score=played["score"]["home"], away_score=played["score"]["away"],
                   total=played["total"], margin_home_minus_away=played["margin"], winner=played["winner"],
                   quarters=played["quarters"], overtimes=played["overtimes"],
                   timeouts_used=played["timeouts_used"], timeout_log=played["timeout_log"],
                   fouled_out=played.get("fouled_out") or [], bonus_trips=played.get("bonus_trips"),
                   lines_home=played["lines_home"], lines_away=played["lines_away"])
        # comparison: coached MC vs the uncoached sim
        def mean_of(d):
            return (d or {}).get("mean")
        lev_names = {s: [l.get("player") for l in coaches[s]["levers"] if l.get("player")] +
                        [l.get("for") for l in coaches[s]["levers"] if l.get("for")] for s in ("home", "away")}
        out["comparison"] = {
            "sims": sims, "seed": o.get("seed", 0),
            "win_prob_home": {"sim": pkt["win_prob_home"], "coached": mc.get("win_prob_home")},
            "margin_home": {"sim": mean_of(pkt["margin_home_minus_away"]), "coached": mean_of(mc["margin"])},
            "total": {"sim": mean_of(pkt["total"]), "coached": mean_of(mc["total"])},
            "home_pts": {"sim": mean_of(pkt["home_score"]), "coached": mean_of(mc["home"])},
            "away_pts": {"sim": mean_of(pkt["away_score"]), "coached": mean_of(mc["away"])},
            "key_lines_home": _key_lines(pkt.get("box_home"), out["mc"]["box_home"], lev_names["home"]),
            "key_lines_away": _key_lines(pkt.get("box_away"), out["mc"]["box_away"], lev_names["away"]),
        }
    except Exception as e:                          # noqa: BLE001
        out.update(error=f"{type(e).__name__}: {e}")
    return _finish(pkt, out)


def _coach_game_legacy(pkt, provider="heuristic", sides=None, seed=20261020):
    """LEGACY coaching (config coach_brief: legacy; existing brain2 + court). Returns the coached dict; never raises.
    provider='live' makes API calls: the caller must have confirmed with the user first."""
    import brain2
    import court as COURT
    sides = sides or assign_sides(pkt)
    hs, as_ = coach_specs(sides, provider)
    calls = []
    real = brain2.get_dials

    def wrapped(packet, *a, **kw):
        D, meta = real(packet, *a, **kw)
        calls.append({"side": kw.get("side"), "spec": kw.get("spec"), "ok": not meta.get("error"),
                      "error": meta.get("error"), "hard_fail": bool(meta.get("hard_fail")),
                      "model": meta.get("model"), "seconds": meta.get("seconds"), "called": meta.get("called"),
                      "reasoning": meta.get("reasoning")})
        return D, meta
    brain2.get_dials = wrapped
    out = {"provider": provider, "sides": sides, "home_spec": hs, "away_spec": as_, "ok": False,
           "error": None, "hard_fail": False, "calls": calls}
    try:
        RA.GAME_DATE = pkt.get("date")
        RA.PRESEASON_GAME = season_type_of(pkt.get("event_id")) == "Preseason"
        hpb = _apply_injury_mode(J.load_playbook(pkt["home"]), pkt["options"]["injuries"])
        apb = _apply_injury_mode(J.load_playbook(pkt["away"]), pkt["options"]["injuries"])
        lg = J.league_context(list(sim.load_teams_config()))
        exp = _exp_block(pkt)
        mode = pkt["options"]["mode"]
        dials, info = J.resolve_head_coaches(
            pkt["home"], pkt["away"], home_spec=hs, away_spec=as_, use_cache=False,
            playoff=mode == "playoff", cup=mode == "cup", home_out=_names(hpb.get("sat_out")),
            away_out=_names(apb.get("sat_out")), rest=pkt["rest"], game_date=pkt["date"], sim_expectation=exp)
        out["pregame"] = {"home": {"spec": hs, "reasoning": None}, "away": {"spec": as_, "reasoning": None},
                          "calls": info.get("coach_calls") or {}, "errors": info.get("coach_errors") or {}}
        bad = [c for c in calls if not c["ok"]]
        if bad:
            out.update(error=f"pre-game coach call failed ({bad[0]['side']}): {bad[0]['error']}",
                       hard_fail=any(c["hard_fail"] for c in bad))
            return _finish(pkt, out)

        def on_error(side, meta):
            raise CoachCallFailed(side, meta)
        try:
            import narrative
            narr = narrative.build_packet(pkt["home"], pkt["away"], pkt["date"])
        except Exception as ex:                     # noqa: BLE001
            _warn("coach legacy narrative (intensity off)", ex)
            narr = None
        court = COURT.Court(hpb, apb, lg, playoff=mode == "playoff", cup=mode == "cup", game_date=pkt["date"],
                            seed=seed, dials=dials, quiet=True, neutral=pkt["options"].get("neutral", False),
                            intensity=narr)
        played = court.play(COURT.make_coach(hs, as_, on_error=on_error, packet_extra={"sim_expectation": exp}))
        out.update(ok=True, home_score=played["score"]["home"], away_score=played["score"]["away"],
                   total=played["total"], margin_home_minus_away=played["margin"], winner=played["winner"],
                   quarters=played["quarters"], overtimes=played["overtimes"],
                   timeouts_used=played["timeouts_used"], timeout_log=played["timeout_log"],
                   fouled_out=played.get("fouled_out") or [], bonus_trips=played.get("bonus_trips"),
                   lines_home=played["lines_home"], lines_away=played["lines_away"])
    except CoachCallFailed as e:
        out.update(error=f"timeout coach failed ({e.side}): {e}", hard_fail=bool(e.meta.get("hard_fail")))
    except Exception as e:                          # noqa: BLE001
        out.update(error=f"{type(e).__name__}: {e}")
    finally:
        brain2.get_dials = real
    return _finish(pkt, out)


def _finish(pkt, out):
    """Shared tail of every coach mode. Never raises (2026-11-13: the scorecard import used to sit outside any try)."""
    try:
        return _finish_inner(pkt, out)
    except Exception as ex:                         # noqa: BLE001
        _warn("coach _finish", ex)
        out.setdefault("finish_error", f"{type(ex).__name__}: {ex}")
        return out


def _finish_inner(pkt, out):
    out["api_calls"] = len([c for c in out["calls"] if c.get("spec") not in (None, "off", "heuristic", "stub")])
    out.setdefault("brief", "legacy")
    st, why = _coach_coaching_status(out)
    out["coaching_status"], out["coaching_status_reasons"] = st, why
    if st == "degraded" and (out.get("coach_failures") or out.get("hard_fail")):
        out["coach_fallback_label"] = COACH_FALLBACK_LABEL
    if out.get("hard_fail"):
        out["key_note"] = "hard API failure (auth/billing/model): rotate or check the xAI key in bots\\.env"
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from line_bookie import realgame_coach_scorecard
        out["coach_scorecard"] = realgame_coach_scorecard(out)
    except Exception as ex:                         # noqa: BLE001
        _warn("coach scorecard", ex)
        out["coach_scorecard"] = {"status": "unavailable", "error": f"{type(ex).__name__}: {ex}"[:160]}
    d = Path(pkt["dir"])
    try:
        out["coach_labels"] = coach_labels(out)
    except Exception as ex:                         # noqa: BLE001
        _warn("coach labels", ex)
    (d / "coached.json").write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    if out["ok"]:
        out["card"] = _card(pkt, _card_dest(pkt, "coached_game"), coached=out, kind="coached_game")
        # Opening-Night-style share card(s) -> packets\cards\<season>\<date>_<AWAY>@<HOME>\ (never breaks the run)
        out["share_cards"] = _share_card(pkt, out)
        (d / "coached.json").write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    # side-bias log: one line per coached game (failed ones too, marked)
    rec = {"at": datetime.now(ET).isoformat(timespec="seconds"), "event_id": pkt.get("event_id"),
           "date": pkt["date"], "home": pkt["home"], "away": pkt["away"], "provider": out["provider"],
           "how": out["sides"]["how"], "seed": out["sides"]["seed"], "grok_side": out["sides"]["grok_side"],
           "home_spec": out["home_spec"], "away_spec": out["away_spec"], "ok": out["ok"], "error": out.get("error"),
           "sim_win_prob_home": pkt["win_prob_home"], "sim_margin_home": pkt["margin_home_minus_away"].get("mean"),
           "home_score": out.get("home_score"), "away_score": out.get("away_score"),
           "brief": out.get("brief"), "api_calls": out.get("api_calls"),
           "matchup": (out.get("sides") or {}).get("matchup") or "gork",
           "home_provider": (out.get("coach_labels") or {}).get("home"),
           "away_provider": (out.get("coach_labels") or {}).get("away")}
    fbs = {s: (out.get("coaches") or {}).get(s, {}).get("fallback") for s in ("home", "away")}
    fbs = {s: v for s, v in fbs.items() if v}
    if fbs or (out.get("sides") or {}).get("matchup_fallback"):
        rec["provider_fallbacks"] = dict(fbs, **({"matchup": out["sides"]["matchup_fallback"]}
                                                 if (out.get("sides") or {}).get("matchup_fallback") else {}))
    if out.get("coaches"):
        rec["levers"] = {s: out["coaches"][s].get("lever_text") for s in ("home", "away")}
        rec["rules"] = out.get("rules")
        rec["coach_failures"] = out.get("coach_failures") or {}
        cmp_ = out.get("comparison") or {}
        rec["mc_win_prob_home"] = (cmp_.get("win_prob_home") or {}).get("coached")
        rec["mc_margin_home"] = (cmp_.get("margin_home") or {}).get("coached")
    if out["ok"]:
        hw = out["home_score"] > out["away_score"]
        rec["winner_side"] = "home" if hw else "away"
        rec["grok_won"] = (rec["winner_side"] == out["sides"]["grok_side"])
        rec["margin_vs_sim_home"] = round(out["home_score"] - out["away_score"] - (rec["sim_margin_home"] or 0), 1)
    SIDES_LOG.parent.mkdir(parents=True, exist_ok=True)
    with SIDES_LOG.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, default=str) + "\n")
    return out


def side_bias(provider=None):
    """Summary of coach_sides.jsonl: games, Grok home share, Grok win rate home / away."""
    rows = []
    if SIDES_LOG.exists():
        for ln in SIDES_LOG.open(encoding="utf-8"):
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if r.get("ok") and (provider is None or r.get("provider") == provider):
                rows.append(r)
    def rate(rs):
        return None if not rs else round(sum(1 for r in rs if r.get("grok_won")) / len(rs), 3)
    gh = [r for r in rows if r["grok_side"] == "home"]
    ga = [r for r in rows if r["grok_side"] == "away"]
    return {"games": len(rows), "grok_home": len(gh), "grok_away": len(ga), "grok_win_when_home": rate(gh),
            "grok_win_when_away": rate(ga), "grok_win_all": rate(rows),
            "home_win_rate": None if not rows else round(sum(1 for r in rows if r["winner_side"] == "home") / len(rows), 3)}


# ── the agent ──────────────────────────────────────────────────────────────────────────────
LEVER_LEGEND = {
    "levers": {"minutes P +/-N": "shift N minutes to/from player P", "start P for S": "P starts instead of S",
               "feature P": "more usage for P", "fade P": "less usage for P", "run PLAY": "call PLAY more",
               "avoid PLAY": "call PLAY less", "pace up|down": "faster / slower tempo",
               "lock_in": "defensive focus on the opponent's top threat play", "ride_it_out": "no change"},
    "timeout_rules": {"run N -> X": "opponent goes on an N-0 run: apply lever X (once, at a timeout)",
                      "down N -> X": "trailing by N+: apply lever X (once, at a timeout)"},
    "plays": {"Trans": "transition", "Iso": "isolation", "PnR-BH": "pick-and-roll ball handler",
              "Roll": "pick-and-roll roll man", "Post": "post-up", "Spot": "spot-up", "DHO": "dribble handoff",
              "Cut": "cut", "OffScr": "off screen", "Putback": "offensive-rebound putback", "Misc": "other"},
    "box": {"pf": "personal fouls (was 'fl')", "oreb": "offensive rebounds", "dreb": "defensive rebounds",
            "pm": "plus/minus"},
}


def _pf(rows):
    """Box rows for packets: 'fl' (fouls) is named 'pf'. Internal engine keys are unchanged."""
    if not isinstance(rows, list):
        return rows
    out = []
    for r in rows:
        if isinstance(r, dict) and "fl" in r:
            r = {("pf" if k == "fl" else k): v for k, v in r.items()}
        out.append(r)
    return out


def _rules_alert():
    try:
        return UP.rules_alert()
    except Exception as ex:                         # noqa: BLE001
        _warn("rules alert", ex)
        return None


def owner_inbox():
    """Reuse the bots' owner inbox (workspace/owner_inbox, see bots/perps_ui.py OWNER_INBOX_NAME);
    BB_OWNER_INBOX overrides (tests); else basketball/packets/owner_inbox."""
    if os.environ.get("BB_OWNER_INBOX"):
        return Path(os.environ["BB_OWNER_INBOX"])
    ws = BASE.parent.parent.parent / "owner_inbox"
    return ws if ws.is_dir() else BASE / "packets" / "owner_inbox"


def send_to_owner(pkt, coached=None):
    """Owner inbox: a short .md summary + the card PNGs (copied) in a sibling folder. Returns the .md path.
    Name follows the inbox convention '<bot> - <topic>_<stamp>.md'."""
    import shutil
    box = owner_inbox(); box.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(ET).strftime("%Y%m%d_%H%M%S")
    aa, ha = pkt["away_abbr"], pkt["home_abbr"]
    base = f"line_bookie - basketball_{aa}_at_{ha}_{stamp}"
    pngs = []
    if coached and coached.get("ok"):
        pngs += list((coached.get("share_cards") or {}).get("paths") or [])
        if str(coached.get("card") or "").lower().endswith(".png"):
            pngs.append(coached["card"])
    if str(pkt.get("card") or "").lower().endswith(".png"):
        pngs.append(pkt["card"])
    pngs = [p for p in dict.fromkeys(pngs) if Path(p).exists()]
    cdir = box / (base + "_cards")
    copied = []
    if pngs:
        cdir.mkdir(exist_ok=True)
        for p in pngs:
            dst = cdir / Path(p).name
            if dst.exists():
                dst = cdir / f"{Path(p).parent.name}_{Path(p).name}"
            shutil.copy2(p, dst); copied.append(dst.name)
    a, h = pkt["away_score"]["mean"], pkt["home_score"]["mean"]
    L = [f"# Line Bookie basketball: {aa} @ {ha}  {pkt['date']}", "",
         f"- Sim ({pkt['sims']} sims): {aa} {a:.1f} - {ha} {h:.1f}, {ha} win {100 * float(pkt['win_prob_home']):.0f}%,"
         f" total {pkt['total']['mean']:.1f}."]
    ctx = pkt.get("context") or {}
    tags = [t for t in _ctx_tags(pkt)]
    if tags:
        L.append(f"- Context: {', '.join(tags).lower()}")
    if coached and coached.get("ok"):
        sd = coached.get("sides") or {}
        L.append(f"- Illustration-only coached game ({coached.get('provider')}): FINAL {aa} {coached['away_score']} - {ha} "
                 f"{coached['home_score']}" + (f" ({coached.get('overtimes')}OT)" if coached.get("overtimes") else "")
                 + f". Grok coached {sd.get('grok')}, Gork coached {sd.get('gork')} ({sd.get('how')}).")
        q = coached.get("quarters") or []
        if q:
            L.append(f"- By quarter: {aa} " + "-".join(str(x['away']) for x in q) + f" | {ha} "
                     + "-".join(str(x['home']) for x in q))
    mk = _market(pkt)
    if mk:
        L.append(f"- {mk}")
    au = _autopsy_line(pkt)
    if au:
        L.append(f"- {au}")
    if pkt.get("stale"):
        L.append(f"- Data stale: {', '.join((pkt.get('data_freshness') or {}).get('stale') or [])}")
    ra = _rules_alert()
    if ra:
        L.append(f"- Rules alert: {ra.get('headline')}")
    L += ["", f"Cards ({len(copied)}): " + (f"folder '{cdir.name}'" if copied else "none"), *[f"- {c}" for c in copied],
          "", f"Packet: {pkt.get('dir')}"]
    md = box / (base + ".md")
    tmp = md.with_suffix(".tmp")
    from line_bookie import readiness_card, readiness_text, coach_packet_status
    owner_packet = dict(pkt, sector="basketball", bet_probability_layer="raw_mc")
    owner_packet.update(coach_packet_status(coached))
    owner_packet["coached_game"] = coached or {}
    L.insert(0, readiness_text(readiness_card(owner_packet)) + "\n")
    tmp.write_text("\n".join(L) + "\n", encoding="utf-8")
    os.replace(tmp, md)
    return str(md)


def _odds(pkt):
    try:                                            # team selector: odds only for followed teams
        if not UP.is_followed(pkt.get("home"), pkt.get("away")):
            return None
    except Exception as ex:                         # noqa: BLE001
        _warn("odds team selector", ex)
    return _odds_fetch(pkt)


def _odds_fetch(pkt):
    """Kalshi + Polymarket for the agent/owner (never the coaches). Cached in the packet dir."""
    d = Path(pkt.get("dir") or ".")
    f = d / "market.json"
    try:
        o = json.loads(f.read_text(encoding="utf-8"))
        if (datetime.now(ET) - datetime.fromisoformat(o["fetched_at"])).total_seconds() < 600:
            return o
    except (OSError, ValueError, KeyError, TypeError):
        pass
    try:
        import markets as MK
        o = MK.game_odds(pkt)
        o["fetched_at"] = datetime.now(ET).isoformat(timespec="seconds")
        if d.is_dir():
            f.write_text(json.dumps(o, indent=1), encoding="utf-8")
        return o
    except Exception as e:                          # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"[:160]}


def _market(pkt):
    try:
        import markets as MK
        return MK.summary_line(_odds(pkt), pkt.get("home_abbr"))
    except Exception as ex:                         # noqa: BLE001
        _warn("market summary line", ex)
        return ""


def _autopsy_line(pkt):
    try:
        import autopsy as AU
        a = AU.short_line()
        last = AU.last_game_line(pkt["home"], pkt["away"])
        return "; ".join(x for x in (a, ("last meeting " + last) if last else None) if x) or ""
    except Exception:                               # noqa: BLE001
        return ""


def share_link(pkt, coached=None):
    """The X intent shortcut to offer: coached card first, else the sim card."""
    if coached and (coached.get("share_cards") or {}).get("share_url"):
        return coached["share_cards"]["share_url"]
    return pkt.get("share_url")


def send_to_agent(pkt, coached=None):
    """Write the agent package into the inbox (P.inbox; KALSHI_INBOX overrides). Returns the path.
    Name: 'line_bookie - basketball_<AWAY>_at_<HOME>_<YYYYMMDD_HHMMSS>.json'."""
    try:
        from line_bookie import agent_inbox_dir     # thread-aware: a manual menu run's test folder stays on its thread
        inbox = Path(agent_inbox_dir())
    except ImportError:
        from line_bookie import P
        inbox = Path(P.inbox)
    inbox.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(ET).strftime("%Y%m%d_%H%M%S")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from line_bookie import prediction_lock as PL
    prediction = PL.persist(pkt, coached)  # MUST precede _odds/BP.attach market lookup
    pkg = {"from": "line_bookie", "sector": "basketball", "kind": "game_package",
           "what": "Sim expectation" + ((" + coached Monte Carlo + featured game" if coached.get("mc") else " + one coached game") if coached and coached.get("ok") else "") + ". Not a bet.",
           "made_at": datetime.now(ET).isoformat(timespec="seconds"),
           "game": {k: pkt.get(k) for k in ("event_id", "date", "tip", "home", "away", "home_abbr", "away_abbr")},
           "expectation": {k: pkt.get(k) for k in ("sims", "win_prob_home", "home_score", "away_score",
                                                   "margin_home_minus_away", "total", "spread_home",
                                                   "possessions_per_team", "injuries_out",
                                                   "day_to_day_still_playing", "rest", "line_card")},
           "context": pkt.get("context"), "quarters_mean": pkt.get("quarters_mean"),
           "options": pkt.get("options"), "data_freshness": pkt.get("data_freshness"), "stale": pkt.get("stale"),
           "box_home": _pf(pkt.get("box_home")), "box_away": _pf(pkt.get("box_away")),
           "score_pairs": pkt.get("score_pairs"),           # 2026-10-26: per-run finals (agent prices lines from these)
           "coached_game": None, "packet_dir": pkt.get("dir"), "prediction_lock": prediction,
           "rules_alert": _rules_alert(),
           "fatigue": pkt.get("fatigue"), "player_sliders": pkt.get("player_sliders"), "style_matchup": pkt.get("style"),
           "market": _odds(pkt), "autopsy": _autopsy_line(pkt) or None}
    if coached:
        pkg["coached_game"] = {k: coached.get(k) for k in (
            "ok", "error", "provider", "sides", "home_spec", "away_spec", "home_score", "away_score", "total",
            "margin_home_minus_away", "winner", "quarters", "overtimes", "timeouts_used", "lines_home", "lines_away",
            "brief", "rules", "rules_fired", "comparison", "rules_effect", "coach_failures", "api_calls", "engine", "layer", "comparison_scope", "featured_run",
            "call_effects", "decision_artifact", "mechanism_inventory", "profile_completeness", "coach_scorecard", "research_extras",
            "timeout_log", "fouled_out", "bonus_trips", "coach_identity", "pregame_plans", "timeout_calls",
            "timeout_coach_failures", "timeouts_left", "reserve_rule", "final_plans", "decision_log", "extras",
            "coaching_status", "coaching_status_reasons", "deadline_s", "deadline_reached", "deadline_skipped_calls", "coach_seconds",
            "hard_fail")}
        pkg["coached_game"]["lines_home"] = _pf(pkg["coached_game"].get("lines_home"))
        pkg["coached_game"]["lines_away"] = _pf(pkg["coached_game"].get("lines_away"))
        pkg["coached_game"]["note"] = "this IS the featured game (one Court game with the levers + timeout rules)"
        pkg["lever_legend"] = LEVER_LEGEND
        if coached.get("coaches"):
            pkg["coached_game"]["levers"] = {s: {"spec": c.get("spec"), "levers": c.get("lever_text"),
                                                 "why": c.get("why"), "notes": c.get("notes")}
                                             for s, c in coached["coaches"].items()}
        if coached.get("mc"):
            # featured_game used to repeat coached_game's score/quarters/lines (~2.5k tokens); dropped
            pkg["coached_mc"] = dict(coached["mc"], box_home=_pf(coached["mc"].get("box_home")),
                                     box_away=_pf(coached["mc"].get("box_away")))
        if (coached.get("share_cards") or {}).get("paths"):
            pkg["cards"] = coached["share_cards"]["paths"]
    from line_bookie import coach_packet_status
    pkg.update(coach_packet_status(coached, raw_mc=bool(pkt.get("sims"))))
    if pkg.get("coach_failed") and pkg.get("coached_game"):
        # 2026-11-13 policy: labeled raw-minutes fallback; blocks only when the raw MC is missing (readiness card)
        pkg["coached_game"].update(box_status="UNRELIABLE", label=COACH_FALLBACK_LABEL, use_minutes="raw_mc")
    pkg["readiness_sources"] = pkt.get("readiness_sources") or []
    pkg["bet_probability_layer"] = "raw_mc"
    if pkg["coached_game"] and pkg["coached_game"].get("layer") == "COACHED_GAME":
        pkg["coached_game"].update(note="THE coach read: ONE real coached game (integer final) with live timeout revisions. Not a probability source; probabilities come from the raw 1000-sim MC.")
    elif pkg["coached_game"]:
        pkg["coached_game"].update(note="ILLUSTRATION ONLY: one featured Court game, never a probability source")
    try:                                            # 2026-10-26: Kalshi odds next to every line (bookie_packet.py)
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from line_bookie import bookie_packet as BP
        BP.attach(pkg, "nba", pkt.get("home_name") or pkt.get("home"), pkt.get("away_name") or pkt.get("away"),
                  ("box_home", "box_away", "coached_game.lines_home", "coached_game.lines_away",
                   "coached_mc.box_home", "coached_mc.box_away"))
    except Exception as _e:                         # noqa: BLE001
        pkg["kalshi"] = {"error": str(_e)}
    from line_bookie import readiness_attach
    readiness_attach(pkg)
    path = inbox / f"line_bookie - basketball_{pkt['away_abbr']}_at_{pkt['home_abbr']}_{stamp}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(pkg, indent=1, default=str), encoding="utf-8")
    os.replace(tmp, path)
    return str(path)
