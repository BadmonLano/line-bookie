# college_basketball (Men's College Basketball (D1)) - Line Bookie sport folder

Status: data only (rosters + schedule ship in the public repo). NOT wired into line_bookie.py, the cadence, the slate or the menu yet: the sim is a future update.

Layout mirrors football/:
- config/settings.json  enabled=false, wired=false
- data/teams/<conference>/<team>/team.json, roster.json  (ESPN public API)
- data/schedule/schedule_2026_27.json  (regular season, 20261101-20270316)
- cache/, logs/  empty
- data/teams/<conference>/<team>/LEARNINGS.md  agent notebooks

Synced 2026-10-27T18:04:06+00:00

Conferences:
- America East Conference: BING, BRY, ME, NJIT, UALB, UMBC, UML, UNH, UVM
- American Conference: CLT, ECU, FAU, MEM, RICE, TEM, TLSA, TULN, UAB, UNT, USF, UTSA, WICH
- Atlantic 10 Conference: DAV, DAY, DUQ, FOR, GMU, GW, JOES, LAS, LUC, RICH, SBU, SLU, URI, VCU
- Atlantic Coast Conference: BC, CAL, CLEM, DUKE, FSU, GT, LOU, MIA, NCSU, ND, PITT, SMU, STAN, SYR, UNC, UVA, VT, WAKE
- Atlantic Sun Conference: BELL, FGCU, JAX, LIP, STET, UNF, UWF
- Big 12 Conference: ARIZ, ASU, BAY, BYU, CIN, COLO, HOU, ISU, KSU, KU, OKST, TCU, TTU, UCF, UTAH, WVU
- Big East Conference: BTLR, CONN, CREI, DEP, GTWN, HALL, MARQ, PROV, SJU, VILL, XAV
- Big Sky Conference: EWU, IDHO, IDST, MONT, MTST, NAU, PRST, SUU, UNCO, UTU, WEB
- Big South Conference: CHSO, GWEB, HPU, LONG, PRES, RAD, UNCA, UPST, WIN
- Big Ten Conference: ILL, IOWA, IU, MD, MICH, MINN, MSU, NEB, NU, ORE, OSU, PSU, PUR, RUTG, UCLA, USC, WASH, WIS
- Big West Conference: CBU, CP, CSUB, CSUF, CSUN, LBSU, SAC, UCI, UCR, UCSB, UCSD, UVU
- Coastal Athletic Association: CAM, COFC, DREX, ELON, HAMP, HOF, MONM, NCAT, NE, STBK, TOW, UNCW, W&M
- Conference USA: DEL, FIU, JXST, KENN, LIB, MOST, MTSU, NMSU, SHSU, WKU
- Horizon League: CLE, DETM, GB, IUIN, MILW, NIU, NKU, OAK, PFW, RMU, WRST, YSU
- Ivy League: BRWN, COLU, COR, DART, HARV, PENN, PRIN, YALE
- Metro Conference: CAN, FAIR, IONA, MAN, MRMK, MRST, MSM, NIA, QUIN, RID, SHU, SIE, SPU
- Mid-American Conference: AKR, BALL, BGSU, BUF, CMU, EMU, KENT, M-OH, MASS, OHIO, TOL, WMU
- Mid-Eastern Athletic Conference: COPP, DSU, HOW, MORG, NCCU, NORF, SCST, UMES
- Missouri Valley Conference: BEL, BRAD, DRKE, EVAN, ILST, INST, MUR, SIU, UIC, UNI, VAL
- Mountain West Conference: AF, GCU, HAW, NEV, SJSU, UCD, UNLV, UNM, UTEP, WYO
- Northeast Conference: CCSU, CHST, FDU, LEM, LIU, MERC, NHVN, STO, WAG
- Ohio Valley Conference: EIU, MORE, SEMO, SIUE, TNST, UTM, WIU
- Pac-12 Conference: BOIS, CSU, FRES, GONZ, ORST, SDSU, TXST, USU, WSU
- Patriot League: AMER, ARMY, BU, BUCK, COLG, HC, L-MD, LAF, LEH, NAVY
- Southeastern Conference: ALA, ARK, AUB, FLA, LSU, MISS, MIZ, MSST, OU, SC, TA&M, TENN, TEX, UGA, UK, VAN
- Southern Conference: CIT, ETSU, FUR, MER, SAM, TNTC, UNCG, UTC, VMI, WCU, WOF
- Southland Conference: AMCC, ETAM, HCU, LAM, MCN, NICH, NOLA, NWST, RGV, SELA, SFA, UIW
- Southwestern Athletic Conference: AAMU, ALCN, ALST, BCU, FAMU, GRAM, JKST, MVSU, PV, SOU, TXSO, UAPB
- Summit League: KC, NDSU, OMA, ORU, SDAK, SDST, STMN, UND
- Sun Belt Conference: APP, ARST, CCU, GASO, GAST, JMU, LT, MRSH, ODU, TROY, UL, ULM, USA, USM
- United Athletic Conference: ACU, APSU, CARK, EKU, LR, TAR, UNA, UTA, WGA
- West Coast Conference: DEN, LMU, PAC, PEPP, PORT, SCU, SEA, SF, SMC, USD
