from datetime import datetime
"""Shot-context feature provenance for NBA and soccer.

Uses only fields that are actually present on local playbooks / match files.
Missing location, clock, pressure, tracking, and measured xG stay explicitly
neutral. Season zone averages are not per-shot tracking and are never labeled
as 360 completeness.

Public no-cost coverage, sourced this verification batch (2026-11-06):
- NBA ShotChartDetail: GET https://stats.nba.com/stats/shotchartdetail
  (documented in swar/nba_api shotchartdetail.md, fetched this batch). Columns
  include LOC_X, LOC_Y, SHOT_ZONE_*, PERIOD, MINUTES_REMAINING,
  SECONDS_REMAINING, GAME_DATE. Not closest-defender distance or shot clock.
- pbpstats (dblackrun/pbpstats, MIT; README fetched this batch): parses PBP
  from stats.nba.com and data.nba.com and adds lineup-on-floor plus possession
  start/end/score margin. pbpstats.com states NBA stats back to 2000-01.
  No local possession files were present, so RAPM/lineup impact stays disabled.
- Raw Second Spectrum / Hawk-Eye pose feeds remain licensee-only.
- Soccer: local shared match files have goals, shots, sot and no measured xG.
  StatsBomb open-data competitions.json (fetched this batch from
  raw.githubusercontent.com/statsbomb/open-data/master/data/competitions.json)
  lists Premier League 2015/2016 and 2003/2004 only — not current EPL.
  Other open seasons exist (e.g. Bundesliga 2023/2024, selected historical
  big-five seasons). A historical events file may be used only to validate
  measured-xG ingestion schema, never to fit current-league models.
"""
from pathlib import Path

NBA_ZONE_LABELS = (
    "Restricted Area", "Paint", "Paint (Non-RA)", "In The Paint (Non-RA)",
    "Mid-Range", "Mid Range", "Corner 3s", "Above the Break 3",
    "Above the Break 3s", "Backcourt",
)

NBA_AVAILABLE = (
    "season_zone_fgm_fga_fg_pct",
    "catch_shoot_season",
    "pull_up_season",
)

NBA_UNAVAILABLE = (
    "per_shot_loc_x",
    "per_shot_loc_y",
    "shot_clock",
    "closest_defender_distance",
    "dribbles_before_shot",
    "touch_time",
    "contest_or_pressure",
    "raw_tracking_second_spectrum",
    "raw_tracking_hawkeye",
    "per_shot_game_clock",  # not on local season zone tables
)

SOCCER_AVAILABLE = (
    "match_shots",
    "match_sot",
    "player_season_shots",
    "player_season_sot",
)

SOCCER_UNAVAILABLE = (
    "measured_xg",
    "shot_location",
    "shot_map",
    "body_part",
    "keeper_position",
    "freeze_frame_360",
    "pressure",
    "assisted_flag_per_shot",
)

PUBLIC_COVERAGE = {
    "nba_shotchartdetail": {
        "source": "https://stats.nba.com/stats/shotchartdetail",
        "docs_fetched": "https://raw.githubusercontent.com/swar/nba_api/master/docs/nba_api/stats/endpoints/shotchartdetail.md",
        "fields": ["LOC_X", "LOC_Y", "SHOT_ZONE_BASIC", "SHOT_ZONE_AREA", "SHOT_ZONE_RANGE",
                   "PERIOD", "MINUTES_REMAINING", "SECONDS_REMAINING", "SHOT_DISTANCE", "GAME_DATE"],
        "not_included": ["closest_defender_distance", "shot_clock", "raw_tracking"],
        "fetched_this_batch": True,
        "season_pulled": False,
        "note": "Endpoint and columns verified from nba_api docs this batch; no full-season scrape.",
    },
    "nba_pbpstats": {
        "source": "https://github.com/dblackrun/pbpstats",
        "docs_fetched": "https://raw.githubusercontent.com/dblackrun/pbpstats/master/README.md",
        "license": "MIT",
        "fields": ["lineup_on_floor", "possession_start_end", "score_margin", "how_previous_possession_ended",
                   "shot_zone_breakdowns"],
        "feeds": ["stats.nba.com", "data.nba.com"],
        "site": "https://www.pbpstats.com/",
        "site_note": "Public site states NBA stats going back to 2000-01.",
        "fetched_this_batch": True,
        "local_possession_rows": 0,
        "pipeline": "disabled_without_local_possession_data",
    },
    "nba_tracking_raw": {
        "source": "Second Spectrum / Hawk-Eye",
        "public": False,
        "note": "Raw tracking feeds are licensed; not fetched.",
    },
    "soccer_xg": {
        "local": "goals/shots/sot only; no measured xG on shared match files",
        "statsbomb_open_data": {
            "catalog": "https://raw.githubusercontent.com/statsbomb/open-data/master/data/competitions.json",
            "fetched_this_batch": True,
            "premier_league_open_seasons": ["2015/2016", "2003/2004"],
            "current_epl_in_open_data": False,
            "note": "Primary source is competitions.json itself, not a third-party recap.",
        },
        "no_broad_scrape": True,
        "no_paid_credentials": True,
    },
}

