"""Pre-trade risk gate and drawdown circuit breaker for virtual (paper) trading.

Pure functions over the serializable simulation state. Nothing here talks to a broker:
every order is simulated by ``simulation.execute``. Two hooks wrap each new bar:

* ``pre_execute_gate`` runs before the bar's fills and only uses causally available data
  (previous closes in ``state["marks"]``). It cancels avoidable risk-increasing buy orders;
  it never cancels a sell.
* ``post_bar_gate`` runs after the bar executed. It updates high-water marks, the daily
  anchor and the breaker state (normal -> reduce -> halt), then turns the strategy's raw
  target into gated weights (caps, gross cap, no-trade band, turnover limit). A halt
  flattens the book; a transition into ``reduce`` de-risks even when the strategy is silent.

Only significant decisions are recorded, in ``state["decisions"]`` capped at MAX_DECISIONS.
"""

from hashlib import sha256
import json
import math

import pandas as pd

from .schemas import RiskPolicy

RISK_GATE_VERSION = 1
MAX_DECISIONS = 100
_OPEN = ("pending", "partial")
_RANK = {"normal": 0, "reduce": 1, "halt": 2}
_TOL = 1e-6


def policy_for(account_or_body):
    """Resolve the risk policy from either the top level or the nested config."""
    if isinstance(account_or_body, dict):
        return account_or_body.get("risk_policy") or (
            account_or_body.get("config") or {}
        ).get("risk_policy")
    return getattr(account_or_body, "risk_policy", None) or getattr(
        getattr(account_or_body, "config", None), "risk_policy", None
    )


def as_policy(policy):
    return policy if isinstance(policy, RiskPolicy) else RiskPolicy.model_validate(policy)


def config_hash(policy):
    canonical = json.dumps(
        as_policy(policy).model_dump(mode="json"), sort_keys=True, separators=(",", ":")
    )
    return sha256(canonical.encode()).hexdigest()[:16]


def initial_risk_state(capital, policy):
    capital = float(capital)
    return {
        "breaker_state": "normal",
        "reporting_hwm": capital,
        "breaker_hwm": capital,
        "day_open_equity": capital,
        "day_key": None,
        "halt_bars": 0,
        "resets": 0,
        "risk_gate_version": RISK_GATE_VERSION,
        "config_hash": config_hash(policy),
    }


def _iso(timestamp):
    return timestamp.isoformat() if hasattr(timestamp, "isoformat") else str(timestamp)


def _record(state, decision):
    decisions = state.setdefault("decisions", [])
    decisions.append(decision)
    if len(decisions) > MAX_DECISIONS:
        del decisions[: len(decisions) - MAX_DECISIONS]
    return decision


def _open_buys(state):
    return [o for o in state["orders"] if o["status"] in _OPEN and o["side"] == "buy"]


def _cancel(state, orders, timestamp, reason, stage):
    if not orders:
        return None
    for order in orders:
        order["status"] = "cancelled"
        order["cancel_reason"] = reason
    risk = state.get("risk") or {}
    return _record(
        state,
        {
            "timestamp": _iso(timestamp),
            "stage": stage,
            "action": "cancel_buys",
            "reason": reason,
            "breaker_state": risk.get("breaker_state", "normal"),
            "count": len(orders),
            "order_ids": [o["id"] for o in orders],
            "symbols": sorted({o["symbol"] for o in orders}),
        },
    )


def cancel_pending_buys(state, timestamp, reason):
    """Cancel every open buy (never a sell). Returns how many were cancelled.

    Used for temporary conditions such as a feed outage, so the breaker re-pursues the
    strategy's own target once fresh data arrives.
    """
    orders = _open_buys(state)
    _cancel(state, orders, timestamp, reason, "cancel")
    if orders and state.get("risk") is not None:
        state["risk"]["resync"] = True
    return len(orders)


