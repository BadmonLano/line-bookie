# -*- coding: utf-8 -*-
r"""
sc_card.py - Opening-Night-style soccer cards (2026-10-17).

Same look as the basketball coached card (1080x1350, dark, Barlow Condensed, Line Bookie logo
between the scores):
  coached card  event label | '<season>  |  COACHED MATCH', HOME vs AWAY, coach labels, final
                score + FULL TIME / AET / PENS, scorers with minutes (pens, OGs, reds), team
                panel (xG, shots, on target, possession, corners, yellow/red) and both player
                boxes (MIN G A SH SOT KP TKL/SV, cards marked) side by side.
  sim card      the same frame for an N-sim expectation (mean goals, W/D/L %, top scorelines,
                anytime scorers, mean team stats, mean player lines).
Saved to soccer\packets\cards\<season>\<date>_<HOME>-v-<AWAY>\{coached|sim}_<HHMMSS>.png
(SC_CARDS_DIR overrides, used by diag). Never raises: render_*() -> {"paths", "error"}.
"""
import os
import sys
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C

CARDS_ROOT = Path(os.environ.get("SC_CARDS_DIR") or (C.PACKETS / "cards"))
W, H = 1080, 1350
BG, PANEL, ROW, LINE = (9, 11, 15), (18, 22, 29), (15, 19, 25), (48, 55, 66)
WHITE, MUTED, DIM, GOLD = (246, 247, 249), (156, 164, 176), (105, 114, 127), (226, 192, 118)
YEL, RED = (241, 196, 15), (220, 53, 69)
_FONT_FILES = {"black": "BarlowCondensed-Black.ttf", "bold": "BarlowCondensed-Bold.ttf",
               "semi": "BarlowCondensed-SemiBold.ttf", "med": "BarlowCondensed-Medium.ttf",
               "reg": "BarlowCondensed-Regular.ttf"}
_FALLBACK = {"black": ("ariblk.ttf", 0.80), "bold": ("segoeuib.ttf", 0.86), "semi": ("seguisb.ttf", 0.86),
             "med": ("segoeui.ttf", 0.86), "reg": ("segoeui.ttf", 0.86)}
_FONT_DIRS = [C.ASSETS / "fonts", Path("/usr/share/fonts/truetype/sand-box/google/Barlow Condensed")]
_cache = {}


def font(kind, size):
    k = (kind, size)
    if k in _cache:
        return _cache[k]
    f = None
    for d in _FONT_DIRS:
        p = d / _FONT_FILES[kind]
        if p.exists():
            f = ImageFont.truetype(str(p), size); break
    if f is None:
        name, sc = _FALLBACK[kind]
        p = Path(r"C:\Windows\Fonts") / name
        if p.exists():
            f = ImageFont.truetype(str(p), max(8, int(size * sc)))
    if f is None:
        try:
            f = ImageFont.load_default(size)
        except TypeError:
            f = ImageFont.load_default()
    _cache[k] = f
    return _cache[k]


def t(d, s, xy, f, fill=WHITE, anchor="lt"):
    d.text(xy, str(s), font=f, fill=fill, anchor=anchor)


def fit(d, s, kind, size, maxw, minsize=12):
    while size > minsize and d.textlength(str(s), font=font(kind, size)) > maxw:
        size -= 1
    return font(kind, size)


def _hex(h, default=(180, 180, 180)):
    try:
        h = str(h).lstrip("#")
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    except (ValueError, TypeError):
        return default


def _visible(rgb):
    """Readable on the dark card: bright enough overall or a strong saturated channel (club reds/blues)."""
    lum = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
    return lum >= 60 or (max(rgb) >= 170 and lum >= 40)


def _lift(rgb):
    lum = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
    return tuple(min(255, int(x + (170 - lum))) for x in rgb)


def _brighten(rgb, target=72):
    """Blend toward white until readable: keeps a pure royal blue blue instead of falling back to the alt."""
    for t in [i / 20 for i in range(21)]:
        c = tuple(int(x + (255 - x) * t) for x in rgb)
        if 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2] >= target:
            return c
    return rgb


ALT_FIX = {"384": "C4122E"}     # Crystal Palace: ESPN alt is black; club red used as the change colour


