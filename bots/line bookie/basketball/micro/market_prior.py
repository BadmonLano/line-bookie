# -*- coding: utf-8 -*-
r"""
market_prior.py - market lines as a SOFT prior for the sim, plus a coach "market" section (2026-10-23).

owner: the market's number goes INTO the sim and in front of the coaches before they coach, so the sim
knows what is expected (a prior, not the truth) and the coaches know what they are up against.
Not the agent packet (that comes later).

Sources (all free, read-only, nothing placed):
  Kalshi      public trade-api, no key: KXNBAGAME (win), KXNBASPREAD / KXNBATOTAL ladders, player
              ladders KXNBAPTS / KXNBAREB / KXNBAAST / KXNBA3PT. Each ladder rung "X+" is fitted to a
              mean (normal, sd = cv*mean for props, fixed sd for spread/total). Past games: the
              public candlestick endpoint gives the price 60 min before tip (backtests).
  Polymarket  gamma API via markets.polymarket_game (moneyline / main spread / main total), live only.
  Vegas       the-odds-api (THEODDSAPI_KEY in bots\.env, free 500 credits/month): ONE bulk call per
              day for h2h+spreads+totals (3 credits), cached; BB_ODDSAPI_MAX_PER_DAY (1). Props off.
Cache: logs\market\<date>\<AWAY>@<HOME>.json (BB_MARKET_DIR other root). Live refresh after
BB_MARKET_TTL_MIN (30).

Post-sim layer (hook), in this order, each with its own switch (0 = off):
  BB_BENCH_NOREC=1     deep bench (sim < 20 min) with no minutes in the team's last 3 games: minutes
                       x BB_BENCH_NOREC_F (0.4), freed minutes to players who did play (coach's-DNP fix)
  BB_CLOSE_STAR_MIN=2  |sim margin| < BB_CLOSE_MARGIN (6): top-2 minute players +2 min (cap 40), from bench
  BB_EARLY_TOTAL=1     first BB_EARLY_DAYS (28) days of the regular season: total -BB_EARLY_TOTAL_PTS (2);
                       slow matchup (possessions < BB_SLOW_POSS 99) up to -2 more
  BB_MARKET_PRIOR=1    total / margin pulled toward market by BB_PRIOR_W_TOTAL (0.30) / BB_PRIOR_W_SPREAD
                       (0.20); player pts/reb/ast/3pm toward the prop mean by BB_PRIOR_W_PLAYER (0.30)
Variance is kept: distributions are shifted (mean, p5, p95), never narrowed. Win prob moves with the
margin shift on the sim's own margin sd.
  BB_COACH_MARKET=1        coach_brief adds the MARKET section (lines, props, streaks)
  BB_CLOSING_FROM_SHADOW=1 shadow appends one market+sim row per game to logs\closing_lines.jsonl
"""
import json
import math
import os
import unicodedata
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import NormalDist

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
CACHE = Path(os.environ.get("BB_MARKET_DIR") or (BASE / "logs" / "market"))
KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
UA = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
MON = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
PROP_SERIES = {"pts": "KXNBAPTS", "reb": "KXNBAREB", "ast": "KXNBAAST", "tpm": "KXNBA3PT"}
CV = {"pts": 0.33, "reb": 0.40, "ast": 0.45, "tpm": 0.65}
TOTAL_SD, MARGIN_SD = 15.0, 13.0
COUNT = ("pts", "reb", "oreb", "dreb", "ast", "stl", "blk", "fl", "tov", "fgm", "fga", "tpm", "tpa", "ftm", "fta", "pm")
N = NormalDist()


def on(k, d="1"):
    return str(os.environ.get(k, d)).strip().lower() not in ("0", "false", "off", "")


def fenv(k, d):
    try:
        return float(os.environ.get(k, d))
    except (TypeError, ValueError):
        return float(d)


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def key(s):
    t = unicodedata.normalize("NFKD", str(s or ""))
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    for x in (" jr.", " jr", " sr.", " sr", " iii", " ii", " iv"):
        t = t.replace(x, "")
    return "".join(c for c in t if c.isalnum())


