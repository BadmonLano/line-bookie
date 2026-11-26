# -*- coding: utf-8 -*-
r"""
coached_card.py - Opening-Night-style PNG card for every coached game (2026-10-17).

Called from gameflow._finish (menu and basketball.py CLI both go through it). Never raises:
render_coached() returns {"paths": [...], "dir": ..., "error": None|str}.

Layout (1080x1350, dark): event label (OPENING NIGHT / HOME OPENER / NBA CUP / PLAYOFFS /
RING NIGHT / REGULAR SEASON) top left, '<season>  |  COACHED GAME' top right, CITY @ CITY,
coach labels (Grok/Gork, away/home from the coin-flip sides), big final scores with the Line
Bookie logo between them, FINAL, a Q1-Q4 (+OT) line score, then both player boxes
(MIN PTS REB AST STL BLK TO FG 3PT FT OR PF) with TEAM totals rows, and a footer.
If both boxes do not fit on one page the card splits: page 1 = away box, page 2 = home box.

Saved to basketball\packets\cards\<season>\<date>_<AWAY>@<HOME>\coached_<HHMMSS>[_p2].png
(BB_CARDS_DIR overrides the root, used by diag tests). Each save is logged to logs\cards.log.
Fonts: line bookie\assets\fonts\BarlowCondensed-*.ttf (OFL), falling back to Segoe/Arial.
"""
import os
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent            # basketball\micro
BASE = HERE.parent                                # basketball
LB = BASE.parent                                  # line bookie
ASSETS = LB / "assets"
LOGO = ASSETS / "line_bookie_logo.png"
CARDS_ROOT = Path(os.environ.get("BB_CARDS_DIR") or (BASE / "packets" / "cards"))
LOG_FILE = Path(os.environ.get("BB_CARDS_LOG") or (BASE / "logs" / "cards.log"))

W, H = 1080, 1350
BG = (9, 11, 15)
PANEL = (18, 22, 29)
ROW = (15, 19, 25)
LINE = (48, 55, 66)
WHITE = (246, 247, 249)
MUTED = (156, 164, 176)
DIM = (105, 114, 127)
GOLD = (226, 192, 118)

_FONT_FILES = {"black": "BarlowCondensed-Black.ttf", "bold": "BarlowCondensed-Bold.ttf",
               "semi": "BarlowCondensed-SemiBold.ttf", "med": "BarlowCondensed-Medium.ttf",
               "reg": "BarlowCondensed-Regular.ttf"}
_FALLBACK = {"black": ("ariblk.ttf", 0.80), "bold": ("segoeuib.ttf", 0.86), "semi": ("seguisb.ttf", 0.86),
             "med": ("segoeui.ttf", 0.86), "reg": ("segoeui.ttf", 0.86)}
_FONT_DIRS = [ASSETS / "fonts", Path("/usr/share/fonts/truetype/sand-box/google/Barlow Condensed")]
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
    if f is None:                                   # condensed font missing: scale a wide one down
        name, sc = _FALLBACK[kind]
        for d in (Path(r"C:\Windows\Fonts"),):
            p = d / name
            if p.exists():
                f = ImageFont.truetype(str(p), max(8, int(size * sc))); break
    if f is None:
        try:
            f = ImageFont.load_default(size)
        except TypeError:
            f = ImageFont.load_default()
    _cache[k] = f
    return _cache[k]


def t(d, s, xy, f, fill=WHITE, anchor="lt"):
    d.text(xy, str(s), font=f, fill=fill, anchor=anchor)


def log(msg):
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [cards] {msg}\n")
    except OSError:
        pass


def team_color(abbr):
    try:
        import cards as C
        return C.team_color(abbr)
    except Exception:                               # noqa: BLE001
        return (180, 180, 180)


def city(name, abbr):
    n = str(name or abbr or "").strip()
    for nick in (" Trail Blazers", " 76ers"):
        if n.endswith(nick):
            return n[: -len(nick)].upper()
    return (n.rsplit(" ", 1)[0] if " " in n else n).upper()


