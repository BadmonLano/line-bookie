"""2026-11-13 open coach matchup (owner: "what about openai vs claude? ... other models so ppl dont feel locked").
Registry, per-seat persistence, disabled state naming the missing key, Grok fallback, provider+model labels.
Offline: no network, no API calls, no LB process started; config.json is redirected to a temp file."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import json, os, sys, tempfile, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "basketball" / "micro"))
os.environ["LB_ORDERS_LOCK"] = "1"; os.environ["BB_NO_SLIDER_LOG"] = "1"; os.environ["BB_NO_CONFIDENCE_LOG"] = "1"
TMP = tempfile.TemporaryDirectory(prefix="lb-coachreg-")
import providers as PV, coach_brief as CB, updater as UP
CB.LOG = Path(TMP.name) / "coach.log"
VALID = json.dumps({"levers": [{"do": "ride_it_out"}], "timeouts": [], "why": "ok"})
REQUIRED = ["xai", "openai", "anthropic", "gemini", "deepseek", "mistral", "openrouter", "bedrock", "ollama_local", "custom"]


class FakeEnv:
    """Patch PV._lookup so tests control which key NAMES exist (values are dummies, never real keys)."""
    def __init__(self, names): self.names = set(names)
    def __enter__(self):
        self.saved = PV._lookup
        PV._lookup = lambda ns: next(("dummy" for n in ns if n in self.names), None)
        self.up = PV._ollama_up; PV._ollama_up = lambda base, timeout=0.6: "OLLAMA_UP" in self.names
        return self
    def __exit__(self, *a):
        PV._lookup = self.saved; PV._ollama_up = self.up


class Registry(unittest.TestCase):
    def test_every_provider_present_and_complete(self):
        for pid in REQUIRED:
            self.assertIn(pid, PV.REGISTRY, pid)
        for pid, e in PV.REGISTRY.items():
            self.assertIn(e["kind"], ("xai", "openai", "anthropic", "bedrock"), pid)
            self.assertIsInstance(e["keys"], list, pid)
            self.assertTrue(e.get("label") and e.get("short"), pid)
            if not e.get("custom"):
                self.assertTrue(e.get("model"), pid)
            if e["kind"] == "openai" and not e.get("custom"):
                self.assertTrue(e.get("base"), pid)
        self.assertEqual(PV.REGISTRY["xai"]["personas"], ["grok", "gork"])
        self.assertEqual(PV.REGISTRY["bedrock"]["also"], ["AWS_SECRET_ACCESS_KEY"])

    def test_make_seat_model_editable(self):
        s = PV.make_seat("openrouter", model="google/gemini-2.5-pro")
        self.assertEqual(s, {"provider": "openrouter", "model": "google/gemini-2.5-pro", "persona": "openrouter"})
        self.assertEqual(PV.make_seat("gemini")["model"], PV.REGISTRY["gemini"]["model"])
        self.assertEqual(PV.make_seat("xai", persona="gork")["persona"], "gork")
        c = PV.make_seat("custom", model="m1", base_url="https://h/v1", key_env="MY_API_KEY")
        self.assertEqual((c["base_url"], c["key_env"]), ("https://h/v1", "MY_API_KEY"))

    def test_seat_safety_key_env_and_base_url(self):
        # 2026-11-13 review fix: never send an arbitrary env var (e.g. a Kalshi key) or use plain http to a remote host
        for bad in ("KALSHI_API_KEY", "KALSHI_PRIVATE_KEY", "MY_KEY", "PATH", "my_api_key"):
            with self.assertRaises(ValueError):
                PV.make_seat("custom", model="m1", base_url="https://h/v1", key_env=bad)
            self.assertFalse(PV.key_env_ok(bad))
        with self.assertRaises(ValueError):
            PV.make_seat("custom", model="m1", base_url="http://h/v1", key_env="MY_API_KEY")
        self.assertTrue(PV.key_env_ok("none"))
        self.assertTrue(PV.base_url_ok("http://localhost:11434", allow_local_http=True))
        self.assertFalse(PV.base_url_ok("http://evil.example/v1", allow_local_http=True))
        self.assertFalse(PV.base_url_ok("http://localhost:8000/v1"))
        with FakeEnv(["KALSHI_API_KEY"]):
            ok, note = PV.status("custom", {"model": "m", "base_url": "https://h/v1", "key_env": "KALSHI_API_KEY"})
            self.assertFalse(ok); self.assertIn("refused", note)
            with self.assertRaises(RuntimeError):
                PV.call("custom", "s", "u", model="m", seat={"model": "m", "base_url": "https://h/v1", "key_env": "KALSHI_API_KEY"})


class Disabled(unittest.TestCase):
    def test_missing_key_names_exact(self):
        with FakeEnv([]):
            self.assertEqual(PV.status("gemini"), (False, "missing GEMINI_API_KEY (or GOOGLE_API_KEY) in bots\\.env"))
            self.assertEqual(PV.status("openai"), (False, "missing OPENAI_API_KEY in bots\\.env"))
            self.assertEqual(PV.status("bedrock"), (False, "missing AWS_ACCESS_KEY_ID + AWS_SECRET_ACCESS_KEY in bots\\.env"))
            ok, note = PV.status("custom", {"model": "m"})
            self.assertFalse(ok); self.assertIn("base URL", note); self.assertIn("CUSTOM_LLM_API_KEY", note)
            self.assertFalse(PV.status("ollama_local")[0])
        with FakeEnv(["GOOGLE_API_KEY", "AWS_ACCESS_KEY_ID", "OLLAMA_UP"]):
            self.assertTrue(PV.status("gemini")[0])
            self.assertEqual(PV.status("bedrock"), (False, "missing AWS_SECRET_ACCESS_KEY in bots\\.env"))
            self.assertTrue(PV.status("ollama_local")[0])
        with FakeEnv(["MY_API_KEY"]):
            self.assertTrue(PV.status("custom", {"model": "m", "base_url": "https://h/v1", "key_env": "MY_API_KEY"})[0])
            self.assertTrue(PV.status("custom", {"model": "m", "base_url": "https://h/v1", "key_env": "none"})[0])
            self.assertFalse(PV.status("custom", {"model": "m", "base_url": "http://h/v1", "key_env": "MY_API_KEY"})[0])

    def test_menu_shows_every_provider_even_disabled(self):
        import bb_menu as M
        with FakeEnv(["XAI_API_KEY"]):
            rows = M.provider_rows()
        self.assertEqual(len(rows), len(PV.REGISTRY) + 1)      # xai twice: Grok + Gork
        pids = [r[1] for r in rows]
        for pid in REQUIRED:
            self.assertIn(pid, pids)
        claude = next(r for r in rows if r[1] == "anthropic")
        self.assertFalse(claude[4]); self.assertIn("ANTHROPIC_API_KEY", claude[3]); self.assertIn("disabled", claude[3])
        self.assertTrue(rows[0][4] and rows[1][4])
        self.assertIn("Gork", rows[1][3])

    def test_no_secret_values_in_status(self):
        saved = PV._lookup
        PV._lookup = lambda ns: "sk-SECRET-VALUE-123" if ns else None
        try:
            for pid in PV.REGISTRY:
                self.assertNotIn("SECRET-VALUE", PV.status(pid, {"model": "m", "base_url": "https://h"}, probe=False)[1])
        finally:
            PV._lookup = saved


class Persistence(unittest.TestCase):
    def setUp(self):
        self.saved = UP.CONFIG_FILE
        UP.CONFIG_FILE = Path(TMP.name) / f"config_{self._testMethodName}.json"
        UP.CONFIG_FILE.write_text(json.dumps({"coach": {"sides": "coin_flip"}, "coach_matchup": {
            "home": {"provider": "xai", "model": "grok-4.7", "persona": "grok"},
            "away": {"provider": "xai", "model": "grok-4.7", "persona": "gork"}, "timeout_call_seconds": 120, "_note": "keep"}}))
    def tearDown(self):
        UP.CONFIG_FILE = self.saved

    def test_save_open_matchup_and_back_to_quick(self):
        import bb_menu as M
        seats = M._seats_cfg()
        self.assertTrue(PV.is_quick_default(seats))
        self.assertEqual(M._matchup_label(), "Grok vs Gork (Gork mode)")
        seats["home"] = PV.make_seat("openai", model="gpt-4.1")
        seats["away"] = PV.make_seat("anthropic", model="claude-opus-4-1")
        M._save_seats(seats)
        cfg = json.loads(UP.CONFIG_FILE.read_text())
        self.assertEqual(cfg["coach"]["matchup"], "open")
        self.assertEqual(cfg["coach_matchup"]["home"], {"provider": "openai", "model": "gpt-4.1", "persona": "openai"})
        self.assertEqual(cfg["coach_matchup"]["away"], {"provider": "anthropic", "model": "claude-opus-4-1", "persona": "anthropic"})
        self.assertEqual(cfg["coach_matchup"]["_note"], "keep"); self.assertEqual(cfg["coach_matchup"]["timeout_call_seconds"], 120)
        self.assertEqual(M._matchup_label(), "home OpenAI (gpt-4.1) vs away Claude (claude-opus-4-1)")
        with FakeEnv(["OPENAI_API_KEY", "ANTHROPIC_API_KEY"]):
            m = PV.coach_matchup({"grok_side": "home"}, config=cfg["coach_matchup"])
        self.assertEqual((m["home"]["spec"], m["home"]["model"]), ("openai:openai", "gpt-4.1"))
        self.assertEqual((m["away"]["spec"], m["away"]["model"]), ("anthropic:anthropic", "claude-opus-4-1"))
        M._save_seats({s: dict(PV.QUICK_DEFAULT[s]) for s in ("home", "away")})
        cfg = json.loads(UP.CONFIG_FILE.read_text())
        self.assertEqual(cfg["coach"]["matchup"], "gork"); self.assertTrue(PV.is_quick_default(cfg["coach_matchup"]))

    def test_matchup_rows_render(self):
        import bb_menu as M
        with FakeEnv(["XAI_API_KEY"]):
            rows = M.matchup_rows()
        keys = [r[0] for r in rows]
        self.assertEqual(keys, ["1", "h", "a", "s", "t"])
        self.assertTrue(rows[0][1].startswith("* Grok vs Gork"))
        self.assertIn("HOME coach: Grok (xAI) - grok-4.7", rows[1][1]); self.assertIn("AWAY coach: Gork (xAI, Gork mode) - grok-4.7", rows[2][1])


class FallbackAndLabels(unittest.TestCase):
    def test_not_ready_seat_falls_back_to_grok_and_says_so(self):
        with FakeEnv(["XAI_API_KEY"]):
            m = PV.coach_matchup({"grok_side": "home"}, config={"home": {"provider": "gemini", "model": "gemini-2.5-pro", "persona": "gemini"}})
        self.assertEqual((m["home"]["provider"], m["home"]["persona"]), ("xai", "grok"))
        self.assertIn("GEMINI_API_KEY", m["home"]["fallback"]["error"])
        self.assertEqual(PV.coach_line("home", "WAS", m["home"]), "HOME: WAS coached by Grok (grok-4.7) [fallback from gemini:gemini-2.5-pro]")
        self.assertIn("fallback Grok", CB.LOG.read_text(encoding="utf-8"))

    def test_labels_name_provider_and_model(self):
        with FakeEnv(["DEEPSEEK_API_KEY", "OPENROUTER_API_KEY"]):
            m = PV.coach_matchup({"grok_side": "away"}, config={"home": {"provider": "deepseek", "model": "deepseek-reasoner", "persona": "deepseek"},
                                                                "away": {"provider": "openrouter", "model": "google/gemini-2.5-pro", "persona": "openrouter"}})
        # coin flip put the home seat away: the seats swap, labels travel with them
        self.assertEqual(PV.coach_line("away", "DET", m["away"]), "AWAY: DET coached by DeepSeek (deepseek-reasoner)")
        self.assertEqual(PV.coach_line("home", "WAS", m["home"]), "HOME: WAS coached by OpenRouter (google/gemini-2.5-pro)")
        self.assertEqual(PV.label("bedrock:bedrock"), "Bedrock"); self.assertEqual(PV.label("xai:gork"), "Gork")

    def test_pregame_failed_call_falls_back_to_grok(self):
        seen = []
        def fake(provider, system, user, model=None, temperature=0.2, timeout=None, seat=None):
            seen.append(provider)
            if provider == "mistral":
                raise RuntimeError("HTTP 503 upstream down")
            return VALID, "grok-4.7"
        saved = (CB.call_model, CB.render)
        CB.call_model, CB.render = fake, (lambda c: "brief")
        try:
            r = CB.pregame({"ya": "WAS", "you": "wizards", "names": ["A B"]}, "mistral:mistral", "mistral", "home", model="mistral-large-latest",
                           seat={"provider": "mistral", "model": "mistral-large-latest"})
        finally:
            CB.call_model, CB.render = saved
        self.assertTrue(r["ok"]); self.assertEqual(r["fallback"]["from"], "mistral:mistral"); self.assertEqual(r["fallback"]["to"], "xai:grok")
        self.assertEqual(seen, ["mistral", "mistral", "xai"])
        self.assertIn("-> fallback xai:grok", CB.LOG.read_text(encoding="utf-8"))

    def test_timeout_failed_call_falls_back_to_grok(self):
        seen = []
        def fake(provider, system, user, model=None, temperature=0.2, timeout=None, seat=None):
            seen.append((provider, system.startswith(CB.GORK_PREFIX)))
            if provider == "bedrock":
                raise RuntimeError("ThrottlingException: Too many tokens per day")
            return json.dumps({"levers": [{"do": "lock_in"}], "timeouts": [], "why": "fb"}), "grok-4.7"
        st = {"team": "home", "quarter": 2, "clock": "5:00", "score": {"you": 40, "opp": 44}, "margin": -4, "possessions": 90, "trigger": "t",
              "opp_run_since_last_timeout": 8, "timeouts_remaining": {"you": 5, "opp": 6}, "reserve_rule": "r", "team_fouls": {"you": 2, "opp": 3},
              "bonus": {"you_shoot_bonus": False, "opp_shoots_bonus": False}, "foul_trouble": [], "fouled_out": [], "foul_policy": "sit",
              "players": [], "opp_top": [], "plan": {"levers": [{"do": "ride_it_out"}], "timeouts": []}}
        saved = CB.call_model; CB.call_model = fake
        try:
            r = CB.timeout_revision(st, {"provider": "bedrock", "model": "amazon.nova-pro-v1:0", "persona": "bedrock"}, ["A B"])
            r2 = CB.timeout_revision(st, {"provider": "xai", "model": "grok-4.7", "persona": "gork"}, ["A B"])
        finally:
            CB.call_model = saved
        self.assertTrue(r["ok"]); self.assertEqual(r["call"]["provider"], "xai"); self.assertEqual(r["call"]["fallback"]["from"], "bedrock:amazon.nova-pro-v1:0")
        self.assertEqual(seen[:2], [("bedrock", False), ("xai", False)])
        self.assertTrue(r2["ok"]); self.assertEqual(seen[2], ("xai", True))

    def test_call_routes_registry_and_refuses_missing_key(self):
        with FakeEnv([]):
            with self.assertRaises(RuntimeError) as cm:
                CB.call_model("gemini", "s", "u", model="gemini-2.5-flash", timeout=5)
        self.assertIn("GEMINI_API_KEY", str(cm.exception))
        sent = {}
        def fake_post(url, key, model, system, user, temperature, timeout, json_mode=True, extra_headers=None):
            sent.update(url=url, key=key, model=model); return VALID
        saved = PV._openai_compat; PV._openai_compat = fake_post
        try:
            with FakeEnv(["GROQ_API_KEY"]):
                text, model = CB.call_model("groq", "s", "u", model="llama-3.1-8b-instant", timeout=5)
            with FakeEnv(["X"]):
                CB.call_model("custom", "s", "u", model="qwen", timeout=5, seat={"provider": "custom", "model": "qwen", "base_url": "https://box:8000/v1", "key_env": "none"})
        finally:
            PV._openai_compat = saved
        self.assertEqual(model, "llama-3.1-8b-instant")
        self.assertEqual(sent["url"], "https://box:8000/v1"); self.assertIsNone(sent["key"])


class ConsoleFix(unittest.TestCase):
    def test_bb_ask_restores_console_before_typed_prompt(self):
        import bb_menu as M, types
        calls = []
        fake = types.ModuleType("line_bookie"); fake.console_restore = lambda mode=None: calls.append(1)
        saved = sys.modules.get("line_bookie"); main = sys.modules["__main__"]
        had = hasattr(main, "console_restore")
        sys.modules["line_bookie"] = fake
        old_input = M.con.input if M.RICH else None
        try:
            if M.RICH:
                M.con.input = lambda *a, **k: "x"
            else:
                import builtins; bi = builtins.input; builtins.input = lambda *a: "x"
            if not had:
                self.assertEqual(M.ask("p"), "x"); self.assertEqual(calls, [1])
        finally:
            if M.RICH: M.con.input = old_input
            else: builtins.input = bi
            if saved is not None: sys.modules["line_bookie"] = saved
            else: sys.modules.pop("line_bookie", None)

    def test_ctrl_c_not_swallowed(self):
        import bb_menu as M
        def kb(*a, **k): raise KeyboardInterrupt
        if M.RICH:
            old = M.con.input; M.con.input = kb
            try:
                with self.assertRaises(KeyboardInterrupt): M.ask("p")
            finally: M.con.input = old


if __name__ == "__main__":
    unittest.main(verbosity=2)
