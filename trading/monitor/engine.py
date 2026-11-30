"""Monitor engine: candle cache -> unchanged strategy code -> setup state machine -> entry gate -> alerts + paper trades.

Strategy code is REUSED, not rewritten:
  * Original scalp (15m setup, 5m confirmation): trading/scanner/scalp_original.py + scalp_status.py
  * Separate 1H plan (1H setup, 15m confirmation): trading/scanner/plans.py find_setups('B', ...)
This file only maps their results to WATCH -> CONFIRMED -> EXPIRED / INVALIDATED / MISSED and applies the
entry gate before an ENTRY CONDITIONS MET alert. Alerts only; no orders. Paper outcomes are simulated.
"""
import datetime as dt
import logging
import math
import os
import sys
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'scanner'))
from scalp_original import htf_context, scalp_sequences, swings  # noqa: E402
from scalp_status import label as scalp_label, ts as uk_str_to_ts  # noqa: E402
from plans import find_setups  # noqa: E402
from smc_core import worst_fill  # noqa: E402
from binance import Blocked, DataError, INTERVAL_SEC, eligible_contracts  # noqa: E402

UK, NY = ZoneInfo('Europe/London'), ZoneInfo('America/New_York')
log = logging.getLogger('monitor.engine')

WATCH, CONFIRMED, EXPIRED, INVALIDATED, MISSED = 'WATCH', 'CONFIRMED', 'EXPIRED', 'INVALIDATED', 'MISSED'
ACTIVE = (WATCH, CONFIRMED)
REJECTED = ('Fails 2:1 net', 'Stop too tight', 'Stop too tight (<0.3%)', 'No untaken target', 'Bad stop', 'Watch')


def state_of(raw):
    """Map the reused code's status label to the monitor state (None = not worth tracking / no change)."""
    if raw in ('WAIT FOR TRIGGER', 'WAIT FOR TRIGGER (in zone)'): return WATCH
    if raw.startswith('CONFIRMED'): return CONFIRMED
    if raw.startswith('MISSED'): return MISSED
    if raw == 'Expired': return EXPIRED
    if raw in ('Invalidated', 'Conflict', 'Conflict (opposite break)', 'Zone filled'): return INVALIDATED
    return None


def uk(t, fmt='%a %d %b %H:%M'):
    return dt.datetime.fromtimestamp(t, UK).strftime(fmt) if t else '—'


def resample(rows, src, dst, now):
    out, cur, key = [], [], None
    for r in rows:
        k = r[0] - r[0] % dst
        if k != key:
            if cur and len(cur) == dst // src: out.append((key, cur[0][1], max(x[2] for x in cur), min(x[3] for x in cur), cur[-1][4]))
            cur, key = [], k
        cur.append(r)
    if cur and len(cur) == dst // src and key + dst <= now:
        out.append((key, cur[0][1], max(x[2] for x in cur), min(x[3] for x in cur), cur[-1][4]))
    return out


def round_tick(x, tick, mode):
    if x is None or not tick: return x
    n = x / tick
    n = math.floor(n + 1e-9) if mode == 'down' else math.ceil(n - 1e-9) if mode == 'up' else round(n)
    return round(n * tick, 12)


