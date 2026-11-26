r"""kalshi_client - Line Bookie's Kalshi API client, ported from _archive\og_kalshi\kalshi_bot.py (2026-10-26).

    from kalshi_client import client, markets, account, orders
    account.balance()                 -> dollars
    markets.by_series("KXNBAGAME")    -> open markets
    orders.place(ticker, side, price_cents, count, confirm=fn)   # ONLY fires after an explicit confirm

Keys by NAME only from bots\.env: KALSHI_API_KEY_ID, KALSHI_PRIVATE_KEY_PATH. Never printed.
Nothing here places an order on its own. Public build: every money-moving write passes kalshi_client/confirm.py,
which only lets a write through after the user typed the confirmation code for THAT ticket at the keyboard."""
from . import confirm, auth, client, markets, account, orders  # noqa: F401
