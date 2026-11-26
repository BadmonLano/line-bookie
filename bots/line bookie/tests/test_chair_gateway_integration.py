"""Serialized production CLI route, no network/execution or real logs."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import unittest,tempfile,shutil,sys,json,socket,subprocess,os
from pathlib import Path
from datetime import datetime,timezone,timedelta
from readiness_fixture import fresh_fixture
R=Path(__file__).resolve().parents[1]
class Gateway(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(prefix="lb-gateway-");self.r=Path(self.tmp.name)
  shutil.copy2(R/"line_bookie.py",self.r/"line_bookie.py")
  if (R/"kalshi_client").is_dir():shutil.copytree(R/"kalshi_client",self.r/"kalshi_client",ignore=shutil.ignore_patterns("__pycache__","*.pyc"),dirs_exist_ok=True)
  (self.r/"config").mkdir()
  for n in ["risk_limits.json","bookie_tunables.json"]:shutil.copy2(R/"config"/n,self.r/"config"/n)
  self.now=datetime.now(timezone.utc)
  if str(R) not in sys.path:sys.path.insert(0,str(R))
  import line_bookie
  self.g=line_bookie.chair_gateway
  self.sock=socket.socket;socket.socket=lambda *a,**k:(_ for _ in ()).throw(AssertionError("NETWORK FORBIDDEN"))
 def tearDown(self):
  socket.socket=self.sock
  self.tmp.cleanup()
 def packet(self,weak=False):
  a="KXNBAPTS-G-A-10";z="KXNBAAST-G-B-3"
  # Real observed flattened schema: no status/strike on flat lines.
  rows=[dict(ticker=t,label="Player: 10+",kalshi_ask=50,kalshi_bid=None,sim_p=.55 if weak else .95) for t in [a,z]]
  return fresh_fixture(dict(game_key="nba:1",made_at=self.now.isoformat(),tip=(self.now+timedelta(minutes=10)).isoformat(),lines=rows,kalshi={"extra":[dict(ticker=t,status="active",strike=10,event_ticker=t.rsplit("-",1)[0]) for t in [a,z]]}),now=self.now)
 def context(self):
  return dict(schema="line-bookie-risk-context/v1",at=self.now.isoformat(),sources=["explicit complete normalized test account snapshot"],context=dict(cash=100,day_start=100,spent_today=0,lottery_today=0,held=[],resting=[],settled_today=[],settled_recent=[],fill_tickers_today=[],nba_slate={},nba_packets=[]))
 def write(self,name,obj):
  p=self.r/name;p.write_text(json.dumps(obj));return p
 def runroute(self,p=None,c=None,q=None):
  return self.g.run(self.write("packet.json",p or self.packet()),self.write("ctx.json",c or self.context()),self.write("quotes.json",q or []),"PASS",self.r/"audit.jsonl",self.now)
 def test_serialized_packet_to_logged_recommendation(self):
  row=self.runroute();self.assertEqual(row["decision"],"RECOMMENDATION");self.assertFalse(row["order_authorized"])
  self.assertEqual(json.loads((self.r/"audit.jsonl").read_text())["audit_id"],row["audit_id"])
 def test_stale_context(self):
  c=self.context();c["at"]=(self.now-timedelta(minutes=3)).isoformat();self.assertIn("stale",self.runroute(c=c)["block"])
 def test_missing_account_not_zero_default(self):
  c=self.context();del c["context"]["spent_today"];self.assertEqual(self.runroute(c=c)["decision"],"BLOCKED")
 def test_weather(self):
  p=self.packet();p["game_key"]="weather:1";fresh_fixture(p,"weather",self.now);self.assertEqual(self.runroute(p=p)["status"],"weather_unchanged")
 def test_closed_poststart_and_no_nested_status(self):
  p=self.packet();p["tip"]=self.now.isoformat();self.assertEqual(self.runroute(p=p)["decision"],"BLOCKED")
  p=self.packet();p["kalshi"]={};self.assertEqual(self.runroute(p=p)["decision"],"BLOCKED")
 def quote(self,p):
  return dict(id="existing_quote_receipt",type="quote",status="quoted",at=self.now.isoformat(),dry_run=False,collection="EXISTING",combo_ticker="KXMVE-REAL",joint_p=.8,legs=[dict(market_ticker=x["ticker"],event_ticker=x["ticker"].rsplit("-",1)[0],side="yes") for x in p["lines"]],combo_market=dict(status="active",yes_ask=50),rfq={"best":{"price":1}})
 def test_existing_quote_receipt_schema_combo(self):
  p=self.packet(True);row=self.runroute(p=p,q=[self.quote(p)])
  self.assertEqual(row["decision"],"RECOMMENDATION");self.assertTrue(row["recommendation"]["combo"]);self.assertEqual(row["recommendation"]["price_c"],50)
 def test_stale_quote_not_cancelled_rfq_price(self):
  p=self.packet(True);q=self.quote(p);q["at"]=(self.now-timedelta(minutes=2)).isoformat()
  self.assertEqual(self.runroute(p=p,q=[q])["decision"],"BLOCKED")
  q=self.quote(p);q["combo_market"]["yes_ask"]=None
  self.assertEqual(self.runroute(p=p,q=[q])["decision"],"BLOCKED")
 def test_risk_limits_not_exempted(self):
  for changes in [dict(cash=.1,held=[dict(ticker="OTHER",side="yes",cost=100)]),dict(spent_today=35),dict(cash=70),dict(fill_tickers_today=[x["ticker"] for x in self.packet()["lines"]])]:
   c=self.context();c["context"].update(changes);self.assertEqual(self.runroute(c=c)["decision"],"BLOCKED")
 def test_actual_cli_missing_context_logs_block(self):
  # Separate process only loads pure review modules. Missing context returns before risk imports/dependencies.
  p=self.write("cli_packet.json",self.packet()); dest=self.r/"cli_audit.jsonl"
  cp=subprocess.run([sys.executable,"-B",str(self.r/"line_bookie.py"),"chair-gateway",str(p),"--log",str(dest)],capture_output=True,text=True,check=True)
  self.assertEqual(json.loads(cp.stdout)["decision"],"BLOCKED");self.assertTrue(dest.exists())
if __name__=="__main__":unittest.main(verbosity=2)
