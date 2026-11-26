---
name: morning-brief
description: Send the owner one daily Line Bookie brief from the logs. Read only.
---
# Morning brief (Line Bookie)

Lane prompt: `automations/morning_brief.automation.md`.

One message, in this order, each line backed by a file you read this run:
1. Tickets waiting for the owner's yes/no (`bots/line bookie/comms/pending/`): legs, stake, max price, age. Ask "Place this bet? yes/no" for each; nothing is approved without their yes.
2. Yesterday: approved orders and how they settled (`logs/parlay_graded.jsonl`, `logs/kalshi/agent_exec.jsonl`), passes with reasons.
3. Today's slate and lanes (weather = the example lane), from `HEARTBEAT.md`.
4. Open warden findings (`bots/bot_logs/security_warden.json`), stopped or stale bots (`bots/bot_logs/sub_bots_launcher_heartbeat.json`).
5. Anything else waiting on the owner (`owner_inbox/`).

A missing file is "unknown", never a guess. No tickets, no approvals, no restarts.
