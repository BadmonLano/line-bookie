# Line Bookie risk limits (config\risk_limits.json)

Every order that goes through `order_intake.py` is checked against `config\risk_limits.json`. The file is re-read on every order, so edits take effect immediately with no restart. Turn a single rule off with `"enabled": false`, or turn them all off with `master_enabled`.

| Knob | Default | What it does |
|---|---|---|
| kelly_sizing.kelly_fraction | 0.25 | Caps the stake at a quarter of full Kelly x bankroll. The order must carry `p_model` (0-1), or `edge_pts`. |
| max_bet_pct_bankroll | 0.05 | Caps one bet at 5% of bankroll. |
| stake_limits.min_stake / max_stake | $0.50 / $10 | Hard dollar limits per bet. If the caps above work out under $0.50, the bet is refused. |
| daily_risk_cap_pct | 0.35 | Today's buys plus this bet can be at most 35% of the day-start bankroll. |
| max_open_positions | 8 | At most 8 distinct tickers held or resting. |
| min_edge | 8 pts at 15c+; 10 pts plus a live source at 5-15c | The edge after fees. |
| min_price | 5c; 1 lottery a day, 5% of the daily budget | Long-shot limit. |
| one_bracket_per_city | on | One weather bracket per city per day. |
| no_self_hedge | on | Never bet against our own position. |
| no_losing_theme | 2 losses | No adding to a theme that is 0-for-2 today. |
| nba_night_reserve_pct | 0.40 | Non-NBA bets on NBA nights can't take cash below the NBA hold. Since 2026-10-29 the hold is dynamic (config\bookie_tunables.json `nba_hold_*`: per game still to tip + per game with a packet, min/max, released as games tip, minus money already in NBA); `nba_hold_mode` flat uses this 0.40. |
| daily_stop_loss_pct | 0.20 | Stop for the day after losing 20% from the day-start bankroll. |
| fail_closed | true | If the account can't be read, refuse the bet. |

Optional fields on an order request: `p_model` (our probability, 0-1), `edge_pts`, `sources` (list of strings, or objects like `{name, live}`), `theme`, `reason`.
Every decision, accepted or rejected, is logged to `logs\kalshi\bet_reasons.jsonl`. Risk refusals are counted in the Telegram night wrap-up.


## weather_orders (2026-10-29)
Applies to KXHIGH*/KXLOW* tickers. Runs before min_edge.
- `require_p_model`: p_model must match the latest packet in `weather\packets\sent` (made within `packet_max_age_h`) for that bracket (`p_source_field` sim_p; NO = 1 - sim_p). Off by more than `adjust_tolerance_pp` needs `p_adjust_reason`; more than `max_adjust_pp` (10) is refused. `require_packet_match` false = allow when no packet is found. edge_c/edge_pts without p_model is refused.
- `prob_clip` [0.02, 0.98]: p_model is clipped before edge/Kelly (the sim clips sim_p the same way, `weather\config\wx_sim_config.json`).
- `min_price_c` 5 / `lottery_per_day` 0: no weather bets under 5c.
- `max_cities_per_day` 3: distinct weather cities per climate day across held, resting and today's fills. one_bracket_per_city and no_self_hedge (above) stay on and now also count today's fills.
- `live_obs_required` always|low_price|off: order needs `live_obs {station, value_f, at}` no older than `live_obs_max_age_min`.
- `obs_extrapolation_gate`: before `before_local_hour` (14) station-local, an order flagged `obs_extrapolation` or whose reason mentions ahead/behind/pace/on track needs `model_check {model HRRR|NBM, value_f, run, agrees:true}`.
- `no_weather_combos`: weather legs only as singles.


## Adaptive min edge + greenlit orders (2026-10-30)
`min_edge.adaptive` (adaptive_edge.py): need = clamp(floor_pts, ceiling_pts, price_base + sim_track + disagreement + line_move + bet_type + feedback + combo_legs); sim_track+bet_type+feedback held to +-history_cap_pts. `enabled:false` falls back to the static min_edge_after_fees_pts / low_price_edge_pts. Rebuilt nightly at the night close (state\adaptive_edge.json, logs\adaptive_edge_nightly.jsonl). See `python adaptive_edge.py` for the component meanings.
Order flag `greenlit: {by: "The owner", ref, quote}`: min_edge and the per-bet caps (max_bet_pct_bankroll, kelly) log an `overrides` entry instead of refusing. max_stake and every other rule still apply. Replay: `python tests\replay_adaptive_edge.py`.
