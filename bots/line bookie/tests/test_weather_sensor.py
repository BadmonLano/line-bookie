"""Offline shadow environment contracts. Fixtures never read live account/order state."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import json,unittest,tempfile,ast
from pathlib import Path
from datetime import datetime,timedelta,timezone,date
from unittest.mock import patch
import line_bookie as L

class SensorTests(unittest.TestCase):
    def setUp(self):
        self.now=datetime(2026,11,10,16,tzinfo=timezone.utc)
        self.b={'ticker':'X','strike_type':'between','floor_strike':60,'cap_strike':61}
        self.obs={'high_lower_bound_f':63,'low_upper_bound_f':58}
    def test_dead_high(self):self.assertTrue(L.wx_sensor_dead(self.b,'high',self.obs))
    def test_dead_low(self):self.assertTrue(L.wx_sensor_dead(self.b,'low',self.obs))
    def test_high_open_tail_survives(self):self.assertFalse(L.wx_sensor_dead({'strike_type':'greater','floor_strike':70},'high',self.obs))
    def test_low_open_tail_survives(self):self.assertFalse(L.wx_sensor_dead({'strike_type':'less','cap_strike':50},'low',self.obs))
    def test_dead_unknown_obs(self):self.assertFalse(L.wx_sensor_dead(self.b,'high',{}))
    def test_dead_unknown_strike(self):self.assertFalse(L.wx_sensor_dead({'strike_type':'custom'},'high',self.obs))
    def test_rounding_does_not_kill_possible(self):self.assertFalse(L.wx_sensor_dead(self.b,'high',{'high_lower_bound_f':61.49}))
    def test_bracket_strict_edges(self):
        self.assertFalse(L.wx_sensor_inside(60,{'strike_type':'greater','floor_strike':60}))
        self.assertFalse(L.wx_sensor_inside(60,{'strike_type':'less','cap_strike':60}))
        self.assertTrue(L.wx_sensor_inside(60,self.b))
    def test_distribution_constrained_high(self):
        p=L.wx_sensor_dist([60,61,62,63,64,65],'high',self.obs);self.assertAlmostEqual(sum(p.values()),1);self.assertGreaterEqual(min(p),63)
    def test_distribution_constrained_low(self):self.assertLessEqual(max(L.wx_sensor_dist([55,56,57,58,59,60],'low',self.obs)),58)
    def test_distribution_missing(self):self.assertEqual(L.wx_sensor_dist([]),{})
    def test_pin(self):self.assertEqual(L.wx_sensor_gap(.5,.2,.49,.51,3,True)['status'],'pin')
    def test_gap_both_sources(self):
        self.assertEqual(L.wx_sensor_gap(.8,.4,.29,.31,3,True)['status'],'shadow_gap')
    def test_gap_blend_agreement_stands_down(self):self.assertNotIn('side',L.wx_sensor_gap(.8,.8,.29,.31,3,True))
    def test_gap_opposite_blend_stands_down(self):self.assertNotIn('side',L.wx_sensor_gap(.8,.95,.29,.31,3,True))
    def test_gap_noise(self):self.assertNotIn('side',L.wx_sensor_gap(.56,.5,.49,.51,3,True))
    def test_gap_no_side(self):self.assertEqual(L.wx_sensor_gap(.2,.6,.69,.71,3,True)['side'],'no')
    def test_gap_missing_quote(self):self.assertEqual(L.wx_sensor_gap(.8,.4,None,.3)['status'],'missing_or_invalid_book')
    def test_gap_crossed(self):self.assertEqual(L.wx_sensor_gap(.8,.4,.5,.4)['action'],'STAND_DOWN')
    def test_unearned(self):self.assertEqual(L.wx_sensor_gap(.8,.4,.29,.31,3,False)['status'],'unearned_or_unconfirmed')
    def test_unconfirmed(self):self.assertEqual(L.wx_sensor_gap(.8,.4,.29,.31,2,True)['status'],'unearned_or_unconfirmed')
    def test_never_action_bet(self):self.assertEqual(L.wx_sensor_gap(.99,.2,.1,.2,10,True)['action'],'STAND_DOWN')
    def test_fee_rounding(self):self.assertEqual(L.wx_sensor_fee(.5),.02)
    def hist(self,d=1):return [{'city':'NYC','date':'2026-11-10','direction':d,'at':(self.now-timedelta(minutes=m)).isoformat()} for m in (120,60)]
    def test_three_confirmations(self):self.assertEqual(L.wx_sensor_confirm(self.hist(),'NYC','2026-11-10',1,self.now),3)
    def test_duplicate_is_not_confirmation(self):self.assertEqual(L.wx_sensor_confirm(self.hist()+[self.hist()[0]]*3,'NYC','2026-11-10',1,self.now),3)
    def test_reversal_resets(self):
        h=self.hist()+[{'city':'NYC','date':'2026-11-10','direction':-1,'at':(self.now-timedelta(minutes=30)).isoformat()}]
        self.assertEqual(L.wx_sensor_confirm(h,'NYC','2026-11-10',1,self.now),1)
    def test_old_confirmations_expire(self):
        self.assertEqual(L.wx_sensor_confirm([{'city':'NYC','date':'2026-11-10','direction':1,'at':(self.now-timedelta(hours=3)).isoformat()}],'NYC','2026-11-10',1,self.now),1)
    def test_zero_direction(self):self.assertEqual(L.wx_sensor_confirm(self.hist(),'NYC','2026-11-10',0,self.now),0)
    def forecast(self):return {'forecast_version':'sensor-shadow-existing-engine-v1','city':'NYC','date':'2026-11-09','kind':'high','at':'2026-11-09T16:00:00+00:00','baseline_mean':60.,'candidate_mean':63.,'eligible':True,'confirmations':3,'brackets':[dict(self.b,bid=.3,ask=.4,candidate_p=.2,baseline_p=.8)]}
    def truth(self):return {'NYC|2026-11-09|high':{'status':'settled','value':63,'settled_at':self.now.isoformat(),'source':'Kalshi'}}
    def test_grade_settlement_not_nbm(self):
        g=L.wx_sensor_grade([self.forecast()],self.truth());self.assertEqual(g['rows'][0]['candidate_residual_f'],0);self.assertEqual(g['rows'][0]['baseline_residual_f'],-3)
    def test_grade_no_truth_pending(self):self.assertEqual(L.wx_sensor_grade([self.forecast()],{})['rows'],[])
    def test_grade_rejects_preliminary(self):
        t=self.truth();t['NYC|2026-11-09|high']['status']='preliminary';self.assertEqual(L.wx_sensor_grade([self.forecast()],t)['rows'],[])
    def test_grade_first_snapshot_only(self):
        r=self.forecast();r2=dict(r,at='2026-11-09T17:00:00+00:00',candidate_mean=80)
        self.assertEqual(len(L.wx_sensor_grade([r2,r],self.truth())['rows']),1)
    def test_grade_ineligible_ignored(self):
        r=self.forecast();r['eligible']=False;self.assertEqual(L.wx_sensor_grade([r],self.truth())['rows'],[])
    def test_grade_post_fee_truth(self):
        g=L.wx_sensor_grade([self.forecast()],self.truth());self.assertAlmostEqual(g['rows'][0]['candidate_post_fee_pnl'],.28);self.assertAlmostEqual(g['rows'][0]['baseline_post_fee_pnl'],-.42)
    def test_grade_no_promotion(self):
        g=L.wx_sensor_grade([self.forecast()],self.truth());self.assertEqual(g['live_weight'],0);self.assertEqual(g['applied_shadow_weight'],0);self.assertEqual(g['distinct_days'],1)
    def test_grade_no_leaked_truth(self):
        t=self.truth();t['NYC|2026-11-09|high']['settled_at']='2026-11-08T00:00:00+00:00';self.assertEqual(L.wx_sensor_grade([self.forecast()],t)['rows'],[])
    def test_parse_skips_future_and_missing(self):
        raw='station,valid,tmpf,dwpf,skyc1,skyc2,skyc3,drct,sknt\nNYC,2026-11-10 15:00,60,40,CLR,,,200,5\nNYC,2026-11-10 17:00,80,40,CLR,,,200,5\nNYC,2026-11-10 14:00,,40,CLR,,,200,5\n'
        self.assertEqual(len(L.wx_sensor_parse_obs(raw,self.now)['NYC']),1)
    def test_summarize_stale(self):
        r={'at':'2026-11-10T10:00:00+00:00','temp_f':60,'wind_deg':180,'sky_fraction':1}
        self.assertFalse(L.wx_sensor_summarize([r],date(2026,11,10),'America/New_York',self.now)['fresh'])
    def test_standard_day_dst(self):
        a,b=L.wx_sensor_window(date(2026,7,1),'America/New_York');self.assertEqual(a.hour,5);self.assertEqual((b-a).total_seconds(),86400)
    def test_file_shape_and_real_mapping(self):
        root=Path(L.ROOT);forecast={'hourly':{'time':[]}}
        def get(url,params=None,text=False):
            if 'asos.py' in url:return 'station,valid,tmpf,dwpf,skyc1,skyc2,skyc3,drct,sknt\nNYC,2026-11-10 15:51,60,40,CLR,,,200,5\n'
            if 'api.weather.gov/stations' in url:return {'properties':{'stationIdentifier':'KNYC'}}
            if '/markets' in url:
                kind='maximum' if params['series_ticker'].startswith('KXHIGH') else 'minimum'
                return {'markets':[dict(self.b,ticker=params['event_ticker']+'-B60',rules_primary=f'If the {kind} temperature at (CLINYC) according to The Weather Company',rules_secondary='Final source',yes_bid_dollars='.3',yes_ask_dollars='.4')]}
            return forecast
        with patch.object(L,'wx_sensor_get',side_effect=get):p,rows,e=L.wx_sensor_city(root,'NYC',self.now,[],L.wx_sensor_grade([],{}))
        for k in ('where','now','around','models','dead_brackets','book','gap','grade'):self.assertIn(k,p)
        self.assertTrue(p['where']['verified']);self.assertEqual(p['where']['station'],'KNYC');self.assertFalse(p['live_eligible']);self.assertEqual(p['action'],'STAND_DOWN');self.assertEqual(len(rows),2)
    def test_failed_rule_blocks(self):
        with patch.object(L,'wx_sensor_get',return_value={}):p,rows,e=L.wx_sensor_city(Path(L.ROOT),'NYC',self.now,[],L.wx_sensor_grade([],{}))
        self.assertFalse(p['where']['verified']);self.assertTrue(all(not r['eligible'] for r in rows))
    def test_no_execution_or_live_hook(self):
        s=Path(L.__file__).read_text(encoding='utf-8');a=s.index('# SECTION weather_sensor_shadow');b=s.index('if __name__ == "__main__":',a);block=s[a:b]
        for needle in ('create_order(', 'send_message(', 'deliver(', 'Runner(', 'cadence_run(', 'order_intake_cli('):self.assertNotIn(needle,block)
    def test_jsonl_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'x.jsonl';p.write_text(json.dumps(self.forecast())+'\n'+json.dumps(self.forecast())+'\n')
            self.assertEqual(len(L.wx_sensor_history(p)),2)

    def test_prototype_predictions_excluded(self):
        r=self.forecast();r.pop('forecast_version');self.assertEqual(L.wx_sensor_grade([r],self.truth())['rows'],[])
    def test_batch_fetch_single_request(self):
        with patch.object(L,'wx_sensor_get',return_value='station,valid,tmpf\n') as f:
            L.wx_sensor_batch_obs(Path(L.ROOT),['NYC','EWR'],self.now)
        self.assertEqual(f.call_count,1)
        ids=f.call_args.args[1]['station'];self.assertEqual(len(ids),len(set(ids)))
    def test_batch_failure_explicit(self):
        with patch.object(L,'wx_sensor_get',side_effect=RuntimeError('429')):
            data=L.wx_sensor_batch_obs(Path(L.ROOT),['NYC'],self.now)
        self.assertIn('_error',data)
    def test_engine_reused_and_weight_zero(self):
        root=Path(L.ROOT);st=L.wx_sensor_json(root/'weather/data/stations.json')['stations']['NYC']
        cfg=L.wx_sensor_json(root/'weather/config/wx_sim_config.json')
        models={'gfs_seamless':{'tmax':65.,'tmin':50.,'rest_max':65.,'rest_min':52.,'rest_hours':8,
                              'recent_hourly':[['2026-11-10T16:00:00+00:00',60]],
                              'rest_hourly':[['2026-11-10T18:00:00+00:00',65]],
                              'peak_passed_high':False,'peak_passed_low':True}}
        ob={'fresh':True,'high_lower_bound_f':59.,'low_upper_bound_f':52.,'temp_f':60.,'at':'2026-11-10T16:00:00+00:00','age_minutes':0}
        base,probe,blend,meta=L.wx_sensor_existing_engine(root,'NYC',st,date(2026,11,10),models,ob,{},cfg,'high',0)
        self.assertEqual(base,probe);self.assertAlmostEqual(sum(base.values()),1);self.assertIn('obs_constraint',meta)
        self.assertEqual(models['gfs_seamless']['tmax'],65.)
    def test_confirm_distinct_observations_not_fetches(self):
        h=[{'city':'NYC','date':'2026-11-10','direction':1,'at':self.now.isoformat(),'confirmation_at':(self.now-timedelta(hours=1)).isoformat()}]*4
        self.assertEqual(L.wx_sensor_confirm(h,'NYC','2026-11-10',1,self.now-timedelta(hours=1)),1)

    def test_metadata_genuine_run_age(self):
        epoch=int((self.now-timedelta(hours=3)).timestamp());available=int((self.now-timedelta(hours=1)).timestamp())
        with patch.object(L,'wx_sensor_get',return_value={'last_run_initialisation_time':epoch,'last_run_availability_time':available,'update_interval_seconds':3600}):
            out=L.wx_sensor_model_metadata(self.now)
        self.assertEqual(out['gfs_hrrr']['run_age_hours'],3);self.assertFalse(out['gfs_hrrr']['run_response_pinned'])
    def test_metadata_future_not_accepted(self):
        epoch=int((self.now+timedelta(hours=3)).timestamp())
        with patch.object(L,'wx_sensor_get',return_value={'last_run_initialisation_time':epoch,'last_run_availability_time':epoch,'update_interval_seconds':3600}):out=L.wx_sensor_model_metadata(self.now)
        self.assertIsNone(out['gfs_hrrr']['run_at']);self.assertEqual(out['gfs_hrrr']['staleness'],'invalid_future_metadata')
    def test_metadata_failure_explicit(self):
        with patch.object(L,'wx_sensor_get',side_effect=RuntimeError('offline')):out=L.wx_sensor_model_metadata(self.now)
        self.assertIn('metadata_error',out['ecmwf_ifs025'])
    def test_missing_obs_has_same_keys(self):
        missing=L.wx_sensor_summarize([],date(2026,11,10),'America/New_York',self.now)
        row={'at':'2026-11-10T15:00:00+00:00','temp_f':60,'dewpoint_f':40,'sky':[],'sky_fraction':0,'wind_deg':0,'wind_kt':2}
        available=L.wx_sensor_summarize([row],date(2026,11,10),'America/New_York',self.now)
        self.assertEqual(set(missing),set(available))
    def test_twenty_distinct_days_required(self):
        rows=[];truth={}
        for i in range(20):
            d=date(2026,10,1)+timedelta(days=i);r=self.forecast();r.update(date=str(d),at=str(d)+'T16:00:00+00:00');rows.append(r)
            truth['NYC|'+str(d)+'|high']={'status':'settled','value':63,'settled_at':'2026-11-10T16:00:00+00:00','source':'Kalshi'}
        self.assertEqual(L.wx_sensor_grade(rows[:19],truth)['status'],'awaiting_prospective_settlements_or_unproven')
        g=L.wx_sensor_grade(rows,truth);self.assertEqual(g['status'],'eligible_for_human_review_not_promotion');self.assertEqual(g['live_weight'],0)
    def test_no_postfee_gain_keeps_zero(self):
        r=self.forecast();r['brackets']=[];g=L.wx_sensor_grade([r],self.truth());self.assertEqual(g['probe_contracts'],0);self.assertEqual(g['live_weight'],0)
    def test_schema_rejects_order_action(self):
        p={'shadow':True,'live_eligible':False,'action':'BET','where':{},'now':{},'around':{},'models':{},'dead_brackets':[],'book':{},'gap':{},'grade':{}}
        with self.assertRaises(ValueError):L.wx_sensor_validate(p)
    def test_schema_rejects_missing_sections(self):
        with self.assertRaises(ValueError):L.wx_sensor_validate({'shadow':True})

    def test_low_price_gap_not_promoted(self):
        self.assertNotIn('side',L.wx_sensor_gap(.9,.2,.0,.01,3,True))
    def test_grade_ledger_idempotent(self):
        g=L.wx_sensor_grade([self.forecast()],self.truth())
        with tempfile.TemporaryDirectory() as d:
            L.wx_sensor_log_grades(Path(d),g,self.now);L.wx_sensor_log_grades(Path(d),g,self.now)
            self.assertEqual(len(L.wx_sensor_history(Path(d)/'grades.jsonl')),1)
    def test_grade_revision_preserved(self):
        g=L.wx_sensor_grade([self.forecast()],self.truth())
        with tempfile.TemporaryDirectory() as d:
            L.wx_sensor_log_grades(Path(d),g,self.now);g['rows'][0]['settlement_f']=64;L.wx_sensor_log_grades(Path(d),g,self.now)
            self.assertEqual(len(L.wx_sensor_history(Path(d)/'grades.jsonl')),2)

if __name__=='__main__':unittest.main()
