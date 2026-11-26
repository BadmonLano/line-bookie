# Line Bookie: future updates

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

See the README for what ships today (Bundled data).
