#!/usr/bin/env python3
r"""wx_collect.py - backtest/live data collectors with a local sqlite cache (cache\wx.sqlite). Free sources only.
    python wx_collect.py kalshi  [--st NYC,CHI] [--kind high|low]   settled markets + hourly candles (Kalshi public API)
    python wx_collect.py cli     [--st ...] [--from 2016]           NWS CLI daily max/min (IEM archive)
    python wx_collect.py asos    [--st ...] [--from 2021-08-01]     METAR/special obs tmpf (IEM) for running max/min
    python wx_collect.py fcst    [--st ...] [--from 2021-03-01]     Open-Meteo previous-runs: per-model LST max/min at lead 1/2 days
    python wx_collect.py nbs     [--st ...] [--from 2020-10-01]     NWS NBM text guidance (NBS) max/min, as-of runtime (IEM MOS archive)
    python wx_collect.py asos1   [--st ...]                       1-minute ASOS temps (continuous max/min like CLI)
    python wx_collect.py all     [--st ...]
    python wx_collect.py status
Every step is incremental (skips what is cached) so it can be re-run by the updater."""
import argparse, concurrent.futures as cf, csv, io, re, sys, time
from datetime import date, datetime, timedelta
from wx_common import KALSHI, UTC, db, get_json, get_text, log, lst_offset_hours, stations

MON = {m: i + 1 for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split())}
FC_MODELS = ["gfs_seamless", "ecmwf_ifs025", "icon_seamless", "gem_seamless", "ncep_nbm_conus"]


