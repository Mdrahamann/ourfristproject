#!/usr/bin/env python3
"""Paper-alert monitor for Binance USD-M perpetuals. Alerts only; never places orders. Standard library only.

  python3 monitor.py run            run continuously (one cycle just after every 5m candle close)
  python3 monitor.py once           run one cycle now and exit
  python3 monitor.py health         print health; exit code 0 = healthy, 1 = not
  python3 monitor.py pause|resume   stop / restart Telegram delivery (alerts are still logged)
  python3 monitor.py test-telegram  send one test message
  python3 monitor.py paper          paper-trade summary (simulated)
  python3 monitor.py universe       list the contracts that would be monitored (needs Binance access)
  python3 monitor.py replay [--steps N] [--check]   offline replay on the test fixture (no network)
"""
import argparse
import configparser
import json
import logging
import logging.handlers
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from binance import Binance, Blocked  # noqa: E402
from engine import Monitor, uk  # noqa: E402
from notify import Collector, Telegram, load_env  # noqa: E402
from store import Store  # noqa: E402

log = logging.getLogger('monitor')


def setup(args):
    cfg = configparser.ConfigParser()
    cfg.read(args.config)
    load_env(os.path.join(HERE, '.env'))
    logdir = os.path.join(HERE, cfg['paths'].get('log_dir', 'logs'))
    os.makedirs(logdir, exist_ok=True)
    fh = logging.handlers.RotatingFileHandler(os.path.join(logdir, 'monitor.log'), maxBytes=5_000_000, backupCount=5)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s',
                        handlers=[fh, logging.StreamHandler()])
    return cfg, Store(os.path.join(HERE, cfg['paths'].get('db', 'monitor.db')))


