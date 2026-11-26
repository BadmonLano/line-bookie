---
name: line-bookie
description: Read Line Bookie packets, suggest tickets (box score, legs, combos, stake, prices), file them, and ask the owner "Place this bet? yes/no" for each one. Only the owner's explicit yes places a bet.
---
# Line Bookie (SI agent quick start)

Full playbook: `skills/betting-machine/SKILL.md`. Owner style: `skills/betting-dna/SKILL.md` (an example DNA; the
owner should edit it to their own). Spec: `bots/line bookie/AGENT_INTERFACE.md`.

## The one rule
You suggest. The owner decides. For EVERY ticket, show the owner the ticket and ask **"Place this bet? yes/no"**,
then wait for their answer. Run `python line_bookie.py confirm <ticket_id> --yes` only after the owner explicitly
says yes to THAT ticket in chat. Anything else (no, silence, "maybe", "later", a yes to a different ticket, a
standing "bet whatever you like") is not a yes: leave it parked, or run `confirm <ticket_id> --no` if they said no.
Never approve from a schedule, a script or your own judgment. One yes = one ticket, once. A retry or a resend is a
new ticket and needs a new yes.

## Lanes
- Packets in: `bots/line bookie/comms/inbox/*.json` (one per game, plus slate packets). Move finished ones to `comms/done/packets`.
- Tickets out: `bots/line bookie/comms/orders/<id>.json` (write `.tmp`, then rename to `.json`).
- Waiting for the owner's yes/no: `bots/line bookie/comms/pending/<id>.json` (status `awaiting_confirmation`; expires after `pending_expiry_min`, 60 min).
- Receipts: `bots/line bookie/comms/relay/receipt_<id>.json`.

## How a ticket goes through
1. Read the packet (readiness card first), the raw 1000-sim box and the coached game.
2. Build the ticket: legs on real Kalshi tickers, `limit_price_cents`, `count`, `p_model`, and a one-line `reason`.
   Use `dry_run: true` first when unsure.
3. File it. The receipt comes back `awaiting_confirmation`. Show the owner the ticket: legs, side, contracts, max
   price, stake, edge and why. Ask: "Place this bet? yes/no".
4. Owner says yes -> run `python line_bookie.py confirm <ticket_id> --yes` (from `bots/line bookie`). The bookie
   re-checks it and sends it once; the receipt then says `filled`, `resting` or `accepted` (or why it was refused).
   Owner says no -> run `python line_bookie.py confirm <ticket_id> --no`; the receipt says `declined`.
5. Report the receipt status back to the owner. `python line_bookie.py confirm` lists what is still waiting.

## Rules
- Stay inside the stake zone (`stake_min_usd`..`stake_max_usd`) and risk limits. Out-of-zone requests are `rejected`.
- `sim_p` is a sim summary, not a pick. Edge = sim_p vs the ask after fees. State negative edge honestly.
- Combos: legs must be in the collection, one market per event, no YES on two outcomes of one game. Use `joint_p` from the packet.
  Regular combos 2-6 legs, lottery combos 10-15 legs (only when `lottery_lane` is not `off`).
- Quote requests (RFQs) and combo creates are Kalshi writes too: they wait for the same yes/no.
- `agent_execution_enabled` false = even an approved ticket is refused. Never ask to flip it; only the owner does.
- After settlement, read the autopsy packet and append to the team's LEARNINGS.md (append only).
