"""Historical strategy backtest for LBank OHLCV candles. Paper-only; no orders."""
from __future__ import annotations

from math import isfinite
from typing import Any

from paper_trading import summarize_trades


def _ema(values: list[float], period: int) -> float:
    alpha = 2.0 / (period + 1.0)
    value = values[0]
    for item in values[1:]:
        value = alpha * item + (1.0 - alpha) * value
    return value


def _rsi(values: list[float], period: int = 14) -> float:
    changes = [b - a for a, b in zip(values, values[1:])]
    gains = sum(max(x, 0.0) for x in changes[-period:]) / period
    losses = sum(max(-x, 0.0) for x in changes[-period:]) / period
    if losses == 0:
        return 100.0 if gains else 50.0
    return 100.0 - 100.0 / (1.0 + gains / losses)


def _atr(rows: list[list[float]], period: int = 14) -> float:
    tr = []
    for previous, current in zip(rows, rows[1:]):
        tr.append(max(current[2] - current[3], abs(current[2] - previous[4]),
                      abs(current[3] - previous[4])))
    return sum(tr[-period:]) / period


def run_strategy_backtest(
    candles: list[list[float]], *, symbol: str, timeframe: str = "4h",
    risk_usdt: float = 10.0, fee_rate: float = 0.0006,
    slippage_rate: float = 0.0005,
) -> dict[str, Any]:
    """EMA20/50 trend + RSI + relative-volume strategy, next-open entries.

    Uses 1.2 ATR stops, exits half at 1R and half at 2R. If stop and target
    are both touched in one OHLC candle, stop is assumed first.
    """
    if not isfinite(risk_usdt) or risk_usdt <= 0:
        raise ValueError("risk_usdt must be positive and finite")
    if len(candles) < 80:
        raise ValueError("at least 80 candles are required")
    rows = sorted(candles, key=lambda x: int(x[0]))
    trades: list[dict[str, Any]] = []
    i = 60
    while i < len(rows) - 1:
        history = rows[:i + 1]
        closes = [float(x[4]) for x in history]
        volumes = [float(x[5]) for x in history]
        fast = _ema(closes[-60:], 20)
        slow = _ema(closes[-60:], 50)
        strength = _rsi(closes[-30:])
        average_volume = sum(volumes[-21:-1]) / 20
        volume_ratio = volumes[-1] / average_volume if average_volume > 0 else 0.0
        if volume_ratio < 1.2:
            i += 1
            continue
        direction = None
        if fast > slow and 52 <= strength <= 68:
            direction = "LONG"
        elif fast < slow and 32 <= strength <= 48:
            direction = "SHORT"
        if direction is None:
            i += 1
            continue

        signal = rows[i]
        entry_bar = rows[i + 1]
        entry = float(entry_bar[1])
        volatility = _atr(history[-16:])
        distance = max(volatility * 1.2, entry * 0.0025)
        stop = entry - distance if direction == "LONG" else entry + distance
        tp1 = entry + distance if direction == "LONG" else entry - distance
        tp2 = entry + 2 * distance if direction == "LONG" else entry - 2 * distance
        entry_fill = entry * (1 + slippage_rate if direction == "LONG" else 1 - slippage_rate)
        stop_fill = stop * (1 - slippage_rate if direction == "LONG" else 1 + slippage_rate)
        gross_loss_per_unit = (entry_fill - stop_fill) if direction == "LONG" else (stop_fill - entry_fill)
        loss_per_unit_with_costs = gross_loss_per_unit + (entry_fill + stop_fill) * fee_rate
        if loss_per_unit_with_costs <= 0:
            i += 1
            continue
        quantity = risk_usdt / loss_per_unit_with_costs
        remaining = quantity
        gross = 0.0
        fees = entry_fill * quantity * fee_rate
        tp1_done = False
        exit_reason = "end_of_data"
        exit_ts = int(rows[-1][0])
        last_index = len(rows) - 1

        for j in range(i + 1, len(rows)):
            bar = rows[j]
            high, low = float(bar[2]), float(bar[3])
            stop_hit = low <= stop if direction == "LONG" else high >= stop
            first_hit = high >= tp1 if direction == "LONG" else low <= tp1
            second_hit = high >= tp2 if direction == "LONG" else low <= tp2

            def close(qty: float, price: float):
                nonlocal remaining, gross, fees
                qty = min(qty, remaining)
                fill = price * (1 - slippage_rate if direction == "LONG" else 1 + slippage_rate)
                gross += ((fill - entry_fill) if direction == "LONG" else (entry_fill - fill)) * qty
                fees += fill * qty * fee_rate
                remaining -= qty

            if stop_hit:
                close(remaining, stop)
                exit_reason, exit_ts, last_index = "stop_loss", int(bar[0]), j
                break
            if not tp1_done and first_hit:
                close(quantity * 0.5, tp1)
                tp1_done = True
            if tp1_done and remaining > quantity * 1e-10 and second_hit:
                close(remaining, tp2)
                exit_reason, exit_ts, last_index = "take_profit_2", int(bar[0]), j
                break
            if remaining <= quantity * 1e-10:
                exit_reason, exit_ts, last_index = "take_profit_2", int(bar[0]), j
                break

        if remaining > quantity * 1e-10:
            close(remaining, float(rows[last_index][4]))
            exit_ts = int(rows[last_index][0])
        net = gross - fees
        trades.append({
            "symbol": symbol, "direction": direction,
            "signal_time_ms": int(signal[0]), "entry_time_ms": int(entry_bar[0]),
            "exit_time_ms": exit_ts, "entry_price": entry_fill,
            "stop_loss": stop, "take_profit_1": tp1, "take_profit_2": tp2,
            "risk_budget_usdt": risk_usdt, "gross_pnl_usdt": gross,
            "fees_usdt": fees, "net_pnl_usdt": net,
            "r_multiple": net / risk_usdt, "exit_reason": exit_reason,
            "volume_ratio": round(volume_ratio, 3), "rsi": round(strength, 2),
            "execution": "paper_only",
        })
        i = max(last_index + 1, i + 1)

    stats = summarize_trades(trades, initial_equity=500.0)
    return {
        "symbol": symbol, "timeframe": timeframe, "candles_used": len(rows),
        "period_start_ms": int(rows[0][0]), "period_end_ms": int(rows[-1][0]),
        "strategy": "EMA20/50 trend + RSI 14 + relative volume >= 1.2; next-candle open entry; 1.2 ATR stop; 50% at 1R and 50% at 2R",
        "risk_usdt_per_trade": risk_usdt, "trades": trades, "stats": stats,
        "execution": "paper_only_no_orders_sent",
        "limitations": [
            "OHLC candle simulation; stop is assumed first if stop and target occur in the same candle.",
            "Fees and slippage are estimates and may differ from actual fills.",
            "A 1000-candle 4h history is about five and a half months; actual available history may be shorter.",
            "This strategy is a research baseline, not a validated profit guarantee.",
        ],
    }


