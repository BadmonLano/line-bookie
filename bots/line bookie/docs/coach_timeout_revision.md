# Coach timeout revision (Line Bookie basketball, 2026-11-12)

**Status:** live in code from 2026-11-12 ~8:30 PM ET (`basketball/config.json` → `coach_brief: "single"`). Rollback: set `coach_brief` to `"compact"` (the old coached-MC batch) or restore `backups/coach_timeout_revision_20261112_201238/`.

## What changed
| | Before (Nov 10 build) | Now |
|---|---|---|
| Coach read | Coached Monte Carlo (1000 clocked runs with compiled rules) + "featured" run 0 | **ONE real coached game** (clocked realgame engine), integer final |
| Model calls | 2 per game (one pregame call per coach) | 2 pregame + **1 live call at EVERY timeout** (coach of the team taking it) |
| In-game coaching | Pre-set rules fired locally; dials expired after 5 sim minutes | The timeout reply **replaces** that team's active plan from then on |
| Timeouts | Any time (7 per team, 120s cooldown) | **Last 2 reserved for the final 5:00 of Q4 + OT**, enforced in the engine |
| `coached_mc_runs.json` | Written every game, read as a probability layer | **Removed from the product path.** Optional labeled extra only (`coach.coached_dials_mc_extra`, off) |
| Raw 1000-sim MC | Probability source | **Unchanged** (still the only probability source) |

## Flow
1. **Pregame plan, one call per side** (`coach_brief.pregame`). Levers (≤4), timeout rules (≤3), why. The brief now states the reserve rule.
2. **One coached game** (`gameflow._coach_game_single` → `realgame.RealCourt.play`), seed = packet seed.
3. **Every timeout** (a coach rule firing, or the engine's 8-0 run response) triggers `RealCourt.revise` → `coach_brief.timeout_revision`. Live state goes to the model: score, clock, quarter, possessions, team fouls + bonus both ways, foul trouble/fouled out, every player (on/bench, minutes vs plan, stint, pts/reb/ast, FG/3P, PF, hot/cold), opponent's top scorers, timeouts left both teams, the reserve rule and the current plan.
4. **Reply schema** = pregame levers + timeout rules + `rotation` [{player, delta}] (minutes over the rest of the game) + `foul_trouble` ("sit" | "ride" = allow one more foul) + `closing` [5 closers] + why. It is validated and clipped, then **replaces** the side's dials, timeout rules, late plan and foul policy (`RealCourt.apply_plan`).
5. **Fail-safe:** an error, timeout (default 120 s, `coach_matchup.timeout_call_seconds`) or invalid reply **keeps the current plan**. It is logged as `coach_failure` in the decision log, `timeout_coach_failures` and the card, and the game continues. A non-Grok coach failure falls back to Grok once and is recorded in `coach_identity` / fallbacks; a Grok failure keeps the current plan (no silent second provider, and never a silent Ollama).
6. **Reserve rule:** `RealCourt.timeout_allowed`. Before 5:00 Q4, a timeout that would leave fewer than 2 is refused and logged (`reason: reserve_last_two_for_final_5min`). This applies to every coached game, including the optional MC extra.

## Coach identity (data-driven)
`basketball/config.json` → `coach_matchup` (defaults in `providers.COACH_MATCHUP_DEFAULT`):
```json
"coach_matchup": {"home": {"provider": "xai", "model": "grok-4.7", "persona": "grok"},
                  "away": {"provider": "xai", "model": "grok-4.7", "persona": "gork"},
                  "timeout_call_seconds": 120}
```
`home`/`away` is the default seating (Grok seat home). `coach.sides: coin_flip` may swap the seats; that is recorded in `sides`. Every output prints `AWAY: DET coached by Gork (grok-4.7)` / `HOME: WAS coached by Grok (grok-4.7)` from these fields, and nothing in the renderer is hardcoded. Bedrock Claude/Nova can be swapped in by config once `coach_brief.call_model` has a Bedrock transport (not built yet).

## Outputs
- **Packet** (`coached_game`): `layer: COACHED_GAME`, integer `home_score`/`away_score`, `quarters`, `lines_*`, `coach_identity`, `pregame_plans`, `timeout_calls` (n, team, coach, model, latency, tokens, state summary, old plan, new plan, ok or `coach_failure`), `timeouts_left`, `reserve_rule`, `final_plans`, `decision_log` (path + header with both coaches). No `coached_mc`.
- **Decision log:** `<game dir>/coached_game_decisions.json` (header: game, engine, away coach, home coach, reserve rule, seed; then timeout_calls, coach_failures, every engine decision).
- **Card** (`logs/cards/<YYYYMMDD>/<AWAY>_at_<HOME>/coached_game_<HHMMSS>.png`): integer headline. Sideline tags over each score (`GORK - AWAY COACH - grok-4.7`), "coached by" on each team's box, chips (winner / margin / total / timeout calls ok), and a coaching log (pregame plans, every timeout revision with time, score, team, old → new plan, timeouts left, reserve rule, failures). Footer: both coach lines and the final.
- **coach_first / prop sheet** read the one coached game (`coached_game.lines`). The proposal builder no longer flags a missing `coached_mc` for single-game packets.

## Files
`basketball/micro/realgame.py` (reserve rule, live_state, apply_plan, revise; VERSION `realgame-v1.1-timeout-revision`), `coach_brief.py` (TIMEOUT_SYSTEM, render_timeout_state, validate_revision, timeout_revision, per-call timeout, model override), `gameflow.py` (`_coach_game_single`, coach_identity, card fields, packet fields), `providers.py` (`coach_matchup`, `coach_line`), `cards.py` (coach tags, coaching log, raw-run columns), `line_bookie.py` (coach_first / prop sheet / proposals), `basketball/config.json`, tests `tests/test_coach_timeout_revision.py`.

## Known limits
- Grok-4.7 pregame calls have taken about 4 minutes each. Each timeout call is capped at 120 s, so a slow model shows up as `coach_failure` (plan kept), not as a hang.
- The one coached game is one sample. It informs the read (minutes, roles, pace, foul trouble), but probabilities still come from the raw 1000-sim MC runs.
- Team files are not snapshotted per packet. A rerun uses the team files as they are now (see `post_packet_note.json` in a rerun folder).
