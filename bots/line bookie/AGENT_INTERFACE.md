# Line Bookie: Agent Interface (v1, 2026-10-26)

> **Flow (2026-11-12):** the one canonical flow is betting-machine SKILL.md "THE FLOW": landed packet -> raw 1000-sim MC (probability) -> one real coached game (timeout calls, coaches named) -> adopted box -> legs on real Kalshi tickers -> aligned-run joint -> RFQ/live price -> risk-limit stake -> live games bettable after a LIVE BOX SCORE re-price (hit legs locked/dropped; only final games or closed markets block) -> file the ticket when execution_readiness allows; it waits for the owner's yes (public build) -> box-sheet PNG via `python line_bookie.py card submit <json>` (or a `comms\cards\inbox` drop; sim/coached/chair paths call the same pipeline) saved under logs\cards and sent with the result. Live proposal is the agent's read (no coach labels). Cards carry factual headers only, no commentary.


> Agent skills: `skills\line-bookie\SKILL.md` (quick start), `skills\betting-machine\SKILL.md` (full playbook, v5.4.0) and sub-skill `skills\betting-dna\SKILL.md`.

The bookie does not pick bets. It ships sims with Kalshi prices attached. The agent decides and files tickets. The bookie checks each one, parks it until the owner says yes, then carries it out and replies with a receipt.

## 0. Public build: every ticket needs the owner's yes
- The agent never sends anything to Kalshi on its own. Every write request (order, sell, close, amend, decrease, cancel, combo create, quote request, combo accept) that passes the checks is parked in `comms\pending\<id>.json` with receipt status `awaiting_confirmation`.
- The agent shows the owner the ticket (legs, side, max price, contracts, max cost, stake, reason) and asks **"Place this bet? yes/no"**. Ask about one ticket at a time.
- On the owner's yes, the agent runs `python line_bookie.py confirm <ticket_id> --yes`. The bookie re-validates the ticket (live prices, stake zone, risk limits, kill switch, expiry) and sends it once. On a no, the agent runs `python line_bookie.py confirm <ticket_id> --no` (same as `python line_bookie.py deny <ticket_id>`): the ticket moves to `comms\done\orders\declined\` with receipt `declined`.
- `python line_bookie.py confirm` lists the queue. `--yes` takes exactly one id. An unknown or already-handled id sends nothing and exits non-zero.
- The approval is one-shot, bound to that ticket (ticker or legs, side, count, max price, id) and to the approving thread, and expires after 180 s. `kalshi_client\client.py` checks it again before every Kalshi write and refuses before any network call without it (`kalshi_client\confirm.py`). No config flag, env var or tunable turns this off.
- A parked ticket expires after `pending_expiry_min` (default 60) and gets receipt `expired`. File a new ticket if it still makes sense.
- The scheduler (cadence), order intake, the chair gateway, the meeting lane, retries and boot recovery never approve. Auto-retry is off in the public build: a resend is a new ticket. Boot recovery only reads Kalshi to resolve interrupted sends; it never resends.

## 1. Kill switch
- `config\bookie_tunables.json` -> `"agent_execution_enabled": true` (public default). When it is false, every write request gets `refused`, even one the owner approved. When it is true, tickets are parked for the owner's yes/no. Reads and dry-runs still work.
- When env `LB_ORDERS_LOCK=1` is set, all writes are locked no matter what the file says.
- Every agent action is logged to `logs\kalshi\agent_exec.jsonl`. Combo calls also go to `logs\kalshi\combos.jsonl`.
- Retry idempotency (2026-11-13): one `client_order_id` per request id (uuid5, stable across retries and restarts), attempts in `logs\kalshi\order_attempts.json`. After a network error or 5xx on a send, the bookie reconciles (resting orders, fills, position vs baseline, quote status for combos) before anything else: landed = success with no resend, confirmed nothing = retry with the same id, cannot tell = hard stop `reconcile failed ...: not resending` (never resent).
- The menu (line_bookie.py) shows the red ticket screen and asks "Place this bet? (y/n)". Agent tickets get the same question from the agent, then `confirm <id> --yes`.

