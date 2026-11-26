<p align="center"><img src="assets/line_bookie_logo.png" alt="Line Bookie" width="320"></p>

# Line Bookie

*The sims set the line. You make the call.*

Line Bookie is a Kalshi sports desk that an **SI agent runs with a human owner**. It syncs rosters, injuries and schedules, runs 1000-game Monte Carlo sims for every NBA and soccer game (plus a weather lane that ships on as a labeled example), lets two SI coaches play one real coached game against each other, and attaches live Kalshi prices and sim hit rates to every line. It writes one "packet" per game to an inbox. Your agent reads the packet with the skills in `skills/`, builds a ticket (box score, legs, combos, stake and price) and files it. **Line Bookie then waits for you.** Your agent shows you the ticket and asks "Place this bet? yes/no". Nothing goes to Kalshi until you say yes to that exact ticket.

**Venue:** Kalshi (US, CFTC-regulated event contracts). Bring your own Kalshi account and API key.

**Who it's for:** people who already run an SI agent that can read files and run Python, and who want sim-backed suggestions with the final say kept in their own hands.

> [!WARNING]
> **Every bet needs your yes. Read this before you add a Kalshi key.**
> - **The agent suggests; you say yes or no.** Every order, sell, close, amend, decrease, cancel, combo create, quote request and combo accept is parked in `bots/line bookie/comms/pending/`. Your agent shows you the ticket and asks "Place this bet? yes/no". On your yes it runs `python line_bookie.py confirm <ticket_id> --yes`, and that sends it. On a no it runs `python line_bookie.py confirm <ticket_id> --no`.
> - **Nothing sends on its own.** The scheduler, order intake, the chair gateway, retries and boot recovery can only park tickets. The check sits in the Kalshi client itself, it is hard-coded (`PUBLIC_BUILD = True` in `kalshi_client/confirm.py`), and no config flag, env var or tunable turns it off.
> - **One yes, one ticket.** A yes covers that ticket only (ticker or legs, side, contracts, max price) and is used once. A parked ticket expires after `pending_expiry_min` (60 min by default). A retry or a bigger order is a new ticket and needs a new yes.
> - **Real money.** An approved ticket is a real Kalshi order. Start with a small stake zone (`stake_min_usd`, `stake_max_usd`). Risk limits still apply after your yes: a ticket that breaks one is refused. Set `agent_execution_enabled` to false if you want even approved agent tickets refused while you watch dry runs.
> - **Not financial advice.** Sims are models, not guarantees. This is experimental software provided as-is under the MIT license, with no warranty. You are responsible for every order you approve and for following the laws where you live.

## Works with

Line Bookie can be run by Grok Bot, Muse, or an agent from any of the larger SI companies: any SI agent that can read and write files and run Python works. No official partnership or endorsement is implied.

## Contents

