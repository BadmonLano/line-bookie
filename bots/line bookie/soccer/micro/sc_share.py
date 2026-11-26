# -*- coding: utf-8 -*-
r"""
sc_share.py - 'Share to X' for soccer cards (2026-10-17). Writes an X post-intent link next to
the card (share.url + share_caption.txt); the menu opens it in the browser with the card folder,
so the owner drags the PNG in and posts. Nothing is ever posted automatically.
"""
import os
import sys
import urllib.parse
import webbrowser
from pathlib import Path

INTENT = "https://x.com/intent/post?text="


def caption_coached(pkt, res, coaches):
    H, A = res["home"], res["away"]
    extra = f" ({'pens ' + str(res['pens']['home']) + '-' + str(res['pens']['away']) if res.get('pens') else 'AET'})" \
        if res.get("pens") or res.get("et") else ""
    return (f"Line Bookie coached match | {pkt['home_abbr']} {H['goals']}-{A['goals']} {pkt['away_abbr']} FT{extra}\n"
            f"xG {H['stats']['xg']:.2f}-{A['stats']['xg']:.2f} | Coaches: {coaches.get('home')} ({pkt['home_abbr']}) "
            f"vs {coaches.get('away')} ({pkt['away_abbr']}).")


def caption_sim(pkt, mc):
    m = mc["mean"]
    return (f"Line Bookie sim | {pkt['home_abbr']} {m['home_goals']:.1f}-{m['away_goals']:.1f} {pkt['away_abbr']} "
            f"({mc['sims']}-sim mean, {pkt['date']}) | W {mc['home_win']:.0%} D {mc['draw']:.0%} L {mc['away_win']:.0%}")


def intent_url(text):
    return INTENT + urllib.parse.quote(text, safe="")


def write(folder, text, name="share.url"):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / name, "w", encoding="utf-8", newline="\r\n") as fh:
        fh.write(f"[InternetShortcut]\nURL={intent_url(text)}\n")
    (folder / name.replace(".url", "_caption.txt")).write_text(text + "\n", encoding="utf-8")
    return str(folder / name)


def read_url(path):
    for ln in Path(path).read_text(encoding="utf-8").splitlines():
        if ln.startswith("URL="):
            return ln[4:]
    return None


def open_share(url_file):
    try:
        url = read_url(url_file)
        if not url or not url.startswith(INTENT):
            return False, "no X intent link"
        webbrowser.open(url)
        if sys.platform.startswith("win"):
            os.startfile(str(Path(url_file).parent))        # noqa: S606
        return True, f"opened X post draft + {Path(url_file).parent} (drag the PNG into the post)"
    except Exception as e:                                  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"