## 2. Sports packet (bookie -> `bots\line bookie\comms\inbox\`)
File: `bots\line bookie\comms\inbox\line_bookie - <lane>_<AWAY>_v_<HOME>_<ts>.json`. It contains the sim summary and the coached box score, plus:
- `id`: e.g. `lb-nba-...`. `decision`: null. `decision_owner`: "agent". `order_intake`: the orders lane path (`comms\orders`). `receipts`: the relay lane (`comms\relay`).
- `kalshi`: `{found, event_code, game_winner[], spread[], total[], team_total[], extra[], combo_collection}`. Each line is `{ticker, side_label, strike, yes_bid, yes_ask, last, status}`.
- Every box row (`box_home`, `box_away`, `coached_game.lines_*`, `coached_mc.box_*`) gets `row.kalshi = {stat: [lines] | null}`. A null means Kalshi has no market for that stat. Soccer player stats are always null, because Kalshi lists no soccer player props.
- NBA sims also carry `score_pairs`, and soccer sims carry `sim.score_dist`. These are used for joint probability.

## 3. Weather packet (coachless; ships ON as the labeled example lane)
Public build: `lane_weather` is on by default. Weather packets carry `example_lane: true` and an `example_note`; tickets from them need the owner's yes like every other lane. The loop runs the weather jobs (`weather\micro\wx_updater.py live|paper|saver|daily`) on any OS.
Top-level fields: `id, decision (BET|PASS), ticker, side, limit_price_cents, count`. `deliver_inbox` stays false.

## 4. Order requests (agent -> `bots\line bookie\comms\orders\*.json`)
Every request has `id` and `type`. It may also have `dry_run: true`, which validates only and never writes. A dry run never uses up the id. Order tickets need `p_model` (your probability for the ticket, 0-1): sports tickets without one are rejected (`model_probability`), and weather/other tickets also face the `min_edge` floor.

