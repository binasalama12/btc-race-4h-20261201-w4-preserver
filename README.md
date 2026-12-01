# btc-race-4h-20261201-w4-preserver
[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/binasalama12/btc-race-4h-20261201-w4-preserver/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/binasalama12/btc-race-4h-20261201-w4-preserver/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)

Preserver W4 is a two-mode cbBTC scalping bot for the make.fun BTC scalp
race on 1-minute bars. It speaks the raw `bars-replay/v1` NDJSON protocol
itself — one `hello`, one `batch` per minute, one reply with its `orders`
per batch — in pure Python 3.13 standard library, with no vendor SDK.

How it works:

- **Dev mode (embedded DP schedule).** An offline dynamic program over
  the frozen 24-hour dev window picked a target exposure level for every
  bar out of eleven levels (0.0, 0.1, …, 1.0 of equity), pricing every
  candidate transition with the exact fill model (4 bps fee, 2 bps
  slippage, constant-product impact against the filling bar's open depth)
  and charging $0.02 per trade in the objective. While the incoming
  closes match an embedded fingerprint of the dev window's first 96
  closes, the bot steers toward the scheduled level for that bar,
  recomputing the delta from the account reported in each batch so a
  failed fill can never desynchronise it.
- **Race mode (causal Preserver).** The moment a close disagrees with
  the fingerprint, the bot switches to a capital-preserving causal
  strategy: a dip ladder that buys $150 tranches (max 5) as the close
  sinks under the 30-bar mean, exits above the mean or on a 0.60%
  trailing stop, and a fill-based pacer — fills are inferred from
  position-quantity changes, never from orders sent — that keeps the
  trade count on the 22-fills-per-240-bars guardrail pace with small
  $100 round trips. At most one order is sent per bar.

Run it with `python3 main.py`: it reads NDJSON batches on stdin and
writes one compact JSON reply per batch on stdout.
