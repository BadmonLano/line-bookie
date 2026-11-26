# Line Bookie: basketball

Player data -> Monte Carlo possession sims -> (optional) coached game -> The agent package.
Places no orders.

## Run it

    python line_bookie.py                    # menu: Sectors -> 1 Basketball
    python basketball\basketball.py          # same Basketball menu, no sector screen

Basketball menu:

    1  Sim a game        Today / Upcoming by date / Browse by team / Manual matchup (any 2 of 30) / Random
                         options: sims, mode regular|cup|playoff, rotation, injuries live|none|manual, neutral
                         -> win %, score range, spread/total, average box, PNG card, packet saved
                         -> "Hand this sim to the coaches? (y/n)"
                              n = done (sim only)
                              y = coaches: 1 heuristic (offline, no API) | 2 live Grok/Gork (asks before any API call)
                                  -> levers each coach pulled, coached-vs-sim table, featured game box, card
                                  -> "Send to agent (The agent inbox)? (y/n)"
    2  Data / updates    staleness per job, run all / one job now, dry-run a job, view / edit overrides, tail log
    3  Automated runs    auto-sim upcoming games (OFF by default), send to agent (off), coach side mode, updater on/off
    4  Coach side log    Grok/Gork side assignment + results (side-bias check)
    q  Back

CLI (no menu):

    python line_bookie.py basketball sim NYK BOS [--sims 1000 --mode cup --injuries none --neutral --date 2026-10-23]
    python line_bookie.py basketball coach NYK BOS --provider heuristic          # offline
    python line_bookie.py basketball coach NYK BOS --provider live                # asks, then 2 xAI calls
    python line_bookie.py basketball coach NYK BOS --provider live --yes --send   # no prompt, then inbox
    (add --brief legacy to use the old 12.6k-token packet for one run)
    python line_bookie.py basketball update --status | --job status | --job all --dry | --due

Teams can be the folder name (`knicks`), any abbreviation (`NY`, `NYK`) or part of the name.
Packets: `basketball\packets\games\<stamp>_<AWAY>_at_<HOME>\` (sim.json, sim_card.png, coached.json, coached_card.png).
The agent package: `bots\line bookie\comms\inbox\line_bookie - basketball_<AWAY>_at_<HOME>_<stamp>.json` (only when you say yes).
Closing lines: a sim of a SCHEDULED game with live injuries appends `closing_lines.jsonl` (manual matchups never do).

## What updates by itself

Nothing is scheduled in Windows. The updater runs while the menu is open (a background
thread; each job is its own child process, so a crash or hang never touches the sim) and stops
when you close it. On open it runs whatever is due.

| job | every | source | what |
|---|---|---|---|
| rollover | 24h | local | new season: freeze `data\priors\<last>.json`, switch the season |
| status | 12h | ESPN | roster membership (arrived/departed), injuries, status news, schedule dates |
| rosters_stats | 24h | ESPN | full roster sync, full schedule (new Cup games), season stats + game logs |
| depth | 24h | ESPN | depth charts |
| rookies | 24h | ESPN | draft slot + college/G League estimate for any no-history player |
| gamelogs | 24h | stats.nba.com (home IP) | this season's league game log -> form tails (in season only) |
| nba_weekly | 7d | stats.nba.com (home IP) | advanced/synergy/shooting/clutch --overwrite + tendencies (in season only) |
| pretip | per game | ESPN | injuries + depth for both teams, 90 to 0 minutes before tip |

Failures: 3 tries (30s, 120s backoff), then retry in 2h. Log `basketball\logs\updater.log`, status
`basketball\logs\updater_status.json`. Stale data never stops a sim: the packet, card and menu say
`STALE: <jobs>` (and `pretip` when a game inside 2h of tip had no pre-tip refresh).
stats.nba.com blocks datacenter IPs. Those two jobs only work from this PC.

Role changes: once a player has 3+ games this season, his last 8 games' MPG is blended into his
minutes target (up to 50%, only when 3+ minutes off). A starter the depth chart demotes also
loses the starter-minutes floor. The season blend stays underneath.

## Overrides  `basketball\data\overrides.json`

Edit from the menu (2 -> 5) or by hand. The updater never writes this file.

    {"teams": {"knicks": {
        "out":         ["Jalen Brunson"],
        "available":   ["Mitchell Robinson"],
        "starter":     {"Miles McBride": "SG"},
        "minutes_cap": {"OG Anunoby": 24},
        "until":       "2026-11-01",
        "note":        "why"}}}

`out` beats the injury feed, `available` ignores a wrong Out tag, `starter` forces the depth-chart
starter, `minutes_cap` caps that game's minutes (extra minutes go to the rest of the rotation).
`until` expires the whole team block. Backtests (historical roster mode) ignore overrides.

## Coaches (compact briefing, 2026-10-17)

`micro\coach_brief.py`. Each coach gets ONE call before tip (2 per game; +1 only to repair a
malformed reply): a ~560-token briefing (game line, own rotation name|slot|min|usg|ts|plays|tags|
backup, OUT, opponent threats vs your D, play-type edges both ways) plus a ~265-token system
prompt. Grok and Gork get the identical text; Gork's starts with "Enter gork mode.".
Reply = JSON: up to 4 levers (`minutes P +-1..6`, `start P for Q`, `feature P`, `fade P`,
`run PLAY`, `avoid PLAY`, `pace up|down`, `lock_in`, `ride_it_out`) and up to 3 timeout rules
(`down N` / `run N` -> feature|fade|run|avoid|lock_in), which the ENGINE fires (no mid-game calls).
Levers map to bounded dials (actions.py pulls, jgame clamps). Unknown players/plays are dropped,
values clipped, notes go to `logs\coach.log` and coached.json; two bad replies = neutral + flag.
Output: coached Monte Carlo (same sims, seed, intensity as the sim, so the difference is the
levers) vs the uncoached sim (win %, margin, total, key player lines); timeout-rule effect from
200 paired single games; one featured game for the card. The agent package carries all three.
`config.json` `coach_brief`: compact (default) | legacy. Sides: seeded coin flip per game
(coach.sides = coin_flip | fixed | alternate); every coached game (levers + rules) is logged to
`basketball\logs\coach_sides.jsonl`. Team defensive Transition/Cut/Putback/Misc comes from
`team_tracker.py --def-extra` (weekly job) into `opponent_play_types_extra` (briefing only; engine unchanged).

## Tests

`diag\` only: `schedule_matchups.py` (every scheduled game through the loader), `data_audit.py`,
`verify_overrides.py`, `verify_updater.py`, `coach_packet_dump.py` (exact coach prompts, no API),
`brief_proposal.py` (original proposal), `coach_brief_test.py` (compact prompt dump + stub/invalid/
malformed replies, timeout rules, coached MC; no API), `calib_league.py`. Test env: `BB_PACKETS`,
`BB_COACH_SIDES`, `BB_NO_CLOSING=1`, `KALSHI_INBOX`, `KALSHI_UPDATER_STATUS`, `BB_NO_BACKGROUND=1`.
