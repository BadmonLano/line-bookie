# -*- coding: utf-8 -*-
r"""
sc_strength.py - cross-league team strength from ESPN results only (2026-10-17, Phase 4c).

One Poisson attack/defence model over every match we can read from ESPN scoreboards since
Jan 2025: the six full leagues, the domestic leagues of every UCL/UEL/UECL club, the UEFA comps
(incl. qualifying), the six domestic cups and the English/Spanish/German/French/Italian lower
tiers. European and cup ties are the links that put leagues on one scale.

  observed  = 0.5 x goals + 0.5 x shot proxy (0.105/shot, 0.32/SOT) where ESPN has shots, else goals
  model     = mu * att_i * def_j * h (h = home factor, 1 at a neutral venue)
  weights   = half-life HALF_LIFE days; each team shrinks to its league mean (K_TEAM expected goals)
  output    _shared\strength\ratings.json: teams (espn id -> att, def, league slug, n, form),
            league coefficients coef = mean(att) / mean(def) relative to the EPL, GAMMA (fitted
            spread on 2025-26 European results), home factor
Optional seed: data_sources.clubelo (default off) - not needed; this file is ESPN-only.

CLI: python sc_strength.py fetch | fit | backtest | participants | all
"""
import json
import math
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C

ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer"
DIR = C.SHARED / "strength"
RATINGS = DIR / "ratings.json"
PARTS = DIR / "participants.json"
BACKTEST = DIR / "backtest.json"
START = "202501"
UEFA = {"uefa.champions": "UCL", "uefa.europa": "UEL", "uefa.europa.conf": "UECL"}
UEFA_Q = ["uefa.champions_qual", "uefa.europa_qual", "uefa.europa.conf_qual"]
CUPS = {"eng.fa": "FA Cup", "eng.league_cup": "Carabao Cup", "esp.copa_del_rey": "Copa del Rey",
        "ger.dfb_pokal": "DFB-Pokal", "fra.coupe_de_france": "Coupe de France", "ita.coppa_italia": "Coppa Italia"}
LOWER = {"eng.2": 2, "eng.3": 3, "eng.4": 4, "esp.2": 2, "ger.2": 2, "ger.3": 3, "fra.2": 2, "ita.2": 2}
FULL_SLUG = {"eng.1": "epl", "esp.1": "la_liga", "ger.1": "bundesliga", "fra.1": "ligue_1", "ita.1": "serie_a", "usa.1": "mls"}
HALF_LIFE = 240.0
K_TEAM = 6.0
MIN_LINKS = 30
GPS, GPSOT = 0.105, 0.32
NON_LEAGUE = set(UEFA) | set(UEFA_Q) | set(CUPS) | {"usa.open"}


def _months(start=START, end=None):
    d = C.now_et()
    end = end or f"{d.year}{d.month:02d}"
    y, m = int(start[:4]), int(start[4:])
    out = []
    while f"{y}{m:02d}" <= end:
        out.append(f"{y}{m:02d}")
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def _parse(e, slug):
    c = (e.get("competitions") or [{}])[0]
    st = ((e.get("status") or {}).get("type") or {})
    row = {"id": str(e.get("id")), "date": e.get("date"), "slug": slug, "completed": bool(st.get("completed")),
           "neutral": bool(c.get("neutralSite")), "stage": (e.get("season") or {}).get("slug") or "",
           "status": st.get("name"), "name": e.get("shortName") or e.get("name")}
    for t in c.get("competitors") or []:
        s = {x.get("name"): x.get("displayValue") for x in t.get("statistics") or []}
        num = lambda k: (float(s[k]) if s.get(k) not in (None, "") else None)
        tm = t.get("team") or {}
        side = t.get("homeAway")
        if side not in ("home", "away"):
            continue
        row[side] = {"id": str(tm.get("id")), "name": tm.get("displayName"), "abbr": tm.get("abbreviation"),
                     "goals": int(t["score"]) if str(t.get("score") or "").isdigit() else None,
                     "shots": num("totalShots"), "sot": num("shotsOnTarget"), "winner": t.get("winner"),
                     "color": tm.get("color"), "alt": tm.get("alternateColor"),
                     "pens": (t.get("shootoutScore") if t.get("shootoutScore") is not None else None)}
    return row


