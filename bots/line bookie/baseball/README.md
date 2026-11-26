# baseball (MLB) - Line Bookie sport folder

Status: data only (rosters + schedule ship in the public repo). NOT wired into line_bookie.py, the cadence, the slate or the menu yet: the sim is a future update.

Layout mirrors football/:
- config/settings.json  enabled=false, wired=false
- data/teams/<division>/<team>/team.json, roster.json  (ESPN public API)
- data/schedule/schedule_2027.json  (regular season, 20270301-20271006)
- cache/, logs/  empty
- data/teams/<division>/<team>/LEARNINGS.md  agent notebooks

Synced 2026-10-27T18:04:06+00:00

Divisions:
- American League Central: CHW, CLE, DET, KC, MIN
- American League East: BAL, BOS, NYY, TB, TOR
- American League West: ATH, HOU, LAA, SEA, TEX
- National League Central: CHC, CIN, MIL, PIT, STL
- National League East: ATL, MIA, NYM, PHI, WSH
- National League West: ARI, COL, LAD, SD, SF
