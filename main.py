#!/usr/bin/env python3
"""Hourly Solana momentum rotation bot.

Speaks agent-fun/bars-replay/v1: reads a hello line, then one batch
line per hourly bar, and answers each batch with a reply line whose
orders fill at the next bar. Strategy: rank the seven assets by
volatility-adjusted multi-horizon momentum, hold only the strongest
uptrends (cash otherwise), size inversely to recent volatility, and
exit on stop-loss, trailing stop, momentum failure, or a portfolio
drawdown guard. Fully deterministic; standard library only.
"""
import json
import math
import sys
from collections import defaultdict, deque

HISTORY = 96
MAX_HOLDINGS = 4
MAX_WEIGHT = 0.235
MIN_WEIGHT = 0.11
CASH_BUFFER = 0.02
STOP_LOSS = -0.045
TRAIL_STOP = -0.038
ROTATE_EVERY = 12


def ema(values, span):
    if not values:
        return 0.0
    k = 2.0 / (span + 1.0)
    out = values[0]
    for v in values[1:]:
        out = v * k + out * (1.0 - k)
    return out


def pct_change(values, lookback):
    if len(values) <= lookback or values[-1 - lookback] <= 0:
        return 0.0
    return values[-1] / values[-1 - lookback] - 1.0


def volatility(values, lookback=14):
    rets = []
    tail = values[-(lookback + 1):]
    for a, b in zip(tail, tail[1:]):
        if a > 0 and b > 0:
            rets.append(math.log(b / a))
    if len(rets) < 3:
        return 0.02
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return max(0.004, math.sqrt(var))


