"""Shared command-line handling for the scanners. Standard library only; no AI API."""
import datetime as dt
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
RUNS = os.path.join(HERE, '..', 'runs')          # scan output folders (not committed)
# Stock-linked perps scanned by stock_scan.py (fixed list; leveraged/inverse ETFs and KRW-listed names left out)
STOCK_UNIVERSE = ('SPCX SKHY MU SNDK NVDA GOOGL INTC QQQ CRCL MSTR AAPL TSLA NBIS SPY META AVGO AMD MSFT DRAM AMZN '
                  'BABA TSM COIN ORCL PLTR HOOD').split()


def norm(sym):
    """'avax', 'AVAX', 'AVAXUSDT' -> 'AVAXUSDT'."""
    s = sym.strip().upper()
    return s if s.endswith('USDT') else s + 'USDT'


def parse(argv, kind):
    """[OUTDIR] [--symbol X] [--quiet]. OUTDIR defaults to trading/runs/<time>-<kind>."""
    out, symbol, quiet, a = None, None, False, list(argv)
    while a:
        x = a.pop(0)
        if x == '--symbol' and a: symbol = norm(a.pop(0))
        elif x == '--quiet': quiet = True
        elif x.startswith('--'): sys.exit(f'unknown option {x}')
        elif out is None: out = x
    out = out or os.path.join(RUNS, f"{dt.datetime.now():%Y%m%d-%H%M%S}-{kind}")
    os.makedirs(out, exist_ok=True)
    return out, symbol, quiet


def summary_of(md):
    """The 'What do I do now?' part of a scan.md (up to the first --- line)."""
    if '## What do I do now?' not in md: return ''
    s = md[md.index('## What do I do now?'):]
    return s[:s.index('\n---')] if '\n---' in s else s


CG_ALL = 'https://api.coingecko.com/api/v3/derivatives?include_tickers=unexpired'
CG_BINANCE = 'https://api.coingecko.com/api/v3/derivatives/exchanges/binance_futures?include_tickers=unexpired'


def binance_perps(get_json):
    """Binance USD-M contract list, in the row shape the scanners already use.
    FIX 23 Nov: since 20 Nov the all-exchange list (CG_ALL) returns only 100 rows (about 23 Binance), so scans
    saw 9-10 perps instead of ~690. The Binance-only list returns every contract (844 on 23 Nov). Fields are
    mapped to the old names and units: price = last, volume_24h in USD, open_interest in USD, funding in %
    per interval, spread in % (bid_ask_spread x 100, rounded to 2 dp with a 0.01 floor, like the old feed).
    rwa_id is set for stock/ETF/commodity-linked contracts. Duplicate symbols are dropped (first kept).
    Falls back to CG_ALL if the Binance-only call fails or comes back empty."""
    try:
        t = get_json(CG_BINANCE).get('tickers') or []
    except Exception:
        t = []
    if not t:
        return get_json(CG_ALL)
    out, seen = [], set()
    for x in t:
        sym = x.get('symbol') or ''
        if sym in seen: continue
        seen.add(sym)
        sp = x.get('bid_ask_spread')
        out.append(dict(market='Binance (Futures)', symbol=sym, contract_type=x.get('contract_type'),
                        price=str(x.get('last') or 0), index=x.get('index'),
                        price_percentage_change_24h=x.get('h24_percentage_change') or 0,
                        volume_24h=float((x.get('converted_volume') or {}).get('usd') or 0),
                        open_interest=x.get('open_interest_usd'), funding_rate=x.get('funding_rate'),
                        spread=None if sp is None else max(round(sp * 100, 2), 0.01),
                        last_traded_at=x.get('last_traded') or 0, rwa_id=x.get('rwa_id'), coin_id=x.get('coin_id')))
    return out
