"""Per-game narrative packet for the possession sim.

Sources, in this order, and only these:
  1. injury_status / injury_detail already on the player file
  2. status_news already on team.json
  3. roster_move already on the player file
  4. a static rivalry table in this file, plus series_context.history if a
     saved narratives/<pair>_<season>.json already says so

Personal events are filled only when a real field exists on the player file
(birthday, family, and the names in PERSONAL_FIELDS). Age is not a birthday.
Nothing here calls an LLM or writes a headline that was not already on disk.

Intensity
  INTENSITY_LO..INTENSITY_HI (0.98..1.02) multiplies each side's eff_mult
  inside jgame.simulate_game AND court.Court (the featured game), then that
  product is clamped again to the existing coach eff_mult bound (0.94..1.06).
  Default 1.0 when the packet has no stated goal and no live absence headline.

Opening-night / context rules (2026-10-17, the owner approved the 7-item audit)
  1. Home opener (home team's first regular-season home game): +HOME_OPENER_PTS
     on the home edge (margin only, total-neutral). Evidence: home openers win
     ~63% vs ~60% normally. Off on a neutral court.
  2. Ring night, season opener, national TV: CONTEXT ONLY, no stat effect
     (ring night is confounded by team quality; opener totals are mixed; the
     national-TV margin study is a single paper).
  3. Rivalry: total-neutral. Named for context; no eff change on either side
     (the old +0.015 both sides added ~3 points to the total and nothing else).
  4. Absence headlines expire ABSENCE_EXPIRE_DAYS after publication.
  5. Returners: after 30+ days out (game logs vs his team's games) or a
     minutes-restriction headline, minutes cap 26 for his games 1-3 back and
     30 for games 4-6 (lineup_rest.prepare_minutes applies it as min_cap).
  6. context_brief(): the ~15-token CONTEXT line for the compact coach brief.
  Static facts (defending champion, national TV games) live in
  data/narratives/_context_<season>.json, not in code.
  Out / day-to-day / rest are NOT intensity. jgame drops Out, rest, and
  scratch from the current-roster floor so an injury is not also a story penalty.
  Back-to-backs move minutes (or a labeled team haircut), not this multiplier.

Pre-tip
  There is no unattended hour-before process. --pre-tip runs the light status
  pass for the two teams twice (the hour-before slot, then the immediate
  check) and returns. Nothing is left running.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import jengine as sim
import teamabbr as TA

ET = ZoneInfo("America/New_York")

# Applied to each side's eff_mult. Empty / thin packet stays 1.0.
INTENSITY_LO = 0.98
INTENSITY_HI = 1.02
RIVALRY_DELTA = 0.015
GOAL_DELTA = 0.010
# status_kind "absence" that is not an injury (a real on-disk note such as a
# holdout). Not used for Out / day-to-day players.
ABSENCE_DELTA = -0.010
ABSENCE_EXPIRE_DAYS = 10
# Home opener edge (home points, split +/- across both teams like HOME_COURT_PTS).
HOME_OPENER_PTS = 0.8
# Returner minutes caps: (games back through N, cap). Day threshold for "out".
RETURNER_DAYS_OUT = 30
RETURNER_CAPS = ((3, 26.0), (6, 30.0))
RESTRICTION_LOOKBACK_DAYS = 21
# 2026-10-20 gap 2: also read the player's own ESPN injury comment, take an explicit number
# ("limited to 20 minutes", "18-22 minutes") as the cap, and skip "no restrictions" lines.
_NO_RESTRICT_RE = re.compile(r"\b(no (?:minutes )?restrictions?|without (?:a |any )?(?:minutes )?restrictions?|"
                             r"restrictions? (?:lifted|removed)|cleared (?:to play|for full))\b", re.I)
_CAP_NUM_RE = re.compile(r"\b(\d{1,2})\s*(?:-|to)?\s*(?:\d{1,2}\s*)?minutes?\b", re.I)


def restriction_cap_from_text(txt: str):
    """None if no restriction; else int cap (explicit 8..40, else 0 = use the ramp default)."""
    t = str(txt or "")
    if not _RESTRICT_RE.search(t) or _NO_RESTRICT_RE.search(t):
        return None
    m = _CAP_NUM_RE.search(t)
    if m and 8 <= int(m.group(1)) <= 40:
        return int(m.group(1))
    return 0

_RESTRICT_RE = re.compile(
    r"\b(minutes? (?:restriction|limit|cap)|restricted minutes|limited minutes|"
    r"on a (?:minutes )?(?:restriction|limit)|ramp(?:ing)? up)\b", re.I)

# Tip clock when the stored schedule has no game for this matchup on this date.
# 7:00pm America/New_York. Not a claim that the game is at 7.
DEFAULT_TIP_ET = "19:00"

GOAL_FIELDS = ("stated_goal", "team_goal", "season_goal", "goal")
PERSONAL_FIELDS = (
    "birthday", "birth_date", "birthdate", "dob", "date_of_birth",
    "family", "family_event", "personal_event",
)

# Well-known NBA rivalries. This is a named table, not a scrape and not a rumor.
# Spurs-Knicks is also stated in narratives/spurs_knicks_2026.json ("history").
RIVALRIES = {
    frozenset({"celtics", "lakers"}): "Celtics-Lakers",
    frozenset({"celtics", "sixers"}): "Celtics-76ers",
    frozenset({"knicks", "heat"}): "Knicks-Heat",
    frozenset({"knicks", "nets"}): "Knicks-Nets",
    frozenset({"knicks", "pacers"}): "Knicks-Pacers",
    frozenset({"bulls", "pistons"}): "Bulls-Pistons",
    frozenset({"lakers", "clippers"}): "Lakers-Clippers",
    frozenset({"warriors", "cavaliers"}): "Warriors-Cavaliers",
    frozenset({"spurs", "knicks"}): "Spurs-Knicks",
}

_SIT = {"out", "rest", "rested", "resting", "scratched", "scratch", "inactive"}
_DTD = {"day-to-day", "day to day", "questionable", "doubtful"}


def _clamp(v, lo=INTENSITY_LO, hi=INTENSITY_HI, default=1.0):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


def clamp_intensity_pair(intensity):
    """Return (home, away), each inside INTENSITY_LO..INTENSITY_HI. None -> 1, 1."""
    if intensity is None:
        return 1.0, 1.0
    if isinstance(intensity, (int, float)):
        v = _clamp(intensity)
        return v, v
    if isinstance(intensity, dict):
        ih = intensity.get("intensity_home", intensity.get("intensity_mult", 1.0))
        ia = intensity.get("intensity_away", intensity.get("intensity_mult", 1.0))
        return _clamp(ih), _clamp(ia)
    return 1.0, 1.0


def floor_reason(player: dict):
    """Why this player is off the floor, or None if he plays.

    Out, rest, and scratch come off. Day-to-day stays unless the structured
    status/type on the player file is itself out (or rest/scratch). A comment
    about an old summer-league game is not a scratch. Nothing is inferred.
    """
    if not isinstance(player, dict):
        return None
    try:                                    # 2026-10-30 HARD FILTER first: actually out / suspended (bb_hard_filter.py)
        import bb_hard_filter as _HF
        _hv = _HF.verdict(player)
        if _hv:
            return _hv
    except Exception:                       # noqa: BLE001
        pass
    status = str(player.get("injury_status") or "").strip().lower()
    det = player.get("injury_detail") if isinstance(player.get("injury_detail"), dict) else {}
    dstatus = str(det.get("status") or "").strip().lower()
    dtype = str(det.get("type") or "").strip().lower()
    ddetail = str(det.get("detail") or "").strip().lower()

    def _label(token):
        if token in {"rest", "rested", "resting"}:
            return "rest"
        if token in {"scratched", "scratch"}:
            return "scratch"
        return "out"

    if status in _SIT:
        return _label(status)
    if dstatus in _SIT:
        return _label(dstatus)
    # day-to-day stays, even if a comment says he sat a summer-league game
    if status in _DTD or dstatus in _DTD or dtype in {"day-to-day", "day to day"}:
        if dstatus in _SIT or dtype in _SIT:
            return _label(dstatus or dtype)
        return None
    if dtype in _SIT:
        return _label(dtype)
    if ddetail in _SIT:
        return _label(ddetail)
    return None


def _team(folder: str) -> dict:
    data = sim._load_json(sim.team_dir(folder) / "team.json", default={})
    return data if isinstance(data, dict) else {}


def _narrative_dir() -> Path:
    return Path(sim.KALSHI_DIR) / "narratives"


def _on_or_before(published, game_date: str) -> bool:
    if not published or not game_date:
        return True
    day = str(published)[:10]
    return bool(re.match(r"\d{4}-\d{2}-\d{2}", day)) and day <= game_date


def _saved_history(home: str, away: str):
    """series_context.history from an existing narratives file, if this pair has one."""
    nd = _narrative_dir()
    if not nd.is_dir():
        return None
    for path in nd.glob("*.json"):
        if path.name.startswith("_"):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        ctx = data.get("series_context") if isinstance(data, dict) else None
        if not isinstance(ctx, dict):
            continue
        matchup = str(ctx.get("matchup") or data.get("series") or "").lower()
        if home in matchup and away in matchup and ctx.get("history"):
            return {
                "name": str(ctx.get("history")),
                "source": f"narratives/{path.name} series_context.history",
                "confidence": "reported",
            }
    return None


def _rivalry(home: str, away: str):
    saved = _saved_history(home, away)
    if saved:
        return saved
    name = RIVALRIES.get(frozenset({home, away}))
    if not name:
        return None
    return {
        "name": name,
        "source": "narrative.RIVALRIES static table",
        "confidence": "table",
    }


def _goal(team: dict):
    for key in GOAL_FIELDS:
        val = team.get(key)
        if isinstance(val, str) and val.strip():
            return {"field": key, "text": val.strip()}
    return None


def _personal_events(folder: str):
    """Only real personal-event fields. Age does not count. Missing field -> skip."""
    found = []
    pdir = sim.team_dir(folder) / "players"
    if not pdir.is_dir():
        return found
    for pf in sorted(pdir.glob("*.json")):
        try:
            p = json.loads(pf.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(p, dict):
            continue
        if p.get("on_current_roster") is False:
            continue
        for key in PERSONAL_FIELDS:
            val = p.get(key)
            if val not in (None, "", [], {}):
                found.append({
                    "player": p.get("name"),
                    "field": key,
                    "value": val,
                    "source": f"players/{pf.name}",
                })
    return found


def _players_status(folder: str, game_date: str):
    """Injury rows already on disk. They do not move intensity."""
    rows = []
    pdir = sim.team_dir(folder) / "players"
    if not pdir.is_dir():
        return rows
    for pf in sorted(pdir.glob("*.json")):
        try:
            p = json.loads(pf.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(p, dict) or p.get("on_current_roster") is False:
            continue
        status = p.get("injury_status")
        if not status or str(status).lower() == "active":
            continue
        det = p.get("injury_detail") if isinstance(p.get("injury_detail"), dict) else {}
        as_of = det.get("as_of")
        if as_of and not _on_or_before(as_of, game_date):
            continue
        rows.append({
            "player": p.get("name"),
            "injury_status": status,
            "detail": det.get("detail"),
            "as_of": as_of,
            "source": "player file injury_status",
            "intensity_delta": 0,
            "note": "availability only; not an intensity penalty",
        })
    return rows


def _roster_moves(folder: str, game_date: str):
    moves = []
    pdir = sim.team_dir(folder) / "players"
    if not pdir.is_dir():
        return moves
    for pf in sorted(pdir.glob("*.json")):
        try:
            p = json.loads(pf.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(p, dict):
            continue
        mv = p.get("roster_move")
        if not isinstance(mv, dict):
            continue
        if mv.get("as_of") and not _on_or_before(mv.get("as_of"), game_date):
            continue
        if folder not in (mv.get("from_team"), mv.get("to_team")):
            continue
        moves.append({
            "player": p.get("name"),
            "from_team": mv.get("from_team"),
            "to_team": mv.get("to_team"),
            "as_of": mv.get("as_of"),
            "source": mv.get("source") or "player file roster_move",
            "intensity_delta": 0,
        })
    return moves


def _status_items(team: dict, game_date: str):
    items = []
    for art in team.get("status_news") or []:
        if not isinstance(art, dict):
            continue
        if not _on_or_before(art.get("published"), game_date):
            continue
        items.append({
            "headline": art.get("headline") or art.get("description"),
            "published": art.get("published"),
            "status_kind": art.get("status_kind"),
            "source": art.get("source"),
            "url": art.get("url"),
        })
    return items


def _expired(item: dict, game_date: str) -> bool:
    """Absence headline older than ABSENCE_EXPIRE_DAYS before game_date (Duren case)."""
    pub = str(item.get("published") or "")[:10]
    if not pub or not game_date:
        return False
    try:
        age = (datetime.fromisoformat(game_date[:10]) - datetime.fromisoformat(pub)).days
    except ValueError:
        return False
    return age > ABSENCE_EXPIRE_DAYS


def _delta_for_item(item: dict) -> float:
    if item.get("expired"):
        return 0.0
    kind = (item.get("status_kind") or "").lower()
    if kind in {"injury", "roster", "trade", ""}:
        return 0.0
    if kind == "absence":
        return ABSENCE_DELTA
    return 0.0


def _news_card(home, away, game_date):
    """2026-10-30 news_intake card (verified items only; unverified count). Context only: no intensity change."""
    try:
        import news_intake as NI
        return NI.coach_block(home, away, game_date) or NI.coach_block(home, away)
    except Exception as e:                       # noqa: BLE001
        return {"error": type(e).__name__}


def build_packet(home: str, away: str, game_date: str) -> dict:
    """One matchup. Does not write narratives/ and does not invent claims."""
    home_t = _team(home)
    away_t = _team(away)
    home_news = _status_items(home_t, game_date)
    away_news = _status_items(away_t, game_date)
    for it in home_news + away_news:
        if (it.get("status_kind") or "").lower() == "absence" and _expired(it, game_date):
            it["expired"] = True
    home_inj = _players_status(home, game_date)
    away_inj = _players_status(away, game_date)
    home_moves = _roster_moves(home, game_date)
    away_moves = _roster_moves(away, game_date)
    home_goal = _goal(home_t)
    away_goal = _goal(away_t)
    home_personal = _personal_events(home)
    away_personal = _personal_events(away)
    rivalry = _rivalry(home, away)

    ih = 1.0
    ia = 1.0
    reasons = []
    if rivalry:
        # total-neutral (item 3): context only, no eff change on either side
        reasons.append(f"rivalry {rivalry['name']} ({rivalry['source']}): context, total-neutral")
    if home_goal:
        ih += GOAL_DELTA
        reasons.append(f"{home} stated goal field {home_goal['field']} {GOAL_DELTA:+.3f}")
    if away_goal:
        ia += GOAL_DELTA
        reasons.append(f"{away} stated goal field {away_goal['field']} {GOAL_DELTA:+.3f}")
    for side, items in ((home, home_news), (away, away_news)):
        deltas = [_delta_for_item(it) for it in items]
        # one absence step per side, not per headline
        if any(d < 0 for d in deltas):
            if side == home:
                ih += ABSENCE_DELTA
            else:
                ia += ABSENCE_DELTA
            reasons.append(f"{side} status_kind absence {ABSENCE_DELTA:+.3f}")
    ih = _clamp(ih)
    ia = _clamp(ia)
    flags = schedule_flags(home, away, game_date)
    ctx_file = _context_file(game_date)
    champ = ctx_file.get("defending_champion")
    tv = (ctx_file.get("national_tv") or {}).get(f"{game_date}|{away}@{home}")
    home_opener = bool(flags.get("home_opener"))
    home_bonus = HOME_OPENER_PTS if home_opener else 0.0
    if home_opener:
        reasons.append(f"{home} home opener {HOME_OPENER_PTS:+.1f} home pts (margin only)")
    ring_night = bool(home_opener and champ and champ == home)
    returners = {"home": returners_for(home, game_date, home_news),
                 "away": returners_for(away, game_date, away_news)}
    moved = abs(ih - 1.0) > 1e-9 or abs(ia - 1.0) > 1e-9 or home_bonus > 0
    thin = not moved and not rivalry

    def _brief(news):
        if not news:
            return "none"
        kinds = sorted({(n.get("status_kind") or "?") for n in news})
        return f"{len(news)} ({', '.join(kinds)})"

    if thin:
        summary = (
            f"Thin. No static-list rivalry, no stated-goal field, no personal-event field. "
            f"status_news {home} {_brief(home_news)}; {away} {_brief(away_news)}. "
            f"Injury tags are not an intensity change."
        )
    else:
        summary = "; ".join(reasons) if reasons else "status context"

    sources = []
    if rivalry:
        sources.append({"claim": "rivalry", "source": rivalry["source"], "confidence": rivalry["confidence"]})
    for label, news in ((home, home_news), (away, away_news)):
        for n in news:
            sources.append({
                "claim": n.get("headline"),
                "team": label,
                "date": n.get("published"),
                "source": n.get("source"),
                "confidence": "reported",
            })

    return {
        "matchup": {"home": home, "away": away, "date": game_date},
        "summary": summary,
        "venue": None,
        "crowd": None,
        "in_the_building": [],
        "storyline": rivalry["name"] if rivalry else None,
        "injury_news": {"home": home_inj, "away": away_inj},
        "status_news": {"home": home_news, "away": away_news},
        "roster_moves": {"home": home_moves, "away": away_moves},
        "stated_team_goal": {"home": home_goal, "away": away_goal},
        "personal_events": {"home": home_personal, "away": away_personal},
        "rivalry": rivalry,
        "sources": sources,
        "thin": thin,
        "intensity_home": ih,
        "intensity_away": ia,
        "intensity_mult": ih if abs(ih - ia) < 1e-9 else None,
        "intensity_bound": [INTENSITY_LO, INTENSITY_HI],
        "intensity_applied_to": "eff_mult on each side (simulate_game and court.Court), then re-clamped to coach eff_mult 0.94-1.06",
        "intensity_reasons": reasons,
        "home_pts_bonus": home_bonus,
        "context": {
            "home_opener": home_opener,
            "home_pts_bonus": home_bonus,
            "season_opener": {"home": bool(flags.get("home_first")), "away": bool(flags.get("away_first"))},
            "game_no": {"home": flags.get("home_game_no"), "away": flags.get("away_game_no")},
            "ring_night": ring_night,
            "defending_champion": champ,
            "national_tv": tv,
            "rivalry": rivalry["name"] if rivalry else None,
            "returners": returners,
            "expired_absence_headlines": sum(1 for it in home_news + away_news if it.get("expired")),
            "effects": {"home_opener": f"{home_bonus:+.1f} home pts" if home_bonus else None,
                        "ring_night": "context only", "season_opener": "context only",
                        "national_tv": "context only", "rivalry": "context only (total-neutral)"},
            "source": ctx_file.get("_path"),
        },
        "news_card": _news_card(home, away, game_date),
        "refused": [
            "no invented headlines, feuds, birthdays, or family events",
            "age is not treated as a birthday",
            "out and day-to-day are not an intensity penalty",
            "rest and back-to-backs change minutes, not intensity",
        ],
    }


def home_pts_bonus(intensity, neutral=False) -> float:
    """Home-opener points from a narrative packet. 0 on a neutral court or with no packet."""
    if neutral or not isinstance(intensity, dict):
        return 0.0
    try:
        return max(0.0, min(2.0, float(intensity.get("home_pts_bonus") or 0.0)))
    except (TypeError, ValueError):
        return 0.0


def _season_label(game_date: str) -> str:
    try:
        d = datetime.fromisoformat(str(game_date)[:10])
    except ValueError:
        d = datetime.now(ET)
    y = d.year if d.month >= 8 else d.year - 1
    return f"{y}-{(y + 1) % 100:02d}"


_CTX_CACHE = {}


def _context_file(game_date: str) -> dict:
    """data/narratives/_context_<season>.json: defending_champion, national_tv {date|away@home: net}."""
    season = _season_label(game_date)
    if season in _CTX_CACHE:
        return _CTX_CACHE[season]
    path = _narrative_dir() / f"_context_{season}.json"
    data = {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
        data["_path"] = f"narratives/{path.name}"
    except (OSError, json.JSONDecodeError):
        data = {}
    _CTX_CACHE[season] = data
    return data


def _regular(folder: str):
    """[(et_date, entry)] regular-season games from team.json, by date."""
    out = []
    for g in _team(folder).get("schedule") or []:
        if not isinstance(g, dict) or not g.get("date"):
            continue
        if "regular" not in str(g.get("season_type") or "").lower():
            continue
        tip = _parse_tip(g.get("date"))
        if tip is not None:
            out.append((tip.date().isoformat(), g))
    out.sort(key=lambda t: t[0])
    return out


def schedule_flags(home: str, away: str, game_date: str) -> dict:
    """home_opener / first game / game number for each side, from the stored schedule."""
    out = {}
    if not game_date:
        return out
    for side, folder, want in (("home", home, "home"), ("away", away, "away")):
        reg = _regular(folder)
        days = [d for d, _ in reg]
        if game_date in days:
            out[f"{side}_game_no"] = days.index(game_date) + 1
            out[f"{side}_first"] = days.index(game_date) == 0
        if side == "home":
            homes = [d for d, g in reg if str(g.get("home_away") or "").lower() == "home"]
            out["home_opener"] = bool(homes) and homes[0] == game_date
    return out


_RET_CACHE = {}


def _team_game_dates(folder: str):
    """Dates this franchise played, from every player file's logs (departed files kept)."""
    abbr = str(_team(folder).get("abbrev") or "").upper()
    dates = set()
    pdir = sim.team_dir(folder) / "players"
    files = []
    if pdir.is_dir():
        for pf in sorted(pdir.glob("*.json")):
            try:
                p = json.loads(pf.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(p, dict):
                files.append(p)
                for g in p.get("game_logs") or []:
                    if isinstance(g, dict) and g.get("date") and abbr and TA.same(str(g.get("team") or ""), abbr):
                        dates.add(str(g["date"])[:10])
    return abbr, sorted(dates), files


def _cap_for(game_no: int):
    for upto, cap in RETURNER_CAPS:
        if game_no <= upto:
            return cap
    return None


def returners_for(folder: str, game_date: str, news=None):
    """[{player, reason, game_back, cap}] for item 5. Cached per (folder, date): Court builds
    hundreds of games per coached run and must not re-read every player file each time."""
    if not game_date:
        return []
    key = (folder, game_date)
    if key in _RET_CACHE:
        return _RET_CACHE[key]
    out = []
    try:
        abbr, tdates, files = _team_game_dates(folder)
        news = news if news is not None else _status_items(_team(folder), game_date)
        for p in files:
            if p.get("on_current_roster") is False or floor_reason(p):
                continue
            nm = p.get("name")
            if not nm:
                continue
            own = sorted({str(g["date"])[:10] for g in p.get("game_logs") or []
                          if isinstance(g, dict) and g.get("date") and str(g["date"])[:10] < game_date})
            row = None
            # (a) restriction headline naming him, recent
            for it in news or []:
                h = str(it.get("headline") or "")
                if nm.lower() in h.lower() and _RESTRICT_RE.search(h) and not _NO_RESTRICT_RE.search(h):
                    pub = str(it.get("published") or "")[:10]
                    if pub and (datetime.fromisoformat(game_date) - datetime.fromisoformat(pub)).days <= RESTRICTION_LOOKBACK_DAYS:
                        back = sum(1 for d in own if d >= pub) + 1
                        row = {"player": nm, "reason": f"restriction headline {pub}", "game_back": back}
                        n = restriction_cap_from_text(h)
                        if n:
                            row["explicit_cap"] = n
                        break
            # (a2) his own ESPN injury comment (status job) mentions a minutes limit
            if row is None:
                inj = p.get("injury_detail") or {}
                n = restriction_cap_from_text(inj.get("comment"))
                pub = str(inj.get("as_of") or "")[:10]
                if n is not None and pub and str(inj.get("status") or "").lower() != "out" and \
                        (datetime.fromisoformat(game_date) - datetime.fromisoformat(pub)).days <= RESTRICTION_LOOKBACK_DAYS:
                    back = sum(1 for d in own if d >= pub) + 1
                    row = {"player": nm, "reason": f"injury note {pub}", "game_back": back}
                    if n:
                        row["explicit_cap"] = n
            # (b) 30+ days of his team's games missed, then back (or coming back tonight)
            if row is None and own:
                by_team = {}
                for g in p.get("game_logs") or []:
                    if isinstance(g, dict) and g.get("date"):
                        by_team[str(g["date"])[:10]] = str(g.get("team") or "")
                season0 = f"{_season_label(game_date)[:4]}-08-01"
                for i in range(len(own) - 1, max(-1, len(own) - 8), -1):
                    nxt = own[i + 1] if i + 1 < len(own) else game_date
                    if nxt < season0:
                        break   # he came back LAST season and finished it: the offseason resets the ramp
                    t_ab = by_team.get(own[i]) or abbr
                    if TA.same(t_ab, abbr):
                        team_days = [d for d in tdates if own[i] < d < nxt]
                    else:
                        team_days = []           # traded since: no clean team calendar, skip
                    if team_days:
                        span = (datetime.fromisoformat(team_days[-1]) - datetime.fromisoformat(own[i])).days
                        if span >= RETURNER_DAYS_OUT:
                            back = len(own) - 1 - i + 1
                            row = {"player": nm, "reason": f"out {span}d after {own[i]}", "game_back": back}
                            break
            if row:
                cap = _cap_for(row["game_back"])
                if row.get("explicit_cap"):
                    cap = float(row["explicit_cap"]) if cap is None else min(float(cap), float(row["explicit_cap"]))
                if cap:
                    row["cap"] = cap
                    out.append(row)
    except Exception:                                # noqa: BLE001 - context never kills a sim
        out = []
    _RET_CACHE[key] = out
    return out


def returner_caps(folder: str, game_date: str) -> dict:
    """{player name: minutes cap} for lineup_rest.prepare_minutes."""
    return {r["player"]: r["cap"] for r in returners_for(folder, game_date) if r.get("cap")}


def context_brief(pkt: dict, home_abbr: str = "", away_abbr: str = "") -> str:
    """~15-token CONTEXT line for the compact coach brief. '' when nothing to say."""
    c = (pkt or {}).get("context") or {}
    bits = []
    if c.get("home_opener"):
        bits.append(f"{home_abbr or 'home'} home opener (+{c.get('home_pts_bonus') or HOME_OPENER_PTS:.1f})")
    elif (c.get("season_opener") or {}).get("home") or (c.get("season_opener") or {}).get("away"):
        bits.append("season opener")
    if c.get("ring_night"):
        bits.append("ring night")
    if c.get("national_tv"):
        bits.append(f"natl TV {str(c['national_tv']).split('/')[0]}")
    if c.get("rivalry"):
        bits.append("rivalry")
    caps = [f"{str(r['player']).split()[-1]} {int(r['cap'])}" for side in ("home", "away")
            for r in (c.get("returners") or {}).get(side) or [] if r.get("cap")]
    if caps:
        bits.append("min cap " + ", ".join(caps[:3]))
    return ("CONTEXT " + "; ".join(bits)) if bits else ""


def format_line(pkt: dict) -> str:
    ih = pkt.get("intensity_home", 1.0)
    ia = pkt.get("intensity_away", 1.0)
    if abs(ih - ia) < 1e-9:
        mult = f"{ih:.3f}"
    else:
        mult = f"home {ih:.3f} away {ia:.3f}"
    tag = "thin" if pkt.get("thin") else "story"
    return (
        f"  {tag}: {pkt.get('summary')} | intensity {mult} "
        f"(bound {INTENSITY_LO:.2f}-{INTENSITY_HI:.2f}, x eff_mult)"
    )


def _parse_tip(iso_text: str):
    if not iso_text:
        return None
    try:
        dt = datetime.fromisoformat(str(iso_text).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(ET)


def tip_plan(home: str, away: str, game_date: str) -> dict:
    """Tip from the stored schedule if this matchup is on game_date, else 19:00 ET.

    The schedule date field is an ISO timestamp (date and tip). No clock is armed.
    """
    away_abbrev = str((_team(away).get("abbrev") or "")).upper()
    away_name = str(_team(away).get("display_name") or away).lower()
    matched = None
    for g in _team(home).get("schedule") or []:
        if not isinstance(g, dict) or not g.get("date"):
            continue
        opp = str(g.get("opponent") or "").upper()
        opp_name = str(g.get("opponent_name") or "").lower()
        if away_abbrev and TA.same(opp, away_abbrev):
            ok = True
        elif away_name and away_name in opp_name:
            ok = True
        else:
            continue
        tip = _parse_tip(g.get("date"))
        if tip is None:
            continue
        if game_date and tip.date().isoformat() != game_date and str(g.get("date"))[:10] != game_date:
            continue
        matched = (tip, g)
        break
    if matched:
        tip, g = matched
        source = f"team.json schedule event {g.get('event_id')} date {g.get('date')}"
    else:
        try:
            day = datetime.fromisoformat(game_date).date()
        except ValueError:
            day = datetime.now(ET).date()
        hh, mm = DEFAULT_TIP_ET.split(":")
        tip = datetime(day.year, day.month, day.day, int(hh), int(mm), tzinfo=ET)
        source = (
            f"default {DEFAULT_TIP_ET} America/New_York; "
            f"no stored schedule game for {away} at {home} on {game_date}"
        )
    hour_before = tip - timedelta(hours=1)
    return {
        "tip_et": tip.strftime("%Y-%m-%d %H:%M ET"),
        "hour_before_et": hour_before.strftime("%Y-%m-%d %H:%M ET"),
        "source": source,
        "unattended": False,
    }


def run_pre_tip_checks(home: str, away: str, game_date: str) -> dict:
    """Two light status passes for these two teams, then return.

    No daemon. The hour-before slot is not waited on. Both checks run now,
    back to back, because nothing is left running to fire at tip-minus-one.
    """
    import asyncio
    import team_tracker

    plan = tip_plan(home, away, game_date)
    print(
        f"  pre-tip: on demand only. No unattended hour-before run. "
        f"tip {plan['tip_et']} ({plan['source']}). "
        f"hour-before would be {plan['hour_before_et']}; both checks run now."
    )

    async def _both():
        notes = []
        for label in ("hour-before", "immediate"):
            print(f"  pre-tip check ({label}): light status for {home} and {away} only")
            h = await team_tracker.run_status_once(home)
            a = await team_tracker.run_status_once(away)
            notes.append({"check": label, "home": h, "away": a})
        return notes

    notes = asyncio.run(_both())
    print("  pre-tip: both checks finished. No process left running.")
    return {"plan": plan, "checks": notes}
