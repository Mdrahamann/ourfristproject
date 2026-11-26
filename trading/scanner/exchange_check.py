#!/usr/bin/env python3
"""Exchange-candle check: the existing strategies on an exchange's OWN public candles (no Yahoo/CoinGecko).
Source: Kraken public OHLC (spot market). Read-only; places no orders; standard library only.

  python3 trading/scanner/exchange_check.py ETHUSD [XBTUSD SOLUSD ...]     (up to 10 Kraken pairs)

For each pair it fetches 5m, 15m and 1H once (4H is built from the 1H bars), drops unfinished candles,
runs the ORIGINAL 15m setup + 5m confirmation scalp (scalp_original + scalp_status, unchanged) and the
separate 1H setup + 15m confirmation plan (plans.find_setups, unchanged), and writes JSON plus 15m and 5m
candlestick SVGs to trading/runs/<time>-exchange/. This is SPOT data from Kraken, not Binance perpetual data.
"""
import datetime as dt, json, os, sys, time, urllib.request
from zoneinfo import ZoneInfo
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
from scalp_original import htf_context, scalp_sequences, swings  # noqa: E402  (original scalp, unchanged)
from scalp_status import label  # noqa: E402
from plans import find_setups  # noqa: E402  (separate 1H plan, unchanged)

UK = ZoneInfo('Europe/London')
FEE_TAKER, SLIPPAGE, SPREAD_PCT = 0.0005, 0.0002, 0.02   # user's stated Binance cost estimates; spread assumed (OHLC has no bid/ask)
NOW = time.time()
OPEN = urllib.request.build_opener()
uk = lambda t: dt.datetime.fromtimestamp(t, UK).strftime('%a %d %b %H:%M')


def kraken(pair, minutes):
    url = f'https://api.kraken.com/0/public/OHLC?pair={pair}&interval={minutes}'
    d = json.loads(OPEN.open(urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'}), timeout=30).read())
    if d.get('error'): raise RuntimeError(f"Kraken {pair} {minutes}m: {d['error']}")
    key = next(k for k in d['result'] if k != 'last')
    sec = minutes * 60
    rows = [(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4])) for r in d['result'][key]]
    closed = [r for r in rows if r[0] + sec <= NOW]          # D1: closed candles only (Kraken's last row is still forming)
    return key, closed, len(rows) - len(closed)


def agg(rows, sec_in, sec_out):
    out, cur = [], []
    for r in rows:
        if cur and r[0] - r[0] % sec_out != cur[0][0] - cur[0][0] % sec_out:
            if len(cur) == sec_out // sec_in: out.append((cur[0][0] - cur[0][0] % sec_out, cur[0][1], max(x[2] for x in cur), min(x[3] for x in cur), cur[-1][4]))
            cur = []
        cur.append(r)
    if cur and len(cur) == sec_out // sec_in and cur[0][0] - cur[0][0] % sec_out + sec_out <= NOW:
        out.append((cur[0][0] - cur[0][0] % sec_out, cur[0][1], max(x[2] for x in cur), min(x[3] for x in cur), cur[-1][4]))
    return out


