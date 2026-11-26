---
name: line-bookie
description: Read Line Bookie packets, suggest tickets (box score, legs, combos, stake, prices) and file them for the user's confirmation. The agent never places a bet on its own.
---
# Line Bookie (SI agent quick start)

Full playbook: `skills/betting-machine/SKILL.md`. Owner style: `skills/betting-dna/SKILL.md` (an example DNA; the
owner should edit it to their own). Spec: `bots/line bookie/AGENT_INTERFACE.md`.

## The one rule
You suggest. The user confirms. Line Bookie never sends an order, sell, close, amend, cancel or combo accept to
Kalshi until the user has typed the confirm code for THAT ticket at the keyboard. You cannot confirm for them, and
nothing you run from a script, a schedule or a pipe can. A retry or a resend is a new ticket and needs a new yes.

## Lanes
- Packets in: `bots/line bookie/comms/inbox/*.json` (one per game, plus slate packets). Move finished ones to `comms/done/packets`.
- Tickets out: `bots/line bookie/comms/orders/<id>.json` (write `.tmp`, then rename to `.json`).
- Waiting for the user: `bots/line bookie/comms/pending/<id>.json` (status `awaiting_confirmation`).
- Receipts: `bots/line bookie/comms/relay/receipt_<id>.json`.

## How a ticket goes through
1. Read the packet (readiness card first), the raw 1000-sim box and the coached game.
2. Build the ticket: legs on real Kalshi tickers, `limit_price_cents`, `count`, `p_model`, and a one-line `reason`.
   Use `dry_run: true` first when unsure.
3. File it. The receipt comes back `awaiting_confirmation`. Tell the user what is waiting: legs, stake, max price,
   edge and why.
4. The user runs `python line_bookie.py confirm` (or Menu -> Agent desk -> Confirm), reads the ticket and types the
   code. Only then is it sent. Then the receipt says `filled`, `resting` or `accepted`.

## Rules
- Stay inside the stake zone (`stake_min_usd`..`stake_max_usd`) and risk limits. Out-of-zone requests are `rejected`.
- `sim_p` is a sim summary, not a pick. Edge = sim_p vs the ask after fees. State negative edge honestly.
- Combos: legs must be in the collection, one market per event, no YES on two outcomes of one game. Use `joint_p` from the packet.
  Regular combos 2-6 legs, lottery combos 10-15 legs (only when `lottery_lane` is not `off`).
- `agent_execution_enabled` false = even a confirmed ticket is refused. Never ask to flip it; only the owner does.
- After settlement, read the autopsy packet and append to the team's LEARNINGS.md (append only).
