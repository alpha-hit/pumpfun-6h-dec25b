#!/usr/bin/env python3
"""Shelf-reclaim paper bot for the pumpfun-replay/v2 harness.

Protocol: JSON lines on stdin.  A "hello" line gives capital and caps;
each "batch" line gives a slot, trade events, reserve marks, fills and an
account snapshot, and gets exactly one {"type":"reply","seq":...,
"orders":[...]} line back.  Buys spend quote_lamports, sells spend
token_amount; orders carry a client_id and max_slippage_bps.  Integer
math only, no clock, no randomness, no network, no files, so the same
tape always produces the same orders.

Three entry ideas were drafted and raced in sim.py:

  shelf   A coin that already pumped, gave back part of the move, built
          a floor, and is now reclaiming ground on broad fresh buying.
          The first vertical leg is left to other people; we buy the
          second wave only after sellers have demonstrably thinned out.
  accum   A coin pinned in a tight range while its real reserve quietly
          grows and the buyer count broadens, bought on the first push
          out of the range.
  capit   A coin that crashed hard, printed a sell climax, then saw sell
          flow dry up while price reclaims off the trough.

The sim winner ships as DEFAULT; the other two stay selectable so the
race can be re-run.  Whichever idea fires, risk handling is shared:
score-scaled tickets inside the harness order cap, a hard stop, a
floor-break exit under the entry shelf, partial banks into strength, a
trailing exit once a trade has run, and forced exits on completion,
reserve drain, silence or a time box.  A pacing rule loosens entry
late in the six hours so the 20-distinct-coin round-trip guardrail is
met with small liquid tickets instead of being missed.
"""
import json
import sys
from collections import deque

SOL = 1_000_000_000
BPS = 10_000

MODES = ("shelf", "accum", "capit")
DEFAULT = "shelf"

# Shared risk knobs (basis points unless noted).
STOP_BPS = 1800          # hard stop below entry
BANK1_BPS, BANK1_FRAC = 3500, 40    # +35%: sell 40% of what is held
BANK2_BPS, BANK2_FRAC = 9000, 50    # +90%: sell half the remainder
TRAIL_ARM_BPS = 5000     # trailing exit arms after +50%
TRAIL_BPS = 2200         # ...and fires 22% under the peak
TIMEBOX = 4500           # slots (~30 min) max hold
STALE = 900              # slots with no trade on a held coin: leave
DRAIN_BPS = 4000         # real reserve down 40% since entry: leave
TICKET_MAX = 45 * SOL // 100
TICKET_MIN = 2 * SOL // 100
CASH_FRAC_BPS = 800      # one ticket at most 8% of cash on hand


def as_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class Coin:
    __slots__ = ("mint", "vq", "vt", "rq", "creator", "complete",
                 "first_slot", "last_trade", "path", "flow", "tried",
                 "rest_until")

    def __init__(self, mint, slot):
        self.mint = mint
        self.vq = self.vt = self.rq = 0
        self.creator = None
        self.complete = False
        self.first_slot = slot
        self.last_trade = 0
        self.path = deque()   # (slot, price_scaled, real_reserve)
        self.flow = deque()   # (slot, wallet, is_buy, lamports)
        self.tried = 0
        self.rest_until = 0

    def price(self):
        return self.vq * 10 ** 12 // self.vt if self.vt > 0 else 0


