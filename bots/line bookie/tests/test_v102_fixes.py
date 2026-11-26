"""v1.0.2 fixes: background warm-up refresh, heartbeat, stale-data warning, weather lane from the loop, fonts,
receipts, Ollama aliases. Offline; nothing reaches Kalshi."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import line_bookie as LB  # noqa: E402


class BackgroundRefresh(unittest.TestCase):
    def test_refresh_bg_returns_at_once_and_dedupes(self):
        gate = threading.Event()
        calls = []

        def slow(g):
            calls.append(g["key"])
            gate.wait(5)
        with patch.object(LB, "refresh", slow):
            t0 = time.time()
            a = LB.refresh_bg({"key": "nba:1", "lane": "nba"})
            b = LB.refresh_bg({"key": "nba:1", "lane": "nba"})
            self.assertLess(time.time() - t0, 1.0, "the tick must not wait for the data refresh")
            self.assertEqual(a["status"], "started_in_background")
            self.assertEqual(b["status"], "already_running")
            gate.set()
            for _ in range(50):
                if "nba:1" not in LB._REFRESH_RUNNING:
                    break
                time.sleep(0.05)
        self.assertEqual(calls, ["nba:1"])

    def test_refresh_timeout_is_capped(self):
        self.assertEqual(LB._refresh_timeout_s(), LB.REFRESH_TIMEOUT_S)
        with patch.dict(os.environ, {"LB_REFRESH_TIMEOUT_S": "5"}):
            self.assertEqual(LB._refresh_timeout_s(), 30)
        src = (ROOT / "line_bookie.py").read_text(encoding="utf-8")
        self.assertNotIn("timeout=25 * 60", src)
        self.assertIn("r['refresh'] = refresh_bg(g)", src)


class StopEndsDataJobs(unittest.TestCase):
    def test_halt_blocks_new_refresh_and_updater_jobs(self):
        sys.path.insert(0, str(ROOT / "basketball" / "micro"))
        import updater as UP
        ran = []
        with patch.object(LB, "refresh", lambda g: ran.append(g["key"])):
            LB._REFRESH_HALT.set()
            try:
                LB.refresh_bg({"key": "soccer:x", "lane": "soccer"})
                for _ in range(50):
                    if "soccer:x" not in LB._REFRESH_RUNNING:
                        break
                    time.sleep(0.02)
            finally:
                LB._REFRESH_HALT.clear()
        self.assertEqual(ran, [], "a refresh queued after a stop must not start")
        UP.HALT.set()
        try:
            with patch.object(UP.subprocess, "run", lambda *a, **k: self.fail("no child after a stop")):
                self.assertEqual(UP.run_job("pretip", teams="BOS,NYK"), (False, "stopped"))
        finally:
            UP.HALT.clear()

    def test_stop_data_children_only_targets_updaters(self):
        import subprocess as sp
        keep = sp.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        kill = sp.Popen([sys.executable, "-c", "import time; time.sleep(30)", "fake_updater.py"])
        try:
            n = LB._stop_data_children(grace=3)
            self.assertEqual(n, 1)
            self.assertIsNotNone(kill.wait(5))
            self.assertIsNone(keep.poll())
        finally:
            for p in (keep, kill):
                if p.poll() is None:
                    p.kill()
                    p.wait()


class Heartbeat(unittest.TestCase):
    def test_guarded_beat_never_overwrites_stopped(self):
        with tempfile.TemporaryDirectory() as td:
            hb = Path(td) / "hb.json"
            with patch.object(LB, "_HB", hb):
                LB._hb(stop=True, reason="signal_SIGTERM")
                ev = threading.Event()
                ev.set()
                LB._hb(stage="cadence_tick", guard=ev)
                d = json.loads(hb.read_text(encoding="utf-8"))
        self.assertEqual(d["scheduler"], "stopped")
        self.assertEqual(d["stop_reason"], "signal_SIGTERM")

    def test_stale_data_warning(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "basketball" / "data"
            p.mkdir(parents=True)
            (p / "injury_live.json").write_text(json.dumps({"fetched_at": "2020-01-01T00:00:00+00:00"}), encoding="utf-8")
            with patch.object(LB, "ROOT", Path(td)):
                w = LB.stale_data_warning()
                self.assertIn("DATA WARNING", w)
                (p / "injury_live.json").write_text(json.dumps({"fetched_at": datetime.now().astimezone().isoformat()}), encoding="utf-8")
                self.assertIsNone(LB.stale_data_warning())


class WeatherLane(unittest.TestCase):
    def test_slots(self):
        d = datetime(2026, 11, 26, 9, 50)
        self.assertEqual(LB._wx_slot("daily", "at", ((9, 45),), d), "20261126-0945")
        self.assertIsNone(LB._wx_slot("daily", "at", ((9, 45),), datetime(2026, 11, 26, 9, 40)))
        self.assertEqual(LB._wx_slot("live", "every", 15, d), LB._wx_slot("live", "every", 15, datetime(2026, 11, 26, 9, 59)))
        self.assertNotEqual(LB._wx_slot("live", "every", 15, d), LB._wx_slot("live", "every", 15, datetime(2026, 11, 26, 10, 0)))

    def test_off_in_test_sandbox_and_runs_once_per_slot(self):
        self.assertEqual(LB._weather_lane_step(), 0, "the sandbox never spawns weather jobs by default")
        started = []

        class P:
            def __init__(self, args, **kw):
                started.append(args[-1])

            def poll(self):
                return 0
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "weather" / "micro").mkdir(parents=True)
            (Path(td) / "weather" / "micro" / "wx_updater.py").write_text("")
            with patch.object(LB, "ROOT", Path(td)), patch.dict(os.environ, {"LB_WEATHER_LANE": "on"}), \
                    patch.object(LB, "slate_tunables", lambda: {"lane_weather": True}), patch("subprocess.Popen", P):
                LB._WX_PROCS.clear()
                n1 = LB._weather_lane_step(datetime(2026, 11, 26, 9, 50))
                n2 = LB._weather_lane_step(datetime(2026, 11, 26, 9, 52))
            LB._WX_PROCS.clear()
        self.assertEqual(n1, 3)            # live, paper, daily (saver is outside its 2 h window at 09:50)
        self.assertEqual(sorted(started), ["daily", "live", "paper"])
        self.assertEqual(n2, 0, "same slot: nothing started twice")

    def test_off_switch(self):
        with patch.dict(os.environ, {"LB_WEATHER_LANE": "off"}):
            self.assertEqual(LB._weather_lane_step(), 0)


class Fonts(unittest.TestCase):
    def test_cards_font_works_without_windows_fonts(self):
        sys.path.insert(0, str(ROOT / "basketball" / "micro"))
        import cards as C
        with patch.object(C, "WIND", "/nonexistent-fonts"):
            C._FONTS.clear()
            f = C.F("segoeuib.ttf", 13)
            self.assertIsNotNone(f)
            self.assertTrue(hasattr(f, "getbbox"))
            C._FONTS.clear()


class Ollama(unittest.TestCase):
    def test_one_name_with_aliases(self):
        for name in ("OLLAMA_BASE_URL", "OLLAMA_URL", "OLLAMA_LOCAL_URL"):
            with patch.object(LB, "_env", lambda: {}), patch.dict(os.environ, {"XAI_API_KEY": "", "GROK_API_KEY": "", "THEXAIAPI_KEY": "",
                                                                                "OLLAMA_BASE_URL": "", "OLLAMA_URL": "", "OLLAMA_LOCAL_URL": "", name: "http://x"}):
                self.assertTrue(LB._coach_live_configured(), name)
        ex = (ROOT.parent / ".env.example").read_text(encoding="utf-8")
        self.assertIn("OLLAMA_BASE_URL=", ex)
        self.assertNotIn("OLLAMA_LOCAL_URL=", ex)


class NoKeys(unittest.TestCase):
    def test_public_market_get_goes_unsigned_and_account_reads_fail_cleanly(self):
        from kalshi_client import client
        seen = []

        class R:
            status_code = 200
            headers = {}
            content = b"{}"
            text = "{}"

            def json(self):
                return {"markets": []}
        def fake(method, url, **k):
            seen.append((method, url, k.get("headers")))
            return R()
        with patch.object(client, "_keys_ready", lambda: False), patch.object(client.httpx, "request", fake), \
                patch.object(client.auth, "headers", lambda *a, **k: self.fail("must not sign without keys")):
            self.assertEqual(client.get("/markets", {"series_ticker": "KXNBAGAME"}), {"markets": []})
            with self.assertRaises(client.KalshiError):
                client.get("/portfolio/balance")
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0][2], {})


class PrivateRefs(unittest.TestCase):
    def test_no_private_names_left(self):
        src = (ROOT / "line_bookie.py").read_text(encoding="utf-8")
        for bad in ("Meme Sniper", "Perps", "owner-ping", "build_mode", "COMMS_TEMPLATE", "LineBookie Weather"):
            self.assertNotIn(bad, src, bad)


if __name__ == "__main__":
    unittest.main(verbosity=2)
