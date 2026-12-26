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
    if len(cleaned) < 60:
        raise ValueError(f"at least 60 valid {label} candles are required")
    if len({int(x[0]) for x in cleaned}) != len(cleaned):
        dedup = {int(x[0]): x for x in cleaned}
        cleaned = [dedup[k] for k in sorted(dedup)]
    return cleaned



def _rsi(values: list[float], period: int = 14) -> float:
    if len(values) < period + 1:
        return 50.0
    changes = [values[i] - values[i - 1] for i in range(len(values) - period, len(values))]
    gains = sum(max(x, 0.0) for x in changes) / period
    losses = sum(max(-x, 0.0) for x in changes) / period
    if losses <= 1e-12:
        return 100.0 if gains > 0 else 50.0
    rs = gains / losses
    return 100.0 - (100.0 / (1.0 + rs))


def _macd_hist_pair(values: list[float]) -> tuple[float, float]:
    if len(values) < 35:
        return 0.0, 0.0
    fast, slow = values[0], values[0]
    macd, hist = [], []
    for value in values:
        fast = (2.0 / 13.0) * value + (11.0 / 13.0) * fast
        slow = (2.0 / 27.0) * value + (25.0 / 27.0) * slow
        macd.append(fast - slow)
    signal = macd[0]
    for value in macd:
        signal = (2.0 / 10.0) * value + (8.0 / 10.0) * signal
        hist.append(value - signal)
    return hist[-1], hist[-2]


def _rolling_vwap(rows: list[list[float]], period: int = 20) -> float:
    sample = rows[-period:]
    volume = sum(max(0.0, row[5]) for row in sample)
    if volume <= 0:
        return sample[-1][4] if sample else 0.0
    return sum(((row[2] + row[3] + row[4]) / 3.0) * max(0.0, row[5])
               for row in sample) / volume


