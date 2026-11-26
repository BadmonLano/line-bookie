> **Historic reference (do not treat commands here as current).** Wrapper filenames such as `line_bookie.py learn`, `line_bookie.py injury-prone`, `line_bookie.py player-tags`, `bookie.py`, and `kalshi_bot.py` are historical. The canonical CLI is `python line_bookie.py <subcommand>` (`learn`, `injury-prone`, `player-tags`, `order-intake`, `cadence`, ...). `kalshi_bot.py` remains retired. Do not run the old wrapper filenames.

## Soccer chance sim (soccer_sim)

This is the Kalshi soccer sim, not the order bot. Do not wire it into `kalshi_bot.py`. Do not place orders. Do not clear `kalshi_halted.json`. Do not enable parlays. Do not start a tracker, a loop, or a daemon.

Leagues, and only these: EPL (`epl`), La Liga (`la_liga`), Bundesliga (`bundesliga`), Ligue 1 (`ligue_1`), MLS (`mls`). No World Cup, Euros, Nations League, friendlies, or other internationals.

Layout matches basketball one level down, because soccer has five leagues:

`bots/Kalshi/sports/soccer/<league>/<club>/team.json`

`bots/Kalshi/sports/soccer/<league>/<club>/players/<player>.json`

Nothing sits loose in `sports/soccer/` itself. `team.json` holds the squad, that club's games from the ESPN league scoreboard calendar, the short recent-results payload from the team schedule endpoint, and injury rows when the ESPN roster has them. An empty injuries list means the feed had none.

`bots/Kalshi/bots/soccer_sim.py`

- `fetch` rewrites the tree from ESPN's public site and core APIs. It does not read odds. The schedule it writes is the full scoreboard calendar, not only the nearest matchweek.
- `refresh` updates `schedule` and the coach fields on team files that already exist. It does not rewrite squads or player files.
- `proof --n 200` prints one real upcoming match per league. It does not fetch a betting line and it does not write a closing-line log.

Model, v1. Each side's shot volume is its available players' season shots per team game (team games = max appearances on the squad). Opponent defense scales that by goalkeeper goals conceded per game over the league mean, clamped to 0.75-1.35. If no goalkeeper conceded stat exists, the factor is 1 and the line says `DEFENSE_NEUTRAL`. Home shot volume is multiplied by 1.06 and away by 0.97, once, inside `side_lambda`. Those two numbers are the whole home advantage. They are not applied again when shots are assigned.

A shot is assigned with weight equal to season shots. On-target and goal probabilities are that player's own shots-on-target and goals rates. An assist is assigned only from the squad's season assist/goal ratio, to a different player. Own goals, yellow cards, and red cards use the season counts already on the file. Players with no rate stay at zero. No stat is filled in from a league average.

Minutes are ESPN core `general.minutes` when that split's appearances match the roster. They are scaled to 11 x 90 for the available squad, then capped at 90. The excess is not given to another player. The cap is lifted only when `extra_time=True` is passed in, which a normal league fixture does not do. If the core split does not match, minutes are left unset and the proof prints `min=n/a`. An Out or Suspended status, or an injury row whose status says Out or Suspended, is off the shot share. Questionable or day-to-day stays. A missing injury feed is not treated as an absence.

Coaches stay blank. The roster `coach` array is historical (Arsenal still returns Arsene Wenger; Liverpool returns Dalglish, Rodgers, and Klopp). Those names are not stored. The current-season list `seasons/{year}/teams/{id}/coaches` was empty on the clubs checked. No coach was invented.

401 players still have no season line. Their core season statistics URL returns 404, and the unscoped athlete statistics total is zeros that are not a season split, so nothing was written. No stat was invented.

Fixtures. `schedule` is each club's games on the dates ESPN puts on that league's scoreboard calendar (`scoreboard?dates=`). That is the regular-season calendar the feed listed, not a made-up one. `recent_results` is still only what the short team schedule endpoint returned. A date the scoreboard did not return was not filled in.

No odds are stored. `simulate` does not take a spread or a total.
