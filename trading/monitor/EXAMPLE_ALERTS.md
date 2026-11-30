# Example alerts (EXAMPLES ONLY)

Generated offline from the test fixture (Kraken ETH/USD **spot** candles, relabelled `ETHUSDT_TEST`) with **synthetic** quotes.
They show the format only. They are not Binance prices and not trade recommendations.

## WATCH (replay, Sun 29 Nov 15:00 UK)

```
ETHUSDT_TEST | LONG | PAPER
Status: WATCH
1H bias: bull (4H bear) (countertrend, half risk)
Setup timeframe: 1H (separate 1H plan)
Confirmation: not yet. Next: price must trade into 1620.5–1623.39, then a 15m candle must close above 1670 (last confirmed 15m swing high, known Sun 29 Nov 14:00); that level is beyond the max entry, so a new swing must form inside the range first
Acceptable entry: 1620.5–1622.43
Stop: 1598.66
TP1 / TP2: 1671 / 1677.41
Net R:R: min 2.0 inside the entry range (est. costs)
Expires / cancel if: Mon 30 Nov 05:00 UK; 1H close beyond 1602.4, TP1 before entry, or price through the zone
Quote timestamp: not fetched (only fetched for entry checks)
News status: NEWS UNVERIFIED
```

## INVALIDATED (replay, Sun 29 Nov 17:00 UK)

```
ETHUSDT_TEST | LONG | PAPER
Status: INVALIDATED – rejected: Fails 2:1 net
1H bias: bull (4H bear) (countertrend, half risk)
Setup timeframe: 1H (separate 1H plan)
Confirmation: none (15m confirmation never closed)
Acceptable entry: none (2:1 not reachable in the zone)
Stop: 1598.66
TP1 / TP2: 1670 / 1671
Net R:R: —
Expires / cancel if: Mon 30 Nov 05:00 UK; 1H close beyond 1602.4, TP1 before entry, or price through the zone
Quote timestamp: not fetched (only fetched for entry checks)
News status: NEWS UNVERIFIED
```

## ENTRY (constructed test setup, Sat 28 Nov 11:00 UK; levels are made up for the test)

```
ETHUSDT_TEST | LONG | PAPER
Status: ENTRY CONDITIONS MET
1H bias: bull
Setup timeframe: 15m (original scalp)
Confirmation: 5m candle closed at 1645.31, Sat 28 Nov 11:00 UK
Acceptable entry: 1643.31–1646.44
Stop: 1635.31
TP1 / TP2: 1670.31 / 1675.31
Net R:R: 2.23 at quote 1645.47 (est. costs)
Expires / cancel if: entry window closes 11:05 UK; Sat 28 Nov 12:00 UK; 15m close beyond 1636.31, TP1 before entry, or price through the zone
Quote timestamp: bid 1645.15 / ask 1645.47 at 11:00:02 UK (0.0 s old)
News status: NEWS UNVERIFIED
```

## DATA_FAILED (simulated outage)

```
DATA FAILED at Sun 29 Nov 20:40 UK
simulated outage
No entry alerts until data recovers.
```

## BLOCKED (what you would get from a restricted location)

```
DATA BLOCKED – monitor stopped
HTTP 451 from /fapi/v1/time: Service unavailable from a restricted location ...
Binance refuses this network/location. Retrying will not help; run the monitor where Binance public data is legally accessible.
```
