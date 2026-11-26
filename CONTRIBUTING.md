# Contributing

Thanks for wanting to help. This code places real Kalshi orders once the owner says yes to them, so the bar is "safe and tested" before "clever".

## Ground rules

- **Never commit secrets.** No API keys, `.pem` files, `.env` files, account ids or balances. `.gitignore` covers the usual files; check `git diff --staged` anyway.
- **No personal data** in code, skills, fixtures or docs (names, handles, home paths, real order ids).
- **Keep it self-contained.** Don't reference bots, files or services that aren't in this repo. Every path resolves inside the repo.
- **The confirmation gate is not up for loosening** in a PR: `kalshi_client/confirm.py`, the `_gate` check in `kalshi_client/client.py`, the parking in order intake, and `tests/test_public_confirmation_gate.py`. No PR may add a path that sends without the owner's yes for that ticket (`confirm <id> --yes`), and the skills must keep telling the agent to ask "Place this bet? yes/no" for every ticket. The risk limits and kill switch stay too.
- **No network in tests.** Use the sandbox (`tests/lb_test_sandbox.py`) and fakes.

## Before you open a PR

```
cd "bots/line bookie"
python tests/run_isolated_unittest_suite.py
python tests/test_public_confirmation_gate.py
python tests/test_sub_bots.py
python -m py_compile line_bookie.py kalshi_client/*.py
```

Describe what changed, why, and how you tested it. If you change a skill, say which behaviour of the agent it changes. New sports go in their own sector folder next to `basketball/` and `soccer/`.

## Issues

Use GitHub issues for bugs and ideas. Include your OS, Python version, the menu option or command you ran, and the relevant log lines with keys and account details removed. For security problems, see [SECURITY.md](SECURITY.md) instead.
