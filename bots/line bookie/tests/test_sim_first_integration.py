"""Production sim-first serialized CLI integration, using genuine archived BKN-BOS evidence."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import unittest,tempfile,shutil,json,sys,subprocess,socket,os
from pathlib import Path
from readiness_fixture import fresh_fixture
R=Path(__file__).resolve().parents[1]
ARCHIVE=R/"tests"/"fixtures"/"line_bookie - basketball_BKN_at_BOS_20261027_183524.json"
class SimFirst(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(prefix="lb-sim-first-");self.r=Path(self.tmp.name)
  shutil.copy2(R/"line_bookie.py",self.r/"line_bookie.py")
  if (R/"kalshi_client").is_dir():shutil.copytree(R/"kalshi_client",self.r/"kalshi_client",ignore=shutil.ignore_patterns("__pycache__","*.pyc"),dirs_exist_ok=True)
  (self.r/"config").mkdir()
  for n in ["bookie_tunables.json","risk_limits.json"]:shutil.copy2(R/"config"/n,self.r/"config"/n)
  self.packet=fresh_fixture(json.loads(ARCHIVE.read_text(encoding="utf-8")));pkt_dir=self.r/"pkt";pkt_dir.mkdir(exist_ok=True);self.packet["packet_dir"]=str(pkt_dir);self.packet.pop("dir",None);os.environ["LB_ROOT"]=str(self.r);os.environ["BB_NO_CONFIDENCE_LOG"]="1"
  if str(R) not in sys.path:sys.path.insert(0,str(R))
  import line_bookie
  self.LB=line_bookie;self.gateway=line_bookie.chair_gateway;self.build=line_bookie.sim_proposals.build
  try:
    import bb_confidence
    bb_confidence.LOG=self.r/"sink_bb_confidence.jsonl"
    bb_confidence.GRADED=self.r/"sink_bb_confidence_graded.jsonl"
  except Exception:
    pass
  self.sock=socket.socket;socket.socket=lambda *a,**kw:(_ for _ in ()).throw(AssertionError("NETWORK FORBIDDEN"))
 def tearDown(self):
  socket.socket=self.sock
  self.tmp.cleanup()
 def route(self,p=None):
  path=self.r/"packet.json";path.write_text(json.dumps(p or self.packet))
  return self.gateway.run(path,log_path=self.r/"sandbox_decisions.jsonl")
 def test_real_archived_packet_to_proposed_without_markets_context(self):
  p=dict(self.packet);p.pop("lines",None);p.pop("kalshi",None)
  row=self.route(p);self.assertEqual(row["decision"],"PROPOSED");self.assertEqual(row["execution_readiness"]["decision"],"BLOCKED");self.assertFalse(row["order_authorized"])
  parlays=row["proposal"]["parlays"];self.assertTrue(any(x["size"]>2 for x in parlays));self.assertTrue(any(x["kind"]=="lottery" for x in parlays))
  self.assertEqual({x["team_side"] for x in row["proposal"]["candidates"]},{"home","away"})
  self.assertEqual(json.loads((self.r/"sandbox_decisions.jsonl").read_text())["decision"],"PROPOSED")
  print("REAL BKN-BOS sizes",[(x["kind"],x["size"]) for x in parlays])
  print("REAL PROVENANCE first 4",[{k:x[k] for k in ["player","team_side","stat","desired_threshold","evidence"]} for x in row["proposal"]["candidates"][:4]])
 def test_real_legacy_archive_is_blocked_without_new_evidence(self):
  d=json.loads(ARCHIVE.read_text(encoding="utf-8"))
  row=self.route(d);self.assertEqual(row["decision"],"BLOCKED");self.assertEqual(row["status"],"readiness_failed")
 def test_no_duplicate_padding_or_fake_probability(self):
  out=self.build(self.packet)
  for p in out["parlays"]:
   ids=[x["intent_id"] for x in p["legs"]];self.assertEqual(len(ids),len(set(ids)));self.assertIsNone(p["joint_probability"])
   self.assertTrue(all(x["probability"] is None and x["market_ticker"] is None and x["edge"] is None for x in p["legs"]))
   self.assertIn("correlated",p["correlation"])
 def test_config_ranges_not_two_leg_cap(self):
  out=self.build(self.packet,{"regular_combo_min_legs":{"value":4},"regular_combo_max_legs":{"value":7},"lottery_combo_min_legs":{"value":16},"lottery_combo_max_legs":{"value":18}})
  for p in out["parlays"]:self.assertIn(p["size"],range(4,8) if p["kind"]=="regular" else range(16,19))
  self.assertTrue(any(p["size"]==7 for p in out["parlays"]))
 def test_insufficient_evidence_explicit(self):
  p=dict(game_key="nba:test",box_home=[],box_away=[]);out=self.build(p)
  self.assertEqual(out["status"],"INSUFFICIENT_EVIDENCE");self.assertTrue(out["limitations"])
 def test_out_and_low_minutes_removed(self):
  p=json.loads(json.dumps(self.packet));name=p["box_home"][0]["name"];p["box_home"][0]["injury_status"]="OUT"
  p["box_away"][0]["min"]=5;other=p["box_away"][0]["name"]
  out=self.build(p);self.assertFalse(any(x["player"] in [name,other] for x in out["candidates"]))
 def test_missing_coach_and_disagreement_are_not_market_blocks(self):
  p=json.loads(json.dumps(self.packet));p.pop("coached_mc",None);p.pop("coached_game",None)
  out=self.build(p);self.assertEqual(out["status"],"PROPOSED");self.assertTrue(out["missing_layers"])
  p=json.loads(json.dumps(self.packet));name=p["box_home"][0]["name"]
  for row in p["coached_game"]["lines_home"]:
   if row["name"]==name:row["pts"]=0
  out=self.build(p);self.assertTrue(any("single_coached_outcome_disagrees_modest_target_haircut_not_confidence" in x["adjustments"] for x in out["candidates"] if x["player"]==name))
 def test_synthetic_bos_cha_schema_not_real_tonight(self):
  # Intentionally synthetic, NOT tonight's projections or schedule confirmation.
  p={"game_key":"nba:SYNTHETIC_BOS_CHA_SCHEMA_ONLY","game":{"home":"celtics","away":"hornets"},"box_home":[],"box_away":[],"coached_game":{},"coached_mc":{}}
  for side,team in [("home","SYNTHETIC_BOS"),("away","SYNTHETIC_CHA")]:
   p["box_"+side]=[{"name":team+str(i),"min":30,"pts":20,"tpm":2.5,"ast":5,"reb":5} for i in range(7)]
   p["coached_game"]["lines_"+side]=json.loads(json.dumps(p["box_"+side]));p["coached_mc"]["box_"+side]=json.loads(json.dumps(p["box_"+side]))
  fresh_fixture(p);out=self.route(p);self.assertEqual(out["decision"],"PROPOSED");self.assertTrue(any(x["size"]>=15 for x in out["proposal"]["parlays"]))
  print("BOS-CHA SYNTHETIC SCHEMA ONLY: proposal passed; no real saved BOS-CHA packet found")
 def test_actual_packet_enrichment_routes_to_gateway(self):
  from types import ModuleType
  from datetime import datetime,timezone,timedelta
  LB=self.LB
  orig_paths, orig_enrich = LB.paths_for, LB.enrich
  LB.paths_for=lambda g:{}; LB.enrich=lambda d,g:None
  p=self.r/"delivery_packet.json";p.write_text(json.dumps(self.packet))
  try:
    LB._tag(str(p),dict(key="nba:ARCHIVED_BKN_BOS_TEST",lane="nba",favorites=[],tip=datetime.now(timezone.utc)+timedelta(hours=1)))
  finally:
    LB.paths_for, LB.enrich = orig_paths, orig_enrich
  d=json.loads(p.read_text());self.assertEqual(d["sports_proposals"]["status"],"PROPOSED");self.assertEqual(d["coverage_decision"]["decision"],"PROPOSED")
 def test_private_and_public_modes_separate(self):
  row=self.route();self.assertEqual(row["workflow_mode"],"suggest_confirm");self.assertTrue(row["confirmation_required"])  # public build
  (self.r/"config"/"chair_workflow.json").write_text(json.dumps({"mode":"suggest_confirm"}))
  row=self.route();self.assertTrue(row["confirmation_required"]);self.assertEqual(row["workflow_mode"],"suggest_confirm")
 def test_prediction_lock_persisted_immutable(self):
  prediction_lock=self.LB.prediction_lock
  sim=dict(dir=str(self.r),event_id="archived_test",sims=1000,box_home=self.packet["box_home"],box_away=self.packet["box_away"])
  co=dict(self.packet["coached_game"],mc=self.packet["coached_mc"])
  locked=prediction_lock.persist(sim,co);again=prediction_lock.persist(sim,co)
  self.assertEqual(locked["sha256"],again["sha256"]);self.assertEqual(locked["locked_at"],again["locked_at"])
  self.assertTrue(locked["prediction"]["box_home"]);self.assertTrue(locked["prediction"]["coached_mc"]["box_away"])
  path=Path(locked["path"]);bad=json.loads(path.read_text());bad["prediction"]["box_home"][0]["pts"]=999;path.write_text(json.dumps(bad))
  with self.assertRaisesRegex(ValueError,"tampered"):prediction_lock.persist(sim,co)
 def test_weather_unaffected(self):self.assertEqual(self.route(fresh_fixture(dict(game_key="weather:test"),"weather"))["status"],"weather_unchanged")
 def test_actual_cli_without_context_and_quotes(self):
  p=self.r/"cli.json";p.write_text(json.dumps(self.packet));log=self.r/"cli_log.jsonl"
  # Sandbox sitecustomize forbids child network as well.
  (self.r/"sitecustomize.py").write_text("import socket\n_Real=socket.socket\nclass GuardedSocket(_Real):\n def connect(self,*a,**k): raise AssertionError('NETWORK FORBIDDEN')\n def connect_ex(self,*a,**k): raise AssertionError('NETWORK FORBIDDEN')\nsocket.socket=GuardedSocket\ndef deny(*a,**k): raise AssertionError('NETWORK FORBIDDEN')\nsocket.create_connection=deny\n")
  import os
  env=dict(os.environ,PYTHONPATH=str(self.r)+os.pathsep+str(R),LB_ROOT=str(self.r),BB_NO_CONFIDENCE_LOG="1")
  cp=subprocess.run([sys.executable,"-B",str(self.r/"line_bookie.py"),"chair-gateway",str(p),"--log",str(log)],capture_output=True,text=True,env=env,check=True)
  self.assertEqual(json.loads(cp.stdout)["decision"],"PROPOSED");self.assertTrue(log.exists())
if __name__=="__main__":unittest.main(verbosity=2)
