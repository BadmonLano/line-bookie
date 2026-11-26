# -*- coding: utf-8 -*-
r"""
sc_menu.py - the Soccer sector menu (2026-10-17). Opened from line_bookie.py (Sectors -> 2 Soccer)
or `python soccer.py menu`. Starts the soccer background updater for as long as it is open.

  1 Scheduled fixtures   league -> next 7 days (league + cups / Europe) -> sim -> flow
  2 Any two clubs        league + club for each side (cross-league = mashup)
  3 Random mashup        two random clubs from the five leagues
  4 Coach matchup        Grok vs Gork (default); Claude / OpenAI greyed out while keys are removed
  5 Team selector        followed clubs (shadow sims + updater focus)
  6 Recommended tunes    autopsy proposals: apply (guarded) / reject
  7 Updater              job status, run a job now
  8 Calibration          sim vs real 2025-26 averages per league
  9 Autopsy report
Flow after every sim: Hand to coaches? -> Send to agent? -> Send to owner inbox? -> Share to X?
"""
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C
import sc_ui as U

_BG = None


FX_VIEWS = {"_euro": ("UCL / UEL / UECL fixtures", ("uefa.champions", "uefa.europa", "uefa.europa.conf")),
            "_cups": ("Domestic cup fixtures", ("eng.fa", "eng.league_cup", "esp.copa_del_rey", "ger.dfb_pokal",
                                                "fra.coupe_de_france", "ita.coppa_italia"))}


def _league_pick(light=True, views=False):
    """Full leagues (+ light tiers: European / cup clubs) (+ fixture views for the scheduled list)."""
    lgs = C.club_leagues() if light else C.leagues_present()
    if views:
        lgs = C.leagues_present() + list(FX_VIEWS)
    label = lambda lg: FX_VIEWS[lg][0] if lg in FX_VIEWS else C.LEAGUES[lg]["label"]
    U.menu_panel("League", [(str(i + 1), label(lg)) for i, lg in enumerate(lgs)])
    c = U.ask("league", "1", [str(i + 1) for i in range(len(lgs))])
    return lgs[int(c) - 1]


def _club_pick(league, prompt):
    import sc_model as M
    cl = C.clubs(league)
    rows = []
    for i, c in enumerate(cl):
        tj = C.read_json(C.DATA / league / c / "team.json", {}) or {}
        rows.append((str(i + 1), C.short_code(league, c, tj.get("abbrev")), tj.get("display_name", c)))
    U.table(f"{C.LEAGUES[league]['label']} clubs", ["#", "abbr", "club"], rows)
    while True:
        v = U.ask(prompt)
        if v.isdigit() and 1 <= int(v) <= len(cl):
            return cl[int(v) - 1]
        hit = [c for c, r in zip(cl, rows) if v.lower() in (r[1].lower(), c) or v.lower() in r[2].lower()]
        if len(hit) == 1:
            return hit[0]
        U.out("  pick a number, abbreviation or name")


def show_sim(pkt):
    mc = pkt["sim"]; m = mc["mean"]
    ha, aa = pkt["home_abbr"], pkt["away_abbr"]
    U.out(f"\n  [bold]{pkt['home_name']} vs {pkt['away_name']}[/]  {pkt['kickoff_et']}" if U.RICH else
          f"\n  {pkt['home_name']} vs {pkt['away_name']}  {pkt['kickoff_et']}")
    U.out(f"  {pkt['context']['line']}")
    rows = [("win %", f"{mc['home_win']:.0%}", f"{mc['draw']:.0%} draw", f"{mc['away_win']:.0%}"),
            ("goals", f"{m['home_goals']:.2f}", "", f"{m['away_goals']:.2f}"),
            ("xG", f"{m['home_xg']:.2f}", "", f"{m['away_xg']:.2f}"),
            ("shots / on target", f"{m['home_shots']:.1f} / {m['home_sot']:.1f}", "", f"{m['away_shots']:.1f} / {m['away_sot']:.1f}"),
            ("possession", f"{m['home_poss']:.0f}%", "", f"{m['away_poss']:.0f}%"),
            ("corners", f"{m['home_corners']:.1f}", "", f"{m['away_corners']:.1f}"),
            ("yellow / red", f"{m['home_yc']:.1f} / {m['home_rc']:.2f}", "", f"{m['away_yc']:.1f} / {m['away_rc']:.2f}")]
    if pkt.get("knockout"):
        rows.append(("to advance", f"{mc.get('adv_home', 0):.0%}", f"ET {mc.get('extra_time', 0):.0%} / pens {mc.get('penalties', 0):.0%}",
                     f"{mc.get('adv_away', 0):.0%}"))
    U.table(f"{mc['sims']}-sim expectation", ["", ha, "", aa], rows)
    U.out(f"  top scorelines: {'  '.join(f'{s} {p:.0%}' for s, p in mc['top_scores'][:5])}   BTTS {mc['btts']:.0%}  O2.5 {mc['over25']:.0%}")
    for side, ab in (("home", ha), ("away", aa)):
        top = sorted(mc["players"][side], key=lambda r: -r["anytime"])[:5]
        U.out(f"  {ab} to score: " + ", ".join(f"{r['name']} {r['anytime']:.0%}" for r in top))
    if pkt.get("card"):
        U.out(f"  sim card: {pkt['card']}")


