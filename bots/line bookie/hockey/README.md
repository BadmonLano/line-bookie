# hockey (NHL) - Line Bookie sport folder

Status: data only. NOT wired into bookie.py, cadence.py, slate.py or the menu. Desk-only, not in the public repo.

Layout mirrors football/:
- config/settings.json  enabled=false, wired=false
- data/teams/<division>/<team>/team.json, roster.json  (ESPN public API)
- data/schedule/schedule_2026_27.json  (regular season, 20261001-20270420)
- cache/, logs/  empty
- data/teams/<division>/<team>/LEARNINGS.md  agent notebooks

Synced 2026-10-27T18:04:06+00:00

Divisions:
- Atlantic Division: BOS, BUF, DET, FLA, MTL, OTT, TB, TOR
- Central Division: CHI, COL, DAL, MIN, NSH, STL, UTAH, WPG
- Metropolitan Division: CAR, CBJ, NJ, NYI, NYR, PHI, PIT, WSH
- Pacific Division: ANA, CGY, EDM, LA, SEA, SJ, VAN, VGK
