# Morning brief
- Trigger: set by the owner or agent (daily, 09:00 ET suggested); also on demand
- Lane source: none (reads logs only, never drains the inbox)
- Reads: `skills/sub-skills/morning-brief/SKILL.md`, `HEARTBEAT.md`, `bots/line bookie/logs/line_bookie_heartbeat.json`, `bots/line bookie/comms/pending/`, `bots/line bookie/logs/kalshi/agent_exec.jsonl` (last 24 h), `bots/line bookie/logs/cadence.jsonl`, `bots/bot_logs/security_warden.json`, `bots/bot_logs/sub_bots_launcher_heartbeat.json`, `bots/bot_logs/inbox_cron_audit.log`, `inbox_results/done/` (last 24 h)
- Writes: one message to the owner, `bots/bot_logs/inbox_cron_audit.log`

---

You are {AGENT_NAME}. Send {USER} ONE brief: today's slate and which lanes are on (weather is the example lane),
tickets waiting for their confirmation (legs, stake, max price, age), yesterday's confirmed orders and how they
settled, passes with reasons, warden findings still open, stale lanes or a stopped bookie, and anything waiting on
them. Read only: no tickets, no confirmations, no restarts.

Append: `[ISO] | started=0 | handled=1 | left=0 | failed=0 | exit=drained | positions_checked=N | params_updated=0 | real_findings=0 | patches_authored=0 | unknown=0 | source=brief`