def init(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS markets(ticker TEXT PRIMARY KEY, event TEXT, series TEXT, station TEXT, kind TEXT, date TEXT,
        strike_type TEXT, floor REAL, cap REAL, open_time TEXT, close_time TEXT, result TEXT, exp_value REAL, volume REAL);
    CREATE INDEX IF NOT EXISTS mk_ev ON markets(station, kind, date);
    CREATE TABLE IF NOT EXISTS candles(ticker TEXT, end_ts INT, yes_bid REAL, yes_ask REAL, price REAL, p_low REAL, p_high REAL, volume REAL, PRIMARY KEY(ticker,end_ts));
    CREATE TABLE IF NOT EXISTS candle_done(ticker TEXT PRIMARY KEY, n INT);
    CREATE TABLE IF NOT EXISTS cli(station TEXT, date TEXT, high REAL, low REAL, product TEXT, PRIMARY KEY(station,date));
    CREATE TABLE IF NOT EXISTS obs(station TEXT, valid_utc TEXT, tmpf REAL, dwpf REAL, sknt REAL, drct REAL, skyc TEXT, PRIMARY KEY(station,valid_utc));
    CREATE TABLE IF NOT EXISTS obs1(station TEXT, valid_utc TEXT, tmpf REAL, PRIMARY KEY(station,valid_utc));
    CREATE TABLE IF NOT EXISTS fc_daily(station TEXT, date TEXT, model TEXT, lead INT, tmax REAL, tmin REAL, n INT, PRIMARY KEY(station,date,model,lead));
    CREATE TABLE IF NOT EXISTS fc_feat(station TEXT, date TEXT, lead INT, cloud REAL, dewpt REAL, wspd REAL, wdir REAL, PRIMARY KEY(station,date,lead));
    CREATE TABLE IF NOT EXISTS nbs(station TEXT, runtime TEXT, ftime TEXT, txn REAL, PRIMARY KEY(station,runtime,ftime));
    CREATE TABLE IF NOT EXISTS done(job TEXT PRIMARY KEY, at TEXT);
    """)


def is_done(c, job):
    return c.execute("SELECT 1 FROM done WHERE job=?", (job,)).fetchone() is not None


def mark(c, job):
    c.execute("INSERT OR REPLACE INTO done VALUES(?,?)", (job, datetime.now().isoformat(timespec="seconds")))
    c.commit()


def pick(args):
    S = stations()["stations"]
    want = [x.strip().upper() for x in (args.st or "").split(",") if x.strip()]
    return {k: v for k, v in S.items() if not want or k in want}


def f(x):
    try:
        return None if x in (None, "", "M", "None") else float(x)
    except Exception:
        return None


# ---------------------------------------------------------------- Kalshi
def ev_date(event):
    m = re.search(r"-(\d{2})([A-Z]{3})(\d{2})$", event)
    return date(2000 + int(m.group(1)), MON[m.group(2)], int(m.group(3))).isoformat() if m else None


def pull_markets(c, series, code, kind):
    rows = []
    for path, extra in (("/historical/markets", {}), ("/markets", {"status": "settled"})):
        cur = ""
        while True:
            d = get_json(KALSHI + path, {"series_ticker": series, "limit": 1000, **extra, **({"cursor": cur} if cur else {})})
            ms = d.get("markets") or []
            for m in ms:
                rows.append((m["ticker"], m["event_ticker"], series, code, kind, ev_date(m["event_ticker"]), m.get("strike_type"),
                             f(m.get("floor_strike")), f(m.get("cap_strike")), m.get("open_time"), m.get("close_time"),
                             m.get("result"), f(m.get("expiration_value")), f(m.get("volume_fp") or m.get("volume"))))
            cur = d.get("cursor")
            if not cur or not ms:
                break
    c.executemany("INSERT OR REPLACE INTO markets VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    c.commit()
    c.commit()
    return len(rows)


def _num(dct, k):
    if not dct:
        return None
    return f(dct.get(k + "_dollars", dct.get(k)))


def candles_for(t, open_time, close_time, series):
    s = int(datetime.fromisoformat(open_time.replace("Z", "+00:00")).timestamp()) - 3600
    e = int(datetime.fromisoformat(close_time.replace("Z", "+00:00")).timestamp()) + 3600
    out = []
    for url in (f"{KALSHI}/historical/markets/{t}/candlesticks", f"{KALSHI}/series/{series}/markets/{t}/candlesticks"):
        d = get_json(url, {"start_ts": s, "end_ts": e, "period_interval": 60}, tries=5)
        cs = d.get("candlesticks")
        if cs:
            for k in cs:
                p = k.get("price") or {}
                out.append((t, k["end_period_ts"], _num(k.get("yes_bid"), "close"), _num(k.get("yes_ask"), "close"),
                            _num(p, "close"), _num(p, "low"), _num(p, "high"), f(k.get("volume_fp") or k.get("volume"))))
            break
    return t, out


def job_kalshi(c, args):
    S = pick(args)
    for code, s in S.items():
        for kind in ("high", "low"):
            if args.kind and kind != args.kind:
                continue
            for ser in s.get("series_" + kind, []):
                n = pull_markets(c, ser, code, kind)
                log(f"kalshi markets {ser}: {n}", "collect")
        todo = c.execute("""SELECT m.ticker, m.open_time, m.close_time, m.series FROM markets m LEFT JOIN candle_done d ON d.ticker=m.ticker
                            WHERE m.station=? AND d.ticker IS NULL AND m.result IN ('yes','no') AND m.open_time IS NOT NULL""" +
                         (" AND m.kind=?" if args.kind else ""), (code, args.kind) if args.kind else (code,)).fetchall()
        log(f"kalshi candles {code}: {len(todo)} markets to fetch", "collect")
        done = 0
        with cf.ThreadPoolExecutor(6) as ex:
            for t, rows in ex.map(lambda r: candles_for(*r), todo):
                c.executemany("INSERT OR REPLACE INTO candles VALUES(?,?,?,?,?,?,?,?)", rows)
                c.commit()
                c.execute("INSERT OR REPLACE INTO candle_done VALUES(?,?)", (t, len(rows)))
                done += 1
                if done % 300 == 0:
                    c.commit()
                    log(f"  candles {code}: {done}/{len(todo)}", "collect")
        c.commit()


# ---------------------------------------------------------------- IEM CLI
def job_cli(c, args):
    y0 = int(args.frm[:4]) if args.frm else 2016
    for code, s in pick(args).items():
        for y in range(y0, date.today().year + 1):
            job = f"cli:{code}:{y}"
            if y < date.today().year and is_done(c, job):
                continue
            r = get_json("https://mesonet.agron.iastate.edu/json/cli.py", {"station": s["icao"], "year": y}).get("results") or []
            c.executemany("INSERT OR REPLACE INTO cli VALUES(?,?,?,?,?)",
                          [(code, x["valid"], f(x.get("high")), f(x.get("low")), x.get("product")) for x in r])
            mark(c, job)
        log(f"cli {code}: {c.execute('SELECT count(*) FROM cli WHERE station=?', (code,)).fetchone()[0]} days", "collect")


# ---------------------------------------------------------------- IEM ASOS obs
def job_asos(c, args):
    start = date.fromisoformat(args.frm) if args.frm else date(2021, 8, 1)
    for code, s in pick(args).items():
        d0 = start
        while d0 <= date.today():
            d1 = min(date(d0.year + (d0.month == 12), d0.month % 12 + 1, 1), date.today() + timedelta(days=1))
            job = f"asos:{code}:{d0:%Y-%m}"
            if d1 <= date.today() - timedelta(days=2) and is_done(c, job):
                d0 = d1
                continue
            txt = get_text("https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py", {
                "station": s["asos_iem"], "data": ["tmpf", "dwpf", "sknt", "drct", "skyc1"], "tz": "Etc/UTC", "format": "onlycomma",
                "latlon": "no", "missing": "M", "trace": "T", "direct": "no", "report_type": ["3", "4"],
                "year1": d0.year, "month1": d0.month, "day1": d0.day, "year2": d1.year, "month2": d1.month, "day2": d1.day})
            rows = []
            for r in csv.DictReader(io.StringIO(txt)):
                if f(r.get("tmpf")) is None:
                    continue
                rows.append((code, r["valid"].replace(" ", "T") + "Z", f(r["tmpf"]), f(r.get("dwpf")), f(r.get("sknt")), f(r.get("drct")), r.get("skyc1")))
            c.executemany("INSERT OR REPLACE INTO obs VALUES(?,?,?,?,?,?,?)", rows)
            c.commit()
            mark(c, job)
            d0 = d1
        log(f"asos {code}: {c.execute('SELECT count(*) FROM obs WHERE station=?', (code,)).fetchone()[0]} obs", "collect")


# ---------------------------------------------------------------- IEM ASOS 1-minute temps (the sensor's continuous max/min - what CLI reports)
def job_asos1(c, args):
    start = date.fromisoformat(args.frm) if args.frm else date(2021, 8, 1)
    for code, s in pick(args).items():
        d0 = date(start.year, start.month, 1)
        while d0 <= date.today():
            d1 = date(d0.year + (d0.month == 12), d0.month % 12 + 1, 1)
            job = f"asos1:{code}:{d0:%Y-%m}"
            if d1 <= date.today() - timedelta(days=2) and is_done(c, job):
                d0 = d1
                continue
            txt = get_text("https://mesonet.agron.iastate.edu/cgi-bin/request/asos1min.py", {
                "station": s["asos_iem"], "vars": "tmpf", "sts": f"{d0}T00:00Z", "ets": f"{d1}T00:00Z",
                "sample": "1min", "what": "download", "delim": "comma"}, timeout=600)
            rows = []
            for r in csv.reader(io.StringIO(txt)):
                if len(r) >= 4 and r[0] != "station" and f(r[3]) is not None:
                    rows.append((code, r[2].replace(" ", "T") + "Z", f(r[3])))
            c.executemany("INSERT OR REPLACE INTO obs1 VALUES(?,?,?)", rows)
            c.commit()
            mark(c, job)
            d0 = d1
        log(f"asos1 {code}: {c.execute('SELECT count(*) FROM obs1 WHERE station=?', (code,)).fetchone()[0]} 1-min obs", "collect")


# ---------------------------------------------------------------- Open-Meteo previous runs
def lst_agg(times, vals, off):
    agg = {}
    for t, v in zip(times, vals):
        if v is None:
            continue
        dd = (datetime.fromisoformat(t) + timedelta(hours=off)).date().isoformat()
        a = agg.setdefault(dd, [v, v, 0, []])
        a[0] = max(a[0], v); a[1] = min(a[1], v); a[2] += 1; a[3].append(v)
    return agg


def job_fcst(c, args):
    start = date.fromisoformat(args.frm) if args.frm else date(2021, 3, 1)
    for code, s in pick(args).items():
        off = lst_offset_hours(s["tz"])
        d0 = start
        while d0 < date.today():
            d1 = min(d0 + timedelta(days=89), date.today() - timedelta(days=1))
            job = f"fcst:{code}:{d0}"
            if d1 < date.today() - timedelta(days=3) and is_done(c, job):
                d0 = d1 + timedelta(days=1)
                continue
            hv = [f"temperature_2m_previous_day{L}" for L in (1, 2)]
            d = get_json("https://previous-runs-api.open-meteo.com/v1/forecast", {
                "latitude": s["lat"], "longitude": s["lon"], "start_date": d0.isoformat(), "end_date": (d1 + timedelta(days=1)).isoformat(),
                "hourly": ",".join(hv), "models": ",".join(FC_MODELS), "temperature_unit": "fahrenheit", "timezone": "GMT"}, timeout=180)
            h = d.get("hourly") or {}
            times = h.get("time") or []
            rows = []
            for m in FC_MODELS:
                for L in (1, 2):
                    vals = h.get(f"temperature_2m_previous_day{L}_{m}")
                    if not vals:
                        continue
                    for dd, a in lst_agg(times, vals, off).items():
                        if a[2] >= 20:
                            rows.append((code, dd, m, L, a[0], a[1], a[2]))
            c.executemany("INSERT OR REPLACE INTO fc_daily VALUES(?,?,?,?,?,?,?)", rows)
            c.commit()
            # weather features (best_match, lead 1): daytime-mean cloud/dewpt/wind for variable tests later
            fv = ["cloud_cover_previous_day1", "dew_point_2m_previous_day1", "wind_speed_10m_previous_day1", "wind_direction_10m_previous_day1"]
            d2 = get_json("https://previous-runs-api.open-meteo.com/v1/forecast", {
                "latitude": s["lat"], "longitude": s["lon"], "start_date": d0.isoformat(), "end_date": (d1 + timedelta(days=1)).isoformat(),
                "hourly": ",".join(fv), "temperature_unit": "fahrenheit", "wind_speed_unit": "mph", "timezone": "GMT"}, timeout=180)
            h2 = d2.get("hourly") or {}
            fr = []
            if h2.get("time"):
                aggs = [lst_agg(h2["time"], h2.get(v) or [], off) for v in fv]
                for dd in aggs[0]:
                    vals = [sum(a[dd][3]) / len(a[dd][3]) if dd in a and a[dd][3] else None for a in aggs]
                    fr.append((code, dd, 1, *vals))
            c.executemany("INSERT OR REPLACE INTO fc_feat VALUES(?,?,?,?,?,?,?)", fr)
            c.commit()
            mark(c, job)
            d0 = d1 + timedelta(days=1)
        log(f"fcst {code}: {c.execute('SELECT count(*) FROM fc_daily WHERE station=?', (code,)).fetchone()[0]} model-day rows", "collect")


# ---------------------------------------------------------------- NBM text (NBS) via IEM
def job_nbs(c, args):
    start = date.fromisoformat(args.frm) if args.frm else date(2020, 10, 1)
    for code, s in pick(args).items():
        d0 = date(start.year, start.month, 1)
        while d0 <= date.today():
            d1 = date(d0.year + (d0.month == 12), d0.month % 12 + 1, 1)
            job = f"nbs:{code}:{d0:%Y-%m}"
            if d1 <= date.today() - timedelta(days=2) and is_done(c, job):
                d0 = d1
                continue
            txt = get_text("https://mesonet.agron.iastate.edu/cgi-bin/request/mos.py", {
                "station": s["icao"], "model": "NBS", "sts": f"{d0}T00:00Z", "ets": f"{d1}T00:00Z", "format": "csv"}, timeout=300)
            rows = [(code, r["runtime"], r["ftime"], f(r.get("txn"))) for r in csv.DictReader(io.StringIO(txt)) if f(r.get("txn")) is not None]
            c.executemany("INSERT OR REPLACE INTO nbs VALUES(?,?,?,?)", rows)
            c.commit()
            mark(c, job)
            d0 = d1
        log(f"nbs {code}: {c.execute('SELECT count(*) FROM nbs WHERE station=?', (code,)).fetchone()[0]} rows", "collect")


def status(c):
    q = lambda s: c.execute(s).fetchall()
    print("station | cli days (first) | markets settled (first) | candled | asos obs | fc rows (first) | nbs rows")
    for code in stations()["stations"]:
        cl = c.execute("SELECT count(*), min(date) FROM cli WHERE station=?", (code,)).fetchone()
        mk = c.execute("SELECT count(*), min(date) FROM markets WHERE station=? AND result IN ('yes','no')", (code,)).fetchone()
        cd = c.execute("SELECT count(*) FROM candle_done d JOIN markets m ON m.ticker=d.ticker WHERE m.station=?", (code,)).fetchone()[0]
        ob = c.execute("SELECT count(*) FROM obs WHERE station=?", (code,)).fetchone()[0]
        fc = c.execute("SELECT count(*), min(date) FROM fc_daily WHERE station=?", (code,)).fetchone()
        nb = c.execute("SELECT count(*) FROM nbs WHERE station=?", (code,)).fetchone()[0]
        print(code, cl, mk, cd, ob, fc, nb, sep=" | ")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("job")
    ap.add_argument("--st")
    ap.add_argument("--kind")
    ap.add_argument("--from", dest="frm")
    a = ap.parse_args()
    c = db()
    init(c)
    jobs = {"asos1": job_asos1, "kalshi": job_kalshi, "cli": job_cli, "asos": job_asos, "fcst": job_fcst, "nbs": job_nbs}
    if a.job == "status":
        status(c)
    elif a.job == "all":
        for k in ("cli", "fcst", "nbs", "asos", "asos1", "kalshi"):
            try:
                jobs[k](c, a)
            except Exception as e:
                log(f"{k} failed: {e}", "collect")
    else:
        jobs[a.job](c, a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