SEASON_ATTEMPT_EVIDENCE = 150.0


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def inspect_zones(zones):
    present = []
    attempts = makes = 0.0
    a3 = m3 = a2 = m2 = 0.0
    if not isinstance(zones, dict):
        return {
            "present": False,
            "zones": [],
            "attempts": 0.0,
            "zone_three_share": None,
            "source": None,
        }
    for name, row in zones.items():
        if not isinstance(row, dict):
            continue
        fga, fgm = _f(row.get("fga")), _f(row.get("fgm"))
        if fga is None:
            continue
        present.append(name)
        attempts += fga
        makes += fgm or 0.0
        if "3" in name:
            a3 += fga
            m3 += fgm or 0.0
        elif "Backcourt" not in name:
            a2 += fga
            m2 += fgm or 0.0
    share = (a3 / (a3 + a2)) if (a3 + a2) > 0 else None
    return {
        "present": bool(present),
        "zones": present,
        "attempts": attempts,
        "per_game_attempts": attempts,
        "attempt_units": "per_game_season_average",
        "makes": makes,
        "zone_three_attempts": a3,
        "zone_two_attempts": a2,
        "zone_three_share": None if share is None else round(share, 4),
        "source": "season_zone_averages" if present else None,
        "not_per_shot_locations": True,
        "not_season_totals_unless_multiplied_by_gp": True,
    }


def inspect_player(player_or_ss):
    """Inspect a player dict or a season_stats block."""
    p = player_or_ss or {}
    ss = p.get("season_stats") if isinstance(p.get("season_stats"), dict) else p
    sh = ss.get("shooting") if isinstance(ss.get("shooting"), dict) else {}
    if not sh and isinstance(p.get("shooting"), dict):
        sh = p["shooting"]
    zones = inspect_zones(sh.get("zones"))
    avg = ss.get("averages") if isinstance(ss.get("averages"), dict) else {}
    gp = _f(avg.get("gp") if avg else None)
    if gp is None:
        gp = _f(ss.get("gp"))
    if gp is None:
        gp = _f(p.get("gp"))
    zones["gp"] = gp
    if gp and gp > 0 and zones.get("attempts"):
        zones["season_attempts"] = round(float(zones["attempts"]) * float(gp), 3)
        zones["season_attempt_source"] = "per_game_zone_fga_times_gp"
    else:
        zones["season_attempts"] = None
        zones["season_attempt_source"] = "unavailable_no_gp" if zones.get("present") else None
    cs = sh.get("catch_shoot") if isinstance(sh.get("catch_shoot"), dict) else {}
    pu = sh.get("pull_up") if isinstance(sh.get("pull_up"), dict) else {}
    available = []
    if zones["present"]:
        available.append("season_zone_fgm_fga_fg_pct")
    if cs:
        available.append("catch_shoot_season")
    if pu:
        available.append("pull_up_season")
    return {
        "name": p.get("name"),
        "available": available,
        "unavailable": list(NBA_UNAVAILABLE),
        "zones": zones,
        "catch_shoot": {k: cs.get(k) for k in ("fgm", "fga", "fg_pct", "fg3m", "fg3a") if k in cs} if cs else None,
        "pull_up": {k: pu.get(k) for k in ("fgm", "fga", "fg_pct", "fg3m", "fg3a") if k in pu} if pu else None,
        "proxy_vs_measured": {
            "zones": "season_average_proxy" if zones["present"] else "missing_neutral",
            "location_clock_pressure": "unavailable_neutral",
        },
        "completeness": "season_zones_only_not_360",
        "zone_three_share": zones.get("zone_three_share"),
        "zone_attempts": zones.get("attempts") or 0.0,
    }


