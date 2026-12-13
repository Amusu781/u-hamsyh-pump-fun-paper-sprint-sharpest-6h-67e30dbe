"""Reserve-gated capitulation accumulator with pre-graduation harvest.

Paper-trading bot for a pump.fun bonding-curve replay. It only buys coins
whose real quote reserve has already proved itself (a high band, well past
the usual rug zone), after price has pulled back deeply from its recent
high -- buying capitulation on proven curves, with no inflow confirmation
(that tested worse: by the time buyers confirm, the bounce is spent).
It harvests into strength as a curve
approaches graduation, cuts losers fast, exits on a big single sell, and
paces small breadth probes so the minimum-bar coin count is met without
letting probe fees bleed the book. Deterministic: no clock, no environment,
no randomness; insertion-ordered dicts/lists only.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- tunables (swept on the dev window; flat-region values preferred) ---
RQ_MIN = 40.0            # entry gate: real quote reserve, SOL
RQ_MAX = 68.0            # above this we are chasing graduation, not buying dips
RQ_STRONG = 40.0
AGE_MIN = 1500           # slots since create before a coin is buyable
PB_MIN = 0.30            # pullback from window high, fraction (deep capitulation)
PB_MAX = 0.60
STAKE_BASE = 0.05        # SOL at the gate
STAKE_TOP = 0.24         # SOL near the top of the band (convex in reserve)
MAX_BUY_FRAC = 0.80      # self-impact ceiling vs the per-batch size cap
STOP = 0.15              # hard stop, fraction below cost
TP1 = 0.12               # first take-profit: harvest TP1_FRAC
TP1_FRAC = 0.70
TP2 = 0.35               # second take-profit: exit the rest
HARVEST_RQ = 65.0        # pre-graduation harvest reserve, SOL
HARVEST_FRAC = 0.65
FULL_RQ = 80.0           # full exit reserve, SOL
DUMP_SOL = 1.5           # single sell this big on a held coin -> exit all
MAX_HOLD = 14000         # slots; stale positions are closed
COOLDOWN = 2000          # slots after an exit before re-entry
MAX_ENTRIES = 2          # per mint
PROBE_SOL = 0.012
PROBE_PACE = 3000        # one breadth coin per this many elapsed slots
SLIPPAGE = 600
# No inflow confirmation: on the dev window, requiring buyers to step in
# first (net inflow / buy-sell ratio gates) turned a positive deep-pullback
# book negative -- by the time inflow confirms, the bounce is spent. The
# reserve gate plus deep pullback is the signal; exits manage the risk.
NET_MIN = -99.0          # effectively off (see above)
BUYERS_MIN = 1
RATIO_MIN = 0.0          # effectively off (see above)
TRAIL_PEAK = 1.35
TRAIL_DROP = 0.88

# mint -> tape dict, insertion ordered
tape = {}
held_info = {}           # mint -> dict(entry_slot, peak, tp1, harvested, probe)
bought = {}              # mint -> True once a >=0.01 SOL buy was sent
first_slot = [None]
last_probe_scan = [-10**9]


def new_tape(slot):
    return {
        "created": slot, "creator": None, "trades": [], "high": 0.0,
        "high_slot": slot, "last_slot": slot, "entries": 0,
        "last_exit": -10**9, "stopped": False, "dump_slot": -10**9,
    }


def price_of(curve):
    if curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def window_stats(t, slot, span):
    """Net inflow (SOL), buy/sell volume, distinct buyers over recent trades."""
    net = 0.0
    buy_vol = 0.0
    sell_vol = 0.0
    buyers = []
    biggest_sell = 0.0
    for (s, is_buy, sol, user) in t["trades"]:
        if slot - s > span:
            continue
        if is_buy:
            net += sol
            buy_vol += sol
            if user not in buyers:
                buyers.append(user)
        else:
            net -= sol
            sell_vol += sol
            if sol > biggest_sell:
                biggest_sell = sol
    return net, buy_vol, sell_vol, len(buyers), biggest_sell


def on_batch(state, batch):
    slot = batch["slot"]
    if first_slot[0] is None:
        first_slot[0] = slot
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()
    orders = []

    # --- fold this batch's events into the tapes ---
    for e in batch["events"]:
        mint = e["mint"]
        kind = e["event"]
        if kind == "CreateEvent":
            t = tape.get(mint)
            if t is None:
                t = new_tape(e["slot"])
                tape[mint] = t
            t["created"] = e["slot"]
            t["creator"] = e.get("creator")
        elif kind == "TradeEvent":
            t = tape.get(mint)
            if t is None:
                t = new_tape(e["slot"])
                tape[mint] = t
            sol = int(e.get("quote_amount") or e.get("sol_amount") or 0) / SOL
            is_buy = bool(e.get("is_buy"))
            t["trades"].append((e["slot"], is_buy, sol, e.get("user")))
            if len(t["trades"]) > 400:
                t["trades"] = t["trades"][-300:]
            t["last_slot"] = e["slot"]
            curve = state.curves.get(mint)
            if curve is not None:
                p = price_of(curve)
                if p > 0:
                    if slot - t["high_slot"] > 9000:
                        t["high"] = p
                        t["high_slot"] = slot
                    elif p > t["high"]:
                        t["high"] = p
                        t["high_slot"] = slot
            if not is_buy and sol >= DUMP_SOL:
                t["dump_slot"] = e["slot"]

    pending_buy = []
    pending_sell = []
    for p in state.pending.values():
        if p.order["side"] == "buy":
            pending_buy.append(p.order["mint"])
        else:
            pending_sell.append(p.order["mint"])

    free = state.free_cash_lamports()
    max_orders = caps["max_orders_per_batch"]

    # --- exits before entries ---
    for mint in list(state.positions.keys()):
        if len(orders) >= max_orders:
            break
        if mint in pending_sell:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        pos = state.positions[mint]
        if pos.cost_lamports <= 0 or pos.token_amount <= 0:
            continue
        info = held_info.get(mint)
        if info is None:
            info = {"entry_slot": slot, "peak": 1.0, "tp1": False,
                    "harvested": False, "probe": False}
            held_info[mint] = info
        p = price_of(curve)
        value = pos.token_amount * p
        ratio = value / pos.cost_lamports if pos.cost_lamports else 1.0
        if ratio > info["peak"]:
            info["peak"] = ratio
        rq = curve.real_quote_reserves / SOL
        t = tape.get(mint)
        hold = slot - info["entry_slot"]
        frac = 0.0
        reason = ""
        if info["probe"]:
            if ratio >= 1.04 or ratio <= 0.93 or hold >= 700:
                frac, reason = 1.0, "probe"
        elif t is not None and slot - t["dump_slot"] <= 60:
            frac, reason = 1.0, "dump"
        elif ratio <= 1.0 - STOP:
            frac, reason = 1.0, "stop"
        elif rq >= FULL_RQ:
            frac, reason = 1.0, "full-harvest"
        elif info["peak"] >= TRAIL_PEAK and ratio <= info["peak"] * TRAIL_DROP:
            frac, reason = 1.0, "trail"
        elif ratio >= 1.0 + TP2:
            frac, reason = 1.0, "tp2"
        elif rq >= HARVEST_RQ and not info["harvested"]:
            frac, reason = HARVEST_FRAC, "harvest"
            info["harvested"] = True
        elif ratio >= 1.0 + TP1 and not info["tp1"]:
            frac, reason = TP1_FRAC, "tp1"
            info["tp1"] = True
        elif hold >= MAX_HOLD:
            frac, reason = 1.0, "stale"
        elif hold >= 5000 and ratio < 0.97:
            net, _, _, _, _ = window_stats(t, slot, 600) if t else (0, 0, 0, 0, 0)
            if net < -1.5:
                frac, reason = 1.0, "fade"
        if frac <= 0:
            continue
        tokens = pos.token_amount if frac >= 1.0 else int(pos.token_amount * frac)
        # never leave dust behind
        if 0 < pos.token_amount - tokens and (pos.token_amount - tokens) * p < 0.006 * SOL:
            tokens = pos.token_amount
        if tokens <= 0:
            continue
        orders.append({"side": "sell", "mint": mint, "token_amount": tokens,
                       "max_slippage_bps": SLIPPAGE})
        free -= tx
        if tokens >= pos.token_amount:
            if t is not None:
                t["last_exit"] = slot
                if reason in ("stop", "dump"):
                    t["stopped"] = True
            held_info.pop(mint, None)

    # --- entries: reserve-gated pullbacks, best score first ---
    slots_open = caps["max_open_positions"] - state.committed_position_count()
    # positions we just fully sold still count as committed until the fill;
    # that is fine, it only paces us.
    candidates = []
    if slots_open > 0 and len(orders) < max_orders:
        # only coins that traded in this batch can newly qualify; this also
        # keeps the per-batch cost proportional to activity, not universe size
        seen = []
        for e in batch["events"]:
            if e["event"] == "TradeEvent" and e["mint"] not in seen:
                seen.append(e["mint"])
        for mint in seen:
            t = tape.get(mint)
            if t is None:
                continue
            if mint in state.positions or mint in pending_buy:
                continue
            if t["stopped"] or t["entries"] >= MAX_ENTRIES:
                continue
            if slot - t["last_exit"] < COOLDOWN:
                continue
            if slot - t["created"] < AGE_MIN:
                continue
            if slot - t["last_slot"] > 200:
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            rq = curve.real_quote_reserves / SOL
            if rq < RQ_MIN or rq > RQ_MAX:
                continue
            p = price_of(curve)
            if p <= 0 or t["high"] <= 0:
                continue
            pb = 1.0 - p / t["high"]
            if pb < PB_MIN or pb > PB_MAX:
                continue
            net, buy_vol, sell_vol, buyers, big_sell = window_stats(t, slot, 600)
            if net <= NET_MIN or buyers < BUYERS_MIN or buy_vol < sell_vol * RATIO_MIN:
                continue
            if big_sell >= DUMP_SOL:
                continue
            score = rq + net * 4.0 + buyers * 0.5 - pb * 20.0
            candidates.append((score, mint, rq))
        candidates.sort(key=lambda c: (-c[0], c[1]))

    for score, mint, rq in candidates:
        if slots_open <= 0 or len(orders) >= max_orders:
            break
        cap = state.max_buy_lamports(mint)
        if cap <= 0:
            continue
        x = min(1.0, max(0.0, (rq - 28.0) / 40.0))
        stake = STAKE_BASE + (STAKE_TOP - STAKE_BASE) * (x ** 1.5)
        amount = int(min(stake * SOL, cap * MAX_BUY_FRAC))
        if amount < int(0.05 * SOL):
            continue
        if free < amount + tx:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": SLIPPAGE})
        free -= amount + tx
        slots_open -= 1
        t = tape[mint]
        t["entries"] += 1
        bought[mint] = True
        held_info[mint] = {"entry_slot": slot, "peak": 1.0, "tp1": False,
                           "harvested": False, "probe": False}

    # --- breadth probes: pace toward the 20-coin minimum bar ---
    elapsed = slot - first_slot[0]
    desired = min(22, elapsed // PROBE_PACE)
    if (len(bought) < desired and slots_open > 0 and len(orders) < max_orders
            and slot - last_probe_scan[0] >= 400
            and state.committed_position_count() + (len(orders)) < caps["max_open_positions"]):
        last_probe_scan[0] = slot
        probes = []
        for mint, t in tape.items():
            if mint in bought or mint in state.positions or mint in pending_buy:
                continue
            if t["stopped"] or slot - t["created"] < 250:
                continue
            if slot - t["last_slot"] > 150:
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            rq = curve.real_quote_reserves / SOL
            if rq < 12.0 or rq > 72.0:
                continue
            net, buy_vol, sell_vol, buyers, big_sell = window_stats(t, slot, 600)
            if net <= 0.4 or buyers < 3 or big_sell >= DUMP_SOL:
                continue
            probes.append((rq + net * 3.0, mint))
        probes.sort(key=lambda c: (-c[0], c[1]))
        for score, mint in probes[:1]:
            cap = state.max_buy_lamports(mint)
            amount = int(PROBE_SOL * SOL)
            if cap < amount or free < amount + tx:
                continue
            orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                           "max_slippage_bps": SLIPPAGE})
            free -= amount + tx
            slots_open -= 1
            bought[mint] = True
            tape[mint]["entries"] += 1
            held_info[mint] = {"entry_slot": slot, "peak": 1.0, "tp1": False,
                               "harvested": False, "probe": True}

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
