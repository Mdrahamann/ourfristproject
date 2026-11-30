# Paper-alert monitor (Binance USDT perpetuals → Telegram)

This monitor watches the top 50 Binance USD-M crypto perpetuals by 24h quote volume, using your two existing strategies (see [RULES.md](RULES.md)). It sends Telegram alerts when a setup is worth watching, when entry conditions are met, and when a watched setup ends. It also reports data problems.

**Alerts and paper tracking only. It never places orders**, never needs a Binance API key, and never assumes you took a trade. It makes no LLM or Claude calls, so there are no running token costs. It uses only the Python standard library (Python 3.9+).

## Data

- **Binance public endpoints only:** `fapi.binance.com` for exchange info, 24h tickers, klines, best bid/ask (with its timestamp) and the premium index (funding).
- **Contracts:** symbol, `PERPETUAL`, status `TRADING`, USDT quote and tick size are checked from exchange info. Stock and commodity contracts are excluded (`crypto_only`).
- **Candles:** REST is used, polled 3 s after every 5m close.
  - Full history is fetched once and cached in SQLite.
  - After that, only new closed candles are fetched (incremental), which also fills any gap after an outage.
  - That's about 50–150 requests per 5 minutes, far below Binance's limits.
- **WebSockets are not used.** Polling right after each close gives the same closed candles with fewer moving parts, and I couldn't test a Binance WebSocket from the build environment (see the blockers below).
- **Geo-block handling:** if Binance answers HTTP 451/403, the monitor sends one `DATA BLOCKED` alert and **stops**. It doesn't retry, and it never substitutes another exchange.

## Set up (Mac)

```bash
cd ourfristproject/trading/monitor
```

```bash
cp .env.example .env
```

Edit `.env`:
- `TELEGRAM_BOT_TOKEN`: create a bot with @BotFather.
- `TELEGRAM_CHAT_ID`: send your bot a message, then open `https://api.telegram.org/bot<token>/getUpdates` and copy `chat.id`.

`.env` is git-ignored. The token is never printed.

```bash
python3 monitor.py test-telegram
```

```bash
python3 monitor.py universe
```

`universe` shows the 50 contracts that will be monitored, with their tick sizes. Check that no stock-linked contracts appear in the list.

Without a `.env`, the monitor runs in **DRY-RUN** mode: alerts go to `logs/monitor.log` only.

## Start / stop

| What | Command |
|---|---|
| Start (foreground) | `python3 monitor.py run` |
| Stop | Ctrl-C |
| Start in background on a Mac, kept awake | `nohup caffeinate -i python3 monitor.py run > /dev/null 2>&1 &` |
| Stop background | `pkill -f "monitor.py run"` |
| One cycle only | `python3 monitor.py once` |
| Health (exit 0 = healthy) | `python3 monitor.py health` |
| Pause / resume Telegram | `python3 monitor.py pause` / `python3 monitor.py resume` |
| Paper results (simulated) | `python3 monitor.py paper` |
| Offline replay + no-look-ahead check | `python3 monitor.py replay --steps 560 --check` |
| Tests | `python3 -m unittest discover -s tests -v` |

While paused, alerts are still recorded and logged, but not sent. They are **not** re-sent after you resume.

State lives in `monitor.db`: setups, alerts already sent, paper trades and the candle cache. Restarts therefore never repeat an alert. A confirmation that happened while the monitor was off is reported as **MISSED**, never as a fresh entry.

A heartbeat arrives daily at 08:00 UK (`config.ini` → `heartbeat_uk`).

## Running continuously

**A laptop that sleeps, or a temporary Claude session, cannot give 24/7 alerts.**

On a Mac, `caffeinate -i` stops idle sleep while the monitor runs, but closing the lid or losing Wi-Fi still stops it.

For continuous running, use a small always-on Linux server or VPS **in a country where Binance's public futures data is accessible to you**. Then:

```bash
sudo tee /etc/systemd/system/paper-monitor.service >/dev/null <<'EOF'
[Unit]
Description=Paper-alert monitor (alerts only)
After=network-online.target
[Service]
WorkingDirectory=/home/YOURUSER/ourfristproject/trading/monitor
ExecStart=/usr/bin/python3 monitor.py run
Restart=on-failure
RestartSec=60
[Install]
WantedBy=multi-user.target
EOF
```

```bash
sudo systemctl enable --now paper-monitor
```

```bash
systemctl status paper-monitor
```

```bash
sudo systemctl stop paper-monitor
```

`Restart=on-failure` restarts after a crash, but **not** after a geo-block: that exits with code 2 on purpose. I have not bought hosting or deployed anything.

## Configuration

Edit `config.ini`. It holds:
- **Universe:** size and refresh interval.
- **Cost estimates:** taker fee 0.05%, slippage 0.02%. These are **estimates** until you confirm your fee tier.
- **Entry limits:** quote age, spread, funding, minimum net R, blackout windows, and the session stop.

No balance, leverage or position size is assumed anywhere.

## What is tested, and what isn't

- **Tested** (20 unit tests + replay):
  - closed-candle handling, and refusal of unfinished candles;
  - contract eligibility and tick rounding;
  - long/short mirror symmetry;
  - cost and net-R maths, and every entry-gate rejection;
  - funding blackout;
  - the state machine, de-duplication, restart and outage catch-up;
  - stale data, data failure and recovery, geo-block stop, pause;
  - paper-trade exits;
  - UK daylight saving;
  - an end-to-end ENTRY alert;
  - a replay proving that the state at time T is identical when all later data is deleted (no look-ahead).
- **Not tested:**
  - **live Binance access** (blocked from the build environment, HTTP 451);
  - live Telegram delivery;
  - running for days on end.
- **Not shown at all: strategy profitability.** The replay fixture is Kraken spot ETH/USD, used only to exercise the code. No daily trades, accuracy or profit are implied.

See [EXAMPLE_ALERTS.md](EXAMPLE_ALERTS.md) for labelled example messages.
