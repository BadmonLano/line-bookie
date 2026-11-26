"""Regularized opponent-adjusted NBA lineup impact.

Fits only when real possession- or stint-level five-on-five rows are present.
Player on/off rating swings are not possession lineup data and are not used as
training rows. If coverage is insufficient the adjustment stays disabled and
neutral (delta = 0). A learned artifact is applied only when it carries
pregame cutoff, schema, and held-out metadata and status is validated_heldout.
"""
import json
import math
from datetime import datetime
from pathlib import Path

SCHEMA = "nba_possession_lineup_v1"
ARTIFACT_NAME = "lineup_impact.json"
BOUND = 0.03  # additive make-rate / PPP-style residual, clipped
RIDGE = 50.0

COVERAGE = {
    "schema": SCHEMA,
    "min_possessions": 5000,
    "min_unique_players": 80,
    "min_poss_per_player": 200,
    "require_five_on_five": True,
    "require_dates": True,
    "require_temporal_heldout": True,
    "min_heldout_possessions": 1000,
    "required_fields": ("date", "off", "def", "poss", "pts"),
}

SEARCH_RELATIVE = (
    "basketball/data/_models/lineup_stints.json",
    "basketball/data/_models/possessions.json",
    "basketball/data/_models/lineup_possessions.json",
    "basketball/diag/lineup_possessions.json",
)


def parse_day(value):
    if value in (None, "", "unknown"):
        return None
    if isinstance(value, datetime):
        return value.date()
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text.replace(" ET", "").strip()).date()
    except ValueError:
        pass
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) >= 8:
        try:
            return datetime.strptime(digits[:8], "%Y%m%d").date()
        except ValueError:
            pass
    for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(text[:10], fmt).date()
        except ValueError:
            continue
    return None


def _root():
    return Path(__file__).resolve().parents[2]


def _norm_five(names):
    if not isinstance(names, (list, tuple)):
        return None
    out = [str(n).strip() for n in names if n not in (None, "")]
    return tuple(sorted(out)) if len(out) == 5 else None


def normalize_row(row):
    if not isinstance(row, dict):
        return None
    day = parse_day(row.get("date") or row.get("game_date"))
    off = _norm_five(row.get("off") or row.get("off_players") or row.get("offense"))
    deff = _norm_five(row.get("def") or row.get("def_players") or row.get("defense"))
    if off is None and _norm_five(row.get("home_on")) and _norm_five(row.get("away_on")):
        # stint form: expand to two signed possessions if both sides present
        return {"_stint": True, "row": row, "date": day}
    try:
        poss = float(row.get("poss") or row.get("possessions") or 0)
        pts = float(row.get("pts") if row.get("pts") is not None else row.get("points"))
    except (TypeError, ValueError):
        return None
    if day is None or off is None or deff is None or poss <= 0:
        return None
    return {"date": day, "off": off, "def": deff, "poss": poss, "pts": pts}


def expand_stint(row):
    """Turn a home_on/away_on stint into two five-on-five possession rows."""
    day = parse_day(row.get("date") or row.get("game_date"))
    home = _norm_five(row.get("home_on"))
    away = _norm_five(row.get("away_on"))
    out = []
    for off, deff, pk, pt in (
        (home, away, "poss_home", "pts_home"),
        (away, home, "poss_away", "pts_away"),
    ):
        try:
            poss = float(row.get(pk) or 0)
            pts = float(row.get(pt) if row.get(pt) is not None else 0)
        except (TypeError, ValueError):
            continue
        if day is None or off is None or deff is None or poss <= 0:
            continue
        out.append({"date": day, "off": off, "def": deff, "poss": poss, "pts": pts})
    return out


def load_rows(obj):
    if obj is None:
        return []
    if isinstance(obj, dict):
        raw = obj.get("rows") or obj.get("possessions") or obj.get("stints") or []
    else:
        raw = obj
    rows = []
    for item in raw or []:
        norm = normalize_row(item)
        if norm is None:
            continue
        if norm.get("_stint"):
            rows.extend(expand_stint(norm["row"]))
        else:
            rows.append(norm)
    return rows


