#!/usr/bin/env python3
r"""
depth_charts.py - current NBA depth charts per team -> basketball\data\teams\<team>\depth.json

Source: ESPN team depth chart API (public, no key):
  https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/<espn_team_id>/depthcharts
Each team gets five slots (PG/SG/SF/PF/C), the starter plus backups in ESPN's order,
each name matched to our player file (espn_player_id first, then name), with ESPN's
injury tag. A player can be listed at several slots (ESPN does that); the engine uses his
FIRST (highest) slot as his position and the slot order for next-man-up.

If ESPN fails for a team, the old depth.json is left alone (never wiped). With --derive the
team gets a local fallback built from our own files (position letter + minutes), clearly
labelled source "derived_local".

Usage:
  python depth_charts.py                 # all 30 teams
  python depth_charts.py lakers warriors # just these
  python depth_charts.py --show lakers   # print the stored chart
  python depth_charts.py --derive        # local fallback for teams ESPN could not serve
"""
import json
import sys
import time
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

import jengine as sim

URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/{tid}/depthcharts"
SLOTS = ("PG", "SG", "SF", "PF", "C")
KEEP = 5                     # starter + up to 4 backups per slot
ET = ZoneInfo("America/New_York")
UA = {"User-Agent": "Mozilla/5.0 (line-bookie depth_charts)", "Accept": "application/json"}


def _nkey(s):
    return "".join(ch for ch in str(s or "").lower() if ch.isalnum())


def _now():
    return datetime.now(ET).isoformat(timespec="seconds")


def _get(url, tries=3):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:                      # noqa: BLE001
            last = e
            time.sleep(1.5 * (i + 1))
    raise last


def _player_index(folder):
    """espn id -> file info and name key -> file info, current roster only."""
    pdir = sim.team_dir(folder) / "players"
    by_id, by_name = {}, {}
    for pf in pdir.glob("*.json"):
        p = sim._load_json(pf, default={})
        if not isinstance(p, dict) or not p.get("name"):
            continue
        info = {"name": p["name"], "slug": pf.stem, "on_current_roster": bool(p.get("on_current_roster")),
                "position": p.get("position")}
        if p.get("espn_player_id"):
            by_id[str(p["espn_player_id"])] = info
        by_name[_nkey(p["name"])] = info
    return by_id, by_name


def starters_from(slots):
    """Rank-1 of each slot; if a man already starts at an earlier slot, take that slot's next."""
    used, out = set(), {}
    for s in SLOTS:
        for e in slots.get(s) or []:
            if e["name"] not in used:
                out[s] = e["name"]; used.add(e["name"])
                break
    return out


def fetch_team(folder):
    tj = sim._load_json(sim.team_dir(folder) / "team.json", default={})
    tid = tj.get("espn_team_id")
    if not tid:
        raise RuntimeError("team.json has no espn_team_id")
    url = URL.format(tid=tid)
    data = _get(url)
    charts = data.get("depthchart") or []
    if not charts:
        raise RuntimeError("ESPN returned no depthchart block")
    pos = charts[0].get("positions") or {}
    by_id, by_name = _player_index(folder)
    slots, unmatched = {}, []
    for s in SLOTS:
        rows = []
        for rank, a in enumerate((pos.get(s.lower()) or {}).get("athletes") or [], 1):
            info = by_id.get(str(a.get("id"))) or by_name.get(_nkey(a.get("displayName")))
            inj = [i.get("status") for i in (a.get("injuries") or []) if i.get("status")]
            nm = info["name"] if info else a.get("displayName")
            if not info:
                unmatched.append(a.get("displayName"))
            rows.append({"rank": rank, "name": nm, "espn_id": str(a.get("id") or ""),
                         "slug": info["slug"] if info else None,
                         "matched": bool(info), "on_current_roster": bool(info and info["on_current_roster"]),
                         "injury": inj[0] if inj else None})
            if len(rows) >= KEEP:
                break
        slots[s] = rows
    return {"team": folder, "abbrev": tj.get("abbrev"), "source": "espn_site_api_depthcharts",
            "url": url, "fetched_at": _now(), "espn_timestamp": data.get("timestamp"),
            "slots": slots, "starters": starters_from(slots),
            "unmatched": sorted(set(x for x in unmatched if x))}


