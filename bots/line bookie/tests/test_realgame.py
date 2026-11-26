"""Real-game state/policy contract tests. Offline, orders locked, no live services."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import copy,json,os,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT));sys.path.insert(0,str(ROOT/'basketball/micro'));sys.path.insert(0,str(ROOT/'soccer/micro'))
os.environ['LB_ORDERS_LOCK']='1';os.environ['BB_NO_SLIDER_LOG']='1';os.environ['BB_NO_CONFIDENCE_LOG']='1'
import line_bookie as LB
import jgame as J,realgame as R,sc_match as SM,sc_common as SC,sc_engine as E,sc_realgame as SR

class Scorecard(unittest.TestCase):
    def test_no_truth_no_accuracy(self):
        r=LB.realgame_coach_scorecard({})
        self.assertEqual(r['axes']['forecast_accuracy']['status'],'awaiting_locked_truth')
    def test_unlocked_actual_not_accuracy(self):
        r=LB.realgame_coach_scorecard({'mc':{'win_prob_home':.8}}, {'home':100,'away':90})
        self.assertIsNone(r['axes']['forecast_accuracy']['brier'])
    def test_eligible_brier(self):
        r=LB.realgame_coach_scorecard({'mc':{'win_prob_home':.8}}, {'home':100,'away':90},True)
        self.assertAlmostEqual(r['axes']['forecast_accuracy']['brier'],.04)
    def test_behavior_unavailable(self):
        self.assertIsNone(LB.realgame_coach_scorecard({})['axes']['coach_behavior']['resemblance_score'])
    def test_no_sim_win_reward(self):
        r=LB.realgame_coach_scorecard({'winner':'home'})
        self.assertFalse(r['automatic_policy_update']);self.assertEqual(r['plusminus_auto_weight'],0)
    def test_no_causal_call_credit(self):
        self.assertIn('unavailable',LB.realgame_coach_scorecard({})['axes']['within_model']['per_call_score_credit'])
    def test_inventory_keeps_noops_separate(self):
        r=LB.realgame_coach_scorecard({'mechanism_inventory':[{'count':2,'effect':'transition_changed'},{'count':4,'effect':'no_op'}]})
        self.assertEqual((r['axes']['within_model']['changed_calls'],r['axes']['within_model']['no_op_calls']),(2,4))
    def test_threeway_brier(self):
        r=LB.realgame_coach_scorecard({'coached_sim':{'home_win':.5,'draw':.3,'away_win':.2}},{'home':1,'away':1},True)
        self.assertAlmostEqual(r['axes']['forecast_accuracy']['brier'],.78)

@lb_test_sandbox.needs('basketball/data/teams/celtics/players', 'basketball/data/teams/knicks/players')
class NBA(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.h=J.load_playbook('celtics');cls.a=J.load_playbook('knicks');cls.lg=J.league_context(['celtics','knicks'])
        cls.template=R.RealCourt(cls.h,cls.a,cls.lg,seed=731,quiet=True,game_date='2026-11-10')
        cls.g=copy.deepcopy(cls.template);cls.result=cls.g.play()
    def test_profiles_are_per_run(self):
        g=copy.deepcopy(self.template);n=next(iter(g.agents['home']))
        g.agents['home'][n].profile['usg']=99
        self.assertNotEqual(g.agents['home'][n].profile['usg'],self.template.agents['home'][n].profile['usg'])
    def test_profile_provenance(self):
        self.assertIn('unfitted',self.result['profile_completeness']['home'][0])
    def test_seconds_exact(self):
        for s in R.SIDES:self.assertAlmostEqual(sum(p['min'] for p in self.result['lines_'+s]),240+25*self.result['overtimes'])
    def test_points_reconcile(self):
        for s in R.SIDES:self.assertEqual(sum(p['pts'] for p in self.result['lines_'+s]),self.result['score'][s])
    def test_pm_reconcile(self):
        for s in R.SIDES:self.assertEqual(sum(p['pm'] for p in self.result['lines_'+s]),5*(self.result['score'][s]-self.result['score'][R.other(s)]))
    def test_unique_fives(self):
        for e in self.result['ledger']:
            for s in R.SIDES:self.assertEqual(len(set(e['scoring_lineup'][s])),5)
    def test_clock_durations_exact(self):
        self.assertAlmostEqual(sum(e['seconds'] for e in self.result['ledger']),2880+300*self.result['overtimes'],places=2)
    def test_no_negative_box(self):
        for s in R.SIDES:
            for p in self.result['lines_'+s]:
                for k in ('pts','reb','ast','fga','fta','min'):self.assertGreaterEqual(p[k],0)
    def test_ledger_has_real_deltas(self):
        self.assertTrue(any(e['box_delta']['home'] for e in self.result['ledger']))
    def test_rotation_real_stints(self):
        self.assertGreater(self.result['subs']['home'],0)
        self.assertLess(max(p['min'] for p in self.result['lines_home']),48+5*self.result['overtimes'])
    def test_foulout_immediate_replacement(self):
        g=copy.deepcopy(self.template);n=g.floor['home'].on[0]
        for _ in range(6):g.foul('home',n)
        self.assertNotIn(n,g.floor['home'].on);self.assertEqual(len(g.floor['home'].on),5)
        self.assertNotIn(n,g.eligible('home'))
    def test_foul_trouble_preventive(self):
        g=copy.deepcopy(self.template);n=g.floor['home'].on[0]
        g.box['home'][n]['fl']=2;g.coach('home')
        self.assertNotIn(n,g.floor['home'].on)
        self.assertTrue(any(d['reason']=='foul_trouble' for d in g.decisions))
    def test_raw_no_foul_prevention(self):
        g=copy.deepcopy(self.template);g.coached=False;n=g.floor['home'].on[0]
        g.box['home'][n]['fl']=2;g.coach('home')
        self.assertIn(n,g.floor['home'].on)
    def test_cold_response_does_not_change_shooting_skill(self):
        g=copy.deepcopy(self.template);n=g.floor['home'].on[0];profile=copy.deepcopy(g.agents['home'][n].profile)
        g.agents['home'][n].recent=[0]*5;g.coach('home')
        self.assertEqual(profile,g.agents['home'][n].profile)
        self.assertEqual(g.agents['home'][n].instruction['touches'],.92)
    def test_unknown_actions_not_invented_scouting(self):
        p=R.PlayerAgent({'name':'x','usg':.1})
        self.assertIn('tas',p.evidence()['missing'])
    def test_rejected_illegal_sub(self):
        g=copy.deepcopy(self.template);n=g.floor['home'].on[0]
        self.assertFalse(g.swap('home',n,n,'test'))
        self.assertEqual(g.decisions[-1]['status'],'rejected')
    def test_ablation_not_causal(self):
        r=R.paired_effect({'score_pairs':[[100,90],[95,96]]},{'score_pairs':[[99,90],[96,95]]})
        self.assertIn('not_causal',r['label']);self.assertEqual(r['games'],2)
    def test_exact_minute_cap_never_exceeded(self):
        g=copy.deepcopy(self.template);n=g.floor['home'].on[0]
        g.pfile['home'][n]['min_cap']=.1
        result=g.play()
        p=next(p for p in result['lines_home'] if p['name']==n)
        self.assertLessEqual(p['min'],.1+1e-7)
    def test_wall_budget_fails_incomplete_not_reduced_samples(self):
        with self.assertRaises(TimeoutError):
            R.monte_carlo(self.h,self.a,self.lg,sims=2,wall_budget_seconds=-1)
    def test_call_removal_audit(self):
        featured=copy.deepcopy(self.result);featured['seed']=731
        audit=R.audit_calls(self.h,self.a,self.lg,featured,max_calls=1,game_date='2026-11-10')
        self.assertTrue(audit['sampled_calls'][0]['disabled_verified'])
        self.assertIn('not_real_world',audit['label'])
    def test_feature_uses_normalized_player_ids(self):
        n=self.template.floor['home'].on[0]
        d=J.clamp_dials({'home':{'usage_mult':{n:1.2}}})
        self.assertAlmostEqual(J._pmult(d['home']['usage_mult'],n),1.2)
        source=(ROOT/'basketball/micro/realgame.py').read_text(encoding='utf-8')
        self.assertIn("J._pmult(self.dials[side].get('usage_mult')",source)
    def test_timeout_duration_is_explicit(self):
        g=copy.deepcopy(self.template);g.dials['home']['def_mult']=1.06
        g.timeout_expiry['home']={'at':0,'base':copy.deepcopy(g.base_dials['home'])}
        g.coach('home')
        self.assertIsNone(g.timeout_expiry['home'])
        self.assertTrue(any(d['action']=='timeout_expired' for d in g.decisions))
    def test_compact_main_calls_clocked_mc(self):
        source=(ROOT/'basketball/micro/gameflow.py').read_text(encoding='utf-8')
        compact=source[source.index('def _coach_game_compact'):source.index('def _coach_game_legacy')]
        self.assertIn('mc = RG.monte_carlo',compact);self.assertNotIn('mc = J.simulate_game',compact)
        self.assertIn('played = mc["featured_replay"]',compact)
    def _late_leader_ball(self, bonus, period_fouls=None):
        g=copy.deepcopy(self.template)
        g.quarter=4; g.clock=30; g.coached=True
        g.score['home']=100; g.score['away']=105
        g.period_fouls['home']=5 if bonus else 2
        g.last_two_fouls['home']=0
        if period_fouls is not None:
            g.period_fouls['home']=period_fouls
        return g
    def test_prebonus_intentional_foul_keeps_possession_zero_fts(self):
        g=self._late_leader_ball(bonus=False)
        fta0=sum(st['fta'] for st in g.box['away'].values())
        trips0=g.bonus_trips['away']
        fouls0=g.period_fouls['home']
        pts,note=g.possession('away')
        self.assertEqual((pts,note),(0,'intentional_foul_retained'))
        self.assertEqual(sum(st['fta'] for st in g.box['away'].values()),fta0)
        self.assertEqual(g.bonus_trips['away'],trips0)
        self.assertEqual(g.period_fouls['home'],fouls0+1)
        self.assertTrue(g.int_foul_log[-1]['retained'])
        self.assertEqual(g.int_foul_log[-1]['fta'],0)
        side='away'
        if not R.keeps_possession(note):
            side=R.other(side)
        self.assertEqual(side,'away')
        self.assertFalse(R.keeps_possession('intentional_foul'))
        self.assertFalse(R.keeps_possession('shooting_foul_ft'))
        self.assertFalse(R.keeps_possession('nonshooting_bonus_ft'))
    def test_bonus_intentional_foul_two_fts_then_possession_changes(self):
        g=self._late_leader_ball(bonus=True)
        fta0=sum(st['fta'] for st in g.box['away'].values())
        trips0=g.bonus_trips['away']
        pts,note=g.possession('away')
        self.assertEqual(note,'intentional_foul')
        self.assertIn(pts,(0,1,2))
        self.assertEqual(sum(st['fta'] for st in g.box['away'].values()),fta0+2)
        self.assertEqual(g.bonus_trips['away'],trips0+1)
        self.assertFalse(g.int_foul_log[-1]['retained'])
        self.assertEqual(g.int_foul_log[-1]['fta'],2)
        side='away'
        if not R.keeps_possession(note):
            side=R.other(side)
        self.assertEqual(side,'home')

@lb_test_sandbox.needs('soccer/data/epl')
class Soccer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        clubs=SC.clubs('epl');h='arsenal' if 'arsenal' in clubs else clubs[0];a='liverpool' if 'liverpool' in clubs else clubs[1]
        cls.prep=SM.prepare('epl',h,a,when=SC.to_et('2026-11-10T12:00:00-05:00'),live=False,lineups=False)
        cls.r=SM.monte_carlo(copy.deepcopy(cls.prep),2,seed=71,rules={'home':[],'away':[]},keep_runs=True)
    def test_main_runs_recorded(self):self.assertEqual(len(self.r['decision_runs']),2)
    def test_profiles_sourced(self):self.assertIn('unavailable',self.r['profile_completeness']['home'][0])
    def test_replay_is_from_run0(self):
        m=self.r['featured_replay'];self.assertEqual([m['home']['goals'],m['away']['goals']],self.r['_runs'][0][:2])
    def test_featured_has_full_events(self):
        self.assertGreater(len(self.r['featured_replay']['events']),0)
    def test_player_pm_in_comparisons(self):self.assertTrue(all('pm' in p for p in self.r['players']['home']))
    def test_player_minutes_legal(self):
        for s in ('home','away'):
            self.assertTrue(all(0<=p['min']<=90 for p in self.r['featured_replay'][s]['box']))
    def test_scorer_shots_and_saves_reconcile(self):
        m=self.r['featured_replay']
        for s in ('home','away'):
            b=m[s]['box'];st=m[s]['stats']
            self.assertEqual(sum(p['sh'] for p in b),st['shots'])
            self.assertEqual(sum(p['sot'] for p in b),st['sot'])
            self.assertEqual(sum(p['g'] for p in b)+st.get('og_for',0),m[s]['goals'])
    def test_subs_not_reused(self):
        m=self.r['featured_replay'];subs=[e for e in m['events'] if e['t']=='sub']
        for s in ('home','away'):
            ins=[e['on'] for e in subs if e['side']==s]
            self.assertEqual(len(ins),len(set(ins)))
    def test_no_score_success_boost(self):
        p=SR.PlayerAgent({'name':'x'});p.active=True;p.instruction['shot_opportunity']=1.06
        self.assertAlmostEqual(p.shot_weight(2),2.12);self.assertNotIn('finish',p.instruction)
    def test_offfield_agent_cannot_shoot(self):self.assertEqual(SR.PlayerAgent({'name':'x'}).shot_weight(5),0)
    def test_no_perfect_tracking_claim(self):self.assertIn('continuous_tracking',SR.PlayerAgent({'name':'x'}).evidence()['unavailable'])

if __name__=='__main__':unittest.main(verbosity=2)
