# Security policy

## Reporting a vulnerability

Please **do not open a public issue** for security problems (anything that could leak keys, send an order without the owner's yes, bypass a risk limit or let an outsider control the bot).

Report it privately through GitHub: open the repository's **Security** tab and choose **Report a vulnerability** (a private security advisory). Include what you found, how to reproduce it, and what an attacker could do with it.

For non-sensitive bugs, a normal GitHub issue is fine.

## Keeping your setup safe

- Keys are read by name from `bots/.env` and never printed or logged. Keep your Kalshi `.pem` outside the repo.
- Every ticket needs your yes. Your agent shows you the ticket and asks "Place this bet? yes/no"; only on your yes does it run `python line_bookie.py confirm <ticket_id> --yes`. On a no it runs `confirm <ticket_id> --no`.
- A yes approves one ticket, once. Parked tickets expire after `pending_expiry_min` (60 min by default). Risk limits, the stake zone and the kill switch are checked again at send time, and a failed check refuses the ticket.
- The scheduler and agent run on their own (on by default) but can only park tickets. `agent_execution_enabled` false refuses agent tickets even after a yes; `LB_ORDERS_LOCK=1` is a hard lock on every write.
- Protect `bots/line bookie/comms/` from other users and processes on the machine.
