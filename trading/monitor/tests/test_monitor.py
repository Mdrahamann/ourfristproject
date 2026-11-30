"""Tests for the paper-alert monitor. Offline: uses the recorded fixture (Kraken spot candles, TEST DATA ONLY) and
synthetic quotes. These test the CODE (closed candles, symmetry, costs, state machine, restart, de-duplication,
no look-ahead). They say nothing about whether the strategy is profitable.

  python3 -m unittest discover -s trading/monitor/tests -v
"""
import configparser
import datetime as dt
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from binance import Blocked, closed_rows, eligible_contracts  # noqa: E402
from engine import (CONFIRMED, EXPIRED, INVALIDATED, MISSED, WATCH, Monitor, entry_gate, evaluate, net_r,  # noqa: E402
                    round_tick, state_of, step_paper, uk)
from fake_client import FakeClient  # noqa: E402
from notify import Collector  # noqa: E402
from store import Store  # noqa: E402

sys.path.insert(0, os.path.join(ROOT, '..', 'scanner'))
from scalp_original import analyse  # noqa: E402

UTC = dt.timezone.utc


def cfg():
    c = configparser.ConfigParser(); c.read(os.path.join(ROOT, 'config.ini'))
    c['alerts']['heartbeat_uk'] = '99:99'
    return c


def fixture():
    out = {}
    for tf, n in (('5m', 5), ('15m', 15), ('1h', 60)):
        with open(os.path.join(HERE, 'fixtures', f'ethusd_{n}m.json')) as fh:
            out[tf] = [tuple(r) for r in json.load(fh)['rows']]
    return out


def ts(y, mo, d, h, mi=0):
    return dt.datetime(y, mo, d, h, mi, tzinfo=UTC).timestamp()


def monitor(data, db=None, fail=False):
    fc = FakeClient(data, tick=0.01, symbol='ETHUSDT_TEST', fail=fail)
    col = Collector()
    m = Monitor(fc, Store(db or os.path.join(tempfile.mkdtemp(), 't.db')), col, cfg())
    return m, fc, col


def run_until(m, fc, t_from, t_to):
    t = t_from
    while t <= t_to:
        fc.t = t + 2; m.cycle(); t += 300


class ClosedCandles(unittest.TestCase):
    def test_forming_candle_dropped(self):
        rows = [[0, '1', '2', '0.5', '1.5', '0', 299_999], [300_000, '1', '2', '0.5', '1.5', '0', 599_999]]
        self.assertEqual(len(closed_rows(rows, 400)), 1)          # second candle closes at 599.999 s > now
        self.assertEqual(len(closed_rows(rows, 600.5)), 2)

    def test_strategy_refuses_unfinished_candle(self):
        d = fixture(); now = d['5m'][-1][0] + 100                 # last 5m candle still forming
        with self.assertRaises(AssertionError):
            evaluate('X', d['1h'][:-1], d['15m'][:-1], d['5m'], now, 0.02)

    def test_eligibility_and_tick(self):
        info = dict(symbols=[
            dict(symbol='AAAUSDT', contractType='PERPETUAL', status='TRADING', quoteAsset='USDT', underlyingType='COIN', filters=[dict(filterType='PRICE_FILTER', tickSize='0.001')]),
            dict(symbol='BBBUSDT', contractType='CURRENT_QUARTER', status='TRADING', quoteAsset='USDT', underlyingType='COIN', filters=[dict(filterType='PRICE_FILTER', tickSize='0.1')]),
            dict(symbol='CCCUSDT', contractType='PERPETUAL', status='SETTLING', quoteAsset='USDT', underlyingType='COIN', filters=[dict(filterType='PRICE_FILTER', tickSize='0.1')]),
            dict(symbol='TSLAUSDT', contractType='PERPETUAL', status='TRADING', quoteAsset='USDT', underlyingType='EQUITY', filters=[dict(filterType='PRICE_FILTER', tickSize='0.01')]),
            dict(symbol='DDDUSDC', contractType='PERPETUAL', status='TRADING', quoteAsset='USDC', underlyingType='COIN', filters=[dict(filterType='PRICE_FILTER', tickSize='0.1')])])
        self.assertEqual(eligible_contracts(info), {'AAAUSDT': dict(tick=0.001, underlying='COIN', onboard=None)})


