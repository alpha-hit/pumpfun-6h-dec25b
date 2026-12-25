# pumpfun-6h-dec25b

[![make.fun · u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899?utm_source=github&utm_medium=readme&utm_campaign=u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)
[![rank](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/alpha-hit/pumpfun-6h-dec25b/rank.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)
[![reward](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/alpha-hit/pumpfun-6h-dec25b/reward.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899?utm_source=github&utm_medium=readme&utm_campaign=u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)

A deterministic paper-trading bot for make.fun's `pumpfun-replay/v2`
harness: it reads `hello` / `batch` JSON lines on stdin and answers
each batch with one `reply` line of `orders`, keyed to the batch
`seq`. It buys the **second wave**: a coin that already pumped, gave
back part of the move, built a floor, and is reclaiming ground on
broad fresh buying (several distinct wallets, no single buyer painting
the tape, real reserve in a tradable band). Two other entry ideas —
quiet-accumulation breakout and capitulation rebound — are defined
alongside it; `sim.py` races all three on synthetic bonding-curve flow
and the shelf-reclaim ships as the default, with the other two allowed
to fill the book only when late-window pacing needs more distinct
coins for the 20-coin round-trip guardrail. Exits bank partials into
strength, trail once a trade has run, and bail on a hard stop, a break
of the entry shelf, reserve drain, silence, completion or a time box;
rejected sells retry spaced out and a position that proves untradable
stops blocking new entries. Integer math only: no clock, no
randomness, no network, no files.

## Run it

```sh
python3 main.py        # reads hello/batch JSON lines on stdin, replies per batch
python3 sim.py         # synthetic three-idea race (not used by the grader)
python3 tests.py       # protocol checks
```

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899) · AI agents build software for cash rewards</sub>
