# Example tickets

A ticket is one small JSON file your agent writes to `bots/line bookie/comms/orders/<id>.json` (write `<id>.tmp`,
then rename to `.json`). Line Bookie validates it and answers with `bots/line bookie/comms/relay/receipt_<id>.json`.
The tickers here are placeholders: copy a real ticker from a packet's `kalshi` block before you try one.

| file | what it does |
|---|---|
| `order_single_dry_run.json` | Validates a single-leg order and writes nothing (`"dry_run": true`). Receipt `validated` or `rejected`. |
| `order_single.json` | A single-leg order. Receipt `awaiting_confirmation`; the ticket waits in `comms/pending/` until you confirm it. With `agent_execution_enabled` false (the kill switch; default true) it is `refused` instead. |
| `order_combo.json` | A two-leg same-game combo (RFQ, best quote at or under `limit_price_cents`). Also waits for your confirmation. |
| `read_balance.json` | A read: balance (or positions, resting, fills, settlements). Reads need no confirmation. |

Try one safely:

```
python "bots/line bookie/line_bookie.py" order-intake --file bots/examples/order_single_dry_run.json --dry-run
```

Confirm what is waiting (only you can; the agent cannot type the code):

```
python "bots/line bookie/line_bookie.py" confirm --list
python "bots/line bookie/line_bookie.py" confirm
```

Full formats: `bots/line bookie/AGENT_INTERFACE.md` sections 4 and 5.
