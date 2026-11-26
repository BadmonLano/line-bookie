# -*- coding: utf-8 -*-
import json, os
from PIL import Image, ImageDraw, ImageFont

# Packet folder to read *_box.json + agent_package from and write the PNG cards into.
# --packet <dir> or CARD_OUT env; default = basketball\packets\opening_night_2026.
import sys
def _out_dir():
    if "--packet" in sys.argv:
        return os.path.abspath(sys.argv[sys.argv.index("--packet") + 1])
    if os.environ.get("CARD_OUT"):
        return os.path.abspath(os.environ["CARD_OUT"])
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "packets", "opening_night_2026")
OUT = _out_dir()
WIND = r"C:\Windows\Fonts"
_BUNDLED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "assets", "fonts")
_BUNDLED_FOR = {"ariblk.ttf": "BarlowCondensed-Black.ttf", "segoeuib.ttf": "BarlowCondensed-Bold.ttf",
                "seguisb.ttf": "BarlowCondensed-SemiBold.ttf", "segoeui.ttf": "BarlowCondensed-Medium.ttf"}
_FONTS = {}


def F(name, size):
    """Windows font when it is there; else the bundled Barlow Condensed (assets/fonts, any OS); else Pillow's default."""
    k = (name, size)
    if k not in _FONTS:
        f = None
        for p in (os.path.join(WIND, name), os.path.join(_BUNDLED, _BUNDLED_FOR.get(name, "BarlowCondensed-Medium.ttf"))):
            try:
                f = ImageFont.truetype(p, size); break
            except OSError:
                continue
        if f is None:
            try:
                f = ImageFont.load_default(size)
            except TypeError:                     # Pillow < 10.1
                f = ImageFont.load_default()
        _FONTS[k] = f
    return _FONTS[k]

BG = (10, 12, 16)
PANEL = (18, 22, 28)
PANEL2 = (24, 28, 36)
LINE = (46, 52, 62)
WHITE = (246, 247, 249)
MUTED = (156, 164, 176)
DIM = (112, 120, 132)
GOLD = (226, 192, 118)
ROW = (16, 19, 25)

GAMES = [
    {
        "key": "bos_det",
        "away_abbr": "BOS", "home_abbr": "DET",
        "away_name": "BOSTON", "home_name": "DETROIT",
        "away_color": (0, 122, 51), "home_color": (200, 16, 46),
        "tip": "3:00 PM ET", "event": "401909088",
        "rest": "Rest checked for Oct 20. Not a back-to-back. Not a third game in four nights.",
    },
    {
        "key": "phi_ny",
        "away_abbr": "PHI", "home_abbr": "NY",
        "away_name": "PHILADELPHIA", "home_name": "NEW YORK",
        "away_color": (0, 107, 182), "home_color": (245, 132, 38),
        "tip": "7:00 PM ET", "event": "401909089",
        "rest": "Rest checked for Oct 20. Not a back-to-back. Not a third game in four nights.",
    },
    {
        "key": "okc_sa",
        "away_abbr": "OKC", "home_abbr": "SA",
        "away_name": "OKLAHOMA CITY", "home_name": "SAN ANTONIO",
        "away_color": (0, 125, 197), "home_color": (196, 206, 212),
        "tip": "9:30 PM ET", "event": "401909090",
        "rest": "Rest checked for Oct 20 (sim date Oct 21 UTC). Not a back-to-back. Not a third game in four nights. No rest penalty.",
    },
]

COLS = [
    ("MIN", "min", 46, False),
    ("PTS", "pts", 46, False),
    ("REB", "reb", 42, False),
    ("AST", "ast", 42, False),
    ("STL", "stl", 40, False),
    ("BLK", "blk", 40, False),
    ("TO", "tov", 38, False),
    ("FG", "fg", 78, True),
    ("3PT", "tp", 74, True),
    ("FT", "ft", 70, True),
    ("OR", "oreb", 38, False),
    ("FL", "fl", 38, False),
]

