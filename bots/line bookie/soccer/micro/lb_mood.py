# -*- coding: utf-8 -*-
r"""
lb_mood.py - sport-agnostic player mood flags from REPORTED news (2026-10-17, Phase 4b).
No soccer imports: basketball can adopt it later by passing its own headlines + minutes baseline.

classify(headline, summary)  -> {polarity +1/-1, trigger, strength} or None. Rumour wording
                                ('rumor', 'reportedly', 'linked', 'could', 'eyeing', 'talks', ...) -> None.
  negative  dropped / benched / left out of the squad; public spat or row with the coach; transfer
            request or contract standoff; fined / disciplined / suspended by the club
  positive  new contract / extension; hot streak (hat-trick, 'in form', goals in N straight);
            return from injury / back in training
confirm(flag, minutes_recent, minutes_baseline)  behaviour check: an unexplained minutes drop
            (<= 60% of baseline, not injured) confirms a negative flag; a return to minutes confirms a
            positive one. Unconfirmed flags count at half weight.
effect(flags, today)   multiplier for form/finishing/work rate: +-2.5% max per flag, capped at +-3%
            total, linear decay to 0 over 10 days from the latest (re)confirmation; expired -> 1.0.
Every flag is appended to <logs>\mood.jsonl with headline, URL and source (log_flag).
"""
import json
import re
from datetime import datetime, timedelta, timezone

MAX_ONE, MAX_TOTAL, LIFE_DAYS = 0.025, 0.03, 10.0
RUMOUR = re.compile(r"\b(rumou?rs?|reportedly|linked|could|might|eyeing|eyes|talks|interest(ed)?|target(s|ed)?|"
                    r"monitor(ing)?|considering|weighing|tipped|odds|sources say|gossip|bid for|swoop)\b", re.I)
NEG = [
    ("benched", re.compile(r"\b(dropped|benched|left out|omitted|axed|frozen out|exiled|demoted|banished|not in (the )?squad|"
                           r"left on the bench|relegated to the bench)\b", re.I), 1.0),
    ("coach spat", re.compile(r"\b(row with|spat|bust-?up|clash(ed)? with (the )?(manager|coach|boss)|outburst|feud|fallout|falling out|criticis(es|ed) (the )?"
                              r"(manager|coach|boss)|confront(s|ed|ation)|storm(s|ed) off|blast(s|ed)|hits out)\b", re.I), 1.0),
    ("transfer request", re.compile(r"\b(transfer request|wants? (to )?(leave|out)|refuses? to (sign|play|train)|contract "
                                    r"(standoff|stand-off|stalemate|impasse|dispute)|downs tools|agitat(es|ing) for)\b", re.I), 0.9),
    ("discipline", re.compile(r"\b(fined|disciplined|disciplinary|suspended by (the )?club|sent home|breach of discipline|"
                              r"punished|internal (investigation|sanction))\b", re.I), 0.8),
]
POS = [
    ("new contract", re.compile(r"\b(signs? (a )?new (deal|contract)|contract extension|extends? (his )?(deal|contract)|"
                                r"commits? (his )?future|new long-term deal)\b", re.I), 0.8),
    ("hot streak", re.compile(r"\b(hat-?trick|in (red-hot|rich|fine) form|scor(ed|es|ing) in \w+ straight|"
                              r"\d+ goals in \d+|on fire|unstoppable|player of the month)\b", re.I), 0.7),
    ("injury return", re.compile(r"\b(returns? from injury|back in training|back from injury|fit again|nears? return|"
                                 r"available again|returns? to (the )?squad)\b", re.I), 0.7),
]


def classify(headline, summary="", name=None):
    """Headline only (summaries mix several stories); with name, the player's surname must be in the headline."""
    text = headline or ""
    if name:
        sur = str(name).split()[-1].lower()
        import unicodedata
        fold = lambda x: unicodedata.normalize("NFKD", x).encode("ascii", "ignore").decode().lower()
        if fold(sur) not in fold(text):
            return None
    if (headline or "").strip().endswith("?") or RUMOUR.search(headline or "") or "transfer rumors" in (headline or "").lower():
        return None
    for trig, rx, s in NEG:
        if rx.search(text):
            return {"polarity": -1, "trigger": trig, "strength": s}
    for trig, rx, s in POS:
        if rx.search(text):
            return {"polarity": 1, "trigger": trig, "strength": s}
    return None


def confirm(flag, minutes_recent=None, minutes_baseline=None, injured=False):
    """-> 'confirmed' | 'unconfirmed'. Minutes are per-match averages (recent 2-3 vs baseline)."""
    if minutes_recent is None or not minutes_baseline:
        return "unconfirmed"
    ratio = minutes_recent / max(1.0, minutes_baseline)
    if flag["polarity"] < 0 and ratio <= 0.6 and not injured:
        return "confirmed"
    if flag["polarity"] > 0 and (ratio >= 0.9 or flag["trigger"] == "hot streak"):
        return "confirmed"
    return "unconfirmed"


def _age_days(iso, today):
    try:
        d = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return 99.0
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return (today - d).total_seconds() / 86400.0


def effect(flags, today=None):
    """flags: [{polarity, strength, status, date}] -> (multiplier, active flags)."""
    today = today or datetime.now(timezone.utc)
    tot, act = 0.0, []
    for f in flags or []:
        age = _age_days(f.get("confirmed_at") or f.get("date"), today)
        if age < 0 or age > LIFE_DAYS:
            continue
        w = 1.0 if f.get("status") == "confirmed" else 0.5
        v = f["polarity"] * MAX_ONE * f.get("strength", 1.0) * w * (1 - age / LIFE_DAYS)
        tot += v
        act.append(dict(f, live=round(v, 4)))
    tot = max(-MAX_TOTAL, min(MAX_TOTAL, tot))
    return 1.0 + tot, act


def log_flag(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def note(name, flag):
    short = str(name).split()[-1] if name else "?"
    return {"benched": f"{short} dropped/benched", "coach spat": f"{short} at odds with the coach",
            "transfer request": f"{short} unsettled (transfer/contract)", "discipline": f"{short} disciplined by club",
            "new contract": f"{short} new contract", "hot streak": f"{short} on a hot streak",
            "injury return": f"{short} back from injury"}.get(flag["trigger"], f"{short} {flag['trigger']}")