def run_walk_forward_backtest(
    candles: list[list[float]], *, symbol: str, timeframe: str = "4h",
    risk_usdt: float = 10.0, fee_rate: float = 0.0006,
    slippage_rate: float = 0.0005, folds: int = 3,
) -> dict[str, Any]:
    """Evaluate the fixed strategy on sequential, non-overlapping out-of-sample windows."""
    if not isinstance(folds, int) or folds < 2 or folds > 5:
        raise ValueError("folds must be between 2 and 5")
    minimum = 80 + folds * 20
    if len(candles) < minimum:
        raise ValueError(f"at least {minimum} candles are required for walk-forward")
    rows = sorted(candles, key=lambda x: int(x[0]))
    warmup = 80
    test_size = (len(rows) - warmup) // folds
    fold_reports, all_oos_trades = [], []
    for fold_index in range(folds):
        start = warmup + fold_index * test_size
        end = len(rows) if fold_index == folds - 1 else warmup + (fold_index + 1) * test_size
        report = run_strategy_backtest(
            rows[:end], symbol=symbol, timeframe=timeframe, risk_usdt=risk_usdt,
            fee_rate=fee_rate, slippage_rate=slippage_rate,
        )
        start_ts, end_ts = int(rows[start][0]), int(rows[end - 1][0])
        oos = [trade for trade in report["trades"]
               if int(trade["signal_time_ms"]) >= start_ts
               and int(trade["entry_time_ms"]) <= end_ts]
        fold_stats = summarize_trades(oos, initial_equity=500.0)
        all_oos_trades.extend(oos)
        fold_reports.append({
            "fold": fold_index + 1, "warmup_candles": start,
            "test_candles": end - start, "test_start_ms": start_ts,
            "test_end_ms": end_ts, "out_of_sample_trades": len(oos),
            "stats": fold_stats,
        })
    return {
        "symbol": symbol, "timeframe": timeframe, "candles_used": len(rows),
        "warmup_candles": warmup, "folds": fold_reports,
        "out_of_sample": summarize_trades(all_oos_trades, initial_equity=500.0),
        "trades": all_oos_trades,
        "method": "Sequential expanding-window evaluation; each fold is simulated only through its own end; only signals formed inside the test window count.",
        "execution": "paper_only_no_orders_sent",
        "limitations": [
            "Fixed-strategy out-of-sample check; no parameter optimization.",
            "Repeat across symbols and timeframes because market regimes differ.",
            "OHLC ambiguity, fees, slippage and data quality can change results.",
            "No real orders or private account access are used."
        ],
    }