def mfile(slug):
    return DIR / f"m_{slug}.json"


def fetch_slug(slug, refresh_months=2):
    """Monthly ESPN scoreboards since START; past months are cached, the last `refresh_months` re-read."""
    old = C.read_json(mfile(slug), {}) or {}
    rows = {r["id"]: r for r in old.get("matches", [])}
    done = set(old.get("months", []))
    ms = _months()
    errs = 0
    for ym in ms:
        if ym in done and ym not in ms[-refresh_months:]:
            continue
        try:
            d = C.get_json(f"{ESPN}/{slug}/scoreboard?dates={ym}&limit=500")
        except Exception:                               # noqa: BLE001
            errs += 1
            continue
        for e in d.get("events") or []:
            r = _parse(e, slug)
            if r.get("home") and r.get("away"):
                rows[r["id"]] = r
        done.add(ym)
    DIR.mkdir(parents=True, exist_ok=True)
    C.write_json(mfile(slug), {"slug": slug, "fetched": C.now_et().isoformat(), "months": sorted(done),
                               "matches": sorted(rows.values(), key=lambda r: r["date"] or "")}, indent=None)
    return {"slug": slug, "matches": len(rows), "errors": errs}


def participants(refresh=False):
    """UCL/UEL/UECL 2026-27 league-phase clubs with their domestic league slug (ESPN defaultLeague)."""
    old = C.read_json(PARTS, {}) or {}
    if old.get("comps") and not refresh:
        return old
    out = {"fetched": C.now_et().isoformat(), "comps": {}, "teams": dict(old.get("teams") or {})}
    for slug, short in UEFA.items():
        d = C.get_json(f"{ESPN}/{slug}/teams?limit=200")
        ts = [w.get("team") or w for w in d["sports"][0]["leagues"][0]["teams"]]
        out["comps"][short] = [str(t["id"]) for t in ts]
        for t in ts:
            tid = str(t["id"])
            if tid in out["teams"] and out["teams"][tid].get("league_slug"):
                continue
            try:
                info = C.get_json(f"{ESPN}/{slug}/teams/{tid}").get("team") or {}
            except Exception:                           # noqa: BLE001
                info = {}
            dl = info.get("defaultLeague") or {}
            out["teams"][tid] = {"name": t.get("displayName"), "abbr": t.get("abbreviation"), "slug": t.get("slug"),
                                 "color": t.get("color"), "alt": t.get("alternateColor"),
                                 "league_slug": dl.get("slug"), "league_name": dl.get("name")}
    C.write_json(PARTS, out)
    return out


def slugs_needed():
    p = participants()
    dom = sorted({t["league_slug"] for t in p["teams"].values() if t.get("league_slug")} - set(FULL_SLUG))
    dom = [s for s in dom if not s.startswith("uefa.") and "promotion" not in s]   # ESPN has no league feed for ~27 clubs
    return list(UEFA) + UEFA_Q + list(CUPS) + list(LOWER) + dom


def fetch_all():
    out = []
    for s in slugs_needed():
        out.append(fetch_slug(s))
    return out


