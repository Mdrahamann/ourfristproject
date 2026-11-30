"""Offline client for tests and replays. Serves recorded candles as if they were the exchange, but only those that
have CLOSED by the replay clock, so the engine cannot see the future. Quotes are SYNTHETIC (last 5m close +/- a
fixed half-spread, timestamped at the replay clock) and are labelled as such. Not Binance data."""
from binance import INTERVAL_SEC, DataError


class FakeClient:
    def __init__(self, data, tick=0.01, half_spread=0.0001, symbol='TESTUSDT', fail=False):
        self.data = data                    # {'5m': rows, '15m': rows, '1h': rows}, rows = (open_t, o, h, l, c)
        self.t = 0.0
        self.tick, self.hs, self.symbol, self.fail = tick, half_spread, symbol, fail
        self.calls = []

    def now(self): return self.t

    def _check(self):
        if self.fail: raise DataError('simulated outage')

    def exchange_info(self):
        self._check()
        return dict(symbols=[dict(symbol=self.symbol, contractType='PERPETUAL', status='TRADING', quoteAsset='USDT',
                                  underlyingType='COIN', filters=[dict(filterType='PRICE_FILTER', tickSize=str(self.tick))])])

    def tickers_24h(self):
        self._check(); return [dict(symbol=self.symbol, quoteVolume='1e9')]

    def _last(self):
        rows = [r for r in self.data['5m'] if r[0] + 300 <= self.t]
        return rows[-1][4]

    def book_tickers(self):
        self._check(); return {self.symbol: self.book_ticker(self.symbol)}

    def book_ticker(self, symbol):
        self._check()
        p = self._last()
        return dict(symbol=symbol, bidPrice=str(p * (1 - self.hs)), askPrice=str(p * (1 + self.hs)), time=int(self.t * 1000), synthetic=True)

    def premium_index(self, symbol):
        self._check()
        nxt = (int(self.t // 28800) + 1) * 28800
        return dict(symbol=symbol, lastFundingRate='0.0001', nextFundingTime=nxt * 1000)

    def klines(self, symbol, interval, limit=500, start_time=None):
        self._check()
        sec = INTERVAL_SEC[interval]
        self.calls.append((interval, limit, start_time))
        rows = [tuple(r) for r in self.data[interval] if r[0] + sec <= self.t and (start_time is None or r[0] >= start_time)]
        return rows[:limit] if start_time is not None else rows[-limit:]
