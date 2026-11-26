"""2026-11-13 review fixes (owner: fix what is wrong). Offline only: every Kalshi read/write is mocked.
No network, no orders, no keys, no loops."""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401
import json, os, sys, tempfile, threading, time, unittest
from pathlib import Path
from unittest import mock
R = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(R))
sys.path.insert(0, str(R / 'basketball/micro'))
import line_bookie as LB  # noqa: E402


def _real_kalshi():
    """The real kalshi_client.client / orders, even when an earlier suite module installed a fake
    kalshi_client package in sys.modules (test_live_eligibility and others do). Nothing here touches the network."""
    import importlib
    cur = sys.modules.get('kalshi_client')
    if cur is not None and getattr(cur, '__file__', None):
        return importlib.import_module('kalshi_client.client'), importlib.import_module('kalshi_client.orders')
    saved = {k: sys.modules.pop(k) for k in list(sys.modules) if k == 'kalshi_client' or k.startswith('kalshi_client.')}
    try:
        return importlib.import_module('kalshi_client.client'), importlib.import_module('kalshi_client.orders')
    finally:
        for k in [k for k in sys.modules if k == 'kalshi_client' or k.startswith('kalshi_client.')]:
            sys.modules.pop(k, None)
        sys.modules.update(saved)


KC, KO = _real_kalshi()