# ── match pool ───────────────────────────────────────────────────────────────────────────
def matches(until=None):
    """All completed matches (dedup by event id) from the strength files + the six full-league files."""
    import sc_data as D
    rows = {}
    for f in DIR.glob("m_*.json"):
        for r in (C.read_json(f, {}) or {}).get("matches", []):
            if r.get("completed") and r["home"].get("goals") is not None and r["away"].get("goals") is not None:
                rows[r["id"]] = r
    for slug, lg in FULL_SLUG.items():
        if lg not in C.LEAGUES:
            continue
        for f in C.SHARED.glob(f"matches_{lg}_*.json"):
            for m in (C.read_json(f, {}) or {}).get("matches", []):
                if not m.get("completed") or m["home"].get("goals") is None or m["away"].get("goals") is None:
                    continue
                if (m.get("date") or "") < START[:4] + "-" + START[4:]:
                    continue
                rows[str(m["id"])] = {"id": str(m["id"]), "date": m["date"], "slug": slug, "completed": True, "neutral": False,
                                      "stage": m.get("season_type") or "",
                                      "home": {k: (str(m["home"][k]) if k == "id" else m["home"].get(k)) for k in ("id", "name", "abbr", "goals", "shots", "sot")},
                                      "away": {k: (str(m["away"][k]) if k == "id" else m["away"].get(k)) for k in ("id", "name", "abbr", "goals", "shots", "sot")}}
    _ex = ("all-star", "all star", "allstar", "exhibition", "friendly", "friendlies", "showcase")
    rows = {k: r for k, r in rows.items()
            if not any(w in " ".join(str(x or "") for x in (r.get("stage"), r.get("name"), r["home"].get("name"), r["away"].get("name"))).lower()
                       for w in _ex)}           # 2026-10-18: All-Star games / friendlies never rate anybody
    out = sorted(rows.values(), key=lambda r: r["date"] or "")
    if until:
        out = [r for r in out if (r["date"] or "") < until]
    return out


def _obs(side):
    g = float(side["goals"])
    if side.get("shots") is not None and side.get("sot") is not None and side["shots"] > 0:
        return 0.5 * g + 0.5 * (0.35 * side["shots"] * GPS / 0.35 * 0.35 + 0.35 * side["sot"] * GPSOT + 0.30 * g)
    return g


def home_leagues(ms):
    """team id -> domestic league slug (most league matches)."""
    cnt = defaultdict(lambda: defaultdict(int))
    for r in ms:
        if r["slug"] in NON_LEAGUE:
            continue
        for s in ("home", "away"):
            cnt[r[s]["id"]][r["slug"]] += 1
    out = {t: max(d.items(), key=lambda kv: (kv[1], kv[0] in FULL_SLUG))[0] for t, d in cnt.items()}
    for r in ms:                                        # clubs seen only in UEFA/cup games (no ESPN league feed)
        for s in ("home", "away"):
            out.setdefault(r[s]["id"], "uefa-only" if r["slug"].startswith("uefa") else "cup-only")
    return out


