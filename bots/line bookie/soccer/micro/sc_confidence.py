# -*- coding: utf-8 -*-
r"""
sc_confidence.py - per-game confidence + fade flag for the soccer packet (2026-10-30).

Parts (each 0..1, weights in config\confidence.json):
  h2h     prior meetings on file: n_eff / h2h_full (sc_h2h)
  lineup  confirmed XIs 1.0 / one side 0.75 / predicted 0.5, minus doubtful / day-to-day starters
  agree   sim vs coached sim (1X2 distance + goal gap)
  spread  model spread: home-win range across sim, coached sim, market (when we have it)
Fade threshold is adaptive: the 'fade_below' percentile (p25) of confidences logged in logs\confidence.jsonl,
fallback_fade until min_history games. Never raises.
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C

DEF = {"on": True, "w": {"h2h": 0.2, "lineup": 0.25, "agree": 0.3, "spread": 0.25}, "fade_below": "p25",
       "min_history": 15, "fallback_fade": 0.45, "h2h_full": 4}
LOG = C.LOGS / "confidence.jsonl"


def cfg():
    d = dict(DEF)
    d.update(C.read_json(C.CONFIG / "confidence.json", {}) or {})
    return d


def _p(x):
    if isinstance(x, dict):
        g = lambda *ks: next((float(x[k]) for k in ks if x.get(k) is not None), None)
        return g("home", "H", "1"), g("draw", "D", "X"), g("away", "A", "2")
    if isinstance(x, (list, tuple)) and len(x) == 3:
        return tuple(float(v) for v in x)
    return None


def _threshold(k):
    rows = [r.get("conf") for r in (C.read_jsonl(LOG) if LOG.exists() else []) if isinstance(r.get("conf"), (int, float))][-300:]
    if len(rows) < int(k["min_history"]):
        return float(k["fallback_fade"]), f"fallback ({len(rows)} logged < {k['min_history']})"
    rows.sort()
    q = int(str(k["fade_below"]).lstrip("p") or 25) / 100.0
    return rows[min(len(rows) - 1, int(q * len(rows)))], f"{k['fade_below']} of last {len(rows)}"


def score(pkt, coached=None, prep=None, log=True):
    try:
        k = cfg()
        if not k.get("on"):
            return None
        sim = pkt["sim"]
        prep = prep or pkt.get("_prep") or {}
        parts, why = {}, []
        h = ((prep.get("ctx") or {}).get("h2h") or {})
        parts["h2h"] = round(min(1.0, float(h.get("n_eff") or 0) / float(k["h2h_full"])), 3)
        why.append(f"H2H n_eff {h.get('n_eff', 0)}")
        lu = pkt.get("lineups") or {}
        nconf = sum(1 for s in ("home", "away") if lu.get(s))
        base = {2: 1.0, 1: 0.75}.get(nconf, 0.5)
        doubt = 0
        try:
            import sc_model as M
            for s in ("home", "away"):
                xi, _b, _f = M.pick_xi(prep[s], None, None, (prep.get("lineups") or {}).get(s))
                doubt += sum(1 for p in xi if float(p.get("p_play") or 1) < 1)
        except Exception:                               # noqa: BLE001
            pass
        parts["lineup"] = round(max(0.2, base - 0.05 * doubt), 3)
        why.append(f"lineups confirmed {nconf}/2, doubtful starters {doubt}")
        ps = {"sim": (sim["home_win"], sim["draw"], sim["away_win"])}
        if coached and coached.get("ok"):
            cs = coached["coached_sim"]
            ps["coached"] = (cs["home_win"], cs["draw"], cs["away_win"])
            tv = 0.5 * sum(abs(a - b) for a, b in zip(ps["sim"], ps["coached"]))
            gg = abs((sim["mean"]["home_goals"] + sim["mean"]["away_goals"]) - (cs["mean"]["home_goals"] + cs["mean"]["away_goals"]))
            parts["agree"] = round(max(0.0, 1 - tv / 0.2 - gg / 1.0), 3)
            why.append(f"sim vs coach 1X2 gap {tv:.2f}, goals gap {gg:.2f}")
        else:
            parts["agree"] = 0.5; why.append("no coached run")
        mk = _p(((sim.get("market_prior") or {}).get("market") or {}).get("p1x2"))
        if mk and all(v is not None for v in mk):
            ps["market"] = mk
        hw = [v[0] for v in ps.values()]
        sp = max(hw) - min(hw)
        parts["spread"] = round(max(0.0, 1 - sp / 0.25), 3) if len(ps) > 1 else 0.5
        why.append(f"home-win spread {sp:.2f} across {'/'.join(ps)}")
        w = k["w"]
        conf = round(sum(w[x] * parts[x] for x in w) / sum(w.values()), 3)
        thr, how = _threshold(k)
        out = {"confidence": conf, "fade": conf < thr, "threshold": round(thr, 3), "threshold_from": how,
               "parts": parts, "weights": w, "why": why,
               "flag": ("FADE - low confidence, shrink or skip" if conf < thr else "OK")}
        if log:
            C.append_jsonl(LOG, {"ts": C.now_et().isoformat(), "league": pkt.get("league"), "event": pkt.get("event"),
                                 "home": pkt.get("home"), "away": pkt.get("away"), "conf": conf, "parts": parts,
                                 "fade": out["fade"]})
        return out
    except Exception as e:                              # noqa: BLE001
        return {"error": f"{type(e).__name__}: {str(e)[:80]}"}