class Symmetry(unittest.TestCase):
    def test_mirror_gives_mirrored_structure(self):
        """Flip every price (p -> C - p). Every bullish sweep/break/gap must become the mirrored bearish one."""
        rows = fixture()['15m']
        C = 2 * max(r[2] for r in rows)
        mir = [(t, C - o, C - l, C - h, C - c) for t, o, h, l, c in rows]
        a, b = analyse(rows, 2, 900), analyse(mir, 2, 900)
        flip = {'bull': 'bear', 'bear': 'bull'}
        ev_a = sorted((e['ev'], e['dir'], e['t'], round(e.get('level', 0), 6)) for e in a['events'])
        ev_b = sorted((e['ev'], flip[e['dir']], e['t'], round(C - e['level'], 6) if 'level' in e else 0) for e in b['events'])
        self.assertTrue(len(ev_a) > 20)
        self.assertEqual(ev_a, ev_b)
        fa = sorted((f['dir'], f['t'], round(f['lo'], 6), round(f['hi'], 6)) for f in a['fvgs'])
        fb = sorted((flip[f['dir']], f['t'], round(C - f['hi'], 6), round(C - f['lo'], 6)) for f in b['fvgs'])
        self.assertEqual(fa, fb)

    def test_gate_long_short_mirror(self):
        c = cfg(); now = ts(2026, 11, 24, 11)                     # Tuesday 11:00 UTC: no blackout
        long_s = dict(symbol='X', plan='scalp', dir='bull', raw_status='CONFIRMED (in entry window)', conf_t=now - 60, entry_window=300,
                      zone=(99.0, 100.0), stop=98.0, tp1=103.0, tp2=104.0)
        short_s = dict(long_s, dir='bear', zone=(100.0, 101.0), stop=102.0, tp1=97.0, tp2=96.0)
        q_long = dict(bidPrice='99.49', askPrice='99.50', time=int(now * 1000))
        q_short = dict(bidPrice='100.50', askPrice='100.51', time=int(now * 1000))
        f = dict(lastFundingRate='0.0001', nextFundingTime=int((now + 6 * 3600) * 1000))
        ok_l, fails_l, d_l = entry_gate(long_s, q_long, f, 0.01, c, now, now - 30, 0, 0)
        ok_s, fails_s, d_s = entry_gate(short_s, q_short, f, 0.01, c, now, now - 30, 0, 0)
        self.assertTrue(ok_l, fails_l); self.assertTrue(ok_s, fails_s)
        self.assertAlmostEqual(d_l['net_r'], d_s['net_r'], delta=0.05)


class CostsAndGate(unittest.TestCase):
    def setUp(self):
        self.c = cfg(); self.now = ts(2026, 11, 24, 11)
        self.s = dict(symbol='X', plan='scalp', dir='bull', raw_status='CONFIRMED (in entry window)', conf_t=self.now - 60, entry_window=300,
                      zone=(99.0, 100.0), stop=98.0, tp1=103.0, tp2=104.0)
        self.f = dict(lastFundingRate='0.0001', nextFundingTime=int((self.now + 6 * 3600) * 1000))

    def q(self, bid, ask, age=0):
        return dict(bidPrice=str(bid), askPrice=str(ask), time=int((self.now - age) * 1000))

    def gate(self, s=None, q=None, **kw):
        a = dict(last5=self.now - 30, same=0, losses=0); a.update(kw)
        return entry_gate(s or self.s, q or self.q(99.49, 99.5), self.f, 0.01, self.c, self.now, a['last5'], a['same'], a['losses'])

    def test_net_r_formula(self):
        r = net_r(True, 100, 104, 98, 0.0007, 0.0005, 0.0007)
        self.assertAlmostEqual(r, (104 * 0.9995 - 100 * 1.0007) / (100 * 1.0007 - 98 * 0.9993), places=9)
        self.assertLess(r, 2.0)                                     # costs make a gross 2R trade fall short of 2R net

    def test_pass_and_each_failure(self):
        self.assertTrue(self.gate()[0])
        self.assertIn('spread', ' '.join(self.gate(q=self.q(99.4, 99.5))[1]))
        self.assertIn('quote too old', ' '.join(self.gate(q=self.q(99.49, 99.5, age=60))[1]))
        self.assertIn('outside entry range', ' '.join(self.gate(q=self.q(100.89, 100.9))[1]))
        self.assertIn('candles stale', ' '.join(self.gate(last5=self.now - 3600)[1]))
        self.assertIn('entry window passed', ' '.join(self.gate(s=dict(self.s, conf_t=self.now - 400))[1]))
        self.assertIn('net R', ' '.join(self.gate(s=dict(self.s, tp2=101.0, tp1=101.0))[1]))
        self.assertIn('session stop', ' '.join(self.gate(losses=2)[1]))
        self.assertIn('already open', ' '.join(self.gate(same=1)[1]))
        self.assertIn('not confirmed', ' '.join(self.gate(s=dict(self.s, raw_status='WAIT FOR TRIGGER'))[1]))

    def test_funding_blackout(self):
        now = ts(2026, 11, 24, 7, 55)                               # 5 min before 08:00 UTC funding
        ok, fails, _ = entry_gate(dict(self.s, conf_t=now - 60), dict(bidPrice='99.49', askPrice='99.5', time=int(now * 1000)), self.f, 0.01, self.c, now, now - 30, 0, 0)
        self.assertFalse(ok); self.assertTrue(any('funding blackout' in x for x in fails))

    def test_tick_rounding_is_conservative(self):
        self.assertEqual(round_tick(98.017, 0.01, 'down'), 98.01)   # long stop further away
        self.assertEqual(round_tick(101.983, 0.01, 'up'), 101.99)   # short stop further away
        self.assertEqual(round_tick(98.01, 0.01, 'down'), 98.01)    # exact values unchanged


