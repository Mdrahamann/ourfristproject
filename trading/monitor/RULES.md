# Strategy rules used by the monitor

The monitor **reuses** the scanner's strategy code unchanged:
- **Original scalp, 15m setup + 5m confirmation:** `trading/scanner/scalp_original.py` and `scalp_status.py`.
- **Separate 1H plan, 1H setup + 15m confirmation:** `trading/scanner/plans.py`, `find_setups('B')`.

This file states those rules objectively. Thresholds are the existing **PROPOSED** values from `CLAUDE.md`; none has been validated. Both models are **reversal** models (they start with a liquidity sweep). There is **no continuation model**, and none was added.

## Information timing (no look-ahead)

- **Closed candles only.** A candle counts only once its close time has passed. Binance's still-forming candle is dropped by its `closeTime`. `engine.evaluate` refuses any unfinished candle.
- **Swings are knowable late.** A swing at bar *i* needs *N* bars on its right, so it is usable only from the close of bar *i+N* (`known_at`). Breaks, sweeps and targets only use swings already `known_at` before the bar being tested.

## Definitions

| Concept | Rule | Where in the code |
|---|---|---|
| Swing high | `high[i]` > the *N* highs before it and ≥ the *N* highs after it. *N* = 2 on 5m/15m/4H, 3 on 1H. Swing lows mirror this. | `swings()` |
| Liquidity sweep | A bar trades beyond a confirmed, untaken swing and **closes back inside** it. Buy-side = swing highs, sell-side = swing lows. | `analyse()` |
| Displacement | Range ≥ 1.5 × ATR14 **and** body ≥ 60% of range, in the trade direction | `analyse()` |
| Structure break | A **close** beyond the latest confirmed opposite swing. It's a CHoCH if it flips the previous break direction, otherwise a BOS. A wick never counts. | `analyse()` |
| Fair value gap (FVG) | Bullish if `low[i] > high[i-2]`, bearish if `high[i] < low[i-2]`. Size ≥ 0.1 × ATR. Touched when a wick reaches the near edge; filled when a wick passes the far edge. | `analyse()` |
| Setup | Sweep, then displacement and a structure break within 16 setup bars, then an unfilled FVG created in that leg (the retest zone). Lookback: 96 × 15m (scalp) or 72 × 1H (1H plan). | `setup_15m()`, `find_setups()` |
| Retest | A confirmation-timeframe candle trades into the FVG | same |
| Confirmation | After the retest, a **closed** confirmation candle (5m for the scalp, 15m for the 1H plan) beyond the last confirmation-timeframe swing that was confirmed before that candle opened | `confirm_5m()`, `find_setups()` |
| Stop | Sweep extreme ∓ max(0.10% × price, 0.25 × ATR14 of the setup timeframe) | same |
| Targets | Nearest **untaken** confirmed swings on the far side (scalp: 15m and 1H; 1H plan: 1H), capped at an opposing unfilled FVG. TP2 is the main target for the 2:1 test. | same |
| Invalidation | A setup-timeframe close beyond the sweep extreme, an opposite structure break after the setup, the FVG filled before confirmation, or TP1 reached before entry | same |
| Expiry | 16 setup bars after the FVG became known. The entry window is 5 min after a 5m confirmation, or 15 min after a 15m confirmation. | same |
| Bias | Direction of the last confirmed break: 1H for the scalp, 4H (built from 1H) for the 1H plan. Against the bias = countertrend, half risk. | `htf_context()` |

## Monitor states

```
WATCH       complete setup, zone not yet confirmed (WAIT FOR TRIGGER / in zone)
CONFIRMED   confirmation candle closed, inside its entry window
EXPIRED     plan expiry passed, or the setup left the lookback
INVALIDATED invalidation rule hit, or later rejected (2:1 no longer reachable, stop too tight, no target)
MISSED      entry window passed, confirmation beyond the worst fill, or TP1 reached before entry
```

**CONFIRMED is not an entry.** `ENTRY CONDITIONS MET` is sent only if every check in `engine.entry_gate` passes:
- The confirmation candle closed, and the entry window is still open.
- The latest 5m candle is fresh (no older than 2 candles).
- A Binance quote, refreshed now, is at most `max_quote_age_seconds` old.
- Spread ≤ `max_spread_pct`, and |funding| ≤ `max_abs_funding_pct`.
- The ask (long) or bid (short) is inside **zone edge → worst fill**. Prices are rounded to the contract tick, always conservatively.
- The stop is on the correct side and ≥ 0.30% away, and TP1 hasn't been reached at the quote.
- Net R to TP2 ≥ `min_net_r` after the estimated costs (taker fee + slippage on entry and stop; exit fee on targets; funding added when the next funding time falls inside the expected hold).
- None of these is active: the funding blackout (UTC 00/08/16, −10/+5 min), the fixed UK windows, or the US-open window.
- The paper session stop (2 losses per UK day) and one open paper position per direction.

**News is never checked:** every alert says `NEWS UNVERIFIED`. Candle volume is not order flow, so no footprint or delta claims are made.
