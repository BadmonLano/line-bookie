# -*- coding: utf-8 -*-
r"""
sc_market_prior.py - market lines as a SOFT prior for the soccer sim + a coach MARKET section (2026-10-23).

Mirror of basketball\micro\market_prior.py. The market's number goes into the sim and in front of the
coaches before they coach (a prior to beat, not the truth). Read-only, nothing is ever placed.

Sources (free):
  Kalshi      public trade-api, no key. Per fixture: KX<P>GAME (1X2), KX<P>TOTAL (over 0.5..k.5 ladder ->
              Poisson mean goals + P(over 2.5)), KX<P>BTTS, KX<P>GOAL / KX<P>ANYGOAL (anytime scorer, when
              listed). <P> = EPL, LALIGA, BUNDESLIGA, LIGUE1, SERIEA, MLS, UCL, UEL, UECL. Past games: the
              public candlestick endpoint gives the price SC_HIST_LEAD_MIN (60) min before kickoff.
  Polymarket  sc_markets.polymarket (1X2), live only.
  Vegas       the-odds-api (THEODDSAPI_KEY in bots\.env, free 500 credits/month): ONE call per league per day
              (h2h+totals, region eu = 2 credits), cached in logs\market\<date>\oddsapi_<sport>.json;
              SC_ODDSAPI_MAX_PER_DAY (6) calls per day total; SC_ODDSAPI=0 off. No props (would cost more).
Cache: soccer\logs\market\<date>\<HOME>-v-<AWAY>.json, live refresh after SC_MARKET_TTL_MIN (30).

Switches (0 = off):
  SC_MARKET_PRIOR=1   blend sim toward market: 1X2 by SC_PRIOR_W_1X2 (0.30), mean total goals by
                      SC_PRIOR_W_TOTAL (0.30, goals + xG scaled per side), O2.5 / BTTS by SC_PRIOR_W_OU / SC_PRIOR_W_BTTS
                      (0.30), anytime scorer by SC_PRIOR_W_SCORER (0.30). Scorelines (top_scores) are left as simmed.
  SC_PRIOR_COACHED=1  same blend on the coached N-sim (the single featured coached match is never changed)
  SC_COACH_MARKET=1   coach brief gets the MARKET line
  SC_CLOSING_LOG=1    closing snapshot also writes the full market to soccer\logs\closing_lines.jsonl
"""
import json
import math
import os
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C

KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
CACHE = Path(os.environ.get("SC_MARKET_DIR") or (C.LOGS / "market"))
PFX = {"epl": "EPL", "la_liga": "LALIGA", "bundesliga": "BUNDESLIGA", "ligue_1": "LIGUE1", "serie_a": "SERIEA",
       "mls": "MLS", "Champions League": "UCL", "Europa League": "UEL", "Conference League": "UECL"}
SPORT = {"epl": "soccer_epl", "la_liga": "soccer_spain_la_liga", "bundesliga": "soccer_germany_bundesliga",
         "ligue_1": "soccer_france_ligue_one", "serie_a": "soccer_italy_serie_a", "mls": "soccer_usa_mls",
         "Champions League": "soccer_uefa_champs_league", "Europa League": "soccer_uefa_europa_league",
         "Conference League": "soccer_uefa_europa_conference_league"}
_EVCACHE = {}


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


def _same(a, b):
    import sc_markets as K
    return K._same(a, b)


# ---------------------------------------------------------------- poisson helpers
def p_over(lam, k):
    """P(goals > k) for integer-half line k (k=2.5 -> P(X>=3))."""
    n = int(math.floor(k))
    cdf = sum(math.exp(-lam) * lam ** i / math.factorial(i) for i in range(n + 1))
    return 1 - cdf


def fit_total(rungs):
    """rungs [(line, P(over))] -> Poisson mean total goals (weighted least squares on a grid)."""
    ok = [(k, p) for k, p in rungs if p is not None and 0.02 <= p <= 0.98]
    if not ok:
        return None
    best, bl = None, None
    for i in range(40, 701):
        lam = i / 100
        e = sum(p * (1 - p) * (p_over(lam, k) - p) ** 2 / max(1e-4, p * (1 - p)) for k, p in ok)
        if best is None or e < best:
            best, bl = e, lam
    return round(bl, 2)


