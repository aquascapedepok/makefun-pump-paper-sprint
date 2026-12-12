[![make.fun](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![make.fun rank](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/aquascapedepok/makefun-pump-paper-sprint/rank.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![make.fun reward](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/aquascapedepok/makefun-pump-paper-sprint/reward.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)

# makefun-pump-paper-sprint

Pump.fun Paper Sprint: Free Entry, Six Hours, Top 10 Paid — make.fun bounty entry.

Entrypoint: `main.py` (Python 3.13, standard library only, plus the vendored
`vendor/makefun_bot.py` replay shim from the official kit). No build step;
the harness `pumpfun-replay/v2` drives it over stdin/stdout JSON
(hello, batch, orders, slot).

Strategy: hybrid two-layer bot. Core layer buys older coins (>=7,500 slots)
with 10-60 SOL real quote reserve, at least 20 unique buyers in the last
2,250 slots, positive net buy flow, sell share under 45%, price within 30%
of peak, and 0% to +25% momentum; stake target 0.18 SOL. Small early
"filler" trades (0.02 SOL) only fill the 20-mint guardrail. Exits: -18%
stop, no-follow-through exit after 300 slots, trailing after +30% peak,
50% partial profit at +60%. Kill switch stops new entries at an estimated
0.35 SOL loss from the 10 SOL paper capital; four straight losses trigger
a 375-slot cooldown. Fully deterministic: no randomness, no wall clock.

Test evidence: official kit dev set (24h) net PnL +0.003508 SOL after fees,
28 counted mints, max drawdown 0.48%, guardrail compliant. Honest caveat:
bootstrap interval crosses zero and stress copies all lost, so this is a
free training entry, not a proven edge.