class StateMachine(unittest.TestCase):
    def test_mapping(self):
        self.assertEqual(state_of('WAIT FOR TRIGGER'), WATCH)
        self.assertEqual(state_of('WAIT FOR TRIGGER (in zone)'), WATCH)
        self.assertEqual(state_of('CONFIRMED (in entry window)'), CONFIRMED)
        self.assertEqual(state_of('CONFIRMED (needs pullback to worst fill)'), CONFIRMED)
        self.assertEqual(state_of('MISSED (TP1 reached before entry)'), MISSED)
        self.assertEqual(state_of('Expired'), EXPIRED)
        for s in ('Invalidated', 'Conflict', 'Conflict (opposite break)', 'Zone filled'): self.assertEqual(state_of(s), INVALIDATED)
        self.assertIsNone(state_of('Watch'))

    def test_watch_then_invalidated_dedup_restart_outage(self):
        """Fixture day Sun 29 Nov: the 1H plan produces a WATCH at 15:00 UK that is rejected at 17:00 UK."""
        d = fixture(); db = os.path.join(tempfile.mkdtemp(), 't.db')
        m, fc, col = monitor(d, db)
        run_until(m, fc, ts(2026, 11, 29, 14, 30), ts(2026, 11, 29, 15, 10))
        watch = [a for a in m.st.alerts() if a[0] == 'WATCH']
        self.assertEqual(len(watch), 1)
        n = len(m.st.alerts())
        fc.t = ts(2026, 11, 29, 15, 10) + 2; m.cycle()                 # same candle again: no duplicate processing
        self.assertEqual(len(m.st.alerts()), n)
        m2, fc2, col2 = monitor(d, db)                                  # restart on the same database
        fc2.t = ts(2026, 11, 29, 15, 15) + 2; m2.cycle()
        self.assertEqual(len([a for a in m2.st.alerts() if a[0] == 'WATCH']), 1)
        self.assertEqual(col2.sent, [])                                 # nothing re-sent after the restart
        fc2.t = ts(2026, 11, 29, 18, 0) + 2; m2.cycle()                 # 2h45 outage: catch up in one cycle
        kinds = [a[0] for a in m2.st.alerts()]
        self.assertIn('INVALIDATED', kinds)
        self.assertNotIn('ENTRY', kinds)                                # an old signal is never sent as a fresh entry


class DataProblems(unittest.TestCase):
    def test_stale_candles_skip_evaluation(self):
        d = fixture(); end = d['5m'][-1][0] + 300
        m, fc, col = monitor(d)
        fc.t = end + 3600                                               # exchange "stopped" an hour ago
        res = m.cycle()
        self.assertEqual(res['evaluated'], 0); self.assertTrue(res['stale'])

    def test_failure_and_recovery_alert_once(self):
        d = fixture(); m, fc, col = monitor(d, fail=True)
        fc.t = d['5m'][-1][0] + 302; m.cycle(); m.cycle()
        self.assertEqual([a[0] for a in m.st.alerts()], ['DATA_FAILED'])
        fc.fail = False; m.cycle()
        self.assertEqual([a[0] for a in m.st.alerts()], ['DATA_FAILED', 'DATA_RECOVERED'])

    def test_blocked_stops(self):
        d = fixture(); m, fc, col = monitor(d)

        def blocked(): raise Blocked('HTTP 451 from /fapi/v1/exchangeInfo: restricted location')
        fc.exchange_info = blocked; fc.t = d['5m'][-1][0] + 302
        with self.assertRaises(Blocked): m.cycle()
        self.assertEqual([a[0] for a in m.st.alerts()], ['BLOCKED'])

    def test_pause_suppresses_delivery(self):
        d = fixture(); m, fc, col = monitor(d, fail=True)
        m.st.put('paused', True)
        fc.t = d['5m'][-1][0] + 302; m.cycle()
        self.assertEqual(col.sent, [])
        self.assertEqual(m.st.alerts()[0][5], 1)                         # recorded as suppressed


