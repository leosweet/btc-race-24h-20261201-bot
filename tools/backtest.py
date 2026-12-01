"""Local backtest harness for main.py (not run by the grader).

Drives the real bot over the agent-fun/bars-replay/v1 protocol via stdin /
stdout and applies the fill maths from the kit's RULES.txt / harness source
exactly, in integers (BigInt division truncates toward zero, as in the
reference engine):

  buy:  spend = notional * (10000 - 4) // 10000
        M = 1 + spend / depth          (single hop, untouched pool)
        price = open * (10000 + 2) * M // 10000
        qty = spend * 10**(qty_scale + price_scale)
              // (price * 10**quote_scale)
  sell: M = 1 + value(qty, open) / depth
        price = max(1, open * (10000 - 2) // (10000 * M))
        gross = value(qty, price)
        proceeds = gross * (10000 - 4) // 10000

Orders decided on batch k fill at bar k+1's open against that bar's
o_depth; max_slippage_bps is checked against the latest close at decision
time; everything still held at the end is flattened at the last close
against its c_depth. Usage:

  python3 tools/backtest.py <bars.ndjson.gz> [--repeat]

Prints net PnL, trade count, max drawdown, per-6-hour segment PnL and the
fill log. --repeat runs the bot a second time and checks the two action
logs are byte-identical (the determinism the grader requires).
"""

import gzip
import json
import subprocess
import sys
from fractions import Fraction

QUOTE_SCALE = 6
PRICE_SCALE = 5
QTY_SCALE = 8
FEE_BPS = 4
SLIP_BPS = 2
START_CASH = 1_000_000_000  # micro-USDC


def value(qty, price):
    return qty * price * 10 ** QUOTE_SCALE // 10 ** (QTY_SCALE + PRICE_SCALE)


def buy_fill(notional, open_price, depth):
    spend = notional * (10000 - FEE_BPS) // 10000
    m = Fraction(1, 1) + Fraction(spend, depth)
    price = open_price * (10000 + SLIP_BPS) * m.numerator // (10000 * m.denominator)
    qty = spend * 10 ** (QTY_SCALE + PRICE_SCALE) // (price * 10 ** QUOTE_SCALE)
    return price, qty, spend


def sell_fill(qty, open_price, depth):
    v = value(qty, open_price)
    m = Fraction(1, 1) + Fraction(v, depth)
    price = open_price * (10000 - SLIP_BPS) * m.denominator // (10000 * m.numerator)
    price = max(1, price)
    gross = value(qty, price)
    proceeds = gross * (10000 - FEE_BPS) // 10000
    return price, gross, proceeds


def load_bars(path):
    bars = []
    with gzip.open(path, "rt") as fh:
        for line in fh:
            bars.append(json.loads(line))
    return bars