COLS = [("MIN", "min", 52), ("PTS", "pts", 50), ("REB", "reb", 48), ("AST", "ast", 48), ("STL", "stl", 44),
        ("BLK", "blk", 44), ("TO", "tov", 42), ("FG", "fg", 78), ("3PT", "tp", 72), ("FT", "ft", 70),
        ("OR", "oreb", 44), ("PF", "pf", 44)]
FAT_COL = ("FAT", "fat", 46)


def _cols():
    try:
        import bb_load as BL
        return COLS + [FAT_COL] if BL.meter_on() else COLS
    except Exception:                                   # noqa: BLE001
        return COLS


def _add_fat(lines, day):
    """end-of-game fatigue meter per player: pre-game load + in-game fill by his minutes."""
    try:
        import bb_load as BL
        if not BL.meter_on():
            return lines
        out = []
        for r in lines or []:
            r = dict(r)
            L = BL.player_load(r.get("name"), day) if day else None
            if L and float(r.get("min") or 0) > 0.05:
                r["fat"] = BL.live(L["meter"], L["rate"], float(r.get("min") or 0))
            out.append(r)
        return out
    except Exception:                                   # noqa: BLE001
        return lines


def _i(v):
    try:
        return int(round(float(v or 0)))
    except (TypeError, ValueError):
        return 0


def row_vals(r):
    pf = r.get("pf", r.get("fl"))
    return {"min": str(_i(r.get("min"))), "pts": str(_i(r.get("pts"))), "reb": str(_i(r.get("reb"))),
            "ast": str(_i(r.get("ast"))), "stl": str(_i(r.get("stl"))), "blk": str(_i(r.get("blk"))),
            "tov": str(_i(r.get("tov"))), "oreb": str(_i(r.get("oreb"))), "pf": str(_i(pf)),
            "fg": f"{_i(r.get('fgm'))}-{_i(r.get('fga'))}", "tp": f"{_i(r.get('tpm'))}-{_i(r.get('tpa'))}",
            "ft": f"{_i(r.get('ftm'))}-{_i(r.get('fta'))}",
            "fat": (str(_i(r.get("fat"))) if r.get("fat") is not None else "-")}


def totals(rows):
    keys = ("min", "pts", "reb", "ast", "stl", "blk", "tov", "oreb", "fgm", "fga", "tpm", "tpa", "ftm", "fta")
    tt = {k: (round(sum(float(r.get(k) or 0) for r in rows)) if k == "min" else sum(_i(r.get(k)) for r in rows))
          for k in keys}
    tt["pf"] = sum(_i(r.get("pf", r.get("fl"))) for r in rows)
    return tt


def played(rows):
    return [r for r in (rows or []) if float(r.get("min") or 0) > 0.05]


def draw_table(d, x, y, w, abbr, color, rows, tag, rh=31, fs=18):
    t(d, abbr, (x, y), font("bold", 27), color)
    t(d, tag, (x + 8 + d.textlength(abbr, font=font("bold", 27)) + 14, y + 6), font("med", 17), GOLD)
    y += 37
    rights, cur = [], x + w
    for lab, key, cw in reversed(_cols()):
        rights.append((cur, lab, key)); cur -= cw
    name_right = cur - 14
    for right, lab, _k in rights:
        t(d, lab, (right, y), font("bold", 15), DIM, "rt")
    y += 25
    d.rectangle((x, y, x + w, y + 3), fill=color)
    y += 10
    f_num, f_pts = font("med", fs), font("bold", fs)
    for i, r in enumerate(rows):
        if i % 2 == 0:
            d.rectangle((x - 6, y - 3, x + w + 6, y + rh - 4), fill=ROW)
        name, size = str(r.get("name") or ""), fs + 2
        fn = font("semi", size)
        while d.textlength(name, font=fn) > name_right - x and size > 13:
            size -= 1; fn = font("semi", size)
        t(d, name, (x, y), fn, WHITE)
        v = row_vals(r)
        for right, lab, key in rights:
            t(d, v[key], (right, y), f_pts if key == "pts" else f_num, WHITE if key == "pts" else MUTED, "rt")
        y += rh
    tt = totals(rows)
    d.rectangle((x, y - 2, x + w, y - 1), fill=LINE)
    y += 4
    t(d, "TEAM", (x, y), font("bold", fs + 1), color)
    pct = lambda m, a: f"{100 * m / a:.0f}%" if a else "-"
    t(d, f"FG {pct(tt['fgm'], tt['fga'])}   3P {pct(tt['tpm'], tt['tpa'])}   FT {pct(tt['ftm'], tt['fta'])}",
      (x + 62, y + 3), font("med", 15), DIM)
    v = row_vals(tt)
    for right, lab, key in rights:
        t(d, v[key], (right, y), font("bold", fs), WHITE, "rt")
    return y + rh