def lam_from_over25(p):
    if p is None or not (0.02 < p < 0.98):
        return None
    lo, hi = 0.3, 7.0
    for _ in range(50):
        mid = (lo + hi) / 2
        if p_over(mid, 2.5) < p:
            lo = mid
        else:
            hi = mid
    return round((lo + hi) / 2, 2)


# ---------------------------------------------------------------- Kalshi
def _price_now(m):
    bid, ask, last = _f(m.get("yes_bid_dollars")), _f(m.get("yes_ask_dollars")), _f(m.get("last_price_dollars"))
    if bid and ask and 0 < bid <= ask < 1 and ask - bid <= 0.25:
        return (bid + ask) / 2
    return last if last and 0 < last < 1 else None


def _price_at(series, ticker, ts):
    try:
        c = C.get_json(f"{KALSHI}/series/{series}/markets/{ticker}/candlesticks?start_ts={ts - 24 * 3600}"
                       f"&end_ts={ts}&period_interval=60", throttle=0.1).get("candlesticks") or []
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


def _events(series, hist):
    k = (series, hist)
    if k in _EVCACHE:
        return _EVCACHE[k]
    out, cur = [], ""
    for _ in range(4 if hist else 1):
        url = f"{KALSHI}/events?series_ticker={series}&limit=200" + ("" if hist else "&status=open")
        if cur:
            url += "&cursor=" + urllib.parse.quote(cur)
        try:
            d = C.get_json(url, throttle=0.1)
        except Exception:                            # noqa: BLE001
            break
        out += d.get("events") or []
        cur = d.get("cursor") or ""
        if not cur:
            break
    _EVCACHE[k] = out
    return out


def _find_event(series, home, away, when, hist):
    tag = when.strftime("%y%b%d").upper() if when else ""
    best = None
    for e in _events(series, hist):
        et = e.get("event_ticker") or ""
        if tag and tag not in et:
            continue
        parts = [x.strip() for x in (e.get("title") or "").split(" vs ")]
        if len(parts) != 2:
            continue
        h, a = _same(parts[0], home), _same(parts[1], away)
        if h and a:
            return e, parts
        if (h or a) and tag and best is None:
            best = (e, parts)
    return best if best else (None, None)


def kalshi(league, comp, home, away, when, at_ts=None):
    p = PFX.get(comp) or PFX.get(league)
    if not p:
        return {"ok": False, "note": f"no Kalshi series for {comp or league}"}
    ev, parts = _find_event(f"KX{p}GAME", home, away, when, bool(at_ts))
    if not ev:
        return {"ok": False, "note": f"no Kalshi event {home} v {away}"}
    suf = ev["event_ticker"].split("-", 1)[1]
    series = {"game": f"KX{p}GAME", "total": f"KX{p}TOTAL", "btts": f"KX{p}BTTS",
              "goal": f"KX{p}ANYGOAL" if p == "EPL" else f"KX{p}GOAL"}
    mk = {}
    for k, s in series.items():
        try:
            mk[k] = C.get_json(f"{KALSHI}/markets?event_ticker={s}-{suf}&limit=500", throttle=0.1).get("markets") or []
        except Exception:                            # noqa: BLE001
            mk[k] = []
    if p == "EPL" and not mk["goal"]:
        try:
            mk["goal"] = C.get_json(f"{KALSHI}/markets?event_ticker=KXEPLGOAL-{suf}&limit=500", throttle=0.1).get("markets") or []
            series["goal"] = "KXEPLGOAL"
        except Exception:                            # noqa: BLE001
            pass
    for k, ms in mk.items():
        for m in ms:
            m["_p"] = _price_at(series[k], m["ticker"], at_ts) if at_ts else _price_now(m)
    out = {"ok": True, "event": suf, "title": ev.get("title"), "as_of": "ko-60m candle" if at_ts else "live"}
    raw = {}
    for m in mk["game"]:
        nm = (m.get("yes_sub_title") or "").strip()
        side = "draw" if nm.lower() in ("tie", "draw") else ("home" if _same(nm, parts[0]) else "away")
        raw[side] = m["_p"]
    if all(raw.get(s) for s in ("home", "draw", "away")):
        t = sum(raw[s] for s in ("home", "draw", "away"))
        out["p1x2"] = [round(raw[s] / t, 4) for s in ("home", "draw", "away")]
    rungs = [(_f(m.get("floor_strike")), m["_p"]) for m in mk["total"] if _f(m.get("floor_strike")) is not None]
    out["total"] = fit_total(rungs)
    o25 = [p for k, p in rungs if k == 2.5 and p is not None]
    out["over25"] = round(o25[0], 4) if o25 else (round(p_over(out["total"], 2.5), 4) if out["total"] else None)
    bt = [m["_p"] for m in mk["btts"] if m["_p"] is not None]
    out["btts"] = round(bt[0], 4) if bt else None
    sc = {}
    for m in mk["goal"]:
        nm = (m.get("yes_sub_title") or str(m.get("title") or "").split(":")[0]).strip()
        if nm and m["_p"] is not None:
            sc[nm] = round(m["_p"], 4)
    out["scorers"] = sc
    out["n_markets"] = sum(len(v) for v in mk.values())
    return out