def _get(url, timeout=15):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


# ---------------------------------------------------------------- ladder fits
def fit_prop(rungs, cv):
    """rungs [(strike, P(X>strike))] -> mean, sd = cv*mean. Weighted toward rungs near 50%."""
    num = den = 0.0
    for k, p in rungs:
        if p is None or not (0.03 <= p <= 0.97):
            continue
        z = N.inv_cdf(1 - p)
        d = 1 + cv * z
        if d < 0.25:
            continue
        w = p * (1 - p)
        num += w * k / d
        den += w
    return round(num / den, 2) if den else None


def fit_abs(rungs, sd):
    num = den = 0.0
    for k, p in rungs:
        if p is None or not (0.03 <= p <= 0.97):
            continue
        w = p * (1 - p)
        num += w * (k - sd * N.inv_cdf(1 - p))
        den += w
    return round(num / den, 2) if den else None


def _near50(rungs):
    ok = [(k, p) for k, p in rungs if p is not None]
    if not ok:
        return None
    k, p = min(ok, key=lambda kp: abs(kp[1] - 0.5))
    return f"{k + 0.5:g}+ {p * 100:.0f}%"


# ---------------------------------------------------------------- Kalshi
def _price_now(m):
    bid, ask, last = _f(m.get("yes_bid_dollars")), _f(m.get("yes_ask_dollars")), _f(m.get("last_price_dollars"))
    if bid and ask and 0 < bid <= ask < 1 and ask - bid <= 0.25:
        return (bid + ask) / 2
    return last if last and 0 < last < 1 else None


def _price_at(series, ticker, ts):
    try:
        c = _get(f"{KALSHI}/series/{series}/markets/{ticker}/candlesticks?start_ts={ts - 24 * 3600}"
                 f"&end_ts={ts}&period_interval=60").get("candlesticks") or []
    except Exception:                                # noqa: BLE001
        return None
    c = [x for x in c if (x.get("end_period_ts") or 0) <= ts]
    if not c:
        return None
    x = c[-1]
    bid, ask = _f((x.get("yes_bid") or {}).get("close_dollars")), _f((x.get("yes_ask") or {}).get("close_dollars"))
    if bid and ask and 0 < bid <= ask < 1 and ask - bid <= 0.25:
        return (bid + ask) / 2
    p = _f((x.get("price") or {}).get("close_dollars"))
    return p if p and 0 < p < 1 else None


def _event_code(ha, aa, day):
    import teamabbr as TA
    d = date.fromisoformat(day)
    code = f"{d.year % 100:02d}{MON[d.month - 1]}{d.day:02d}"
    for a in sorted(TA.variants(aa)):
        for h in sorted(TA.variants(ha)):
            try:
                r = {}
                for s in ("KXNBAGAME", "KXNBAPTS", "KXNBATOTAL"):
                    try:
                        r = _get(f"{KALSHI}/events/{s}-{code}{a}{h}")
                    except Exception:                # noqa: BLE001
                        r = {}
                    if r.get("event") or r.get("markets"):
                        break
            except Exception:                        # noqa: BLE001
                continue
            if r.get("event") or r.get("markets"):
                return f"{code}{a}{h}", TA.variants(ha), TA.variants(aa)
    return None, TA.variants(ha), TA.variants(aa)


