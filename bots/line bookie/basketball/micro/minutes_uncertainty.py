"""Learned minutes / lineup uncertainty from dated game logs.

Uses only logs strictly before the declared as-of / game date. Missing or
undated logs are an explicit fallback, never labeled learned. Does not fetch
data, place bets, or run extra coaching.
"""
import json
from datetime import datetime
from pathlib import Path
from statistics import pstdev

TEAM_MINUTES = 240.0
MAX_MIN = 42.0
K_SHRINK = 8.0
ROLE_PRIORS = {
    "starter": 32.0,
    "starting": 32.0,
    "sixth": 22.0,
    "bench": 16.0,
    "rotation": 16.0,
    "deep": 8.0,
    "reserve": 6.0,
    "two-way": 6.0,
}


def parse_day(value):
    if value in (None, "", "unknown"):
        return None
    if isinstance(value, datetime):
        return value.date()
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    text = text.replace(" ET", "").strip()
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        pass
    digits = "".join(ch for ch in text[:10] if ch.isdigit())
    if len(digits) == 8:
        try:
            return datetime.strptime(digits, "%Y%m%d").date()
        except ValueError:
            pass
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(text[:10], fmt).date()
        except ValueError:
            continue
    return None


def historical_logs(player, as_of):
    """Return (rows_before_cutoff, n_future_excluded). Undated rows are dropped."""
    logs = []
    for key in ("game_logs", "match_logs", "logs"):
        xs = (player or {}).get(key)
        if isinstance(xs, list):
            logs = xs
            break
    cutoff = parse_day(as_of)
    kept, leaked = [], 0
    for row in logs:
        if not isinstance(row, dict):
            continue
        day = parse_day(row.get("date") or row.get("game_date") or row.get("when"))
        if day is None:
            continue
        if cutoff is not None and day >= cutoff:
            leaked += 1
            continue
        kept.append(row)
    return kept, leaked


def role_prior(player):
    role = str((player or {}).get("role") or (player or {}).get("depth_slot") or "").lower()
    if (player or {}).get("depth_start"):
        return ROLE_PRIORS["starter"]
    for key, prior in ROLE_PRIORS.items():
        if key in role:
            return prior
    try:
        season_min = float(((player or {}).get("min") or 0) or 0)
    except (TypeError, ValueError):
        season_min = 0.0
    if season_min >= 28:
        return ROLE_PRIORS["starter"]
    if season_min >= 18:
        return ROLE_PRIORS["bench"]
    if season_min >= 8:
        return ROLE_PRIORS["deep"]
    return ROLE_PRIORS["bench"]


def _minutes_from_row(row):
    if row.get("dnp") is True:
        return 0.0
    status = str(row.get("status") or row.get("injury_status") or "").strip().upper()
    if status in ("DNP", "OUT", "INACTIVE", "NWT", "DND"):
        return 0.0
    try:
        return float(row.get("min"))
    except (TypeError, ValueError):
        return None


def learn_player(player, as_of):
    name = (player or {}).get("name")
    prior = role_prior(player)
    if parse_day(as_of) is None:
        return {
            "name": name, "method": "fallback_not_learned",
            "reason": "missing_as_of_cutoff",
            "mean": prior, "sd": 6.0, "n": 0, "p_dnp": 0.0,
            "prior": prior, "leaked_excluded": 0,
        }
    logs, leaked = historical_logs(player, as_of)
    mins = []
    dnps = 0
    for row in logs:
        mv = _minutes_from_row(row)
        if mv is None:
            continue
        if mv <= 0:
            dnps += 1
            mins.append(0.0)
        else:
            mins.append(mv)
    n = len(mins)
    if n == 0:
        return {
            "name": name, "method": "fallback_not_learned",
            "reason": "no_dated_game_logs_before_cutoff",
            "mean": prior, "sd": 6.0, "n": 0, "p_dnp": 0.0,
            "prior": prior, "leaked_excluded": leaked,
        }
    emp = sum(mins) / n
    mean = (n * emp + K_SHRINK * prior) / (n + K_SHRINK)
    sd = max(2.0, pstdev(mins) if n > 1 else 6.0)
    method = "learned_shrinkage" if n >= 3 else "shrinkage_sparse"
    return {
        "name": name, "method": method, "mean": round(mean, 3), "sd": round(sd, 3),
        "n": n, "p_dnp": round(dnps / n, 4), "empirical": round(emp, 3),
        "prior": prior, "leaked_excluded": leaked,
    }


