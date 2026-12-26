"""Independent signal engines for futures, spot and meme-coin surge research.

These models emit analysis only. They never submit orders and never promise returns.
OHLCV rows use [timestamp, open, high, low, close, volume].
"""
from __future__ import annotations
from math import isfinite
from typing import Any


def closed_candles(rows: list[list[float]], interval_ms: int, now_ms: int | None = None) -> list[list[float]]:
    """Drop the currently-forming candle so volume and indicators compare closed bars only."""
    now = now_ms if now_ms is not None else __import__("time").time_ns() // 1_000_000
    return [row[:] for row in rows if len(row) >= 6 and int(row[0]) + interval_ms <= now]


def _clean(rows: list[list[float]], minimum: int = 60) -> list[list[float]]:
    data = []
    for row in sorted(rows, key=lambda x: int(x[0])):
        if len(row) < 6:
            continue
        item = [float(v) for v in row[:6]]
        if all(isfinite(v) for v in item) and item[0] > 0 and item[1] > 0 and item[5] >= 0:
            data.append(item)
    dedup = {int(r[0]): r for r in data}
    data = [dedup[k] for k in sorted(dedup)]
    if len(data) < minimum:
        raise ValueError(f"at least {minimum} valid candles are required")
    return data


def _ema(values: list[float], period: int) -> float:
    alpha = 2.0 / (period + 1.0)
    out = values[0]
    for v in values[1:]:
        out = alpha * v + (1 - alpha) * out
    return out


def _rsi(values: list[float], period: int = 14) -> float:
    changes = [values[i] - values[i-1] for i in range(max(1, len(values)-period), len(values))]
    gains = sum(max(x, 0) for x in changes) / max(1, len(changes))
    losses = sum(max(-x, 0) for x in changes) / max(1, len(changes))
    if losses == 0:
        return 100.0 if gains else 50.0
    return 100 - 100 / (1 + gains / losses)


def _atr(rows: list[list[float]], period: int = 14) -> float:
    tr = [max(r[2]-r[3], abs(r[2]-rows[i-1][4]), abs(r[3]-rows[i-1][4]))
          for i, r in enumerate(rows) if i > 0]
    return sum(tr[-period:]) / period if len(tr) >= period else 0.0


def _volume_ratio(rows: list[list[float]], lookback: int = 20) -> float:
    base = sum(r[5] for r in rows[-lookback-1:-1]) / max(1, len(rows[-lookback-1:-1]))
    return rows[-1][5] / base if base > 0 else 0.0


def _levels(price: float, atr: float, side: str, rr: float = 2.0) -> dict[str, float]:
    distance = max(atr * 1.8, price * 0.006)
    if side == "LONG":
        return {"entry_reference": price, "stop_loss": price-distance, "take_profit_1": price+distance, "take_profit_2": price+distance*rr}
    return {"entry_reference": price, "stop_loss": price+distance, "take_profit_1": price-distance, "take_profit_2": price-distance*rr}