def kalshi(ha, aa, day, at_ts=None):
    code, hv, av = _event_code(ha, aa, day)
    if not code:
        return {"ok": False, "note": f"no Kalshi event {aa}@{ha} {day}"}
    series = ["KXNBAGAME", "KXNBASPREAD", "KXNBATOTAL"] + list(PROP_SERIES.values())
    mk = {}
    for s in series:
        try:
            mk[s] = _get(f"{KALSHI}/markets?event_ticker={s}-{code}&limit=500").get("markets") or []
        except Exception:                            # noqa: BLE001
            mk[s] = []
    if at_ts:
        jobs = [(s, m) for s in series for m in mk[s]]
        with ThreadPoolExecutor(6) as ex:
            px = list(ex.map(lambda sm: _price_at(sm[0], sm[1]["ticker"], at_ts), jobs))
        for (s, m), p in zip(jobs, px):
            m["_p"] = p
    else:
        for s in series:
            for m in mk[s]:
                m["_p"] = _price_now(m)
    out = {"ok": True, "event": code, "as_of": "tip-60m candle" if at_ts else "live"}
    mr = []
    for m in mk["KXNBAGAME"]:
        suf = str(m.get("ticker", "")).rsplit("-", 1)[-1]
        if suf in hv and m["_p"] is not None:
            out["home_win"] = round(m["_p"], 3)
            mr.append((0.0, m["_p"]))
    for m in mk["KXNBASPREAD"]:
        suf = str(m.get("ticker", "")).rsplit("-", 1)[-1]
        team = "".join(ch for ch in suf if ch.isalpha())
        k, p = _f(m.get("floor_strike")), m["_p"]
        if k is None or p is None:
            continue
        if team in hv:
            mr.append((k, p))
        elif team in av:
            mr.append((-k, 1 - p))
    tr = [(_f(m.get("floor_strike")), m["_p"]) for m in mk["KXNBATOTAL"] if _f(m.get("floor_strike")) is not None]
    out["margin_home"] = fit_abs(mr, MARGIN_SD)
    out["total"] = fit_abs(tr, TOTAL_SD)
    out["total_near50"] = _near50(tr)
    props = {}
    for stat, s in PROP_SERIES.items():
        rows = {}
        for m in mk[s]:
            nm = str(m.get("title") or "").split(":")[0].strip()
            k = _f(m.get("floor_strike"))
            if nm and k is not None:
                rows.setdefault(nm, []).append((k, m["_p"]))
        for nm, rg in rows.items():
            mu = fit_prop(rg, CV[stat])
            if mu is not None:
                props.setdefault(nm, {})[stat] = {"mean": mu, "near50": _near50(rg), "rungs": len(rg)}
    out["props"] = props
    out["n_markets"] = sum(len(v) for v in mk.values())
    return out


# ---------------------------------------------------------------- Polymarket / Vegas
def polymarket(ha, aa, day, home_name=None):
    try:
        import markets as MK
        return MK.polymarket_game(ha, aa, day, home_name)
    except Exception as e:                           # noqa: BLE001
        return {"ok": False, "note": f"{type(e).__name__}"}


def _odds_key():
    for p in (BASE.parent.parent / ".env", BASE.parent / ".env"):
        try:
            for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines():
                k, _, v = ln.partition("=") if "=" in ln else ln.partition(":")
                if k.strip() == "THEODDSAPI_KEY" and v.strip():
                    return v.strip().strip('"').strip("'")
        except OSError:
            pass
    return None


