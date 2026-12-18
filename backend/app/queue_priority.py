"""Suggested cooking queue for a restaurant (the restaurant can always override it).

priority = w1*wait + w2*rider_urgency + w3*prep + w4*eta_risk       (each part scaled 0..1)
start_cooking_by = rider_arrival - prep_time

compare_policies() replays one kitchen under several scheduling policies with IDENTICAL orders.
The kitchen model is the same as the engine's: S parallel stations, an order occupies a station for
    duration = max(prep, weight * S / rate)
until the food is ready (non-preemptive).
"""
import heapq
import numpy as np
from . import config as C

W = (0.30, 0.30, 0.15, 0.25)
POLICIES = ("fifo", "priority", "priority_guarded")      # default comparison set
ALL_POLICIES = POLICIES + ("spt",)                       # spt = shortest-prep-first, a reference only (unfair to long dishes)


def priority(o: dict, now: float, w=W) -> float:
    wait = min(1.0, max(0.0, now - o["placed_at"]) / 30.0)          # NOTE: saturates at 30 min
    urgency = min(1.0, max(0.0, 1 - max(0.0, o["rider_arrival"] - now) / 15.0))
    prep = min(1.0, o["prep"] / 25.0)                                # longer prep gets HIGHER priority
    slack = (o["rider_arrival"] - (now + o["prep"]))
    risk = min(1.0, max(0.0, 1 - slack / 15.0))
    return w[0] * wait + w[1] * urgency + w[2] * prep + w[3] * risk


def suggested_queue(orders: list, now: float):
    """Ranking shown on the restaurant dashboard (uses the starvation guard).
    NOTE: in the simulation FIFO was at least as good as this ranking, so `fifo_rank` is included
    for dashboards that prefer plain first-come-first-served."""
    out = []
    fifo = {o["order_id"]: i + 1 for i, o in enumerate(sorted(orders, key=lambda o: (o["placed_at"], o["order_id"])))}
    for o in orders:
        out.append(dict(order_id=o["order_id"], priority=round(priority(o, now), 3),
                        start_cooking_by=max(now, o["rider_arrival"] - o["prep"]),
                        prep=o["prep"], rider_arrival=o["rider_arrival"], placed_at=o["placed_at"],
                        fifo_rank=fifo[o["order_id"]], waiting_min=round(max(0.0, now - o["placed_at"]), 1)))
    out.sort(key=lambda x: (-(x["waiting_min"] > C.QUEUE_MAX_WAIT_MIN), -x["priority"], x["placed_at"]))
    return out


def _pick(waiting, cur, policy, guard, w=W):
    if policy == "spt":
        return min(waiting, key=lambda o: (o["prep"], o["placed_at"], o["order_id"]))
    if policy == "fifo":
        return min(waiting, key=lambda o: (o["placed_at"], o["order_id"]))
    if policy == "priority_guarded":
        old = [o for o in waiting if cur - o["placed_at"] > guard]
        if old:                                                  # bounded waiting: oldest overdue order first
            return min(old, key=lambda o: (o["placed_at"], o["order_id"]))
    return max(waiting, key=lambda o: (priority(o, cur, w), -o["placed_at"]))


def schedule(orders: list, rate: float, stations: int, policy: str, guard: float = C.QUEUE_MAX_WAIT_MIN, weights=W):
    """Return one record per order: start, ready, queue wait, pickup delay..."""
    if policy not in ALL_POLICIES:
        raise ValueError(f"unknown policy {policy}; choose from {ALL_POLICIES}")
    todo = sorted(orders, key=lambda o: (o["placed_at"], o["order_id"]))
    free = [0.0] * stations
    heapq.heapify(free)
    i, waiting, out = 0, [], []
    while i < len(todo) or waiting:
        cur = heapq.heappop(free)                                 # earliest free station
        if not waiting:
            cur = max(cur, todo[i]["placed_at"])
        while i < len(todo) and todo[i]["placed_at"] <= cur:
            waiting.append(todo[i]); i += 1
        o = _pick(waiting, cur, policy, guard, weights)
        waiting.remove(o)
        ready = cur + max(o["prep"], o["weight"] * stations / rate)
        heapq.heappush(free, ready)
        pickup = max(ready, o["rider_arrival"])
        out.append(dict(order_id=o["order_id"], placed_at=o["placed_at"], start=cur, ready=ready,
                        queue_wait=cur - o["placed_at"], pickup_delay=pickup - o["placed_at"],
                        rider_wait=max(0.0, ready - o["rider_arrival"]),
                        food_wait=max(0.0, o["rider_arrival"] - ready)))
    return out


def _jain(x):
    x = np.asarray(x, float)
    return 1.0 if x.sum() == 0 else float(x.sum() ** 2 / (len(x) * (x ** 2).sum()))


def _overtaken_pct(res):
    """Share of orders that started after at least one LATER-placed order had already started."""
    byp = sorted(res, key=lambda r: (r["placed_at"], r["order_id"]))
    min_later, n_over = float("inf"), 0
    for r in reversed(byp):
        if min_later < r["start"] - 1e-9:
            n_over += 1
        min_later = min(min_later, r["start"])
    return 100.0 * n_over / len(byp)


def summarize_schedule(res):
    qw = np.array([r["queue_wait"] for r in res])
    pd_ = np.array([r["pickup_delay"] for r in res])
    return dict(n=len(res), avg_queue_wait=round(float(qw.mean()), 2), p90_queue_wait=round(float(np.percentile(qw, 90)), 2),
                max_queue_wait=round(float(qw.max()), 2), avg_pickup_delay=round(float(pd_.mean()), 2),
                p90_pickup_delay=round(float(np.percentile(pd_, 90)), 2),
                avg_rider_wait=round(float(np.mean([r["rider_wait"] for r in res])), 2),
                avg_food_wait=round(float(np.mean([r["food_wait"] for r in res])), 2),
                fairness_jain=round(_jain(qw), 3), overtaken_pct=round(_overtaken_pct(res), 1))


def compare_policies(orders: list, rate: float, stations: int = 1, policies=POLICIES, guard: float = C.QUEUE_MAX_WAIT_MIN):
    """Metrics per policy, replaying the SAME orders. Returns {policy: metrics}."""
    return {p: summarize_schedule(schedule(orders, rate, stations, p, guard)) for p in policies}


def compare_variants(orders: list, rate: float, stations: int, variants: dict, guard: float = C.QUEUE_MAX_WAIT_MIN):
    """variants = {label: (policy, weights)}; lets you ablate the priority formula on identical orders."""
    return {k: summarize_schedule(schedule(orders, rate, stations, pol, guard, w)) for k, (pol, w) in variants.items()}
