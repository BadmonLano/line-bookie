#!/usr/bin/env python3
r"""wx_ensemble_saver.py - snapshot Open-Meteo ensembles (all members) for every settlement station.
Open-Meteo only keeps ~3 months of ensemble history, so we archive our own. Free API, no key.
Models: GEFS 0.25 (31), ECMWF IFS 0.25 ENS (51), ICON EPS seamless (40), GEM global ENS (21).
Saves to cache\wx_ens.sqlite:
  ens_raw(saved_utc, model, station, blob)   gzip JSON of hourly arrays (temp, dewpt, cloud, wind spd/dir) per member
  ens_daily(saved_utc, model, station, member, lst_date, tmax, tmin, n_hours)   LST climate-day max/min per member
    python wx_ensemble_saver.py           # one snapshot now
    python wx_ensemble_saver.py --check   # print what the cache holds
"""
import sys, time
from datetime import datetime, timedelta, date
from wx_common import ENS_DB_PATH, UTC, db, get_json, gz, log, lst_offset_hours, stations

MODELS = {"gfs025": "ncep_gefs025", "ecmwf_ifs025": "ecmwf_ifs025_ensemble",
          "icon_seamless": "icon_seamless_eps", "gem_global": "gem_global_ensemble"}
VARS = ["temperature_2m", "dew_point_2m", "cloud_cover", "wind_speed_10m", "wind_direction_10m"]
URL = "https://ensemble-api.open-meteo.com/v1/ensemble"
# 2026-10-27: ECMWF ENS (51 members) is the heaviest call -> Open-Meteo 429s on 6-station groups. Smaller groups + pacing + backoff.
GROUP = {"ecmwf_ifs025": 2}
PACE = {"ecmwf_ifs025": 8.0}
TRIES = {"ecmwf_ifs025": 6}


class _Grp(list):
    _retried = True


def init(c):
    c.execute("CREATE TABLE IF NOT EXISTS ens_raw(saved_utc TEXT, model TEXT, station TEXT, blob BLOB, PRIMARY KEY(saved_utc,model,station))")
    c.execute("CREATE TABLE IF NOT EXISTS ens_daily(saved_utc TEXT, model TEXT, station TEXT, member INT, lst_date TEXT, tmax REAL, tmin REAL, n_hours INT, PRIMARY KEY(saved_utc,model,station,member,lst_date))")
    c.execute("CREATE TABLE IF NOT EXISTS ens_runs(saved_utc TEXT, model TEXT, n_stations INT, n_members INT, ok INT, note TEXT)")


def members_of(h, var, suffix):
    if f"{var}_{suffix}" not in h and f"{var}_member01_{suffix}" not in h:
        suffix = ""  # single-model request: Open-Meteo drops the model suffix
    sfx = f"_{suffix}" if suffix else ""
    out = []
    ctrl = h.get(f"{var}{sfx}")
    if ctrl is not None:
        out.append(ctrl)
    i = 1
    while f"{var}_member{i:02d}{sfx}" in h:
        out.append(h[f"{var}_member{i:02d}{sfx}"])
        i += 1
    return out