def three_attempt_share(ss, prior_att=150.0, current_tas=None, gp=None):
    """Diagnostic zone three-share. Does not apply an unvalidated engine shrink.

    Local zone FGA values are per-game averages. Thresholds such as 20 must be
    evaluated against season attempt evidence (per-game FGA x GP), not raw
    per-game totals. Existing _shot_split already uses zones x GP for an
    EV-neutral 3/2 make-rate split; this helper does not change tas.
    """
    info = inspect_player(ss)
    z = info["zones"]
    meta = {
        "source": "unavailable_neutral",
        "engine_apply": False,
        "attempt_units": z.get("attempt_units") or "per_game_season_average",
        "per_game_attempts": z.get("attempts") or 0.0,
        "gp": gp if gp is not None else z.get("gp"),
        "season_attempts": z.get("season_attempts"),
        "raw_zone_share": z.get("zone_three_share"),
        "double_count_avoided": "existing_shot_split_already_uses_zones_times_gp",
        **info,
    }
    if not z["present"] or (z.get("attempts") or 0) <= 0:
        meta["reason"] = "no_zone_attempts"
        return None, meta
    share = z.get("zone_three_share")
    if share is None:
        meta["reason"] = "no_zone_three_share"
        return None, meta
    gp_v = meta["gp"]
    if meta["season_attempts"] is None and gp_v:
        try:
            meta["season_attempts"] = round(float(z.get("attempts") or 0.0) * float(gp_v), 3)
            meta["season_attempt_source"] = "per_game_zone_fga_times_supplied_gp"
        except (TypeError, ValueError):
            meta["season_attempts"] = None
    n = meta.get("season_attempts")
    if n is None:
        meta["reason"] = "per_game_fga_without_gp_not_season_evidence"
        meta["source"] = "diagnostic_raw_zone_share_not_applied"
        return None, meta
    if n < SEASON_ATTEMPT_EVIDENCE:
        meta["reason"] = f"season_attempts_{n}_below_evidence_threshold_{SEASON_ATTEMPT_EVIDENCE}"
        meta["source"] = "insufficient_season_attempt_evidence"
        return None, meta
    meta["source"] = "season_zone_attempts_diagnostic_only"
    meta["attempts"] = n
    meta["reason"] = "diagnostic_only_not_applied_to_avoid_double_count_with_shot_split"
    return None, meta


def inspect_nba_game(home_pb, away_pb):
    players = []
    for side, pb in (("home", home_pb or {}), ("away", away_pb or {})):
        for p in pb.get("players") or []:
            row = inspect_player(p)
            row["side"] = side
            players.append(row)
    n_zones = sum(1 for r in players if "season_zone_fgm_fga_fg_pct" in r["available"])
    return {
        "sport": "nba",
        "n_players": len(players),
        "n_with_season_zones": n_zones,
        "available_fields": list(NBA_AVAILABLE),
        "unavailable_fields": list(NBA_UNAVAILABLE),
        "players": players,
        "public_coverage": PUBLIC_COVERAGE,
        "unfitted": list(NBA_UNAVAILABLE),
        "note": "Engine already uses zones for an EV-neutral 3P/2P make-rate split when present. Location/clock/pressure stay neutral.",
    }


def ingest_statsbomb_events(events, source_meta=None):
    """Validate StatsBomb-style shot events that carry measured xG.

    Historical schema check only. Does not fit or overwrite current-league models.
    """
    shots = []
    for ev in events or []:
        typ = ev.get("type")
        name = typ.get("name") if isinstance(typ, dict) else typ
        if name != "Shot":
            continue
        shot = ev.get("shot") if isinstance(ev.get("shot"), dict) else {}
        outcome = shot.get("outcome")
        body = shot.get("body_part")
        shots.append({
            "xg": shot.get("statsbomb_xg"),
            "location": ev.get("location"),
            "outcome": outcome.get("name") if isinstance(outcome, dict) else outcome,
            "body_part": body.get("name") if isinstance(body, dict) else body,
            "period": ev.get("period"),
            "minute": ev.get("minute"),
        })
    measured = [s for s in shots if s.get("xg") is not None]
    return {
        "status": "ok" if measured else "no_measured_xg",
        "n_events": len(events or []),
        "n_shots": len(shots),
        "n_with_measured_xg": len(measured),
        "schema_fields_seen": ["statsbomb_xg", "location", "period", "minute"] if shots else [],
        "fitted_current_leagues": False,
        "note": "Historical ingest validation only; not applied to current league models.",
        "source": source_meta,
    }


def inspect_soccer_side(stats=None, players=None):
    stats = stats or {}
    available = []
    if stats.get("shots") is not None:
        available.append("match_shots")
    if stats.get("sot") is not None:
        available.append("match_sot")
    player_shots = 0
    for p in players or []:
        ss = (p or {}).get("season_stats") or p or {}
        if ss.get("shots") is not None or (ss.get("shooting") or {}).get("shots") is not None:
            player_shots += 1
    if player_shots:
        available.append("player_season_shots")
    return {
        "available": available,
        "unavailable": list(SOCCER_UNAVAILABLE),
        "match_shots": stats.get("shots"),
        "match_sot": stats.get("sot"),
        "measured_xg": False,
        "proxy_xg_note": "Engine xG fields, when present, are simulated/proxy unless a measured source is attached.",
        "n_players_with_season_shots": player_shots,
    }