def show_coached(pkt, co):
    mt = co["match"]
    ha, aa = pkt["home_abbr"], pkt["away_abbr"]
    for s in ("home", "away"):
        cz = co["coaching"][s]
        U.out(f"  {cz['coach']} ({pkt[s + '_abbr']}): levers {', '.join(cz['levers'])}; rules {'; '.join(cz['rules']) or '-'}"
              + (f"  [fallback from {cz['fallback']['from']}]" if cz.get("fallback") else ""))
    extra = f" (pens {mt['pens']['home']}-{mt['pens']['away']})" if mt.get("pens") else (" AET" if mt.get("et") else "")
    U.out(f"\n  COACHED MATCH  FT {ha} {mt['score']['home']} - {mt['score']['away']} {aa}{extra}")
    for e in mt["events"]:
        if e["t"] in ("goal", "red", "pen_miss"):
            tag = {"goal": "GOAL", "red": "RED", "pen_miss": "PEN MISSED"}[e["t"]]
            U.out(f"   {e.get('disp', ''):>7} {tag:<10} {pkt[e['side'] + '_abbr']}  {e['player']}"
                  + (f" (assist {e['assist']})" if e.get("assist") else "") + (" (pen)" if e.get("pen") else "") + (" (OG)" if e.get("og") else ""))
    hs, as_ = mt["home"]["stats"], mt["away"]["stats"]
    U.table("Team stats", ["", ha, aa], [("xG", f"{hs['xg']:.2f}", f"{as_['xg']:.2f}"), ("shots", hs["shots"], as_["shots"]),
            ("on target", hs["sot"], as_["sot"]), ("possession", f"{hs['poss']:.0f}%", f"{as_['poss']:.0f}%"),
            ("corners", hs["corners"], as_["corners"]), ("fouls", hs["fouls"], as_["fouls"]),
            ("yellow / red", f"{hs['yc']} / {hs['rc']}", f"{as_['yc']} / {as_['rc']}")])
    for s in ("home", "away"):
        rows = [(r["name"] + ("" if r["start"] else " (sub)"), f"{r['min']:.0f}", r["g"], r["a"], r["sh"], r["sot"], r["kp"],
                 f"{r['xg']:.2f}", ("R" if r["rc"] else "Y" if r["yc"] else ""))
                for r in mt[s]["box"] if r["min"] > 0.5]
        U.table(f"{pkt[s + '_abbr']} box ({mt[s]['formation']})", ["player", "MIN", "G", "A", "SH", "SOT", "KP", "xG", "card"], rows)
    if co.get("card"):
        U.out(f"  coached card: {co['card']}")


def flow(league, home, away, away_league=None, event=None, when=None, comp=None, knockout=False,
         first_leg=None, neutral=False, label=None, slug=None):
    import sc_flow as F
    U.out("  simming ..." + (f"  [{label}]" if label else ""))
    pkt = F.run_sim(league, home, away, away_league, event, when, comp, knockout, first_leg=first_leg,
                    neutral=neutral, label=label, slug=slug)
    show_sim(pkt)
    co = None
    if U.yes("Hand to coaches?", "y"):
        import sc_providers as PR
        U.out(f"  coaches: {PR.matchup(PR.current())[1]} (coin flip for sides) ...")
        co = F.coach_match(pkt)
        show_coached(pkt, co)
    if U.yes("Send to agent?", "n"):
        U.out(f"  sent: {F.send_to_agent(pkt, co)}")
    if U.yes("Send to owner inbox?", "n"):
        U.out(f"  sent: {F.send_to_owner(pkt, co)}")
    share = (co or {}).get("share") or pkt.get("share_sim")
    if share and U.yes("Share to X?", "n"):
        import sc_share as SH
        ok, msg = SH.open_share(share)
        U.out(f"  {msg}")


