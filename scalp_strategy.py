"""Multi-timeframe futures scalping research engine. Paper-only; no order execution."""
from __future__ import annotations

from bisect import bisect_right
from math import isfinite
from typing import Any

from backtest_strategy import _adx
from paper_trading import summarize_trades


def _ema(values: list[float], period: int) -> float:
    alpha = 2.0 / (period + 1.0)
    value = values[0]
    for item in values[1:]:
        value = alpha * item + (1.0 - alpha) * value
    return value


def _atr(rows: list[list[float]], period: int = 14) -> float:
    tr = [
        max(cur[2] - cur[3], abs(cur[2] - prev[4]), abs(cur[3] - prev[4]))
        for prev, cur in zip(rows, rows[1:])
    ]
    if len(tr) < period:
        return 0.0
    return sum(tr[-period:]) / period


def _closed_history(rows: list[list[float]], timestamps: list[int],
                    close_time_ms: int, interval_ms: int) -> list[list[float]]:
    # A higher-timeframe candle is usable only after its full interval has closed.
    last_open_allowed = close_time_ms - interval_ms
    index = bisect_right(timestamps, last_open_allowed)
    return rows[:index]


def _validate_rows(rows: list[list[float]], label: str) -> list[list[float]]:
    cleaned = []
    for row in sorted(rows, key=lambda x: int(x[0])):
        if len(row) < 6:
            continue
        values = [float(x) for x in row[:6]]
        if all(isfinite(x) for x in values) and values[0] > 0 and values[1] > 0:
            cleaned.append(values)
    if len(cleaned) < 100:
        raise ValueError(f"at least 100 valid {label} candles are required")
    if len({int(x[0]) for x in cleaned}) != len(cleaned):
        dedup = {int(x[0]): x for x in cleaned}
        cleaned = [dedup[k] for k in sorted(dedup)]
    return cleaned


