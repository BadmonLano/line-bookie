# bots/sub-bots

Support bots for Line Bookie. Same layout as the other launches: each one is a single file, and Line Bookie starts
them as child processes when you open the menu or run `--headless`. They restart with a 5 s backoff that grows to
60 s, they log to `bots/bot_logs/<name>.console.log`, and they all stop when Line Bookie exits.

**They observe and report. None of them imports `kalshi_client`, places, confirms or cancels an order, or touches
`comms/orders` or `comms/pending`.** Only you confirm tickets (`python line_bookie.py confirm`).

| file | what it does | cadence |
|---|---|---|
| `security_warden.py` | Line Bookie heartbeat (active-hours aware), confirmation-gate integrity (PUBLIC_BUILD + gate-file hashes), agent order outcomes (kill-switch refusals, unconfirmed orders), tickets waiting for you, secret-leak scan of logs and comms, skills present. Also runs `heartbeat_writer`. | 300 s |
| `heartbeat_writer.py` | Rewrites `HEARTBEAT.md` at the repo root: bookie state, packets waiting, confirm queue, last 24 h of orders, sub-bot heartbeats. Read only. | 300 s |
| `log_janitor.py` | Trims logs (cut lines archived, not deleted), prunes caches, zips old comms into `archive/` and verifies the zip before deleting. Ledgers are never touched. `--dry-run` shows the plan. | daily 04:30 ET |
| `code_tuner.py` | Observer: source-change notices (gate files flagged), config drift vs `TUNABLE_DEFAULTS`, patch REQUESTS from settled games, rejected receipts and LEARNINGS. Never writes, deploys or rolls back code. | 1800 s |
| `sub_bots_supervisor.py` | Starts and restarts the three bots above. | |
| `agent_ack.py` / `agent_anomaly.py` | The ack and anomaly buses Line Bookie writes (`bots/bot_logs/agent_acks.jsonl`, `agent_anomalies.jsonl`). Libraries, not bots. | |
| `_lb_layout.py` | Shared paths and helpers (repo root, inbox packets, optional Telegram ping). | |
| `Start Sub-Bots.bat` | Runs the supervisor on its own (Windows). | |

Every bot also takes `--once` (one pass, print, exit) and `--help`.

## Where findings go

- `inbox/security_warden - <finding>_<stamp>.md` (and `code_tuner - ...`): one packet per finding, with
  front-matter (`kind`, `severity`, `dedupe_key`) your agent can triage.
- `bots/bot_logs/<bot>.log`, `<bot>_heartbeat.json`, `security_warden.json` (latest findings).
- Optional Telegram one-liner for HIGH / CRITICAL findings and waiting tickets, using the same
  `TELEGRAM_TOKEN` / `TELEGRAM_CHAT_ID` as Line Bookie. `SUB_BOTS_TELEGRAM=off` mutes it.

## Settings (bots/.env, all optional)

`LB_SUB_BOTS=off`, `LB_SUB_BOTS_COMPONENTS=security_warden,log_janitor`, `SUB_BOTS_TELEGRAM=off`,
`WARDEN_INTERVAL_S`, `WARDEN_PENDING_REMIND_MIN`, `WARDEN_EXEC_WINDOW_H`, `WARDEN_RUN_HEARTBEAT_WRITER`,
`HEARTBEAT_WRITER_INTERVAL_S`, `JANITOR_RUN_AT`, `JANITOR_COMMS_DAYS`, `CODE_TUNER_INTERVAL_S`, `CODE_TUNER_LB_FEED`,
`WORKSPACE_DIR` (repo root, if you moved `bots/`).

If you change a confirmation-gate file on purpose, review it, run the gate tests, then
`python bots/sub-bots/security_warden.py --rebaseline`.