# render_sim (menu / CLI cards): full line + team totals (2026-10-17)
COLS_SIM = [
    ("MIN", "min", 44, False),
    ("PTS", "pts", 44, False),
    ("REB", "reb", 42, False),
    ("OR", "oreb", 36, False),
    ("DR", "dreb", 36, False),
    ("AST", "ast", 40, False),
    ("STL", "stl", 38, False),
    ("BLK", "blk", 38, False),
    ("TO", "tov", 36, False),
    ("PF", "fl", 36, False),
    ("FG", "fg", 76, True),
    ("3PT", "tp", 70, True),
    ("FT", "ft", 66, True),
    ("+/-", "pm", 46, False),
]

# one raw sim run (player_runs keys only): no shooting splits in the run sample
COLS_RUN = [
    ("MIN", "min", 50, False),
    ("PTS", "pts", 50, False),
    ("REB", "reb", 50, False),
    ("AST", "ast", 50, False),
    ("STL", "stl", 46, False),
    ("BLK", "blk", 46, False),
    ("3PM", "tpm", 50, False),
    ("+/-", "pm", 54, False),
]
COLSETS = {"sim": COLS_SIM, "run": COLS_RUN}


def text(d, s, xy, font, fill, anchor="lt"):
    d.text(xy, s, font=font, fill=fill, anchor=anchor)

def wrap(d, s, font, width):
    words = s.split()
    lines, cur = [], ""
    for w in words:
        trial = w if not cur else cur + " " + w
        if d.textlength(trial, font=font) <= width:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines

def fmt_num(v):
    if v is None:
        return ""
    return f"{float(v):.1f}"

def fmt_pair(a, b):
    def one(v):
        fv = float(v)
        if abs(fv - round(fv)) < 1e-6:
            return str(int(round(fv)))
        return f"{fv:.1f}"
    return one(a) + "-" + one(b)

def row_vals(r, ints=False):
    if ints:
        n = lambda v: "" if v is None else str(int(round(float(v))))
        v = row_vals(r)
        for k in ("min", "pts", "reb", "ast", "stl", "blk", "tov", "oreb", "fl", "dreb", "tpm"):
            v[k] = n(r.get(k)) if k != "dreb" else n(float(r["dreb"]) if r.get("dreb") is not None else
                                                  float(r.get("reb") or 0) - float(r.get("oreb") or 0))
        return v
    return {
        "min": fmt_num(r["min"]),
        "pts": fmt_num(r["pts"]),
        "reb": fmt_num(r["reb"]),
        "ast": fmt_num(r["ast"]),
        "stl": fmt_num(r.get("stl")),
        "blk": fmt_num(r.get("blk")),
        "tov": fmt_num(r["tov"]),
        "fg": fmt_pair(r["fgm"], r["fga"]),
        "tp": fmt_pair(r["tpm"], r["tpa"]),
        "ft": fmt_pair(r["ftm"], r["fta"]),
        "oreb": fmt_num(r["oreb"]),
        "fl": fmt_num(r.get("fl")),
        "dreb": fmt_num(r["dreb"] if r.get("dreb") is not None else
                        (float(r.get("reb") or 0) - float(r.get("oreb") or 0))),
        "pm": fmt_pm(r.get("pm")),
        "tpm": fmt_num(r.get("tpm")),
    }


def fmt_pm(v):
    if v is None:
        return ""
    fv = float(v)
    if abs(fv - round(fv)) < 1e-6:
        return f"{int(round(fv)):+d}" if fv else "0"
    return f"{fv:+.1f}"


def team_total(rows):
    keys = ("min", "pts", "reb", "oreb", "ast", "stl", "blk", "tov", "fl", "fgm", "fga", "tpm", "tpa", "ftm", "fta")
    t = {k: sum(float(r.get(k) or 0) for r in rows) for k in keys}
    t["dreb"] = t["reb"] - t["oreb"]
    t["name"] = "TEAM"
    t["pm"] = None
    return t

def names(items, side):
    if not items:
        return "Nobody ruled out" if side == "out" else "none"
    out = []
    for it in items:
        if isinstance(it, dict):
            out.append(it.get("name") or "?")
        else:
            out.append(str(it))
    return ", ".join(out)