- [Glossary](#glossary)
- [Features](#features)
- [Quick start](#quick-start)
- [Bundled data (works at boot)](#bundled-data-works-at-boot)
- [Future updates](#future-updates)
- [Keys: Kalshi and xAI](#keys-kalshi-and-xai)
- [How approval works (yes/no)](#how-approval-works-yesno)
- [Defaults](#defaults)
- [Always on: the loop](#always-on-the-loop)
- [Sub-bots](#sub-bots)
- [Agent setup](#agent-setup)
- [Automations](#automations)
- [Install as a plugin](#install-as-a-plugin)
- [Repo layout](#repo-layout)
- [Windows, Mac, Linux](#windows-mac-linux)
- [Tests](#tests)
- [Contributing](#contributing)
- [Versions and releases](#versions-and-releases)
- [License](#license)

## Glossary

- **SI agent:** your AI agent (hosted or local). It reads packets and suggests tickets. It never sends one.
- **Packet:** a JSON file per game in `bots/line bookie/comms/inbox/`: the 1000-sim box, the coached game, Kalshi lines with prices and sim hit rates, injuries, lineups and a readiness card.
- **Ticket:** the agent's suggestion, a JSON file in `comms/orders/`: a single, a sell/close, or a combo (several legs on real Kalshi tickers).
- **Pending:** `comms/pending/`, where a valid ticket waits for your yes or no.
- **Receipt:** the bookie's answer in `comms/relay/receipt_<id>.json`. It always holds the latest status (`awaiting_confirmation`, then `filled`, `resting`, `accepted`, `rejected`, `refused`, `error`, `declined` or `expired`); earlier statuses are kept in its `history`.
- **Coaches:** two SI models that run each side's timeouts and rotations in one real coached game. Default: Grok vs Gork on one xAI key.
- **Lottery combo:** a long multi-game combo at a tiny stake, in its own lane (`lottery_lane`, off by default).
- **Sub-bots:** small helper processes in `bots/sub-bots/` (warden, janitor, tuner, heartbeat writer) that watch and report. They never place or approve anything.
- **Kill switch:** `agent_execution_enabled` in `config/bookie_tunables.json`. False refuses every agent ticket, even an approved one.

## Features

- **NBA and soccer sims:** 1000-game Monte Carlo per game with player boxes, minutes, rotations, fatigue, injuries and lineup locks. Soccer covers the big five leagues, MLS and the European cups.
- **Coached game:** two SI coaches play one real game (integer final) with a live call at every timeout. Grok vs Gork by default; Claude, OpenAI, Gemini, DeepSeek, Mistral, Groq, Together, OpenRouter, Ollama or any OpenAI-compatible endpoint are selectable per seat (`coach_matchup` in `bots/line bookie/basketball/config.json`), and each one names the key it needs (for example `add ANTHROPIC_API_KEY to bots/.env to enable`).
- **Kalshi lines on every packet:** live bid/ask, sim hit rate and edge after fees, for game lines, totals and player props.
- **Combos:** collection combos through Kalshi RFQ (create, request a quote, accept only at or under your limit), with a joint probability from aligned sim runs.
- **Risk limits:** stake zone, Kelly cap, percent of bankroll, daily risk cap, max open positions, duplicate and dead-leg checks. A ticket that fails one is rejected with the reason, never resized.
- **Box-score cards:** PNG sheets for the sim game, the coached game and the live proposal.
- **Autopsies and learnings:** settled games are graded, and per-team `LEARNINGS.md` notebooks grow after every game.
- **Weather lane (example):** coachless station sims for Kalshi high/low temperature markets. It ships on as a worked example to study and adapt; its packets are tagged `example_lane`, and its tickets need your yes like any other. The loop runs its jobs (`wx_updater.py live|paper|saver|daily`) on any OS.
- **Sub-bots:** a security warden (confirmation-gate integrity, heartbeat, secret-leak scan, tickets waiting), a log janitor, a code tuner (observer only) and a heartbeat writer for your agent.
- **Console:** menu with Lanes, Favorite teams, Kalshi, Packets, Settings, Logs, Combos and Agent desk (including the yes/no queue).

## Quick start

```
git clone https://github.com/BadmonLano/line-bookie.git
cd line-bookie
python3 -m venv .venv
source .venv/bin/activate                 # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp bots/.env.example bots/.env            # Windows: copy bots\.env.example bots\.env
cd "bots/line bookie"
python line_bookie.py --help              # lists commands, starts nothing
python line_bookie.py                     # the menu (also starts the sub-bots)
```

The fetched sports data ships with the repo (see Bundled data below), so the sims work at boot with no first sync:

```
cd "bots/line bookie/basketball" && python basketball.py sim celtics knicks   # the next scheduled Knicks @ Celtics game
```

The bundled data is a snapshot (fetched through 2026-11-13), so it gets old. On first boot the loop prints a
`DATA WARNING` with its age and refreshes it in the background; don't bet off a packet until that refresh has run.

To refresh the data later, re-run the fetch (see [SETUP.md](SETUP.md)). NBA stats come from stats.nba.com, which
blocks most cloud and VPN IPs: run the NBA refresh from a home connection.

## Bundled data (works at boot)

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


## Keys: Kalshi and xAI

Put keys in `bots/.env` (never committed; `.gitignore` covers it). Line Bookie reads them by name and never prints or logs the values.

| env | needed | what |
|---|---|---|
| `KALSHI_API_KEY_ID` | to trade or read your account | Kalshi key id (kalshi.com -> Account -> API keys) |
| `KALSHI_PRIVATE_KEY_PATH` | with the key id | path to your Kalshi RSA private key `.pem` (keep it outside the repo) |
| `XAI_API_KEY` | for the coaches | one xAI key runs both default coaches (Grok vs Gork) |
| `XAI_MODEL` | optional | xAI model override |
| `OLLAMA_BASE_URL` | optional | local Ollama for the coach seat and news tagging (older names `OLLAMA_URL`, `OLLAMA_LOCAL_URL` still work) |
| `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, ... | optional | other coach providers (the full list is in `bots/.env.example`) |
| `THEODDSAPI_KEY` | optional | sportsbook cross-check |
| `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID` | optional | a one-line ping when a ticket is waiting for you |
| `LB_ORDERS_LOCK` | optional | `1` = every write refused, even an approved one |
| `LB_SUB_BOTS`, `SUB_BOTS_TELEGRAM` | optional | `off` = do not start the sub-bots / mute their Telegram pings |
| `WORKSPACE_DIR` | optional | repo root, only if you moved `bots/` |

Without a Kalshi key you can still sim, build packets and dry-run tickets (`python line_bookie.py order-intake --once --dry-run`). A dry run without a readable account skips the bankroll, daily and exposure rules and says so in the receipt; a real send checks them and refuses if the account can't be read. Without an xAI key the coach falls back to the offline heuristic coach on its own (`coach_provider` = `auto`); set it to `off` (Menu -> 5 Settings) for sim-only packets.

## How approval works (yes/no)

1. Your agent files a ticket in `comms/orders/<id>.json`.
2. Line Bookie validates it (prices, legs, risk limits, kill switch). A valid ticket moves to `comms/pending/` and the receipt says `awaiting_confirmation`. Nothing has been sent.
3. Your agent shows you the ticket (legs, side, contracts, max price, max cost, stake and its reason) and asks: **"Place this bet? yes/no"**.
4. You say yes: the agent runs `python line_bookie.py confirm <ticket_id> --yes` in `bots/line bookie`. Line Bookie re-checks the ticket (live prices, risk limits, kill switch, expiry) and sends it once. The receipt then shows the final status.
5. You say no: the agent runs `python line_bookie.py confirm <ticket_id> --no` (or `python line_bookie.py deny <ticket_id>`). The ticket moves to `comms/done/orders/declined/` and the receipt says `declined`.

- `python line_bookie.py confirm` lists what is waiting.
- One yes approves one ticket, once. A second `--yes` for the same id sends nothing; an unknown id sends nothing.
- A ticket nobody answers expires after `pending_expiry_min` (60 min by default) and is never sent.
- Combo creates and quote requests (RFQs) wait for the same yes as orders.
- At the keyboard, Menu -> 8 Agent desk -> 4 asks "Place this bet? yes/no" for each waiting ticket. Manual menu orders show the red ticket screen and the same question.

## Defaults

The public build ships automated, with one manual step: you say yes or no to each ticket.

- `cadence_enabled`: **true** (the per-game scheduler runs sims, the coached game and packets on its own; it can only park tickets).
- `agent_execution_enabled`: **true** (kill switch on top of the yes/no gate; set it to false to refuse even approved agent tickets).
- Every ticket waits in `comms/pending/` for your yes/no (expires after `pending_expiry_min`, 60 min). You see the queue in the menu header, Menu -> 8 Agent desk, `HEARTBEAT.md`, an `owner_inbox/` note per ticket and (optional) a Telegram ping.
- Manual menu sims (Menu -> 9 slate, and the sport screens under Menu -> 1 Lanes) are isolated: by default their packets go to `diag/slate_test`, which the agent and the scheduler never read, and the test folder is thread-local so a manual run never redirects the scheduler's packets.
- Chair mode: `suggest_confirm` (hard-coded).
- Regular combos: **2-6** legs. Lottery combos: **10-15** legs, and `lottery_lane` is **off**.
- Favorite teams: none set, which means every team and every game is covered.
- Coaches: `coach_mode_enabled` **true**, `coach_provider` **auto**: Grok vs Gork on one xAI key when it is set (or Ollama via `OLLAMA_BASE_URL`), the offline heuristic coach when no key is set.
- Weather lane: **on**, as the labeled example lane (`lane_weather`), run by the loop. Its tickets wait for your yes like every other lane. Turn it off with `lane_weather` in Menu -> 5 Settings.
- Sub-bots: on (they observe only; `LB_SUB_BOTS=off` in `bots/.env` turns them off).
- Stake zone: $0.50 to $10 per ticket.

Change any of these in Menu -> 5 Settings or `bots/line bookie/config/bookie_tunables.json`.

## Always on: the loop

Line Bookie can run continuously: `python line_bookie.py --headless` (or `Line Bookie Headless.bat`) ticks every 60 s, rescans the slate every 15 min and builds packets on a per-game schedule (sims at T-90, packet at T-60 for the NBA). With `cadence_enabled` true the loop keeps packets fresh for your agent and runs the weather lane jobs, but it still never sends a ticket: everything waits in `comms/pending/` for your yes. Data refreshes run in the background so the tick and the heartbeat keep going, and on exit (Ctrl+C or SIGTERM) the heartbeat says `scheduler: stopped`. `python line_bookie.py --status` is a read-only health check.

## Sub-bots

Opening the menu or running `--headless` also starts the sub-bots in `bots/sub-bots/` as child processes: they restart with a 5 s backoff growing to 60 s, log to `bots/bot_logs/<name>.console.log`, and stop when Line Bookie exits. `Start Sub-Bots.bat` (or `python bots/sub-bots/sub_bots_supervisor.py`) runs them on their own.

| sub-bot | job |
|---|---|
| `security_warden` | Line Bookie heartbeat, confirmation-gate integrity (`PUBLIC_BUILD` and gate-file hashes), agent order outcomes, tickets waiting for you, secret-leak scan, skills present. Runs `heartbeat_writer` too. |
| `heartbeat_writer` | Writes `HEARTBEAT.md` at the repo root, a short brief for your agent. |
| `log_janitor` | Daily log trims, cache prunes and verified comms zips into `archive/`. Never touches ledgers. |
| `code_tuner` | Observer: source changes, config drift and patch requests for your agent. Never writes or deploys code. |

None of them imports the Kalshi client, places, approves or cancels an order, or touches `comms/orders` or `comms/pending`. Findings land in `inbox/` as `security_warden - <finding>_<stamp>.md` packets. Details: [`bots/sub-bots/README.md`](bots/sub-bots/README.md).

## Agent setup

Point your agent at:

- Skill: [`skills/line-bookie/SKILL.md`](skills/line-bookie/SKILL.md) (quick start), then [`skills/betting-machine/SKILL.md`](skills/betting-machine/SKILL.md) (full playbook) and [`skills/betting-dna/SKILL.md`](skills/betting-dna/SKILL.md) (an example betting style; edit it to yours).
- Spec: [`bots/line bookie/AGENT_INTERFACE.md`](bots/line%20bookie/AGENT_INTERFACE.md) (packets, tickets, receipts, lanes).
- Packets: `bots/line bookie/comms/inbox/`. Tickets: `comms/orders/`. Receipts: `comms/relay/`.
- Sub-bot findings: `inbox/`. Agent brief: `HEARTBEAT.md`. Example tickets: [`bots/examples/`](bots/examples/).

## Automations

[`automations/`](automations/) has four paste-ready recurring prompts for your agent: the Line Bookie lane (packets to suggested tickets), the warden lane, the misc lane (code tuner findings) and a morning brief, plus a nightly self-eval in [`learnings/`](learnings/). `bots/tools/lane_run.py` lists a lane, stamps and moves its packets and writes the audit line. No lane can approve a ticket; only your yes does.

## Install as a plugin

The repo ships plugin manifests (`.cursor-plugin/plugin.json`, `.grok-plugin/plugin.json`) that list the six skills (line-bookie, betting-machine, betting-dna and the warden, code-monitor and morning-brief sub-skills). Install it as a plugin in a host that reads them, or point your agent at `skills/` by hand.

## Repo layout

```
automations/          recurring lane prompts for your agent
bots/
  .env.example        every setting by name (copy to bots/.env)
  line bookie/        the bookie: line_bookie.py, kalshi_client/, sims, config, tests
  sub-bots/           security_warden, heartbeat_writer, log_janitor, code_tuner, supervisor
  tools/              lane_run.py (agent inbox lanes)
  examples/           example tickets
  tuner/              code_tuner state
  bot_logs/           sub-bot logs, ack + anomaly buses (runtime, git-ignored)
  json_relay/         relay files (runtime)
docs/                 release notes, dependency map
inbox/                sub-bot findings for your agent (runtime)
inbox_results/        done / failed after a lane handles a packet
learnings/            your agent's learnings (template + nightly self-eval)
owner_inbox/          notes for you (patch drafts and so on)
rules/                your own rules for the agent (example included)
skills/               line-bookie, betting-machine, betting-dna (example), sub-skills/ (warden, code-monitor, morning-brief)
```

## Windows, Mac, Linux

Built on Windows (the `.bat` launchers, which use the repo `.venv` when it exists). The test suite passes on Windows and Linux. On Mac and Linux use `python line_bookie.py`, `python line_bookie.py --headless` and `python bots/sub-bots/sub_bots_supervisor.py` in place of the `.bat` files. Cards use Windows fonts when present and the bundled Barlow Condensed (`assets/fonts/`) elsewhere. The weather lane runs from the loop on every OS; no scheduled tasks are needed. Mac is not tested.

## Tests

```
cd "bots/line bookie"
python tests/run_isolated_unittest_suite.py           # full offline suite in a sandbox (no network, no orders)
python tests/test_public_confirmation_gate.py         # the yes/no gate on its own
python tests/test_sub_bots.py                         # the sub-bots can observe, never order
```

The suite runs with network calls blocked and `LB_ORDERS_LOCK=1`. It runs against the bundled sport data. A few tests skip: two need a sim packet from your own run (`basketball/packets/`, `soccer/packets/`), which never ships, and the `.bat` run needs Windows.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Security issues: [SECURITY.md](SECURITY.md), not public issues.

## Versions and releases

- Versions look like `v1.0.2`. Each one is a **Release** with notes on what changed (history in [`CHANGELOG.md`](CHANGELOG.md)).
- **Forks and downloads don't auto-update.** Git clone: `git pull`. ZIP: download the new release and copy your `bots/.env`, `rules/` and `learnings/` across. Fork: click **Sync fork**.
- Your `bots/.env`, logs, state and comms are kept on update (git ignores them). A `git pull` also updates the bundled sport data; your own refreshes of it show as local changes (keep them, or `git checkout -- "bots/line bookie/*/data"` to take ours).
- Version history at a glance: [`TIMELINE.md`](TIMELINE.md).

## License

[MIT](LICENSE) c 2026 Bentayga Empire LLC. Use it, change it, share it; keep the license notice. No warranty.