def fit(ms, asof=None, iters=60, links=True):
    """Poisson att/def with league-mean shrinkage. asof = datetime (UTC) for the decay weights."""
    asof = asof or datetime.now(timezone.utc)
    hl = home_leagues(ms)
    if not links:
        ms = [r for r in ms if r["slug"] not in NON_LEAGUE]
    rows = []
    for r in ms:
        try:
            d = datetime.fromisoformat(r["date"].replace("Z", "+00:00"))
        except Exception:                               # noqa: BLE001
            continue
        age = (asof - d).total_seconds() / 86400.0
        if age < 0:
            continue
        w = 0.5 ** (age / HALF_LIFE)
        rows.append((r["home"]["id"], r["away"]["id"], _obs(r["home"]), _obs(r["away"]), w, r.get("neutral", False)))
    teams = sorted({x for r in rows for x in r[:2]})
    a = {t: 1.0 for t in teams}; d_ = {t: 1.0 for t in teams}
    tot_g = sum((r[2] + r[3]) * r[4] for r in rows); tot_w = sum(2 * r[4] for r in rows)
    mu = tot_g / max(1e-9, tot_w); h = 1.25
    lg_of = {t: hl.get(t, "?") for t in teams}
    for _ in range(iters):
        # league means (geometric, weighted by match weight) as the shrink targets
        la, ld, lw = defaultdict(float), defaultdict(float), defaultdict(float)
        tw = defaultdict(float)
        for r in rows:
            tw[r[0]] += r[4]; tw[r[1]] += r[4]
        for t in teams:
            L = lg_of[t]
            la[L] += tw[t] * math.log(a[t]); ld[L] += tw[t] * math.log(d_[t]); lw[L] += tw[t]
        a0 = {L: math.exp(la[L] / lw[L]) if lw[L] else 1.0 for L in lw}
        d0 = {L: math.exp(ld[L] / lw[L]) if lw[L] else 1.0 for L in lw}
        G, B, GA, BA = defaultdict(float), defaultdict(float), defaultdict(float), defaultdict(float)
        hn = hd = 0.0
        for hi, ai, gh, ga, w, neu in rows:
            hh = 1.0 if neu else h
            G[hi] += w * gh; B[hi] += w * mu * hh * d_[ai]
            G[ai] += w * ga; B[ai] += w * mu * d_[hi] / (1.0 if neu else 1.0)
            GA[ai] += w * gh; BA[ai] += w * mu * hh * a[hi]
            GA[hi] += w * ga; BA[hi] += w * mu * a[ai]
            if not neu:
                hn += w * gh; hd += w * mu * a[hi] * d_[ai]
        for t in teams:
            L = lg_of[t]
            a[t] = (G[t] + K_TEAM * a0.get(L, 1.0)) / (B[t] + K_TEAM)
            d_[t] = (GA[t] + K_TEAM * d0.get(L, 1.0)) / (BA[t] + K_TEAM)
        # renormalise (geometric mean 1 across teams), refit mu and h
        ga_ = math.exp(sum(math.log(a[t]) for t in teams) / len(teams)); gd_ = math.exp(sum(math.log(d_[t]) for t in teams) / len(teams))
        for t in teams:
            a[t] /= ga_; d_[t] /= gd_
        num = sum(w * (gh + ga) for hi, ai, gh, ga, w, neu in rows)
        den = sum(w * ((h if not neu else 1.0) * a[hi] * d_[ai] + a[ai] * d_[hi]) for hi, ai, gh, ga, w, neu in rows)
        mu = num / max(1e-9, den)
        hn = sum(w * gh for hi, ai, gh, ga, w, neu in rows if not neu)
        hd = sum(w * mu * a[hi] * d_[ai] for hi, ai, gh, ga, w, neu in rows if not neu)
        h = hn / max(1e-9, hd)
    n = defaultdict(int)
    for r in rows:
        n[r[0]] += 1; n[r[1]] += 1
    return {"mu": mu, "h": h, "att": a, "def": d_, "league": lg_of, "n": dict(n), "asof": asof.isoformat()}


def league_coefs(F, gamma=1.0):
    """coef per league slug = gmean(att) / gmean(def), relative to the EPL (eng.1), ^gamma."""
    acc = defaultdict(list)
    for t, L in F["league"].items():
        if F["n"].get(t, 0) >= 8:
            acc[L].append(math.log(F["att"][t]) - math.log(F["def"][t]))
    s = {L: sum(v) / len(v) for L, v in acc.items() if v}
    ref = s.get("eng.1", 0.0)
    return {L: round(math.exp(gamma * (v - ref)), 4) for L, v in s.items()}


# ── prediction + backtest ────────────────────────────────────────────────────────────────
def _pois(lam, k):
    return math.exp(-lam) * lam ** k / math.factorial(k)


def wdl(lh, la, maxg=10):
    ph = [_pois(lh, k) for k in range(maxg + 1)]; pa = [_pois(la, k) for k in range(maxg + 1)]
    w = sum(ph[i] * pa[j] for i in range(maxg + 1) for j in range(maxg + 1) if i > j)
    dr = sum(ph[i] * pa[i] for i in range(maxg + 1))
    return w, dr, max(0.0, 1 - w - dr)


def predict(F, hid, aid, neutral=False, gamma=1.0):
    ah, dh = F["att"].get(hid, 1.0), F["def"].get(hid, 1.0)
    aa, da = F["att"].get(aid, 1.0), F["def"].get(aid, 1.0)
    # spread calibration: scale the log strength gap between the sides by gamma
    sh = math.log(ah) + math.log(da); sa = math.log(aa) + math.log(dh)     # def = goals-conceded multiplier
    mid = (sh + sa) / 2
    sh, sa = mid + gamma * (sh - mid), mid + gamma * (sa - mid)
    hh = 1.0 if neutral else F["h"]
    lh, la = F["mu"] * hh * math.exp(sh), F["mu"] * math.exp(sa)
    return wdl(lh, la), (lh, la)


