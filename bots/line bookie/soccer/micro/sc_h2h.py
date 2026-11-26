# -*- coding: utf-8 -*-
r"""
sc_h2h.py - head-to-head layer for the soccer sim (2026-10-30).

History of the same two clubs (ESPN match files: data\_shared\matches_* for the last two seasons, older seasons
fetched once from the ESPN scoreboard into cache\h2h\), joined to the ESPN lineups files for formation pairing and
who started. For each meeting before kickoff:
  ratio = (goals + pseudo) / (expected + pseudo), expected = club's GF/game x opp GA/game / league GF/game that season
  weight = decay^rank (rank 0 = MOST RECENT meeting, x latest_boost) x formation_boost (same shape pairing as
  tonight) x venue_boost (same home side)
  log-mult = sum(w log ratio) / sum(w), shrunk by n_eff / (n_eff + shrink_k) and by XI overlap (share of tonight's
  starters who started those meetings, floor overlap_floor), times beta, capped at +-cap.
All knobs: config\h2h.json (hot reload). Env SC_H2H=0/1, SC_H2H_KNOBS='{json}' override (backtests).
Point-in-time: only meetings dated before sc_model.RECENT_CUT (backtests) or now.
"""
import json
import math
import os
import sys
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C

CACHE = C.BASE / "cache" / "h2h" if hasattr(C, "BASE") else HERE.parent / "cache" / "h2h"
DEF = {"on": True, "beta": 0.5, "decay": 0.6, "latest_boost": 1.5, "shrink_k": 3.0, "formation_boost": 1.5,
       "venue_boost": 1.25, "overlap_floor": 0.35, "cap": 1.15, "x_share": 1.0, "s_share": 0.5, "pseudo": 0.5,
       "max_meetings": 8, "hist_seasons": 3}


def cfg():
    d = dict(DEF)
    d.update(C.read_json(C.CONFIG / "h2h.json", {}) or {})
    if os.environ.get("SC_H2H") in ("0", "1"):
        d["on"] = os.environ["SC_H2H"] == "1"
    if os.environ.get("SC_H2H_KNOBS"):
        d.update(json.loads(os.environ["SC_H2H_KNOBS"]))
    return d


def _seasons(league, n):
    cur = C.season_label(league)
    if league == "mls":
        y = int(cur)
        return [str(y - i) for i in range(n + 1)]
    y = int(cur[:4])
    return [f"{y - i}-{str(y - i + 1)[2:]}" for i in range(n + 1)]


def _season_file(league, season):
    f = C.SHARED / f"matches_{league}_{season}.json"
    return f if f.exists() else CACHE / f"matches_{league}_{season}.json"


def fetch_history(league, n=None):
    """One-time ESPN pull of older seasons into cache\\h2h (never into data\\_shared)."""
    import sc_data as D
    CACHE.mkdir(parents=True, exist_ok=True)
    n = n or int(cfg()["hist_seasons"])
    done = {}
    for s in _seasons(league, n):
        if (C.SHARED / f"matches_{league}_{s}.json").exists() or (CACHE / f"matches_{league}_{s}.json").exists():
            continue
        slug = C.LEAGUES[league]["espn"]
        rows = {}
        for ym in D.season_months(league, s):
            try:
                d = C.get_json(f"{D.ESPN}/{slug}/scoreboard?dates={ym}&limit=500")
            except Exception:                           # noqa: BLE001
                continue
            for e in d.get("events") or []:
                r = D.parse_event(e)
                if r.get("home") and r.get("away") and r.get("completed"):
                    rows[r["id"]] = r
        C.write_json(CACHE / f"matches_{league}_{s}.json", {"league": league, "season": s, "src": "espn scoreboard",
                                                             "fetched": C.now_et().isoformat(),
                                                             "matches": sorted(rows.values(), key=lambda r: r["date"] or "")}, indent=None)
        done[s] = len(rows)
    return done


