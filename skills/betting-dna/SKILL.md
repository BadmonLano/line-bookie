---
name: betting-dna
description: An EXAMPLE betting DNA (the author's own style; copy it and edit it to yours) for Line Bookie (v1.1; v1.0 locked 2026-10-30, v1.1 adds his FanDuel slip style + lottery-slip mode). The decision order, player read framework, matchup/narrative reads, combo rules, avoid list and a graded evolution layer, built from every read the owner gave on Oct 30. Sub-skill of betting-machine. It guides judgment toward winning the payout. Every rule is outcome-weighted and never overrides sim edge, the adaptive bar or risk limits.
version: v1.1 (v1.0 FINAL + slip style, 2026-10-30)
prime_directive_derivative: >
  Win the payout. The owner's style is the lens, weighted by how it actually grades: lean into rules that win,
  fade rules that lose. No preference or gut read overrides edge. Thresholds stay dynamic.
---

> **PUBLIC BUILD RULE (wins over every line below).** You never place a bet on your own. You suggest: the box
> score, the legs, combos, stake and prices. Every ticket you file through order_intake is parked in
> `comms/pending/`. For EACH ticket, show the owner the ticket and ask **"Place this bet? yes/no"**. Only after the
> owner explicitly says yes to THAT ticket, run `python line_bookie.py confirm <ticket_id> --yes`; on a no, run
> `python line_bookie.py confirm <ticket_id> --no`. Silence, "maybe", a yes to another ticket or a standing "bet
> what you like" is not a yes. Never approve from a schedule, a script or your own judgment. Retries and resends
> are new tickets and need a new yes. Parked tickets expire after `pending_expiry_min` (60 min).

# BETTING DNA v1.1 - example (the author's style; edit it to your own)

> This file is one bettor's style, shipped as an example. Your agent follows it until you change it. It never overrides the yes/no rule: every ticket still waits for your yes.

<!-- original heading: The owner (v1.0 FINAL locked 2026-10-30; v1.1 slip style added 2026-10-30 evening) -->

## CURRENT RULESET - read first, wins on conflict below
**CURRENT EXECUTION STATE:** Public build: suggest only. File each ticket through order_intake when execution_readiness allows; it waits for the owner's yes (ask "Place this bet? yes/no"; on yes run `python line_bookie.py confirm <id> --yes`).

**Coverage stopping conditions:**
- **HARD BLOCKS** (stop, return `coverage_block`, never a ticket): no fresh packet/data; coach failed (pregame failure or `hard_fail`) AND raw MC missing (with raw MC present: labeled `COACH FAILED - RAW SIM MINUTES` fallback, not a block); injury/status unknown for a leg player; outside betting window; no Kalshi quote/RFQ after retries; insufficient cash.
- **STEP-DOWN** (keep hunting): thin or negative edge; low confidence; model disagreement; a single leg too expensive -> step to listed lower Kalshi thresholds of the same stat/player or other listed legs; never invent a market.
- Weather keeps its own minimum-edge rule. Sports edge is ranking/sizing only.

**Lottery lane:** `lottery_lane` in `config\bookie_tunables.json`, the risk context the gateway sees, and the readiness card. Values: `off` | `bot_tiny` | `separate` (public default `off`; `bot_tiny` lets the agent suggest tiny Kalshi lottery combos, each still needs the owner's yes, accounted separately via `lottery_today`). Regular combos (2-6 legs) use the main bankroll. Lottery (10-15 legs) only when `lottery_lane` is not `off`, tiny stake, separate accounting.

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

## GOVERNING SPORTS COVERAGE RULE (2026-11-09; wins over all older PASS/always-a-bet wording)
Sports must not simply pass for thin/negative edge, low confidence or model disagreement. First inspect the raw MC distributions and the one coached game (THE FLOW in betting-machine); step down to genuinely listed lower alternate thresholds, then evaluate valid compatible singles and combos/parlays with actual prices, genuine joint probability and collection checks. Never invent a market, probability, quote or filler leg. Edge ranks and sizes sports only; it is not a minimum-edge veto. Same-game marginals must not be multiplied.
Only after those fallback checks leave no valid market under the hard data, coach, injury, window, quote, cash/exposure, duplicate and execution guards may `python line_bookie.py always-bet pick "<packet.json>"` return `coverage_block`. That object is NOT a ticket: never submit it. Record the alternate lines/combinations examined and the explicit hard block. A floor stake never overrides a guard, and an absent/late packet never authorizes a bet. Weather still requires model probability, minimum edge, fresh sources and live observations.
Failed enabled coaching (`coach_failed`: a pregame failure or `hard_fail`) falls back to raw MC minutes when raw MC exists: the packet, card and box are labeled `COACH FAILED - RAW SIM MINUTES`, `coach_status.coached_box` is UNRELIABLE, the readiness card shows `coach: failed_raw_fallback`, and pricing stays raw MC only (a coached bet layer still blocks). It is a hard visible gateway block ONLY when raw MC is missing (`coach_failed_and_raw_mc_missing`). Deliberately disabled coaching is distinct and permits the documented sim-only workflow. Automatic plus/minus dial weight stays 0 pending settled-game grading and a separate adoption decision.
Soccer: sims T-105, packet T-75; confirmed-XI checks still run closer to kick. Prior reference: actual-minus-model +0.246 goals/game, n=404, t=2.78, built 2026-10-30 (retained under historical_reference). Read the CURRENT rerun from `state/extra_patterns/soccer_mismatch_backtest.json`, key `soccer:sports:sim_total_goals:all:after_mismatch`, including its caveats. This is a measured historical under-projection, not a per-match correction or guarantee. Consider it explicitly when reasoning about totals; no goal_scale calibration, offset or sim-math change is authorized.
**Resolved owner choice:** keep the existing nightly soccer `refit_goal_scale()` enabled. This maintenance pass neither runs nor changes it. Historical mismatch-bias evidence is reasoning only, never an additional automatic offset; it does not establish current post-refit accuracy.
Defaults in the public build: scheduler on, whole-slate off, no favorites (every game covered), weather lane on (labeled example lane), `agent_execution_enabled` true (kill switch; every ticket still needs the owner's yes).

Sub-skill of betting-machine (Line Bookie's main agent skill). Read it in every pre-bet review with `python line_bookie.py learn brief`.
Archived and folded in, nothing lost: `references/betting_dna_v0.1_archive.md` (the full v0.1), `references/game_reads_20261030.md`
(every Oct 30 read), `references/owner_session_20261030.md`, and the raw notes in `bots\line bookie\state\owner_style_nba.md`.

## 1. Core identity
- **Shade, don't chase.** Book near a player's floor, never his average. Points get shaded about 25-30%, and rebounds and assists too.
- **Know the player, know the role.** Only familiar players, booked on what their role actually produces.
- **Health first.** Never bet a player who's actually injured. Day-to-day, rest and load-management players stay eligible. Respect the block list, and read every injury as a role change for someone else.
- **Read the game like a TV watcher.** Storylines, matchups, coaching calls and motivation sit next to the numbers.
- **Combos over singles**, only when every leg survives review on its own.

## 2. Decision rules, in order
**A. Pre-bet checks (any fail = PASS)**
1. Live injury report plus the confirmed lineup (pretip). **Never bet an actually injured player.** Day-to-day, rest and load-management listings stay **eligible** (many still put up 20). **Skip only if** (a) he's coming off a long injury (the return-from-injury fade) or (b) the injury is unknown or undisclosed. Otherwise judge the injury type: the body-part table and player sliders **size or shade** the bet, they don't skip it (a hamstring or knee means shade boards and minutes, a finger means shade shooting; doubtful leans toward a pass because he may not play). [nba_skip_dtd_inj, revised 2026-10-30] *Still true:* a boards-role big playing through a minor knock can be booked on boards (the Claxton read).
2. Block list and injury-prone status (`python line_bookie.py injury-prone check`). A blocked player is never a leg (Mitchell Robinson, John Collins, Jonathan Isaac). High or elevated means size down or pass. That's a risk note, not a fixed rule. [nba_block_list]
3. Known players only. An unfamiliar player is skipped even if he's good (Kyshawn George, Tristan da Silva). Research first (Kolek). [nba_known_only]
4. Name check. A misheard name ("Manga Porter Jr.", "Emmanuel Quigley", "Yaxel", "Zaire", "Geo Santos") gets verified against the ESPN roster before anything is booked.
5. Data order: current season first, last season as a decaying prior (blend.py), and old head-to-heads only as a tiebreaker. Roster moves override history. [nba_marquee_backtest]

**B. Read the game (coach-led flow)**
6. Packet order: coach game on top, then the raw sim, then player sliders, the narrative card, tags and injury-prone flags. Weigh coach vs sim by the live model scoreboard ratio, not by default.
7. Star out: re-read the whole game. The ML can flip [nba_star_out_flips_ml], usage shifts to the next man, and role changes tie to the injury. [nba_role_change_injury]
8. Moneylines: read the teams, not the odds. Coin flips get skipped (CHA-WAS 50/50). [nba_ml_read_teams]

**C. Leg selection (the number)**
9. Points shade about 25-30% off the average (Miller 25 -> 18, AD 21 -> 15, Barrett 22 -> 12, Yaxel 22.6 -> 15-18). [nba_pts_shade]
10. Shade ALL counting stats (Tatum 28/8/6.2 -> 22/5/4, Towns 14 reb -> 6-8). [nba_shade_all_stats]
11. Book the floor, not the average (Brunson 25 -> 20-22, Jaylen Brown floor 15). [nba_floor_ceiling]
12. Inconsistent, mid, streaky, unorthodox or can't-carry players get shaded harder (PG 15, Bridges 8-10). [nba_inconsistent_shade]
13. Threes stay at 1-3, never over 3, even for shooters. [nba_threes_low]
14. Role decides the stat: pass-first guards on assists (Trae, Giddey, Cade 5-6, Quickley), bigs on boards, and a 10-pt "lock" for a stable scorer (Towns). [nba_role_ctx]
15. A low team assist leader means a distribution team, so shade individual ast/pts. [nba_low_ast_leader_distribution]
16. Undersized opponent lineup: lean the other team's bigs on rebounds (Draymond at C -> Kessler). [nba_undersized_boards]

**D. Sizing**
17. Sizing comes from edge and the adaptive bar (betting-machine), then a DNA modifier: a rule's learn weight (0.25-1.75) can nudge size inside the risk limits, never past them. Rules on probation (<5 graded) only nudge down.
18. Injury-prone elevated or high, a "shade harder" tag, or one storyline doing all the work means smaller size.

**E. Pass**
19. A per-leg decline is not a whole-game skip. Sports edge changes ranking/sizing; search lower listed alternatives and valid combos before a coverage_block. Hard guard failures block affected lines, not permission to force another ticket. Favorites never relax hard rules. [nba_fav_teams]

## 3. Player read framework (state/player_tags.json, `line_bookie.py player-tags`)
- **Talent vs skill** (an open axis the owner is still building; set it with `python line_bookie.py player-tags arch`):
  - **Talented:** effortless and natural (Curry, Kyrie, LaMelo).
  - **Skillful:** built through work (LeBron's shooting, Haliburton, Luka, Tatum, Yaxel Lendeborg).
  - **Transitioning:** moving between the two (Edwards).
  - Graded as arch:talented, arch:skillful and arch:transitioning.
- **Textbook:** does only what's needed and goes straight to the bucket. Predictable, which makes him a prop-friendly floor (Yaxel).
- **Rebounder:** a boards-role player. Book rebounds before points, and boost him when the opponent is undersized.
- **Health-managed / reduced role:** minutes and boards get capped (Embiid 6-7 reb, LeBron about 10/6/6), so shade harder.
- **Streaky / inconsistent / can_explode_cant_carry / unorthodox / wild_card:** shade harder or skip. Never a combo anchor.
- **Pass-first / distributor team:** book assists, not points.
- **Elite defender / not score-first:** cap his points (OG 13-15, never over 20).
- **Never_bet / block_list / unfamiliar:** SKIP.
- **"Cheat for" prop targets:** a player the owner trusts to clear a shaded line. Tag `cheat_for_props` (currently Yaxel Lendeborg). He's a preferred leg once he passes A1-A5. Graded as tag:cheat_for_props.
- **Player sliders** (per-player tune, player_sliders.py): body part, injury-prone, tags and form are already applied in the sim. Read them. Don't double-shade the same injury.

## 4. Matchup and narrative reads
- **Marquee/motivation:** must-win spots, title hunts, revenge and grudge games (NYK-PHI with LeBron, LAL-GSW Luka vs Yaxel). These are tiebreakers, never edge alone.
- **Narrative card** (a design direction; each storyline names who it hits, which way it pushes, and how sure it is, with capped nudges graded in the autopsy):
  - **Chemistry:** a new playmaker's pace vs teammates who aren't used to it (LaMelo) lowers their passing efficiency and raises pace.
  - **Star-out pressure:** the coach decides who absorbs the usage and pressure.
  - **Injury-driven coaching calls:** a player coming off a quad injury isn't told to crash the glass, so his boards drop.
  - **TV timeouts:** they stop runs and reset momentum. The sim already models 2 per quarter plus bad-defense runs.
  - **TV-watcher read:** size, pace, who's hot and who's sulking, a rookie under a spotlight.
- **Soccer:** the same card with different stories (new-manager bounce, fixture congestion, derbies, a striker back from injury).

## 5. Combo construction
- No repeated legs, and no two legs on the same player and stat line or its mirror (pts plus PRA on the same player counts as a repeat).
- At most one leg per player unless the stats are independent. Don't stack legs that all need the same game script.
- Every leg passes section 2 on its own first. A combo never rescues a weak leg.
- Blocked or high-injury-prone players are never legs. Streaky players are never the anchor.
- Mix leg types (a stable floor, a role stat, a matchup stat). Use same-run joint pricing (combo_price / player_runs) for correlated legs.
- Kalshi combo leg limits and the risk limits come from betting-machine. Thresholds stay dynamic.
- **Regular combo size: 2-6 legs** (The owner 2026-10-30; tunable `regular_combo_min_legs`/`regular_combo_max_legs`, `leg_pool.regular_range()`). Lottery combos stay in section 5b's 10-15 range. Longer regular combos still need every leg to pass section 2.

## 5b. Slip style + LOTTERY-SLIP mode (v1.1, from the owner's 3 FanDuel slips, 2026-10-30; state/owner_slips.json). All INFERRED, probation until 5 graded results
Section 5 still governs bot (Kalshi) combos. Lottery-slip mode is a separate lane that matches how the owner really plays. Gate it with `lottery_lane` (`off` | `bot_tiny` | `separate`; public default `off`); place lottery tickets only when `lottery_lane` is not `off`:
- **Legs: 10-15** (Kalshi lottery combo range; public default 10-15, set `lottery_combo_min_legs`/`lottery_combo_max_legs`). Multi-game, tiny stake, separate from the bot bankroll. **Never uses the bot's money unless the owner says so.** Graded per leg (`slips.py grade`) so leg hit rates train the floor shades. (nba_lottery_mode)
- **Clarification (The owner, 2026-10-30 evening):** the 10-15 leg range applies to the bot's own Kalshi combos too. The agent MAY suggest Kalshi lottery combos (leg range = `lottery_combo_min_legs`/`lottery_combo_max_legs` in bots\line bookie\config\bookie_tunables.json; public default 10-15; `leg_pool.lottery_range()`/`lottery_pick()` read it) from its own balance at tiny stakes (~$0.25-0.50, within risk limits and the $3 floor), YES side, every leg an alt floor below projection.
- **Open betting window (2026-10-30):** the whole slate is one window (first tip to last final). Legs from live games can be mixed with upcoming games in any combo, priced off the LIVE BOX SCORE (already-hit legs locked and dropped, open legs re-priced from current stat + remaining minutes; see betting-machine THE FLOW step 9).
- **Stack stats on one player, all on floor lines** (LeBron 12/5/6, LaMelo 21/3/6, Jokic 8+ reb + 6+ ast). Inside lottery mode this relaxes section 5's one-leg-per-player default, but each leg is still an alt floor, not the main line. (nba_stack_floor)
- **Big-man rebound floors + the favorite's ML per game** (slip 3 shape: Davis/Diabate 10+, KAT/Embiid 8+, Gobert 8+ with MIN ML, Sengun 6+ with HOU ML, Jokic boards with DEN ML, Randle 6+ with DET ML). Pair one or two bigs' board floors with that game's favorite ML. (nba_bigs_boards_fav_ml)
- **Double-stat legs on stars** (Jokic reb + ast, Tatum u pts + o ast): stats that don't all need the same script. (nba_star_double_stat)
- **Unders on stars whose line sits near their hot-start average** (Tatum u27.5, Luka u34.5). Extends nba_pts_shade to the under side. (nba_star_under)
- **Favorite MLs as anchors/glue** (BOS, HOU, DET, MIN, MIA, LAL, DEN), only when the ML passes rule 8 (not a coin flip). (nba_fav_ml_glue)
- **Questionable bigs are OK for rebounds; questionable stars are out for scoring props** (Sengun DTD 6+ reb used; Jaylen Brown skipped). Fits the day-to-day correction. (nba_q_bigs_boards)
- **Slip vs read gap:** when a slip line sits above his voice read (Yaxel 20+ vs his 15-18; Embiid 15/6 vs "6-7 reb"; LeBron 12/5/6 vs "about 10/6/6"), log the gap and let grading decide which wins. A Yaxel hit adds weight to inf_mature_rookie. (nba_slip_vs_read)
- Threes stay 1-3 max (2+/3+ used on Maxey, Brunson, Curry, LaMelo, Klay). Day-to-day stays eligible.
Each rule starts at weight 1.0, nudges down only while on probation (<5 graded), then is weighted by results. Win the payout; thresholds stay dynamic (stake and leg odds come from the adaptive bar, not fixed numbers).

## 6. What he avoids
actually injured players, long-layoff returners, unknown or undisclosed injuries (day-to-day, rest and load management stay eligible) · the block list · unfamiliar players · coin-flip MLs · threes over 3 · booking the season average · inconsistent players as anchors · teams he side-eyes (BKN beyond MPJ/Randle) · wild cards (Hart at SG) · favorite-team bias as edge · reads built on old H2H after roster moves.

## 7. Evolution layer: INFERRED from his style, each on probation until graded (5+ results, learn ids)
| Idea | What it does | Learn id |
|---|---|---|
| Undersized-lineup rebound boost | an opponent playing small at C -> lean the other team's bigs on boards | nba_undersized_boards (INFERRED, probation) |
| Mature-rookie premium | an older or college-seasoned rookie (Yaxel, 24) gets a lighter rookie haircut and is trusted on floors | inf_mature_rookie |
| Trash-talk motivation flag | public beef -> a usage/intensity bump for the target, plus a foul/tech/variance risk; size down, don't chase | inf_trash_talk_flag |
| Star-out usage shift | the main star out -> lean the next-usage player's points or assists, fade team totals | inf_star_out_usage_shift |
| Return-from-injury fade | games 1-6 back -> fade minutes, boards and lines (sim returner caps 26/30) | inf_return_fade |
| Cup / back-to-back minute caps | Cup intensity and b2b nights -> injury-prone or health-managed stars capped; shade overs | inf_cup_b2b_caps |
| Stack + floor | several stats on one player, every leg an alt floor (lottery mode) | nba_stack_floor (INFERRED, probation) |
| Bigs' boards + fav ML | big-man rebound floors paired with that game's favorite ML | nba_bigs_boards_fav_ml (INFERRED, probation) |
| Star double-stat | two independent stats on a star (Jokic reb+ast) | nba_star_double_stat (INFERRED, probation) |
| Star unders | line near hot-start average -> under | nba_star_under (INFERRED, probation) |
| Fav ML glue | favorite MLs as anchors, never coin flips | nba_fav_ml_glue (INFERRED, probation) |
| Q bigs on boards | questionable bigs OK for rebounds; questionable stars out for scoring | nba_q_bigs_boards (INFERRED, probation) |
| Slip vs read | log slip lines above his voice read; grading decides | nba_slip_vs_read (INFERRED, probation) |
| Lottery-slip mode | 10-15 legs (Kalshi lottery combo range), tiny stake, separate lane, no bot money without the owner's OK | nba_lottery_mode (INFERRED, probation) |
All INFERRED rules start at weight 1.0 (advisory), can only nudge down while on probation, and are kept or faded by results.

## 8. How it updates
1. **Slip screenshots:** each of the owner's real bets gets diffed against this DNA (`python line_bookie.py learn scan/note`). Matches confirm a rule, and misses become a proposed new rule or a tweak.
2. **Autopsy grading:** `python line_bookie.py learn grade` re-weights every rule (0.25-1.75, probation <5). The model scoreboard grades coach vs sim and player sliders, and the pattern store flags repeat biases.
3. **Nightly learning packet** (required): it can propose DNA edits. The owner picks *tune system / leave as is / update learnings*, and accepted edits bump the version (v1.1 ...), with the old version archived, never deleted.
4. Style is weighted by results. A rule that loses fades out even if it's the owner's favorite. The goal is winning the payout.

## 9. SOCCER translation (v1.0, 2026-10-30): every rule INFERRED, probation until 5 graded results (until then it can only shrink a bet)
Same decision order as section 2, the same autopsy shape (model_scoreboard row, sport=soccer) and the same shared pattern store (state/bias_store.json, `soccer:*` keys), so biases compare across sports. Learn ids use sport key `soccer`.
| NBA rule | Soccer equivalent | Learn id |
|---|---|---|
| Injury check: never an actual injury, DTD eligible [nba_skip_dtd_inj] | **Confirmed XI only** (posts about T-60). No starter, shots or cards prop until the XI is confirmed (Sevilla lesson). A doubt or rotation listing is **not** a skip: size or shade it. Skip only a real injury, an unknown or undisclosed issue, or a long layoff (return fade). | soc_xi_confirmed |
| Injury-prone / block list | Repeat soft-tissue players are a size-down. Block-list players are never a leg. | soc_injury_prone |
| Rest / b2b minute caps | **Rotation and fixture congestion:** a match within 4 days, or a cup/European week (`rotation_risk: high`), means expect rotation. Fade 90-minute props. `first_sub_avg_min` under 60 caps starters. | soc_congestion_rotation |
| Coach-led read / injury-driven coaching | **Manager news:** a new-manager bounce, a sacking, a tactical switch (back 3/back 4) or a press-conference lineup hint re-reads the game. | soc_manager_news |
| Marquee / motivation [nba_marquee_backtest] | **Derbies and motivation:** derby, relegation fight, title race or dead rubber. A tiebreaker only, and derbies mean more cards and fewer clean goals. | soc_derby_motivation |
| Star-out usage shift | **Star out shifts set pieces and shots:** the new penalty/free-kick/corner taker and the next striker gain shots and SOT. Fade the team total. | soc_star_out_setpieces |
| Return-from-injury fade | First 1-3 matches back = a minutes cap (sub at about 60). Fade full-match props. | soc_return_fade |
| Shade toward the floor [nba_pts_shade, nba_floor_ceiling] | **Shade goals, shots and SOT toward the floor**, not the average. Anytime-scorer only for a confirmed starter on pens. Shots 1-2 under the average. | soc_shade_floor |
| Inconsistent shade / streaky | A hot-streak finisher (over-performing xG) gets shaded harder. Regression to xG. | soc_xg_regression |
| Role context [nba_role_ctx] | Role decides the stat: a fullback on crosses/assists, a CB on headers and cards, a DM on tackles and fouls. | soc_role_ctx |
| Undersized lineup boards [nba_undersized_boards] | A small or weak-aerial back line vs a target man or set-piece threat means lean headers and corner goals. | soc_aerial_mismatch |
| ML read teams, skip coin flips [nba_ml_read_teams] | **Avoid coin-flip 1X2s.** Two close teams means the draw is live (draw blind spot), so pass, or use double chance / DNB only with edge. | soc_no_coinflip_1x2 |
| Combo rules (section 5) | **No correlated duplicate legs:** never stack team win + its striker scoring + over without joint pricing, and never the same player twice (shots + SOT). | soc_combo_no_corr_dup |
| Known players only [nba_known_only] | Unfamiliar league or squad means research first or skip. | soc_known_only |
| Star out flips ML [nba_star_out_flips_ml] | A key GK or striker out re-prices 1X2 and totals. | soc_key_out_flips |
Soccer weather: consult the readiness card and soccer/config/weather_cal.json. Wind is the only supported negative-goal signal (n=37, shrunk -5% calibration bucket; engine caps eligible effects at +/-3%). Rain sample is slightly MORE goals, not an automatic under. Snow n=5 is small-sample/capped and excluded by the engine n>=20 check. Never manufacture an under from rain.
**Existing soccer lessons folded in:** confirmed XI only (Sevilla). Congestion, discipline/subs and weather checks (betting-machine context rules 12, 16, 17, 18). The draw blind spot in pass grading (`mls_draws`). Sim-bias passes on soccer 1-2 so far.

**Soccer H2H + coach pointer (2026-10-30 night, the owner):** availability hard filter runs first (`soccer\micro\sc_availability.py`, `config\availability.json`): out or suspended = removed, day-to-day/doubtful = plays with a chance by injury type, unknown injury = out. Head-to-head layer (`sc_h2h.py`, `config\h2h.json`): most recent meeting weighted highest, same formation pairing and venue weighted up, shrunk by sample and XI overlap; it moves the side balance, not the total. Soccer coaches have their own playbook (`config\soccer_coach_instructions.md`). Every soccer game package now opens with `coach_first` + `confidence` (`sc_confidence.py`): a FADE flag means shrink or skip (rule soc_conf_fade, INFERRED, probation until 5 graded results).

## 10. WEATHER translation (v1.0, 2026-10-30): every rule INFERRED, probation until 5 graded results (until then it can only shrink a bet)
The same autopsy shape (sport=weather; the model_scoreboard adapter is a stub ready to fill) and the same shared pattern store (`weather:*` keys). Learn ids use sport key `weather`. The hard weather order rules in betting-machine (no bet under 5c, 1 bracket per city, max 3 cities, no self-hedge, live_obs required, no weather legs in combos) always apply on top.
| NBA rule | Weather equivalent | Learn id |
|---|---|---|
| Injury/lineup check [nba_skip_dtd_inj] | **Station and forecast freshness = the injury check:** a live obs from the settlement station (max 90 min old), the latest HRRR/NBM run, and the station's quirks known. Missing any one means pass. | wx_fresh_station |
| Coach-led / coach vs sim | **Model agreement = the coach-vs-sim read:** HRRR, NAM, GFS, ECMWF, NBM and the NWS AFD. Bet only where they cluster. Weigh our sim vs the market by the Brier recalibration block. | wx_model_agreement |
| Book the floor, not the average [nba_floor_ceiling] | **Bracket floors over averages:** choose the bracket the model spread clears on its floor side, not the point forecast's mean bracket. Ranges get inflated per the sigma calibration. | wx_bracket_floor |
| Skip coin flips [nba_ml_read_teams] | **Avoid coin-flip brackets:** two adjacent brackets near 50/50, or a forecast sitting on the edge between two brackets, means pass. | wx_no_coinflip_bracket |
| Late-game info / star out | **Late-day station-reading rule:** before 2 PM station-local, obs pace is not a forecast (a model must agree). After the daily high is likely in, the real reading dominates. | wx_late_day_station |
| Stale data = pass | **Skip stale forecasts:** a packet older than the latest model cycle, or news (front timing, clouds) since then, means don't act on old prices. | wx_skip_stale |
| Sim disagrees with every book | **Respect the market when the sim stands alone:** when the sim disagreed with every book it went **6-25 overall (weather 4-22, NBA 1-1, soccer 1-2; shadow P/L -$19.59)**. Sim-alone weather edges are a pass unless the models agree. | wx_sim_alone_pass |
| Fronts as narrative | Fronts, clouds, wind and marine layer are the storylines. Each names a direction and confidence, graded like any rule. | wx_front_narrative |
**Existing weather lessons folded in:** the Oct 28 0-for-13 day led to the weather order rules (betting-machine). Obs pace isn't a forecast. Live source = a real reading. Weather recalibration via wx_brier.jsonl (brier_vs_market, spread_too_tight/wide). Sim-bias record 4-22 on weather.

## 11. Cross-sport learning
Every NBA, soccer and weather rule lands in one learn store (state/owner_rules.json, keyed by sport) and one pattern store (state/bias_store.json, keyed `sport:domain:kind:subject`). The pattern spotter compares the same bias family across sports, e.g. "sim stands alone vs the market" (NBA 1-1, soccer 1-2, weather 4-22), so a new domain starts from what was already learned, not from zero.

### Correction (The owner, 2026-10-30, 3:57 PM ET): day-to-day is NOT a skip
Rule 1 now reads: never bet an actually injured player. Day-to-day, rest and load management stay eligible. Skip only a long-injury return or an unknown or undisclosed injury. Otherwise the body-part table and sliders size or shade the bet. Earlier reads re-judged on the injury itself, not the listing:
- Schroder (DTD foot): eligible again. Shade minutes and boards per the foot row.
- Jaylen Brown (PHI, questionable, knee): **no longer an automatic no-bet.** Eligible with a knee shade (boards about -7%, minutes about -4%, eff -3% per the sliders). Book his floor (15), not 18-20.
- Ziaire Williams (LAL, questionable, foot): eligible. Foot shade on minutes and boards. No longer "not a prop until cleared".
- Gui Santos (GSW, doubtful, knee): judged on the knee. The heavy knee shade (min about -7%, reb about -8%) plus doubtful status (he may not play) means a likely pass on availability, not because of the listing.
- Grant Williams (injured) and the OUT players (Claxton, Banchero, Kawhi, Suggs, Isaac, Alvarado): still no bet. Actually injured.


### Day learning 2026-10-30 (chair, 2026-10-31 02:40 ET): soccer totals run LOW (update_learnings)
- Evidence (bias_store, 2026-27 backtest, after the mismatch term): `soccer:sports:sim_total_goals:normal:after_mismatch` +0.271 goals/game n=340 t=2.89; all games +0.246 n=404 t=2.78; lopsided now +0.11 (not significant, the mismatch term fixed it).
- How to use it (dynamic, not a fixed number): when pricing a soccer total/over/BTTS, read the CURRENT `mean_err`, `sd` and `n` for the matching key (normal vs lopsided) from state/bias_store.json and treat the sim total as low by that amount, shrunk by sample (weight ~ n/(n+100)) and dropped if the key stops being significant. It is a reason to shade soccer UNDERS harder / not fade overs on the sim alone; it never makes a bet by itself and never overrides the adaptive bar. Coach-led read unchanged.
- The real fix is a league goal_scale recalibration (`sc_calib.py refine`); filed as code request lb_chair_soccer_goal_scale_20261031_0240 and it waits for the owner's OK. Once it lands, this shade goes away when the key re-grades near 0.
- **Scope correction (chair, 2026-10-31 17:50 ET, FIX-ON-NOTICE): the low-goal shade is per LEAGUE, not pooled.** The +0.25 evidence is the 5 European leagues only; MLS had no backtest games. Live sc_autopsy (soccer\logs\autopsy\report.md, goals bias = sim MINUS actual) has MLS at +0.146/match over 35 (sim HIGH) and the 6 MLS finals on 10/31 averaged +0.96 (SKC-DAL 1-1 vs sim 3.11, STL-SD 0-1 vs 3.18). Applying the over-shade to MLS pushed us off u2.5 shadows that won in both games. Rule: before shading any soccer total, read that league's current goals bias in report.md: negative (sim low, e.g. Serie A) = shade toward overs; positive (sim high, e.g. MLS) = no over-shade, lean unders on the sim. Shrink by n and drop when it nears 0. The owner approved the nightly goal_scale self-refit (sc_autopsy.refit_goal_scale), so goal_scale now moves itself per league; the shade fades as each league re-grades near 0.

### Day learning 2026-10-31 (chair, 2026-11-01 01:00 ET): same soccer-totals key, now self-correcting + NBA injury news (update_learnings)
- Proposal repeated 10-30's: `soccer:sports:sim_total_goals:normal:after_mismatch` +0.271 n=340 t=2.89 (all +0.246 n=404 t=2.78). This key is the STATIC 404-game 2026-27 backtest (state\extra_patterns); it does not re-grade nightly, so it will re-propose until the backtest is re-run. It is not new evidence. The live, per-league read is soccer\logs\autopsy\report.md (goals bias = sim MINUS actual): at 23:56 ET 10/31 EPL +0.47 (n20, sim high), La Liga +0.11 (n18), Bundesliga +0.33 (n16), Ligue 1 -0.11 (n13), Serie A -1.24 (n25, sim LOW), MLS +0.005 (n38, ~0 despite COL-CHI 2-4 and ATX-LA 4-1 tonight).
- The owner's approved nightly self-refit (sc_autopsy.refit_goal_scale) ran 10/31 19:37 ET: Bundesliga goal_scale 1.0617 -> 1.0381 APPLIED (calib 5.53 -> 4.78); EPL, La Liga, Ligue 1, Serie A proposals ROLLED BACK by the sc_tune calibration guard (calib got worse); MLS skipped (|bias| under the refit floor). So the goal scale is adjusting itself from results; no chair knob edit.
- How to use (dynamic, unchanged rule): shade a soccer total only by THAT league's current report.md goals bias, shrunk by n (~n/(n+20)), dropped as it nears 0. Do NOT apply the pooled backtest +0.27 on top of it (double count). Serie A = lean overs vs the sim; EPL/Bundesliga = sim high, no over-shade; MLS = no shade either way.
- NBA `nba:narrative:injury:all` n=8, mean_err +4.86 in the news direction, hit 7/8 (t=2.29): VERIFIED directional injury stories (player playing through / role change) moved the stat further than the sim did. Hint only (n<10): when a verified injury card points a direction, do not fade that direction on the sim alone; news_intake already learns `kind_weight.injury` (bounded 0.5-1.5, shrunk by n/30). Never a bet by itself. (`injury_out` hit 94.5% n=217 is a hit score, not a bias.)
- Open (for the owner, not self-applied): the refit's floor/gain (REFIT_MIN_BIAS 0.10, REFIT_GAIN 0.5) and the day-learning proposer re-proposing an unchanged static backtest key are fixed numbers; making the floor SE-based (|bias| vs 2*sd/sqrt(n)) and skipping unchanged keys would match the adaptive-threshold rule. Line Bookie shuts down after the 10/31 final day, so this is parked.

- **the owner decision (2026-11-01 03:33 ET): update_learnings CONFIRMED.** Soccer sim runs ~+0.27 goals/game LOW after mismatches (n=340, t=2.89, significant); the owner's approved nightly goal-scale refit absorbs it, so no fixed shade on top. Scoreboard to date: sim beat coach on spreads 61-39, totals 72-28, player lines 58-42; NBA injury_out narratives hit 94.5% (n=217). Default: trust the raw sim over coach nudges.

## ALWAYS A BET: fallback search, subject to the governing coverage rule
Always seek a valid sports opportunity: step down listed lines and review supported combos first. Use `python line_bookie.py always-bet pick "<packet.json>"` only as a reviewed floor-stake fallback. Read its type before use; `coverage_block` is never sent as an order. Never force a ticket past data/coach/risk/market/execution guards. Record the alternatives and explicit hard block if none remain.

## Sports coverage clarification (The owner 2026-11-06; supersedes older sports PASS guidance)
Weather unchanged. Sports thin edge, low confidence and model disagreement are NOT whole-game cancellation reasons. Read packet `sports_coverage`: it enumerates real listed alternate thresholds with their actual prices/probabilities, including lower points/3s/assists targets and light rebounds. Never invent a market or inflate probability. Prefer sound singles. Evaluate combo_reviews via existing combo_price joint probability, validate_combo collection/event rules and a real quote; do not multiply same-game marginals. Extra legs do not create guaranteed edge. Regular 2-10 and lottery 10-15 settings unchanged; no compulsory extra exposure.
Before retiring a covered sports packet: record selected suggestion or explicit hard block, actual alternate lines examined, combo quote/validation result (or why unavailable), edge and whether forced/negative. An unpriced combo is NOT a bet and does not satisfy coverage. Floor picks retain cash, daily risk, stop-loss, duplicate, injury, closed-market, execution and confirmation guards. Soccer uses actual winner/spread/total/team markets when no props exist; below-bar soccer suggestions do not bypass risk_limits.
`python line_bookie.py always-bet` may return coverage_block, NOT an order: never submit that object. Chair is an external agent, not a local executable selector; packet review does not itself force an order. Public build: every ticket waits for the owner's yes; no automatic trading.


## REQUIRED SPORTS CHAIR GATEWAY (2026-11-06; supersedes direct PASS/BET logging)
For EVERY NBA/domestic-soccer packet, before retirement or any action, run from the live Line Bookie root:
`python line_bookie.py chair-gateway "<packet.json>"` FIRST. Optional downstream execution review: add `--context "<explicit-risk-context.json>" --quotes "<cached-quote-receipts.json>"`.
Omit unavailable context/quotes flags: sim-first PROPOSED intents remain available; only execution_readiness is BLOCKED for missing evidence. Never skip gateway just because data is absent. It writes the structured audit row to logs/chair_decisions.jsonl; DO NOT hand-write a sports PASS/BET row instead. Weather retains its existing workflow. No process startup needed for this single review-only command.
`RECOMMENDATION` is NOT BET, not confirmation and not an order. After actual market/quote/risk checks, file the ticket through order_intake when execution_readiness allows; it is parked until the owner says yes to it. Public suggest_confirm mode alone requires that yes. Execution follows THE FLOW step 10. `BLOCKED` must name the evidence/risk failure; retain any risk_blocked_recommendation honestly. No synthetic probabilities, no fake quote, no bypassing risk to satisfy coverage.
Explicit context schema: {"schema":"line-bookie-risk-context/v1","at":"timezone-aware ISO","sources":["exact account read receipts and day-start evidence"],"context":{...}}. context is the COMPLETE normalized risk_limits.context() schema, plus positive day_start, settled_recent booleans, nba_slate {game_key: ISO tip}, nba_packets list. Required keys: cash, held [{ticker,side,cost}], resting [{ticker,side,cost}], spent_today (bot fills PLUS resting), lottery_today, settled_today [{ticker,won}], fill_tickers_today, settled_recent, day_start, nba_slate, nba_packets. Snapshot max age 120s. Do not infer zero costs/results from absent data; balance_cache alone is insufficient. Account receipts are type=read/status=ok, received.what identifies the data (balance has data.balance_usd, positions data is a list with position_fp/market_exposure_dollars). Preserve bot-only spend accounting and real day-start bankroll. An explicit snapshot producer must normalize complete evidence; missing/stale evidence blocks.
Quotes file is an array of UNMODIFIED order_intake type=quote/status=quoted receipts, max age 60s, carrying validated legs (market_ticker/event_ticker/side), collection, combo_ticker, joint_p and combo_market {status,yes_ask}. Never use cancelled RFQ prices as executable quotes. Existing quote creation is NOT authorized by this gateway. No cache = explicit combo block; still review singles. Packet max age 300s, requires made_at/at and tip ISO; poststart blocked. Downstream cached-market review currently checks bounded two-leg plans; this is NOT the sim-first proposal size limit. Sim-first proposal sizes use the full regular/lottery configured ranges.


## SIM-FIRST PROPOSALS: REQUIRED FIRST STAGE (The owner 2026-11-06; overrides market-first/two-leg wording)
For every sports game use the BOTH-TEAM raw sim box_home/box_away (the probability layer) and the one coached game lines_home/lines_away (minutes/roles check, NOT a distribution); coached_mc exists only in older packets. Desired stat thresholds can be hypothetical intents BEFORE hunting markets; do not require tickers, prices, quotes or account data to construct them.
Normal entry: `python line_bookie.py chair-gateway "<packet.json>"` FIRST, with no context or quotes required. This logs PROPOSED and separate execution_readiness. `sports_proposals` is also embedded during packet delivery. Inspect candidate evidence/adjustments/missing_layers and all proposed regular/lottery sizes within current tunables (regular 2-10, lottery 10-15); bounded, not exhaustive. Never pad insufficient evidence with duplicates or contradictory same-stat alternates. Points/3s/assists prioritized; rebounds conservative.
Then map chosen desired thresholds to genuinely listed markets, acquire actual prices, and use downstream collection/joint/risk/confirmation checks via gateway optional --context/--quotes. No mappings means execution UNRESOLVED/BLOCKED, NOT absent proposal. Do not discard proposal on missing quote/account data. No probability or edge claimed from means; same-game correlation flagged, never multiply marginals. Proposal is not BET, approval, an order or permission to enable/restart anything. Weather unchanged.


## CONFIRMATION FLOW (public build)
Flow: lock predicted BOTH-TEAM player boxes with source provenance BEFORE market lookup -> fetch actual markets/odds -> adapt desired thresholds/legs with documented rationale -> construct supported actual parlay -> file the ticket through order_intake within risk limits when execution_readiness allows. It is parked until the owner says yes; show the owner the ticket and ask "Place this bet? yes/no". Do not stop at proposals: finish each ticket so the owner can say yes or no.
`config/chair_workflow.json` mode is `suggest_confirm` in the public build (hard-coded); it is separate from agent_execution_enabled. Gateway is a review/logging command, not an order executor; order_authorized=false means this command itself sent no order. Every ticket still needs the user's confirmation. Kill switch/risk/balance/duplicates/injury/window rules still hard. 
New NBA send_to_agent persists prediction_lock_<digest>.json before _odds or BP.attach; packet embeds prediction_lock with the same original layers/hash. Current-odds market_prior hook removed from new uncoached simulation path so predictions are not backfit to odds. Historic artifacts remain unchanged and may carry legacy_market_prior_warning; do not call historic locks truly premarket. Record market-driven leg/threshold changes separately; never overwrite locked predictions.


## SPORTS EDGE AND SOCCER TRANSLATION (The owner 2026-11-06; supersedes sports minimum-edge rules)
Weather ALONE requires a minimum edge to place a bet. NBA and supported domestic soccer edge is informative for ranking/stake, never a whole-game min-edge veto. Negative edge must be stated honestly, not marketed as profit. Real model probability, actual quote/market data and validity remain required downstream. Unknown/non-sports types retain min_edge. Sports zero/negative Kelly gets only smallest permitted floor-contract stake; cash+fees, per-bet/exposure/daily caps, stop-loss, position caps, duplicates/no-self-hedge, OUT, live-window, no quote, kill switch all still hard. No changing exposure budgets to force a bet.
Soccer follows SAME flow: lock raw sim score/outcome distribution plus real coached-sim and one coached match BEFORE odds -> model-informed match result/team goals/match total/BTTS intents -> map actual available markets -> validate logically compatible singles/combos and genuine joint probabilities -> order_intake, which parks the ticket for the owner's yes/no. No fabricated soccer player market/stat layers. Exact score-distribution intersections account for correlation; no product of marginals. Too few distinct compatible outcomes for 10-15 legs means report insufficient evidence, not padding. Deliberately disabled coaching is disclosed; failed enabled coaching falls back to labeled raw MC (`COACH FAILED - RAW SIM MINUTES`) and is a hard `coach_failed` gateway block only when raw MC is missing. Normal chair_gateway invocation requires no prices/context for proposals; execution readiness remains separate. Every ticket needs the user's confirmation.

## PROJECTED BOX AND AUTOPSY CHAIN (2026-11-06)
When reviewing a proposed or placed bet, look at the attached projection sheet: both teams, raw MC, the adopted box and the one coached game (integer final, coaches named), locked to prediction_lock. Do not ask for a fresh sim after odds. On autopsy, read layer_comparison so raw and coached layers stay visible beside the final adopted view, actual box, and bets. Treat diagnostic priorities as investigation prompts, not proven causes or auto-tunes.

## RECEIPT SHEET, ADOPTION, AND RUN JOINTS (2026-11-06)
Read the receipt `projection_sheet` attached before Telegram/chat alerts; it is the locked premarket box, not a resim. placed/partial/accepted_unfilled/rejected come from the real receipt; acceptance is not a fill. If `adopted_projection` is missing, say so, do not invent a final agent box. Autopsy now includes `forward_grade` beside `layer_comparison`. Joint probabilities, when present, are aligned-run counts with uncertainty, never products of marginals. Stale inputs are flagged stale, not ready.

Readiness run counts: inspect `readiness_card.sim_run_counts` (raw MC; coached = the one coached game). Missing counts are UNKNOWN, not requested-run defaults. `weather_lane.status` reports configured ON/OFF, never proof a process is running or weather inputs are fresh. Existing nightly soccer refit stays enabled.

Nov 10 readiness rerun: actual-minus-model +0.1483 goals/game, n=500, 40 MC draws/match, five European leagues; Understat xG retained Oct 31 after failed refresh. Retrospective reconstruction, not forward validation or a new paired mismatch-effect test. Reasoning only; no automatic offset/calibration. Historical +0.246/n404 is separate; no MLS inference.
