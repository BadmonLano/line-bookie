# Line Bookie: weather (EXAMPLE LANE)

> Public build: this lane ships **on** (`lane_weather` true) as a worked example to study and adapt. The loop
> (`cadence_enabled`) runs its jobs on any OS. Its packets carry `example_lane: true`, and any ticket your agent
> files from them waits for your yes like every other lane. Turn it off with `lane_weather` in Menu -> 5 Settings
> (or `LB_WEATHER_LANE=off` in `bots/.env`).

Kalshi daily high/low temperature markets (24 US cities). Free public data only. The lane itself places no orders: your agent may suggest tickets from its packets, and they wait for your yes.

## Layout
    micro\     scripts (wx_*.py)            config\   wx_live_config.json (tracker knobs)
    data\      stations.json (city -> settlement station, series)
    cache\     wx.sqlite (obs, CLI, forecasts, NBM, Kalshi markets+candles), wx_ens.sqlite, wx_live_hourly_<ST>.csv
    logs\      *.log, updater_status.json, market\wx_live_flags.jsonl, autopsy\wx_live_results.jsonl
    diag\      backtest reports/CSVs, replay CSVs, kalshi_board_7d_*.csv
    packets\   (reserved)      _archive\   backups (never delete)

## Scripts (run from micro\)
    python wx_collect.py all [--st NYC]          collect CLI, forecasts, NBM, ASOS, Kalshi settled + candles
    python wx_stations.py                        rebuild data\stations.json from Kalshi series rules
    python wx_ensemble_saver.py                  save ensemble snapshot (runs for real, no dry mode)
    python wx_backtest.py ...                    layered NYC backtest (reports in diag\)
    python wx_paper.py log|grade|report          scheduled paper log at fixed decision times
    python wx_live.py once|run|grade|report      live game-day tracker (paper flags)
    python wx_live.py replay|study               walk-forward replay of the flag logic
    python wx_updater.py saver|daily|paper|live|status   what the loop runs (or run one by hand)
    diag\mkt_line_stats.py                       Kalshi favorite hit-rate / miss stats (run inside diag\)
    python wx_mos.py [--st NYC] [--kind high]     per-station correction layers backtest (diag\wx_mos_layers_*.csv), see PLAN.md

## Scheduled by the loop (any OS; `python line_bookie.py --headless`, working dir micro\)
    wx_updater.py live    every 15 min   (packets; gated by cadence_enabled + lane_weather)
    wx_updater.py paper   every 15 min
    wx_updater.py saver   01:30 07:30 13:30 19:30
    wx_updater.py daily   09:45
    Each job runs as a background process (logs\weather_lane.log), at most 20 min. No scheduled tasks needed.
    (wx_live.py is NOT scheduled.)

