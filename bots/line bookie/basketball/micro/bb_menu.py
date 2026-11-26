#!/usr/bin/env python3
r"""
bb_menu.py - Basketball menu for line_bookie.py (rich, same look as the Meme Sniper console).

  1  Sim a game        pick (today / upcoming / team / manual / random) -> options -> sim
                       -> results + card -> "Hand this sim to the coaches? (y/n)"
                       -> coaching (heuristic offline, or live Grok/Gork after a confirm)
                       -> optional send to agent (The agent inbox)
  2  Data / updates    staleness per job, run now (all / one / dry), view + edit overrides
  3  Automated runs    auto-sim upcoming games (off by default), optional send to agent
  4  Coach side log    Grok / Gork side assignment + results so far (side bias)
  q  Back

The background updater starts when this menu opens (in-process daemon thread) and stops
when line_bookie exits. Nothing is scheduled in Windows.
"""
import json
import os
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import updater as UP

GREEN, PURPLE, BG = "#39FF14", "#8A2BE2", "#000000"
try:
    from rich import box
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text
    try:                                            # 2026-11-13: window-fitting shared console (redraws on resize)
        _SH = str(HERE.parents[1] / "shared")
        if _SH not in sys.path:
            sys.path.append(_SH)
        import lb_console as LBC
        con = LBC.console()
    except Exception:                               # noqa: BLE001 - plain rich console if shared\ is missing
        LBC = None
        con = Console(highlight=False)
    RICH = True
except ImportError:                                 # plain fallback
    RICH = False
    con = None


class Back(Exception):
    pass


def out(s=""):
    if RICH:
        con.print(s)
    else:
        print(s)


def _console_restore():
    """2026-11-13: same typed-input fix line_bookie uses before its prompts (a hot reload can leave the window raw).
    Calls line_bookie.console_restore when it is loaded; silent no-op otherwise."""
    for name in ("__main__", "line_bookie"):
        f = getattr(sys.modules.get(name), "console_restore", None)
        if callable(f):
            try:
                f()
            except Exception:                        # noqa: BLE001
                pass
            return


def ask(prompt, default=None, choices=None):
    hint = f" [{default}]" if default not in (None, "") else ""
    while True:
        _console_restore()
        try:
            if RICH:
                # Text, not markup: a default like [s] used to be read as strikethrough (tune prompt, 2026-11-13)
                v = con.input(LBC.prompt_text(prompt, default) if LBC else Text.assemble(
                    (str(prompt), f"bold {GREEN}"), hint, (" (q = back)", "dim"), " > "))
            else:
                v = input(f"{prompt}{hint} (q = back) > ")
        except EOFError:  # 2026-11-13: Ctrl+C is no longer swallowed as Back; it reaches line_bookie main() = clean quit
            raise Back()
        v = (v or "").strip()
        if v.lower() in ("q", "esc", "\x1b"):
            raise Back()
        if not v and default is not None:
            return str(default)
        if choices and v.lower() not in [c.lower() for c in choices]:
            if RICH and hasattr(con, "keep_frame"):
                con.keep_frame()                     # the menu above stays on this screen for a resize redraw
            out(Text(f"choose one of: {', '.join(choices)}", style="dim") if RICH else f"choose one of: {', '.join(choices)}")
            continue
        return v


def yes(prompt, default="n"):
    return ask(prompt + " (y/n)", default, ["y", "n", "yes", "no"]).lower().startswith("y")


def keys(*pairs):
    return "  ".join(f"[{k}] {v}" for k, v in pairs)


def table(title, cols, rows, border=GREEN):
    if not RICH:
        print(f"\n  {title}")
        print("  " + " | ".join(cols))
        for r in rows:
            print("  " + " | ".join(str(x) for x in r))
        return
    t = Table(box=box.SIMPLE_HEAD, header_style=f"bold {PURPLE}", show_edge=False)
    for c in cols:
        t.add_column(c)
    for r in rows:
        t.add_row(*[x if isinstance(x, Text) else str(x) for x in r])
    con.print(Panel(t, title=title, border_style=border, box=box.ROUNDED))


# ── box score (2026-10-17: full stat line + team totals + quarters) ─────────────────────
BOX_COLS = ["player", "MIN", "PTS", "REB", "OR", "DR", "AST", "STL", "BLK", "TO", "PF", "FG", "3P", "FT", "+/-"]


def _n(v, ints):
    if v is None:
        return "-"
    v = float(v)
    return str(int(round(v))) if ints else f"{v:.1f}"


def _pair(a, b, ints):
    return f"{_n(a, ints)}-{_n(b, ints)}"


def _pm_s(v, ints):
    if v is None:
        return "-"
    v = float(v)
    return (f"{int(round(v)):+d}" if ints else f"{v:+.1f}") if abs(v) >= (0.5 if ints else 0.05) else "0"


def box_rows(lines, ints=False, top=None):
    """Player rows + TEAM total + shooting % row for one side. Works for the Monte Carlo
    average box (floats) and one played game (ints). PF = fouls ('fl'); OR/DR split the boards."""
    rows_in = sorted(lines or [], key=lambda r: -float(r.get("pts") or 0))
    shown = rows_in[:top] if top else rows_in
    g = lambda r, k: float(r.get(k) or 0)
    out = []
    for r in shown:
        dreb = r.get("dreb")
        if dreb is None and r.get("reb") is not None:
            dreb = g(r, "reb") - g(r, "oreb")
        out.append((str(r["name"])[:18], (f"{float(r.get('min') or 0):.0f}" if ints else f"{float(r.get('min') or 0):.1f}"),
                    _n(r.get("pts"), ints), _n(r.get("reb"), ints), _n(r.get("oreb"), ints), _n(dreb, ints),
                    _n(r.get("ast"), ints), _n(r.get("stl"), ints), _n(r.get("blk"), ints), _n(r.get("tov"), ints),
                    _n(r.get("fl"), ints), _pair(r.get("fgm"), r.get("fga"), ints),
                    _pair(r.get("tpm"), r.get("tpa"), ints), _pair(r.get("ftm"), r.get("fta"), ints),
                    _pm_s(r.get("pm"), ints)))
    t = {k: sum(g(r, k) for r in rows_in) for k in ("min", "pts", "reb", "oreb", "ast", "stl", "blk", "tov", "fl",
                                                     "fgm", "fga", "tpm", "tpa", "ftm", "fta")}
    t_dreb = t["reb"] - t["oreb"]
    out.append(("TEAM", f"{t['min']:.0f}", _n(t["pts"], ints), _n(t["reb"], ints), _n(t["oreb"], ints), _n(t_dreb, ints),
                _n(t["ast"], ints), _n(t["stl"], ints), _n(t["blk"], ints), _n(t["tov"], ints), _n(t["fl"], ints),
                _pair(t["fgm"], t["fga"], ints), _pair(t["tpm"], t["tpa"], ints), _pair(t["ftm"], t["fta"], ints), ""))
    pct = lambda m, a: f"{100 * m / a:.1f}%" if a else "-"
    out.append(("  shooting", "", "", "", "", "", "", "", "", "", "", pct(t["fgm"], t["fga"]),
                pct(t["tpm"], t["tpa"]), pct(t["ftm"], t["fta"]), ""))
    return out


