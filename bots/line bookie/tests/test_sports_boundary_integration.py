"""Full-module offline integration. All writes sandboxed, sockets forbidden."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import sys, tempfile, shutil, socket, json, unittest, importlib, os
from pathlib import Path
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace,ModuleType
ROOT=Path(__file__).resolve().parents[1]
TEMP=tempfile.TemporaryDirectory(prefix="lb-offline-"); BOX=Path(TEMP.name)
(BOX/"config").mkdir(); shutil.copy2(ROOT/"config"/"risk_limits.json",BOX/"config"/"risk_limits.json")
def forbidden(*a,**kw): raise AssertionError("NETWORK/EXECUTION FORBIDDEN")
socket.socket=forbidden; socket.create_connection=forbidden
kc=ModuleType("kalshi_client")
kc.client=SimpleNamespace(KalshiError=RuntimeError,get=forbidden,post=forbidden)
kc.markets=SimpleNamespace(market=forbidden,yes_bid=lambda m:m.get("yes_bid"),yes_ask=lambda m:m.get("yes_ask"))
kc.account=SimpleNamespace(balance=forbidden,positions=forbidden,resting_orders=forbidden)
kc.orders=SimpleNamespace(place_agent=forbidden,place=forbidden,agent_enabled=lambda:False)
kc.combos=SimpleNamespace(sports_collection=forbidden,collection=forbidden,create=forbidden,rfq=forbidden)
sys.modules["kalshi_client"]=kc
sys.modules["bookie_odds"]=ModuleType("bookie_odds")
os.environ["LB_ROOT"]=str(BOX)
os.environ["LB_CADENCE_LOG"]=str(BOX/"cadence.jsonl")
os.environ["LB_CADENCE_LEDGER"]=str(BOX/"cadence_ledger.jsonl")
import line_bookie as LB
SB=LB.sports_boundary; C=LB.cadence; S=LB.slate; RL=LB.risk_limits; O=LB; CP=LB.combo_price
LB.account=kc.account; LB.client=kc.client; LB.M=kc.markets; LB.orders=kc.orders; LB.combos=kc.combos
T=datetime(2026,11,6,20,tzinfo=timezone.utc)
def line(tk="KXNBAPTS-G-A-10",q=.8,p=50,strike=10): return dict(ticker=tk,label="Player points",status="open",sim_p=q,kalshi_ask=p,strike=strike)
def packet(rows=None,key="nba:1"): return dict(game_key=key,tip=(T+timedelta(minutes=10)).isoformat(),lines=rows if rows is not None else [line()])
class Integration(unittest.TestCase):
    def setUp(self):
        LB.account=kc.account; LB.client=kc.client; LB.M=kc.markets; LB.orders=kc.orders; LB.combos=kc.combos
        os.environ["LB_ROOT"]=str(BOX)
        os.environ["LB_CADENCE_LOG"]=str(BOX/"cadence.jsonl")
        os.environ["LB_CADENCE_LEDGER"]=str(BOX/"cadence_ledger.jsonl")
    def test_chair_pass_becomes_recommendation(self):
        x=SB.decision(packet(),"PASS",risk_check=lambda c:{},current=T)
        self.assertEqual(x["decision"],"COVERAGE_REVIEW"); self.assertIsNotNone(x["recommendation"]); self.assertFalse(x["order_authorized"])
    def test_risk_block_is_explicit_and_next_candidate_tried(self):
        rows=[line(),line("KXNBAAST-G-B-3",q=.75)]
        def risk(c):
            if c.get("ticker","").startswith("KXNBAPTS"): raise ValueError("insufficient_cash")
        x=SB.decision(packet(rows),risk_check=risk,current=T)
        self.assertTrue(x["recommendation"]["ticker"].startswith("KXNBAAST"))
        self.assertTrue(any(a.get("block")=="insufficient_cash" for a in x["attempts"]))
    def test_lower_available_line_preferred(self):
        x=SB.decision(packet([line(q=.85),line("KXNBAPTS-G-A-20",q=.6,strike=20)]),risk_check=lambda c:{},current=T)
        self.assertEqual(x["recommendation"]["strike"],10)
    def test_soccer(self):
        x=SB.decision(packet([line("KXEPLGAME-G-A")],"soccer:epl:1"),risk_check=lambda c:{},current=T)
        self.assertIsNotNone(x["recommendation"])
    def test_missing_risk_is_not_approved(self):
        x=SB.decision(packet(),current=T); self.assertEqual(x["status"],"blocked"); self.assertIn("risk_blocked_recommendation",x)
    def test_weather(self): self.assertEqual(SB.decision(packet(key="weather:1"))["status"],"weather_unchanged")
    def test_closed_poststart(self):
        p=packet([dict(line(),status="closed")]); self.assertEqual(SB.decision(p,current=T)["status"],"blocked")
        p=packet(); del p["tip"]; self.assertEqual(SB.decision(p,current=T)["attempts"][0]["block"],"missing_tip")
        # 2026-11-12 live betting: post-tip is not a block by itself; without a live re-pricer the boundary refuses (network-free)
        p=packet(); p["tip"]=T.isoformat(); self.assertEqual(SB.decision(p,current=T)["attempts"][0]["block"],"in_game_live_reprice_required")
    def test_real_validation_with_mock_collection_and_joint_quote(self):
        kc.combos.sports_collection=lambda:"COL"
        kc.combos.collection=lambda t:{"associated_events":["EV1","EV2"],"size_min":2,"size_max":10,"is_single_market_per_event":True}
        kc.markets.market=lambda t:{"ticker":t,"event_ticker":"EV1" if "PTS" in t else "EV2","status":"open"}
        legs=[{"ticker":"KXNBAPTS-G-A-10","side":"yes"},{"ticker":"KXNBAAST-G-B-3","side":"yes"}]
        self.assertEqual(O.validate_combo(legs)[0],"COL")
        with self.assertRaises(O.Reject): O.validate_combo([legs[0],legs[0]])
        # Real adapter invokes real validation, mocked production joint pricing, cached-only quote.
        LB.combo_kind=lambda *a:"regular"; LB.regular_range=lambda:(2,10)
        CP.joint_p=lambda ls:{"joint_p":.65,"unsupported":[]}
        ctx=self.context(); kw=SB.existing_adapters(O,CP,lambda ls:{"fresh":True,"status":"open","price_c":40},ctx)
        # isolate recommendation traversal while actual risk tests below exercise RL.check
        kw["risk_check"]=lambda c: None if c.get("combo") else (_ for _ in ()).throw(ValueError("single_not_selected"))
        x=SB.decision(packet([line(),line("KXNBAAST-G-B-3")]),current=T,**kw)
        self.assertTrue(x["recommendation"]["combo"])
        kw["quote"]=lambda ls:{"fresh":False,"status":"open","price_c":40}
        self.assertIsNone(SB.decision(packet([line(),line("KXNBAAST-G-B-3")]),current=T,**kw)["recommendation"])
    def context(self): return dict(cash=100,held=[],resting=[],day_start=100,spent_today=0,lottery_today=0,settled_today=[],fill_tickers_today=[])
    def test_real_risk_guards(self):
        cfg=RL.load(); cfg["min_edge"]["adaptive"]["enabled"]=False; cfg["nba_night_reserve_pct"]["enabled"]=False
        RL.load=lambda:cfg; LB.risk_limits_load=lambda:cfg
        legs=[{"ticker":"KXNBAPTS-G-A-10","side":"yes"}]; req={"p_model":.8,"sources":["packet"]}
        RL.check(req,50,1,legs,ctx=self.context())
        for change,reason in [({"cash":.1,"held":[dict(ticker="KXNBAPTS-OTHER-Z-5",side="yes",cost=100)]},"balance"),({"spent_today":35},"daily_risk_cap"),({"cash":70},"daily_stop_loss")]:
            ctx=self.context(); ctx.update(change)
            with self.assertRaisesRegex(RL.RiskReject,reason): RL.check(req,50,1,legs,ctx=ctx)
        with self.assertRaisesRegex(RL.RiskReject,"min_edge"): RL.check({"p_model":.1},50,1,legs,ctx=self.context())
        with self.assertRaisesRegex(RL.RiskReject,"stake_limits"): RL.check(req,50,100,legs,ctx=self.context())
        ctx=self.context();ctx["held"]=[dict(ticker=legs[0]["ticker"],side="no",cost=1)]
        with self.assertRaisesRegex(RL.RiskReject,"no_self_hedge"): RL.check(req,50,1,legs,ctx=ctx)
    def test_recovery_through_runner_and_dedupe(self):
        g=dict(key="nba:1",lane="nba",tip=T+timedelta(minutes=2),favorites_on=["slate"])
        C.now=lambda:T; C._tun=lambda:dict(enabled=True,lanes={"nba":True},lead=60,warm=180,recheck=90)
        C._orders=lambda:None; C._relay_event=lambda *a:None; C._slate_step=lambda *a:0; C._close_snaps=lambda *a:0
        LB.cadence_now=C.now; LB.cadence__tun=C._tun; LB._orders=C._orders; LB._relay_event=C._relay_event; LB._slate_step=C._slate_step; LB._close_snaps=C._close_snaps
        LB.prune=lambda:None;LB.add_packet=lambda *a:None
        runner=C.Runner();runner.games={g["key"]:g};runner.rescan=lambda:None; fired=[]
        runner.fire=lambda game,step: fired.append(step) or {"packet":"sandbox"}
        runner.tick();self.assertEqual(fired.count("packet"),1)
        runner.tick();self.assertEqual(fired.count("packet"),1)
        self.assertFalse(SB.recoverable(g,"packet",{"status":"sent"},T-timedelta(hours=1),T-timedelta(minutes=3),T))
        self.assertFalse(SB.recoverable(g,"packet",{},T-timedelta(hours=1),T-timedelta(minutes=3),g["tip"]))
    def test_empty_and_selected_favorites(self):
        S._nba=lambda d:[dict(key="nba:1",lane="nba",home="timberwolves",away="other",tip=T),dict(key="nba:2",lane="nba",home="third",away="fourth",tip=T)]
        S._soccer=lambda *a,**kw:[]; S.tunables=lambda:{"cadence_whole_slate":False}
        LB._nba=S._nba; LB._soccer=S._soccer; LB.slate_tunables=S.tunables
        S.favorites=lambda:{}; LB.slate_favorites=S.favorites;self.assertEqual(len(S.games("2026-11-06",favorites_only=True)),2)
        S.favorites=lambda:{"nba":["timberwolves"]}; LB.slate_favorites=S.favorites;self.assertEqual(len(S.games("2026-11-06",favorites_only=True)),1)
if __name__=="__main__":
    try: unittest.main(verbosity=2)
    finally: TEMP.cleanup()