def derive_local(folder):
    """Fallback only: position letter + season minutes from our files. Labelled as such."""
    by_id, by_name = _player_index(folder)
    pdir = sim.team_dir(folder) / "players"
    pl = []
    for pf in pdir.glob("*.json"):
        p = sim._load_json(pf, default={})
        if not isinstance(p, dict) or not p.get("on_current_roster"):
            continue
        av = ((p.get("season_stats") or {}).get("averages") or {})
        pl.append((p["name"], pf.stem, (p.get("position") or "").upper(), float(av.get("min") or 0)))
    pl.sort(key=lambda r: -r[3])
    fit = {"PG": ("G",), "SG": ("G",), "SF": ("F", "G"), "PF": ("F", "C"), "C": ("C", "F")}
    slots, used = {}, set()
    for s in SLOTS:
        cand = [r for r in pl if any(r[2].startswith(x) for x in fit[s][:1])] or \
               [r for r in pl if any(r[2].startswith(x) for x in fit[s])]
        first = next((r for r in cand if r[0] not in used), None)
        order = ([first] if first else []) + [r for r in cand if r is not first]
        if first:
            used.add(first[0])
        slots[s] = [{"rank": i + 1, "name": r[0], "espn_id": None, "slug": r[1], "matched": True,
                     "on_current_roster": True, "injury": None} for i, r in enumerate(order[:KEEP])]
    return {"team": folder, "source": "derived_local", "fetched_at": _now(), "slots": slots,
            "starters": starters_from(slots), "unmatched": [],
            "note": "ESPN unavailable; built from position letters + season minutes"}


def save(folder, blob):
    p = sim.team_dir(folder) / "depth.json"
    p.write_text(json.dumps(blob, indent=1, ensure_ascii=False), encoding="utf-8")
    return p


def load(folder):
    return sim._load_json(sim.team_dir(folder) / "depth.json", default=None)


def refresh(folders, derive=False, quiet=False):
    ok, failed = [], []
    for f in folders:
        try:
            blob = fetch_team(f)
            save(f, blob)
            ok.append(f)
            if not quiet:
                st = blob["starters"]
                print(f"  {f:<13} " + "  ".join(f"{s}:{st.get(s, '-')}" for s in SLOTS)
                      + (f"  [unmatched {len(blob['unmatched'])}]" if blob["unmatched"] else ""))
        except Exception as e:                      # noqa: BLE001
            failed.append((f, str(e)[:120]))
            if not quiet:
                print(f"  {f:<13} FAILED: {str(e)[:120]}")
            if derive and not load(f):
                save(f, derive_local(f))
                if not quiet:
                    print(f"  {f:<13} wrote derived_local fallback")
        time.sleep(0.4)
    return ok, failed


def main(argv):
    if argv and argv[0] in ("-h", "--help"):
        print(__doc__); return 0
    if argv and argv[0] == "--show":
        for f in argv[1:]:
            d = load(f)
            if not d:
                print(f"  {f}: no depth.json"); continue
            print(f"  {f}  source {d.get('source')}  fetched {d.get('fetched_at')}")
            for s in SLOTS:
                print(f"    {s:<3} " + ", ".join(f"{e['name']}{'(' + e['injury'] + ')' if e.get('injury') else ''}"
                                         for e in d['slots'].get(s) or []))
        return 0
    derive = "--derive" in argv
    names = [a for a in argv if not a.startswith("--")]
    folders = names or list(sim.load_teams_config().keys())
    ok, failed = refresh(folders, derive=derive)
    print(f"  depth charts: {len(ok)} ok, {len(failed)} failed")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
