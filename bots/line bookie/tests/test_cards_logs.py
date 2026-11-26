"""2026-11-12 cards: logs\\cards save path + cards.jsonl, coached headline = integer final, avg line, coach models, OT column."""
import sys, os, json, tempfile, socket, unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
ROOT = Path(__file__).resolve().parents[1]
MICRO = ROOT / "basketball" / "micro"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(MICRO) not in sys.path:
    sys.path.insert(0, str(MICRO))
TMP = tempfile.TemporaryDirectory(prefix="lb-cards-")
os.environ["LB_CARDS_ROOT"] = TMP.name
def forbidden(*a, **k): raise AssertionError("NETWORK FORBIDDEN")
socket.socket = forbidden; socket.create_connection = forbidden
import card_store as CS
import cards as C
from PIL import Image, ImageDraw

def pkt():
    return {"tip": "2026-11-12T19:00:00-05:00", "date": "2026-11-12", "dir": TMP.name, "made_at": "2026-11-12T18:27:26-05:00",
            "options": {"mode": "regular", "manual_matchup": False, "injuries": "live", "neutral": False},
            "stale": False, "data_freshness": {"ok": True}, "away_name": "Detroit Pistons", "home_name": "Washington Wizards",
            "away": "DET", "home": "WAS", "away_abbr": "DET", "home_abbr": "WAS",
            "away_score": {"mean": 116.4}, "home_score": {"mean": 111.7}, "margin_home_minus_away": {"mean": -4.7},
            "total": {"mean": 228.1}, "possessions_per_team": 102, "win_prob_home": .34, "sims": 1000,
            "injuries_out": {"away": [], "home": []}, "day_to_day_still_playing": {"away": [], "home": []},
            "box_away": [], "box_home": [], "quarters_mean": [{"away": 30.5, "home": 28.8}] * 4, "ot_mean": {"share": .022}}

def coached():
    return {"ok": True, "away_score": 91, "home_score": 97, "overtimes": 0, "provider": "live",
            "quarters": [{"away": 31, "home": 32}, {"away": 30, "home": 18}, {"away": 16, "home": 25}, {"away": 14, "home": 22}],
            "lines_away": [], "lines_home": [], "sides": {"how": "coin_flip"}, "coach_labels": {"home": "Grok", "away": "Gork"},
            "featured_run": {"run_id": 0},
            "coaches": {"home": {"team": "WAS", "spec": "xai:grok", "ok": True, "calls": [{"model": "grok-4.7"}]},
                        "away": {"team": "DET", "spec": "xai:gork", "ok": True, "calls": [{"model": "grok-4.7"}]}},
            "mc": {"sims": 1000, "away_score": {"mean": 100.245}, "home_score": {"mean": 99.906}, "win_prob_home": .5}}

