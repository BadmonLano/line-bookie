"""Clocked, local player agents and coach policy, shared by MC and replay.
No provider calls, betting, market lookup or parameter fitting in this module. The ONE live coached game
(2026-11-12 timeout revision) injects `timeout_coach` (a callable that may call a model); this module only
hands it the live state at each timeout and applies the returned plan.

Timeout reserve (engine rule, all coached games incl. MC): each team keeps its last RESERVE_TIMEOUTS (2)
for the final RESERVE_WINDOW_SEC (5:00) of the 4th quarter and any OT. Before 5:00 Q4 no timeout may be
called (by the coach rule or the engine's run response) that would leave fewer than 2.
Policy thresholds are transparent league priors, NOT fitted coach personalities.
"""
from __future__ import annotations
import copy
import hashlib
import json
import math
import random
import statistics as S
import time
from pathlib import Path
from collections import Counter
from dataclasses import dataclass, field
import court as C
import jgame as J
import oncourt as OC
import plusminus as PM

VERSION = 'realgame-v1.1-timeout-revision'
RESERVE_TIMEOUTS = 2
RESERVE_WINDOW_SEC = 300.
SIDES = ('home', 'away')


def other(side):
    return 'away' if side == 'home' else 'home'


# A 0-FT non-shooting foul inbounds to the same offense. It is not a turnover.
RETAIN_POSSESSION = frozenset(('nonshooting_foul_retained', 'intentional_foul_retained'))


def keeps_possession(note):
    return note in RETAIN_POSSESSION


def dist(xs):
    xs = sorted(xs)
    return dict(mean=round(S.mean(xs), 3), std=round(S.pstdev(xs), 3),
                p5=xs[int(.05 * len(xs))], p95=xs[min(len(xs)-1, int(.95 * len(xs)))])


@dataclass
class PlayerAgent:
    """Profile is inherited, state is per-run; coaches change opportunity, not skill."""
    profile: dict
    seconds: float = 0.0
    stint: float = 0.0
    energy: float = 1.0
    recent: list = field(default_factory=list)
    instruction: dict = field(default_factory=dict)

    def tick(self, seconds, active):
        if active:
            self.seconds += seconds
            self.stint += seconds
            self.energy = max(.5, self.energy - seconds / 3600)
        else:
            self.stint = 0
            self.energy = min(1., self.energy + seconds / 1200)

    def weight(self):
        # Fatigue influences involvement, not an unvalidated shooting penalty.
        return max(.001, self.profile.get('usg') or .1) * self.instruction.get('touches', 1.)

    def evidence(self):
        keys = ('gmin', 'usg', 'tas', 'ft_rate', 'ft_pct', 'tov', 'ast', 'reb', 'fl_pg', 'stl_pg', 'blk_pg')
        return {'source': 'loaded_playbook_snapshot', 'name': self.profile['name'],
                'present': [k for k in keys if self.profile.get(k) is not None],
                'missing': [k for k in keys if self.profile.get(k) is None],
                'unfitted': ['stint_hazard', 'within_game_fatigue_success_curve', 'spatial_tracking'],
                'tendency_source': 'usage_and_playtype_rates_not_scouting_invention'}