# ---------------------------------------------------------------- Polymarket / Vegas
def polymarket(league, comp, home, away, when):
    try:
        import sc_markets as K
        r = K.polymarket(league, comp, home, away, when)
    except Exception as e:                           # noqa: BLE001
        return {"ok": False, "note": type(e).__name__}
    if not r:
        return {"ok": False, "note": "no Polymarket event"}
    try:
        v = [float(r[k]["mid"]) for k in ("home", "draw", "away")]
    except (KeyError, TypeError, ValueError):
        return {"ok": False, "note": "incomplete 1X2"}
    s = sum(v)
    if s <= 0 or min(v) < 0.01 or max(v) > 0.98:      # settled / dead book
        return {"ok": False, "note": "no live prices"}
    return {"ok": True, "slug": r.get("slug"), "p1x2": [round(x / s, 4) for x in v]}


def vegas(league, comp, home, away, when):
    if not on("SC_ODDSAPI"):
        return {"ok": False, "note": "off"}
    sport = SPORT.get(comp) or SPORT.get(league)
    if not sport or not when:
        return {"ok": False, "note": "no odds-api sport"}
    day = when.strftime("%Y-%m-%d")
    f = CACHE / day / f"oddsapi_{sport}.json"
    data = C.read_json(f)
    cf = CACHE / day / "oddsapi_calls.txt"
    try:
        calls = int(cf.read_text())
    except (OSError, ValueError):
        calls = 0
    if data is None and day >= C.now_et().strftime("%Y-%m-%d") and calls < fenv("SC_ODDSAPI_MAX_PER_DAY", 6):
        k = C.env_key("THEODDSAPI_KEY")
        if not k:
            return {"ok": False, "note": "no THEODDSAPI_KEY"}
        try:
            data = C.get_json(f"https://api.the-odds-api.com/v4/sports/{sport}/odds?regions=eu&markets=h2h,totals"
                              f"&oddsFormat=decimal&apiKey=" + urllib.parse.quote(k), retries=0)
            C.write_json(f, data)
        except Exception as e:                       # noqa: BLE001
            return {"ok": False, "note": f"oddsapi {type(e).__name__}"}
        finally:
            cf.parent.mkdir(parents=True, exist_ok=True)
            cf.write_text(str(calls + 1))
    if not data:
        return {"ok": False, "note": "no odds-api data (budget cap or past date)"}
    ev = next((e for e in data if _same(e.get("home_team"), home) and _same(e.get("away_team"), away)), None)
    if not ev:
        return {"ok": False, "note": "fixture not in odds-api feed"}
    hs, o25 = [], []
    for b in ev.get("bookmakers") or []:
        for m in b.get("markets") or []:
            oc = {o.get("name"): o for o in m.get("outcomes") or []}
            if m.get("key") == "h2h" and len(oc) == 3:
                try:
                    imp = [1 / oc[ev["home_team"]]["price"], 1 / oc["Draw"]["price"], 1 / oc[ev["away_team"]]["price"]]
                except (KeyError, ZeroDivisionError, TypeError):
                    continue
                s = sum(imp)
                hs.append([x / s for x in imp])
            elif m.get("key") == "totals":
                ov = next((o for o in m.get("outcomes") or [] if o.get("name") == "Over" and o.get("point") == 2.5), None)
                un = next((o for o in m.get("outcomes") or [] if o.get("name") == "Under" and o.get("point") == 2.5), None)
                if ov and un:
                    a, b2 = 1 / ov["price"], 1 / un["price"]
                    o25.append(a / (a + b2))
    med = lambda xs: sorted(xs)[len(xs) // 2] if xs else None
    p1 = [round(med([h[i] for h in hs]), 4) for i in range(3)] if hs else None
    if p1:
        s = sum(p1); p1 = [round(x / s, 4) for x in p1]
    ov = med(o25)
    return {"ok": True, "books": len(ev.get("bookmakers") or []), "p1x2": p1,
            "over25": round(ov, 4) if ov else None, "total": lam_from_over25(ov)}


# ---------------------------------------------------------------- one fixture
def _cache_file(day, home, away):
    nm = lambda s: "".join(ch for ch in C.norm(s) if ch.isalnum())[:24]
    return CACHE / day / f"{nm(home)}-v-{nm(away)}.json"


def fetch(league, comp, home, away, when, hist=None, force=False):
    """Market dict for one fixture (cached). hist=True (or past kickoff) uses ko-60m Kalshi candles."""
    day = when.strftime("%Y-%m-%d") if when else C.now_et().strftime("%Y-%m-%d")
    f = _cache_file(day, home, away)
    c = C.read_json(f)
    if c and not force:
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(c["fetched_at"])).total_seconds() / 60
            if c.get("hist") or age < fenv("SC_MARKET_TTL_MIN", 30):
                return c
        except (KeyError, ValueError):
            pass
    if hist is None:
        hist = bool(when and when < C.now_et())
    at_ts = int((when - timedelta(minutes=fenv("SC_HIST_LEAD_MIN", 60))).timestamp()) if (hist and when) else None
    out = {"fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "hist": bool(at_ts),
           "date": day, "league": league, "comp": comp, "home": home, "away": away,
           "kickoff": when.isoformat() if when else None}
    try:
        out["kalshi"] = kalshi(league, comp, home, away, when, at_ts)
    except Exception as e:                           # noqa: BLE001
        out["kalshi"] = {"ok": False, "note": f"{type(e).__name__}: {e}"[:120]}
    if not at_ts:
        out["polymarket"] = polymarket(league, comp, home, away, when)
        out["vegas"] = vegas(league, comp, home, away, when)
    out["consensus"] = consensus(out)
    C.write_json(f, out)
    return out