def box_table(title, lines, ints=False, top=None):
    rows = box_rows(lines, ints, top)
    if not RICH:
        w = [18, 5, 5, 5, 4, 4, 4, 4, 4, 4, 4, 10, 9, 9, 6]
        print(f"\n  {title}")
        print("  " + "".join(c.rjust(x) if i else c.ljust(x) for i, (c, x) in enumerate(zip(BOX_COLS, w))))
        for r in rows:
            print("  " + "".join(str(c).rjust(x) if i else str(c).ljust(x) for i, (c, x) in enumerate(zip(r, w))))
        return
    # one table when it fits (~100 cols), else split counting stats / shooting so nothing truncates
    need = 6 + sum(max(len(str(c)), max(len(str(r[i])) for r in rows)) + 1 for i, c in enumerate(BOX_COLS))
    parts = [list(range(len(BOX_COLS)))] if con.width >= need else [list(range(11)), [0, 11, 12, 13, 14]]
    for k, idx in enumerate(parts):
        # padding 0: SIMPLE_HEAD already puts a one-space divider between columns
        t = Table(box=box.SIMPLE_HEAD, header_style=f"bold {PURPLE}", show_edge=False, padding=(0, 0),
                  pad_edge=False)
        for i in idx:
            t.add_column(BOX_COLS[i], justify="left" if i == 0 else "right", no_wrap=True)
        for r in rows:
            style = None
            if r[0] == "TEAM":
                style = f"bold {GREEN}"
                t.add_section()
            elif r[0].strip() == "shooting":
                if all(not str(r[i]).strip() for i in idx[1:]):
                    continue
                style = "dim"
            t.add_row(*[str(r[i]) for i in idx], style=style)
        ttl = title if len(parts) == 1 else f"{title} ({'counting' if k == 0 else 'shooting'})"
        con.print(Panel(t, title=ttl, border_style=GREEN, box=box.ROUNDED, expand=False))


def quarter_table(title, away_abbr, home_abbr, quarters, ot=None, ints=True, finals=None):
    """Team line score. quarters = [{'home','away'}, ...] (Q1-Q4, then each OT for a played game).
    ot = Monte Carlo {'home','away','share'} average OT points (all sims) when not ints."""
    q = list(quarters or [])
    if not q:
        return
    reg, extra = q[:4], q[4:]
    cols = ["team"] + [f"Q{i + 1}" for i in range(len(reg))]
    if ints:
        cols += [f"OT{i + 1}" if len(extra) > 1 else "OT" for i in range(len(extra))]
    elif ot and (ot.get("share") or 0) > 0:
        cols.append("OT")
    cols.append("T")
    rows = []
    for side, ab in (("away", away_abbr), ("home", home_abbr)):
        vals = [x[side] for x in reg] + ([x[side] for x in extra] if ints else [])
        if not ints and ot and (ot.get("share") or 0) > 0:
            vals.append(ot.get(side) or 0.0)
        tot = finals[side] if finals else sum(vals)
        f = (lambda v: str(int(v))) if ints else (lambda v: f"{float(v):.1f}")
        rows.append([ab] + [f(v) for v in vals] + [f(tot)])
    if not RICH:
        print(f"\n  {title}")
        print("  " + "".join(c.rjust(7) if i else c.ljust(6) for i, c in enumerate(cols)))
        for r in rows:
            print("  " + "".join(c.rjust(7) if i else c.ljust(6) for i, c in enumerate(r)))
        return
    t = Table(box=box.SIMPLE_HEAD, header_style=f"bold {PURPLE}", show_edge=False, padding=(0, 1))
    for i, c in enumerate(cols):
        t.add_column(c, justify="left" if i == 0 else "right", no_wrap=True)
    for r in rows:
        t.add_row(*r)
    con.print(Panel(t, title=title, border_style=PURPLE, box=box.ROUNDED, expand=False))


def context_line(p):
    c = p.get("context") or {}
    bits = []
    if c.get("home_opener"):
        bits.append(f"{p['home_abbr']} home opener (+{c.get('home_pts_bonus') or 0:.1f} home pts)")
    if c.get("ring_night"):
        bits.append("ring night (context)")
    so = c.get("season_opener") or {}
    if (so.get("home") or so.get("away")) and not c.get("home_opener"):
        bits.append("season opener (context)")
    if c.get("national_tv"):
        bits.append(f"national TV {c['national_tv']} (context)")
    if c.get("rivalry"):
        bits.append(f"rivalry {c['rivalry']} (context)")
    for side in ("away", "home"):
        for r in (c.get("returners") or {}).get(side) or []:
            bits.append(f"{r['player']} min cap {int(r['cap'])} ({r['reason']})")
    it = c.get("intensity") or {}
    if it and (abs((it.get("home") or 1) - 1) > 1e-9 or abs((it.get("away") or 1) - 1) > 1e-9):
        bits.append(f"intensity {p['home_abbr']} {it.get('home'):.3f} / {p['away_abbr']} {it.get('away'):.3f}")
    return "; ".join(bits)


def menu_panel(title, items, sub=""):
    if not RICH:
        print(f"\n  == {title} ==")
        for k, v in items:
            print(f"   {k}  {v}")
        if sub:
            print(f"  {sub}")
        return
    t = Table.grid(padding=(0, 2))
    for k, v in items:
        t.add_row(Text(k, style=f"bold {GREEN}"), v if isinstance(v, Text) else Text(v, style="white"))
    con.print(Panel(t, title=title, subtitle=Text(sub, style="dim") if sub else None,
                    border_style=GREEN, box=box.ROUNDED))


def state_text(stale, running=False):
    if not RICH:
        return "RUN" if running else ("STALE" if stale else "ok")
    if running:
        return Text("RUN", style="bold yellow")
    return Text("STALE", style="bold red") if stale else Text("ok", style=GREEN)


# ── background ──────────────────────────────────────────────────────────────────────────
_BG = None