class RealCourt(C.Court):
    """Reuse the side math, clock/box/lineup contract; every event is accounting-true."""
    def __init__(self, *a, coached=True, rules=None, gmin=None, disabled_calls=None, timeout_coach=None, plans=None, **kw):
        super().__init__(*a, **kw)
        self.timeout_coach = timeout_coach          # fn(side, state) -> {'ok', 'plan', 'call', 'error'}; None = no live calls
        self.plans = copy.deepcopy(plans or {s: {'levers': [{'do': 'ride_it_out'}], 'timeouts': []} for s in SIDES})
        self.timeout_calls = []
        self.coach_failures = []
        self.foul_policy = {s: 'sit' for s in SIDES}
        self.last_reserve_note = {s: -999. for s in SIDES}
        self.disabled_calls = set(disabled_calls or [])
        self.coached = coached
        self.policy_rules = copy.deepcopy(rules or {})
        self.gmin = gmin or {s: {n: p.get('gmin', 0) for n, p in self.pfile[s].items()} for s in SIDES}
        self.agents = {s: {n: PlayerAgent(copy.deepcopy(p)) for n, p in self.pfile[s].items()} for s in SIDES}
        self.events = []
        self.decisions = []
        self.elapsed = 0.
        self.last_decision = {s: -999. for s in SIDES}
        self.foul_holds = {s: set() for s in SIDES}
        self.rule_fired = {s: set() for s in SIDES}
        self.timeout_expiry = {s: None for s in SIDES}
        self.endgame_points = {s: 0 for s in SIDES}
        self.period_fouls = {s: 0 for s in SIDES}
        self.last_two_fouls = {s: 0 for s in SIDES}
        self.snapshot = hashlib.sha256(json.dumps([self.home_pb, self.away_pb], sort_keys=True, default=str).encode()).hexdigest()
        self.policy_hash = hashlib.sha256(json.dumps([self.policy_rules, self.dials, coached], sort_keys=True, default=str).encode()).hexdigest()
        for s in SIDES:
            if len(self.floor[s].on) != 5:
                raise ValueError('five eligible players required')

    def rebuild(self, which, _skip_blend=False):
        super().rebuild(which,_skip_blend=_skip_blend)
        if not hasattr(self,'agents'):
            return
        model=self.H if which=='home' else self.A
        fl=self.floor[which]
        for p in model['roster']:
            n=p['name']
            if n in self.agents[which]:
                continue
            self.agents[which][n]=PlayerAgent(copy.deepcopy(p))
            self.pfile[which][n]=p
            fl.roster.append(p);fl.by_name[n]=p
            fl.rank[n]=C.FLOOR._size_rank(p)
            fl.target[n]=(p.get('gmin') or 0)/48
            fl.played[n]=fl.stint[n]=0;fl.rest[n]=C.FLOOR.MIN_REST_POSS

    def call_id(self,side,action):
        return f'{self.poss_no}:{side}:{action}:{len(self.decisions)}'

    def blocked_call(self,side,action):
        return self.call_id(side,action) in self.disabled_calls

    def record(self, side, action, before, after, reason, status='accepted', mechanism='opportunity'):
        self.decisions.append(dict(call_id=self.call_id(side,action), event=len(self.events), side=side, action=action,
            quarter=self.quarter, clock=round(self.clock, 3), score=dict(self.score),
            before=before, after=after, reason=reason, status=status, mechanism=mechanism,
            effect='transition_changed' if before != after and status == 'accepted' else 'no_op',
            policy_version=VERSION, policy_source='explicit_league_prior_unfitted',
            pm={n: self.box[side][n].get('pm', 0) for n in self.floor[side].on}))

    def swap(self, side, out, inn, reason):
        fl = self.floor[side]
        if self.blocked_call(side,'sub'):
            self.record(side,'sub',list(fl.on),list(fl.on),'counterfactual_disabled','rejected','lineup')
            return False
        if out not in fl.on or inn in fl.on or inn in self.fouled_out[side] or inn not in fl.by_name:
            self.record(side, 'sub', list(fl.on), list(fl.on), reason, 'rejected', 'lineup')
            return False
        before = list(fl.on)
        fl.on[fl.on.index(out)] = inn
        fl.on.sort(key=lambda n: fl.rank[n])
        fl.stint[inn] = fl.rest[inn] = fl.stint[out] = fl.rest[out] = 0
        self.agents[side][inn].stint = 0
        self.agents[side][out].stint = 0
        fl.subs += 1
        fl.sub_log.append(dict(poss=self.poss_no, seconds=self.elapsed, out=out, **{'in': inn}, why=reason))
        self.record(side, 'sub', before, list(fl.on), reason, mechanism='lineup')
        return True

    def eligible(self, side):
        return [n for n in self.floor[side].by_name if n not in self.fouled_out[side]
                and n not in self._benched(side)
                and (self.pfile[side][n].get('min_cap') is None or self.agents[side][n].seconds < 60*float(self.pfile[side][n]['min_cap'])-1e-7)]

    def in_reserve_window(self):
        return self.quarter > 4 or (self.quarter == 4 and self.clock <= RESERVE_WINDOW_SEC)

    def timeout_allowed(self, side):
        """Engine-enforced reserve: before 5:00 Q4 a timeout may not leave fewer than RESERVE_TIMEOUTS."""
        if self.in_reserve_window():
            return self.timeouts[side] > 0
        return self.timeouts[side] - 1 >= RESERVE_TIMEOUTS

    def live_state(self, side, trigger):
        """Compact live game state for the timeout coach (one team's view)."""
        o = other(side)
        q = min(self.quarter, 4)
        thr = {1: 2, 2: 3, 3: 4, 4: 5}[q]
        def row(n):
            b = self.box[side][n]; ag = self.agents[side][n]
            rec = ag.recent[-5:]
            return dict(name=n, min=round(ag.seconds / 60, 1), plan_min=self.pfile[side][n].get('gmin'), pts=b.get('pts', 0),
                        reb=b.get('reb', 0), ast=b.get('ast', 0), fg=f"{b.get('fgm', 0)}-{b.get('fga', 0)}", tp=f"{b.get('tpm', 0)}-{b.get('tpa', 0)}",
                        pf=b.get('fl', 0), on=n in self.floor[side].on, stint_min=round(ag.stint / 60, 1),
                        form='hot' if len(rec) >= 4 and sum(rec) >= 4 else 'cold' if len(rec) >= 4 and sum(rec) == 0 else '')
        players = sorted((row(n) for n in self.floor[side].by_name if n not in self.fouled_out[side]), key=lambda r: (-r['on'], -r['min']))
        opp_top = sorted(({'name': n, 'pts': b.get('pts', 0), 'pf': b.get('fl', 0)} for n, b in self.box[o].items()), key=lambda r: -r['pts'])[:3]
        return dict(team=side, quarter=self.quarter, clock=C._clock(self.clock), score={'you': self.score[side], 'opp': self.score[o]},
                    margin=self.score[side] - self.score[o], possessions=self.poss_no, trigger=trigger,
                    opp_run_since_last_timeout=self.since_to[side],
                    team_fouls={'you': self.period_fouls[side], 'opp': self.period_fouls[o]},
                    bonus={'you_shoot_bonus': self.period_fouls[o] >= (4 if self.quarter > 4 else 5) or self.last_two_fouls[o] >= 2,
                           'opp_shoots_bonus': self.period_fouls[side] >= (4 if self.quarter > 4 else 5) or self.last_two_fouls[side] >= 2},
                    timeouts_remaining={'you': self.timeouts[side], 'opp': self.timeouts[o]},
                    reserve_rule=f'last {RESERVE_TIMEOUTS} timeouts are reserved for the final 5:00 of Q4 and OT (engine-enforced)',
                    foul_trouble=[r['name'] for r in players if r['pf'] >= thr], fouled_out=sorted(self.fouled_out[side]),
                    players=players, opp_top=opp_top, plan=copy.deepcopy(self.plans.get(side)), foul_policy=self.foul_policy[side])

    def apply_plan(self, side, plan):
        """A revised timeout plan REPLACES this side's active dials, timeout rules, late plan and foul policy."""
        import coach_brief as CB
        levers = list(plan.get('levers') or [{'do': 'ride_it_out'}])
        levers += [{'do': 'minutes', 'player': r['player'], 'delta': r['delta']} for r in plan.get('rotation') or []]
        sd, gd, _ = CB.lever_dials(levers, self.gmin[side])
        late = sd.pop('late', None)
        self.dials[side] = J.clamp_dials({side: sd})[side]
        if gd:
            self.dials['game'].update(J.clamp_dials({'game': gd})['game'])
        self.base_dials[side] = copy.deepcopy(self.dials[side])
        self.timeout_expiry[side] = None
        if late:
            self.late[side].update(late)
        if plan.get('closing'):
            self.late[side]['close_with'] = list(plan['closing'])
        if plan.get('foul_trouble') in ('sit', 'ride'):
            self.foul_policy[side] = plan['foul_trouble']
        self.policy_rules[side] = list(plan.get('timeouts') or [])
        self.rule_fired[side] = set()
        self.plans[side] = copy.deepcopy(plan)
        self.rebuild(side)
        self.rebuild(other(side))
        model = self.H if side == 'home' else self.A
        desired = {p['name']: p.get('gmin', 0) for p in model['roster']}
        for n, a in self.agents[side].items():
            if n in desired:
                a.profile['gmin'] = desired[n]
                self.pfile[side][n]['gmin'] = desired[n]

    def revise(self, side, trigger):
        """Live model call at a timeout. Failure keeps the current plan and logs coach_failure."""
        state = self.live_state(side, trigger)
        old = copy.deepcopy(self.plans.get(side))
        t0 = time.perf_counter()
        try:
            r = self.timeout_coach(side, state) or {}
        except Exception as e:                      # noqa: BLE001
            r = {'ok': False, 'error': f'{type(e).__name__}: {e}'}
        call = dict(r.get('call') or {})
        row = dict(n=len(self.timeout_calls) + 1, side=side, quarter=self.quarter, clock=C._clock(self.clock),
                   score=dict(self.score), trigger=trigger, timeouts_left=self.timeouts[side],
                   coach=call.get('coach'), persona=call.get('persona'), provider=call.get('provider'), model=call.get('model'),
                   latency_s=call.get('seconds', round(time.perf_counter() - t0, 1)), in_tokens=call.get('in_tokens'),
                   out_tokens=call.get('out_tokens'),
                   state_summary=f"Q{state['quarter']} {state['clock']} {state['score']['you']}-{state['score']['opp']} "
                                 f"TO {state['timeouts_remaining']['you']}/{state['timeouts_remaining']['opp']} "
                                 f"run {state['opp_run_since_last_timeout']} foul_trouble {','.join(state['foul_trouble']) or '-'}",
                   old_plan=old, ok=bool(r.get('ok') and r.get('plan')))
        if row['ok']:
            self.apply_plan(side, r['plan'])
            row.update(new_plan=copy.deepcopy(r['plan']), why=r['plan'].get('why'), notes=r.get('notes'))
            self.record(side, 'timeout_revision', old, copy.deepcopy(r['plan']), 'live_model_plan_replaces_dials', mechanism='future_dials')
        else:
            row.update(new_plan=None, coach_failure=r.get('error') or 'no valid plan', kept='current_plan')
            self.coach_failures.append(dict(side=side, quarter=self.quarter, clock=C._clock(self.clock), error=row['coach_failure'],
                                            provider=call.get('provider'), model=call.get('model')))
            self.record(side, 'coach_failure', old, old, 'timeout_call_failed_current_plan_kept', 'rejected', 'none')
        self.timeout_calls.append(row)
        return row['ok']

    def coach(self, side):
        fl = self.floor[side]
        expire=self.timeout_expiry[side]
        if expire and self.elapsed>=expire['at']:
            before=copy.deepcopy(self.dials[side])
            self.dials[side]=expire['base'];self.timeout_expiry[side]=None
            self.rebuild(side);self.rebuild(other(side))
            self.record(side,'timeout_expired',before,copy.deepcopy(self.dials[side]),'five_minute_policy_duration',mechanism='future_dials')
        q = min(self.quarter, 4)
        threshold = {1: 2, 2: 3, 3: 4, 4: 5}[q] + (1 if self.foul_policy[side] == 'ride' else 0)
        late = self.quarter >= 4 and self.clock <= 180
        holds = {n for n in self.eligible(side) if self.box[side][n]['fl'] >= threshold} if self.coached and not late else set()
        self.foul_holds[side] = holds
        bench = [n for n in self.eligible(side) if n not in fl.on and n not in holds]
        for n in list(fl.on):
            ag = self.agents[side][n]
            target = self.pfile[side][n].get('gmin', 24) * 60
            cap = self.pfile[side][n].get('min_cap',self.pfile[side][n].get('minutes_cap'))
            must = n in holds or (cap is not None and ag.seconds >= float(cap)*60 - 1e-7)
            # A stint cannot run forever; match target minutes with hysteresis.
            over = ag.seconds - target * min(1., self.elapsed / 2880)
            rotate = ag.stint >= 360 and (over > 75 or ag.stint >= 600 or ag.energy < .78)
            if bench and (must or (rotate and not late)):
                inn = max(bench, key=lambda b: self.pfile[side][b].get('gmin', 0)*60*min(1., self.elapsed/2880) - self.agents[side][b].seconds - 30*abs(fl.rank[n]-fl.rank[b]))
                why = 'foul_trouble' if n in holds else 'minutes_restriction' if must else 'rotation_stint'
                if self.swap(side, n, inn, why):
                    bench.remove(inn)
                    if not must:
                        bench.append(n)
        if not self.coached or self.elapsed - self.last_decision[side] < 60:
            return
        self.last_decision[side] = self.elapsed
        margin = self.score[side] - self.score[other(side)]
        if late and abs(margin) <= 12:
            want = [n for n in self.late[side].get('close_with', []) if n in self.eligible(side)]
            pool = sorted(self.eligible(side), key=lambda n: -self.pfile[side][n].get('gmin', 0))
            want = (want + [n for n in pool if n not in want])[:5]
            for out, inn in zip([n for n in fl.on if n not in want], [n for n in want if n not in fl.on]):
                self.swap(side, out, inn, 'closing_lineup')
        for n in fl.on:
            ag = self.agents[side][n]
            # React to shot CHOICE only, never a hot-hand make boost.
            recent = ag.recent[-5:]
            touches = 1.08 if len(recent) >= 4 and sum(recent) >= 4 else .92 if len(recent) >= 4 and sum(recent) == 0 else 1.
            old = ag.instruction.get('touches', 1.)
            if old != touches and self.blocked_call(side,'shot_choice_response'):
                self.record(side,'shot_choice_response',old,old,'counterfactual_disabled','rejected','usage')
                continue
            ag.instruction['touches'] = touches
            if old != touches:
                self.record(side, 'shot_choice_response', old, touches, 'recent_attempts_no_accuracy_bonus', mechanism='usage')
        run = self.since_to[side]
        fired = None
        for i, rule in enumerate(self.policy_rules.get(side, [])):
            if i in self.rule_fired[side]:
                continue
            test = rule.get('if')
            n = float(rule.get('n', 0))
            if (test == 'run' and run >= n) or (test == 'down' and margin <= -n) or (test == 'late' and late and abs(margin) <= n):
                fired = (i, rule)
                break
        wants = (run >= 8 or fired) and self.timeouts[side] > 0 and self.elapsed - self.last_to[side] >= 120 and self.clock > 20
        if wants and not self.timeout_allowed(side):
            if self.elapsed - self.last_reserve_note[side] >= 120:
                self.last_reserve_note[side] = self.elapsed
                self.record(side, 'timeout', None, None, 'reserve_last_two_for_final_5min', 'rejected', 'none')
            wants = False
        if wants:
            if self.blocked_call(side,'timeout'):
                self.record(side,'timeout',None,None,'counterfactual_disabled','rejected','future_dials_and_rest')
                return
            self.last_to[side] = self.elapsed
            self.timeouts[side] -= 1
            self.since_to[side] = 0
            before = copy.deepcopy(self.dials[side])
            trigger = (f"coach rule {fired[1].get('if')} {fired[1].get('n')}" if fired else f"engine: opponent {run}-0 run")
            if self.timeout_coach is not None and self.revise(side, trigger):
                if fired:
                    self.rule_fired[side].add(fired[0])
                for ag in self.agents[side].values():
                    ag.energy = min(1., ag.energy + .04)
                self.timeout_log.append(dict(q=self.quarter, clock=C._clock(self.clock), side=side, outscored_by=run, note='live timeout revision', trigger=trigger, left=self.timeouts[side]))
                return
            if fired:
                self.timeout_expiry[side]={'at':self.elapsed+300,'base':copy.deepcopy(self.base_dials[side])}
                import coach_brief as CB
                i, rule = fired
                self.rule_fired[side].add(i)
                sd, gd, _ = CB.lever_dials([rule['lever']], self.gmin[side])
                if sd.get('late'):
                    self.late[side].update(sd.pop('late'))
                self.dials[side] = J.clamp_dials({side: CB._mul(self.dials[side], sd)})[side]
                if gd:
                    self.dials['game'].update(J.clamp_dials({'game': gd})['game'])
                self.rebuild(side)
                self.rebuild(other(side))
                # Minutes/start changes must control the live Floor, not only side math.
                model = self.H if side == 'home' else self.A
                desired = {p['name']: p.get('gmin', 0) for p in model['roster']}
                for n, a in self.agents[side].items():
                    if n in desired:
                        a.profile['gmin'] = desired[n]
                        self.pfile[side][n]['gmin'] = desired[n]
            for ag in self.agents[side].values():
                ag.energy = min(1., ag.energy + .04)
            self.record(side, 'timeout', before, copy.deepcopy(self.dials[side]), 'compiled_rule' if fired else 'run_response_rest_no_free_scoring', mechanism='future_dials_and_rest')
            self.timeout_log.append(dict(q=self.quarter, clock=C._clock(self.clock), side=side, outscored_by=run, note='local compiled policy' + (' (live call failed, plan kept)' if self.timeout_coach is not None else ''), trigger=trigger, left=self.timeouts[side]))
        if not fired:
            self.record(side, 'observe', None, None, 'no_pending_rule', mechanism='none')

    def live_model(self, side):
        court = self.floor[side].on_court()
        dcourt = self.floor[other(side)].on_court()
        O = dict(super()._oc_lineup(side, court, dcourt))
        names = [p['name'] for p in court]
        # All paths, including bonus FTs, are restricted to active players.
        O['sn'], O['sc'] = J._cum([(n, self.agents[side][n].weight()) for n in names])
        O['pt_sh'] = None  # player action choice below preserves real tendency and live usage
        O['eff'] = {n: (O.get('eff') or {}).get(n, 1.) for n in names}
        O['as'] = J._cum([(n, self.pfile[side][n].get('ast') or .01) for n in names])
        return O

    def foul(self, deff, name):
        self.box[deff][name]['fl'] += 1
        self.period_fouls[deff] += 1
        if self.clock <= 120:
            self.last_two_fouls[deff] += 1
        if self.box[deff][name]['fl'] >= 6 and name not in self.fouled_out[deff]:
            self.fouled_out[deff].add(name)
            inn = self.floor[deff].foul_out(name)
            self.foul_log.append(dict(q=self.quarter, clock=C._clock(self.clock), side=deff, player=name, **{'in': inn}))

    def in_penalty(self, deff):
        """True once this defense's just-counted team foul is a bonus foul. Call after foul()."""
        return self.period_fouls[deff] >= (4 if self.quarter > 4 else 5) or self.last_two_fouls[deff] >= 2

    def freethrows(self, side, shooter, n, O):
        st = self.box[side][shooter]
        ftp = (O.get('ft_pct') or {}).get(shooter) or J.LG_FT_PCT_DEFAULT
        pts = sum(self.rng.random() < ftp for _ in range(n))
        st['fta'] += n; st['ftm'] += pts; st['pts'] += pts
        return pts

    def possession(self, side):
        deff = other(side)
        O = self.live_model(side)
        on = list(self.floor[side].on)
        defenders = self.floor[deff].on_court()
        shooter = self._pick_weighted(self.floor[side].on_court(), lambda p: self.agents[side][p['name']].weight() * J._pmult(self.dials[side].get('usage_mult') or {},p['name']), self.rng) or on[0]
        st = self.box[side][shooter]
        if self.coached and self.quarter>=4 and self.clock<=30 and self.score[side]-self.score[deff]<=-3:
            O['tas']=dict(O.get('tas') or {})
            O['tas'][shooter]=min(.95,O['tas'].get(shooter,J.LG_THREE_ATT)+.10)
        defender = self._pick_weighted(defenders, lambda p: max(.001, J._event_prob(p,'fl',1.,sec_per_poss=self.sec_per_poss) or .001), self.rng)
        margin = self.score[deff] - self.score[side]
        # Late intentional fouling is a time/FT trade-off, never a free turnover.
        # Pre-bonus: 0 FTs, offense keeps the ball (inbound / shot clock reset), team foul counts.
        # Bonus: 2 FTs, then the normal possession change. Shooting fouls are unchanged below.
        if self.coached and self.quarter >= 4 and self.clock <= (75 if self.late[deff].get('foul_early') else 45) and -9 <= margin <= -1 and not self.late[deff].get('never_foul') and not self.blocked_call(deff,'intentional_foul'):
            self.foul(deff, defender)
            bonus = self.in_penalty(deff)
            n_ft = 2 if bonus else 0
            pts = self.freethrows(side, shooter, n_ft, O)
            if bonus:
                self.bonus_trips[side] += 1
            self.int_foul_log.append(dict(side=deff, fouler=defender, shooter=shooter, made=pts, clock=self.clock, fta=n_ft, retained=not bonus, bonus=bool(bonus)))
            self.record(deff, 'intentional_foul', 'normal_defense', 'stop_clock_ft_risk', 'trailing_late', mechanism='free_throws_clock')
            if bonus:
                return pts, 'intentional_foul'
            return 0, 'intentional_foul_retained'
        foul_exposure = sum(J._event_prob(p,'fl',1.,sec_per_poss=self.sec_per_poss) or 0. for p in defenders)
        if self.rng.random() < min(.25,foul_exposure*.35):
            self.foul(deff,defender)
            if self.in_penalty(deff):
                self.bonus_trips[side] += 1
                return self.freethrows(side,shooter,2,O), 'nonshooting_bonus_ft'
            return 0, 'nonshooting_foul_retained'
        if self.rng.random() < O.get('tov', .13):
            st['tov'] += 1
            # A steal is one subtype of a turnover, not an independent decoration.
            steal_rates = [(p['name'], J._event_prob(p,'stl',1.,sec_per_poss=self.sec_per_poss) or 0.) for p in defenders]
            if self.rng.random() < min(.95, sum(w for n,w in steal_rates)/max(.01,O.get('tov',.13))):
                thief = self._pick_weighted(defenders, lambda p: max(.00001,J._event_prob(p,'stl',1.,sec_per_poss=self.sec_per_poss) or 0.), self.rng)
                self.box[deff][thief]['stl'] += 1
                return 0, 'steal_turnover'
            return 0, 'turnover'
        for putback in range(OC.PUTBACK_MAX + 1):
            pf = self.pfile[side][shooter]
            plays = pf.get('pt_freq') or {}
            plays = {k:(float(v)*(self.dials[side].get('play_mix') or {}).get(k,1.)) for k,v in plays.items() if isinstance(v,(int,float))}
            if not isinstance(plays, dict):
                plays = {}
            weights = [(k, max(0., float(v.get('freq', 0) if isinstance(v, dict) else v))) for k,v in plays.items() if isinstance(v, (int,float,dict))]
            weights = [(k,w) for k,w in weights if w > 0]
            if weights:
                pn, pc = J._cum(weights)
                play = J._pick(pn, pc, self.rng.random())
            else:
                play = J._pick(O['pt'], O['pc'], self.rng.random()) if O.get('pt') else 'unknown_prior'
            em = O['eff'].get(shooter, 1.) * (O.get('ppp_mult') or {}).get(play, 1.)
            self.play_counts[side][play] = self.play_counts[side].get(play, 0) + 1
            before_fgm, before_fga = st['fgm'], st['fga']
            pts, made, three, nft = J._apply_shot(O, shooter, st, em, self.rng)
            if st['fga'] > before_fga:
                self.agents[side][shooter].recent.append(int(made))
            if nft:
                self.foul(deff, defender)
            if made:
                if self.rng.random() < J.ASSIST_RATE:
                    passer = self._pick_weighted(self.floor[side].on_court(), OC.assist_weight, self.rng, exclude=shooter)
                    if passer:
                        self.box[side][passer]['ast'] += 1
                return pts, 'made_3' if three else 'made_2'
            if nft:
                return pts, 'shooting_foul_ft'
            # Blocks are a subset of missed FG, preserve measured shooting success.
            block_rates = [J._event_prob(p,'blk',1.,sec_per_poss=self.sec_per_poss) or 0. for p in defenders]
            if self.rng.random() < min(.5, sum(block_rates)/max(.1,1.-O.get('make2',.5))):
                blocker = self._pick_weighted(defenders, lambda p: max(.00001,J._event_prob(p,'blk',1.,sec_per_poss=self.sec_per_poss) or 0.), self.rng)
                self.box[deff][blocker]['blk'] += 1
            if self.rng.random() < O.get('oreb', .24):
                reb = self._pick_weighted(self.floor[side].on_court(), lambda p: max(.001, p.get('oreb') or p.get('reb') or .01), self.rng)
                self.box[side][reb]['reb'] += 1; self.box[side][reb]['oreb'] += 1
                if putback < OC.PUTBACK_MAX:
                    shooter = reb; st = self.box[side][shooter]
                    continue
            else:
                reb = self._pick_weighted(defenders, lambda p: max(.001, p.get('dreb') or p.get('reb') or .01), self.rng)
                self.box[deff][reb]['reb'] += 1
            return 0, 'miss_rebound'
        return 0, 'miss'

    def play(self, coach_fn=None):
        # Same engine for raw/MC/featured; no external model call in this loop.
        for period in range(1, 25):
            self.quarter = period
            duration = 720. if period <= 4 else 300.
            self.clock = duration
            self.period_fouls = {s: 0 for s in SIDES}; self.last_two_fouls = {s: 0 for s in SIDES}
            start_score = dict(self.score)
            side = 'away' if period % 2 else 'home'
            while self.clock > 1e-6:
                for sd in SIDES:
                    self.coach(sd)
                margin = self.score[side] - self.score[other(side)]
                pace = self.dials['game'].get('pace_mult', 1.)
                mean = 1440. / max(65, self.base_pace * pace)
                base_mean=mean
                if self.coached:
                    if period>=4 and self.clock<=120:
                        if margin<0:mean*=.65
                        elif not self.late[side].get('no_hold'):mean*=1.25
                    elif period<=3 and 28<=self.clock<=40 and not self.late[side].get('no_two_for_one'):
                        mean=min(mean,7.)
                    elif period<=3 and self.clock<=24 and not self.late[side].get('no_hold'):
                        mean=min(24.,max(mean,self.clock-1.))
                    if mean!=base_mean:
                        self.record(side,'clock_pace_choice',base_mean,mean,'quick_two_for_one_or_hold',mechanism='possession_duration')
                dt = min(self.clock, max(2., min(24., self.rng.gauss(mean, 3.))))
                cap_room = [60*float(self.pfile[sd][n]['min_cap'])-self.agents[sd][n].seconds for sd in SIDES for n in self.floor[sd].on if self.pfile[sd][n].get('min_cap') is not None]
                if cap_room:
                    # Coach already tried to sub anyone at a minutes cap. If a capped
                    # player is still out there, the roster has no eligible replacement;
                    # keep five on the floor instead of aborting the game, and do not
                    # clip dt to ~0 (that would stall the clock).
                    enforceable = [x for x in cap_room if x > 1e-7]
                    if not enforceable and any(x <= 1e-7 for x in cap_room):
                        if any(n not in self.floor[sd].on for sd in SIDES for n in self.eligible(sd)):
                            raise ValueError('minutes restriction cannot be satisfied by eligible roster')
                    elif enforceable:
                        dt = min(dt, min(enforceable))
                if self.coached and period >= 4 and self.clock <= (75 if self.late[other(side)].get('foul_early') else 45) and 1 <= margin <= 9:
                    dt = min(self.clock,3.,min(cap_room) if cap_room else 3.)
                # Count actual seconds for both teams BEFORE any foul-out replacement.
                active = {s: list(self.floor[s].on) for s in SIDES}
                for sd in SIDES:
                    for n, ag in self.agents[sd].items():
                        ag.tick(dt, n in active[sd])
                    self.floor[sd].tick()
                before = dict(self.score)
                box_before = {s:{n:dict(st) for n,st in self.box[s].items()} for s in SIDES}
                pts, note = self.possession(side)
                self.score[side] += pts
                self._pm(side, pts)
                if pts:
                    self.since_to[other(side)] += pts
                    self.since_to[side] = max(0, self.since_to[side] - pts)
                if period >= 4 and self.clock <= 120:
                    self.endgame_points[side] += pts
                self.events.append(dict(id=len(self.events), period=period, clock=round(self.clock, 3),
                    seconds=dt, side=side, action=note, points=pts, score_before=before,
                    score_after=dict(self.score), lineup_at_start=active,
                    scoring_lineup={s:list(self.floor[s].on) for s in SIDES},
                    box_delta={s:{n:{k:v-box_before[s][n].get(k,0) for k,v in st.items() if isinstance(v,(int,float)) and v!=box_before[s][n].get(k,0)} for n,st in self.box[s].items() if st!=box_before[s][n]} for s in SIDES}))
                self.elapsed += dt; self.clock = max(0., self.clock - dt); self.poss_no += 1
                if not keeps_possession(note):
                    side = other(side)
            self.qscore.append({s:self.score[s]-start_score[s] for s in SIDES})
            if period >= 4:
                if self.score['home'] != self.score['away']:
                    break
                self.overtimes += 1
        else:
            raise RuntimeError('overtime guard; no fabricated tiebreak')
        out = self.result()
        out['ledger'] = self.events
        out['decision_log'] = self.decisions
        out['policy_version'] = VERSION
        out['snapshot_hash'] = self.snapshot
        out['policy_hash'] = self.policy_hash
        out['endgame_points'] = self.endgame_points
        out['timeout_calls'] = self.timeout_calls
        out['coach_failures'] = self.coach_failures
        out['final_plans'] = copy.deepcopy(self.plans)
        out['timeouts_left'] = dict(self.timeouts)
        out['profile_completeness'] = {s:[a.evidence() for a in self.agents[s].values()] for s in SIDES}
        for side in SIDES:
            for row in out['lines_'+side]:
                row['min'] = self.agents[side][row['name']].seconds / 60
                row['fl'] = self.box[side][row['name']]['fl']
            assert abs(sum(r['min'] for r in out['lines_'+side]) - 5*self.elapsed/60) < 1e-6
            assert sum(r['pts'] for r in out['lines_'+side]) == self.score[side]
            assert sum(r['pm'] for r in out['lines_'+side]) == 5*(self.score[side]-self.score[other(side)])
        return out


