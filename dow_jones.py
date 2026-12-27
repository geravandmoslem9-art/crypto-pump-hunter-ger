"""Exploratory Dow Jones 5-minute paper analysis. No broker orders are ever sent."""
import aiohttp
from datetime import datetime, timezone

YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/%5EDJI"
FEE_PER_SIDE = 0.0006
SLIPPAGE_PER_SIDE = 0.0005


def _ema(values, period):
    if len(values) < period:
        return None
    alpha = 2.0 / (period + 1.0)
    value = sum(values[:period]) / period
    for item in values[period:]:
        value = alpha * item + (1.0 - alpha) * value
    return value


async def _candles(period):
    timeout = aiohttp.ClientTimeout(total=18, connect=5, sock_read=10)
    params = {"range": period, "interval": "5m", "events": "div,splits"}
    headers = {"User-Agent": "Mozilla/5.0 (compatible; CryptoHunterResearch/1.0)"}
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        async with session.get(YAHOO_URL, params=params) as response:
            if response.status != 200:
                raise RuntimeError(f"Yahoo Finance HTTP {response.status}")
            payload = await response.json(content_type=None)
    chart = payload.get("chart", {})
    if chart.get("error"):
        raise RuntimeError(str(chart["error"]))
    results = chart.get("result") or []
    if not results:
        raise RuntimeError("Yahoo Finance returned no Dow Jones candles")
    result = results[0]
    timestamps = result.get("timestamp") or []
    quote = (result.get("indicators", {}).get("quote") or [{}])[0]
    rows = []
    for i, stamp in enumerate(timestamps):
        values = [quote.get(key, [None] * len(timestamps))[i] for key in ("open", "high", "low", "close", "volume")]
        if values[0] is None or values[3] is None:
            continue
        rows.append({
            "time": datetime.fromtimestamp(stamp, timezone.utc).isoformat(),
            "open": float(values[0]), "high": float(values[1] or values[0]),
            "low": float(values[2] or values[0]), "close": float(values[3]),
            "volume": int(values[4] or 0),
        })
    return rows


def _backtest(rows):
    closes = [row["close"] for row in rows]
    if len(closes) < 30:
        return {"trades": 0, "status": "insufficient_candles"}
    fast = []
    slow = []
    for i in range(len(closes)):
        fast.append(_ema(closes[:i + 1], 9))
        slow.append(_ema(closes[:i + 1], 21))
    position = None
    entry = None
    trades = []
    friction = 2.0 * (FEE_PER_SIDE + SLIPPAGE_PER_SIDE)
    for i in range(22, len(rows)):
        if fast[i - 1] is None or slow[i - 1] is None or fast[i] is None or slow[i] is None:
            continue
        previous = 1 if fast[i - 1] > slow[i - 1] else -1
        current = 1 if fast[i] > slow[i] else -1
        if position is None and previous != current:
            position = current
            entry = rows[i]["close"]
        elif position is not None and previous != current:
            exit_price = rows[i]["close"]
            gross = position * (exit_price / entry - 1.0)
            net = gross - friction
            trades.append({"side": "LONG" if position > 0 else "SHORT",
                           "entry": round(entry, 2), "exit": round(exit_price, 2),
                           "net_return_pct": round(net * 100.0, 4),
                           "result": "win" if net > 0 else "loss"})
            position = None
            entry = None
    wins = sum(1 for trade in trades if trade["net_return_pct"] > 0)
    compounded = 1.0
    peak = 1.0
    max_drawdown = 0.0
    for trade in trades:
        compounded *= 1.0 + trade["net_return_pct"] / 100.0
        peak = max(peak, compounded)
        max_drawdown = max(max_drawdown, (peak - compounded) / peak)
    return {
        "status": "completed" if trades else "no_completed_trades",
        "trades": len(trades), "wins": wins, "losses": len(trades) - wins,
        "win_rate_pct": round(100.0 * wins / len(trades), 2) if trades else None,
        "net_return_pct": round((compounded - 1.0) * 100.0, 3),
        "max_drawdown_pct": round(max_drawdown * 100.0, 3),
        "cost_model": {"fee_per_side_pct": FEE_PER_SIDE * 100,
                       "slippage_per_side_pct": SLIPPAGE_PER_SIDE * 100},
        "exit_rule": "EMA 9/21 opposite cross at candle close",
        "strategy": "EMA 9/21 crossover; exploratory baseline, not a validated trading strategy",
        "recent_trades": trades[-10:],
    }


async def dow_jones_snapshot_and_backtest(period="1mo"):
    if period not in ("5d", "1mo"):
        raise ValueError("period must be 5d or 1mo")
    rows = await _candles(period)
    if not rows:
        return {"ok": False, "status": "data_unavailable", "symbol": "^DJI",
                "timeframe": "5m", "execution": "PAPER_ONLY_NO_BROKER_ORDERS"}
    closes = [row["close"] for row in rows]
    fast = _ema(closes, 9)
    slow = _ema(closes, 21)
    last = rows[-1]
    return {
        "ok": True, "status": "completed", "market": "Dow Jones Industrial Average",
        "symbol": "^DJI", "timeframe": "5m", "range": period,
        "source": "Yahoo Finance chart (unofficial)", "candles": len(rows),
        "snapshot": {"time": last["time"], "close": last["close"],
                     "ema_9": round(fast, 2) if fast is not None else None,
                     "ema_21": round(slow, 2) if slow is not None else None,
                     "trend": "bullish" if fast is not None and slow is not None and fast > slow
                              else "bearish" if fast is not None and slow is not None else "unavailable"},
        "backtest": _backtest(rows),
        "execution": "PAPER_ONLY_NO_BROKER_ORDERS",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "limitations": ["Yahoo Finance is an unofficial data source",
                        "EMA crossover is an exploratory baseline, not a validated edge",
                        "5-minute historical data may be incomplete"],
    }