def _logo(im, cx, y, size):
    try:
        lg = Image.open(LOGO).convert("RGB")
        s = min(lg.size)
        lg = lg.crop(((lg.width - s) // 2, (lg.height - s) // 2, (lg.width + s) // 2, (lg.height + s) // 2))
        lg = lg.resize((size, size), Image.LANCZOS)
        mask = Image.new("L", (size, size), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius=size // 7, fill=255)
        x = int(cx - size / 2)
        im.paste(lg, (x, y), mask)
        ImageDraw.Draw(im).rounded_rectangle((x - 1, y - 1, x + size, y + size), radius=size // 7,
                                             outline=LINE, width=2)
        return True
    except Exception:                               # noqa: BLE001
        return False


def line_score(d, y, c):
    q = c.get("quarters") or []
    if not q:
        return y
    labs = [f"Q{i + 1}" for i in range(min(4, len(q)))]
    ots = q[4:]
    if len(ots) == 1:
        labs.append("OT")
    elif 1 < len(ots) <= 3:
        labs += [f"OT{i + 1}" for i in range(len(ots))]
    elif len(ots) > 3:
        labs.append(f"{len(ots)}OT")
    labs.append("T")
    colw, namew = 64, 90
    pw = namew + colw * len(labs) + 40
    x0 = (W - pw) // 2
    d.rounded_rectangle((x0, y, x0 + pw, y + 86), radius=12, fill=PANEL, outline=LINE, width=2)
    r0 = x0 + 20 + namew + colw
    for i, lab in enumerate(labs):
        t(d, lab, (r0 + i * colw - 8, y + 10), font("bold", 15), DIM, "rt")
    for j, side in enumerate(("away", "home")):
        yy = y + 32 + j * 26
        t(d, c[side + "_abbr"], (x0 + 20, yy), font("bold", 20), c[side + "_color"])
        vals = [r.get(side, 0) for r in q[:4]]
        if len(ots) <= 3:
            vals += [r.get(side, 0) for r in ots]
        else:
            vals.append(sum(r.get(side, 0) for r in ots))
        vals.append(c[side + "_score"])
        for i, v in enumerate(vals):
            last = i == len(vals) - 1
            t(d, str(_i(v)), (r0 + i * colw - 8, yy), font("bold" if last else "med", 20),
              WHITE if last else MUTED, "rt")
    return y + 86


def _header(im, d, c, page, pages):
    ac, hc = c["away_color"], c["home_color"]
    d.rectangle((0, 0, W // 2, 8), fill=ac)
    d.rectangle((W // 2, 0, W, 8), fill=hc)
    t(d, c["event"], (48, 32), font("black", 31), GOLD)
    right = f"{c['season']}  |  COACHED GAME" + (f"  |  {page}/{pages}" if pages > 1 else "")
    t(d, right, (W - 48, 38), font("med", 22), DIM, "rt")
    if c.get("rules_alert"):
        t(d, "RULES ALERT: " + str(c["rules_alert"])[:58], (W - 48, 66), font("semi", 16), GOLD, "rt")
    away, home, at = c["away_city"], c["home_city"], "  @  "
    sz = 58
    while sz > 36:
        ftm, fat = font("black", sz), font("med", 34)
        if d.textlength(away, font=ftm) + d.textlength(at, font=fat) + d.textlength(home, font=ftm) <= W - 96:
            break
        sz -= 2
    ftm, fat = font("black", sz), font("med", 34)
    aw, atw, hw = d.textlength(away, font=ftm), d.textlength(at, font=fat), d.textlength(home, font=ftm)
    x = (W - aw - atw - hw) / 2
    t(d, away, (x, 92), ftm, ac)
    t(d, at, (x + aw, 92 + (sz - 34) * 0.55), fat, DIM)
    t(d, home, (x + aw + atw, 92), ftm, hc)
    t(d, f"{c['away_abbr']} COACHED BY {c['away_coach'].upper()}", (48, 176), font("bold", 20), ac)
    t(d, f"{c['home_abbr']} COACHED BY {c['home_coach'].upper()}", (W - 48, 176), font("bold", 20), hc, "rt")
    t(d, str(c["away_score"]), (230, 200), font("black", 140), WHITE, "mt")
    t(d, str(c["home_score"]), (850, 200), font("black", 140), WHITE, "mt")
    t(d, c["away_abbr"], (230, 344), font("bold", 29), ac, "mt")
    t(d, c["home_abbr"], (850, 344), font("bold", 29), hc, "mt")
    has_logo = _logo(im, 540, 178, 104)
    fy = 292 if has_logo else 262
    t(d, c["final_label"], (540, fy), font("bold", 22), GOLD, "mt")
    t(d, "ONE COACHED GAME", (540, fy + 26), font("med", 18), DIM, "mt")
    return line_score(d, 386, c)


def _footer(d, c):
    d.rectangle((48, 1282, W - 48, 1284), fill=LINE)
    t(d, c["footer"], (48, 1295), font("med", 18), DIM)
    t(d, f"{c['away_abbr']} {c['away_score']}  —  {c['home_abbr']} {c['home_score']}", (W - 48, 1294),
      font("bold", 20), WHITE, "rt")
    if c.get("refs"):                                   # 2026-10-20: tonight's crew (official.nba.com)
        t(d, "REFS: " + "  •  ".join(c["refs"]), (48, 1320), font("med", 18), DIM)


def _fits(n_rows, rh):
    # per box: title 37 + header 25 + bar 10 + rows + totals row
    return lambda top: top + n_rows * rh + 2 * (72 + rh) + 14 <= 1272


def render_pages(c):
    """-> list of PIL images (1 or 2 pages)."""
    ra, rh_ = played(c["lines_away"]), played(c["lines_home"])
    n = len(ra) + len(rh_)
    top = 486
    for rh, fs in ((31, 18), (28, 17)):
        if _fits(n, rh)(top):
            im = Image.new("RGB", (W, H), BG); d = ImageDraw.Draw(im)
            y = _header(im, d, c, 1, 1) + 14
            y = draw_table(d, 48, y, W - 96, c["away_abbr"], c["away_color"], ra, "COACHED BOX", rh, fs) + 10
            draw_table(d, 48, y, W - 96, c["home_abbr"], c["home_color"], rh_, "COACHED BOX", rh, fs)
            _footer(d, c)
            return [im]
    pages = []
    for i, (side, rows) in enumerate((("away", ra), ("home", rh_))):
        im = Image.new("RGB", (W, H), BG); d = ImageDraw.Draw(im)
        y = _header(im, d, c, i + 1, 2) + 14
        rh = 31 if y + len(rows) * 31 + 110 <= 1272 else max(22, int((1272 - y - 110) / max(1, len(rows))))
        draw_table(d, 48, y, W - 96, c[side + "_abbr"], c[side + "_color"], rows, "COACHED BOX", rh,
                   18 if rh >= 28 else 16)
        _footer(d, c)
        pages.append(im)
    return pages


def event_label(pkt, opening_night_date=None):
    o = pkt.get("options") or {}
    ctx = pkt.get("context") or {}
    mode = o.get("mode") or "regular"
    if mode == "playoff":
        return "PLAYOFFS"
    if mode == "cup":
        return "NBA CUP"
    if opening_night_date and str(pkt.get("date"))[:10] == opening_night_date:
        return "OPENING NIGHT"
    if ctx.get("ring_night"):
        return "RING NIGHT"
    if ctx.get("home_opener"):
        return "HOME OPENER"
    so = ctx.get("season_opener") or {}
    if so.get("home") and so.get("away"):
        return "SEASON OPENER"
    return "REGULAR SEASON"


def _rules_headline():
    try:
        import updater as UP
        ra = UP.rules_alert()
        return ra.get("headline") if ra else None
    except Exception:                               # noqa: BLE001
        return None


def _crew(pkt):
    try:
        import bb_gaps as GAPS
        return GAPS.crew_for(pkt.get("date"), pkt.get("home")) or []
    except Exception:                                   # noqa: BLE001
        return []


def build_card_data(pkt, out, season, opening_night_date=None):
    sides = out.get("sides") or {}
    gs = sides.get("grok_side")
    labs = out.get("coach_labels") or {}
    coach = lambda side: labs.get(side) or (("Grok" if gs == side else "Gork") if gs in ("home", "away") else "coach")
    ots = int(out.get("overtimes") or 0)
    aa, ha = pkt["away_abbr"], pkt["home_abbr"]
    return {
        "event": event_label(pkt, opening_night_date), "season": season,
        "away_abbr": aa, "home_abbr": ha,
        "away_city": city(pkt.get("away_name"), aa), "home_city": city(pkt.get("home_name"), ha),
        "away_color": team_color(aa), "home_color": team_color(ha),
        "away_coach": coach("away"), "home_coach": coach("home"),
        "away_score": _i(out["away_score"]), "home_score": _i(out["home_score"]),
        "final_label": "FINAL" if not ots else ("FINAL / OT" if ots == 1 else f"FINAL / {ots}OT"),
        "quarters": out.get("quarters") or [],
        "lines_away": _add_fat(out.get("lines_away") or [], pkt.get("date")),
        "lines_home": _add_fat(out.get("lines_home") or [], pkt.get("date")),
        "rules_alert": _rules_headline(),
        "refs": _crew(pkt),
        "footer": (f"{coach('away')} away  •  {coach('home')} home  •  coached final and coached player box"
                   f"  •  {out.get('provider') or 'heuristic'}"),
    }


def card_dir(season, date, aa, ha, root=None):
    return Path(root or CARDS_ROOT) / season / f"{str(date)[:10]}_{aa}@{ha}"


def render_coached(pkt, out, season, opening_night_date=None, root=None, stamp=None):
    """Never raises. -> {"paths": [...], "dir": str|None, "error": str|None}"""
    try:
        c = build_card_data(pkt, out, season, opening_night_date)
        d = card_dir(season, pkt["date"], c["away_abbr"], c["home_abbr"], root)
        d.mkdir(parents=True, exist_ok=True)
        stamp = stamp or datetime.now().strftime("%H%M%S")
        pages = render_pages(c)
        paths = []
        for i, im in enumerate(pages):
            p = d / (f"coached_{stamp}" + (f"_p{i + 1}" if len(pages) > 1 else "") + ".png")
            im.save(p, "PNG")
            paths.append(str(p))
        log(f"coached card {c['away_abbr']}@{c['home_abbr']} {pkt['date']}: " + " ; ".join(paths))
        return {"paths": paths, "dir": str(d), "error": None, "event": c["event"]}
    except Exception as e:                          # noqa: BLE001
        msg = f"{type(e).__name__}: {e}"
        log(f"coached card FAILED: {msg}")
        return {"paths": [], "dir": None, "error": msg}
