# -*- coding: utf-8 -*-
r"""
share.py - "Share to X" helper for Line Bookie cards (2026-10-17).

X post intents (https://x.com/intent/post?text=...) cannot attach an image, so for every card we
save the intent link as a Windows Internet Shortcut (share.url, or share_sim.url for a sim card)
plus share_caption.txt next to the PNG. The menu's 'Open Share to X?' opens the link in the
browser AND the card folder, so the PNG can be dragged into the post.
Captions: matchup, final (or sim mean), coaches. Nothing else (no keys, no tokens, no paths).
"""
import os
import sys
import urllib.parse
import webbrowser
from pathlib import Path

INTENT = "https://x.com/intent/post?text="


def caption_coached(pkt, out, event=None):
    aa, ha = pkt["away_abbr"], pkt["home_abbr"]
    sides = out.get("sides") or {}
    gs = sides.get("grok_side")
    labs = out.get("coach_labels") or {}
    ac = labs.get("away") or ("Grok" if gs == "away" else "Gork")
    hc = labs.get("home") or ("Grok" if gs == "home" else "Gork")
    ot = int(out.get("overtimes") or 0)
    fin = "FINAL" + ("" if not ot else ("/OT" if ot == 1 else f"/{ot}OT"))
    ev = f"{event.title()}: " if event and event != "REGULAR SEASON" else ""
    return (f"Line Bookie coached game | {ev}{aa} {int(out['away_score'])} @ {ha} {int(out['home_score'])} {fin}\n"
            f"Coaches: {ac} ({aa}) vs {hc} ({ha}).")


def caption_sim(pkt):
    aa, ha = pkt["away_abbr"], pkt["home_abbr"]
    a = (pkt.get("away_score") or {}).get("mean"); h = (pkt.get("home_score") or {}).get("mean")
    return f"Line Bookie sim | {aa} {a:.1f} @ {ha} {h:.1f} ({pkt.get('sims')}-sim mean, {pkt.get('date')})"


def intent_url(text):
    return INTENT + urllib.parse.quote(text, safe="")


def _write(folder, name, text):
    folder = Path(folder)
    url = intent_url(text)
    with open(folder / name, "w", encoding="utf-8", newline="\r\n") as fh:     # .url wants CRLF, once
        fh.write(f"[InternetShortcut]\nURL={url}\n")
    cap = "share_caption.txt" if name == "share.url" else name.replace(".url", "_caption.txt")
    (folder / cap).write_text(text + "\n", encoding="utf-8")
    return str(folder / name)


def write_share(folder, pkt, out, event=None):
    """Coached card share link -> <folder>\\share.url. Returns the .url path."""
    return _write(folder, "share.url", caption_coached(pkt, out, event))


def write_share_sim(folder, pkt):
    return _write(folder, "share_sim.url", caption_sim(pkt))


def read_url(path):
    for ln in Path(path).read_text(encoding="utf-8").splitlines():
        if ln.startswith("URL="):
            return ln[4:]
    return None


def open_share(url_file):
    """Open the X intent in the browser and the card folder in Explorer. Returns (ok, msg)."""
    try:
        url = read_url(url_file)
        if not url or not url.startswith(INTENT):
            return False, "no X intent link in " + str(url_file)
        webbrowser.open(url)
        folder = str(Path(url_file).parent)
        if sys.platform.startswith("win"):
            os.startfile(folder)                    # noqa: S606 (local folder, user asked)
        return True, f"opened X post draft + {folder} (drag the PNG into the post)"
    except Exception as e:                          # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"
