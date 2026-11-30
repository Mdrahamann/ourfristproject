"""SQLite persistence: candle cache, setup state machine, alert de-duplication, paper trades, metadata."""
import json
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS candles (symbol TEXT, tf TEXT, t INTEGER, o REAL, h REAL, l REAL, c REAL, PRIMARY KEY (symbol, tf, t));
CREATE TABLE IF NOT EXISTS setups (key TEXT PRIMARY KEY, symbol TEXT, plan TEXT, dir TEXT, state TEXT, raw_status TEXT,
    reason TEXT, data TEXT, first_seen INTEGER, updated INTEGER, closed INTEGER);
CREATE TABLE IF NOT EXISTS alerts (id INTEGER PRIMARY KEY, dedupe TEXT UNIQUE, kind TEXT, symbol TEXT, text TEXT,
    created INTEGER, sent INTEGER, suppressed INTEGER DEFAULT 0, error TEXT);
CREATE TABLE IF NOT EXISTS paper (id INTEGER PRIMARY KEY, setup_key TEXT UNIQUE, symbol TEXT, dir TEXT, entry REAL, stop REAL,
    tp1 REAL, tp2 REAL, opened INTEGER, state TEXT, half_done INTEGER DEFAULT 0, r_net REAL, closed INTEGER, notes TEXT);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
"""
ACTIVE = ('WATCH', 'CONFIRMED')


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.executescript(SCHEMA)

    # ---- meta ----
    def get(self, k, default=None):
        r = self.db.execute('SELECT v FROM meta WHERE k=?', (k,)).fetchone()
        return json.loads(r[0]) if r else default

    def put(self, k, v):
        self.db.execute('INSERT OR REPLACE INTO meta VALUES (?, ?)', (k, json.dumps(v))); self.db.commit()

    # ---- candles ----
    def candles(self, symbol, tf, limit):
        rows = self.db.execute('SELECT t,o,h,l,c FROM candles WHERE symbol=? AND tf=? ORDER BY t DESC LIMIT ?', (symbol, tf, limit)).fetchall()
        return [tuple(r) for r in reversed(rows)]

    def add_candles(self, symbol, tf, rows, keep):
        self.db.executemany('INSERT OR REPLACE INTO candles VALUES (?,?,?,?,?,?,?)', [(symbol, tf) + tuple(r) for r in rows])
        cut = self.db.execute('SELECT t FROM candles WHERE symbol=? AND tf=? ORDER BY t DESC LIMIT 1 OFFSET ?', (symbol, tf, keep)).fetchone()
        if cut: self.db.execute('DELETE FROM candles WHERE symbol=? AND tf=? AND t<=?', (symbol, tf, cut[0]))
        self.db.commit()

    # ---- setups ----
    def setup(self, key):
        r = self.db.execute('SELECT key,symbol,plan,dir,state,raw_status,reason,data,first_seen,updated,closed FROM setups WHERE key=?', (key,)).fetchone()
        if not r: return None
        d = dict(zip(('key', 'symbol', 'plan', 'dir', 'state', 'raw_status', 'reason', 'data', 'first_seen', 'updated', 'closed'), r))
        d['data'] = json.loads(d['data']); return d

    def active_setups(self, symbol=None):
        q = 'SELECT key FROM setups WHERE state IN (?,?)' + (' AND symbol=?' if symbol else '')
        args = ACTIVE + ((symbol,) if symbol else ())
        return [self.setup(k) for (k,) in self.db.execute(q, args).fetchall()]

    def save_setup(self, s, state, now):
        old = self.setup(s['key'])
        closed = now if state not in ACTIVE else None
        self.db.execute('INSERT OR REPLACE INTO setups VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                        (s['key'], s['symbol'], s['plan'], s['dir'], state, s['raw_status'], s.get('reason'), json.dumps(s, default=str),
                         old['first_seen'] if old else now, now, closed))
        self.db.commit()

    # ---- alerts ----
    def record_alert(self, dedupe, kind, symbol, text, now, suppressed=False):
        """Returns True only the first time a dedupe key is seen (so a restart never re-sends an alert)."""
        try:
            self.db.execute('INSERT INTO alerts (dedupe, kind, symbol, text, created, suppressed) VALUES (?,?,?,?,?,?)',
                            (dedupe, kind, symbol, text, now, int(suppressed)))
            self.db.commit(); return True
        except sqlite3.IntegrityError:
            return False

    def mark_sent(self, dedupe, now, error=None):
        self.db.execute('UPDATE alerts SET sent=?, error=? WHERE dedupe=?', (None if error else now, error, dedupe)); self.db.commit()

    def alerts(self, since=0):
        return self.db.execute('SELECT kind, symbol, text, created, sent, suppressed FROM alerts WHERE created>=? ORDER BY id', (since,)).fetchall()

    # ---- paper trades ----
    def open_paper(self, key, symbol, d, entry, stop, tp1, tp2, now, notes):
        try:
            self.db.execute('INSERT INTO paper (setup_key,symbol,dir,entry,stop,tp1,tp2,opened,state,notes) VALUES (?,?,?,?,?,?,?,?,?,?)',
                            (key, symbol, d, entry, stop, tp1, tp2, now, 'OPEN', notes))
            self.db.commit(); return True
        except sqlite3.IntegrityError:
            return False

    def has_paper(self, key):
        return self.db.execute('SELECT 1 FROM paper WHERE setup_key=?', (key,)).fetchone() is not None

    def open_papers(self):
        cols = ('id', 'setup_key', 'symbol', 'dir', 'entry', 'stop', 'tp1', 'tp2', 'opened', 'state', 'half_done', 'r_net', 'closed', 'notes')
        return [dict(zip(cols, r)) for r in self.db.execute(f"SELECT {','.join(cols)} FROM paper WHERE state='OPEN'").fetchall()]

    def update_paper(self, pid, **kw):
        sets = ', '.join(f'{k}=?' for k in kw)
        self.db.execute(f'UPDATE paper SET {sets} WHERE id=?', tuple(kw.values()) + (pid,)); self.db.commit()

    def paper_losses_since(self, t0):
        return self.db.execute("SELECT COUNT(*) FROM paper WHERE closed>=? AND r_net<0", (t0,)).fetchone()[0]

    def paper_summary(self):
        return self.db.execute('SELECT state, COUNT(*), ROUND(SUM(COALESCE(r_net,0)),2) FROM paper GROUP BY state').fetchall()


def now_s():
    return time.time()