class Bot:
    def __init__(self, mode=DEFAULT):
        self.mode = mode if mode in MODES else DEFAULT
        self.cash = 10 * SOL
        self.max_orders = 16
        self.max_open = 5
        self.order_bps = 100
        self.coins = {}
        self.held = {}        # mint -> token_amount (account truth)
        self.book = {}        # mint -> entry record
        self.pending = {}     # client_id -> (mint, ticket, price, floor)
        self.sell_pending = {}  # mint -> slot of last sell order sent
        self.sell_fails = {}    # mint -> rejected sell count
        self.sell_ids = {}      # client_id -> mint
        self.serial = 0
        self.start_slot = None
        self.closed_coins = set()
        self.biggest_buy = {}  # mint -> largest filled buy, lamports

    # -- intake ------------------------------------------------------
    def coin(self, mint, slot):
        c = self.coins.get(mint)
        if c is None:
            c = self.coins[mint] = Coin(mint, slot)
        return c

    def note_reserves(self, c, src, slot):
        vq = as_int(src.get("virtual_quote_reserves"))
        vt = as_int(src.get("virtual_token_reserves"))
        if vq <= 0 or vt <= 0:
            return
        c.vq, c.vt = vq, vt
        rq = as_int(src.get("real_quote_reserves"), -1)
        if rq >= 0:
            c.rq = rq
        px = c.price()
        if px and (not c.path or slot - c.path[-1][0] >= 25):
            c.path.append((slot, px, c.rq))
        while c.path and slot - c.path[0][0] > 9000:
            c.path.popleft()

    def on_hello(self, msg):
        caps = msg.get("caps") or {}
        self.max_orders = as_int(caps.get("max_orders_per_batch"), 16) or 16
        self.max_open = as_int(caps.get("max_open_positions"), 5) or 5
        self.order_bps = as_int(
            caps.get("max_order_bps_of_real_reserve"), 100) or 100
        capital = msg.get("capital") or {}
        self.cash = as_int(capital.get("lamports"), 10 * SOL) or 10 * SOL

    def on_batch(self, msg):
        slot = as_int(msg.get("slot"))
        if self.start_slot is None:
            self.start_slot = slot
        for mark in msg.get("marks") or []:
            if isinstance(mark, dict) and mark.get("mint"):
                self.note_reserves(self.coin(mark["mint"], slot), mark, slot)
        for ev in msg.get("events") or []:
            if not isinstance(ev, dict) or not ev.get("mint"):
                continue
            c = self.coin(ev["mint"], slot)
            kind = ev.get("event")
            self.note_reserves(c, ev, slot)
            if kind == "CreateEvent":
                c.creator = ev.get("creator") or ev.get("user")
            elif kind == "CompleteEvent":
                c.complete = True
            amount = as_int(ev.get("sol_amount"))
            if amount > 0 and kind not in ("CreateEvent", "CompleteEvent"):
                wallet = ev.get("user") or ev.get("trader") or ""
                c.flow.append((slot, wallet, bool(ev.get("is_buy")), amount))
                c.last_trade = slot
                while c.flow and slot - c.flow[0][0] > 9000:
                    c.flow.popleft()
        for fill in msg.get("fills") or []:
            if not isinstance(fill, dict):
                continue
            sell_mint = self.sell_ids.pop(fill.get("client_id"), None)
            if sell_mint is not None:
                self.sell_pending.pop(sell_mint, None)
                if fill.get("status") != "filled":
                    self.sell_fails[sell_mint] = \
                        self.sell_fails.get(sell_mint, 0) + 1
            got = self.pending.pop(fill.get("client_id"), None)
            if got and fill.get("status") == "filled":
                mint, ticket, px, floor = got
                if ticket > self.biggest_buy.get(mint, 0):
                    self.biggest_buy[mint] = ticket
                if mint not in self.book and px > 0:
                    self.book[mint] = dict(slot=slot, px=px, peak=px,
                                           stage=0, floor=floor,
                                           rq=self.coin(mint, slot).rq)
        account = msg.get("account") or {}
        if account.get("cash_lamports") is not None:
            self.cash = as_int(account.get("cash_lamports"), self.cash)
        if account.get("positions") is not None:
            held = {}
            for pos in account.get("positions") or []:
                if isinstance(pos, dict) and pos.get("mint"):
                    amount = as_int(pos.get("token_amount"))
                    if amount > 0:
                        held[pos["mint"]] = amount
            for mint in list(self.book):
                if mint not in held and mint in self.held:
                    if self.biggest_buy.get(mint, 0) >= SOL // 100:
                        self.closed_coins.add(mint)
                    del self.book[mint]
                    self.coin(mint, slot).rest_until = slot + 1200
            self.held = held
            for mint in held:
                if mint not in self.book:
                    c = self.coin(mint, slot)
                    px = c.price()
                    if px > 0:
                        self.book[mint] = dict(slot=slot, px=px, peak=px,
                                               stage=0, floor=px * 85 // 100,
                                               rq=c.rq)
        return self.decide(slot)

    # -- helpers -----------------------------------------------------
    def order(self, side, mint, **kw):
        self.serial += 1
        o = {"side": side, "mint": mint,
             "client_id": "%s-%06d" % (side, self.serial)}
        o.update(kw)
        return o

    @staticmethod
    def flow_stats(c, since):
        """Buy/sell lamports, distinct buyers, biggest buyer since a slot."""
        buy = sell = 0
        buyers = {}
        for s, wallet, is_buy, amount in reversed(c.flow):
            if s < since:
                break
            if is_buy:
                buy += amount
                buyers[wallet] = buyers.get(wallet, 0) + amount
            else:
                sell += amount
        top = max(buyers.values()) if buyers else 0
        return buy, sell, len(buyers), top

    @staticmethod
    def price_ago(c, slot, back):
        """Last sampled price at or before slot-back, else earliest sample."""
        target = slot - back
        found = None
        for s, px, _rq in c.path:
            if s <= target:
                found = px
            else:
                break
        if found is None and c.path:
            found = c.path[0][1]
        return found or 0

    # -- exits -------------------------------------------------------
    def exits(self, slot, budget):
        orders = []

        def emit(mint, amount, slip):
            o = self.order("sell", mint, token_amount=str(amount),
                           max_slippage_bps=slip)
            self.sell_pending[mint] = slot
            self.sell_ids[o["client_id"]] = mint
            orders.append(o)
        for mint in sorted(self.held):
            if len(orders) >= budget:
                break
            if self.sell_fails.get(mint, 0) >= 8:
                continue       # untradable; stop wasting order budget
            if slot - self.sell_pending.get(mint, -10 ** 9) < 300:
                continue       # a sell is already in flight / just failed
            c = self.coins.get(mint)
            rec = self.book.get(mint)
            amount = self.held[mint]
            if c is None or rec is None or amount <= 0 or rec["px"] <= 0:
                continue
            px = c.price()
            if px <= 0:
                continue
            if px > rec["peak"]:
                rec["peak"] = px
            gain = (px - rec["px"]) * BPS // rec["px"]
            off_peak = (rec["peak"] - px) * BPS // rec["peak"]
            bail = 0
            if c.complete:
                bail = 2500
            elif gain <= -STOP_BPS:
                bail = 3000
            elif rec["floor"] and px * 100 < rec["floor"] * 92:
                bail = 3000            # the shelf we bought off just broke
            elif gain >= TRAIL_ARM_BPS and off_peak >= TRAIL_BPS:
                bail = 2500
            elif slot - rec["slot"] >= TIMEBOX:
                bail = 2000
            elif c.last_trade and slot - c.last_trade >= STALE:
                bail = 2000
            elif rec["rq"] > 0 and c.rq * BPS < rec["rq"] * (BPS - DRAIN_BPS):
                bail = 3000
            if bail:
                emit(mint, amount, bail)
            elif rec["stage"] == 0 and gain >= BANK1_BPS:
                rec["stage"] = 1
                emit(mint, amount * BANK1_FRAC // 100, 1500)
            elif rec["stage"] == 1 and gain >= BANK2_BPS:
                rec["stage"] = 2
                emit(mint, amount * BANK2_FRAC // 100, 1500)
        return orders

    # -- entry signals -----------------------------------------------
    def signal(self, c, slot, slack, mode=None):
        """(score, floor_price) if this coin qualifies now, else None.

        slack 0..2 is the late-window pacing loosening.
        """
        if c.complete or not c.path:
            return None
        px = c.price()
        if px <= 0:
            return None
        reserve_lo = (6 * SOL) // (1 + 2 * slack)
        if c.rq < reserve_lo or c.rq > 65 * SOL:
            return None
        age = slot - c.first_slot
        peak = max(p for _s, p, _r in c.path)
        trough = min(p for _s, p, _r in c.path)
        buy, sell, n_buyers, top = self.flow_stats(c, slot - 350)
        if buy < SOL // 2 or n_buyers < max(3, 6 - 2 * slack):
            return None
        if top * BPS > buy * 3500:
            return None                # one wallet painting the tape
        recent = self.price_ago(c, slot, 300)
        if recent <= 0:
            return None
        recent_bps = (px - recent) * BPS // recent

        mode = mode or self.mode
        if mode == "shelf":
            # A real first leg, a real give-back, then a reclaim.
            if age < 700 - slack * 150:
                return None
            if peak * (100 + 15 * slack) < trough * 160:
                return None            # never actually pumped
            if not (peak * (52 - 8 * slack) // 100 <= px <= peak * (88 + 4 * slack) // 100):
                return None            # still at highs, or already dead
            floor = min(p for s, p, _r in c.path
                        if s >= slot - 1500) if age >= 400 else trough
            if px * 100 < floor * (108 - 4 * slack):
                return None            # no reclaim off the shelf yet
            if not (400 - slack * 200 <= recent_bps <= 3500):
                return None
            if buy * BPS < sell * (16000 - slack * 2500):
                return None
            score = (buy * BPS // (buy + sell + 1) + n_buyers * 130
                     + min(recent_bps, 3000) // 3 + c.rq // SOL * 5)
            return score, floor

        if mode == "accum":
            # Tight range, growing reserve, first push out of it.
            if age < 900 - slack * 200:
                return None
            window = [(s, p, r) for s, p, r in c.path if s >= slot - 900]
            if len(window) < 8:
                return None
            hi = max(p for _s, p, _r in window)
            lo = min(p for _s, p, _r in window)
            if hi * 100 > lo * 128:
                return None            # range is not tight
            rq_then = window[0][2]
            if rq_then <= 0 or c.rq * 100 < rq_then * (112 - slack * 4):
                return None            # reserve not quietly growing
            if not (250 - slack * 100 <= recent_bps <= 1800):
                return None
            if buy * BPS < sell * (18000 - slack * 2500):
                return None
            score = (buy * BPS // (buy + sell + 1) + n_buyers * 130
                     + min(recent_bps, 1800) // 2 + c.rq // SOL * 5)
            return score, lo

        # capit: crashed, sell climax passed, reclaiming off the trough.
        if age < 500 - slack * 100:
            return None
        if px > peak * 55 // 100:
            return None                # no real capitulation
        floor = min(p for s, p, _r in c.path if s >= slot - 1200)
        if px < floor * 106 // 100:
            return None
        _b1, sell_now, _n, _t = self.flow_stats(c, slot - 250)
        _b2, sell_all, _n2, _t2 = self.flow_stats(c, slot - 1000)
        sell_before = sell_all - sell_now
        if sell_before <= 0 or sell_now * 100 > sell_before * 45:
            return None                # sellers have not dried up
        if not (300 - slack * 150 <= recent_bps <= 3000):
            return None
        if buy * BPS < sell * (22000 - slack * 3000):
            return None
        score = (buy * BPS // (buy + sell + 1) + n_buyers * 130
                 + min(recent_bps, 3000) // 3 + c.rq // SOL * 5)
        return score, floor

    def entries(self, slot, budget):
        live_held = sum(1 for m in self.held
                        if self.sell_fails.get(m, 0) < 8)
        room = self.max_open - live_held
        if room <= 0 or budget <= 0 or self.cash < SOL // 20:
            return []
        elapsed = slot - (self.start_slot or slot)
        prospective = len(self.closed_coins) + sum(
            1 for m in self.held if self.biggest_buy.get(m, 0) >= SOL // 100)
        slack = 0
        if elapsed > 12000 and prospective < 20:
            slack = 1
        if elapsed > 24000 and prospective < 20:
            slack = 2
        if slot % 6000 < 25:           # forget long-dead coins, keep held
            for mint in [m for m, c in self.coins.items()
                         if m not in self.held
                         and slot - c.last_trade > 7000
                         and slot - (c.path[-1][0] if c.path else slot) > 7000]:
                del self.coins[mint]
        in_flight = {m for m, _t, _p, _f in self.pending.values()}
        ranked = []
        for mint, c in self.coins.items():
            if (mint in self.held or mint in in_flight or c.tried >= 1
                    or slot < c.rest_until or slot - c.last_trade > 350):
                continue
            # Primary idea first; when pacing slack kicks in, the other
            # two ideas may also fill the book (score bonus keeps the
            # primary idea ahead of any fallback candidate).
            tries = [(self.mode, 2000)]
            if slack >= 1:
                tries += [(m, 1000 - 500 * i) for i, m in enumerate(
                    m for m in MODES if m != self.mode)]
            for mode, bonus in tries:
                got = self.signal(c, slot, slack, mode)
                if got is not None:
                    ranked.append((-(got[0] + bonus), mint, got[1]))
                    break
        ranked.sort()
        orders = []
        cash_left = self.cash
        for _neg, mint, floor in ranked:
            if len(orders) >= min(budget, room):
                break
            c = self.coins[mint]
            cap = c.rq * self.order_bps // BPS
            ticket = min(cap * 95 // 100, TICKET_MAX,
                         cash_left * CASH_FRAC_BPS // BPS)
            if slack == 2:
                ticket = min(ticket, 12 * SOL // 100)  # guardrail tickets
            if ticket < TICKET_MIN:
                continue
            o = self.order("buy", mint, quote_lamports=str(ticket),
                           max_slippage_bps=1200)
            self.pending[o["client_id"]] = (mint, ticket, c.price(), floor)
            c.tried += 1
            cash_left -= ticket
            orders.append(o)
        return orders

    def decide(self, slot):
        orders = self.exits(slot, self.max_orders)
        orders += self.entries(slot, self.max_orders - len(orders))
        return orders[:self.max_orders]

    def handle(self, msg):
        if not isinstance(msg, dict):
            return None
        kind = msg.get("type")
        if kind == "hello":
            self.on_hello(msg)
            return None
        if kind != "batch":
            return None
        return self.on_batch(msg)


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if isinstance(msg, dict) and msg.get("type") == "done":
            break
        orders = bot.handle(msg)
        if orders is not None:
            out.write(json.dumps(
                {"type": "reply", "seq": msg.get("seq"), "orders": orders},
                separators=(",", ":")) + "\n")
            out.flush()


if __name__ == "__main__":
    main()