def learn_soccer_player(player, as_of):
    """XI / rotation probability only when dated match logs exist."""
    name = (player or {}).get("name")
    if parse_day(as_of) is None:
        return {
            "name": name, "method": "fallback_not_learned",
            "reason": "missing_as_of_cutoff", "p_start": None, "n": 0,
        }
    logs, leaked = historical_logs(player, as_of)
    if logs:
        starts = 0
        apps = 0
        for row in logs:
            started = row.get("start")
            if started is None:
                started = row.get("started")
            mins = _minutes_from_row(row)
            if started or (mins is not None and mins > 0):
                apps += 1
            if started is True or str(started).lower() in ("1", "yes", "starter"):
                starts += 1
        if apps:
            return {
                "name": name, "method": "learned_start_rate",
                "p_start": round(starts / apps, 4), "n": apps,
                "starts": starts, "leaked_excluded": leaked,
            }
    ss = (player or {}).get("season_stats") or {}
    if ss.get("starts") is not None or ss.get("appearances") is not None:
        return {
            "name": name, "method": "fallback_not_learned",
            "reason": "season_aggregates_have_no_dated_cutoff",
            "p_start": None, "season_starts": ss.get("starts"),
            "season_apps": ss.get("appearances"),
            "season_minutes": ss.get("minutes"),
            "leaked_excluded": leaked,
            "note": "Season totals are context only and are not a learned pretip start probability.",
        }
    return {
        "name": name, "method": "fallback_not_learned",
        "reason": "no_dated_match_logs", "p_start": None, "n": 0,
        "leaked_excluded": leaked,
    }


def _status_out(player):
    status = str((player or {}).get("injury_status") or (player or {}).get("status") or "").strip().lower()
    if (player or {}).get("out") is True:
        return True
    return status in ("out", "inactive", "of", "nwt", "suspended")


def sample_team(rng, learned_rows, roster, team_minutes=TEAM_MINUTES):
    """Sample one schedule of minutes. OUT/DNP stay 0; others fill to team_minutes under caps."""
    by = {r.get("name"): r for r in learned_rows or []}
    out, forced, caps = {}, set(), {}
    for p in roster or []:
        name = p.get("name")
        if not name:
            continue
        if _status_out(p):
            out[name] = 0.0
            forced.add(name)
            continue
        rec = by.get(name) or {"mean": role_prior(p), "sd": 6.0, "p_dnp": 0.0}
        cap = p.get("min_cap")
        if cap is not None:
            try:
                caps[name] = min(MAX_MIN, float(cap))
            except (TypeError, ValueError):
                caps[name] = MAX_MIN
        else:
            caps[name] = MAX_MIN
        p_dnp = float(rec.get("p_dnp") or 0.0)
        if p_dnp > 0 and rng.random() < p_dnp:
            out[name] = 0.0
            forced.add(name)
            continue
        mu = float(rec.get("mean") or role_prior(p))
        sd = float(rec.get("sd") or 6.0)
        val = mu + rng.gauss(0.0, sd)
        val = max(0.0, min(caps[name], val))
        out[name] = val
    free = [k for k in out if k not in forced]
    tot = sum(out[k] for k in free)
    if free and tot > 0:
        scale = float(team_minutes) / tot
        for k in free:
            out[k] = min(caps.get(k, MAX_MIN), out[k] * scale)
        for _ in range(10):
            leftover = float(team_minutes) - sum(out[k] for k in free)
            uncapped = [k for k in free if out[k] < caps.get(k, MAX_MIN) - 1e-9]
            if abs(leftover) < 0.05 or not uncapped:
                break
            add = leftover / len(uncapped)
            for k in uncapped:
                out[k] = min(caps.get(k, MAX_MIN), max(0.0, out[k] + add))
    for k in out:
        out[k] = round(out[k], 3)
    return out


