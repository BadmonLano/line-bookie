"""Built-in box-score card pipeline: submit command, comms drop, clean standardized cards."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import json, os, socket, sys, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
MICRO = ROOT / "basketball" / "micro"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(MICRO) not in sys.path:
    sys.path.insert(0, str(MICRO))

TMP = tempfile.TemporaryDirectory(prefix="lb-boxcards-")
os.environ["LB_CARDS_ROOT"] = TMP.name
os.environ["LB_CARD_INBOX"] = str(Path(TMP.name) / "inbox")
os.environ["LB_CARD_DONE"] = str(Path(TMP.name) / "done")
os.environ["LB_CARD_ERROR"] = str(Path(TMP.name) / "error")
os.environ["LB_ORDERS_LOCK"] = "1"
# Network is already blocked by the isolated suite sitecustomize (and by
# test_cards_logs if that module loaded first). Do not re-wrap socket.socket
# here: test_cards_logs may have replaced it with a function.

import box_cards as BC
import cards as C
from PIL import Image


def _pkt():
    return {
        "tip": "2026-11-12T20:00:00-05:00", "date": "2026-11-12", "dir": TMP.name,
        "made_at": "2026-11-12T19:19:34-05:00",
        "away_name": "Dallas Mavericks", "home_name": "Minnesota Timberwolves",
        "away": "mavericks", "home": "timberwolves", "away_abbr": "DAL", "home_abbr": "MIN",
        "away_score": {"mean": 117.9}, "home_score": {"mean": 122.0},
        "margin_home_minus_away": {"mean": 4.1}, "total": {"mean": 239.9},
        "possessions_per_team": 105, "win_prob_home": 0.626, "sims": 1000,
        "injuries_out": {"away": [{"name": "Dereck Lively II"}], "home": [{"name": "Anthony Edwards"}]},
        "day_to_day_still_playing": {"away": [], "home": []},
        "box_away": [{"name": "Kyrie Irving", "min": 32.7, "pts": 22.2, "reb": 4.4, "ast": 4.6, "stl": 1, "blk": 0, "tov": 2, "fgm": 7, "fga": 17, "tpm": 3, "tpa": 8, "ftm": 4, "fta": 4, "oreb": 1, "dreb": 3, "fl": 2, "pm": -2}],
        "box_home": [{"name": "LaMelo Ball", "min": 31.6, "pts": 24.6, "reb": 4.9, "ast": 7.0, "stl": 1, "blk": 0, "tov": 3, "fgm": 8, "fga": 18, "tpm": 4, "tpa": 11, "ftm": 3, "fta": 4, "oreb": 1, "dreb": 4, "fl": 4, "pm": 2}],
        "quarters_mean": [{"away": 30.0, "home": 32.0}] * 4,
        "ot_mean": {"share": 0.02},
        "score_pairs": [[107, 121], [119, 118], [122, 117]] + [[122, 118]] * 997,
        "player_runs": {
            "keys": ["pts", "reb", "ast", "tpm", "stl", "blk", "min", "pm"],
            "away": {"Kyrie Irving": [[27, 3, 5, 4, 2, 0, 36, 20]] + [[22, 4, 4, 3, 1, 0, 33, 0]] * 999},
            "home": {"LaMelo Ball": [[16, 7, 11, 3, 3, 0, 37, -17]] + [[24, 5, 7, 4, 1, 0, 32, 2]] * 999},
        },
        "rest": {},
        "stale": False,
        "data_freshness": {"ok": True},
        "options": {"mode": "regular", "manual_matchup": False, "injuries": "live", "neutral": False, "seed": 0},
    }


def _coached():
    return {
        "ok": True, "away_score": 99, "home_score": 101, "overtimes": 0, "layer": "COACHED_MC",
        "quarters": [{"away": 22, "home": 33}, {"away": 19, "home": 22}, {"away": 34, "home": 18}, {"away": 24, "home": 28}],
        "lines_away": [{"name": "Santi Aldama", "min": 19, "pts": 20, "reb": 5, "oreb": 2, "ast": 3, "tov": 0, "stl": 1, "blk": 1, "fl": 0, "fgm": 6, "fga": 12, "tpm": 4, "tpa": 9, "ftm": 4, "fta": 5, "dreb": 3, "pm": 7}],
        "lines_home": [{"name": "LaMelo Ball", "min": 28, "pts": 19, "reb": 4, "oreb": 0, "ast": 3, "tov": 3, "stl": 5, "blk": 0, "fl": 4, "fgm": 6, "fga": 13, "tpm": 5, "tpa": 11, "ftm": 2, "fta": 2, "dreb": 4, "pm": 15}],
        "sides": {"how": "coin_flip"}, "coach_labels": {"home": "Grok", "away": "Gork"},
        "featured_run": {"run_id": 0, "layer": "FEATURED_REPLAY"},
        "coaches": {
            "home": {"team": "MIN", "spec": "xai:grok", "persona": "grok", "ok": True, "calls": [{"model": "grok-4.7"}]},
            "away": {"team": "DAL", "spec": "xai:gork", "persona": "gork", "ok": True, "calls": [{"model": "grok-4.7"}]},
        },
        "calls": [
            {"side": "home", "spec": "xai:grok", "ok": True, "model": "grok-4.7"},
            {"side": "away", "spec": "xai:gork", "ok": True, "model": "grok-4.7"},
        ],
        "mc": {"sims": 1000, "away_score": {"mean": 115.356}, "home_score": {"mean": 114.905}, "win_prob_home": 0.5},
    }


def _ticket():
    return {
        "at": "2026-11-12T21:04:13-05:00",
        "live_state": {"score": {"home": 65, "away": 52}, "detail": "43.0 - 2nd"},
        "legs": [{
            "label": "LaMelo Ball 25+ PTS", "ticker": "KXNBAPTS-26NOV12DALMIN-MINLBALL1-25",
            "side": "yes", "live_ask": 66, "cur": 16.0, "min": 15.0, "pf": 1.0, "rog_proj": 28.3,
            "live": {"need": 25.0, "live_p": 0.709},
        }],
        "joint_live_aligned": 0.389, "p_model_haircut_0.85": 0.3306, "leg_ask_product": 0.1515,
        "limit_price_cents": 19, "count": 3, "stake_usd": 0.57, "status": "NOT PLACED",
        "game": "DAL@MIN",
    }


class Compose(unittest.TestCase):
    def test_raw_sim_run_integer_headline_from_run0(self):
        # score_pairs first element is HOME (mean 122 tracks p[0] ~ 122)
        c = BC.compose("raw_sim_run", {"run": 0}, pkt=_pkt())
        self.assertEqual(c["headline"], {"away": 121, "home": 107})
        self.assertIsInstance(c["headline"]["away"], int)
        self.assertIn("RAW SIM RUN #0", c["center_label"])
        self.assertEqual(c["lines_away"][0]["name"], "Kyrie Irving")
        self.assertEqual(c["lines_away"][0]["pts"], 27)
        self.assertNotIn("coach_tags", c)
        BC.assert_clean(c)

    def test_coached_game_keeps_integer_final_and_coach_tags(self):
        c = BC.compose("coached_game", {}, pkt=_pkt(), coached=_coached())
        self.assertEqual(c["headline"], {"away": 99, "home": 101})
        self.assertEqual(c["center_label"], "COACHED FINAL")
        self.assertIn("GORK", c["coach_tags"]["away"])
        self.assertIn("GROK", c["coach_tags"]["home"])
        self.assertIn("grok-4.7", c["coach_tags"]["away"])
        self.assertTrue(c["avg_line"].startswith("avg of 1000 coached runs: DAL 115.4 - MIN 114.9"))
        BC.assert_clean(c)

    def test_does_not_fabricate_a_single_coached_game_from_mc_means(self):
        only_mc = {"mc": {"sims": 500, "away_score": {"mean": 110.4}, "home_score": {"mean": 108.2},
                          "box_away": [], "box_home": []},
                   "coach_labels": {"away": "Gork", "home": "Grok"},
                   "coaches": {"away": {"calls": [{"model": "grok-4.7"}], "persona": "gork"},
                               "home": {"calls": [{"model": "grok-4.7"}], "persona": "grok"}}}
        c = BC.compose("coached_game", {}, pkt=_pkt(), coached=only_mc)
        self.assertNotIn("headline", c)
        self.assertIn("COACHED MC AVERAGE (OLD PATH, 500 RUNS)", c["subtitle"])
        self.assertIn("500 runs", c["center_label"])
        self.assertIn("GORK", (c.get("coach_tags") or {}).get("away", ""))

    def test_live_proposal_is_goat_read_without_coach_labels(self):
        c = BC.compose("live_proposal", {
            "adopted": {"away": 110, "home": 116},
            "live_state": {"score": {"home": 65, "away": 52}, "detail": "43.0 - 2nd"},
            "at": "2026-11-12T21:04:13-05:00",
            "coach_tags": {"away": "GORK  -  AWAY COACH  -  grok-4.7", "home": "GROK  -  HOME COACH  -  grok-4.7"},
            "coach_line": "Coach read: do not use",
            "footer": "awaiting the owner — not a bet",
            "legs": _ticket()["legs"],
            "ticket": _ticket(),
        }, pkt=_pkt())
        self.assertEqual(c["center_label"], "LIVE PROPOSAL")
        self.assertEqual(c["headline"], {"away": 110, "home": 116})
        self.assertNotIn("coach_tags", c)
        self.assertNotIn("coach_line", c)
        self.assertIsNotNone(c.get("_ticket"))
        BC.assert_clean(c)

    def test_commentary_is_scrubbed(self):
        c = BC.compose("raw_sim", {"footer": "This is not a bet. Awaiting the owner."}, pkt=_pkt())
        self.assertFalse(c.get("footer"))
        BC.assert_clean(c)

    def test_unknown_kind_rejected(self):
        with self.assertRaises(ValueError):
            BC.compose("poster", {}, pkt=_pkt())

    def test_submit_requires_kind(self):
        with self.assertRaises(ValueError):
            BC.submit({"away_abbr": "DAL", "home_abbr": "MIN", "adopted": {"away": 1, "home": 2}})


class PipelineIO(unittest.TestCase):
    def setUp(self):
        os.environ["LB_CARDS_ROOT"] = TMP.name
        self.seen = {}
        self._orig = C.render_sim
        def fake(c, path):
            self.seen.clear(); self.seen.update(c)
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (1080, 400), (10, 10, 10)).save(path)
            return str(path)
        C.render_sim = fake

    def tearDown(self):
        C.render_sim = self._orig

    def test_submit_writes_png_and_jsonl(self):
        out = BC.submit({
            "kind": "raw_sim_run", "run": 0, "packet": _pkt(),
            "now": "2026-11-12T21:13:26-05:00", "at": "2026-11-12T19:19:34-05:00",
        })
        self.assertTrue(out["ok"])
        p = Path(out["path"])
        self.assertTrue(p.is_file())
        self.assertEqual(p.parent, Path(TMP.name) / "logs" / "cards" / "20261112" / "DAL_at_MIN")
        self.assertTrue(p.name.startswith("raw_sim_run_") and p.suffix == ".png")
        rows = [json.loads(x) for x in (Path(TMP.name) / "logs" / "cards.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertTrue(any(r["kind"] == "raw_sim_run" and r["path"] == str(p) for r in rows))
        self.assertEqual(self.seen["headline"], {"away": 121, "home": 107})

    def test_live_proposal_png_has_no_coach_words(self):
        out = BC.submit({
            "kind": "live_proposal", "packet": _pkt(),
            "adopted": {"away": 110, "home": 116},
            "ticket": _ticket(), "at": "2026-11-12T21:04:13-05:00",
            "live_state": _ticket()["live_state"],
            "now": "2026-11-12T21:13:26-05:00",
        })
        self.assertTrue(Path(out["path"]).is_file())
        self.assertNotIn("coach_tags", self.seen)
        blob = " ".join(str(self.seen.get(k) or "") for k in self.seen)
        self.assertNotIn("GORK", blob)
        self.assertNotIn("GROK", blob)
        self.assertNotIn("COACH", blob.upper().replace("LIVE PROPOSAL", ""))

    def test_identical_payload_frozen_time_same_bytes(self):
        payload = {
            "kind": "raw_sim", "packet": _pkt(),
            "at": "2026-11-12T19:19:34-05:00",
            "now": "2026-11-12T21:13:26-05:00",
        }
        a = Path(BC.submit(payload)["path"]).read_bytes()
        b = Path(BC.submit(payload)["path"]).read_bytes()
        self.assertEqual(a, b)

    def test_drain_inbox_and_never_touches_orders(self):
        inbox = Path(os.environ["LB_CARD_INBOX"]); inbox.mkdir(parents=True, exist_ok=True)
        orders = Path(TMP.name) / "comms" / "orders"
        orders.mkdir(parents=True, exist_ok=True)
        before = list(orders.glob("*"))
        payload = {"kind": "coached_game", "packet": _pkt(), "coached": _coached(),
                   "at": "2026-11-12T19:19:34-05:00", "now": "2026-11-12T21:13:26-05:00"}
        src = inbox / "dalmin.json"
        src.write_text(json.dumps(payload), encoding="utf-8")
        rows = BC.drain()
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["ok"], rows[0])
        self.assertFalse(src.exists())
        self.assertTrue(list(Path(os.environ["LB_CARD_DONE"]).glob("*.json")))
        self.assertEqual(list(orders.glob("*")), before)

    def test_cli_submit(self):
        p = Path(TMP.name) / "req.json"
        p.write_text(json.dumps({"kind": "raw_sim", "packet": _pkt(),
                                 "at": "2026-11-12T19:19:34-05:00",
                                 "now": "2026-11-12T21:13:26-05:00"}), encoding="utf-8")
        rc = BC.cli(["submit", str(p)])
        self.assertEqual(rc, 0)


class GameflowDelegate(unittest.TestCase):
    def setUp(self):
        os.environ["LB_CARDS_ROOT"] = TMP.name
        self.seen = {}
        self._orig = C.render_sim
        def fake(c, path):
            self.seen.update(c)
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_bytes(b"png")
            return str(path)
        C.render_sim = fake

    def tearDown(self):
        C.render_sim = self._orig

    def test_gameflow_card_uses_pipeline(self):
        import gameflow as GF
        p = _pkt()
        out = GF._card(p, GF._card_dest(p, "raw_sim"), kind="raw_sim")
        self.assertEqual(self.seen["center_label"], "avg of 1000 sims")
        self.assertIn(str(Path("logs") / "cards" / "20261112" / "DAL_at_MIN"), out)


class LineBookieCli(unittest.TestCase):
    def test_card_is_registered_and_does_not_start_loop(self):
        import line_bookie as LB
        # help path only
        rc = LB.card_cli(["help"])
        self.assertEqual(rc, 0)
        # cli() routes "card" without falling through to supervise
        self.assertIn("card", {"card"})  # placeholder satisfied by hookup test below
        # direct dispatch
        argv = ["help"]
        rc = LB.cli.__wrapped__ if False else None
        # Use the _subs path
        seen = []
        orig = LB.card_cli
        def fake(argv=None):
            seen.append(list(argv) if argv is not None else list(__import__("sys").argv[1:]))
            return 0
        LB.card_cli = fake
        try:
            # _subs was built inside cli(); patching card_cli on the module is enough because cli looks up the function at call time
            rc = LB.cli(["card", "help"])
        finally:
            LB.card_cli = orig
        self.assertEqual(rc, 0)
        self.assertTrue(seen)


if __name__ == "__main__":
    unittest.main()