def consensus(m):
    p1, tot, o25, src = [], [], [], []
    for name, k in (("Kalshi", "kalshi"), ("Polymarket", "polymarket"), ("Vegas", "vegas")):
        d = m.get(k) or {}
        if not d.get("ok"):
            continue
        used = False
        if d.get("p1x2"):
            p1.append(d["p1x2"]); used = True
        if d.get("total") is not None:
            tot.append(d["total"]); used = True
        if d.get("over25") is not None:
            o25.append(d["over25"])
        if used:
            src.append(name)
    k = m.get("kalshi") or {}
    avg = lambda xs: round(sum(xs) / len(xs), 4) if xs else None
    p = [avg([x[i] for x in p1]) for i in range(3)] if p1 else None
    return {"p1x2": p, "total": avg(tot), "over25": avg(o25), "btts": k.get("btts") if k.get("ok") else None,
            "scorers": (k.get("scorers") or {}) if k.get("ok") else {}, "sources": src}


# ---------------------------------------------------------------- blend
def blend(p, goals, over25, btts, cons):
    """Pure blend on plain numbers -> (p, goals, over25, btts, applied). Used by the sim layer and the backtest."""
    applied = []
    if not cons:
        return p, goals, over25, btts, applied
    if cons.get("p1x2") and p:
        w = fenv("SC_PRIOR_W_1X2", 0.30)
        q = [(1 - w) * a + w * b for a, b in zip(p, cons["p1x2"])]
        s = sum(q); p = [round(x / s, 4) for x in q]
        applied.append(f"prior_1x2 w{w:g}")
    if cons.get("total") is not None and goals:
        w = fenv("SC_PRIOR_W_TOTAL", 0.30)
        t0 = goals[0] + goals[1]
        t = (1 - w) * t0 + w * cons["total"]
        r = t / t0 if t0 else 1
        goals = [round(goals[0] * r, 3), round(goals[1] * r, 3)]
        applied.append(f"prior_total w{w:g}")
    if cons.get("over25") is not None and over25 is not None:
        w = fenv("SC_PRIOR_W_OU", 0.30)
        over25 = round((1 - w) * over25 + w * cons["over25"], 4)
        applied.append(f"prior_o25 w{w:g}")
    if cons.get("btts") is not None and btts is not None:
        w = fenv("SC_PRIOR_W_BTTS", 0.30)
        btts = round((1 - w) * btts + w * cons["btts"], 4)
        applied.append(f"prior_btts w{w:g}")
    return p, goals, over25, btts, applied


