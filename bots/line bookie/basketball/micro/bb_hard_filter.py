r"""bb_hard_filter.py - basketball HARD FILTER (2026-10-30). Runs FIRST: narrative.floor_reason() calls verdict()
inside jgame.load_playbook, before blend, sliders, sim or coaches see a player.

  removed      actually OUT or SUSPENDED (structured status or explicit status/detail text). Never inferred from a comment.
  never        day-to-day / questionable / probable are NOT removed. They stay in the sim (injury_risk prices p_play).
  bet_tag()    betting-dna nba_skip_dtd_inj for packets: day-to-day stays eligible; skip only after a LONG injury or when
               the injury is UNKNOWN; otherwise the injury type shades (body-part table / sliders). Doubtful leans pass.
Config: config\bb_coach.json hard_filter. Never raises."""
import json
from pathlib import Path

CFG = Path(__file__).resolve().parents[2] / "config" / "bb_coach.json"
SUSP = ("suspended", "suspension", "suspend")
OUT_TXT = ("ruled out", "out for season", "out for the season", "out indefinitely", "season-ending", "will not play",
           "won't play", "not with team", "inactive")
DTD = ("day-to-day", "day to day", "questionable", "probable", "game-time", "game time", "doubtful")
LONG = ("acl", "achilles", "fracture", "surgery", "torn", "rupture", "indefinitely", "season", "stress reaction")
SHADE = {"hamstring": "shade boards + minutes", "knee": "shade boards + minutes", "ankle": "shade minutes",
         "calf": "shade minutes", "groin": "shade minutes", "hip": "shade minutes", "back": "shade minutes",
         "foot": "shade minutes", "toe": "shade minutes", "shoulder": "shade shooting", "finger": "shade shooting",
         "hand": "shade shooting", "wrist": "shade shooting", "thumb": "shade shooting", "elbow": "shade shooting",
         "illness": "shade minutes", "concussion": "lean pass", "rest": "eligible", "load": "eligible",
         "personal": "eligible", "leg": "shade boards + minutes", "torso": "shade minutes", "tendinitis": "shade minutes",
         "soreness": "shade minutes", "sprain": "shade minutes", "strain": "shade minutes", "contusion": "shade minutes"}


def _cfg():
    try:
        return json.loads(CFG.read_text(encoding="utf-8-sig")).get("hard_filter") or {}
    except (OSError, ValueError):
        return {}


def _fields(pl):
    det = pl.get("injury_detail") if isinstance(pl.get("injury_detail"), dict) else {}
    st = str(pl.get("injury_status") or "").strip().lower()
    hard = " ".join(str(det.get(k) or "") for k in ("status", "type", "detail")).lower()
    return st, det, hard


def verdict(pl):
    """'suspended' | 'out' | None. Text cases only; structured out/rest/scratch stay with narrative.floor_reason."""
    try:
        c = _cfg()
        if c.get("enabled") is False or not isinstance(pl, dict):
            return None
        st, det, hard = _fields(pl)
        rm = set(c.get("remove") or ["out", "suspended"])
        txt = st + " " + hard
        if "suspended" in rm and any(w in txt for w in SUSP):
            return "suspended"
        if any(w in st for w in DTD):                       # day-to-day is NOT a skip, whatever the comment says
            return None
        if "out" in rm and any(w in txt for w in OUT_TXT):
            return "out"
    except Exception:                                       # noqa: BLE001
        return None
    return None


def bet_tag(pl):
    """Betting-side read for one player (packet only; never changes the sim)."""
    st, det, hard = _fields(pl)
    v = verdict(pl)
    if v or st in ("out", "rest", "scratch", "inactive"):
        return {"tag": "removed", "why": v or st}
    if not st or st == "active":
        return {"tag": "eligible", "why": "active"}
    import re as _re
    com = str(det.get("comment") or "").lower()
    body = " ".join(str(det.get(k) or "") for k in ("type", "detail", "location", "side")).lower() + " " + \
        " ".join(_re.findall(r"\(([a-z ]+)\)", com))         # "Santos (knee) is listed as doubtful" -> knee
    if pl.get("roster_absence") or any(w in body for w in LONG):
        return {"tag": "skip", "why": "coming off a long injury (return-from-injury fade)"}
    part = next((k for k in SHADE if k in body), None)
    if not part:
        return {"tag": "skip", "why": "injury unknown / undisclosed"}
    if "doubtful" in st or "doubtful" in hard or "doubtful" in com:
        return {"tag": "lean_pass", "why": f"doubtful ({part}) - may not play"}
    s = SHADE[part]
    return {"tag": "eligible" if s == "eligible" else "shade", "why": f"{st} ({part}): {s}"}


def packet_block(pkg):
    """Add-only packet block: who the hard filter removed and the bet tag of every listed player."""
    out = {"rule": "out/suspended removed before anything else; day-to-day stays (injury type decides, betting-dna)",
           "removed": {}, "bet_tags": {}}
    for side in ("home", "away"):
        out["removed"][side] = [{"name": s.get("name"), "reason": s.get("reason")}
                                for s in ((pkg.get("injuries_out") or {}).get(side) or []) if isinstance(s, dict)]
        tags = []
        team = pkg.get(side) if isinstance(pkg.get(side), str) else None
        for nm in ((pkg.get("day_to_day_still_playing") or {}).get(side) or []):
            pj = {}
            if team:
                try:
                    import re, unicodedata
                    s = unicodedata.normalize("NFKD", nm).encode("ascii", "ignore").decode().lower()
                    s = re.sub(r"[^a-z0-9]+", "_", s).strip("_")
                    pj = json.loads((Path(__file__).resolve().parent.parent / "data" / "teams" / team / "players" / f"{s}.json").read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    pj = {}
            tags.append({"name": nm, **bet_tag(pj or {"injury_status": "day-to-day"})})
        out["bet_tags"][side] = tags
    return out
