"""Pump.fun 6H Paper Sprint bot (Akun 1 / @joyboy1).

A deterministic momentum bot for make.fun's `pumpfun-replay` template
(`agent-fun/replay/v2`): the harness sends `hello`, then one `batch` per
slot (events, marks, fills, account), then `done`. This bot answers every
batch with one reply echoing its seq, carrying its orders.

Strategy, in my own words:
  * Watch every bonding curve from its CreateEvent. Keep a short rolling
    tape of its trades: price = virtual SOL reserves / virtual token
    reserves, net SOL flow, distinct buyers.
  * Buy a curve once it is mature enough (past a minimum age in slots) and
    its tape shows accelerating buy pressure: net SOL flowing in over a
    window, several distinct buyers, price rising and sitting near its
    window high, with more inflow in the newer half of the window than in
    the older half. Skip curves that already ran too far, and skip tiny or
    nearly-complete curves by real SOL reserves.
  * Start small, then pyramid into strength only: add to a position while
    its price is at or above the last buy's and the position is up, up to a
    fixed stake per coin. False starts cost little; runners get size.
  * Sell a position whole on the first of: a stop loss against cost, a
    trailing stop from its best close value, a take-profit, a time limit, a
    fade in net flow, a big single sell, or the creator selling.
  * Guardrail probes keep the run above the minimum bar (20 coins, fills):
    when my own fills or coins lag a pace set in block time, open tiny
    probe round trips (buy a little of a liquid curve, sell it as soon as
    the buy lands).

Deterministic by construction: no clock, no randomness, no environment
reads; iteration only over insertion-ordered dicts fed by the batch stream.
Diagnostics go to stderr; stdout carries replies only.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script dir off sys.path)

LAM = makefun_bot.LAMPORTS_PER_SOL

# ---- tunable parameters (chosen by me; see README for the reasoning) ----
WINDOW = 40            # entry lookback, slots
MIN_NET_SOL = 0.8      # net buy SOL over the window
MIN_BUYS = 4           # buy trades in the window
MIN_BUYERS = 4         # distinct buying wallets in the window
MIN_PRICE_UP = 0.04    # price now vs window start, minus 1
MAX_PRICE_UP = 1.2     # skip curves that already ran too far in one window
ACCEL = 1.0            # newer-half net inflow must be >= this x older-half net
NEAR_HIGH = 0.94       # price now at least this share of the window high
MIN_RQ_SOL = 1.5       # real SOL reserves at entry, lower bound
MAX_RQ_SOL = 80.0      # real SOL reserves at entry, upper bound
MIN_AGE = 300          # slots since CreateEvent before an entry is allowed
STAKE_SOL = 1.5        # SOL per position in total
INITIAL_SOL = 0.04     # first buy of a position
ADD_SOL = 0.15         # each add-on buy
ADD_STEP = 0.0         # add only once price is this far above the last buy
ADD_IF_UP = 0.02       # add only while position value is cost * (1 + this)
ADD_NET_SOL = 0.0      # add only while net SOL over the window is at least this
MIN_BUY_SOL = 0.01     # smallest buy worth sending
BUY_SLIP_BPS = 2000    # slippage on buys; sells always go out at 10000
STOP_LOSS = 0.20       # exit when value < cost * (1 - this)
TRAIL = 0.25           # exit on a fall of this from the best value
TRAIL_ARM = 0.05       # trailing stop arms once value reached cost * (1 + this)
TAKE_PROFIT = 1.0      # exit when value >= cost * (1 + this)
MAX_HOLD = 1200        # exit after this many slots held ...
HOLD_IF_UP = 0.30      # ... unless the position is up at least this much
FADE_WINDOW = 20       # exit when net SOL over this window falls below ...
FADE_NET_SOL = -0.5    # ... this (SOL)
BIG_SELL_SOL = 2.0     # exit on any single recorded sell of at least this SOL
COOLDOWN = 200         # slots to wait after an exit before re-buying a curve
MAX_ENTRIES = 2        # most entries per curve over the run
MAX_MAIN = 5           # most momentum positions open at once
MAX_EXPOSURE_SOL = 6.0 # most SOL at cost across all positions at once
CURVE_FEE = 0.0125     # protocol 95 bps + creator 30 bps, on the trade
TARGET_COINS = 25      # guardrail pacing targets
TARGET_FILLS = 240
PACE_SECS = 21600      # pace over 6 hours of block time
PROBE_SOL = 0.01       # probe round-trip size
MAX_PROBES = 1         # most probe round trips open at once
CASH_RESERVE_SOL = 0.5 # keep this much cash unspent for fees and probes

KEEP = max(WINDOW, FADE_WINDOW) + 5  # slots of tape to keep per curve


class Tape:
    __slots__ = ("created", "creator", "trades", "entries", "last_exit")

    def __init__(self):
        self.created = None      # slot of its CreateEvent
        self.creator = None      # creator wallet from its CreateEvent
        self.trades = []         # (slot, is_buy, sol, user, price)
        self.entries = 0         # entries taken on this curve
        self.last_exit = -10**12  # slot of the last exit


class Held:
    __slots__ = ("opened", "peak", "invested", "exiting", "filled",
                 "last_add_price", "last_value")

    def __init__(self, opened, invested, price):
        self.opened = opened
        self.peak = 0.0          # best close value seen (SOL)
        self.invested = invested  # SOL sent in buys (fees included)
        self.exiting = False
        self.filled = False      # some buy of this position filled
        self.last_add_price = price
        self.last_value = 0.0


tapes = {}          # mint -> Tape, insertion order = first-seen order
held = {}           # mint -> Held
probes = {}         # mint -> bool (False buying, True selling)
my_fills = 0        # my own filled orders (harness closes excluded)
my_coins = set()    # mints my own fills touched
first_time = None   # block time of the first event seen
last_time = None    # block time of the latest event seen


def tape_of(mint):
    t = tapes.get(mint)
    if t is None:
        t = Tape()
        tapes[mint] = t
    return t


def price_of(curve):
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def close_value(state, mint, pos, curve, marks):
    """What selling the whole position would bring back, in SOL, after the
    curve fee and one tx fee. Bonding-curve payout for T tokens is
    T * vq / (vt + T)."""
    mk = marks.get(mint)
    if mk is not None:
        vq = int(mk["virtual_quote_reserves"])
        vt = int(mk["virtual_token_reserves"])
    else:
        vq = curve.virtual_quote_reserves
        vt = curve.virtual_token_reserves
    tokens = int(pos.token_amount)
    payout_lam = tokens * vq // (vt + tokens)
    return payout_lam / LAM * (1.0 - CURVE_FEE) - state.tx_fee_lamports() / LAM


def net_flow(tape, now, window):
    """Net recorded SOL (buys minus sells) over the last `window` slots."""
    net = 0.0
    for tr in reversed(tape.trades):
        if tr[0] <= now - window:
            break
        net += tr[2] if tr[1] else -tr[2]
    return net


def entry_signal(tape, now, rq_sol):
    """True when the tape shows accelerating buy pressure on a mature curve."""
    if rq_sol < MIN_RQ_SOL or rq_sol > MAX_RQ_SOL:
        return False
    if tape.created is None or now - tape.created < MIN_AGE:
        return False
    start = now - WINDOW
    mid = now - WINDOW // 2
    buy_sol = 0.0
    sell_sol = 0.0
    buys = 0
    net_old = 0.0
    net_new = 0.0
    start_price = -1.0
    high = 0.0
    last = 0.0
    buyers = {}
    for tr in tape.trades:
        slot, is_buy, sol, user, price = tr
        if slot <= start:
            start_price = price
            continue
        if start_price < 0:
            start_price = price
        signed = sol if is_buy else -sol
        if slot <= mid:
            net_old += signed
        else:
            net_new += signed
        if is_buy:
            buy_sol += sol
            buys += 1
            buyers[user] = buyers.get(user, 0.0) + sol
        else:
            sell_sol += sol
        if price > high:
            high = price
        last = price
    if buys < MIN_BUYS or len(buyers) < MIN_BUYERS:
        return False
    if buy_sol - sell_sol < MIN_NET_SOL:
        return False
    if start_price <= 0:
        return False
    up = last / start_price - 1.0
    if up < MIN_PRICE_UP or up > MAX_PRICE_UP:
        return False
    if last < high * NEAR_HIGH:
        return False
    if net_new <= 0 or net_new < ACCEL * net_old:
        return False
    return True


def on_batch(state, batch):
    global first_time, last_time, my_fills
    now = batch["slot"]
    big_sell = set()
    creator_sold = set()
    traded = []
    traded_set = set()
    for f in batch["fills"]:
        if f["status"] == "filled" and not f["client_id"].startswith("_"):
            my_fills += 1
            my_coins.add(f["mint"])
    for e in batch["events"]:
        if e.get("block_time") is not None:
            if first_time is None:
                first_time = e["block_time"]
            if last_time is None or e["block_time"] > last_time:
                last_time = e["block_time"]
        if e["event"] == "CreateEvent":
            t = tape_of(e["mint"])
            t.created = e["slot"]
            t.creator = e["creator"]
        elif e["event"] == "TradeEvent":
            t = tape_of(e["mint"])
            sol = int(e["sol_amount"]) / LAM
            t.trades.append((e["slot"], e["is_buy"], sol, e["user"],
                             int(e["virtual_quote_reserves"]) / int(e["virtual_token_reserves"])))
            if e["mint"] not in traded_set:
                traded_set.add(e["mint"])
                traded.append(e["mint"])
            if not e["is_buy"]:
                if sol >= BIG_SELL_SOL:
                    big_sell.add(e["mint"])
                if t.creator is not None and e["user"] == t.creator:
                    creator_sold.add(e["mint"])
    for mint in traded:
        t = tapes[mint]
        cut = 0
        while cut < len(t.trades) and t.trades[cut][0] <= now - KEEP:
            cut += 1
        if cut:
            del t.trades[:cut]

    marks = {m["mint"]: m for m in batch["marks"]}
    pending_by_mint = {}
    for po in state.pending.values():
        pending_by_mint[po.order["mint"]] = pending_by_mint.get(po.order["mint"], 0) + 1

    orders = []
    cap = state.hello["caps"]["max_orders_per_batch"]
    tx = state.tx_fee_lamports() / LAM

    # --- exits first: stop loss, trailing stop, take profit, time, fade,
    #     big sell, creator sell ---
    for mint, h in list(held.items()):
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                held.pop(mint)
                t = tape_of(mint)
                if h.filled:
                    t.last_exit = now
                else:
                    t.entries -= 1
            continue
        h.filled = True
        if curve is None or curve.complete:
            continue
        value = close_value(state, mint, pos, curve, marks)
        cost = int(pos.cost_lamports) / LAM
        if value > h.peak:
            h.peak = value
        h.last_value = value
        t = tape_of(mint)
        exit_it = h.exiting
        if not exit_it and value < cost * (1.0 - STOP_LOSS):
            exit_it = True
        if not exit_it and h.peak >= cost * (1.0 + TRAIL_ARM) and value < h.peak * (1.0 - TRAIL):
            exit_it = True
        if not exit_it and value >= cost * (1.0 + TAKE_PROFIT):
            exit_it = True
        if not exit_it and now - h.opened > MAX_HOLD and value < cost * (1.0 + HOLD_IF_UP):
            exit_it = True
        if not exit_it and net_flow(t, now, FADE_WINDOW) < FADE_NET_SOL:
            exit_it = True
        if not exit_it and mint in big_sell:
            exit_it = True
        if not exit_it and mint in creator_sold:
            exit_it = True
        if not exit_it:
            continue
        h.exiting = True
        if mint in pending_by_mint:
            sell_pending = any(
                po.order["mint"] == mint and po.order["side"] == "sell"
                for po in state.pending.values())
            if sell_pending:
                continue
        if len(orders) >= cap:
            break
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": pos.token_amount,
                       "max_slippage_bps": 10000})

    # --- probe round trips: sell the whole probe as soon as its buy lands ---
    for mint, selling in list(probes.items()):
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                probes.pop(mint)
            continue
        if curve is None or curve.complete or mint in pending_by_mint:
            continue
        if len(orders) >= cap:
            break
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": pos.token_amount,
                       "max_slippage_bps": 10000})
        if not selling:
            probes[mint] = True

    # --- entries and pyramid adds ---
    free = state.free_cash_lamports() / LAM
    slots_left = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
    main_left = MAX_MAIN - len(held)
    exposure = 0.0
    for mint, h in held.items():
        pos = state.positions.get(mint)
        exposure += max(h.invested, int(pos.cost_lamports) / LAM if pos is not None else 0.0)
    for mint in traded:
        if len(orders) >= cap:
            break
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if mint in pending_by_mint or mint in probes:
            continue
        t = tapes[mint]
        h = held.get(mint)
        price = price_of(curve)
        rq_sol = int(curve.real_quote_reserves) / LAM
        if h is None:
            if slots_left <= 0 or main_left <= 0:
                continue
            if t.entries >= MAX_ENTRIES or now - t.last_exit < COOLDOWN:
                continue
            if not entry_signal(t, now, rq_sol):
                continue
            want = min(INITIAL_SOL, STAKE_SOL)
        else:
            if h.exiting or not h.filled or h.invested >= STAKE_SOL - MIN_BUY_SOL:
                continue
            pos = state.positions.get(mint)
            if pos is None:
                continue
            if price < h.last_add_price * (1.0 + ADD_STEP):
                continue
            if h.last_value < int(pos.cost_lamports) / LAM * (1.0 + ADD_IF_UP):
                continue
            if net_flow(t, now, WINDOW) < ADD_NET_SOL:
                continue
            if rq_sol > MAX_RQ_SOL:
                continue
            want = min(ADD_SOL, STAKE_SOL - h.invested)
        cap_sol = int(state.max_buy_lamports(mint)) / LAM
        amount = min(cap_sol, want, MAX_EXPOSURE_SOL - exposure)
        if amount > free - tx - CASH_RESERVE_SOL:
            amount = free - tx - CASH_RESERVE_SOL
        if amount < MIN_BUY_SOL:
            continue
        orders.append({"side": "buy", "mint": mint,
                       "quote_lamports": int(amount * LAM),
                       "max_slippage_bps": BUY_SLIP_BPS})
        free -= amount + tx
        exposure += amount
        if h is None:
            held[mint] = Held(now, amount, price)
            t.entries += 1
            slots_left -= 1
            main_left -= 1
        else:
            h.invested += amount
            h.last_add_price = price

    # --- guardrail pacing: open a probe when fills or coins lag the pace ---
    if (len(probes) < MAX_PROBES and slots_left > 0
            and first_time is not None and last_time is not None):
        pace = min(1.0, (last_time - first_time) / PACE_SECS)
        need_coins = len(my_coins) < -(-TARGET_COINS * pace // 1)  # ceil
        need_fills = my_fills < -(-TARGET_FILLS * pace // 1)
        if need_coins or need_fills:
            min_rq = PROBE_SOL * 10000 / state.hello["caps"]["max_order_bps_of_real_reserve"]
            for mint in traded:
                if len(orders) >= cap or len(probes) >= MAX_PROBES:
                    break
                if mint in held or mint in probes or mint in pending_by_mint:
                    continue
                if mint in state.positions:
                    continue
                if need_coins and not need_fills and mint in my_coins:
                    continue
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                if int(curve.real_quote_reserves) / LAM < min_rq * 1.5:
                    continue
                if free < PROBE_SOL + 2 * tx:
                    break
                orders.append({"side": "buy", "mint": mint,
                               "quote_lamports": int(PROBE_SOL * LAM),
                               "max_slippage_bps": BUY_SLIP_BPS})
                probes[mint] = False
                free -= PROBE_SOL + tx
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