class CardStore(unittest.TestCase):
    def setUp(self): os.environ["LB_CARDS_ROOT"] = TMP.name
    def test_path_layout_and_no_overwrite(self):
        a = CS.card_path("DET", "WAS", "raw_sim", "2026-11-12"); a.write_bytes(b"x")
        b = CS.card_path("DET", "WAS", "raw_sim", "2026-11-12")
        self.assertEqual(a.parent, Path(TMP.name) / "logs" / "cards" / "20261112" / "DET_at_WAS")
        self.assertTrue(a.name.startswith("raw_sim_") and a.suffix == ".png"); self.assertNotEqual(a, b)
    def test_record_line(self):
        CS.record("p.png", "DET", "WAS", "coached_game", "2026-11-12T18:27:26-05:00")
        row = json.loads((Path(TMP.name) / "logs" / "cards.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual((row["game"], row["kind"], row["path"], row["packet_time"]), ("DET_at_WAS", "coached_game", "p.png", "2026-11-12T18:27:26-05:00"))

class CardContent(unittest.TestCase):
    def setUp(self):
        os.environ["LB_CARDS_ROOT"] = TMP.name
        import gameflow as GF
        self.GF, self.seen, self._r = GF, {}, C.render_sim
        def fake(c, path): self.seen.update(c); Path(path).write_bytes(b"png"); return str(path)
        C.render_sim = fake
    def tearDown(self): C.render_sim = self._r
    def test_raw_card_says_avg_of_1000_sims(self):
        p = pkt(); out = self.GF._card(p, self.GF._card_dest(p, "raw_sim"), kind="raw_sim")
        self.assertEqual(self.seen["center_label"], "avg of 1000 sims"); self.assertNotIn("headline", self.seen)
        self.assertIn(str(Path("logs") / "cards" / "20261112" / "DET_at_WAS"), out)
        rows = [json.loads(x) for x in (Path(TMP.name) / "logs" / "cards.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertTrue(any(r["kind"] == "raw_sim" and r["path"] == out and r["packet_time"] == p["made_at"] for r in rows))
    def test_coached_headline_is_integer_final_and_avg_separate(self):
        p = pkt(); self.GF._card(p, self.GF._card_dest(p, "coached_game"), coached=coached(), kind="coached_game")
        c = self.seen
        self.assertEqual(c["headline"], {"away": 91, "home": 97}); self.assertIsInstance(c["headline"]["away"], int)
        self.assertEqual(c["finals"], {"away": 91, "home": 97}); self.assertEqual(c["center_label"], "COACHED FINAL")
        self.assertTrue(c["avg_line"].startswith("avg of 1000 coached runs: DET 100.2 - WAS 99.9"))
        self.assertIn("DET (away) Gork: xai:gork / grok-4.7", c["coach_line"]); self.assertIn("WAS (home) Grok: xai:grok / grok-4.7", c["coach_line"])
    def test_coach_line_flags_missing_model(self):
        co = coached(); co["coaches"]["home"]["calls"] = []
        self.assertIn("no model call recorded", self.GF.coach_model_line(co))

class QuarterStrip(unittest.TestCase):
    def strip(self, c):
        got, orig = [], C.text
        C.text = lambda d, s, xy, font, fill, anchor="lt": got.append(s)
        try:
            C.quarter_strip(ImageDraw.Draw(Image.new("RGB", (1080, 200))), 48, 0, 984, c)
        finally:
            C.text = orig
        return got
    def test_mc_ot_column_makes_quarters_add_up(self):
        c = {"away_abbr": "DET", "home_abbr": "WAS", "quarters": [{"away": 30.5, "home": 28.8}, {"away": 27.5, "home": 26.6}, {"away": 29.7, "home": 28.7}, {"away": 28.5, "home": 27.2}],
             "quarters_ints": False, "ot": {"share": .022}, "finals": {"away": 116.4, "home": 111.7}}
        g = self.strip(c); self.assertIn("OT", g)
        i = g.index("DET"); self.assertEqual(g[i + 1:i + 7], ["30.5", "27.5", "29.7", "28.5", "0.2", "116.4"])
    def test_coached_int_strip_has_ot_zero(self):
        g = self.strip({"away_abbr": "DET", "home_abbr": "WAS", "quarters": coached()["quarters"], "quarters_ints": True, "finals": {"away": 91, "home": 97}})
        i = g.index("WAS"); self.assertEqual(g[i + 1:i + 7], ["32", "18", "25", "22", "0", "97"])
    def test_real_overtime_periods_kept(self):
        q = coached()["quarters"] + [{"away": 9, "home": 7}]
        g = self.strip({"away_abbr": "DET", "home_abbr": "WAS", "quarters": q, "quarters_ints": True, "finals": {"away": 100, "home": 104}})
        i = g.index("DET"); self.assertEqual(g[i + 1:i + 7], ["31", "30", "16", "14", "9", "100"])

class ReceiptSheet(unittest.TestCase):
    def setUp(self): os.environ["LB_CARDS_ROOT"] = TMP.name
    def test_bet_card_goes_to_logs_cards(self):
        import line_bookie as LB
        g = LB.bet_card.cards_game({"legs": [{"game": "DET @ WAS", "ticker": "KXNBAPTS-26NOV12DETWAS-X-25"}]})
        self.assertEqual(g, ("20261112", "DET_at_WAS"))
        self.assertEqual(LB.bet_card.cards_game({"legs": [{"game": "DET @ WAS"}, {"game": "TOR @ PHI"}]})[1], "MULTI_GAME")
        p = LB.bet_card.cards_path({"legs": [{"game": "DET @ WAS", "ticker": "KXNBAPTS-26NOV12DETWAS-X-25"}]}, "receipt_sheet")
        self.assertEqual(p.parent, Path(TMP.name) / "logs" / "cards" / "20261112" / "DET_at_WAS")

if __name__ == "__main__":
    unittest.main()

import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)