def start_background():
    global _BG
    if _BG is None and os.environ.get("BB_NO_BACKGROUND", "") in ("", "0"):
        _BG = UP.Background(on_tick=auto_runs_tick).start()
    return _BG


def auto_runs_tick():
    """Auto-sim upcoming games when enabled (off by default). Sim only, never coaches."""
    c = UP.load_config()["auto_runs"]
    if not c.get("enabled"):
        return
    import gameflow as GF
    st = UP.load_status()
    done = st.setdefault("auto_runs", {})
    now = datetime.now(timezone.utc)
    for g in GF.upcoming(days=1):
        if not g["tip"] or g["event_id"] in done:
            continue
        if not _followed(g):                          # team selector: auto-runs only for followed teams
            continue
        mins = (g["tip"] - now).total_seconds() / 60
        if not (0 < mins <= float(c.get("hours_ahead", 1.5)) * 60):
            continue
        pt = (st.get("pretip") or {}).get(g["event_id"]) or {}
        if not pt.get("ok") and mins > 60:
            continue                                  # wait for the pre-tip refresh first
        rec = {"at": UP._iso(), "home": g["home"], "away": g["away"]}
        try:
            pkt = GF.run_sim(g["home"], g["away"], sims=int(c.get("sims", 1000)), event_id=g["event_id"],
                             tip=g["tip"], mode="cup" if _cup(g) else "regular")
            rec.update(ok=True, dir=pkt["dir"], stale=pkt["stale"])
            if c.get("send_to_agent"):
                rec["sent"] = GF.send_to_agent(pkt)
        except Exception as e:                        # noqa: BLE001
            rec.update(ok=False, error=f"{type(e).__name__}: {e}")
        st = UP.load_status(); st.setdefault("auto_runs", {})[g["event_id"]] = rec; UP.save_status(st)
        UP.log(f"auto-run {g['away']}@{g['home']}: {rec}")


def _cup(g):
    try:
        import lineup_rest as LR
        return bool(LR.schedule_says_cup(g["home"], g["away"], g["tip"].date().isoformat()))
    except Exception:                                 # noqa: BLE001
        return False


# ── header ──────────────────────────────────────────────────────────────────────────────
def header():
    s = UP.staleness()
    st = ", ".join(s["stale"]) if s["stale"] else "all fresh"
    run = [k for k, v in s["jobs"].items() if v["running"]]
    upd = ("updater running in background" if _BG and _BG.thread and _BG.thread.is_alive() else "updater off")
    ar = "auto-runs ON" if UP.load_config()["auto_runs"].get("enabled") else "auto-runs off"
    line = f"season {s.get('season') or UP.current_season()} | data: {st}" + (f" | updating: {', '.join(run)}" if run else "") \
        + f" | {upd} | {ar}"
    try:                                            # real-game autopsy (logs\autopsy\report.json)
        import autopsy as AU
        au = AU.short_line()
    except Exception:                               # noqa: BLE001
        au = None
    if au:
        line += "\n" + au
    if RICH:
        con.print(Panel(Text(line, style="red" if s["stale"] else GREEN), title="LINE BOOKIE  |  BASKETBALL",
                        border_style=PURPLE, box=box.HEAVY))
    else:
        print(f"\n== LINE BOOKIE | BASKETBALL ==\n  {line}")


# ── 1. sim ──────────────────────────────────────────────────────────────────────────────
def _followed(g):
    try:
        return UP.is_followed(g["home"], g["away"])
    except Exception:                                 # noqa: BLE001
        return True


def pick_from(games, title):
    import gameflow as GF
    allg = list(games or [])
    games = [g for g in allg if g.get("manual") or _followed(g)]
    if len(games) < len(allg):
        title += f"  (followed teams; {len(allg) - len(games)} other games hidden, 4 = manual matchup)"
    if not games:
        out("  no games there" + (" for followed teams" if allg else "")); return None
    table(title, ["#", "game"], [(i + 1, GF.label(g)) for i, g in enumerate(games)])
    v = ask("game #", "1")
    try:
        return games[int(v) - 1]
    except (ValueError, IndexError):
        out("  not a game number"); return None


def pick_team(prompt):
    import gameflow as GF
    while True:
        v = ask(prompt + " (number, abbr or name; l = list)")
        if v.lower() == "l":
            table("teams", ["#", "abbr", "team", "folder"], [(i + 1, a, n, f) for i, (f, a, n) in enumerate(GF.teams())])
            continue
        if v.isdigit() and 1 <= int(v) <= 30:
            return GF.teams()[int(v) - 1][0]
        f = GF.resolve_team(v)
        if f:
            return f
        out("  no such team")


def pick_game():
    import gameflow as GF
    from zoneinfo import ZoneInfo
    et = ZoneInfo("America/New_York")
    menu_panel("Pick a game", [("1", "Today"), ("2", "Upcoming, by date"), ("3", "Browse by team"),
                               ("4", "Manual matchup (any two of 30)"), ("5", "Random mashup")])
    c = ask("choice", "1", ["1", "2", "3", "4", "5"])
    if c == "1":
        return pick_from(GF.games_on(datetime.now(et).date()), "Today")
    if c == "2":
        up = GF.upcoming(days=14, limit=400)
        days = sorted({g["tip"].astimezone(et).date().isoformat() for g in up})
        table("Upcoming dates", ["#", "date", "games"],
              [(i + 1, d, sum(1 for g in up if g["tip"].astimezone(et).date().isoformat() == d)) for i, d in enumerate(days)])
        v = ask("date # or YYYY-MM-DD", "1")
        day = days[int(v) - 1] if v.isdigit() and int(v) <= len(days) else v
        return pick_from(GF.games_on(day), f"Games {day}")
    if c == "3":
        f = pick_team("team")
        return pick_from(GF.team_games(f), f"Next games: {f}")
    if c == "4":
        h = pick_team("HOME team")
        a = pick_team("AWAY team")
        if a == h:
            out("  same team twice"); return None
        return {"event_id": None, "home": h, "away": a, "tip": None, "season_type": "manual", "manual": True}
    while True:
        g = GF.random_matchup()
        out(f"  random: {GF.label(g)}")
        v = ask("Enter = use it, r = reroll", "", ["", "r"])
        if v != "r":
            return g


