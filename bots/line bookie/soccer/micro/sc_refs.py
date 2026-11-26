# -*- coding: utf-8 -*-
r"""
sc_refs.py - soccer referee term (2026-10-23 build, mirrors basketball bb_gaps refs).
History: ESPN summary gameInfo.officials (free, no key) for every completed league match this season
(+ last season), joined to our match stats (fouls, yellows+reds, penalties). Per referee, shrunk toward the
league mean (K games of league average) -> cards_mult / fouls_mult / pens_mult.
Assign: upcoming fixtures (next 3 days) -> ESPN summary officials when published.
Writes data\_shared\referees.json in the format sc_match.extras already reads:
  {"refs": {name: {...}}, "assign": {event: name}, "source": ...}
Cache of event -> referee: data\_shared\ref_cache.json (incremental, so reruns are cheap).
    python sc_refs.py            build history + assignments
"""
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C

OUT = C.SHARED / "referees.json"
CACHE = C.SHARED / "ref_cache.json"
URL = "https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/summary?event={ev}"
K = 8.0              # shrink: K games of league average
MAX_FETCH = 6000     # per run cap (polite)


def _ref_of(slug, ev):
    try:
        d = C.get_json(URL.format(slug=slug, ev=ev)) or {}
    except Exception:                                   # noqa: BLE001
        return None
    for o in (d.get("gameInfo") or {}).get("officials") or []:
        if str(((o.get("position") or {}).get("name") or "")).lower() == "referee" or o.get("order") == 1:
            return o.get("displayName") or o.get("fullName")
    return None


def _seasons(lg):
    cur = C.season_label(lg)
    if lg == "mls":
        return [cur, str(int(cur) - 1)]
    y = int(cur[:4]) - 1
    return [cur, f"{y}-{str(y + 1)[2:]}"]


def build(verbose=True):
    cache = C.read_json(CACHE, {}) or {}
    fetched = 0
    out = {"refs": {}, "assign": {}, "source": "ESPN summary officials + ESPN match stats (shrunk K=%d)" % K,
           "built": C.now_et().isoformat(), "league_means": {}}
    for lg, meta in C.LEAGUES.items():
        slug = meta.get("espn")
        if not slug or meta.get("light"):
            continue
        rows = []
        for ss in _seasons(lg):
            d = C.read_json(C.SHARED / f"matches_{lg}_{ss}.json", {}) or {}
            for m in d.get("matches") or []:
                if not m.get("completed"):
                    continue
                ev = str(m.get("id"))
                if ev not in cache and fetched < MAX_FETCH:
                    cache[ev] = _ref_of(slug, ev); fetched += 1
                    if fetched % 100 == 0:
                        C.write_json(CACHE, cache)
                    time.sleep(0.05)
                nm = cache.get(ev)
                h, a = m.get("home") or {}, m.get("away") or {}
                if nm and h.get("fouls") is not None:
                    pens = sum(1 for s in (h, a) for g in s.get("goals_log") or [] if g.get("pen"))
                    rows.append((nm, float(h.get("fouls") or 0) + float(a.get("fouls") or 0),
                                 float((h.get("yc") or 0) + (a.get("yc") or 0) + (h.get("rc") or 0) + (a.get("rc") or 0)), pens))
        if not rows:
            continue
        n = len(rows)
        lf, lc, lp = sum(r[1] for r in rows) / n, sum(r[2] for r in rows) / n, max(0.05, sum(r[3] for r in rows) / n)
        out["league_means"][lg] = {"n": n, "fouls": round(lf, 2), "cards": round(lc, 2), "pens": round(lp, 3)}
        agg = {}
        for nm, f, c, p in rows:
            g = agg.setdefault(nm, [0, 0.0, 0.0, 0])
            g[0] += 1; g[1] += f; g[2] += c; g[3] += p
        for nm, (g, f, c, p) in agg.items():
            r = out["refs"].setdefault(nm, {"leagues": [], "games": 0})
            r["leagues"].append(lg); r["games"] += g
            r["fouls_mult"] = round(((f + K * lf) / (g + K)) / lf, 3)
            r["cards_mult"] = round(((c + K * lc) / (g + K)) / lc, 3)
            r["pens_mult"] = round(((p + 2 * K * lp) / (g + 2 * K)) / lp, 3)    # pens are rare: shrink twice as hard
            r["per_game"] = {"fouls": round(f / g, 1), "cards": round(c / g, 2), "pens": round(p / g, 2)}
        try:
            import sc_match as SM
            for fx in SM.fixtures(lg, days=3):
                ev = str(fx.get("event") or "")
                if ev:
                    nm = _ref_of(slug, ev)
                    if nm:
                        out["assign"][ev] = nm
        except Exception as e:                          # noqa: BLE001
            if verbose:
                print(f"refs {lg}: assign failed {type(e).__name__}")
        if verbose:
            print(f"refs {lg}: {n} matches, {len(agg)} referees")
    C.write_json(CACHE, cache)
    C.write_json(OUT, out)
    if verbose:
        print(f"refs: {len(out['refs'])} referees, {len(out['assign'])} assigned, fetched {fetched}")
    return out


if __name__ == "__main__":
    build()
