# Line Bookie v1.0.1: bundled sport data

A fresh clone now works at boot: the sports data we fetched ships in the repo, so `python line_bookie.py` and the
sims run without a first sync. Every ticket still waits for your typed confirmation (unchanged from v1.0.0).

## Bundled data

The data we fetched ships in the repo, so a fresh clone runs sims at boot with no first sync. It lives where the
bookie already looks (`bots/line bookie/<sport>/data/`), so there is nothing to unpack.

- **NBA** (`basketball/data/`, ~56 MB): 30 teams with rosters, player files, coaches and schemes, depth charts,
  box-score logs, lineups, injuries snapshot, 2023-24 to 2026-27 game logs and priors, tracking and running data,
  referees, rookie estimates, news cards, and the public play-by-play / shot archives (`_public/*.tar.xz`). Fetched
  through 2026-11-13.
- **Soccer** (`soccer/data/`, ~134 MB): EPL, La Liga, Bundesliga, Ligue 1, Serie A and MLS clubs, plus European and
  domestic-cup clubs; matches, lineups, player stats, profiles, summaries and xG for 2025-26 and 2026-27, strength
  ratings, transfers, injuries. Fetched through 2026-11-13.
- **Weather** (`weather/data/`): the 24 Kalshi stations, neighbors and NWS grid points.
- **NFL, MLB, NHL, college basketball, college football**: rosters and schedules (2026-10-27), data only (see Future updates).
- **Soccer mismatch backtest** (`state/extra_patterns/soccer_mismatch_backtest.json`): derived model calibration.

What never ships: our logs, bet / order / fill history, decisions, receipts, ledgers, account and balance state,
comms and inboxes, autopsies, packets and diag output, per-team LEARNINGS notebooks (the bookie creates fresh ones),
caches, backups and keys. Refresh the data any time with the same fetch commands (they overwrite in place):

```
cd "bots/line bookie/soccer/micro" && python soccer_sim.py fetch --league epl
cd "bots/line bookie/basketball"   && python micro/team_tracker.py --all
```

## Future updates

Data or code for these is referenced in the repo, but there is no sim, packet or Kalshi lane for them yet. They are
coming in future updates; until then nothing in this list builds packets or tickets.

- **NFL** (`bots/line bookie/football/`): rosters and the 2026 schedule ship (synced 2026-10-27). Sim not wired (`config/settings.json` `wired: false`).
- **MLB** (`baseball/`): rosters and the 2027 schedule ship (synced 2026-10-27). Sim not wired.
- **NHL** (`hockey/`): rosters and the 2026-27 schedule ship (synced 2026-10-27). Sim not wired.
- **College basketball, men's D1** (`college_basketball/`): rosters and the 2026-27 schedule ship (synced 2026-10-27). Sim not wired.
- **College football, FBS** (`college_football/`): rosters and the 2026 schedule ship (synced 2026-10-27). Sim not wired.
- **More soccer competitions:** Liga MX, Leagues Cup, Concacaf Champions Cup and the MLS Cup playoffs are not fetched yet (MLS regular-season games are). Second divisions (Championship, Segunda, 2. Bundesliga, Serie B, Ligue 2) and other top flights (Eredivisie, Primeira Liga, Super Lig, Belgian Pro League, Scottish Premiership) appear only as cup or European opponents, with no league data or sims of their own.
- **Kalshi weather beyond daily highs and lows:** rain, snow and other temperature markets (`KXRAIN`, `KXSNOW`, `KXTEMP`) are recognized but not simmed.
- **Other Kalshi sectors:** WNBA (only a ticker-prefix rule exists today), and politics, economics, tennis, golf and MMA (not in the code yet).

## Tests
Offline suite (network blocked, orders locked): 554 run, 552 pass, 2 skipped (they need a sim packet from your own
run, which never ships). Confirmation-gate tests, extras and the smoke run pass. The gate files are unchanged.

## Upgrading
`git pull` (or download this release). Your `bots/.env`, logs, state and comms are untouched.

Not financial advice. MIT license, no warranty.