def scheduled():
    import sc_match as SM
    lg = _league_pick(views=True)
    if lg in FX_VIEWS:
        title, slugs = FX_VIEWS[lg]
        fx, seen = [], set()
        for L in C.club_leagues():
            for f in SM.fixtures(L, 7):
                if f.get("slug") in slugs and f["event"] not in seen:
                    seen.add(f["event"]); fx.append(f)
        fx.sort(key=lambda f: f["date"])
    else:
        title, fx = C.LEAGUES[lg]["label"], SM.fixtures(lg, 7)
    if not fx:
        U.out("  no fixtures in the next 7 days"); return
    U.table(f"{title} - next 7 days (ET)", ["#", "kickoff", "match", "comp"],
            [(str(i + 1), f["date"].strftime("%a %m-%d %H:%M"), f"{f['home']} v {f['away']}", f.get("comp_label") or f["comp"] or "league")
             for i, f in enumerate(fx)])
    c = U.ask("fixture", "1", [str(i + 1) for i in range(len(fx))])
    f = fx[int(c) - 1]
    flow(f["league"], f["home"], f["away"], f["away_league"], f["event"], f["date"], f["comp"], f["knockout"],
         f.get("first_leg"), f.get("neutral"), f.get("comp_label"), f.get("slug"))


def any_two():
    U.out("  HOME side")
    lh = _league_pick(); h = _club_pick(lh, "home club")
    U.out("  AWAY side")
    la = _league_pick(); a = _club_pick(la, "away club")
    if (lh, h) == (la, a):
        U.out("  pick two different clubs"); return
    ko = U.yes("Cup tie (extra time + pens if level)?", "n")
    fl, neu, lab = None, False, None
    if ko:
        v = U.ask("2nd leg? first-leg score home-away from this home side's view (e.g. 1-2, blank = one-off)", "")
        if v and "-" in v:
            try:
                x, y = (int(z) for z in v.split("-", 1))
                fl, lab = {"home": x, "away": y}, f"CUP TIE 2ND LEG, AGG {x}-{y}"
            except ValueError:
                pass
        if not fl:
            neu = U.yes("Neutral venue (final)?", "n")
            lab = "CUP FINAL" if neu else "CUP TIE"
    flow(lh, h, a, la, comp="Cup tie" if ko else None, knockout=ko, first_leg=fl, neutral=neu, label=lab)


def mashup():
    pool = [(lg, c) for lg in C.club_leagues() for c in C.clubs(lg)]
    (lh, h), (la, a) = random.sample(pool, 2)
    U.out(f"  random mashup: {h} ({C.LEAGUES[lh]['short']}) v {a} ({C.LEAGUES[la]['short']})")
    flow(lh, h, a, la)


def coach_matchup():
    import sc_providers as PR
    cur = PR.current()
    rows = PR.menu_rows(cur)
    U.menu_panel("Coach matchup", [(str(i + 1), (t if ok else U.grey(t))) for i, (mid, t, ok) in enumerate(rows)])
    c = U.ask("matchup", "", [str(i + 1) for i in range(len(rows))] + [""])
    if not c:
        return
    mid, t, ok = rows[int(c) - 1]
    if not ok:
        U.out("  greyed out (key removed) - keeping " + PR.matchup(cur)[1]); return
    s = C.settings(); s["coach_matchup"] = mid; C.save_settings(s)
    U.out(f"  coach matchup: {PR.matchup(mid)[1]}")


