---
name: code-monitor
description: Handle Line Bookie code_tuner findings (source changes, config drift, patch requests). Draft patch notes for the owner; never edit live code or the confirmation gate.
---
# Code monitor (Line Bookie)

Lane prompt: `automations/misc_lane.automation.md`. Source: `bots/sub-bots/code_tuner.py` (observer only; it never
writes, deploys or rolls back code, and `line_bookie.py` is on its NEVER_AUTO_DEPLOY list).

- `source_delta`: files changed since the last pass. A gate file listed (`kalshi_client/confirm.py`, `client.py`,
  `orders.py`) = run `python "bots/line bookie/tests/test_public_confirmation_gate.py"` and report the result.
- `config_drift`: a tunable missing or null in `config/bookie_tunables.json`, a wrong type, or
  `agent_execution_enabled` differing from its code default. You may write a missing or null key's code default
  into the config and say so. Never change `agent_execution_enabled`.
- `lb_feed_minutes_*`, `lb_feed_coach_*`, `lb_feed_intake_*` (patch requests, also in `bots/bot_logs/code_requests.json`):
  write a patch note to `owner_inbox/` with the evidence, the files, a risk note and a test plan
  (`python "bots/line bookie/tests/run_isolated_unittest_suite.py"`). The owner reviews and applies it.

A patch note never loosens the confirmation gate, never adds an auto-send path and never turns retries back on.