def pick_options(g):
    o = {"sims": 1000, "mode": "cup" if (g.get("tip") and _cup(g)) else "regular", "rotation": None,
         "injuries": "live", "neutral": False}
    if g.get("season_type") and "post" in str(g["season_type"]).lower():
        o["mode"] = "playoff"
    out(f"  options: sims {o['sims']}, mode {o['mode']}, rotation auto, injuries live, neutral no")
    if ask("Enter = run, o = change options", "", ["", "o"]) == "o":
        o["sims"] = int(ask("sims", o["sims"]))
        o["mode"] = ask("mode regular/cup/playoff", o["mode"], ["regular", "cup", "playoff"])
        r = ask("rotation (blank = auto by mode, 0 = full roster)", "")
        o["rotation"] = int(r) if r.isdigit() else None
        o["injuries"] = ask("injuries live/none/manual (manual = overrides.json only)", "live", ["live", "none", "manual"])
        o["neutral"] = yes("neutral court?", "n")
    return o


def show_sim(p):
    hm, am = p["home_score"]["mean"], p["away_score"]["mean"]
    wp = p["win_prob_home"]
    rows = [(p["away_abbr"], f"{am:.1f}", f"{p['away_score'].get('p5')}-{p['away_score'].get('p95')}", f"{(1 - wp) * 100:.1f}%"),
            (p["home_abbr"], f"{hm:.1f}", f"{p['home_score'].get('p5')}-{p['home_score'].get('p95')}", f"{wp * 100:.1f}%")]
    table(f"{p['sims']} sims  |  {p['away_abbr']} @ {p['home_abbr']}  {p['date']}  ({p['options']['mode']})",
          ["team", "mean", "p5-p95", "win"], rows, PURPLE)
    m = p["margin_home_minus_away"]
    out(f"  spread {p['home_abbr']} {p['spread_home']:+.1f}   total {p['total']['mean']:.1f} "
        f"(p5-p95 {p['total'].get('p5')}-{p['total'].get('p95')})   margin sd {m.get('std')}   poss {p['possessions_per_team']}")
    lc = p.get("line_card") or {}
    if lc.get("line"):
        out(f"  disk line: {lc['line']}  edge {lc.get('edge')}")
    cl = context_line(p)
    if cl:
        out(f"  context: {cl}")
    fat = [f"{p[s + '_abbr']} {v}" for s, v in (p.get("fatigue") or {}).items() if v]
    if fat or p.get("style"):
        out("  matchup: " + "; ".join(fat + list(p.get("style") or [])))
    if p.get("quarters_mean"):
        ot = p.get("ot_mean") or {}
        quarter_table(f"by quarter, {p['sims']}-sim average" + (f"  (OT in {ot['share'] * 100:.1f}% of sims)" if ot.get("share") else ""),
                      p["away_abbr"], p["home_abbr"], p["quarters_mean"], ot=ot, ints=False)
    for side in ("away", "home"):
        box_table(f"{p[side + '_abbr']} average box ({p['sims']} sims)", p["box_" + side], ints=False)
        o = [s["name"] + " (" + str(s.get("reason"))[:28] + ")" for s in p["injuries_out"][side]]
        if o:
            out(f"  {p[side + '_abbr']} out: {', '.join(o)}")
    if p["stale"]:
        out(f"  [bold red]DATA STALE: {', '.join(p['data_freshness']['stale'])}[/] (sim ran anyway)" if RICH
            else f"  DATA STALE: {', '.join(p['data_freshness']['stale'])} (sim ran anyway)")
    out(f"  packet {p['dir']}")
    out(f"  card   {p.get('card')}")


def show_coached(c, p):
    if not c["ok"]:
        out(f"  COACHING FAILED: {c['error']}")
        if c.get("key_note"):
            out(f"  {c['key_note']}")
        return
    s = c["sides"]
    if c.get("error"):
        out(f"  NOTE: {c['error']}")
        if c.get("key_note"):
            out(f"  {c['key_note']}")
    lab = c.get("coach_labels") or {}
    if lab:
        out(f"  coaches ({s['how']}, seed {s['seed']}): {lab.get('away')} -> {p['away_abbr']}, {lab.get('home')} -> "
            f"{p['home_abbr']}   provider {c['provider']}, API calls {c['api_calls']}")
    else:
        out(f"  sides ({s['how']}, seed {s['seed']}): Grok coaches {s['grok']}, Gork coaches {s['gork']}   "
            f"provider {c['provider']}, API calls {c['api_calls']}")
    fb = [f"{sd}: {(k or {}).get('fallback', {}).get('from')} -> Grok" for sd, k in (c.get("coaches") or {}).items()
          if (k or {}).get("fallback")]
    if fb or s.get("matchup_fallback"):
        out("  provider fallback: " + "; ".join(fb + ([s["matchup_fallback"]] if s.get("matchup_fallback") else [])))
    out(f"  FINAL  {p['away_abbr']} {c['away_score']}  @  {p['home_abbr']} {c['home_score']}"
        + (f"  ({c['overtimes']} OT)" if c.get("overtimes") else "")
        + f"   sim said {p['away_abbr']} {p['away_score']['mean']:.1f} - {p['home_abbr']} {p['home_score']['mean']:.1f}")
    for side in ("away", "home"):
        k = (c.get("coaches") or {}).get(side)
        if not k:
            continue
        coach = s["grok"] if s.get("grok_side") == side else s["gork"]
        flag = "  [FAILED -> neutral: " + str(k.get("failure"))[:80] + "]" if k.get("failure") else ""
        out(f"  {p[side + '_abbr']} levers ({k.get('persona')}, {k.get('spec')}): "
            + (", ".join(k.get("lever_text") or []) or "ride_it_out") + flag)
        if (c.get("rules") or {}).get(side):
            out("      timeout rules: " + "; ".join(c["rules"][side]))
        if k.get("why"):
            out(f"      why: {str(k['why'])[:120]}")
        if k.get("notes"):
            out("      validator: " + "; ".join(k["notes"])[:160])
    cm = c.get("comparison")
    if cm:
        f1 = lambda x, f="{:.1f}": "-" if x is None else f.format(x)
        rows = [("home win %", f1(cm["win_prob_home"]["sim"] * 100), f1(cm["win_prob_home"]["coached"] * 100)),
                ("margin (home)", f1(cm["margin_home"]["sim"], "{:+.1f}"), f1(cm["margin_home"]["coached"], "{:+.1f}")),
                ("total", f1(cm["total"]["sim"]), f1(cm["total"]["coached"])),
                (p["home_abbr"] + " pts", f1(cm["home_pts"]["sim"]), f1(cm["home_pts"]["coached"])),
                (p["away_abbr"] + " pts", f1(cm["away_pts"]["sim"]), f1(cm["away_pts"]["coached"]))]
        table(f"coached vs sim ({cm['sims']} sims each, seed {cm['seed']})", ["", "sim", "coached"], rows)
        kl = [(r["name"], f"{r['sim_min']:.0f}/{r['coached_min']:.0f}", f"{r['sim_pts']:.1f}/{r['coached_pts']:.1f}",
               f"{r['sim_reb']:.1f}/{r['coached_reb']:.1f}", f"{r['sim_ast']:.1f}/{r['coached_ast']:.1f}")
              for r in (cm.get("key_lines_away") or []) + (cm.get("key_lines_home") or [])]
        if kl:
            table("key players  sim/coached", ["player", "MIN", "PTS", "REB", "AST"], kl)
        re_ = c.get("rules_effect") or {}
        if re_.get("games"):
            out(f"  timeout rules ({re_['games']} paired games): home margin {re_['delta_home']:+.2f}, "
                f"fired {p['home_abbr']} {re_['fired_pct']['home'] * 100:.0f}% / {p['away_abbr']} {re_['fired_pct']['away'] * 100:.0f}% of games")
        out("  featured game (one played game with the levers + rules):")
    mcq = (c.get("mc") or {}).get("quarters_mean")
    if mcq:
        ot = (c.get("mc") or {}).get("ot_mean") or {}
        quarter_table(f"coached Monte Carlo by quarter ({(c.get('mc') or {}).get('sims')}-sim average)",
                      p["away_abbr"], p["home_abbr"], mcq, ot=ot, ints=False)
    q = c.get("quarters") or []
    if q:
        quarter_table("featured game by quarter" + (f"  ({c['overtimes']} OT)" if c.get("overtimes") else ""),
                      p["away_abbr"], p["home_abbr"], q, ints=True,
                      finals={"away": c["away_score"], "home": c["home_score"]})
    for side in ("away", "home"):
        box_table(f"{p[side + '_abbr']} coached box (featured game)", c["lines_" + side], ints=True)
    tl = c.get("timeout_log") or []
    if tl:
        out("  timeouts / adjustments:")
        for t in tl[:14]:
            who = p["home_abbr"] if t["side"] == "home" else p["away_abbr"]
            out(f"    Q{t['q']} {t['clock']}  {who}: {str(t['note'])[:110]}")
    for f in c.get("fouled_out") or []:
        who = p["home_abbr"] if f["side"] == "home" else p["away_abbr"]
        out(f"  FOULED OUT  {who} {f['player']} (Q{f['q']} {f['clock']})" + (f", {f['in']} in" if f.get("in") else ""))
    out(f"  card   {c.get('card')}")
    sc = c.get("share_cards") or {}
    for pth in sc.get("paths") or []:
        out(f"  share card  {pth}")
    if sc.get("error"):
        out(f"  share card failed (run unaffected): {sc['error']}")


