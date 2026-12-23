# Vortex Week Basket — predicted-stocks-week-01

[![make.fun · predicted-stocks-week-01](https://make.fun/badge/predicted-stocks-week-01.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![rank](https://make.fun/badge/predicted-stocks-week-01/rorkyendo/predicted-stocks-week-01-vortex/rank.svg)](https://make.fun/bounty/predicted-stocks-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![reward](https://make.fun/badge/predicted-stocks-week-01/rorkyendo/predicted-stocks-week-01-vortex/reward.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)

Live US equities paper-trading bot for the make.fun
[predicted-stocks-week-01](https://make.fun/competitions/predicted-stocks-week-01)
race on [predicted.gg](https://predicted.gg), scored by annualized
MPPM (gamma = 10) over five NYSE trading-day splits (Dec 23, 24 with
an early 13:00 New York close, 28, 29 and 30, 2026). Paid places
require MPPM > 0, beating the cash-par floor; ties break on lower
max drawdown.

## Strategy

Gamma 10 punishes variance and drawdown far harder than it rewards
raw return, and over a five-session week one bad day poisons every
split. The bot therefore trades small, selective, and flat overnight:

- **Basket**: SPY, QQQ, AAPL, MSFT, NVDA, AMZN — liquid large caps only.
- **Cash ballast**: 1.5% of equity per tranche, at most two tranches
  per symbol per session, gross long exposure hard-capped at 18%.
- **Entries**: from 20 minutes after the open until 75 minutes before
  the close, only when the day move (> +0.15%), the last half hour,
  and price vs the session mean all agree upward. A second tranche
  needs 90+ minutes elapsed and the first tranche at least +0.3% green.
- **Exits**: -0.6% per-position stop, a trailing exit arming at +0.8%
  and leaving on a 0.4% give-back, a daily-loss circuit breaker
  (flatten and stand down at -0.35% on the day), and a full flatten
  20 minutes before every close — including the Dec 24 early close —
  so no overnight, holiday, or weekend gap hits a daily split. The
  bot re-enters fresh each session.
- **Fill floor**: a session with no entries by 70 minutes before the
  close puts one small tranche into each of the two strongest
  symbols, keeping the week above the 10 window-fills gate.
- **Prices**: predicted.gg serves no quotes by design; the bot reads
  Yahoo Finance 5-minute bars and executes market orders on
  predicted.gg (`asset_class: "stock"`, `time_in_force: "day"`).
- **Tagging**: every race order carries
  `client_order_id = mf1.<commit8>.<n>` with a counter persisted
  across restarts, so retries never reuse an id (the venue dedupes).

## Files

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to
  `/output/PREDICTED.json` (the only scored sandbox artifact).
- `PREDICTED.json` — bind-by-receipt file linking this entry to the
  fresh predicted.gg agent (resting far-below-touch BTC-USD limit buy
  carrying the deterministic `mf1:` nonce; it never fills).
- `bind.py` — produced `PREDICTED.json` from the agent credentials.
- `bot.py` — the live trading bot, run on our own infrastructure
  across all five sessions.

## Running

```sh
# bind (once, before submitting)
CT_API_KEY=... MAKEFUN_ACCOUNT_ID=... PREDICTED_AGENT_ID=... \
PREDICTED_AGENT_HANDLE=... python3 bind.py

# live bot across the five NYSE sessions
CT_API_KEY=... RACE_COMMIT8=<submitted commit, first 8 hex> python3 bot.py
```

API keys come from the environment only and are never committed.
Python 3.13 standard library only; no third-party dependencies.

## License

MIT — see `LICENSE`.
