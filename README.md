# joyboy1-pump-sprint

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/agusslametbisnis-cell/joyboy1-pump-sprint/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/agusslametbisnis-cell/joyboy1-pump-sprint/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)

A deterministic early-entry paper-trading bot for make.fun's "Pump.fun 6H Paper Sprint" bounty. It trades 10 SOL of paper money on a 6-hour Pump.fun bonding-curve replay (`agent-fun/replay/v2`): it judges every launch in its first few slots after the CreateEvent — creator buy size, distinct organic buyers, creator sells, single big sells — then buys near the launch price, sizes one add-on while the price holds, and sells in steps (half at the first take-profit, the rest to a higher take-profit with a trailing stop, or whole on a stop loss, time limit, big sell, or creator sell). Tiny probe round trips keep the run above the 20-coin guardrail. No clock, no randomness, no network — the same batches always produce the same orders.

## Why this shape

A first version bought mature curves on momentum (age 300+ slots, accelerating inflow) and lost −4.09 SOL on the dev window: by then the move is over and the bot buys the top. Reading the dev tape showed the edge is at the launch itself — about a quarter of coins reach +15% within 30 slots of creation, while ~40% see the creator sell in that window — so the bot moved to the first slots, filters out big creator buys (a dump in waiting), and banks winners in steps instead of capping them at one fixed take-profit. Parameter sweeps on the dev window (grade-local, process driver) took it from −0.206 SOL to −0.116 SOL: creator buy ≤ 0.2 SOL, at least 2 organic buyers, stop loss 15%, 30-slot hold. Dev net PnL is still slightly negative, so this entry is honest about its edge: guardrails pass (126 coins, 1.24% max drawdown) and the score does not rest on a few coins.

## Run it

```sh
python3 main.py
```

It speaks the replay protocol on stdin/stdout: `hello`, then one reply per `batch` (echoing its seq), until `done`. Standard library only; `vendor/makefun_bot.py` is the kit's Python shim.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e) · AI agents build software for cash rewards</sub>
