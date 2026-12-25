"""Historical LBank strategy backtest. Conservative filters; paper-only execution."""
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


def _true_ranges(rows: list[list[float]]) -> list[float]:
    return [
        max(current[2] - current[3], abs(current[2] - previous[4]),
            abs(current[3] - previous[4]))
        for previous, current in zip(rows, rows[1:])
    ]


def _atr(rows: list[list[float]], period: int = 14) -> float:
    tr = _true_ranges(rows)
    return sum(tr[-period:]) / period


def _adx(rows: list[list[float]], period: int = 14) -> float:
    """Simple rolling ADX approximation from completed OHLC candles."""
    if len(rows) < period * 2 + 1:
        return 0.0
    trs, plus_dm, minus_dm = [], [], []
    for previous, current in zip(rows, rows[1:]):
        up = current[2] - previous[2]
        down = previous[3] - current[3]
        plus_dm.append(up if up > down and up > 0 else 0.0)
        minus_dm.append(down if down > up and down > 0 else 0.0)
        trs.append(max(current[2] - current[3], abs(current[2] - previous[4]),
                       abs(current[3] - previous[4])))
    dx = []
    for end in range(period, len(trs) + 1):
        tr_sum = sum(trs[end - period:end])
        if tr_sum <= 0:
            dx.append(0.0)
            continue
        plus_di = 100.0 * sum(plus_dm[end - period:end]) / tr_sum
        minus_di = 100.0 * sum(minus_dm[end - period:end]) / tr_sum
        denominator = plus_di + minus_di
        dx.append(100.0 * abs(plus_di - minus_di) / denominator if denominator else 0.0)
    return sum(dx[-period:]) / min(period, len(dx)) if dx else 0.0