# ------------------------------------------------------------------ strategy evaluation (reused code)
def evaluate(symbol, h1, m15, m5, now, spread_pct, keep_scalp=(), assumed_costs=(0.0007, 0.0005, 0.0007)):
    """Run both unchanged strategies on CLOSED candles only (every row must have closed by `now`).
    Returns (bias, [normalized setups])."""
    for rows, sec in ((h1, 3600), (m15, 900), (m5, 300)):
        assert not rows or rows[-1][0] + sec <= now, 'unfinished candle passed to strategy code'
    h4 = resample(h1, 3600, 14400, now)
    b1, b4 = htf_context(h1, 3, 3600)['bias'], htf_context(h4, 2, 14400)['bias']
    out = []
    # Original scalp: 15m setup, 5m confirmation
    seqs = scalp_sequences(m15, m5, h1, b1, spread_pct, now, keep=set(keep_scalp))
    sw15 = swings(m15, 2, 900)
    for s in seqs:
        scalp_label(s, m5, m15, h1, sw15, now)
        f = s.get('fvg')
        t_sweep = uk_str_to_ts(s['sweep']['bar'], now)
        n = dict(symbol=symbol, plan='scalp', dir=s['dir'], key=f"{symbol}|scalp|{s['dir']}|{t_sweep}", sweep_t=t_sweep,
                 raw_status=s['plan_status'], reason=s.get('block'), group=s.get('group', ''), bias_1h=b1, bias_ctx=b1,
                 setup_tf='15m', conf_tf='5m', entry_window=300,
                 zone=(f['lo'], f['hi']) if f else None, stop=s.get('stop'),
                 tp1=(s.get('targets') or [None])[0], tp2=(s.get('targets') or [None, None])[-1] if s.get('targets') else None,
                 worst_fill=s.get('worst_fill'), expiry=s.get('t_expiry'), sweep_extreme=s['sweep']['extreme'],
                 trigger=(s['trigger_ref'] or {}).get('price') if s.get('trigger_ref') else None,
                 trigger_known=uk_str_to_ts((s.get('trigger_ref') or {}).get('known_at'), now) if s.get('trigger_ref') else None,
                 conf_close=(s.get('confirm5m') or {}).get('close'), conf_t=s.get('t_conf'))
        out.append(n)
    # Separate 1H plan: 1H setup, 15m confirmation (4H context)
    for r in find_setups('B', h1, m15, b4, m15[-1][4], assumed_costs, now):
        zone = r.get('zone')
        n = dict(symbol=symbol, plan='1h', dir=r['dir'], key=f"{symbol}|1h|{r['dir']}|{r['sweep']['t']}", sweep_t=r['sweep']['t'],
                 raw_status=r['status'], reason=(', '.join(r.get('missing') or []) or None), group=r.get('group', ''), bias_1h=b1, bias_ctx=b4,
                 setup_tf='1H', conf_tf='15m', entry_window=900, zone=tuple(zone) if zone else None, stop=r.get('stop'),
                 tp1=r.get('tp1'), tp2=r.get('tp2'), worst_fill=r.get('worst_fill'), expiry=r.get('expiry'),
                 sweep_extreme=r['sweep']['extreme'],
                 trigger=(r.get('conf_ref') or {}).get('price'), trigger_known=(r.get('conf_ref') or {}).get('known_at'),
                 conf_close=(r.get('conf') or {}).get('close'), conf_t=(r.get('conf') or {}).get('t'))
        if r['status'] == 'Conflict (opposite break)' and r.get('conflict'): n['reason'] = f"opposite 1H {r['conflict']['ev']} at {uk(r['conflict']['t'])}"
        elif r['status'] == 'Zone filled': n['reason'] = 'the 1H price gap filled before a 15m confirmation'
        elif r['status'] == 'Invalidated': n['reason'] = f"1H close beyond the sweep extreme {r['sweep']['extreme']:.6g}"
        elif r['status'].startswith('MISSED'): n['reason'] = r['status']
        out.append(n)
    return dict(h1=b1, h4=b4), out


# ------------------------------------------------------------------ costs, entry gate
def costs(cfg, funding_pct=0.0):
    c = cfg['costs']
    fund = abs(funding_pct) / 100
    return (c.getfloat('taker_fee') + c.getfloat('slippage') + fund, c.getfloat('exit_fee'), c.getfloat('exit_fee') + c.getfloat('slippage'))


def net_r(bull, entry, tp, stop, ce, ctp, cs):
    if bull: return (tp * (1 - ctp) - entry * (1 + ce)) / (entry * (1 + ce) - stop * (1 - cs))
    return (entry * (1 - ce) - tp * (1 + ctp)) / (stop * (1 + cs) - entry * (1 - ce))


def in_blackout(now, cfg):
    e = cfg['entry']
    u = dt.datetime.fromtimestamp(now, dt.timezone.utc)
    mins = u.hour * 60 + u.minute + u.second / 60
    for fh in (0, 8, 16):                                  # N2: Binance funding at 00:00/08:00/16:00 UTC
        d = (mins - fh * 60 + 720) % 1440 - 720
        if -e.getfloat('funding_blackout_before_min') <= d < e.getfloat('funding_blackout_after_min'):
            return f'funding blackout ({fh:02d}:00 UTC)'
    ukt = dt.datetime.fromtimestamp(now, UK)
    for win in [w.strip() for w in e.get('fixed_blackouts_uk', '').split(',') if w.strip()]:
        a, b = win.split('-')
        if a <= ukt.strftime('%H:%M') < b: return f'fixed blackout {win} UK'
    if e.getboolean('us_open_blackout'):
        ny = dt.datetime.fromtimestamp(now, NY)
        if ny.weekday() < 5 and 9 * 60 + 15 <= ny.hour * 60 + ny.minute < 9 * 60 + 45: return 'US-open blackout (09:15–09:45 New York)'
    return None