def rps(p, o):
    c1 = p[0] - (o == 0); c2 = p[0] + p[1] - (o in (0, 1))
    return (c1 * c1 + c2 * c2) / 2


def score(preds):
    n = len(preds)
    if not n:
        return {}
    R = sum(rps(p, o) for p, o in preds) / n
    B = sum(sum((p[k] - (o == k)) ** 2 for k in range(3)) for p, o in preds) / n
    L = -sum(math.log(max(1e-9, p[o])) for p, o in preds) / n
    return {"n": n, "rps": round(R, 4), "brier": round(B, 4), "logloss": round(L, 4)}


def backtest(months=None, gammas=(0.6, 0.7, 0.8, 0.9, 1.0, 1.1, 1.2)):
    """Honest rolling test: refit on matches before each month, predict that month's 2025-26 UCL/UEL/UECL
    (+ qualifying) matches. Baselines: training base rates; a domestic-only fit (no cross-league links)."""
    allm = matches()
    months = months or [f"2025{m:02d}" for m in range(7, 13)] + [f"2026{m:02d}" for m in range(1, 6)]
    eu = set(UEFA) | set(UEFA_Q)
    P = defaultdict(list); base = []; nolink = []; rows = []
    for ym in months:
        t0 = f"{ym[:4]}-{ym[4:]}-01"
        nxt = (datetime(int(ym[:4]), int(ym[4:]), 1) + timedelta(days=32)).replace(day=1)
        test = [r for r in allm if r["slug"] in eu and t0 <= (r["date"] or "") < nxt.strftime("%Y-%m-%d")]
        if not test:
            continue
        train = [r for r in allm if (r["date"] or "") < t0]
        asof = datetime.fromisoformat(t0 + "T00:00:00+00:00")
        F = fit(train, asof)
        F0 = fit(train, asof, links=False)
        hw = sum(1 for r in train if r["home"]["goals"] > r["away"]["goals"]) / len(train)
        dw = sum(1 for r in train if r["home"]["goals"] == r["away"]["goals"]) / len(train)
        for r in test:
            o = 0 if r["home"]["goals"] > r["away"]["goals"] else 1 if r["home"]["goals"] == r["away"]["goals"] else 2
            known = F["n"].get(r["home"]["id"], 0) >= 5 and F["n"].get(r["away"]["id"], 0) >= 5
            if not known:
                continue
            for g in gammas:
                p, _ = predict(F, r["home"]["id"], r["away"]["id"], r.get("neutral"), g)
                P[g].append((p, o))
            p0, _ = predict(F0, r["home"]["id"], r["away"]["id"], r.get("neutral"), 1.0)
            nolink.append((p0, o))
            base.append(((hw, dw, 1 - hw - dw), o))
            p1, lam = predict(F, r["home"]["id"], r["away"]["id"], r.get("neutral"), 1.0)
            rows.append({"date": r["date"][:10], "comp": r["slug"], "main": r["slug"] in UEFA, "home": r["home"]["name"],
                         "away": r["away"]["name"], "score": f"{r['home']['goals']}-{r['away']['goals']}",
                         "p": [round(x, 3) for x in p1], "o": o,
                         "lh": F["league"].get(r["home"]["id"]), "la": F["league"].get(r["away"]["id"])})
    res = {g: score(v) for g, v in P.items()}
    best = min(res, key=lambda g: res[g]["rps"]) if res else 1.0
    # calibration buckets for the chosen gamma (home-win prob)
    buckets = defaultdict(lambda: [0, 0.0, 0])
    for p, o in P.get(best, []):
        for k in range(3):
            b = min(9, int(p[k] * 10))
            buckets[b][0] += 1; buckets[b][1] += p[k]; buckets[b][2] += (o == k)
    cal = [{"bin": f"{b / 10:.1f}-{(b + 1) / 10:.1f}", "n": v[0], "pred": round(v[1] / v[0], 3), "obs": round(v[2] / v[0], 3)}
           for b, v in sorted(buckets.items()) if v[0]]
    main = [(x["p"], x["o"]) for x in rows if x["main"]]
    xl = [(x["p"], x["o"]) for x in rows if x["lh"] != x["la"]]
    out = {"built": C.now_et().isoformat(), "months": months, "gamma_scan": {str(g): v for g, v in res.items()},
           "gamma": best, "model": res.get(best), "model_gamma1_main_draw": score(main), "model_gamma1_cross_league": score(xl),
           "baseline_base_rates": score(base), "baseline_no_links": score(nolink), "calibration": cal,
           "wdl_rate": {"pred": [round(sum(p[k] for p, o in P.get(best, [])) / max(1, len(P.get(best, []))), 3) for k in range(3)],
                        "obs": [round(sum(1 for p, o in P.get(best, []) if o == k) / max(1, len(P.get(best, []))), 3) for k in range(3)]},
           "sample": rows[-12:]}
    C.write_json(BACKTEST, out)
    return out


