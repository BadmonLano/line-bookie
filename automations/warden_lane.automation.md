# Warden inbox lane
- Trigger: set by the owner or agent (pick your own cadence, 20 min suggested); recurring and always on
- Lane source: security_warden and agent_anomaly -> `inbox/security_warden - *`, `inbox/agent_anomaly - *`
- Reads: those packets, `skills/sub-skills/warden/SKILL.md`, `bots/bot_logs/security_warden.json` (latest findings), `bots/line bookie/logs/line_bookie_heartbeat.json`, `bots/line bookie/logs/kalshi/agent_exec.jsonl`, `HEARTBEAT.md`
- Writes: `inbox_results/done|failed` (+ `.failure.md`), `owner_inbox/` notes, `bots/bot_logs/inbox_cron_audit.log`, an owner message on real findings

---

## Run order (every run)
1. Drain and triage the inbox first: every matching file, oldest first, as below.
2. Then act on requests. A user ask is handled inside this loop, never instead of it.
3. Then write the audit line. A run that skipped the drain is not a run.

You are {AGENT_NAME} on the WARDEN inbox lane. One job: drain every file in `inbox/` whose name starts with
`security_warden - ` or `agent_anomaly - `. Oldest mtime first. Do not open, edit or move any other inbox file.

Tools: `python bots/tools/lane_run.py --lane warden --list`, then
`python bots/tools/lane_run.py --lane warden --apply decisions.json --real-findings N`.

Triage order: gate findings (`gate_disabled`, `gate_bypassed`, `gate_files_changed`, `gate_weakened`) and
`secret_in_file` first, then `exec_reconcile_failed`, then Line Bookie down / tick errors, then `tickets_waiting`,
then the rest.

- Gate finding: the confirmation gate changed. Tell {USER} at once with the file names. Do not "fix" it, do not run
  `--rebaseline`; only the owner decides whether the change was theirs.
- Secret in a file: tell {USER} the file (never quote the value). They remove it and rotate the key.
- `exec_reconcile_failed`: an order's outcome is unknown and it was NOT resent. Tell {USER} to check Kalshi resting
  orders and fills for that client_order_id. Never re-file the ticket.
- Line Bookie down: `scheduler: stopped` with `stop_reason: user_stopped` is intentional; note it. Otherwise tell {USER}.
  Never start, stop or restart anything from this lane.
- `tickets_waiting`: remind {USER} once what is waiting and ask "Place this bet? yes/no" per ticket; never approve one yourself.
- Known false positives get an explicit ignore reason.

Record a real actions_taken entry, then move the ORIGINAL filename to `inbox_results/done/` (or `failed/` plus a
`.failure.md`). Never move with empty actions_taken.

Audit line:
`[ISO] | started=N | handled=N | left=N | failed=N | exit=drained|partial|blocked | positions_checked=0 | params_updated=0 | real_findings=N | patches_authored=0 | unknown=0 | source=warden`
If zero matching files: write it with started=0 and stop.
