"""Persistent soccer player state and bounded in-game coach on existing engine.
Coarse event roles, not continuous tracking; unknown traits stay explicitly unknown.
"""
import copy
from dataclasses import dataclass, field
VERSION = 'soccer-realgame-v1'

@dataclass
class PlayerAgent:
    profile: dict
    played: float = 0.
    energy: float = 1.
    card: int = 0
    active: bool = False
    instruction: dict = field(default_factory=dict)

    def observe(self, row, minute, active, energy):
        self.active = active
        self.card = row.get('yc',0)
        self.played = max(0., minute-(row.get('on') or 0)) if row.get('on') is not None else 0.
        self.energy = max(0., min(1., energy)) if active else 1.

    def shot_weight(self, base):
        return base * self.instruction.get('shot_opportunity',1.) if self.active else 0.

    def evidence(self):
        keys = ('share','sh90','xg90','a90','yc90','rc90','roles')
        return dict(name=self.profile['name'],source='sc_model_loaded_snapshot',
            present=[k for k in keys if self.profile.get(k) is not None],
            missing=[k for k in keys if self.profile.get(k) is None],
            unavailable=['continuous_tracking','measured_pass_carry_hazards','preferred_foot_when_absent'],
            fallback='existing_shrunk_role_and_league_rates_no_fabricated_scouting')


def attach(s):
    s.agents = {p['name']:PlayerAgent(copy.deepcopy(p)) for p in s.xi+s.bench}
    s.audit = []
    s.policy_state = dict(last=-99, mode=None, red=0, used=set(), opportunities=0)


def log(s, minute, action, before, after, reason, status='accepted', mechanism='role_opportunity'):
    s.audit.append(dict(call_id=call_id(s,minute,action),minute=minute,side=s.key,action=action,before=before,after=after,
        reason=reason,status=status,mechanism=mechanism,
        effect='transition_changed' if before != after and status=='accepted' else 'no_op',
        policy_version=VERSION,source='explicit_prior_plus_inherited_team_sub_habits',
        pm={p['name']:s.box[p['name']].get('pm',0) for p in s.on}))


def call_id(s,minute,action):
    return f'{s.key}:{minute}:{action}:{len(s.audit)}'


def observe_and_decide(s,o,minute,mm,rng,events,engine,enabled=True,disabled_calls=None):
    disabled_calls=set(disabled_calls or [])
    on = {p['name'] for p in s.on}
    for n,ag in s.agents.items():
        p = ag.profile
        ag.observe(s.box[n], minute, n in on, engine._eff(s,p,minute) if n in on else 1.)
    if not enabled:
        return
    state = s.policy_state
    if minute-state['last'] < 5 and s.red == state['red']:
        return
    state['last'] = minute; state['red'] = s.red
    state['opportunities'] += 1
    diff = engine._d(s,o)
    mode = 'attack' if minute>=65 and diff<0 else 'protect' if minute>=70 and diff>0 else 'short_handed' if s.red>o.red else 'balanced'
    # Existing game-state/mode math carries scoring effects: do NOT stack a new xG bonus.
    before = state['mode']; state['mode'] = mode
    log(s,mm,'game_state_observation',before,mode,'existing_modes_own_team_rate_effect',mechanism='observation_only')
    s.audit[-1]['effect'] = 'observation_only_not_new_multiplier'
    for p in s.on:
        ag = s.agents[p['name']]
        old = ag.instruction.get('shot_opportunity',1.)
        # No success boost; distribute opportunity by role without granting new ability.
        w = 1.06 if mode=='attack' and p['pos']=='F' else .94 if mode=='protect' and p['pos']=='D' else 1.
        ag.instruction['shot_opportunity'] = w
        if old != w:
            log(s,mm,'role_instruction',old,w,'game_state_shot_choice_no_finishing_boost',mechanism='shooter_share')
    # Cautious, fatigued booked defender: actual eligible replacement, existing window rules.
    booked = [p for p in s.on if p['pos'] in ('D','M') and s.box[p['name']]['yc'] and s.agents[p['name']].played>=55]
    if booked and minute>=60 and 'card_sub' not in state['used']:
        before = [p['name'] for p in s.on]
        out = max(booked,key=lambda p:s.agents[p['name']].played)
        if call_id(s,mm,'card_protection_sub') not in disabled_calls:
            engine._sub_window(s,o,mm,1,rng,events,force=out)
        after = [p['name'] for p in s.on]
        log(s,mm,'card_protection_sub',before,after,'booked_workload', 'accepted' if before!=after else 'rejected','lineup_window')
        if before != after:
            state['used'].add('card_sub')
    # Tactical choices reuse the existing actual-player replacement/shape machinery.
    action = 'sub_pace' if mode=='attack' else 'sub_protect' if mode=='protect' else None
    if action and minute>=70 and action not in state['used']:
        before = [p['name'] for p in s.on]
        ok = engine._tactical_sub(s,o,mm,action,rng,events) if call_id(s,mm,action) not in disabled_calls else False
        after = [p['name'] for p in s.on]
        log(s,mm,action,before,after,'chasing_or_protecting', 'accepted' if ok else 'rejected','lineup_role_window')
        state['used'].add(action)  # bounded attempt; no repeated every-minute rejection spam
    # If a named taker went off, choose the best available measured rate, no invented specialist.
    for field,key in (('pen_taker','xg90'),('dfk_taker','sh90')):
        old = getattr(s,field)
        pool = [p for p in s.on if p['pos']!='G']
        if old not in on and pool:
            new = max(pool,key=lambda p:p.get(key,0))['name']
            setattr(s,field,new)
            log(s,mm,'reassign_'+field,old,new,'eligible_rate_prior_not_measured_specialist',mechanism='set_piece_taker')
    if not action and not booked:
        log(s,mm,'no_change',None,None,'no_eligible_trigger',mechanism='none')


def summary(logs):
    from collections import Counter
    c=Counter((x['action'],x['effect'],x['status']) for run in logs for x in run)
    return [dict(action=a,effect=e,status=s,count=n) for (a,e,s),n in c.items()]