def build(gamma=None):
    """Fit on everything to date and write ratings.json (used by sc_model light tiers + cross-league scaling)."""
    ms = matches()
    F = fit(ms)
    bt = C.read_json(BACKTEST, {}) or {}
    gamma = gamma if gamma is not None else float(bt.get("gamma", 1.0))
    coefs = league_coefs(F, gamma)
    # recent form (last 5, all comps)
    last = defaultdict(list)
    for r in ms:
        for s, o in (("home", "away"), ("away", "home")):
            g, ga = r[s]["goals"], r[o]["goals"]
            last[r[s]["id"]].append(("W" if g > ga else "D" if g == ga else "L", r["date"], r["slug"]))
    names = {}
    for r in ms:
        for s in ("home", "away"):
            names[r[s]["id"]] = (r[s].get("name"), r[s].get("abbr"))
    eng = [t for t, L in F["league"].items() if L == "eng.1" and F["n"].get(t, 0) >= 8]
    A_ref = math.exp(sum(math.log(F["att"][t]) for t in eng) / max(1, len(eng))) if eng else 1.0
    D_ref = math.exp(sum(math.log(F["def"][t]) for t in eng) / max(1, len(eng))) if eng else 1.0
    teams = {}
    for t in F["att"]:
        # ratings in the EPL frame (EPL average club = 1.0), spread-calibrated by gamma
        ar = (F["att"][t] / A_ref) ** gamma; dr = (F["def"][t] / D_ref) ** gamma
        teams[t] = {"name": names.get(t, (None, None))[0], "abbr": names.get(t, (None, None))[1], "league": F["league"][t],
                    "att": round(ar, 4), "def": round(dr, 4), "n": F["n"].get(t, 0),
                    "form": "".join(x[0] for x in sorted(last[t], key=lambda x: x[1] or "")[-5:]),
                    "last": max((x[1] for x in last[t]), default=None)}
    tiers = defaultdict(list)
    for t, v in teams.items():
        if v["n"] >= 8:
            tiers[v["league"]].append(math.log(v["att"]) - math.log(v["def"]))
    tier_mean = {L: round(sum(x) / len(x), 4) for L, x in tiers.items()}
    links = defaultdict(int)                            # inter-league matches per league (what ties the coefficient down)
    for r in ms:
        lh_, la_ = F["league"].get(r["home"]["id"]), F["league"].get(r["away"]["id"])
        if lh_ and la_ and lh_ != la_:
            links[lh_] += 1; links[la_] += 1
    out = {"built": C.now_et().isoformat(), "matches": len(ms), "mu": round(F["mu"], 4), "home": round(F["h"], 4),
           "gamma": gamma, "frame": "EPL average club = 1.0", "league_coef": coefs, "league_links": dict(links),
           "tier_mean_logstr": tier_mean,
           "teams": teams}
    C.write_json(RATINGS, out, indent=None)
    return {"teams": len(teams), "matches": len(ms), "gamma": gamma, "coefs": {L: coefs.get(L) for L in FULL_SLUG}}


