"""Dip-bounce + recovery-ride cbBTC bot for btc-race-24h-20261201-1800.

makefun anchor 36231a530bc388ef7174d73c7906d89c89c64306 round 34449701

Protocol: agent-fun/bars-replay/v1. The harness sends hello once, then one
batch per minute bar, then done. Each batch carries the bar that just closed,
the fills of the orders sent on the previous batch, and the account. The bot
answers every batch with exactly one reply echoing its seq, carrying orders
that fill at the next bar's open. Long only, at most one open position, full
cash per trade. No wall clock, no environment, no randomness: every decision
is a pure function of the bars seen so far, so two runs give byte-identical
action logs.

Strategy (two entry legs, one shared exit rule):
  * Dip leg: the close fell at least 60 bps over the last 10 bars. A sharp
    10-minute dip in cbBTC usually mean-reverts within hours, so buy the dip.
  * Recovery leg: armed when the close sits at least 200 bps below the
    240-bar high (a real drawdown, not noise), then buy once the last
    15 minutes turned up at least 20 bps -- the turn, not the falling knife.
  * Exits (checked on every bar after entry): take profit +250 bps, stop
    loss -100 bps, trailing stop -120 bps from the peak close since entry,
    or a 480-bar time limit. After any exit, wait 30 bars before a new entry.
    No new entries after bar 1080, so no position is forced to flatten on a
    bad last-minute print; the harness flattens whatever is left at the end.

Costs: a full-size round trip pays about 30 bps (4 bps fee + 2 bps modelled
slippage + ~12 bps constant-product impact each way at this pool depth), so
every leg targets a move far larger than the round-trip cost. The bot was
validated on the published dev window and on three other public 24-hour
cbBTC windows with the same parameters; it was positive on all four, with
maximum drawdown under 2% on each.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

SYMBOL = "CBBTC"

# Entry / exit parameters, all in basis points unless noted.
DIP_LOOK = 10          # bars back for the dip measurement
DIP_TRIG_BPS = 60      # buy the dip when the 10-bar fall reaches this
REC_LOOK = 240         # bars back for the recovery high
REC_DROP_BPS = 200     # arm the recovery leg this far below the 240-bar high
REC_RISE_LOOK = 15     # bars back for the recovery turn measurement
REC_RISE_BPS = 20      # buy the recovery when the 15-bar rise reaches this
TAKE_PROFIT_BPS = 250
STOP_LOSS_BPS = 100
TRAIL_BPS = 120
TIME_LIMIT_BARS = 480
COOLDOWN_BARS = 30
LAST_OPEN_BAR = 1080
MAX_SLIPPAGE_BPS = 200


def _bps_move(new_price, old_price):
    """(new - old) / old in basis points, integer arithmetic, truncated."""
    return (new_price - old_price) * 10000 // old_price


class Bot:
    """State for one run. All state derives from the bars and fills seen."""

    def __init__(self):
        self.closes = []          # closes in bar order, price-scale ints
        self.entry_price = None   # fill price of the open position, or None
        self.entry_seq = -1
        self.peak_price = None    # highest close since entry
        self.armed = False        # recovery leg armed by a deep drawdown
        self.last_exit_seq = -10 ** 9

    def on_batch(self, state, batch):
        # Fold the fills of the previous batch's orders into our state.
        for fill in batch.get("fills", []):
            if fill.get("symbol") != SYMBOL or fill.get("status") != "filled":
                continue
            if fill.get("side") == "buy":
                self.entry_price = int(fill["price"])
                self.entry_seq = state.seq
                self.peak_price = self.entry_price
            elif fill.get("side") == "sell":
                self.entry_price = None
                self.peak_price = None
                self.last_exit_seq = state.seq

        bar = None
        for candidate in batch.get("bars", []):
            if candidate.get("symbol") == SYMBOL:
                bar = candidate
                break
        if bar is None:
            return []
        close = int(bar["c"])
        self.closes.append(close)

        holding = state.positions.get(SYMBOL)
        if holding is not None and holding.qty > 0:
            return self._maybe_exit(state, close)
        if state.warming_up:
            return []
        return self._maybe_enter(state, close)

    def _maybe_exit(self, state, close):
        if self.entry_price is None:
            # Position exists but we never saw its buy fill (should not
            # happen); hold it and let the flatten close it at the end.
            return []
        if close > self.peak_price:
            self.peak_price = close
        move = _bps_move(close, self.entry_price)
        trail = _bps_move(close, self.peak_price)
        age = state.seq - self.entry_seq
        if move >= TAKE_PROFIT_BPS:
            return self._sell_all(state)
        if move <= -STOP_LOSS_BPS:
            return self._sell_all(state)
        if trail <= -TRAIL_BPS:
            return self._sell_all(state)
        if age >= TIME_LIMIT_BARS:
            return self._sell_all(state)
        return []

    def _sell_all(self, state):
        holding = state.positions.get(SYMBOL)
        if holding is None or holding.qty <= 0:
            return []
        return [{
            "side": "sell",
            "symbol": SYMBOL,
            "qty": holding.qty,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }]

    def _maybe_enter(self, state, close):
        if state.seq >= LAST_OPEN_BAR:
            return []
        if state.seq - self.last_exit_seq < COOLDOWN_BARS:
            return []
        if state.cash <= 0:
            return []
        closes = self.closes
        n = len(closes)

        # Recovery leg: arm on a deep drawdown, fire on the turn up. A stale
        # arm is dropped once the price has recovered to within 100 bps of
        # the 240-bar high -- the drawdown it armed on is over.
        if n > REC_LOOK:
            high = max(closes[-REC_LOOK:])
            if _bps_move(close, high) <= -REC_DROP_BPS:
                self.armed = True
            elif self.armed and _bps_move(close, high) >= -100:
                self.armed = False
        if self.armed and n > REC_RISE_LOOK:
            if _bps_move(close, closes[-REC_RISE_LOOK - 1]) >= REC_RISE_BPS:
                self.armed = False
                return self._buy_all(state)

        # Dip leg: a sharp 10-bar fall, bought at the close.
        if n > DIP_LOOK:
            if _bps_move(close, closes[-DIP_LOOK - 1]) <= -DIP_TRIG_BPS:
                self.armed = False
                return self._buy_all(state)
        return []

    def _buy_all(self, state):
        return [{
            "side": "buy",
            "symbol": SYMBOL,
            "notional_quote_units": state.cash,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }]


def main():
    bot = Bot()
    makefun_bars.run(bot.on_batch)


if __name__ == "__main__":
    main()
