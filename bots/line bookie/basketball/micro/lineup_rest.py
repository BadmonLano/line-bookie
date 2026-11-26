# -*- coding: utf-8 -*-
"""Lineup minutes, schedule rest, and post-sim scorecard for the possession sim.

Odds are read only here, after a projection exists. Nothing in this module
changes pace, efficiency, or minutes from a betting line.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

import jengine as sim
import narrative

TEAM_MINUTES = 240.0

# Older end of the rotation, before the 240 rescale. Third game in four nights
# is a bit more than one back-to-back. The two are not stacked.
B2B_OLDER_MIN_MULT = 0.97     # 2026-10-26 calibrated: B2B 2nd night = 0.982 x avg (was 0.90)
THIRD_OLDER_MIN_MULT = 0.98   # 2026-10-26 calibrated: 28+ mpg players, 2023-26 logs: 3rd-in-4 = 0.998 x avg (was 0.84)
# A flat minute cut vanishes once weights are rescaled to 240, so a missing-age
# back-to-back is a small team efficiency haircut instead, and it is labeled.
B2B_NOAGE_EFF = 0.992
THIRD_NOAGE_EFF = 0.985

_CUP_MARKERS = (
    "nba cup",
    "emirates",
    "in-season tournament",
    "in season tournament",
)

ODDS_FILE_NAME = "nba_2026_playoffs.json"


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _nkey(s):
    return "".join(ch for ch in str(s).lower() if ch.isalnum())


def _tokens(name):
    skip = {"jr", "sr", "ii", "iii", "iv"}
    return [t for t in "".join(ch if ch.isalnum() else " " for ch in str(name).lower()).split()
            if t and t not in skip]


def _same_player(a, b) -> bool:
    if not a or not b:
        return False
    if _nkey(a) == _nkey(b):
        return True
    ta, tb = _tokens(a), _tokens(b)
    return bool(ta) and set(ta) == set(tb)


def _parse_day(value):
    """Calendar day of a date or ESPN UTC timestamp, on the EASTERN calendar (2026-10-17:
    the schedule stores UTC, so a 10 PM ET tip read as UTC was 'tomorrow' and rest/b2b
    checks found no game on the sim date)."""
    if value is None:
        return None
    text = et_day(value) if ("T" in str(value) and len(str(value)) > 10) else str(value)[:10]
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        return None


def _lineup_names(row):
    raw = None
    if isinstance(row, dict):
        raw = row.get("players")
        if raw is None:
            raw = row.get("group") or row.get("GROUP_NAME")
    if isinstance(raw, list):
        return [str(x) for x in raw if x]
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.split(" - ") if p.strip()]
        return parts
    return []


def _scaled(players, rotation, build_rotation):
    rows = build_rotation(players, rotation)
    return {p["name"]: round(float(p["gmin"]), 2) for p in rows}


def redistribute_out_minutes(players, sat_out, lineups):
    """Move an Out player's minutes toward teammates who share his lineups.

    Lineups are team.json ``lineups`` (5-man units from team_tracker --lineups).
    Player ``season_stats.on_off`` is team rating with him on vs off. It does not
    name teammates, so it is not used as a fake co-occurrence weight. No lineup
    rows -> proportional to existing minutes, and the caller must say so.
    """
    players = [dict(p) for p in players]
    usable = []
    for row in lineups or []:
        if not isinstance(row, dict):
            continue
        names = _lineup_names(row)
        mins = _f(row.get("min")) or 0.0
        if names and mins > 0:
            usable.append((names, mins))
    notes = []
    used_lineup = False
    used_fallback = False
    per_out = []
    for out in sat_out or []:
        name = out.get("name")
        lost = _f(out.get("min")) or 0.0
        if not name:
            continue
        if lost <= 0:
            per_out.append({"name": name, "season_min": 0.0, "method": "none"})
            notes.append(f"{name}: off the floor, no minutes on file to move")
            continue
        weights = {}
        for names, mins in usable:
            if not any(_same_player(name, n) for n in names):
                continue
            for n in names:
                if _same_player(name, n):
                    continue
                for p in players:
                    if _same_player(p.get("name"), n):
                        weights[p["name"]] = weights.get(p["name"], 0.0) + mins
                        break
        wsum = sum(weights.values())
        if wsum > 0:
            used_lineup = True
            method = "lineup_share"
            for p in players:
                add = lost * weights.get(p["name"], 0.0) / wsum
                if add:
                    p["min"] = (p.get("min") or 0.0) + add
        else:
            used_fallback = True
            method = "minutes_proportional_fallback"
            pool = [p for p in players if (p.get("min") or 0) > 0]
            psum = sum(p["min"] for p in pool)
            if psum > 0:
                for p in pool:
                    p["min"] = p["min"] + lost * (p["min"] / psum)
        per_out.append({"name": name, "season_min": round(lost, 2), "method": method,
                        "reason": out.get("reason"), "injury_status": out.get("injury_status")})
    if used_lineup and used_fallback:
        method = "mixed"
    elif used_lineup:
        method = "lineup_share"
    elif sat_out:
        method = "minutes_proportional_fallback"
    else:
        method = "none"
    return players, {
        "method": method,
        "fallback": used_fallback,
        "lineups_used": bool(usable) and used_lineup,
        "lineup_rows": len(usable),
        "out": per_out,
        "notes": notes,
    }


# ---- depth chart: next man up + position fit ------------------------------------------
SLOTS = ("PG", "SG", "SF", "PF", "C")
SLOT_GROUP = {"PG": "G", "SG": "G", "SF": "F", "PF": "F", "C": "C"}
POS_FIT = {("G", "G"): 1.0, ("F", "F"): 1.0, ("C", "C"): 1.0,
           ("G", "F"): 0.5, ("F", "G"): 0.5, ("F", "C"): 0.5, ("C", "F"): 0.5,
           ("G", "C"): 0.15, ("C", "G"): 0.15}
# 2026-11-01: an out man's minutes go to the next 3-4 by slot then position fit.
# One next man used to take 85% (Bona 40.1 on a 13.4 l5). Weights sum to 1.
DEPTH_INHERIT = 0.40
DEPTH_BACKUP_SHARE = 0.25
SPREAD_N = 4
SPREAD_W = (0.40, 0.25, 0.20, 0.15)


def _group(row=None, slot=None):
    if slot in SLOT_GROUP:
        return SLOT_GROUP[slot]
    if row:
        if row.get("depth_slot") in SLOT_GROUP:
            return SLOT_GROUP[row["depth_slot"]]
        pos = str(row.get("position") or "").upper()
        for ch in pos:
            if ch in "GFC":
                return ch
    return "F"


def _depth_slot_of(depth, name):
    best = None
    for s in SLOTS:
        for e in depth["slots"].get(s) or []:
            if _same_player(e.get("name"), name) and (best is None or e["rank"] < best[1]):
                best = (s, e["rank"])
    return best


def resolve_starters(players, depth):
    """Depth-chart starters among the players actually available. A missing starter's slot
    goes to the next man down THAT slot who is not already starting elsewhere."""
    active = [p for p in players if (p.get("min") or 0) > 0]

    def find(nm):
        return next((p for p in active if _same_player(p.get("name"), nm)), None)
    orig = depth.get("starters") or {}
    starters, used, inherit = {}, set(), []
    for s in SLOTS:
        o = orig.get(s)
        hit = find(o) if o else None
        if hit and hit["name"] not in used:
            starters[s] = hit["name"]; used.add(hit["name"])
    for s in SLOTS:
        if s in starters:
            continue
        o = orig.get(s)
        order = [e.get("name") for e in depth["slots"].get(s) or []]
        cand = [find(n) for n in order if n and not _same_player(n, o)]
        cand = [c for c in cand if c and c["name"] not in used]
        pick = cand[0] if cand else None
        if pick:
            starters[s] = pick["name"]; used.add(pick["name"])
            if o:
                inherit.append({"slot": s, "out": o, "next": pick["name"]})
    return starters, inherit


def _spread_receivers(players, depth, out_name, slot, grp):
    """Next 3-4 available bodies: same slot first, then position fit. Includes a
    zero-minute depth man so a listed next body can take a share instead of the
    minutes piling back onto the two guys who already play."""
    picked, seen = [], set()

    def add(p):
        if not p or not p.get("name") or _same_player(p.get("name"), out_name):
            return
        k = _nkey(p["name"])
        if k in seen:
            return
        seen.add(k)
        picked.append(p)

    if slot:
        order = [e.get("name") for e in (depth.get("slots") or {}).get(slot) or []]
        try:
            idx = next(i for i, n in enumerate(order) if _same_player(n, out_name))
            order = order[idx + 1:]
        except StopIteration:
            pass
        for n in order:
            add(next((p for p in players if _same_player(p.get("name"), n)), None))
            if len(picked) >= SPREAD_N:
                return picked
    rest = [p for p in players if p.get("name") and _nkey(p["name"]) not in seen
            and not _same_player(p.get("name"), out_name)]
    rest.sort(key=lambda p: (-POS_FIT.get((grp, _group(p)), 0.3), -(p.get("min") or 0.0)))
    for p in rest:
        add(p)
        if len(picked) >= SPREAD_N:
            break
    return picked[:SPREAD_N]


def depth_redistribute(players, sat_out, depth, full_rows=None):
    """Out player's minutes split across the next 3-4 by depth slot, then position fit.
    Same group 1.0, adjacent 0.5, guard<->center 0.15. No single next man takes 85%."""
    players = [dict(p) for p in players]
    starters, inherit = resolve_starters(players, depth)
    full = {(_nkey(r.get("name"))): r for r in (full_rows or [])}
    per_out, notes = [], []
    for out in sat_out or []:
        name = out.get("name")
        lost = _f(out.get("min")) or 0.0
        if not name:
            continue
        if lost <= 0:
            per_out.append({"name": name, "season_min": 0.0, "method": "none"})
            notes.append(f"{name}: off the floor, no minutes on file to move")
            continue
        sl = _depth_slot_of(depth, name)
        grp = _group(full.get(_nkey(name)), sl[0] if sl else None)
        receivers = _spread_receivers(players, depth, name, sl[0] if sl else None, grp)
        shares = []
        if receivers:
            weights = SPREAD_W[:len(receivers)]
            wsum = sum(weights) or 1.0
            for p, w in zip(receivers, weights):
                add = lost * w / wsum
                p["min"] = (p.get("min") or 0.0) + add
                shares.append({"name": p["name"], "gain": round(add, 2)})
            how = "depth_spread_3_4"
        else:
            pool = [p for p in players if (p.get("min") or 0) > 0]
            ws = sum((p.get("min") or 0.0) * POS_FIT.get((grp, _group(p)), 0.3) for p in pool)
            if ws > 0:
                for p in pool:
                    add = lost * ((p.get("min") or 0.0) * POS_FIT.get((grp, _group(p)), 0.3)) / ws
                    p["min"] = p["min"] + add
                    shares.append({"name": p["name"], "gain": round(add, 2)})
            how = "position_fit_fallback" if shares else "none"
        nxt = shares[0]["name"] if shares else None
        gain = shares[0]["gain"] if shares else 0.0
        per_out.append({"name": name, "season_min": round(lost, 2), "method": how,
                        "slot": sl[0] if sl else None, "group": grp,
                        "next_man": nxt, "next_gain": gain, "spread": shares,
                        "reason": out.get("reason"), "injury_status": out.get("injury_status")})
    for p in players:
        p["depth_start"] = p["name"] in set(starters.values())
    return players, {
        "method": "depth_chart" if sat_out else "none",
        "fallback": False, "lineups_used": False, "lineup_rows": 0,
        "depth_source": depth.get("source"), "depth_fetched_at": depth.get("fetched_at"),
        "starters": starters, "inherit": inherit,
        "out": per_out, "notes": notes,
    }


def rest_status(schedule, game_date):
    """Back-to-back = a stored game yesterday or tomorrow. Third in four = 3 games
    on the stored schedule inside the four nights ending on game_date. No invented games.
    """
    day = _parse_day(game_date)
    if day is None:
        return {"applied": False, "reason": "no game date; rest skipped"}
    dated = []
    for g in schedule or []:
        if isinstance(g, dict):
            dt = _parse_day(g.get("date"))
            if dt:
                dated.append(dt)
    dset = set(dated)
    nearby = sorted(dt.isoformat() for dt in dset if abs((dt - day).days) <= 4)
    if day not in dset:
        return {
            "applied": False,
            "reason": "no stored game on this date for this team; rest skipped",
            "game_date": day.isoformat(),
            "nearby": nearby,
        }
    b2b = (day - timedelta(days=1)) in dset or (day + timedelta(days=1)) in dset
    window = sorted(dt.isoformat() for dt in dset if 0 <= (day - dt).days <= 3)
    third = len(window) >= 3
    base = {
        "game_date": day.isoformat(),
        "nearby": nearby,
        "window": window,
        "back_to_back": b2b,
        "third_in_four": third,
    }
    if not b2b and not third:
        base.update({
            "applied": False,
            "reason": "not a back-to-back and not a third game in four nights",
        })
        return base
    base.update({
        "applied": True,
        "kind": "third_in_four" if third else "back_to_back",
        "reason": "third game in four nights" if third else "back-to-back (game yesterday or tomorrow)",
    })
    return base


def apply_rest(players, schedule, game_date, rotation):
    players = [dict(p) for p in players]
    status = rest_status(schedule, game_date)
    status["rest_eff_mult"] = 1.0
    status["older_cut"] = []
    status["age_note"] = None
    if not status.get("applied"):
        return players, status
    kind = status["kind"]
    min_mult = THIRD_OLDER_MIN_MULT if kind == "third_in_four" else B2B_OLDER_MIN_MULT
    noage_eff = THIRD_NOAGE_EFF if kind == "third_in_four" else B2B_NOAGE_EFF
    pool = [p for p in players if (p.get("min") or 0) > 0]
    pool.sort(key=lambda p: -(p.get("min") or 0))
    # Uncapped regular season still rests the top 10, not the 15th man.
    cap = int(rotation) if rotation else 10
    pool = pool[:cap]
    known = [p for p in pool if _f(p.get("age")) is not None]
    need = max(3, int(round(0.6 * len(pool)))) if pool else 3
    if len(known) < need:
        status["rest_eff_mult"] = noage_eff
        status["age_note"] = (
            "age missing on the rotation; small team-wide rest haircut on efficiency, "
            "minute shares unchanged"
        )
        status["method"] = "team_wide_no_age"
        return players, status
    ages = [_f(p.get("age")) for p in known]
    ages_sorted = sorted(ages)
    mid = ages_sorted[len(ages_sorted) // 2]
    # Even count: median is the lower of the two middle values so the older half is cut.
    if len(ages_sorted) % 2 == 0:
        mid = ages_sorted[len(ages_sorted) // 2 - 1]
    older = []
    missing = [p.get("name") for p in pool if _f(p.get("age")) is None]
    for p in players:
        if p not in pool and not any(x is p for x in pool):
            # pool holds the same dicts
            pass
        if not any(x is p for x in pool):
            continue
        age = _f(p.get("age"))
        if age is None:
            continue
        if age > mid:
            p["min"] = (p.get("min") or 0.0) * min_mult
            older.append({"name": p.get("name"), "age": age, "mult": min_mult})
    if not older:
        status["rest_eff_mult"] = noage_eff
        status["age_note"] = (
            "ages do not separate an older end; small team-wide rest haircut on efficiency, "
            "minute shares unchanged"
        )
        status["method"] = "team_wide_no_age_split"
        status["median_age"] = mid
        return players, status
    status["method"] = "older_end"
    status["median_age"] = mid
    status["older_cut"] = older
    status["age_missing"] = missing
    if missing:
        status["age_note"] = "players without age were not treated as older: " + ", ".join(missing)
    return players, status


def prepare_minutes(pb, *, game_date, rotation, build_rotation):
    """Absence redistribution, then rest. Returns a shallow copy of the playbook."""
    if not isinstance(pb, dict):
        return pb
    # PLAYER SLIDERS (2026-10-30, player_sliders.py): per-player tune (injury body part, injury-prone,
    # tags, recent form) folded into the blended rows BEFORE minutes are built, so build_rotation's
    # 240 renormalisation hands lost minutes to teammates. Never breaks a sim.
    try:
        import player_sliders as PSL
        pb = PSL.apply(pb, game_date)
    except Exception:                                # noqa: BLE001
        pass
    players = [dict(p) for p in (pb.get("players") or [])]
    sat = list(pb.get("sat_out") or [])
    ghosts = []
    for s in sat:
        lost = _f(s.get("min")) or 0.0
        if s.get("name") and lost > 0:
            ghosts.append({"name": s["name"], "min": lost, "usg": 0.01, "reb": 0.0, "ast": 0.0, "ts": 0.5})
    before = _scaled(players + ghosts, rotation, build_rotation)
    if pb.get("depth") and (pb["depth"].get("slots")):
        adjusted, absence = depth_redistribute(players, sat, pb["depth"], pb.get("full_players"))
    else:
        adjusted, absence = redistribute_out_minutes(players, sat, pb.get("lineups") or [])
    after_abs = _scaled(adjusted, rotation, build_rotation)
    gained = []
    names = set(before) | set(after_abs)
    for name in names:
        b = before.get(name, 0.0)
        a = after_abs.get(name, 0.0)
        if abs(a - b) < 0.05 and name in after_abs:
            continue
        gained.append({
            "name": name,
            "gmin_before": b,
            "gmin_after": a,
            "delta": round(a - b, 2),
            "out": name not in after_abs,
        })
    gained.sort(key=lambda r: -r["delta"])
    out_rows = []
    for o in absence.get("out") or []:
        out_rows.append({
            **o,
            "gmin_before": before.get(o["name"], 0.0),
            "gmin_after": after_abs.get(o["name"], 0.0),
        })
    absence["out"] = out_rows
    absence["gained"] = [g for g in gained if g["delta"] > 0.05][:8]
    absence["lost_floor"] = [g for g in gained if g.get("out")]
    rested, rest = apply_rest(adjusted, pb.get("schedule") or [], game_date, rotation)
    # RETURNERS (narrative item 5): 30+ days out or a restriction headline -> min_cap 26 for
    # games 1-3 back, 30 for 4-6. build_rotation -> roster_adjust.cap_minutes enforces it and
    # hands the excess to uncapped teammates. A tighter overrides.json cap wins.
    returner_caps = {}
    try:
        returner_caps = narrative.returner_caps(pb.get("folder"), game_date) if pb.get("folder") and game_date else {}
    except Exception:                                # noqa: BLE001
        returner_caps = {}
    capped = []
    for p in rested:
        cap = returner_caps.get(p.get("name"))
        if cap is not None:
            old_cap = p.get("min_cap")
            p["min_cap"] = float(cap) if old_cap is None else min(float(old_cap), float(cap))
            capped.append({"name": p.get("name"), "cap": p["min_cap"]})
    # LOAD (2026-10-19): per-player distance/minutes load vs his own norm -> fatigue meter
    load = {"on": False, "players": []}
    try:
        import bb_load as BL
        load = BL.annotate(rested, game_date, rest)
    except Exception as e:                           # noqa: BLE001 - never break a sim for it
        load = {"on": False, "players": [], "note": f"load error: {type(e).__name__}"}
    out = dict(pb)
    out["players"] = rested
    # FATIGUE (2026-10-17): travel, time zones, 4-in-6, altitude on top of b2b/3-in-4 rest
    fat = {"applied": False, "eff_mult": 1.0}
    try:
        import fatigue as FAT
        fat = FAT.fatigue(pb.get("schedule") or [], pb.get("abbrev") or "", game_date)
    except Exception as e:                           # noqa: BLE001 - never break a sim for it
        fat = {"applied": False, "eff_mult": 1.0, "note": f"fatigue error: {type(e).__name__}"}
    out["rest_eff_mult"] = ((rest.get("rest_eff_mult") or 1.0) * float(fat.get("eff_mult") or 1.0)
                            * float((pb.get("player_sliders") or {}).get("team_eff_mult") or 1.0))
    out["fatigue"] = fat
    out["minutes_report"] = {"absence": absence, "rest": rest, "fatigue": fat, "game_date": game_date,
                             "returner_caps": capped, "load": load,
                             "sliders": pb.get("player_sliders")}
    return out


def team_blob(folder):
    data = sim._load_json(sim.team_dir(folder) / "team.json", default={})
    return data if isinstance(data, dict) else {}


def next_matchup_date(home, away, on_or_after=None):
    """Earliest stored game between these two teams on or after `on_or_after`.

    None if the stored schedule has no such game. Does not invent a date.
    """
    if on_or_after is None:
        start = datetime.now(narrative.ET).date()
    else:
        start = _parse_day(on_or_after)
        if start is None:
            return None
    home_ab = str(team_blob(home).get("abbrev") or "").upper()
    away_ab = str(team_blob(away).get("abbrev") or "").upper()
    cands = []

    def scan(folder, opp_abbrev):
        if not opp_abbrev:
            return
        for g in team_blob(folder).get("schedule") or []:
            if not isinstance(g, dict):
                continue
            if str(g.get("opponent") or "").upper() != opp_abbrev:
                continue
            day = _parse_day(g.get("date"))
            if day and day >= start:
                cands.append(day)

    scan(home, away_ab)
    scan(away, home_ab)
    if not cands:
        return None
    return min(cands).isoformat()


def next_team_game(folder, on_or_after=None):
    if on_or_after is None:
        start = datetime.now(narrative.ET).date()
    else:
        start = _parse_day(on_or_after) or datetime.now(narrative.ET).date()
    cands = []
    for g in team_blob(folder).get("schedule") or []:
        if not isinstance(g, dict):
            continue
        day = _parse_day(g.get("date"))
        if day and day >= start:
            cands.append((day, g))
    if not cands:
        return None
    day, g = min(cands, key=lambda x: x[0])
    return {
        "date": day.isoformat(),
        "opponent": g.get("opponent"),
        "home_away": g.get("home_away"),
        "back_to_back": g.get("back_to_back"),
        "rest_days": g.get("rest_days"),
        "season_type": g.get("season_type"),
        "short_name": g.get("short_name"),
    }


def et_day(iso):
    """Eastern calendar date (YYYY-MM-DD) of an ESPN UTC timestamp like '2026-12-16T00:30Z'.
    The schedule stores UTC, so a 7:30 PM ET tip is already 'tomorrow' in its first 10 chars.
    US DST rule computed directly (no tzdata needed on Windows). Plain dates pass through."""
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    s = str(iso or "")
    if len(s) <= 10 or "T" not in s:
        return s[:10]
    try:
        d = _dt.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return s[:10]
    if d.tzinfo is None:
        d = d.replace(tzinfo=_tz.utc)
    d = d.astimezone(_tz.utc)
    y = d.year
    mar1, nov1 = _dt(y, 3, 1, tzinfo=_tz.utc), _dt(y, 11, 1, tzinfo=_tz.utc)
    dst_start = mar1 + _td(days=(6 - mar1.weekday()) % 7 + 7, hours=7)     # 2nd Sun Mar, 2am EST = 07:00Z
    dst_end = nov1 + _td(days=(6 - nov1.weekday()) % 7, hours=6)           # 1st Sun Nov, 2am EDT = 06:00Z
    off = -4 if dst_start <= d < dst_end else -5
    return (d + _td(hours=off)).date().isoformat()


def schedule_says_cup(folder, game_date) -> bool:
    day = et_day(game_date)
    if not day:
        return False
    for g in team_blob(folder).get("schedule") or []:
        if not isinstance(g, dict):
            continue
        # Eastern date, not the UTC prefix (2026-10-17 fix: late ET tips matched the wrong day)
        if et_day(g.get("date")) != day:
            continue
        text = " ".join(str(v).lower() for v in g.values() if isinstance(v, str))
        if any(m in text for m in _CUP_MARKERS):
            return True
    return False


def odds_path():
    return sim.KALSHI_DIR / "odds" / ODDS_FILE_NAME


def closing_path():
    return getattr(sim, "LOGS_DIR", sim.BASKETBALL_DIR) / "closing_lines.jsonl"


def lookup_line(home, away):
    """Read the on-disk odds file only. No fetch. Multiple undated series games
    are not collapsed into one line.
    """
    path = odds_path()
    data = sim._load_json(path, default={})
    games = data.get("games") if isinstance(data, dict) else None
    hits = []
    if isinstance(games, list):
        for g in games:
            if not isinstance(g, dict):
                continue
            if {g.get("home"), g.get("away")} == {home, away}:
                hits.append(g)
    source = f"odds/{ODDS_FILE_NAME}"
    if len(hits) == 1:
        g = hits[0]
        if g.get("home") == home:
            spread_home = _f(g.get("spread_home"))
        else:
            sp = _f(g.get("spread_home"))
            spread_home = None if sp is None else -sp
        return {
            "line": {"spread_home": spread_home, "total": _f(g.get("total")),
                     "spread_text": g.get("spread")},
            "source_file": source,
            "note": "one matching game in the odds file",
        }
    if len(hits) > 1:
        return {
            "line": None,
            "source_file": source,
            "note": (
                f"no single line; {source} has {len(hits)} undated games for this pair "
                "(not picking one, not fetching)"
            ),
        }
    return {
        "line": None,
        "source_file": source,
        "note": f"no line; {source} has no game for this pair (not fetching)",
    }


def scorecard(home, away, result):
    """Compare a finished projection to the disk line. Does not alter the projection."""
    found = lookup_line(home, away)
    margin = ((result.get("margin") or {}).get("mean"))
    total = ((result.get("total") or {}).get("mean"))
    model_spread = None if margin is None else round(-float(margin), 1)
    card = {
        "home": home,
        "away": away,
        "model_spread_home": model_spread,
        "model_total": total,
        "model_home_mean": (result.get("home") or {}).get("mean"),
        "model_away_mean": (result.get("away") or {}).get("mean"),
        "line": found.get("line"),
        "source_file": found.get("source_file"),
        "note": found.get("note"),
        "edge": None,
    }
    line = found.get("line") or {}
    if line:
        edge = {}
        if line.get("total") is not None and total is not None:
            edge["total"] = {
                "model": total,
                "market": line["total"],
                "lean": "over" if total > line["total"] else "under",
                "diff": round(float(total) - float(line["total"]), 1),
            }
        if line.get("spread_home") is not None and model_spread is not None:
            edge["spread"] = {
                "model_home": model_spread,
                "market_home": line["spread_home"],
                "diff": round(float(model_spread) - float(line["spread_home"]), 1),
            }
        card["edge"] = edge or None
    return card


def format_scorecard(card) -> str:
    if not card or not card.get("line"):
        return f"  SCORECARD: {card.get('note') if card else 'no line'}"
    edge = card.get("edge") or {}
    sp = edge.get("spread") or {}
    tot = edge.get("total") or {}
    return (
        f"  SCORECARD: proj spread(home) {card.get('model_spread_home')} vs line {sp.get('market_home')} "
        f"edge {sp.get('diff')} | proj total {card.get('model_total')} vs line {tot.get('market')} "
        f"edge {tot.get('diff')} | {card.get('source_file')}"
    )


def append_closing_line(home, away, game_date, result, card):
    """Append one JSON object. Never deletes prior lines. line is null when no line is on disk."""
    line = card.get("line") if card else None
    now = datetime.now(narrative.ET).isoformat(timespec="seconds")
    record = {
        "date": game_date,
        "teams": {"home": home, "away": away},
        "source_file": (card or {}).get("source_file"),
        "spread": None if not line else line.get("spread_home"),
        "total": None if not line else line.get("total"),
        "line": line,
        "sim_means": {
            "home": (result.get("home") or {}).get("mean"),
            "away": (result.get("away") or {}).get("mean"),
            "total": (result.get("total") or {}).get("mean"),
            "margin": (result.get("margin") or {}).get("mean"),
        },
        "edge": (card or {}).get("edge"),
        "timestamp": now,
        "timezone": "America/New_York",
    }
    path = closing_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record