def vegas(home_name, away_name, day):
    """the-odds-api consensus (median over books). One bulk call per day, cached."""
    if not on("BB_ODDSAPI", "1"):
        return {"ok": False, "note": "off"}
    f = CACHE / day / "oddsapi.json"
    data = None
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    calls_f = CACHE / day / "oddsapi_calls.txt"
    try:
        calls = int(calls_f.read_text())
    except (OSError, ValueError):
        calls = 0
    if data is None and day >= datetime.now().date().isoformat() and calls < fenv("BB_ODDSAPI_MAX_PER_DAY", 1):
        k = _odds_key()
        if not k:
            return {"ok": False, "note": "no THEODDSAPI_KEY"}
        try:
            data = _get("https://api.the-odds-api.com/v4/sports/basketball_nba/odds?regions=us"
                        "&markets=h2h,spreads,totals&oddsFormat=american&apiKey=" + urllib.parse.quote(k), 20)
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(data), encoding="utf-8")
        except Exception as e:                       # noqa: BLE001
            return {"ok": False, "note": f"oddsapi {type(e).__name__}"}
        finally:
            calls_f.parent.mkdir(parents=True, exist_ok=True)
            calls_f.write_text(str(calls + 1))
    if not data:
        return {"ok": False, "note": "no odds-api data for this day (budget cap or past date)"}
    nick = lambda n: key(str(n or "").split()[-1]) if n else ""
    hn, an = nick(home_name), nick(away_name)
    ev = next((e for e in data if nick(e.get("home_team")) == hn and nick(e.get("away_team")) == an), None)
    hk, ak = (key(ev.get("home_team")), key(ev.get("away_team"))) if ev else (None, None)
    if not ev:
        return {"ok": False, "note": "game not in odds-api feed"}
    sp, tl, hw = [], [], []
    for b in ev.get("bookmakers") or []:
        for m in b.get("markets") or []:
            oc = {key(o.get("name")): o for o in m.get("outcomes") or []}
            if m.get("key") == "spreads" and hk in oc:
                sp.append(_f(oc[hk].get("point")))
            elif m.get("key") == "totals" and "over" in oc:
                tl.append(_f(oc["over"].get("point")))
            elif m.get("key") == "h2h" and hk in oc and ak in oc:
                imp = lambda a: (100 / (a + 100)) if a > 0 else (-a / (-a + 100))
                ph, pa = imp(oc[hk]["price"]), imp(oc[ak]["price"])
                hw.append(ph / (ph + pa))
    med = lambda xs: (sorted(x for x in xs if x is not None)[len([x for x in xs if x is not None]) // 2]
                      if any(x is not None for x in xs) else None)
    return {"ok": True, "books": len(ev.get("bookmakers") or []), "spread_home": med(sp), "total": med(tl),
            "home_win": round(med(hw), 3) if hw else None}


# ---------------------------------------------------------------- one game
def fetch(ha, aa, day, home_name=None, away_name=None, tip=None, hist=None):
    """Market dict for one game (cached). hist=True (or a past day) uses tip-60m Kalshi candles."""
    f = CACHE / day / f"{aa}@{ha}.json"
    try:
        c = json.loads(f.read_text(encoding="utf-8"))
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(c["fetched_at"])).total_seconds() / 60
        if c.get("hist") or age < fenv("BB_MARKET_TTL_MIN", 30):
            return c
    except (OSError, ValueError, KeyError):
        pass
    if hist is None:
        hist = bool(tip and tip < datetime.now(timezone.utc))
    at_ts = int((tip - timedelta(minutes=60)).timestamp()) if (hist and tip) else None
    out = {"fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "hist": bool(at_ts),
           "date": day, "home_abbr": ha, "away_abbr": aa}
    try:
        out["kalshi"] = kalshi(ha, aa, day, at_ts)
    except Exception as e:                           # noqa: BLE001
        out["kalshi"] = {"ok": False, "note": f"{type(e).__name__}: {e}"[:120]}
    if not at_ts:
        out["polymarket"] = polymarket(ha, aa, day, home_name)
        out["vegas"] = vegas(home_name, away_name, day) if home_name and away_name else {"ok": False}
    out["consensus"] = consensus(out)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(out, indent=1), encoding="utf-8")
    return out


def consensus(m):
    k, p, v = m.get("kalshi") or {}, m.get("polymarket") or {}, m.get("vegas") or {}
    tot, spr, win, src = [], [], [], []
    if k.get("ok"):
        if k.get("total") is not None: tot.append(k["total"])
        if k.get("margin_home") is not None: spr.append(-k["margin_home"])
        if k.get("home_win") is not None: win.append(k["home_win"])
        src.append("Kalshi")
    if p.get("ok"):
        if p.get("total_line") is not None: tot.append(p["total_line"])
        if (p.get("spread_line") or {}).get("home_spread") is not None: spr.append(p["spread_line"]["home_spread"])
        if p.get("home_win") is not None: win.append(p["home_win"])
        src.append("Polymarket")
    if v.get("ok"):
        if v.get("total") is not None: tot.append(v["total"])
        if v.get("spread_home") is not None: spr.append(v["spread_home"])
        if v.get("home_win") is not None: win.append(v["home_win"])
        src.append("Vegas")
    avg = lambda xs: round(sum(xs) / len(xs), 1) if xs else None
    return {"total": avg(tot), "spread_home": avg(spr), "home_win": round(sum(win) / len(win), 3) if win else None,
            "sources": src, "props": k.get("props") or {}}


