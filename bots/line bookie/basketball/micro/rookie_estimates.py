#!/usr/bin/env python3
r"""
rookie_estimates.py - ESTIMATED NBA rate profiles for current-roster players with no NBA
stats (2026 rookies, two-ways, overseas signings). Every profile is flagged "estimated".

Sources (ESPN, public JSON; same athlete id across leagues):
  draft      sports.core.api.espn.com .../nba/athletes/<id>            (year, round, pick)
  G League   .../nba-development/athletes/<id>/stats                     (pro level, preferred)
  college    .../mens-college-basketball/athletes/<id>/stats             (latest season)
  wingspan   from the player file (combine), small reb/blk nudge only

Translation (conservative, documented in METHOD below): per-minute college/G League rates ->
NBA rates with the same formulas jgame's derived-rate fallback uses (calibrated on 524
2025-26 NBA players), then a draft-slot translation factor and shrink toward the
replacement stand-in by sample size. Nothing found -> no entry (jgame keeps the stand-in).

Writes ONLY basketball\data\estimates\rookie_estimates.json. Player files are not touched.

    python rookie_estimates.py            # build / rebuild
    python rookie_estimates.py --show     # print the table from the existing file
"""
import json
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

import jengine as sim

OUT = Path(sim.KALSHI_DIR) / "estimates" / "rookie_estimates.json"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/128.0 Safari/537.36",
      "Accept": "application/json"}
CORE = "https://sports.core.api.espn.com/v2/sports/basketball/leagues/nba/athletes/{id}?lang=en&region=us"
STATS = ("https://site.web.api.espn.com/apis/common/v3/sports/basketball/{lg}/athletes/{id}/stats"
         "?region=us&lang=en")

# NBA rate = K * per-minute stat (fit on 2025-26 NBA players; see jgame DERIVE_K)
K_USG, K_REB, K_OREB, K_DREB, K_AST = 0.4116, 0.4791, 0.9265, 0.9587, 1.4620
COLLEGE_PACE_RATIO = 0.82          # college possessions per minute / NBA possessions per minute
REPL = {"usg": 0.12, "ts": 0.54, "reb": 0.05, "ast": 0.05, "oreb": 0.025, "dreb": 0.08,
        "tov_pct": 13.0, "tas": 0.39, "ft_rate": 0.22, "ft_pct": 0.72}
METHOD = ("college: usg=K_USG/0.82*(FGA+.44FTA+TO)/MIN*T, ts=college TS-0.04, reb/oreb/dreb/ast="
          "K/0.82*per-min*0.85 (ast 0.80), tov%=college+2; G League: same K without pace scaling, "
          "usg*T, ts-0.03; T by draft slot (1-5 .85, 6-14 .80, 15-30 .75, 2nd rd .70, undrafted .65); "
          "shrink to stand-in by gp/(gp+10) (halved when the line is older than 2024-25); minutes by slot (24/18/10; 2nd round and undrafted 4 = the same floor footprint as the old stand-in, so deep two-ways do not dilute the rotation).")


def get(url, tries=2):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=25) as r:
                return json.load(r)
        except Exception:
            time.sleep(0.8 * (i + 1))
    return None


def _num(x):
    try:
        return float(str(x).replace(",", ""))
    except (TypeError, ValueError):
        return None


def latest_averages(lg, pid):
    """Latest season averages row from ESPN common v3 stats -> dict or None."""
    d = get(STATS.format(lg=lg, id=pid))
    if not d:
        return None
    for cat in d.get("categories") or []:
        if cat.get("name") != "averages":
            continue
        labels = cat.get("labels") or []
        rows = [r for r in (cat.get("statistics") or []) if r.get("stats")]
        if not rows:
            return None
        r = max(rows, key=lambda x: (x.get("season") or {}).get("year") or 0)
        row = dict(zip(labels, r["stats"]))
        out = {"season": (r.get("season") or {}).get("displayName"), "team": r.get("teamSlug")}
        for k, v in row.items():
            if "-" in str(v) and k in ("FG", "3PT", "FT"):
                m, a = str(v).split("-", 1)
                out[k + "M"], out[k + "A"] = _num(m), _num(a)
            else:
                out[k] = _num(v)
        return out
    return None


