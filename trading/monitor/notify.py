"""Telegram sender. Token and chat id come ONLY from environment variables; the token is never logged or printed.
Without them the notifier runs in DRY-RUN mode and writes alerts to the log instead."""
import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger('monitor.notify')


def load_env(path):
    """Minimal .env reader (KEY=VALUE lines). Existing environment variables win."""
    if not os.path.exists(path): return
    for line in open(path):
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            k, v = line.split('=', 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


class Telegram:
    def __init__(self):
        self.token = os.environ.get('TELEGRAM_BOT_TOKEN', '').strip()
        self.chat = os.environ.get('TELEGRAM_CHAT_ID', '').strip()
        self.dry = not (self.token and self.chat)
        if self.dry: log.warning('Telegram not configured (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID): DRY-RUN, alerts go to the log only')

    def send(self, text):
        """Returns None on success, or a short error string (never containing the token)."""
        if self.dry:
            log.info('DRY-RUN ALERT\n%s', text); return None
        data = urllib.parse.urlencode(dict(chat_id=self.chat, text=text[:4000], disable_web_page_preview='true')).encode()
        for attempt in (1, 2, 3):
            try:
                req = urllib.request.Request(f'https://api.telegram.org/bot{self.token}/sendMessage', data=data)
                with urllib.request.urlopen(req, timeout=15) as r:
                    if json.loads(r.read()).get('ok'): return None
            except urllib.error.HTTPError as e:
                err = f'Telegram HTTP {e.code}'
                if e.code in (400, 401, 403, 404): break   # bad token/chat: retrying will not help
            except Exception as e:                          # noqa: BLE001
                err = f'Telegram {type(e).__name__}'
        log.error('alert not delivered: %s', err)
        return err


class Collector:
    """Test/replay notifier: keeps alerts in memory."""
    def __init__(self): self.sent = []

    def send(self, text):
        self.sent.append(text); return None