def after_run(p, c=None, agent=True):
    """End-of-run offers: The agent inbox (coached), owner inbox, Share to X. Each is its own y/n.
    Agent packets and owner inbox items only for followed teams (menu 6)."""
    import gameflow as GF
    fol = _followed(p)
    if not fol:
        out("  not a followed team: no agent packet or owner inbox item (menu 6 = teams followed)")
    if fol and agent and c is not None and c.get("ok") and yes("Send to agent (The agent inbox)?", "n"):
        out(f"  wrote {GF.send_to_agent(p, c)}")
    if fol and yes("Send to owner inbox?", "n"):
        try:
            out(f"  wrote {GF.send_to_owner(p, c if c and c.get('ok') else None)}")
        except Exception as e:                        # noqa: BLE001
            out(f"  owner inbox failed: {type(e).__name__}: {e}")
    link = GF.share_link(p, c if c and c.get("ok") else None)
    if link and yes("Open Share to X? (opens an X post draft + the card folder; drag the PNG in)", "n"):
        import share
        ok, msg = share.open_share(link)
        out(f"  {msg}")


def sim_flow():
    import gameflow as GF
    g = pick_game()
    if not g:
        return
    o = pick_options(g)
    out("  running ...")
    try:
        p = GF.run_sim(g["home"], g["away"], event_id=g.get("event_id"), tip=g.get("tip"), **o)
    except Exception as e:                            # noqa: BLE001
        out(f"  sim failed: {type(e).__name__}: {e}"); return
    show_sim(p)
    if not _followed(p):
        out("  not a followed team: sim only (no coaching, card, odds or inbox items; menu 6 = teams followed)")
        after_run(p, None, agent=False)
        return
    if not yes("Hand this sim to the coaches?", "n"):
        after_run(p, None, agent=False)
        out("  sim only. done."); return
    brief = GF.coach_mode()
    out(f"  briefing: {brief}" + {"compact": "  (~850 tokens per call, levers + timeout rules, 2 calls/game)",
                                   "legacy": "  (legacy 12.6k-token packet)"}.get(brief,
                                   "  (one real coached game: 1 pregame call per coach + a live call at every timeout, per-game deadline)"))
    ml = _matchup_label()
    prov = ask(f"coaches: 1 heuristic (offline, no API)  2 live {ml}", "1", ["1", "2"])
    provider = "live" if prov == "2" else "heuristic"
    sides = GF.assign_sides(p)
    first, second = _matchup_names()
    out(f"  side draw ({sides['how']}): {first} -> {sides['grok']}, {second} -> {sides['gork']}")
    if provider == "live":
        out(f"  live coaching ({ml}) makes API calls: " + ("2 calls per game (one per coach, +1 only to repair a bad reply)."
            if brief == "compact" else "2 pre-game calls + 1 per timeout (often 6-12 per game), stopped at the per-game coaching deadline"
            + ("; legacy brief = Grok vs Gork only." if brief == "legacy" else ".")))
        if not yes("Make the API calls now?", "n"):
            out("  not called. done."); return
    out("  coaching ...")
    c = GF.coach_game(p, provider=provider, sides=sides)
    show_coached(c, p)
    after_run(p, c)


# ── 2. data ─────────────────────────────────────────────────────────────────────────────
def status_table():
    s = UP.staleness()
    rows = []
    for job, v in s["jobs"].items():
        a = v["age_h"]
        age = "never" if a is None else (f"{a:.0f}h" if a < 72 else f"{a / 24:.0f}d")
        rows.append((state_text(v["stale"], v["running"]), job, age, f"{v['limit_h']:.0f}h",
                     "home IP" if v["home_ip"] else "", (v["last_error"] or v["source"] or "")[:60]))
    table("Data / update status", ["state", "job", "age", "stale after", "source", "last error / note"], rows)