def entry_gate(s, quote, funding, tick, cfg, now, last5_close_t, n_open_same_dir, losses_today):
    """All checks before ENTRY CONDITIONS MET. Returns (ok, [failed reasons], details)."""
    e, fails = cfg['entry'], []
    bull = s['dir'] == 'bull'
    det = {}
    if state_of(s['raw_status']) != CONFIRMED: fails.append(f"not confirmed ({s['raw_status']})")
    if not s.get('conf_t') or now >= s['conf_t'] + s['entry_window']: fails.append('entry window passed')
    if now - last5_close_t > 2 * 300 + 30: fails.append(f'candles stale (last 5m close {uk(last5_close_t)})')
    if not quote: fails.append('no quote'); return False, fails, det
    bid, ask = float(quote['bidPrice']), float(quote['askPrice'])
    qt = int(quote.get('time') or 0) / 1000
    det.update(bid=bid, ask=ask, quote_t=qt, quote_age=round(now - qt, 1) if qt else None)
    if not qt or now - qt > e.getfloat('max_quote_age_seconds'): fails.append(f"quote too old ({det['quote_age']} s)")
    mid = (bid + ask) / 2
    spread = (ask - bid) / mid * 100 if mid else 99
    det['spread_pct'] = round(spread, 4)
    if spread > e.getfloat('max_spread_pct'): fails.append(f'spread {spread:.3f}% > {e.get("max_spread_pct")}%')
    fr = float(funding.get('lastFundingRate', 0)) * 100 if funding else 0.0
    det['funding_pct'] = round(fr, 4)
    if abs(fr) > e.getfloat('max_abs_funding_pct'): fails.append(f'funding {fr:+.3f}% beyond ±{e.get("max_abs_funding_pct")}%')
    nft = int(funding.get('nextFundingTime', 0)) / 1000 if funding else 0
    in_hold = nft and nft - now < cfg['costs'].getfloat('funding_hold_hours') * 3600
    ce, ctp, cs = costs(cfg, fr if in_hold else 0.0)
    det['costs'] = dict(entry=ce, tp_exit=ctp, stop_exit=cs, funding_included=bool(in_hold))
    bo = in_blackout(now, cfg)
    if bo: fails.append(bo)
    if losses_today >= e.getint('max_paper_losses_per_day'): fails.append(f'session stop: {losses_today} paper losses today')
    if e.getboolean('one_open_per_direction') and n_open_same_dir: fails.append('a paper position in this direction is already open')
    stop = round_tick(s.get('stop'), tick, 'down' if bull else 'up')
    tp1 = round_tick(s.get('tp1'), tick, 'down' if bull else 'up')
    tp2 = round_tick(s.get('tp2'), tick, 'down' if bull else 'up')
    if not (stop and tp1 and tp2 and s.get('zone')):
        fails.append('no chart-based stop/target'); return False, fails, det
    entry = ask if bull else bid
    W = worst_fill(s['dir'], tp2, stop, ce, ctp, cs, e.getfloat('min_net_r'))
    W = round_tick(W, tick, 'down' if bull else 'up')
    lo, hi = s['zone']
    rng = (round_tick(lo, tick, 'up'), W) if bull else (W, round_tick(hi, tick, 'down'))
    det.update(entry=entry, stop=stop, tp1=tp1, tp2=tp2, range=rng)
    if (bull and stop >= entry) or (not bull and stop <= entry): fails.append('stop on the wrong side of the quote')
    elif abs(entry - stop) / entry * 100 < e.getfloat('min_stop_pct'): fails.append(f"stop {abs(entry - stop) / entry * 100:.2f}% < {e.get('min_stop_pct')}% (SL3)")
    if (bull and entry >= tp1) or (not bull and entry <= tp1): fails.append('TP1 already reached at the quote')
    if not (rng[0] <= entry <= rng[1]): fails.append(f"quote {entry} outside entry range {rng[0]}–{rng[1]}")
    r = net_r(bull, entry, tp2, stop, ce, ctp, cs)
    det['net_r'] = round(r, 2)
    if r < e.getfloat('min_net_r'): fails.append(f"net R {r:.2f} < {e.get('min_net_r')}")
    return not fails, fails, det