def monte_carlo(hpb, apb, lg, sims=1000, seed=0, dials=None, rules=None, gmin=None, coached=True, audit_path=None, wall_budget_seconds=420, **kw):
    if int(sims) < 1:
        raise ValueError('sims must be positive')
    started = time.perf_counter()
    template = RealCourt(hpb, apb, lg, seed=seed or 0, dials=dials, rules=rules, gmin=gmin, coached=coached, quiet=True, **kw)
    rows = []
    audit_file = Path(audit_path) if audit_path else None
    inventory = Counter()
    decision_runs = []
    if audit_file:
        audit_file.parent.mkdir(parents=True,exist_ok=True)
        audit_file.write_text('',encoding='utf-8')
    for i in range(int(sims)):
        if time.perf_counter()-started > wall_budget_seconds:
            raise TimeoutError(f'realgame incomplete: {i}/{sims} runs; no reduced-sample probability published')
        game = copy.deepcopy(template)
        run_seed = (seed or 0) + i
        game.rng = random.Random(run_seed)
        game.rng_box = random.Random(run_seed + 904561)
        game.rng_cz = random.Random(run_seed + 7777)
        r = game.play()
        r['run_id'] = i; r['seed'] = run_seed
        audit = dict(run_id=i,seed=run_seed,snapshot_hash=r['snapshot_hash'],policy_hash=r['policy_hash'],
                     decisions=r['decision_log'],ledger=r['ledger'])
        inventory.update((d['action'],d['effect']) for d in r['decision_log'])
        if audit_file:
            with audit_file.open('a',encoding='utf-8') as f:
                f.write(json.dumps(audit,default=str)+'\n')
        else:
            decision_runs.append(audit)
        if i > 0:
            r.pop('ledger'); r.pop('decision_log'); r.pop('profile_completeness')
        rows.append(r)
    hp = [r['score']['home'] for r in rows]; ap = [r['score']['away'] for r in rows]
    pr = {'keys': list(J.PR_KEYS), 'home': {}, 'away': {}}
    for side in SIDES:
        names = sorted({p['name'] for r in rows for p in r['lines_'+side]})
        for n in names:
            pr[side][n] = []
            for r in rows:
                p = next((p for p in r['lines_'+side] if p['name']==n), {})
                pr[side][n].append([p.get(k, 0) or 0 for k in J.PR_KEYS])
    lines = {}
    for side in SIDES:
        lines[side] = []
        for n in pr[side]:
            ps = [next((p for p in r['lines_'+side] if p['name']==n), {}) for r in rows]
            ks = ('min','pts','reb','ast','pm','tov','stl','blk','fl','fgm','fga','tpm','tpa','fta','ftm','oreb','dreb')
            rec = dict(name=n, **{k:round(S.mean([(p.get(k) or 0) for p in ps]),3) for k in ks})
            rec['pts_games'] = dist([p.get('pts',0) for p in ps])
            lines[side].append(rec)
        lines[side].sort(key=lambda p:-p['pts'])
    return dict(sims=int(sims), home=dist(hp), away=dist(ap), total=dist([h+a for h,a in zip(hp,ap)]), margin=dist([h-a for h,a in zip(hp,ap)]),
        win_prob_home=sum(h>a for h,a in zip(hp,ap))/sims, score_pairs=list(map(list,zip(hp,ap))),
        player_runs=pr, lines_home=lines['home'], lines_away=lines['away'], samples_coherent=True,
        n_poss=round(S.mean([r['n_poss'] for r in rows]),3),
        quarters_mean=[{s:round(S.mean(r['quarters'][i][s] for r in rows),3) for s in SIDES} for i in range(4)],
        ot_mean={s:round(S.mean(sum(q[s] for q in r['quarters'][4:]) for r in rows),3) for s in SIDES},
        ot_games=sum(r['overtimes']>0 for r in rows), featured_replay=rows[0],
        decision_runs=decision_runs,
        decision_artifact=dict(path=str(audit_file),runs=int(sims),sha256=hashlib.sha256(audit_file.read_bytes()).hexdigest()) if audit_file else None,
        mechanism_inventory=[dict(action=a,effect=e,count=c) for (a,e),c in inventory.items()],
        profile_completeness=rows[0]['profile_completeness'],
        endgame_points_mean={s:round(S.mean(r['endgame_points'][s] for r in rows),3) for s in SIDES},
        engine=VERSION, layer='COACHED_MC' if coached else 'RAW_BASELINE',
        seed_family=dict(first=seed or 0, count=int(sims), stream='independent_per_run_mutable_event_stream'),
        runtime_seconds=round(time.perf_counter()-started,3),
        score_pair_calibration=dict(coherent=True,scale=1.,note='No posthoc target forcing; box and score ledger agree'),
        total_sd_scale=1., score_eff_mu=None,
        validation_status='mechanism_tested_not_accuracy_validated',
        research_extras=dict(spatial_tracking='data_blocked', coach_personalization='awaiting_dated_stints',
            optimizer='scenario_only_not_primary_forecast', within_game_fatigue_curve='unfitted_no_success_penalty'))


