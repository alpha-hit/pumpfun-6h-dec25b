#!/usr/bin/env python3
"""Synthetic race for the three entry ideas in main.py (not graded).

Each run spawns ~90 coins over a 54,000-slot (6h) tape.  Every coin
follows one of five scripted life stories with noise on top: a
pump-retrace-shelf-second-leg, a quiet accumulation that breaks out, a
crash with a sell climax and rebound, aimless chop, or a rug.  Some
second legs / breakouts / rebounds fail, so no idea wins by
construction.  Trades are generated from the price drift (buyers chase
green, sellers chase red), reserves track the price, and the bot's
orders fill next batch with a 1% fee plus depth-based slippage.
Final equity liquidates open positions at a 2% haircut.
"""
import math
import random
import statistics

from main import Bot, MODES, SOL

STEP = 50                 # slots per batch
BATCHES = 1080            # 54,000 slots
FEE = 0.01


def lerp(a, b, t):
    return a + (b - a) * max(0.0, min(1.0, t))


class SimCoin:
    def __init__(self, rng, idx, spawn):
        self.mint = "MINT%03d" % idx
        self.spawn = spawn
        self.kind = rng.choices(
            ["shelf", "accum", "capit", "chop", "rug"],
            weights=[30, 25, 20, 15, 10])[0]
        self.works = rng.random() < 0.58
        self.peak = rng.uniform(2.2, 4.2)
        self.life = rng.randint(9000, 16000)
        self.noise = 1.0
        self.wallets = ["w%03d_%d" % (idx, i) for i in range(40)]

    def factor(self, age):
        """Price multiple of the launch price at this age in slots."""
        t = age / self.life
        if self.kind == "shelf":
            if t < 0.18:
                f = lerp(1.0, self.peak, t / 0.18)
            elif t < 0.38:
                f = lerp(self.peak, self.peak * 0.62, (t - 0.18) / 0.20)
            elif t < 0.55:
                f = self.peak * 0.62
            elif self.works:
                f = lerp(self.peak * 0.62, self.peak * 1.25, (t - 0.55) / 0.30)
            else:
                f = lerp(self.peak * 0.62, self.peak * 0.30, (t - 0.55) / 0.30)
        elif self.kind == "accum":
            if t < 0.55:
                f = lerp(1.0, 1.12, t / 0.55)
            elif self.works:
                f = lerp(1.12, 2.6, (t - 0.55) / 0.30)
            else:
                f = lerp(1.12, 0.55, (t - 0.55) / 0.30)
        elif self.kind == "capit":
            if t < 0.20:
                f = lerp(1.0, self.peak, t / 0.20)
            elif t < 0.42:
                f = lerp(self.peak, self.peak * 0.24, (t - 0.20) / 0.22)
            elif t < 0.52:
                f = self.peak * 0.24
            elif self.works:
                f = lerp(self.peak * 0.24, self.peak * 0.55, (t - 0.52) / 0.30)
            else:
                f = lerp(self.peak * 0.24, self.peak * 0.10, (t - 0.52) / 0.30)
        elif self.kind == "rug":
            if t < 0.30:
                f = lerp(1.0, self.peak, t / 0.30)
            elif t < 0.38:
                f = lerp(self.peak, 0.08, (t - 0.30) / 0.08)
            else:
                f = 0.08
        else:  # chop
            f = 1.0 + 0.18 * math.sin(age / 700.0)
        return max(0.03, f * self.noise)

    def reserve_sol(self, age, f):
        base = 3.0 + 30.0 * f / (f + 1.2)
        if self.kind == "accum" and age < self.life * 0.55:
            base *= 1.0 + 0.5 * age / (self.life * 0.55)  # quiet inflow
        return base