def chip(d, box, label, value):
    d.rounded_rectangle(box, radius=14, fill=PANEL2, outline=LINE, width=2)
    x1, y1, x2, y2 = box
    cx = (x1 + x2) / 2
    text(d, label, (cx, y1 + 12), F("segoeui.ttf", 16), DIM, anchor="mt")
    text(d, value, (cx, y1 + 34), F("segoeuib.ttf", 28), WHITE, anchor="mt")

def table(d, x, y, w, title, color, rows, tag="COACHED GAME", cols=None, totals=False, top=9):
    cols = cols or COLS
    text(d, title, (x, y), F("segoeuib.ttf", 22), color, anchor="lt")
    text(d, tag, (x + 150, y + 4), F("segoeui.ttf", 14), GOLD, anchor="lt")
    rights = []
    cursor = x + w
    for lab, key, width, _shoot in reversed(cols):
        rights.append((cursor, lab, key, width))
        cursor -= width
    name_right = cursor - 8
    y += 30
    for cursor, lab, key, width in rights:
        text(d, lab, (cursor, y), F("segoeuib.ttf", 12), DIM, anchor="rt")
    y += 18
    d.rectangle((x, y, x + w, y + 3), fill=color)
    y += 8
    f_num = F("segoeui.ttf", 15)
    f_pts = F("segoeuib.ttf", 15)
    # one played game: whole numbers (MIN rounded); Monte Carlo averages keep one decimal
    ints = bool(rows) and all(abs(float(r.get(k) or 0) - round(float(r.get(k) or 0))) < 1e-6
                              for r in rows for k in ("pts", "reb", "ast", "fgm", "fga"))
    for i, r in enumerate(rows[:top]):
        vals = row_vals(r, ints)
        if i % 2 == 0:
            d.rectangle((x - 6, y - 2, x + w + 6, y + 22), fill=ROW)
        size = 16
        fnt = F("seguisb.ttf", size)
        while d.textlength(r["name"], font=fnt) > (name_right - x) and size > 12:
            size -= 1
            fnt = F("seguisb.ttf", size)
        text(d, r["name"], (x, y), fnt, WHITE, anchor="lt")
        for cursor, lab, key, width in rights:
            font = f_pts if key == "pts" else f_num
            fill = WHITE if key == "pts" else MUTED
            text(d, vals[key], (cursor, y), font, fill, anchor="rt")
        y += 26
    if totals and rows:
        t = team_total(rows)
        vals = row_vals(t, ints)
        # shooting pairs as whole numbers so 37.1-89.8 style averages don't overrun the column
        for key, m, a in (("fg", "fgm", "fga"), ("tp", "tpm", "tpa"), ("ft", "ftm", "fta")):
            vals[key] = f"{round(t[m])}-{round(t[a])}"
        d.rectangle((x, y - 1, x + w, y), fill=LINE)
        y += 4
        text(d, "TEAM", (x, y), F("segoeuib.ttf", 15), color, anchor="lt")
        pct = lambda m, a: f"{100 * m / a:.0f}%" if a else ""
        text(d, f"FG {pct(t['fgm'], t['fga'])}  3P {pct(t['tpm'], t['tpa'])}  FT {pct(t['ftm'], t['fta'])}",
             (x + 70, y + 2), F("segoeui.ttf", 13), DIM, anchor="lt")
        for cursor, lab, key, width in rights:
            if key == "min":
                continue
            text(d, vals[key], (cursor, y), F("segoeuib.ttf", 15), WHITE, anchor="rt")
        y += 24
    return y


