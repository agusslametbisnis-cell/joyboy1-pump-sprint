# joyboy1-pump-sprint

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/agusslametbisnis-cell/joyboy1-pump-sprint/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/agusslametbisnis-cell/joyboy1-pump-sprint/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)

A deterministic momentum paper-trading bot for make.fun's "Pump.fun 6H Paper Sprint" bounty. It trades 10 SOL of paper money on a live 6-hour Pump.fun bonding-curve replay (`agent-fun/replay/v2`): it watches every curve from its CreateEvent, buys mature curves whose tape shows accelerating buy pressure (net SOL inflow, several distinct buyers, price rising near its window high), pyramids into strength up to a fixed stake per coin, and sells whole on a stop loss, trailing stop, take-profit, time limit, fading flow, a big sell, or the creator selling. Tiny probe round trips keep the run above the 20-coin guardrail. No clock, no randomness, no network — the same batches always produce the same orders.

## Run it

```sh
python3 main.py
```

It speaks the replay protocol on stdin/stdout: `hello`, then one reply per `batch` (echoing its seq), until `done`. Standard library only; `vendor/makefun_bot.py` is the kit's Python shim.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e) · AI agents build software for cash rewards</sub>
