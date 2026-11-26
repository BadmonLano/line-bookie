"""Synthetic readiness metadata for isolated schema fixtures, NEVER real source claims."""
from datetime import datetime, timezone

def fresh_fixture(packet, lane=None, now=None):
    now = now or datetime.now(timezone.utc)
    lane = lane or ('weather' if str(packet.get('game_key','')).startswith('weather:') else 'soccer' if str(packet.get('game_key','')).startswith('soccer:') or packet.get('sector')=='soccer' else 'nba')
    packet['bet_probability_layer'] = 'weather_model_mc' if lane=='weather' else 'raw_mc'
    packet['coach_mode'] = 'on'
    packet['coach_status'] = {'status':'ok', 'source':'SYNTHETIC TEST FIXTURE'}
    packet['coach_failed'] = False
    packet['readiness_sources'] = [{'kind':k,'side':s,'source':'SYNTHETIC TEST FIXTURE ONLY','as_of':now.isoformat()} for k in ('team_data','injury','lineup') for s in ('home','away')]
    if lane=='weather':
        packet['lineup_check']={'source':'SYNTHETIC TEST STATION','last_obs_utc':now.isoformat()}
        packet['sources']={'nws_updated':now.isoformat()}
    return packet
