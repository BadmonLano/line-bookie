# -*- coding: utf-8 -*-
r"""
sc_match_autopsy.py - stat-level soccer autopsy (2026-10-23). Report only, never retunes.

For every graded match (logs\predictions\graded*.jsonl via sc_autolog.GRADED) pulls the ESPN summary
box (shots, SOT, possession, corners, fouls, cards, saves, offsides, scorers + minutes) and compares it to
  sim      the last pre-game prematch row (team prop means, xg/goals, 3-way p, anytime scorers)
  coached  the one coached game played from that row's packet (its box score)
Per-stat closeness 0..1 (1 - |pred-real| / tolerance, floored at 0), a result score from RPS,
an overall 0-100 "how close was the game" grade + letter, and plain notes on what went wrong.
  logs\autopsy\matches\<date>_<HOME>-v-<AWAY>.json
  logs\autopsy\matches\day_<date>.md      compact table per day
  logs\autopsy\matches_index.json
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C
import sc_autolog as AL

OUT = C.LOGS / "autopsy" / "matches"
IDX = C.LOGS / "autopsy" / "matches_index.json"
ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/summary?event={ev}"
# tolerance = miss that scores 0 closeness (per team)
TOL = {"goals": 2.0, "shots": 7.0, "sot": 3.5, "corners": 4.0, "fouls": 7.0, "yc": 2.5, "rc": 1.0,
       "poss": 15.0, "saves": 3.0}
W = {"goals": 2.0, "shots": 1.0, "sot": 1.5, "corners": 0.7, "fouls": 0.5, "yc": 0.5, "rc": 0.5, "poss": 1.0, "saves": 0.7}
ESPN_KEY = {"shots": "totalShots", "sot": "shotsOnTarget", "corners": "wonCorners", "fouls": "foulsCommitted",
            "yc": "yellowCards", "rc": "redCards", "poss": "possessionPct", "saves": "saves", "offs": "offsides"}


def _num(x):
    try:
        return float(str(x).replace("%", ""))
    except Exception:                                   # noqa: BLE001
        return None


def espn_box(slug, ev):
    d = C.get_json(ESPN.format(slug=slug, ev=ev))
    comp = ((d.get("header") or {}).get("competitions") or [{}])[0]
    if not ((comp.get("status") or {}).get("type") or {}).get("completed"):
        return None
    side_of = {str((c.get("team") or {}).get("id")): c.get("homeAway") for c in comp.get("competitors") or []}
    out = {"home": {}, "away": {}, "scorers": [], "cards": [], "league": ((d.get("header") or {}).get("league") or {}).get("name")}
    for c in comp.get("competitors") or []:
        out[c["homeAway"]]["goals"] = int(c.get("score") or 0)
    for t in (d.get("boxscore") or {}).get("teams") or []:
        s = side_of.get(str((t.get("team") or {}).get("id")))
        if not s:
            continue
        st = {x.get("name"): x.get("displayValue") for x in t.get("statistics") or []}
        for k, ek in ESPN_KEY.items():
            out[s][k] = _num(st.get(ek))
    for k in d.get("keyEvents") or []:
        typ = (k.get("type") or {}).get("text") or ""
        ppl = [((p.get("athlete") or {}).get("displayName")) for p in k.get("participants") or []]
        side = side_of.get(str((k.get("team") or {}).get("id")))
        clock = (k.get("clock") or {}).get("displayValue")
        if k.get("scoringPlay"):
            og = "Own Goal" in typ
            if og and side:                              # ESPN tags the own goal with the team that benefits
                pass
            out["scorers"].append({"side": side, "player": ppl[0] if ppl else None, "assist": ppl[1] if len(ppl) > 1 else None,
                                   "min": clock, "type": typ})
        elif "Red" in typ or "Card" in typ:
            out["cards"].append({"side": side, "player": ppl[0] if ppl else None, "min": clock, "type": typ})
    return out


def _sim_stats(row, co_sim):
    t = ((row.get("props") or {}).get("team") or {})
    mean = (co_sim or {}).get("mean") or {}
    keep = (row.get("props") or {}).get("keepers") or {}
    out = {}
    for s in ("home", "away"):
        g = lambda k: (t.get(f"{s}_{k}") or {}).get("mean")   # noqa: E731
        sv = max([((v or {}).get("saves") or {}).get("mean") or 0 for v in (keep.get(s) or {}).values()] or [None])
        out[s] = {"goals": row["goals"][0 if s == "home" else 1], "xg": row["xg"][0 if s == "home" else 1],
                  "shots": g("shots"), "sot": g("sot"), "corners": g("corners"), "yc": g("cards"),
                  "fouls": mean.get(f"{s}_fouls"), "rc": mean.get(f"{s}_rc"), "poss": mean.get(f"{s}_poss"),
                  "saves": sv}
    out["_src"] = "prematch row props (shots/sot/corners/cards/saves/xg/goals); fouls/rc/poss from the coached 500-sim mean"
    return out


def _coached_stats(pk):
    m = pk.get("match") or {}
    out = {}
    for s in ("home", "away"):
        st = (m.get(s) or {}).get("stats") or {}
        box = (m.get(s) or {}).get("box") or []
        out[s] = {"goals": (m.get(s) or {}).get("goals"), "xg": st.get("xg"), "shots": st.get("shots"), "sot": st.get("sot"),
                  "corners": st.get("corners"), "fouls": st.get("fouls"), "yc": st.get("yc"), "rc": st.get("rc"),
                  "poss": st.get("poss"), "saves": sum(p.get("sv") or 0 for p in box if p.get("pos") == "G")}
        out[s]["scorers"] = [p["name"] for p in box for _ in range(int(p.get("g") or 0))]
    out["reds"] = [e for e in m.get("events") or [] if e.get("t") == "red"]
    return out


def closeness(pred, real):
    per, tot, wsum = {}, 0.0, 0.0
    for k, tol in TOL.items():
        vals = []
        for s in ("home", "away"):
            p, r = (pred.get(s) or {}).get(k), (real.get(s) or {}).get(k)
            if p is None or r is None:
                continue
            vals.append(max(0.0, 1 - abs(float(p) - float(r)) / tol))
        if vals:
            per[k] = round(sum(vals) / len(vals), 3)
            tot += per[k] * W[k]; wsum += W[k]
    return per, (round(tot / wsum, 3) if wsum else None)


def _rps(p, o):
    oc = [1 if i == o else 0 for i in range(3)]
    c1, c2 = p[0] - oc[0], p[0] + p[1] - oc[0] - oc[1]
    return (c1 ** 2 + c2 ** 2) / 2


def _letter(x):
    return "A" if x >= 80 else "B" if x >= 65 else "C" if x >= 50 else "D" if x >= 35 else "F"


def _notes(real, sim, co, row, g):
    n = []
    hg, ag = real["home"]["goals"], real["away"]["goals"]
    win = "home" if hg > ag else "away" if ag > hg else None
    for s, o in (("home", "away"), ("away", "home")):
        rs, ro = real[s], real[o]
        if rs.get("shots") and ro.get("shots") is not None and win == o and rs["shots"] >= 1.5 * max(1, ro["shots"]) and (rs.get("sot") or 0) >= (ro.get("sot") or 0):
            n.append(f"{g[s]} dominated ({int(rs['shots'])}-{int(ro['shots'])} shots, {int(rs.get('sot') or 0)}-{int(ro.get('sot') or 0)} on target) but lost")
        if rs.get("sot") is not None:
            conv = rs["goals"] / rs["sot"] if rs["sot"] else (9 if rs["goals"] else 0)
            if rs["goals"] >= 2 and conv >= 0.6:
                n.append(f"{g[s]} hot finishing: {rs['goals']} goals from {int(rs['sot'])} on target")
            elif rs["sot"] >= 6 and rs["goals"] <= 1:
                n.append(f"{g[s]} cold finishing: {rs['goals']} from {int(rs['sot'])} on target")
        if (rs.get("rc") or 0) >= 1:
            n.append(f"{g[s]} had a red card (real){' - sim gave ' + str(round((sim[s].get('rc') or 0), 2)) + '/match' if sim[s].get('rc') is not None else ''}")
        if sim[s].get("shots") and rs.get("shots") is not None and abs(rs["shots"] - sim[s]["shots"]) >= 6:
            n.append(f"{g[s]} shots off: sim {sim[s]['shots']:.1f} vs real {int(rs['shots'])}")
        if sim[s].get("poss") and rs.get("poss") and abs(rs["poss"] - sim[s]["poss"]) >= 10:
            n.append(f"possession flipped/missed: {g[s]} sim {sim[s]['poss']:.0f}% vs real {rs['poss']:.0f}%")
    for sc in real.get("scorers") or []:
        if "Own Goal" in (sc.get("type") or ""):
            n.append(f"own goal {sc.get('min')} ({sc.get('player')})")
        try:
            mn = int(str(sc.get("min") or "0").split("'")[0])
        except ValueError:
            mn = 0
        if mn >= 85 or "+" in str(sc.get("min") or ""):
            n.append(f"late goal {sc.get('min')} swung it")
    fav = max(range(3), key=lambda i: row["p"][i])
    o = 0 if hg > ag else 1 if hg == ag else 2
    if fav != o:
        n.append(f"sim favourite ({'HDA'[fav]} {row['p'][fav]:.0%}) missed; real {'HDA'[o]} had {row['p'][o]:.0%}")
    if co and co.get("reds"):
        n.append("coached game had a red card: " + ", ".join(f"{e.get('player')} {e.get('disp')}" for e in co["reds"]))
    seen, out = set(), []
    for x in n:
        if x not in seen:
            seen.add(x); out.append(x)
    return out


def _scorer_check(real, row, co):
    hit = {"sim_top3": [], "coached": []}
    for s in ("home", "away"):
        top = [x[0] for x in ((row.get("scorers") or {}).get(s) or [])[:3]]
        coached = (co or {}).get(s, {}).get("scorers") or []
        for sc in real.get("scorers") or []:
            if sc.get("side") == s and sc.get("player") and "Own Goal" not in (sc.get("type") or ""):
                last = sc["player"].split()[-1].lower()
                if any(last in t.lower() for t in top):
                    hit["sim_top3"].append(sc["player"])
                if any(last in t.lower() for t in coached):
                    hit["coached"].append(sc["player"])
    return hit


def autopsy(gr):
    ev = str(gr["event"])
    rows = [r for p in sorted(AL.PRED.glob("prematch_*.jsonl")) for r in AL._rows(p) if str(r.get("event")) == ev and r.get("p")]
    if not rows:
        return None
    row = next((r for r in reversed(rows) if r.get("coached") and r["coached"].get("packet")), rows[-1])
    slug = row.get("slug") or C.LEAGUES.get(row["league"], {}).get("espn")
    if not slug:                                    # e.g. league "cups" has no ESPN slug -> URL /soccer/None/ = HTTP 400 every tick (fix 2026-10-31)
        return None
    real = espn_box(slug, ev)
    if not real:
        return None
    pk = {}
    pth = (row.get("coached") or {}).get("packet")
    if pth and Path(pth).exists():
        pk = json.loads(Path(pth).read_text(encoding="utf-8"))
    sim = _sim_stats(row, pk.get("coached_sim"))
    co = _coached_stats(pk) if pk.get("match") else None
    g = {"home": (row.get("abbr") or ["H", "A"])[0], "away": (row.get("abbr") or ["H", "A"])[1]}
    hg, ag = real["home"]["goals"], real["away"]["goals"]
    o = 0 if hg > ag else 1 if hg == ag else 2
    res = {}
    for kind, pred, p3 in (("sim", sim, row["p"]),
                           ("coached", co, [(pk.get("coached_sim") or {}).get(k) for k in ("home_win", "draw", "away_win")] if co else None)):
        if not pred:
            continue
        per, stat = closeness(pred, real)
        result = None
        if kind == "coached":
            cf = (pred["home"]["goals"], pred["away"]["goals"])
            co_o = 0 if cf[0] > cf[1] else 1 if cf[0] == cf[1] else 2
            result = 1.0 if cf == (hg, ag) else 0.7 if co_o == o else 0.0
        else:
            result = max(0.0, 1 - _rps(p3, o) / 0.5)
        overall = round(100 * (0.6 * (stat or 0) + 0.4 * result), 1)
        res[kind] = {"per_stat": per, "stat_score": stat, "result_score": round(result, 3), "overall": overall, "grade": _letter(overall)}
    out = {"event": ev, "date": str(row.get("kickoff_iso", ""))[:10], "league": row["league"], "espn_league": real.get("league"),
           "home": row["home"], "away": row["away"], "abbr": [g["home"], g["away"]], "real_score": f"{hg}-{ag}",
           "coached_score": f"{co['home']['goals']}-{co['away']['goals']}" if co else None,
           "sim_p": row["p"], "real": real, "sim": sim, "coached": co, "scores": res,
           "scorers_hit": _scorer_check(real, row, co), "notes": _notes(real, sim, co, row, g), "built": C.now_et().isoformat()}
    C.write_json(OUT / f"{out['date']}_{g['home']}-v-{g['away']}.json", out)
    return out


def _day_md(day, games):
    L = [f"# Soccer match autopsy {day}", "", "| Match | Real | Coached | Sim grade | Coached grade | Notes |", "|---|---|---|---|---|---|"]
    for a in games:
        s, c = a["scores"].get("sim") or {}, a["scores"].get("coached") or {}
        L.append(f"| {a['abbr'][0]} v {a['abbr'][1]} | {a['real_score']} | {a['coached_score']} | {s.get('grade')} {s.get('overall')} | "
                 f"{c.get('grade')} {c.get('overall')} | {'; '.join(a['notes'][:3])} |")
    (OUT / f"day_{day}.md").write_text("\n".join(L) + "\n", encoding="utf-8")


def run(force=False, day=None):
    idx = {str(x["event"]): x for x in (C.read_json(IDX, []) or [])}
    new = []
    for gr in AL._rows(AL.GRADED):
        ev = str(gr.get("event"))
        if (ev in idx and not force) or (day and not str(gr.get("kickoff_et", "")).startswith(day)):
            continue
        try:
            a = autopsy(gr)
        except Exception as e:                          # noqa: BLE001
            AL._log(f"match autopsy {ev} failed {type(e).__name__}: {e}"); continue
        if a:
            idx[ev] = {"event": ev, "date": a["date"], "match": f"{a['abbr'][0]}-v-{a['abbr'][1]}", "real": a["real_score"],
                       "sim": a["scores"].get("sim"), "coached": a["scores"].get("coached"), "notes": a["notes"]}
            new.append(a)
    if new:
        C.write_json(IDX, list(idx.values()))
        for d in sorted({a["date"] for a in new}):
            files = sorted(OUT.glob(f"{d}_*.json"))
            _day_md(d, [json.loads(f.read_text(encoding="utf-8")) for f in files])
    return len(new)


if __name__ == "__main__":
    a = sys.argv[1:]
    print(run(force="--force" in a, day=a[a.index("--day") + 1] if "--day" in a else None))