| type | fields |
|---|---|
| order (single) | `legs:[{ticker, side}]` (1 leg), `limit_price_cents` 1-99, `count`, `p_model` (0-1), optional `min_edge_c` (blank = off) |
| order (combo) | `combo:true`, `legs:[{ticker, side}]` (2+), `side` (yes), `limit_price_cents`, `count`, `p_model` (joint, 0-1), optional `quote_id` (accept this quote directly), optional `validate_with_kalshi` (creates the combo on Kalshi to test it, only after the owner's yes; counts toward `rfq_weekly_cap`, default 200) |
| cancel | `order_id` |
| amend | `order_id`, `limit_price_cents` and/or `count` |
| decrease | `order_id`, `reduce_by` |
| sell | `ticker`, `side`, `count`, `limit_price_cents` |
| close | `ticker`, `limit_price_cents` (sells the whole position) |
| read | `what`: balance, positions, resting, fills, or settlements |

Locked packet fields. Singles: `id, decision, ticker, side, limit_price_cents, count`. Combos: `id, decision, quote_id, legs[], joint_p, side, limit_price_cents, count`.

Combo checks: every leg exists and is open; the leg count fits the collection's size_min/size_max; each event is in `associated_events`; is_all_yes / single-market-per-event rules hold; no leg is duplicated; there are no YES legs on two outcomes of one game. The receipt includes `joint_p` from our sims (null when no sim has per-run samples).

Combo execution: create the combo, send an RFQ, poll quotes for up to `quote_wait_s`, and accept the best quote at or under `limit_price_cents`. If no quote is good enough, cancel the RFQ.

Bounded auto-retry (2026-11-12, OFF in the public build: a resend is a new ticket and needs the owner's yes again). When enabled in a private build, intake retries a *transient* order failure only — combo ticker 404 (not yet listed), timeouts/network errors, or no quote yet / RFQ expired with no maker. Max 3 tries or ~60s wall clock. Each retry live-reprices first and must not exceed the original `limit_price_cents` or `count` (or the risk caps). Hard refusals are never retried: market closed or settled, dead or already-hit leg, edge gone, genuine funding/limits refusal (not enough cash, risk/exposure cap), `duplicated_legs`. Kill-switch `refused` and duplicate ids are also final.

## 5. Receipts (bookie -> `bots\line bookie\comms\relay\receipt_<id>.json`; older files may still carry the `line_bookie - ` prefix)
`{id, type, status, reason, attempts, attempt_count, history, ...details}`. There is **one** receipt file per ticket and it always holds the latest status: `awaiting_confirmation` when parked, then the final result after the yes/no (earlier statuses move into `history`). Only a re-filed duplicate id gets its own `receipt_<id>_dup<stamp>.json`. `attempts` lists each try (`n`, `status`, `reason`, `at`, `limit_price_cents`). Status values:
- `validated`: the dry-run passed.
- `refused`: the kill switch is off or writes are locked.
- `awaiting_confirmation`: public build. The ticket is valid and parked in `comms\pending\` until the owner says yes (`confirm <id> --yes`) or no (`confirm <id> --no`). Do not resend it.
- `declined`: the owner said no. `expired`: nobody answered within `pending_expiry_min`.
- `rejected`: the request failed checks. `reason` holds the exact Kalshi or validation message.
- `filled` / `resting`: the order was placed (with `order_id` and fill counts).
- `accepted`: a combo quote was accepted.
- `ok`: a read or cancel/amend/decrease succeeded (results are in `data`).
- `error`: a Kalshi or network failure, with the exact reason.

Filled orders are recorded in `logs\parlay_ledger.jsonl`. `python line_bookie.py parlay-ledger grade` grades them after the games into `parlay_graded.jsonl` (hit rate and the Brier score of joint_p).

## 6. CLI
`python line_bookie.py order-intake --once` processes the inbox. `python line_bookie.py order-intake --file X --dry-run` validates one file (no id used up; without a readable Kalshi account the bankroll/daily/exposure rules are skipped with a note). `python line_bookie.py confirm` lists the yes/no queue; `confirm <id> --yes` / `confirm <id> --no` / `deny <id>` answer it. The bookie menu has 8 Agent desk.

## 7. v1.1 additions (2026-10-26 loop test)
- Every Kalshi line, game-level and player row, now carries `sim_p`: the share of sim runs where YES hits. It's a sim summary, not a pick. Lines also carry `strike`, `side_label` and `last`, plus `ticker, event_ticker, yes_bid, yes_ask, no_bid, no_ask, status`. Player rows also have `line, label, series`.
- Packet top level: NBA has `score_pairs` (1000 per-run finals). Soccer has `sim_score_dist` ({"h-a": count}). `kalshi.sim_p_source` names the sim file.
- NBA sims save `player_runs` (pts, reb, ast, tpm, stl, blk per run) in sim.json. Player-prop legs (pts/reb/ast/3pt/stl/blk/PRA, double-double, triple-double, stocks) now get a same-game `joint_p`. First-half/first-quarter and corners markets stay unsupported (null `sim_p`).
- Intake rules:
  - Ids are single-use (`logs\kalshi\intake_ids.jsonl`). A reused id is `rejected` "duplicate id"; resend as `<id>_r1`.
  - cancel/amend/decrease look up the order first and reject it if it isn't resting.
  - amend takes `limit_price_cents` and/or `count` and fills the rest from the order.
  - GET order is normalized before that fill (2026-10-27): cent prices come from `yes_price_dollars` / `no_price_dollars`, count from `remaining_count_fp`. Side is the side we sent (echo), else `outcome_side` as a buy. Kalshi's raw echo of a NO buy is sell/yes with null cent fields. Do not amend off the raw echo.
  - sell checks that you hold enough on that side.
  - Combos also reject YES spreads on both teams of one game.
  - Non-object JSON, bad JSON and BOM files get a receipt and never crash the desk.
- Receipt `reason` now carries Kalshi's own error text (`HTTP 404: not_found: not found`).
- Writes retry only on 429 (Kalshi didn't act on it). After a 5xx or network error on a write, the receipt says the outcome is unknown, so read `resting`/`positions` before resending.
- Test overrides: `LB_INTAKE_DIR`, `LB_RECEIPT_DIR` (diag only).

## 8. Team learnings (v1.2, 2026-10-26)
- Each team has its own notebook: `<sport>\data\teams\<team_slug>\LEARNINGS.md` (soccer: `soccer\data\<league>\<club>\`, weather: `weather\locations\<ST>\`; moved 2026-10-31 from the old `teams\` folder). The league is `nba`, `epl`, `la_liga`, `serie_a`, `bundesliga`, `ligue_1` or `mls`. The bookie creates it from a template the first time that team gets a packet. Template sections:
  - Recent results vs sim
  - Coach notes
  - Player trends
  - Kalshi line tendencies
  - Bets: hit / missed and why
  - Player tendencies (form, home/away, rest, back-to-back, clutch, vs specific opponents/defenders)
  - Lineup / on-off pairings (X with/without Y: usage, pts, reb, ast deltas)
  - Psychology / context (streaks, revenge games, contract/role changes, narrative)
  - Hypotheses: `H<n> | claim | evidence for/against count | testing/confirmed/rejected | last game key`
  - Projection adjustments vs sim (player, stat, +/- amount, linked hypothesis, active y/n)
  - Results log
- Older files get any missing sections appended automatically. The bookie never rewrites them.
- The stub has two parts:
  - `### Auto (bookie)`, filled from ESPN's public box score: split context (home/away, plus rest and back-to-back when known), who did not play, each player's actual min/pts/reb/ast against the sim mean (when the packet carries player_runs), and with/without deltas computed from `box_log.jsonl` beside the file. The deltas need at least 2 games each way, and the bookie logs one line per game.
  - `### Agent reasoning`, blank `(agent)` lines covering miss vs sim, coach, tendencies/splits, the on/off read, psychology, hypotheses touched (+1/-1 and status), and which projection adjustments to keep or drop.
- Play-by-play on/off and clutch splits are agent work. The bookie does not pull play-by-play.
- Packets carry `team_learnings: {"home": path, "away": path}`. Read both files before judging the game.
- After the final, the bookie appends ONE stub per game to both teams' files: `## Result <date> vs|at <opp>  <!-- game:<game_key> -->`. The stub holds the final score, the sim expectation, the packet path and blank `(agent)` lines.
- **Contract:**
  - The bookie only appends stubs, and it never writes the same game id twice.
  - The agent fills the `(agent)` lines and may append notes under any section.
  - Nobody deletes or rewrites old entries.
  - The agent never edits the template header.

## 9. Slate, scheduler and packet tags (v1.2)
- **Packet tags:**
  - `game_key`: `nba:<espn_event_id>` or `soccer:<league>:<espn_event_id>`. It's unique per game, so use it to dedupe.
  - `favorites`: the favorite team ids in this game. Favorite vs favorite is ONE packet carrying both tags, and the coached game already has both teams' married coaches.
  - `team_learnings`: the two notebook paths above.
- **Scheduler** (`line_bookie.py --plan` / menu 0). It fires only for favorite teams that are switched ON (`config\favorites.json` `enabled`). Times are relative to the start:
  - warm-up at start − `cadence_warmup_min` (180)
  - injury recheck + sims + coached game at start − `cadence_recheck_min` (90)
  - injury recheck (it re-sims if a status changed) + Kalshi odds + packet at start − `packet_lead_min` (60)
  - one owner note at the same time as the packet
  - learnings stubs at start + 4h (NBA) or + 2.5h (soccer)
- A missed window is skipped and logged. `logs\cadence_ledger.jsonl` keys every step by (game_key, step), so a restart never double-sends. Every fire is logged to `logs\cadence.jsonl`.
- **Comms lanes for a listener (2026-10-26):** Line Bookie has its own lanes under `bots\line bookie\comms\`: `inbox\` (packets to the agent), `orders\` (agent requests), `done\` (`packets\`, `orders\`, `failed\`), `relay\` (receipts + `event_<step>_<key>_<stamp>.json`, older ones `line_bookie - event_...`). Config: `config\comms.json`. Files are written as `.tmp` and then renamed, so watch `*.json` only.
  - NBA: `line_bookie - basketball_<AWAY>_at_<HOME>_<YYYYMMDD_HHMMSS>.json`
  - Soccer: `line_bookie - soccer_<HOME>_v_<AWAY>_<YYYYMMDD_HHMMSS>.json`. Soccer puts HOME first.
  - Weather (the labeled example lane; on by default, packets flow while the scheduler runs): `line_bookie - weather_<ST>_<high|low>_<YYYYMMDD_HHMMSS>.json`
  - Receipts: `receipt_<request id>.json` (older: `line_bookie - receipt_<request id>.json`)
- Owner notes go to `workspace\owner_inbox\line_bookie - <lane>_..._<stamp>.md`. They're not for the agent.

## Autopsy loop (post-game)
- Cadence settle step (~final+30m) runs the folded autopsy (manual: `python line_bookie.py autopsy <game_key> [packet] [day]`).
- Pulls final + box, grades every ticket in logs\agent_tickets.jsonl (shadow + live) via Kalshi result, computes CLV, sim vs actual (team + players), coach plan vs reality.
- Writes comms\inbox\line_bookie - autopsy_<game>_<stamp>.json + relay event.
- Agent must: fill LEARNINGS, update hypotheses, emit tune requests to bot_logs\code_requests.json (Code Tuner).
- Every dry_run ticket is auto paper-logged (tag shadow) by order_intake.

## Packet upgrades (2026-10-26, packet extras in line_bookie.py) - what the agent must read before any ticket
- lineup_check: ESPN injuries (NBA) / confirmed XI (soccer, posts ~T-60). conflicts[] = sim vs lineup; players also carry lineup_flag. material_change true -> re-weight those players' legs (sim is NOT re-run) or skip. Soccer XI missing at packet time -> re-check before betting.
- sim_runs_info: soccer sims now save a per-run sidecar (runs_path: goals/shots/SOT/assists per player, halftime score, first scorer) -> exact joint_p for player legs in combo_price. NBA already has player_runs.
- unmatched_markets[].sim_p (+ sim_note): soccer correct score, 1H/2H winner/total/spread/BTTS, first scorer, 2+/3+ goals priced from runs/score_dist. NBA quarter/half markets: no sim data (says so).
- Every Kalshi row: open {yes_bid, yes_ask, at} (first seen, logs\kalshi\price_seen.json), move_c, now_at.
- depth (+ edge_c) on rows where sim beats price by >= depth_edge_c: top 3 yes bids / yes asks with size. Check size before sizing a bet.
- context_extra: last five per team, head-to-head, rest days / back_to_back, season series, ATS records if ESPN lists them.
- learnings_excerpt: each team's Hypotheses + Projection adjustments (last 15 lines). Full file still in team_learnings.
- Multi-venue: polymarket (gamma public, read-only) and book (ESPN pickcenter, ONE book, no-vig; not a multi-book consensus). lines[] = flat table per Kalshi ticker: kalshi_bid/ask, poly_p, book_p, sim_p, open_ask/open_at, move_c, depth, divergence (any two of kalshi mid / poly / book / sim apart >= 5 pts). venue_coverage = counts.
  Use other venues as a CROSS-CHECK only. Execution stays on Kalshi. A divergence is a question to answer, not an edge by itself.
- RFQ combo quote: order request {"type":"quote","id":...,"legs":[{ticker,side}],"contracts":1} -> receipt with combo_ticker, combo bid/ask, best maker RFQ price; RFQ is cancelled right after. Never places an order. It is a Kalshi write, so it is parked for the owner's yes like an order. Counts toward rfq_weekly_cap (Settings, default 200/week; Kalshi hard cap 5000). Use for 1-3 top combos only.

## Fresh settings + lineup lock (2026-10-26, lineup lock + cadence in line_bookie.py)
- Cadence now runs the sim updaters itself (basketball updater.Background, which also drives the soccer updater every 10 min). Before, they ran only while the Line Bookie menu was open.
- Warm-up (T-180) force-refreshes both teams (NBA: status + injuries + depth, recent minutes, roles; soccer: injuries + matchday squads) and logs changes to logs\warmup_refresh.jsonl.
- Steps: warmup T-180, sims T-90 NBA / T-105 soccer, packet T-60 NBA / T-75 soccer (soccer_packet_lead_minutes), lineup T-lead+2 until T-5, settle.
- Every packet carries lineup_status projected|confirmed (+ lineup_confirmed). If the lineup is confirmed at packet time, the sim is re-run on it first.
- The lineup step polls (NBA official starters / inactives, soccer confirmed XI). A confirmed lineup that differs materially from the sim, with >= lineup_resim_min_minutes (12) to tip, triggers re-sim + coach + new packet (supersedes, packet_update true). Otherwise a 'line_bookie - packet_update_<game>_<stamp>.json' lands in comms\inbox with the conflicts.
- Agent: never bet a projected packet with lineup conflicts on the affected players. Wait for the packet_update, or re-weight those legs yourself.

## Coach mode (coach_mode_enabled)
- Knob: config\bookie_tunables.json `coach_mode_enabled` (Settings menu, or `python line_bookie.py coach on|off|status` / `Coach Mode.bat`).
- Public default: ON with `coach_provider` auto (live coaches with a key, offline heuristic coach without; line_bookie.py TUNABLE_DEFAULTS).
- Every packet, packet_update and autopsy carries `coach_mode: on|off`.
- OFF: no coached game is run (zero coach / Grok calls). Packets drop coached_game, coached_match, coached_mc, lever_legend, rules_alert and players_table[].coached_game_line. Autopsies drop coached_game_final and the coach-vs-reality task.
- Agent with coach_mode off: reason from the 1000-run sim (expectation, box means, sim_probs, sim_joint), market lines (Kalshi, Polymarket, book), recent_form, sim_bias and LEARNINGS. Never treat a missing coached game as an error; skip any coach-based checks.

## Cross-game combos: slate packet + leg pool (2026-10-26)
- **Slate packet:** `comms\inbox\line_bookie - slate_<date>_<stamp>.json` (kind `slate_package`), one per day at first tip minus `slate_packet_lead_minutes` (default 120, Settings). It lists every game's best open legs with ask, sim_p, edge, Polymarket and book cross-checks, lineup status, sim-bias flags and the book consensus. Games without a packet yet are under `pending` and join when their game packet lands (T-60 NBA, T-75 soccer).
- **Leg pool:** `state\leg_pool.json`. Each game packet adds its top legs (edge >= `leg_pool_min_edge_c`, max `leg_pool_per_game`). `python line_bookie.py leg-pool open` lists open legs. `python line_bookie.py leg-pool joint T1 T2 ..` gives the sim joint: same-game legs from shared sim runs, games independent.
- **Kalshi:** cross-game combos are allowed. Collection `KXMVESPORTSMULTIGAMEEXTENDED-R` was verified 2026-10-26 by creating a 2-game combo. Price it with a `quote` request (RFQ, counts toward `rfq_weekly_cap`).
- (Retired: the old tip lock rule. Started games are bettable after the live box-score re-price; only final games or closed/settled markets block.)
- **Caps:** stake $3-$10 per ticket. `max_tickets_per_idea` (3) means a 4th ticket the same day sharing a leg is rejected.
- **Pre-bet review is still required for EVERY game in a cross-game ticket** (packet, LEARNINGS, logs, autopsies, lineup status). Prefer legs from confirmed lineups, and don't use sim-bias-flagged game lines as combo anchors.

## Context tags (2026-10-26)
NBA packets: recent_form[].recent_games (margin, blowout, OT, foul_trouble, short_minutes), min_l5_clean, min_gap_clean, min_home/away, small_sample, minutes_restriction_flag, opp_strength_l5; context_tags (sim_projects_blowout, per team rest_days, back_to_back, last_game travel, altitude_ft, out, usage_redistribution). See the skill's CONTEXT CHECK.

## More context (2026-10-26, context extras in line_bookie.py)
NBA packets: referees (crew, per_ref, crew_pts_rel/pf_rel/fta_rel), motivation (records, national_tv, division_game, rivalry, revenge_games), rotation_context (new_or_moved, new_rotation_flag, rotation_size_l5, top5_minutes_share_l5). Soccer packets: congestion (within_4_days, cup_or_europe_nearby, rotation_risk), discipline_subs (red_cards_l3, first_sub_avg_min, subs_per_match), weather (temp_c, precip_mm, wind_kmh, flag). Cached in logs\context_cache. All free sources.


## Packet readiness contract (2026-11-10)
`readiness_card` and `readiness_text` precede market/score content in NBA, soccer and city-weather packets. 
## Box-score cards (2026-11-12)

One built-in Line Bookie pipeline renders every box-score PNG (sim game, coach game, live proposal). Live proposal is the agent's own read and never carries Gork/Grok coach labels. Output is a standardized PNG under `logs\cards\<YYYYMMDD>\<AWAY>_at_<HOME>\`, logged in `logs\cards.jsonl`. Cards show factual header fields only (card type, game, coaches/models where applicable, timestamp) — no commentary, post notes, or disclaimers.

    python line_bookie.py card submit <json>
    python line_bookie.py card drain

The same JSON dropped in `comms\cards\inbox\` is drained by `card drain` or automatically on a cadence tick. Sim runs, coached runs, and chair proposals call this pipeline themselves. This command does not start the loop, place orders, or send Telegram.

The chair rechecks the frozen `readiness_sources` against the CURRENT clock; a cached READY card never blesses stale evidence. Unknown source/as-of is a failure, never replaced by file mtime or a later refresh.

Hard windows in `config/bookie_tunables.json`: team data 60h, injury 6h, lineup 24h (projected NBA ESPN depth is explicitly not confirmed XI), forecast 6h, station observation 1.5h. Missing/stale/future source evidence, failed/unverified enabled coach, invalid/missing probability layer or an invented NBA quarter/half probability BLOCKS before proposal/market paths. Null period probabilities remain individually unavailable, not fabricated and not admitted as legs; valid full-game markets need not be canceled solely because unsupported periods are listed.

`bet_probability_layer` names what actually prices `sim_p`: current matching uses **raw_mc**, not the nearby featured illustration or coached MC. `coached_mc` is a distinct distribution when present (older packets only; from 2026-11-12 NBA packets carry ONE coached game, `coached_game.layer = COACHED_GAME`, with `timeout_calls`, `coach_identity`, `pregame_plans`, `timeouts_left` and `reserve_rule`, and no `coached_mc`). Featured game's final score is **ILLUSTRATION ONLY**. Coach channel availability is not measured causal attribution. NBA offensive-rebound/three-rate knobs are labeled cosmetic. Only existing paired `rules_effect` is reported as measured; no per-dial benefit is invented.

Readiness shows historical soccer +0.246 actual-minus-model goals (n=404) and NBA slider approximately -1.1 total points as disclosed context, never a second offset. Soccer weather notes come from `soccer/config/weather_cal.json`: wind negative sample; rain slightly more goals; snow n=5 small/capped and excluded by engine n>=20. Nightly approved refit is unchanged; no goal_scale is applied by readiness.

Receipt projection sheets and rendered owner/Telegram text retain readiness before the first line. A readiness failure is not a ticket and cannot be overwritten by an always-bet proposal.

Readiness also freezes ESPN schedule (36 h), current-season scored model data (60 h), and enabled current-season Understat xG (72 h). Refreshed rosters cannot make a failed xG fetch current. These windows live in bookie_tunables.json; historical-season training files are intentionally exempt.

A loaded soccer squad_current.json is also frozen and freshness-gated (model_squad, 60 h); a new team.json alone cannot renew an old model-facing squad.

Readiness also reports serialized raw/coached/featured sim counts (missing counts are unknown, not inferred from requested options), plus the configured weather lane ON/OFF separately from process/data freshness. The existing approved nightly soccer refit remains enabled; this pass does not run or alter it.

Real-game audit: inspect `decision_artifact`, `mechanism_inventory`, `comparison_scope`, `featured_run`, and `coach_scorecard`. Transition-changed / cosmetic / rejected calls are distinct from verified score credit. Whole-policy deltas are within-model estimates, not actual coaching accuracy. Use your existing final-adoption and parlay rails unchanged; the coached layer only refines predictions. Stored replay run 0 is illustration, never a probability by itself. Research/data-blocked gates remain visible in `research_extras` / profile completeness.


## Weather settlement-sensor shadow environment (2026-11-10)
- Canonical commands: `python line_bookie.py weather-sensor once` (all configured cities), `... once --cities NYC,HOU,AUS`, and `... grade`. Each command forces `LB_ORDERS_LOCK=1` in its own process. They do not start services.
- One stable environment file per city/climate date: `weather/shadow/sensor/YYYY-MM-DD/CITY.json`. Sections: `where`, `now`, `around`, `models`, `dead_brackets`, `book`, `gap`, `grade`. Prediction snapshots are append-only in `predictions.jsonl`; raw public-source evidence is retained separately; `grade.json` and `settlements.json` are research-only, with idempotent append-only settled autopsies in `grades.jsonl` (truth revisions retained).
- Exact settlement station, not nearest city: each series is checked against current Kalshi `rules_primary` CLI code and public NWS station identity, using the built-in CLI-to-ICAO registry. NYC=KNYC Central Park, HOU=KHOU Hobby (not IAH), AUS=KAUS Bergstrom (not Camp Mabry). Missing/mismatched rules explicitly invalidate the snapshot.
- Neighbor-first: one bulk IEM ASOS/METAR request obtains target+neighbors. Files disclose temperature/dewpoint/sky/wind, 3-hour change, printed sample extremes, neighbor hot/cold differences, cloud breaks/wind shifts and exploratory lag alignment. Rounding uses conservative +/-1F bounds; samples are NOT official final daily extremes.
- This is NOT a replacement weather model. It reuses the unchanged `weather/micro/wx_packets.py::simulate` t6/observation/rest-hourly engine and existing calibrated uncertainty. The neighbor probe changes only a shadow copy of remaining forecast hours: 0.25 times median neighbor-vs-target 3-hour change, capped +/-2F. That is an unearned ablation hypothesis, not measured skill. Applied neighbor weight=0.
- Model metadata lists HRRR, NBM, ECMWF and configured other centers. The free provider metadata API supplies genuine published initialization/availability ages for HRRR, NBM and ECMWF (https://open-meteo.com/en/docs/model-updates). Seamless composites remain unknown, and forecast responses are not pinned to those published runs (10-minute replication caveat). NWS grid issue age is recorded as human forecast issuance, not NWP initialization. AFD sense is not fitted in this neighbor-first pass. Existing measured model bias is disclosed/applied once. Unknown/composite or unpinned runs remain an explicit gap blocker.
- Gap gate: disagree with BOTH unanchored blend and executable book on the same side by more than the existing rounded taker fee plus 5 percentage points noise. Within 2pp of book midpoint = pin, not edge. Shadow probes also respect the existing 5c floor and 98c ceiling; sub-5c lottery prices cannot earn a sense. Three distinct observation timestamps, >=30 minutes apart and <=2h apart, with no reversal, are required. All outputs remain `STAND_DOWN`, including research candidates.
- Grader locks the first eligible prospective snapshot per city/day/kind and version, grades against settled Kalshi `expiration_value` matching the contract's CLI code, and logs residual, Brier and fixed-size hypothetical post-fee results for baseline versus neighbor ablation. Preliminary observations and NBM are not settlement truth. No historical backfill is called a locked forecast. At least 20 distinct settled days, 20 hypothetical contracts, improved settled absolute error AND positive post-fee result/uplift are required just for human review; no automatic promotion, weights remain zero. Cloud/wind/obs-pace/AFD/marine-layer are context-only until independently ablated.
- The sensor file is environment/context only. It is NOT a bet packet, intent, size input, chair order reference, or live inbox feed. Never turn its gaps into orders. Existing live weather lane and every existing clamp remain unchanged; soccer weather still ignores n<20 and clamps supported buckets to +/-3%. No recurring collector is installed or started by this change.

## 10. Agent lanes (2026-11-13)
- **Chair cron hook** (your agent's own schedule; this is the contract it calls):
  1. Read `bots\line bookie\comms\inbox\*.json` oldest first, per `skills\betting-machine\SKILL.md`.
  2. File each order as `comms\orders\<id>.json`: write `<id>.json.tmp`, then rename to `.json` (never a half-written file).
  3. The running loop drains `comms\orders` within ~60 s (orders thread, same gates as a tick) and parks each valid ticket in `comms\pending\` for the user. Receipts land in `comms\relay\receipt_<id>.json`.
  4. Loop not running: `python line_bookie.py order-intake --once` drains once through the same gates.
  5. `python line_bookie.py --status` is a read-only check (lock owner, execution switch, heartbeat, meeting lane). It never starts anything.
- **Meeting / control lane:** the agent writes `bots\json_relay\line_bookie_meeting.json` (template: `line_bookie_meeting.example.json` next to it). Fields: `id`, `from`, `intent` (`status` | `focus` | `clear_focus` | `pause` | `resume` | `note`), plus `reason`, `focus`, `until` (ISO, auto-resume) or `message`. The loop reads it every tick, writes `line_bookie_meeting_response.json` (and `comms\relay\meeting_response_<ts>.json`), acks on the agent ack bus, and archives the request to `comms\done\meeting\`. `pause` stops new sims / packets only; order intake keeps draining through its gates. The lane never places orders: an `order` field is refused with a pointer to `comms\orders`.
- **Shared envelope:** every Line Bookie packet (game, slate, packet_update, autopsy, day_learning, receipt, cadence event, meeting response) carries `kind`, `severity`, `dedupe_key`, `source_skill` (`betting-machine`), `summary`, `detail`, `auto_resume`, `ts`.
- **Ack bus:** `bots\bot_logs\agent_acks.jsonl` gets one row per receipt (`applied` / `rejected` / `resulting_state`), per meeting request, and a `patch_landed` row after a live reload.
- **Anomaly bus:** `bots\bot_logs\agent_anomalies.jsonl`: `tick_error_streak` (3, 10, 30 in a row), `stale_feed` (packet built on stale data), `kill_switch_refused`, `funding_move`, `order_outcome_unknown`, `cadence_step_error`. Critical ones also drop an agent inbox item.
- **Restart report:** after a live reload the new code writes `owner_inbox\line_bookie - bot_restart_<ts>.md` (envelope fields) and refreshes `state\last_good\line_bookie.py`. A reload that dies before the scheduler starts writes `bot_restart_failed` (high) with the last-good path.
- **Heartbeat:** `logs\line_bookie_heartbeat.json`, atomic, written after every tick: `scheduler` (running / stopped / elsewhere), `tick_error_streak`, `last_tick_ok`, `last_tick_error`, `stop_reason`, and a `warning` line when the scheduler stops (also in `logs\bookie.log`).

## Soccer goal-scale nightly refit
`soccer/micro/sc_autopsy.py` calls `refit_goal_scale()` in `run()`. `_refit_on()` defaults to true; set `goal_scale_nightly_refit` to false in `soccer/config/settings.json` to turn the automatic nightly refit off.
