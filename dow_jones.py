"""Dow Jones Industrial Average (^DJI) 5-minute paper-analysis adapter.

Yahoo Finance chart data is an unofficial, best-effort public source. This module
never submits orders and reports results in index points, not broker USD P&L.
"""
import asyncio
import math
import time
from datetime import datetime, timezone

import aiohttp

YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/%5EDJI"
CACHE = {"at": 0.0, "rows": None}
CACHE_TTL = 45


def _ema(values, period):
    if len(values) < period:
        return None
    alpha = 2.0 / (period + 1.0)
    value = sum(values[:period]) / period
    out = [None] * (period - 1) + [value]
    for item in values[period:]:
        value = alpha * item + (1.0 - alpha) * value
        out.append(value)
    return out


def _rsi(values, period=14):
    out = [None] * len(values)
    if len(values) <= period:
        return out
    gains, losses = [], []
    for i in range(1, len(values)):
        change = values[i] - values[i - 1]
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    out[period] = 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    for i in range(period + 1, len(values)):
        avg_gain = (avg_gain * (period - 1) + gains[i - 1]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i - 1]) / period
        out[i] = 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    return out


def _atr(rows, period=14):
    out = [None] * len(rows)
    trs = []
    for i, row in enumerate(rows):
        if i == 0:
            trs.append(row["high"] - row["low"])
        else:
            prev = rows[i - 1]["close"]
            trs.append(max(row["high"] - row["low"], abs(row["high"] - prev), abs(row["low"] - prev)))
        if i >= period - 1:
            out[i] = sum(trs[i - period + 1:i + 1]) / period
    return out