def slot(draft):
    if not draft or not draft.get("round"):
        return "undrafted", 0.65, 4.0
    rnd, pick = int(draft.get("round") or 0), int(draft.get("selection") or 99)
    if rnd == 1 and pick <= 5:
        return f"R1 #{pick}", 0.85, 24.0
    if rnd == 1 and pick <= 14:
        return f"R1 #{pick}", 0.80, 18.0
    if rnd == 1:
        return f"R1 #{pick}", 0.75, 10.0
    return f"R{rnd} #{pick}", 0.70, 4.0


def _inches(h):
    try:
        f, i = str(h).replace('"', "").split("'")
        return int(f) * 12 + int(i.strip() or 0)
    except Exception:
        return None


def estimate(p, info, avgs, level):
    label, T, est_min = slot(info.get("draft"))
    est = {"min": est_min, "slot": label, "translation": T}
    if not avgs or not avgs.get("MIN") or not avgs.get("GP"):
        # draft-slot prior only (overseas / no feed): modest usage by slot, league-average shooting
        est.update(source="draft_slot_only", gp=0, usg=round(min(0.20, 0.12 + 0.08 * (T - 0.65) / 0.20), 3),
                   ts=0.53, reb=REPL["reb"], ast=REPL["ast"], oreb=REPL["oreb"], dreb=REPL["dreb"],
                   tov_pct=REPL["tov_pct"], tas=REPL["tas"], ft_rate=REPL["ft_rate"], ft_pct=REPL["ft_pct"],
                   stl_pg=None, blk_pg=None, pf_pg=None)
        if label == "undrafted":
            return None                    # nothing real to go on -> keep the stand-in
        return est
    mn, gp = avgs["MIN"], avgs["GP"]
    fga, fta = avgs.get("FGA") or 0.0, avgs.get("FTA") or 0.0
    tov, pts = avgs.get("TO") or 0.0, avgs.get("PTS") or 0.0
    pace = COLLEGE_PACE_RATIO if level == "college" else 1.0
    used = (fga + 0.44 * fta + tov) / mn
    usg = K_USG / pace * used * T
    ts_src = pts / (2 * (fga + 0.44 * fta)) if (fga + 0.44 * fta) > 0 else REPL["ts"]
    ts = ts_src - (0.04 if level == "college" else 0.03)
    tr = 0.85
    reb = K_REB / pace * (avgs.get("REB") or 0) / mn * tr
    oreb = K_OREB / pace * (avgs.get("OR") or 0) / mn * tr
    dreb = K_DREB / pace * (avgs.get("DR") or 0) / mn * tr
    ast = K_AST / pace * (avgs.get("AST") or 0) / mn * 0.80
    ws, ht = _inches_from_num(p.get("wingspan")), _inches(p.get("height"))
    long_arms = bool(ws and ht and ws - ht >= 4)
    if long_arms:
        reb *= 1.04; oreb *= 1.04; dreb *= 1.04
    tov_pct = 100 * tov / (fga + 0.44 * fta + tov) + 2.0 if (fga + fta + tov) > 0 else REPL["tov_pct"]
    w = gp / (gp + 10.0)
    _y = (datetime.now().year if datetime.now().month >= 10 else datetime.now().year - 1) - 2
    stale = str(avgs.get("season") or "") < f"{_y}-{str(_y + 1)[-2:]}"   # older than the season before last (was hardcoded "2024-25")
    if stale:
        w *= 0.5
    def sh(v, k):
        return round(w * v + (1 - w) * REPL[k], 4)
    per_min = lambda k: (avgs.get(k) or 0) / mn
    est.update(
        source=level, season=avgs.get("season"), source_team=avgs.get("team"), gp=int(gp), stale_season=stale,
        source_line={k: avgs.get(k) for k in ("GP", "MIN", "PTS", "REB", "AST", "STL", "BLK", "TO",
                                              "FGA", "3PTA", "FTA", "FG%", "3P%", "FT%")},
        usg=round(min(0.28, max(0.10, sh(usg, "usg"))), 4),
        ts=round(min(0.62, max(0.48, sh(ts, "ts"))), 4),
        reb=sh(reb, "reb"), ast=sh(ast, "ast"), oreb=sh(oreb, "oreb"), dreb=sh(dreb, "dreb"),
        tov_pct=round(sh(tov_pct, "tov_pct"), 2),
        tas=round(min(0.95, sh((avgs.get("3PTA") or 0) / fga if fga else REPL["tas"], "tas")), 3),
        ft_rate=round(sh(0.85 * fta / fga if fga else REPL["ft_rate"], "ft_rate"), 3),
        ft_pct=round(sh((avgs.get("FT%") or 72.0) / 100.0, "ft_pct"), 3),
        stl_pg=round(per_min("STL") * est_min * 0.8, 2),
        blk_pg=round(per_min("BLK") * est_min * (0.84 if long_arms else 0.8), 2),
        pf_pg=round(per_min("PF") * est_min * 1.1, 2),
        wingspan_nudge=long_arms,
    )
    return est


