# Security policy

## Reporting a vulnerability

Please **do not open a public issue** for security problems (anything that could leak keys, send an order without the user's confirmation, bypass a risk limit or let an outsider control the bot).

Report it privately through GitHub: open the repository's **Security** tab and choose **Report a vulnerability** (a private security advisory). Include what you found, how to reproduce it, and what an attacker could do with it.

For non-sensitive bugs, a normal GitHub issue is fine.

## Keeping your setup safe

- Keys are read by name from `bots/.env` and never printed or logged. Keep your Kalshi `.pem` outside the repo.
- Every ticket needs your typed confirmation at an interactive terminal. Never pipe input into `line_bookie.py confirm` or wrap it in a script; it is built to refuse that.
- The scheduler and agent run on their own (on by default) but can only park tickets; only your typed code sends one. `agent_execution_enabled` false refuses agent tickets even after confirmation; `LB_ORDERS_LOCK=1` is a hard lock on every write.
- Protect `bots/line bookie/comms/` from other users and processes on the machine.
