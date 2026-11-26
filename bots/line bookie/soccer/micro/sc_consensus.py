# -*- coding: utf-8 -*-
r"""
sc_consensus.py - optional outside-opinion block for the AGENT packet + owner summary only (never the
coach brief), like the odds (2026-10-17, Phase 4b).

Source check (2026-10-17 ~22:25 ET, box network, plain HTTPS GET, no login):
  Forebet     robots.txt allows all, but every page returns HTTP 403 (bot protection) -> skipped
              (we do not bypass bot protection)
  Flashscore  no public predictions on the page; fixtures/odds come from a proprietary JS feed;
              site terms forbid automated access -> skipped
  Scores24    match "prediction" pages are allowed by robots.txt and server-rendered (editorial pick +
              "Scoreline prediction"), BUT the site rules (/en/p-rules) forbid "use automated programs
              to interact with the Site" -> skipped
No source is enabled, so get() returns {"sources": [...status...], "consensus": None}. To enable one
later, add it to ENABLED with a parser, only after confirming its terms permit automated reading.
"""
SOURCES = [
    {"name": "Forebet", "status": "skipped", "why": "HTTP 403 bot protection on all pages (robots.txt allows; not bypassed)"},
    {"name": "Flashscore", "status": "skipped", "why": "no public predictions; JS feed; terms forbid automated access"},
    {"name": "Scores24", "status": "skipped", "why": "site rules forbid automated programs (robots.txt allows match pages)"},
]
ENABLED = {}


def get(league, home_name, away_name, when=None):
    out = {"sources": SOURCES, "consensus": None, "note": "no permitted source enabled"}
    picks = []
    for name, fn in ENABLED.items():
        try:
            r = fn(league, home_name, away_name, when)
            if r:
                picks.append(dict(r, source=name))
        except Exception as e:                       # noqa: BLE001
            picks.append({"source": name, "error": type(e).__name__})
    if picks:
        out["consensus"] = picks
        out["note"] = None
    return out