def apply(mc, market):
    """In place on a soccer monte_carlo dict."""
    cons = (market or {}).get("consensus") or {}
    m = mc["mean"]
    p0 = [mc["home_win"], mc["draw"], mc["away_win"]]
    g0 = [m["home_goals"], m["away_goals"]]
    before = {"p": p0, "goals": g0, "over25": mc.get("over25"), "btts": mc.get("btts")}
    p, g, o25, bt, applied = blend(p0, g0, mc.get("over25"), mc.get("btts"), cons)
    mc["home_win"], mc["draw"], mc["away_win"] = p
    for i, s in enumerate(("home", "away")):
        r = g[i] / g0[i] if g0[i] else 1
        m[s + "_goals"] = g[i]
        m[s + "_xg"] = round(m[s + "_xg"] * r, 3)
    if o25 is not None:
        mc["over25"] = o25
    if bt is not None:
        mc["btts"] = bt
    sc = {"".join(ch for ch in C.norm(k) if ch.isalnum()): v for k, v in (cons.get("scorers") or {}).items()}
    hit = 0
    if sc:
        w = fenv("SC_PRIOR_W_SCORER", 0.30)
        for s in ("home", "away"):
            for row in (mc.get("players") or {}).get(s) or []:
                v = sc.get("".join(ch for ch in C.norm(row.get("name")) if ch.isalnum()))
                if v is not None and isinstance(row.get("anytime"), (int, float)):
                    row["anytime_pre_prior"] = row["anytime"]
                    row["anytime"] = round((1 - w) * row["anytime"] + w * v, 4)
                    hit += 1
        if hit:
            applied.append(f"prior_scorers w{w:g} ({hit})")
    mc["market_prior"] = {"applied": applied, "before": before,
                          "after": {"p": p, "goals": g, "over25": mc.get("over25"), "btts": mc.get("btts")},
                          "market": {k: cons.get(k) for k in ("p1x2", "total", "over25", "btts", "sources")}}
    return mc


def hook(mc, prep, when=None):
    """Called by sc_flow.run_sim right after the Monte Carlo. Never raises."""
    try:
        if not (on("SC_MARKET_PRIOR") or on("SC_COACH_MARKET")):
            return mc
        when = when or prep.get("when")
        mk = fetch(prep["league"], prep.get("comp"), prep["home"]["name"], prep["away"]["name"], when)
        if on("SC_MARKET_PRIOR"):
            apply(mc, mk)
        else:
            mc["market_prior"] = {"applied": [], "market": {k: (mk.get("consensus") or {}).get(k)
                                                            for k in ("p1x2", "total", "over25", "btts", "sources")}}
        cons = mk.get("consensus") or {}
        mc["market_prior"]["coach"] = {k: cons.get(k) for k in ("p1x2", "total", "over25", "btts", "sources")}
        mc["market_prior"]["coach"]["scorers"] = dict(sorted((cons.get("scorers") or {}).items(), key=lambda x: -x[1])[:8])
        mc["market_prior"]["sources_detail"] = {k: {"ok": (mk.get(k) or {}).get("ok"), "note": (mk.get(k) or {}).get("note")}
                                                for k in ("kalshi", "polymarket", "vegas")}
    except Exception as e:                           # noqa: BLE001 - never break a sim
        mc.setdefault("market_prior", {})["error"] = f"{type(e).__name__}: {e}"[:160]
    return mc


