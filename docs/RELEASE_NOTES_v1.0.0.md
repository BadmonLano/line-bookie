# Line Bookie v1.0.0: first public release

Line Bookie is a Kalshi sports desk for an SI agent and its owner: NBA and soccer sims, one real coached game per
match, Kalshi lines with sim hit rates, and an agent desk that files tickets. **Every ticket waits for your
confirmation.** Nothing is sent to Kalshi until you type the confirm code for that exact ticket.

## Highlights
- 1000-game Monte Carlo per game (player boxes, minutes, rotations, injuries, lineup locks) for the NBA and soccer
  (big five leagues, MLS, European cups).
- One real coached game: Grok vs Gork on one xAI key by default; Claude, OpenAI, Gemini, DeepSeek, Mistral, Groq,
  Together, OpenRouter, Ollama or any OpenAI-compatible endpoint per seat.
- Packets with live Kalshi prices, sim hit rates and edge after fees; collection combos via RFQ with joint
  probabilities from aligned sim runs.
- Risk limits (stake zone, Kelly cap, bankroll share, daily cap, open positions), box-score cards, autopsies and
  per-team learnings.
- Weather lane on as a labeled example lane (station sims for Kalshi high/low markets, packets tagged
  `example_lane`).
- Sub-bots in `bots/sub-bots/`, started by Line Bookie like the other launches: security_warden (gate integrity,
  heartbeat, order outcomes, tickets waiting, secret-leak scan), heartbeat_writer (`HEARTBEAT.md`), log_janitor
  (verified log and comms retention) and code_tuner (observer only). They never order or confirm.
- Agent lanes in `automations/` with `bots/tools/lane_run.py`, example tickets in `bots/examples/`, plugin
  manifests for Cursor and Grok.

## Safety
- Confirmation gate in the Kalshi client (`kalshi_client/confirm.py`, hard-coded). Scheduler, intake, chair, retries
  and boot recovery cannot send. One yes covers one ticket, once, for 180 seconds. Your only manual step is confirm or
  deny each ticket (`python line_bookie.py confirm`, or Menu -> 8 -> 4); waiting tickets show in the menu header, the
  Agent desk, `HEARTBEAT.md` and an `owner_inbox/` note.
- Manual menu sims are isolated: packets go to `diag/slate_test` by default through a thread-local inbox, so a manual
  run never touches the scheduler's packets.
- The sub-bots hold no Kalshi key, never import the Kalshi client and never touch `comms/orders` or `comms/pending`;
  the warden alerts if the gate files change.
- Defaults: scheduler (cadence) on, agent execution on, coach on (`coach_provider` auto: live with a key, offline heuristic without),
  weather lane on (example), sub-bots on (observe only), lottery lane off, regular combos 2-6 legs, lottery
  combos 10-15 legs, all teams covered.

## Upgrading
New install. Copy `bots/.env.example` to `bots/.env` and add your own keys. See README and SETUP.

Not financial advice. MIT license, no warranty.
