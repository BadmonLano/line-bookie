"""Soccer + sports-edge production modules, serialized inputs, temp sandbox, no network/orders."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import unittest,tempfile,shutil,json,sys,socket,importlib,os
from readiness_fixture import fresh_fixture
from pathlib import Path
from types import ModuleType,SimpleNamespace
from datetime import datetime,timezone,timedelta
R=Path(__file__).resolve().parents[1]
REAL=R/"tests"/"fixtures"/"line_bookie - soccer_AVL_v_FUL_20261031_150444.json"
class SoccerSports(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(prefix="lb-soccer-policy-");self.r=Path(self.tmp.name)
  shutil.copy2(R/"soccer"/"micro"/"sc_flow.py",self.r/"sc_flow.py")
  (self.r/"config").mkdir()
  for n in ["risk_limits.json","bookie_tunables.json","chair_workflow.json"]:shutil.copy2(R/"config"/n,self.r/"config"/n)
  sys.path.insert(0,str(self.r));self.sock=socket.socket;socket.socket=self.forbidden
  self.kc=ModuleType("kalshi_client");self.kc.client=SimpleNamespace(KalshiError=RuntimeError,get=self.forbidden,post=self.forbidden)
  self.kc.markets=SimpleNamespace(market=lambda tk:{"ticker":tk,"status":"open","event_ticker":tk.rsplit("-",1)[0],"yes_bid":49,"yes_ask":50},yes_bid=lambda m:m.get("yes_bid"),yes_ask=lambda m:m.get("yes_ask"))
  self.kc.account=SimpleNamespace(balance=self.forbidden,positions=self.forbidden)
  self.kc.orders=SimpleNamespace(agent_enabled=lambda:False,place_agent=self.forbidden,place=self.forbidden,_fund=lambda *a,**kw:{"ok":True,"dry":True})
  self.kc.combos=SimpleNamespace(sports_collection=lambda:"TEST_COLLECTION",collection=lambda t:{"size_min":2,"size_max":30,"associated_events":["KXEPLGAME-26NOV06AVLFUL","KXEPLTOTAL-26NOV06AVLFUL"],"is_single_market_per_event":True},create=self.forbidden,request_quote=self.forbidden)
  sys.modules["kalshi_client"]=self.kc
  os.environ["LB_ROOT"]=str(self.r)
  import line_bookie as _LB
  self.LB=_LB
  self.rl=_LB.risk_limits;self.o=_LB;self.o._CLAIM_KEYS=False;self.o._RISK_CTX=self.ctx()
  _LB._CLAIM_KEYS=False;_LB._RISK_CTX=self.o._RISK_CTX
  _LB.account=self.kc.account;_LB.client=self.kc.client;_LB.M=self.kc.markets;_LB.orders=self.kc.orders;_LB.combos=self.kc.combos
  self.gateway=_LB.chair_gateway;self.sp=_LB.sim_proposals;self.lock=_LB.prediction_lock
  self.now=datetime.now(timezone.utc)
 def tearDown(self):
  socket.socket=self.sock
  if str(self.r) in sys.path:sys.path.remove(str(self.r))
  if str(R) not in sys.path:sys.path.insert(0, str(R))
  self.tmp.cleanup()
 def forbidden(self,*a,**kw):raise AssertionError("NETWORK/ORDER CALL FORBIDDEN")
 def ctx(self):return dict(cash=100,held=[],resting=[],day_start=100,spent_today=0,lottery_today=0,settled_today=[],fill_tickers_today=[],settled_recent=[],nba_slate={},nba_packets=[])
 def req(self,tk,q=.4):return dict(id="offline_"+tk,type="order",legs=[dict(ticker=tk,side="yes")],p_model=q,limit_price_cents=50,count=1,sources=["test model packet"])
 def test_nba_soccer_nonpositive_edge_through_real_intake(self):
  for tk in ["KXNBAGAME-26NOV06BOSCHA-BOS","KXEPLGAME-26NOV06AVLFUL-AVL"]:
   for q in [.4,.5]:
    rc=self.o.handle(self.req(tk,q),True);self.assertEqual(rc["status"],"validated");self.assertLessEqual(rc["risk"]["edge_pts"],0);self.assertFalse(rc["risk"]["sports_edge_policy"]["threshold_enforced"])
 def test_combo_nonpositive_edge_and_invalid_combo(self):
  req=self.req("KXEPLGAME-26NOV06AVLFUL-AVL");req["legs"].append(dict(ticker="KXEPLTOTAL-26NOV06AVLFUL-3",side="yes"));req["combo"]=True
  self.assertEqual(self.o.handle(req,True)["status"],"validated")
  req["legs"].append(req["legs"][0]);
  with self.assertRaises(self.o.Reject):self.o.handle(req,True)
 def test_weather_and_unknown_still_edge_gated(self):
  # Isolate min-edge for weather by disabling OTHER weather packet/obs prerequisites in sandbox config only.
  p=self.r/"config"/"risk_limits.json";cfg=json.loads(p.read_text());cfg["weather_orders"]["enabled"]=False;cfg["min_edge"]["adaptive"]["enabled"]=False;p.write_text(json.dumps(cfg))
  for tk in ["KXHIGHTNY-26NOV06-B80.5","KXUNKNOWN-26NOV06ABC-X"]:
   req=self.req(tk);req["sports"]=True;req["always_bet"]={"reason":"spoof"}
   with self.assertRaisesRegex(self.o.Reject,"min_edge"):self.o.handle(req,True)
 def test_bad_or_edge_only_probability_no_sports_exemption(self):
  policy=self.LB.sports_policy;tk="KXEPLGAME-26NOV06AVLFUL-AVL"
  for q in [None,True,float("nan"),-1,1.1]:self.assertFalse(policy.sports_probability([tk],q))
  req=self.req(tk);req.pop("p_model");req["edge_pts"]=-10
  with self.assertRaisesRegex(self.o.Reject,"model_probability"):self.o.handle(req,True)
 def test_risk_budgets_stop_cash_and_execution_off(self):
  req=self.req("KXNBAGAME-26NOV06BOSCHA-BOS")
  for changes,reason in [(dict(spent_today=35),"daily_risk_cap"),(dict(cash=70),"daily_stop_loss"),(dict(cash=.1,held=[dict(ticker="OTHER",side="yes",cost=100)]),"balance")]:
   ctx=self.ctx();ctx.update(changes);self.o._RISK_CTX=ctx;self.LB._RISK_CTX=ctx
   with self.assertRaisesRegex(self.o.Reject,reason):self.o.handle(req,True)
  self.o._RISK_CTX=self.ctx();self.LB._RISK_CTX=self.o._RISK_CTX;self.assertEqual(self.o.handle(req,False)["status"],"refused")
 def test_out_injury_still_rejects(self):
  injury=ModuleType("injury_sync");injury.norm=lambda s:s.lower();injury.fetch=lambda **kw:{"teams":{"BOS":{"Test Player":{"status":"Out"}}}};sys.modules["injury_sync"]=injury
  self.LB.score=lambda n,s=None,live=None:{"blocked":False,"note":""}
  self.kc.markets.market=lambda tk:dict(ticker=tk,status="open",event_ticker=tk.rsplit("-",1)[0],yes_sub_title="Test Player: 15+",yes_bid=49,yes_ask=50)
  with self.assertRaisesRegex(self.o.Reject,"OUT"):self.o.handle(self.req("KXNBAPTS-26NOV06BOSCHA-BOSTPLAYER1-15"),True)
 def test_real_soccer_without_market_fields_to_logged_proposal(self):
  d=json.loads(REAL.read_text(encoding="utf-8"))
  for k in ["kalshi","lines","market","book","book_multi","polymarket","consensus"]:d.pop(k,None)
  fresh_fixture(d,"soccer",self.now);p=self.r/"soccer.json";p.write_text(json.dumps(d));row=self.gateway.run(p,log_path=self.r/"decisions.jsonl")
  self.assertEqual(row["decision"],"PROPOSED");self.assertEqual(row["execution_readiness"]["decision"],"BLOCKED");self.assertTrue(row["confirmation_required"])  # public build
  prop=row["proposal"];self.assertTrue(prop["singles"]);self.assertTrue(prop["parlays"]);self.assertTrue(any(x.get("requested_legs")==15 for x in prop["limitations"]))
  print("REAL SOCCER",str(REAL));print("OUTCOMES",[(x["stat"],x["scope"],x["comparison"],x["desired_outcome"],round(x["model_probability"],4)) for x in prop["candidates"]]);print("COMPATIBLE PARLAYS",[(x["kind"],x["size"],round(x["joint_probability"],4)) for x in prop["parlays"]])
 def test_soccer_missing_coach_and_distribution(self):
  d=json.loads(REAL.read_text());d.pop("coached_match",None);p=self.sp.build(d);self.assertEqual(p["status"],"PROPOSED");self.assertIn("coached_match",p["missing_layers"])
  d.pop("sim_score_dist",None);p=self.sp.build(d);self.assertTrue(p["singles"]);self.assertFalse(p["parlays"])
 def test_soccer_lock_immutable_and_before_odds(self):
  if not Path(json.loads(REAL.read_text())["packet"]).exists():self.skipTest("needs synced soccer packets (SETUP.md step 5)")
  d=json.loads(REAL.read_text());sim=json.loads(Path(d["packet"]).read_text(encoding="utf-8"));co=json.loads(Path(d["coached_match"]["packet"]).read_text(encoding="utf-8"));sim["dir"]=str(self.r)
  lock=self.lock.persist_soccer(sim,co);self.assertEqual(lock["sha256"],self.lock.persist_soccer(sim,co)["sha256"])
  p=Path(lock["path"]);bad=json.loads(p.read_text());bad["prediction"]["sim"]["home_win"]=999;p.write_text(json.dumps(bad))
  with self.assertRaisesRegex(ValueError,"tampered"):self.lock.persist_soccer(sim,co)
  # Execute complete production serializer with only external providers stubbed.
  for n in ["sc_common","sc_match","sc_model","sc_coach","sc_card","sc_share"]:sys.modules[n]=ModuleType(n)
  c=sys.modules["sc_common"];c.stamp=lambda:"TEST";c.now_et=lambda:self.now;c.to_et=lambda *a:self.now
  c.write_json=lambda p,d:(Path(p).write_text(json.dumps(d,default=str)),str(p))[1]
  sys.modules.pop("sc_flow",None);flow=importlib.import_module("sc_flow");flow.agent_inbox=lambda:self.r/"soccer_inbox";flow._base=lambda *a:"soccer_test";flow._consensus=lambda p:None;flow._coach_first=lambda p,co,b:b
  # Remove intentionally tampered lock before invoking serializer with same snapshot, sandbox only.
  p.unlink();mk=ModuleType("sc_markets")
  def odds(*a):
   self.assertTrue(list(self.r.glob("prediction_lock_*.json")));return {"test":"market_called_after_lock"}
  mk.odds=odds;sys.modules["sc_markets"]=mk
  au=ModuleType("sc_autopsy");au.latest_line=lambda lg:None;sys.modules["sc_autopsy"]=au
  self.LB.attach=lambda *a:None; self.LB.bookie_packet.attach=lambda *a:None
  path=flow.send_to_agent(sim,None,market=True);body=json.loads(Path(path).read_text());self.assertEqual(body["prediction_lock"]["phase"],"before_soccer_market_lookup")
 def test_leg_pool_admits_negative_sports_not_unknown(self):
  lp=self.LB.leg_pool
  p=self.r/"pool_packet.json";p.write_text(json.dumps(dict(kind="game_package",game_key="soccer:epl:1",kickoff_et=(self.now+timedelta(hours=1)).isoformat(),lines=[dict(ticker="KXEPLGAME-26NOV06AVLFUL-AVL",kalshi_ask=50,sim_p=.4,label="Villa"),dict(ticker="KXUNKNOWN-26NOV06ABC-X",kalshi_ask=50,sim_p=.4)])))
  self.assertEqual(lp.add_packet(p),1);self.assertLess(lp.open_legs()[0]["edge_c"],0)
if __name__=="__main__":unittest.main(verbosity=2)