def snapshot():
    S = stations()["stations"]
    codes = list(S)
    saved = datetime.now(UTC).strftime("%Y-%m-%dT%H:%MZ")
    c = db(ENS_DB_PATH)
    init(c)
    total = 0
    for model, suffix in MODELS.items():
        nst, nmem, ok, note = 0, 0, 1, ""
        gs = GROUP.get(model, 6)
        queue = [codes[i:i + gs] for i in range(0, len(codes), gs)]
        failed, attempt = [], 0
        while queue:
            grp = queue.pop(0)
            if PACE.get(model) and attempt:
                time.sleep(PACE[model])
            attempt += 1
            try:
                d = get_json(URL, {"latitude": ",".join(str(S[k]["lat"]) for k in grp),
                                   "longitude": ",".join(str(S[k]["lon"]) for k in grp),
                                   "hourly": ",".join(VARS), "models": model, "forecast_days": 8,
                                   "past_days": 1, "temperature_unit": "fahrenheit", "wind_speed_unit": "mph",
                                   "timezone": "GMT"}, timeout=120, tries=TRIES.get(model, 4), pause=2.0)
            except Exception as e:
                if not getattr(grp, "_retried", False) and model in GROUP:
                    failed.append(grp); note = str(e)[:200]
                    if not queue and failed:   # deferred second pass after a cool-down
                        log(f"ensemble {model}: {len(failed)} group(s) rate-limited, cooling down 60s then retrying", "ensemble_saver")
                        time.sleep(60)
                        queue = [_Grp(g) for g in failed]; failed = []
                    continue
                ok, note = 0, str(e)[:200]
                log(f"ensemble {model}: DEGRADED, gave up on {','.join(grp)} :: {note}", "ensemble_saver")
                continue
            if isinstance(d, dict) and d.get("_error"):
                ok, note = 0, str(d)[:200]
                continue
            locs = d if isinstance(d, list) else [d]
            for code, x in zip(grp, locs):
                h = x.get("hourly") or {}
                times = h.get("time") or []
                full = {v: members_of(h, v, suffix) for v in VARS}
                temps = full["temperature_2m"]
                # hourly blob kept for the next ~3 days only (disk), daily max/min kept for all 8 days
                cut = (datetime.now(UTC) + timedelta(hours=78)).strftime("%Y-%m-%dT%H:%M")
                k = sum(1 for t in times if t <= cut)
                blob = {"time": times[:k]}
                for v in VARS:
                    blob[v] = [[None if z is None else round(z, 1) for z in arr[:k]] for arr in full[v]]
                if not temps:
                    continue
                nst += 1
                nmem = max(nmem, len(temps))
                c.execute("INSERT OR REPLACE INTO ens_raw VALUES(?,?,?,?)", (saved, model, code, gz(blob)))
                off = lst_offset_hours(S[code]["tz"])
                # LST date of each hour
                lst_dates = [(datetime.fromisoformat(t).replace(tzinfo=UTC) + timedelta(hours=off)).date().isoformat() for t in times]
                rows = []
                for m, arr in enumerate(temps):
                    agg = {}
                    for dd, v in zip(lst_dates, arr):
                        if v is None:
                            continue
                        a = agg.setdefault(dd, [v, v, 0])
                        a[0] = max(a[0], v); a[1] = min(a[1], v); a[2] += 1
                    rows += [(saved, model, code, m, dd, a[0], a[1], a[2]) for dd, a in agg.items()]
                c.executemany("INSERT OR REPLACE INTO ens_daily VALUES(?,?,?,?,?,?,?,?)", rows)
                total += len(rows)
        if nst == len(codes):
            ok, note = 1, ""
        elif nst:
            ok, note = 0, f"PARTIAL {nst}/{len(codes)} stations; {note}"[:200]
        c.execute("INSERT INTO ens_runs VALUES(?,?,?,?,?,?)", (saved, model, nst, nmem, ok, note))
        c.commit()
        log(f"ensemble {model}: stations={nst} members={nmem} ok={ok} {note}", "ensemble_saver")
    c.close()
    log(f"ensemble snapshot {saved}: {total} member-day rows", "ensemble_saver")
    return saved


KEEP_HOURLY_DAYS = 180


def prune(keep_days=KEEP_HOURLY_DAYS):
    """Disk rule: ens_daily (per-member LST highs/lows) kept forever; ens_raw hourly blobs pruned after keep_days.
    Freed pages are reused by new snapshots; a full VACUUM runs only when >1 GB is free inside the file."""
    from datetime import timezone
    cut = (datetime.now(UTC) - timedelta(days=keep_days)).strftime("%Y-%m-%dT%H:%MZ")
    c = db(ENS_DB_PATH)
    init(c)
    n = c.execute("DELETE FROM ens_raw WHERE saved_utc < ?", (cut,)).rowcount
    c.commit()
    free = c.execute("PRAGMA freelist_count").fetchone()[0] * c.execute("PRAGMA page_size").fetchone()[0]
    if free > 1 << 30:
        c.execute("VACUUM")
    size = ENS_DB_PATH.stat().st_size / 1e6
    c.close()
    note = f"pruned {n} hourly blobs older than {cut}; db {size:.0f} MB"
    log(note, "ensemble_saver")
    return note


def check():
    c = db(ENS_DB_PATH)
    init(c)
    for r in c.execute("SELECT saved_utc, model, n_stations, n_members, ok FROM ens_runs ORDER BY saved_utc DESC LIMIT 12"):
        print(*r)
    print("raw blobs:", c.execute("SELECT count(*) FROM ens_raw").fetchone()[0],
          " daily rows:", c.execute("SELECT count(*) FROM ens_daily").fetchone()[0])
    today = date.today().isoformat()
    for r in c.execute("""SELECT model, round(avg(tmax),1), round(min(tmax),1), round(max(tmax),1), count(*) FROM ens_daily
                          WHERE station='NYC' AND lst_date=? AND saved_utc=(SELECT max(saved_utc) FROM ens_daily) AND n_hours>=24
                          GROUP BY model""", (today,)):
        print("NYC today tmax", *r)


if __name__ == "__main__":
    if "--check" in sys.argv:
        check()
    else:
        snapshot()
        check()