def _index_players(*groups):
    by = {}
    for group in groups:
        for p in group or []:
            if isinstance(p, dict) and p.get("name"):
                by.setdefault(p["name"], p)
                if not by[p["name"]].get("game_logs") and p.get("game_logs"):
                    by[p["name"]] = p
    return list(by.values())



def _nkey(name):
    return " ".join(str(name or "").casefold().split())


DEFAULT_PRIOR_HEADERS = ["PLAYER_ID", "PLAYER_NAME", "TEAM_ABBREVIATION", "GAME_DATE", "MIN", "PTS"]
_PRIOR_CACHE = None


def _log_richness(row):
    return sum(1 for k in ("min", "pts", "starter", "source", "reb", "ast") if (row or {}).get(k) not in (None, ""))


def _row_to_prior_log(row, headers, season, source, fetched, filename):
    if isinstance(row, (list, tuple)):
        mapped = {headers[i]: row[i] for i in range(min(len(headers), len(row)))}
        return _row_to_prior_log(mapped, headers, season, source, fetched, filename)
    if not isinstance(row, dict):
        return None
    name = row.get("PLAYER_NAME") or row.get("player") or row.get("name")
    day = parse_day(row.get("GAME_DATE") or row.get("date") or row.get("game_date"))
    mins = row.get("MIN") if row.get("MIN") is not None else row.get("min")
    if not name or day is None:
        return None
    try:
        mv = float(mins)
    except (TypeError, ValueError):
        return None
    pts = row.get("PTS") if row.get("PTS") is not None else row.get("pts")
    try:
        pts = float(pts) if pts is not None else None
    except (TypeError, ValueError):
        pts = None
    return {
        "name": name,
        "date": day.isoformat(),
        "min": mv,
        "pts": pts,
        "team": row.get("TEAM_ABBREVIATION") or row.get("team"),
        "nba_player_id": row.get("PLAYER_ID") or row.get("nba_player_id"),
        "starter": row.get("starter"),
        "source": source or "stats.nba.com leaguegamelog",
        "source_file": filename,
        "source_time": fetched,
        "season": season,
    }


def load_prior_gamelogs(priors_dir=None):
    """Index local stats.nba.com leaguegamelog exports. No network."""
    global _PRIOR_CACHE
    root = Path(priors_dir) if priors_dir else Path(__file__).resolve().parents[2] / "basketball" / "data" / "priors"
    key = str(root)
    if _PRIOR_CACHE and _PRIOR_CACHE.get("root") == key:
        return _PRIOR_CACHE
    index, sources = {}, []
    if root.is_dir():
        for path in sorted(root.glob("gamelogs_*.json")):
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(doc, dict):
                continue
            headers = list(doc.get("headers") or DEFAULT_PRIOR_HEADERS)
            season = doc.get("season") or path.stem.replace("gamelogs_", "")
            source = doc.get("source") or "stats.nba.com leaguegamelog"
            fetched = doc.get("fetched_at")
            n = 0
            for row in doc.get("rows") or []:
                rec = _row_to_prior_log(row, headers, season, source, fetched, path.name)
                if rec is None:
                    continue
                index.setdefault(_nkey(rec["name"]), []).append(rec)
                pid = rec.get("nba_player_id")
                if pid not in (None, ""):
                    index.setdefault(f"id:{pid}", []).append(rec)
                n += 1
            sources.append({
                "file": path.name, "season": season, "source": source,
                "source_time": fetched, "n_rows": n,
            })
    _PRIOR_CACHE = {"root": key, "index": index, "sources": sources}
    return _PRIOR_CACHE


def merge_dated_logs(*groups):
    by_day = {}
    for group in groups:
        for row in group or []:
            if not isinstance(row, dict):
                continue
            day = parse_day(row.get("date") or row.get("game_date") or row.get("GAME_DATE") or row.get("when"))
            if day is None:
                continue
            rec = dict(row)
            rec["date"] = day.isoformat()
            prev = by_day.get(day)
            if prev is None or _log_richness(rec) >= _log_richness(prev):
                by_day[day] = rec
    return [by_day[k] for k in sorted(by_day)]