class FakeK:
    """Mocked Kalshi reads. orders / historical / fills / positions per ticker; fail = tickers whose reads raise."""
    def __init__(self, orders=None, hist=None, fills=None, pos=None, fail=()):
        self.o, self.h, self.f, self.p, self.fail = orders or {}, hist or {}, fills or {}, pos or {}, set(fail)
        self.calls = []

    def get(self, path, params=None, signed=True):
        params = params or {}
        tk = params.get('ticker')
        self.calls.append((path, dict(params)))
        if tk in self.fail:
            raise KC.KalshiError('mock read failed')
        if path == '/portfolio/orders':
            return {'orders': self.o.get(tk, []), 'cursor': None}
        if path == '/historical/orders':
            return {'orders': self.h.get(tk, []), 'cursor': None}
        if path == '/portfolio/fills':
            return {'fills': self.f.get(tk, []), 'cursor': None}
        if path == '/portfolio/positions':
            return {'market_positions': [{'ticker': tk, 'position': self.p.get(tk, 0)}]}
        raise AssertionError(f'unexpected GET {path}')


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='lb-1113-')
        self.d = Path(self.tmp.name)
        self.patches = [mock.patch.object(KC, '_kalshi_log_dir', return_value=self.d),
                        mock.patch.object(KC, 'LOG_DIR', self.d),
                        mock.patch.object(KO, 'RECONCILE_WAIT_S', 0),
                        mock.patch.object(KC, 'post', side_effect=AssertionError('no POST unless the test allows it')),
                        mock.patch.object(LB, 'orders', KO)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def rows(self, name='agent_exec.jsonl'):
        p = self.d / name
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


class ReconcileTests(Base):
    def test_historical_orders_fallback_finds_archived_order(self):
        KO._ledger_put('p1', kind='single', ticker='T1', client_order_id='c1', baseline_position=0, state='outcome_unknown')
        fk = FakeK(hist={'T1': [{'client_order_id': 'c1', 'order_id': 'o1', 'status': 'executed'}]})
        with mock.patch.object(KC, 'get', fk.get):
            rc = KO.reconcile('p1')
        self.assertIs(rc['landed'], True)
        self.assertTrue(rc['order']['from_historical'])
        self.assertIn('/historical/orders', [c[0] for c in fk.calls])

    def test_fills_matched_by_order_id_not_client_order_id(self):
        KO._ledger_put('p2', kind='single', ticker='T2', client_order_id='c2', order_id='o2', baseline_position=0, state='sending')
        fk = FakeK(fills={'T2': [{'order_id': 'other'}, {'order_id': 'o2', 'count': 1}]})
        with mock.patch.object(KC, 'get', fk.get):
            rc = KO.reconcile('p2')
        self.assertIs(rc['landed'], True)
        self.assertTrue(rc['order']['from_fill'])

    def test_fills_skipped_without_order_id_and_position_decides(self):
        KO._ledger_put('p3', kind='single', ticker='T3', client_order_id='c3', baseline_position=0, state='sending')
        fk = FakeK(fills={'T3': [{'order_id': 'x'}]}, pos={'T3': 2})
        with mock.patch.object(KC, 'get', fk.get):
            rc = KO.reconcile('p3')
        self.assertIsNone(rc['landed'])              # position moved, no matching id -> unknown, never "clear"
        self.assertNotIn('/portfolio/fills', [c[0] for c in fk.calls])

    def test_all_reads_clean_is_clear(self):
        KO._ledger_put('p4', kind='single', ticker='T4', client_order_id='c4', baseline_position=1, state='sending')
        with mock.patch.object(KC, 'get', FakeK(pos={'T4': 1}).get):
            self.assertIs(KO.reconcile('p4')['landed'], False)


class BootRecoveryTests(Base):
    def test_recover_unfinished_landed_clear_unknown_and_live(self):
        KO._ledger_put('a', kind='single', ticker='TA', client_order_id='ca', baseline_position=0, state='sending', pid=999991)
        KO._ledger_put('b', kind='single', ticker='TB', client_order_id='cb', baseline_position=0, state='outcome_unknown', pid=999992)
        KO._ledger_put('c', kind='single', ticker='TC', client_order_id='cc', baseline_position=0, state='unknown', pid=999993)
        KO._ledger_put('d', kind='single', ticker='TD', client_order_id='cd', baseline_position=0, state='sending', pid=999994)
        KO._ledger_put('e', kind='single', ticker='TE', client_order_id='ce', state='landed', pid=999995)
        fk = FakeK(orders={'TA': [{'client_order_id': 'ca', 'order_id': 'oa', 'status': 'resting'}]}, fail={'TC'})
        with mock.patch.object(KC, 'get', fk.get), mock.patch.object(KO, '_pid_alive', side_effect=lambda pid: int(pid) == 999994):
            res = KO.recover_unfinished()
        self.assertEqual(res['landed'], ['a']); self.assertEqual(res['clear'], ['b'])
        self.assertEqual([u['packet_id'] for u in res['unknown']], ['c']); self.assertEqual(res['skipped_live'], ['d'])
        self.assertEqual(KO.ledger_get('a')['state'], 'landed'); self.assertEqual(KO.ledger_get('a')['order_id'], 'oa')
        self.assertEqual(KO.ledger_get('b')['state'], 'clear'); self.assertEqual(KO.ledger_get('c')['state'], 'unknown')
        self.assertEqual(KO.ledger_get('d')['state'], 'sending'); self.assertEqual(KO.ledger_get('e')['state'], 'landed')
        outs = [r['outcome'] for r in self.rows()]
        self.assertIn('boot_reconciled_landed', outs); self.assertIn('boot_reconciled_clear', outs); self.assertIn('boot_reconcile_failed', outs)

    def test_own_pid_row_is_a_recycled_pid_and_is_reconciled(self):
        KO._ledger_put('own', kind='single', ticker='TO', client_order_id='co', baseline_position=0, state='sending', pid=os.getpid())
        with mock.patch.object(KC, 'get', FakeK().get):
            res = KO.recover_unfinished()
        self.assertEqual(res['clear'], ['own'])

    def test_lb_boot_recovery_raises_critical_on_unknown(self):
        fake = {'checked': 1, 'landed': [], 'clear': [], 'unknown': [{'packet_id': 'z', 'error': 'x', 'client_order_id': 'cz', 'ticker': 'TZ'}], 'skipped_live': []}
        with mock.patch.object(LB.orders, 'recover_unfinished', return_value=fake), mock.patch.object(LB, 'lb_anomaly') as an:
            LB.lb_recover_orders()
        self.assertEqual(an.call_args[0][0], 'order_outcome_unknown'); self.assertEqual(an.call_args[0][1], 'critical')
        with mock.patch.object(LB.orders, 'recover_unfinished', side_effect=RuntimeError('boom')), mock.patch.object(LB, 'lb_anomaly') as an:
            self.assertIsNone(LB.lb_recover_orders())
        self.assertEqual(an.call_args[0][0], 'order_recovery_failed')


class ClaimTakeoverTests(Base):
    def setUp(self):
        super().setUp()
        self.ids = self.d / 'intake' / 'ids.json'
        self.pp = mock.patch.object(LB, '_intake_ids_path', return_value=self.ids); self.pp.start()
        (self.ids.parent / 'claims').mkdir(parents=True)

    def tearDown(self):
        self.pp.stop(); super().tearDown()

    def claim(self, k, pid, rid):
        (self.ids.parent / 'claims' / f'{k}.claim').write_text(f'{pid} 2026-11-13T10:00:00 {rid}')

    def test_live_owner_or_other_request_stays_duplicate(self):
        self.claim('k1', 4242, 'r1')
        with mock.patch.object(LB, '_pid_is_lb', return_value=True):
            self.assertIsNone(LB._claim_dead_recover('k1', 'r1'))
        with mock.patch.object(LB, '_pid_is_lb', return_value=False):
            self.assertIsNone(LB._claim_dead_recover('k1', 'other'))

    def test_dead_owner_landed_unknown_and_clear(self):
        with mock.patch.object(LB, '_pid_is_lb', return_value=False), mock.patch.object(LB, 'lb_warn'):
            self.claim('k2', 4242, 'r2')
            KO._ledger_put('r2', kind='single', ticker='T2', client_order_id='c2', baseline_position=0, state='sending')
            with mock.patch.object(KC, 'get', FakeK(orders={'T2': [{'client_order_id': 'c2', 'order_id': 'o2'}]}).get):
                self.assertEqual(LB._claim_dead_recover('k2', 'r2')[0], 'landed')
            self.claim('k3', 4242, 'r3')
            KO._ledger_put('r3', kind='single', ticker='T3', client_order_id='c3', baseline_position=0, state='sending')
            with mock.patch.object(KC, 'get', FakeK(fail={'T3'}).get):
                self.assertEqual(LB._claim_dead_recover('k3', 'r3')[0], 'unknown')
            self.claim('k4', 4242, 'r4')
            KO._ledger_put('r4', kind='single', ticker='T4', client_order_id='c4', baseline_position=0, state='sending')
            with mock.patch.object(KC, 'get', FakeK().get):
                self.assertEqual(LB._claim_dead_recover('k4', 'r4')[0], 'take')
            self.assertEqual(LB._claim_info('k4')[0], os.getpid())
            self.assertEqual(KO.ledger_get('r4')['state'], 'clear')


class AgentWriteAheadTests(Base):
    def test_sending_row_written_before_post(self):
        seen = {}
        def post(path, body):
            seen['rows'] = [r['outcome'] for r in self.rows()]
            return {'order': {'order_id': 'o9', 'status': 'resting', 'client_order_id': body['client_order_id']}}
        pkt = {'packet_id': 'wa1', 'decision': 'BET', 'kind': 'single', 'ticker': 'TW', 'side': 'yes', 'max_price_cents': 40, 'qty': 1}
        with mock.patch.object(KO, 'agent_enabled', return_value=True), mock.patch.object(KO, 'validate_packet', return_value=None), \
                mock.patch.object(KO, '_fund', return_value={'ok': True}), mock.patch.object(KO, '_baseline', return_value=0.0), \
                mock.patch.object(KC, 'post', side_effect=post), \
                mock.patch.object(KO, '_grant_covers', return_value=True):   # public build: the user confirmed this ticket
            r = KO.place_agent(pkt)
        self.assertTrue(r['ok']); self.assertIn('sending', seen['rows'])
        self.assertEqual([x['outcome'] for x in self.rows()][-1], 'sent')
        self.assertEqual(KO.ledger_get('wa1')['pid'], os.getpid())


class MenuOrderTests(Base):
    def _place(self, post, fk):
        with mock.patch.dict(os.environ, {'LB_ORDERS_LOCK': '0'}), mock.patch.object(KO, '_fund', return_value={'ok': True}), \
                mock.patch.object(KO, '_baseline', return_value=0.0), mock.patch.object(KC, 'post', side_effect=post), \
                mock.patch.object(KC, 'get', fk.get), \
                mock.patch.object(KO._confirm, 'active_grant', return_value={'fp': {}}):   # public build: user typed the code
            return KO.place('TM', 'yes', 30, 2, confirm=lambda t: True)

    def test_unknown_outcome_reconciled_landed(self):
        sent = []
        def post(path, body):
            sent.append(body['client_order_id']); raise KC.KalshiOutcomeUnknown('timeout')
        fk = FakeK()
        fk.o['TM'] = []
        orig = fk.get
        def get(path, params=None, signed=True):     # the order surfaces on the reconcile read
            if path == '/portfolio/orders':
                return {'orders': [{'client_order_id': sent[-1], 'order_id': 'om', 'status': 'resting'}]}
            return orig(path, params)
        fk.get = get
        r = self._place(post, fk)
        self.assertTrue(r['ok']); self.assertEqual(r['reconciled'], 'landed')

    def test_clear_then_retry_reuses_client_order_id_and_unknown_refuses(self):
        sent = []
        def post_unknown(path, body):
            sent.append(body['client_order_id']); raise KC.KalshiOutcomeUnknown('timeout')
        r1 = self._place(post_unknown, FakeK())
        self.assertFalse(r1['ok']); self.assertEqual(r1['reconciled'], 'clear')
        def post_ok(path, body):
            sent.append(body['client_order_id']); return {'order': {'order_id': 'ok', 'status': 'resting'}}
        r2 = self._place(post_ok, FakeK())
        self.assertTrue(r2['ok']); self.assertEqual(sent[0], sent[1])     # same ticket, same id
        # an unconfirmable prior identical ticket refuses (no POST at all)
        KO._ledger_put('menu:zz', kind='single', source='menu', ticker='TM', side='yes', action='buy', client_order_id='zz',
                       limit_price_cents=30, count=2, baseline_position=0, state='unknown')
        r3 = self._place(AssertionError('must not POST'), FakeK(fail={'TM'}))
        self.assertFalse(r3['ok']); self.assertIn('not resending', r3['reason'])

    def test_keypress_still_required(self):
        with mock.patch.dict(os.environ, {'LB_ORDERS_LOCK': '0'}):
            self.assertFalse(KO.place('TM', 'yes', 30, 1)['ok'])
            self.assertEqual(KO.place('TM', 'yes', 30, 1, confirm=lambda t: False)['reason'], 'declined')


class CoachDeadlineTests(unittest.TestCase):
    def test_pregame_past_deadline_makes_no_call(self):
        import coach_brief as CB
        with mock.patch.object(CB, 'call_model', side_effect=AssertionError('no call past the deadline')), mock.patch.object(CB, 'render', lambda c: 'brief'), \
                mock.patch.dict(os.environ, {'KALSHI_COACH_MEMORY': '0'}):
            r = CB.pregame({'ya': 'WAS', 'you': 'wizards', 'names': ['A B']}, 'mistral:mistral', 'mistral', 'home',
                           model='mistral-large-latest', seat={'provider': 'mistral', 'model': 'mistral-large-latest'},
                           timeout=60, deadline=time.time() - 1)
        self.assertFalse(r['ok']); self.assertTrue(r['deadline_reached'])
        self.assertIn('deadline', r['error'])

    def test_pregame_timeout_capped_by_deadline(self):
        import coach_brief as CB
        seen = {}
        def fake(provider, system, user, model=None, temperature=0.2, timeout=None, seat=None):
            seen['timeout'] = timeout
            raise RuntimeError('mock provider down')
        with mock.patch.object(CB, 'call_model', side_effect=fake), mock.patch.object(CB, 'render', lambda c: 'brief'), mock.patch.dict(os.environ, {'KALSHI_COACH_MEMORY': '0', 'KALSHI_COACH_FALLBACK': '0'}):
            CB.pregame({'ya': 'WAS', 'you': 'wizards', 'names': ['A B']}, 'mistral:mistral', 'mistral', 'home',
                       model='m', seat={'provider': 'mistral', 'model': 'm'}, timeout=60, deadline=time.time() + 20)
        self.assertLessEqual(seen['timeout'], 20.5)

    def test_matchup_defaults_carry_deadline(self):
        import providers as PV
        self.assertEqual(PV.COACH_MATCHUP_DEFAULT['game_deadline_seconds'], 360)
        self.assertEqual(PV.COACH_MATCHUP_DEFAULT['pregame_call_seconds'], 60)


class BuildLockTests(unittest.TestCase):
    def test_run_sim_and_coach_hold_the_shared_build_lock(self):
        import gameflow as GF, roster_adjust as RA
        self.assertIs(GF.BUILD_LOCK, RA.BUILD_LOCK)
        held = {}
        def inner(*a, **k):
            held['free'] = GF.BUILD_LOCK.acquire(blocking=False) and threading.current_thread() is threading.main_thread()
            got_elsewhere = []
            t = threading.Thread(target=lambda: got_elsewhere.append(GF.BUILD_LOCK.acquire(blocking=False)))
            t.start(); t.join()
            held['other_thread_blocked'] = got_elsewhere == [False]
            GF.BUILD_LOCK.release()
            return {'ok': True}
        with mock.patch.object(GF, '_run_sim', side_effect=inner), mock.patch.object(GF, '_timelog'):
            GF.run_sim('a', 'b')
        self.assertTrue(held['other_thread_blocked'])


class MemoryTests(unittest.TestCase):
    def test_seat_keys_and_single_mode_margin(self):
        import memory as MEM
        with tempfile.TemporaryDirectory() as td, mock.patch.object(MEM, 'OUT', Path(td)), mock.patch.dict(os.environ, {'KALSHI_COACH_MEMORY': '1'}):
            rec = {'date': '2026-11-12', 'home': 'celtics', 'away': 'pistons', 'home_abbr': 'BOS', 'away_abbr': 'DET',
                   'actual': {'margin_home': 8},
                   'coached': [{'sides': {'grok_side': 'home'}, 'levers': {}, 'sim_margin_home': 2.0, 'mc_margin_home': None,
                                'coached_margin_home': 6, 'brief': 'single',
                                'seats': {'home': {'provider': 'mistral', 'model': 'mistral-large-latest', 'persona': 'mistral'},
                                          'away': {'provider': 'xai', 'model': 'grok-4.7', 'persona': 'gork'}}}]}
            self.assertTrue(MEM.update_from_autopsy(rec))
            home = MEM.line_for('mistral', 'celtics', provider='mistral', model='mistral-large-latest')
            self.assertIn('levers +4.0 (right way)', home)
            self.assertEqual(MEM.line_for('grok', 'celtics', provider='mistral', model='other'), '')   # never Grok's line
            self.assertEqual(MEM.line_for('grok', 'celtics'), '')     # no persona key for a non-xAI seat
            self.assertTrue(MEM.line_for('gork', 'pistons', provider='xai', model='grok-4.7'))
            self.assertTrue(MEM.line_for('gork', 'pistons'))          # legacy persona key kept for xAI seats


class TickStopTests(unittest.TestCase):
    def test_stop_request_lands_between_games_and_heartbeat_beats(self):
        r = LB.Runner.__new__(LB.Runner)
        r.games = {k: {'key': k, 'tip': LB.cadence_now()} for k in ('g1', 'g2', 'g3')}
        r.ctx = {}
        stop = Path(tempfile.mkdtemp()) / 'cadence.stop'
        fired = []
        def fire(g, step):
            fired.append(g['key']); stop.write_text('1'); return {'packet': None}
        now = LB.cadence_now()
        with mock.patch.object(LB, 'meeting_lane_check'), mock.patch.object(LB, 'cadence__tun', return_value={'enabled': True}), \
                mock.patch.object(LB, 'in_active_hours', return_value=True), mock.patch.object(LB, 'meeting_paused', return_value=False), \
                mock.patch.object(LB.Runner, 'rescan', lambda self: None), mock.patch.object(LB, '_orders'), \
                mock.patch.object(LB, 'ledger', return_value={}), mock.patch.object(LB, 'eligible', return_value=True), \
                mock.patch.object(LB, 'schedule', return_value=[('settle', now - LB.timedelta(minutes=1), now + LB.timedelta(hours=1))]), \
                mock.patch.object(LB, 'recoverable', return_value=False), mock.patch.object(LB, 'catchup_open', return_value=False), \
                mock.patch.object(LB.Runner, 'fire', lambda self, g, step: fire(g, step)), mock.patch.object(LB, '_relay_event'), \
                mock.patch.object(LB, 'cadence__jl'), mock.patch.object(LB, '_cadence_stop_path', return_value=stop), \
                mock.patch.object(LB, '_hb') as hb, mock.patch.object(LB, 'bookie_log'):
            msg = r.tick()
        self.assertEqual(len(fired), 1); self.assertIn('stopped early', msg)
        self.assertEqual(hb.call_args.kwargs.get('stage'), 'cadence_pass')


class ModelWarnTests(unittest.TestCase):
    def test_model_warn_records_and_never_raises(self):
        import jgame as J
        with mock.patch.object(LB, 'lb_anomaly') as an:
            J._model_warn('tunables.apply', ValueError('bad json'))
        self.assertIn('tunables.apply', J.MODEL_WARNINGS)
        self.assertEqual(an.call_args[0][0], 'model_settings_defaults')
        J.MODEL_WARNINGS.pop('tunables.apply', None)


class SeatSafetyMoreTests(unittest.TestCase):
    def test_kalshi_key_env_and_http_refused(self):
        import providers as PV
        self.assertFalse(PV.key_env_ok('KALSHI_API_KEY'))
        self.assertFalse(PV.key_env_ok('HOME'))
        self.assertTrue(PV.key_env_ok('MISTRAL_API_KEY'))
        self.assertFalse(PV.base_url_ok('http://api.example.com/v1'))
        self.assertTrue(PV.base_url_ok('https://api.example.com/v1'))


class SkillPolicyTextTests(unittest.TestCase):
    def test_skills_match_raw_fallback_policy(self):
        ws = Path(__file__).resolve().parents[3] / "skills"
        if not ws.is_dir():
            self.skipTest('desk skills folder not present')
        for name in ('betting-machine', 'betting-dna'):
            t = (ws / name / 'SKILL.md').read_text(encoding='utf-8')
            self.assertIn('COACH FAILED - RAW SIM MINUTES', t)
            self.assertNotIn('(`coach_failed`) is a hard visible gateway block.', t)
            self.assertNotIn('failed enabled coaching is a hard `coach_failed` gateway block.', t)
            self.assertNotIn('\u2014', t)


if __name__ == '__main__':
    unittest.main()