def run(mode, seed):
    rng = random.Random(seed)
    bot = Bot(mode)
    bot.handle({"type": "hello",
                "capital": {"lamports": 10 * SOL},
                "caps": {"max_orders_per_batch": 16,
                         "max_open_positions": 5,
                         "max_order_bps_of_real_reserve": 100}})
    coins = [SimCoin(rng, i, rng.randint(0, 36000)) for i in range(180)]
    cash = 10.0 * SOL
    positions = {}        # mint -> token units (scaled 1e6)
    queued = []           # orders to fill this batch
    fills = []
    prev_f = {}
    for b in range(BATCHES):
        slot = 300_000_000 + b * STEP
        # fill last batch's orders at this batch's prices
        fills = []
        live = {}
        for c in coins:
            age = slot - 300_000_000 - c.spawn
            if 0 <= age <= c.life:
                c.noise *= math.exp(rng.gauss(0, 0.012))
                c.noise = max(0.7, min(1.4, c.noise))
                live[c.mint] = (c, age, c.factor(age))
        for o in queued:
            got = live.get(o["mint"])
            if got is None:
                fills.append({"client_id": o["client_id"], "status": "rejected"})
                continue
            c, age, f = got
            rq = c.reserve_sol(age, f) * SOL
            if o["side"] == "buy":
                ticket = int(o["quote_lamports"])
                if ticket > cash:
                    fills.append({"client_id": o["client_id"],
                                  "status": "rejected"})
                    continue
                slip = 0.5 * ticket / max(rq, 1)
                units = ticket * (1 - FEE - slip) * 1e6 / (f * 1000)
                cash -= ticket
                positions[o["mint"]] = positions.get(o["mint"], 0) + units
            else:
                units = min(int(o["token_amount"]),
                            positions.get(o["mint"], 0))
                if units <= 0:
                    fills.append({"client_id": o["client_id"],
                                  "status": "rejected"})
                    continue
                gross = units * f * 1000 / 1e6
                slip = 0.5 * gross / max(rq, 1)
                cash += gross * (1 - FEE - slip)
                positions[o["mint"]] -= units
                if positions[o["mint"]] <= 1:
                    del positions[o["mint"]]
            fills.append({"client_id": o["client_id"], "status": "filled"})
        events, marks = [], []
        for mint, (c, age, f) in live.items():
            rq = int(c.reserve_sol(age, f) * SOL)
            vq = int(30 * SOL * f)
            vt = 1_073_000_000_000_000
            marks.append({"mint": mint, "virtual_quote_reserves": str(vq),
                          "virtual_token_reserves": str(vt),
                          "real_quote_reserves": str(rq)})
            drift = f / prev_f.get(mint, f) - 1.0
            prev_f[mint] = f
            n = rng.randint(2, 7)
            for _ in range(n):
                p_buy = max(0.08, min(0.92, 0.5 + drift * 14))
                is_buy = rng.random() < p_buy
                amount = int(rng.lognormvariate(math.log(0.35 * SOL), 0.8))
                events.append({
                    "mint": mint, "event": "TradeEvent",
                    "user": rng.choice(c.wallets), "is_buy": is_buy,
                    "sol_amount": str(amount),
                    "virtual_quote_reserves": str(vq),
                    "virtual_token_reserves": str(vt),
                    "real_quote_reserves": str(rq)})
        account = {"cash_lamports": str(int(cash)),
                   "positions": [{"mint": m, "token_amount": str(int(u))}
                                 for m, u in positions.items() if u > 1]}
        orders = bot.handle({"type": "batch", "seq": b, "slot": slot,
                             "events": events, "marks": marks,
                             "fills": fills, "account": account}) or []
        queued = orders
    equity = cash
    for mint, units in positions.items():
        c = next(x for x in coins if x.mint == mint)
        age = BATCHES * STEP - c.spawn
        f = c.factor(min(age, c.life))
        equity += units * f * 1000 / 1e6 * 0.98
    return (equity - 10 * SOL) / SOL, len(bot.closed_coins)


def main():
    for mode in MODES:
        pnls, trips = [], []
        for seed in range(1, 17):
            pnl, closed = run(mode, seed)
            pnls.append(pnl)
            trips.append(closed)
        print("%-6s mean %+0.3f SOL  median %+0.3f  worst %+0.3f  "
              "best %+0.3f  win %d/16  closed-coins mean %0.1f"
              % (mode, statistics.mean(pnls), statistics.median(pnls),
                 min(pnls), max(pnls),
                 sum(1 for p in pnls if p > 0), statistics.mean(trips)))


if __name__ == "__main__":
    main()