def inspect_soccer_match(home=None, away=None):
    return {
        "sport": "soccer",
        "home": inspect_soccer_side((home or {}).get("stats") or home, (home or {}).get("players")),
        "away": inspect_soccer_side((away or {}).get("stats") or away, (away or {}).get("players")),
        "available_fields": list(SOCCER_AVAILABLE),
        "unavailable_fields": list(SOCCER_UNAVAILABLE),
        "measured_xg": False,
        "public_coverage": PUBLIC_COVERAGE["soccer_xg"],
        "unfitted": list(SOCCER_UNAVAILABLE),
        "completeness": "match_shots_sot_only_not_360",
    }


def local_has_shot_files(root=None):
    root = Path(root or Path(__file__).resolve().parents[2])
    hints = []
    for rel in (
        "basketball/data/shots",
        "basketball/data/pbp",
        "soccer/data/_shared/shots",
        "soccer/data/_shared/xg",
    ):
        p = root / rel
        hints.append({"path": str(p), "exists": p.exists()})
    return hints


def parse_shot_day(value):
    if value in (None, ""):
        return None
    text = str(value).strip()
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) >= 8:
        try:
            return datetime.strptime(digits[:8], "%Y%m%d").date().isoformat()
        except ValueError:
            pass
    for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(text[:10], fmt).date().isoformat()
        except ValueError:
            continue
    return None


SHOTCHART_FIELDS = (
    "GAME_ID", "GAME_EVENT_ID", "PLAYER_ID", "PLAYER_NAME", "PERIOD",
    "MINUTES_REMAINING", "SECONDS_REMAINING", "SHOT_TYPE", "SHOT_ZONE_BASIC",
    "LOC_X", "LOC_Y", "SHOT_MADE_FLAG", "GAME_DATE",
)


def ingest_shot_chart_rows(rows, headers=None, source_meta=None):
    """Ingest ShotChartDetail-shaped rows. Diagnostic only; does not shrink tas."""
    mapped = []
    if headers and rows and rows and not isinstance(rows[0], dict):
        for raw in rows:
            if not isinstance(raw, (list, tuple)):
                continue
            mapped.append({headers[i]: raw[i] for i in range(min(len(headers), len(raw)))})
        rows = mapped
    n = n_date = n_xy = n_clock = n_zone = 0
    dates = []
    players = set()
    late = made = attempts = 0
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        n += 1
        day = parse_shot_day(row.get("GAME_DATE") or row.get("game_date") or row.get("date"))
        if day:
            n_date += 1
            dates.append(day)
        if row.get("LOC_X") is not None and row.get("LOC_Y") is not None:
            n_xy += 1
        if row.get("PERIOD") is not None and row.get("MINUTES_REMAINING") is not None:
            n_clock += 1
        if row.get("SHOT_ZONE_BASIC") not in (None, ""):
            n_zone += 1
        nm = row.get("PLAYER_NAME") or row.get("player")
        if nm:
            players.add(str(nm))
        try:
            attempts += 1
            made += int(row.get("SHOT_MADE_FLAG") or 0)
            mins = float(row.get("MINUTES_REMAINING") if row.get("MINUTES_REMAINING") is not None else 99)
            secs = float(row.get("SECONDS_REMAINING") if row.get("SECONDS_REMAINING") is not None else 99)
            if mins * 60 + secs <= 4:
                late += 1
        except (TypeError, ValueError):
            pass
    meta = dict(source_meta or {})
    return {
        "status": "ok" if n else "empty",
        "n_shots": n,
        "n_with_date": n_date,
        "n_with_xy": n_xy,
        "n_with_clock": n_clock,
        "n_with_zone": n_zone,
        "n_players": len(players),
        "date_min": min(dates) if dates else None,
        "date_max": max(dates) if dates else None,
        "late_clock_attempts": late,
        "fg_made": made,
        "schema_fields_seen": [k for k in SHOTCHART_FIELDS if n and any(
            (rows[0] if isinstance(rows[0], dict) else {}).get(k) is not None for _ in [0])],
        "engine_apply": False,
        "double_count_avoided": "existing_shot_split_already_uses_zones_times_gp",
        "historical_only": bool(meta.get("historical_only", True)),
        "not_current_feed": True,
        "source_meta": meta,
        "note": "Measured locations/clock are stored as dated diagnostics and are not applied as a second tas shrink.",
    }


def validate_historical_xg(events, source_meta=None):
    """Validate StatsBomb-shaped historical xG without treating it as current EPL."""
    out = ingest_statsbomb_events(events, source_meta=source_meta)
    out["historical_only"] = True
    out["not_current_epl"] = True
    out["engine_apply"] = False
    out["represented_as_live_current"] = False
    return out
