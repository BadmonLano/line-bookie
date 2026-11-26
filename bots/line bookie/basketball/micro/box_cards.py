"""box_cards.py - Line Bookie's one built-in box-score card pipeline (2026-11-12).

The agent submits a box (sim game, coach game, or live proposal) and this module
runs one fixed pipeline: a standardized PNG, always the same layout, saved
under logs\\cards\\<YYYYMMDD>\\<AWAY>_at_<HOME>\\ and logged in logs\\cards.jsonl.

  python line_bookie.py card submit <json>
  python line_bookie.py card drain     # comms\\cards\\inbox\\*.json (same payload)

Kinds:
  raw_sim        1000-sim average box
  raw_sim_run    one whole-number raw sim game (run N, default 0)
  coached_game   the packet's one coached game (integer final). If the packet
                 only has a coached-MC average, the card is labeled as that
                 average; a single game is never fabricated from means.
  live_proposal  the agent's own read (adopted/live box + ticket). No coach labels.

Header fields only: card type, game, coaches/models where applicable, timestamp.
No commentary, post notes, or disclaimers. Never places orders, writes
comms\\orders, or sends Telegram.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import card_store as CS
import cards

ET = ZoneInfo("America/New_York")
KINDS = ("raw_sim", "raw_sim_run", "coached_game", "live_proposal")
COMMENTARY = (
    "not a bet", "awaiting owner", "disclaimer", "do not invent", "re-run",
    "never a probability", "this is not a filled", "proposal only",
    "adjustable proposal", "post note", "do not treat",
)

def bot_root():
    if os.environ.get("LB_ROOT"):
        return Path(os.environ["LB_ROOT"])
    return Path(__file__).resolve().parents[2]


def card_inbox():
    if os.environ.get("LB_CARD_INBOX"):
        return Path(os.environ["LB_CARD_INBOX"])
    return bot_root() / "comms" / "cards" / "inbox"


def card_done():
    if os.environ.get("LB_CARD_DONE"):
        return Path(os.environ["LB_CARD_DONE"])
    return bot_root() / "comms" / "cards" / "done"


def card_error():
    if os.environ.get("LB_CARD_ERROR"):
        return Path(os.environ["LB_CARD_ERROR"])
    return bot_root() / "comms" / "cards" / "error"


def _now(data=None):
    if data and data.get("now"):
        return datetime.fromisoformat(str(data["now"]).replace("Z", "+00:00")).astimezone(ET)
    return datetime.now().astimezone(ET)


def _stamp(data=None):
    if data and data.get("at"):
        try:
            return datetime.fromisoformat(str(data["at"]).replace("Z", "+00:00")).astimezone(ET)
        except ValueError:
            return _now(data)
    return _now(data)


def _fmt_dt(dt):
    return dt.strftime("%a %b %-d, %Y  |  %-I:%M %P ET").replace(" 0", " ").replace("-", "") if False else (
        dt.strftime("%a %b %d, %Y").replace(" 0", " ") + "  |  " + dt.strftime("%I:%M %p ET").lstrip("0")
    )


def _tip(data, pkt=None):
    if data.get("tip") and not str(data["tip"]).startswith("20"):
        return data["tip"]
    tip = data.get("tip") or (pkt or {}).get("tip")
    if not tip:
        return ""
    try:
        return datetime.fromisoformat(str(tip).replace("Z", "+00:00")).astimezone(ET).strftime("%I:%M %p ET").lstrip("0")
    except ValueError:
        return str(tip)


def _abbr(data, side, pkt=None):
    src = data or {}
    pkt = pkt or {}
    return (src.get(f"{side}_abbr") or pkt.get(f"{side}_abbr") or src.get(side) or pkt.get(side) or side[:3]).upper()


def _name(data, side, pkt=None):
    src = data or {}
    pkt = pkt or {}
    return src.get(f"{side}_name") or pkt.get(f"{side}_name") or src.get(side) or pkt.get(side) or _abbr(src, side, pkt)


def _date(data, pkt=None):
    return data.get("date") or (pkt or {}).get("date") or _now(data).strftime("%Y-%m-%d")


def _has_commentary(s):
    t = str(s or "").lower()
    return any(p in t for p in COMMENTARY)


def _scrub(c):
    """Drop commentary/disclaimer phrasing; keep factual headers."""
    for k in ("subtitle", "center_sub", "footer", "coach_line", "box_tag", "rest", "footer_right"):
        if _has_commentary(c.get(k)):
            c[k] = ""
    c["flags"] = [f for f in (c.get("flags") or []) if not _has_commentary(f)]
    return c


def assert_clean(c):
    """Raise if composed fields include commentary/disclaimer phrasing."""
    blobs = [c.get(k) for k in ("title", "subtitle", "date_line", "center_label", "center_sub", "footer", "coach_line", "box_tag", "rest")]
    blobs += [c.get("footer_right"), " ".join(c.get("flags") or [])]
    for s in blobs:
        if _has_commentary(s):
            raise ValueError(f"commentary not allowed on cards: {s!r}")


def _models(coached):
    out = {"away": None, "home": None}
    labels = (coached or {}).get("coach_labels") or {}
    coaches = (coached or {}).get("coaches") or {}
    identity = (coached or {}).get("coach_identity") or {}
    for side in ("away", "home"):
        lab = labels.get(side) or (coaches.get(side) or {}).get("persona") or (identity.get(side) or {}).get("label")
        model = (identity.get(side) or {}).get("model")
        if not model:
            calls = (coaches.get(side) or {}).get("calls") or (coached or {}).get("calls") or []
            models = [x.get("model") for x in calls if isinstance(x, dict) and x.get("model") and (x.get("side") in (None, side) or True)]
            # prefer side-matched calls
            sided = [x.get("model") for x in calls if isinstance(x, dict) and x.get("model") and x.get("side") == side]
            model = (sided or models or [None])[-1] if sided or models else None
        if lab or model:
            out[side] = {"label": str(lab or "?").upper(), "model": model or "no model call recorded"}
    return out


def coach_tags(coached):
    m = _models(coached)
    tags = {}
    for side, info in m.items():
        if not info:
            continue
        tags[side] = f"{info['label']}  -  {side.upper()} COACH  -  {info['model']}"
    return tags


def _base(kind, data, pkt=None):
    pkt = pkt or {}
    away, home = _abbr(data, "away", pkt), _abbr(data, "home", pkt)
    st = _stamp(data)
    title = {
        "raw_sim": "LINE BOOKIE SIM",
        "raw_sim_run": "LINE BOOKIE SIM  -  ONE RAW GAME",
        "coached_game": "LINE BOOKIE  COACHED GAME",
        "live_proposal": "LINE BOOKIE  LIVE PROPOSAL",
    }[kind]
    c = {
        "title": title,
        "subtitle": {
            "raw_sim": "RAW 1000-SIM AVERAGE",
            "raw_sim_run": f"RAW RUN #{int(data.get('run') or 0)} OF {int((pkt or data).get('sims') or data.get('n') or 0) or 1000}",
            "coached_game": "COACHED GAME",
            "live_proposal": "LIVE PROPOSAL",
        }[kind],
        "date_line": _fmt_dt(st) if not data.get("date_line") else data["date_line"],
        "tip": _tip(data, pkt),
        "away_name": _name(data, "away", pkt),
        "home_name": _name(data, "home", pkt),
        "away_abbr": away,
        "home_abbr": home,
        "away_out": data.get("away_out") if "away_out" in data else (pkt.get("injuries_out") or {}).get("away") or [],
        "home_out": data.get("home_out") if "home_out" in data else (pkt.get("injuries_out") or {}).get("home") or [],
        "away_dtd": data.get("away_dtd") if "away_dtd" in data else (pkt.get("day_to_day_still_playing") or {}).get("away") or [],
        "home_dtd": data.get("home_dtd") if "home_dtd" in data else (pkt.get("day_to_day_still_playing") or {}).get("home") or [],
        "rest": data.get("rest") or "",
        "flags": list(data.get("flags") or []),
        "footer": data.get("footer") or "",
    }
    return c


def _score_pair_home_first(pkt):
    pairs = pkt.get("score_pairs") or []
    if not pairs:
        return True
    hm = ((pkt.get("home_score") or {}) if isinstance(pkt.get("home_score"), dict) else {}).get("mean")
    if hm is None:
        return True
    d0 = abs(sum(p[0] for p in pairs) / len(pairs) - hm)
    d1 = abs(sum(p[1] for p in pairs) / len(pairs) - hm)
    return d0 < d1


def run_rows(pkt, run, side):
    pr = (pkt.get("player_runs") or {})
    keys = pr.get("keys") or []
    rows = []
    for n, series in (pr.get(side) or {}).items():
        if not series or run >= len(series):
            continue
        v = dict(zip(keys, series[run]))
        rows.append(dict(
            name=n, min=round(v.get("min") or 0), pts=v.get("pts") or 0, reb=v.get("reb") or 0,
            ast=v.get("ast") or 0, tpm=v.get("tpm") or 0, stl=v.get("stl") or 0, blk=v.get("blk") or 0,
            pm=v.get("pm"), oreb=0, dreb=v.get("reb") or 0, tov=0, fl=0, fgm=0, fga=0, tpa=0, ftm=0, fta=0,
        ))
    return rows


def compose(kind, data, pkt=None, coached=None):
    """Build the render_sim dict (+ optional ticket) for one kind. No I/O."""
    kind = str(kind or "").strip()
    if kind not in KINDS:
        raise ValueError(f"unknown card kind {kind!r}; expected one of {KINDS}")
    data = dict(data or {})
    pkt = pkt or {}
    if kind == "raw_sim":
        c = _compose_raw_avg(data, pkt)
    elif kind == "raw_sim_run":
        c = _compose_raw_run(data, pkt)
    elif kind == "coached_game":
        c = _compose_coached(data, pkt, coached if coached is not None else data.get("coached") or data)
    else:
        c = _compose_live_proposal(data, pkt)
    _scrub(c)
    assert_clean(c)
    if kind == "live_proposal":
        c.pop("coach_tags", None)
        c.pop("coach_line", None)
    return c


def _compose_raw_avg(data, pkt):
    c = _base("raw_sim", data, pkt)
    hm = data.get("home_mean", (pkt.get("home_score") or {}).get("mean") if isinstance(pkt.get("home_score"), dict) else pkt.get("home_score"))
    am = data.get("away_mean", (pkt.get("away_score") or {}).get("mean") if isinstance(pkt.get("away_score"), dict) else pkt.get("away_score"))
    hm, am = float(hm or 0), float(am or 0)
    n = int(data.get("n") or pkt.get("sims") or 1000)
    c.update(
        away_mean=am, home_mean=hm,
        margin_mean=data.get("margin_mean", hm - am),
        total_mean=data.get("total_mean", am + hm),
        poss=data.get("poss") or pkt.get("possessions_per_team") or "",
        win_home=data.get("win_home", pkt.get("win_prob_home") or 0),
        n=n,
        center_label=data.get("center_label") or f"avg of {n} sims",
        center_sub=data.get("center_sub") or "raw sim average",
        lines_away=data.get("lines_away") or pkt.get("box_away") or [],
        lines_home=data.get("lines_home") or pkt.get("box_home") or [],
        box_tag=data.get("box_tag") or f"AVG OF {n} SIMS",
        quarters=data.get("quarters") or pkt.get("quarters_mean"),
        ot=data.get("ot") or pkt.get("ot_mean"),
        quarters_ints=False,
        finals=data.get("finals") or {"away": am, "home": hm},
        footer=data.get("footer") or f"{n}-sim average.",
    )
    if not c.get("rest"):
        c["rest"] = _rest(pkt)
    return c


def _compose_raw_run(data, pkt):
    run = int(data.get("run") or 0)
    pairs = pkt.get("score_pairs") or data.get("score_pairs") or []
    if "headline" in data:
        a0, h0 = int(data["headline"]["away"]), int(data["headline"]["home"])
    elif pairs:
        h0, a0 = (pairs[run][0], pairs[run][1]) if _score_pair_home_first(pkt or data) else (pairs[run][1], pairs[run][0])
        a0, h0 = int(a0), int(h0)
    else:
        raise ValueError("raw_sim_run needs score_pairs or headline")
    c = _base("raw_sim_run", dict(data, run=run), pkt)
    n = int(pkt.get("sims") or data.get("n") or (len(pairs) if pairs else 0) or 1000)
    poss = data.get("poss") or pkt.get("possessions_per_team") or ""
    c["subtitle"] = f"RAW RUN #{run} OF {n}"
    winner = c["home_abbr"] if h0 > a0 else c["away_abbr"]
    c.update(
        away_mean=a0, home_mean=h0, margin_mean=h0 - a0, total_mean=a0 + h0,
        poss=poss,
        win_home=1.0 if h0 > a0 else 0.0, n=n,
        headline={"away": a0, "home": h0},
        center_label=data.get("center_label") or f"RAW SIM RUN #{run}",
        center_sub=data.get("center_sub") or f"one raw sim game, run {run}",
        chips=data.get("chips") or (("WINNER", winner), ("MARGIN", f"{winner} +{abs(h0 - a0)}"), ("TOTAL", str(a0 + h0)), ("POSS", str(poss))),
        lines_away=data.get("lines_away") or (run_rows(pkt, run, "away") if pkt.get("player_runs") else data.get("lines_away") or []),
        lines_home=data.get("lines_home") or (run_rows(pkt, run, "home") if pkt.get("player_runs") else data.get("lines_home") or []),
        cols=data.get("cols") or "run",
        box_tag=data.get("box_tag") or f"ONE RAW SIM GAME (RUN #{run})",
        footer_right=f"{c['away_abbr']} {a0}  -  {c['home_abbr']} {h0}",
        footer=data.get("footer") or f"Raw sim run #{run} of {n}.",
        finals={"away": a0, "home": h0},
    )
    if not c.get("rest"):
        c["rest"] = _rest(pkt)
    return c


def _is_integer_game(coached):
    """True when the object already holds one whole-number game, not just MC means."""
    if not isinstance(coached, dict):
        return False
    a, h = coached.get("away_score"), coached.get("home_score")
    if isinstance(a, dict) or isinstance(h, dict):
        return False
    try:
        a, h = int(a), int(h)
    except (TypeError, ValueError):
        return False
    lines = (coached.get("lines_away") or coached.get("lines_home") or [])
    if lines:
        pts = [r.get("pts") for r in lines if isinstance(r, dict) and r.get("pts") is not None]
        if pts and not all(float(x) == int(float(x)) for x in pts):
            return False
    return True


def _compose_coached(data, pkt, coached):
    coached = coached or {}
    c = _base("coached_game", data, pkt)
    if _is_integer_game(coached):
        a, h = int(coached["away_score"]), int(coached["home_score"])
        winner = c["home_abbr"] if h > a else c["away_abbr"]
        fr = (coached.get("featured_run") or {})
        run_id = fr.get("run_id", data.get("run", 0))
        layer = coached.get("layer") or ""
        c["subtitle"] = "COACHED GAME" + ("  |  OLD PATH" if layer == "COACHED_MC" else "")
        c.update(
            away_mean=a, home_mean=h, margin_mean=h - a, total_mean=a + h,
            poss=data.get("poss") or pkt.get("possessions_per_team") or "",
            win_home=1.0 if h > a else 0.0, n=1,
            headline={"away": a, "home": h},
            finals={"away": a, "home": h},
            center_label=data.get("center_label") or "COACHED FINAL",
            center_sub=data.get("center_sub") or f"featured run {run_id}",
            coach_tags=data.get("coach_tags") or coach_tags(coached),
            chips=data.get("chips") or (("WINNER", winner), ("MARGIN", f"{winner} +{abs(h - a)}"), ("TOTAL", str(a + h)), ("OT", str(coached.get("overtimes") or 0))),
            quarters=data.get("quarters") or coached.get("quarters"),
            quarters_ints=True,
            lines_away=data.get("lines_away") or coached.get("lines_away") or [],
            lines_home=data.get("lines_home") or coached.get("lines_home") or [],
            box_tag=data.get("box_tag") or "ONE COACHED GAME",
            footer_right=f"{c['away_abbr']} {a}  -  {c['home_abbr']} {h}",
        )
        mods = _models(coached)
        bits = []
        for side in ("away", "home"):
            if mods.get(side):
                bits.append(f"{c[f'{side}_abbr']} {mods[side]['label']} {mods[side]['model']}")
        c["footer"] = data.get("footer") or "  |  ".join(bits)
        try:
            import gameflow as GF
            c["coach_line"] = data.get("coach_line") or GF.coach_model_line(coached)
        except Exception:
            c["coach_line"] = data.get("coach_line") or "  |  ".join(bits)
        if _has_commentary(c.get("coach_line")):
            c["coach_line"] = "  |  ".join(bits)
        mc = coached.get("mc") or {}
        try:
            n = int(mc.get("sims") or 0)
            ma, mh = float(mc["away_score"]["mean"]), float(mc["home_score"]["mean"])
            wp = mc.get("win_prob_home")
            c["avg_line"] = (f"avg of {n} coached runs: {c['away_abbr']} {ma:.1f} - {c['home_abbr']} {mh:.1f}"
                             + (f"  ({c['home_abbr']} win {float(wp) * 100:.0f}%)" if wp is not None else ""))
        except (KeyError, TypeError, ValueError):
            pass
        if coached.get("layer") == "COACHED_GAME":
            try:
                import gameflow as GF
                if coached.get("coach_identity"):
                    GF._single_game_fields(pkt or data, coached, c)
                    # keep factual tags; drop disclaimer footers the older helper may set
                    if _has_commentary(c.get("footer")):
                        c["footer"] = "  |  ".join(bits)
                    if _has_commentary(c.get("center_sub")):
                        c["center_sub"] = f"featured run {run_id}"
            except Exception:
                pass
    else:
        # packet only has a coached-MC average, label it, do not invent a single game
        mc = coached.get("mc") or coached
        hs, aws = mc.get("home_score"), mc.get("away_score")
        if isinstance(hs, dict):
            mh, ma = float(hs.get("mean") or 0), float((aws or {}).get("mean") or 0)
        else:
            raise ValueError("no single coached game and no coached-MC average in this file")
        n = int(mc.get("sims") or coached.get("sims") or 0)
        c["subtitle"] = f"COACHED MC AVERAGE (OLD PATH, {n} RUNS)"
        c.update(
            away_mean=ma, home_mean=mh, margin_mean=mh - ma, total_mean=ma + mh,
            poss=data.get("poss") or pkt.get("possessions_per_team") or "",
            win_home=mc.get("win_prob_home") or 0, n=n,
            center_label=f"Coached MC average (old path, {n} runs)",
            center_sub="average of coached-MC runs; not one game",
            coach_tags=coach_tags(coached),
            lines_away=mc.get("box_away") or coached.get("box_away") or [],
            lines_home=mc.get("box_home") or coached.get("box_home") or [],
            box_tag=f"COACHED MC AVERAGE (OLD PATH, {n} RUNS)",
            quarters=mc.get("quarters_mean"),
            quarters_ints=False,
            finals={"away": ma, "home": mh},
            footer="  |  ".join(
                f"{c[f'{s}_abbr']} {info['label']} {info['model']}"
                for s, info in _models(coached).items() if info
            ),
        )
        c["coach_line"] = c["footer"]
    if not c.get("rest"):
        c["rest"] = _rest(pkt)
    # side tags: factual coach names only
    mods = _models(coached)
    if mods and "side_tags" not in c:
        c["side_tags"] = {
            s: f"{c['box_tag']}  |  {mods[s]['label']} ({mods[s]['model']})"
            for s in ("away", "home") if mods.get(s)
        }
    return c


def _compose_live_proposal(data, pkt):
    c = _base("live_proposal", data, pkt)
    ad = data.get("adopted") or data.get("adopted_final") or data.get("headline") or {}
    if not ad and pkt.get("adopted_final"):
        ad = pkt["adopted_final"]
    # allow away/home at top level
    if "away" not in ad and data.get("away_mean") is not None:
        ad = {"away": data["away_mean"], "home": data["home_mean"]}
    if "away" not in (ad or {}):
        raise ValueError("live_proposal needs an adopted/headline box (away, home)")
    a, h = ad["away"], ad["home"]
    # keep ints if they are ints
    try:
        if float(a) == int(float(a)) and float(h) == int(float(h)):
            a, h = int(float(a)), int(float(h))
            c["headline"] = {"away": a, "home": h}
    except (TypeError, ValueError):
        pass
    ls = data.get("live_state") or {}
    score = (ls.get("score") or {})
    live_lbl = None
    if score:
        live_lbl = f"{c['home_abbr']} {score.get('home')}-{score.get('away')}"
        if ls.get("detail"):
            live_lbl += f"  {ls['detail']}"
    chips = list(data.get("chips") or [])
    if not chips:
        chips = []
        if live_lbl:
            chips.append(("LIVE", live_lbl))
        chips.append(("ADOPTED", f"{c['home_abbr']} {h} - {c['away_abbr']} {a}"))
        if data.get("sim_mean"):
            sm = data["sim_mean"]
            chips.append(("RAW SIM", f"{sm.get('home', sm)}-{sm.get('away', '')}" if isinstance(sm, dict) else str(sm)))
        chips.append(("TOTAL", str((a or 0) + (h or 0))))
        chips = chips[:4]
    c.update(
        away_mean=a, home_mean=h, margin_mean=float(h) - float(a), total_mean=float(a) + float(h),
        poss=data.get("poss") or pkt.get("possessions_per_team") or "",
        win_home=data.get("win_home", pkt.get("win_prob_home") or 0),
        n=data.get("n") or "ADOPTED",
        center_label="LIVE PROPOSAL",
        center_sub=data.get("center_sub") or "Agent adopted box",
        chips=tuple(chips),
        lines_away=data.get("lines_away") or [],
        lines_home=data.get("lines_home") or [],
        box_tag="LIVE PROPOSAL",
        quarters=data.get("quarters"),
        finals={"away": a, "home": h},
        footer=data.get("footer") or "",
    )
    # never carry coach labels on a live proposal, even if the caller sent them
    c.pop("coach_tags", None)
    c.pop("coach_line", None)
    ticket = data.get("ticket") or {}
    if data.get("legs") and "legs" not in ticket:
        ticket = dict(ticket, legs=data["legs"])
    if ticket.get("legs"):
        c["_ticket"] = ticket
        if data.get("live_state"):
            c["_ticket"].setdefault("live_state", data["live_state"])
        if data.get("at"):
            c["_ticket"].setdefault("at", data["at"])
    return c


def _rest(pkt):
    try:
        import gameflow as GF
        return GF._rest_line(pkt) if pkt else ""
    except Exception:
        return ""


def render_ticket_panel(ticket, width=1080):
    """Factual ticket strip (legs, prices, stake, status). No commentary."""
    from PIL import Image, ImageDraw
    T = ticket or {}
    legs = T.get("legs") or []
    ls = T.get("live_state") or {}
    score = (ls.get("score") or {})
    F = lambda s, b=False: cards.F("segoeuib.ttf" if b else "segoeui.ttf", s)
    H = 190 + 92 * len(legs) + 200
    im = Image.new("RGB", (width, H), cards.BG)
    d = ImageDraw.Draw(im)
    d.text((48, 24), f"{len(legs)}-LEG LIVE SAME-GAME COMBO", font=F(24, True), fill=cards.GOLD)
    clock = ""
    if T.get("at"):
        try:
            clock = datetime.fromisoformat(str(T["at"]).replace("Z", "+00:00")).astimezone(ET).strftime("%I:%M %p ET").lstrip("0")
        except ValueError:
            clock = str(T["at"])
    live = ""
    if score:
        live = f"  |  {score.get('home')}-{score.get('away')}"
        if ls.get("detail"):
            live += f" {ls['detail']}"
    d.text((48, 60), (f"Asks at {clock}" if clock else "Live asks") + live, font=F(15), fill=cards.DIM)
    d.text((width - 48, 96), "NOW / NEED   ROG   ASK   LIVE p", font=F(15, True), fill=cards.DIM, anchor="ra")
    y = 120
    game = T.get("game") or ""
    for i, l in enumerate(legs):
        d.rounded_rectangle((32, y, width - 32, y + 80), 12, fill=cards.PANEL, outline=cards.LINE)
        meta = game or "LEG"
        if l.get("min") is not None:
            meta += f"  |  {l['min']:.0f} min"
        if l.get("pf") is not None:
            meta += f", {l['pf']:.0f} PF"
        d.text((52, y + 10), f"LEG {i + 1}  {meta}", font=F(15, True), fill=cards.DIM)
        d.text((52, y + 34), str(l.get("label") or "") + "  -  " + str(l.get("side") or "YES").upper(), font=F(24, True), fill=cards.WHITE)
        if l.get("ticker"):
            d.text((52, y + 62), str(l["ticker"]), font=F(12), fill=cards.DIM)
        need = (l.get("live") or {}).get("need")
        cur = l.get("cur")
        rog = l.get("rog_proj", "")
        ask = l.get("live_ask")
        lp = (l.get("live") or {}).get("live_p")
        now_need = ""
        if cur is not None and need is not None:
            now_need = f"{cur:.0f}/{need:.0f}"
        ask_s = f"{ask}c" if ask is not None else ""
        lp_s = f"{lp:.2f}" if isinstance(lp, (int, float)) else ""
        d.text((width - 52, y + 36), f"{now_need}    {rog}    {ask_s}    {lp_s}", font=F(20, True), fill=cards.GOLD, anchor="ra")
        y += 92
    d.line((32, y + 4, width - 32, y + 4), fill=cards.LINE, width=2)
    y += 20
    joint = T.get("joint_live_aligned")
    hair = T.get("p_model_haircut_0.85")
    product = T.get("leg_ask_product")
    cols = [
        ("JOINT LIVE (aligned)", f"{joint * 100:.1f}%" if isinstance(joint, (int, float)) else "-"),
        ("x0.85 HAIRCUT", f"{hair * 100:.1f}%" if isinstance(hair, (int, float)) else "-"),
        ("LEG-ASK PRODUCT", f"{product * 100:.1f}c" if isinstance(product, (int, float)) else "-"),
        ("RFQ QUOTE", str(T.get("rfq_quote") or T.get("rfq") or "NOT REQUESTED") if not _has_commentary(T.get("rfq")) else "NOT REQUESTED"),
    ]
    cw = (width - 64) / len(cols)
    for j, (k, v) in enumerate(cols):
        if _has_commentary(v):
            v = "-"
        x = 32 + cw * j + cw / 2
        d.text((x, y), k, font=F(14, True), fill=cards.DIM, anchor="ma")
        d.text((x, y + 24), str(v)[:28], font=F(26, True), fill=cards.WHITE, anchor="ma")
    y += 80
    limit = T.get("limit_price_cents")
    count = T.get("count") or T.get("contracts")
    stake = T.get("stake_usd")
    pays = T.get("pays_usd")
    if pays is None and count is not None:
        pays = float(count)
    status = str(T.get("status") or "NOT PLACED")
    # strip commentary from status, keep a short factual token
    if _has_commentary(status):
        status = "NOT PLACED" if "not placed" in status.lower() else "PLACED" if "placed" in status.lower() else status.split()[0]
    cols = [
        ("LIMIT", f"{limit}c" if limit is not None else "-"),
        ("CONTRACTS", str(count) if count is not None else "-"),
        ("STAKE", f"${stake:.2f}" if isinstance(stake, (int, float)) else "-"),
        ("PAYS", f"${pays:.2f}" if isinstance(pays, (int, float)) else "-"),
        ("STATUS", status),
    ]
    cw = (width - 64) / len(cols)
    for j, (k, v) in enumerate(cols):
        x = 32 + cw * j + cw / 2
        d.text((x, y), k, font=F(14, True), fill=cards.DIM, anchor="ma")
        fill = (230, 96, 96) if k == "STATUS" and "NOT" in str(v).upper() else cards.WHITE
        d.text((x, y + 24), str(v), font=F(22, True), fill=fill, anchor="ma")
    return im


def render(c, kind, dest=None, packet_time=None, extra=None, now=None):
    """Render composed card dict to logs\\cards and append cards.jsonl. Returns path str."""
    from PIL import Image
    away, home = c["away_abbr"], c["home_abbr"]
    date = (extra or {}).get("date") or c.get("_date")
    path = Path(dest) if dest else CS.card_path(away, home, kind, date, now=now)
    ticket = c.pop("_ticket", None)
    c.pop("_date", None)
    box_path = path if not ticket else path.with_name(path.stem + "_box.png")
    cards.render_sim(c, str(box_path))
    if ticket:
        box = Image.open(box_path)
        panel = render_ticket_panel(ticket, width=box.width)
        out = Image.new("RGB", (box.width, box.height + panel.height), cards.BG)
        out.paste(box, (0, 0))
        out.paste(panel, (0, box.height))
        path.parent.mkdir(parents=True, exist_ok=True)
        out.save(path)
        try:
            box_path.unlink()
        except OSError:
            pass
        # restore for callers/tests that inspect c
        c["_ticket"] = ticket
    CS.record(str(path), away, home, kind, packet_time, **{k: v for k, v in (extra or {}).items() if k != "date"})
    return str(path)


def render_from_packet(pkt, path=None, coached=None, kind=None, run=0, ticket=None, data=None):
    """Used by sim/coached/chair automatic paths and by submit(packet_dir=...)."""
    pkt = pkt or {}
    kind = kind or ("coached_game" if coached is not None else "raw_sim")
    payload = dict(data or {})
    if ticket:
        payload["ticket"] = ticket
    if kind == "raw_sim_run":
        payload["run"] = run
    # prefer packet date/tip
    payload.setdefault("date", pkt.get("date"))
    payload.setdefault("tip", pkt.get("tip"))
    payload.setdefault("at", pkt.get("made_at"))
    try:
        import gameflow as GF
        if not payload.get("rest"):
            payload["rest"] = GF._rest_line(pkt)
        fl = payload.get("flags") or []
        if pkt.get("stale"):
            fl = ["STALE: " + ", ".join((pkt.get("data_freshness") or {}).get("stale") or [])] + list(fl)
        payload["flags"] = fl
    except Exception:
        pass
    c = compose(kind, payload, pkt=pkt, coached=coached)
    c["_date"] = pkt.get("date") or payload.get("date")
    dest = path or CS.card_path(c["away_abbr"], c["home_abbr"], kind, c["_date"])
    extra = {"packet_dir": pkt.get("dir"), "run": run if kind == "raw_sim_run" else None, "date": c["_date"]}
    return render(c, kind, dest=dest, packet_time=pkt.get("made_at"), extra=extra)


def _load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _load_packet_dir(d):
    d = Path(d)
    if not d.is_dir():
        raise FileNotFoundError(f"packet_dir not found: {d}")
    pkt, coached, ticket = {}, None, None
    if (d / "sim.json").is_file():
        pkt = _load_json(d / "sim.json")
        pkt.setdefault("dir", str(d))
    if (d / "coached.json").is_file():
        coached = _load_json(d / "coached.json")
    tickets = sorted(d.glob("live_ticket_*.json")) + sorted(d.glob("ticket*.json"))
    if tickets:
        ticket = _load_json(tickets[0])
    return pkt, coached, ticket


def submit(payload, dest=None):
    """One entry point. payload is a dict or a path to JSON (or '-' for stdin)."""
    if isinstance(payload, (str, Path)) or payload == "-":
        if str(payload) == "-":
            payload = json.load(sys.stdin)
        else:
            payload = _load_json(payload)
    if not isinstance(payload, dict):
        raise TypeError("card submit expects a JSON object")
    kind = payload.get("kind")
    if not kind:
        raise ValueError("kind is required (raw_sim, raw_sim_run, coached_game, live_proposal)")
    pkt, coached, ticket = {}, payload.get("coached"), payload.get("ticket")
    if payload.get("packet_dir"):
        pkt, co, tk = _load_packet_dir(payload["packet_dir"])
        coached = coached if coached is not None else co
        ticket = ticket if ticket is not None else tk
    elif payload.get("packet") and isinstance(payload["packet"], dict):
        pkt = payload["packet"]
    # live ticket may be the payload itself
    if kind == "live_proposal" and not ticket and payload.get("legs"):
        ticket = {k: payload[k] for k in payload if k in (
            "legs", "at", "live_state", "joint_live_aligned", "p_model_haircut_0.85",
            "leg_ask_product", "limit_price_cents", "count", "contracts", "stake_usd",
            "pays_usd", "status", "rfq", "rfq_quote", "game", "balance_usd", "full_kelly",
        )}
    data = dict(payload)
    if ticket:
        data["ticket"] = ticket
    path = render_from_packet(pkt, path=dest, coached=coached, kind=kind, run=int(payload.get("run") or 0),
                              ticket=ticket, data=data)
    return {"ok": True, "kind": kind, "path": path, "game": f"{_abbr(data if data else pkt, 'away', pkt)}_at_{_abbr(data if data else pkt, 'home', pkt)}"}


def drain(inbox=None):
    """Process comms\\cards\\inbox\\*.json. Moves each file to done/ or error/. No orders."""
    inbox = Path(inbox) if inbox else card_inbox()
    done, err = card_done(), card_error()
    inbox.mkdir(parents=True, exist_ok=True)
    done.mkdir(parents=True, exist_ok=True)
    err.mkdir(parents=True, exist_ok=True)
    results = []
    for f in sorted(inbox.glob("*.json")):
        row = {"file": str(f)}
        try:
            row.update(submit(f))
            dest = done / f.name
            n, p = 2, dest
            while p.exists():
                p, n = done / f"{f.stem}_{n}{f.suffix}", n + 1
            shutil.move(str(f), str(p))
            row["moved_to"] = str(p)
        except Exception as e:
            row["ok"] = False
            row["error"] = f"{type(e).__name__}: {e}"
            dest = err / f.name
            n, p = 2, dest
            while p.exists():
                p, n = err / f"{f.stem}_{n}{f.suffix}", n + 1
            try:
                shutil.move(str(f), str(p))
                row["moved_to"] = str(p)
            except OSError:
                pass
        results.append(row)
    return results


def render_from_chair(packet, result=None, ticket=None):
    """Automatic live-proposal card from a chair proposal. Never places an order."""
    packet = packet or {}
    result = result or {}
    data = {
        "kind": "live_proposal",
        "date": packet.get("date"),
        "tip": packet.get("tip"),
        "at": packet.get("made_at") or packet.get("at"),
        "away_abbr": packet.get("away_abbr") or packet.get("away"),
        "home_abbr": packet.get("home_abbr") or packet.get("home"),
        "away_name": packet.get("away_name"),
        "home_name": packet.get("home_name"),
        "away_out": (packet.get("injuries_out") or {}).get("away") or [],
        "home_out": (packet.get("injuries_out") or {}).get("home") or [],
        "poss": packet.get("possessions_per_team"),
        "lines_away": packet.get("box_away") or [],
        "lines_home": packet.get("box_home") or [],
        "quarters": packet.get("quarters_mean"),
        "sim_mean": {
            "away": (packet.get("away_score") or {}).get("mean") if isinstance(packet.get("away_score"), dict) else packet.get("away_score"),
            "home": (packet.get("home_score") or {}).get("mean") if isinstance(packet.get("home_score"), dict) else packet.get("home_score"),
        },
    }
    adopted = (result.get("adopted_projection") or {}).get("box") or packet.get("adopted_projection") or packet.get("adopted_final")
    if isinstance(adopted, dict) and (adopted.get("away") is not None or adopted.get("home") is not None or adopted.get("box_away")):
        if adopted.get("away") is not None:
            data["adopted"] = {"away": adopted.get("away"), "home": adopted.get("home")}
        elif adopted.get("home") and isinstance(adopted.get("home"), (int, float)):
            data["adopted"] = {"away": adopted.get("away"), "home": adopted.get("home")}
    if "adopted" not in data:
        # fall back to raw sim means as the agent has not adopted yet, still a live proposal of the packet box
        sm = data.get("sim_mean") or {}
        if sm.get("away") is None:
            return {"ok": False, "error": "no adopted or sim box on this packet"}
        data["adopted"] = {"away": sm["away"], "home": sm["home"]}
        data["center_sub"] = "packet box (no separate adopted box yet)"
    if ticket:
        data["ticket"] = ticket
    return submit(data)


def cli(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print("python line_bookie.py card submit <json|->")
        print("python line_bookie.py card drain")
        return 0
    cmd = argv[0].lower()
    if cmd == "submit":
        if len(argv) < 2:
            print("usage: python line_bookie.py card submit <json|->", file=sys.stderr)
            return 2
        print(json.dumps(submit(argv[1]), indent=2, default=str))
        return 0
    if cmd == "drain":
        print(json.dumps(drain(), indent=2, default=str))
        return 0
    print(f"unknown card command {cmd!r}; try submit or drain", file=sys.stderr)
    return 2