# ------------------------------------------------------------------ paper trades (simulated, never assumed real)
def step_paper(p, candles, cfg):
    """Advance one open paper trade through 5m candles that OPENED after its entry. 50% at TP1 then stop to
    break-even (T3); stop checked first inside a candle (conservative). Returns dict of updates or None."""
    bull = p['dir'] == 'bull'
    ce, ctp, cs = costs(cfg)
    unit = (p['entry'] * (1 + ce) - p['stop'] * (1 - cs)) if bull else (p['stop'] * (1 + cs) - p['entry'] * (1 - ce))

    def leg(px, exit_cost):
        return ((px * (1 - exit_cost) - p['entry'] * (1 + ce)) if bull else (p['entry'] * (1 - ce) - px * (1 + exit_cost))) / unit
    half, stop, banked = p['half_done'], p['stop'], 0.0
    if half: stop, banked = p['entry'], 0.5 * leg(p['tp1'], ctp)
    for t, o, h, l, c in candles:
        if t < p['opened']: continue
        hit_stop = (l <= stop) if bull else (h >= stop)
        if hit_stop:
            r = banked + (0.5 if half else 1.0) * leg(stop, cs)
            return dict(state='CLOSED_BE' if half else 'CLOSED_STOP', r_net=round(r, 3), closed=t + 300)
        if not half and ((h >= p['tp1']) if bull else (l <= p['tp1'])):
            half, stop, banked = 1, p['entry'], 0.5 * leg(p['tp1'], ctp)
        if half and ((h >= p['tp2']) if bull else (l <= p['tp2'])):
            return dict(state='CLOSED_TP2', r_net=round(banked + 0.5 * leg(p['tp2'], ctp), 3), closed=t + 300, half_done=1)
    return dict(half_done=half) if half != p['half_done'] else None


# ------------------------------------------------------------------ alert text
def fmt(x):
    return '—' if x is None else f'{x:.6g}'


def format_alert(kind, s, det=None, extra=None):
    det = det or {}
    bull = s['dir'] == 'bull'
    side = 'LONG' if bull else 'SHORT'
    ct = ' (countertrend, half risk)' if 'counter' in (s.get('group') or '') else ''
    status = {'WATCH': 'WATCH', 'ENTRY': 'ENTRY CONDITIONS MET', 'CONFIRMED_NOT_ENTERABLE': 'CONFIRMED – NOT ENTERABLE',
              'INVALIDATED': 'INVALIDATED', 'EXPIRED': 'EXPIRED', 'MISSED': 'MISSED'}[kind]
    if kind in ('INVALIDATED', 'EXPIRED', 'MISSED', 'CONFIRMED_NOT_ENTERABLE') and extra: status += f' – {extra}'
    zone = s.get('zone')
    if s.get('conf_t'):
        conf = f"{s['conf_tf']} candle closed at {fmt(s.get('conf_close'))}, {uk(s['conf_t'])} UK"
    elif kind in ('INVALIDATED', 'EXPIRED', 'MISSED'):
        conf = f"none ({s['conf_tf']} confirmation never closed)"
    else:
        lvl = s.get('trigger')
        need = (f"not yet. Next: price must trade into {fmt(zone[0])}–{fmt(zone[1])}, then a {s['conf_tf']} candle must close "
                f"{'above' if bull else 'below'} {fmt(lvl)} (last confirmed {s['conf_tf']} swing {'high' if bull else 'low'}, known {uk(s.get('trigger_known'))})"
                if zone and lvl else 'not yet (the confirmation swing level is not known yet)')
        if zone and lvl and s.get('worst_fill') and ((bull and lvl > s['worst_fill']) or (not bull and lvl < s['worst_fill'])):
            need += '; that level is beyond the max entry, so a new swing must form inside the range first'
        conf = need
    rng = det.get('range') or ((zone[0], s.get('worst_fill')) if bull else (s.get('worst_fill'), zone[1])) if zone else None
    if rng and (rng[0] is None or rng[1] is None or rng[0] > rng[1]): rng = None   # 2:1 not reachable anywhere in the zone
    rr = (f"{det['net_r']} at quote {fmt(det.get('entry'))} (est. costs)" if 'net_r' in det else
          '—' if kind in ('INVALIDATED', 'EXPIRED', 'MISSED') or not rng else 'min 2.0 inside the entry range (est. costs)')
    q = (f"bid {fmt(det['bid'])} / ask {fmt(det['ask'])} at {uk(det['quote_t'], '%H:%M:%S')} UK ({det['quote_age']} s old)"
         if det.get('quote_t') else 'not fetched (only fetched for entry checks)')
    lines = [f"{s['symbol']} | {side} | PAPER", f'Status: {status}',
             f"1H bias: {s.get('bias_1h') or '—'}" + (f" (4H {s['bias_ctx']})" if s['plan'] == '1h' else '') + ct,
             f"Setup timeframe: {s['setup_tf']} ({'original scalp' if s['plan'] == 'scalp' else 'separate 1H plan'})",
             f'Confirmation: {conf}', f"Acceptable entry: {fmt(rng[0])}–{fmt(rng[1])}" if rng else 'Acceptable entry: none (2:1 not reachable in the zone)',
             f"Stop: {fmt(det.get('stop', s.get('stop')))}", f"TP1 / TP2: {fmt(det.get('tp1', s.get('tp1')))} / {fmt(det.get('tp2', s.get('tp2')))}",
             f'Net R:R: {rr}',
             f"Expires / cancel if: " + (f"entry window closes {uk(s['conf_t'] + s['entry_window'], '%H:%M')} UK; " if s.get('conf_t') else '')
             + f"{uk(s.get('expiry'))} UK; {s['setup_tf']} close beyond {fmt(s.get('sweep_extreme'))}, TP1 before entry, or price through the zone",
             f'Quote timestamp: {q}', 'News status: NEWS UNVERIFIED']
    return '\n'.join(lines)


