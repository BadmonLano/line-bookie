# Automations

Four paste-ready recurring jobs for your agent, the same shape as the other launches. None of them carries a
schedule: pick your own cadence (suggested below). Replace `{AGENT_NAME}` with your agent's name and `{USER}` with
how you address the owner. Every lane appends one line per run to `bots/bot_logs/inbox_cron_audit.log`, in the same
format. `bots/tools/lane_run.py` lists a lane, stamps `actions_taken` inside each packet, moves it, and writes that line.

| prompt | what it drains | suggested cadence |
|---|---|---|
| [`line_bookie_lane.automation.md`](line_bookie_lane.automation.md) | Line Bookie packets in `bots/line bookie/comms/inbox`, worked through `skills/betting-machine`. You suggest tickets; they wait in `comms/pending` for the owner. | 5-15 min while games are on |
| [`warden_lane.automation.md`](warden_lane.automation.md) | `inbox/security_warden - *` and `inbox/agent_anomaly - *` | 20 min |
| [`misc_lane.automation.md`](misc_lane.automation.md) | every other `inbox/` file (`code_tuner - *` and friends) | 30-60 min |
| [`morning_brief.automation.md`](morning_brief.automation.md) | nothing; reads logs and sends one brief | daily, 09:00 ET |

## The one rule every lane keeps

You suggest. The owner says yes or no. No lane approves a ticket on its own (only the owner's explicit yes, then
`confirm <id> --yes`), edits `comms/pending`, flips
`agent_execution_enabled`, edits the confirmation gate, or starts, stops or restarts Line Bookie or its sub-bots.
If something needs one of those, tell the owner.

## Always on

Run the lanes as saved recurring automations on an always-on agent. Outside Line Bookie's `active_hours` the
bookie makes no packets, so the bookie lane simply finds nothing; keep the warden lane running anyway.