# ---------------------------------------------------------------- streaks / form
def _player_files(team):
    d = BASE / "data" / "teams" / team / "players"
    return {key(p.stem.replace("_", " ")): p for p in d.glob("*.json")} if d.is_dir() else {}


def form(team, names, day, n=5):
    files, out = _player_files(team), {}
    for nm in names:
        p = files.get(key(nm))
        if not p:
            continue
        try:
            logs = json.loads(p.read_text(encoding="utf-8")).get("game_logs") or []
        except (OSError, ValueError):
            continue
        logs = sorted([g for g in logs if str(g.get("date", "")) < day and (g.get("min") or 0) > 0],
                      key=lambda g: g["date"], reverse=True)
        if not logs:
            continue
        last = logs[:n]
        avg = {s: round(sum((g.get(s) or 0) for g in last) / len(last), 1) for s in ("pts", "reb", "ast", "tpm")}
        streak = None
        for t in (40, 35, 30, 25, 20, 15, 10):
            c = 0
            for g in logs:
                if (g.get("pts") or 0) >= t:
                    c += 1
                else:
                    break
            if c >= 2:
                streak = f"{c} straight {t}+ pts"
                break
        out[nm] = {"games": len(last), "avg": avg, "streak": streak}
    return out


# ---------------------------------------------------------------- post-sim layer
def _scale(p, fct):
    p["min"] = round((p.get("min") or 0) * fct, 1)
    for s in COUNT:
        if isinstance(p.get(s), (int, float)):
            p[s] = round(p[s] * fct, 2)


def _recent_played(team, day, n=3):
    try:
        import recent_minutes as RM
        pl = (RM.load().get("players") or {}).get(team) or {}
    except Exception:                                # noqa: BLE001
        return None
    reg = sorted({e[0] for v in pl.values() for e in v if e[0] < day and e[1] == "Regular Season"})
    dates = reg[-n:] if len(reg) >= 2 else sorted({e[0] for v in pl.values() for e in v if e[0] < day})[-n:]
    if not dates:
        return None
    return {k for k, v in pl.items() if any(e[0] in dates and (e[2] or 0) > 0 for e in v)}


def bench_fix(L, team, day):
    played = _recent_played(team, day)
    if not played:
        return []
    f = fenv("BB_BENCH_NOREC_F", 0.4)
    cut, freed = [], 0.0
    for p in L:
        m = p.get("min") or 0
        if 0 < m < 20 and key(p["name"]) not in played:
            freed += m * (1 - f)
            _scale(p, f)
            cut.append(p["name"])
    rec = [p for p in L if key(p["name"]) in played and (p.get("min") or 0) > 0]
    tot = sum(p["min"] for p in rec)
    for p in rec:
        add = freed * p["min"] / tot if tot else 0
        _scale(p, (p["min"] + add) / p["min"])
    return cut


def star_minutes(L, add):
    act = sorted([p for p in L if (p.get("min") or 0) > 0], key=lambda p: -p["min"])
    if len(act) < 8:
        return []
    got, names = 0.0, []
    for p in act[:2]:
        a = max(0.0, min(add, 40.0 - p["min"]))
        if a > 0:
            _scale(p, (p["min"] + a) / p["min"])
            got += a
            names.append(p["name"])
    tail = act[7:]
    tm = sum(p["min"] for p in tail)
    for p in tail:
        _scale(p, max(0.0, (p["min"] - got * p["min"] / tm) / p["min"]) if tm else 1)
    return names


def _season_start(day):
    try:
        import updater as UP
        ds = sorted(g["tip"].date().isoformat() for g in UP.all_games()
                    if g.get("season_type") == "Regular Season" and g.get("tip"))
        y = int(day[:4]) if day[5:7] >= "08" else int(day[:4]) - 1
        ds = [d for d in ds if d >= f"{y}-08-01"]
        return ds[0] if ds else None
    except Exception:                                # noqa: BLE001
        return None