@lru_cache(maxsize=16)
def _index(league, _key):
    """{frozenset(ids): [meeting...]}, season GF/GA per team id, lineups by event id."""
    meet, season_rows = {}, {}
    lus = {}
    for f in sorted(C.SHARED.glob(f"lineups_{league}_*.json")):
        lus.update(C.read_json(f, {}) or {})
    for s in _seasons(league, int(cfg()["hist_seasons"])):
        rows = [m for m in (C.read_json(_season_file(league, s), {}) or {}).get("matches", [])
                if m.get("completed") and (m.get("home") or {}).get("goals") is not None and (m.get("away") or {}).get("goals") is not None]
        season_rows[s] = rows
        for m in rows:
            k = frozenset((str(m["home"]["id"]), str(m["away"]["id"])))
            lu = lus.get(str(m["id"])) or {}
            sides = {}
            for sd in ("home", "away"):
                t = lu.get(sd) or {}
                sides[sd] = {"formation": t.get("formation"),
                             "xi": [C.norm(p[1]) for p in t.get("pl") or [] if len(p) > 4 and p[4] == 1]}
            meet.setdefault(k, []).append({"id": str(m["id"]), "date": m["date"], "season": s,
                                           "home": str(m["home"]["id"]), "away": str(m["away"]["id"]),
                                           "hg": m["home"]["goals"], "ag": m["away"]["goals"], "lu": sides})
    return meet, season_rows


def _key(league):
    fs = [_season_file(league, s) for s in _seasons(league, int(cfg()["hist_seasons"]))]
    fs += sorted(C.SHARED.glob(f"lineups_{league}_*.json"))
    return tuple((str(f), f.stat().st_mtime) for f in fs if f.exists())


def _cut():
    try:
        import sc_model as M
        if M.RECENT_CUT[0]:
            return M.RECENT_CUT[0]
    except Exception:                                   # noqa: BLE001
        pass
    from datetime import timezone
    return C.now_et().astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def _rates(rows, cut):
    gf, ga, n = {}, {}, {}
    tot, cnt = 0.0, 0
    for m in rows:
        if (m.get("date") or "") >= cut:
            continue
        for sd, o in (("home", "away"), ("away", "home")):
            t = str(m[sd]["id"])
            gf[t] = gf.get(t, 0) + m[sd]["goals"]; ga[t] = ga.get(t, 0) + m[o]["goals"]; n[t] = n.get(t, 0) + 1
            tot += m[sd]["goals"]; cnt += 1
    lg = tot / cnt if cnt else 1.35
    return {t: (gf[t] / n[t], ga[t] / n[t], n[t]) for t in n}, lg


def meetings(league, hid, aid, cut=None):
    cut = cut or _cut()
    meet, _sr = _index(league, _key(league))
    ms = [m for m in meet.get(frozenset((str(hid), str(aid))), []) if (m["date"] or "") < cut]
    ms.sort(key=lambda m: m["date"], reverse=True)
    return ms


