"""Late-boot cadence catch-up regression (2026-11-12). Offline: sandboxed logs, sockets forbidden, fire() stubbed."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import sys, tempfile, socket, json, unittest, os
from pathlib import Path
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace, ModuleType
TEMP = tempfile.TemporaryDirectory(prefix="lb-catchup-"); BOX = Path(TEMP.name)
def forbidden(*a, **kw): raise AssertionError("NETWORK/EXECUTION FORBIDDEN")
if isinstance(socket.socket, type):  # suite may already have replaced it with a forbidden() stub
    class _Guarded(socket.socket):
        def connect(self, *a, **k): raise AssertionError('NETWORK FORBIDDEN')
        def connect_ex(self, *a, **k): raise AssertionError('NETWORK FORBIDDEN')
    socket.socket = _Guarded
socket.create_connection = forbidden
_ENV_KEYS = ("LB_CADENCE_LOG", "LB_CADENCE_LEDGER")
_saved = {k: os.environ.get(k) for k in _ENV_KEYS}
os.environ["LB_CADENCE_LOG"] = str(BOX / "cadence.jsonl"); os.environ["LB_CADENCE_LEDGER"] = str(BOX / "cadence_ledger.jsonl")
import line_bookie as LB
for _k, _v in _saved.items():  # do not leak this sandbox into other suite modules
    os.environ.pop(_k, None) if _v is None else os.environ.__setitem__(_k, _v)
T = datetime(2026, 11, 13, 0, tzinfo=timezone.utc)  # 7:00 PM ET tip

class CatchUp(unittest.TestCase):
    def setUp(self):
        self.env = {k: os.environ.get(k) for k in _ENV_KEYS}
        os.environ["LB_CADENCE_LOG"] = str(BOX / "cadence.jsonl")
        os.environ["LB_CADENCE_LEDGER"] = str(BOX / "cadence_ledger.jsonl")
        for f in ("cadence.jsonl", "cadence_ledger.jsonl"):
            (BOX / f).unlink(missing_ok=True)
        self.saved = {k: getattr(LB, k) for k in ("cadence_now", "cadence__tun", "_orders", "_relay_event", "_slate_step", "_close_snaps", "prune", "add_packet", "slate_tunables", "in_active_hours")}
        LB.cadence__tun = lambda: dict(enabled=True, lanes={"nba": True, "soccer": True}, lead=60, warm=180, recheck=90, soccer_lead=75, resim_min=12)
        LB._orders = lambda: None; LB._relay_event = lambda *a: None; LB._slate_step = lambda *a: 0; LB._close_snaps = lambda *a: 0
        LB.prune = lambda: None; LB.add_packet = lambda *a: None; LB.slate_tunables = lambda: {}; LB.in_active_hours = lambda t=None: True
        self.assertNotIn("logs", str(LB._cadence_ledger_path()).replace(str(BOX), ""))
    def tearDown(self):
        for k, v in self.saved.items(): setattr(LB, k, v)
        for k, v in self.env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    def runner(self, games, now):
        LB.cadence_now = lambda: now
        r = LB.Runner(); r.games = {g["key"]: g for g in games}; r.rescan = lambda *a, **k: None
        fired = []
        r.fire = lambda g, step: fired.append((g["key"], step)) or {"packet": "sandbox" if step in ("packet", "lineup") else None}
        return r, fired
    def rows(self):
        p = BOX / "cadence_ledger.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []
    def game(self, key="nba:2", tip=T):
        return dict(key=key, lane="nba", tip=tip, favorites_on=["slate"], label=key)

    def test_late_boot_runs_all_steps_in_order_before_tip(self):
        # boot 34 min before tip: warmup+sims windows passed, packet window open -> all four run, in order
        r, fired = self.runner([self.game()], T - timedelta(minutes=34))
        r.tick()
        self.assertEqual([s for _k, s in fired], ["warmup", "sims", "packet", "lineup"])
        self.assertFalse([x for x in self.rows() if x["status"] == "skipped"])
    def test_t_minus_10_boot(self):
        r, fired = self.runner([self.game()], T - timedelta(minutes=10))
        r.tick()
        self.assertEqual([s for _k, s in fired], ["warmup", "sims", "packet", "lineup"])
        self.assertEqual(LB.catchup_sims(self.game(), T - timedelta(minutes=10)), 350)
    def test_tipped_and_yesterday_games_still_skip(self):
        old = self.game("nba:1", T - timedelta(days=1)); live = self.game("nba:3", T - timedelta(minutes=5))
        r, fired = self.runner([old, live], T)
        r.tick()
        self.assertEqual([f for f in fired if f[1] != "settle"], [])
        self.assertTrue(all(x["status"] == "skipped" and x["why"].startswith("missed window") for x in self.rows() if x["step"] != "settle"))
    def test_wrong_missed_window_rows_are_retried(self):
        g = self.game()
        with open(BOX / "cadence_ledger.jsonl", "w") as f:
            for s in ("warmup", "sims", "packet", "lineup"):
                f.write(json.dumps({"key": g["key"], "step": s, "status": "skipped", "why": "missed window (deadline 18:00 ET)"}) + "\n")
        r, fired = self.runner([g], T - timedelta(minutes=30))
        r.tick()
        self.assertEqual([s for _k, s in fired], ["warmup", "sims", "packet", "lineup"])
        r.tick()  # idempotent: nothing fires twice
        self.assertEqual(len(fired), 4)
    def test_no_rerun_of_warmup_sims_after_packet_sent(self):
        g = self.game()
        with open(BOX / "cadence_ledger.jsonl", "w") as f:
            f.write(json.dumps({"key": g["key"], "step": "warmup", "status": "skipped", "why": "missed window (deadline 17:30 ET)"}) + "\n")
            f.write(json.dumps({"key": g["key"], "step": "sims", "status": "skipped", "why": "missed window (deadline 18:00 ET)"}) + "\n")
            f.write(json.dumps({"key": g["key"], "step": "packet", "status": "sent"}) + "\n")
        r, fired = self.runner([g], T - timedelta(minutes=20))
        r.tick()
        self.assertEqual([s for _k, s in fired], ["lineup"])
    def test_on_time_boot_unchanged(self):
        r, fired = self.runner([self.game()], T - timedelta(minutes=170))
        r.tick()
        self.assertEqual([s for _k, s in fired], ["warmup"])
    def test_reduced_sims_scale(self):
        g = self.game()
        self.assertEqual(LB.catchup_sims(g, T - timedelta(minutes=90)), 1000)
        self.assertEqual(LB.catchup_sims(g, T - timedelta(minutes=20)), 1000)
        self.assertEqual(LB.catchup_sims(g, T - timedelta(minutes=7)), 150)
        self.assertEqual(LB.catchup_sims(g, T - timedelta(minutes=2)), 100)
    def test_earliest_tip_chain_first(self):
        a = self.game("nba:a", T); b = self.game("nba:b", T + timedelta(minutes=20))
        r, fired = self.runner([b, a], T - timedelta(minutes=30))
        r.tick()
        self.assertEqual(fired[:4], [("nba:a", s) for s in ("warmup", "sims", "packet", "lineup")])
    def test_packet_flagged_reduced(self):
        pk = BOX / "pk.json"; pk.write_text(json.dumps({"kind": "game_package"}))
        g = self.game(); g["raw"] = {}
        LB.cadence_now = lambda: T - timedelta(minutes=8)
        r = LB.Runner(); r.ctx[g["key"]] = {"catch_up": {"late": True, "steps": ["warmup", "sims", "packet"]}, "pkt": {}, "sims_used": 300}
        saved = (LB.slate_build, LB.confirmed, LB.readiness_attach)
        try:
            LB.slate_build = lambda g, steps=(), **k: {"packet": str(pk)} if "packet" in steps else {}
            LB.confirmed = lambda g: {"status": "projected"}; LB.readiness_attach = lambda d: d
            r.fire(g, "packet")
        finally:
            LB.slate_build, LB.confirmed, LB.readiness_attach = saved
        d = json.loads(pk.read_text())
        self.assertTrue(d["catch_up"]["reduced_sims"]); self.assertEqual(d["catch_up"]["sims"], 300)


class MenuReload(unittest.TestCase):
    """Menu live-reload safe point: offline, no real exit, no real loop."""
    def setUp(self):
        LB._MENU_IDLE.clear(); LB._MENU_RELOADING.clear()
        self.exit_codes = []; self.saved_exit = LB._EXIT; LB._EXIT = lambda c: self.exit_codes.append(c)
        self.saved_log = LB.autoreload_log; LB.autoreload_log = lambda m: None
        self.saved_blog = LB.bookie_log; LB.bookie_log = lambda m: None
    def tearDown(self):
        LB._EXIT = self.saved_exit; LB.autoreload_log = self.saved_log
        LB.bookie_log = self.saved_blog
        LB._MENU_IDLE.clear(); LB._MENU_RELOADING.clear()
        if LB._ORDERS_LOCK.locked(): LB._ORDERS_LOCK.release()
    def test_no_reload_while_menu_busy(self):
        W = SimpleNamespace(check=lambda: True)
        self.assertFalse(LB._menu_reload_gate(W))           # a screen/action is running
        self.assertFalse(LB._MENU_RELOADING.is_set())
    def test_reload_only_when_idle_and_code_changed(self):
        LB._MENU_IDLE.set()
        self.assertFalse(LB._menu_reload_gate(SimpleNamespace(check=lambda: False)))
        self.assertFalse(LB._menu_reload_gate(None))
        self.assertTrue(LB._menu_reload_gate(SimpleNamespace(check=lambda: True)))
        self.assertTrue(LB._MENU_RELOADING.is_set())
    def test_reexec_waits_for_order_intake_then_exits_75(self):
        import threading, time as _t
        LB._ORDERS_LOCK.acquire()                            # an order intake is in flight
        th = threading.Thread(target=LB._menu_reexec, daemon=True); th.start()
        _t.sleep(0.3); self.assertEqual(self.exit_codes, [])
        LB._ORDERS_LOCK.release(); th.join(2)
        self.assertEqual(self.exit_codes, [LB.RELOAD_EXIT])
    def test_menu_does_not_dispatch_once_reload_claimed(self):
        import threading
        LB._MENU_IDLE.set(); LB._menu_reload_gate(SimpleNamespace(check=lambda: True))
        th = threading.Thread(target=LB._menu_wait_if_reloading, daemon=True); th.start(); th.join(0.5)
        self.assertTrue(th.is_alive())                        # blocked: keypress is not dispatched
    def test_menu_dispatch_normal_when_no_reload(self):
        LB._MENU_IDLE.set(); LB._menu_wait_if_reloading()
        self.assertFalse(LB._MENU_IDLE.is_set())
    def test_menu_entry_uses_supervisor_and_thread_watches_only_when_supervised(self):
        src = Path(LB.__file__).read_text(encoding="utf-8")
        tail = src[src.index('print(f"unknown command {argv[0]!r}'):]
        self.assertLess(tail.index("return supervise(sys.argv[1:])"), tail.index("return main()"))
        self.assertIn("start_thread(log=lambda m: bookie_log(m), menu=True)", src)
        self.assertIn("'watch': menu and os.environ.get('LB_SUPERVISED') == '1'", src)

if __name__ == "__main__":
    unittest.main(verbosity=2)
