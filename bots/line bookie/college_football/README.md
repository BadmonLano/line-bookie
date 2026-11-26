# college_football (College Football (FBS)) - Line Bookie sport folder

Status: data only (rosters + schedule ship in the public repo). NOT wired into line_bookie.py, the cadence, the slate or the menu yet: the sim is a future update.

Layout mirrors football/:
- config/settings.json  enabled=false, wired=false
- data/teams/<conference>/<team>/team.json, roster.json  (ESPN public API)
- data/schedule/schedule_2026.json  (regular season, 20260820-20261213)
- cache/, logs/  empty
- data/teams/<conference>/<team>/LEARNINGS.md  agent notebooks

Synced 2026-10-27T18:05:52+00:00

Conferences:
- American Conference: ARMY, CLT, ECU, FAU, MEM, NAVY, RICE, TEM, TLSA, TULN, UAB, UNT, USF, UTSA
- Atlantic Coast Conference: BC, CAL, CLEM, DUKE, FSU, GT, LOU, MIA, NCSU, PITT, SMU, STAN, SYR, UNC, UVA, VT, WAKE
- Big 12 Conference: ARIZ, ASU, BAY, BYU, CIN, COLO, HOU, ISU, KSU, KU, OKST, TCU, TTU, UCF, UTAH, WVU
- Big Ten Conference: ILL, IOWA, IU, MD, MICH, MINN, MSU, NEB, NU, ORE, OSU, PSU, PUR, RUTG, UCLA, USC, WASH, WIS
- Conference USA: DEL, FIU, JXST, KENN, LIB, MOST, MTSU, NMSU, SHSU, WKU
- FBS Independents: CONN, ND
- Mid-American Conference: AKR, BALL, BGSU, BUF, CMU, EMU, KENT, M-OH, MASS, OHIO, SAC, TOL, WMU
- Mountain West Conference: AF, HAW, NDSU, NEV, NIU, SJSU, UNLV, UNM, UTEP, WYO
- Pac-12 Conference: BOIS, CSU, FRES, ORST, SDSU, TXST, USU, WSU
- Southeastern Conference: ALA, ARK, AUB, FLA, LSU, MISS, MIZ, MSST, OU, SC, TA&M, TENN, TEX, UGA, UK, VAN
- Sun Belt Conference: APP, ARST, CCU, GASO, GAST, JMU, LT, MRSH, ODU, TROY, UL, ULM, USA, USM