def adjust(prep, xi=None):
    """-> {'home': mult, 'away': mult, ...detail} or None. Never raises."""
    try:
        k = cfg()
        if not k.get("on"):
            return None
        league = prep["league"]
        if prep.get("away_league") and prep["away_league"] != league:
            return None                                 # cross-league (cups/Europe): no domestic H2H file
        hid, aid = str(prep["home"].get("espn_id")), str(prep["away"].get("espn_id"))
        cut = _cut()
        ms = meetings(league, hid, aid, cut)[: int(k["max_meetings"])]
        if not ms:
            return {"n": 0, "home": 1.0, "away": 1.0, "why": "no prior meetings on file"}
        _m, season_rows = _index(league, _key(league))
        rates = {}
        form = {s: ((prep["lineups"].get(s) or {}).get("formation") or prep[s].get("formation")) for s in ("home", "away")}
        xi = xi or {}
        acc = {"home": [0.0, 0.0], "away": [0.0, 0.0]}
        wsum, w2, ov_num, ov_den, used = 0.0, 0.0, 0.0, 0.0, []
        for rank, m in enumerate(ms):
            if m["season"] not in rates:
                rates[m["season"]] = _rates(season_rows.get(m["season"]) or [], cut)
            rt, lg = rates[m["season"]]
            w = float(k["decay"]) ** rank * (float(k["latest_boost"]) if rank == 0 else 1.0)
            same_venue = m["home"] == hid
            if same_venue:
                w *= float(k["venue_boost"])
            # tonight's sides mapped onto that meeting
            mh, ma = ("home", "away") if same_venue else ("away", "home")
            fh, fa = (m["lu"][mh] or {}).get("formation"), (m["lu"][ma] or {}).get("formation")
            if fh and fa and form.get("home") and form.get("away") and fh == form["home"] and fa == form["away"]:
                w *= float(k["formation_boost"])
            g = {"home": m["hg"] if same_venue else m["ag"], "away": m["ag"] if same_venue else m["hg"]}
            for side, me, op in (("home", hid, aid), ("away", aid, hid)):
                a, d = rt.get(me), rt.get(op)
                exp_ = (a[0] * d[1] / lg) if a and d and a[2] >= 3 and d[2] >= 3 else lg
                acc[side][0] += w * g[side]; acc[side][1] += w * exp_   # weighted sums (no log-mean bias)
            for side, ms_ in (("home", mh), ("away", ma)):
                past = set((m["lu"][ms_] or {}).get("xi") or [])
                now = [C.norm(p["name"]) if isinstance(p, dict) else C.norm(p) for p in (xi.get(side) or [])]
                if past and now:
                    ov_num += w * sum(1 for n_ in now if n_ in past) / len(now); ov_den += w
            wsum += w; w2 += w * w
            used.append(f"{m['date'][:10]} {'H' if same_venue else 'A'} {g['home']}-{g['away']} w{w:.2f}"
                        + (f" {fh}v{fa}" if fh and fa else ""))
        n_eff = wsum * wsum / w2 if w2 else 0.0
        shrink = n_eff / (n_eff + float(k["shrink_k"]))
        ov = ov_num / ov_den if ov_den else None
        ovf = float(k["overlap_floor"]) + (1 - float(k["overlap_floor"])) * (ov if ov is not None else 0.5)
        cap = math.log(float(k["cap"]))
        out = {"n": len(ms), "n_eff": round(n_eff, 2), "shrink": round(shrink, 3), "overlap": None if ov is None else round(ov, 2),
               "beta": k["beta"], "meetings": used}
        for side in ("home", "away"):
            lm = math.log((acc[side][0] + k["pseudo"]) / (acc[side][1] + k["pseudo"])) if acc[side][1] else 0.0
            eff = max(-cap, min(cap, float(k["beta"]) * shrink * ovf * lm))
            out[side] = round(math.exp(eff), 4)
        if k.get("keep_total"):                     # H2H moves the side balance, not the total goals
            g_ = math.sqrt(out["home"] * out["away"])
            out["home"], out["away"] = round(out["home"] / g_, 4), round(out["away"] / g_, 4)
            out["keep_total"] = True
        out["why"] = (f"H2H {len(ms)} meetings (latest weighted most), n_eff {n_eff:.1f}, overlap "
                      f"{'-' if ov is None else f'{ov:.0%}'} -> goals x{out['home']:.3f} / x{out['away']:.3f}")
        return out
    except Exception as e:                              # noqa: BLE001 - never break a sim for it
        return {"error": f"{type(e).__name__}: {str(e)[:80]}", "home": 1.0, "away": 1.0}


def apply(prep, hp, ap, xi=None):
    """Multiply side params (X attack, S shots) by the H2H multipliers. Stores detail in prep['ctx']['h2h']."""
    h = adjust(prep, xi)
    prep["ctx"]["h2h"] = h
    if not h or h.get("error") or not h.get("n"):
        return h
    k = cfg()
    for side, pp in (("home", hp), ("away", ap)):
        m = h[side]
        if m != 1.0:
            pp["X"] *= m ** float(k["x_share"]); pp["S"] *= m ** float(k["s_share"])
            pp.setdefault("mods", {})["h2h"] = m
    return h


def line(prep):
    h = (prep.get("ctx") or {}).get("h2h") or {}
    if not h.get("n"):
        return "H2H: no prior meetings on file"
    return "H2H: " + "; ".join(h.get("meetings", [])[:4]) + f" | sim x{h['home']:.2f}/x{h['away']:.2f}"


if __name__ == "__main__":
    a = sys.argv[1:]
    if a and a[0] == "fetch":
        for lg in (a[1:] or ["epl", "la_liga", "bundesliga", "ligue_1", "serie_a", "mls"]):
            print(lg, fetch_history(lg))