def svg(rows, title, marks, path):
    """Plain SVG candlestick chart. marks: list of (kind, value(s), colour, text)."""
    W, H, L, R, T, B = 1100, 560, 70, 200, 40, 40
    vals = [v for r in rows for v in r[2:4]] + [m[1] for m in marks if m[0] == 'line'] + [v for m in marks if m[0] == 'zone' for v in m[1]]
    lo, hi = min(vals), max(vals); pad = (hi - lo) * 0.04; lo, hi = lo - pad, hi + pad
    y = lambda p: T + (hi - p) / (hi - lo) * (H - T - B)
    cw = (W - L - R) / len(rows)
    s = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" font-family="sans-serif" font-size="12">',
         f'<rect width="{W}" height="{H}" fill="#ffffff"/>', f'<text x="{L}" y="24" font-size="15" font-weight="bold">{title}</text>']
    for k in range(6):
        p = lo + (hi - lo) * k / 5
        s.append(f'<line x1="{L}" x2="{W - R}" y1="{y(p):.1f}" y2="{y(p):.1f}" stroke="#eee"/><text x="4" y="{y(p) + 4:.1f}" fill="#666">{p:.2f}</text>')
    for m in marks:
        if m[0] == 'zone':
            a, b = sorted(m[1]); s.append(f'<rect x="{L}" y="{y(b):.1f}" width="{W - L - R}" height="{max(y(a) - y(b), 1):.1f}" fill="{m[2]}" fill-opacity="0.18"/>'
                                         f'<text x="{W - R + 4}" y="{(y(a) + y(b)) / 2 + 4:.1f}" fill="{m[2]}">{m[3]}</text>')
    for i, (t, o, h, l, c) in enumerate(rows):
        x = L + i * cw + cw / 2; col = '#1a9850' if c >= o else '#d73027'
        s.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{y(h):.1f}" y2="{y(l):.1f}" stroke="{col}"/>'
                 f'<rect x="{x - cw * 0.35:.1f}" y="{y(max(o, c)):.1f}" width="{cw * 0.7:.1f}" height="{max(abs(y(o) - y(c)), 1):.1f}" fill="{col}"/>')
        if i % max(len(rows) // 8, 1) == 0:
            s.append(f'<text x="{x - 30:.1f}" y="{H - 14}" fill="#666">{dt.datetime.fromtimestamp(t, UK):%d %b %H:%M}</text>')
    for m in marks:
        if m[0] == 'line':
            s.append(f'<line x1="{L}" x2="{W - R}" y1="{y(m[1]):.1f}" y2="{y(m[1]):.1f}" stroke="{m[2]}" stroke-dasharray="6,4" stroke-width="1.5"/>'
                     f'<text x="{W - R + 4}" y="{y(m[1]) + 4:.1f}" fill="{m[2]}">{m[3]} {m[1]:.2f}</text>')
    s.append('</svg>'); open(path, 'w').write('\n'.join(s))


def check(pair, out):
    res = dict(pair=pair, exchange='Kraken', market='spot', checked_uk=uk(NOW))
    key, m5, u5 = kraken(pair, 5); _, m15, u15 = kraken(pair, 15); _, h1, u60 = kraken(pair, 60)
    h4 = agg(h1, 3600, 14400)
    res.update(kraken_symbol=key, bars=dict(m5=len(m5), m15=len(m15), h1=len(h1), h4=len(h4)), dropped_unfinished=dict(m5=u5, m15=u15, h1=u60),
               last_closed={tf: dict(open_uk=uk(r[-1][0]), close_uk=uk(r[-1][0] + s), close=r[-1][4], age_min=round((NOW - r[-1][0] - s) / 60, 1))
                            for tf, r, s in (('5m', m5, 300), ('15m', m15, 900), ('1H', h1, 3600))})
    res['stale'] = [tf for tf, v in res['last_closed'].items() if v['age_min'] > {'5m': 10, '15m': 30, '1H': 120}[tf]]
    b1, b4 = htf_context(h1, 3, 3600), htf_context(h4, 2, 14400)
    res['bias'] = dict(h1=b1['bias'], h4=b4['bias'], h1_last_break=b1['last_break'] and dict(ev=b1['last_break']['ev'], dir=b1['last_break']['dir'], level=b1['last_break']['level'], close=b1['last_break']['close'], t=uk(b1['last_break']['t'])))
    seqs = scalp_sequences(m15, m5, h1, b1['bias'], SPREAD_PCT, NOW)
    sw15 = swings(m15, 2, 900)
    for s_ in seqs: label(s_, m5, m15, h1, sw15, NOW)
    res['scalp'] = seqs
    hs = SPREAD_PCT / 200
    costs = (FEE_TAKER + hs + SLIPPAGE, FEE_TAKER + hs, FEE_TAKER + hs + SLIPPAGE)
    res['plan_1h'] = find_setups('B', h1, m15, b4['bias'], m15[-1][4], costs, NOW)
    res['costs'] = dict(entry=costs[0], tp_exit=costs[1], stop_exit=costs[2], note='Binance taker 0.05% estimate + 0.02% slippage + assumed 0.02% spread; Kraken spot fees are higher')
    for tf, rows, n in (('15m', m15, 96), ('5m', m5, 96)):
        marks = []
        for s_ in seqs:
            c = '#1a9850' if s_['dir'] == 'bull' else '#d73027'; d = 'long' if s_['dir'] == 'bull' else 'short'
            if s_.get('fvg'): marks.append(('zone', (s_['fvg']['lo'], s_['fvg']['hi']), c, f'{d} zone (15m gap)'))
            marks.append(('line', s_['sweep']['extreme'], '#7b3294', f'{d} sweep extreme'))
            if s_.get('stop'): marks.append(('line', s_['stop'], '#000000', f'{d} stop'))
            for j, tp in enumerate(s_.get('targets') or []): marks.append(('line', tp, '#2166ac', f'{d} TP{j + 1}'))
            if s_.get('watch_break'): marks.append(('line', s_['watch_break']['level'], '#e08214', f'{d} 15m break'))
            elif s_.get('trigger_ref'): marks.append(('line', s_['trigger_ref']['price'], '#e08214', f'{d} 5m trigger'))
        lo, hi = min(r[3] for r in rows[-n:]), max(r[2] for r in rows[-n:]); span = hi - lo
        marks = [m for m in marks if (m[0] == 'line' and lo - span <= m[1] <= hi + span) or (m[0] == 'zone' and lo - span <= m[1][0] <= hi + span)]
        svg(rows[-n:], f'Kraken {key} SPOT ({pair}) — {tf} closed candles to {uk(rows[-1][0])} UK — NOT Binance perpetual', marks, os.path.join(out, f'{pair}_{tf}.svg'))
    return res


if __name__ == '__main__':
    pairs = [p.upper() for p in sys.argv[1:]][:10] or ['ETHUSD']
    out = os.path.join(HERE, '..', 'runs', f'{dt.datetime.now(UK):%Y%m%d-%H%M%S}-exchange'); os.makedirs(out, exist_ok=True)
    allres = []
    for p in pairs:
        try: allres.append(check(p, out))
        except Exception as e: allres.append(dict(pair=p, exchange='Kraken', status='DATA UNAVAILABLE', error=str(e)[:200]))
    json.dump(allres, open(os.path.join(out, 'exchange.json'), 'w'), indent=1, default=str)
    print(out)