def _bg_run(jobs, dry=False):
    def go():
        for j in jobs:
            UP.run_job(j, dry=dry)
    threading.Thread(target=go, daemon=True).start()


def data_menu():
    while True:
        status_table()
        menu_panel("Data", [("1", "Run all updates now (background)"), ("2", "Run one job now"),
                            ("3", "Dry-run one job (read-only pulls)"), ("4", "View overrides"),
                            ("5", "Edit overrides"), ("6", "Tail updater.log")])
        try:
            c = ask("choice", "", ["1", "2", "3", "4", "5", "6", ""])
        except Back:
            return
        try:
            if c == "1":
                _bg_run(UP.ORDER); out("  started in background; status shows RUN")
            elif c in ("2", "3"):
                j = ask("job " + "/".join(UP.ORDER), "", UP.ORDER)
                if c == "3":
                    ok, msg = UP.run_job(j, dry=True, tries=1); out(f"  {j} dry: {'OK' if ok else 'FAIL'} {msg}")
                else:
                    _bg_run([j]); out(f"  {j} started in background")
            elif c == "4":
                show_overrides()
            elif c == "5":
                edit_overrides()
            elif c == "6":
                try:
                    lines = UP.LOG_FILE.read_text(encoding="utf-8").splitlines()[-25:]
                except OSError:
                    lines = ["(no log yet)"]
                for ln in lines:
                    out("  " + ln[:150])
        except Back:
            pass


def show_overrides():
    import roster_adjust as RA
    o = RA.load_overrides()
    if not o:
        out(f"  no overrides ({RA.OVR_FILE})"); return
    rows = [(t, ", ".join(v.get("out") or []), ", ".join(v.get("available") or []),
             ", ".join(f"{k}:{s}" for k, s in (v.get("starter") or {}).items()),
             ", ".join(f"{k}<={m}" for k, m in (v.get("minutes_cap") or {}).items()), v.get("until") or "", v.get("note") or "")
            for t, v in sorted(o.items())]
    table(f"Overrides ({RA.OVR_FILE.name})", ["team", "out", "available", "starter", "min cap", "until", "note"], rows)


def edit_overrides():
    import roster_adjust as RA
    import gameflow as GF
    t = pick_team("team")
    o = RA.load_overrides()
    cur = o.setdefault(t, {})
    names = sorted(p["name"] for p in __import__("jgame").load_playbook(t)["full_players"])
    table(f"{t} roster", ["#", "player"], [(i + 1, n) for i, n in enumerate(names)])
    def who():
        v = ask("player # or name")
        if v.isdigit() and 1 <= int(v) <= len(names):
            return names[int(v) - 1]
        hit = [n for n in names if v.lower() in n.lower()]
        if len(hit) == 1:
            return hit[0]
        raise Back()
    c = ask("1 out  2 available (ignore Out tag)  3 starter  4 minutes cap  5 clear player  6 clear team  7 expiry date",
            "", ["1", "2", "3", "4", "5", "6", "7"])
    if c == "6":
        o.pop(t, None)
    elif c == "7":
        cur["until"] = ask("until YYYY-MM-DD (blank = none)", "") or None
    else:
        n = who()
        if c == "1":
            cur.setdefault("out", []).append(n)
        elif c == "2":
            cur.setdefault("available", []).append(n)
        elif c == "3":
            cur.setdefault("starter", {})[n] = ask("slot PG/SG/SF/PF/C/auto", "auto").upper()
        elif c == "4":
            cur.setdefault("minutes_cap", {})[n] = float(ask("max minutes", "24"))
        elif c == "5":
            for k in ("out", "available"):
                if n in (cur.get(k) or []):
                    cur[k].remove(n)
            for k in ("starter", "minutes_cap"):
                (cur.get(k) or {}).pop(n, None)
        note = ask("note (optional)", "")
        if note:
            cur["note"] = note
    if t in o and not any(o[t].get(k) for k in ("out", "available", "starter", "minutes_cap")):
        o.pop(t, None)
    RA.save_overrides(o)
    out("  saved")
    show_overrides()


# ── 3. automated runs ───────────────────────────────────────────────────────────────────
def auto_menu():
    while True:
        cfg = UP.load_config()
        a = cfg["auto_runs"]
        menu_panel("Automated runs  (config.json; runs while line_bookie is open)", [
            ("1", Text(f"Auto-sim upcoming games: {'ON' if a['enabled'] else 'off'}",
                       style=GREEN if a["enabled"] else "dim") if RICH else f"Auto-sim: {a['enabled']}"),
            ("2", f"Window: sim when tip is within {a['hours_ahead']}h (after the pre-tip refresh)"),
            ("3", f"Sims per game: {a['sims']}"),
            ("4", f"Send to agent (The agent inbox) after auto-sim: {'ON' if a['send_to_agent'] else 'off'}"),
            ("5", f"Coach side assignment: {cfg['coach']['sides']}  (coin_flip / fixed / alternate)"),
            ("6", f"Background updater: {'ON' if cfg['updater']['enabled'] else 'off'}")],
            "auto-runs never coach and never call an API")
        recent = list((UP.load_status().get("auto_runs") or {}).values())[-5:]
        for r in recent:
            out(f"  auto {r.get('at')} {r.get('away')}@{r.get('home')} ok={r.get('ok')} {r.get('error') or ''}")
        try:
            c = ask("choice", "", ["1", "2", "3", "4", "5", "6", ""])
        except Back:
            return
        try:
            if c == "1":
                a["enabled"] = not a["enabled"]
            elif c == "2":
                a["hours_ahead"] = float(ask("hours before tip", a["hours_ahead"]))
            elif c == "3":
                a["sims"] = int(ask("sims", a["sims"]))
            elif c == "4":
                a["send_to_agent"] = not a["send_to_agent"]
            elif c == "5":
                cfg["coach"]["sides"] = ask("coin_flip/fixed/alternate", cfg["coach"]["sides"], ["coin_flip", "fixed", "alternate"])
            elif c == "6":
                cfg["updater"]["enabled"] = not cfg["updater"]["enabled"]
            UP.save_config(cfg)
        except Back:
            pass


def sides_view():
    import gameflow as GF
    for prov in ("live", "heuristic"):
        b = GF.side_bias(prov)
        table(f"Coach side log ({prov})  {GF.SIDES_LOG.name}", ["games", "grok home", "grok away", "grok win home",
              "grok win away", "grok win all", "home win rate"],
              [(b["games"], b["grok_home"], b["grok_away"], b["grok_win_when_home"], b["grok_win_when_away"],
                b["grok_win_all"], b["home_win_rate"])])