def early_discount(day, n_poss):
    st = _season_start(day)
    if not st:
        return 0.0
    days = (date.fromisoformat(day) - date.fromisoformat(st)).days
    if days < 0 or days > fenv("BB_EARLY_DAYS", 28):
        return 0.0
    d = fenv("BB_EARLY_TOTAL_PTS", 2.0)
    slow = fenv("BB_SLOW_POSS", 99)
    if n_poss and n_poss < slow:
        d += min(2.0, (slow - n_poss) * 0.5)
    return d


def _shift(dst, new):
    d = new - dst["mean"]
    dst["mean"] = round(new, 1)
    for k in ("p5", "p95", "median"):
        if isinstance(dst.get(k), (int, float)):
            dst[k] = round(dst[k] + d, 1)


def apply(r, home, away, day, market=None, keys=None):
    """In place on a sim result. keys maps home/away/total/margin/lines_home/lines_away to r's names."""
    K = {"home": "home", "away": "away", "total": "total", "margin": "margin",
         "lines_home": "lines_home", "lines_away": "lines_away", "n_poss": "n_poss"} | (keys or {})
    LH, LA = r.get(K["lines_home"]) or [], r.get(K["lines_away"]) or []
    info = {"applied": []}
    _pre = _snap_lines(LH, LA)                       # 2026-10-31: per-run samples follow the shift (see _align_runs)
    if on("BB_BENCH_NOREC"):
        c = bench_fix(LH, home, day) + bench_fix(LA, away, day)
        if c:
            info["applied"].append("bench_norecent")
            info["bench_cut"] = c
    M0 = r[K["margin"]]["mean"]
    if on("BB_CLOSE_STAR_MIN") and abs(M0) < fenv("BB_CLOSE_MARGIN", 6):
        s = star_minutes(LH, fenv("BB_CLOSE_STAR_MIN", 2)) + star_minutes(LA, fenv("BB_CLOSE_STAR_MIN", 2))
        if s:
            info["applied"].append("close_game_star_minutes")
            info["star_plus"] = s
    T0 = r[K["total"]]["mean"]
    T, M = T0, M0
    if on("BB_EARLY_TOTAL"):
        dT = early_discount(day, r.get(K["n_poss"]))
        if dT:
            T -= dT
            info["applied"].append(f"early_total -{dT:g}")
    cons = (market or {}).get("consensus") or {}
    use = market is not None and on("BB_MARKET_PRIOR")
    if use and cons.get("total") is not None:
        w = fenv("BB_PRIOR_W_TOTAL", 0.30)
        T = (1 - w) * T + w * cons["total"]
        info["applied"].append(f"prior_total w{w:g}")
    if use and cons.get("spread_home") is not None:
        w = fenv("BB_PRIOR_W_SPREAD", 0.20)
        M = (1 - w) * M + w * (-cons["spread_home"])
        info["applied"].append(f"prior_spread w{w:g}")
    h0, a0 = r[K["home"]]["mean"], r[K["away"]]["mean"]
    h1, a1 = (T + M) / 2, (T - M) / 2
    _shift(r[K["home"]], h1); _shift(r[K["away"]], a1); _shift(r[K["total"]], T); _shift(r[K["margin"]], M)
    sd = r[K["margin"]].get("std") or MARGIN_SD
    wp = min(0.999, max(0.001, r.get("win_prob_home") or 0.5))
    r["win_prob_home"] = round(N.cdf(N.inv_cdf(wp) + (M - M0) / sd), 4)
    props = cons.get("props") or {}
    pk = {key(n): v for n, v in props.items()}
    wpl = fenv("BB_PRIOR_W_PLAYER", 0.30)
    hit = 0
    for L, ratio in ((LH, h1 / h0 if h0 else 1), (LA, a1 / a0 if a0 else 1)):
        for p in L:
            if isinstance(p.get("pts"), (int, float)):
                p["pts"] = round(p["pts"] * ratio, 2)
            mp = pk.get(key(p["name"])) if use else None
            if not mp:
                continue
            for st in ("pts", "reb", "ast", "tpm"):
                if st in mp and isinstance(p.get(st), (int, float)) and (p.get("min") or 0) > 0:
                    p.setdefault("pre_prior", {})[st] = p[st]
                    p[st] = round((1 - wpl) * p[st] + wpl * mp[st]["mean"], 2)
                    hit += 1
    if hit:
        info["applied"].append(f"prior_players w{wpl:g} ({hit} stat lines)")
    info.update({"before": {"total": T0, "margin_home": M0}, "after": {"total": round(T, 1), "margin_home": round(M, 1)},
                 "market": {k: cons.get(k) for k in ("total", "spread_home", "home_win", "sources")} if cons else None})
    r["market_prior"] = info
    try:
        _align_runs(r, _pre, LH, LA, h1, a1, info)
    except Exception as e:                           # noqa: BLE001 - never break a sim
        info["runs_align_error"] = f"{type(e).__name__}: {e}"[:160]
    return r


