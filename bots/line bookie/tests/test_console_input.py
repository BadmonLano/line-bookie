"""Console input after hot reload + clean Ctrl+C quit + startup logo (2026-11-13). Offline; no LB process started.

Root cause reproduced for real on Windows: a process killed by os._exit while msvcrt.getwch() waits leaves the
console input mode raw (0) for the next process in the window. console_restore() must put it back."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import os, sys, socket, subprocess, tempfile, textwrap, threading, time, unittest
from pathlib import Path
def forbidden(*a, **kw): raise AssertionError("NETWORK/EXECUTION FORBIDDEN")
socket.create_connection = forbidden
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import line_bookie as LB

class Keys(unittest.TestCase):
    def test_ctrl_c_in_single_key_prompt_raises_keyboardinterrupt(self):
        if os.name != "nt": self.skipTest("msvcrt only")
        import msvcrt
        saved = msvcrt.getwch; msvcrt.getwch = lambda: "\x03"
        try:
            with self.assertRaises(KeyboardInterrupt): LB.bookie_key("choice", ["1"])
        finally: msvcrt.getwch = saved
    def test_q_is_still_back(self):
        if os.name != "nt": self.skipTest("msvcrt only")
        import msvcrt
        saved = msvcrt.getwch; msvcrt.getwch = lambda: "q"
        try:
            with self.assertRaises(LB.Back): LB.bookie_key("choice", ["1"])
        finally: msvcrt.getwch = saved
    def _line(self, exc):
        saved = LB.con.input
        def boom(*a, **k): raise exc
        LB.con.input = boom
        try: return LB.bookie_line("x")
        finally: LB.con.input = saved
    def test_typed_prompt_ctrl_c_propagates_eof_is_back(self):
        with self.assertRaises(KeyboardInterrupt): self._line(KeyboardInterrupt())
        with self.assertRaises(LB.Back): self._line(EOFError())
    def test_bb_menu_ask_ctrl_c_propagates(self):
        sys.path.insert(0, str(ROOT / "basketball" / "micro"))
        import bb_menu as M
        saved = (M.con.input if M.RICH else None)
        def boom(*a, **k): raise KeyboardInterrupt
        if M.RICH: M.con.input = boom
        import builtins; bsaved = builtins.input; builtins.input = boom
        try:
            with self.assertRaises(KeyboardInterrupt): M.ask("choice", "", ["1"])
        finally:
            builtins.input = bsaved
            if M.RICH: M.con.input = saved

class MenuQuit(unittest.TestCase):
    def setUp(self):
        names = ("_sched_start", "_sched_stop", "_hb_write", "_hb_start", "bookie_favorites", "splash", "bookie_menu",
                 "bookie_key", "bookie_log", "console_restore", "lanes_screen")
        self.saved = {n: getattr(LB, n) for n in names}; self.calls = []
        LB._sched_start = lambda: None; LB._hb_start = lambda: None
        LB._sched_stop = lambda: self.calls.append("sched_stop")
        LB._hb_write = lambda stop=False: self.calls.append(("hb", stop))
        LB.bookie_favorites = lambda: {"nba": [], "soccer": []}
        LB.splash = lambda *a, **k: None; LB.bookie_menu = lambda *a, **k: None; LB.bookie_log = lambda m: None
        LB.console_restore = lambda *a, **k: self.calls.append("restore")
        self.saved_agent = LB.orders.agent_enabled; LB.orders.agent_enabled = lambda: False
        LB._MENU_RELOADING.clear()
    def tearDown(self):
        for n, v in self.saved.items(): setattr(LB, n, v)
        LB.orders.agent_enabled = self.saved_agent; LB._MENU_IDLE.clear()
    def test_ctrl_c_deep_in_a_submenu_quits_cleanly(self):
        keys = iter(["1"])
        LB.bookie_key = lambda *a, **k: next(keys)
        def sub(): raise KeyboardInterrupt
        LB.lanes_screen = sub
        self.assertEqual(LB.main(), 0)
        self.assertEqual(self.calls[0], "restore")          # console fixed before any prompt
        self.assertIn("sched_stop", self.calls); self.assertIn(("hb", True), self.calls)
    def test_q_at_top_still_quits(self):
        def q(*a, **k): raise LB.Back()
        LB.bookie_key = q
        self.assertEqual(LB.main(), 0); self.assertIn("sched_stop", self.calls)

class Reexec(unittest.TestCase):
    def test_reexec_restores_console_before_exit(self):
        order = []
        s = (LB._EXIT, LB.console_restore, LB.autoreload_log, LB.bookie_log)
        LB._EXIT = lambda c: order.append(("exit", c)); LB.console_restore = lambda *a, **k: order.append("restore")
        LB.autoreload_log = lambda m: None; LB.bookie_log = lambda m: None
        try:
            LB._menu_reexec()
        finally:
            LB._EXIT, LB.console_restore, LB.autoreload_log, LB.bookie_log = s
            try: LB._ORDERS_LOCK.release()
            except RuntimeError: pass
        self.assertEqual(order, ["restore", ("exit", LB.RELOAD_EXIT)])

class Supervisor(unittest.TestCase):
    def test_supervisor_passes_boot_mode_and_restores_after_child(self):
        s = (LB.subprocess.Popen, LB.console_mode_get, LB.console_restore, LB.autoreload_log)
        seen = {}; rest = []
        class Child:
            pid = 1
            def wait(self, timeout=None): return 0
        def popen(cmd, env=None, cwd=None): seen["env"] = env; return Child()
        LB.subprocess.Popen = popen; LB.console_mode_get = lambda: 0x1F7
        LB.console_restore = lambda m=None: rest.append(m); LB.autoreload_log = lambda m: None
        try: rc = LB.supervise([])
        finally: LB.subprocess.Popen, LB.console_mode_get, LB.console_restore, LB.autoreload_log = s
        self.assertEqual(rc, 0); self.assertEqual(seen["env"]["LB_CONSOLE_MODE"], str(0x1F7)); self.assertEqual(rest, [0x1F7])

@unittest.skipUnless(os.name == "nt", "Windows console only")
class RealConsole(unittest.TestCase):
    """Hidden throwaway console: reproduce the raw-mode leak, then prove console_restore() heals it."""
    def test_getwch_killed_by_os_exit_leaks_raw_mode_and_restore_heals(self):
        box = Path(tempfile.mkdtemp(prefix="lb-con-"))
        victim = box / "victim.py"; probe = box / "probe.py"; out = box / "out.txt"
        victim.write_text(textwrap.dedent("""
            import msvcrt, os, threading, time
            threading.Thread(target=lambda: (time.sleep(0.7), os._exit(75)), daemon=True).start()
            msvcrt.getwch()
        """))
        probe.write_text(textwrap.dedent(f"""
            import subprocess, sys
            sys.path.insert(0, {str(ROOT)!r})
            import line_bookie as LB
            before = LB.console_mode_get()
            rc = subprocess.call([sys.executable, {str(victim)!r}])
            leaked = LB.console_mode_get()
            LB.console_restore(before)
            after = LB.console_mode_get()
            open({str(out)!r}, "w").write(f"{{before}} {{rc}} {{leaked}} {{after}}")
        """))
        si = subprocess.STARTUPINFO(); si.dwFlags |= subprocess.STARTF_USESHOWWINDOW; si.wShowWindow = 0
        env = dict(os.environ); env.pop("LB_CONSOLE_MODE", None)
        subprocess.run([sys.executable, str(probe)], creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=si,
                       env=env, timeout=120)
        before, rc, leaked, after = out.read_text().split()
        self.assertEqual(int(rc), 75)
        self.assertEqual(int(leaked) & 0x7, 0, "getwch + os._exit should leave the console raw (the bug)")
        self.assertEqual(int(after), int(before)); self.assertEqual(int(after) & 0x7, 0x7)

class Logo(unittest.TestCase):
    def test_logo_png_present_and_first_splash_shows_it_once(self):
        self.assertTrue(LB.LOGO_PNG.exists())
        from rich.console import Console
        saved_con, saved_shown = LB.con, LB._LOGO_SHOWN
        LB.con = Console(record=True, color_system="truecolor", width=120, height=50, force_terminal=True, file=open(os.devnull, "w", encoding="utf-8"))
        try:
            LB._LOGO_SHOWN = False; LB._LOGO_CACHE.clear()
            if "utf" not in (LB.con.encoding or "").lower(): self.skipTest("no utf console in test")
            LB.splash(); first = LB.con.export_text(clear=True)
            LB.splash(); second = LB.con.export_text(clear=True)
        finally:
            LB.con, LB._LOGO_SHOWN = saved_con, saved_shown
        self.assertGreaterEqual(first.count("\u2580"), 40 * 20); self.assertIn("LINE BOOKIE", first)
        self.assertNotIn("\u2580", second); self.assertIn("LINE BOOKIE", second)

if __name__ == "__main__":
    unittest.main()