def enrich_player_with_shared_logs(player, index=None):
    """Attach de-duplicated dated logs from the player file and shared priors."""
    player = dict(player or {})
    own = []
    for key in ("game_logs", "match_logs", "logs"):
        xs = player.get(key)
        if isinstance(xs, list):
            own = xs
            break
    extras = []
    if index:
        extras = list(index.get(_nkey(player.get("name"))) or [])
        pid = player.get("nba_id") or player.get("nba_player_id")
        if pid not in (None, ""):
            extras = extras or list(index.get(f"id:{pid}") or [])
    merged = merge_dated_logs(own, extras)
    player["game_logs"] = merged
    player["_log_sources"] = {
        "n_player_file": sum(1 for r in own if isinstance(r, dict) and parse_day(r.get("date") or r.get("game_date") or r.get("when"))),
        "n_shared_priors": len(extras),
        "n_merged": len(merged),
    }
    return player


def evaluate_minutes_holdout(player, train_cutoff, holdout_end=None):
    """Shrinkage fit before train_cutoff vs later dated minutes. No accuracy claim."""
    rec = learn_player(player, train_cutoff)
    cutoff = parse_day(train_cutoff)
    end = parse_day(holdout_end) if holdout_end else None
    held = []
    for row in (player or {}).get("game_logs") or []:
        if not isinstance(row, dict):
            continue
        day = parse_day(row.get("date") or row.get("game_date") or row.get("when"))
        if day is None or cutoff is None or day < cutoff:
            continue
        if end is not None and day >= end:
            continue
        mv = _minutes_from_row(row)
        if mv is None:
            continue
        held.append(mv)
    out = {
        "n_train": rec.get("n") or 0,
        "n_heldout": len(held),
        "train_method": rec.get("method"),
        "predicted_mean": rec.get("mean"),
        "accuracy_improvement_claimed": False,
        "causal_claim": False,
    }
    if rec.get("method") == "fallback_not_learned" or not held:
        out["status"] = "insufficient_holdout"
        out["reason"] = rec.get("reason") or "no_heldout_minutes"
        return out
    pred = float(rec["mean"])
    mae = sum(abs(a - pred) for a in held) / len(held)
    out.update({
        "status": "ok",
        "mae_minutes": round(mae, 3),
        "heldout_mean": round(sum(held) / len(held), 3),
        "note": "Sensitivity of shrunk historical minutes vs later games only; not an engine accuracy claim.",
    })
    return out


def prepare_game(home_roster, away_roster, as_of=None, home_players=None, away_players=None,
                 enabled=True, attach_shared_priors=True, priors_dir=None):
    shared = load_prior_gamelogs(priors_dir) if attach_shared_priors else {"index": {}, "sources": []}
    index = shared.get("index") or {}
    homes = [enrich_player_with_shared_logs(p, index) for p in _index_players(home_roster, home_players)]
    aways = [enrich_player_with_shared_logs(p, index) for p in _index_players(away_roster, away_players)]
    home_l = [learn_player(p, as_of) for p in homes]
    away_l = [learn_player(p, as_of) for p in aways]
    learned_n = sum(1 for r in home_l + away_l if str(r.get("method") or "").startswith(("learned", "shrinkage")))
    return {
        "status": "ok" if enabled else "disabled",
        "enabled": bool(enabled),
        "as_of": str(as_of) if as_of is not None else None,
        "home": home_l,
        "away": away_l,
        "learned_players": learned_n,
        "fallback_players": sum(1 for r in home_l + away_l if r.get("method") == "fallback_not_learned"),
        "team_minutes_target": TEAM_MINUTES,
        "shared_prior_sources": shared.get("sources") or [],
        "method_note": "Per-run samples are shrunk historical minutes under a 240-minute, cap, OUT/DNP constraint.",
    }


def sample_pair_from_rosters(model, rng, home_roster, away_roster):
    return {
        "home": sample_team(rng, (model or {}).get("home"), home_roster),
        "away": sample_team(rng, (model or {}).get("away"), away_roster),
    }