def run_scalp_backtest(
    candles_1m: list[list[float]], candles_5m: list[list[float]],
    candles_15m: list[list[float]], *, symbol: str,
    risk_usdt: float = 15.0, fee_rate: float = 0.0006,
    slippage_rate: float = 0.0005, start_time_ms: int | None = None,
) -> dict[str, Any]:
    """15m trend -> 5m pullback/reclaim -> 1m three-bar breakout trigger."""
    if not isfinite(risk_usdt) or not 0 < risk_usdt <= 15:
        raise ValueError("risk_usdt must be greater than 0 and no more than 15 USDT")
    if (not isfinite(fee_rate) or not isfinite(slippage_rate)
            or fee_rate < 0 or slippage_rate < 0):
        raise ValueError("fee_rate and slippage_rate must be finite and non-negative")
    one = _validate_rows(candles_1m, "1m")
    five = _validate_rows(candles_5m, "5m")
    fifteen = _validate_rows(candles_15m, "15m")
    five_ts = [int(x[0]) for x in five]
    fifteen_ts = [int(x[0]) for x in fifteen]

    trades: list[dict[str, Any]] = []
    i = 60
    max_hold_bars = 90
    while i < len(one) - 1:
        signal_bar = one[i]
        signal_ts = int(signal_bar[0])
        if start_time_ms is not None and signal_ts < start_time_ms:
            i += 1
            continue
        close_time = signal_ts + 60_000
        h5 = _closed_history(five, five_ts, close_time, 5 * 60_000)
        h15 = _closed_history(fifteen, fifteen_ts, close_time, 15 * 60_000)
        if len(h5) < 60 or len(h15) < 60:
            i += 1
            continue

        c15 = [x[4] for x in h15]
        ema20_15 = _ema(c15[-60:], 20)
        ema50_15 = _ema(c15[-60:], 50)
        ema20_15_prev = _ema(c15[-61:-1], 20) if len(c15) >= 61 else ema20_15
        adx15 = _adx(h15[-60:])
        last15 = h15[-1][4]
        trend_long = ema20_15 > ema50_15 and ema20_15 > ema20_15_prev and last15 > ema20_15 and adx15 >= 16
        trend_short = ema20_15 < ema50_15 and ema20_15 < ema20_15_prev and last15 < ema20_15 and adx15 >= 16
        if not (trend_long or trend_short):
            i += 1
            continue

        ema20_5 = _ema([x[4] for x in h5[-60:]], 20)
        atr5 = _atr(h5[-20:])
        if atr5 <= 0:
            i += 1
            continue
        pullback = h5[-1]
        # Require a touch/reclaim of 5m EMA20 in the direction of the 15m bias.
        long_pullback = (trend_long and pullback[3] <= ema20_5 + atr5 * 0.20
                         and pullback[4] > ema20_5 and pullback[4] >= pullback[1])
        short_pullback = (trend_short and pullback[2] >= ema20_5 - atr5 * 0.20
                          and pullback[4] < ema20_5 and pullback[4] <= pullback[1])
        if not (long_pullback or short_pullback):
            i += 1
            continue

        prior = one[i - 3:i]
        if len(prior) != 3:
            i += 1
            continue
        prior_high = max(x[2] for x in prior)
        prior_low = min(x[3] for x in prior)
        current = one[i]
        direction = None
        if long_pullback and current[4] > prior_high and current[4] > current[1]:
            direction = "LONG"
        elif short_pullback and current[4] < prior_low and current[4] < current[1]:
            direction = "SHORT"
        if direction is None:
            i += 1
            continue

        entry_bar = one[i + 1]
        entry = float(entry_bar[1])
        atr1 = _atr(one[max(0, i - 20):i + 1])
        distance = max(atr1 * 1.6, atr5 * 0.45, entry * 0.0008)
        stop_pct = distance / entry
        # Reject exceptionally wide stops rather than disguising them as scalps.
        if not 0.0005 <= stop_pct <= 0.006:
            i += 1
            continue
        stop = entry - distance if direction == "LONG" else entry + distance
        tp1 = entry + distance if direction == "LONG" else entry - distance
        tp2 = entry + 2 * distance if direction == "LONG" else entry - 2 * distance
        entry_fill = entry * (1 + slippage_rate if direction == "LONG" else 1 - slippage_rate)
        stop_fill = stop * (1 - slippage_rate if direction == "LONG" else 1 + slippage_rate)
        gross_loss_per_unit = ((entry_fill - stop_fill) if direction == "LONG"
                               else (stop_fill - entry_fill))
        loss_per_unit_costed = gross_loss_per_unit + (entry_fill + stop_fill) * fee_rate
        if loss_per_unit_costed <= 0:
            i += 1
            continue
        quantity = risk_usdt / loss_per_unit_costed
        remaining = quantity
        gross = 0.0
        fees = entry_fill * quantity * fee_rate
        tp1_done = False
        exit_reason = "end_of_data"
        exit_ts = int(one[-1][0])
        last_index = min(len(one) - 1, i + max_hold_bars)

        def close(qty: float, price: float) -> None:
            nonlocal remaining, gross, fees
            qty = min(qty, remaining)
            if qty <= 0:
                return
            fill = price * (1 - slippage_rate if direction == "LONG" else 1 + slippage_rate)
            gross += ((fill - entry_fill) if direction == "LONG" else (entry_fill - fill)) * qty
            fees += fill * qty * fee_rate
            remaining -= qty

        end_index = min(len(one), i + 1 + max_hold_bars)
        for j in range(i + 1, end_index):
            bar = one[j]
            high, low = float(bar[2]), float(bar[3])
            stop_hit = low <= (entry if tp1_done else stop) if direction == "LONG" else high >= (entry if tp1_done else stop)
            tp1_hit = high >= tp1 if direction == "LONG" else low <= tp1
            tp2_hit = high >= tp2 if direction == "LONG" else low <= tp2
            # Conservative: stop wins when both stop and target are inside one OHLC bar.
            if stop_hit:
                close(remaining, entry if tp1_done else stop)
                exit_reason = "entry_stop_after_tp1" if tp1_done else "stop_loss"
                exit_ts, last_index = int(bar[0]), j
                break
            tp1_was_done = tp1_done
            if not tp1_done and tp1_hit:
                close(quantity * 0.5, tp1)
                tp1_done = True
            if tp1_was_done and remaining > quantity * 1e-10 and tp2_hit:
                close(remaining, tp2)
                exit_reason, exit_ts, last_index = "take_profit_2", int(bar[0]), j
                break
            if remaining <= quantity * 1e-10:
                exit_reason, exit_ts, last_index = "take_profit_2", int(bar[0]), j
                break
        else:
            last_index = end_index - 1
            exit_reason = "time_exit" if end_index < len(one) else "end_of_data"

        if remaining > quantity * 1e-10:
            close(remaining, float(one[last_index][4]))
            exit_ts = int(one[last_index][0])
        net = gross - fees
        trades.append({
            "symbol": symbol, "direction": direction,
            "signal_time_ms": signal_ts, "entry_time_ms": int(entry_bar[0]),
            "exit_time_ms": exit_ts, "entry_price": entry_fill,
            "stop_loss": stop, "take_profit_1": tp1, "take_profit_2": tp2,
            "risk_budget_usdt": risk_usdt, "gross_pnl_usdt": gross,
            "fees_usdt": fees, "net_pnl_usdt": net,
            "r_multiple": net / risk_usdt, "exit_reason": exit_reason,
            "trend_15m": "bullish" if trend_long else "bearish",
            "pullback_5m": "ema20_reclaim",
            "trigger_1m": "three_bar_breakout",
            "adx_15m": round(adx15, 2),
            "stop_distance_percent": round(stop_pct * 100, 4),
            "execution": "paper_only",
        })
        i = max(last_index + 1, i + 1)

    stats = summarize_trades(trades, initial_equity=500.0)
    return {
        "symbol": symbol, "strategy": "15m trend filter + 5m EMA20 pullback/reclaim + 1m three-bar breakout; next-1m-open entry",
        "candles_used": {"1m": len(one), "5m": len(five), "15m": len(fifteen)},
        "period_start_ms": int(one[0][0]), "period_end_ms": int(one[-1][0]),
        "risk_usdt_per_trade": risk_usdt, "trades": trades, "stats": stats,
        "execution": "paper_only_no_orders_sent",
        "limitations": [
            "A 15 USDT risk budget is a sizing estimate, not a guaranteed maximum loss; gaps and execution slippage can exceed it.",
            "Fees and slippage are estimates; actual futures funding, spread and fills may differ.",
            "OHLC simulation assumes the stop is hit first when stop and target are touched in the same 1m candle.",
            "Only completed 5m and 15m candles are used; entry is the next 1m candle open.",
            "This is a fixed, unoptimized research strategy and is not evidence of future profitability.",
            "Recent 1m history is short; more symbols and market regimes are required before considering any live use.",
        ],
    }