def _team_colors(espn_id):
    c = (C.read_json(C.SHARED / "colors.json", {}) or {}).get(str(espn_id)) or {}
    main, alt = _hex(c.get("color")), _hex(ALT_FIX.get(str(espn_id)) or c.get("alt"), (200, 200, 200))
    out = []
    for x in (main, alt):
        if _visible(x):
            out.append(x)
        elif max(x) >= 170:                         # strong but dark hue (royal blue): brighten, keep the hue
            out.append(_brighten(x))
    return out or [_lift(main)]


def team_color(espn_id):
    return _team_colors(espn_id)[0]


def _dist(a, b):
    return sum((x - y) ** 2 for x, y in zip(a, b)) ** 0.5


def pair_colors(home_id, away_id):
    """Home keeps its first visible colour; the away side switches to its alternate (or a neutral) on a clash."""
    hcs, acs = _team_colors(home_id), _team_colors(away_id)
    h = hcs[0]
    for a in acs + [(230, 230, 235), (120, 190, 255)]:
        if _dist(h, a) >= 110:
            return h, a
    return h, (230, 230, 235)


def _logo(im, cx, y, size):
    try:
        lg = Image.open(C.LOGO).convert("RGB")
        s = min(lg.size)
        lg = lg.crop(((lg.width - s) // 2, (lg.height - s) // 2, (lg.width + s) // 2, (lg.height + s) // 2))
        lg = lg.resize((size, size), Image.LANCZOS)
        mask = Image.new("L", (size, size), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius=size // 7, fill=255)
        x = int(cx - size / 2)
        im.paste(lg, (x, y), mask)
        ImageDraw.Draw(im).rounded_rectangle((x - 1, y - 1, x + size, y + size), radius=size // 7, outline=LINE, width=2)
        return True
    except Exception:                               # noqa: BLE001
        return False


def short(n):
    parts = str(n or "").split()
    if len(parts) <= 1:
        return str(n)
    return parts[-1] if len(parts[-1]) > 3 else " ".join(parts[-2:])


def display(name):
    n = str(name or "").upper()
    for a, b in (("BRIGHTON & HOVE ALBION", "BRIGHTON"), ("WOLVERHAMPTON WANDERERS", "WOLVES"), ("PARIS SAINT-GERMAIN", "PSG"),
                 ("BORUSSIA MÖNCHENGLADBACH", "M'GLADBACH"), ("1. FC UNION BERLIN", "UNION BERLIN"), ("TOTTENHAM HOTSPUR", "TOTTENHAM")):
        n = n.replace(a, b)
    return n


# ── frame ────────────────────────────────────────────────────────────────────────────────
def _header(im, d, c):
    hc, ac = c["home_color"], c["away_color"]
    d.rectangle((0, 0, W // 2, 8), fill=hc)
    d.rectangle((W // 2, 0, W, 8), fill=ac)
    t(d, c["event"], (48, 32), fit(d, c["event"], "black", 31, 560), GOLD)
    t(d, c["right"], (W - 48, 38), font("med", 22), DIM, "rt")
    home, away, vs = c["home_name"], c["away_name"], "  vs  "
    sz = 58
    while sz > 34:
        ftm, fv = font("black", sz), font("med", 34)
        if d.textlength(home, font=ftm) + d.textlength(vs, font=fv) + d.textlength(away, font=ftm) <= W - 96:
            break
        sz -= 2
    ftm, fv = font("black", sz), font("med", 34)
    hw, vw, aw = d.textlength(home, font=ftm), d.textlength(vs, font=fv), d.textlength(away, font=ftm)
    x = (W - hw - vw - aw) / 2
    t(d, home, (x, 92), ftm, hc)
    t(d, vs, (x + hw, 92 + (sz - 34) * 0.55), fv, DIM)
    t(d, away, (x + hw + vw, 92), ftm, ac)
    if c.get("home_coach"):
        t(d, f"{c['home_coach'].upper()}  •  HOME COACH", (48, 176), font("bold", 20), hc)
        t(d, f"{c['away_coach'].upper()}  •  AWAY COACH", (W - 48, 176), font("bold", 20), ac, "rt")
    t(d, c["home_score"], (230, 200), font("black", 140 if len(c["home_score"]) <= 2 else 112), WHITE, "mt")
    t(d, c["away_score"], (850, 200), font("black", 140 if len(c["away_score"]) <= 2 else 112), WHITE, "mt")
    t(d, c["home_abbr"], (230, 344), font("bold", 29), hc, "mt")
    t(d, c["away_abbr"], (850, 344), font("bold", 29), ac, "mt")
    has = _logo(im, 540, 178, 104)
    fy = 292 if has else 262
    t(d, c["final_label"], (540, fy), fit(d, c["final_label"], "bold", 22, 300), GOLD, "mt")
    t(d, c["sub_label"], (540, fy + 26), fit(d, c["sub_label"], "med", 18, 300), DIM, "mt")


def _scorers(d, c, y):
    """Two columns of short lines (home left, away right)."""
    n = max(len(c["home_lines"]), len(c["away_lines"]), 1)
    rh = 24 if n <= 5 else max(17, int(120 / n))
    fs = 19 if n <= 5 else 16
    for i, (s, col) in enumerate(c["home_lines"]):
        t(d, s, (48, y + i * rh), fit(d, s, "semi", fs, 460), col or MUTED)
    for i, (s, col) in enumerate(c["away_lines"]):
        t(d, s, (W - 48, y + i * rh), fit(d, s, "semi", fs, 460), col or MUTED, "rt")
    return y + n * rh + 8


def _stats_panel(d, c, y):
    """One row per stat: home value | home bar | LABEL | away bar | away value. Each bar is that side's
    share of the row total (both bars fill a 290px track from the centre outwards)."""
    rows = c["stats"]
    rh = 34
    h = 20 + len(rows) * rh
    d.rounded_rectangle((48, y, W - 48, y + h), radius=12, fill=PANEL, outline=LINE, width=2)
    yy = y + 12
    L0, L1, R0, R1 = 190, 455, 625, 890            # left track [L0,L1], right track [R0,R1]
    tw = L1 - L0
    for lab, hv, av, hn, an in rows:
        t(d, lab, (540, yy + 4), fit(d, lab, "bold", 17, R0 - L1 - 16), DIM, "mt")
        t(d, hv, (78, yy), font("bold", 21), WHITE)
        t(d, av, (W - 78, yy), font("bold", 21), WHITE, "rt")
        by = yy + 9
        d.rounded_rectangle((L0, by, L1, by + 8), radius=4, fill=ROW)
        d.rounded_rectangle((R0, by, R1, by + 8), radius=4, fill=ROW)
        hn, an = max(0.0, float(hn or 0)), max(0.0, float(an or 0))
        tot = hn + an
        if tot > 0:
            hl, al = int(round(tw * hn / tot)), int(round(tw * an / tot))
            if hl > 0:
                d.rounded_rectangle((L1 - hl, by, L1, by + 8), radius=4, fill=c["home_color"])
            if al > 0:
                d.rounded_rectangle((R0, by, R0 + al, by + 8), radius=4, fill=c["away_color"])
        yy += rh
    return y + h + 12


def bar_lengths(hn, an, track=300):
    """Test helper: the pixel lengths _stats_panel draws for one row."""
    hn, an = max(0.0, float(hn or 0)), max(0.0, float(an or 0))
    tot = hn + an
    return (int(round(track * hn / tot)), int(round(track * an / tot))) if tot > 0 else (0, 0)


COLS = [("MIN", "min", 42), ("G", "g", 32), ("A", "a", 32), ("SH", "sh", 34), ("SOT", "sot", 40), ("KP", "kp", 34),
        ("TKL/SV", "tkl", 62)]     # props 2026-10-18: SOT, tackles; keepers show saves (gold) in the last column


def _table(d, x, y, w, abbr, color, rows, tag, bottom=1272, mean=False):
    t(d, abbr, (x, y), font("bold", 25), color)
    t(d, tag, (x + d.textlength(abbr, font=font("bold", 25)) + 12, y + 6), font("med", 16), GOLD)
    y += 34
    rights, cur = [], x + w
    cols = COLS + ([("FAT", "fat", 44)] if not mean and any(r.get("fat") is not None for r in rows) else [])
    for lab, key, cw in reversed(cols):
        rights.append((cur, lab, key)); cur -= cw
    name_right = cur - 10
    for right, lab, _k in rights:
        t(d, lab, (right, y), font("bold", 15), DIM, "rt")
    y += 22
    d.rectangle((x, y, x + w, y + 3), fill=color)
    y += 9
    n = max(1, len(rows))
    rh = max(19, min(30, int((bottom - y - 34) / n)))
    fs = 18 if rh >= 27 else 16 if rh >= 23 else 14
    for i, r in enumerate(rows):
        if i % 2 == 0:
            d.rectangle((x - 4, y - 3, x + w + 4, y + rh - 5), fill=ROW)
        nm = short(r["name"]) if d.textlength(str(r["name"]), font=font("semi", fs + 1)) > name_right - x - 26 else str(r["name"])
        nx = x
        if r.get("start") is False and not mean:          # sub: small up-triangle in the club colour
            d.polygon([(x, y + 13), (x + 9, y + 13), (x + 4.5, y + 4)], fill=color)
            nx = x + 14
        fn = fit(d, nm, "semi", fs + 1, name_right - nx - 26)
        t(d, nm, (nx, y), fn, WHITE if r.get("start", True) else MUTED)
        mx = nx + d.textlength(nm, font=fn) + 6
        if mean:
            pass
        elif r.get("rc"):
            d.rectangle((mx, y + 3, mx + 9, y + 16), fill=RED); mx += 13
        elif r.get("yc"):
            d.rectangle((mx, y + 3, mx + 9, y + 16), fill=YEL); mx += 13
        for right, lab, key in rights:
            v = r.get(key, 0) or 0
            gk_sv = key == "tkl" and r.get("pos") == "G"
            if gk_sv:
                v = r.get("sv", 0) or 0
            if mean:
                s = f"{v:.0f}" if key == "min" else (f"{v:.2f}" if key in ("g", "a") else f"{v:.1f}")
            else:
                s = str(int(round(v)))
            strong = key == "g" and v >= (0.3 if mean else 1)
            if key == "fat":                              # fatigue meter: red when the legs are going
                t(d, s, (right, y), font("bold" if v >= 20 else "med", fs), RED if v >= 20 else MUTED, "rt")
                continue
            t(d, s, (right, y), font("bold" if strong or gk_sv else "med", fs), GOLD if gk_sv else WHITE if strong else MUTED, "rt")
        y += rh
    return y


def _footer(d, c):
    d.rectangle((48, 1282, W - 48, 1284), fill=LINE)
    t(d, c["footer"], (48, 1295), fit(d, c["footer"], "med", 18, 640), DIM)
    t(d, c["footer_right"], (W - 48, 1294), font("bold", 20), WHITE, "rt")


def render(c):
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    _header(im, d, c)
    y = _scorers(d, c, 388)
    y = _stats_panel(d, c, max(y, 470))
    y += 6
    cw = (W - 96 - 36) // 2
    _ft = lambda s: c["box_tag"] + (f"  ·  {c[s + '_form']}" if c.get(s + "_form") else "")     # real formation
    _table(d, 48, y, cw, c["home_abbr"], c["home_color"], c["home_rows"], _ft("home"), mean=c["mean"])
    _table(d, 48 + cw + 36, y, cw, c["away_abbr"], c["away_color"], c["away_rows"], _ft("away"), mean=c["mean"])
    _footer(d, c)
    return im


# ── builders ─────────────────────────────────────────────────────────────────────────────
def _comp_name(pkt):
    """Footer competition: the cup / European comp when there is one, else the league."""
    return pkt.get("comp") or C.LEAGUES[pkt["league"]]["label"]


def event_label(pkt):
    """Big label top-left. Races only when sc_narr says the table + matchweek justify it (stakes);
    otherwise derby / cup tie / home opener / '<LEAGUE> MATCHWEEK n'."""
    ctx = pkt.get("context") or {}
    if pkt.get("comp_label"):                           # Phase 4c: 'UCL LEAGUE PHASE MD3', 'UEL KNOCKOUT PLAYOFF 2ND LEG, AGG 1-2'
        return str(pkt["comp_label"]).upper()
    if pkt.get("comp"):
        return str(pkt["comp"]).upper() + (" KNOCKOUT" if pkt.get("knockout") else "")
    if ctx.get("derby"):
        return str(ctx["derby"]).upper()
    st = ctx.get("stakes") or {}
    if st.get("label"):
        return str(st["label"]).upper()
    if "home opener" in " ".join(ctx.get("tags") or []):
        return "HOME OPENER"
    mw = ctx.get("matchweek")
    return f"{C.LEAGUES[pkt['league']]['short']} MATCHWEEK {mw}" if mw else f"{C.LEAGUES[pkt['league']]['short']} MATCHDAY"


def _scorer_lines(res, side, color):
    goals = {}
    order = []
    for e in res["events"]:
        if e["t"] == "goal" and e["side"] == side:
            key = (e["player"], bool(e.get("og")))
            if key not in goals:
                goals[key] = []; order.append(key)
            kind = e.get("kind") or ("P" if e.get("pen") else None)
            tag = {"P": " (P)", "header": " (header)", "DFK": " (DFK)"}.get(kind, "")
            goals[key].append(e.get("disp", f"{e['min']}'") + tag)
    out = [(f"{short(p)}{' (OG)' if og else ''}  " + ", ".join(goals[(p, og)]), WHITE) for p, og in order]
    for e in res["events"]:
        if e["t"] == "red" and e["side"] == side:
            out.append((f"RED  {short(e['player'])} {e.get('disp', '')}", RED))
    return out[:6]


def coached_data(pkt, res, coaches):
    hc, ac = pair_colors(pkt["home_id"], pkt["away_id"])
    H, A = res["home"], res["away"]
    if res.get("pens"):
        fl = f"PENS {res['pens']['home']}-{res['pens']['away']}"
    elif res.get("et"):
        fl = "AFTER EXTRA TIME"
    else:
        fl = "FULL TIME"
    hs, as_ = H["stats"], A["stats"]
    stats = [("xG", f"{hs['xg']:.2f}", f"{as_['xg']:.2f}", hs["xg"], as_["xg"]),
             ("SHOTS", hs["shots"], as_["shots"], hs["shots"], as_["shots"]),
             ("ON TARGET", hs["sot"], as_["sot"], hs["sot"], as_["sot"]),
             ("POSSESSION", f"{hs['poss']:.0f}%", f"{as_['poss']:.0f}%", hs["poss"], as_["poss"]),
             ("CORNERS", hs["corners"], as_["corners"], hs["corners"], as_["corners"]),
             ("YELLOW / RED", f"{hs['yc']} / {hs['rc']}", f"{as_['yc']} / {as_['rc']}", hs["yc"] + 2 * hs["rc"], as_["yc"] + 2 * as_["rc"])]
    rows = lambda S: sorted([r for r in S["box"] if r["min"] > 0.5 or r["start"]], key=lambda r: (not r["start"], r["on"] or 0))
    hl, al = _scorer_lines(res, "home", hc), _scorer_lines(res, "away", ac)
    return {"event": event_label(pkt), "right": f"{pkt['season']}  |  COACHED MATCH",
            "home_name": display(pkt["home_name"]), "away_name": display(pkt["away_name"]),
            "home_abbr": pkt["home_abbr"], "away_abbr": pkt["away_abbr"], "home_color": hc, "away_color": ac,
            "home_coach": coaches.get("home"), "away_coach": coaches.get("away"),
            "home_score": str(H["goals"]), "away_score": str(A["goals"]), "final_label": fl, "sub_label": "ONE COACHED MATCH",
            "home_lines": hl, "away_lines": al, "stats": stats, "home_rows": rows(H), "away_rows": rows(A),
            "box_tag": "COACHED BOX", "mean": False,
            "home_form": _form_tag(res, H, "home"), "away_form": _form_tag(res, A, "away"),
            "footer": f"Line Bookie  •  {_comp_name(pkt)}  •  {pkt['date']}  •  {H['formation']} v {A['formation']}",
            "footer_right": f"{pkt['home_abbr']} {H['goals']}  —  {pkt['away_abbr']} {A['goals']}"}


def _form_tag(res, S, side):
    """Formation from real XIs; in-match shape change shown as 4-2-3-1 > 5-4-1 78' (formations 5-6)."""
    f0, f1 = S.get("formation"), S.get("formation_end")
    if not f0 or not f1 or f1 == f0:
        return f0
    ch = [e for e in res.get("events") or [] if e.get("t") == "shape" and e.get("side") == side]
    mn = ch[-1]["min"] if ch else None
    return f"{f0} > {f1}" + (f" {int(mn)}'" if mn is not None else "")


def sim_data(pkt, mc):
    hc, ac = pair_colors(pkt["home_id"], pkt["away_id"])
    m = mc["mean"]
    stats = [("xG", f"{m['home_xg']:.2f}", f"{m['away_xg']:.2f}", m["home_xg"], m["away_xg"]),
             ("SHOTS", f"{m['home_shots']:.1f}", f"{m['away_shots']:.1f}", m["home_shots"], m["away_shots"]),
             ("ON TARGET", f"{m['home_sot']:.1f}", f"{m['away_sot']:.1f}", m["home_sot"], m["away_sot"]),
             ("POSSESSION", f"{m['home_poss']:.0f}%", f"{m['away_poss']:.0f}%", m["home_poss"], m["away_poss"]),
             ("CORNERS", f"{m['home_corners']:.1f}", f"{m['away_corners']:.1f}", m["home_corners"], m["away_corners"]),
             ("YELLOW / RED", f"{m['home_yc']:.1f} / {m['home_rc']:.2f}", f"{m['away_yc']:.1f} / {m['away_rc']:.2f}",
              m["home_yc"], m["away_yc"])]
    top = lambda side: sorted(mc["players"][side], key=lambda r: -r["anytime"])[:3]
    hl = [(f"WIN {mc['home_win']:.0%}", WHITE)] + [(f"{short(r['name'])} to score {r['anytime']:.0%}", MUTED) for r in top("home")]
    al = [(f"WIN {mc['away_win']:.0%}", WHITE)] + [(f"{short(r['name'])} to score {r['anytime']:.0%}", MUTED) for r in top("away")]
    rows = lambda side: [dict(r, start=True) for r in mc["players"][side] if r["min"] >= 8][:16]
    ts = "  ".join(f"{s} {p:.0%}" for s, p in mc["top_scores"][:3])
    return {"event": event_label(pkt), "right": f"{pkt['season']}  |  {mc['sims']:,}-SIM MEAN",
            "home_name": display(pkt["home_name"]), "away_name": display(pkt["away_name"]),
            "home_abbr": pkt["home_abbr"], "away_abbr": pkt["away_abbr"], "home_color": hc, "away_color": ac,
            "home_coach": None, "away_coach": None,
            "home_score": f"{m['home_goals']:.1f}", "away_score": f"{m['away_goals']:.1f}",
            "final_label": f"DRAW {mc['draw']:.0%}", "sub_label": ts,
            "home_lines": hl, "away_lines": al, "stats": stats, "home_rows": rows("home"), "away_rows": rows("away"),
            "box_tag": "MEAN BOX", "mean": True,
            "home_form": (pkt.get("formations") or {}).get("home"), "away_form": (pkt.get("formations") or {}).get("away"),
            "footer": f"Line Bookie  •  {_comp_name(pkt)}  •  {pkt['date']}  •  BTTS {mc['btts']:.0%}  •  O2.5 {mc['over25']:.0%}",
            "footer_right": f"{pkt['home_abbr']} {m['home_goals']:.1f}  —  {pkt['away_abbr']} {m['away_goals']:.1f}"}


def card_dir(pkt):
    return CARDS_ROOT / pkt["season"] / f"{pkt['date']}_{pkt['home_abbr']}-v-{pkt['away_abbr']}"


def _save(im, pkt, kind):
    d = card_dir(pkt)
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{kind}_{datetime.now().strftime('%H%M%S')}.png"
    tmp = p.with_name(p.stem + ".tmp.png")
    im.save(tmp, "PNG")
    os.replace(tmp, p)
    C.log(f"card {p}", "cards.log")
    return str(p)


def render_coached(pkt, res, coaches):
    try:
        return {"paths": [_save(render(coached_data(pkt, res, coaches)), pkt, "coached")], "error": None}
    except Exception as e:                          # noqa: BLE001
        C.log(f"card error {type(e).__name__}: {e}", "cards.log")
        return {"paths": [], "error": f"{type(e).__name__}: {e}"}


def render_sim(pkt, mc):
    try:
        return {"paths": [_save(render(sim_data(pkt, mc)), pkt, "sim")], "error": None}
    except Exception as e:                          # noqa: BLE001
        C.log(f"card error {type(e).__name__}: {e}", "cards.log")
        return {"paths": [], "error": f"{type(e).__name__}: {e}"}
