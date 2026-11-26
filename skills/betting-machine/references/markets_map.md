\# Markets Map — Polymarket ↔ Kalshi Pair Registry



The agent grows this file over time. Each entry maps a known equivalent market pair across Polymarket and Kalshi so the arb lane can match instantly instead of semantic-matching from descriptions every scan.



\## Schema



Each pair is a YAML-block entry. Fields:



\- `pair\_id` — human slug, unique

\- `event` — what real-world outcome resolves both markets

\- `polymarket.market\_id` — the CLOB condition ID (from polymarket\_markets.json)

\- `polymarket.slug` — the URL slug (useful for manual checks)

\- `kalshi.ticker` — the Kalshi ticker (from kalshi\_markets.json)

\- `added` — YYYY-MM-DD when the agent first added this pair

\- `notes` — optional, behavioral observations ("Kalshi usually lags X hours", etc.)

\- `retired` — optional bool, if the pair is no longer valid (market closed, one side delisted)



\## Maintenance rules



\- Never add a pair unless the agent has confirmed both sides exist in their respective bots' output files

\- If a pair goes stale (one side stops trading, resolves, or gets delisted) → set `retired: true` with a date, don't delete

\- Semantic-match in real-time for unmapped events; when a semantic match works profitably, add it to this file as a confirmed pair

\- Over time this file becomes your own IP — a library of arb-eligible markets the agent can scan instantly



\## Empty seed (The agent populates from live markets)



```yaml

\# No pairs yet. First time an arb opportunity is validated, append the pair here.

\# Example of the format once populated:

\#

\# - pair\_id: btc-above-85k-q4-2026

\#   event: "BTC spot price above $85,000 by end of Q4 2026"

\#   polymarket:

\#     market\_id: "0x0000000000000000000000000000000000000000000000000000000000000000"

\#     slug: "will-bitcoin-hit-85k-by-year-end"

\#   kalshi:

\#     ticker: "KXBTC-26DEC31-85000"

\#   added: 2026-04-17

\#   notes: "Threshold arb. Polymarket usually leads Kalshi 2-5h on BTC price-threshold markets."

\#   retired: false

```



\## Common arb categories to watch for



When scanning Polymarket movers, these categories tend to have clean Kalshi equivalents:



\- \*\*Crypto price thresholds\*\* (BTC / ETH / SOL above / below $X by date)

\- \*\*Fed rate decisions\*\* (cut / hold / hike at next meeting)

\- \*\*Macro prints\*\* (CPI, jobs, GDP above / below consensus)

\- \*\*Election calls\*\* (candidate wins, party controls chamber)

\- \*\*Geopolitical binary events\*\* (peace deal, sanctions, conflict escalation)



These categories DON'T usually have Kalshi equivalents:

\- Sports betting (different regulatory framework)

\- Entertainment / awards (Polymarket does these, Kalshi rarely)

\- Niche crypto markets (new token launches, specific protocol events)



\## First-population checklist



When you find your first arb:

1\. Verify both markets exist in the current bot output files

2\. Confirm they resolve on the exact same event (same date, same threshold, same definition)

3\. Add the entry here with today's date

4\. Reference this pair\_id in your LEARNINGS entry for the arb

5\. After 3 successful arbs from this pair, add notes about the price leadership behavior



\---



Last updated: 2026-04-17 | Seed file | Populated by the agent as arbs are validated