def apply_coached(cmc, sim_mc):
    """Same blend on the coached N-sim, from the market already fetched for the sim. Never raises."""
    try:
        if not (on("SC_MARKET_PRIOR") and on("SC_PRIOR_COACHED")):
            return cmc
        c = (sim_mc.get("market_prior") or {}).get("coach")
        if c:
            apply(cmc, {"consensus": c})
    except Exception as e:                           # noqa: BLE001
        cmc.setdefault("market_prior", {})["error"] = f"{type(e).__name__}: {e}"[:160]
    return cmc


# ---------------------------------------------------------------- coach section
def coach_line(sim, side):
    if not on("SC_COACH_MARKET"):
        return ""
    c = (sim.get("market_prior") or {}).get("coach") or {}
    if not c or not c.get("sources"):
        return ""
    bits = []
    if c.get("p1x2"):
        h, d, a = c["p1x2"]
        w, l = (h, a) if side == "home" else (a, h)
        bits.append(f"you W {w:.0%} D {d:.0%} L {l:.0%}")
    if c.get("total") is not None:
        bits.append(f"goals {c['total']:.2f}")
    if c.get("over25") is not None:
        bits.append(f"O2.5 {c['over25']:.0%}")
    if c.get("btts") is not None:
        bits.append(f"BTTS {c['btts']:.0%}")
    ln = "MARKET (" + "/".join(c["sources"]) + "; a prior to beat, not an order): " + " | ".join(bits)
    if c.get("scorers"):
        ln += " | anytime: " + ", ".join(f"{k.split()[-1]} {v:.0%}" for k, v in list(c["scorers"].items())[:6])
    return ln


# ---------------------------------------------------------------- closing log
def log_closing(f, home, away):
    """Fresh market for a fixture 0..20 min before kickoff -> soccer\\logs\\closing_lines.jsonl."""
    if not on("SC_CLOSING_LOG"):
        return None
    mk = fetch(f["league"], f.get("comp"), home, away, f["date"], force=True)
    row = {"ts": C.now_et().isoformat(), "event": str(f["event"]), "league": f["league"], "comp": f.get("comp"),
           "home": home, "away": away, "kickoff": f["date"].isoformat(), "consensus": mk.get("consensus"),
           "kalshi": {k: (mk.get("kalshi") or {}).get(k) for k in ("ok", "p1x2", "total", "over25", "btts")},
           "polymarket": {k: (mk.get("polymarket") or {}).get(k) for k in ("ok", "p1x2")},
           "vegas": {k: (mk.get("vegas") or {}).get(k) for k in ("ok", "p1x2", "over25", "total", "books")}}
    C.append_jsonl(C.LOGS / "closing_lines.jsonl", row)
    return row


# ---------------------------------------------------------------- backtest
def _rps(p, o):
    c1 = p[0] - (o == 0); c2 = p[0] + p[1] - (o in (0, 1))
    return (c1 * c1 + c2 * c2) / 2


