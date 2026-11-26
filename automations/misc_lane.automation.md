# Misc inbox lane
- Trigger: set by the owner or agent (pick your own cadence, 30-60 min suggested); recurring
- Lane source: every `inbox/` file NOT claimed by the warden lane, except `.gitkeep`
- Reads: those packets, `skills/sub-skills/code-monitor/SKILL.md`, `bots/bot_logs/code_requests.json`, the Line Bookie source they point at (read only)
- Writes: `inbox_results/done|failed` (+ `.failure.md`), `owner_inbox/` patch notes, `bots/bot_logs/inbox_cron_audit.log`

---

## Run order (every run)
1. Drain the inbox first: every matching file, oldest first.
2. Then act on requests.
3. Then write the audit line.

You are {AGENT_NAME} on the MISC inbox lane. Drain every file in `inbox/` whose name does NOT start with
`security_warden - ` or `agent_anomaly - `. Tools: `python bots/tools/lane_run.py --lane misc --list` /
`--apply decisions.json --patches-authored N --unknown N`.

Route by the botname before ` - `:
- `code_tuner - source_delta_*`: Line Bookie code changed. If a gate file is listed, check `PUBLIC_BUILD = True` is
  still in `kalshi_client/confirm.py` and run `python "bots/line bookie/tests/test_public_confirmation_gate.py"`;
  report the result to {USER}.
- `code_tuner - config_drift_*`: list the findings for {USER}. Fix only a missing or null key by writing the code
  default into `config/bookie_tunables.json`, and say so. Never change `agent_execution_enabled`.
- `code_tuner - lb_feed_*` (patch requests): draft a patch note with a risk note and a test plan in `owner_inbox/`.
  The tuner never writes code and neither does this lane; the owner reviews and applies. Never touch the
  confirmation gate (`kalshi_client/confirm.py`, `client.py`, `orders.py`).
- Anything else (unknown botname, malformed, unreadable): `inbox_results/failed/` with a `.failure.md`.

No tickets from this lane. If a packet implies a bet, leave it for the Line Bookie lane.

Audit line:
`[ISO] | started=N | handled=N | left=N | failed=N | exit=drained|partial|blocked | positions_checked=0 | params_updated=0 | real_findings=0 | patches_authored=N | unknown=N | source=misc`