def paired_effect(with_policy, without_policy):
    ds = [(a[0]-a[1])-(b[0]-b[1]) for a,b in zip(with_policy['score_pairs'], without_policy['score_pairs'])]
    mean = S.mean(ds)
    se = S.stdev(ds)/math.sqrt(len(ds)) if len(ds)>1 else None
    return dict(games=len(ds), delta_margin_home=round(mean,3),
        model_estimated_95_interval=[round(mean-1.96*se,3),round(mean+1.96*se,3)] if se is not None else None,
        label='within_model_whole_policy_ablation_not_causal_call_credit',
        pairing_limit='Same run seeds; event streams diverge after changed actions',
        per_call_score_attribution='not_identifiable_without_event_keyed_counterfactuals')


def audit_calls(hpb,apb,lg,featured,rules=None,gmin=None,dials=None,max_calls=4,**kw):
    """Bounded event-call removal replays. Single-seed model effects, not causal truth."""
    chosen = [d for d in featured['decision_log'] if d['effect']=='transition_changed' and d['action'] in
              ('sub','timeout','shot_choice_response','intentional_foul')][:max_calls]
    effects=[]
    for call in chosen:
        game=RealCourt(hpb,apb,lg,seed=featured['seed'],rules=rules,gmin=gmin,dials=dials,
                       disabled_calls={call['call_id']},quiet=True,**kw)
        alt=game.play()
        suppressed=any(d['reason']=='counterfactual_disabled' for d in alt['decision_log'])
        delta={s:featured['score'][s]-alt['score'][s] for s in SIDES}
        effects.append(dict(call_id=call['call_id'],action=call['action'],side=call['side'],
            disabled_verified=suppressed, score_delta_with_minus_without=delta,
            total_delta=featured['total']-alt['total'],margin_delta=featured['margin']-alt['margin'],
            classification='score_moving_in_this_model_rollout' if suppressed and any(delta.values()) else
                           'no_score_change_in_this_model_rollout' if suppressed else 'unmeasured_suppression_not_reached'))
    return dict(run_id=0,sampled_calls=effects,unsampled_calls=sum(d['effect']=='transition_changed' for d in featured['decision_log'])-len(effects),
                label='single_seed_call_removal_sensitivity_not_real_world_causality',
                uncertainty='not_estimated_from_one_run',rng_limit='event draws diverge after removed action')