def run_scalp_backtest(
    candles_1m: list[list[float]], candles_5m: list[list[float]],
    candles_15m: list[list[float]], *, symbol: str,
    risk_usdt: float = 15.0, fee_rate: float = 0.0006,
    slippage_rate: float = 0.0005, start_time_ms: int | None = None,
    strategy_mode: str = "raschke_pullback", reverse_signals: bool = False,
) -> dict[str, Any]:
    """Run one fixed 15m/5m/1m strategy; optionally invert only its entry direction."""
    if not isfinite(risk_usdt) or not 0 < risk_usdt <= 15:
        raise ValueError("risk_usdt must be greater than 0 and no more than 15 USDT")
    if (not isfinite(fee_rate) or not isfinite(slippage_rate)
            or fee_rate < 0 or slippage_rate < 0):
        raise ValueError("fee_rate and slippage_rate must be finite and non-negative")
    allowed_modes = {"raschke_pullback", "donchian_breakout", "elder_impulse", "adaptive_hybrid", "ai_hunter_x9"}
    if strategy_mode not in allowed_modes:
        raise ValueError(f"strategy_mode must be one of {sorted(allowed_modes)}")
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
        if strategy_mode == "ai_hunter_x9":
            # X9 uses the 15m trend as context; entries require multi-factor
            # confirmation and a 1m liquidity sweep.
            trend_long = ema20_15 > ema50_15 and last15 > ema20_15
            trend_short = ema20_15 < ema50_15 and last15 < ema20_15
        if strategy_mode == "elder_impulse":
            # Elder-style impulse confirmation: MACD histogram slope must agree with the trend.
            macd_values = []
            fast_series, slow_series = [], []
            fast_v, slow_v = c15[0], c15[0]
            for price in c15:
                fast_v = (2 / 13) * price + (11 / 13) * fast_v
                slow_v = (2 / 27) * price + (25 / 27) * slow_v
                fast_series.append(fast_v)
                slow_series.append(slow_v)
                macd_values.append(fast_v - slow_v)
            signal_v = macd_values[0]
            hist = []
            for value in macd_values:
                signal_v = (2 / 10) * value + (8 / 10) * signal_v
                hist.append(value - signal_v)
            trend_long = trend_long and len(hist) >= 2 and hist[-1] > hist[-2]
            trend_short = trend_short and len(hist) >= 2 and hist[-1] < hist[-2]
        if strategy_mode == "donchian_breakout" and adx15 < 20:
            trend_long = trend_short = False
        # Adaptive hybrid: avoid low-strength chop; choose pullback or breakout
        # from the completed 15m regime, without looking ahead.
        if strategy_mode == "adaptive_hybrid" and adx15 < 18:
            trend_long = trend_short = False
        if not (trend_long or trend_short):
            i += 1
            continue

        ema20_5 = _ema([x[4] for x in h5[-60:]], 20)
        atr5 = _atr(h5[-20:])
        if atr5 <= 0:
            i += 1
            continue
        pullback = h5[-1]
        long_pullback = short_pullback = False
        x9_long_score = x9_short_score = 0
        x9_factors: dict[str, Any] = {}
        if strategy_mode == "ai_hunter_x9":
            five_closes = [x[4] for x in h5]
            rsi5 = _rsi(five_closes[-40:], 14)
            macd_now, macd_prev = _macd_hist_pair(five_closes[-80:])
            volume_base = sum(x[5] for x in h5[-21:-1]) / 20.0
            relative_volume = pullback[5] / volume_base if volume_base > 0 else 0.0
            vwap5 = _rolling_vwap(h5, 20)
            recent_1m = one[max(0, i - 12):i]
            prior_lows = [x[3] for x in recent_1m]
            prior_highs = [x[2] for x in recent_1m]
            sweep_low = min(prior_lows) if prior_lows else float("inf")
            sweep_high = max(prior_highs) if prior_highs else float("-inf")
            candle = one[i]
            body = abs(candle[4] - candle[1])
            lower_wick = min(candle[1], candle[4]) - candle[3]
            upper_wick = candle[2] - max(candle[1], candle[4])
            bullish_sweep = bool(prior_lows) and candle[3] < sweep_low and candle[4] > sweep_low and candle[4] > candle[1] and lower_wick >= body * 0.75
            bearish_sweep = bool(prior_highs) and candle[2] > sweep_high and candle[4] < sweep_high and candle[4] < candle[1] and upper_wick >= body * 0.75
            prior_trigger = one[i - 3:i]
            trigger_high = max(x[2] for x in prior_trigger) if len(prior_trigger) == 3 else float("inf")
            trigger_low = min(x[3] for x in prior_trigger) if len(prior_trigger) == 3 else float("-inf")
            long_votes = {
                "15m_trend": 2 if trend_long else 0,
                "adx_strength": 1 if adx15 >= 20 else 0,
                "rsi_momentum": 1 if 54 <= rsi5 <= 68 else 0,
                "macd_momentum": 1 if macd_now > macd_prev and macd_now > 0 else 0,
                "relative_volume": 1 if relative_volume >= 1.5 else 0,
                "vwap_position": 1 if candle[4] > vwap5 else 0,
                "liquidity_sweep": 2 if bullish_sweep else 0,
                "price_confirmation": 1 if candle[4] > trigger_high else 0,
            }
            short_votes = {
                "15m_trend": 2 if trend_short else 0,
                "adx_strength": 1 if adx15 >= 18 else 0,
                "rsi_momentum": 1 if 32 <= rsi5 <= 46 else 0,
                "macd_momentum": 1 if macd_now < macd_prev and macd_now < 0 else 0,
                "relative_volume": 1 if relative_volume >= 1.3 else 0,
                "vwap_position": 1 if candle[4] < vwap5 else 0,
                "liquidity_sweep": 2 if bearish_sweep else 0,
                "price_confirmation": 1 if candle[4] < trigger_low else 0,
            }
            x9_long_score = sum(long_votes.values())
            x9_short_score = sum(short_votes.values())
            x9_factors = {
                "long": long_votes, "short": short_votes,
                "rsi_5m": round(rsi5, 2), "macd_histogram": round(macd_now, 8),
                "relative_volume_5m": round(relative_volume, 3),
                "vwap_5m": round(vwap5, 8),
                "liquidity_sweep": "bullish" if bullish_sweep else "bearish" if bearish_sweep else "none",
                "minimum_score": 8,
            }
            long_pullback = x9_long_score >= 8 and x9_long_score >= x9_short_score + 2
            short_pullback = x9_short_score >= 8 and x9_short_score >= x9_long_score + 2
        elif strategy_mode == "raschke_pullback":
            # Raschke-style trend pullback to EMA20, then reclaim.
            long_pullback = (trend_long and pullback[3] <= ema20_5 + atr5 * 0.20
                             and pullback[4] > ema20_5 and pullback[4] >= pullback[1])
            short_pullback = (trend_short and pullback[2] >= ema20_5 - atr5 * 0.20
                              and pullback[4] < ema20_5 and pullback[4] <= pullback[1])
        elif strategy_mode == "donchian_breakout":
            # Donchian channel breakout: current completed 5m close clears prior 20-bar range.
            channel = h5[-21:-1]
            if len(channel) == 20:
                avg_vol = sum(x[5] for x in channel) / 20
                high_band = max(x[2] for x in channel)
                low_band = min(x[3] for x in channel)
                long_pullback = trend_long and pullback[4] > high_band and pullback[5] >= avg_vol * 1.5
                short_pullback = trend_short and pullback[4] < low_band and pullback[5] >= avg_vol * 1.5
        elif strategy_mode == "elder_impulse":
            # Elder-style second screen: 5m Force Index crosses zero after a shallow EMA20 retest.
            force = [(h5[k][4] - h5[k-1][4]) * h5[k][5] for k in range(1, len(h5))]
            if len(force) >= 4:
                force_now = _ema(force[-3:], 2)
                force_prev = _ema(force[-4:-1], 2)
                long_pullback = (trend_long and force_prev <= 0 < force_now
                                 and pullback[3] <= ema20_5 + atr5 * 0.35
                                 and pullback[4] > ema20_5)
                short_pullback = (trend_short and force_prev >= 0 > force_now
                                  and pullback[2] >= ema20_5 - atr5 * 0.35
                                  and pullback[4] < ema20_5)
        else:
            # Hybrid regime switch: trend continuation pullback in moderate ADX;
            # high-strength expansion uses a 20-bar Donchian breakout + volume.
            if adx15 >= 24:
                channel = h5[-21:-1]
                if len(channel) == 20:
                    avg_vol = sum(x[5] for x in channel) / 20
                    high_band = max(x[2] for x in channel)
                    low_band = min(x[3] for x in channel)
                    long_pullback = (trend_long and pullback[4] > high_band
                                     and pullback[5] >= avg_vol * 1.5)
                    short_pullback = (trend_short and pullback[4] < low_band
                                      and pullback[5] >= avg_vol * 1.5)
            else:
                # Reject chasing an already extended move; require EMA20 reclaim.
                long_pullback = (trend_long and pullback[3] <= ema20_5 + atr5 * 0.20
                                 and pullback[4] > ema20_5 and pullback[4] >= pullback[1]
                                 and pullback[4] - ema20_5 <= atr5 * 1.5)
                short_pullback = (trend_short and pullback[2] >= ema20_5 - atr5 * 0.20
                                  and pullback[4] < ema20_5 and pullback[4] <= pullback[1]
                                  and ema20_5 - pullback[4] <= atr5 * 1.5)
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
        # Contrarian experiment: keep every original setup/filter unchanged,
        # but take the opposite side at the next candle open.
        if reverse_signals:
            direction = "SHORT" if direction == "LONG" else "LONG"

        entry_bar = one[i + 1]
        entry = float(entry_bar[1])
        atr1 = _atr(one[max(0, i - 20):i + 1])
        distance = max(atr1 * 1.6, atr5 * 0.45, entry * 0.0008)
        if strategy_mode == "ai_hunter_x9":
            # Give the sweep-reversal setup more room; position size is reduced
            # so the nominal risk budget remains unchanged before gaps/slippage.
            distance = max(atr1 * 2.0, atr5 * 0.60, entry * 0.0010)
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
        position_notional_usdt = entry_fill * quantity
        estimated_entry_fee_usdt = entry_fill * quantity * fee_rate
        estimated_stop_fee_usdt = stop_fill * quantity * fee_rate
        estimated_round_trip_slippage_usdt = (
            abs(entry_fill - entry) + abs(stop_fill - stop)
        ) * quantity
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
            "risk_budget_usdt": risk_usdt,
            "position_notional_usdt": round(position_notional_usdt, 4),
            "stop_distance_percent": round(abs(entry - stop) / entry * 100, 4),
            "estimated_entry_fee_usdt": round(estimated_entry_fee_usdt, 6),
            "estimated_stop_fee_usdt": round(estimated_stop_fee_usdt, 6),
            "estimated_round_trip_slippage_usdt": round(estimated_round_trip_slippage_usdt, 6),
            "gross_pnl_usdt": gross, "fees_usdt": fees, "net_pnl_usdt": net,
            "r_multiple": net / risk_usdt, "exit_reason": exit_reason,
            "trend_15m": "bullish" if trend_long else "bearish",
            "strategy_mode": strategy_mode,
            "direction_mode": "reversed" if reverse_signals else "original",
            "x9_score": max(x9_long_score, x9_short_score) if strategy_mode == "ai_hunter_x9" else None,
            "x9_factors": x9_factors if strategy_mode == "ai_hunter_x9" else None,
            "pullback_5m": (
                "donchian_20_breakout" if strategy_mode == "donchian_breakout"
                or (strategy_mode == "adaptive_hybrid" and adx15 >= 24)
                else "force_index_zero_cross" if strategy_mode == "elder_impulse"
                else "ema20_reclaim"
            ),
            "trigger_1m": "three_bar_breakout",
            "setup_regime": ("donchian_expansion" if strategy_mode == "adaptive_hybrid" and adx15 >= 24 else "ema20_pullback" if strategy_mode == "adaptive_hybrid" else strategy_mode),
            "adx_15m": round(adx15, 2),
            "stop_distance_percent": round(stop_pct * 100, 4),
            "execution": "paper_only",
        })
        i = max(last_index + 1, i + 1)

    stats = summarize_trades(trades, initial_equity=500.0)
    return {
        "symbol": symbol, "strategy_mode": strategy_mode,
        "direction_mode": "reversed" if reverse_signals else "original",
        "strategy": {
            "raschke_pullback": "15m trend/ADX + 5m EMA20 first pullback/reclaim + 1m breakout",
            "donchian_breakout": "15m trend/ADX>=20 + 5m 20-bar Donchian breakout with volume>=1.5x + 1m confirmation",
            "elder_impulse": "15m EMA trend + rising/falling MACD histogram + 5m Force Index zero-cross near EMA20 + 1m breakout",
            "adaptive_hybrid": "15m trend/ADX regime gate; 5m EMA20 pullback for ADX 18-24 or 20-bar Donchian+1.5x volume for ADX>=24; 1m breakout",
            "ai_hunter_x9": "15m trend context + 5m RSI/MACD/relative-volume/VWAP + 1m liquidity sweep and price confirmation; minimum 8/10 directional score",
        }[strategy_mode],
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
    folds: int = 3, strategy_mode: str = "raschke_pullback",
    reverse_signals: bool = False,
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
            start_time_ms=start_ts, strategy_mode=strategy_mode,
            reverse_signals=reverse_signals,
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
        "symbol": symbol, "strategy_mode": strategy_mode,
        "direction_mode": "reversed" if reverse_signals else "original",
        "timeframes": ["15m", "5m", "1m"],
        "candles_used": {"1m": len(one), "5m": len(candles_5m), "15m": len(candles_15m)},
        "folds": reports, "out_of_sample": summarize_trades(all_trades, initial_equity=500.0),
        "trades": all_trades,
        "method": "Three sequential out-of-sample folds; 15m/5m context is restricted to candles fully closed before each 1m signal; no parameter optimization.",
        "model_notes": (["X9 is a technical-only prototype. Timestamp-aligned historical news, funding and open-interest feeds are not included in this backtest."] if strategy_mode == "ai_hunter_x9" else []),
        "execution": "paper_only_no_orders_sent",
        "limitations": [
            "15 USDT is nominal risk sizing, not a hard loss cap.",
            "Short recent 1m history and small trade counts can make results inconclusive.",
            "Funding, spread, queue position and live execution are not modeled.",
            "No real orders or private account access are used.",
        ],
    }



