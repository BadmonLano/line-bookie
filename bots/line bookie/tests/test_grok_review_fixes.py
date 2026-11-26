# -*- coding: utf-8 -*-
"""No network, loop, sending, accounts, or market APIs. Grok review fixes: HOLD removed, fallback documented, coaches line, adoption rule, coverage table, lottery_lane."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import json, os, sys, tempfile, unittest
from pathlib import Path
from datetime import datetime, timezone
from unittest import mock

R = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(R))
import line_bookie as LB

MACHINE = Path(__file__).resolve().parents[3] / "skills" / "betting-machine" / "SKILL.md"
DNA = Path(__file__).resolve().parents[3] / "skills" / "betting-dna" / "SKILL.md"
HOLD_PHRASES = (
    "until the owner lifts the hold",
    "chair auto-execute wiring is not built yet",
    "proposed and placed only after the owner confirms",
    "chair auto-execute on HOLD",
    "Execution remains disabled during this offline fix",
)


class SkillText(unittest.TestCase):
    def test_skills_exist(self):
        self.assertTrue(MACHINE.is_file())
        self.assertTrue(DNA.is_file())

    def test_hold_removed_and_step10_rewritten(self):
        for path in (MACHINE, DNA):
            text = path.read_text(encoding="utf-8")
            for phrase in HOLD_PHRASES:
                self.assertNotIn(phrase, text, msg=f"{path.name} still has {phrase!r}")
            # public build: suggest, then wait for the user's yes on every ticket
            self.assertIn("PUBLIC BUILD RULE (wins over every line below)", text)
            self.assertIn("file through order_intake when the gateway's `execution_readiness` allows.", text)
            self.assertIn("CURRENT EXECUTION STATE", text)
            self.assertIn("python line_bookie.py confirm", text)
            self.assertNotIn("Agent execution ON by default", text)
            self.assertNotIn("Execute when agent execution is ON (default)", text)

    def test_fallback_documented_not_no_fallback_model(self):
        for path in (MACHINE, DNA):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("no fallback model", text)
            self.assertIn("falls back to Grok once", text)
            self.assertIn("A Grok failure keeps the current plan and is logged as `coach_failure`", text)
            self.assertIn("treat that side as Grok-coached", text)

    def test_coaches_line_is_first_read(self):
        for path in (MACHINE, DNA):
            text = path.read_text(encoding="utf-8")
            self.assertIn("coaches: AWAY=<team> <provider> (<model>), HOME=<team> <provider> (<model>); fallbacks:", text)
            self.assertIn("readiness_card first", text)

    def test_adoption_rule_numbered(self):
        for path in (MACHINE, DNA):
            text = path.read_text(encoding="utf-8")
            self.assertIn("Coached-game usage and adoption", text)
            self.assertIn("timeout_coach_failures` >= 2", text)
            self.assertIn("more than 25%", text)
            self.assertIn("0.7 raw / 0.3 market", text)
            self.assertIn("ADOPT_RAW_WEIGHT", text)

    def test_coverage_table(self):
        for path in (MACHINE, DNA):
            text = path.read_text(encoding="utf-8")
            self.assertIn("HARD BLOCKS", text)
            self.assertIn("STEP-DOWN", text)
            self.assertIn("insufficient cash", text)
            self.assertIn("never invent a market", text)
            self.assertIn("Weather keeps its own minimum-edge rule", text)

    def test_lottery_lane_documented(self):
        for path in (MACHINE, DNA):
            text = path.read_text(encoding="utf-8")
            self.assertIn("lottery_lane", text)
            self.assertIn("bot_tiny", text)
            self.assertIn("10-15", text)   # public lottery default


class LotteryLane(unittest.TestCase):
    def test_default_is_off_in_public_build(self):
        self.assertEqual(LB.lottery_lane_value({}), "off")
        self.assertEqual(LB.lottery_lane_value({"lottery_lane": {"value": "bot_tiny"}}), "bot_tiny")
        self.assertEqual(LB.LOTTERY_LANE_DEFAULT, "off")

    def test_valid_and_invalid_values(self):
        self.assertEqual(LB.lottery_lane_value({"lottery_lane": "off"}), "off")
        self.assertEqual(LB.lottery_lane_value({"lottery_lane": {"value": "separate"}}), "separate")
        self.assertEqual(LB.lottery_lane_value({"lottery_lane": "mystery"}), "off")

    def test_tunables_file_has_bot_tiny(self):
        tun = json.loads((R / "config" / "bookie_tunables.json").read_text(encoding="utf-8"))
        self.assertEqual(tun["lottery_lane"]["value"], "off")   # public default
        self.assertEqual(tun["lottery_lane"]["choices"], ["off", "bot_tiny", "separate"])

    def test_tunable_defaults_include_lane(self):
        self.assertEqual(LB.TUNABLE_DEFAULTS["lottery_lane"]["value"], "off")   # public default

    def test_risk_context_source_includes_lottery_lane(self):
        src = (R / "line_bookie.py").read_text(encoding="utf-8")
        self.assertIn("'lottery_lane': lottery_lane_value()", src)
        self.assertIn("c['lottery_lane'] = lottery_lane_value(", src)


class CoachesLineAndReadiness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="lb-review-")
        self.root = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"LB_ROOT": str(self.root), "LB_ORDERS_LOCK": "1"})
        self.env.start()
        self.now = datetime(2026, 11, 10, 5, tzinfo=timezone.utc)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def packet(self):
        return {
            "game_key": "nba:fixture",
            "sector": "nba",
            "away_abbr": "DET",
            "home_abbr": "WAS",
            "coach_mode": "on",
            "coach_status": {"status": "ok"},
            "made_at": self.now.isoformat(),
            "bet_probability_layer": "raw_mc",
            "readiness_sources": [
                {"kind": k, "side": s, "source": "fixture ESPN", "as_of": self.now.isoformat()}
                for k in ("team_data", "injury", "lineup") for s in ("home", "away")
            ],
            "lines": [],
            "coached_game": {
                "ok": True,
                "home_score": 110,
                "away_score": 108,
                "coach_identity": {
                    "away": {"team": "DET", "label": "Gork", "provider": "xai", "model": "grok-4.7", "persona": "gork"},
                    "home": {"team": "WAS", "label": "Grok", "provider": "xai", "model": "grok-4.7", "persona": "grok"},
                },
                "timeout_coach_failures": [],
                "coach_failures": {},
            },
        }

    def test_header_line_clean_matchup(self):
        line = LB.coaches_header_line(self.packet())
        self.assertEqual(
            line,
            "coaches: AWAY=DET Gork (grok-4.7), HOME=WAS Grok (grok-4.7); fallbacks: none; coach_failures: 0",
        )

    def test_header_records_pregame_fallback_as_grok(self):
        p = self.packet()
        p["coached_game"]["coach_identity"]["home"]["fallback"] = {"from": "anthropic:claude", "to": "xai:grok"}
        p["coached_game"]["coach_identity"]["home"]["model"] = "grok-4.7"
        line = LB.coaches_header_line(p)
        self.assertIn("HOME=WAS Grok (grok-4.7)", line)
        self.assertIn("fallbacks: HOME pregame x1", line)
        self.assertIn("coach_failures: 0", line)

    def test_header_counts_timeout_failures_and_fallbacks(self):
        p = self.packet()
        p["coached_game"]["timeout_coach_failures"] = [{"side": "away"}, {"side": "home"}]
        p["coached_game"]["timeout_calls"] = [
            {"side": "away", "fallback": {"from": "openai:gpt", "to": "xai:grok"}},
        ]
        line = LB.coaches_header_line(p)
        self.assertIn("fallbacks: AWAY timeout x1", line)
        self.assertIn("coach_failures: 2", line)

    def test_readiness_card_surfaces_line_and_lottery(self):
        c = LB.readiness_card(self.packet(), self.now)
        self.assertTrue(c["coaches_line"].startswith("coaches: AWAY=DET Gork"))
        self.assertEqual(c["lottery_lane"], "off")  # public default
        self.assertEqual(c["coached_box_status"], "RELIABLE")
        text = LB.readiness_text(c)
        self.assertTrue(text.startswith(c["coaches_line"]))
        self.assertIn("lottery_lane=off", text)
        tg = LB.readiness_telegram_text(c)
        self.assertTrue(tg.startswith(c["coaches_line"]))

    def test_string_coach_seats_do_not_crash(self):
        p = {"sector": "soccer", "game_key": "soccer:fixture", "coached_match": {"coaches": {"home": "Grok", "away": "Gork"}, "ok": True, "final": {"home": 2, "away": 1}}}
        line = LB.coaches_header_line(p)
        self.assertTrue(line.startswith("coaches:"))
        self.assertEqual(LB.coached_box_reliability(p)["status"], "RELIABLE")

    def test_weather_and_disabled_labels(self):
        weather = {"sector": "weather", "game_key": "weather:x", "bet_probability_layer": "weather_model_mc"}
        self.assertIn("not_applicable_weather", LB.coaches_header_line(weather))
        p = self.packet()
        p["coach_mode"] = "off"
        self.assertIn("coaches: disabled", LB.coaches_header_line(p))


class CoachedUsageAndAdoption(unittest.TestCase):
    def test_weights(self):
        self.assertEqual(LB.ADOPT_RAW_WEIGHT, 0.7)
        self.assertEqual(LB.ADOPT_MARKET_WEIGHT, 0.3)
        self.assertEqual(LB.ADOPT_MINUTES_DEVIATION, 0.25)

    def test_market_pull_default_blend(self):
        out = LB.market_pull(0.8, 0.5)
        self.assertAlmostEqual(out["adopted_p"], 0.7 * 0.8 + 0.3 * 0.5)
        self.assertIsNone(out["sim_bias"])

    def test_unreliable_conditions(self):
        base = {"coached_game": {"ok": True, "timeout_coach_failures": [], "hard_fail": False, "coach_identity": {}}}
        self.assertEqual(LB.coached_box_reliability(base)["status"], "RELIABLE")
        a = {"coached_game": {"timeout_coach_failures": [{}, {}], "hard_fail": False}}
        self.assertEqual(LB.coached_box_reliability(a)["status"], "UNRELIABLE")
        self.assertIn("timeout_coach_failures>=2", LB.coached_box_reliability(a)["reasons"])
        b = {"coached_game": {"hard_fail": True, "timeout_coach_failures": []}}
        self.assertEqual(LB.coached_box_reliability(b)["status"], "UNRELIABLE")
        c = {
            "coached_game": {
                "timeout_coach_failures": [],
                "coach_identity": {
                    "away": {"fallback": {"to": "xai:grok"}},
                    "home": {"fallback": {"to": "xai:grok"}},
                },
            }
        }
        self.assertEqual(LB.coached_box_reliability(c)["status"], "UNRELIABLE")
        self.assertIn("fallbacks_on_both_sides", LB.coached_box_reliability(c)["reasons"])

    def test_minutes_deviation_haircut_and_drop_flag(self):
        # raw 0.80, market 0.50 -> blend 0.71; 30 min vs 20 min is 50% > 25%
        out = LB.adopt_player_leg(0.80, 0.50, coached_minutes=30, raw_mean_minutes=20, explained=False)
        blended = 0.7 * 0.80 + 0.3 * 0.50
        expected = blended - 0.5 * (blended - 0.50)
        self.assertAlmostEqual(out["adopted_p"], expected)
        self.assertTrue(out["drop_from_regular"])
        self.assertEqual(out["minutes_check"], "deviation_over_25pct")

    def test_explained_or_small_deviation_skips_haircut(self):
        keep = 0.7 * 0.80 + 0.3 * 0.50
        a = LB.adopt_player_leg(0.80, 0.50, coached_minutes=30, raw_mean_minutes=20, explained=True)
        self.assertAlmostEqual(a["adopted_p"], keep)
        self.assertFalse(a["drop_from_regular"])
        b = LB.adopt_player_leg(0.80, 0.50, coached_minutes=22, raw_mean_minutes=20)
        self.assertAlmostEqual(b["adopted_p"], keep)
        self.assertFalse(b["drop_from_regular"])

    def test_unreliable_skips_minutes_check(self):
        keep = 0.7 * 0.80 + 0.3 * 0.50
        out = LB.adopt_player_leg(0.80, 0.50, coached_minutes=30, raw_mean_minutes=20, unreliable=True)
        self.assertAlmostEqual(out["adopted_p"], keep)
        self.assertEqual(out["minutes_check"], "skipped_unreliable")
        self.assertEqual(out["used_minutes"], "raw_mc")
        self.assertFalse(out["drop_from_regular"])

    def test_foul_and_blowout_explanations(self):
        foul = {"coached_game": {"fouled_out": ["Jalen Duren"], "home_score": 100, "away_score": 101}}
        self.assertTrue(LB.minutes_deviation_explained(foul, "Jalen Duren"))
        self.assertFalse(LB.minutes_deviation_explained(foul, "Cade Cunningham"))
        blow = {"coached_game": {"home_score": 128, "away_score": 100, "fouled_out": []}}
        self.assertTrue(LB.minutes_deviation_explained(blow, "Anyone"))


if __name__ == "__main__":
    unittest.main()