def run(args):
    cfg, st = setup(args)
    client = Binance(cfg['data'].get('base_url'))
    mon = Monitor(client, st, Telegram(), cfg)
    delay = cfg['data'].getint('poll_delay_seconds')
    fails = 0
    while True:
        try:
            res = mon.cycle()
            log.info('cycle: %s', json.dumps({k: v for k, v in res.items() if k != 'stale'}))
            fails = 0 if res.get('ok') else fails + 1
        except Blocked as e:
            log.error('BLOCKED, stopping (no retries): %s', e); return 2
        except KeyboardInterrupt:
            return 0
        except Exception:                                   # noqa: BLE001 - keep running, but bounded
            fails += 1; log.exception('cycle crashed (%d in a row)', fails)
        if args.once: return 0 if fails == 0 else 1
        now = client.now()
        wait = (int(now // 300) + 1) * 300 + delay - now
        if fails: wait = max(wait, min(60 * 2 ** min(fails, 4), 900))   # bounded backoff while data is failing
        try:
            time.sleep(max(wait, 1))
        except KeyboardInterrupt:
            return 0


def health(args):
    cfg, st = setup(args)
    h = st.get('health') or {}
    age = time.time() - h.get('last_cycle', 0)
    ok = bool(h) and age < 15 * 60 and st.get('data_ok', True)
    print(json.dumps(dict(healthy=ok, last_cycle_uk=uk(h.get('last_cycle')), age_min=round(age / 60, 1), data_ok=st.get('data_ok', True),
                          paused=bool(st.get('paused', False)), monitored=h.get('monitored'), evaluated=h.get('evaluated'),
                          failed=h.get('failed'), active_setups=h.get('active'), open_paper=h.get('open_paper')), indent=1))
    return 0 if ok else 1


def replay(args):
    """Offline replay on the recorded fixture. Clock advances 5 minutes per step; the client only ever serves
    candles that closed before the clock. With --check, re-runs from scratch on data physically truncated at
    several checkpoints and verifies the state is identical (no future information)."""
    import configparser as cp
    from fake_client import FakeClient
    logging.basicConfig(level=logging.WARNING)
    cfg = cp.ConfigParser(); cfg.read(args.config)
    cfg['alerts']['heartbeat_uk'] = '99:99'                   # no heartbeats in replays
    fx = os.path.join(HERE, 'tests', 'fixtures')
    data = {tf: [tuple(r) for r in json.load(open(os.path.join(fx, f'ethusd_{n}m.json')))['rows']] for tf, n in (('5m', 5), ('15m', 15), ('1h', 60))}
    print('Replay fixture: Kraken XETHZUSD SPOT candles (TEST DATA ONLY, not Binance); quotes are synthetic.')

    def run_to(dat, t_end, steps_from):
        db = os.path.join(tempfile.mkdtemp(), 'replay.db')
        fc = FakeClient(dat, tick=0.01, symbol='ETHUSDT_TEST')
        col = Collector()
        mon = Monitor(fc, Store(db), col, cfg)
        snaps, alerts = {}, []
        t = steps_from
        while t <= t_end:
            fc.t = t + 2
            n0 = len(mon.st.alerts())
            mon.cycle()
            for kind, sym, text, created, sent, sup in mon.st.alerts()[n0:]:
                alerts.append(dict(kind=kind, t=created, text=text))
            snaps[t] = sorted((s['key'], s['state']) for s in mon.st.active_setups())
            t += 300
        return snaps, alerts, mon

    last = data['5m'][-1][0] + 300
    start = last - args.steps * 300
    t0 = time.time()
    snaps, alerts, mon = run_to(data, last, start)
    print(f'{args.steps} steps ({uk(start)} → {uk(last)} UK) in {time.time() - t0:.0f}s: {len(alerts)} alerts')
    for a in alerts:
        print(f"\n--- EXAMPLE ({a['kind']} at {uk(a['t'])} UK, replay of test data) ---\n{a['text']}")
    ps = mon.st.paper_summary()
    print('\nPaper trades in replay (simulated):', ps or 'none')
    if args.check:
        bad = 0
        live = [t for t in sorted(snaps) if snaps[t]]                  # moments with live setups are the real test
        cps = (live[::max(len(live) // 3, 1)][:3] + [sorted(snaps)[len(snaps) // 3]])
        for T in cps:
            cut = {tf: [r for r in rows if r[0] + {'5m': 300, '15m': 900, '1h': 3600}[tf] <= T + 2] for tf, rows in data.items()}
            s2, _, _ = run_to(cut, T, start)
            same = s2[T] == snaps[T]
            bad += not same
            print(f'no-lookahead check at {uk(T)} UK: state with data truncated at T {"==" if same else "!="} state from the full replay ({len(snaps[T])} active)')
        print('no-lookahead:', 'PASS' if not bad else f'FAIL ({bad})')
        return 0 if not bad else 1
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['run', 'once', 'health', 'pause', 'resume', 'test-telegram', 'paper', 'replay', 'universe'])
    ap.add_argument('--config', default=os.path.join(HERE, 'config.ini'))
    ap.add_argument('--steps', type=int, default=288)
    ap.add_argument('--check', action='store_true')
    args = ap.parse_args()
    args.once = args.cmd == 'once'
    if args.cmd in ('run', 'once'): return run(args)
    if args.cmd == 'health': return health(args)
    if args.cmd == 'replay': return replay(args)
    cfg, st = setup(args)
    if args.cmd in ('pause', 'resume'):
        st.put('paused', args.cmd == 'pause'); print('alerts', 'PAUSED (still logged)' if args.cmd == 'pause' else 'RESUMED'); return 0
    if args.cmd == 'test-telegram':
        err = Telegram().send('Test message from your paper-alert monitor (alerts only, no orders).')
        print('sent' if not err else f'failed: {err}'); return 0 if not err else 1
    if args.cmd == 'paper':
        for row in st.paper_summary(): print(row)
        return 0
    if args.cmd == 'universe':                               # first-run check: what will be monitored, with tick sizes
        c = Binance(cfg['data'].get('base_url'))
        try:
            c.server_time()
            u = Monitor(c, st, Telegram(), cfg).universe(c.now())
        except Blocked as e:
            print(f'BLOCKED: {e}'); return 2
        print(f"{u['n_eligible']} eligible USDT perpetuals (TRADING); monitoring top {len(u['symbols'])} by 24h quote volume:")
        for s in u['symbols']: print(f"  {s}  tick {u['ticks'][s]}")
        return 0


if __name__ == '__main__':
    sys.exit(main())