def run_once(bars, main_path):
    hello = {
        "type": "hello",
        "protocol": "agent-fun/bars-replay/v1",
        "seed": "1",
        "symbols": [{
            "symbol": "CBBTC",
            "mint": "cbbtcf3aa214zXHbiAZQwf4122FBYbraNdFqgw4iMij",
            "price_scale": PRICE_SCALE,
            "qty_scale": QTY_SCALE,
        }],
        "capital": {"quote": "USDC", "quote_scale": QUOTE_SCALE,
                    "quote_units": str(START_CASH)},
        "bar_interval": "1m",
        "first_close_ms": bars[0]["t"],
        "caps": {"max_open_positions": 1, "max_orders_per_bar": 16,
                 "max_weight_bps": 10000},
        "fees": {"fee_bps": FEE_BPS, "slippage_bps": SLIP_BPS},
    }
    proc = subprocess.Popen(
        [sys.executable, "-P", "-s", main_path],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        text=True, env={"PYTHONHASHSEED": "0", "PATH": "/usr/bin:/bin"},
    )
    cash = START_CASH
    qty = 0
    cost = 0
    pending = []          # orders decided on the previous batch
    pending_close = None  # latest close when they were decided
    action_log = []       # (seq, orders) as sent, for the determinism check
    fills_log = []
    equities = [START_CASH]
    peak = START_CASH
    max_dd = 0.0
    seg_pnl = [0, 0, 0, 0]
    seg_start = START_CASH
    prev_equity = START_CASH

    def account():
        eq = cash + value(qty, int(bars[cur]["c"])) if qty else cash
        return {
            "cash_quote_units": str(cash),
            "positions": ([{"symbol": "CBBTC", "qty": str(qty),
                            "cost_quote_units": str(cost)}] if qty else []),
            "equity_quote_units": str(eq),
        }

    proc.stdin.write(json.dumps(hello) + "\n")
    proc.stdin.flush()
    for seq, bar in enumerate(bars):
        cur = seq
        # Resolve the previous batch's orders at this bar's open.
        fills = []
        depth = int(bar["o_depth"][0])
        for order in pending:
            open_price = int(bar["o"])
            if seq >= len(bars) - 1 + 1:
                pass
            if order["side"] == "buy":
                price, got, spend = buy_fill(int(order["notional_quote_units"]),
                                             open_price, depth)
                ok = price * 10000 <= pending_close * (10000 + int(order["max_slippage_bps"]))
                if not ok or got == 0:
                    fills.append({"side": "buy", "symbol": "CBBTC",
                                  "client_id": order["client_id"],
                                  "status": "rejected", "price": "0", "qty": "0",
                                  "notional_quote_units": "0",
                                  "decided_bar": bars[seq - 1]["t"],
                                  "fill_bar": bar["t"]})
                    continue
                cash -= int(order["notional_quote_units"])
                qty += got
                cost += int(order["notional_quote_units"])
                fills.append({"side": "buy", "symbol": "CBBTC",
                              "client_id": order["client_id"],
                              "status": "filled", "price": str(price),
                              "qty": str(got),
                              "notional_quote_units": order["notional_quote_units"],
                              "decided_bar": bars[seq - 1]["t"],
                              "fill_bar": bar["t"]})
                fills_log.append((seq, "buy", price / 1e5, got))
            else:
                sell_qty = int(order["qty"])
                price, gross, proceeds = sell_fill(sell_qty, open_price, depth)
                ok = price * 10000 >= pending_close * (10000 - int(order["max_slippage_bps"]))
                if not ok:
                    fills.append({"side": "sell", "symbol": "CBBTC",
                                  "client_id": order["client_id"],
                                  "status": "rejected", "price": "0", "qty": "0",
                                  "notional_quote_units": "0",
                                  "decided_bar": bars[seq - 1]["t"],
                                  "fill_bar": bar["t"]})
                    continue
                cash += proceeds
                cost = cost * (qty - sell_qty) // qty if qty else 0
                qty -= sell_qty
                fills.append({"side": "sell", "symbol": "CBBTC",
                              "client_id": order["client_id"],
                              "status": "filled", "price": str(price),
                              "qty": str(sell_qty),
                              "notional_quote_units": str(proceeds),
                              "decided_bar": bars[seq - 1]["t"],
                              "fill_bar": bar["t"]})
                fills_log.append((seq, "sell", price / 1e5, sell_qty))
        pending = []
        batch = {"type": "batch", "seq": seq, "t": bar["t"],
                 "bars": [dict(bar, symbol="CBBTC")], "fills": fills,
                 "account": account()}
        proc.stdin.write(json.dumps(batch) + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        if not line:
            raise RuntimeError("bot exited early at seq %d" % seq)
        reply = json.loads(line)
        assert reply["type"] == "reply" and reply["seq"] == seq, reply
        orders = reply["orders"]
        action_log.append((seq, json.dumps(orders, sort_keys=True)))
        if seq == len(bars) - 1:
            # Orders decided on the last batch are rejected (after_end).
            pending = []
        else:
            pending = orders
            pending_close = int(bar["c"])
        eq = cash + value(qty, int(bar["c"])) if qty else cash
        equities.append(eq)
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak)
        seg = min(3, seq // 360)
        seg_pnl[seg] = eq - seg_start if seq % 360 == 359 or seq == len(bars) - 1 else seg_pnl[seg]
        if seq % 360 == 359:
            seg_start = eq
        prev_equity = eq

    # Flatten at the last close against its c_depth.
    if qty:
        depth = int(bars[-1]["c_depth"][0])
        price, gross, proceeds = sell_fill(qty, int(bars[-1]["c"]), depth)
        cash += proceeds
        fills_log.append(("flatten", "sell", price / 1e5, qty))
        qty = 0
    done = {"type": "done", "seq": len(bars), "t": bars[-1]["t"],
            "account": {"cash_quote_units": str(cash), "positions": [],
                        "equity_quote_units": str(cash)}}
    proc.stdin.write(json.dumps(done) + "\n")
    proc.stdin.flush()
    proc.wait(timeout=30)
    if proc.returncode != 0:
        raise RuntimeError("bot exited with code %d" % proc.returncode)
    # Per-6h segment PnL from the equity curve.
    seg = []
    for h in range(4):
        a = equities[h * 360]
        b = equities[min((h + 1) * 360, len(equities) - 1)]
        seg.append((b - a) / 1e6)
    trades = sum(1 for f in fills_log if f[1] in ("buy", "sell"))
    return {
        "net_pnl": (cash - START_CASH) / 1e6,
        "trades": trades,
        "max_dd_pct": max_dd * 100,
        "segments": seg,
        "fills": fills_log,
        "action_log": action_log,
        "final_cash": cash / 1e6,
    }


def main():
    path = sys.argv[1]
    repeat = "--repeat" in sys.argv
    bars = load_bars(path)
    main_path = __file__.rsplit("/", 2)[0] + "/main.py"
    result = run_once(bars, main_path)
    print("bars: %d  final cash: $%.2f" % (len(bars), result["final_cash"]))
    print("net PnL: $%.2f" % result["net_pnl"])
    print("trades (filled orders): %d" % result["trades"])
    print("max drawdown: %.2f%%" % result["max_dd_pct"])
    print("per-6h segment PnL ($): %s"
          % ", ".join("%.2f" % s for s in result["segments"]))
    for f in result["fills"]:
        print("  fill bar %s %s @ $%.2f qty %s" % (f[0], f[1], f[2], f[3]))
    if repeat:
        again = run_once(bars, main_path)
        same = result["action_log"] == again["action_log"]
        print("determinism (two runs, action logs identical): %s" % same)
        print("second run net PnL: $%.2f" % again["net_pnl"])
        assert same, "action logs differ between runs"


if __name__ == "__main__":
    main()
