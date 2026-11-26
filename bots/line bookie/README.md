# Line Bookie

**Line Bookie is an always-on loop.** It is meant to run continuously, 24/7 or inside the active hours you set, on its configured cadence. You don't start it per game. Nobody has to babysit it.

## What the loop does
- `line_bookie.py --headless` starts a supervisor. The supervisor runs the real loop as a child process and relaunches it when the code changes (same-window supervisor in line_bookie.py).
- The loop ticks every 60 s and rescans the slate every 15 min (line_bookie.py cadence section). Each game gets these steps:
  - warmup at T-180
  - sims at T-90 (NBA) or T-105 (soccer)
  - packet at T-60 (NBA) or T-75 (soccer, `soccer_packet_lead_minutes`)
  - lineup re-checks until T-5
  - settle and autopsy after the final
- Due steps fire by earliest deadline first, so a busy NBA night can't push soccer packets past kickoff.
- Packets go to `comms\inbox`, and the agent in the chair (skills\betting-machine, with sub-skill skills\betting-dna) suggests a ticket or passes on each one. Every ticket waits for your confirmation (`python line_bookie.py confirm`).

## Settings (config\bookie_tunables.json)
- `cadence_enabled`: master on/off (public default on). Even on, the loop only builds packets and parks tickets; nothing is sent until you confirm it.
- `active_hours`: `"HH:MM-HH:MM"` in ET. It can wrap past midnight, e.g. `06:00-02:00`. Blank means 24/7. Outside the window the loop stays running but fires nothing.
- `packet_lead_min`, `soccer_packet_lead_minutes`, `cadence_warmup_min`, `cadence_recheck_min`: control the step timing.
- `lane_nba`, `lane_soccer`, `lane_weather`: turn each lane on or off. All three ship on; weather is the labeled example lane (packets tagged `example_lane`).


## Canonical commands
- UI: `python line_bookie.py` or `Start Line Bookie.bat`
- Headless loop: `python line_bookie.py --headless` or `Line Bookie Headless.bat`
- No loop: `python line_bookie.py --help`, `--plan`, `--status`, `--stop`
- Yes/no on tickets: `python line_bookie.py confirm` lists them; after the owner's yes `confirm <id> --yes`, after a no `confirm <id> --no` (or `deny <id>`). At the keyboard: Menu -> 8 Agent desk -> 4.
- Coach toggle: `python line_bookie.py coach on|off|status` or `Coach Mode.bat`.
- Other former standalone tools are subcommands of `line_bookie.py` (see `python line_bookie.py --help` and AGENT_INTERFACE.md).

## Sub-bots
The menu and `--headless` also start `..\sub-bots\` (security_warden with heartbeat_writer, log_janitor, code_tuner) as child processes; they stop when Line Bookie exits. They observe and report to the repo `inbox\` and `HEARTBEAT.md` and can never order or confirm. `LB_SUB_BOTS=off` in `bots\.env` turns them off; `..\sub-bots\Start Sub-Bots.bat` runs them alone. See `..\sub-bots\README.md`.

## Start it and keep it running
- Manual start: double-click `Line Bookie Headless.bat` and leave the window open. Only one instance can run at a time (`logs\cadence.lock`).
- Auto-start on boot: run `Install Autostart.bat` once. It puts a launcher in your Windows Startup folder, so the loop comes back after a reboot or login. To undo it, delete `Line Bookie Loop.bat` from `shell:startup`.
- Health check: `logs\cadence.jsonl` should get new lines during active hours, and `python line_bookie.py --plan` lists the upcoming fires.

## Alerts (keeping the inbox calm)
Telegram pings (optional) only go out for tickets waiting for you, bets, autopsies of games that had tickets, and the nightly close. Passes are logged but don't ping you.

## Real-game player/coach build (November 10, 2026)
- **Agent flow (2026-11-12):** betting-machine SKILL.md "THE FLOW" is the one canonical betting flow (live games bettable after a live box-score re-price; file the ticket when execution_readiness allows; it waits for the user's confirmation (public build)).
- **REVISED 2026-11-12 (coach timeout revision, see docs/coach_timeout_revision.md):** the coach read is now ONE real coached game (integer final). Each coach makes one pregame call, then gets a live model call at EVERY timeout with the game state, and the revised plan replaces its dials. Each team keeps its last 2 timeouts for the final 5:00 of Q4 + OT (engine-enforced). A non-Grok coach failure falls back to Grok once and is recorded; a Grok failure keeps the plan and is logged as coach_failure. The coached MC and coached_mc_runs.json are out of the product path (optional labeled extra, off). Raw 1000-sim MC unchanged. Coach identity per side comes from basketball/config.json coach_matchup. The bullets below describe the Nov 10 build.
- (Nov 10, superseded for the coach read) Compact NBA coached Monte Carlo: `basketball/micro/realgame.py`; every run has player state, real active stints, local compiled coach rules, exact seconds, scoring and plus/minus ledger. No LLM calls inside games. The card replays stored run 0, never a separately selected win.
- Soccer extends `sc_engine.py` with `sc_realgame.py`: inherited profiles, card/workload protection, chasing/protecting actual-player subs, role opportunity and eligible takers. Existing goal-scale/nightly refit/weather remain intact.
- Decision JSONL sidecars are hashed and indexed by run; packet inventory distinguishes transition changes, rejected/no-op calls and observation-only records. A changed transition is NOT proof a call moved a real score. Whole-policy seed-paired ablation reports uncertainty and RNG divergence; bounded run-0 call-removal replays report which sampled calls moved the simulated score versus no score change, with unmeasured calls explicit. These are single-seed sensitivity, not real-world causal credit.
- Raw NBA remains the established legacy forecast; clocked coached-vs-raw deltas include an engine change and must not be labeled pure coach value. Same-engine controls are provided for policy auditing. Agent final adoption/parlay rails unchanged.
- Coach scorecards separate eligible forecast scoring, observed-coach resemblance (unavailable without observed calls), and within-model deltas. No accuracy claim, self-win learning or automatic plus/minus dial.
- Research gates remain explicit: dated five-on-five stints/tracking, coach-personalization fitting, held-out skill/action calibration, full-slate p50/p95/memory/provider-cost benchmark, and event-keyed ensemble call counterfactuals beyond the bounded single-seed audit. Spatial/optimizer research is NOT silently promoted to primary forecasting.
- Commands stay canonical: `python line_bookie.py <sub>`; one root Python file, all sim helpers under sport folders. Offline checks always use `LB_ORDERS_LOCK=1`; do not launch the loop, the agent or the gateway for tests.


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