# League-strength prior (Oct 22). Approximate UEFA 5-year country coefficients, hand-entered, NOT scraped - refresh by hand
# each summer. The cross-league fit is tied down only by a few dozen European games per small league, and those are
# played by that league's best clubs, so small leagues come out too close to the big five. Each top-flight's tier mean is
# blended toward prior = S * ln(coef / coef_ENG) with data weight links / (links + K). SC_LEAGUE_PRIOR=0 turns it off.
UEFA_COEF_APPROX = {"eng.1": 115, "ita.1": 97, "esp.1": 92, "ger.1": 87, "fra.1": 72, "por.1": 66, "ned.1": 64, "bel.1": 58,
                    "tur.1": 47, "cze.1": 45, "gre.1": 41, "pol.1": 40, "nor.1": 39, "den.1": 37, "aut.1": 34, "sco.1": 32,
                    "sui.1": 31, "cyp.1": 30, "isr.1": 28, "swe.1": 26, "rou.1": 25, "srb.1": 24, "cro.1": 30,
                    "uefa-only": 20}   # pool of clubs from unfetched leagues (AZE/BUL/GEO/ALB/AND/KAZ... plus a few CZE/POL/CRO): rough mid value
LP_S = float(os.environ.get("SC_LEAGUE_PRIOR_S", "1.3"))
LP_K = float(os.environ.get("SC_LEAGUE_PRIOR_K", "150"))


def league_deltas(R):
    """-> {slug: delta log-strength} to add to the fitted tier mean (0 for eng.1 and leagues without a coefficient)."""
    if os.environ.get("SC_LEAGUE_PRIOR", "1") == "0":
        return {}
    tm, links, out = R.get("tier_mean_logstr") or {}, R.get("league_links") or {}, {}
    ce = UEFA_COEF_APPROX["eng.1"]
    for L, c in UEFA_COEF_APPROX.items():
        if L == "eng.1" or L not in tm:
            continue
        prior = LP_S * math.log(c / ce)
        w = links.get(L, 0) / (links.get(L, 0) + LP_K)
        out[L] = round((1 - w) * (prior - tm[L]), 4)
    return out


_RCACHE = {}


def ratings():
    R = C.read_json(RATINGS, {}) or {}
    if not R:
        return R
    key = (R.get("built"), os.environ.get("SC_LEAGUE_PRIOR", "1"), LP_S, LP_K)
    if key in _RCACHE:
        return _RCACHE[key]
    d = league_deltas(R)
    if d:
        for t in (R.get("teams") or {}).values():
            x = d.get(t.get("league"))
            if x:
                t["att"] = round(t["att"] * math.exp(x / 2), 4); t["def"] = round(t["def"] * math.exp(-x / 2), 4)
        for L, x in d.items():
            R["tier_mean_logstr"][L] = round(R["tier_mean_logstr"][L] + x, 4)
            if L in (R.get("league_coef") or {}):
                R["league_coef"][L] = round(R["league_coef"][L] * math.exp(x), 4)
        R["league_prior"] = {"S": LP_S, "K": LP_K, "deltas": d}
    _RCACHE.clear(); _RCACHE[key] = R
    return R


def coef(league):
    """Cross-league coefficient for a full league key (EPL = 1); light tiers are already in the EPL frame."""
    if league in C.LIGHT:
        return 1.0
    slug = (C.LEAGUES.get(league) or {}).get("espn")
    R = ratings()
    if (R.get("league_links") or {}).get(slug, 0) < MIN_LINKS:
        return None                                     # not tied to Europe by enough games (MLS): caller falls back
    return float((R.get("league_coef") or {}).get(slug, 0.0) or 0.0) or None


def main(argv):
    cmd = argv[0] if argv else "all"
    if cmd in ("participants",):
        p = participants(refresh=True); print({k: len(v) for k, v in p["comps"].items()}, len(p["teams"]))
    if cmd in ("fetch", "all"):
        participants()
        for r in fetch_all():
            print(r, flush=True)
    if cmd in ("backtest", "all"):
        bt = backtest()
        print(json.dumps({k: bt[k] for k in ("gamma", "model", "baseline_base_rates", "baseline_no_links",
                                             "model_gamma1_main_draw", "model_gamma1_cross_league", "wdl_rate")}, indent=1))
    if cmd in ("fit", "build", "all"):
        print(build())


if __name__ == "__main__":
    main(sys.argv[1:])