def inspect_local(root=None):
    """Search known local paths. Does not invent rows or fetch the network."""
    root = Path(root or _root())
    found = []
    for rel in SEARCH_RELATIVE:
        path = root / rel
        rec = {"path": str(path), "exists": path.is_file(), "n_rows": 0, "schema_ok": False}
        if path.is_file():
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
                rows = load_rows(doc)
                rec["n_rows"] = len(rows)
                rec["schema_ok"] = bool(rows)
                rec["schema"] = (doc.get("schema") if isinstance(doc, dict) else None) or SCHEMA
            except (OSError, ValueError) as ex:
                rec["error"] = f"{type(ex).__name__}: {ex}"
        found.append(rec)
    total = sum(x["n_rows"] for x in found)
    return {
        "searched": found,
        "n_usable_rows": total,
        "on_off_note": (
            "Sparse player on/off rating swings (team net/off/def when a player is on vs off) "
            "are not possession lineup rows and are not used as training data."
        ),
        "coverage": COVERAGE,
    }


def coverage_report(rows):
    players = {}
    dates = []
    for row in rows or []:
        dates.append(row["date"])
        for name in list(row["off"]) + list(row["def"]):
            players[name] = players.get(name, 0) + row["poss"]
    n = sum(r["poss"] for r in (rows or []))
    n_players = len(players)
    enough_each = sum(1 for v in players.values() if v >= COVERAGE["min_poss_per_player"])
    dates = sorted(d for d in dates if d)
    heldout_ok = False
    if dates:
        cut = dates[int(len(dates) * 0.85)]
        held_p = sum(r["poss"] for r in rows if r["date"] >= cut)
        heldout_ok = held_p >= COVERAGE["min_heldout_possessions"]
    ok = (
        n >= COVERAGE["min_possessions"]
        and n_players >= COVERAGE["min_unique_players"]
        and enough_each >= COVERAGE["min_unique_players"] * 0.5
        and heldout_ok
    )
    return {
        "n_possessions": round(n, 1),
        "n_rows": len(rows or []),
        "n_players": n_players,
        "n_players_meeting_min_poss": enough_each,
        "date_min": dates[0].isoformat() if dates else None,
        "date_max": dates[-1].isoformat() if dates else None,
        "heldout_ok": heldout_ok,
        "meets_coverage": ok,
        "requirement": COVERAGE,
    }


def _ridge_fit(rows, ridge=RIDGE):
    """Ridge RAPM: offense +, defense −, y = pts/poss. Opponent adjustment is built in."""
    names = sorted({n for r in rows for n in list(r["off"]) + list(r["def"])})
    idx = {n: i for i, n in enumerate(names)}
    p = len(names)
    # Accumulate XtX and XtY without numpy.
    xtx = [[0.0] * p for _ in range(p)]
    xty = [0.0] * p
    for i in range(p):
        xtx[i][i] = float(ridge)
    for row in rows:
        w = math.sqrt(max(row["poss"], 1e-9))
        y = (row["pts"] / row["poss"]) * w
        cols = [(idx[n], w) for n in row["off"]] + [(idx[n], -w) for n in row["def"]]
        for i, wi in cols:
            xty[i] += wi * y
            for j, wj in cols:
                xtx[i][j] += wi * wj
    beta = _solve(xtx, xty)
    return {names[i]: beta[i] for i in range(p)}