def quarter_strip(d, x, y, w, c):
    """Line score: AWAY / HOME by quarter (+OT), total. Monte Carlo = averages."""
    q = c.get("quarters") or []
    if not q:
        return y
    ints = bool(c.get("quarters_ints"))
    reg, extra = q[:4], (q[4:] if ints else [])
    ot = c.get("ot") or {}
    labs = [f"Q{i + 1}" for i in range(len(reg))] + (["OT" if len(extra) == 1 else f"OT{i + 1}" for i in range(len(extra))])
    # 2026-11-12: always an OT column so Q1-Q4 + OT = T. With a total in `finals`, OT is the residual
    # (MC: the per-sim OT points averaged over ALL sims, OT-less sims counting 0); otherwise ot[side] or 0.
    use_mc_ot = not extra
    if use_mc_ot:
        labs.append("OT")
    labs.append("T")
    f = (lambda v: str(int(v))) if ints else (lambda v: f"{float(v):.1f}")
    d.rounded_rectangle((x, y, x + w, y + 86), radius=12, fill=PANEL, outline=LINE, width=2)
    text(d, "BY QUARTER" + ("" if ints else " (SIM AVERAGE)"), (x + 20, y + 10), F("segoeuib.ttf", 13), GOLD)
    if (not ints) and (ot.get("share") or 0) > 0:
        text(d, f"OT in {ot['share'] * 100:.1f}% of sims", (x + 260, y + 11), F("segoeui.ttf", 12), DIM)
    colw = 74
    right0 = x + w - 20 - colw * (len(labs) - 1)
    for i, lab in enumerate(labs):
        text(d, lab, (right0 + i * colw, y + 10), F("segoeuib.ttf", 12), DIM, anchor="rt")
    for j, side in enumerate(("away", "home")):
        yy = y + 30 + j * 26
        text(d, c[side + "_abbr"], (x + 20, yy), F("segoeuib.ttf", 16), team_color(c[side + "_abbr"]))
        vals = [r[side] for r in reg] + [r[side] for r in extra]
        fin = (c.get("finals") or {}).get(side)
        if use_mc_ot:
            vals.append(max(0, (float(fin) - sum(float(v) for v in vals))) if fin is not None else (ot.get(side) or 0))
        tot = fin if fin is not None else sum(float(v) for v in vals)
        for i, v in enumerate(vals + [tot]):
            fnt = F("segoeuib.ttf", 16) if i == len(vals) else F("segoeui.ttf", 16)
            text(d, f(v), (right0 + i * colw, yy), fnt, WHITE, anchor="rt")
    return y + 86

