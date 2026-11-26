"""Offline only: no app imports, no network, no real order directories."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import ast, math, unittest
from pathlib import Path
from datetime import datetime
from types import SimpleNamespace
ROOT=Path(__file__).resolve().parents[1]
def definitions(filename,names,env):
    tree=ast.parse((ROOT/filename).read_text(encoding="utf-8"))
    nodes=[n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.ClassDef)) and n.name in names]
    exec(compile(ast.Module(body=nodes,type_ignores=[]),filename,"exec"),env)
    return env
class Coverage(unittest.TestCase):
    def setUp(self):
        import line_bookie as LB
        self.review=LB.sports_coverage.review
    def line(self,tk="KXNBAPTS-GAME-PLAYER-10",p=.7,ask=50,**kw):
        return dict(ticker=tk,sim_p=p,kalshi_ask=ask,status="active",**kw)
    def test_real_alternates(self):
        rows=[self.line(strike=10),self.line("KXNBAPTS-GAME-PLAYER-15",p=.4,ask=30,strike=15)]
        got=self.review(dict(game_key="nba:1",lines=rows))
        self.assertEqual({x["strike"] for x in got["singles"]},{10,15})
        self.assertEqual(len(got["singles"]),2)
        self.assertEqual(got["combo_reviews"],[]) # same event alternate thresholds forbidden
    def test_soccer(self):
        got=self.review(dict(game_key="soccer:epl:1",lines=[self.line("KXEPLGAME-G-A")]))
        self.assertEqual(len(got["singles"]),1)
    def test_weather_unchanged(self):
        self.assertEqual(self.review(dict(game_key="weather:1"))["status"],"not_sports")
    def test_closed_out_unknown(self):
        rows=[dict(self.line(),status="closed"),self.line("KXNBAAST-G-A",injury_status="OUT"),dict(self.line("KXNBA3PT-G-A"),status=None)]
        self.assertEqual(self.review(dict(game_key="nba:1",lines=rows))["singles"],[])
    def test_negative_honest(self):
        x=self.review(dict(game_key="nba:1",lines=[self.line(p=.1,ask=50)]))["singles"][0]
        self.assertTrue(x["forced_low_edge"]); self.assertLess(x["edge_pts"],0)
    def test_rounding(self):
        for px,n in [(30,2),(50,1),(59,1),(5,10)]:
            x=self.review(dict(game_key="nba:1",lines=[self.line(ask=px)]))["singles"][0]
            self.assertEqual(x["count"],n); self.assertGreaterEqual(x["cost_usd"],.5)
    def test_bad_probability_or_quote(self):
        for p in [None,-.1,1.1,float("nan")]:
            self.assertFalse(self.review(dict(game_key="nba:1",lines=[self.line(p=p)]))["singles"])
        self.assertFalse(self.review(dict(game_key="nba:1",lines=[self.line(ask=30.5)]))["singles"])
    def test_combo_unpriced_not_fake(self):
        got=self.review(dict(game_key="nba:1",lines=[self.line(),self.line("KXNBAAST-GAME-B-3")]))
        self.assertTrue(got["combo_reviews"])
        self.assertIsNone(got["combo_reviews"][0]["joint_p"])
        self.assertIsNone(got["combo_reviews"][0]["price_c"])
    def test_duplicates(self):
        row=self.line(); self.assertEqual(len(self.review(dict(game_key="nba:1",lines=[row,row]))["singles"]),1)
    def test_fallback_soccer_and_blocks(self):
        import line_bookie as AB
        pk=dict(game_key="soccer:epl:1",lines=[self.line("KXEPLGAME-G-A",p=.4)])
        x=AB.pick(pk); self.assertEqual(x["type"],"order"); self.assertTrue(x["always_bet"]["forced_low_edge"])
        self.assertEqual(AB.pick(dict(game_key="soccer:epl:1",lines=[]))["type"],"coverage_block")
        self.assertEqual(AB.candidates(pk,held=["KXEPLGAME-G-A"]),[])
    def test_actual_caps_and_stop_guards_untouched(self):
        # Regression pin: historical rounded-floor fix already exists. Never relax cash/daily guards.
        s=(ROOT/"line_bookie.py").read_text(encoding="utf-8")
        self.assertIn("_nmin = max(1, _m.ceil(_floor * 100 / p - 1e-09))",s)
        self.assertIn("ctx['spent_today'] + cost > daily",s)
        self.assertIn("ctx['cash'] + 1e-09 < cost + _fee",s)
        self.assertIn('bank < start * (1 - lim)',s)
    def test_empty_favorites_scope(self):
        s=(ROOT/"line_bookie.py").read_text(encoding="utf-8")
        self.assertIn("not (fn or fs) or slate_tunables().get('cadence_whole_slate')",s)
if __name__=="__main__": unittest.main(verbosity=2)