def team_selector():
    s = C.settings()
    U.out(f"  following: {', '.join(s.get('followed') or ['all'])}   shadow all fixtures: {s.get('shadow_all')}")
    U.menu_panel("Team selector", [("1", "Follow all"), ("2", "Add a club"), ("3", "Remove a club"),
                                    ("4", f"Shadow sims for every fixture: {'on' if s.get('shadow_all') else 'off'} (toggle)")])
    c = U.ask("choice", "", ["1", "2", "3", "4", ""])
    f = [x for x in (s.get("followed") or []) if x != "all"]
    if c == "1":
        s["followed"] = ["all"]
    elif c == "2":
        lg = _league_pick(); cl = _club_pick(lg, "club")
        s["followed"] = sorted(set(f + [f"{lg}/{cl}"]))
    elif c == "3" and f:
        U.table("Followed", ["#", "club"], [(str(i + 1), x) for i, x in enumerate(f)])
        v = U.ask("remove #", "", [str(i + 1) for i in range(len(f))])
        f.pop(int(v) - 1); s["followed"] = f or ["all"]
    elif c == "4":
        s["shadow_all"] = not s.get("shadow_all")
    C.save_settings(s)


def tunes():
    import sc_tune as T
    P = T.list_pending()
    if not P:
        U.out("  no recommended tunes pending"); return
    U.table("Recommended tunes", ["#", "league", "changes", "reason"],
            [(str(i + 1), p.get("league"), p.get("changes"), p.get("reason")) for i, p in enumerate(P)])
    c = U.ask("pick #", "", [str(i + 1) for i in range(len(P))] + [""])
    if not c:
        return
    p = P[int(c) - 1]
    a = U.ask("a = apply (guarded), r = reject", "", ["a", "r"])
    if a == "a":
        U.out("  checking calibration + backtest ...")
        U.out(f"  {T.apply(p['_file'], 'menu')}")
    else:
        U.out(f"  {T.reject(p['id'])}")


def updater():
    import sc_updater as UP
    st = UP.staleness()
    U.table("Soccer updater", ["job", "state", "age h", "what"],
            [(j, "STALE" if s["stale"] else "ok", s["age_h"], s["what"]) for j, s in st.items()])
    ra = UP.rules_alert()
    if ra:
        U.out(f"  rules alert: {ra.get('headline')}")
    j = U.ask("run a job now (name, blank = back)", "")
    if j in UP.JOBS:
        U.out(f"  {j}: {UP.run_job(j, quiet=False)}")


def calibration():
    import sc_calib as CAL
    for lg in C.leagues_present():
        r = CAL.check(lg, 40, 4)
        ok, rows = CAL.compare(lg, r)
        U.table(f"{C.LEAGUES[lg]['label']} vs 2025-26 - {'PASS' if ok else 'MISS'}", ["metric", "target", "sim", "err"],
                [(x["metric"], x["target"], x["sim"], x["err"]) for x in rows])


def autopsy():
    p = C.LOGS / "autopsy" / "report.md"
    U.out(p.read_text(encoding="utf-8") if p.exists() else "  no autopsy yet (runs every 2h once matches finish)")


def soccer_menu(start_updater=True):
    global _BG
    if start_updater and _BG is None:
        try:
            import sc_updater as UP
            _BG = UP.Background().start()
        except Exception as e:                      # noqa: BLE001
            U.out(f"  updater not started: {type(e).__name__}")
    acts = {"1": scheduled, "2": any_two, "3": mashup, "4": coach_matchup, "5": team_selector, "6": tunes,
            "7": updater, "8": calibration, "9": autopsy}
    while True:
        import sc_providers as PR
        U.menu_panel("Soccer", [("1", "Scheduled fixtures"), ("2", "Any two clubs"), ("3", "Random mashup"),
                                ("4", f"Coach matchup   [{PR.matchup(PR.current())[1]}]"), ("5", "Team selector"),
                                ("6", "Recommended tunes"), ("7", "Updater"), ("8", "Calibration"), ("9", "Autopsy report"),
                                ("q", "Back")], sub="EPL  La Liga  Bundesliga  Ligue 1  Serie A  MLS  |  UCL  UEL  UECL  |  Cups")
        try:
            c = U.ask("choice", "", list(acts) + [""])
        except U.Back:
            return
        if c in acts:
            try:
                acts[c]()
            except U.Back:
                pass
            except Exception as e:                  # noqa: BLE001
                U.out(f"  error: {type(e).__name__}: {e}")
                C.log(f"menu error {type(e).__name__}: {e}")


if __name__ == "__main__":
    soccer_menu()
