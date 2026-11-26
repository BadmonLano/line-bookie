"""Console resize fix (2026-11-13, owner: menus broke after narrowing the window). Offline; no LB process started.

Every box must fit the window it is drawn in (60 / 100 / 200 columns, cap 120), the active screen must redraw
after a resize, and prompt defaults like [s] must never be read as rich markup (it struck through the hint)."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import os, sys, socket, time, unittest
from pathlib import Path
def forbidden(*a, **kw): raise AssertionError("NETWORK/EXECUTION FORBIDDEN")
socket.create_connection = forbidden
ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "shared", ROOT / "basketball" / "micro", ROOT / "soccer" / "micro"):
    if str(p) not in sys.path: sys.path.insert(0, str(p))
import line_bookie as LB
import bb_menu as M
import sc_ui as U
import lb_console as LBC
from rich.console import ConsoleDimensions
from rich.text import Text

WIDTHS = (60, 100, 200)

def rec_console(w, h=50):
    return LBC.FitConsole(record=True, color_system="truecolor", width=w, height=h, force_terminal=True,
                          highlight=False, file=open(os.devnull, "w", encoding="utf-8"))

def player(i):
    return {"name": f"Very Long Player Name {i}", "min": 30 + i, "pts": 20 - i, "reb": 7, "oreb": 2, "ast": 5, "stl": 1,
            "blk": 1, "tov": 2, "fl": 3, "fgm": 8, "fga": 16, "tpm": 2, "tpa": 6, "ftm": 2, "fta": 3, "pm": 4 - i}

def draw_everything():
    LB._LOGO_SHOWN = False
    LB.splash()
    LB.bookie_menu("Lanes", [("1", "NBA " * 30), ("2", "Soccer"), ("q", "Back")], sub="Q / Esc / B = Back " * 6)
    M.menu_panel("Coach matchup  (live coaching only; heuristic stays offline)  " * 2,
                 [("1", "Grok vs Gork " * 12), ("h", "home coach"), ("a", "away coach")], sub="pick a key " * 10)
    M.table("Recommended tunes (from the real-game autopsy)", ["#", "id", "summary", "expected"],
            [["1", "tune_20261101_005418", "home_court_pts 2.3 -> 2.0 (home margin +1.4) " * 3,
              "margin_bias_home +1.4 -> +1.1 " * 3]])
    M.box_table("DAL coached game", [player(i) for i in range(8)], ints=True)
    M.quarter_table("Line score", "DAL", "MIN", [{"home": 25, "away": 27}] * 4, ints=True)
    U.table("Recommended tunes", ["#", "league", "changes", "reason"], [["1", "EPL", "x " * 80, "y " * 80]])
    U.menu_panel("Soccer", [("1", "Sim a fixture " * 10)], sub="q = back " * 12)

class Fit(unittest.TestCase):
    def setUp(self):
        self.saved = (LB.con, M.con, U.con, LB._LOGO_SHOWN)
    def tearDown(self):
        LB.con, M.con, U.con, LB._LOGO_SHOWN = self.saved

    def test_no_line_exceeds_the_window_at_60_100_200(self):
        for w in WIDTHS:
            c = rec_console(w); LB.con = M.con = U.con = c
            draw_everything()
            txt = c.export_text()
            longest = max(len(l) for l in txt.splitlines())
            self.assertLessEqual(longest, min(w, LBC.MAX_WIDTH), f"width {w}: a line is {longest} wide")
            self.assertIn("LINE BOOKIE", txt)
            self.assertIn("Recommended tunes", txt)

    def test_wide_window_is_capped_at_120(self):
        c = rec_console(200)
        self.assertEqual(c.width, 120); self.assertGreaterEqual(c.real_size().width, 199)  # 199 on a legacy console
        self.assertIn(rec_console(60).width, (59, 60))

    def test_logo_scales_to_the_window(self):
        for w, h, want in ((120, 50, 40), (60, 30, 28), (24, 30, 0)):
            c = rec_console(w, h); LB.con = c; LB._LOGO_SHOWN = False; LB._LOGO_CACHE.clear()
            if "utf" not in (c.encoding or "").lower(): self.skipTest("no utf console in test")
            LB.splash()
            txt = c.export_text()
            rows = [l for l in txt.splitlines() if "\u2580" in l]
            self.assertTrue(rows, f"logo missing at {w}")
            got = max(l.count("\u2580") for l in rows)
            if want: self.assertEqual(got, want)
            else: self.assertTrue(10 <= got <= w - 4, got)        # very narrow: shrinks to fit inside the box
            self.assertLessEqual(max(len(l) for l in txt.splitlines()), w)

class Redraw(unittest.TestCase):
    def make(self, w):
        box = {"w": w}
        class Resizable(LBC.FitConsole):
            def real_size(self): return ConsoleDimensions(box["w"], 50)
        c = Resizable(record=True, color_system="truecolor", force_terminal=True, highlight=False,
                      file=open(os.devnull, "w", encoding="utf-8"))
        return c, box

    def test_resize_before_prompt_clears_and_redraws_at_new_width(self):
        c, box = self.make(200)
        M_saved = M.con; M.con = c
        try:
            M.menu_panel("Basketball", [("1", "Sim a game"), ("7", "Coach matchup")])
            c.export_text(clear=True)
            box["w"] = 60
            self.assertTrue(c.refit())
            out = c.export_text()
            self.assertIn("Coach matchup", out)
            self.assertLessEqual(max(len(l) for l in out.splitlines()), 60)
            self.assertFalse(c.refit())       # same size again: no redraw
        finally:
            M.con = M_saved

    def test_frame_resets_after_an_answer_but_survives_a_reask(self):
        c, box = self.make(100)
        c.print("menu A")
        with c.prompting("x"): pass
        c.keep_frame(); c.print("choose one of: 1, 2")
        self.assertEqual(len(c._frame), 2)
        with c.prompting("x"): pass
        c.print("menu B")
        self.assertEqual([o for o, _ in c._frame], [("menu B",)])

    def test_resize_while_waiting_redraws_screen_and_prompt(self):
        c, box = self.make(120)
        c.print("the menu")
        c.export_text(clear=True)
        with c.prompting(Text("choice > "), show=True):
            box["w"] = 70
            time.sleep(LBC.POLL_S * 2 + LBC.SETTLE_S + 0.5)
        out = c.export_text()
        self.assertIn("the menu", out); self.assertIn("choice > ", out)

class PromptMarkup(unittest.TestCase):
    def test_default_s_is_not_strikethrough(self):
        t = LBC.prompt_text("a = apply (guarded)  v = view details  s = skip", "s")
        self.assertIn("[s] (q = back) > ", t.plain)
        self.assertFalse(any("strike" in str(sp.style) for sp in t.spans))

    def _seen(self, mod, fn, *a):
        seen = []
        saved = mod.con.input
        mod.con.input = lambda p="", **k: (seen.append(p), "s")[1]
        try: fn(*a)
        finally: mod.con.input = saved
        return seen[0]

    def test_menu_prompts_pass_plain_text(self):
        for mod, fn, args in ((M, M.ask, ("a = apply", "s", ["a", "v", "s"])),
                              (U, U.ask, ("a = apply", "s", ["a", "s"]))):
            p = self._seen(mod, fn, *args)
            self.assertIsInstance(p, Text); self.assertIn("[s] (q = back) >", p.plain)
            self.assertFalse(any("strike" in str(sp.style) for sp in p.spans))
        saved = (LB.SMOKE, LB.console_restore); LB.SMOKE = False; LB.console_restore = lambda *a, **k: None
        try: p = self._seen(LB, LB.bookie_line, "count", "s")
        finally: LB.SMOKE, LB.console_restore = saved
        self.assertIn("[s] (q = back) >", p.plain)

    def test_one_shared_console(self):
        self.assertIs(LB.con, LBC.console()); self.assertIs(M.con, LBC.console()); self.assertIs(U.con, LBC.console())

if __name__ == "__main__":
    unittest.main()
