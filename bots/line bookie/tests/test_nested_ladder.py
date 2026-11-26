"""Nested-ladder guard: a combo cannot contain two legs on the same player and stat.
No network, no orders, no keys. Run: python tests\\test_nested_ladder.py
"""
import os, sys, tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp())
os.environ["LB_ROOT"] = str(TMP)

import line_bookie as LB  # noqa: E402

G10 = "KXNBAPTS-26NOV12CHAPHX-PHXJGREEN4-10"
G15 = "KXNBAPTS-26NOV12CHAPHX-PHXJGREEN4-15"
BROOKS10 = "KXNBAPTS-26NOV12CHAPHX-PHXDBROOKS3-10"
WHITE15 = "KXNBAPTS-26NOV12CHAPHX-CHACWHITE3-15"
BOOKER2 = "KXNBAREB-26NOV12CHAPHX-PHXDBOOKER15-2"
GREEN_REB = "KXNBAREB-26NOV12CHAPHX-PHXJGREEN4-2"
GAME = "KXNBAGAME-26NOV12CHAPHX-PHX"

FOUR = [
    {"ticker": G10, "side": "yes"},
    {"ticker": BROOKS10, "side": "yes"},
    {"ticker": WHITE15, "side": "yes"},
    {"ticker": BOOKER2, "side": "yes"},
]
FIVE = FOUR[:3] + [{"ticker": G15, "side": "yes"}, FOUR[3]]


def test_player_stat_key_groups_a_points_ladder():
    assert LB.player_stat_key(G10) == LB.player_stat_key(G15)
    assert LB.player_stat_key(G10) == ("KXNBAPTS", "PHXJGREEN")
    assert LB.player_stat_key(G10) != LB.player_stat_key(BROOKS10)
    assert LB.player_stat_key(G10) != LB.player_stat_key(GREEN_REB)
    assert LB.player_stat_key(BOOKER2) == ("KXNBAREB", "PHXDBOOKER")
    assert LB.player_stat_key(GAME) is None
    assert LB.player_stat_key("short") is None


def test_nested_ladder_conflict_catches_same_player_stat():
    msg = LB.nested_ladder_conflict(FIVE)
    assert msg and "nested ladder" in msg and G15 in msg and G10 in msg
    assert LB.nested_ladder_conflict(FOUR) is None
    assert LB.nested_ladder_conflict([{"ticker": G10}, {"ticker": GREEN_REB}]) is None


def test_validate_combo_rejects_nested_ladder_without_network():
    def boom(*a, **k):
        raise AssertionError("validate_combo should reject a nested ladder before any Kalshi call")

    with patch.object(LB, "_market", boom), patch.object(LB.combos, "sports_collection", boom):
        try:
            LB.validate_combo(FIVE)
        except LB.Reject as e:
            assert "nested ladder" in str(e)
            assert "same player and stat" in str(e)
        else:
            raise AssertionError("expected Reject")


def test_regular_and_lottery_pick_keep_one_rung_per_player_stat():
    legs = [
        {"ticker": G15, "edge_c": 20},
        {"ticker": G10, "edge_c": 18},
        {"ticker": BROOKS10, "edge_c": 12},
        {"ticker": WHITE15, "edge_c": 10},
        {"ticker": BOOKER2, "edge_c": 8},
    ]
    with patch.object(LB, "open_legs", return_value=legs), patch.object(LB, "regular_range", return_value=(2, 6)):
        got = LB.regular_pick()
    assert G15 in got and G10 not in got
    assert set(got) == {G15, BROOKS10, WHITE15, BOOKER2}

    with patch.object(LB, "open_legs", return_value=legs * 3), patch.object(LB, "lottery_range", return_value=(4, 10)):
        lot = LB.lottery_pick()
    assert G15 in lot and G10 not in lot
    assert lot.count(G15) == 1


def test_review_skips_nested_ladder_combo_plans():
    packet = {
        "game_key": "nba:401909979",
        "kalshi": {},
    }
    rows = [
        {"ticker": G10, "label": "Jalen Green 10+", "sim_p": 0.7, "status": "active", "kalshi_ask": 40, "kalshi_bid": 38, "strike": 10},
        {"ticker": G15, "label": "Jalen Green 15+", "sim_p": 0.55, "status": "active", "kalshi_ask": 50, "kalshi_bid": 48, "strike": 15},
        {"ticker": BROOKS10, "label": "Dillon Brooks 10+", "sim_p": 0.65, "status": "active", "kalshi_ask": 45, "kalshi_bid": 43, "strike": 10},
        {"ticker": BOOKER2, "label": "Devin Booker 2+", "sim_p": 0.8, "status": "active", "kalshi_ask": 30, "kalshi_bid": 28, "strike": 2},
    ]
    with patch.object(LB, "market_rows", return_value=rows):
        out = LB.review(packet)
    pairs = {tuple(sorted(l["ticker"] for l in plan["legs"])) for plan in out["combo_reviews"]}
    assert (G10, G15) not in pairs
    assert (BROOKS10, G10) in pairs or (G10, BROOKS10) in pairs
    assert (BOOKER2, G10) in pairs or (G10, BOOKER2) in pairs


if __name__ == "__main__":
    n = 0
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f(); print("ok", k); n += 1
    print(f"ALL {n} PASSED")

import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)