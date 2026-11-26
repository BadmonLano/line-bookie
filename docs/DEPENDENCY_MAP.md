# Line Bookie: Dependency Map

What `bots/line bookie/line_bookie.py` depends on (one large file plus the sim packages next to it).

## 1. Entry point and launch
- Menu: `python line_bookie.py` (or `Start Line Bookie.bat`) in `bots/line bookie`. Headless loop: `python line_bookie.py --headless` (or `Line Bookie Headless.bat`). On Windows both run under a small same-window supervisor that reloads on a code change.
- The outermost process also starts the sub-bots (`bots/sub-bots/sub_bots_supervisor.py`, `start_all()`); `LB_SUB_BOTS=off` skips them. They stop when Line Bookie exits.
- `python line_bookie.py --help` lists every sub-command; `--status` is a read-only health check; `confirm` lists the yes/no queue, `confirm <id> --yes|--no` answers it.
- Python 3.12+. The test suite passes on Windows and Linux; Mac runs the same Python but is not tested (no `.bat`).

## 2. Imports
**Stdlib:** argparse, ast, asyncio, base64, collections, concurrent.futures, datetime, hashlib, json, math, os, pathlib, random, re, secrets, shutil, subprocess, sys, threading, time, uuid, zipfile, zoneinfo; `msvcrt` (Windows menu keys).

**Third-party:** see `requirements.txt` (rich, httpx, cryptography for the Kalshi RSA signature, python-dotenv, psutil, pillow, beautifulsoup4, tiktoken, numpy; pandas and scipy for the weather lane; boto3 only for an optional Bedrock coach seat).

**Network (no SDK):** Kalshi trade API (signed, through `kalshi_client/`), ESPN and stats.nba.com (NBA), ESPN and Understat (soccer), NWS / Open-Meteo station data (weather), coach providers (xAI by default) and optional The Odds API, all over httpx.

**Local modules:**
| Module | Used for |
|---|---|
| `kalshi_client/` | `client.py` (signed requests, `_gate` before every write), `confirm.py` (the yes/no approval gate, `PUBLIC_BUILD = True`), `orders.py` (tickets, grants, reconcile), `combos.py` (RFQ) |
| `basketball/` | NBA sim (`basketball.py`, `micro/*`): rosters, minutes, rotations, coached game |
| `soccer/` | soccer sim (`soccer.py`, `micro/*`) |
| `weather/` | weather lane (`micro/wx_packets.py` and friends), the labeled example lane |
| `shared/` | shared helpers for the sims |
| `providers.py`, `bb_menu.py`, `box_cards.py` | coach providers, menu screens, PNG box cards |
| `bots/sub-bots/agent_ack.py`, `agent_anomaly.py` | ack and anomaly buses (`bots/bot_logs/*.jsonl`); built-in fallback if missing |

## 3. Sub-bots (child processes, `bots/bot_logs/<name>.console.log`)
| Sub-bot | Reads | Writes |
|---|---|---|
| `security_warden` | LB heartbeat, gate files, `logs/kalshi/agent_exec.jsonl`, `comms/pending` (names and ages only), logs/comms/inbox text (secret patterns), skills | `inbox/security_warden - *.md`, `bots/bot_logs/security_warden*.json`, optional Telegram |
| `heartbeat_writer` | LB heartbeat, `comms/inbox`, `comms/pending`, `agent_exec.jsonl`, tunables, sub-bot heartbeats | `HEARTBEAT.md` |
| `log_janitor` | LB logs, caches, `comms/done|relay|_archive` | trimmed logs, `archive/` (lines and verified zips) |
| `code_tuner` | LB source (hashes, AST of `TUNABLE_DEFAULTS`), tunables, `cadence.jsonl`, receipts, LEARNINGS | `inbox/code_tuner - *.md`, `bots/bot_logs/code_requests.json`, `bots/tuner/*.json` |

None imports `kalshi_client` or `line_bookie`, and none writes `comms/orders` or `comms/pending`.

## 4. Files Line Bookie owns
- `bots/line bookie/comms/`: `inbox` (packets out), `orders` (tickets in), `pending` (waiting for the owner), `relay` (receipts), `done` (finished).
- `bots/line bookie/logs/`: heartbeat, cadence ledger, agent tickets, `kalshi/agent_exec.jsonl`, order attempts, parlay ledger and grades.
- `bots/line bookie/config/bookie_tunables.json` (settings), `risk_limits.json` (hard caps).