# 2026-10-31 (chair fix-on-notice): the hook shifted the summary (expectation, box means) but NOT the
# per-run samples. Every Kalshi line sim_p, joint_p and combo price is counted from score_pairs /
# player_runs, so lines were priced off the PRE-prior sim (POR@UTA: pairs total 249.0 / margin -3.6 vs
# expectation 242.6 / -4.6). Now score_pairs get the same per-team mean shift (dithered integer rounding,
# spread kept) and player_runs pts/reb/ast/tpm get the same ratio the hook applied to that player's line.
_RUN_STATS = ("pts", "reb", "ast", "tpm")


def _snap_lines(LH, LA):
    out = {}
    for side, L in (("home", LH), ("away", LA)):
        for p in L or []:
            for st in _RUN_STATS:
                if isinstance(p.get(st), (int, float)):
                    out[(side, p.get("name"), st)] = float(p[st])
    return out


def _dither(i):
    return (i * 0.6180339887) % 1.0


def _align_runs(r, pre, LH, LA, h1, a1, info):
    if not on("BB_PRIOR_SHIFT_RUNS"):
        return
    sp = r.get("score_pairs")
    if sp:
        n = len(sp)
        mh = sum(x[0] for x in sp) / n
        ma = sum(x[1] for x in sp) / n
        dh, da = h1 - mh, a1 - ma
        for i, x in enumerate(sp):
            u = _dither(i)
            x[0] = int(x[0] + math.floor(dh + u))
            x[1] = int(x[1] + math.floor(da + u))
        info["runs_shift"] = {"home": round(dh, 2), "away": round(da, 2), "n": n}
    pr = r.get("player_runs") or {}
    keys = list(pr.get("keys") or [])
    hit = 0
    for side, L in (("home", LH), ("away", LA)):
        runs = pr.get(side) or {}
        if not isinstance(runs, dict):
            continue
        for p in L or []:
            rows = runs.get(p.get("name"))
            if not rows:
                continue
            for st in _RUN_STATS:
                b = pre.get((side, p.get("name"), st))
                a = p.get(st)
                if st not in keys or not b or not isinstance(a, (int, float)) or abs(a - b) < 1e-9:
                    continue
                j, f = keys.index(st), a / b
                for i, row in enumerate(rows):
                    row[j] = max(0, int(math.floor(row[j] * f + _dither(i))))
                hit += 1
    if hit:
        info["runs_players_scaled"] = hit


def hook(r, home, away, ha, aa, day, tip=None, home_name=None, away_name=None):
    """Called by shadow / gameflow right after the Monte Carlo. Never raises."""
    try:
        mk = None
        if on("BB_MARKET_PRIOR") or on("BB_COACH_MARKET"):
            mk = fetch(ha, aa, day, home_name, away_name, tip)
        apply(r, home, away, day, mk if on("BB_MARKET_PRIOR") else None)
        if mk:
            names = lambda L: [p["name"] for p in sorted(L or [], key=lambda p: -(p.get("min") or 0))[:8]]
            r["market_prior"]["coach"] = {
                "consensus": {k: v for k, v in (mk.get("consensus") or {}).items() if k != "props"},
                "props": {n: v for n, v in (mk.get("consensus") or {}).get("props", {}).items()},
                "form_home": form(home, names(r.get("lines_home")), day),
                "form_away": form(away, names(r.get("lines_away")), day)}
    except Exception as e:                           # noqa: BLE001 - never break a sim
        r.setdefault("market_prior", {})["error"] = f"{type(e).__name__}: {e}"[:160]
    return r