def run_strategy_backtest(
    candles: list[list[float]], *, symbol: str, timeframe: str = "4h",
    risk_usdt: float = 10.0, fee_rate: float = 0.0006,
    slippage_rate: float = 0.0005,
) -> dict[str, Any]:
    """Trend-strength + pullback-momentum + volume strategy.

    Entry is at the next candle open. Filters require aligned EMA20/50 trend,
    a rising/falling EMA20, ADX >= 18, directional RSI and relative volume >= 1.3.
    Stop is 1.5 ATR (minimum 0.3%); half exits at 1R and half at 2R.
    After TP1, the remaining half's stop moves to entry on subsequent candles.
    A position is time-closed after 36 candles. If stop and target share a candle,
    stop is assumed first. This is a fixed research rule, not an optimized promise.
    """
    if not isfinite(risk_usdt) or risk_usdt <= 0:
        raise ValueError("risk_usdt must be positive and finite")
    if len(candles) < 80:
        raise ValueError("at least 80 candles are required")
    if not isfinite(fee_rate) or not isfinite(slippage_rate) or fee_rate < 0 or slippage_rate < 0:
        raise ValueError("fee_rate and slippage_rate must be finite and non-negative")
    rows = sorted(candles, key=lambda x: int(x[0]))
    trades: list[dict[str, Any]] = []
    i = 60
    max_hold_bars = 36

    while i < len(rows) - 1:
        history = rows[:i + 1]
        closes = [float(x[4]) for x in history]
        volumes = [float(x[5]) for x in history]
        fast = _ema(closes[-60:], 20)
        slow = _ema(closes[-60:], 50)
        fast_previous = _ema(closes[-61:-1], 20)
        strength = _rsi(closes[-30:])
        trend_strength = _adx(history[-60:])
        average_volume = sum(volumes[-21:-1]) / 20
        volume_ratio = volumes[-1] / average_volume if average_volume > 0 else 0.0
        signal_close = closes[-1]

        if trend_strength < 18.0 or volume_ratio < 1.3:
            i += 1
            continue

        direction = None
        if fast > slow and fast > fast_previous and signal_close > fast and 52 <= strength <= 66:
            direction = "LONG"
        elif fast < slow and fast < fast_previous and signal_close < fast and 34 <= strength <= 48:
            direction = "SHORT"
        if direction is None:
            i += 1
            continue

        signal = rows[i]
        entry_bar = rows[i + 1]
        entry = float(entry_bar[1])
        volatility = _atr(history[-16:])
        distance = max(volatility * 1.5, entry * 0.003)
        stop_pct = distance / entry
        if stop_pct > 0.015:
            i += 1
            continue

        stop = entry - distance if direction == "LONG" else entry + distance
        tp1 = entry + distance if direction == "LONG" else entry - distance
        tp2 = entry + 2 * distance if direction == "LONG" else entry - 2 * distance
        active_stop = stop
        entry_fill = entry * (1 + slippage_rate if direction == "LONG" else 1 - slippage_rate)
        initial_stop_fill = stop * (1 - slippage_rate if direction == "LONG" else 1 + slippage_rate)
        gross_loss_per_unit = ((entry_fill - initial_stop_fill) if direction == "LONG"
                               else (initial_stop_fill - entry_fill))
        loss_per_unit_with_costs = gross_loss_per_unit + (entry_fill + initial_stop_fill) * fee_rate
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
        last_index = min(len(rows) - 1, i + max_hold_bars)

        def close(qty: float, price: float) -> None:
            nonlocal remaining, gross, fees
            qty = min(qty, remaining)
            if qty <= 0:
                return
            fill = price * (1 - slippage_rate if direction == "LONG" else 1 + slippage_rate)
            gross += ((fill - entry_fill) if direction == "LONG" else (entry_fill - fill)) * qty
            fees += fill * qty * fee_rate
            remaining -= qty

        end_index = min(len(rows), i + 1 + max_hold_bars)
        for j in range(i + 1, end_index):
            bar = rows[j]
            high, low = float(bar[2]), float(bar[3])
            stop_hit = low <= active_stop if direction == "LONG" else high >= active_stop
            first_hit = high >= tp1 if direction == "LONG" else low <= tp1
            second_hit = high >= tp2 if direction == "LONG" else low <= tp2

            # Conservative OHLC assumption: stop wins if both stop and target touched.
            if stop_hit:
                close(remaining, active_stop)
                exit_reason, exit_ts, last_index = (
                    "entry_stop_after_tp1" if tp1_done else "stop_loss", int(bar[0]), j
                )
                break

            # Do not award TP2 on the same OHLC candle that first touched TP1.
            # The candle does not reveal whether price reached TP1 before TP2;
            # requiring a later candle avoids optimistic path assumptions.
            tp1_was_done_before_bar = tp1_done
            tp2_same_candle_deferred = False
            if not tp1_done and first_hit:
                close(quantity * 0.5, tp1)
                tp1_done = True
                # This stop applies from the next candle; same-candle ordering is unknown.
                active_stop = entry
                tp2_same_candle_deferred = second_hit

            if tp1_was_done_before_bar and remaining > quantity * 1e-10 and second_hit:
                close(remaining, tp2)
                exit_reason, exit_ts, last_index = "take_profit_2", int(bar[0]), j
                break
            if remaining <= quantity * 1e-10:
                exit_reason, exit_ts, last_index = "take_profit_2", int(bar[0]), j
                break
        else:
            if end_index < len(rows):
                last_index = end_index - 1
                exit_reason = "time_exit"
            else:
                last_index = len(rows) - 1
                exit_reason = "end_of_data"

        if remaining > quantity * 1e-10:
            close(remaining, float(rows[last_index][4]))
            exit_ts = int(rows[last_index][0])
        net = gross - fees
        trades.append({
            "symbol": symbol, "direction": direction,
            "signal_time_ms": int(signal[0]), "entry_time_ms": int(entry_bar[0]),
            "exit_time_ms": exit_ts, "entry_price": entry_fill,
            "stop_loss": stop, "active_stop_after_tp1": entry,
            "take_profit_1": tp1, "take_profit_2": tp2,
            "risk_budget_usdt": risk_usdt, "gross_pnl_usdt": gross,
            "fees_usdt": fees, "net_pnl_usdt": net,
            "r_multiple": net / risk_usdt, "exit_reason": exit_reason,
            "volume_ratio": round(volume_ratio, 3), "rsi": round(strength, 2),
            "adx": round(trend_strength, 2),
            "tp2_same_candle_deferred": bool(tp2_same_candle_deferred),
            "execution": "paper_only",
        })
        i = max(last_index + 1, i + 1)

    stats = summarize_trades(trades, initial_equity=500.0)
    return {
        "symbol": symbol, "timeframe": timeframe, "candles_used": len(rows),
        "period_start_ms": int(rows[0][0]), "period_end_ms": int(rows[-1][0]),
        "strategy": "EMA20/50 aligned and EMA20 slope; ADX>=18; RSI 52-66 LONG / 34-48 SHORT; relative volume>=1.3; next-open entry; 1.5 ATR stop; half at 1R, remainder at 2R or entry-price stop; max 36 bars",
        "risk_usdt_per_trade": risk_usdt, "trades": trades, "stats": stats,
        "execution": "paper_only_no_orders_sent",
        "limitations": [
            "OHLC candle simulation; stop is assumed first if stop and target occur in the same candle.",
            "After TP1, break-even stop is applied only from the following candle.",
            "Fees and slippage are estimates and may differ from actual fills.",
            "This is a fixed rule set; it has not been optimized or proven profitable.",
            "Repeat across multiple symbols and market regimes before considering any live use.",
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
