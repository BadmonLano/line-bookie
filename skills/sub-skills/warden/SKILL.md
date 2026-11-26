---
name: warden
description: Triage Line Bookie security_warden and agent_anomaly findings from inbox/. Report to the owner; never fix the gate, restart anything or confirm a ticket.
---
# Warden findings (Line Bookie)

Lane prompt: `automations/warden_lane.automation.md`. Source: `bots/sub-bots/security_warden.py` (report only).

| finding | what it means | what you do |
|---|---|---|
| `gate_disabled`, `gate_weakened`, `gate_bypassed`, `gate_files_changed` | the confirmation gate files changed or `PUBLIC_BUILD` is no longer True | Tell the owner now, with the file names. Do not edit, revert or `--rebaseline`; only the owner decides. |
| `secret_in_file` | a key-shaped string sits in a log, comms or inbox file | Tell the owner the file (never the value). They delete it and rotate the key. |
| `exec_reconcile_failed` | an order's outcome is unknown; it was NOT resent | Tell the owner to check Kalshi resting orders and fills for that client_order_id. Never re-file it. |
| `exec_refused_kill_switch` | an approved ticket was refused because `agent_execution_enabled` is false | Note it. Never ask to flip it; that is the owner's call. |
| `exec_failure_rate` | half or more of recent approved orders failed | Read the receipts, summarize the reasons for the owner. |
| `line_bookie_stale`, `line_bookie_tick_errors`, `line_bookie_scheduler_stopped` | the bookie looks down or erroring | `stop_reason: user_stopped` is intentional. Otherwise tell the owner. Never start or stop it. |
| `tickets_waiting` | tickets have waited a while in `comms/pending` | Remind the owner once what is waiting; ask "Place this bet? yes/no" per ticket; only their yes leads to `confirm <id> --yes`. |
| `skill_missing_*`, `skill_rule_*` | a skill file is missing or lost the yes/no rule | Tell the owner. |
| `agent_anomaly - *` | Line Bookie's own anomaly (stale feed, tick error streak, refused order) | Read `expected` vs `observed`, follow `suggested_action` if it is read-only, else tell the owner. |

Move each handled packet to `inbox_results/done/` with a real `actions_taken`, or `failed/` with a `.failure.md`.
