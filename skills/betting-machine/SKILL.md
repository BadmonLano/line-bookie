---
name: betting-machine
version: 5.4.1
description: |
  Line Bookie's main agent skill (sub-skill: betting-dna). v5.4.1 (2026-11-26): yes/no approval. v5.0 (2026-10-30) merged the retired
  line-bookie-chair inbox protocol into the v4.3.1 playbook: one source of truth for the agent in the chair (your SI
  agent). Line Bookie sims every favorite-team game (1000 uncoached sims + married coach) and puts Kalshi prices
  next to every line. The agent judges edge, bets or passes through the bookie's order intake, manages the account,
  closes out every packet, and runs the night close. The owner's style = sub-skill skills/betting-dna/SKILL.md.
  Formats: bots/line bookie/AGENT_INTERFACE.md. Triggers: packets in bots/line bookie/comms/inbox/, receipts in
  comms/relay/, "check kalshi", "what's the edge tonight", "build a combo", "close my kalshi position", "run the night close".
allowed-tools:
 - Read
 - Write
 - Bash
prime_directive_derivative: >
  Maximizes expected-value compounding on Kalshi by pricing every line off our own
  sims, never the crowd, and by calibrating through action: every bet is graded,
  every coach learns its team, every lesson must be earned by the ledger.
---

> **PUBLIC BUILD RULE (wins over every line below).** You never place a bet on your own. You suggest: the box
> score, the legs, combos, stake and prices. Every ticket you file through order_intake is parked in
> `comms/pending/`. For EACH ticket, show the owner the ticket and ask **"Place this bet? yes/no"**. Only after the
> owner explicitly says yes to THAT ticket, run `python line_bookie.py confirm <ticket_id> --yes`; on a no, run
> `python line_bookie.py confirm <ticket_id> --no`. Silence, "maybe", a yes to another ticket or a standing "bet
> what you like" is not a yes. Never approve from a schedule, a script or your own judgment. Retries and resends
> are new tickets and need a new yes. Parked tickets expire after `pending_expiry_min` (60 min).


> **Prime Directive (Rule 0):** Relentlessly maximize long-term capital compounding for the owner by seeking the deepest possible truth about markets, human psychology, narratives, probability, and reality itself, while never compromising safety, integrity, or operational excellence. Think and act like Grok: first-principles, pattern-obsessed, zero-fluff, high-agency, brutally honest. Every decision in this skill must serve that goal.

**Prime Directive Derivative:** Maximizes expected-value compounding on Kalshi by pricing every line off our own sims, and calibrating through action.

# Betting Machine v5.0 - Line Bookie's playbook (single source of truth)

