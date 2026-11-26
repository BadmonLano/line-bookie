# Changelog

## 1.0.1
- Bundled sport data: `bots/line bookie/<sport>/data/` now ships (NBA ~56 MB, soccer ~134 MB, weather stations, plus
  NFL / MLB / NHL / college rosters and schedules as data only), so a fresh clone sims at boot with no first sync.
  The fetch commands still refresh it in place. Per-team LEARNINGS notebooks, logs, packets, diag, caches, state
  (except the derived soccer mismatch backtest), comms and keys stay git-ignored.
- README: Bundled data and Future updates sections; SETUP step 5 is now an optional refresh.
- Tests: the offline suite runs on the bundled data (554 run, 2 skipped: they need your own sim packets).

## 1.0.0
- First public release of Line Bookie: NBA and soccer sims (big five leagues, MLS, European cups), one real coached
  game per match (Grok vs Gork by default, other providers selectable), Kalshi lines with sim hit rates on every
  packet, agent desk (singles, sells/closes, combos via RFQ, cancel/amend/decrease, reads) with receipts, risk limits,
  box-score cards, parlay ledger grading, autopsies and per-team learnings. Weather lane on as a labeled
  example lane (packets tagged `example_lane`).
- **Confirmation required for every ticket.** Agent tickets are parked in `comms/pending/` and sent only after the
  user types the confirm code for that ticket (`python line_bookie.py confirm`). Enforced in the Kalshi client;
  hard-coded, no setting turns it off. Auto-retry is off; boot recovery reads only.
- Sub-bots (`bots/sub-bots/`): security_warden, heartbeat_writer, log_janitor, code_tuner and a supervisor that
  Line Bookie starts with the menu or `--headless` (5 s backoff growing to 60 s; `LB_SUB_BOTS=off` turns them off).
  They observe and report to `inbox/` and `HEARTBEAT.md`; none can place, confirm or cancel an order.
- Agent lanes (`automations/`), `bots/tools/lane_run.py`, example tickets (`bots/examples/`), plugin manifests
  (`.cursor-plugin/`, `.grok-plugin/`), `TIMELINE.md`, `docs/DEPENDENCY_MAP.md`.
- Ships automated and gated: scheduler (cadence) on, agent execution on, coach on (`coach_provider` auto), every ticket parked for
  your confirm/deny, manual menu sims isolated from the scheduler, weather lane on (example), lottery lane off, regular combos 2-6
  legs, lottery combos 10-15 legs, favorite teams unset (all teams), bring your own Kalshi key.