async def fetch_dow_jones_5m(range_period="1mo"):
    if range_period not in ("5d", "1mo"):
        raise ValueError("range must be 5d or 1mo")
    now = time.monotonic()
    if CACHE["rows"] is not None and now - CACHE["at"] < CACHE_TTL and range_period == "1mo":
        return [dict(row) for row in CACHE["rows"]], dict(CACHE["meta"])

    timeout = aiohttp.ClientTimeout(total=18, connect=6)
    params = {"range": range_period, "interval": "5m", "includePrePost": "false"}
    headers = {"User-Agent": "Mozilla/5.0 (compatible; CryptoHunter/1.0)", "Accept": "application/json"}
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        async with session.get(YAHOO_URL, params=params) as response:
            if response.status != 200:
                raise RuntimeError(f"Yahoo Finance HTTP {response.status}")
            payload = await response.json(content_type=None)

    chart = payload.get("chart") or {}
    if chart.get("error"):
        raise RuntimeError(str(chart["error"])[:250])
    results = chart.get("result") or []
    if not results:
        raise RuntimeError("Yahoo Finance returned no ^DJI chart data")
    result = results[0]
    timestamps = result.get("timestamp") or []
    quote_list = ((result.get("indicators") or {}).get("quote") or [{}])
    quote = quote_list[0]
    rows = []
    fields = ("open", "high", "low", "close", "volume")
    for i, stamp in enumerate(timestamps):
        values = {key: (quote.get(key) or [None] * len(timestamps))[i] for key in fields}
        if any(values[key] is None for key in ("open", "high", "low", "close")):
            continue
        row = {"timestamp": int(stamp) * 1000}
        for key in fields:
            value = values[key]
            row[key] = float(value) if value is not None else 0.0
        if not all(math.isfinite(row[key]) for key in ("open", "high", "low", "close")):
            continue
        rows.append(row)

    # Exclude the currently-forming 5-minute bar to avoid look-ahead.
    current_bucket_ms = (int(time.time() // 300) * 300) * 1000
    rows = [row for row in rows if row["timestamp"] < current_bucket_ms]
    rows.sort(key=lambda row: row["timestamp"])
    if len(rows) < 80:
        raise RuntimeError(f"Insufficient closed 5-minute bars: {len(rows)}")
    if range_period == "1mo":
        CACHE.update({"at": time.monotonic(), "rows": [dict(row) for row in rows], "meta": {"symbol": meta.get("symbol", "^DJI"), "exchange_timezone": meta.get("exchangeTimezoneName"), "currency": meta.get("currency"), "range": range_period, "interval": "5m"}})
    meta = result.get("meta") or {}
    return rows, {
        "symbol": meta.get("symbol", "^DJI"),
        "exchange_timezone": meta.get("exchangeTimezoneName"),
        "currency": meta.get("currency"),
        "range": range_period,
        "interval": "5m",
    }


def _build_signal(rows):
    closes = [row["close"] for row in rows]
    fast, slow, rsis, atrs = _ema(closes, 20), _ema(closes, 50), _rsi(closes), _atr(rows)
    signals = [None] * len(rows)
    for i in range(1, len(rows)):
        if None in (fast[i], slow[i], fast[i - 1], rsis[i], atrs[i]):
            continue
        # Trend-following pullback: close crosses back through EMA20 in the EMA50 trend.
        if fast[i] > slow[i] and closes[i - 1] <= fast[i - 1] and closes[i] > fast[i] and 50 <= rsis[i] <= 68:
            signals[i] = "LONG"
        elif fast[i] < slow[i] and closes[i - 1] >= fast[i - 1] and closes[i] < fast[i] and 32 <= rsis[i] <= 50:
            signals[i] = "SHORT"
    return signals, fast, slow, rsis, atrs


def run_dow_jones_backtest(rows, fee_points=0.0, slippage_points=0.5):
    signals, fast, slow, rsis, atrs = _build_signal(rows)
    trades = []
    i = 50
    while i < len(rows) - 1:
        side = signals[i]
        if side is None or atrs[i] is None or atrs[i] <= 0:
            i += 1
            continue
        entry_bar = i + 1
        entry = rows[entry_bar]["open"] + (slippage_points if side == "LONG" else -slippage_points)
        risk = max(atrs[i] * 1.5, 5.0)
        stop = entry - risk if side == "LONG" else entry + risk
        target = entry + 2.0 * risk if side == "LONG" else entry - 2.0 * risk
        exit_price, exit_reason, exit_idx = None, "time_exit", min(entry_bar + 12, len(rows) - 1)
        for j in range(entry_bar, min(entry_bar + 13, len(rows))):
            bar = rows[j]
            hit_stop = bar["low"] <= stop if side == "LONG" else bar["high"] >= stop
            hit_target = bar["high"] >= target if side == "LONG" else bar["low"] <= target
            # Conservative sequencing if both levels are touched within one candle.
            if hit_stop:
                exit_price, exit_reason, exit_idx = stop, "stop_loss", j
                break
            if hit_target:
                exit_price, exit_reason, exit_idx = target, "take_profit", j
                break
        if exit_price is None:
            bar = rows[exit_idx]
            exit_price = bar["close"] - (slippage_points if side == "LONG" else -slippage_points)
        gross = (exit_price - entry) if side == "LONG" else (entry - exit_price)
        net = gross - fee_points
        trades.append({
            "side": side, "entry_time": datetime.fromtimestamp(rows[entry_bar]["timestamp"] / 1000, timezone.utc).isoformat(),
            "exit_time": datetime.fromtimestamp(rows[exit_idx]["timestamp"] / 1000, timezone.utc).isoformat(),
            "entry": round(entry, 2), "exit": round(exit_price, 2),
            "stop": round(stop, 2), "target": round(target, 2),
            "gross_points": round(gross, 2), "net_points": round(net, 2),
            "exit_reason": exit_reason, "bars_held": exit_idx - entry_bar + 1,
        })
        i = exit_idx + 1

    wins = [trade for trade in trades if trade["net_points"] > 0]
    losses = [trade for trade in trades if trade["net_points"] <= 0]
    total = sum(trade["net_points"] for trade in trades)
    gross_profit = sum(trade["net_points"] for trade in wins)
    gross_loss = abs(sum(trade["net_points"] for trade in losses))
    equity, peak, max_dd = 0.0, 0.0, 0.0
    for trade in trades:
        equity += trade["net_points"]
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    return {
        "strategy": "EMA20/EMA50 trend + EMA20 reclaim + RSI filter; ATR(14) stop 1.5x; target 2R; max hold 12 bars",
        "bars_tested": len(rows), "trades": len(trades),
        "wins": len(wins), "losses": len(losses),
        "win_rate_pct": round(len(wins) / len(trades) * 100, 2) if trades else None,
        "net_points": round(total, 2), "profit_factor": round(gross_profit / gross_loss, 3) if gross_loss else (None if not wins else "infinite"),
        "max_drawdown_points": round(max_dd, 2),
        "fee_points_per_round_trip": fee_points, "slippage_points_per_side": slippage_points,
        "trades_detail": trades[-30:],
        "limitations": [
            "Backtest is in Dow index points, not account-currency P&L; broker contract size, spread, financing and execution rules are not known.",
            "Yahoo Finance is an unofficial data source; bars may be delayed, revised, incomplete or unavailable.",
            "Only closed 5-minute bars are used. Same-bar stop/target conflicts assume the stop was hit first.",
            "One month of intraday data is a small sample; results are exploratory and do not establish an edge."
        ]
    }


async def dow_jones_snapshot_and_backtest(range_period="1mo"):
    rows, source = await fetch_dow_jones_5m(range_period)
    report = run_dow_jones_backtest(rows, fee_points=0.0, slippage_points=0.5)
    signals, fast, slow, rsis, atrs = _build_signal(rows)
    last = len(rows) - 1
    current_signal = signals[last]
    latest = rows[last]
    report.update({
        "ok": True, "market": "Dow Jones Industrial Average",
        "symbol": source["symbol"], "timeframe": "5m", "source": "Yahoo Finance chart (unofficial)",
        "source_metadata": source,
        "last_closed_bar": {
            "time": datetime.fromtimestamp(latest["timestamp"] / 1000, timezone.utc).isoformat(),
            "open": latest["open"], "high": latest["high"], "low": latest["low"],
            "close": latest["close"], "volume": latest["volume"],
        },
        "current_setup": current_signal or "NO_ENTRY",
        "indicators": {
            "ema20": round(fast[last], 2) if fast[last] is not None else None,
            "ema50": round(slow[last], 2) if slow[last] is not None else None,
            "rsi14": round(rsis[last], 2) if rsis[last] is not None else None,
            "atr14": round(atrs[last], 2) if atrs[last] is not None else None,
        },
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "execution": "PAPER_ONLY_NO_BROKER_ORDERS",
    })
    return report
