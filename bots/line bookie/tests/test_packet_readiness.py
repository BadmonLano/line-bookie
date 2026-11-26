"""No network, loop, sending, accounts, or market APIs. Frozen fixture evidence only."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import copy, json, os, sys, tempfile, unittest
from pathlib import Path
from datetime import datetime, timezone, timedelta
from unittest import mock
R = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(R))
sys.path.insert(0, str(R / 'basketball/micro'))
import line_bookie as LB

class Readiness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='lb-readiness-')
        self.root = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {'LB_ROOT': str(self.root), 'LB_ORDERS_LOCK': '1', 'BB_NO_SLIDER_LOG': '1'})
        self.env.start()
        self.now = datetime(2026, 11, 10, 5, tzinfo=timezone.utc)
    def tearDown(self): self.env.stop(); self.tmp.cleanup()
    def packet(self, lane='nba'):
        return {'game_key': lane + ':fixture', 'sector': lane, 'coach_mode': 'on', 'coach_status': {'status': 'ok'},
                'made_at': self.now.isoformat(), 'bet_probability_layer': 'raw_mc',
                'readiness_sources': [{'kind': k, 'side': s, 'source': 'fixture ESPN', 'as_of': self.now.isoformat()}
                                      for k in ('team_data', 'injury', 'lineup') for s in ('home', 'away')], 'lines': []}
    def card(self,p,**kw): return LB.readiness_card(p,self.now,**kw)
    def test_all_frozen_sources_ready(self): self.assertEqual(self.card(self.packet())['status'],'READY')
    def test_missing_injury_is_hard_failure(self):
        p=self.packet();p['readiness_sources']=[x for x in p['readiness_sources'] if x['kind']!='injury']
        self.assertIn('injury', LB.readiness_block(p,self.now)['block'])
    def test_missing_lineup_source_is_hard_failure(self):
        p=self.packet();p['readiness_sources'][4]['source']=None
        self.assertEqual(self.card(p)['status'],'BLOCKED')
    def test_stale_team_data(self):
        p=self.packet();p['readiness_sources'][0]['as_of']=(self.now-timedelta(hours=61)).isoformat()
        self.assertIn('stale',LB.readiness_block(p,self.now)['block'])
    def test_injury_window_configurable(self):
        p=self.packet();p['readiness_sources'][2]['as_of']=(self.now-timedelta(hours=2)).isoformat()
        self.assertEqual(self.card(p)['status'],'READY')
        self.assertEqual(self.card(p,tunables={'readiness_injury_max_age_h':{'value':1}})['status'],'BLOCKED')
    def test_invalid_window_fails_closed(self):
        self.assertEqual(self.card(self.packet(),tunables={'readiness_team_data_max_age_h':{'value':0}})['status'],'BLOCKED')
    def test_missing_timestamp_never_mtime(self):
        f=self.root/'t.json';f.write_text('{"source":"fixture"}')
        ref=LB.readiness_ref(f,'team_data','home',('synced',))
        self.assertIsNone(ref['as_of']);self.assertEqual(len(ref['sha256']),64)
    def test_timezone_required(self):
        p=self.packet();p['readiness_sources'][0]['as_of']='2026-11-10T05:00:00'
        self.assertEqual(self.card(p)['status'],'BLOCKED')
    def test_future_source_blocks(self):
        p=self.packet();p['readiness_sources'][0]['as_of']=(self.now+timedelta(minutes=5)).isoformat()
        self.assertEqual(self.card(p)['status'],'BLOCKED')
    def test_cached_green_card_does_not_bypass_aging(self):
        p=self.packet();LB.readiness_attach(p,self.now)
        self.assertEqual(LB.readiness_card(p,self.now+timedelta(hours=7))['status'],'BLOCKED')
    def test_unlabeled_layer_blocks_gateway_before_proposals(self):
        p=self.packet();p.pop('bet_probability_layer')
        with mock.patch.object(LB,'sim_proposals_build',side_effect=AssertionError('must not run')):
            self.assertEqual(LB.chair_gateway_evaluate(p,now=self.now)['decision'],'BLOCKED')
    def test_illustration_cannot_price_bet(self):
        p=self.packet();p['bet_probability_layer']='one_coached_game'
        self.assertEqual(self.card(p)['status'],'BLOCKED')
    def test_mixed_invalid_market_layer_blocks(self):
        p=self.packet();p['lines']=[{'ticker':'KXNBAPTS-G-X10','sim_p':.8,'probability_layer':'featured_game'}]
        self.assertEqual(self.card(p)['status'],'BLOCKED')
    def test_coach_failed_blocks_when_raw_mc_missing(self):
        # 2026-11-13 policy (owner): a failed coach blocks only when there is no raw MC to fall back to
        p=self.packet();p['coach_status']['status']='failed'
        self.assertEqual(LB.chair_gateway_evaluate(p,now=self.now)['decision'],'BLOCKED')
        c=self.card(p);self.assertEqual(c['status'],'BLOCKED');self.assertIn('coach_failed_and_raw_mc_missing',c['hard_failures'])
    def test_coach_failed_falls_back_to_labeled_raw_minutes(self):
        p=self.packet();p['coach_status']['status']='failed';p['sims']=1000
        c=self.card(p)
        self.assertEqual(c['coach'],'failed_raw_fallback');self.assertEqual(c['status'],'READY')
        self.assertEqual(c['coach_fallback']['label'],LB.COACH_FALLBACK_LABEL)
        self.assertEqual(c['coach_fallback']['coached_box'],'UNRELIABLE')
        self.assertIn(LB.COACH_FALLBACK_LABEL,LB.readiness_text(c))
        self.assertIsNone(LB.coach_failure(p))
    def test_coach_failed_with_coached_bet_layer_still_blocks(self):
        p=self.packet();p['coach_status']['status']='failed';p['sims']=1000;p['bet_probability_layer']='coached_mc'
        self.assertEqual(self.card(p)['status'],'BLOCKED')
    def test_coach_unverified_not_success(self):
        p=self.packet();p.pop('coach_status');self.assertEqual(self.card(p)['coach'],'unverified')
    def test_deliberate_coach_off_is_labeled(self):
        p=self.packet();p['coach_mode']='off';p.pop('coach_status')
        self.assertEqual(self.card(p)['coach'],'disabled_explicitly')
    def test_unsupported_periods_null_and_blocked_not_invented(self):
        p=self.packet();p['lines']=[{'ticker':'KXNBA1Q-G-X','sim_p':None}]
        c=self.card(p);self.assertEqual(c['blocked_markets'][0]['sim_p'],None)
        p['lines'][0]['sim_p']=.6
        self.assertIn('nba_quarter_half',LB.readiness_block(p,self.now)['block'])
    def test_nba_cosmetic_not_misrepresented_as_effect(self):
        d=self.card(self.packet())['coach_dials']
        self.assertIn('oreb',d['cosmetic_not_score_effective']);self.assertIsNone(d['measured_paired_rules_effect'])
        self.assertIn('not proof',d['attribution'])
    def test_bias_rerun_keeps_404_reference_and_caveats(self):
        d=self.root/'state/extra_patterns';d.mkdir(parents=True)
        key='soccer:sports:sim_total_goals:all:after_mismatch'
        (d/'soccer_mismatch_backtest.json').write_text(json.dumps({'built':'2026-11-10','patterns':{key:{'n':500,'mean_err':.31}},
            'historical_reference':{'built':'2026-10-30','patterns':{key:{'n':404,'mean_err':.246}}},
            'sims_per_match':40,'caveats':['Understat retained October 31; retrospective, not forward validation.']}))
        c=self.card(self.packet('soccer'))['known_biases_disclosed_not_applied'][0]
        self.assertEqual(c['automatic_adjustment'],0);self.assertIn('+0.246',c['note']);self.assertIn('n=404',c['note'])
        self.assertIn('Understat retained',c['note']);self.assertEqual(c['sims_per_match'],40)
    def test_bias_disclosure_does_not_mutate_scores(self):
        p=self.packet();p['expectation']={'total':220};old=copy.deepcopy(p)
        self.assertEqual(self.card(p)['known_biases_disclosed_not_applied'][0]['automatic_adjustment'],0)
        self.assertEqual(p,old)
    def test_weather_note_matches_fixture_calibration(self):
        c=self.root/'soccer/config';c.mkdir(parents=True)
        (c/'weather_cal.json').write_text(json.dumps({'buckets':{'wind':{'n':37,'shrunk':.95},'rain':{'n':86,'shrunk':1.022},'snow':{'n':5,'shrunk':1.05}}}))
        note=LB.soccer_weather_evidence()['note'];self.assertIn('MORE goals',note);self.assertIn('snow n=5',note);self.assertIn('+/-3%',note)
    def weather(self):
        return {'sector':'weather','game_key':'weather:x','bet_probability_layer':'weather_model_mc',
                'lineup_check':{'source':'NWS METAR','last_obs_utc':self.now.isoformat()},
                'sources':{'nws_updated':self.now.isoformat()}}
    def test_weather_station_fresh_and_coach_na(self):
        c=self.card(self.weather());self.assertEqual(c['status'],'READY');self.assertEqual(c['coach'],'not_applicable_weather')
    def test_weather_station_obs_stale_blocks(self):
        p=self.weather();p['lineup_check']['last_obs_utc']=(self.now-timedelta(hours=2)).isoformat()
        self.assertIn('weather_obs',LB.readiness_block(p,self.now)['block'])
    def test_weather_missing_forecast_blocks(self):
        p=self.weather();p['sources']={};self.assertEqual(self.card(p)['status'],'BLOCKED')
    def test_card_is_first_json_field(self):
        p=self.packet();LB.readiness_attach(p,self.now);self.assertEqual(next(iter(p)),'readiness_card')
    def test_receipt_sheet_carries_frozen_card_before_leg(self):
        p=self.packet();LB.readiness_attach(p,self.now)
        sheet=LB.build_receipt_sheet(p,{'status':'rejected'})
        text=LB.format_text(sheet);self.assertTrue(text.startswith('coaches:') or text.startswith('READINESS'));self.assertIn('READINESS', text);self.assertEqual(sheet['readiness_card'],p['readiness_card'])
    def test_capture_wrong_event_lineup_is_missing(self):
        base=self.root/'soccer/data/epl/club';base.mkdir(parents=True)
        (base/'pretip.json').write_text(json.dumps({'event_id':'old','source':'ESPN','synced':self.now.isoformat(),'xi':['a']}))
        refs=LB.readiness_capture('soccer','club','club','epl',event='new')
        self.assertTrue(all(x['source'] is None for x in refs if x['kind']=='lineup'))
    def test_locked_source_evidence_cannot_be_refreshed_in_place(self):
        p=self.packet();p['prediction_lock']={'prediction':{'readiness_sources':copy.deepcopy(p['readiness_sources'])}}
        p['readiness_sources'][0]['as_of']=(self.now-timedelta(minutes=1)).isoformat()
        self.assertIn('changed_since_prediction_lock',LB.readiness_block(p,self.now)['block'])
    def test_prediction_lock_hash_includes_frozen_sources(self):
        p=dict(dir=str(self.root),readiness_sources=self.packet()['readiness_sources'])
        a=LB.prediction_lock.persist(p)
        p['readiness_sources'][0]['source']='different fixture'
        b=LB.prediction_lock.persist(p)
        self.assertNotEqual(a['sha256'],b['sha256'])
    def test_sources_are_not_refreshed_by_attach(self):
        p=self.packet();p['readiness_sources'][0]['as_of']=(self.now-timedelta(days=9)).isoformat()
        original=copy.deepcopy(p['readiness_sources']);LB.readiness_attach(p,self.now)
        self.assertEqual(p['readiness_sources'],original);self.assertEqual(p['readiness_card']['status'],'BLOCKED')
    def test_material_lineup_conflict_blocks_without_resim(self):
        p=self.packet();p['readiness_hard_failures']=['material_lineup_change_requires_resim']
        self.assertIn('requires_resim',LB.readiness_block(p,self.now)['block'])
    def test_stale_current_understat_input_cannot_hide_behind_fresh_roster(self):
        p=self.packet('soccer');p['readiness_sources'].append({'kind':'understat_current','side':'home','source':'Understat','as_of':(self.now-timedelta(days=9)).isoformat()})
        self.assertIn('understat_current',LB.readiness_block(p,self.now)['block'])
    def test_stale_model_squad_cannot_hide_behind_new_team_file(self):
        p=self.packet('soccer');p['readiness_sources'].append({'kind':'model_squad','side':'home','source':'ESPN matchday squads + roster + Understat','as_of':(self.now-timedelta(days=9)).isoformat()})
        self.assertIn('model_squad',LB.readiness_block(p,self.now)['block'])
    def test_telegram_card_compact_and_times_are_et(self):
        c=self.card(self.packet());self.assertLess(len(LB.readiness_telegram_text(c)),1800);self.assertIn('checked=2026-11-10 00:00 ET',LB.readiness_telegram_text(c))
        text=LB.readiness_text(c);self.assertIn('2026-11-10 00:00 ET',text);self.assertNotIn('05:00:00+00:00',text)
    def test_full_soccer_telegram_card_budget(self):
        p=self.packet('soccer')
        for k in ('schedule','model_data','understat_current','model_squad'):
            for side in ('home','away'):
                p['readiness_sources'].append({'kind':k,'side':side,'source':'ESPN schedule / current league model data' if k!='understat_current' else 'Understat current-season xG','as_of':self.now.isoformat()})
        c=self.root/'soccer/config';c.mkdir(parents=True)
        (c/'weather_cal.json').write_text(json.dumps({'buckets':{'wind':{'n':37,'shrunk':.95},'rain':{'n':86,'shrunk':1.022},'snow':{'n':5,'shrunk':1.05}}}))
        text=LB.readiness_telegram_text(self.card(p))
        self.assertLess(len(text),2200)
        self.assertIn('understat_current',text);self.assertIn('rain ratio=1.022',text)
    def test_capture_uses_july_season_and_configured_understat_default(self):
        base=self.root/'soccer/data/epl/club';base.mkdir(parents=True)
        (base/'team.json').write_text(json.dumps({'synced':self.now.isoformat(),'schedule_last_synced':self.now.isoformat()}))
        shared=self.root/'soccer/data/_shared';shared.mkdir(parents=True)
        (shared/'matches_epl_2027-28.json').write_text(json.dumps({'fetched':self.now.isoformat()}))
        # Soccer's existing source-on default is false; readiness must not invent an enabled source.
        class July:
            @classmethod
            def now(cls,*args,**kwargs):return datetime(2027,7,20,tzinfo=timezone.utc)
        with mock.patch.object(LB,'datetime',July):
            refs=LB.readiness_capture('soccer','club','club','epl')
        model=next(x for x in refs if x['kind']=='model_data')
        self.assertIn('2027-28',model['path']);self.assertFalse(any(x['kind']=='understat_current' for x in refs))
    def test_weather_serializer_keeps_card_first(self):
        sys.path.insert(0,str(R/'weather/micro'))
        import wx_packets as WX
        p=self.weather()
        path=WX.write_packet(p,'fixture.json',out=self.root)
        self.assertEqual(next(iter(json.loads(Path(path).read_text()))),'readiness_card')
    def test_producer_hooks_exist(self):
        for fn in ['basketball/micro/gameflow.py','soccer/micro/sc_flow.py','weather/micro/wx_packets.py']:
            self.assertIn('readiness_attach', (R/fn).read_text(encoding='utf-8'))
    def test_telegram_prefix_precedes_order_lines_without_sending(self):
        src=(R/'line_bookie.py').read_text(encoding='utf-8')
        self.assertIn("return send(tg_notify__h(header) + '\\n\\n' + msg",src)

    def test_counts_nba_layers_are_distinct(self):
        p=self.packet();p.update(expectation={'sims':1000},coached_mc={'sims':600},coached_game={'home_score':110,'away_score':108})
        n=self.card(p)['sim_run_counts'];self.assertEqual((n['raw_mc'],n['coached_mc'],n['featured_game']),(1000,600,1))
    def test_counts_soccer_nested_and_weather(self):
        p=self.packet('soccer');p.update(sim={'sims':1000},coached_match={'coached_sim':{'sims':600},'final':{'home':2,'away':1}})
        self.assertEqual(self.card(p)['sim_run_counts']['coached_mc'],600)
        p=self.weather();p['sim_runs_info']={'sims':20000};self.assertEqual(self.card(p)['sim_run_counts']['raw_mc'],20000)
    def test_counts_missing_not_inferred_from_requested(self):
        p=self.packet();p['options']={'sims':1000};self.assertIsNone(self.card(p)['sim_run_counts']['raw_mc'])
        self.assertEqual(self.card(p)['sim_run_counts']['status'],'unknown_not_inferred')
    def test_bad_counts_not_reported(self):
        for n in (True,-1,0,'1000',float('nan')):
            p=self.packet();p['sims']=n;self.assertIsNone(self.card(p)['sim_run_counts']['raw_mc'])
    def test_weather_lane_on_and_off_are_config_not_live(self):
        c=self.card(self.packet(),tunables={'lane_weather':{'value':True}});self.assertEqual(c['weather_lane']['status'],'ON')
        c=self.card(self.packet(),tunables={'lane_weather':{'value':False}});self.assertEqual(c['weather_lane']['status'],'OFF')
        self.assertIn('process',c['weather_lane']['note'])
    def test_renderers_include_counts_and_weather_status(self):
        p=self.packet();p['sims']=1000;c=self.card(p)
        for render in (LB.readiness_text,LB.readiness_telegram_text):
            text=render(c);self.assertIn('Sims raw=1000',text);self.assertIn('weather lane=ON',text)  # public default: weather lane ON (labeled example)
    def test_soccer_delivery_keeps_coached_count(self):
        src=(R/'soccer/micro/sc_flow.py').read_text(encoding='utf-8');self.assertIn('("sims", "home_win", "draw", "away_win", "mean")',src)

class InjurySingleCut(unittest.TestCase):
    def test_body_status_not_multiplied(self):
        import injury_risk as IR, player_sliders as PS
        pl={'name':'Fixture','min':30.,'injury_status':'Questionable','injury_detail':{'detail':'hamstring strain'}}
        q=IR._variant({'players':[pl]},caps={'Fixture':30*.937})
        with mock.patch.object(PS,'_ext',return_value={}),mock.patch.object(PS,'_log'):
            out=PS.apply(q)
        p=out['players'][0];self.assertAlmostEqual(p['injury_minutes_haircut']['applied_ratio'],.937,places=3)
        self.assertAlmostEqual(p['min'],28.11,places=2);self.assertAlmostEqual(p['min_cap'],28.11,places=2)
    def test_stronger_body_wins_status_without_product(self):
        import injury_risk as IR, player_sliders as PS
        pl={'name':'Fixture','min':30.,'injury_status':'Probable','injury_detail':{'detail':'hamstring strain'}}
        q=IR._variant({'players':[pl]},caps={'Fixture':29.8})
        with mock.patch.object(PS,'_ext',return_value={}),mock.patch.object(PS,'_log'):
            out=PS.apply(q)
        p=out['players'][0];self.assertAlmostEqual(p['min'],30*.975,places=2)
    def test_tighter_verified_external_cap_preserved(self):
        import injury_risk as IR, player_sliders as PS
        q=IR._variant({'players':[{'name':'Fixture','min':30.,'min_cap':20.}]},caps={'Fixture':28.})
        with mock.patch.object(PS,'_ext',return_value={}),mock.patch.object(PS,'_log'):
            p=PS.apply(q)['players'][0]
        self.assertEqual(p['min_cap'],20.)
    def test_status_body_prone_and_managed_do_not_stack(self):
        import injury_risk as IR, player_sliders as PS
        ip=mock.Mock();ip.score.return_value={'tier':'high','score':10}
        pt=mock.Mock();pt.get.return_value={'tags':['health_managed']}
        pb=IR._variant({'players':[{'name':'Fixture','min':30.,'injury_status':'Questionable','injury_detail':{'detail':'hamstring strain'}}]},caps={'Fixture':28.11})
        with mock.patch.object(PS,'_ext',return_value={'ip':ip,'ips':{},'pt':pt}),mock.patch.object(PS,'_b2b',return_value=True),mock.patch.object(PS,'_log'):
            p=PS.apply(pb)['players'][0]
        self.assertAlmostEqual(p['min'],28.11,places=2)
    def test_repeated_apply_is_idempotent(self):
        import injury_risk as IR, player_sliders as PS
        pb=IR._variant({'players':[{'name':'Fixture','min':30.,'injury_status':'Questionable','injury_detail':{'detail':'hamstring strain'}}]},caps={'Fixture':28.11})
        with mock.patch.object(PS,'_ext',return_value={}),mock.patch.object(PS,'_log'):
            once=PS.apply(pb);twice=PS.apply(once)
        self.assertIs(once,twice);self.assertAlmostEqual(twice['players'][0]['min'],28.11,places=2)
    def test_healthy_player_unchanged(self):
        import player_sliders as PS
        with mock.patch.object(PS,'_ext',return_value={}),mock.patch.object(PS,'_log'):
            p=PS.apply({'players':[{'name':'Fixture','min':30.}]})['players'][0]
        self.assertEqual(p['min'],30.);self.assertNotIn('injury_minutes_haircut',p)


class SoccerLineupSlots(unittest.TestCase):
    def test_real_side_accepts_lineup_provenance_set_by_make_side(self):
        sys.path.insert(0,str(R/'soccer/micro'))
        import sc_engine as E
        self.assertIn('xi_source',E.Side.__slots__)
        s=E.Side()
        for source in ('confirmed_lineup','learned_dated_rates','fallback_not_learned'):
            s.xi_source=source
            self.assertEqual(s.xi_source,source)

if __name__=='__main__': unittest.main(verbosity=2)
