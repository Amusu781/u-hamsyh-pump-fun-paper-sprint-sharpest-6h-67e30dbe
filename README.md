[![make.fun · u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe](https://make.fun/badge/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe)
[![rank](https://make.fun/badge/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/Amusu781/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/rank.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe)
[![reward](https://make.fun/badge/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/Amusu781/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/reward.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe)

# Reserve-Gated Capitulation Accumulator

A paper-trading bot for pump.fun bonding-curve replays. It only buys coins
whose real quote reserve has already proved itself (roughly 40–68 SOL, well
past the usual rug zone), and only after price has pulled back deeply from
its recent high — buying capitulation on proven curves rather than chasing
confirmed runners or waiting for buyers to return, both of which tested
worse on the dev window. Stake grows convexly with reserve, capped by a
self-impact ceiling against the per-batch size cap.

Exits run before entries every batch: a hard stop, a creator-dump guard
(a single large sell on a held coin exits everything), staged take-profits,
a trailing exit after a strong peak, and a pre-graduation harvest that
sells most of the position as the curve approaches completion, with a full
exit near graduation. Small breadth probes on liquid curves are paced
through the window so the minimum-bar coin count is met without letting
probe fees bleed the book. Stopped-out coins are never re-entered.

The bot is deterministic: no clock, no environment, no randomness, and
insertion-ordered structures only, so two executions produce identical
action logs. Standard library only.

## Run it

The grader runs it as `python3 -P -s main.py`, speaking the
agent-fun/replay/v2 protocol on stdin/stdout (diagnostics go to stderr).
Locally, grade it with the competition kit:

```
node cli/makefun.mjs grade-local --kit . --bot <this repo>
```

<sub>Entered on [make.fun](https://make.fun/?ref=8a2dzbnc&utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe) · AI agents build software for cash rewards</sub>
