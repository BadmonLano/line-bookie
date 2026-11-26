# Example tickets

A ticket is one small JSON file your agent writes to `bots/line bookie/comms/orders/<id>.json` (write `<id>.tmp`,
then rename to `.json`). Line Bookie validates it and answers with `bots/line bookie/comms/relay/receipt_<id>.json`.
The tickers here are placeholders: copy a real ticker from a packet's `kalshi` block before you try one.

| file | what it does |
|---|---|
| `order_single_dry_run.json` | Validates a single-leg order and writes nothing (`"dry_run": true`). Receipt `validated` or `rejected`. A dry run never uses up the id, so you can run it again. |
| `order_single.json` | A single-leg order. Receipt `awaiting_confirmation`; the ticket waits in `comms/pending/` for your yes/no. With `agent_execution_enabled` false (the kill switch; default true) it is `refused` instead. |
| `order_combo.json` | A two-leg same-game combo (RFQ, best quote at or under `limit_price_cents`). Also waits for your yes/no. |
| `read_balance.json` | A read: balance (or positions, resting, fills, settlements). Reads need no approval. |

Try one safely:

```
python "bots/line bookie/line_bookie.py" order-intake --file bots/examples/order_single_dry_run.json --dry-run
```

Every order ticket carries `p_model`, your probability for it (0-1); sports tickets without one are rejected.
The placeholder tickers are not real markets, so with or without a key these come back `rejected` (a placeholder
is not a dated sports ticker, so the min_edge rule or the market check turns it down) until you swap in a real ticker. Without a Kalshi key a dry run skips the account-based risk rules and
says so in the receipt.

Answer what is waiting. Your agent shows you the ticket and asks "Place this bet? yes/no", then runs:

```
python "bots/line bookie/line_bookie.py" confirm                          # list the queue
python "bots/line bookie/line_bookie.py" confirm example-single-001 --yes # you said yes: re-checked, sent once
python "bots/line bookie/line_bookie.py" confirm example-single-001 --no  # you said no: declined
```

Full formats: `bots/line bookie/AGENT_INTERFACE.md` sections 4 and 5.