def _inches_from_num(x):
    try:
        v = float(x)
        return v if v > 50 else None
    except (TypeError, ValueError):
        return None


def targets():
    """Current-roster players with no NBA averages, no game logs and no NBA advanced."""
    out = []
    for t in sorted(d for d in Path(sim.BASKETBALL_DIR).iterdir() if d.is_dir() and not d.name.startswith("_")):
        for pf in sorted((t / "players").glob("*.json")):
            p = sim._load_json(pf, default={})
            if not p.get("on_current_roster"):
                continue
            ss = p.get("season_stats") or {}
            if (ss.get("advanced") or {}).get("usg_pct") is not None:
                continue
            if (ss.get("averages") or {}).get("gp") or p.get("game_logs"):
                continue                 # has NBA numbers -> jgame derives rates from them
            out.append((t.name, pf.stem, p))
    return out


def build():
    rows, found, none = {}, 0, []
    tg = targets()
    print(f"  {len(tg)} current-roster players with no NBA stats")
    for team, slug, p in tg:
        pid = p.get("espn_player_id")
        info, avgs, level = {}, None, None
        if pid:
            core = get(CORE.format(id=pid)) or {}
            info = {"draft": core.get("draft"), "experience": (core.get("experience") or {}).get("years")}
            g = latest_averages("nba-development", pid)
            c = latest_averages("mens-college-basketball", pid)
            # prefer G League when it is recent with a real sample, else college
            if g and (g.get("GP") or 0) >= 5 and (not c or str(g.get("season")) >= str(c.get("season"))):
                avgs, level = g, "g_league"
            elif c and (c.get("GP") or 0) >= 1:
                avgs, level = c, "college"
            elif g:
                avgs, level = g, "g_league"
        est = estimate(p, info, avgs, level)
        key = f"{team}/{slug}"
        d = info.get("draft") or {}
        if est:
            found += 1
            rows[key] = {"name": p.get("name"), "team": team, "flag": "estimated",
                         "draft": {k: d.get(k) for k in ("year", "round", "selection")} if d else None,
                         **est}
            print(f"  est  {key:<38} {est['source']:<16} {est['slot']:<10} usg {est['usg']:.3f} "
                  f"ts {est['ts']:.3f} min {est['min']:>4}")
        else:
            none.append(key)
            print(f"  ---  {key:<38} nothing found -> stand-in")
        time.sleep(0.15)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    blob = {"generated": datetime.now().astimezone().isoformat(timespec="seconds"),
            "flag": "estimated", "method": METHOD, "count": found, "no_source": none, "players": rows}
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(blob, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(OUT)
    print(f"\n  wrote {OUT}  estimated {found}, no source {len(none)}")
    return 0


def load() -> dict:
    """{'team/slug': profile} for jgame. Empty dict if the file is missing."""
    b = sim._load_json(OUT, default={})
    return (b or {}).get("players") or {}


if __name__ == "__main__":
    if "--show" in sys.argv:
        for k, v in load().items():
            print(f"  {k:<38} {v['source']:<16} {v['slot']:<10} usg {v['usg']} ts {v['ts']} min {v['min']}")
        sys.exit(0)
    sys.exit(build())