## Cities -> settlement station (NWS CLI, climate day = midnight-midnight local standard time)
    ATL KATL  AUS KAUS (Bergstrom, not Camp Mabry)  BOS KBOS  DCA KDCA  DEN KDEN (airport, ~20mi NE of downtown)
    DFW KDFW (not Love Field)  EWR KEWR  HOU KHOU (Hobby)  LAS KLAS  LAX KLAX  MDW KMDW (Midway, not O'Hare)
    MIA KMIA  MSP KMSP  MSY KMSY  NYC KNYC (Central Park, hourly METAR only)  OKC KOKC  PHL KPHL  PHX KPHX
    SAN KSAN  SAT KSAT  SDF KSDF (series title says SATX)  SEA KSEA  SFO KSFO  TTN KTTN

## Parity packets (2026-10-28) - micro\wx_packets.py
Same shape as sports packets so the chair reasons the same way. Run by the loop
(wx_updater.py live, every 15 min) and gated by the ONE switch: config\bookie_tunables.json cadence_enabled + lane_weather.
    slate_package    07:00 ET today, 21:30 ET tomorrow preview
    game_package     LOW 08:00 local, HIGH 10:00 local   (sim per bracket, Kalshi bid/ask/size/vol/OI, edge after fees,
                     sources NBM/HRRR/GFS/ECMWF/ICON/GEM/NWS office/ensemble, data_conflicts, story + AFD, lineup_check = obs freshness,
                     sim_runs_info, stake_zone, learnings excerpt, decision fields)
    packet_update    HIGH 13:00 local (always), 16:00 local (if material change); LOW 16:00 local (if material change)
    autopsy          10:00 + 15:30 ET for yesterday -> appends a Result stub to weather\locations\<ST>\LEARNINGS.md
    python wx_packets.py all|market|slate|autopsy --out <dir>   dry runs;   python wx_packets.py validate <dir>
State: logs\wx_packets_state.json; ledger logs\market\wx_packets.jsonl; kept copies packets\sent\.


## Weather settlement-sensor shadow environment (2026-11-10)
- Canonical commands: `python line_bookie.py weather-sensor once` (all configured cities), `... once --cities NYC,HOU,AUS`, and `... grade`. Each command forces `LB_ORDERS_LOCK=1` in its own process. They do not start services.
- One stable environment file per city/climate date: `weather/shadow/sensor/YYYY-MM-DD/CITY.json`. Sections: `where`, `now`, `around`, `models`, `dead_brackets`, `book`, `gap`, `grade`. Prediction snapshots are append-only in `predictions.jsonl`; raw public-source evidence is retained separately; `grade.json` and `settlements.json` are research-only, with idempotent append-only settled autopsies in `grades.jsonl` (truth revisions retained).
- Exact settlement station, not nearest city: each series is checked against current Kalshi `rules_primary` CLI code and public NWS station identity, using the built-in CLI-to-ICAO registry. NYC=KNYC Central Park, HOU=KHOU Hobby (not IAH), AUS=KAUS Bergstrom (not Camp Mabry). Missing/mismatched rules explicitly invalidate the snapshot.
- Neighbor-first: one bulk IEM ASOS/METAR request obtains target+neighbors. Files disclose temperature/dewpoint/sky/wind, 3-hour change, printed sample extremes, neighbor hot/cold differences, cloud breaks/wind shifts and exploratory lag alignment. Rounding uses conservative +/-1F bounds; samples are NOT official final daily extremes.
- This is NOT a replacement weather model. It reuses the unchanged `weather/micro/wx_packets.py::simulate` t6/observation/rest-hourly engine and existing calibrated uncertainty. The neighbor probe changes only a shadow copy of remaining forecast hours: 0.25 times median neighbor-vs-target 3-hour change, capped +/-2F. That is an unearned ablation hypothesis, not measured skill. Applied neighbor weight=0.
- Model metadata lists HRRR, NBM, ECMWF and configured other centers. The free provider metadata API supplies genuine published initialization/availability ages for HRRR, NBM and ECMWF (https://open-meteo.com/en/docs/model-updates). Seamless composites remain unknown, and forecast responses are not pinned to those published runs (10-minute replication caveat). NWS grid issue age is recorded as human forecast issuance, not NWP initialization. AFD sense is not fitted in this neighbor-first pass. Existing measured model bias is disclosed/applied once. Unknown/composite or unpinned runs remain an explicit gap blocker.
- Gap gate: disagree with BOTH unanchored blend and executable book on the same side by more than the existing rounded taker fee plus 5 percentage points noise. Within 2pp of book midpoint = pin, not edge. Shadow probes also respect the existing 5c floor and 98c ceiling; sub-5c lottery prices cannot earn a sense. Three distinct observation timestamps, >=30 minutes apart and <=2h apart, with no reversal, are required. All outputs remain `STAND_DOWN`, including research candidates.
- Grader locks the first eligible prospective snapshot per city/day/kind and version, grades against settled Kalshi `expiration_value` matching the contract's CLI code, and logs residual, Brier and fixed-size hypothetical post-fee results for baseline versus neighbor ablation. Preliminary observations and NBM are not settlement truth. No historical backfill is called a locked forecast. At least 20 distinct settled days, 20 hypothetical contracts, improved settled absolute error AND positive post-fee result/uplift are required just for human review; no automatic promotion, weights remain zero. Cloud/wind/obs-pace/AFD/marine-layer are context-only until independently ablated.
- The sensor file is environment/context only. It is NOT a bet packet, intent, size input, chair order reference, or live inbox feed. Never turn its gaps into orders. Existing live weather lane and every existing clamp remain unchanged; soccer weather still ignores n<20 and clamps supported buckets to +/-3%. No recurring collector is installed or started by this change.
