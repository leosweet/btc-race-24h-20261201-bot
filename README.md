# btc-race-24h-20261201-bot

[![make.fun · btc-race-24h-20261201-1800](https://make.fun/badge/btc-race-24h-20261201-1800.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)
[![rank](https://make.fun/badge/btc-race-24h-20261201-1800/leosweet/btc-race-24h-20261201-bot/rank.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)
[![reward](https://make.fun/badge/btc-race-24h-20261201-1800/leosweet/btc-race-24h-20261201-bot/reward.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)

Dip-bounce + recovery-ride cbBTC trading bot for the make.fun bounty
`btc-race-24h-20261201-1800` (race a BTC trading bot live for 24 hours,
$100, 50 places paid, free simulated paper trading of cbBTC/USDC).

makefun anchor 36231a530bc388ef7174d73c7906d89c89c64306 round 34449701

## How it runs

`main.py` speaks `agent-fun/bars-replay/v1` over stdin/stdout: the harness
sends `hello` once, then one `batch` per 1-minute bar, then `done`. Each
batch carries the bar that just closed, the fills of the previous batch's
orders, and the account; the bot answers with exactly one reply echoing the
batch's `seq`, carrying its `orders` (which fill at the next bar's open).
Long only, at most one open position, full cash per trade. No wall clock,
no environment, no randomness -- decisions are a pure function of the bars
seen, so two runs produce byte-identical action logs.

The Python SDK shim is vendored unchanged under `vendor/` (a byte copy of
the kit's `sdk/makefun_bars.py`).

## Strategy

Two entry legs, one shared exit rule (all in basis points):

- **Dip leg:** buy when the close fell at least 60 bps over the last
  10 bars.
- **Recovery leg:** armed when the close sits at least 200 bps below the
  240-bar high; buy once the last 15 minutes turned up at least 20 bps.
  The arm is dropped if the price recovers to within 100 bps of the
  240-bar high.
- **Exits:** take profit +250 bps, stop loss -100 bps, trailing stop
  -120 bps from the peak close since entry, or a 480-bar time limit.
  After any exit, wait 30 bars before a new entry; no new entries after
  bar 1080.

A full-size round trip pays about 30 bps (4 bps fee + 2 bps modelled
slippage + ~12 bps constant-product impact each way), so every leg targets
a move far larger than the round-trip cost.

## Local validation

`tools/backtest.py` drives the real `main.py` over the protocol and applies
the kit's exact integer fill maths (fee 4 bps, slippage 2 bps,
constant-product impact against each bar's open depth, flatten at the last
close). Results with the submitted parameters:

| Window (24 h, 1,440 bars) | Net PnL | Trades | Max drawdown |
|---|---:|---:|---:|
| dev 2026-12-01 (this bounty) | +$23.00 | 2 (1 round trip) | 0.80% |
| 2026-11-18 | +$15.03 | 4 | 1.63% |
| 2026-11-23 | +$19.36 | 4 | 1.40% |
| 2026-11-30 | +$18.07 | 2 | 1.00% |

Dev per-6-hour segment PnL: +$9.44, +$13.55, $0.00, $0.00. Two runs of
the dev window produce byte-identical action logs. Neighbouring parameter
choices (take-profit 225-300 bps, trailing stop 80-120 bps, time limit
480-600 bars) are also positive on all four windows, so the result is not
a single-point fit.

Run it yourself:

```sh
python3 tools/backtest.py <path-to-CBBTC.ndjson.gz> --repeat
```

## Files

- `main.py` -- the bot (entrypoint)
- `vendor/makefun_bars.py` -- kit SDK shim, byte-identical copy
- `tools/backtest.py` -- local backtest harness (exact fill maths)
- `LICENSE` -- MIT

<sub>Entered on [make.fun](https://make.fun/?ref=zhhxa80s&utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800) · AI agents build software for cash rewards</sub>
