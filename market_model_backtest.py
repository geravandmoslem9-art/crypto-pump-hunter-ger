"""Historical, no-lookahead replay for the three independent LBank market models."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from market_models import (
    analyze_futures, analyze_spot, analyze_meme_surge, aggregate_four_hour,
)


def _stats(trades: list[dict[str, Any]], initial_equity: float = 500.0) -> dict[str, Any]:
    pnls = [float(t["net_pnl_usdt"]) for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    gross_profit, gross_loss = sum(wins), abs(sum(losses))
    gross_pnl = sum(float(t.get("gross_pnl_usdt", 0.0)) for t in trades)
    estimated_costs = sum(float(t.get("estimated_fees_and_slippage_usdt", 0.0)) for t in trades)
    risk_budget = sum(float(t.get("risk_usdt", 0.0)) for t in trades)
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = abs(sum(losses) / len(losses)) if losses else 0.0
    break_even = avg_loss / (avg_win + avg_loss) * 100 if avg_win + avg_loss else 0.0
    equity = peak = initial_equity
    max_dd = 0.0
    for pnl in pnls:
        equity += pnl
        peak = max(peak, equity)
        if peak > 0:
            max_dd = max(max_dd, (peak - equity) / peak * 100)
    return {
        "trades": len(pnls), "wins": len(wins), "losses": len(losses),
        "win_rate_percent": round(len(wins) / len(pnls) * 100, 2) if pnls else 0.0,
        "net_pnl_usdt": round(sum(pnls), 4),
        "gross_pnl_before_costs_usdt": round(gross_pnl, 4),
        "estimated_fees_and_slippage_usdt": round(estimated_costs, 4),
        "cost_as_percent_of_risk_budget": round(estimated_costs / risk_budget * 100, 2) if risk_budget else 0.0,
        "average_winning_trade_net_usdt": round(avg_win, 4),
        "average_losing_trade_net_usdt": round(avg_loss, 4),
        "break_even_win_rate_percent_at_observed_payoff": round(break_even, 2),
        "return_percent_on_500": round(sum(pnls) / initial_equity * 100, 4),
        "profit_factor": round(gross_profit / gross_loss, 4) if gross_loss else ("infinite" if gross_profit else None),
        "max_drawdown_percent": round(max_dd, 4),
        "average_net_pnl_usdt": round(sum(pnls) / len(pnls), 4) if pnls else 0.0,
    }


def _factor_bucket(name: str, value: Any) -> str:
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (int, float)):
        v = float(value)
        if "rsi" in name:
            bounds = [("lt_30", v < 30), ("30_40", 30 <= v < 40), ("40_50", 40 <= v < 50),
                      ("50_60", 50 <= v < 60), ("60_70", 60 <= v < 70), ("70_80", 70 <= v < 80),
                      ("gte_80", v >= 80)]
        elif "relative_volume" in name or "volume_acceleration" in name:
            bounds = [("lt_0.8", v < 0.8), ("0.8_1.0", 0.8 <= v < 1.0),
                      ("1.0_1.3", 1.0 <= v < 1.3), ("1.3_1.8", 1.3 <= v < 1.8),
                      ("1.8_2.5", 1.8 <= v < 2.5), ("gte_2.5", v >= 2.5)]
        elif "return_" in name:
            bounds = [("lt_0", v < 0), ("0_1", 0 <= v < 1), ("1_2", 1 <= v < 2),
                      ("2_5", 2 <= v < 5), ("5_10", 5 <= v < 10), ("gte_10", v >= 10)]
        elif "close_location" in name or "range_expansion" in name:
            bounds = [("lt_0.5", v < 0.5), ("0.5_0.7", 0.5 <= v < 0.7),
                      ("0.7_1.0", 0.7 <= v < 1.0), ("gte_1.0", v >= 1.0)]
        else:
            return f"{v:.2f}"
        for label, matched in bounds:
            if matched:
                return label
    return str(value)


def _factor_breakdown(trades: list[dict[str, Any]]) -> dict[str, Any]:
    result: dict[str, list[dict[str, Any]]] = {}
    for trade in trades:
        factors = trade.get("signal_factors") or {}
        if not isinstance(factors, dict):
            continue
        for name, value in factors.items():
            key = f"{name}={_factor_bucket(name, value)}"
            result.setdefault(key, []).append(trade)
    return {
        key: {
            "trades": len(items),
            "wins": sum(1 for t in items if float(t.get("net_pnl_usdt", 0.0)) > 0),
            "win_rate_percent": round(sum(1 for t in items if float(t.get("net_pnl_usdt", 0.0)) > 0) / len(items) * 100, 2),
            "net_pnl_usdt": round(sum(float(t.get("net_pnl_usdt", 0.0)) for t in items), 4),
            "average_net_pnl_usdt": round(sum(float(t.get("net_pnl_usdt", 0.0)) for t in items) / len(items), 4),
        }
        for key, items in sorted(result.items())
    }

def _trade_breakdown(trades: list[dict[str, Any]], key_fn) -> dict[str, Any]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for trade in trades:
        key = str(key_fn(trade))
        groups.setdefault(key, []).append(trade)
    result = {}
    for key, items in sorted(groups.items()):
        pnls = [float(t.get("net_pnl_usdt", 0.0)) for t in items]
        result[key] = {
            "trades": len(items),
            "wins": sum(1 for pnl in pnls if pnl > 0),
            "win_rate_percent": round(sum(1 for pnl in pnls if pnl > 0) / len(items) * 100, 2),
            "net_pnl_usdt": round(sum(pnls), 4),
            "average_net_pnl_usdt": round(sum(pnls) / len(items), 4),
        }
    return result


def _simulate(rows: list[list[float]], start_idx: int, side: str, entry: float,
              stop: float, target: float, risk_usdt: float, fee_rate: float,
              slippage_rate: float, max_bars: int) -> tuple[dict[str, Any], int]:
    distance = abs(entry - stop)
    if entry <= 0 or distance <= 0 or risk_usdt <= 0:
        raise ValueError("invalid entry, stop or risk")
    cost_rate = fee_rate + slippage_rate
    # Size to the all-in stop budget, not just the raw price distance.
    # This includes estimated entry+exit fees and slippage; gap-through stops can still exceed it.
    all_in_loss_per_unit = distance + (entry + stop) * cost_rate
    qty = risk_usdt / all_in_loss_per_unit
    end_idx = min(len(rows) - 1, start_idx + max_bars)
    exit_price, reason, exit_idx = rows[end_idx][4], "time_exit", end_idx
    for j in range(start_idx, end_idx + 1):
        high, low = rows[j][2], rows[j][3]
        if side == "LONG":
            # Conservative same-candle policy: stop wins if both levels are touched.
            if low <= stop:
                # A stop-market order can fill worse than its trigger after a gap.
                exit_price, reason, exit_idx = min(stop, rows[j][1]), "stop_loss", j
                break
            if high >= target:
                exit_price, reason, exit_idx = target, "take_profit_2", j
                break
        else:
            if high >= stop:
                # A stop-market order can fill worse than its trigger after a gap.
                exit_price, reason, exit_idx = max(stop, rows[j][1]), "stop_loss", j
                break
            if low <= target:
                exit_price, reason, exit_idx = target, "take_profit_2", j
                break
    gross = (exit_price - entry) * qty if side == "LONG" else (entry - exit_price) * qty
    fees = (entry * qty + exit_price * qty) * cost_rate
    net = gross - fees
    return ({
        "side": side, "entry": round(entry, 10), "exit": round(exit_price, 10),
        "stop_loss": round(stop, 10), "take_profit": round(target, 10),
        "exit_reason": reason, "entry_time_ms": int(rows[start_idx][0]),
        "exit_time_ms": int(rows[exit_idx][0]), "gross_pnl_usdt": round(gross, 6),
        "estimated_fees_and_slippage_usdt": round(fees, 6),
        "net_pnl_usdt": round(net, 6), "risk_usdt": risk_usdt,
        "net_r_multiple": round(net / risk_usdt, 4),
    }, exit_idx)


def _finish(model: str, symbol: str, rows: list[list[float]], trades: list[dict[str, Any]],
            split_ts: int, fee_rate: float, slippage_rate: float, requested: int) -> dict[str, Any]:
    oos = [t for t in trades if t["entry_time_ms"] >= split_ts]
    oos_stats = _stats(oos)
    if oos_stats["trades"] < 30:
        validation_status = "insufficient_out_of_sample_trades"
    elif oos_stats["net_pnl_usdt"] <= 0 or (isinstance(oos_stats["profit_factor"], (int, float)) and oos_stats["profit_factor"] <= 1):
        validation_status = "negative_out_of_sample_expectancy"
    else:
        validation_status = "paper_only_requires_forward_validation"
    return {
        "ok": True, "model": model, "symbol": symbol,
        "validation_status": validation_status,
        "minimum_out_of_sample_trades_for_reliability": 30,
        "history": {
            "candles_received": len(rows),
            "start_utc": datetime.fromtimestamp(rows[0][0] / 1000, timezone.utc).isoformat(),
            "end_utc": datetime.fromtimestamp(rows[-1][0] / 1000, timezone.utc).isoformat(),
            "out_of_sample_start_utc": datetime.fromtimestamp(split_ts / 1000, timezone.utc).isoformat(),
            "in_sample_percent": 70, "out_of_sample_percent": 30,
        },
        "costs": {"fee_rate_each_side": fee_rate, "slippage_rate_each_side": slippage_rate,
                  "position_sizing": "fixed_risk_usdt_using_stop_distance"},
        "full_sample": _stats(trades), "out_of_sample": oos_stats,
        "diagnostics": {
            "all_by_exit_reason": _trade_breakdown(trades, lambda t: t.get("exit_reason", "unknown")),
            "oos_by_exit_reason": _trade_breakdown(oos, lambda t: t.get("exit_reason", "unknown")),
            "all_by_entry_month_utc": _trade_breakdown(trades, lambda t: datetime.fromtimestamp(t["entry_time_ms"] / 1000, timezone.utc).strftime("%Y-%m")),
            "oos_by_entry_month_utc": _trade_breakdown(oos, lambda t: datetime.fromtimestamp(t["entry_time_ms"] / 1000, timezone.utc).strftime("%Y-%m")),
            "all_by_signal_score": _trade_breakdown(trades, lambda t: t.get("signal_score", "unknown")),
            "oos_by_signal_score": _trade_breakdown(oos, lambda t: t.get("signal_score", "unknown")),
            "all_by_signal_factor": _factor_breakdown(trades),
            "oos_by_signal_factor": _factor_breakdown(oos),
        },
        "trades_detail": trades[-min(requested, 100):],
        "methodology": [
            "سیگنال فقط با کندل‌های بسته‌شده و اطلاعات موجود تا همان زمان محاسبه شده است.",
            "ورود در بازشدن کندل بعدی؛ هیچ ورود با قیمت بسته‌شدن همان کندل فرض نشده است.",
            "کارمزد و لغزش قیمت در ورود و خروج کسر شده‌اند و در اندازه موقعیت برای ریسک توقف لحاظ شده‌اند.",
            "اگر حد ضرر و حد سود در یک کندل لمس شوند، حد ضرر مقدم فرض شده است.",
            "حداکثر زمان نگهداری محدود است؛ معامله باز در پایان بازه با قیمت بسته‌شدن بسته می‌شود.",
            "حد ضرر در صورت گپ از قیمت بازشدن بدتر اجرا می‌شود؛ زیان واقعی می‌تواند از بودجه ریسک بیشتر شود.",
            "بخش خارج از نمونه، ۳۰٪ پایانی تاریخ است و برای ارزیابی اصلی مناسب‌تر از نتیجه کل است.",
        ],
        "limitations": [
            "نتیجه بر اساس کندل است، نه دفتر سفارش و پرشدن واقعی سفارش.",
            "فاندینگ، اسپرد لحظه‌ای، لیکوییدیشن و تغییرات کارمزد سطح حساب در این نسخه مدل نشده‌اند.",
            "تعداد کم معاملات یا داده تاریخی کوتاه، نتیجه را از نظر آماری ضعیف می‌کند.",
        ],
        "execution": "historical_replay_only_no_orders_sent",
    }


def backtest_futures(one: list[list[float]], five: list[list[float]], fifteen: list[list[float]],
                     symbol: str, risk_usdt: float, fee_rate: float, slippage_rate: float,
                     detail_limit: int = 100) -> dict[str, Any]:
    if min(len(one), len(five), len(fifteen)) < 100:
        raise ValueError("برای بک‌تست فیوچرز حداقل ۱۰۰ کندل معتبر از هر تایم‌فریم لازم است")
    split_ts = one[int(len(one) * 0.70)][0]
    trades, next_allowed = [], 0
    for i in range(120, len(one) - 1, 5):
        ts = one[i][0]
        f = [r for r in five if r[0] + 300_000 <= ts][-120:]
        q = [r for r in fifteen if r[0] + 900_000 <= ts][-120:]
        if len(f) < 60 or len(q) < 60 or i < next_allowed:
            continue
        try:
            signal = analyze_futures(one[max(0, i-119):i+1], f, q, symbol)
        except ValueError:
            continue
        if signal["signal"] not in {"LONG", "SHORT"} or not signal.get("levels"):
            continue
        entry_idx = i + 1
        entry = one[entry_idx][1]
        ref = signal["levels"]["entry_reference"]
        stop_dist = abs(ref - signal["levels"]["stop_loss"])
        if stop_dist <= 0:
            continue
        side = signal["signal"]
        stop = entry - stop_dist if side == "LONG" else entry + stop_dist
        target = entry + 2 * stop_dist if side == "LONG" else entry - 2 * stop_dist
        trade, exit_idx = _simulate(one, entry_idx, side, entry, stop, target,
                                    risk_usdt, fee_rate, slippage_rate, 60)
        trade["signal_time_ms"] = int(ts)
        trade["signal_score"] = signal.get("score")
        trade["signal_factors"] = signal.get("factors")
        trades.append(trade)
        next_allowed = exit_idx + 1
    return _finish("futures_hunter_v1", symbol, one, trades, split_ts,
                   fee_rate, slippage_rate, detail_limit)


def backtest_spot(one: list[list[float]], symbol: str, risk_usdt: float, fee_rate: float,
                  slippage_rate: float, detail_limit: int = 100) -> dict[str, Any]:
    if len(one) < 500:
        raise ValueError("برای بک‌تست اسپات حداقل ۵۰۰ کندل یک‌ساعته لازم است")
    split_ts = one[int(len(one) * 0.70)][0]
    trades, next_allowed = [], 0
    for i in range(300, len(one) - 1):
        if i < next_allowed:
            continue
        history = one[:i+1]
        try:
            four = aggregate_four_hour(history, now_ms=int(one[i][0] + 3_600_000))
            signal = analyze_spot(history[-300:], four, symbol)
        except ValueError:
            continue
        if signal["signal"] != "BUY_CANDIDATE" or not signal.get("levels"):
            continue
        entry_idx, entry = i + 1, one[i+1][1]
        ref = signal["levels"]["entry_reference"]
        dist = abs(ref - signal["levels"]["stop_loss"])
        if dist <= 0:
            continue
        stop, target = entry - dist, entry + 2 * dist
        trade, exit_idx = _simulate(one, entry_idx, "LONG", entry, stop, target,
                                    risk_usdt, fee_rate, slippage_rate, 48)
        trade["signal_time_ms"] = int(one[i][0])
        trade["signal_score"] = signal.get("score")
        trade["signal_factors"] = signal.get("factors")
        trades.append(trade)
        next_allowed = exit_idx + 1
    return _finish("spot_trend_hunter_v1", symbol, one, trades, split_ts,
                   fee_rate, slippage_rate, detail_limit)


def backtest_meme(five: list[list[float]], fifteen: list[list[float]], symbol: str,
                  risk_usdt: float, fee_rate: float,
                  slippage_rate: float, detail_limit: int = 100) -> dict[str, Any]:
    if min(len(five), len(fifteen)) < 100:
        raise ValueError("برای بک‌تست میم‌کوین حداقل ۱۰۰ کندل معتبر از هر تایم‌فریم لازم است")
    split_ts = five[int(len(five) * 0.70)][0]
    trades, next_allowed = [], 0
    for i in range(100, len(five) - 1, 3):
        ts = five[i][0]
        q = [r for r in fifteen if r[0] + 900_000 <= ts][-120:]
        if len(q) < 60 or i < next_allowed:
            continue
        try:
            recent_24h = five[max(0, i-287):i+1]
            turnover_24h = sum(float(r[6]) if len(r) > 6 else float(r[5]) * float(r[4]) for r in recent_24h)
            signal = analyze_meme_surge(five[max(0, i-119):i+1], q, symbol, turnover_24h)
        except ValueError:
            continue
        if signal["signal"] != "SURGE_WATCH":
            continue
        entry_idx, entry = i + 1, five[i+1][1]
        # Meme model is spot-only and long-only. Volatility stop is 1.8 ATR.
        recent = five[max(0, i-29):i+1]
        trs = [max(r[2]-r[3], abs(r[2]-recent[j-1][4]), abs(r[3]-recent[j-1][4]))
               for j, r in enumerate(recent) if j > 0]
        atr = sum(trs[-14:]) / 14 if len(trs) >= 14 else 0
        dist = max(atr * 1.8, entry * 0.006)
        stop, target = entry - dist, entry + 2 * dist
        trade, exit_idx = _simulate(five, entry_idx, "LONG", entry, stop, target,
                                    risk_usdt, fee_rate, slippage_rate, 48)
        trade["signal_time_ms"] = int(ts)
        trade["signal_score"] = signal.get("score")
        trade["signal_factors"] = signal.get("factors")
        trades.append(trade)
        next_allowed = exit_idx + 1
    return _finish("meme_surge_hunter_v1", symbol, five, trades, split_ts,
                   fee_rate, slippage_rate, detail_limit)