def render(meta):
    blob = json.load(open(os.path.join(OUT, meta["key"] + "_box.json"), encoding="utf-8"))
    W, H = 1080, 1350
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, W // 2, 8), fill=meta["away_color"])
    d.rectangle((W // 2, 0, W, 8), fill=meta["home_color"])
    text(d, "OPENING NIGHT", (48, 28), F("ariblk.ttf", 26), GOLD)
    text(d, "2026-27  |  REGULAR SEASON", (W - 48, 32), F("segoeui.ttf", 18), DIM, anchor="rt")
    text(d, "TUESDAY, OCTOBER 20, 2026", (48, 64), F("seguisb.ttf", 24), WHITE)
    text(d, meta["tip"], (W - 48, 60), F("segoeuib.ttf", 28), GOLD, anchor="rt")

    away, home = meta["away_name"], meta["home_name"]
    team_size = 42
    f_team = F("ariblk.ttf", team_size)
    f_at = F("segoeui.ttf", 24)
    at = "  @  "
    while team_size > 26:
        aw = d.textlength(away, font=f_team)
        hw = d.textlength(home, font=f_team)
        atw = d.textlength(at, font=f_at)
        if aw + atw + hw <= W - 96:
            break
        team_size -= 2
        f_team = F("ariblk.ttf", team_size)
    aw = d.textlength(away, font=f_team)
    hw = d.textlength(home, font=f_team)
    atw = d.textlength(at, font=f_at)
    x = (W - (aw + atw + hw)) / 2
    y = 108
    text(d, away, (x, y), f_team, meta["away_color"])
    text(d, at, (x + aw, y + 10), f_at, DIM)
    text(d, home, (x + aw + atw, y), f_team, meta["home_color"])

    pkg_path = os.path.join(OUT, "agent_package_20260930.json")
    pkg = json.load(open(pkg_path, encoding="utf-8"))
    grow = next(g for g in pkg["games"] if g["key"] == meta["key"])
    exp = grow["expectation_500"]
    cg = grow.get("coached_game")
    if not cg or cg.get("away_score") is None or cg.get("home_score") is None:
        raise SystemExit("no coached score for " + meta["key"])
    text(d, "Gork coaches " + meta["away_name"].title() + " (away)", (48, 158), F("segoeuib.ttf", 18), meta["away_color"])
    text(d, "Grok coaches " + meta["home_name"].title() + " (home)", (W - 48, 158), F("segoeuib.ttf", 18), meta["home_color"], anchor="rt")
    fs = F("ariblk.ttf", 52)
    text(d, f"{float(exp['away_mean']):.1f}", (220, 196), fs, WHITE, anchor="mt")
    text(d, f"{float(exp['home_mean']):.1f}", (860, 196), fs, WHITE, anchor="mt")
    text(d, "500-SIM MEAN", (540, 188), F("segoeuib.ttf", 16), GOLD, anchor="mt")
    text(d, "sim expectation", (540, 208), F("segoeui.ttf", 13), DIM, anchor="mt")
    text(d, meta["away_abbr"], (220, 248), F("segoeuib.ttf", 18), meta["away_color"], anchor="mt")
    text(d, meta["home_abbr"], (860, 248), F("segoeuib.ttf", 18), meta["home_color"], anchor="mt")
    fc = F("ariblk.ttf", 40)
    text(d, str(int(cg["away_score"])), (220, 292), fc, WHITE, anchor="mt")
    text(d, str(int(cg["home_score"])), (860, 292), fc, WHITE, anchor="mt")
    text(d, "ONE COACHED GAME", (540, 278), F("segoeuib.ttf", 16), GOLD, anchor="mt")
    text(d, "Grok home, Gork away", (540, 298), F("segoeui.ttf", 13), DIM, anchor="mt")

    m = float(blob["margin_mean"])
    if m >= 0:
        margin = f"{meta['home_abbr']} +{m:.1f}"
    else:
        margin = f"{meta['away_abbr']} +{abs(m):.1f}"
    gap = 14
    cw = (W - 96 - 2 * gap) / 3
    y = 348
    x0 = 48
    for i, (lab, val) in enumerate((("500 MARGIN", margin), ("500 TOTAL", f"{float(exp['total_mean']):.1f}"), ("500 POSS", str(exp["possessions"])))):
        box = (x0 + i * (cw + gap), y, x0 + i * (cw + gap) + cw, y + 84)
        chip(d, box, lab, val)

    home_abbr = meta["home_abbr"]
    away_abbr = meta["away_abbr"]
    outs = []
    for nm in (names(blob["away_out"], "out"),):
        pass
    ao = blob["away_out"] or []
    ho = blob["home_out"] or []
    if not ao and not ho:
        out_s = "Nobody ruled out"
    else:
        bits = []
        if ao:
            bits.append(f"{names(ao, 'out')} ({away_abbr})")
        if ho:
            bits.append(f"{names(ho, 'out')} ({home_abbr})")
        out_s = "; ".join(bits) + " out"
    dtd_bits = []
    if blob["away_dtd"]:
        dtd_bits.append(f"{names(blob['away_dtd'], 'dtd')} ({away_abbr})")
    if blob["home_dtd"]:
        dtd_bits.append(f"{names(blob['home_dtd'], 'dtd')} ({home_abbr})")
    dtd_s = "Kept: " + "; ".join(dtd_bits) if dtd_bits else "No day-to-day tags kept"

    panel = (48, 448, W - 48, 586)
    d.rounded_rectangle(panel, radius=16, fill=PANEL, outline=LINE, width=2)
    text(d, "OFF THE FLOOR", (68, 460), F("segoeuib.ttf", 14), GOLD)
    text(d, out_s, (68, 480), F("seguisb.ttf", 20), WHITE)
    text(d, "DAY-TO-DAY, STILL PLAYING", (68, 510), F("segoeuib.ttf", 14), DIM)
    yy = 530
    for ln in wrap(d, dtd_s, F("segoeui.ttf", 15), W - 140)[:2]:
        text(d, ln, (68, yy), F("segoeui.ttf", 15), MUTED)
        yy += 18
    for ln in wrap(d, meta["rest"], F("segoeui.ttf", 14), W - 140)[:1]:
        text(d, ln, (68, 566), F("segoeui.ttf", 14), DIM)

    if len(cg.get("lines_home") or []) < 8 or len(cg.get("lines_away") or []) < 8:
        raise SystemExit("coached player box missing or too short for " + meta["key"])
    text(d, "TOP 9 BY POINTS | ONE COACHED GAME", (48, 600), F("segoeuib.ttf", 16), GOLD)
    text(d, "NOT THE 500-SIM BOX", (W - 48, 600), F("segoeui.ttf", 14), DIM, anchor="rt")
    y = table(d, 48, 626, W - 96, meta["away_abbr"], meta["away_color"], cg["lines_away"])
    y += 8
    table(d, 48, y, W - 96, meta["home_abbr"], meta["home_color"], cg["lines_home"])

    d.rectangle((48, 1260, W - 48, 1262), fill=LINE)
    n = blob["n"]
    text(d, f"{n}-SIM MEAN is the expectation. ONE COACHED GAME is a single Grok/Gork game.",
         (48, 1268), F("segoeui.ttf", 14), DIM)
    text(d, "event " + meta["event"], (W - 48, 1272), F("segoeui.ttf", 15), DIM, anchor="rt")
    note = "Player table is the one coached game, Grok coaching the home team and Gork the away team. STL, BLK, and FL are counted in that game when the file has a rate. Blank means no rate. Not the 500-sim box."
    yy = 1298
    for ln in wrap(d, note, F("segoeui.ttf", 14), W - 96)[:2]:
        text(d, ln, (48, yy), F("segoeui.ttf", 14), (90, 96, 106))
        yy += 18
    path = os.path.join(OUT, meta["key"] + ".png")
    im.save(path, "PNG")
    print(path, im.size)

# ── any game (2026-10-17 menu): one self-contained dict in, one PNG out ───────────────────
TEAM_COLORS = {
    "ATL": (225, 68, 52), "BOS": (0, 122, 51), "BKN": (200, 200, 200), "CHA": (29, 17, 96),
    "CHI": (206, 17, 65), "CLE": (134, 0, 56), "DAL": (0, 83, 188), "DEN": (254, 197, 36),
    "DET": (200, 16, 46), "GS": (255, 199, 44), "HOU": (206, 17, 65), "IND": (253, 187, 48),
    "LAC": (200, 16, 46), "LAL": (253, 185, 39), "MEM": (93, 118, 169), "MIA": (152, 0, 46),
    "MIL": (0, 71, 27), "MIN": (35, 97, 146), "NO": (180, 151, 90), "NY": (245, 132, 38),
    "OKC": (0, 125, 197), "ORL": (0, 125, 197), "PHI": (0, 107, 182), "PHX": (229, 95, 32),
    "POR": (224, 58, 62), "SAC": (91, 43, 130), "SA": (196, 206, 212), "TOR": (206, 17, 65),
    "UTAH": (117, 59, 189), "WSH": (227, 24, 55)}


def team_color(abbr):
    try:
        import teamabbr as TA
        for k, v in TEAM_COLORS.items():
            if TA.same(k, abbr):
                return v
    except Exception:                               # noqa: BLE001
        pass
    return TEAM_COLORS.get(str(abbr).upper(), (180, 180, 180))


def render_sim(c, path):
    """c: title, subtitle, date_line, tip, away_name, home_name, away_abbr, home_abbr,
    away_mean, home_mean, margin_mean, total_mean, poss, win_home, n, away_out, home_out,
    away_dtd, home_dtd, rest, lines_away, lines_home, box_tag, footer, flags (list)."""
    ac, hc = team_color(c["away_abbr"]), team_color(c["home_abbr"])
    W = 1080
    tl = list(c.get("timeline") or [])
    H = 1490 + (34 + 19 * len(tl) if tl else 0)
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, W // 2, 8), fill=ac)
    d.rectangle((W // 2, 0, W, 8), fill=hc)
    title = c.get("title") or "LINE BOOKIE SIM"
    text(d, title, (48, 28), F("ariblk.ttf", 26), GOLD)
    sub, ss = c.get("subtitle") or "", 18
    room = W - 48 - (48 + d.textlength(title, font=F("ariblk.ttf", 26)) + 24)
    while ss > 11 and d.textlength(sub, font=F("segoeui.ttf", ss)) > room:
        ss -= 1
    text(d, sub, (W - 48, 32 + (18 - ss) // 2), F("segoeui.ttf", ss), DIM, anchor="rt")
    text(d, c.get("date_line") or "", (48, 64), F("seguisb.ttf", 24), WHITE)
    text(d, c.get("tip") or "", (W - 48, 60), F("segoeuib.ttf", 28), GOLD, anchor="rt")
    away, home = c["away_name"].upper(), c["home_name"].upper()
    team_size, at = 42, "  @  "
    f_team, f_at = F("ariblk.ttf", team_size), F("segoeui.ttf", 24)
    while team_size > 26:
        if d.textlength(away, font=f_team) + d.textlength(at, font=f_at) + d.textlength(home, font=f_team) <= W - 96:
            break
        team_size -= 2
        f_team = F("ariblk.ttf", team_size)
    aw, hw, atw = d.textlength(away, font=f_team), d.textlength(home, font=f_team), d.textlength(at, font=f_at)
    x = (W - (aw + atw + hw)) / 2
    text(d, away, (x, 108), f_team, ac)
    text(d, at, (x + aw, 118), f_at, DIM)
    text(d, home, (x + aw + atw, 108), f_team, hc)
    fs = F("ariblk.ttf", 56)
    # sideline / bench coach tags (Sep 30 "ONE COACHED GAME" style): "GORK - AWAY COACH - grok-4.7" over each score
    ct = c.get("coach_tags") or {}
    if ct.get("away"):
        text(d, ct["away"], (48, 164), F("segoeuib.ttf", 17), ac)
    if ct.get("home"):
        text(d, ct["home"], (W - 48, 164), F("segoeuib.ttf", 17), hc, anchor="rt")
    hl = c.get("headline")   # 2026-11-12: coached card headline = one coached game's INTEGER final
    if hl:
        text(d, str(int(hl["away"])), (220, 190), fs, WHITE, anchor="mt")
        text(d, str(int(hl["home"])), (860, 190), fs, WHITE, anchor="mt")
    else:
        text(d, f"{float(c['away_mean']):.1f}", (220, 190), fs, WHITE, anchor="mt")
        text(d, f"{float(c['home_mean']):.1f}", (860, 190), fs, WHITE, anchor="mt")
    text(d, c.get("center_label") or f"avg of {c['n']} sims", (540, 196), F("segoeuib.ttf", 16), GOLD, anchor="mt")
    text(d, c.get("center_sub") or "sim expectation", (540, 218), F("segoeui.ttf", 13), DIM, anchor="mt")
    if c.get("avg_line"):
        text(d, c["avg_line"], (540, 278), F("segoeuib.ttf", 14), MUTED, anchor="mt")
    text(d, c["away_abbr"], (220, 256), F("segoeuib.ttf", 18), ac, anchor="mt")
    text(d, c["home_abbr"], (860, 256), F("segoeuib.ttf", 18), hc, anchor="mt")
    m = float(c["margin_mean"])
    margin = f"{c['home_abbr']} +{m:.1f}" if m >= 0 else f"{c['away_abbr']} +{abs(m):.1f}"
    wp = float(c.get("win_home") or 0.0)
    wl = f"{c['home_abbr']} {wp * 100:.0f}%" if wp >= 0.5 else f"{c['away_abbr']} {(1 - wp) * 100:.0f}%"
    gap, y, x0 = 14, 300, 48
    cw = (W - 96 - 3 * gap) / 4
    cp = c.get("chip_prefix") or ""
    chips = c.get("chips") or ((cp + "WIN", wl), (cp + "MARGIN", margin), (cp + "TOTAL", f"{float(c['total_mean']):.1f}"),
                               ("POSS", str(c.get("poss") or "")))
    for i, (lab, val) in enumerate(chips[:4]):
        chip(d, (x0 + i * (cw + gap), y, x0 + i * (cw + gap) + cw, y + 84), lab, val)
    ao, ho = c.get("away_out") or [], c.get("home_out") or []
    bits = ([f"{names(ao, 'out')} ({c['away_abbr']})"] if ao else []) + ([f"{names(ho, 'out')} ({c['home_abbr']})"] if ho else [])
    out_s = "; ".join(bits) + " out" if bits else "Nobody ruled out"
    db = ([f"{names(c.get('away_dtd'), 'dtd')} ({c['away_abbr']})"] if c.get("away_dtd") else []) + \
         ([f"{names(c.get('home_dtd'), 'dtd')} ({c['home_abbr']})"] if c.get("home_dtd") else [])
    dtd_s = "Kept: " + "; ".join(db) if db else "No day-to-day tags kept"
    d.rounded_rectangle((48, 400, W - 48, 586), radius=16, fill=PANEL, outline=LINE, width=2)
    text(d, "OFF THE FLOOR", (68, 412), F("segoeuib.ttf", 14), GOLD)
    yy = 432
    for ln in wrap(d, out_s, F("seguisb.ttf", 18), W - 140)[:2]:
        text(d, ln, (68, yy), F("seguisb.ttf", 18), WHITE); yy += 22
    text(d, "DAY-TO-DAY, STILL PLAYING", (68, 482), F("segoeuib.ttf", 14), DIM)
    yy = 500
    for ln in wrap(d, dtd_s, F("segoeui.ttf", 15), W - 140)[:2]:
        text(d, ln, (68, yy), F("segoeui.ttf", 15), MUTED); yy += 18
    for ln in wrap(d, c.get("rest") or "", F("segoeui.ttf", 14), W - 140)[:1]:
        text(d, ln, (68, 542), F("segoeui.ttf", 14), DIM)
    fl = c.get("flags") or []
    if fl:
        text(d, ("DATA FLAGS: " + "; ".join(fl))[:120], (68, 562), F("segoeuib.ttf", 14), (230, 120, 90))
    tag = c.get("box_tag") or f"{c['n']}-SIM AVERAGE"
    y = quarter_strip(d, 48, 598, W - 96, c) + 12
    text(d, f"TOP 9 BY POINTS (TEAM ROW = FULL ROTATION) | {tag}", (48, y), F("segoeuib.ttf", 16), GOLD)
    cols = COLSETS.get(c.get("cols") or "sim", COLS_SIM)
    st = c.get("side_tags") or {}
    y = table(d, 48, y + 26, W - 96, c["away_abbr"], ac, sorted(c["lines_away"], key=lambda r: -float(r["pts"] or 0)),
              st.get("away") or tag, cols=cols, totals=True)
    y += 8
    y = table(d, 48, y, W - 96, c["home_abbr"], hc, sorted(c["lines_home"], key=lambda r: -float(r["pts"] or 0)),
              st.get("home") or tag, cols=cols, totals=True)
    if tl:
        y += 6
        text(d, c.get("timeline_title") or "COACHING LOG", (48, y), F("segoeuib.ttf", 15), GOLD); y += 22
        for ln in tl:
            col = (230, 120, 90) if "FAIL" in ln else MUTED
            text(d, ln[:150], (48, y), F("segoeui.ttf", 13), col); y += 19
    fy = max(y + 10, H - (112 if c.get("coach_line") else 90))
    d.rectangle((48, fy, W - 48, fy + 2), fill=LINE)
    yy = fy + 12
    if c.get("coach_line"):
        for ln in wrap(d, c["coach_line"], F("segoeuib.ttf", 14), W - 96 - (200 if c.get("footer_right") else 0))[:2]:
            text(d, ln, (48, yy), F("segoeuib.ttf", 14), GOLD); yy += 18
    if c.get("footer_right"):
        text(d, c["footer_right"], (W - 48, fy + 12), F("segoeuib.ttf", 16), WHITE, anchor="rt")
    for ln in wrap(d, c.get("footer") or "Sim expectation.", F("segoeui.ttf", 14), W - 96 - (200 if c.get("footer_right") else 0))[:3]:
        text(d, ln, (48, yy), F("segoeui.ttf", 14), DIM); yy += 18
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    im.save(path, "PNG")
    return path


if __name__ == "__main__":
    for g in GAMES:
        render(g)