def apply_sample(base_sched, roster, sampled_minutes, n_poss, repair):
    tmp = [dict(p, gmin=float((sampled_minutes or {}).get(p.get("name"), p.get("gmin") or 0.0) or 0.0)) for p in roster or []]
    return repair(base_sched, tmp, n_poss), tmp


def diagnostics(model, extra=None):
    out = {
        "status": (model or {}).get("status"),
        "enabled": (model or {}).get("enabled"),
        "as_of": (model or {}).get("as_of"),
        "learned_players": (model or {}).get("learned_players"),
        "fallback_players": (model or {}).get("fallback_players"),
        "players": [],
    }
    for side in ("home", "away"):
        for row in (model or {}).get(side) or []:
            out["players"].append({"side": side, **{k: row.get(k) for k in (
                "name", "method", "reason", "mean", "sd", "n", "p_dnp", "leaked_excluded")}})
    if extra:
        out.update(extra)
    return out

def iter_shared_lineups(shared_dir):
    """Yield dated lineup records from soccer/data/_shared/lineups_*.json."""
    root = Path(shared_dir) if shared_dir else Path(__file__).resolve().parents[2] / "soccer" / "data" / "_shared"
    if not root.is_dir():
        return
    for path in sorted(root.glob("lineups_*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(doc, dict):
            continue
        for rec in doc.values():
            if isinstance(rec, dict):
                yield rec


def learn_soccer_from_lineups(player, team_id, records, as_of):
    """Dated start rate from shared lineup files. Future dates are excluded."""
    name = (player or {}).get("name")
    cutoff = parse_day(as_of)
    if cutoff is None:
        return {
            "name": name, "method": "fallback_not_learned",
            "reason": "missing_as_of_cutoff", "p_start": None, "n": 0,
        }
    espn_id = str((player or {}).get("espn_id") or (player or {}).get("id") or "")
    norm = str(name or "").casefold().strip()
    starts = apps = leaked = 0
    for rec in records or []:
        day = parse_day(rec.get("date"))
        if day is None:
            continue
        if day >= cutoff:
            leaked += 1
            continue
        matched = False
        started = False
        for sd in ("home", "away"):
            side = rec.get(sd) or {}
            if team_id not in (None, "") and str(side.get("id") or "") != str(team_id):
                continue
            for row in side.get("pl") or []:
                if not isinstance(row, (list, tuple)) or len(row) < 2:
                    continue
                rid, rname = str(row[0]), str(row[1])
                if (espn_id and rid == espn_id) or str(rname).casefold().strip() == norm:
                    matched = True
                    if len(row) > 4 and row[4]:
                        started = True
                    break
        if not matched:
            continue
        apps += 1
        if started:
            starts += 1
    if apps <= 0:
        return {
            "name": name, "method": "fallback_not_learned",
            "reason": "no_dated_lineups_before_cutoff", "p_start": None, "n": 0,
            "leaked_excluded": leaked,
        }
    prior = 11.0 / 18.0
    k = 6.0
    p = (starts + k * prior) / (apps + k)
    method = "learned_start_rate" if apps >= 3 else "shrinkage_sparse"
    return {
        "name": name, "method": method, "p_start": round(p, 4),
        "n": apps, "starts": starts, "leaked_excluded": leaked,
        "source": "shared_lineups_before_cutoff",
    }


def prepare_soccer_club(club, as_of, shared_dir=None, records=None):
    """Attach learned XI rates when dated lineups exist; otherwise label fallback."""
    club = club or {}
    team_id = club.get("espn_id") or club.get("id")
    squad = club.get("players") or club.get("squad") or []
    # Prefer player match logs when present; otherwise shared lineup files.
    from_logs = [learn_soccer_player(p, as_of) for p in squad]
    learned_from_logs = [r for r in from_logs if str(r.get("method") or "").startswith(("learned", "shrinkage"))]
    if learned_from_logs and len(learned_from_logs) >= 8:
        return {
            "status": "ok",
            "source": "player_match_logs",
            "as_of": str(as_of) if as_of is not None else None,
            "players": from_logs,
            "learned_players": len(learned_from_logs),
            "fallback_players": sum(1 for r in from_logs if r.get("method") == "fallback_not_learned"),
        }
    if records is None:
        records = list(iter_shared_lineups(shared_dir))
    rows = [learn_soccer_from_lineups(p, team_id, records, as_of) for p in squad]
    learned_n = sum(1 for r in rows if str(r.get("method") or "").startswith(("learned", "shrinkage")))
    return {
        "status": "ok" if rows else "fallback_not_learned",
        "source": "shared_lineups" if learned_n else "fallback_not_learned",
        "as_of": str(as_of) if as_of is not None else None,
        "players": rows,
        "learned_players": learned_n,
        "fallback_players": sum(1 for r in rows if r.get("method") == "fallback_not_learned"),
        "team_id": team_id,
    }


def sample_soccer_xi(rng, learned_rows, squad, n=11):
    """Sample an XI from dated start rates. Fallback if rates are missing."""
    by = {r.get("name"): r for r in learned_rows or []}
    usable = []
    for p in squad or []:
        rec = by.get(p.get("name")) or {}
        if _status_out(p):
            continue
        method = str(rec.get("method") or "")
        if method.startswith(("learned", "shrinkage")) and rec.get("p_start") is not None:
            usable.append((p, float(rec["p_start"])))
    if len(usable) < n:
        return {
            "status": "fallback_not_learned",
            "reason": "learned_dated_rates_unavailable_or_too_thin",
            "xi": None,
            "n_learned": len(usable),
        }
    gks = [(p, w) for p, w in usable if str(p.get("pos") or "").upper().startswith("G")]
    others = [(p, w) for p, w in usable if not str(p.get("pos") or "").upper().startswith("G")]

    def _weighted_pick(pool, k):
        chosen, leftover = [], list(pool)
        for _ in range(min(k, len(leftover))):
            weights = [max(1e-6, w) for _, w in leftover]
            total = sum(weights)
            draw = rng.random() * total
            acc = 0.0
            idx = 0
            for i, w in enumerate(weights):
                acc += w
                if acc >= draw:
                    idx = i
                    break
            chosen.append(leftover.pop(idx)[0])
        return chosen, leftover

    xi = []
    if gks:
        picked, _ = _weighted_pick(gks, 1)
        xi.extend(picked)
    need = n - len(xi)
    picked, _ = _weighted_pick(others, need)
    xi.extend(picked)
    return {
        "status": "learned_dated_rates",
        "xi": xi,
        "n": len(xi),
        "n_learned": len(usable),
    }


def schedule_diversity(n_sims, unique_built, cap=None):
    """Diagnose unique minute-schedule reuse. Default is one schedule per sim."""
    try:
        n_sims = int(n_sims or 0)
        unique_built = int(unique_built or 0)
    except (TypeError, ValueError):
        n_sims, unique_built = 0, 0
    if cap in (None, "", 0, "0", "none", "off", "no"):
        cap_n = None
        target = max(1, n_sims) if n_sims else 0
        note = ("Default is one unique minute schedule per sim. "
                "Set LB_MINUTES_UNIQUE_CAP only to bound compute; do not reuse one "
                "vector across hundreds of games and call that independent uncertainty.")
    else:
        cap_n = max(1, int(cap))
        target = min(cap_n, max(1, n_sims)) if n_sims else 0
        note = (f"An explicit unique-schedule cap of {cap_n} is in effect; "
                "later runs may reuse a schedule and are not independent.")
    rebuild_every = max(1, (n_sims + target - 1) // target) if target else None
    shared = unique_built < n_sims
    if shared and n_sims >= 2 * max(1, unique_built):
        risk = "high"
    elif shared:
        risk = "moderate"
    else:
        risk = "low"
    return {
        "unique_schedules_built": unique_built,
        "unique_schedule_cap": cap_n,
        "unique_schedule_target": target,
        "sims": n_sims,
        "rebuild_every": rebuild_every,
        "effective_independent_schedules": unique_built,
        "runs_sharing_a_schedule": rebuild_every,
        "correlation_risk": risk,
        "note": note,
    }