def backtest(files, out_path=None):
    """Graded-game backtest on stored pre-game rows (retro + auto), Kalshi ko-60m prices."""
    import sc_autolog as AL
    rows = {}
    for fp in files:
        for r in C.read_jsonl(fp):
            if r.get("event") and r.get("p"):
                ko = AL._ko(r)
                if ko and C.to_et(r["ts"]) and (r.get("retro") or C.to_et(r["ts"]) < ko):
                    rows[str(r["event"])] = r
    res = []
    for ev, r in rows.items():
        ko = AL._ko(r)
        try:
            fin = AL.espn_final(r.get("slug") or C.LEAGUES.get(r["league"], {}).get("espn"), ev)
        except Exception:                            # noqa: BLE001
            fin = None
        if not fin:
            continue
        o = 0 if fin["home"] > fin["away"] else (1 if fin["home"] == fin["away"] else 2)
        mk = fetch(r["league"], r.get("comp"), r["home"], r["away"], ko, hist=True)
        cons = mk.get("consensus") or {}
        p1, g1, o1, b1, ap = blend(r["p"], r.get("goals"), r.get("over25"), r.get("btts"), cons)
        tg = fin["home"] + fin["away"]
        res.append({"event": ev, "date": ko.strftime("%Y-%m-%d"), "comp": r.get("comp") or r["league"],
                    "game": f"{r['home']} v {r['away']}", "score": f"{fin['home']}-{fin['away']}", "o": o,
                    "kalshi": bool(cons.get("sources")), "mkt": cons.get("p1x2"),
                    "rps0": _rps(r["p"], o), "rps1": _rps(p1, o),
                    "rpsK": _rps(cons["p1x2"], o) if cons.get("p1x2") else None,
                    "win0": max(range(3), key=lambda i: r["p"][i]) == o, "win1": max(range(3), key=lambda i: p1[i]) == o,
                    "gerr0": abs(sum(r["goals"]) - tg) if r.get("goals") else None,
                    "gerr1": abs(sum(g1) - tg) if g1 else None,
                    "gbias0": (sum(r["goals"]) - tg) if r.get("goals") else None,
                    "gbias1": (sum(g1) - tg) if g1 else None,
                    "o25_0": r.get("over25"), "o25_1": o1, "over": tg > 2, "btts0": r.get("btts"), "btts1": b1,
                    "bttsY": fin["home"] > 0 and fin["away"] > 0, "applied": ap})

    def summ(rs):
        mean = lambda xs: round(sum(xs) / len(xs), 4) if xs else None
        br = lambda key, y: mean([(x[key] - (1.0 if x[y] else 0.0)) ** 2 for x in rs if x.get(key) is not None])
        k = [x for x in rs if x["rpsK"] is not None]
        return {"n": len(rs), "n_with_market": len(k),
                "rps_before": mean([x["rps0"] for x in rs]), "rps_after": mean([x["rps1"] for x in rs]),
                "rps_kalshi_only_on_n_market": mean([x["rpsK"] for x in k]),
                "rps_before_on_n_market": mean([x["rps0"] for x in k]), "rps_after_on_n_market": mean([x["rps1"] for x in k]),
                "winners_before": sum(x["win0"] for x in rs), "winners_after": sum(x["win1"] for x in rs),
                "goals_mae_before": mean([x["gerr0"] for x in rs if x["gerr0"] is not None]),
                "goals_mae_after": mean([x["gerr1"] for x in rs if x["gerr1"] is not None]),
                "goals_bias_before": mean([x["gbias0"] for x in rs if x["gbias0"] is not None]),
                "goals_bias_after": mean([x["gbias1"] for x in rs if x["gbias1"] is not None]),
                "brier_o25_before": br("o25_0", "over"), "brier_o25_after": br("o25_1", "over"),
                "brier_btts_before": br("btts0", "bttsY"), "brier_btts_after": br("btts1", "bttsY")}
    out = {"made": C.now_et().isoformat(), "weights": {k: fenv(k, 0.30) for k in ("SC_PRIOR_W_1X2", "SC_PRIOR_W_TOTAL", "SC_PRIOR_W_OU", "SC_PRIOR_W_BTTS")},
           "all": summ(res), "by_day": {d: summ([x for x in res if x["date"] == d]) for d in sorted({x["date"] for x in res})},
           "games": res}
    if out_path:
        C.write_json(out_path, out)
    return out


if __name__ == "__main__":
    a = sys.argv[1:]
    if a and a[0] == "backtest":
        import glob
        o = backtest(a[1:], C.LOGS / "market" / "backtest_soccer_prior.json")
        print(json.dumps({"all": o["all"], "by_day": o["by_day"]}, indent=1))
    elif a:
        print(json.dumps(fetch(a[0], a[1] if a[1] != "-" else None, a[2], a[3], C.to_et(a[4])), indent=1, default=str))
