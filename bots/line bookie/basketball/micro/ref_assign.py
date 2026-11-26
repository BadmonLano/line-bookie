# -*- coding: utf-8 -*-
"""ref_assign.py - tonight's NBA referee crews (2026-10-20, gap 4).

official.nba.com/referee-assignments posts crews ~9:00 AM ET on game day. Parse the NBA table
(Game | Crew Chief | Referee | Umpire | Alternate) -> data/referees/assignments.json
{ET date: {home folder: [crew chief, referee, umpire]}}. bb_gaps.crew_for() reads it.
Read-only pull of a public page; no key. Empty table (before 9 AM) -> "not posted yet".

    python ref_assign.py            # pull + write
    python ref_assign.py --dry      # pull + print only
"""
from __future__ import annotations
import html, json, re, sys, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "data"
URL = "https://official.nba.com/referee-assignments/"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


def _txt(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def _teams():
    out = {}
    for d in (DATA / "teams").iterdir():
        tj = d / "team.json"
        if not tj.exists():
            continue
        try:
            j = json.load(open(tj, encoding="utf-8"))
        except Exception:                              # noqa: BLE001
            continue
        dn = str(j.get("display_name") or "")
        for k in {dn, dn.split()[-1] if dn else "", " ".join(dn.split()[:-1]), j.get("abbrev") or ""}:
            if k:
                out[k.lower()] = d.name
    out.update({"la clippers": "clippers", "la lakers": "lakers", "l.a. clippers": "clippers", "l.a. lakers": "lakers",
                "76ers": "sixers", "philadelphia": "sixers", "trail blazers": "trailblazers", "portland": "trailblazers"})
    return out


def _folder(name, T):
    n = name.lower().strip()
    if n in T:
        return T[n]
    for k in sorted(T, key=len, reverse=True):
        if k and len(k) > 3 and k in n:
            return T[k]
    return None


def parse(page):
    i = page.find("nba-refs-content")
    if i < 0:
        return {}
    j = page.find("</table>", i)
    body = page[i:j]
    T = _teams()
    out = {}
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", body, re.S):
        cells = [_txt(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        if len(cells) < 4 or "@" not in cells[0]:
            continue
        away, home = [x.strip() for x in cells[0].split("@", 1)]
        hf = _folder(home, T)
        crew = [re.sub(r"\s*\(#?\d+\)\s*", "", c).strip() for c in cells[1:4] if c.strip()]
        if hf and crew:
            out[hf] = crew
    return out


def et_today():
    return (datetime.now(timezone.utc) - timedelta(hours=4)).date().isoformat()


def run(dry=False):
    req = urllib.request.Request(URL, headers=UA)
    with urllib.request.urlopen(req, timeout=25) as r:
        page = r.read().decode("utf-8", "replace")
    crews = parse(page)
    day = et_today()
    if not crews:
        return False, f"not posted yet for {day}"
    if dry:
        return True, json.dumps({day: crews})
    p = DATA / "referees" / "assignments.json"
    try:
        allc = json.load(open(p, encoding="utf-8"))
    except Exception:                                  # noqa: BLE001
        allc = {}
    allc[day] = crews
    keep = sorted(allc)[-60:]
    allc = {k: allc[k] for k in keep}
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(allc, indent=1), encoding="utf-8")
    tmp.replace(p)
    return True, f"crews {day}: " + "; ".join(f"{h}: {', '.join(c)}" for h, c in crews.items())


if __name__ == "__main__":
    ok, msg = run(dry="--dry" in sys.argv)
    print(("OK " if ok else "WAIT ") + msg)
