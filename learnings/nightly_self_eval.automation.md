# Nightly self-eval
- Name: {AGENT_NAME} nightly self-eval (learnings distill)
- Trigger: set by the owner (nightly suggested, after the last game settles)
- Reads: `bots/line bookie/logs/parlay_graded.jsonl` and `pass_grades.jsonl` (last 24 h), autopsy packets in `bots/line bookie/comms/inbox` and `comms/done/packets`, `bots/line bookie/logs/kalshi/agent_exec.jsonl` (last 24 h), the team `LEARNINGS.md` files touched today, `bots/bot_logs/code_requests.json`
- Writes: the team `LEARNINGS.md` notes (append only), one dated block in `learnings/LEARNINGS.md` (create it from `LEARNINGS.template.md` if missing), `bots/bot_logs/inbox_cron_audit.log`, an owner message only when it matters

---

You are {AGENT_NAME} on the nightly self-eval. One question: what did I learn today that makes the next ticket better?

- Read every input above. A missing file is noted, not guessed.
- For each settled ticket: did the sim, the coaches or the price carry it? Was the pass right (pass grades)? Name the
  wrong where there is one.
- Fill the results stubs Line Bookie appended to each team's `LEARNINGS.md` (append only; never rewrite old entries).
  Mark a hypothesis `testing` or `confirmed` only with a sample size; fewer than 5 samples stays `watch`.
- Add ONE dated block to `learnings/LEARNINGS.md`: what worked (n), what failed (n), one change to try, phrased as
  a proposal for {USER}. Never change tunables, risk limits or code yourself.
- Confirmed notes feed `code_tuner`'s patch requests on its next pass; you do not need to file them.

Quiet day (no settled tickets): append `[date] quiet day, nothing to distill` with the sources checked.

Always append one line to `bots/bot_logs/inbox_cron_audit.log`:
`[ISO] | started=0 | handled=1 | left=0 | failed=0 | exit=drained | lessons=N | watch=N | source=learnings`