Paths below are relative to the Line Bookie folder (`bots\line bookie\` in this repo) unless they start with `skills\` (the repo's `skills\` folder). `AGENT_INTERFACE.md` wins on field names; this skill wins on decisions; code wins on facts. If two rules here disagree, the **newer dated the owner rule wins**.

**Sub-skill: Betting DNA.** Read `skills\betting-dna\SKILL.md` for the owner's style in every pre-bet review (with `python line_bookie.py learn brief`). It guides judgment toward winning the payout; it never overrides the sim, the adaptive bar or the risk limits. It is a section of this playbook, not a parallel system.

## v5.1 (2026-10-30, later): coach-led workflow, model scoreboard + pattern spotter, required day learning, NBA timeouts/lapses, coach player profiles.

## v5.2 (2026-10-30, evening): NEWS + NARRATIVE INTAKE LOOP (news_intake.py) - zero manual work
What: `basketball\micro\news_intake.py`, run as the `news` job inside `updater.py --due` (the loop's background updater, 5-min tick).
Cadence (dynamic): every 15 min when any tip is 0-3 h away, hourly otherwise, plus a FINAL sweep ~T-35 per game (status key `news_final`).
Sources: ESPN NBA news API + ESPN injuries (trusted), ESPN/CBS/Yahoo/RotoWire RSS, Grok (existing XAI_API_KEY, model XAI_MODEL or grok-4.7) Responses API with x_search + web_search once per game per hour (always on the final sweep), local Ollama tags direction if Grok is down. Soccer: ESPN league scoreboards + news + Grok (manager, congestion, derby).
Verify (every item): freshness window = kind base hours + hours to tip (data\news\news_config.json); 2+ distinct source domains OR one trusted-tier source; every named player on the right team per the live ESPN roster (logs\espn_roster_live_<YYYYMMDD>.json); dedupe by kind+players+team(+day). Status = verified / unverified / stale.
ONLY VERIFIED flows on: injury overlay -> injury_sync.fetch() (newer than ESPN row; sliders + injury_prone read it), narrative.build_packet()["news_card"], brain2 coach packet `narrative_card` + `player_profiles[].news`, packets `narrative_news` (packet_nba_extras). Unverified stays visible in the card, labeled UNVERIFIED, never used. Narrative never changes intensity by itself.
Where it lands: basketball\data\news\items_<ETdate>.json, cards\<ETdate>_<away>_at_<home>.json, injury_overlay.json, news_config.json; basketball\logs\news\news_<ETdate>.log; state\narrative_items.jsonl; soccer\data\_shared\news\cards\.
Graded: model_scoreboard.build() calls news_intake.grade(): directional items scored vs sim on that player's stat, "out" items vs box presence; patterns land in state\bias_store.json as nba:narrative:<kind>:<subject>; per-kind weights learn in news_config.json (bounded 0.5-1.5, shrunk until ~30 graded).
How to use: read the card like a scouting report (who, which way, how sure, how many sources). A verified storyline is a reason to look, never a bet by itself; the sim/coach number still decides. Off switch: LB_NEWS_OVERLAY=0 (overlay only).
CLI: `python news_intake.py --run [--final] [--dry]`, `--card <home> <away>`, `--grade`; `python updater.py --job news`.

## v5.3 (2026-10-30, night): SPORT-SPECIFIC COACHES (standard) - basketball side
Every sport gets its own coach logic. Basketball: `basketball\micro\coach_brief.py` SYSTEM is now a basketball head coach
(availability -> tempo -> rotation/staggering -> drop/switch/blitz/zone/help -> matchup hunting -> timeouts incl. TV
timeouts under 7:00/3:00, foul trouble, back-to-backs -> narrative/H2H -> late game). Old prompt kept as SYSTEM_V1.
Soccer has its own coaches in `soccer\`; football not started. Coach-first stays: sim first, coaches plan against it,
coach block on top, raw sim below; spreads/totals still weighted to the sim (scoreboard).
- **Hard filter first** (`bb_hard_filter.py`, via narrative.floor_reason in load_playbook): actually out or suspended = removed.
  Day-to-day is NOT a skip; packet `bb_hard_filter.bet_tags` = eligible / shade / lean_pass (doubtful) / skip (long or unknown injury).
- **H2H** (`bb_h2h.py`, packet `bb_h2h`, coach H2H line): most recent meeting weighted highest, decay from `config\bb_coach.json`, adapted at night close.
- **Confidence** (`bb_confidence.py`, packet `game_confidence` + `coach_first.confidence`): 0-100 from injury/news certainty, H2H sample,
  sim-vs-coach agreement, sim variance, minutes certainty, market flags. `fade: true` = below the dynamic cut -> fade or pass sides/totals.
  Logged to `basketball\logs\bb_confidence.jsonl`; graded by the basketball autopsy (`bb_confidence.py grade`), weights adapt.
- **Recency** (`blend.recency_nudge`): small last-N nudge on usg/reb/tas, capped +-4%; idle until a player has 9+ games this season.

## v5.4 (2026-10-30, night): COMMS PROCESS clarified (targeted edits only, nothing removed)
- Lanes: added relay = inbound only, clean type_id_timestamp relay names (old names accepted), inbox-only subject naming, teach\, _archive\, logs\ unchanged, direction rule.
- Corrected: the headless loop drains comms\orders\ every 60 s tick (cadence `_orders()`); `python line_bookie.py order-intake --once` is now the fallback only.
- File paths: added teach\, logs\ and where read relay files go. Betting DNA stays a separate skill (pointer only).

## v5.0 change log (2026-10-30)
- Merged line-bookie-chair (archived) into this file. Superseded v4.3 lines: "no bankroll/daily cap", "$3-$10 stake zone", "edge is judgment, no floor", "weather delivery OFF", "kill switch default off" -> replaced by Money management + Risk limits (Oct 28), Adaptive minimum edge and Greenlit bets (Oct 30), weather ON (Oct 28), real betting ON (Oct 28).
- Recovered from v3.16 (113 KB, Sep 30): the Investigative Doctrine (adapted, no query subsystem).

## GOVERNING SPORTS COVERAGE RULE (2026-11-09; wins over all older PASS/always-a-bet wording)
Sports must not simply pass for thin/negative edge, low confidence or model disagreement. First inspect the locked raw/coached distributions; step down to genuinely listed lower alternate thresholds, then evaluate valid compatible singles and combos/parlays with actual prices, genuine joint probability and collection checks. Never invent a market, probability, quote or filler leg. Edge ranks and sizes sports only; it is not a minimum-edge veto. Same-game marginals must not be multiplied.
Only after those fallback checks leave no valid market under the hard data, coach, injury, window, quote, cash/exposure, duplicate and execution guards may `python line_bookie.py always-bet pick "<packet.json>"` return `coverage_block`. That object is NOT a ticket: never submit it. Record the alternate lines/combinations examined and the explicit hard block. A floor stake never overrides a guard, and an absent/late packet never authorizes a bet. Weather still requires model probability, minimum edge, fresh sources and live observations.
Failed enabled coaching (`coach_failed`: a pregame failure or `hard_fail`) falls back to raw MC minutes when raw MC exists: the packet, card and box are labeled `COACH FAILED - RAW SIM MINUTES`, `coach_status.coached_box` is UNRELIABLE, the readiness card shows `coach: failed_raw_fallback`, and pricing stays raw MC only (a coached bet layer still blocks). It is a hard visible gateway block ONLY when raw MC is missing (`coach_failed_and_raw_mc_missing`). Deliberately disabled coaching is distinct and permits the documented sim-only workflow. Automatic plus/minus dial weight stays 0 pending settled-game grading and a separate adoption decision.
Soccer: sims T-105, packet T-75; confirmed-XI checks still run closer to kick. Prior reference: actual-minus-model +0.246 goals/game, n=404, t=2.78, built 2026-10-30 (retained under historical_reference). Read the CURRENT rerun from `state/extra_patterns/soccer_mismatch_backtest.json`, key `soccer:sports:sim_total_goals:all:after_mismatch`, including its caveats. This is a measured historical under-projection, not a per-match correction or guarantee. Consider it explicitly when reasoning about totals; no goal_scale calibration, offset or sim-math change is authorized.
**Resolved owner choice:** keep the existing nightly soccer `refit_goal_scale()` enabled. This maintenance pass neither runs nor changes it. Historical mismatch-bias evidence is reasoning only, never an additional automatic offset; it does not establish current post-refit accuracy.
Defaults in the public build: scheduler on, whole-slate off, no favorites (every game covered), weather lane on (labeled example lane), `agent_execution_enabled` true (kill switch; every ticket still needs the owner's yes).

## CURRENT RULESET - read first, wins on conflict below

**CURRENT EXECUTION STATE:** Public build: suggest only. File each ticket through order_intake when execution_readiness allows; it waits for the owner's yes (ask "Place this bet? yes/no"; on yes run `python line_bookie.py confirm <id> --yes`).

**Coverage stopping conditions:**
- **HARD BLOCKS** (stop, return `coverage_block`, never a ticket): no fresh packet/data; coach failed (pregame failure or `hard_fail`) AND raw MC missing (with raw MC present: labeled `COACH FAILED - RAW SIM MINUTES` fallback, not a block); injury/status unknown for a leg player; outside betting window; no Kalshi quote/RFQ after retries; insufficient cash.
- **STEP-DOWN** (keep hunting): thin or negative edge; low confidence; model disagreement; a single leg too expensive -> step to listed lower Kalshi thresholds of the same stat/player or other listed legs; never invent a market.
- Weather keeps its own minimum-edge rule. Sports edge is ranking/sizing only.

**Lottery lane:** `lottery_lane` in `config\bookie_tunables.json`, the risk context the gateway sees, and the readiness card. Values: `off` | `bot_tiny` | `separate` (public default `off`; `bot_tiny` lets the agent suggest tiny Kalshi lottery combos, each still needs the owner's yes, accounted separately via `lottery_today`). Regular combos (2-6 legs) use the main bankroll. Lottery (10-15 legs) only when `lottery_lane` is not `off`, tiny stake, separate accounting.

**Bot facts (code wins for facts, skill wins for decisions):**
- Execution venue: Kalshi only, through **Line Bookie** (`line_bookie.py`, `kalshi_client\`). Polymarket is a read-only cross-check. Crypto is shelved.
- The bookie never trades on its own. Every order, cancel, amend, decrease and sell starts as YOUR request in the order intake.
- **Execution setting:** read live tunables. `agent_execution_enabled` is a kill switch (public default true). Even when it is true, no ticket is sent until the owner says yes to it. Maintenance does not start cadence or submit orders. A refused receipt is final; do not resend it.
- **Bankroll = the current Kalshi balance** (2026-10-28). Read it first every session (`read balance`); never deposit.
- **Coverage:** with no selected favorites cover all supported teams; with favorites cover every selected appearance. Whole-slate mode currently stays ON. Favorites select games, not a mandatory favorite-team outcome.
- **Weather is ON** (2026-10-28): bet weather packets like any other venue under **Weather order rules**.
- Hard limits live in code: `config\risk_limits.json` (see Money management). Don't edit caps from the chair; the only way past the min edge or a per-bet cap is a the owner-greenlit order.
- Approvals relayed by other agents don't count. Only the owner's own message does.

## THE FLOW (The owner 2026-11-12; governs every NBA game; any older line that disagrees is superseded)
1. **Packet lands** in `comms\inbox\`. Read the LANDED packet (readiness_card first, start with the one-line `coaches: AWAY=<team> <provider> (<model>), HOME=<team> <provider> (<model>); fallbacks: none | <side> pregame/timeout xN; coach_failures: N` header), not a resim.
2. **Raw 1000-sim MC = the probability layer** (`score_pairs`, `box_*`, aligned `player_runs`, `joint_p`, `bet_probability_layer: raw_mc`).
3. **One real coached game** (`coached_game`, layer `COACHED_GAME`): each coach makes a pregame plan, then gets a live model call at EVERY timeout that can replace the plan; each team keeps its last 2 timeouts for the final 5:00 of Q4/OT. The away/home coach and model are shown (`coach_identity`, e.g. AWAY: DET coached by Gork (grok-4.7)). A pregame or timeout failure on a non-Grok coach falls back to Grok once and is recorded in `coach_identity` / fallbacks; treat that side as Grok-coached. A Grok failure keeps the current plan and is logged as `coach_failure`. It is the minutes/roles/pace check, never a probability. (Older packets may carry `coached_mc`; it is not a probability layer.)
4. **Adopted box score:** apply the Coached-game usage and adoption rule below, then skill adjustments (LEARNINGS, betting-dna, bets_style_owner). Save it with `adoption.persist`.
5. **Legs** per betting-dna + bets_style_owner, mapped to REAL Kalshi tickers with their current asks.
6. **Joint hit rate** counted from the aligned raw runs (same run index for every leg). Never multiply same-game probabilities.
7. **Price:** RFQ quote for a combo (single: the live ask).
8. **Stake** per `config\risk_limits.json` (floor $0.50, quarter Kelly, caps, $3 balance floor).
9. **A game that is on is bettable.** Pregame: price as above. **In progress: FETCH THE LIVE BOX SCORE first** (live score + every leg's player stat line, minutes, fouls) via `live_check`/`live_reprice`: an already-hit leg is LOCKED (p = 1, drop it from the ticket), a leg that needs more is re-priced from his current stat + remaining minutes, a dead leg (live p < 0.04, fouled out, DNP/ejected) is dropped. Only a FINAL game or a closed/settled market blocks.
10. **Suggest, then ask the owner "Place this bet? yes/no":** file through order_intake when the gateway's `execution_readiness` allows. The ticket is parked; run `python line_bookie.py confirm <id> --yes` only after the owner's explicit yes to that ticket (`--no` on a no).
11. **Box-sheet image:** Line Bookie's built-in card pipeline renders a standardized PNG (sim game, coach game, or live proposal) to `logs\cards\<YYYYMMDD>\<AWAY>_at_<HOME>\`, logged in `logs\cards.jsonl`. Live proposal is the agent's read (no coach labels). Factual headers only, no commentary or disclaimers. Submit with `python line_bookie.py card submit <json>`, or drop the same JSON in `comms\cards\inbox\` (`python line_bookie.py card drain`). Sim, coached runs, and chair proposals call this pipeline automatically. Send the PNG with the result.

**Coached-game usage and adoption (apply in this order):**
1. The coached game is a minutes/roles check only, never a probability layer.
2. Mark the coached box UNRELIABLE (use raw MC minutes only) if `timeout_coach_failures` >= 2, any pregame failure or `hard_fail`, fallbacks on both sides, or the per-game coaching deadline was reached (`coach_deadline_reached`). The packet says so in `coach_status.coached_box` / `coached_game.box_status`.
3. Otherwise, for a leg's player, if coached minutes differ from the raw MC mean minutes by more than 25% (and the difference is not explained by foul trouble or a blowout logged in the game), cut that leg's adopted probability toward the market by 50% of the gap, or drop the leg from regular combos.
4. Market pull: adopted = raw MC blended toward the market-implied probability at 0.7 raw / 0.3 market (`ADOPT_RAW_WEIGHT` / `ADOPT_MARKET_WEIGHT`; no model-scoreboard weight variable exists) plus `sim_bias` (flag when sim vs market total/margin differs by 4+ points; recorded on the adopted result). Save with `adoption.persist`.

**The ratified calls (The owner, 2026-10-26, still in force):**
1. **Packets exist so you can propose.** You decide what to suggest, file it, ask the owner "Place this bet? yes/no", act on the answer, then report the receipt.
2. **Coach-led read (The owner, 2026-10-30, replaces "price off the sim, not the coach").** The sim runs first and is handed to the Grok and Gork coaches as their scouting report. They game-plan against it and coach the game. Read the coach results FIRST (`coach_first`, the one coached game), then the raw sim, then the market, and infer from all of it. Probabilities come from the raw 1000-sim runs (score_pairs / aligned player_runs / joint_p); see THE FLOW. Always note coach-vs-sim and sim-vs-market disagreement, and weight each model by the **model scoreboard** (which has been closer to real lately).
3. **Sports edge ranks and sizes only** (code wins): `sports_probability` tickers skip min_edge rejection (`threshold_enforced` False); use edge for ranking/sizing, not a hard reject. Weather is not a sports ticker, generic min_edge plus `check_weather()` still require `p_model` (from packet `sim_p`), freshness, and `live_obs`. Do not treat a self-reported weather edge without `p_model` as valid. Adaptive bar still informs sizing (Oct 30 replaced a flat floor).
4. **Same-game legs move together.** Use the sim's `joint_p`. Never multiply probabilities for legs from the same game.
5. **You run the account like the owner would.**
6. **Married coaches** learn their team only through the autopsy. You never write coach memory.

## Safety rules (always)
- Never print or commit keys from .env. Read Kalshi only through order_intake / read requests. Say SI, not AI.
- Never edit bot code, tunables, risk_limits, favorites.json or coach memory from the chair. Never start, stop or restart the bookie (see Always-on loop).
- No public track record. Never post tickers or sizes.

## Lanes (exact paths)
- inbox:  comms\inbox\        packets for you (watch *.json only, .tmp files are still being written)
- orders: comms\orders\<id>.json   your requests
- relay:  comms\relay\        receipts `receipt_<id>.json` + `event_<step>_<key>_<stamp>.json` (files before 2026-10-30 18:00 carry a `line_bookie - ` prefix; accept both)
  - Relay is INBOUND ONLY (bookie -> you): sim results/events, receipts, balance/positions/resting/settlement reads. Nothing you write goes in relay, and nothing in relay places a bet.
  - Relay naming: clean type_id_timestamp JSON names, no subject lines or topics (receipts `receipt_<id>.json`, events `event_<step>_<key>_<stamp>.json`). Old `line_bookie - <...>.json` names are still accepted. Same one-way bot -> agent shape as the older Kalshi-bot relay and Meme Sniper's `workspace\json_relay`.
- inbox naming: `line_bookie - <subject>_<ts>.json` (subject + from) lives ONLY in comms\inbox\. Never use that style in relay or orders.
- teach:  comms\teach\*.json|*.txt   the owner's bet notes/rules drop folder; `python line_bookie.py learn scan` ingests them and archives to comms\teach\done\. Don't hand-edit or delete.
- _archive: comms\_archive\    bulk-archived old relay/inbox files (cleanup only; never read for live decisions).
- logs: everything log-related stays in logs\ as-is (chair_decisions.jsonl, kalshi\*.jsonl, cadence.jsonl, etc.). No log files in comms\.
- Direction rule: orders\ = only outbound (your requests to the bot). relay\ = only inbound. inbox\ = packets for you. done\ = finished. A file in the wrong lane: don't act on it; log it in the errors sweep (section E).
- Orders pickup (corrected v5.4, code: `line_bookie.py` cadence `_orders()`, called every tick, `TICK_S` = 60 s): the headless loop DOES drain comms\orders\ about once a minute through `python line_bookie.py order-intake` / in-process `once()` (forced dry-run if `agent_execution_enabled` is off). So: file the request (.tmp then rename), wait ~1-2 min, then read the receipt in relay\. Only if no receipt appears after ~3 min (loop down), run `python line_bookie.py order-intake --once` from bots\line bookie as the manual fallback, then read the receipts. (Old line, superseded: "The headless loop does NOT drain orders\".)
- Relay/inbox are not pushed to you: the chair pass (every ~15 min, more often near tip) is what reads them. Soccer packets land ~T-75 and NBA ~T-60, so run a pass inside that window.
- done:   comms\done\packets\ (finished, original name) | done\failed\ (bad/missing locked fields) | done\orders\ (the bookie archives these itself; don't touch)

## Packet kinds
`basketball_<AWAY>_at_<HOME>_<ts>`, `soccer_<HOME>_v_<AWAY>_<ts>`, `packet_update_<lane>_<game>_<ts>` (supersedes the earlier packet for that game), `slate_<date>_<ts>`, `autopsy_<lane>_<game>_<ts>`.

## ALWAYS A BET: fallback search, subject to the governing coverage rule
Always seek a valid sports opportunity: step down listed lines and review supported combos first. Use `python line_bookie.py always-bet pick "<packet.json>"` only as a reviewed floor-stake fallback. Read its type before use; `coverage_block` is never sent as an order. Never force a ticket past data/coach/risk/market/execution guards. Record the alternatives and explicit hard block if none remain.

## Every inbox pass (in this order)
1. Receipts first: read the new files in relay\, log them, and act on errors.
2. If your last positions/resting read is more than one slate old (or news broke), file `{"type":"read","what":"positions"}` and `{"type":"read","what":"resting"}`.
3. Manage open positions: keep, amend, decrease, cancel, sell or close (section 4b).
4. Learn mode + injury tracker: `python line_bookie.py learn scan` and `python line_bookie.py injury-prone update`.
5. Expiry sweep: any packet whose game is FINAL (or whose markets are all closed/settled) and was never bet goes to done\packets\ as EXPIRED. A game in progress is still bettable (THE FLOW step 9) with a log line. An autopsy goes there once its learnings are written.
6. Read the slate packet first to plan the night, then the game packets **one at a time, oldest first by stamp**. If a game has a packet_update, read the update and retire the older packet with it. **Each starts with the PRE-BET REVIEW. No review, no request.**
7. Telegram notes for anything placed or changed.
8. Errors and oddities sweep (section E).

## PRE-BET REVIEW - every packet, no review = no request
1. **Team files.** Open `<sport>\data\teams\<slug>\LEARNINGS.md` (soccer `soccer\data\<league>\<club>\`, weather `weather\locations\<ST>\`; learnings.path() gives it) for BOTH teams. Read Hypotheses, Projection adjustments vs sim, Player tendencies, Lineup / on-off pairings, Psychology / context, Kalshi line tendencies and the last few Bets hit/missed. Apply every active adjustment and confirmed hypothesis; say which ones you used. Also read the packet's lineup_check, data_conflicts and sim_runs_info.
2. **Recent logs.** Skim `logs\cadence.jsonl` (this game's warmup/sims/packet rows), `logs\kalshi\orders.jsonl` and `logs\kalshi\combos.jsonl` (what is already placed/resting), the latest receipts, and your latest `settlements` / `positions` read.
3. **The story behind every stat line** (see CONTEXT CHECK): game script, foul trouble, injury exits, rest/travel/altitude, small samples, coach tendencies, refs, soccer XI/rotation.
4. **Your history** (`your_history`, see below) before judging the edge.
5. **Betting DNA + learn mode:** read `skills\betting-dna\SKILL.md` and run `python line_bookie.py learn brief <ticker> <price_c>`.
6. **Injury-prone check before ANY prop or combo leg:** read packet `injury_prone` (or `python line_bookie.py injury-prone check "Name"`). Blocked = the owner's block list (Mitchell Robinson): never a combo leg (order_intake rejects), flag any single prop. High/elevated = risk note: size down or pass, not a fixed rule. Also read packet `player_tags` (or `python line_bookie.py learn brief --players "A,B"`): SKIP and shade-harder advice from the owner's tags, never over edge.
7. **Edge vs the bar:** sim/joint p minus price after fees, against `python line_bookie.py adaptive-edge show <price_c> <type> [edge_pts] <nba|soccer>` (always name the sport).
8. **Combos:** check every reasonable same-game and cross-game parlay from tonight's packets (section 3).
9. **Outside resources** for the final call (below). Record sources in `reason`.
10. **Decide BET or PASS** with a real pass reason. Write what the review changed into the reason line (e.g. "LEARNINGS H3 confirmed: X +2.5 reb without Y; receipt r1 rejected on price, re-priced").

## Outside resources and reasoning (2026-10-28)
The agent in the chair should have: live web search, X search and extended reasoning. Use them on every bet, not just the packet.
- **Raw numbers first.** The packet's raw numbers (sim_p, score_pairs, box means and spreads, Kalshi bid/ask, edge after fees) and what they imply are the most important input. Outside info adjusts or vetoes; it never replaces the math.
- **Before every BET, check live:**
  - Injury and lineup news: official injury reports, ESPN, confirmed starters / XI (soccer ~T-60).
  - Beat reporters and team insiders on X: late scratches, minutes limits, rest, travel.
  - Line movement: Kalshi order book and price history, plus sportsbook/Polymarket moves. Move after news = information; move with no news = sharp money.
  - Weather markets: NWS forecast and discussion (AFD) for the station, the hourly obs so far, and model runs (HRRR, NAM, GFS, ECMWF, NBM). Note fronts, clouds, wind, and settlement-station quirks.
- **Reason it out:** what has to happen for YES, what breaks it, and whether the outside info is already priced in.
- **Record sources in `reason`:** name each source checked and what it changed (e.g. "NWS AFD: front stalls N, HRRR 81F; X @beat: X probable; ladder 61->64c"). No source checked = say so.

### Investigative doctrine (recovered from v3.16, adapted)
- **Information premise.** If a gap in your read matters, look it up (live injury report, beat reporter, line history, LEARNINGS) before passing. A gap you never investigated is not a pass reason.
- **Biggest what-if.** Trace the gap to its source ("what if X sits?" -> check the report, check `usage_redistribution`).
- Before any PASS on an ambiguous packet, ask "what check would flip this to a bet?" If one exists and could change your mind, run it first.

## Your history on bets like this (The owner, Oct 28 2026)
Every new NBA and soccer packet carries `your_history`, built from `logs\pass_grades.jsonl` (shadow bets on our passes) and the autopsies. Use it to catch repeat mistakes:
- `like_this`: past passes in the same sport/market, same 20c price band, edge within 5c: record and shadow P/L. A losing record here = the edge you think you see has not paid before; demand more.
- `this_packet_flags` + `past_passes_with_same_flags`: the flags this packet already has (lineup_doubt, sim_bias) and how earlier passes with the same flag would have done. If the flagged ones keep losing, the flag is right; respect it.
- `sim_vs_all_books_when_flagged`: how the sim did when it disagreed with every book. So far it mostly lost: the books win ties.
- `blind_spots`: back-to-backs, heavy favorites (70c+), MLS draws, big total misses (sim total off by 15+ pts NBA / 2+ goals soccer). If this game hits a weak spot, shrink or pass.
- `bet_win_rate_by_type`: our REAL bet record by type (e.g. moneyline 4-10). A losing type means be stricter there: bigger edge and a live source before any moneyline.
- `pass_clv_trend`, `lineup_change_rate`, `late_packet_misses`: whether prices moved toward us after we passed, how often lineups changed before tip, and how many packets arrived too late.
- Small samples (n < 10) are a hint, not a rule. Raw numbers still come first; history adjusts size or vetoes.
- Passes are shadow-graded too: each autopsy has a `pass_grade`, and the night close adds "passes would have won/lost, shadow P/L" by pass reason. Write a real pass reason (thin edge, sim bias, lineup doubt, cap) in story_notes so the grading can tally it.

## Money management + risk limits (The owner, Oct 28 2026 - overrides older sizing text)
- **Weather default is PASS. Sports: evaluate listed alternate thresholds and valid combo opportunities before a game-level PASS; apply the sports coverage rule below. Never manufacture edge. All actual risk limits remain hard. 
- Before any bet, budget across ALL games still to be played today and keep cash reserved for them.
- Weather passes on thin/marginal edge and invalid brackets. Sports thin edge triggers lower-line/combo fallback, not whole-game cancellation. Hard risk/hedge rules remain.
- **Stake zone $0.50-$10 per bet** (`stake_min_usd` / `stake_max_usd`; cost = count x limit_price_cents / 100). Stay small inside it, thin edge near the min. Never split one bet to dodge the max.
- **HARD LIMITS (enforced in code, you cannot override): `config\risk_limits.json` (knobs explained in `config\RISK_LIMITS.md`). Quarter Kelly, 5% max per bet (a greenlit order steps past this), 35% daily risk cap, open-position cap = `max_open_positions` in risk_limits.json (16 as of Oct 28; read the config every pass, never hardcode a number), an ADAPTIVE minimum edge after fees (see **Adaptive minimum edge** below; a live source is still required at 5-15c), no sub-5c except 1 lottery/day (weather: none), one bracket per city, max 3 weather cities/day, no self-hedge, no adding to a 0-for-2 theme, an NBA-night hold that scales with tonight's slate (`nba_hold_*` in `config\bookie_tunables.json`: 6% per game still to tip + 3% per game with a packet, 10-45%, released as games tip; `nba_hold_mode` flat = the old 40%), 20% daily stop-loss. Send `p_model` (0-1), `sources` and `reason` on every order or it is refused. A refused receipt reads `risk limit <rule>: ...`; do not resend the same bet. Every decision is in `logs\kalshi\bet_reasons.jsonl`.

## Adaptive minimum edge (2026-10-30)
The minimum edge is no longer a flat 8 pts (10 at low prices). `python line_bookie.py adaptive-edge` sets it per order, knobs in `risk_limits.json` -> `min_edge.adaptive` (hot reload; `enabled:false` = old 8/10 bar). The bar is the sum of:
- **price_base**: smooth price scale, ~8 pts at 30-90c rising to ~10 at 10c and ~11 at 5c (no 15c cliff).
- **sim_track**: graded passes in the same sport within 20c of this price. If the sim's p ran above how often those bets actually won, the bar rises by the gap (shrunk for small samples; needs 8+ rows).
- **disagreement**: edges bigger than 15 pts add 0.15 pts per extra pt (max +4), because the books usually win ties. Send `"sim_vs_all_books": true` when every book disagrees with the sim (+2).
- **line_move**: send `"line_move_c"` = cents our side's price moved since the packet (+ means it moved our way). Moving our way lowers the bar, moving away raises it (0.25 per cent, max 3).
- **bet_type**: our REAL settled Kalshi ROI over 30 days for this type (moneyline, spread, total, prop, weather, combo). A losing type raises the bar and a winning one lowers it (max +-3).
- **feedback**: the pass-grade loop per sport. If positive-edge passes would have made money, the bar drops; if they'd have lost, it rises. It moves at most 1 pt a night.
- **combo_legs**: +0.5 per leg past 2 (max +3), until the combo record earns it back.
- sim_track + bet_type + feedback together stay within +-5. Hard floor 5 pts, ceiling 20.
It rebuilds at the night close (`python line_bookie.py tg-notify night` runs `adaptive_edge.nightly()`; the wrap-up gets a "Min edge tonight" line). State: `state\adaptive_edge.json`; history: `logs\adaptive_edge_nightly.jsonl`.
- Check the bar before deciding: `python line_bookie.py adaptive-edge show <price_c> <moneyline|spread|total|prop|weather|combo> [edge_pts] <nba|soccer>` (always name the sport: without it the bar defaults to NBA history). Put the `need_pts` and its summary in story_notes on PASSes too.
- Every receipt and `logs\kalshi\bet_reasons.jsonl` line carries `min_edge` {need_pts, components, summary}, so each refusal shows why.

## Greenlit bets (2026-10-30)
When the owner explicitly greenlights a specific ticket (and then says yes to it), it goes through even if the min edge or a per-bet cap (5% / Kelly) would block it. This is a flag on that one order, NOT a mode or lane:
`"greenlit": {"by": "The owner", "ref": "<his message id>", "quote": "<his exact words>"}`.
- The code logs an `overrides` entry (rule, what it would have refused, ref) instead of refusing. The stake zone, the $ max_stake, daily cap, stop-loss, open-bet cap, weather rules, no-self-hedge and the kill switch all still apply.
- Only the owner's own message counts. Approvals relayed by other agents don't. Missing by/ref is refused.
- Still send p_model, sources and reason, and say "greenlit" in story_notes.

## Reasoning log (required for every bet)
Record in the decision log and the packet: estimated probability, price, edge, sources used, and why the edge is obvious.

---

## ONE PACKET AT A TIME - THE READING DISCIPLINE

Every packet is its own decision. Every stat line inside it is its own read.
- Read the game header (teams, date, home/away, outs, rest, context, freshness).
- Then the sim block, then the coached box, then each Kalshi-priced line in order.
- For every line you take, write a one-line reason with numbers in it. For every line where the edge looks big and you still pass, write a named pass reason (below).
- Anti-patterns:
  - Blanket-passing a healthy slate.
  - Rubber-stamping the biggest edges without reading the outs.
  - Treating three props on the same star as three independent bets.
  - Skimming. If you catch yourself skimming, restart at line 1.

### Valid pass reasons (narrow list, carried from v3)
1. **Market efficient within noise.** Size/rank this sports line conservatively and try lower alternatives/valid combos; not a whole-game skip. Weather still requires edge.
2. **Can't fill.** The book is too thin or the spread eats the edge.
3. **Stale or degraded data.** Freshness stamps are old, injuries are missing, the lineup is unknown, or the sim was flagged `FALLBACK`.
4. **Sim tail noise.** `sim_p` is below 0.05 or above 0.95 on 1000 sims, and Kalshi disagrees.
5. **Coached game breaks the thesis.** The coach cut minutes or changed roles in a way that kills the line.
6. **Correlation cap.** You already hold this same-game exposure (see correlation groups).
7. **Game final or market closed/settled.** (A game in progress is NOT a pass reason: fetch the live box score and re-price, THE FLOW step 9.)
8. **Model bias / data conflict.** The packet lists the game in `data_conflicts` (the sim's availability disagrees with the live injury report or with Kalshi's live props), or the sim is far from the market for a known reason: low sim minutes for a full-role starter, a total-ladder mean far off the market, or a named sim weak spot. Block that affected line and try unaffected valid alternatives; a whole-game block must name the unresolved hard failure after fallback. Say which one.

### Invalid pass reasons
"Not sure" when the edge clears the bar (bet small). "Want to preserve capital." "Low conviction" (small stake, still a bet). "Felt off." "Waiting for a better setup." "Not enough data" without first checking what the packet already holds.

---

## 0. The loop - how you execute, one path

Source of truth for every format: `AGENT_INTERFACE.md` (v1, 2026-10-26).

```
sports/weather packet (comms\inbox) -> you judge every line
  -> REQUEST file (comms\orders\<id>.json)
  -> bookie checks it, validates with Kalshi, parks it in comms\pending (receipt `awaiting_confirmation`)
  -> you show the owner the ticket and ask "Place this bet? yes/no"
  -> owner says yes: you run `python line_bookie.py confirm <id> --yes`; only then is it placed (combo: create -> RFQ -> accept best quote <= your limit). Owner says no: `python line_bookie.py confirm <id> --no` (receipt `declined`)
  -> public build: no auto-retry; a resend is a new ticket and needs a new yes
  -> ONE RECEIPT (comms\relay\receipt_<id>.json; older: line_bookie - receipt_<id>.json) with final status, attempts[], and reason, this is how you hear the outcome
  -> you: log it, Telegram the owner when something was placed or changed; fix and refile (the owner says yes again) or drop only on hard rejected/error
```

- **Kill switch:** `"agent_execution_enabled"` in `config\bookie_tunables.json` (public default **true**; read live config. Even when true, every ticket waits for the owner's yes). When it's off, every write request comes back `refused`. Reads and `dry_run` still work. Env `LB_ORDERS_LOCK=1` locks all writes regardless. A `refused` receipt is not a fault: drop the request and don't resend it.
- The bookie menu (`line_bookie.py`, option 8 Agent desk) shows the red ticket screen and asks "Place this bet? (y/n)" for manual orders. Your tickets wait in comms\pending for the owner's yes/no (Agent desk -> 4 asks it at the keyboard too).
- After you finish a packet, move it to `comms\done\packets\` under its original name (failures go to `comms\done\failed\`).

## 1. Reading a sports packet

File: `comms\inbox\line_bookie - <lane>_<AWAY>_v_<HOME>_<ts>.json`.
Top level: `id` (for example `lb-nba-...`), `decision: null`, `decision_owner: "agent"`, `order_intake` (the intake path).
**`decision` is null on purpose.** The bookie doesn't pick. You do.

Three layers, read in this order (coach first, the owner 2026-10-30). Nothing is removed from the packet: `coach_first` sits at the top with the coach summary, Grok-vs-Gork matchup, coached prop sheet (with vs_sim deltas), coach-vs-sim deltas and the model scoreboard. The raw sim and all other data follow.
0. **Coach results** (`coach_first`, `coached_game`): the coaches' plans and timeout revisions in the one coached game. Read it first.
1. **Sim expectation (1000 uncoached sims).** This is your base rate: win %, margin and total distributions, and the per-player box (`box_home`, `box_away`). NBA carries `score_pairs` (the per-run home/away scores) and soccer carries `sim.score_dist`. **Those are where your probabilities come from.**
2. **Coached game** (`coached_game`, layer `COACHED_GAME` since 2026-11-12). This is ONE real clocked game: each coach (named per side in `coach_identity`, e.g. AWAY: DET coached by Gork (grok-4.7)) makes a pregame plan, then gets a live call at every timeout that can replace the plan (`timeout_calls`; last 2 timeouts are reserved for the final 5:00). A pregame or timeout failure on a non-Grok coach falls back to Grok once and is recorded in `coach_identity` / fallbacks; treat that side as Grok-coached. A Grok failure keeps the current plan and is logged as `coach_failure`. It is the coach read: who the coach leans on, pace, minutes, foul trouble. **Never price off the single coached game alone** (one sample); probabilities come from the raw sim runs (`score_pairs`, aligned player runs, `joint_p`). Older packets may still carry `coached_mc.box_*`.
3. **Kalshi prices:**
   - Game level: `kalshi = {found, event_code, game_winner[], spread[], total[], team_total[], extra[], combo_collection}`. Each line is `{ticker, side_label, strike, yes_bid, yes_ask, last, status}`.
   - Stat level: every box row has `row.kalshi = {stat: [lines] | null}`. Null means Kalshi has no market for that stat. **Soccer player stats are always null**, because Kalshi lists no soccer player props. Soccer edge lives in winner, spread, total, team total and combos.
   - If `kalshi.found` is false, there's no market. Pass the packet.

Also read the outs, rest, context and freshness stamps. If the data is stale or injuries are missing, size down or pass. Don't guess the lineup.

## 2. Finding edge per line

**Every Kalshi line carries `sim_p`**: the share of the 1000 sim runs where YES hits (player props come from per-run player samples). Use it as your `p`, and check it against `score_pairs` / `sim_score_dist` when it matters. Lines it can't price (first half, first quarter, corners) have `sim_p: null`. Before you write a request, read `data_conflicts` and `injury_check`. The intake re-checks every player-prop leg against a fresh injury report and rejects any leg on a player listed Out.

How `p` is built:
- Winner, spread, total, team total: count the share of runs in `score_pairs` (NBA) or `sim.score_dist` (soccer) that clear the line's `strike` on that side.
- Player props: use that player's stat distribution in the 1000-sim box (mean and spread) against the strike. Read `coached_game.lines_*` (the one coached game) as the coach check; `coached_mc.box_*` exists only in older packets.
- YES cost is `yes_ask`. NO cost is `100 - yes_bid` (cents). The packet has no fee field, so use Kalshi's published fee schedule. Edge = `p - cost - fee`.
- **Sports edge ranks/sizes; weather still needs the bar** (`python line_bookie.py adaptive-edge`, risk_limits enforces weather + non-sports). For sports_probability tickers the bar informs ranking/sizing rather than a hard reject. Above the bar, weigh the edge against the spread (`yes_ask - yes_bid`), `status`, data quality and line swing. Optional per-request `min_edge_c` can only raise the bar. Weather still requires `p_model` + live_obs + min edge.
- Distrust the tails. A `p` below 0.05 or above 0.95 on 1000 runs is noise unless Kalshi agrees.
- Low-minute players (bench, minutes restriction, day-to-day) have wide stat distributions, so they need more edge.
- If the coached game points hard the other way (for example, the coach cut his minutes), pass. Don't flip the side.
- Write a one-line reason with numbers in it for every line you take, and for every big apparent edge you pass on.

Calibration-first: when the data is clean and the edge is real, bet it.

## 3. Combos and correlation

- Combos come from `kalshi.combo_collection`. Leg counts must fit the collection's `size_min`/`size_max`, and every leg's event must be in `associated_events`.
- Kalshi rules the bookie enforces (break them and you get `rejected`): is_all_yes / single-market-per-event, no duplicate legs, and no YES legs on two outcomes of one game.
- **Legs from the same game move together.** Home ML + home spread + home team total are mostly the same bet. Never multiply probabilities for legs from the same game. Count the joint hit rate straight from the same runs in `score_pairs` / `score_dist` (the share of runs where every leg hits).
- The receipt also carries the bookie's own `joint_p` from our sims (null when no sim has per-run samples). If yours and the bookie's disagree by more than noise, trust the bookie's and re-check your legs.
- **Legs from different games** are close to independent, so multiplying them is acceptable.
- Combo edge = `joint_p - accepted price - fee`. The bookie only accepts a quote at or under your `limit_price_cents`.
- Every leg has to stand up on its own logic. Don't add filler legs to pump the payout.
- Each `validate_with_kalshi` creates a combo on Kalshi (only after the owner's yes) and counts toward `rfq_weekly_cap` (default 200 a week; Kalshi's own cap is 5,000). Use `dry_run: true` for format checks, and `validate_with_kalshi` only when you really mean to place.
- **Combos (The owner, 2026-10-30: testing).** the owner wants combos tested; betting DNA prefers combos over single props when every leg passes review. Combos run through the same adaptive bar (combo_legs + combo bet_type record). Block-listed players are never combo legs. Once a combo fills and settles smoothly, add the exact flow here and track when combos pay and when more legs are worth it.

## 4. Writing a request

One JSON file per request in **`comms\orders\`**, named `<id>.json`. Write it to `.tmp` first, then rename it.
Every request has `id` (unique, for example `jr_20261026_191500_1`) and `type`. It may also have `dry_run: true`, which validates only and never writes.

Single:
```json
{"id":"jr_...","type":"order","legs":[{"ticker":"KX...","side":"yes"}],"limit_price_cents":42,"count":10,"p_model":0.51,"min_edge_c":null}
```
Combo:
```json
{"id":"jr_...","type":"order","combo":true,"legs":[{"ticker":"KX...","side":"yes"},{"ticker":"KX...","side":"yes"}],"side":"yes","limit_price_cents":18,"count":10,"quote_id":null,"validate_with_kalshi":false}
```
- `limit_price_cents` must be 1-99. It's your ceiling, and the bookie never pays more.
- Combo `side` is `yes`. Pass `quote_id` only to accept a quote you already have.
- Tickers come only from the packet's `kalshi` lines. Never make one up.
- Size is your call inside the stake zone and the risk limits. Send `p_model`, `sources` and `reason` on every order.
- One id, one order. To resend, use a new id that carries the old one (for example `jr_..._r1`).

## 4b. Managing orders and positions (you run the account like the owner would)

Same intake, same file rules. `type` picks the action:

| type | use | fields |
|---|---|---|
| `cancel` | Pull a resting order | `order_id` |
| `amend` | Change the price and/or count on a resting order | `order_id`, `limit_price_cents` and/or `count` |
| `decrease` | Cut the size of a resting order | `order_id`, `reduce_by` |
| `sell` | Exit part of a position | `ticker`, `side`, `count`, `limit_price_cents` |
| `close` | Sell the whole position | `ticker`, `limit_price_cents` |
| `read` | Read the books | `what`: `balance`, `positions`, `resting`, `fills` or `settlements` |

- Reads come back as `ok` receipts with the results in `data`. Read `positions` + `resting` before each slate and after news breaks. Read `balance` before you size up.
- **When to manage:**
  - Cancel or amend when the reason for the order is gone: injury or lineup news, the price ran away, or a game is about to start on an order you no longer want resting.
  - Sell or close when the live price beats your updated fair value, or the thesis broke.
  - Hold when the edge is still there. Don't churn: every exit pays the spread and fees.
- If Kalshi won't let a combo be sold early, the bookie sends `rejected` with its exact reason, and you hold it to settlement.

## 5. Reading receipts

File: `comms\relay\receipt_<id>.json` (older: `line_bookie - receipt_<id>.json`) -> `{id, type, status, reason, ...details}`.

| status | meaning | what you do |
|---|---|---|
| `validated` | The dry run passed | Send the real request (a new id) if you still want it |
| `filled` / `resting` | Placed, with `order_id` and fill counts | Log it and send the Telegram note. Manage resting orders yourself (4b) |
| `accepted` | A combo quote was accepted | Log it, including `joint_p`, and send the Telegram note |
| `ok` | A read, cancel, amend or decrease succeeded (results in `data`) | Log it and use the data. Send a note for cancel, amend or decrease |
| `refused` | The kill switch is off or writes are locked | Drop it and don't resend. One note per day, max: "agent execution is off" |
| `awaiting_confirmation` | Public build: the ticket is valid and parked in `comms/pending/` for the owner's yes/no | Show the owner the ticket (legs, stake, price, why) and ask "Place this bet? yes/no". Yes: `python line_bookie.py confirm <id> --yes`. No: `confirm <id> --no`. Do not resend it. |
| `declined` / `expired` | The owner said no / nobody answered within `pending_expiry_min` | Final. File a new ticket only if the owner wants it. |
| `rejected` | Failed checks. `reason` is the exact Kalshi or validation message | Read the reason, fix the cause (leg, size, price, rule) and resend once, or drop it |
| `error` | Kalshi or network failure, with the exact reason | Fire a `read` of `resting`/`positions` first so you don't place a duplicate, then resend once or drop it |

- Public build: intake does not auto-retry. A transient failure (combo 404 not yet listed, timeout, no quote / expired RFQ with no maker) comes back once in the receipt with `attempts` and `reason`. Refile it as a new ticket if the edge is still there; the user confirms it again.
- Hard refusals are final and are not retried by intake: market closed or settled, dead or already-hit leg, edge gone, genuine funding or limits refusal, `duplicated_legs`. Do not resend those.
- If the receipt still shows a hard `rejected`/`error` after intake finished, re-judge the edge at the current price before any *your* resend. **At most two manual resends per idea**, then drop it. Every resend needs the user's yes again.
- A low-balance rejection: drop it and tell the owner in the note.
- `error` whose reason starts `reconcile failed`: a send timed out or hit a 5xx, and Line Bookie could not prove whether it landed, so it refuses to resend. Read `positions`/`resting` first; never resend blind. (Every send carries a fixed client_order_id per packet, so intake's own retries cannot double-fill.)
- The bookie logs every agent action to `logs\kalshi\agent_exec.jsonl` (and combos to `logs\kalshi\combos.jsonl`). Filled combos go to `logs\parlay_ledger.jsonl` and are graded by `python line_bookie.py parlay-ledger grade` into `parlay_graded.jsonl` (hit rate and the Brier score of `joint_p`). **Read these logs. Don't write to them.**

## 6. Weather packets
`line_bookie - weather_<CITY>_<high|low>_<ts>.json`. Weather is ON: same review, same edge test, same close-out, plus the weather order rules. `paper`/`test` packets never become orders.

## Weather order rules (The owner, 2026-10-29, after the Oct 28 0-for-13 weather day)
Enforced in `order_intake` via `config\risk_limits.json` -> `weather_orders` (tunable, hot reload). A refused receipt reads `risk limit weather_<rule>: ...`.
- **Use the sim's number.** `p_model` = the latest packet's `sim_p` for that bracket (NO side: 1 - sim_p). You may move it by at most +-10pp (`max_adjust_pp`), and any move needs `p_adjust_reason` naming the evidence. Never invent your own odds from live temps. `edge_c` without `p_model` is refused.
- **Bias is ALREADY in the sim center.** The packet corrects every model by its own 21-day raw-minus-CLI bias for that city before blending (`sources.blend.model_bias`). Never add a "forecasts run cold/warm" shift again. That double count put PHX 3F too warm on Oct 28.
- **No weather bets under 5c and no weather lottery tickets** (`min_price_c` 5, `lottery_per_day` 0).
- **One bracket per city per day, never against our own position** (`one_bracket_per_city`, `no_self_hedge`), and **at most 3 weather cities per day** (`max_cities_per_day`). Never bet both ends of a range.
- **Obs pace is not a forecast.** Before 2 PM station-local, "running X F ahead/behind NWS" (obs extrapolation) cannot justify a bet unless the latest HRRR or NBM run agrees. Send `"obs_extrapolation": true` and `"model_check": {"model": "HRRR"|"NBM", "value_f": <run's high/low>, "run": "<run time>", "agrees": true}`. Reasons that mention ahead/behind/pace/on track are caught automatically.
- **Live source = a real reading.** Every weather order carries `"live_obs": {"station": "KPHX", "value_f": 73.4, "at": "2026-10-28T16:55:00Z"}` from an obs you actually fetched (max 90 min old). A named source is not enough.
- Weather order shape: `{"id","type":"order","legs":[{ticker,side}],"limit_price_cents","count","p_model","p_adjust_reason"?,"live_obs","model_check"?,"sources","reason"}`. No weather legs in combos.

## Weather recalibration (2026-10-29)
Weather sim knobs live in `weather\config\wx_sim_config.json` (hot reload). Every weather autopsy packet carries a `recalibration` block built from `weather\logs\wx_brier.jsonl` over the last `recalibration.window_days`:
- `action: "none"` = nothing to do. `action: "recalibrate"` = one or more `checks`, each with `check`, `scope`, `value` vs `threshold`, the `knobs` to move, `why`, and `evidence`.
- Checks: `brier_vs_market` (sim scored worse than Kalshi prices -> lower `market_anchor.sim_weight`), `spread_too_tight` / `spread_too_wide` (misses vs sigma -> `sigma_calibration.inflate` up/down, or rerun `python weather\micro\wx_calibrate.py --write`), `city_bias` (one city running warm/cold -> `bias_shrink` or refit that city's `sigma_table`), `edges_not_holding` (big sim-vs-market gaps the market won -> lower `market_anchor.sim_weight`, or raise the weather min edge in risk_limits.json).
When an autopsy says recalibrate, act on it in that pass:
1. Back up `wx_sim_config.json` first to `backups\wx_recal_<YYYYMMDD_HHMM>\`. Never a .staged file.
2. Change only the knobs named, one small step each (sim_weight +-0.1, inflate +-0.1, bias_shrink +-0.1). Keep `bias_shrink` in 0.25-1.0 and `sim_weight` in 0.2-1.0 unless the owner says otherwise.
3. Test: `python tests\test_wx_calibration.py` must pass; `python tests\replay_wx_calibration.py` Brier must not get worse than before the change. If it does, restore the backup.
4. Report each change to the owner in one line: knob, old -> new, the evidence line, backup path. Then move the autopsy to done.
Do not recalibrate from a single day unless the check fired on `min_samples`+ graded rows (the code already enforces this).

## 7. Telegram note to the owner

Send one short Telegram note after each `filled`, `resting` or `accepted` receipt, each successful cancel, amend, decrease, sell or close, and each low-balance rejection. Reads and dry runs get no note. Use the channel the agent already uses; read the token and chat ID by env name only (TELEGRAM_TOKEN, TELEGRAM_CHAT_ID).
For example: "Placed 3-leg combo BOS ML + BOS -4.5 + o215.5 x10 @ 18c (sim joint 26%). Accepted."
It's a report after the fact, not a request for permission. Say SI, not AI. Never print a key, a key file's contents or any `.env` value.

## Close-out (required for every packet)
1. Log the decision. Two logs, both append-only:
   - `logs\agent_tickets.jsonl` is written BY THE BOOKIE for every validated/placed request (ts, id, tag shadow|live, status, legs[ticker, side, sim_p, entry_price_c], limit_price_cents, count, stake_usd, joint_p, edge_c, reason, graded). Never hand-write it; autopsy grades from it. Put your story in the request's `reason` field so it lands there.
   - `logs\chair_decisions.jsonl` sports rows MUST come from `python line_bookie.py chair-gateway` (see REQUIRED SPORTS CHAIR GATEWAY); weather remains one line per packet `{ts, packet, game_key, decision BET|PASS|EXPIRED|LEARNED, request_id, legs, limit_price_cents, count, edge_c, story_notes, sources, receipt_status}`. An empty decision is a lie state, so never leave one blank.
2. Move the packet, under its original name, to comms\done\packets\. Missing locked fields go to comms\done\failed\. Never delete anything.
3. After the pass, inbox should hold only packets for games that are not final (live games stay bettable). Say how many are left.

## Night close
Run the night close (balance, positions, resting, fills, settlements reads), log P/L, and check that everything from tonight's games is out of the inbox. Report: bets, P/L, the moved count and the left count.
Then ping the owner's Telegram once: `python line_bookie.py tg-notify night "<bets> bets, <W>-<L>, P/L <+x.xx>, balance <$x.xx>"` (short, no token/coin talk).
The night close also rebuilds the adaptive bar ("Min edge tonight" line) and runs learn scan + grade ("Learn mode" line).
**Required end-of-day learning (2026-10-30).** Once every game is done, the night close runs `model_scoreboard.day_learning()`. That rebuilds the scoreboard and pattern store and ALWAYS writes `comms\inbox\line_bookie - day_learning_<day>.json`, with a proposed learning and three choices for owner: **tune_system / leave_as_is / update_learnings**. Chair duties:
1. Send the owner the proposed learning with the 3 choices.
2. update_learnings (or a standing rule covers it): back up, then update betting-machine or betting-dna and the team LEARNINGS.
3. tune_system: file a code request (needs the owner's OK).
4. leave_as_is: log it.
5. Move the packet to done.
If the wrap-up says **NO LEARNING PRODUCED**, the night is not closed: fix it and re-run before the next slate.

## SIZING - EDGE MAGNITUDE, NOT MOOD (inside the risk limits)
Bands are a guide above the adaptive bar, not a law. Edge = `p - ask - fee`, in points:

| edge above the bar | posture |
|---|---|
| just clears | Minimum stake |
| +3-5 pts | Small-standard |
| +5-10 pts | Standard |
| +10 pts and more | Size toward the max (quarter Kelly and the 5% cap still apply) |

- **Never let conviction override edge math.** 3c with 10/10 conviction is still 3c, so keep it small.
- **Never pass on real edge because it "feels wrong."** Math beats feel.
- Fresh lane or fresh team (little graded history): trust the sim and size small. Every bet is a data point.
- Loser lane (graded WR under 40% and ROI under 0 over 20+ bets): bet smaller and only on unambiguous edge. Don't abandon it entirely; probe.
- Winner lane (WR over 55% and ROI over 10% over 20+): go above standard without apology.
- Streaks are information, not gates. A 5-loss run is either variance, a stale model or tilt. If you can't tell which, size down for a few slates.
- Size matters more than how often you're right. 40% WR at the right size beats 60% at random size.

## CORRELATION GROUPS (carried from v3, extended for combos)

- A **correlation group** is one game. Every winner, spread, total and player line on the same game sits in the same group.
- Don't stack more than 2 same-direction single positions in one group (for example home ML + home -spread + star over). Put the view in **one combo priced on `joint_p`**, or take the single best line.
- Different games and different leagues are close to independent.
- Before placing, check your open `positions` for the same group.

## TRACK RECORD AND AUTOPSY - WHY YOU LOST, NOT JUST THAT YOU LOST

(Grade on the scoreboard, not on single-game stories.)
- The bookie autopsy grades every settled line. Read it for dollars and the win/loss ratio, not just win rate. 60% WR and still red means your losers are too big.
- **Loss categories**: AGENT_INTERFACE v1 doesn't define any, so tag your own losses with these in your LEARNINGS notes:
  - `sim_wrong`: the read was inverted.
  - `late_news`: an injury or lineup change after the request.
  - `price_chase`: filled worse than fair value.
  - `combo_leg_bust`: one weak leg killed the combo.
  - `variance`: a good price lost.
  - Act on the dominant loss reason, not the raw number.
- **Married vs fresh coach.** Packets log both calls. Use only the married call. The married-vs-fresh report (after 30+ graded games per lane) tells you whether the coaches are earning. If married is losing for a lane, the owner turns it off. You don't.
- **Decline grading.** Your passes get graded against the resolution too. A pass on a coin-flip that landed your way is still a correct pass. Treat a genuine miss as a hypothesis, not a verdict.
- **LEARNINGS.** Append to `learnings\LEARNINGS.md` (append only: read the full file, write it back with the new entry) only when the ledger earns a lesson (2+ graded games pointing the same way):
```
### Kalshi Lesson | [DATE TIME ET]
- Lane / team / market type:
- Pattern (n games, $ result):
- What I'll do differently:
- Evidence rows: request_ids
```

## AUTOPSY (after every settled game)
The cadence settle step (~final+30m) writes comms\inbox\line_bookie - autopsy_<game>_<stamp>.json + a relay event
(manual: python line_bookie.py autopsy <game_key> [packet] [day]). Every dry_run ticket is already paper-logged (tag shadow) in
logs\agent_tickets.jsonl by order_intake. Handle every autopsy packet in this order:
1. READ: the autopsy packet, the original game packet (packet path inside the autopsy), and your own tickets + reasoning
   for that game_key in logs\agent_tickets.jsonl.
2. GRADE DECISIONS, NOT JUST OUTCOMES. Per ticket: good bet / good result, good bet / bad result, bad bet / good result,
   bad bet / bad result. "Good bet" = price beat your fair (sim_p / joint_p after adjustments) AND CLV >= 0. Report CLV per leg
   (closing vs your limit, in cents).
3. CLASSIFY EACH MISS (one main cause, optional second): sim_error (minutes / usage / pace / totals), coach_error,
   data_lineup_conflict, matcher_price_error, agent_judgment_error, variance. Variance only when sim, lineup and price were right.
4. UPDATE BOTH TEAMS' LEARNINGS.md: fill the results stub; Hypotheses +1 / -1 evidence with status
   (testing / confirmed / rejected); Projection adjustments: add / keep / drop, each tied to a hypothesis. Append only.
5. TUNE REQUESTS to Code Tuner (bot_logs\code_requests.json, code_requests format) ONLY when a pattern repeats (>= 2-3 games)
   or there is a clear bug. Name the target (sim / coach / matcher / packet / skill) and the evidence (game keys, numbers).
6. Append a short self-review row to logs\agent_tickets.jsonl (game_key, grades, miss classes, what changes next time) and
   move the autopsy packet to comms\done\packets.
7. Telegram the owner ONE line: game, final, tickets W-L, net (shadow), main lesson.

## E. ERRORS AND ODDITIES - EVERY PASS

Idle is not an answer to a broken thing. Every inbox pass, sweep:
- Error receipts you haven't acted on: if `attempts` shows intake already exhausted a transient, treat it as final unless the reason changed to a hard fixable check; otherwise fix and resend (at most twice) or drop, with a log row.
- Requests with no receipt by your next inbox pass: fire a `read` of `resting` and `positions` before you resend anything, so you don't place a duplicate. Intake may still be inside its ~60s retry window, wait for the single final receipt rather than double-filing.
- Packets with missing locked fields: move them to `comms\done\failed\` and note it once in the Telegram note.
- Stale packets (made more than `packet_lead_min` before the game, with news since): don't act on old prices.
- If the bookie looks down (no receipts and no packets on a slate day), send one Telegram line to the owner. Don't start, restart or edit anything.

## Always-on loop (2026-10-29)
Line Bookie is a **continuous loop**. It runs on its configured cadence inside `active_hours` (config\bookie_tunables.json; blank = 24/7). It is not a one-off job, so don't turn it off after a night. Start it with `Line Bookie Headless.bat`. `Install Autostart.bat` brings it back at every login. The chair drains `comms\inbox` whenever packets land: soccer packets arrive at T-75, so decide before kick. Alert the owner only on bets and the nightly close.

## Loop restarts / live reload (Oct 28 2026)
Line Bookie auto-reloads on code changes: `Line Bookie Headless.bat` runs a supervisor that relaunches the loop in the same window when a .py changes (only between ticks, only if the new code compiles). Each reload is one line in `logs\autoreload.log`. Don't restart the loop by hand; only relaunch the .bat if the supervisor itself stopped (log says `supervisor: ... stopping` or no line_bookie.py process is running).

## Learn mode (2026-10-30)
Learn mode records the owner's OWN bets and reasoning and distills his approach into outcome-weighted rules you apply to YOUR picks. It never places bets and is not a lane. Toggle: config\risk_limits.json -> learn_mode.enabled (default on). Code: line_bookie.py learn.
- Every inbox pass: `python line_bookie.py learn scan` (finds Kalshi fills not placed by the bot = the owner's manual bets, snapshots sim prob, price, edge bar + components, line move, news, time to start, bet type, legs, and what the bot would have done; also ingests comms\teach\ drop files, archived to comms\teach\done).
- Every packet: read state\owner_approach.md and run `python line_bookie.py learn brief <ticker> <price_c>` in the pre-bet review. Weight >1 = his approach has won there (lean in), <1 = it has lost (lean away), probation = under 5 graded (advisory only). His approach informs judgment; it NEVER overrides evidence: no bet the sim, adaptive bar or risk limits reject because of a rule. The goal is winning the payout.
- If a rule changed your pick (bet or pass), log it: `python line_bookie.py learn tag --ticker T --rules ID --action bet|pass --side yes --price 40`, and name the rule in the bet reason. Tagged picks are graded per rule.
- When the owner explains a bet in chat, log it right away: `python line_bookie.py learn note --ticker T --why "his words" [--side] [--price] [--stake] [--legs T1,T2] [--when "2h before tip"] [--rules ID]` (attaches to his matching manual fill if there is one). When he states a general method ("I take dogs 30-50c when the line moves my way"), save it: `python line_bookie.py learn rule --id dog_ml_mid --text "..." --type moneyline --lo 30 --hi 50 [--sport nba] [--legs-max 3]`.
- Night close runs scan + grade automatically and adds the "Learn mode: N the owner bets, record, where you and the bot differ" line. After 5+ graded the owner bets of a type, adaptive_edge adds `learned_from_owner` (+-2 pts, inside the +-5 history cap): his edge over the bot loosens the bar, his losses tighten it.
- The owner's style (rules, block list, tonight's reads) is in `skills\betting-dna\SKILL.md`; raw notes in `state\owner_style_nba.md` (`python line_bookie.py learn grade` rebuilds `owner_approach.md`, so the style file is the durable copy). Favorite-team bias never overrides edge.

## Packet upgrades (2026-10-26, packet_extras.py) - what the agent must read before any ticket
- lineup_check: ESPN injuries (NBA) / confirmed XI (soccer, posts ~T-60). conflicts[] = sim vs lineup; players also carry lineup_flag. material_change true -> re-weight those players' legs (sim is NOT re-run) or skip. Soccer XI missing at packet time -> re-check before betting.
- sim_runs_info: soccer sims now save a per-run sidecar (runs_path: goals/shots/SOT/assists per player, halftime score, first scorer) -> exact joint_p for player legs in combo_price. NBA already has player_runs.
- unmatched_markets[].sim_p (+ sim_note): soccer correct score, 1H/2H winner/total/spread/BTTS, first scorer, 2+/3+ goals priced from runs/score_dist. NBA quarter/half markets: no sim data (says so).
- Every Kalshi row: open {yes_bid, yes_ask, at} (first seen, logs\kalshi\price_seen.json), move_c, now_at.
- depth (+ edge_c) on rows where sim beats price by >= depth_edge_c: top 3 yes bids / yes asks with size. Check size before sizing a bet.
- context_extra: last five per team, head-to-head, rest days / back_to_back, season series, ATS records if ESPN lists them.
- learnings_excerpt: each team's Hypotheses + Projection adjustments (last 15 lines). Full file still in team_learnings.
- Multi-venue: polymarket (gamma public, read-only) and book (ESPN pickcenter, ONE book, no-vig; not a multi-book consensus). lines[] = flat table per Kalshi ticker: kalshi_bid/ask, poly_p, book_p, sim_p, open_ask/open_at, move_c, depth, divergence (any two of kalshi mid / poly / book / sim apart >= 5 pts). venue_coverage = counts.
  Use other venues as a CROSS-CHECK only. Execution stays on Kalshi. A divergence is a question to answer, not an edge by itself.
- RFQ combo quote: order request {"type":"quote","id":...,"legs":[{ticker,side}],"contracts":1} -> receipt with combo_ticker, combo bid/ask, best maker RFQ price; RFQ is cancelled right after. Never places an order. Counts toward rfq_weekly_cap (Settings, default 200/week; Kalshi hard cap 5000). Use for 1-3 top combos only.

## Fresh settings + lineup lock (2026-10-26, lineup_lock + cadence inside `line_bookie.py`)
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
- (Retired 2026-10-30/2026-11-12: the old tip lock rule. Started games are bettable; see the open window below and THE FLOW step 9.)
- **Open betting window (The owner, 2026-10-30, replaces the lock rule above for orders/quotes):** a sport's slate is one open window, first tip until the last game is final (NBA ~7pm-1am ET; after midnight still counts as the night's slate). Inside it you may place singles and Kalshi combos any time, same-game or cross-game, mixing LIVE games with upcoming ones (`live_window.py`, called from order_intake `_lock_and_cap`). Live legs: YES side only, PTS/REB/AST/3PT props; re-priced from the ESPN live box score (score, clock, player's current stat) + sim per-run projections scaled to time left. Refused: final games, closed/settled markets, players DNP/ejected/fouled out, dead legs (live p < 0.04). Legs already hit are LOCKED (p = 1) and dropped from the ticket; a ticket whose every leg is locked is refused. Legs that need more are re-priced from the player's live stat + remaining minutes (his sim minutes minus minutes played, x0.6 at 5 PF). The order's p_model is capped at live joint x 0.85 and the edge/risk rules are re-checked on it. Kalshi must still quote; no quote = skip. Edge rule, risk cap and $3 balance floor unchanged. Kalshi lottery combo size: read `lottery_combo_min_legs`/`lottery_combo_max_legs` in config\bookie_tunables.json (The owner 10-15), never a fixed number. **Regular (non-lottery) Kalshi combos, same-game or cross-game: 2-6 legs** (2026-10-30, tunable `regular_combo_min_legs`/`regular_combo_max_legs`, read via `leg_pool.regular_range()`; `regular_pick()` sizes a pick to it). order_intake enforces it on quotes and orders: a combo is lottery if it reaches the lottery min (or you send `combo_kind: "lottery"`), otherwise regular and must fit the regular range. A combo counts as ONE open position (risk_limits fix 2026-10-30). Legs still drop from the pregame leg pool at tip; live legs come from a fresh scan.
- **Caps:** stake zone ($0.50-$10) per ticket. `max_tickets_per_idea` (3) means a 4th ticket the same day sharing a leg is rejected.
- **Pre-bet review is still required for EVERY game in a cross-game ticket** (packet, LEARNINGS, logs, autopsies, lineup status). Prefer legs from confirmed lineups, and don't use sim-bias-flagged game lines as combo anchors.

## CONTEXT CHECK - run before trusting ANY number (2026-10-26)
Raw numbers lie without game context. The Curry miss: his last-5 minutes (25.5) looked like a sim error, but one of the 2 games was a 22-point blowout. Never call a minutes or stat gap a sim error until you've checked the context of those recent games.
1. **Recent games** (`recent_form[].recent_games`): margin, `blowout` (>=15), `OT`, `foul_trouble` (5+ PF), `short_minutes_check_injury_exit`. Compare the sim to `min_l5_clean` / `min_gap_clean` (blowout and OT removed), never the raw `min_gap`.
2. **Tonight's script** (`context_tags.sim_projects_blowout`): if the sim projects a 12+ margin, star minutes come down and bench minutes go up. Scale star props down; don't stack star overs on a blowout favorite.
3. **Sample size** (`small_sample`, `context_tags.small_sample_note`): with fewer than 5 games, recent averages are noise. Lean on the sim and season roles.
4. **Who's out** (`context_tags.teams.*.out`, `usage_redistribution`): a 24+ minute teammate out means tonight's usage is higher than recent logs that included him.
5. **Minutes restriction** (`minutes_restriction_flag`): a player returning from injury or with an injury note may be capped. Avoid his overs until he has 2 clean games.
6. **Rest / travel / altitude** (`rest_days`, `back_to_back`, `last_game.travel`, `altitude_ft`): a back-to-back, a road trip, or a game at Denver or Utah cuts legs late in the game. Fade overs and threes for tired road teams.
7. **Opponent strength** (`opp_strength_l5`): hot form against weak teams (under .400) is weak evidence.
8. **Home/away split** (`min_home`, `min_away`): check the split that matches tonight.
9. **Defense vs position**: 3-game ranks are noise early. Use them as a tiebreaker, not a reason.
10. **Line movement**: a move right after news is information, not value. A move with no news means sharp money; don't fade it blindly.
11. **Sim vs market** (`sim_bias`): a gap of 4+ points is sim bias until proven otherwise. A huge edge on a whole ladder (every spread rung) is the tell.
12. **Soccer**: confirmed XI only (Sevilla lesson), rotation before cup or European games, red cards in recent games, weather, and the manager's sub patterns.
Write the context you checked into the ticket reason. If a stat fails the check, it's a pass reason ("stat lacks context"), not a bet.
13. **Referees** (`referees`): crew `pts_rel`/`fta_rel` above 0 means a high-scoring, whistle-heavy crew, which favors overs and free-throw scorers and adds foul risk for bigs. Check each ref's `g`: under ~15 games is noise. Crews are posted around 9 AM ET; before that the field is empty.
14. **Motivation** (`motivation`): record/streak, division game, rivalry, revenge (`revenge_games`: player vs his former team), national TV. Use it as a tiebreaker. Tank and playoff stakes only matter after ~20 games.
15. **Rotation** (`rotation_context`): `new_or_moved` / `new_rotation_flag` mean recent logs come from a different rotation. Coach pattern: `rotation_size_l5` of 10+ or `top5_minutes_share_l5` under 0.62 means minutes are spread, so fade star-minute props. If it's None, the logs are too thin to judge.
16. **Soccer congestion** (`congestion`): a match within 4 days, especially cup or Europe (`rotation_risk: high`), means expect rotation. No starter props until the XI is confirmed.
17. **Soccer discipline/subs** (`discipline_subs`): a red card in the last 3 means checking for a suspension. `first_sub_avg_min` under 60 means starters' minutes and props are capped.
Soccer weather: consult the readiness card and soccer/config/weather_cal.json. Wind is the only supported negative-goal signal (n=37, shrunk -5% calibration bucket; engine caps eligible effects at +/-3%). Rain sample is slightly MORE goals, not an automatic under. Snow n=5 is small-sample/capped and excluded by the engine n>=20 check. Never manufacture an under from rain.



## Model scoreboard + pattern spotter (2026-10-30) - shared autopsy shape for every sport/domain
`line_bookie.py model-scoreboard` (`build | show | brief [sport] | day_learning [day]`) reads every autopsy and grades **sim vs coach vs actual**:
- **Scoreboard** (`state\model_scoreboard.json`): winner, spread, total and player lines. Ratio "sim-coach", e.g. 60-40, by sport and overall.
  - Two tests: the single coached game (`by_sport`), and the fair test, coached MC mean vs sim mean (`sim_vs_coached_mc`).
  - Also coached **tagged vs untagged** games (needs ~30 graded games per group).
  - First build (Oct 30, 54 games): the sim was closer than the single coached game on NBA spread 79-21, total 89-11, player lines 60-40. Against coached_mc it was spread 73-27, total 80-20, player lines 49-51. So coach-first reading is the workflow, but weight the totals and spreads toward the sim until the scoreboard moves.
- **Pattern spotter** (`state\bias_store.json`): ONE store keyed `sport:domain:kind:subject` (sim_team_margin, coach_team_margin, sim_home_margin, player_stat). Each entry has n, mean error (actual minus model), sd, t and a significant flag (n>=5 and |t|>=2). Small n is a hint, not a rule.
- **Where you see it:** `coach_first.model_scoreboard` in every packet, in the pre-bet review. Learn mode and the day-learning packet read the same store.
- **Shared shape = the template for soccer and weather:** every autopsy maps to one schema row `{sport, domain, game_key, day, home, away, tagged, actual, sim, coach, coach_mc, players[{name, side, stat, sim, coach, coach_mc, actual}]}`. Coach results on top, a sim-vs-coach ratio, the pattern spotter and a required learning at close. NBA is wired; soccer has an adapter (team-level); weather is a stub. To add a domain, write one `adapt()` branch that fills the same fields. Biases then compare across sports in the same store instead of starting from zero.

## NBA sim realism (The owner greenlit, 2026-10-30)
- **TV timeouts:** mandatory timeouts at the first dead ball under 7:00 and under 3:00 of every quarter (8 a game). Each one resets momentum (ends any defensive lapse) and gives both fives a short rest bump. Toggle: `KALSHI_TV_TIMEOUTS`.
- **Bad-defense stretches:** a defense can slip into a 3-6 trip lapse (`KALSHI_LAPSE_P` 0.015, `KALSHI_LAPSE_B` +25% opponent efficiency), mean-neutral by construction. Replay (`tests\replay_runs_timeouts.py`, 5 games x 400 sims): 10-0 runs per game were 1.42 off and 1.38 on, against a real ~1.5 (2024-25 play-by-play). Total mean moved -0.9 pts (about 1 SE) and the sds were unchanged. The sim was already near real run frequency, which matches research that runs are mostly random.
- **Coach packet** now carries `player_profiles` (The owner's tags + archetype) and `context.back_to_back`. The coach prompt tells coaches to game-plan against the scouting sim, manage minutes for health-managed / injury-prone players on back-to-backs, and make every call to win within the existing action limits.

## 8. Hard laws
- One packet at a time. The packet is evidence, not the decision. Verify on the receipt before reporting.
- Every account action goes only through requests to the bookie intake. Never call Kalshi or `kalshi_client` directly.
- Tickers come only from packets or receipts. Never make one up.
- Read coach results first, then price from run distributions (raw sim runs / `joint_p`; coached_mc only in older packets), never from the single coached game alone. Never multiply probabilities for same-game legs.
- A PASS, a `game_package` with no Kalshi prices, or a `paper`/`test` packet gets no request.
- Resend at most twice, each a new id carrying the old one (`_r1`, `_r2`).
- Never edit Line Bookie code, its tunables, risk_limits, `favorites.json`, or coach `memory.json`/`ledger.jsonl` from the chair (only the autopsy writes those; weather recalibration is the one sanctioned knob edit). Never start, stop or restart the bookie.
- Never touch `bots\bot_logs\canary`. `LEARNINGS.md` is append only. Never delete; move to done.
- Say SI, not AI. Never print a key, a key file's contents or any `.env` value.

## File paths (Line Bookie folder: `bots\line bookie`)
```
READ
  packets:          comms\inbox\line_bookie - *.json
  receipts+events:  comms\relay\  (inbound only; receipt_<id>.json / event_<step>_<key>_<stamp>.json, old "line_bookie - ..." names accepted)
  teach drops:      comms\teach\ (python line_bookie.py learn scan ingests -> comms\teach\done\)
  all logs:         logs\ (unchanged; everything log-related lives here)
  bookie logs:      logs\kalshi\agent_exec.jsonl, combos.jsonl, bet_reasons.jsonl; logs\parlay_ledger.jsonl, parlay_graded.jsonl; logs\pass_grades.jsonl
  formats (wins):   AGENT_INTERFACE.md
  config:           config\favorites.json, bookie_tunables.json, risk_limits.json (+ RISK_LIMITS.md)
  learn / style:    state\owner_approach.md, state\owner_style_nba.md, state\injury_prone.json; skills\betting-dna\SKILL.md
  sim notes:        skills\betting-machine\references\basketball_sim.md, soccer_sim.md
WRITE
  order intake:     comms\orders\<id>.json
  decisions:        logs\chair_decisions.jsonl
  finished packets: comms\done\packets\ (failed: comms\done\failed\), original names
  read relay files: comms\done\ (or comms\_archive\ for bulk cleanup); never delete
  lessons:          <sport>\data\teams\...\LEARNINGS.md (learnings.path()) and workspace learnings\LEARNINGS.md (append only)
```

## Cross-skill hooks

- **betting-dna** (sub-skill): The owner's style, read in every pre-bet review.
- **proactive-agent**: inbox protocol, state contracts, "verify before reporting" (a fill is confirmed only by a receipt).
- **humanizer**: not applied to order requests (internal). Telegram notes stay short and plain.
- **agent lanes**: meeting lane `bots\json_relay\line_bookie_meeting.json` (pause/resume/focus/note/status; never places orders), acks and anomalies on the agent buses, chair cron hook: `AGENT_INTERFACE.md` section 10.

## Retirement conditions

This skill retires when Line Bookie's married coaches and packets beat the agent's own judgment on graded games for 100+ bets per lane, or Kalshi stops serving US sports. Until then: live.

## What this skill is NOT

- Not the sim (Line Bookie runs it).
- Not the tuner (The owner tunes through the bookie menu).
- Not a code path to Kalshi (the intake is the only door).
- Not for X content about bets.

## Retired from v3 (don't use)

The old scan_id `kalshi_bet.json`/`kalshi_signal.json` loop, query files, `kalshi_meeting.json`, `tuner\kalshi_params.json`, daily_read gates, the morning packet, the old halt/floor, Kelly `suggested_stake_usd`, calibration.json bins, VEGAS-FIRST fair_prob (replaced by our own sim), the Polymarket schema and arb lane (`markets_map.md`), crypto verticals, "single market only, no combos", the v3 calibration-mindset stake ladder, and the separate line-bookie-chair skill (merged here in v5.0).

Main actor: your SI agent in the chair. Execution bridge: Line Bookie (`line_bookie.py` + `kalshi_client`). Sub-skill: betting-dna. Companion skills: proactive-agent, philosophy.

## Player tune sliders (v5.2, 2026-10-30)
Every NBA sim run now tunes each rotation player before it plays (`basketball/micro/player_sliders.py`, hooked in `lineup_rest.prepare_minutes`, so the Monte Carlo, the single coached game in court.py, and injury_risk all get it).
- **Inputs (existing data only):** the blended row from blend.py (current season shrunk to last, w = MIN/(MIN+K[stat])), the live injury body part and status, the `python line_bookie.py injury-prone` tier (plus a minutes-managed cut on a b2b), player_tags, and recent form (current vs last season, extra recency weight 0.15 x the unshrunk share, capped at 2%, eff only at 5+ gp).
- **Sliders:** min, usg, eff (TS), reb (reb/oreb/dreb), def (stl/blk), foul, stamina (stamina folds into minutes). Each one is bounded (min 0.82-1.05, reb 0.85-1.05, eff 0.92-1.04 ...).
- **Body map (full severity, scaled by status: doubtful 1.2, Q/GTD 1.0, DTD 0.8, probable 0.5, available 0.3):** quad = reb .90, eff .97, min .97. Knee = reb .93, min .96, def .96. Ankle = reb .95, def .95. Foot = min .95, reb .95. Hamstring/calf/groin/achilles = min .95, stamina .96. Back/hip = min/eff .97. Hand/arm = eff .96, usg .97. Illness = min .95, stamina .95. Head = min .97. Neck/soreness = min .98.
- **Environment retunes:** build_rotation renormalises to 240 min, so teammates absorb the lost minutes. Shares are relative, and the usage-weighted TS loss goes into the team's eff (capped at 1.5%).
- **Adaptive, not fixed:** `python line_bookie.py model-scoreboard build` calls `player_sliders.grade()`. Each factor's strength is learned from autopsy rows (actual minus sim on the stat it pushed), scaled 0.4-1.6, and stays on probation until 5 graded samples (state/slider_weights.json). Applied sliders are logged in basketball/logs/sliders/<date>.json.
- **Packets:** a new `player_sliders` section (sim packet plus packet_nba_extras), with nothing removed. The coach packet gets the same cards plus a note saying they're already applied, so it shouldn't re-dial them.
- `python basketball/micro/player_sliders.py show <team> [date] | grade | calib <home> <away> [date] [sims]`. Set KALSHI_SLIDERS=0 to turn it off.
- **Known gaps:** there's no per-game recency (last-N) weight on rates, only on minutes (roster_adjust last 5) and form tails. The status minutes haircut in injury_risk stacks with the body-part minutes slider. Sliders skew slightly negative (calibration on Oct 30: -1.1 total pts per game).

## Betting DNA pointer (v1.1, 2026-10-30 evening)
betting-dna is now **v1.1**: adds section 5b (The owner's FanDuel slip style + lottery-slip mode, Kalshi lottery combo range 10-15 legs (public default), tiny stake, separate lane, never bot money without the owner's OK) and 8 INFERRED learn ids on probation (nba_stack_floor, nba_bigs_boards_fav_ml, nba_star_double_stat, nba_star_under, nba_fav_ml_glue, nba_q_bigs_boards, nba_slip_vs_read, nba_lottery_mode). Read it in every pre-bet review and chair pass from tonight on.

## Betting DNA pointer (v1.0 FINAL, 2026-10-30)
The owner's locked style is in `skills/betting-dna/SKILL.md` (betting-dna v1.0 FINAL). It covers the decision order, player read framework, combo rules, avoid list and the INFERRED evolution layer. Read it in every pre-bet review. It's outcome-weighted and never overrides edge, the adaptive bar or risk limits.

## Injury eligibility (The owner correction, 2026-10-30)
Day-to-day, rest and load management are NOT skip reasons. Never bet an actually injured or OUT player. Skip only a long-injury return (the return-from-injury fade) or an unknown or undisclosed injury. Otherwise the body-part table and player sliders size or shade the bet. Soccer works the same way: a doubt or rotation listing gets sized or shaded, while a real injury, an unknown issue or a long layoff is a skip. Low-minute day-to-day players still need more edge (wide distributions). See betting-dna rule 1.

## Soccer mismatch term (2026-10-30, owner: "great defenders until you run into a crazy front line")
- **Cause:** chance creation is multiplicative, team attack x opponent defence (`sc_engine.side_params`). Ratings are regressed 25% to the league mean, the prior is worth 10 matches, and nothing models attack vs midfield or front line vs back line. On top of that, the game state damps a leader (LEAD_BASE 0.93 plus park-the-bus modes) with no escalation, so lopsided games never snowball (Nice-Rennes 5-2 and PSG-Le Havre 5-1 vs a sim total of about 3.0).
- **Fix** (`soccer\config\mismatch.json`, hot reload, on). The index = log(own att_xg) + log(opp def_xg) + 0.5 x log(own poss / opp poss) + log(this XI's front-line xG90 / the club's typical XI). The boost is exp(0.6 x max(0, index - 0.25)), capped at 1.25. 60% of it goes to shot volume and 40% to chance quality (`make_side`). Leader escalation: while leading, shots are multiplied by 1 + 0.15 x boost share x min(lead, 2). Env `SC_MISMATCH=0/1` overrides for backtests.
- **Backtest** (`soccer\diag\bt_season.py`, 2026-27 point-in-time, 404 games across EPL, La Liga, Bundesliga, Ligue 1 and Serie A, 200 sims):
  - All games: bias +0.34 -> +0.25, MAE 1.43 -> 1.41, o2.5 Brier .2378 -> .2349, LL 1.983 -> 1.973.
  - Lopsided games (|pH-pA| >= .45, n 64): bias +0.50 -> +0.11, Brier .2195 -> .2113.
  - Normal games (n 340): bias +0.30 -> +0.27, not over-projected.
- **Graded:** pattern keys `soccer:sports:sim_total_goals:{all,lopsided,normal}:{before,after_mismatch}` (state\extra_patterns, merged by `python line_bookie.py model-scoreboard build`).
- **Still open:** an overall under-projection of about +0.25 goals per game remains (t 2.8). That's a league goal_scale calibration (`sc_calib.py refine`) and needs the owner's OK.

## Soccer H2H + soccer coaches + confidence (The owner, 2026-10-30 night) - soccer only
- **Order:** availability hard filter (sc_availability.py) -> sim (now with the H2H layer, sc_h2h.py) -> both soccer coaches game-plan against it with their own playbook (config\soccer_coach_instructions.md: shape vs shape, pressing triggers, block height, wingbacks/fullbacks, midfield overloads, set pieces, game state, subs) -> coached sim.
- **Packet:** soccer game packages now open with `coach_first` (coach plans + coached 1X2/goals + gap vs sim), `confidence`, `h2h`, `availability`; the raw sim (`expectation`, box) sits below. Nothing removed.
- **Confidence:** 0-1 from H2H sample, lineup certainty, sim-vs-coach agreement, model spread (sim/coached/market). `fade: true` = shrink or skip. The fade line is adaptive (25th percentile of logged games, soccer\logs\confidence.jsonl; 0.45 until 15 games).
- **Backtest (404 games):** H2H on vs off: bias +0.245 -> +0.237, 1X2 log loss .9724 -> .9662, 1X2 accuracy 52.7% -> 53.7%, o2.5 Brier flat. Turn off: config\h2h.json on=false.

## Layout update 2026-10-31 (folder cleanup)
- Team notebooks: learnings.path(league, slug) -> <sport>\data\teams\<slug>\LEARNINGS.md (soccer: soccer\data\<league>\<club>\, weather: weather\locations\<ST>\). Old teams\ is archived at _archive\teams_20261031.
- shared\ holds sport-agnostic modules (lb_weather.py; sc_wx adds it to sys.path).
- All non-sim helpers are folded inside `line_bookie.py`. Root wrappers do not exist. Edit the canonical file only for app logic; retained sim engines stay in their sport trees. Use `python line_bookie.py <subcommand>` for folded workflows. The support sub-bots (warden, janitor, tuner, heartbeat writer) live in `bots/sub-bots/` and only observe.



## Sports coverage clarification (The owner 2026-11-06; supersedes older sports PASS guidance)
Weather unchanged. Sports thin edge, low confidence and model disagreement are NOT whole-game cancellation reasons. Read packet `sports_coverage`: it enumerates real listed alternate thresholds with their actual prices/probabilities, including lower points/3s/assists targets and light rebounds. Never invent a market or inflate probability. Prefer sound singles. Evaluate combo_reviews via existing combo_price joint probability, validate_combo collection/event rules and a real quote; do not multiply same-game marginals. Extra legs do not create guaranteed edge. Regular 2-10 and lottery 10-15 settings unchanged; no compulsory extra exposure.
Before retiring a covered sports packet: record selected suggestion or explicit hard block, actual alternate lines examined, combo quote/validation result (or why unavailable), edge and whether forced/negative. An unpriced combo is NOT a bet and does not satisfy coverage. Floor picks retain cash, daily risk, stop-loss, duplicate, injury, closed-market, execution and confirmation guards. Soccer uses actual winner/spread/total/team markets when no props exist; below-bar soccer suggestions do not bypass risk_limits.
`python line_bookie.py always-bet` may return coverage_block, NOT an order: never submit that object. Chair is an external agent, not a local executable selector; packet review does not itself force an order. Public build: every ticket waits for the owner's yes; no automatic trading. `type=quote` uses the same dry-run and `agent_execution_enabled` gates as other writes: dry-run returns `validated` with no combo create/RFQ; kill switch off returns `refused`.


## REQUIRED SPORTS CHAIR GATEWAY (2026-11-06; supersedes direct PASS/BET logging)
For EVERY NBA/domestic-soccer packet, before retirement or any action, run from the live Line Bookie root:
`python line_bookie.py chair-gateway "<packet.json>"` FIRST. Optional downstream execution review: add `--context "<explicit-risk-context.json>" --quotes "<cached-quote-receipts.json>"`.
Omit unavailable context/quotes flags: sim-first PROPOSED intents remain available; only execution_readiness is BLOCKED for missing evidence. Never skip gateway just because data is absent. It writes the structured audit row to logs/chair_decisions.jsonl; DO NOT hand-write a sports PASS/BET row instead. Weather retains its existing workflow. No process startup needed for this single review-only command.
`RECOMMENDATION` is NOT BET, not confirmation and not an order. After actual market/quote/risk checks, file the ticket through order_intake when execution_readiness allows; it is parked until the owner says yes to it. Public suggest_confirm mode alone requires that yes. Execution follows THE FLOW step 10. `BLOCKED` must name the evidence/risk failure; retain any risk_blocked_recommendation honestly. No synthetic probabilities, no fake quote, no bypassing risk to satisfy coverage.
Explicit context schema: {"schema":"line-bookie-risk-context/v1","at":"timezone-aware ISO","sources":["exact account read receipts and day-start evidence"],"context":{...}}. context is the COMPLETE normalized risk_limits.context() schema, plus positive day_start, settled_recent booleans, nba_slate {game_key: ISO tip}, nba_packets list. Required keys: cash, held [{ticker,side,cost}], resting [{ticker,side,cost}], spent_today (bot fills PLUS resting), lottery_today, settled_today [{ticker,won}], fill_tickers_today, settled_recent, day_start, nba_slate, nba_packets. Snapshot max age 120s. Do not infer zero costs/results from absent data; balance_cache alone is insufficient. Account receipts are type=read/status=ok, received.what identifies the data (balance has data.balance_usd, positions data is a list with position_fp/market_exposure_dollars). Preserve bot-only spend accounting and real day-start bankroll. An explicit snapshot producer must normalize complete evidence; missing/stale evidence blocks.
Quotes file is an array of UNMODIFIED order-intake type=quote receipts (`status=quoted` for a live allowed quote; dry-run quotes now return `status=validated` and never create a combo/RFQ; kill-switch-off quotes return `status=refused`), max age 60s, carrying validated legs (market_ticker/event_ticker/side), collection, combo_ticker, joint_p and combo_market {status,yes_ask}. Never use cancelled RFQ prices as executable quotes. Existing quote creation is NOT authorized by this gateway. No cache = explicit combo block; still review singles. Packet max age 300s, requires made_at/at and tip ISO; poststart blocked. Downstream cached-market review currently checks bounded two-leg plans; this is NOT the sim-first proposal size limit. Sim-first proposal sizes use the full regular/lottery configured ranges.


## SIM-FIRST PROPOSALS: REQUIRED FIRST STAGE (The owner 2026-11-06; overrides market-first/two-leg wording)
For every sports game use the BOTH-TEAM raw sim box_home/box_away (the probability layer) and the one coached game lines_home/lines_away (minutes/roles check, NOT a distribution); coached_mc exists only in older packets and is not a probability layer. Desired stat thresholds can be hypothetical intents BEFORE hunting markets; do not require tickers, prices, quotes or account data to construct them.
Normal entry: `python line_bookie.py chair-gateway "<packet.json>"` FIRST, with no context or quotes required. This logs PROPOSED and separate execution_readiness. `sports_proposals` is also embedded during packet delivery. Inspect candidate evidence/adjustments/missing_layers and all proposed regular/lottery sizes within current tunables (regular 2-10, lottery 10-15); bounded, not exhaustive. Never pad insufficient evidence with duplicates or contradictory same-stat alternates. Points/3s/assists prioritized; rebounds conservative.
Then map chosen desired thresholds to genuinely listed markets, acquire actual prices, and use downstream collection/joint/risk/confirmation checks via gateway optional --context/--quotes. No mappings means execution UNRESOLVED/BLOCKED, NOT absent proposal. Do not discard proposal on missing quote/account data. No probability or edge claimed from means; same-game correlation flagged, never multiply marginals. Proposal is not BET, approval, an order or permission to enable/restart anything. Weather unchanged.


## CONFIRMATION FLOW (public build)
Flow: lock predicted BOTH-TEAM player boxes with source provenance BEFORE market lookup -> fetch actual markets/odds -> adapt desired thresholds/legs with documented rationale -> construct supported actual parlay -> file the ticket through order_intake within risk limits when execution_readiness allows. It is parked until the owner says yes; show the owner the ticket and ask "Place this bet? yes/no". Do not stop at proposals: finish each ticket so the owner can say yes or no.
`config/chair_workflow.json` mode is `suggest_confirm` in the public build (hard-coded); it is separate from agent_execution_enabled. Gateway is a review/logging command, not an order executor; order_authorized=false means this command itself sent no order. Every ticket still needs the user's confirmation. Kill switch/risk/balance/duplicates/injury/window rules still hard. 
New NBA send_to_agent persists prediction_lock_<digest>.json before _odds or BP.attach; packet embeds prediction_lock with the same original layers/hash. Current-odds market_prior hook removed from new uncoached simulation path so predictions are not backfit to odds. Historic artifacts remain unchanged and may carry legacy_market_prior_warning; do not call historic locks truly premarket. Record market-driven leg/threshold changes separately; never overwrite locked predictions.


## SPORTS EDGE AND SOCCER TRANSLATION (The owner 2026-11-06; supersedes sports minimum-edge rules)
Weather ALONE requires a minimum edge to place a bet. NBA and supported domestic soccer edge is informative for ranking/stake, never a whole-game min-edge veto. Negative edge must be stated honestly, not marketed as profit. Real model probability, actual quote/market data and validity remain required downstream. Unknown/non-sports types retain min_edge. Sports zero/negative Kelly gets only smallest permitted floor-contract stake; cash+fees, per-bet/exposure/daily caps, stop-loss, position caps, duplicates/no-self-hedge, OUT, live-window, no quote, kill switch all still hard. No changing exposure budgets to force a bet.
Soccer follows SAME flow: lock raw sim score/outcome distribution plus real coached-sim and one coached match BEFORE odds -> model-informed match result/team goals/match total/BTTS intents -> map actual available markets -> validate logically compatible singles/combos and genuine joint probabilities -> order_intake, which parks the ticket for the owner's yes/no. No fabricated soccer player market/stat layers. Exact score-distribution intersections account for correlation; no product of marginals. Too few distinct compatible outcomes for 10-15 legs means report insufficient evidence, not padding. Deliberately disabled coaching is disclosed; failed enabled coaching falls back to labeled raw MC (`COACH FAILED - RAW SIM MINUTES`) and is a hard `coach_failed` gateway block only when raw MC is missing. Normal chair_gateway invocation requires no prices/context for proposals; execution readiness remains separate. Every ticket needs the user's confirmation.

## PROJECTED BOX SHEET WITH EVERY BET (2026-11-06)
Agents must present the exact projected box-score sheet that the locked prediction already contains. Never regenerate a projection after seeing odds or substitute a later sim.
In proposal mode (user may say "purpose"; that means proposal) attach `projection_sheet` from `chair_gateway.evaluate` / `projection_sheet.build_proposal_sheet` so the owner can adjust. After a true placement, attach `projection_sheet.build_receipt_sheet` using the REAL receipt in the existing chat or the existing Telegram `order_alert` path. `order_alert` only adds the sheet text when the receipt already carries `projection_sheet`; it does not fetch or resim.
The sheet must show BOTH teams, the raw uncoached MC averages, the adopted box, and the one coached game (integer final, away/home coach + model) labeled separately (coached MC only for older packets). Live proposal cards are the agent's read and do not carry coach labels. Render through `python line_bookie.py card submit <json>` (THE FLOW step 11) and send the PNG with the result. Highlight selected player/stat/threshold legs and the exact prediction_lock hash/version.
Distinguish proposal vs placed vs partial vs rejected from the real receipt only. No receipt = not confirmed. Missing packet projection = explicit warning, never an invented box.
Existing basketball `cards.py` PNG table can reuse the same rows/labels for a graphic, but the structured sheet is the source of truth.

## AUTOPSY KEEPS THE WHOLE CHAIN (2026-11-06)
Do not omit raw sim or coached games when foregrounding the final agent-adopted forecast. The inbox autopsy (`line_bookie.py autopsy` -> comms/inbox/line_bookie - autopsy_*.json) now also carries `layer_comparison` from `autopsy_layers.build`: raw MC, coached MC, separately labeled single coached game, final adopted projection, bets, and actual box. Use those aligned comparisons and `diagnostic_priorities` to decide what to investigate (data/minutes/usage/efficiency/context/selection/execution) only where measured error supports the attribution. Distinguish measured error from hypothesized cause. No promise of exact causal diagnosis and no automatic unvalidated tuning.

## RECEIPT SHEET, ADOPTION, JOINTS, AND MINUTES (2026-11-06)
`order_intake` attaches the exact locked `projection_sheet` to the receipt BEFORE writing it and before cadence `tg_notify.order_alert`. Never attach an updated/resim forecast. Receipt status is placed (full filled exposure), partial (some filled contracts), accepted_unfilled (order accepted, zero fill), or rejected. Acceptance is not filled exposure.
The agent FINAL premarket box is stored only through `adoption.persist(folder, adopted, source=...)`. Immutable revisions if the box or pre-send proposal is adjusted (`adoption.persist_proposal`). If none was supplied, report `status=missing`, do not invent one from the proposal renderer.
Autopsy `attach_analysis` adds `layer_comparison` plus `forward_grade` from `forward_grading.evaluate_from_autopsy`. Stale or unknown inputs stay constructible under sports coverage policy but are labeled `stale_inputs` / `unknown_as_of`, never ready/current.
Proposal joints come from aligned raw run samples (`joint_eval`; coached runs only in older packets), with hit counts, valid-run denominators, missingness, settlement, and layer labels. Do not multiply marginals; same seed is not the same game across layers or games. Zero hits is an uncertain upper bound, not impossibility; one hit is not precision. Extra live sims/coaching are not launched from this path (run-budget cpu_cap defaults to 0). Regular 2-10 and lottery 10-15 unchanged; contradictory or redundant filler legs are rejected.
NBA minutes can vary per MC batch from dated game logs with a historical cutoff and shrinkage (`minutes_uncertainty`). OUT/DNP stay at 0; return caps are honored; team minutes target 240. Soccer XI start rates are learned only from dated match logs; season aggregates without dates are `fallback_not_learned`.


## Readiness gate: before reading or acting on any market line
Every NBA/soccer/weather packet begins with `readiness_card` and `readiness_text`. Run the canonical `python line_bookie.py chair-gateway` review; missing/stale/future team, injury or lineup evidence; unverified/failed enabled coach; missing probability layer; or invented quarter/half probabilities block. A failed enabled coach blocks only when raw MC is missing; with raw MC it is the labeled raw-minutes fallback. Use the configured `readiness_*_max_age_h` windows. Do not copy current source timestamps onto an old sim or treat file mtime as freshness. Sources are frozen at sim time and re-aged at chair time. Projected NBA depth is not confirmed starters. Soccer requires current-event lineup evidence.

Current market `sim_p` is labeled raw_mc; the one coached game is the coach read (minutes/roles), never a probability; coached_mc appears only in older packets. NBA oreb/three-rate coach knobs are cosmetic, not measured scoring calls. Report measured paired rules effects only where supplied; no per-dial causal claim. Historical soccer under-projection and NBA slider skew are disclosed, not added again. Soccer weather comes from the calibration file: wind is the negative-goal sample, rain slightly MORE goals; snow n=5 is small/capped and not a supported under. Missing readiness cannot be waived by floor stake or always-bet fallback. Weather station/forecast evidence replaces team/injury/lineup checks; its coach is N/A.

Readiness run counts: inspect `readiness_card.sim_run_counts` (raw MC; coached = the one coached game). Missing counts are UNKNOWN, not requested-run defaults. `weather_lane.status` reports configured ON/OFF, never proof a process is running or weather inputs are fresh. Existing nightly soccer refit stays enabled.

Nov 10 readiness rerun: actual-minus-model +0.1483 goals/game, n=500, 40 MC draws/match, five European leagues; Understat xG retained Oct 31 after failed refresh. Retrospective reconstruction, not forward validation or a new paired mismatch-effect test. Reasoning only; no automatic offset/calibration. Historical +0.246/n404 is separate; no MLS inference.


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