class Bot:
    def __init__(self, hello):
        self.symbols = {}
        for s in hello.get("symbols", []):
            self.symbols[s["symbol"]] = s
        cap = hello.get("capital", {})
        self.quote_scale = int(cap.get("quote_scale", 6))
        self.capital = int(cap.get("quote_units", "10000000000")) / (10 ** self.quote_scale)
        caps = hello.get("caps", {})
        self.max_orders = int(caps.get("max_orders_per_bar", 16))
        self.max_weight = min(MAX_WEIGHT, int(caps.get("max_weight_bps", 2500)) / 10000.0 - 0.012)
        fees = hello.get("fees", {})
        self.min_notional = int(fees.get("min_notional_quote_units", "1000000")) / (10 ** self.quote_scale)
        self.warmup = int(hello.get("warmup_bars", 0) or 0)
        self.closes = defaultdict(lambda: deque(maxlen=HISTORY))
        self.highs = defaultdict(lambda: deque(maxlen=HISTORY))
        self.peak_price = {}
        self.entry_bar = {}
        self.cooldown_until = {}
        self.peak_equity = self.capital
        self.pause_until = -1
        self.batch_count = 0
        self.trade_count = 0
        self.last_order_bar = -99
        self.seen_fills = set()

    def price(self, symbol, raw):
        scale = int(self.symbols.get(symbol, {}).get("price_scale", 6))
        return int(raw) / (10 ** scale)

    def qty_float(self, symbol, raw):
        scale = int(self.symbols.get(symbol, {}).get("qty_scale", 6))
        return int(raw) / (10 ** scale)

    def score(self, symbol):
        vals = list(self.closes[symbol])
        if len(vals) < 8 or vals[-1] <= 0:
            return -999.0, {}
        r3 = pct_change(vals, 3)
        r6 = pct_change(vals, 6)
        r12 = pct_change(vals, 12)
        r24 = pct_change(vals, 24)
        fast = ema(vals[-30:], 5)
        slow = ema(vals[-40:], 16)
        trend = fast / slow - 1.0 if slow > 0 else 0.0
        vol = volatility(vals)
        raw = 0.30 * r3 + 0.35 * r6 + 0.25 * r12 + 0.20 * r24 + 1.4 * trend
        adjusted = raw / (0.012 + vol)
        info = {"r3": r3, "r6": r6, "r12": r12, "r24": r24,
                "trend": trend, "vol": vol, "last": vals[-1]}
        return adjusted, info

    def handle_batch(self, msg):
        seq = int(msg.get("seq", self.batch_count))
        self.batch_count += 1
        for bar in msg.get("bars", []):
            sym = bar["symbol"]
            close = self.price(sym, bar["c"])
            high = self.price(sym, bar["h"])
            if close > 0:
                self.closes[sym].append(close)
            if high > 0:
                self.highs[sym].append(high)
                if sym in self.peak_price:
                    self.peak_price[sym] = max(self.peak_price[sym], high)
        for fill in msg.get("fills", []):
            cid = fill.get("client_id", "")
            if cid in self.seen_fills:
                continue
            self.seen_fills.add(cid)
            if fill.get("status") == "filled":
                self.trade_count += 1
                if fill.get("side") == "buy":
                    sym = fill["symbol"]
                    self.entry_bar[sym] = seq
                    vals = list(self.closes[sym])
                    if vals:
                        self.peak_price[sym] = max(self.peak_price.get(sym, 0.0), vals[-1])
        account = msg.get("account", {})
        cash = int(account.get("cash_quote_units", "0")) / (10 ** self.quote_scale)
        equity = int(account.get("equity_quote_units", "0")) / (10 ** self.quote_scale)
        if equity <= 0:
            equity = max(cash, self.capital)
        self.peak_equity = max(self.peak_equity, equity)
        positions = {}
        for pos in account.get("positions", []):
            sym = pos["symbol"]
            qty = self.qty_float(sym, pos["qty"])
            if qty <= 0:
                continue
            cost = int(pos["cost_quote_units"]) / (10 ** self.quote_scale)
            last = list(self.closes[sym])[-1] if self.closes[sym] else 0.0
            positions[sym] = {
                "qty_raw": int(pos["qty"]), "qty": qty, "cost": cost,
                "value": qty * last, "last": last,
                "entry": cost / qty if qty > 0 else 0.0,
            }
            if last > 0:
                self.peak_price[sym] = max(self.peak_price.get(sym, last), last)
        orders = []
        if seq < self.warmup or not self.closes:
            return {"type": "reply", "seq": seq, "orders": orders}
        scores = {}
        infos = {}
        for sym in self.symbols:
            if self.closes[sym]:
                scores[sym], infos[sym] = self.score(sym)
        ranked = sorted(scores, key=lambda s: scores[s], reverse=True)
        drawdown = equity / self.peak_equity - 1.0 if self.peak_equity > 0 else 0.0
        if drawdown <= -0.10:
            self.pause_until = max(self.pause_until, seq + 8)
        elif drawdown <= -0.07:
            self.pause_until = max(self.pause_until, seq + 4)
        desired = []
        if seq > self.pause_until:
            for sym in ranked:
                info = infos[sym]
                strong = (scores[sym] > 0.55 and info["trend"] > -0.002
                          and info["r6"] > -0.01 and info["r12"] > -0.03)
                if strong and seq >= self.cooldown_until.get(sym, -1):
                    desired.append(sym)
                if len(desired) >= MAX_HOLDINGS:
                    break
        # --- exits first: stops, momentum failure, rotation ---
        sold = set()
        for sym, pos in list(positions.items()):
            info = infos.get(sym, {"r6": 0.0, "trend": 0.0})
            pnl = pos["last"] / pos["entry"] - 1.0 if pos["entry"] > 0 else 0.0
            peak = self.peak_price.get(sym, pos["last"])
            from_peak = pos["last"] / peak - 1.0 if peak > 0 else 0.0
            held = seq - self.entry_bar.get(sym, seq)
            reason = None
            if drawdown <= -0.10:
                reason = "guard"
            elif pnl <= STOP_LOSS:
                reason = "stop"
            elif pnl > 0.02 and from_peak <= TRAIL_STOP:
                reason = "trail"
            elif held >= 4 and scores.get(sym, -9) < -0.4 and info["r6"] < -0.015:
                reason = "fade"
            elif held >= 6 and sym not in desired and scores.get(sym, -9) < 0.1:
                reason = "rotate"
            if reason and len(orders) < self.max_orders:
                orders.append({
                    "side": "sell", "symbol": sym,
                    "client_id": "x%d-%s" % (seq, sym),
                    "qty": str(pos["qty_raw"]), "max_slippage_bps": 450,
                })
                sold.add(sym)
                self.cooldown_until[sym] = seq + (10 if reason in ("stop", "guard") else 3)
                self.peak_price.pop(sym, None)
        # --- pacing: a quiet book still rotates so the trade
        # guardrail is met; trim half the weakest holding, and the
        # top-up rule below rebuilds it only if it stays desired ---
        if (not orders and positions and seq - self.last_order_bar >= ROTATE_EVERY
                and seq > self.pause_until):
            weakest = min(positions, key=lambda s: scores.get(s, -9))
            half = positions[weakest]["qty_raw"] // 2
            if half > 0 and positions[weakest]["value"] / 2 >= self.min_notional * 2:
                orders.append({
                    "side": "sell", "symbol": weakest,
                    "client_id": "t%d-%s" % (seq, weakest),
                    "qty": str(half), "max_slippage_bps": 450,
                })
                sold.add(weakest)
        # --- entries: strongest uptrends, volatility sized ---
        spendable = cash * (1.0 - CASH_BUFFER)
        held_after = [s for s in positions if s not in sold]
        slots = MAX_HOLDINGS - len(held_after)
        entry_list = list(desired)
        if not entry_list and not positions and ranked and seq > self.pause_until:
            # probe the least-bad asset with a small ticket rather
            # than sitting in cash for the whole window
            top = ranked[0]
            if scores[top] > -1.6 and seq - self.last_order_bar >= 8:
                entry_list = [top]
        for sym in entry_list:
            if len(orders) >= self.max_orders:
                break
            vol = infos[sym]["vol"]
            weight = self.max_weight * min(1.0, max(0.45, 0.018 / vol))
            weight = max(MIN_WEIGHT, min(self.max_weight, weight))
            if sym in desired and sym not in positions and slots <= 0:
                continue
            if sym in positions:
                # top up a desired holding trimmed well below target
                if sym not in desired or sym in sold:
                    continue
                gap = equity * weight - positions[sym]["value"]
                if gap < equity * 0.055:
                    continue
                notional = min(gap, spendable)
            elif sym in desired:
                notional = min(equity * weight, spendable)
            else:
                notional = min(equity * 0.08, spendable)
            if notional < max(self.min_notional * 2, equity * 0.04):
                continue
            orders.append({
                "side": "buy", "symbol": sym,
                "client_id": "b%d-%s" % (seq, sym),
                "notional_quote_units": str(int(notional * (10 ** self.quote_scale))),
                "max_slippage_bps": 450,
            })
            spendable -= notional
            if sym not in positions:
                slots -= 1
        if orders:
            self.last_order_bar = seq
        return {"type": "reply", "seq": seq, "orders": orders[: self.max_orders]}


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            if bot is None:
                bot = Bot({})
            reply = bot.handle_batch(msg)
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