class Paper(unittest.TestCase):
    def test_long_tp1_then_breakeven(self):
        p = dict(dir='bull', entry=100.0, stop=98.0, tp1=103.0, tp2=106.0, opened=0, half_done=0)
        r = step_paper(p, [(0, 100, 103.5, 99.5, 103), (300, 103, 103.2, 99.9, 100)], cfg())
        self.assertEqual(r['state'], 'CLOSED_BE'); self.assertGreater(r['r_net'], 0.6); self.assertLess(r['r_net'], 0.75)

    def test_short_mirror_and_stop_first(self):
        p = dict(dir='bear', entry=100.0, stop=102.0, tp1=97.0, tp2=94.0, opened=0, half_done=0)
        r = step_paper(p, [(0, 100, 102.5, 96.5, 100)], cfg())          # same candle hits stop and TP1: stop counts
        self.assertEqual(r['state'], 'CLOSED_STOP'); self.assertAlmostEqual(r['r_net'], -1.0, places=3)   # R unit includes stop costs


class EntryPath(unittest.TestCase):
    def test_entry_alert_and_paper_trade_once(self):
        """Confirmed setup + fresh in-range quote -> one ENTRY alert and one paper trade; repeating does nothing."""
        d = fixture(); T = ts(2026, 11, 28, 11, 0)                      # Saturday 11:00 UTC: no blackout window
        m, fc, col = monitor(d); fc.t = T + 2
        px = [r for r in d['5m'] if r[0] + 300 <= fc.t][-1][4]           # synthetic quote is built from this close
        s = dict(symbol='ETHUSDT_TEST', plan='scalp', dir='bull', key='ETHUSDT_TEST|scalp|bull|1', sweep_t=1,
                 raw_status='CONFIRMED (in entry window)', reason=None, group='main (1H aligned)', bias_1h='bull', bias_ctx='bull',
                 setup_tf='15m', conf_tf='5m', entry_window=300, zone=(px - 2, px + 1), stop=px - 10, tp1=px + 25, tp2=px + 30,
                 worst_fill=None, expiry=T + 3600, sweep_extreme=px - 9, trigger=px - 0.5, trigger_known=T - 600,
                 conf_close=px, conf_t=T)
        k = {'5m': [r for r in d['5m'] if r[0] + 300 <= fc.t]}
        m.st.save_setup(s, CONFIRMED, fc.t)
        self.assertTrue(m.try_entry(s, k, 0.01, fc.t))
        self.assertFalse(m.try_entry(s, k, 0.01, fc.t))                  # de-duplicated
        self.assertEqual(len(col.sent), 1); self.assertIn('ENTRY CONDITIONS MET', col.sent[0])
        self.assertIn('Quote timestamp: bid', col.sent[0]); self.assertIn('NEWS UNVERIFIED', col.sent[0])
        self.assertEqual(len(m.st.open_papers()), 1)


class Time(unittest.TestCase):
    def test_london_dst(self):
        self.assertEqual(uk(ts(2026, 7, 1, 12), '%H:%M'), '13:00')      # BST
        self.assertEqual(uk(ts(2026, 12, 1, 12), '%H:%M'), '12:00')     # GMT


class NoLookahead(unittest.TestCase):
    def test_state_identical_with_future_removed(self):
        d = fixture(); T = ts(2026, 11, 29, 15, 30)
        m1, f1, _ = monitor(d); run_until(m1, f1, T - 3600, T)
        cut = {tf: [r for r in rows if r[0] + {'5m': 300, '15m': 900, '1h': 3600}[tf] <= T + 2] for tf, rows in d.items()}
        m2, f2, _ = monitor(cut); run_until(m2, f2, T - 3600, T)
        s1 = sorted((s['key'], s['state']) for s in m1.st.active_setups())
        s2 = sorted((s['key'], s['state']) for s in m2.st.active_setups())
        self.assertTrue(s1, 'expected a live setup at the checkpoint')
        self.assertEqual(s1, s2)


if __name__ == '__main__':
    unittest.main()
