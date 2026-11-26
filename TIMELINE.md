# Timeline

Version history, newest first. Details: [CHANGELOG.md](CHANGELOG.md).

## v1.0.2: plain yes/no approval
- The PIN / typed code is gone: the agent asks "Place this bet? yes/no" and a yes runs `confirm <id> --yes`.
  Parked tickets expire, one yes = one ticket, combo creates and RFQs are gated too.
- Headless first boot no longer hangs (background refresh, heartbeat stays live, `stopped` on exit), stale-data
  warning, receipts hold the final status, dry runs keep their id, weather lane runs from the loop on any OS,
  Linux font fallback, one Ollama setting, NBA sim picks the next game, doc fixes.

## v1.0.1: bundled sport data
- The fetched NBA, soccer and weather data ships in the repo, so a fresh clone sims at boot with no first sync.
  NFL, MLB, NHL and college rosters/schedules ship as data only. Logs, bet history, state and comms never ship.
- Future updates list in the README (sports, leagues and Kalshi sectors not wired yet).

## v1.0.0: first public GitHub release
- Kalshi sports desk for an SI agent and its owner: NBA and soccer sims, one real coached game per match, Kalshi
  lines with sim hit rates, combos via RFQ, risk limits, box-score cards, autopsies and per-team learnings.
- Every ticket waits for the owner's confirmation (`kalshi_client/confirm.py`, hard-coded; a typed code in v1.0.0-v1.0.1). No setting,
  schedule, retry or sub-bot can send one.
- Weather lane on as a labeled example lane.
- Sub-bots: security_warden, heartbeat_writer, log_janitor, code_tuner, started by Line Bookie.
- Agent lanes in `automations/`, `bots/tools/lane_run.py`, example tickets, plugin manifests.
