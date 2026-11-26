"""Offline regressions for the agent's review; run through verify_review.py write/network guard."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import ast
import copy
import json
import math
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from datetime import datetime, date, timezone, timedelta

ROOT = Path(__file__).resolve().parents[1]
WS = ROOT.parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'basketball/micro'), str(ROOT / 'soccer/micro')]
import line_bookie as LB
import roster_adjust as RA
import jgame as J


def extracted(path, names, namespace=None):
    tree = ast.parse(path.read_text('utf-8-sig'))
    body = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]
    ns = {} if namespace is None else namespace
    exec(compile(ast.Module(body=body, type_ignores=[]), str(path), 'exec'), ns)
    return ns


class RotationTests(unittest.TestCase):
    def setUp(self):
        self.p = {'name': 'Adem Bona', 'game_logs': [{'date': f'2026-11-0{i}', 'min': 13} for i in range(1, 6)]}
        self.row = {'name': 'Adem Bona', 'min': 40, 'gmin': 40}
        self.day = date(2026, 11, 6)

    def test_measured_season_not_high_blended_prior(self):
        self.assertEqual(RA.rotation_cap(self.row, self.p, self.day), 19)

    def test_listed_starter_does_not_skip_cap(self):
        RA.apply_rotation_cap(self.row, self.p, {'starter': {'Adem Bona': 'C'}}, self.day)
        self.assertEqual(self.row['min_cap'], 19)
        RA.cap_minutes([self.row])
        self.assertEqual(self.row['gmin'], 19)

    def test_high_override_not_evidence(self):
        RA.apply_rotation_cap(self.row, self.p, {'minutes_cap': {'Adem Bona': 40}}, self.day)
        self.assertEqual(self.row['min_cap'], 19)

    def test_tighter_override_still_holds(self):
        RA.apply_rotation_cap(self.row, self.p, {'minutes_cap': {'Adem Bona': 12}}, self.day)
        self.assertEqual(self.row['min_cap'], 12)

    def evidence(self):
        return {'id': 'official-role-1', 'kind': 'role', 'status': 'verified', 'game_date': '2026-11-06',
                'claim': 'Confirmed larger role with a 30 minute ceiling', 'minutes': 30,
                'sources': [{'url': 'https://example.test/official-report'}],
                'verify': {'roster_ok': True, 'age_h': 1, 'window_h': 24, 'sources': 1, 'trusted': True}}

    def test_dated_verified_role_can_lift(self):
        RA.apply_rotation_cap(self.row, self.p, {'rotation_cap_lift': {'Adem Bona': self.evidence()}}, self.day)
        self.assertEqual(self.row['min_cap'], 30)
        self.assertEqual(self.row['rotation_cap_lift_evidence']['id'], 'official-role-1')

    def test_stale_unverified_unsourced_and_wrong_day_cannot_lift(self):
        for key, value in [('status', 'unverified'), ('game_date', '2026-11-05'), ('sources', []), ('kind', 'lineup')]:
            e = self.evidence(); e[key] = value
            row = dict(self.row)
            RA.apply_rotation_cap(row, self.p, {'rotation_cap_lift': {'Adem Bona': e}}, self.day)
            self.assertEqual(row['min_cap'], 19, key)
        e = self.evidence(); e['verify']['age_h'] = 999
        RA.apply_rotation_cap(self.row, self.p, {'rotation_cap_lift': {'Adem Bona': e}}, self.day)
        self.assertEqual(self.row['min_cap'], 19)

    def test_loader_applies_cap_without_not_listed_guard(self):
        src = (ROOT / 'basketball/micro/jgame.py').read_text('utf-8')
        node = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == 'load_playbook')
        text = ast.get_source_segment(src, node)
        self.assertIn('RA.apply_rotation_cap(row, p, overrides=ovr, today=RA.GAME_DATE)', text)
        self.assertNotIn('and not listed', text)

    @lb_test_sandbox.needs('basketball/data/teams/sixers/players')
    def test_genuine_roster_bona_style_starter_rotation_target(self):
        # Genuine desk roster: replace one player's dated minute evidence, not player rates.
        pb = copy.deepcopy(J.load_playbook('sixers'))
        players = pb.get('players') or []
        self.assertTrue(players)
        bona = players[-1]  # genuine roster/rates; 13-minute L5 is a labeled Bona-style fixture
        evidence = dict(self.p, name=bona['name'])
        bona['min'] = 40
        RA.apply_rotation_cap(bona, evidence, {'starter': {bona['name']: 'C'}}, self.day)
        rows = J.build_rotation(players)
        found = next(p for p in rows if p['name'] == bona['name'])
        self.assertLessEqual(found['gmin'], 19)

    @lb_test_sandbox.needs('basketball/data/teams/sixers/players')
    def test_actual_loader_bona_style_starter_and_high_override_keep_cap(self):
        base = J.load_playbook('sixers')
        name = base['players'][-1]['name']
        original = RA.current_season_logs
        def logs(player, today=None):
            return self.p['game_logs'] if player.get('name') == name else original(player, today)
        with patch.object(RA, 'GAME_DATE', self.day), patch.object(RA, 'team_overrides', return_value={'starter':{name:'C'},'minutes_cap':{name:40}}), patch.object(RA, 'current_season_logs', side_effect=logs):
            pb=J.load_playbook('sixers')
        target=next(p for p in pb['players'] if p.get('name')==name)
        self.assertEqual(target['min_cap'],19)
        self.assertLessEqual(next(p for p in J.build_rotation(pb['players']) if p['name']==name)['gmin'],19)

    def test_game_date_string_and_no_future_evidence(self):
        p=copy.deepcopy(self.p);p['game_logs'] += [{'date':'2026-11-06','min':48},{'date':'2026-11-07','min':48}]
        self.assertEqual(RA.rotation_cap(self.row,p,today='2026-11-06'),19)
        RA.apply_rotation_cap(self.row,p,{},today='2026-11-06')
        self.assertEqual(self.row['min_cap'],19)


class CoachGateTests(unittest.TestCase):
    def test_status_not_ok_and_missing_are_failed(self):
        for result in [None, {}, {'ok': False}, {'ok': None}]:
            self.assertTrue(LB.coach_packet_status(result, enabled=True)['coach_failed'])

    def test_coach_off_is_not_failure(self):
        status = LB.coach_packet_status(None, enabled=False)
        self.assertEqual(status['coach_mode'], 'off')
        self.assertFalse(status['coach_failed'])
        self.assertIsNone(LB.coach_failure(status))

    def test_coach_ok_remains_ok(self):
        self.assertFalse(LB.coach_packet_status({'ok': True}, enabled=True)['coach_failed'])

    def test_gateway_failure_cannot_be_overwritten_by_proposal(self):
        pkt = {'game_key': 'nba:test', 'coach_mode': 'on', 'coach_failed': True}
        with patch.object(LB, 'sim_proposals_build', side_effect=AssertionError('must block before proposal')):
            out = LB.chair_gateway_evaluate(pkt)
        self.assertEqual(out['decision'], 'BLOCKED')
        self.assertEqual(out['execution_readiness']['status'], 'coach_failed')
        self.assertFalse(out['order_authorized'])
        self.assertIn('coach_failed', out['block'])

    def test_legacy_not_ok_layer_blocks_both_sports(self):
        for sport, key in [('nba', 'coached_game'), ('soccer', 'coached_match')]:
            out = LB.chair_gateway_evaluate({'game_key': sport + ':test', key: {'ok': False}})
            self.assertEqual(out['decision'], 'BLOCKED')
            self.assertEqual(LB.execution_evaluate({'game_key': sport + ':test', key: {'ok': False}})['status'], 'coach_failed')

    def test_failed_gateway_is_audited_in_sandbox(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)/'packet.json'; log = Path(td)/'decisions.jsonl'
            p.write_text(json.dumps({'game_key': 'nba:test', 'coach_failed': True}))
            out = LB.chair_gateway_run(p, log_path=log)
            self.assertEqual(out['decision'], 'BLOCKED')
            self.assertTrue(json.loads(log.read_text())['coach_failed'])

    def test_nba_sender_surfaces_failed_no_throw(self):
        import gameflow as GF
        with tempfile.TemporaryDirectory() as td, patch.object(LB.P, 'inbox', Path(td)), patch.object(LB, 'coach_mode_on', return_value=True), patch.object(LB.prediction_lock, 'persist', return_value={'sha256': 'test'}), patch.object(GF, '_odds', return_value={}), patch.object(GF, '_autopsy_line', return_value=None), patch.object(LB.bookie_packet, 'attach', return_value=None):
            path = GF.send_to_agent({'away_abbr': 'NYK', 'home_abbr': 'BOS'}, {'ok': False, 'error': 'offline fixture'})
            pkt = json.loads(Path(path).read_text())
            self.assertTrue(pkt['coach_failed'])
            self.assertEqual(next(iter(pkt)), 'readiness_card')
            self.assertEqual(pkt['readiness_card']['coach'], 'failed')
            self.assertEqual(LB.chair_gateway_evaluate(dict(pkt, game_key='nba:test'))['decision'], 'BLOCKED')

    def test_soccer_sender_surfaces_failed_no_throw(self):
        import sc_flow as SF
        pkt = {'league': 'eng.1', 'date': '2026-11-06', 'home': 'arsenal', 'away': 'chelsea', 'home_name': 'Arsenal', 'away_name': 'Chelsea', 'home_abbr': 'ARS', 'away_abbr': 'CHE',
               'sim': {'sims': 1, 'home_win': .4, 'draw': .2, 'away_win': .4, 'mean': {'home_goals': 1, 'away_goals': 1, 'home_xg': 1, 'away_xg': 1}, 'btts': .5, 'over25': .4, 'top_scores': []}}
        with tempfile.TemporaryDirectory() as td, patch.object(SF, 'agent_inbox', return_value=Path(td)), patch.object(LB, 'coach_mode_on', return_value=True), patch.object(LB.prediction_lock, 'persist_soccer', return_value={}), patch.object(SF, '_trim_mc', return_value={'players': {}}), patch.object(SF, '_consensus', return_value={}), patch.object(SF, '_coach_first', side_effect=lambda p,c,b:b), patch.object(LB.bookie_packet, 'attach', return_value=None):
            path = SF.send_to_agent(pkt, {'ok': False}, market=False)
            body = json.loads(Path(path).read_text())
            self.assertTrue(body['coach_failed'])
            self.assertEqual(next(iter(body)), 'readiness_card')
            self.assertEqual(body['bet_probability_layer'], 'raw_mc')
            self.assertIn('soccer_totals_context', body)

    def test_nested_side_failure_not_masked_by_top_ok(self):
        for key in ('coaches','coaching'):
            co={'ok':True,key:{'home':{'ok':False},'away':{'ok':True}}}
            self.assertTrue(LB.coach_packet_status(co,enabled=True)['coach_failed'])
        self.assertTrue(LB.coach_packet_status({'ok':True,'coach_failures':{'home':'neutral-on-error'}},enabled=True)['coach_failed'])

    def test_successful_fallback_is_not_failed_attempt_history(self):
        co={'ok':True,'coaches':{'home':{'ok':True,'fallback':{'from':'primary','to':'allowed-fallback'}}},'calls':[{'ok':False},{'ok':True}]}
        self.assertFalse(LB.coach_packet_status(co,enabled=True)['coach_failed'])

    def test_legacy_neutral_on_failure_packet_blocks(self):
        # no raw MC in the packet: still blocks (2026-11-13 policy)
        pkt={'game_key':'nba:test','coached_game':{'ok':True,'coach_failures':{'home':'failed, neutral used'}}}
        self.assertEqual(LB.chair_gateway_evaluate(pkt)['status'],'coach_failed')

    def test_legacy_neutral_on_failure_with_raw_mc_falls_back(self):
        pkt={'game_key':'nba:test','sims':1000,'coached_game':{'ok':True,'coach_failures':{'home':'failed, neutral used'}}}
        self.assertNotEqual(LB.chair_gateway_evaluate(pkt)['status'],'coach_failed')
        st=LB.coach_failure_state(pkt)
        self.assertTrue(st['failed']);self.assertFalse(st['blocks']);self.assertEqual(st['use_minutes'],'raw_mc')
        self.assertEqual(st['reliability'],'UNRELIABLE');self.assertEqual(st['label'],LB.COACH_FALLBACK_LABEL)


class GradeTests(unittest.TestCase):
    def fixture(self):
        return {'game_key': 'nba:test', 'box_home': [{'name':'x','pm':4}], 'box_away': [], 'coached_mc': {'box_home': [{'name':'x','pm':1}]}, 'coached_game': {'lines_home': [{'name':'x','pm':8}]}}

    def test_pm_pending_until_final(self):
        g = LB.plusminus_grade(self.fixture(), {'home':[{'name':'x','pm':-2}]})
        self.assertEqual(g['status'],'pending');self.assertFalse(g['layers'])

    def test_pm_signed_errors_mae_rmse_separate_layers(self):
        g=LB.plusminus_grade(self.fixture(), {'home':[{'name':'x','pm':-2}]}, completed=True)
        self.assertEqual(g['status'],'graded')
        self.assertEqual(g['layers']['raw_mc']['bias_actual_minus_model'],-6)
        self.assertEqual(g['layers']['raw_mc']['mae'],6)
        self.assertEqual(g['layers']['coached_mc']['rmse'],3)
        self.assertEqual(g['layers']['one_coached_game']['mae'],10)
        self.assertTrue(g['layers']['one_coached_game']['illustration_only'])
        self.assertEqual(g['automatic_dial_weight'],0)

    def test_legacy_actual_signed_pm_alias_is_graded_not_lost(self):
        for key in ('+/-','plusMinus','plus_minus'):
            grade=LB.plusminus_grade(self.fixture(),{'home':[{'name':'x',key:'-2'}]},completed=True)
            self.assertEqual(grade['layers']['raw_mc']['mae'],6)

    def test_legacy_sign_censored_actuals_never_validate_dial(self):
        grade=LB.plusminus_grade(self.fixture(),{'home':[{'name':'x','+/-':2}]},completed=True)
        self.assertEqual(grade['status'],'legacy_truth_unverified')
        self.assertIn('discarded negatives',grade['truth_warning'])
        scoreboard=LB.plusminus_scoreboard([{'sport':'nba','game_key':'nba:legacy','plusminus_grade':grade}])
        self.assertEqual(scoreboard['graded_games'],0)
        self.assertEqual(scoreboard['legacy_truth_unverified_games'],1)
        self.assertEqual(scoreboard['layers']['raw_mc']['n'],0)
        self.assertIsNone(scoreboard['layers']['raw_mc']['mae'])
        self.assertEqual(scoreboard['automatic_dial_weight'],0)

    def test_pm_missing_dnp_nonfinite_are_not_zero(self):
        for actual in [{'name':'x'}, {'name':'x','pm':None}, {'name':'x','pm':float('nan')}, {'name':'x','pm':3,'dnp':True}]:
            g=LB.plusminus_grade(self.fixture(), {'home':[actual]}, completed=True)
            self.assertEqual(g['status'],'missing_pm')
            self.assertIsNone(g['layers']['raw_mc']['mae'])

    def test_autopsy_attach_wires_grade(self):
        out=LB.attach_analysis({}, self.fixture(), {'completed':True,'box':{'home':[{'name':'x','pm':-2}]}}, [])
        self.assertEqual(out['plusminus_grade']['layers']['raw_mc']['mae'],6)

    def test_scoreboard_dedup_and_zero_dial(self):
        grade=LB.plusminus_grade(self.fixture(), {'home':[{'name':'x','pm':-2}]}, completed=True)
        row={'sport':'nba','game_key':'nba:test','plusminus_grade':grade}
        out=LB.plusminus_scoreboard([row,row,{'sport':'soccer','game_key':'soccer:1','plusminus_grade':grade}])
        self.assertEqual(out['settled_games'],1)
        self.assertEqual(out['layers']['raw_mc']['n'],1)
        self.assertEqual(out['automatic_dial_weight'],0)
        self.assertFalse(out['tuning_authorized'])

    def test_adapter_and_scoreboard_build_wire_grade(self):
        a={'game_key':'nba:test','sim_vs_actual':{'final':{'home':101,'away':99}},'plusminus_grade':{'status':'missing_pm','layers':{}}}
        row=LB.adapt(a,'autopsy_nba_test.json')
        self.assertEqual(row['plusminus_grade']['status'],'missing_pm')
        self.assertIn("sb['plusminus'] = plusminus_scoreboard(rows)", (ROOT/'line_bookie.py').read_text('utf-8'))

    def test_archived_autopsy_rows_grade_without_original_packet(self):
        a={'game_key':'nba:archived','sim_vs_actual':{'final':{'home':101,'away':99}},
           'players_sim_vs_actual':[{'name':'x','side':'home','sim':{'pm':4},'coached':{'pm':1},'actual':{'pm':-2}}]}
        out=LB.plusminus_grade_from_autopsy(a,{'coached_game':None,'coached_mc':None})
        self.assertEqual(out['status'],'graded')
        self.assertEqual(out['layers']['raw_mc']['mae'],6)
        self.assertEqual(out['layers']['one_coached_game']['mae'],3)
        self.assertEqual(out['layers']['coached_mc']['n'],0)

    def test_scoreboard_serialization_contains_separate_pm(self):
        grade=LB.plusminus_grade(self.fixture(),{'home':[{'name':'x','pm':-2}]},completed=True)
        rows=[{'sport':'nba','game_key':'nba:test','plusminus_grade':grade}]
        with tempfile.TemporaryDirectory() as td:
            dest=Path(td)/'scoreboard.json'
            LB.model_scoreboard__wj(dest,{'plusminus':LB.plusminus_scoreboard(rows)})
            self.assertEqual(json.loads(dest.read_text())['plusminus']['layers']['raw_mc']['mae'],6)


class BusAndContractTests(unittest.TestCase):
    def hbns(self):
        return extracted(WS/'bots/sub-bots/heartbeat_writer.py', {'summarize_line_bookie_inbox','line_bookie_rotation_line'}, {'os':os,'json':json,'WORKSPACE':str(WS),'_age_str':lambda t:'1m'})

    def test_owned_bus_count_ignores_tmp_weather_autopsy(self):
        with tempfile.TemporaryDirectory() as td:
            d=Path(td)
            for name,pkt in {'nba':{'kind':'game_package','sector':'basketball'}, 'soccer':{'kind':'packet_update','game_key':'soccer:test'}, 'wx':{'kind':'game_package','sector':'weather'},'autopsy':{'kind':'autopsy','game_key':'nba:done'}}.items():
                (d/(name+'.json')).write_text(json.dumps(pkt))
            (d/'partial.tmp').write_text('{}');(d/'bad.json').write_text('{')
            before={p.name:p.read_bytes() for p in d.iterdir()}
            ns=self.hbns();out=ns['summarize_line_bookie_inbox'](str(d))
            self.assertEqual((out['count'],out['invalid']),(2,1))
            self.assertIn('2 sports packets waiting',ns['line_bookie_rotation_line'](out))
            self.assertEqual(before,{p.name:p.read_bytes() for p in d.iterdir()})

    def test_owned_bus_error_unknown_not_empty(self):
        out=self.hbns()['summarize_line_bookie_inbox'](r'Z:\not_present\line_bookie')
        self.assertIsNone(out['count'])

    def test_pointer_before_cap_and_not_shared_copy(self):
        source=(WS/'bots/sub-bots/heartbeat_writer.py').read_text('utf-8')
        self.assertLess(source.index('L.append(line_bookie_rotation_line())'),source.index('if len(text) > HEARTBEAT_HARD_CAP'))
        ns=self.hbns();self.assertIn('read-only; never move or edit them',ns['line_bookie_rotation_line']({'count':1}))

    def test_all_heartbeat_readers_use_owned_path(self):
        self.assertEqual(LB._HB,ROOT/'logs/line_bookie_heartbeat.json');self.assertEqual(LB._HB_FILE,LB._HB)
        for name,ns in [('security_warden.py',{'os':os,'LINE_BOOKIE_DIR':str(ROOT),'BOT_LOGS':'legacy','HEARTBEAT_FILE_ALIASES_WARDEN':{}}),('code_tuner.py',{'os':os,'BOTS_DIR':str(WS/'bots'),'BOT_LOGS':'legacy','HEARTBEAT_FILE_ALIASES':{}})]:
            f=extracted(WS/'bots'/'sub-bots'/name,{'_resolve_bot_heartbeat_path'},ns)['_resolve_bot_heartbeat_path']
            self.assertEqual(Path(f('line_bookie')),ROOT/'logs/line_bookie_heartbeat.json')
            self.assertEqual(Path(f('other')),Path('legacy/other_heartbeat.json'))

    def test_stale_lock_reclaimed_and_live_lock_refused_no_loop(self):
        import psutil
        with tempfile.TemporaryDirectory() as td, patch.object(LB,'LOGS',Path(td)),patch.object(LB,'LOCK',Path(td)/'cadence.lock'):
            LB.LOCK.write_text('37632')
            with patch.object(psutil,'pid_exists',return_value=False):self.assertTrue(LB._lock())
            self.assertEqual(LB.LOCK.read_text(),str(os.getpid()))
            with patch.object(psutil,'pid_exists',return_value=True):self.assertFalse(LB._lock())

    def test_manifest_lanes_guards_and_archive_exclusion(self):
        m=json.loads((ROOT/'app_manifest.json').read_text())
        self.assertEqual(set(m['lanes']),{'nba','soccer','weather'})
        self.assertIn('baseball',m['non_lanes']);self.assertFalse(m['kill_switch']['required_default'])
        self.assertIn('comms/done/**',m['packaging']['exclude'])
        self.assertEqual(m['heartbeat']['path'],'logs/line_bookie_heartbeat.json')
        self.assertEqual(m['host_integration'],'untested')
        self.assertEqual(m['entry']['headless'],['python','line_bookie.py','--headless'])
        self.assertIn('XAI_API_KEY',m['environment']['credential_names'])

    def test_live_skills_no_dead_commands_and_coverage_precedes_fallback(self):
        p=WS/'skills/betting-machine/SKILL.md';s=p.read_text('utf-8')
        self.assertNotIn('python chair_gateway.py',s);self.assertNotIn('python leg_pool.py',s)
        self.assertIn('python line_bookie.py chair-gateway',s)
        self.assertIn('python line_bookie.py leg-pool',s)
        self.assertLess(s.index('## GOVERNING SPORTS COVERAGE RULE'),s.index('## ALWAYS A BET'))
        self.assertNotIn('T-45',s);self.assertIn('T-105',s);self.assertIn('coverage_block',s)

    def test_stub_and_receipt_template_real_paths(self):
        s=(WS/'skills/line-bookie/SKILL.md').read_text('utf-8')
        self.assertIn('bots/line bookie/AGENT_INTERFACE.md',s);self.assertNotIn('docs/AGENT_INTERFACE.md',s)
        s=(ROOT/'config/comms.json').read_text('utf-8')
        self.assertIn('receipt_<id>.json',s);self.assertNotIn('<bot> - receipt_<id>.json',s)

    def test_quarter_half_null_never_priced(self):
        for tk in ['KXNBA1H-TEST','KXNBA1Q-TEST']:
            pkt={'game_key':'nba:test','lines':[{'ticker':tk,'status':'active','sim_p':None,'kalshi_bid':40,'kalshi_ask':42}]}
            unmatched={'unmatched_markets':[{'ticker':tk,'sim_p':.99}]}
            LB.unmatched(unmatched, {'lane':'nba'}, None)
            self.assertIsNone(unmatched['unmatched_markets'][0]['sim_p'])
            self.assertEqual(unmatched['unmatched_sim']['priced'],0)
            out=LB.review(pkt)
            self.assertFalse(out['singles']);self.assertFalse(out['combo_reviews'])
            self.assertEqual(out['status'],'blocked')
            self.assertEqual(out['hard_blocks'][0]['reason'],'missing_or_invalid_sim_probability')

    def test_soccer_schedule_exact(self):
        tip=datetime(2026,11,10,18,tzinfo=timezone.utc)
        cfg={'lead':60,'soccer_lead':75,'recheck':90,'warm':180}
        schedule={step:at for step,at,deadline in LB.schedule({'lane':'soccer','tip':tip},cfg)}
        self.assertEqual(schedule['packet'],tip-timedelta(minutes=75));self.assertEqual(schedule['sims'],tip-timedelta(minutes=105))

    def test_tuner_canonical_surface_and_clean_receipt_feed(self):
        path=WS/'bots/sub-bots/code_tuner.py';src=path.read_text('utf-8');tree=ast.parse(src)
        surface=next(ast.literal_eval(n.value) for n in tree.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='LINE_BOOKIE_SURFACE' for t in n.targets))
        self.assertEqual(surface['entry'],['line_bookie.py','kalshi_client/'])
        self.assertIn('comms\\relay\\receipt_<id>.json',surface['logs'])
        self.assertNotIn('Review order_intake.py',src)
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);(root/'comms/relay').mkdir(parents=True)
            (root/'comms/relay/receipt_new.json').write_text(json.dumps({'status':'rejected','reason':'test-only'}))
            ns={'os':os,'hashlib':__import__('hashlib'),'datetime':datetime,'EST':timezone.utc,'LB_DIR':str(root),'BOTS_DIR':str(root.parent),'LINE_BOOKIE_SURFACE':surface,'_lb_jsonl':lambda p:[],'load_json':lambda p,d:json.loads(Path(p).read_text()),'_short_ts':lambda:'fixture','_now_iso':lambda:'now'}
            funcs=extracted(path,{'build_line_bookie_patch_requests','_lb_section_lines'},ns)
            state={};rows=funcs['build_line_bookie_patch_requests'](state)
            self.assertEqual(len(rows),1);self.assertIn('receipt_new.json',state['receipt_files'])
            self.assertIn('line_bookie.py order-intake',rows[0]['proposed_change'])



class SoccerBiasTests(unittest.TestCase):
    @lb_test_sandbox.needs('state/extra_patterns/soccer_mismatch_backtest.json')
    def test_bias_context_exact_evidence_and_no_offset(self):
        with patch.dict(os.environ,{'LB_ROOT':str(ROOT)}):ctx=LB.soccer_total_bias_context()
        metric=json.loads((ROOT/'state/extra_patterns/soccer_mismatch_backtest.json').read_text(encoding='utf-8-sig'))['patterns']['soccer:sports:sim_total_goals:all:after_mismatch']
        self.assertEqual(ctx['status'],'measured_historical_context');self.assertEqual(ctx['n'],metric['n'])
        self.assertAlmostEqual(ctx['actual_minus_model_goals'],metric['mean_err'])
        self.assertEqual(ctx['historical_reference']['n'],404)
        self.assertAlmostEqual(ctx['historical_reference']['mean_err'],.246)
        self.assertEqual(ctx['automatic_adjustment'],0)
        self.assertIn('not a per-match correction',ctx['note'])

    def test_missing_bias_source_unknown(self):
        with tempfile.TemporaryDirectory() as td,patch.dict(os.environ,{'LB_ROOT':td}):ctx=LB.soccer_total_bias_context()
        self.assertEqual(ctx['status'],'unknown');self.assertEqual(ctx['automatic_adjustment'],0)

    @lb_test_sandbox.needs('state/extra_patterns/soccer_mismatch_backtest.json')
    def test_coach_render_contains_reasoning_note(self):
        import sc_coach as SC
        c={'lines':dict(match='match',rules='rules',sim='sim',context='context',xi='xi',bench='bench',opp='opp',staff=[])}
        with patch.dict(os.environ,{'LB_ROOT':str(ROOT)}):text=SC.render(c)
        self.assertIn('SOCCER TOTALS CONTEXT',text);self.assertIn('+0.246',text)
        self.assertIn('soccer_mismatch_backtest.json',text)

    def test_chair_has_explicit_soccer_reasoning_point(self):
        with patch.dict(os.environ,{'LB_ROOT':str(ROOT)}):out=LB.chair_gateway_evaluate({'game_key':'soccer:fixture'})
        self.assertIn('soccer_totals_context',out);self.assertEqual(out['soccer_totals_context']['automatic_adjustment'],0)
        s=(WS/'skills/betting-machine/SKILL.md').read_text('utf-8')
        self.assertIn('actual-minus-model +0.246',s)

    def test_existing_nightly_refit_is_disclosed_not_silently_changed(self):
        path=ROOT/'soccer/micro/sc_autopsy.py'
        ns=extracted(path,{'_refit_on'},{'C':SimpleNamespace(settings=lambda:{})})
        self.assertTrue(ns['_refit_on']())
        self.assertIn('goal_scale_nightly_refit',(ROOT/'AGENT_INTERFACE.md').read_text('utf-8'))
        self.assertTrue(json.loads((ROOT/'app_manifest.json').read_text())['prestart_decisions'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
