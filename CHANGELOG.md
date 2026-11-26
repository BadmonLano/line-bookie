# Changelog

## 1.0.2
- **Plain yes/no approval.** The PIN and the random 4-character confirm code are gone. Your agent shows you each
  ticket and asks "Place this bet? yes/no". On your yes it runs `python line_bookie.py confirm <ticket_id> --yes`;
  on a no, `python line_bookie.py confirm <ticket_id> --no` (or `python line_bookie.py deny <ticket_id>`).
  `python line_bookie.py confirm` lists the queue. No terminal requirement.
  - Still in place: tickets park in `comms/pending/` until approved, one yes = one ticket used once, the
    Kalshi-client gate (`PUBLIC_BUILD = True`), risk limits, the stake zone, the kill switch and fail-closed checks
    (all re-checked at send time).
  - New: parked tickets expire after `pending_expiry_min` (default 60; receipt `expired`). A no gives receipt
    `declined`. `--yes` takes exactly one id; an unknown or already-handled id sends nothing.
  - Combo creates and quote requests (RFQs) are now gated too: a `quote` ticket parks for your yes, and
    `validate_with_kalshi` waits until after your yes. The menu's combo create / RFQ ask first.
  - The skills now require the agent to ask the owner and get an explicit yes for each ticket.
- **Headless first boot no longer hangs.** The warm-up data refresh runs in the background (capped at 300 s per job,
  `LB_REFRESH_TIMEOUT_S`) instead of blocking the first tick for 25+ minutes. The heartbeat beats every 30 s during a
  tick, and on exit (Ctrl+C, SIGTERM, SIGBREAK) it says `scheduler: stopped`.
- **Clean stop.** On a stop, the data-updater jobs the loop started end with it, refreshes run one per sport at a
  time, and a soccer job that just ran for one game is reused for the next instead of running six times at once.
- **Works without a Kalshi key.** Public market data (markets, events, series) is read unsigned when no key is set,
  so `--smoke` and the Markets screen work on a fresh copy; account reads give a plain "Kalshi keys missing" error.
- **Stale data warning.** First boot prints a `DATA WARNING` with the age of the bundled injury/roster snapshot,
  also shown in the heartbeat.
- **Receipts hold the final status.** `receipt_<id>.json` is updated in place (awaiting_confirmation, then
  filled / resting / accepted / rejected / declined / expired), with earlier statuses in `history`. Only a re-filed
  duplicate id gets a `_dup` file.
- **Dry runs.** A dry run no longer uses up the ticket id. Without a readable Kalshi account (no or dummy key) a dry
  run skips the bankroll / daily / exposure rules and says so; a real send still fails closed. The example tickets
  carry `p_model`.
- **Weather lane runs from the loop** on any OS (`wx_updater.py live|paper|saver|daily` as background jobs); the
  Windows scheduled tasks are no longer needed. `LB_WEATHER_LANE=off` turns it off.
- **Linux and Windows.** Cards fall back to the bundled Barlow Condensed fonts (then Pillow's default) when Windows
  fonts are missing. The `.bat` run test skips off Windows (its static checks still run). The `.bat` launchers use
  the repo `.venv` when it exists. CRLF line endings in the `.bat` files fixed (they had doubled CRs).
- **One Ollama setting:** `OLLAMA_BASE_URL` everywhere (code, `.env.example`, docs); `OLLAMA_URL` and
  `OLLAMA_LOCAL_URL` still work as aliases.
- **NBA sim** (`basketball.py sim <home> <away>`) picks the next scheduled meeting, not the first one in the file.
- **Injury label.** A player ruled out by the live injury report is now labeled "out (live injury report)" (or
  "out (pre-tip inactive list)") instead of "override: out (overrides.json)".
- **HEARTBEAT.md.** `.gitkeep` no longer counts as a packet or ticket; the 24 h "filed for a yes/no" count and the
  live CONFIRM QUEUE no longer read as contradicting each other.
- **Greenlit flag** accepts `"by": "The owner"` as the docs show (it only accepted `"owner"`).
- **Cleanup.** Removed references to other private bots and their task names, the `build_mode` menu item, the old
  shared-inbox order path, and the owner-ping envelope name.
- **Docs.** README, SETUP, SECURITY, CONTRIBUTING, AGENT_INTERFACE, the skills, automations and examples describe
  the yes/no flow, and the contradictions from the v1.0.1 review are fixed (SETUP step 11 defaults, the weather
  toggle location, the `.env.example` coach line, skill count and version, RFQ cap 200 vs Kalshi's 5,000, the
  `min_edge_c` note, receipts, platform support).

**Updating from v1.0.1:** `git pull` (or download the release). The gate files changed, so the security warden
reports `gate_files_changed` once: run `python "bots/line bookie/tests/test_public_confirmation_gate.py"`, then
`python bots/sub-bots/security_warden.py --rebaseline`. Tickets parked under v1.0.1 still work with
`confirm <id> --yes` / `--no` (they expire after `pending_expiry_min` like new ones).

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
