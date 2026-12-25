#!/usr/bin/env python3
"""Protocol checks for main.py: run `python3 tests.py`."""
import json
import subprocess
import sys

SOL = 1_000_000_000


def batch(seq, slot, px_factor=1.0, rq_sol=20, buyers=8, account=None):
    vq = int(30 * SOL * px_factor)
    vt = 1_073_000_000_000_000
    events = []
    for i in range(buyers):
        events.append({
            "mint": "TESTMINT", "event": "TradeEvent", "user": "u%d" % i,
            "is_buy": i % 5 != 4, "sol_amount": str(SOL // 4),
            "virtual_quote_reserves": str(vq),
            "virtual_token_reserves": str(vt),
            "real_quote_reserves": str(rq_sol * SOL)})
    return {"type": "batch", "seq": seq, "slot": slot, "events": events,
            "marks": [], "fills": [],
            "account": account or {"cash_lamports": str(10 * SOL),
                                   "positions": []}}


def run(lines):
    proc = subprocess.run([sys.executable, "main.py"],
                          input="\n".join(lines) + "\n",
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return [json.loads(x) for x in proc.stdout.splitlines() if x.strip()]


def main():
    hello = json.dumps({"type": "hello",
                        "capital": {"lamports": 10 * SOL},
                        "caps": {"max_orders_per_batch": 4,
                                 "max_open_positions": 3,
                                 "max_order_bps_of_real_reserve": 100}})
    # Pump to 3x, retrace to ~1.9x, then reclaim: a shelf setup.
    lines = [hello, "not json", ""]
    seq = 0
    slot = 1_000_000
    path = ([1.0 + 0.1 * i for i in range(21)]          # to 3.0
            + [3.0 - 0.11 * i for i in range(1, 11)]    # down to 1.9
            + [1.9] * 6 + [1.95, 2.02, 2.10, 2.18, 2.26])
    for f in path:
        lines.append(json.dumps(batch(seq, slot, f)))
        seq += 1
        slot += 100
    lines.append(json.dumps({"type": "done"}))
    replies = run(lines)
    assert len(replies) == len(path), (len(replies), len(path))
    assert all(r["type"] == "reply" and r["seq"] == i
               for i, r in enumerate(replies))
    assert all(len(r["orders"]) <= 4 for r in replies)
    buys = [o for r in replies for o in r["orders"] if o["side"] == "buy"]
    assert buys, "shelf setup produced no buy"
    for o in buys:
        assert o["mint"] == "TESTMINT" and o["client_id"]
        assert 0 < int(o["quote_lamports"]) <= 45 * SOL // 100
        assert o["max_slippage_bps"] > 0
    # Determinism: identical tape, identical replies.
    assert run(lines) == replies
    # A held position that crashes gets a full sell.
    crash = [hello]
    acct = {"cash_lamports": str(9 * SOL),
            "positions": [{"mint": "TESTMINT",
                           "token_amount": "1000000"}]}
    for i, f in enumerate([2.2, 1.6, 1.2]):
        crash.append(json.dumps(batch(i, 2_000_000 + i * 100, f,
                                      account=acct)))
    replies2 = run(crash)
    sells = [o for r in replies2 for o in r["orders"] if o["side"] == "sell"]
    assert sells and sells[0]["token_amount"] == "1000000", replies2
    print("all protocol tests passed; buys=%d sells=%d"
          % (len(buys), len(sells)))


if __name__ == "__main__":
    main()
