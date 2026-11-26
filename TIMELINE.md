# Timeline

Version history, newest first. Details: [CHANGELOG.md](CHANGELOG.md).

## v1.0.0 (unreleased): first public GitHub release
- Kalshi sports desk for an SI agent and its owner: NBA and soccer sims, one real coached game per match, Kalshi
  lines with sim hit rates, combos via RFQ, risk limits, box-score cards, autopsies and per-team learnings.
- Every ticket waits for the owner's typed confirmation (`kalshi_client/confirm.py`, hard-coded). No setting,
  schedule, retry or sub-bot can send one.
- Weather lane on as a labeled example lane.
- Sub-bots: security_warden, heartbeat_writer, log_janitor, code_tuner, started by Line Bookie.
- Agent lanes in `automations/`, `bots/tools/lane_run.py`, example tickets, plugin manifests.