def analyze_futures(candles_1m: list[list[float]], candles_5m: list[list[float]],
                    candles_15m: list[list[float]], symbol: str) -> dict[str, Any]:
    one, five, fifteen = _clean(candles_1m), _clean(candles_5m), _clean(candles_15m)
    c15, c5 = [r[4] for r in fifteen], [r[4] for r in five]
    price = one[-1][4]
    up = _ema(c15[-60:], 20) > _ema(c15[-60:], 50) and c15[-1] > _ema(c15[-60:], 20)
    down = _ema(c15[-60:], 20) < _ema(c15[-60:], 50) and c15[-1] < _ema(c15[-60:], 20)
    rsi = _rsi(c5[-40:])
    vr = _volume_ratio(five)
    vwap_vol = sum(r[5] for r in five[-20:])
    vwap = sum(((r[2]+r[3]+r[4])/3)*r[5] for r in five[-20:]) / vwap_vol if vwap_vol else c5[-1]
    recent = one[-13:-1]
    body = abs(one[-1][4]-one[-1][1])
    lower = min(one[-1][1], one[-1][4])-one[-1][3]
    upper = one[-1][2]-max(one[-1][1], one[-1][4])
    bull_sweep = one[-1][3] < min(r[3] for r in recent) and price > min(r[3] for r in recent) and lower >= body*0.6
    bear_sweep = one[-1][2] > max(r[2] for r in recent) and price < max(r[2] for r in recent) and upper >= body*0.6
    long_score = (2 if up else 0)+(1 if 20 <= rsi <= 68 else 0)+(1 if vr >= 1.25 else 0)+(1 if price > vwap else 0)+(2 if bull_sweep else 0)+(1 if price > max(r[2] for r in one[-4:-1]) else 0)
    short_score = (2 if down else 0)+(1 if 32 <= rsi <= 80 else 0)+(1 if vr >= 1.25 else 0)+(1 if price < vwap else 0)+(2 if bear_sweep else 0)+(1 if price < min(r[3] for r in one[-4:-1]) else 0)
    side = "LONG" if long_score >= 6 and long_score >= short_score+2 else "SHORT" if short_score >= 6 and short_score >= long_score+2 else "WAIT"
    atr = _atr(one[-30:])
    return {"model":"futures_hunter_v1","symbol":symbol,"market":"linear","signal":side,
            "score":max(long_score,short_score),"max_score":8,"confidence_label":"candidate" if side != "WAIT" else "no_trade",
            "factors":{"trend_15m":"bullish" if up else "bearish" if down else "mixed","rsi_5m":round(rsi,2),
                       "relative_volume_5m":round(vr,2),"vwap_5m":round(vwap,8),
                       "liquidity_sweep":"bullish" if bull_sweep else "bearish" if bear_sweep else "none"},
            "levels":_levels(price,atr,side) if side in {"LONG","SHORT"} and atr>0 else None,
            "risk_note":"Leverage, funding, spread, liquidation distance and slippage must be checked separately.",
            "execution":"analysis_only_no_orders_sent"}


