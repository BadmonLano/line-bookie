# Setup

1. **Python 3.12+**. From the repo root: `python -m venv .venv`, activate it, then `pip install -r requirements.txt`.
   Windows is the main platform (single-key menu via `msvcrt`); on Linux/macOS the menu falls back to typing a key +
   Enter. The `.bat` launchers are Windows-only and use the repo `.venv` when it exists.
2. **Kalshi API key (bring your own).** On kalshi.com open Account -> API keys -> create a key. Save the
   private key `.pem` somewhere outside this folder. Copy `bots/.env.example` to `bots/.env` and set
   `KALSHI_API_KEY_ID` and `KALSHI_PRIVATE_KEY_PATH`.
3. **Coaches (optional).** The default is Grok vs Gork, both on one `XAI_API_KEY`. Other providers (Claude,
   OpenAI, Gemini, DeepSeek, Mistral, Groq, Together, OpenRouter, Ollama, or any OpenAI-compatible URL) are set per
   seat in `bots/line bookie/basketball/config.json` (`coach_matchup`); each names its key. `coach_mode_enabled`
   is on and `coach_provider` is `auto`: live coaches when a key is set, the offline heuristic coach without one. Set
   `coach_provider` to `off` for sim-only packets.
4. **Owner rules.** Open the menu (`python line_bookie.py` in `bots/line bookie`, or `Start Line Bookie.bat`) ->
   5 Settings. Set the stake zone (`stake_min_usd`, `stake_max_usd`) and any caps. Hard risk limits live in
   `bots/line bookie/config/risk_limits.json` (see `RISK_LIMITS.md`). Favorite teams (Menu -> 2) are empty by
   default, which covers every team.
5. **Data (already bundled).** The fetched NBA, soccer and weather data ships in `bots/line bookie/<sport>/data/`
   (see README -> Bundled data), so sims work at boot. It is a snapshot (through 2026-11-13): on first boot the loop
   prints a `DATA WARNING` with its age and refreshes it in the background. Re-run the fetch below any time:
   - Soccer, per league: `cd "bots/line bookie/soccer/micro"` then `python soccer_sim.py fetch --league epl`
     (repeat `--league` for more). Then `python soccer.py play epl arsenal chelsea` from `soccer/`.
   - NBA: `cd "bots/line bookie/basketball"` then `python micro/team_tracker.py --all` (rosters, schedule, injuries
     from ESPN, then play-type / advanced stats from stats.nba.com). Then `python basketball.py sim celtics knicks` (the next scheduled
     Knicks @ Celtics game; `--date YYYY-MM-DD` picks another).
   - **NBA needs a home internet connection.** stats.nba.com blocks cloud / datacenter / most VPN IPs, so the
     `--all` stats passes (and the NBA sim, which needs them) only work from a home PC.
6. **Point your SI agent at the lanes.** Packets: `bots/line bookie/comms/inbox`. Tickets: `comms/orders`.
   Waiting for you: `comms/pending`. Receipts: `comms/relay`. Spec: `bots/line bookie/AGENT_INTERFACE.md`.
   Skill: `skills/line-bookie/SKILL.md`.
7. **Yes or no on each ticket.** Every ticket your agent files waits in `comms/pending`. Your agent shows it to you
   and asks "Place this bet? yes/no". On yes it runs `python line_bookie.py confirm <ticket_id> --yes` (re-checked,
   then sent once); on no, `python line_bookie.py confirm <ticket_id> --no`. `python line_bookie.py confirm` lists
   the queue. A ticket nobody answers expires after `pending_expiry_min` (60 min). At the keyboard, Menu -> 8 Agent
   desk -> 4 asks the same question. There is no setting that skips this.
8. **Sub-bots.** The menu and `--headless` start `bots/sub-bots/` (security_warden with heartbeat_writer,
   log_janitor, code_tuner) as child processes. They observe and report into `inbox/` and `HEARTBEAT.md` and can
   never order or approve. Run them alone with `bots/sub-bots/Start Sub-Bots.bat` (or
   `python bots/sub-bots/sub_bots_supervisor.py`); turn them off with `LB_SUB_BOTS=off` in `bots/.env`. Each takes
   `--once` for one pass. If you edit a confirmation-gate file on purpose, run the gate tests, then
   `python bots/sub-bots/security_warden.py --rebaseline`.
9. **Agent lanes.** Paste the prompts in `automations/` into your agent as recurring jobs (Line Bookie lane, warden
   lane, misc lane, morning brief) and `learnings/nightly_self_eval.automation.md` for the nightly review.
   `python bots/tools/lane_run.py --lane warden --list` shows a lane.
10. **Weather lane.** On by default as the labeled example lane (`lane_weather`, packets tagged `example_lane`).
   The loop runs its jobs (`weather/micro/wx_updater.py live|paper|saver|daily`) on any OS, so no scheduled tasks
   are needed. Its tickets wait for your yes like every other lane. Set `lane_weather` false in Menu -> 5 Settings
   (or `LB_WEATHER_LANE=off`) to turn it off.
11. **Run the loop.** `agent_execution_enabled` and `cadence_enabled` both ship **true**. Start the per-game scheduler
   with `Line Bookie Headless.bat` / `python line_bookie.py --headless`. Set `agent_execution_enabled` false if you
   want even approved agent tickets refused while you watch dry runs; set `cadence_enabled` false to idle the loop.

| env | needed | what |
|---|---|---|
| KALSHI_API_KEY_ID | to trade | your Kalshi key id |
| KALSHI_PRIVATE_KEY_PATH | to trade | path to your Kalshi RSA private key |
| XAI_API_KEY / XAI_MODEL | optional | Grok vs Gork coaches (one key) |
| ANTHROPIC_API_KEY, OPENAI_API_KEY, ... | optional | other coach providers (see `bots/.env.example`) |
| OLLAMA_BASE_URL | optional | local Ollama (coach seat + news tagging); old names OLLAMA_URL / OLLAMA_LOCAL_URL still work |
| THEODDSAPI_KEY | optional | sportsbook cross-check |
| TELEGRAM_TOKEN / TELEGRAM_CHAT_ID | optional | one-line ping when a ticket is waiting |
| LB_ORDERS_LOCK | optional | 1 = hard lock on every write |
| LB_WEATHER_LANE | optional | off = the loop does not run the weather jobs |
| LB_REFRESH_TIMEOUT_S | optional | cap on one background data refresh (default 300) |
| LB_SUB_BOTS / LB_SUB_BOTS_COMPONENTS | optional | off = no sub-bots / only these sub-bots |
| SUB_BOTS_TELEGRAM | optional | off = sub-bots never ping Telegram |
| WARDEN_*, HEARTBEAT_WRITER_INTERVAL_S, JANITOR_*, CODE_TUNER_* | optional | sub-bot cadences (see `bots/sub-bots/README.md`) |
| WORKSPACE_DIR | optional | repo root, only if you moved `bots/` |