def _finite_positive(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(value) and value > 0


def _bar_ok(bar):
    return all(
        _finite_positive(getattr(bar, field, None))
        for field in ("open", "high", "low", "close")
    )


def pre_execute_gate(state, bars, timestamp, policy, stale=False, kill_switch=False):
    """Cancel avoidable risk-increasing buys before a new bar executes.

    Holdings are valued at the previous bar's close (``state["marks"]``), never at the
    executing bar's close. Mandatory sells are never touched. Re-delivered bars are no-ops.
    With the operator ``kill_switch`` every open buy is cancelled; sells still execute.
    """
    policy = as_policy(policy)
    last = state.get("last_timestamp")
    if last and pd.Timestamp(timestamp) <= pd.Timestamp(last):
        return []
    buys = _open_buys(state)
    if not buys:
        return []
    decisions = []
    breaker = (state.get("risk") or {}).get("breaker_state", "normal")
    open_orders = [o for o in state["orders"] if o["status"] in _OPEN]
    reason = None
    if breaker == "halt":
        reason = "Circuit breaker halted: open buys cancelled before execution"
    elif kill_switch:
        reason = "Operator kill switch: open buys cancelled before execution"
    elif stale:
        reason = "Stale market data: open buys cancelled before execution"
    elif not all(_bar_ok(b) for b in bars.values()) or any(
        o["symbol"] not in bars for o in open_orders
    ):
        reason = "Invalid or missing executing bar: open buys cancelled"
    marks = {}
    if reason is None:
        symbols = set(state["holdings"]) | {o["symbol"] for o in open_orders}
        for symbol in symbols:
            mark = state.get("marks", {}).get(symbol)
            if not _finite_positive(mark):
                mark = getattr(bars.get(symbol), "open", None)
            if not _finite_positive(mark):
                reason = "No causal valuation mark: open buys cancelled"
                break
            marks[symbol] = float(mark)
    if reason is None:
        value = state["cash"] + sum(
            q * marks[s] for s, q in state["holdings"].items()
        )
        if not math.isfinite(value) or value <= 0:
            reason = "Non-positive equity: open buys cancelled"
    if reason is not None:
        decision = _cancel(state, buys, timestamp, reason, "pre_execute")
        if breaker != "halt" and state.get("risk") is not None:
            # A temporary data problem: pursue the strategy's target again once bars are valid.
            state["risk"]["resync"] = True
        return [decision] if decision else []

    scale = policy.reduce_scale if breaker == "reduce" else 1.0
    max_weight, gross_cap = policy.max_weight * scale, policy.gross_cap * scale
    live = list(open_orders)

    def projected():
        weights = {}
        for symbol in marks:
            held = state["holdings"].get(symbol, 0)
            bought = sum(
                o["remaining"] for o in live if o["symbol"] == symbol and o["side"] == "buy"
            )
            sold = sum(
                o["remaining"] for o in live if o["symbol"] == symbol and o["side"] == "sell"
            )
            quantity = max(0.0, held + bought - min(sold, max(held, 0)))
            weights[symbol] = quantity * marks[symbol] / value
        return weights

    def cancel(orders, why):
        orders = [o for o in orders if any(o is x for x in live)]
        live[:] = [x for x in live if not any(x is o for o in orders)]
        decision = _cancel(state, orders, timestamp, why, "pre_execute")
        if decision:
            decisions.append(decision)

    weights = projected()
    over = [
        o
        for o in live
        if o["side"] == "buy" and weights[o["symbol"]] > max_weight + _TOL
    ]
    cancel(over, f"Projected weight above max_weight {max_weight:.4f} ({breaker})")
    if sum(projected().values()) > gross_cap + _TOL:
        cancel(
            [o for o in live if o["side"] == "buy"],
            f"Projected gross exposure above gross_cap {gross_cap:.4f} ({breaker})",
        )
    if policy.turnover_limit is not None:
        turnover = sum(o["remaining"] * marks[o["symbol"]] for o in live) / value
        if turnover > policy.turnover_limit + _TOL:
            cancel(
                [o for o in live if o["side"] == "buy"],
                f"Open-order turnover {turnover:.4f} above limit {policy.turnover_limit:.4f}",
            )
    return decisions


def _equity(state, bars):
    return float(
        state["cash"] + sum(q * bars[s].close for s, q in state["holdings"].items())
    )


def _gate(state, bars, base, policy, new, prev, eq, transitioned, raw_targets):
    """Caps, gross cap, no-trade band and turnover limit. Returns (weights | None, notes)."""
    notes = []
    scale = policy.reduce_scale if new == "reduce" else 1.0
    max_weight, gross_cap = policy.max_weight * scale, policy.gross_cap * scale
    holdings = state["holdings"]
    current = {
        s: (q * bars[s].close / eq if eq > 0 and s in bars else 0.0)
        for s, q in holdings.items()
    }
    if base is None:
        base = dict(current)
    universe = sorted(set(base) | set(holdings))
    current = {s: max(0.0, current.get(s, 0.0)) for s in universe}
    weights = {s: max(0.0, float(base.get(s, 0.0))) * scale for s in universe}
    if scale != 1.0:
        notes.append(f"reduce_scale {scale:g}")
    if any(w > max_weight for w in weights.values()):
        weights = {s: min(w, max_weight) for s, w in weights.items()}
        notes.append(f"max_weight {max_weight:.4f}")
    total = sum(weights.values())
    if total > gross_cap:
        weights = {s: w * gross_cap / total for s, w in weights.items()}
        notes.append(f"gross_cap {gross_cap:.4f}")
    if not transitioned and policy.rebalance_band > 0:
        band, moved = policy.rebalance_band, False
        for s in universe:
            delta = weights[s] - current[s]
            if abs(delta) < band:
                weights[s] = current[s]
            else:
                weights[s] = max(0.0, weights[s] - math.copysign(band, delta))
                moved = True
        # Holdings kept inside the band may have drifted above a cap; trimming them is risk-reducing.
        for s in universe:
            if weights[s] > max_weight + 1e-12:
                weights[s], moved = max_weight, True
        total = sum(weights.values())
        if total > gross_cap + 1e-12:
            weights = {s: w * gross_cap / total for s, w in weights.items()}
            moved = True
        if not moved:
            return None, notes + [f"inside rebalance_band {band:g}: no trade"]
        notes.append(f"rebalance_band {band:g}")
    de_risking = transitioned and _RANK[new] > _RANK[prev]
    if policy.turnover_limit is not None and not de_risking:
        # Never throttle mandatory sells that trim drifted positions back under their caps.
        mandatory = {}
        post_trim = {}
        for s in universe:
            if current[s] > max_weight + 1e-12 and weights[s] < current[s]:
                target_trim = max(weights[s], max_weight)
                mandatory[s] = target_trim - current[s]
                post_trim[s] = target_trim
            else:
                mandatory[s] = 0.0
                post_trim[s] = current[s]
        gross_after_trim = sum(post_trim.values())
        if gross_after_trim > gross_cap + 1e-12:
            shrink = gross_cap / gross_after_trim
            for s in universe:
                scaled = post_trim[s] * shrink
                if weights[s] < post_trim[s]:
                    target_trim = max(weights[s], scaled)
                    mandatory[s] = target_trim - current[s]
                    post_trim[s] = target_trim
        discretionary = {s: (weights[s] - current[s]) - mandatory[s] for s in universe}
        mand_l1 = sum(abs(v) for v in mandatory.values())
        disc_l1 = sum(abs(v) for v in discretionary.values())
        rem = max(0.0, policy.turnover_limit - mand_l1)
        if disc_l1 > rem + 1e-12:
            factor = rem / disc_l1
            weights = {
                s: max(0.0, current[s] + mandatory[s] + discretionary[s] * factor)
                for s in universe
            }
            notes.append(
                f"turnover_limit {policy.turnover_limit:g} (L1 {mand_l1 + disc_l1:.4f})"
            )
    total = sum(weights.values())
    if total > 1:
        weights = {s: w / total for s, w in weights.items()}
    return {s: float(w) for s, w in weights.items()}, notes


def post_bar_gate(
    state,
    bars,
    timestamp,
    raw_targets,
    policy,
    *,
    mode="replay",
    stale=False,
    kill_switch=False,
):
    """Update the breaker after an executed bar and gate the strategy's raw targets.

    Returns ``(weights or None, decisions recorded on this bar)``. ``weights`` is ready
    for ``simulation.submit_targets``. Under the operator ``kill_switch`` open buys are
    cancelled and the gated weights are clipped to current holdings, so only sells remain.
    """
    policy = as_policy(policy)
    stamp = _iso(timestamp)
    eq = _equity(state, bars)
    history = state.get("equity") or []
    prev_eq = float(history[-2]["equity"]) if len(history) >= 2 else eq
    risk = state.get("risk")
    if risk is None:
        risk = state["risk"] = initial_risk_state(prev_eq, policy)
    risk["config_hash"] = config_hash(policy)
    prev = risk["breaker_state"]
    day = pd.Timestamp(timestamp).date().isoformat()
    if risk.get("day_key") != day:
        risk["day_key"], risk["day_open_equity"] = day, prev_eq
    risk["reporting_hwm"] = max(float(risk["reporting_hwm"]), eq)
    risk["breaker_hwm"] = max(float(risk["breaker_hwm"]), eq)
    hwm, day_open = risk["breaker_hwm"], risk["day_open_equity"]
    drawdown = max(0.0, 1 - eq / hwm) if hwm > 0 else 0.0
    daily_loss = max(0.0, 1 - eq / day_open) if day_open > 0 else 0.0
    new, why = prev, None
    if prev == "halt":
        risk["halt_bars"] = int(risk.get("halt_bars", 0)) + 1
        if (
            mode == "replay"
            and policy.replay_reset_policy == "cooldown_bars"
            and risk["halt_bars"] >= policy.cooldown_bars
            and not stale
        ):
            new, why = "normal", f"Replay cooldown of {policy.cooldown_bars} bars elapsed"
            risk["breaker_hwm"] = risk["day_open_equity"] = eq
            risk["halt_bars"], risk["resets"] = 0, int(risk.get("resets", 0)) + 1
            drawdown = daily_loss = 0.0
    elif drawdown >= policy.d_halt or daily_loss >= policy.daily_loss_limit:
        new, risk["halt_bars"] = "halt", 0
        why = (
            f"Drawdown {drawdown:.4f} reached d_halt {policy.d_halt:g}"
            if drawdown >= policy.d_halt
            else f"Daily loss {daily_loss:.4f} reached limit {policy.daily_loss_limit:g}"
        )
    elif prev == "normal" and drawdown >= policy.d_reduce:
        new, why = "reduce", f"Drawdown {drawdown:.4f} reached d_reduce {policy.d_reduce:g}"
    elif (
        prev == "reduce"
        and drawdown <= policy.recover_ratio * policy.d_reduce
        and daily_loss < policy.daily_loss_limit
        and not stale
    ):
        new, why = "normal", (
            f"Drawdown {drawdown:.4f} recovered to <= "
            f"{policy.recover_ratio * policy.d_reduce:.4f}"
        )
    risk.update(
        breaker_state=new,
        equity=eq,
        drawdown=float(drawdown),
        daily_loss=float(daily_loss),
        updated_at=stamp,
    )
    decisions = []
    transitioned = new != prev
    if transitioned:
        decisions.append(
            _record(
                state,
                {
                    "timestamp": stamp,
                    "stage": "breaker",
                    "action": "transition",
                    "from": prev,
                    "to": new,
                    "reason": why,
                    "equity": eq,
                    "drawdown": float(drawdown),
                    "daily_loss": float(daily_loss),
                    "breaker_hwm": float(risk["breaker_hwm"]),
                },
            )
        )

    if raw_targets is not None:
        state["signal_target"] = {s: float(w) for s, w in raw_targets.items()}
    base = raw_targets if raw_targets is not None else state.get("signal_target")
    gated = None
    if new == "halt":
        decision = _cancel(
            state, _open_buys(state), timestamp, "Circuit breaker halted", "post_bar"
        )
        if decision:
            decisions.append(decision)
        held = [
            s
            for s, q in state["holdings"].items()
            if s in bars and q * bars[s].close >= 1
        ]
        if policy.flatten_on_halt and (held or transitioned):
            # Mandatory exit: bypasses the rebalance band and the turnover limit.
            universe = sorted(set(base or {}) | set(state["holdings"]))
            gated = {s: 0.0 for s in universe}
            if transitioned:
                decisions.append(
                    _record(
                        state,
                        {
                            "timestamp": stamp,
                            "stage": "post_bar",
                            "action": "flatten",
                            "reason": "Halt: mandatory exit to cash",
                            "symbols": held,
                        },
                    )
                )
    elif stale:
        decision = _cancel(
            state, _open_buys(state), timestamp, "Stale market data", "post_bar"
        )
        if decision:
            decisions.append(decision)
        if decision or raw_targets is not None or transitioned:
            # Re-evaluate once data is fresh, so the blocked signal is not lost.
            risk["resync"] = True
        if raw_targets is not None or transitioned:
            decisions.append(
                _record(
                    state,
                    {
                        "timestamp": stamp,
                        "stage": "post_bar",
                        "action": "stale_block",
                        "reason": "Stale market data: new risk blocked",
                    },
                )
            )
    elif kill_switch:
        decision = _cancel(
            state, _open_buys(state), timestamp, "Operator kill switch", "post_bar"
        )
        if decision:
            decisions.append(decision)
        if raw_targets is not None or transitioned or risk.get("resync"):
            gated, _notes = _gate(
                state, bars, base, policy, new, prev, eq, transitioned, raw_targets
            )
            gated, blocked = _sell_only(state, bars, eq, gated)
            if raw_targets is not None or blocked:
                decisions.append(
                    _record(
                        state,
                        {
                            "timestamp": stamp,
                            "stage": "post_bar",
                            "action": "kill_switch_block",
                            "breaker_state": new,
                            "reason": "Operator kill switch: new buys blocked; sells allowed",
                            "raw": {s: float(w) for s, w in (raw_targets or {}).items()},
                            "gated": gated,
                        },
                    )
                )
        # Pursue the strategy's own target again once the switch is released.
        risk["resync"] = True
    elif raw_targets is not None or transitioned or risk.get("resync"):
        risk.pop("resync", None)
        gated, notes = _gate(
            state, bars, base, policy, new, prev, eq, transitioned, raw_targets
        )
        raw = {s: float(w) for s, w in (raw_targets or {}).items()}
        modified = raw_targets is not None and (
            gated is None
            or any(
                abs(gated.get(s, 0.0) - raw.get(s, 0.0)) > 1e-9
                for s in set(gated) | set(raw)
            )
        )
        if modified:
            decisions.append(
                _record(
                    state,
                    {
                        "timestamp": stamp,
                        "stage": "post_bar",
                        "action": "gate_skip" if gated is None else "gate_modified",
                        "breaker_state": new,
                        "reason": "; ".join(notes) or "gated",
                        "raw": raw,
                        "gated": gated,
                    },
                )
            )
    return gated, decisions


def _sell_only(state, bars, eq, weights):
    """Clip target weights to current holdings. Returns (weights | None, any buy blocked)."""
    if weights is None:
        return None, False
    current = {
        s: (q * bars[s].close / eq if eq > 0 and s in bars else 0.0)
        for s, q in state["holdings"].items()
    }
    clipped = {s: min(float(w), max(0.0, current.get(s, 0.0))) for s, w in weights.items()}
    blocked = any(weights[s] > clipped[s] + 1e-12 for s in weights)
    reduces = any(clipped[s] < current.get(s, 0.0) - 1e-12 for s in clipped)
    return (clipped if reduces else None), blocked


def reset_breaker(account, timestamp):
    """Explicitly re-arm a halted breaker. Raises ValueError when a reset is unsafe."""
    policy = policy_for(account)
    if not policy:
        raise ValueError("This paper account has no risk policy")
    state = account["state"]
    risk = state.get("risk")
    if not risk or risk.get("breaker_state") != "halt":
        raise ValueError("The circuit breaker is not halted")
    if account.get("stale"):
        raise ValueError("Market data is stale; refresh the feed before resetting")
    if _open_buys(state):
        raise ValueError("Open buy orders must be cancelled before a reset")
    equity = float(state["equity"][-1]["equity"]) if state["equity"] else float(
        state["cash"]
    )
    stamp = _iso(timestamp)
    bar_timestamp = state.get("last_timestamp")
    risk.update(
        breaker_state="normal",
        breaker_hwm=equity,
        day_open_equity=equity,
        halt_bars=0,
        resets=int(risk.get("resets", 0)) + 1,
        drawdown=0.0,
        daily_loss=0.0,
        config_hash=config_hash(policy),
        resync=True,
    )
    decision = {
        "timestamp": stamp,
        "stage": "reset",
        "action": "reset_breaker",
        "from": "halt",
        "to": "normal",
        "reason": "Explicit breaker reset",
        "breaker_hwm": equity,
        "reporting_hwm": float(risk["reporting_hwm"]),
        "resets": risk["resets"],
    }
    # The last executed bar, so charts place a manual (wall-clock) reset on the replay bar.
    if bar_timestamp:
        decision["bar_timestamp"] = bar_timestamp
    _record(state, decision)
    return {
        "reset_at": stamp,
        "breaker_hwm": equity,
        "reporting_hwm": float(risk["reporting_hwm"]),
        "resets": risk["resets"],
    }
