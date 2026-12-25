"""Deterministic, conservative paper-trade replay utilities.

No exchange orders are submitted. Candles must be chronological OHLCV rows and
only candles strictly newer than the signal timestamp are eligible for replay.
If stop and target are both touched in one candle, stop-loss is assumed first.
"""
from __future__ import annotations

from math import isfinite
from typing import Any, Iterable


def _finite(value: Any, name: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be numeric") from exc
    if not isfinite(result):
        raise ValueError(f"{name} must be finite")
    return result


def _candle(row: Any) -> tuple[int, float, float, float, float, float]:
    if isinstance(row, dict):
        ts = int(row.get("timestamp", row.get("time", row.get("ts", 0))))
        values = (
            _finite(row.get("open", row.get("o")), "open"),
            _finite(row.get("high", row.get("h")), "high"),
            _finite(row.get("low", row.get("l")), "low"),
            _finite(row.get("close", row.get("c")), "close"),
            _finite(row.get("volume", row.get("v", 0)), "volume"),
        )
    else:
        if len(row) < 6:
            raise ValueError("each candle must contain timestamp, OHLC and volume")
        ts = int(row[0])
        values = tuple(_finite(v, "candle value") for v in row[1:6])
    o, h, low, close, volume = values
    if ts <= 0 or min(o, h, low, close) <= 0 or h < max(o, low, close) or low > min(o, h, close):
        raise ValueError("invalid OHLC candle")
    return ts, o, h, low, close, volume


def simulate_trade(
    plan: dict[str, Any],
    candles: Iterable[Any],
    *,
    fee_rate: float = 0.0006,
    slippage_rate: float = 0.0005,
) -> dict[str, Any]:
    """Replay one plan with 50% TP1 / 50% TP2 and adverse costs."""
    direction = str(plan.get("direction", plan.get("side", ""))).upper()
    if direction not in {"LONG", "SHORT"}:
        raise ValueError("direction must be LONG or SHORT")
    entry = _finite(plan.get("entry"), "entry")
    stop = _finite(plan.get("stop_loss", plan.get("stop")), "stop_loss")
    target1 = _finite(plan.get("take_profit_1", plan.get("target1")), "take_profit_1")
    target2 = _finite(plan.get("take_profit_2", plan.get("target2")), "take_profit_2")
    risk_usdt = _finite(plan.get("risk_usdt", 2.5), "risk_usdt")
    signal_time = int(plan.get("signal_time_ms", plan.get("candle_time", 0)) or 0)
    fee_rate = _finite(fee_rate, "fee_rate")
    slippage_rate = _finite(slippage_rate, "slippage_rate")

    if entry <= 0 or risk_usdt <= 0 or signal_time <= 0:
        raise ValueError("entry, risk_usdt and signal_time_ms must be positive")
    if fee_rate < 0 or slippage_rate < 0 or fee_rate >= 0.05 or slippage_rate >= 0.05:
        raise ValueError("fee and slippage rates must be between 0 and 5%")
    if direction == "LONG" and not (stop < entry < target1 < target2):
        raise ValueError("LONG levels must satisfy stop < entry < TP1 < TP2")
    if direction == "SHORT" and not (stop > entry > target1 > target2):
        raise ValueError("SHORT levels must satisfy stop > entry > TP1 > TP2")

    history = sorted((_candle(row) for row in candles), key=lambda x: x[0])
    future = [row for row in history if row[0] > signal_time]
    if not future:
        raise ValueError("no candles strictly after signal timestamp")

    entry_fill = entry * (1 + slippage_rate if direction == "LONG" else 1 - slippage_rate)
    stop_fill = stop * (1 - slippage_rate if direction == "LONG" else 1 + slippage_rate)
    gross_loss_per_unit = (entry_fill - stop_fill) if direction == "LONG" else (stop_fill - entry_fill)
    total_loss_per_unit = gross_loss_per_unit + (entry_fill + stop_fill) * fee_rate
    if total_loss_per_unit <= 0:
        raise ValueError("stop loss distance must exceed estimated execution costs")
    quantity = risk_usdt / total_loss_per_unit
    notional = quantity * entry
    remaining = quantity
    tp1_done = False
    exits: list[dict[str, Any]] = []
    total_gross = 0.0
    total_fees = entry_fill * quantity * fee_rate
    exit_time = future[-1][0]
    exit_reason = "end_of_data"

    def close_fraction(price: float, fraction: float, timestamp: int, reason: str) -> None:
        nonlocal remaining, total_gross, total_fees
        qty = min(remaining, quantity * fraction)
        if qty <= 0:
            return
        exit_fill = price * (1 - slippage_rate if direction == "LONG" else 1 + slippage_rate)
        gross = (exit_fill - entry_fill) * qty if direction == "LONG" else (entry_fill - exit_fill) * qty
        total_gross += gross
        total_fees += qty * exit_fill * fee_rate
        remaining -= qty
        exits.append({"timestamp": timestamp, "reason": reason, "price": round(exit_fill, 10),
                      "quantity": round(qty, 12), "gross_pnl_usdt": round(gross, 8)})

    for ts, _open, high, low, close, _volume in future:
        stop_hit = low <= stop if direction == "LONG" else high >= stop
        tp1_hit = high >= target1 if direction == "LONG" else low <= target1
        tp2_hit = high >= target2 if direction == "LONG" else low <= target2

        # Conservative OHLC assumption: if stop and a target share a candle, stop wins.
        if stop_hit:
            close_fraction(stop, remaining / quantity, ts, "stop_loss")
            exit_time, exit_reason = ts, "stop_loss"
            break

        if not tp1_done and tp1_hit:
            close_fraction(target1, 0.5, ts, "take_profit_1")
            tp1_done = True
        if tp1_done and remaining > quantity * 1e-10 and tp2_hit:
            close_fraction(target2, remaining / quantity, ts, "take_profit_2")
            exit_time, exit_reason = ts, "take_profit_2"
            break
        if remaining <= quantity * 1e-10:
            exit_time, exit_reason = ts, "take_profit_2"
            break

    if remaining > quantity * 1e-10:
        last = future[-1]
        close_fraction(last[4], remaining / quantity, last[0], "end_of_data")
        exit_time = last[0]
        exit_reason = "end_of_data"

    net = total_gross - total_fees
    return {
        "symbol": str(plan.get("symbol", "UNKNOWN")),
        "direction": direction,
        "signal_time_ms": signal_time,
        "entry_time_ms": future[0][0],
        "exit_time_ms": exit_time,
        "entry_price": round(entry_fill, 10),
        "planned_entry": entry,
        "stop_loss": stop,
        "take_profit_1": target1,
        "take_profit_2": target2,
        "position_notional_usdt": round(notional, 4),
        "risk_budget_usdt": round(risk_usdt, 4),
        "gross_pnl_usdt": round(total_gross, 8),
        "fees_usdt": round(total_fees, 8),
        "net_pnl_usdt": round(net, 8),
        "r_multiple": round(net / risk_usdt, 6),
        "exit_reason": exit_reason,
        "exits": exits,
        "candles_after_signal": len(future),
        "cost_model": {"fee_rate_each_side": fee_rate, "slippage_rate_each_side": slippage_rate},
        "execution": "paper_only",
    }


def summarize_trades(trades: Iterable[dict[str, Any]], initial_equity: float = 500.0) -> dict[str, Any]:
    rows = list(trades)
    equity = _finite(initial_equity, "initial_equity")
    if equity <= 0:
        raise ValueError("initial_equity must be positive")
    wins = [float(t["net_pnl_usdt"]) for t in rows if float(t["net_pnl_usdt"]) > 0]
    losses = [float(t["net_pnl_usdt"]) for t in rows if float(t["net_pnl_usdt"]) < 0]
    gross_profit, gross_loss = sum(wins), abs(sum(losses))
    peak = equity
    max_drawdown = 0.0
    curve = []
    for trade in rows:
        equity += float(trade["net_pnl_usdt"])
        peak = max(peak, equity)
        drawdown = (peak - equity) / peak if peak > 0 else 0.0
        max_drawdown = max(max_drawdown, drawdown)
        curve.append(round(equity, 4))

    def side_stats(side: str) -> dict[str, Any]:
        subset = [t for t in rows if str(t.get("direction", "")).upper() == side]
        side_wins = sum(1 for t in subset if float(t["net_pnl_usdt"]) > 0)
        return {"trades": len(subset), "win_rate_percent": round(100 * side_wins / len(subset), 2) if subset else 0.0,
                "net_pnl_usdt": round(sum(float(t["net_pnl_usdt"]) for t in subset), 8)}

    count = len(rows)
    net_values = [float(t["net_pnl_usdt"]) for t in rows]
    return {
        "trades": count,
        "wins": len(wins),
        "losses": len(losses),
        "breakeven": count - len(wins) - len(losses),
        "win_rate_percent": round(100 * len(wins) / count, 2) if count else 0.0,
        "net_pnl_usdt": round(sum(net_values), 8),
        "expectancy_usdt": round(sum(net_values) / count, 8) if count else 0.0,
        "expectancy_r": round(sum(float(t["r_multiple"]) for t in rows) / count, 6) if count else 0.0,
        "profit_factor": round(gross_profit / gross_loss, 6) if gross_loss else (None if not gross_profit else "infinite"),
        "max_drawdown_percent": round(max_drawdown * 100, 4),
        "initial_equity_usdt": round(initial_equity, 4),
        "final_equity_usdt": round(equity, 4),
        "equity_curve": curve,
        "long": side_stats("LONG"),
        "short": side_stats("SHORT"),
        "note": "Historical simulation only; fees, slippage and OHLC candle ambiguity can materially change results.",
    }