# ------------------------------------------------------------------ the monitor
class Monitor:
    def __init__(self, client, store, notifier, cfg, clock=None):
        self.c, self.st, self.n, self.cfg = client, store, notifier, cfg
        self.clock = clock or client.now

    # ---- alerts
    def alert(self, dedupe, kind, symbol, text, now):
        paused = bool(self.st.get('paused', False))
        if not self.st.record_alert(dedupe, kind, symbol, text, now, suppressed=paused):
            return False                                   # duplicate: already sent (or suppressed) before
        if paused:
            log.info('PAUSED, alert not sent: %s %s', kind, symbol); return True
        err = self.n.send(text)
        self.st.mark_sent(dedupe, now, err)
        return True

    # ---- universe (top N by 24h quote volume; refreshed hourly)
    def universe(self, now):
        u = self.st.get('universe')
        if u and now - u['t'] < self.cfg['universe'].getint('refresh_minutes') * 60:
            return u
        elig = eligible_contracts(self.c.exchange_info(), self.cfg['universe'].getboolean('crypto_only'))
        vols = sorted(((float(t['quoteVolume']), t['symbol']) for t in self.c.tickers_24h() if t['symbol'] in elig), reverse=True)
        top = [s for v, s in vols if v >= self.cfg['universe'].getfloat('min_quote_volume_usd')][:self.cfg['universe'].getint('top_n')]
        u = dict(t=now, symbols=top, ticks={s: elig[s]['tick'] for s in elig}, n_eligible=len(elig))
        self.st.put('universe', u)
        log.info('universe refreshed: %d eligible, monitoring top %d', len(elig), len(top))
        return u

    # ---- candles (REST: full history once, then incremental from the last cached candle)
    def update_candles(self, sym, now):
        d = self.cfg['data']
        out = {}
        for tf, keep in (('5m', d.getint('history_5m')), ('15m', d.getint('history_15m')), ('1h', d.getint('history_1h'))):
            sec = INTERVAL_SEC[tf]
            cached = self.st.candles(sym, tf, keep)
            if not cached or cached[-1][0] + 2 * sec <= now:   # a newer closed candle is expected
                start = cached[-1][0] + sec if cached else None
                need = keep if not cached else min(1000, int((now - start) // sec) + 2)
                rows = self.c.klines(sym, tf, limit=min(need, 1000), start_time=start)
                if rows:
                    self.st.add_candles(sym, tf, rows, keep)
                    cached = self.st.candles(sym, tf, keep)
            out[tf] = [r for r in cached if r[0] + sec <= now]
        return out

    # ---- one cycle (call just after a 5m candle closes)
    def cycle(self):
        now = self.clock()
        try:
            if hasattr(self.c, 'server_time'): self.c.server_time(); now = self.clock()
            u = self.universe(now)
            quotes = self.c.book_tickers()
        except Blocked as e:
            self.alert(f'blocked:{str(e)[:80]}', 'BLOCKED', '-', f'DATA BLOCKED – monitor stopped\n{e}\nBinance refuses this network/location. '
                       'Retrying will not help; run the monitor where Binance public data is legally accessible.', now)
            raise
        except DataError as e:
            self.data_status(False, str(e), now); return dict(ok=False, error=str(e))
        tracked = {s['symbol'] for s in self.st.active_setups()} | {p['symbol'] for p in self.st.open_papers()}
        symbols = list(dict.fromkeys(u['symbols'] + sorted(tracked)))
        done, failed, stale, alerts = 0, [], [], 0
        for sym in symbols:
            try:
                k = self.update_candles(sym, now)
            except Blocked:
                raise
            except DataError as e:
                failed.append(sym); log.warning('%s candles failed: %s', sym, e); continue
            m5 = k['5m']
            if len(m5) < 50 or len(k['15m']) < 50 or len(k['1h']) < 100:
                stale.append(f'{sym}: not enough history'); continue
            if now - (m5[-1][0] + 300) > 2 * 300 + 30:
                stale.append(f'{sym}: last 5m close {uk(m5[-1][0] + 300)}'); continue
            self.paper_step(sym, m5, now)
            if self.st.get(f'last_eval:{sym}') == m5[-1][0]:
                continue                                    # this 5m close was already processed
            alerts += self.process(sym, k, quotes.get(sym), u['ticks'].get(sym), now)
            self.st.put(f'last_eval:{sym}', m5[-1][0])
            done += 1
        ok = len(failed) <= len(symbols) // 2
        self.data_status(ok, f'{len(failed)} of {len(symbols)} symbols failed: {", ".join(failed[:8])}', now)
        self.st.put('health', dict(last_cycle=now, ok=ok, monitored=len(symbols), evaluated=done, failed=failed, stale=stale[:20],
                                   active=len(self.st.active_setups()), open_paper=len(self.st.open_papers()), alerts=alerts))
        self.heartbeat(now)
        return dict(ok=ok, monitored=len(symbols), evaluated=done, failed=failed, stale=stale, alerts=alerts)

    def data_status(self, ok, msg, now):
        was = self.st.get('data_ok', True)
        if ok and not was:
            self.alert(f'datarec:{int(now)}', 'DATA_RECOVERED', '-', f'DATA RECOVERED – monitoring resumed at {uk(now)} UK', now)
        if not ok and was:
            self.alert(f'datafail:{int(now)}', 'DATA_FAILED', '-', f'DATA FAILED at {uk(now)} UK\n{msg[:300]}\nNo entry alerts until data recovers.', now)
        self.st.put('data_ok', ok)

    def heartbeat(self, now):
        hh = self.cfg['alerts'].get('heartbeat_uk', '08:00')
        ukt = dt.datetime.fromtimestamp(now, UK)
        if ukt.strftime('%H:%M') < hh or self.st.get('heartbeat_day') == ukt.strftime('%Y-%m-%d'): return
        h = self.st.get('health', {})
        ps = ', '.join(f'{s}: {n} ({r}R)' for s, n, r in self.st.paper_summary()) or 'none'
        txt = (f"HEARTBEAT {ukt:%a %d %b %H:%M} UK – monitor running\nMonitored {h.get('monitored')}, active setups {h.get('active')}, "
               f"open paper {h.get('open_paper')}\nData: {'OK' if self.st.get('data_ok', True) else 'FAILING'}; paused: {bool(self.st.get('paused', False))}\n"
               f'Paper trades (simulated): {ps}')
        self.alert(f"heartbeat:{ukt:%Y-%m-%d}", 'HEARTBEAT', '-', txt, now)
        self.st.put('heartbeat_day', ukt.strftime('%Y-%m-%d'))

    # ---- strategy + state machine for one symbol
    def process(self, sym, k, quote, tick, now):
        act = {s['key']: s for s in self.st.active_setups(sym)}
        keep = [s['data']['sweep_t'] for s in act.values() if s['plan'] == 'scalp']
        spread = None
        if quote:
            b, a = float(quote['bidPrice']), float(quote['askPrice'])
            spread = (a - b) / ((a + b) / 2) * 100 if a + b else None
        hs = (spread or 0.02) / 200
        assumed = (self.cfg['costs'].getfloat('taker_fee') + hs + self.cfg['costs'].getfloat('slippage'),
                   self.cfg['costs'].getfloat('exit_fee') + hs, self.cfg['costs'].getfloat('exit_fee') + hs + self.cfg['costs'].getfloat('slippage'))
        _, res = evaluate(sym, k['1h'], k['15m'], k['5m'], now, spread if spread is not None else 0.02, keep, assumed)
        n_alerts, seen = 0, set()
        for s in res:
            if s['key'] in seen: continue
            seen.add(s['key'])
            new = state_of(s['raw_status'])
            old = act.get(s['key'])
            if old is None:
                if new not in ACTIVE: continue              # never shown: nothing to cancel
                if new == WATCH and not self.cfg['alerts'].getboolean('watch_alerts'):
                    self.st.save_setup(s, new, now); continue
                self.st.save_setup(s, new, now)
                if new == WATCH:
                    n_alerts += self.alert(f"{s['key']}|WATCH", 'WATCH', sym, format_alert('WATCH', s), now)
                else:
                    n_alerts += self.try_entry(s, k, tick, now)
                continue
            if new is None:
                if s['raw_status'] in REJECTED:
                    new, s['reason'] = INVALIDATED, f"rejected: {s['raw_status']}" + (f" ({s['reason']})" if s.get('reason') else '')
                else:
                    self.st.save_setup(s, old['state'], now); continue
            self.st.save_setup(s, new, now)
            if new == CONFIRMED:
                n_alerts += self.try_entry(s, k, tick, now)
            elif new not in ACTIVE:
                n_alerts += self.alert(f"{s['key']}|{new}", new, sym, format_alert(new, s, extra=s.get('reason') or s['raw_status']), now)
        for key, old in act.items():                        # tracked setup no longer produced by the strategy code
            if key not in seen:
                s = old['data']; s['raw_status'] = 'Expired'; s['reason'] = 'setup left the strategy lookback window'
                self.st.save_setup(s, EXPIRED, now)
                n_alerts += self.alert(f'{key}|EXPIRED', EXPIRED, sym, format_alert('EXPIRED', s, extra=s['reason']), now)
        return n_alerts

    def try_entry(self, s, k, tick, now):
        """Refresh the quote, run the entry gate; ENTRY alert + paper trade only if every check passes."""
        if self.st.has_paper(s['key']):
            return 0                                        # this setup already produced its entry
        try:
            quote = self.c.book_ticker(s['symbol'])
            funding = self.c.premium_index(s['symbol'])
        except (DataError, Blocked) as e:
            quote, funding = None, None; log.warning('quote refresh failed for %s: %s', s['symbol'], e)
        now = self.clock()
        day0 = dt.datetime.fromtimestamp(now, UK).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        same_dir = sum(1 for p in self.st.open_papers() if p['dir'] == s['dir'])
        ok, fails, det = entry_gate(s, quote, funding, tick, self.cfg, now, k['5m'][-1][0] + 300, same_dir, self.st.paper_losses_since(day0))
        if ok:
            self.st.open_paper(s['key'], s['symbol'], s['dir'], det['entry'], det['stop'], det['tp1'], det['tp2'], now,
                               f"quote {det['entry']} at {uk(det['quote_t'], '%H:%M:%S')} UK, est. net R {det['net_r']}")
            return self.alert(f"{s['key']}|ENTRY", 'ENTRY', s['symbol'], format_alert('ENTRY', s, det), now)
        log.info('%s confirmed but not enterable: %s', s['key'], '; '.join(fails))
        if 'entry window passed' in fails: return 0
        return self.alert(f"{s['key']}|CONFIRMED", 'CONFIRMED_NOT_ENTERABLE', s['symbol'],
                          format_alert('CONFIRMED_NOT_ENTERABLE', s, det, extra=fails[0]), now)

    def paper_step(self, sym, m5, now):
        for p in self.st.open_papers():
            if p['symbol'] != sym: continue
            last = self.st.get(f"paper_last:{p['id']}", -1)          # each candle is applied exactly once
            new = [r for r in m5 if r[0] >= p['opened'] and r[0] > last]
            if not new: continue
            upd = step_paper(p, new, self.cfg)
            if upd: self.st.update_paper(p['id'], **upd)
            self.st.put(f"paper_last:{p['id']}", new[-1][0])