def run_strategy_lab_walk_forward(
    candles_1m: list[list[float]], candles_5m: list[list[float]],
    candles_15m: list[list[float]], *, symbol: str, risk_usdt: float = 15.0,
    fee_rate: float = 0.0006, slippage_rate: float = 0.0005, folds: int = 3,
) -> dict[str, Any]:
    """Compare four original strategies and their strict direction-inverted counterparts."""
    modes = ("adaptive_hybrid", "raschke_pullback", "donchian_breakout", "elder_impulse")
    results = {}
    for mode in modes:
        for reversed_mode in (False, True):
            key = f"reverse_{mode}" if reversed_mode else mode
            results[key] = run_scalp_walk_forward(
                candles_1m, candles_5m, candles_15m, symbol=symbol,
                risk_usdt=risk_usdt, fee_rate=fee_rate,
                slippage_rate=slippage_rate, folds=folds, strategy_mode=mode,
                reverse_signals=reversed_mode,
            )
    results["ai_hunter_x9"] = run_scalp_walk_forward(
        candles_1m, candles_5m, candles_15m, symbol=symbol,
        risk_usdt=risk_usdt, fee_rate=fee_rate,
        slippage_rate=slippage_rate, folds=folds, strategy_mode="ai_hunter_x9",
    )
    def rank_key(mode: str):
        stats = results[mode]["out_of_sample"]
        pf = stats.get("profit_factor")
        pf_value = float(pf) if isinstance(pf, (int, float)) else 0.0
        return pf_value, float(stats.get("net_pnl_usdt", 0.0))
    ranked = sorted(results, key=rank_key, reverse=True)
    return {
        "symbol": symbol,
        "method": "Four original strategies, four strict direction-inverted counterparts, and AI Hunter X9 compared on identical sequential out-of-sample folds; fees and slippage included; no parameter search.",
        "risk_usdt_per_trade": risk_usdt,
        "cost_assumptions": {"fee_rate_per_side": fee_rate, "slippage_rate_per_side": slippage_rate},
        "strategies": results,
        "ranking_by_oos_profit_factor_then_net_pnl": ranked,
        "original_modes": list(modes),
        "reversed_modes": [f"reverse_{mode}" for mode in modes],
        "new_model": "ai_hunter_x9",
        "execution": "paper_only_no_orders_sent",
        "selection_policy": "No strategy is promoted unless OOS net PnL > 0, profit factor > 1.15, max drawdown < 10%, and at least 50 OOS trades across the test set. This is a research gate, not a guarantee.",
    }