def _solve(a, b):
    """Gaussian elimination with partial pivot. Returns zeros on failure."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-12:
            return [0.0] * n
        m[col], m[piv] = m[piv], m[col]
        div = m[col][col]
        for j in range(col, n + 1):
            m[col][j] /= div
        for i in range(n):
            if i == col:
                continue
            fac = m[i][col]
            for j in range(col, n + 1):
                m[i][j] -= fac * m[col][j]
    return [m[i][n] for i in range(n)]


def train_evaluate(rows, as_of=None, ridge=RIDGE):
    rows = list(rows or [])
    cutoff = parse_day(as_of)
    if cutoff is not None:
        leaked = sum(1 for r in rows if r["date"] >= cutoff)
        rows = [r for r in rows if r["date"] < cutoff]
    else:
        leaked = 0
    cov = coverage_report(rows)
    if not rows:
        return {
            "status": "disabled_insufficient_data",
            "reason": "no_usable_possession_lineup_rows",
            "coverage": cov,
            "leaked_excluded": leaked,
            "enabled": False,
        }
    if not cov["meets_coverage"]:
        return {
            "status": "disabled_insufficient_data",
            "reason": "coverage_below_requirement",
            "coverage": cov,
            "leaked_excluded": leaked,
            "enabled": False,
            "impacts": {},
        }
    dates = sorted(r["date"] for r in rows)
    cut = dates[int(len(dates) * 0.85)]
    train = [r for r in rows if r["date"] < cut]
    held = [r for r in rows if r["date"] >= cut]
    impacts = _ridge_fit(train, ridge=ridge)

    def mae(part):
        if not part:
            return None
        err = 0.0
        wsum = 0.0
        for r in part:
            pred = sum(impacts.get(n, 0.0) for n in r["off"]) - sum(impacts.get(n, 0.0) for n in r["def"])
            # pred is pts/poss residual vs implicit 0 mean; compare to observed pts/poss minus train mean
            obs = r["pts"] / r["poss"]
            err += r["poss"] * abs(obs - pred)
            wsum += r["poss"]
        return None if wsum <= 0 else round(err / wsum, 5)

    # Held-out MAE vs a zero (league-mean residual) baseline.
    def mae_zero(part):
        if not part:
            return None
        mean_y = sum(r["pts"] for r in train) / max(1e-9, sum(r["poss"] for r in train))
        err = sum(r["poss"] * abs(r["pts"] / r["poss"] - mean_y) for r in part)
        return round(err / sum(r["poss"] for r in part), 5)

    held_mae = mae(held)
    base_mae = mae_zero(held)
    improved = held_mae is not None and base_mae is not None and held_mae < base_mae
    status = "validated_heldout" if improved else "trained_no_heldout_improvement"
    return {
        "status": status,
        "enabled": status == "validated_heldout",
        "schema": SCHEMA,
        "as_of": cutoff.isoformat() if cutoff else None,
        "train_cut": cut.isoformat(),
        "ridge": ridge,
        "bound": BOUND,
        "coverage": cov,
        "leaked_excluded": leaked,
        "n_train": len(train),
        "n_heldout": len(held),
        "heldout": {
            "mae_pts_per_poss": held_mae,
            "baseline_mae_pts_per_poss": base_mae,
            "improved": improved,
        },
        "impacts": {k: round(v, 6) for k, v in impacts.items()},
        "n_players_fit": len(impacts),
    }


def save_artifact(doc, path=None):
    path = Path(path or (_root() / "basketball" / "data" / "_models" / ARTIFACT_NAME))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, indent=2, default=str), encoding="utf-8")
    tmp.replace(path)
    return str(path)


def load_artifact(path=None, as_of=None, root=None):
    path = Path(path or (Path(root or _root()) / "basketball" / "data" / "_models" / ARTIFACT_NAME))
    if not path.is_file():
        return {
            "status": "disabled_no_artifact",
            "enabled": False,
            "reason": "no_lineup_impact_artifact",
            "path": str(path),
            "impacts": {},
            "bound": BOUND,
        }
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as ex:
        return {"status": "disabled_unreadable", "enabled": False, "reason": str(ex), "impacts": {}, "bound": BOUND}
    if doc.get("status") != "validated_heldout" or not doc.get("enabled"):
        return {**doc, "enabled": False, "reason": doc.get("reason") or "artifact_not_validated_heldout"}
    need = ("schema", "as_of", "heldout", "impacts")
    if any(k not in doc for k in need):
        return {**doc, "enabled": False, "reason": "artifact_missing_cutoff_schema_or_heldout"}
    if doc.get("schema") != SCHEMA:
        return {**doc, "enabled": False, "reason": "schema_mismatch"}
    cutoff = parse_day(doc.get("as_of"))
    want = parse_day(as_of)
    if cutoff is not None and want is not None and want < cutoff:
        return {**doc, "enabled": False, "reason": "artifact_as_of_after_requested_cutoff"}
    doc["enabled"] = True
    doc["bound"] = float(doc.get("bound") or BOUND)
    return doc


def delta(off_names, def_names, artifact):
    """Bounded additive residual from validated impacts. 0 when disabled."""
    if not artifact or not artifact.get("enabled"):
        return 0.0
    impacts = artifact.get("impacts") or {}
    raw = sum(impacts.get(n, 0.0) for n in (off_names or [])) - sum(impacts.get(n, 0.0) for n in (def_names or []))
    bound = float(artifact.get("bound") or BOUND)
    return max(-bound, min(bound, raw))


def load_for_game(as_of=None, root=None):
    local = inspect_local(root)
    art = load_artifact(as_of=as_of, root=root)
    art["local_scan"] = {"n_usable_rows": local["n_usable_rows"], "on_off_note": local["on_off_note"]}
    return art


def train_from_local(as_of=None, root=None):
    """Inspect local files, fit only if real rows meet coverage, never invent."""
    root = Path(root or _root())
    scan = inspect_local(root)
    rows = []
    for item in scan["searched"]:
        if item.get("exists") and item.get("n_rows"):
            try:
                rows.extend(load_rows(json.loads(Path(item["path"]).read_text(encoding="utf-8"))))
            except (OSError, ValueError):
                continue
    result = train_evaluate(rows, as_of=as_of)
    result["local_scan"] = scan
    return result


def ingest_pbpstats_table(rows, source_meta=None):
    """Map a pbpstats.com archive table and report coverage vs training thresholds.

    The published shufinskiy/nba_data pbpstats CSVs include GAMEDATE and possession
    outcomes but not five-on-five offensive/defensive lineups. Missing lineups are
    a shortfall, not a reason to relax validation or train on team on/off swings.
    """
    n = dated = with_pts = with_fives = usable = 0
    games = set()
    dates = []
    sample_fields = None
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        n += 1
        if sample_fields is None:
            sample_fields = list(row)
        day = parse_day(row.get("GAMEDATE") or row.get("date") or row.get("GAME_DATE"))
        if day is not None:
            dated += 1
            dates.append(day)
        gid = row.get("GAMEID") or row.get("GAME_ID")
        if gid:
            games.add(str(gid))
        try:
            fg2 = float(row.get("FG2M") or 0)
            fg3 = float(row.get("FG3M") or 0)
            pts = fg2 * 2 + fg3 * 3
            with_pts += 1
        except (TypeError, ValueError):
            pts = None
        off = _norm_five(row.get("off") or row.get("off_players") or row.get("OFF_LINEUP"))
        deff = _norm_five(row.get("def") or row.get("def_players") or row.get("DEF_LINEUP"))
        if off and deff:
            with_fives += 1
        if day is not None and off and deff and pts is not None:
            usable += 1
    cov = coverage_report([])
    # empty rows -> coverage will show zeros; overlay raw counts
    shortfall = []
    if with_fives == 0:
        shortfall.append("five_on_five_off_def_lineups_absent")
    if dated == 0:
        shortfall.append("dates_absent")
    if usable < COVERAGE["min_possessions"]:
        shortfall.append(f"usable_five_on_five_rows_{usable}_below_min_{COVERAGE['min_possessions']}")
    if usable < COVERAGE["min_heldout_possessions"]:
        shortfall.append("heldout_five_on_five_below_min")
    return {
        "status": "ok_schema" if n else "empty",
        "n_rows": n,
        "n_dated": dated,
        "n_games": len(games),
        "n_with_derived_fg_points": with_pts,
        "n_with_five_on_five": with_fives,
        "n_usable_for_training": usable,
        "date_min": min(dates).isoformat() if dates else None,
        "date_max": max(dates).isoformat() if dates else None,
        "fields_seen": sample_fields,
        "required_fields": list(COVERAGE["required_fields"]),
        "thresholds": dict(COVERAGE),
        "shortfall": shortfall,
        "trained": False,
        "on_off_used_as_rapm": False,
        "validation_relaxed": False,
        "source_meta": dict(source_meta or {}),
        "coverage": cov,
        "note": "Fetched possession rows are not trained unless five-on-five lineups and dates both meet thresholds.",
    }