# ---------------------------------------------------------------- coach section
def coach_section(pkt, you_abbr, opp_abbr, is_home, you_box, opp_box):
    if not on("BB_COACH_MARKET"):
        return ""
    mp = (pkt.get("market_prior") or {}).get("coach")
    if not mp:
        return ""
    c = mp.get("consensus") or {}
    ln = ["MARKET (what Vegas/Kalshi/Polymarket expect. A prior to beat, not an order; markets miss too)"]
    bits = []
    if c.get("spread_home") is not None:
        s = c["spread_home"] if is_home else -c["spread_home"]
        bits.append(f"spread {you_abbr} {s:+.1f}")
    if c.get("total") is not None:
        bits.append(f"total {c['total']:.1f}")
    if c.get("home_win") is not None:
        bits.append(f"{you_abbr} win {(c['home_win'] if is_home else 1 - c['home_win']) * 100:.0f}%")
    if bits:
        ln.append("LINE " + ", ".join(bits) + f" ({'/'.join(c.get('sources') or [])})")
    pk = {key(n): v for n, v in (mp.get("props") or {}).items()}
    fh, fa = mp.get("form_home") or {}, mp.get("form_away") or {}
    fy, fo = (fh, fa) if is_home else (fa, fh)
    for lab, box, fm in ((you_abbr, you_box, fy), (opp_abbr, opp_box, fo)):
        rows = []
        for p in sorted(box or [], key=lambda p: -(p.get("min") or 0))[:7]:
            m = pk.get(key(p["name"])) or {}
            f = fm.get(p["name"]) or {}
            if not m and not f.get("streak"):
                continue
            st = " ".join(f"{s} {m[s]['mean']:.1f}" for s in ("pts", "reb", "ast", "tpm") if s in m)
            if f.get("avg"):
                st += f" | last{f['games']} {f['avg']['pts']:.0f}/{f['avg']['reb']:.0f}/{f['avg']['ast']:.0f}"
            if f.get("streak"):
                st += f" | {f['streak']}"
            rows.append(f"{p['name']}: {st}")
        if rows:
            ln.append(f"PROPS {lab} (market mean; last-N pts/reb/ast; streak): " + "; ".join(rows))
    return "\n".join(ln) if len(ln) > 1 else ""


# ---------------------------------------------------------------- closing log
def log_closing(rec):
    """One row per shadow game into logs\\closing_lines.jsonl with the real market lines."""
    if not on("BB_CLOSING_FROM_SHADOW"):
        return None
    try:
        ha, aa, day = rec["home_abbr"], rec["away_abbr"], rec["date"]
        mk = json.loads((CACHE / day / f"{aa}@{ha}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError):
        return None
    c = mk.get("consensus") or {}
    row = {"date": rec["date"], "teams": {"home": rec["home"], "away": rec["away"]}, "source_file": "market_prior",
           "spread": c.get("spread_home"), "total": c.get("total"),
           "line": {"spread_home": c.get("spread_home"), "total": c.get("total"), "home_win": c.get("home_win"),
                    "kalshi": {k: (mk.get("kalshi") or {}).get(k) for k in ("home_win", "margin_home", "total")},
                    "polymarket": {k: (mk.get("polymarket") or {}).get(k) for k in ("home_win", "spread_line", "total_line")},
                    "vegas": {k: (mk.get("vegas") or {}).get(k) for k in ("home_win", "spread_home", "total", "books")}},
           "sim_means": {"home": rec["home_score"].get("mean"), "away": rec["away_score"].get("mean"),
                         "total": rec["total"].get("mean"), "margin": rec["margin_home_minus_away"].get("mean")},
           "edge": None, "event_id": rec.get("event_id"),
           "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"), "timezone": "America/New_York"}
    if c.get("total") is not None and row["sim_means"]["total"] is not None:
        row["edge"] = {"total": round(row["sim_means"]["total"] - c["total"], 1)}
    p = BASE / "logs" / "closing_lines.jsonl"
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")
    return row


