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
        "return_percent_on_500": round(sum(pnls) / initial_equity * 100, 4),
        "profit_factor": round(gross_profit / gross_loss, 4) if gross_loss else ("infinite" if gross_profit else None),
        "max_drawdown_percent": round(max_dd, 4),
        "average_net_pnl_usdt": round(sum(pnls) / len(pnls), 4) if pnls else 0.0,
    }


def _simulate(rows: list[list[float]], start_idx: int, side: str, entry: float,
              stop: float, target: float, risk_usdt: float, fee_rate: float,
              slippage_rate: float, max_bars: int) -> tuple[dict[str, Any], int]:
    distance = abs(entry - stop)
    if entry <= 0 or distance <= 0 or risk_usdt <= 0:
        raise ValueError("invalid entry, stop or risk")
    qty = risk_usdt / distance
    cost_rate = fee_rate + slippage_rate
    end_idx = min(len(rows) - 1, start_idx + max_bars)
    exit_price, reason, exit_idx = rows[end_idx][4], "time_exit", end_idx
    for j in range(start_idx, end_idx + 1):
        high, low = rows[j][2], rows[j][3]
        if side == "LONG":
            # Conservative same-candle policy: stop wins if both levels are touched.
            if low <= stop:
                exit_price, reason, exit_idx = stop, "stop_loss", j
                break
            if high >= target:
                exit_price, reason, exit_idx = target, "take_profit_2", j
                break
        else:
            if high >= stop:
                exit_price, reason, exit_idx = stop, "stop_loss", j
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
    return {
        "ok": True, "model": model, "symbol": symbol,
        "history": {
            "candles_received": len(rows),
            "start_utc": datetime.fromtimestamp(rows[0][0] / 1000, timezone.utc).isoformat(),
            "end_utc": datetime.fromtimestamp(rows[-1][0] / 1000, timezone.utc).isoformat(),
            "out_of_sample_start_utc": datetime.fromtimestamp(split_ts / 1000, timezone.utc).isoformat(),
            "in_sample_percent": 70, "out_of_sample_percent": 30,
        },
        "costs": {"fee_rate_each_side": fee_rate, "slippage_rate_each_side": slippage_rate,
                  "position_sizing": "fixed_risk_usdt_using_stop_distance"},
        "full_sample": _stats(trades), "out_of_sample": _stats(oos),
        "trades_detail": trades[-min(requested, 100):],
        "methodology": [
            "سیگنال فقط با کندل‌های بسته‌شده و اطلاعات موجود تا همان زمان محاسبه شده است.",
            "ورود در بازشدن کندل بعدی؛ هیچ ورود با قیمت بسته‌شدن همان کندل فرض نشده است.",
            "کارمزد و لغزش قیمت در ورود و خروج کسر شده‌اند.",
            "اگر حد ضرر و حد سود در یک کندل لمس شوند، حد ضرر مقدم فرض شده است.",
            "حداکثر زمان نگهداری محدود است؛ معامله باز در پایان بازه با قیمت بسته‌شدن بسته می‌شود.",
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
        trades.append(trade)
        next_allowed = exit_idx + 1
    return _finish("meme_surge_hunter_v1", symbol, five, trades, split_ts,
                   fee_rate, slippage_rate, detail_limit)
