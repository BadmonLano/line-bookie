# football (NFL) - Line Bookie sport folder

Status: data only (rosters + schedule ship in the public repo). NOT wired into line_bookie.py, the cadence, the slate or the menu yet: the sim is a future update.

Layout mirrors basketball/ and soccer/:
- config/settings.json  enabled=false
- data/teams/<division>/<team>/team.json, roster.json  (ESPN public API)
- data/schedule/schedule_2026.json  (regular season weeks 1-18)
- cache/, logs/  empty
- data/teams/<division>/<team>/LEARNINGS.md  agent notebooks

Synced 2026-10-27T18:00:19+00:00

Divisions:
- AFC East: BUF, MIA, NE, NYJ
- AFC North: BAL, CIN, CLE, PIT
- AFC South: HOU, IND, JAX, TEN
- AFC West: DEN, KC, LAC, LV
- NFC East: DAL, NYG, PHI, WSH
- NFC North: CHI, DET, GB, MIN
- NFC South: ATL, CAR, NO, TB
- NFC West: ARI, LAR, SEA, SF
