"""Read-only Binance USD-M Futures public market data. No API key, no signed endpoints, no orders.

Endpoints used (all public): /fapi/v1/time, /fapi/v1/exchangeInfo, /fapi/v1/ticker/24hr, /fapi/v1/klines,
/fapi/v1/ticker/bookTicker, /fapi/v1/premiumIndex. Standard library only.
"""
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger('monitor.binance')
INTERVAL_SEC = {'5m': 300, '15m': 900, '1h': 3600}


class Blocked(Exception):
    """Binance refused the request for this location/network (HTTP 451 or 403). Retrying will not help."""


class DataError(Exception):
    """A request failed after bounded retries."""


class Binance:
    def __init__(self, base='https://fapi.binance.com', timeout=15, retries=3, weight_soft_limit=1800):
        self.base, self.timeout, self.retries, self.soft = base.rstrip('/'), timeout, retries, weight_soft_limit
        self.opener = urllib.request.build_opener()
        self.used_weight = 0
        self.clock_offset = 0.0          # server_time - local_time, seconds

    def _get(self, path, **params):
        url = f'{self.base}{path}' + ('?' + urllib.parse.urlencode(params) if params else '')
        delay = 1.0
        for attempt in range(1, self.retries + 1):
            if self.used_weight > self.soft:                    # stay well under the 2400/min IP limit
                log.warning('request weight %s near the limit; pausing 20 s', self.used_weight)
                time.sleep(20); self.used_weight = 0
            try:
                req = urllib.request.Request(url, headers={'User-Agent': 'paper-alert-monitor/1.0'})
                with self.opener.open(req, timeout=self.timeout) as r:
                    self.used_weight = int(r.headers.get('X-MBX-USED-WEIGHT-1M') or self.used_weight)
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                body = e.read()[:200].decode('utf-8', 'replace')
                if e.code in (451, 403):
                    raise Blocked(f'HTTP {e.code} from {path}: {body}')
                if e.code in (418, 429):                        # rate limited / IP ban warning: honour Retry-After
                    wait = int(e.headers.get('Retry-After') or 60)
                    log.warning('HTTP %s rate limit on %s; waiting %s s', e.code, path, wait)
                    time.sleep(min(wait, 300))
                elif attempt == self.retries:
                    raise DataError(f'HTTP {e.code} from {path}: {body}')
            except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError) as e:
                reason = getattr(e, 'reason', e)
                if 'tunnel' in str(reason).lower() and '403' in str(reason):
                    raise Blocked(f'network proxy refused {self.base}: {reason}')
                if attempt == self.retries:
                    raise DataError(f'{path}: {reason}')
            time.sleep(delay); delay = min(delay * 2, 30)       # bounded exponential backoff
        raise DataError(f'{path}: retries exhausted')

    # ---- market data ----
    def server_time(self):
        t = self._get('/fapi/v1/time')['serverTime'] / 1000
        self.clock_offset = t - time.time()
        return t

    def now(self):
        return time.time() + self.clock_offset

    def exchange_info(self):
        return self._get('/fapi/v1/exchangeInfo')

    def tickers_24h(self):
        return self._get('/fapi/v1/ticker/24hr')

    def book_tickers(self):
        """All best bid/ask quotes; each has 'time' (ms) = Binance transaction time of the quote."""
        return {q['symbol']: q for q in self._get('/fapi/v1/ticker/bookTicker')}

    def book_ticker(self, symbol):
        return self._get('/fapi/v1/ticker/bookTicker', symbol=symbol)

    def premium_index(self, symbol):
        return self._get('/fapi/v1/premiumIndex', symbol=symbol)

    def klines(self, symbol, interval, limit=500, start_time=None):
        """CLOSED candles only, as (open_time_s, o, h, l, c). The still-forming candle is dropped by its closeTime."""
        p = dict(symbol=symbol, interval=interval, limit=limit)
        if start_time is not None: p['startTime'] = int(start_time * 1000)
        rows = self._get('/fapi/v1/klines', **p)
        return closed_rows(rows, self.now())


def closed_rows(rows, now_s):
    """Binance kline arrays -> closed candles. A candle counts only when closeTime < now (D1)."""
    out = []
    for r in rows:
        if int(r[6]) / 1000 < now_s:
            out.append((int(r[0]) // 1000, float(r[1]), float(r[2]), float(r[3]), float(r[4])))
    return out


def eligible_contracts(info, crypto_only=True):
    """USDT-margined PERPETUAL contracts in status TRADING, with their tick size. Stock/commodity-linked
    contracts are excluded when crypto_only (Binance marks crypto contracts with underlyingType COIN)."""
    out = {}
    for s in info.get('symbols', []):
        if s.get('contractType') != 'PERPETUAL' or s.get('status') != 'TRADING' or s.get('quoteAsset') != 'USDT':
            continue
        if crypto_only and s.get('underlyingType', 'COIN') != 'COIN':
            continue
        tick = next((float(f['tickSize']) for f in s.get('filters', []) if f.get('filterType') == 'PRICE_FILTER'), None)
        if tick: out[s['symbol']] = dict(tick=tick, underlying=s.get('underlyingType'), onboard=s.get('onboardDate'))
    return out