def run_scalp_walk_forward(
    candles_1m: list[list[float]], candles_5m: list[list[float]],
    candles_15m: list[list[float]], *, symbol: str, risk_usdt: float = 15.0,
    fee_rate: float = 0.0006, slippage_rate: float = 0.0005,
    folds: int = 3,
) -> dict[str, Any]:
    if not isinstance(folds, int) or not 2 <= folds <= 5:
        raise ValueError("folds must be between 2 and 5")
    one = _validate_rows(candles_1m, "1m")
    warmup = 1000
    if len(one) < warmup + folds * 100:
        raise ValueError(f"at least {warmup + folds * 100} one-minute candles are required")
    fold_size = (len(one) - warmup) // folds
    reports, all_trades = [], []
    for n in range(folds):
        start = warmup + n * fold_size
        end = len(one) if n == folds - 1 else warmup + (n + 1) * fold_size
        start_ts = int(one[start][0])
        prefix_end = int(one[end - 1][0])
        one_prefix = one[:end]
        five_prefix = [x for x in candles_5m if int(x[0]) <= prefix_end]
        fifteen_prefix = [x for x in candles_15m if int(x[0]) <= prefix_end]
        report = run_scalp_backtest(
            one_prefix, five_prefix, fifteen_prefix, symbol=symbol,
            risk_usdt=risk_usdt, fee_rate=fee_rate, slippage_rate=slippage_rate,
            start_time_ms=start_ts,
        )
        oos = [t for t in report["trades"] if start_ts <= int(t["signal_time_ms"]) <= prefix_end]
        stats = summarize_trades(oos, initial_equity=500.0)
        reports.append({
            "fold": n + 1, "warmup_1m_candles": start,
            "test_1m_candles": end - start, "test_start_ms": start_ts,
            "test_end_ms": prefix_end, "out_of_sample_trades": len(oos),
            "stats": stats,
        })
        all_trades.extend(oos)
    return {
        "symbol": symbol, "timeframes": ["15m", "5m", "1m"],
        "candles_used": {"1m": len(one), "5m": len(candles_5m), "15m": len(candles_15m)},
        "folds": reports, "out_of_sample": summarize_trades(all_trades, initial_equity=500.0),
        "trades": all_trades,
        "method": "Three sequential out-of-sample folds; 15m/5m context is restricted to candles fully closed before each 1m signal; no parameter optimization.",
        "execution": "paper_only_no_orders_sent",
        "limitations": [
            "15 USDT is nominal risk sizing, not a hard loss cap.",
            "Short recent 1m history and small trade counts can make results inconclusive.",
            "Funding, spread, queue position and live execution are not modeled.",
            "No real orders or private account access are used.",
        ],
    }
