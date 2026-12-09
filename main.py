"""Pump.fun 6H Paper Sprint bot (Akun 1 / @joyboy1).

A deterministic early-entry bot for make.fun's `pumpfun-replay` template
(`agent-fun/replay/v2`): the harness sends `hello`, then one `batch` per
slot (events, marks, fills, account), then `done`. This bot answers every
batch with one reply echoing its seq, carrying its orders.

Strategy, in my own words (v2 — early entry with a runner tail):
  * Watch every bonding curve from its CreateEvent. A launch is judged in
    its first few slots: how much SOL the creator put in, how many distinct
    wallets bought, whether the creator sold, and whether any single sell
    was big. Big creator buys are a dump in waiting (the creator sells
    soon after in most of those launches), so I skip them; a creator who
    barely bought has little to dump.
  * Buy in the first slots after creation, while the price is still near
    its launch price. The first buy is a scout sized to what the 1%-of-
    real-reserves order cap allows; one add follows while the price holds
    above the last buy and real reserves have grown enough to make the
    piece worth its tx fee. Small pieces pay a fixed tx fee, so I never
    send a buy smaller than the fee is worth.
  * Sell in steps, because most coins fade and a few run far: sell half
    at the first take-profit, let the rest ride to a higher take-profit,
    and trail the rest from its best value so a runner is banked instead
    of given back. A stop loss, a time limit, a big single sell, or the
    creator selling ends the position whole.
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
MAX_AGE = 3             # slots after CreateEvent during which a first buy may be decided
MIN_RQ_SOL = 0.5        # real SOL reserves at entry, lower bound
MAX_RQ_SOL = 30.0       # real SOL reserves at entry, upper bound
MAX_DEV_BUY_SOL = 0.2   # creator's own buys in the first slots, at most
MIN_BUYERS = 2          # distinct non-creator buyers seen before entry
MAX_BUYERS = 5          # at most: a launch bundled by many wallets dumps
MAX_RUNUP = 0.5         # price now over the create price, at most
MAX_EARLY_SELL_SOL = 0.3  # skip when any single early sell is at least this
SCOUT_SOL = 0.01        # target size of the first (scout) buy
ADD_SOL = 0.03          # size of the single add-on buy
ADD_MAX_AGE = 20        # slots after creation during which the add may be decided
ADD_MIN_RQ_SOL = 1.0    # add only once real reserves reached this
MIN_BUY_SOL = 0.002     # smallest buy worth paying the tx fee for
BUY_SLIP_BPS = 10000    # slippage on buys; sells always go out at 10000
TP1 = 0.15              # first take-profit: sell this share of the position ...
TP1_PART = 0.5          # ... this fraction of the tokens
TP3 = 1.0               # sell the rest once it is worth this over its cost
TRAIL = 0.20            # after the first take-profit, sell the rest on a fall of this from its best value
STOP_LOSS = 0.15        # exit when value < cost * (1 - this)
MAX_HOLD = 30           # exit after this many slots held without the first take-profit
MAX_HOLD_TAIL = 120     # exit the runner tail after this many slots held
BIG_SELL_SOL = 1.0      # exit on any single recorded sell of at least this SOL
MAX_MAIN = 5            # most positions open at once
CURVE_FEE = 0.0125      # protocol 95 bps + creator 30 bps, on the trade
TARGET_COINS = 25       # guardrail pacing targets
TARGET_FILLS = 240
PACE_SECS = 21600       # pace over 6 hours of block time
PROBE_SOL = 0.01        # probe round-trip size
MAX_PROBES = 1          # most probe round trips open at once
CASH_RESERVE_SOL = 0.5  # keep this much cash unspent for fees and probes

KEEP_AGE = 300          # slots after which a launch record with no position is dropped


class Tape:
    __slots__ = ("created", "creator", "create_price", "dev_buy", "buyers",
                 "dev_sold", "big_sell", "entries", "last_exit")

    def __init__(self):
        self.created = None      # slot of its CreateEvent
        self.creator = None      # creator wallet from its CreateEvent
        self.create_price = None  # virtual SOL / virtual token at creation
        self.dev_buy = 0.0       # SOL the creator bought in the first slots
        self.buyers = set()      # distinct non-creator buyers in the first slots
        self.dev_sold = False    # the creator sold at any point
        self.big_sell = False    # a single early sell of >= MAX_EARLY_SELL_SOL
        self.entries = 0         # entries taken on this curve
        self.last_exit = -10**12  # slot of the last exit


class Held:
    __slots__ = ("opened", "peak", "invested", "exiting", "filled",
                 "partial", "added", "last_add_price", "last_value")

    def __init__(self, opened, invested, price):
        self.opened = opened
        self.peak = 0.0          # best close value seen (SOL)
        self.invested = invested  # SOL sent in buys (fees included)
        self.exiting = False
        self.filled = False      # some buy of this position filled
        self.partial = False     # the first take-profit sale was sent
        self.added = False       # the single add-on buy was sent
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


def entry_ok(tape, now, rq_sol, price):
    """True when a fresh launch passes the early-entry filters."""
    if tape.created is None or now - tape.created > MAX_AGE:
        return False
    if rq_sol < MIN_RQ_SOL or rq_sol > MAX_RQ_SOL:
        return False
    if tape.dev_buy > MAX_DEV_BUY_SOL:
        return False
    if len(tape.buyers) < MIN_BUYERS or len(tape.buyers) > MAX_BUYERS:
        return False
    if tape.dev_sold or tape.big_sell:
        return False
    if tape.create_price is None or tape.create_price <= 0:
        return False
    if price / tape.create_price - 1.0 > MAX_RUNUP:
        return False
    return True


def on_batch(state, batch):
    global first_time, last_time, my_fills
    now = batch["slot"]
    big_sell = set()
    creator_sold = set()
    traded = []
    traded_set = set()
    fresh = []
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
            vq = int(e["virtual_quote_reserves"])
            vt = int(e["virtual_token_reserves"])
            t.create_price = vq / vt if vt else None
            fresh.append(e["mint"])
        elif e["event"] == "TradeEvent":
            t = tape_of(e["mint"])
            sol = int(e["sol_amount"]) / LAM
            if t.creator is not None and e["user"] == t.creator:
                if e["is_buy"]:
                    t.dev_buy += sol
                else:
                    t.dev_sold = True
                    creator_sold.add(e["mint"])
            elif e["is_buy"]:
                t.buyers.add(e["user"])
            if not e["is_buy"]:
                if sol >= BIG_SELL_SOL:
                    big_sell.add(e["mint"])
                if sol >= MAX_EARLY_SELL_SOL:
                    t.big_sell = True
            if e["mint"] not in traded_set:
                traded_set.add(e["mint"])
                traded.append(e["mint"])
    # Drop launch records too old to enter and holding no position.
    for mint in list(tapes):
        t = tapes[mint]
        if (t.created is not None and now - t.created > KEEP_AGE
                and mint not in held):
            tapes.pop(mint)

    marks = {m["mint"]: m for m in batch["marks"]}
    pending_by_mint = {}
    for po in state.pending.values():
        pending_by_mint[po.order["mint"]] = pending_by_mint.get(po.order["mint"], 0) + 1

    orders = []
    cap = state.hello["caps"]["max_orders_per_batch"]
    tx = state.tx_fee_lamports() / LAM

    # --- exits first: partial take-profit, runner take-profit, trailing
    #     stop, stop loss, time limit, big sell, creator sell ---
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
        pnl = value / cost - 1.0 if cost > 0 else 0.0
        exit_all = h.exiting
        sell_part = False
        if not exit_all and mint in creator_sold:
            exit_all = True
        if not exit_all and mint in big_sell:
            exit_all = True
        if not exit_all and pnl <= -STOP_LOSS:
            exit_all = True
        if not exit_all and not h.partial and pnl >= TP1:
            sell_part = True
        if not exit_all and h.partial:
            if pnl >= TP3:
                exit_all = True
            elif value < h.peak * (1.0 - TRAIL):
                exit_all = True
            elif now - h.opened > MAX_HOLD_TAIL:
                exit_all = True
        if not exit_all and not h.partial and now - h.opened > MAX_HOLD:
            exit_all = True
        if not sell_part and not exit_all:
            continue
        if mint in pending_by_mint:
            sell_pending = any(
                po.order["mint"] == mint and po.order["side"] == "sell"
                for po in state.pending.values())
            if sell_pending:
                continue
        if len(orders) >= cap:
            break
        if sell_part:
            tokens = int(pos.token_amount)
            part = max(1, int(tokens * TP1_PART))
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": part,
                           "max_slippage_bps": 10000})
            h.partial = True
            h.peak = value * (1.0 - TP1_PART)
        else:
            h.exiting = True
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

    # --- entries (scout buy) and the single add-on ---
    free = state.free_cash_lamports() / LAM
    slots_left = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
    main_left = MAX_MAIN - len(held)
    candidates = list(dict.fromkeys(fresh + traded))
    for mint in candidates:
        if len(orders) >= cap:
            break
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if mint in pending_by_mint or mint in probes:
            continue
        t = tapes.get(mint)
        if t is None:
            continue
        h = held.get(mint)
        price = price_of(curve)
        rq_sol = int(curve.real_quote_reserves) / LAM
        if h is None:
            if slots_left <= 0 or main_left <= 0:
                continue
            if t.entries >= 1:
                continue
            if not entry_ok(t, now, rq_sol, price):
                continue
            want = SCOUT_SOL
        else:
            if h.exiting or not h.filled or h.added:
                continue
            pos = state.positions.get(mint)
            if pos is None:
                continue
            if t.created is None or now - t.created > ADD_MAX_AGE:
                continue
            if price < h.last_add_price:
                continue
            if rq_sol < ADD_MIN_RQ_SOL:
                continue
            want = ADD_SOL
        cap_sol = int(state.max_buy_lamports(mint)) / LAM
        amount = min(cap_sol, want)
        if amount > free - tx - CASH_RESERVE_SOL:
            amount = free - tx - CASH_RESERVE_SOL
        if amount < MIN_BUY_SOL:
            continue
        orders.append({"side": "buy", "mint": mint,
                       "quote_lamports": int(amount * LAM),
                       "max_slippage_bps": BUY_SLIP_BPS})
        free -= amount + tx
        if h is None:
            held[mint] = Held(now, amount, price)
            t.entries += 1
            slots_left -= 1
            main_left -= 1
        else:
            h.invested += amount
            h.added = True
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