def aggregate_four_hour(candles_1h: list[list[float]], now_ms: int | None = None) -> list[list[float]]:
    """Build only fully closed 4h bars from closed hourly candles; reject gaps/incomplete buckets."""
    hourly = _clean(candles_1h, minimum=60)
    if now_ms is not None:
        hourly = [row for row in hourly if int(row[0]) + 3_600_000 <= now_ms]
    if len(hourly) < 60:
        raise ValueError("not enough closed hourly candles to build 4h trend history")
    buckets: dict[int, list[list[float]]] = {}
    for row in hourly:
        bucket = int(row[0] // 14_400_000) * 14_400_000
        buckets.setdefault(bucket, []).append(row)
    result = []
    for bucket, rows in sorted(buckets.items()):
        if now_ms is not None and bucket + 14_400_000 > now_ms:
            continue
        rows = sorted(rows, key=lambda x: x[0])
        if len(rows) != 4:
            continue
        if any(int(rows[i][0]) - int(rows[i-1][0]) != 3_600_000 for i in range(1, 4)):
            continue
        if int(rows[0][0]) != bucket:
            continue
        result.append([bucket, rows[0][1], max(x[2] for x in rows),
                       min(x[3] for x in rows), rows[-1][4], sum(x[5] for x in rows)])
    if len(result) < 60:
        raise ValueError("at least 60 fully closed 4h candles are required after hourly aggregation")
    return result


def analyze_spot(candles_1h: list[list[float]], candles_4h: list[list[float]], symbol: str) -> dict[str, Any]:
    one, four = _clean(candles_1h), _clean(candles_4h)
    c1, c4 = [r[4] for r in one], [r[4] for r in four]
    price = c1[-1]
    trend = _ema(c4[-60:],20) > _ema(c4[-60:],50) and c4[-1] > _ema(c4[-60:],20)
    prev_high = max(r[2] for r in one[-21:-1])
    vr = _volume_ratio(one)
    rsi = _rsi(c1[-40:])
    breakout = price > prev_high
    pullback_reclaim = one[-1][3] <= _ema(c1[-60:],20) and price > _ema(c1[-60:],20)
    score = (3 if trend else 0)+(2 if breakout else 0)+(1 if vr >= 1.3 else 0)+(1 if 50 <= rsi <= 70 else 0)+(1 if pullback_reclaim else 0)
    signal = "BUY_CANDIDATE" if score >= 6 else "WAIT"
    atr = _atr(one[-30:])
    return {"model":"spot_trend_hunter_v1","symbol":symbol,"market":"spot","signal":signal,
            "score":score,"max_score":8,"factors":{"trend_4h":"bullish" if trend else "not_bullish",
            "breakout_1h":breakout,"relative_volume_1h":round(vr,2),"rsi_1h":round(rsi,2),
            "ema20_reclaim_1h":pullback_reclaim},
            "levels":_levels(price,atr,"LONG") if signal=="BUY_CANDIDATE" and atr>0 else None,
            "risk_note":"Spot-only long bias; no leverage. A buy candidate is not an instruction to buy.",
            "execution":"analysis_only_no_orders_sent"}


def analyze_meme_surge(candles_5m: list[list[float]], candles_15m: list[list[float]],
                       symbol: str, turnover_usdt: float | None = None) -> dict[str, Any]:
    five, fifteen = _clean(candles_5m), _clean(candles_15m)
    price = five[-1][4]
    ret5 = (price / five[-2][4] - 1) * 100 if five[-2][4] else 0
    ret15 = (price / five[-4][4] - 1) * 100 if five[-4][4] else 0
    vr = _volume_ratio(five, 20)
    prior_vol = sum(r[5] for r in five[-11:-6]) / 5
    recent_vol = sum(r[5] for r in five[-5:]) / 5
    accel = recent_vol / prior_vol if prior_vol > 0 else 0
    ranges = [(r[2]-r[3])/r[4]*100 for r in five[-20:] if r[4] > 0]
    range_ratio = ranges[-1] / (sum(ranges[:-1])/max(1,len(ranges[:-1]))) if ranges else 0
    candle = five[-1]
    candle_range = max(1e-12,candle[2]-candle[3])
    close_location = (candle[4]-candle[3])/candle_range
    wick_ratio = (candle[2]-max(candle[1],candle[4]))/candle_range
    trend15 = fifteen[-1][4] > _ema([r[4] for r in fifteen[-60:]],20)
    score = (2 if vr >= 2 else 1 if vr >= 1.4 else 0)+(2 if accel >= 1.8 else 1 if accel >= 1.3 else 0)+(1 if ret5 >= 1.0 else 0)+(1 if ret15 >= 2.0 else 0)+(1 if range_ratio >= 1.4 else 0)+(1 if close_location >= 0.7 else 0)+(1 if trend15 else 0)
    flags=[]
    if wick_ratio > 0.55: flags.append("large_upper_wick")
    if ret5 > 12: flags.append("extreme_short_term_extension")
    if turnover_usdt is not None and turnover_usdt < 50000: flags.append("thin_turnover")
    qualified = score >= 6 and not any(x in flags for x in ("large_upper_wick","extreme_short_term_extension","thin_turnover"))
    return {"model":"meme_surge_hunter_v1","symbol":symbol,"market":"spot",
            "signal":"SURGE_WATCH" if qualified else "WATCHLIST_ONLY" if score >= 4 else "NO_SETUP",
            "score":score,"max_score":9,"factors":{"return_5m_pct":round(ret5,2),"return_15m_pct":round(ret15,2),
            "relative_volume_5m":round(vr,2),"volume_acceleration":round(accel,2),
            "range_expansion":round(range_ratio,2),"close_location":round(close_location,2),
            "trend_15m":trend15,"turnover_usdt":turnover_usdt},
            "risk_flags":flags,"contract_security":"not_verified_by_this_model; check ownership, taxes, mint/freeze permissions, holder concentration and LP lock",
            "execution":"analysis_only_no_orders_sent",
            "warning":"A volume/price surge score is not proof of whale accumulation or future price growth."}
