# Weather lane plan (Oct 25 2026). Replaces all earlier plans

Dropped: the tolerance idea, ensemble-then-NYC-layer stack, cloud/dewpoint/wind/season-bias add-ons
(all failed NYC backtests), and the v1/v2 live-lag flagger as a money idea (replay negative after fees).

## Direction
1. Base layer = forecast range: NWS/NBM + model ensemble (min/mean/max per station-day).
2. Per-station correction layers, added and backtested ONE AT A TIME, walk-forward, vs Kalshi prices after fees:
   a. bias by station x season x hour
   b. sky/sun (cloud cover, solar), e.g. Central Park canopy runs cool on sunny afternoons
   c. marine layer / fog: SFO, SAN, SEA, LAX
   d. wind off the water: BOS highs; Gulf lows MSY, HOU
   e. agent read of the NWS Area Forecast Discussion (Grok, local Ollama fallback), cached; tested only where
      archived AFDs exist (Iowa State AFD archive)
3. A layer stays only if it lowers miss (F) vs base AND earns cents/contract after fees on held-out data.
4. Paper-trade only where an edge holds. No real orders without the owner's OK.

## Cities
All 24 Kalshi cities (data\stations.json). First wave:
highs NYC, BOS, ATL, SDF, SFO, SEA, SAN; lows MSY, HOU.

## Report per city per layer
miss F vs base and vs Kalshi, favorite/bracket hit rate, cents/contract after fees, sample size, earn or drop.
