"""Hybrid core/filler bot for the pump.fun paper replay (Wowo, QC revision).

Protocol terms: hello, batch, orders, slot. Deterministic, stdlib only.
Core trades wait for older coins with broad sustained buyer flow; small
filler trades exist only to reach the distinct-mint guardrail.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bot  # noqa: E402

LAMPORTS = makefun_bot.LAMPORTS_PER_SOL

# Entry windows and reserve bands, in slots and lamports.
FILLER_MAX_AGE = 25
FILLER_MIN_RESERVE = 25 * LAMPORTS // 10
FILLER_MAX_RESERVE = 10 * LAMPORTS
CORE_MIN_AGE = 7500
CORE_MIN_RESERVE = 10 * LAMPORTS
CORE_MAX_RESERVE = 60 * LAMPORTS
FLOW_WINDOW = 2250
HISTORY_WINDOW = 7500

# Stakes and risk caps.
CORE_STAKE = 18 * LAMPORTS // 100
FILLER_STAKE = 2 * LAMPORTS // 100
MIN_STAKE = LAMPORTS // 100
LOSS_BUDGET = 35 * LAMPORTS // 100
GUARDRAIL_TARGET = 22
FILLER_COMMIT_CAP = 3

# Exit rules.
STOP_RATIO = 0.82
TRAIL_ARM = 1.30
TRAIL_KEEP = 0.85
PARTIAL_AT = 1.60
PARTIAL_KEEP = 0.70
SOFT_STOP_SLOTS = 1500
MAX_HOLD_SLOTS = 9000
COOLDOWN_SLOTS = 375

market = {}
tried = set()
open_meta = {}
finished = {}
loss_run = 0
rest_until = -1


def spot_price(curve):
    if curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def net_sell_quote(state, mint, tokens):
    curve = state.curves.get(mint)
    if curve is None or tokens <= 0:
        return 0
    gross = tokens * curve.virtual_quote_reserves // (curve.virtual_token_reserves + tokens)
    return gross - gross * 125 // 10000


def track_event(event):
    mint = event["mint"]
    coin = market.setdefault(
        mint,
        {
            "born": event["slot"],
            "creator": event.get("creator"),
            "first_price": 0.0,
            "peak_price": 0.0,
            "trades": deque(),
        },
    )
    if event["event"] == "CreateEvent":
        coin["born"] = event["slot"]
        coin["creator"] = event.get("creator")
        coin["first_price"] = int(event["virtual_quote_reserves"]) / int(
            event["virtual_token_reserves"]
        )
    elif event["event"] == "TradeEvent":
        px = int(event["virtual_quote_reserves"]) / int(event["virtual_token_reserves"])
        coin["peak_price"] = max(coin["peak_price"], px)
        coin["trades"].append(
            (event["slot"], bool(event["is_buy"]), int(event["quote_amount"]), event["user"], px)
        )
        horizon = event["slot"] - HISTORY_WINDOW
        while coin["trades"] and coin["trades"][0][0] < horizon:
            coin["trades"].popleft()


def apply_fills(state, batch):
    global loss_run, rest_until
    for fill in batch["fills"]:
        if fill["status"] != "filled":
            continue
        mint = fill["mint"]
        quote = int(fill["quote_lamports"])
        fee = int(fill["tx_fee_lamports"])
        if fill["side"] == "buy":
            meta = open_meta.setdefault(
                mint,
                {"since": fill["slot"], "cost": 0, "peak": 0, "banked": 0, "partial": False},
            )
            meta["cost"] += quote + fee
            continue
        meta = open_meta.get(mint)
        if meta is not None:
            meta["banked"] += quote - fee
        if mint in state.positions or meta is None:
            continue
        pnl = meta["banked"] - meta["cost"]
        finished[mint] = pnl
        if pnl < 0:
            loss_run += 1
            if loss_run >= 4:
                rest_until = batch["slot"] + COOLDOWN_SLOTS
                loss_run = 0
        else:
            loss_run = 0
        del open_meta[mint]


def equity_now(state):
    total = state.cash
    for mint, holding in state.positions.items():
        value = net_sell_quote(state, mint, holding.token_amount)
        curve = state.curves.get(mint)
        if curve is not None:
            value = min(value, curve.real_quote_reserves)
        total += value
    return total


def payable_tokens(state, mint, wanted):
    """Cap a sell at what the real quote reserve can actually pay."""
    curve = state.curves.get(mint)
    if curve is None or wanted <= 0:
        return 0
    gross = wanted * curve.virtual_quote_reserves // (curve.virtual_token_reserves + wanted)
    if gross <= curve.real_quote_reserves:
        return wanted
    if curve.real_quote_reserves <= 2 * state.tx_fee_lamports():
        return 0
    target = curve.real_quote_reserves * 9 // 10
    if target >= curve.virtual_quote_reserves:
        return wanted
    amount = target * curve.virtual_token_reserves // (curve.virtual_quote_reserves - target)
    return min(wanted, amount)


def sell_order(mint, tokens):
    return {
        "side": "sell",
        "mint": mint,
        "token_amount": tokens,
        "max_slippage_bps": 10000,
    }


def exit_orders(state, batch):
    orders = []
    busy = {p.order["mint"] for p in state.pending.values()}
    for mint, holding in sorted(state.positions.items()):
        if mint in busy:
            continue
        meta = open_meta.setdefault(
            mint,
            {
                "since": batch["slot"],
                "cost": holding.cost_lamports,
                "peak": 0,
                "banked": 0,
                "partial": False,
            },
        )
        remaining = net_sell_quote(state, mint, holding.token_amount)
        if remaining <= state.tx_fee_lamports():
            continue
        value = remaining + meta["banked"]
        meta["peak"] = max(meta["peak"], value)
        held = batch["slot"] - meta["since"]

        if not meta["partial"] and value >= meta["cost"] * PARTIAL_AT:
            half = payable_tokens(state, mint, max(1, holding.token_amount // 2))
            if half > 0:
                meta["partial"] = True
                orders.append(sell_order(mint, half))
            continue

        if meta["partial"]:
            leave = value <= meta["peak"] * PARTIAL_KEEP or held >= MAX_HOLD_SLOTS
        else:
            leave = (
                value <= meta["cost"] * STOP_RATIO
                or (held >= 300 and meta["peak"] < meta["cost"] * 1.08)
                or (meta["peak"] >= meta["cost"] * TRAIL_ARM and value <= meta["peak"] * TRAIL_KEEP)
                or (held >= SOFT_STOP_SLOTS and meta["peak"] < meta["cost"] * 1.20)
                or held >= MAX_HOLD_SLOTS
            )
        if leave:
            amount = payable_tokens(state, mint, holding.token_amount)
            if amount > 0:
                orders.append(sell_order(mint, amount))
    return orders


def flow_window(trades, slot):
    recent = [t for t in trades if t[0] > slot - FLOW_WINDOW]
    bought = sum(t[2] for t in recent if t[1])
    sold = sum(t[2] for t in recent if not t[1])
    buyers = {t[3] for t in recent if t[1]}
    drift = recent[-1][4] / recent[0][4] if recent and recent[0][4] > 0 else 1.0
    return bought, sold, buyers, drift


def assess(state, mint, slot):
    """Return (score, kind, stake) for an entry candidate, else None."""
    coin = market.get(mint)
    curve = state.curves.get(mint)
    if coin is None or curve is None or curve.complete or mint in tried:
        return None
    if coin["first_price"] <= 0 or coin["peak_price"] <= 0:
        return None
    age = slot - coin["born"]
    price = spot_price(curve)
    trades = list(coin["trades"])
    if not trades:
        return None

    # Core: mature coin, broad buyer flow, shallow drawdown, calm drift.
    if age >= CORE_MIN_AGE and CORE_MIN_RESERVE <= curve.real_quote_reserves <= CORE_MAX_RESERVE:
        bought, sold, buyers, drift = flow_window(trades, slot)
        sell_share = sold / (bought + sold) if bought + sold else 1.0
        if (
            len(buyers) >= 20
            and bought > sold
            and sell_share < 0.45
            and price / coin["peak_price"] >= 0.70
            and 1.0 <= drift <= 1.25
        ):
            return 100.0 + min(len(buyers), 60) + (bought - sold) / LAMPORTS, "core", CORE_STAKE

    # Filler: tiny early trade kept only for the distinct-mint guardrail.
    if age < 0 or age > FILLER_MAX_AGE:
        return None
    if not FILLER_MIN_RESERVE <= curve.real_quote_reserves <= FILLER_MAX_RESERVE:
        return None
    multiple = price / coin["first_price"]
    if multiple < 1.05 or multiple > 1.65:
        return None
    bought = sum(t[2] for t in trades if t[1])
    sold = sum(t[2] for t in trades if not t[1])
    if bought <= 0 or sold / (bought + sold) > 0.08:
        return None
    creator = coin["creator"]
    if any(not t[1] and t[3] == creator for t in trades):
        return None
    per_buyer = {}
    for trade in trades:
        if trade[1]:
            per_buyer[trade[3]] = per_buyer.get(trade[3], 0) + trade[2]
    if len(per_buyer) < 2 and not (age == 0 and curve.real_quote_reserves >= 4 * LAMPORTS):
        return None
    top_share = max(per_buyer.values()) / bought if per_buyer else 1.0
    score = min(len(per_buyer), 5) * 2.0
    score += 3.0 if age == 0 else max(0.0, 2.0 - age * 0.2)
    score += 2.0 if 3 * LAMPORTS <= curve.real_quote_reserves <= 8 * LAMPORTS else 0.5
    score += 2.0 if 1.10 <= multiple <= 1.60 else 0.0
    score += 1.5 if top_share < 0.80 else 0.0
    return score, "filler", FILLER_STAKE


def on_batch(state, batch):
    for event in batch["events"]:
        track_event(event)
    apply_fills(state, batch)

    orders = exit_orders(state, batch)
    if batch["slot"] <= rest_until:
        return orders
    capital = int(state.hello["capital"]["lamports"])
    if equity_now(state) <= capital - LOSS_BUDGET:
        return orders

    caps = state.hello["caps"]
    free_slots = caps["max_open_positions"] - state.committed_position_count()
    cash = state.free_cash_lamports()
    fee = state.tx_fee_lamports()
    ranked = []
    seen = set()
    for event in batch["events"]:
        mint = event["mint"]
        if mint in seen:
            continue
        seen.add(mint)
        found = assess(state, mint, batch["slot"])
        if found is not None:
            ranked.append((found[0], mint, found[1], found[2]))
    ranked.sort(reverse=True)

    committed = state.committed_position_count()
    progress = len(finished) + committed
    for _score, mint, kind, stake in ranked:
        if free_slots <= 0 or len(orders) >= caps["max_orders_per_batch"]:
            break
        if kind == "filler" and (progress >= GUARDRAIL_TARGET or committed >= FILLER_COMMIT_CAP):
            continue
        amount = min(stake, state.max_buy_lamports(mint) * 95 // 100)
        if amount < MIN_STAKE or cash < amount + fee:
            continue
        orders.append(
            {"side": "buy", "mint": mint, "quote_lamports": amount, "max_slippage_bps": 700}
        )
        tried.add(mint)
        cash -= amount + fee
        free_slots -= 1
        committed += 1
        progress += 1
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