def _pending_tunes():
    try:
        import tune as TU
        return TU.list_pending()
    except Exception:                                # noqa: BLE001
        return []


def tunes_menu():
    """Recommended tunes (autopsy proposals when no agent is configured). Apply runs the guarded
    tune CLI (bounds, backup, calibration + backtest, auto-rollback). Skip leaves it pending."""
    import tune as TU
    while True:
        items = _pending_tunes()
        if not items:
            out("  no pending recommended tunes" + ("" if TU.agent_inbox() is None else
                                                     f" (agent configured: packets go to {TU.agent_inbox()})"))
            return
        table("Recommended tunes (from the real-game autopsy)", ["#", "id", "summary", "expected"],
              [(str(i + 1), p.stem, str(it.get("summary"))[:70], "; ".join(f"{k} {v}" for k, v in (it.get("expected") or {}).items())
                + (f"  [last try: {it['last_attempt']['result']}]" if it.get("last_attempt") else ""))
               for i, (p, it) in enumerate(items)], PURPLE)
        try:
            n = ask("pick # (enter = back)", "", [str(i + 1) for i in range(len(items))] + [""])
        except Back:
            return
        if not n:
            return
        p, it = items[int(n) - 1]
        a = ask("a = apply (guarded)  v = view details  s = skip", "s", ["a", "v", "s"])
        if a == "v":
            out(json.dumps({k: it.get(k) for k in ("id", "summary", "changes", "from", "expected", "reason",
                                                   "findings", "last_attempt")}, indent=1, default=str)[:4000])
        elif a == "a":
            out("  running the guarded tune (calibration + backtest, ~1-3 min) ...")
            import subprocess
            r = subprocess.run([sys.executable, str(Path(TU.__file__)), "--apply", str(p), "--by", "menu"],
                               cwd=str(Path(TU.__file__).parent), capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
            out((r.stdout or "").strip()[-1500:] or (r.stderr or "").strip()[-800:])


# ── 6. team selector ───────────────────────────────────────────────────────────────────
def _followed_label():
    try:
        f = UP.followed()
    except Exception:                                 # noqa: BLE001
        return "all"
    if f is None:
        return "all 30"
    import gameflow as GF
    ab = {fo: a for fo, a, _ in GF.teams()}
    return f"{len(f)} ({', '.join(sorted(ab.get(x, x) for x in f))[:60]})"


def teams_menu():
    """followed_teams in config.json. Followed teams get coached games, cards, odds, owner-inbox
    items and agent packets. Data updates and the quiet shadow sims stay league-wide."""
    import gameflow as GF
    while True:
        cfg = UP.load_config()
        cur = UP.followed(cfg)
        tm = GF.teams()
        rows = [(i + 1, a, n, "x" if cur is None or f in cur else "") for i, (f, a, n) in enumerate(tm)]
        table("Teams followed  (x = followed)", ["#", "abbr", "team", "on"], rows)
        out("  numbers/abbrs to toggle (e.g. 2 14 BOS), a = all teams, n = none, enter = done")
        out("  followed: coached games, cards, odds, owner inbox, agent packets. Data + shadow sims stay league-wide.")
        try:
            v = ask("toggle", "")
        except Back:
            return
        if not v:
            return
        if v.lower() == "a":
            cfg["followed_teams"] = "all"
        elif v.lower() == "n":
            cfg["followed_teams"] = []
        else:
            s = set(f for f, _, _ in tm) if cur is None else set(cur)
            for tok in v.replace(",", " ").split():
                f = tm[int(tok) - 1][0] if tok.isdigit() and 1 <= int(tok) <= len(tm) else GF.resolve_team(tok)
                if not f:
                    out(f"  no such team: {tok}"); continue
                s.symmetric_difference_update({f})
            cfg["followed_teams"] = "all" if len(s) == len(tm) else sorted(s)
        UP.save_config(cfg)


# ── 7. coach matchup ───────────────────────────────────────────────────────────────────
def _matchup_id():
    try:
        return UP.load_config()["coach"].get("matchup") or "gork"
    except Exception:                                 # noqa: BLE001
        return "gork"


def _seats_cfg(cfg=None):
    """The saved seats (config.json coach_matchup.home/.away) merged over the default, NOT readiness-resolved."""
    import providers as PV
    cfg = cfg or UP.load_config()
    cm = cfg.get("coach_matchup") or {}
    seats = {}
    for side in ("home", "away"):
        d = dict(PV.QUICK_DEFAULT[side])
        v = cm.get(side) or {}
        if v.get("provider") and v.get("provider") != d["provider"]:
            d = dict(v)
        else:
            d.update(v)
        d.setdefault("model", PV.default_model(d.get("provider")))
        seats[side] = d
    return seats


def _matchup_label():
    try:
        import providers as PV
        return PV.matchup_title(_seats_cfg())
    except Exception:                                 # noqa: BLE001
        return "Grok vs Gork (Gork mode)"


def _matchup_names():
    """(home-seat coach, away-seat coach) as actually used (a seat without its key shows as Grok/Gork fallback)."""
    try:
        import providers as PV
        cm = PV.coach_matchup(None)
        return (cm["home"]["label"], cm["away"]["label"])
    except Exception:                                 # noqa: BLE001
        return ("Grok", "Gork")


def _save_seats(seats, cfg=None):
    import providers as PV
    cfg = cfg or UP.load_config()
    cm = cfg.setdefault("coach_matchup", {})
    for side in ("home", "away"):
        cm[side] = {k: v for k, v in seats[side].items() if k in ("provider", "model", "persona", "base_url", "key_env") and v}
    cm.setdefault("timeout_call_seconds", 120)
    cfg.setdefault("coach", {})["matchup"] = "gork" if PV.is_quick_default(seats) else "open"
    UP.save_config(cfg)
    return cfg


def provider_rows(seat_name=None):
    """[(key, provider_id, persona, text, ready)] for the provider picker. Every provider shows, ready or not."""
    import providers as PV
    rows, n = [], 0
    for pid in PV.ORDER:
        e = PV.REGISTRY[pid]
        for persona in (e.get("personas") or [None]):
            n += 1
            ok, note = PV.status(pid)
            name = ("Gork (xAI, Gork mode)" if persona == "gork" else "Grok (xAI)") if pid == "xai" else e["label"]
            dm = PV.default_model(pid) or "type your own"
            txt = f"{name:<26} {'ready' if ok else 'disabled':<9} {dm}"
            if not ok:
                short = note.replace("missing ", "needs ", 1).replace(" in bots\\.env", "")
                if e.get("custom"):
                    short = "set up when picked: base URL + key name + model"
                txt += f"  - {short}"
            elif pid == "bedrock" and e.get("hint"):
                txt += "  - needs Bedrock model access + quota in your AWS account"
            rows.append((str(n), pid, persona, txt, ok))
    return rows


def _pick_seat(side, seats):
    """Provider -> model (Enter = default, or type any model id). Returns the new seat or None."""
    import providers as PV
    rows = provider_rows()
    items = [(k, Text(t, style="dim") if (RICH and not ok) else t) for k, _, _, t, ok in rows]
    menu_panel(f"{side.upper()} coach - pick a provider  (now: {PV.seat_text(seats[side])})", items,
               "disabled = its key is not in bots\\.env (the name is shown). Custom works with any OpenAI-compatible server.")
    v = ask("provider", "", [r[0] for r in rows] + [""])
    if not v:
        return None
    _, pid, persona, _, ok = rows[int(v) - 1]
    e = PV.REGISTRY[pid]
    cur = seats[side] if seats[side].get("provider") == pid else {}
    base_url = key_env = None
    if e.get("custom"):
        base_url = ask("base URL (e.g. https://host/v1)", cur.get("base_url") or "")
        key_env = ask(f"key NAME in bots\\.env (not the key itself; 'none' = no key)", cur.get("key_env") or e["key_env"])
    elif not ok:
        out(f"  disabled: {PV.status(pid)[1]}"); return None
    dm = cur.get("model") or PV.default_model(pid) or ""
    if e.get("hint") and pid in ("openrouter", "custom", "ollama_local"):
        out(f"  [dim]{e['hint']}[/]" if RICH else f"  {e['hint']}")
    model = ask("model id (Enter = default, or type any model id)", dm)
    if not model:
        out("  a model id is required"); return None
    try:
        seat = PV.make_seat(pid, model=model, persona=persona, base_url=base_url, key_env=key_env)
    except ValueError as ex:                         # 2026-11-13 seat safety: bad key_env / non-https base refused
        out(f"  not saved: {ex}"); return None
    ok2, note2 = PV.status(pid, seat)
    if not ok2:
        out(f"  saved, but not ready yet ({note2}); live games fall back to Grok for this seat until it is.")
    return seat


def _test_seat(seats):
    import providers as PV
    v = ask("test which coach: h home / a away", "h", ["h", "a"])
    seat = seats["home" if v == "h" else "away"]
    ok, note = PV.status(seat.get("provider"), seat)
    if not ok:
        out(f"  not ready: {note}"); return
    if not yes(f"Make one tiny API call to {PV.seat_text(seat)}?", "y"):
        return
    out("  calling ...")
    ok, msg = PV.test_seat(seat)
    out(f"  {msg}")


def _cycle_sides(cfg):
    order = ["coin_flip", "fixed", "alternate"]
    cur = cfg["coach"].get("sides", "coin_flip")
    cfg["coach"]["sides"] = order[(order.index(cur) + 1) % len(order)] if cur in order else "coin_flip"
    UP.save_config(cfg)
    out(f"  side draw: {cfg['coach']['sides']}")


SIDES_TEXT = {"coin_flip": "coin_flip (the two coaches may swap home/away each game)",
              "fixed": "fixed (home coach always home, away coach always away)",
              "alternate": "alternate (swap every coached game)"}


def matchup_rows(cfg=None):
    """[(key, text, dim)] for the Coach matchup panel (also used by tests)."""
    import providers as PV
    cfg = cfg or UP.load_config()
    seats = _seats_cfg(cfg)
    quick = PV.is_quick_default(seats)
    rows = [("1", ("* " if quick else "  ") + "Grok vs Gork (Gork mode)  - quick default: Grok home, Gork away", False)]
    for k, side in (("h", "home"), ("a", "away")):
        st = seats[side]
        ok, note = PV.status(st.get("provider"), st) if st.get("provider") != "xai" else (True, "ready")
        rows.append((k, f"{side.upper()} coach: {PV.seat_text(st)}" + ("" if ok else f"   (not ready - {note}; falls back to Grok)"), not ok))
    rows.append(("s", "Side draw: " + SIDES_TEXT.get(cfg["coach"].get("sides", "coin_flip"), cfg["coach"].get("sides", "coin_flip")), False))
    rows.append(("t", "Test a coach  (one tiny API call, reports OK / fail)", False))
    return rows


def matchup_menu():
    import providers as PV
    while True:
        cfg = UP.load_config()
        seats = _seats_cfg(cfg)
        rows = matchup_rows(cfg)
        items = [(k, Text(t, style="dim") if (RICH and d) else t) for k, t, d in rows]
        menu_panel("Coach matchup  (live coaching only; heuristic stays offline)", items,
                   "h / a = pick any provider + any model for that side. A missing key or failed call falls back to Grok and is logged.")
        try:
            v = ask("choice", "", ["1", "h", "a", "s", "t", ""])
        except Back:
            return
        if not v:
            return
        try:
            if v == "1":
                _save_seats({s: dict(PV.QUICK_DEFAULT[s]) for s in ("home", "away")}, cfg)
                out("  coach matchup: Grok vs Gork (Gork mode)")
            elif v in ("h", "a"):
                side = "home" if v == "h" else "away"
                seat = _pick_seat(side, seats)
                if seat:
                    seats[side] = seat
                    _save_seats(seats, cfg)
                    out(f"  {side} coach: {PV.seat_text(seat)}   matchup: {PV.matchup_title(seats)}")
            elif v == "s":
                _cycle_sides(cfg)
            elif v == "t":
                _test_seat(seats)
        except Back:
            continue


def basketball_menu():
    start_background()
    while True:
        header()
        np_ = len(_pending_tunes())
        menu_panel("Basketball", [("1", "Sim a game  (then optional hand-off to the coaches)"),
                                  ("2", "Data / update status"), ("3", "Automated runs"),
                                  ("4", "Coach side log"),
                                  ("5", f"Recommended tunes ({np_} pending)"),
                                  ("6", f"Teams followed: {_followed_label()}"),
                                  ("7", f"Coach matchup: {_matchup_label()}"), ("q", "Back")])
        try:
            c = ask("choice", "", ["1", "2", "3", "4", "5", "6", "7", ""])
        except Back:
            return
        try:
            {"1": sim_flow, "2": data_menu, "3": auto_menu, "4": sides_view, "5": tunes_menu,
             "6": teams_menu, "7": matchup_menu}.get(c, lambda: None)()
        except Back:
            pass


if __name__ == "__main__":
    try:
        basketball_menu()
    except Back:
        pass
