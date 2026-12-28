import asyncio
import aiohttp
import json
import os
import re
import sqlite3
import uuid
import time
from math import isfinite
import html

from html.parser import HTMLParser
from urllib.parse import urlparse
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
from typing import Any

import ccxt.async_support as ccxt
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from paper_trading import simulate_trade, summarize_trades
from backtest_strategy import run_strategy_backtest, run_walk_forward_backtest, _adx
from scalp_strategy import run_scalp_walk_forward, run_strategy_lab_walk_forward
from market_models import analyze_futures, analyze_spot, analyze_meme_surge, aggregate_four_hour, closed_candles

from market_model_backtest import backtest_futures, backtest_spot, backtest_meme
from source_integrations import source_status, asset_intelligence

APP_NAME = "AI Crypto Hunter - Multi-Market"
BUILD_MARKER = "market-regime-leader-impulse-v1-2026-12-27"
SCAN_LIMIT = int(os.getenv("SCAN_LIMIT", "50"))
MIN_TURNOVER_USDT = float(os.getenv("MIN_TURNOVER_USDT", "100000"))
RISK_USDT_DEFAULT = float(os.getenv("RISK_USDT_DEFAULT", "10.0"))
PAPER_DB_PATH = os.getenv("PAPER_DB_PATH", "/data/paper_trading.db")
PAPER_INITIAL_EQUITY = 500.0
PAPER_FEE_RATE = 0.0006
PAPER_SLIPPAGE_RATE = 0.0005
PAPER_MAX_OPEN_POSITIONS = 2

app = FastAPI(title=APP_NAME, version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

exchange = None
exchange_lock = asyncio.Lock()

# Short-lived in-process caches; reset on service restart. No stale fallback is used.
CANDLE_CACHE = {}
CANDLE_CACHE_TTL_SECONDS = 12
TICKER_CACHE = {}
TICKER_CACHE_TTL_SECONDS = 5
CACHE_MAX_ENTRIES = 1200

def _cache_get(cache, key, ttl):
    entry = cache.get(key)
    if not entry:
        return None
    created, value = entry
    if time.monotonic() - created > ttl:
        cache.pop(key, None)
        return None
    return [row[:] if isinstance(row, list) else dict(row) if isinstance(row, dict) else row for row in value]

def _cache_set(cache, key, value):
    if len(cache) >= CACHE_MAX_ENTRIES:
        oldest = sorted(cache.items(), key=lambda item: item[1][0])[:max(1, len(cache) - CACHE_MAX_ENTRIES + 100)]
        for old_key, _ in oldest:
            cache.pop(old_key, None)
    cache[key] = (time.monotonic(), value)

# Short-lived in-process history; resets on service restart.
DERIVATIVES_HISTORY = {}
DERIVATIVES_HISTORY_MAX_SAMPLES = 48


async def get_exchange():
    global exchange
    async with exchange_lock:
        if exchange is None:
            exchange = ccxt.lbank({
                "enableRateLimit": True,
                "timeout": 20000,
                "options": {"defaultType": "swap"},
            })
            await exchange.load_markets()
        return exchange


# Conservative symbol heuristics: these are review flags, not proof of asset backing.
POSSIBLE_NON_CRYPTO_BASES = {"GOLD", "SOXL", "SNDK", "TSLA", "AAPL", "NVDA", "MSFT", "AMZN", "META", "GOOGL", "SPX", "NDX", "USO", "SLV"}


def classify_market_asset(display_symbol):
    base = str(display_symbol or "").split("/")[0].upper()
    if base in POSSIBLE_NON_CRYPTO_BASES:
        return {
            "asset_class": "possible_tokenized_equity_or_commodity",
            "asset_class_confidence": "heuristic_review_required",
            "standard_crypto_candidate": False,
        }
    return {
        "asset_class": "crypto_or_unverified_token",
        "asset_class_confidence": "not_independently_verified",
        "standard_crypto_candidate": True,
    }


def num(value, default=0.0):
    try:
        x = float(value)
        return x if x == x and abs(x) != float("inf") else default
    except (TypeError, ValueError):
        return default


def ema(values, period):
    if len(values) < period:
        return None
    alpha = 2.0 / (period + 1.0)
    out = values[0]
    for v in values[1:]:
        out = alpha * v + (1 - alpha) * out
    return out


def rsi(values, period=14):
    if len(values) < period + 1:
        return None
    gains, losses = [], []
    for i in range(1, len(values)):
        d = values[i] - values[i - 1]
        gains.append(max(d, 0))
        losses.append(max(-d, 0))
    avg_gain = sum(gains[-period:]) / period
    avg_loss = sum(losses[-period:]) / period
    if avg_loss == 0:
        return 50.0 if avg_gain == 0 else 100.0
    rs = avg_gain / avg_loss
    return 100 - 100 / (1 + rs)


def atr(candles, period=14):
    if len(candles) < period + 1:
        return None
    trs = []
    for i in range(1, len(candles)):
        high, low, prev_close = candles[i][2], candles[i][3], candles[i-1][4]
        trs.append(max(high-low, abs(high-prev_close), abs(low-prev_close)))
    return sum(trs[-period:]) / period



async def fetch_lbank_ohlcv(session, symbol, category, timeframe, limit=100, request_timeout_seconds=25, max_attempts=3):
    """Fetch recent LBank V3 candles in ascending pages using the documented startTime cursor."""
    symbol = symbol.lower() if category == "spot" else symbol.upper()
    requested = max(1, min(int(limit), 9000))
    interval_ms = {"1m": 60_000, "5m": 300_000, "15m": 900_000,
                   "1h": 3_600_000, "4h": 14_400_000}.get(timeframe)
    if interval_ms is None:
        raise ValueError(f"Unsupported candle timeframe: {timeframe}")
    cache_key = (category, symbol, timeframe, requested)
    cached = _cache_get(CANDLE_CACHE, cache_key, CANDLE_CACHE_TTL_SECONDS)
    if cached is not None:
        return cached

    url = "https://openapi.lbank.com/api/v3/market/kline"
    collected = {}
    # LBank's live V3 endpoint returned empty lists for a current endTime cursor.
    # startTime is documented as an inclusive ascending cursor and was verified live.
    now_ms = int(time.time() * 1000)
    start_time = max(0, now_ms - requested * interval_ms)
    max_pages = (requested + 999) // 1000 + 3
    pages_fetched = 0
    while len(collected) < requested and pages_fetched < max_pages:
        page_limit = min(1000, requested - len(collected))
        # LBank's startTime-only response can overlap the previous page.
        # Supplying both bounds creates a deterministic, non-overlapping window.
        end_time = min(now_ms, start_time + page_limit * interval_ms)
        payload = {
            "category": category, "symbol": symbol, "interval": timeframe,
            "limit": page_limit, "type": "market", "startTime": start_time, "endTime": end_time,
        }
        headers = {"Content-Type": "application/json", "ex-timestamp": str(time.time_ns())}
        raw = ""
        last_fetch_error = None
        for attempt in range(max(1, int(max_attempts))):
            try:
                async with session.post(
                    url, json=payload, headers=headers,
                    timeout=aiohttp.ClientTimeout(total=float(request_timeout_seconds), connect=min(5, float(request_timeout_seconds)), sock_read=min(8, float(request_timeout_seconds))),
                ) as response:
                    raw = await response.text()
                    if response.status in (429, 500, 502, 503, 504) and attempt < max(1, int(max_attempts)) - 1:
                        await asyncio.sleep(0.4 * (attempt + 1))
                        continue
                    if response.status != 200:
                        raise RuntimeError(f"LBank HTTP {response.status} for {symbol}: {raw[:300]}")
                last_fetch_error = None
                break
            except (aiohttp.ClientPayloadError, aiohttp.ServerDisconnectedError,
                    aiohttp.ClientOSError, asyncio.TimeoutError) as err:
                last_fetch_error = err
                if attempt >= max(1, int(max_attempts)) - 1:
                    raise RuntimeError(
                        f"LBank candle page failed after {max_attempts} attempts for {symbol} {timeframe}: "
                        f"{type(err).__name__}: {str(err)[:180]}"
                    ) from err
                await asyncio.sleep(0.35 * (attempt + 1))
        if last_fetch_error is not None:
            raise RuntimeError(f"LBank candle page unavailable for {symbol} {timeframe}")
        try:
            body = json.loads(raw)
        except json.JSONDecodeError as err:
            raise RuntimeError(f"LBank returned non-JSON for {symbol}: {raw[:200]}") from err
        if not isinstance(body, dict) or str(body.get("code")) != "200":
            raise RuntimeError(f"LBank API error for {symbol}: {raw[:300]}")

        data = body.get("data") or {}
        rows = data.get("list", []) if isinstance(data, dict) else data
        page = []
        for row in rows:
            try:
                if isinstance(row, dict):
                    timestamp = int(float(row.get("timestamp", row.get("ts", row.get("time", 0)))))
                    values = [
                        float(row.get("open", row.get("o"))),
                        float(row.get("high", row.get("h"))),
                        float(row.get("low", row.get("l"))),
                        float(row.get("close", row.get("c"))),
                        float(row.get("qty", row.get("volume", row.get("v", 0))) or 0),
                    ]
                    turnover = float(row.get("amount", values[4] * values[3]) or 0)
                else:
                    timestamp = int(float(row[0]))
                    values = [float(v) for v in row[1:6]]
                    turnover = values[4] * values[3] if len(row) < 7 else float(row[6])
                if timestamp < 1_000_000_000_000:
                    timestamp *= 1000
                if timestamp > 0 and len(values) == 5 and all(isfinite(v) for v in values):
                    page.append([timestamp, *values, turnover])
            except (KeyError, TypeError, ValueError, IndexError):
                continue

        if not page:
            break
        page.sort(key=lambda candle: candle[0])
        previous_count = len(collected)
        for candle in page:
            collected[candle[0]] = candle

        newest = max(c[0] for c in page)
        next_start = newest + interval_ms
        if next_start <= start_time:
            raise RuntimeError(f"LBank bounded candle pagination did not move forward for {symbol} {timeframe}")
        start_time = next_start
        pages_fetched += 1
        if len(collected) == previous_count:
            raise RuntimeError(f"LBank candle pagination repeated a page for {symbol} {timeframe}")
        if start_time >= now_ms or len(collected) >= requested:
            break
        await asyncio.sleep(0.12)

    candles = sorted(collected.values(), key=lambda x: x[0])[-requested:]
    if not candles:
        raise RuntimeError(f"LBank returned zero valid candles for {symbol} {timeframe}")
    _cache_set(CANDLE_CACHE, cache_key, candles)
    return [row[:] for row in candles]

def analyze(symbol, c15, c1h, c4h, ticker, risk_usdt, diagnostics=None):
    def reject(reason):
        if diagnostics is not None:
            diagnostics.append(reason)
        return None

    # Each candle: [timestamp, open, high, low, close, volume]
    # The newest candle may still be forming; analyze only fully closed candles.
    if min(len(c15), len(c1h), len(c4h)) < 61:
        return reject("insufficient_candles")
    c15, c1h, c4h = c15[:-1], c1h[:-1], c4h[:-1]

    close15 = [x[4] for x in c15]
    close1h = [x[4] for x in c1h]
    close4h = [x[4] for x in c4h]
    last = close15[-1]
    if last <= 0:
        return reject("invalid_price")

    e20_1h, e50_1h = ema(close1h[-80:], 20), ema(close1h[-100:], 50)
    e20_4h, e50_4h = ema(close4h[-80:], 20), ema(close4h[-100:], 50)
    e20_1h_previous = ema(close1h[-61:-1], 20)
    e20_4h_previous = ema(close4h[-61:-1], 20)
    r = rsi(close15)
    a = atr(c15)
    adx_1h = _adx(c1h[-60:])
    if None in (e20_1h, e50_1h, e20_4h, e50_4h, e20_1h_previous,
                e20_4h_previous, r, a) or a <= 0:
        return reject("indicator_unavailable")
    if adx_1h < 18:
        return reject("trend_strength_below_18")

    volumes = [num(x[5]) for x in c15]
    avg_vol = sum(volumes[-21:-1]) / 20
    vol_ratio = volumes[-1] / avg_vol if avg_vol > 0 else 0
    if vol_ratio < 1.3:
        return reject("volume_not_confirmed")

    # Use completed candles only for swing references and breakout confirmation.
    lookback = c15[-21:-1]
    prior_high = max(x[2] for x in lookback)
    prior_low = min(x[3] for x in lookback)
    candle = c15[-1]
    close = candle[4]
    bullish_sweep = candle[3] < prior_low and close > prior_low
    bearish_sweep = candle[2] > prior_high and close < prior_high
    bullish_break = close > prior_high
    bearish_break = close < prior_low

    trend_long = (e20_1h > e50_1h and e20_4h > e50_4h
                  and e20_1h > e20_1h_previous and e20_4h > e20_4h_previous
                  and last > e20_1h)
    trend_short = (e20_1h < e50_1h and e20_4h < e50_4h
                   and e20_1h < e20_1h_previous and e20_4h < e20_4h_previous
                   and last < e20_1h)

    long_points = 0
    short_points = 0
    long_reasons, short_reasons = [], []
    if trend_long:
        long_points += 25; long_reasons.append("روند ۱ و ۴ ساعته صعودی")
    if trend_short:
        short_points += 25; short_reasons.append("روند ۱ و ۴ ساعته نزولی")
    if adx_1h >= 18:
        if trend_long:
            long_points += 10; long_reasons.append(f"قدرت روند مناسب (ADX {adx_1h:.1f})")
        elif trend_short:
            short_points += 10; short_reasons.append(f"قدرت روند مناسب (ADX {adx_1h:.1f})")
    if bullish_sweep:
        long_points += 25; long_reasons.append("جمع‌آوری نقدینگی زیر کف قبلی")
    if bearish_sweep:
        short_points += 25; short_reasons.append("جمع‌آوری نقدینگی بالای سقف قبلی")
    if bullish_break:
        long_points += 15; long_reasons.append("شکست سقف محدوده اخیر")
    if bearish_break:
        short_points += 15; short_reasons.append("شکست کف محدوده اخیر")
    if vol_ratio >= 1.5:
        if close >= candle[1]:
            long_points += 15; long_reasons.append("افزایش حجم در کندل صعودی")
        else:
            short_points += 15; short_reasons.append("افزایش حجم در کندل نزولی")
    if r >= 52:
        long_points += 10; long_reasons.append(f"RSI مناسب خرید ({r:.1f})")
    if r <= 48:
        short_points += 10; short_reasons.append(f"RSI مناسب فروش ({r:.1f})")
    if close > e20_1h:
        long_points += 10
    if close < e20_1h:
        short_points += 10

    direction = "LONG" if long_points >= short_points else "SHORT"
    score = max(long_points, short_points)
    reasons = long_reasons if direction == "LONG" else short_reasons

    # Avoid chasing extended moves after an overbought/oversold 15m reading.
    if direction == "LONG" and r > 66:
        return reject("rsi_overbought")
    if direction == "SHORT" and r < 34:
        return reject("rsi_oversold")

    # Conservative filter: require a strong score and aligned multi-timeframe trend.
    if score < 70 or not reasons:
        return reject("score_below_70")
    if direction == "LONG" and not (trend_long or bullish_sweep):
        return reject("missing_long_confirmation")
    if direction == "SHORT" and not (trend_short or bearish_sweep):
        return reject("missing_short_confirmation")

    stop_distance = max(a * 1.5, last * 0.003)
    stop_pct = stop_distance / last
    if stop_pct > 0.015:
        return reject("stop_distance_over_1_2_percent")
    entry = last
    stop = entry - stop_distance if direction == "LONG" else entry + stop_distance
    target1 = entry + stop_distance if direction == "LONG" else entry - stop_distance
    target2 = entry + 2 * stop_distance if direction == "LONG" else entry - 2 * stop_distance
    position_notional = risk_usdt / stop_pct if stop_pct > 0 else 0
    ticker_turnover = num(ticker.get("quoteVolume") or ticker.get("quoteVolume24h") or ticker.get("turnover24"))
    return {
        "symbol": symbol,
        "direction": direction,
        "score": min(score, 100),
        "entry": round(entry, 10),
        "stop_loss": round(stop, 10),
        "take_profit_1": round(target1, 10),
        "take_profit_2": round(target2, 10),
        "risk_usdt": round(risk_usdt, 2),
        "stop_percent": round(stop_pct * 100, 3),
        "suggested_notional_usdt": round(position_notional, 2),
        "rsi_15m": round(r, 1),
        "adx_1h": round(adx_1h, 1),
        "volume_ratio": round(vol_ratio, 2),
        "turnover_24h_usdt": round(ticker_turnover, 2),
        "reasons": reasons,
        "timeframe_analysis": {
            "15m": "مومنتوم صعودی" if close15[-1] > close15[-2] else ("مومنتوم نزولی" if close15[-1] < close15[-2] else "خنثی"),
            "1h": "روند صعودی" if e20_1h > e50_1h else "روند نزولی",
            "4h": "روند صعودی" if e20_4h > e50_4h else "روند نزولی",
            "alignment": "هم‌جهت" if (trend_long or trend_short) else "ناهم‌جهت یا بدون تأیید روند",
        },
        "risk_reward": {"target_1": "1:1", "target_2": "1:2"},
        "invalidation_condition": (
            "ابطال تحلیل با بسته‌شدن کندل ۱۵ دقیقه‌ای زیر حد ضرر" if direction == "LONG"
            else "ابطال تحلیل با بسته‌شدن کندل ۱۵ دقیقه‌ای بالای حد ضرر"
        ),
        "candle_time": int(candle[0]),
        "status": "تحلیلی؛ نیازمند تأیید و ورود دستی",
    }


@app.get("/")
async def root():
    return {
        "service": APP_NAME,
        "status": "online",
        "build_marker": BUILD_MARKER,
        "message": "AI Crypto Hunter backend is running.",
        "endpoints": {
            "health": "/api/health",
            "config": "/api/config",
            "signals": "/api/signals",
            "flow_scan": "/api/flow/scan",
            "opportunities": "/api/opportunities",
            "market_models": "/api/models/analyze",
            "api_docs": "/docs",
        },
    }


class BacktestReplayRequest(BaseModel):
    symbol: str
    category: str = "linear"
    timeframe: str = "15m"
    direction: str
    entry: float
    stop_loss: float
    take_profit_1: float
    take_profit_2: float
    signal_time_ms: int
    risk_usdt: float = RISK_USDT_DEFAULT
    limit: int = 200
    fee_rate: float = 0.0006
    slippage_rate: float = 0.0005


@app.post("/api/backtest/replay")
async def backtest_replay(request: BacktestReplayRequest):
    """Replay a user-supplied signal against real historical LBank candles; never places orders."""
    category = request.category.lower().strip()
    timeframe = request.timeframe.strip()
    if category not in {"spot", "linear"}:
        raise HTTPException(400, "category must be spot or linear")
    if timeframe not in {"5m", "15m", "1h", "4h"}:
        raise HTTPException(400, "timeframe must be 5m, 15m, 1h or 4h")
    if request.limit < 50 or request.limit > 500:
        raise HTTPException(400, "limit must be between 50 and 500")
    raw_symbol = request.symbol.strip()
    if not raw_symbol or len(raw_symbol) > 40 or not re.fullmatch(r"[A-Za-z0-9_:/-]+", raw_symbol):
        raise HTTPException(400, "invalid symbol")
    if category == "linear":
        exchange_symbol = re.sub(r"[^A-Za-z0-9]", "", raw_symbol).upper()
    else:
        if "_" in raw_symbol:
            exchange_symbol = raw_symbol.lower()
        elif "/" in raw_symbol:
            exchange_symbol = raw_symbol.replace("/", "_").lower()
        else:
            raise HTTPException(400, "spot symbol must use BASE_QUOTE format, e.g. btc_usdt")
    timeout = aiohttp.ClientTimeout(total=25)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            candles = await fetch_lbank_ohlcv(
                session, exchange_symbol, category, timeframe, limit=request.limit
            )
        plan = {
            "symbol": raw_symbol,
            "direction": request.direction,
            "entry": request.entry,
            "stop_loss": request.stop_loss,
            "take_profit_1": request.take_profit_1,
            "take_profit_2": request.take_profit_2,
            "risk_usdt": request.risk_usdt,
            "signal_time_ms": request.signal_time_ms,
        }
        trade = simulate_trade(
            plan, candles, fee_rate=request.fee_rate,
            slippage_rate=request.slippage_rate,
        )
        stats = summarize_trades([trade], initial_equity=500.0)
        return {
            "exchange": "LBank",
            "market_type": category,
            "timeframe": timeframe,
            "candles_received": len(candles),
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "trade": trade,
            "stats": stats,
            "execution": "paper_only_no_orders_sent",
        }
    except ValueError as err:
        raise HTTPException(400, str(err))
    except Exception as err:
        raise HTTPException(502, f"LBank historical replay unavailable: {type(err).__name__}: {str(err)[:180]}")



class StrategyBacktestRequest(BaseModel):
    symbol: str
    category: str = "linear"
    timeframe: str = "4h"
    risk_usdt: float = RISK_USDT_DEFAULT
    limit: int = 1000
    fee_rate: float = 0.0006
    slippage_rate: float = 0.0005


@app.post("/api/backtest/strategy")
async def backtest_strategy(request: StrategyBacktestRequest):
    """Run the built-in historical strategy over up to 1000 LBank candles; paper only."""
    category = request.category.lower().strip()
    timeframe = request.timeframe.strip()
    if category not in {"spot", "linear"}:
        raise HTTPException(400, "category must be spot or linear")
    if timeframe not in {"1h", "4h"}:
        raise HTTPException(400, "strategy backtest timeframe must be 1h or 4h")
    if request.limit < 100 or request.limit > 5000:
        raise HTTPException(400, "limit must be between 100 and 5000")
    raw_symbol = request.symbol.strip()
    if not raw_symbol or len(raw_symbol) > 40 or not re.fullmatch(r"[A-Za-z0-9_:/-]+", raw_symbol):
        raise HTTPException(400, "invalid symbol")
    if category == "linear":
        exchange_symbol = re.sub(r"[^A-Za-z0-9]", "", raw_symbol).upper()
    else:
        if "_" in raw_symbol:
            exchange_symbol = raw_symbol.lower()
        elif "/" in raw_symbol:
            exchange_symbol = raw_symbol.replace("/", "_").lower()
        else:
            raise HTTPException(400, "spot symbol must use BASE_QUOTE format, e.g. btc_usdt")
    timeout = aiohttp.ClientTimeout(total=30)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            candles = await fetch_lbank_ohlcv(
                session, exchange_symbol, category, timeframe, limit=request.limit
            )
        report = run_strategy_backtest(
            candles, symbol=raw_symbol, timeframe=timeframe,
            risk_usdt=request.risk_usdt, fee_rate=request.fee_rate,
            slippage_rate=request.slippage_rate,
        )
        report.update({
            "exchange": "LBank", "market_type": category,
            "generated_at": datetime.now(timezone.utc).isoformat(),
        })
        return report
    except ValueError as err:
        raise HTTPException(400, str(err))
    except Exception as err:
        raise HTTPException(502, f"LBank strategy history unavailable: {type(err).__name__}: {str(err)[:180]}")





def _regime_ema(values, period):
    alpha = 2.0 / (period + 1.0)
    value = values[0]
    for item in values[1:]:
        value = alpha * item + (1.0 - alpha) * value
    return value


def _regime_impulse(one_minute, five_minute, symbol):
    """Closed-candle impulse detector. Returns a scored direction, not an order."""
    if len(one_minute) < 35 or len(five_minute) < 35:
        return {"symbol": symbol, "direction": "WAIT", "score": 0,
                "reason": "داده کندلی کافی نیست"}
    closes = [float(row[4]) for row in five_minute]
    price = closes[-1]
    ema9 = _regime_ema(closes[-30:], 9)
    ema21 = _regime_ema(closes[-35:], 21)
    prior = five_minute[-13:-1]
    prior_high = max(float(row[2]) for row in prior)
    prior_low = min(float(row[3]) for row in prior)
    avg_volume = sum(float(row[5]) for row in five_minute[-21:-1]) / 20
    volume_ratio = float(five_minute[-1][5]) / avg_volume if avg_volume > 0 else 0
    roc_3 = (price / closes[-4] - 1.0) * 100 if closes[-4] else 0
    one_closes = [float(row[4]) for row in one_minute]
    one_roc = (one_closes[-1] / one_closes[-4] - 1.0) * 100 if one_closes[-4] else 0
    bullish_candle = five_minute[-1][4] > five_minute[-1][1]
    bearish_candle = five_minute[-1][4] < five_minute[-1][1]
    long_score = 0
    short_score = 0
    long_reasons, short_reasons = [], []
    if ema9 > ema21 and price > ema9:
        long_score += 1; long_reasons.append("EMA9 بالای EMA21 و قیمت بالای EMA9")
    if ema9 < ema21 and price < ema9:
        short_score += 1; short_reasons.append("EMA9 زیر EMA21 و قیمت زیر EMA9")
    if volume_ratio >= 1.5:
        if bullish_candle:
            long_score += 1; long_reasons.append("حجم حداقل ۱٫۵ برابر میانگین")
        elif bearish_candle:
            short_score += 1; short_reasons.append("حجم حداقل ۱٫۵ برابر میانگین")
    if roc_3 >= 0.18:
        long_score += 1; long_reasons.append("شتاب مثبت ۳ کندل اخیر")
    if roc_3 <= -0.18:
        short_score += 1; short_reasons.append("شتاب منفی ۳ کندل اخیر")
    if price > prior_high:
        long_score += 1; long_reasons.append("شکست سقف ۱۲ کندل")
    if price < prior_low:
        short_score += 1; short_reasons.append("شکست کف ۱۲ کندل")
    if one_roc > 0.05:
        long_score += 1; long_reasons.append("تأیید مومنتوم ۱ دقیقه")
    if one_roc < -0.05:
        short_score += 1; short_reasons.append("تأیید مومنتوم ۱ دقیقه")
    extension = (price / ema21 - 1.0) * 100 if ema21 else 0
    # Reject late entries when the 5m price has already stretched too far from its short EMA.
    if extension > 1.25:
        long_score = min(long_score, 2)
        long_reasons.append("حرکت صعودی بیش‌ازحد کشیده؛ جلوگیری از تعقیب قیمت")
    if extension < -1.25:
        short_score = min(short_score, 2)
        short_reasons.append("حرکت نزولی بیش‌ازحد کشیده؛ جلوگیری از تعقیب قیمت")
    direction = "LONG" if long_score > short_score else "SHORT" if short_score > long_score else "WAIT"
    score = max(long_score, short_score)
    return {
        "symbol": symbol, "direction": direction, "score": score,
        "long_score": long_score, "short_score": short_score,
        "volume_ratio": round(volume_ratio, 2), "roc_3x5m_percent": round(roc_3, 3),
        "roc_3x1m_percent": round(one_roc, 3), "extension_from_ema21_percent": round(extension, 3),
        "price": price, "reasons": long_reasons if direction == "LONG" else short_reasons if direction == "SHORT" else [],
        "candle_time_ms": int(five_minute[-1][0]),
    }


class MarketRegimeRequest(BaseModel):
    scan_limit: int = 20
    risk_usdt: float = 2.5


def _pearson_corr(pairs):
    if len(pairs) < 12:
        return None
    xs = [float(p[0]) for p in pairs]
    ys = [float(p[1]) for p in pairs]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    vx = sum((x - mx) ** 2 for x in xs)
    vy = sum((y - my) ** 2 for y in ys)
    if vx <= 0 or vy <= 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (vx * vy) ** 0.5


def _returns_by_time(candles):
    result = {}
    for previous, current in zip(candles, candles[1:]):
        p0, p1 = float(previous[4]), float(current[4])
        if p0 > 0 and p1 > 0:
            result[int(current[0])] = (p1 / p0) - 1.0
    return result


def _leader_basket_returns(leader_candles):
    maps = [_returns_by_time(rows) for rows in leader_candles]
    shared = set(maps[0]).intersection(maps[1], maps[2])
    return {ts: sum(m[ts] for m in maps) / 3.0 for ts in shared}


def _correlation_to_leaders(candidate_candles, leader_baskets):
    result = {}
    weights = {"15m": 0.25, "1h": 0.45, "4h": 0.30}
    weighted, weight_total = 0.0, 0.0
    for timeframe, weight in weights.items():
        candidate_returns = _returns_by_time(candidate_candles[timeframe])
        basket_returns = leader_baskets[timeframe]
        shared = sorted(set(candidate_returns).intersection(basket_returns))
        corr = _pearson_corr([(candidate_returns[t], basket_returns[t]) for t in shared])
        result[timeframe] = {
            "correlation": round(corr, 4) if corr is not None else None,
            "samples": len(shared),
        }
        if corr is not None:
            weighted += corr * weight
            weight_total += weight
    composite = weighted / weight_total if weight_total else None
    result["composite"] = round(composite, 4) if composite is not None else None
    return result


@app.post("/api/models/market-regime")
async def analyze_market_regime(request: MarketRegimeRequest):
    """CMC top-100, LBank futures intersection, leader-basket correlation and early impulse; analysis only."""
    if request.scan_limit < 5 or request.scan_limit > 30:
        raise HTTPException(400, "scan_limit must be between 5 and 30")
    if request.risk_usdt <= 0 or request.risk_usdt > 15:
        raise HTTPException(400, "risk_usdt must be greater than 0 and no more than 15 USDT")
    leaders = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    timeout = aiohttp.ClientTimeout(total=150)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            now_ms = int(time.time() * 1000)
            semaphore = asyncio.Semaphore(8)

            async def fetch_candles(symbol, timeframe, limit):
                async with semaphore:
                    rows = await fetch_lbank_ohlcv(session, symbol, "linear", timeframe, limit=limit)
                interval = {"1m": 60_000, "5m": 300_000, "15m": 900_000,
                            "1h": 3_600_000, "4h": 14_400_000}[timeframe]
                return closed_candles(rows, interval, now_ms)

            leader_data = {}
            async def read_leader(symbol):
                frames = await asyncio.gather(
                    fetch_candles(symbol, "1m", 120), fetch_candles(symbol, "5m", 120),
                    fetch_candles(symbol, "15m", 150), fetch_candles(symbol, "1h", 100),
                    fetch_candles(symbol, "4h", 60),
                )
                leader_data[symbol] = {"1m": frames[0], "5m": frames[1], "15m": frames[2],
                                       "1h": frames[3], "4h": frames[4]}
                return _regime_impulse(frames[0], frames[1], symbol)

            leader_results = await asyncio.gather(*(read_leader(symbol) for symbol in leaders))
            leader_baskets = {
                tf: _leader_basket_returns([leader_data[s][tf] for s in leaders])
                for tf in ("15m", "1h", "4h")
            }
            long_leaders = sum(item["direction"] == "LONG" and item["score"] >= 3 for item in leader_results)
            short_leaders = sum(item["direction"] == "SHORT" and item["score"] >= 3 for item in leader_results)
            if long_leaders >= 2 and long_leaders > short_leaders:
                leader_regime = "BULLISH"
            elif short_leaders >= 2 and short_leaders > long_leaders:
                leader_regime = "BEARISH"
            else:
                leader_regime = "NEUTRAL"

            cmc_url = "https://api.coinmarketcap.com/data-api/v3/cryptocurrency/listing"
            cmc_params = {"start": "1", "limit": "100", "sortBy": "market_cap",
                          "sortType": "desc", "convert": "USD", "cryptoType": "all",
                          "tagType": "all", "audited": "false"}
            async with session.get(cmc_url, params=cmc_params,
                                   headers={"user-agent": "Mozilla/5.0", "accept": "application/json"}) as response:
                cmc_raw = await response.text()
                if response.status != 200:
                    raise RuntimeError(f"CoinMarketCap listing HTTP {response.status}: {cmc_raw[:180]}")
            cmc_body = json.loads(cmc_raw)
            cmc_rows = ((cmc_body.get("data") or {}).get("cryptoCurrencyList") or [])
            if not cmc_rows:
                raise RuntimeError("CoinMarketCap top-100 response was empty or changed format")

            lbank_rows = await fetch_market_tickers(session, "linear")
            lbank_by_symbol = {row["symbol"].upper().replace("_", ""): row for row in lbank_rows}
            cmc_intersection = []
            seen_symbols = set()
            for item in cmc_rows:
                base = str(item.get("symbol") or "").upper()
                symbol = base + "USDT"
                if not base or symbol in seen_symbols or symbol not in lbank_by_symbol or symbol in leaders:
                    continue
                seen_symbols.add(symbol)
                ticker = lbank_by_symbol[symbol]
                cmc_intersection.append({
                    "symbol": symbol, "cmc_rank": int(item.get("cmcRank") or len(cmc_intersection) + 1),
                    "cmc_name": item.get("name") or base,
                    "turnover24_usdt": round(float(ticker.get("turnover24") or 0), 2),
                })
            cmc_intersection.sort(key=lambda row: row["turnover24_usdt"], reverse=True)
            candidate_pool = cmc_intersection[:request.scan_limit]

            async def scan_candidate(row):
                symbol = row["symbol"]
                try:
                    frames = await asyncio.gather(
                        fetch_candles(symbol, "1m", 120), fetch_candles(symbol, "5m", 120),
                        fetch_candles(symbol, "15m", 150), fetch_candles(symbol, "1h", 100),
                        fetch_candles(symbol, "4h", 60),
                    )
                    impulse = _regime_impulse(frames[0], frames[1], symbol)
                    correlations = _correlation_to_leaders(
                        {"15m": frames[2], "1h": frames[3], "4h": frames[4]}, leader_baskets
                    )
                    composite = correlations.get("composite")
                    impulse.update({
                        "cmc_rank": row["cmc_rank"], "cmc_name": row["cmc_name"],
                        "turnover24_usdt": row["turnover24_usdt"],
                        "correlation_to_btc_eth_sol": correlations,
                        "correlation_qualified": composite is not None and composite >= 0.55
                            and (correlations["1h"]["correlation"] or 0) > 0
                            and (correlations["4h"]["correlation"] or 0) > 0,
                    })
                    return impulse
                except Exception as err:
                    return {"symbol": symbol, "cmc_rank": row["cmc_rank"],
                            "direction": "WAIT", "score": 0,
                            "reason": f"داده ناموجود: {type(err).__name__}"}

            scanned = await asyncio.gather(*(scan_candidate(row) for row in candidate_pool))
            correlated = [item for item in scanned if item.get("correlation_qualified")]
            valid = [item for item in correlated if item.get("direction") in ("LONG", "SHORT")]
            bullish_breadth = sum(item["direction"] == "LONG" for item in valid)
            bearish_breadth = sum(item["direction"] == "SHORT" for item in valid)
            breadth_total = max(1, len(valid))
            breadth_up_pct = round(bullish_breadth / breadth_total * 100, 1)
            breadth_down_pct = round(bearish_breadth / breadth_total * 100, 1)

            if leader_regime == "BULLISH" and breadth_up_pct >= 55:
                market_state, chosen_direction = "RISK_ON", "LONG"
            elif leader_regime == "BEARISH" and breadth_down_pct >= 55:
                market_state, chosen_direction = "RISK_OFF", "SHORT"
            else:
                market_state, chosen_direction = "MIXED_OR_UNCONFIRMED", "WAIT"

            opportunities = [
                item for item in correlated
                if item.get("direction") == chosen_direction and item.get("score", 0) >= 4
                and item.get("volume_ratio", 0) >= 1.5
            ] if chosen_direction != "WAIT" else []
            opportunities.sort(key=lambda item: (
                item.get("correlation_to_btc_eth_sol", {}).get("composite") or 0,
                item.get("score", 0), item.get("volume_ratio", 0)
            ), reverse=True)
            scanned.sort(key=lambda item: (
                item.get("correlation_to_btc_eth_sol", {}).get("composite") or -1
            ), reverse=True)
            return {
                "strategy": "cmc_top100_leader_correlation_early_impulse_v2",
                "exchange": "LBank", "market_type": "USDT perpetual futures",
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "rank_source": "CoinMarketCap public top-100 market-cap listing",
                "cmc_top100_count": len(cmc_rows),
                "lbank_top100_intersection_count": len(cmc_intersection),
                "candidate_count_scanned": len(scanned),
                "correlation_threshold": 0.55,
                "correlation_method": "Pearson correlation of synchronized returns vs equal-weight BTC/ETH/SOL basket; 15m 25%, 1h 45%, 4h 30%",
                "leader_regime": leader_regime, "market_state": market_state,
                "direction": chosen_direction, "leaders": leader_results,
                "market_breadth": {
                    "correlation_qualified_markets": len(correlated),
                    "valid_directional_signals": len(valid),
                    "bullish_percent": breadth_up_pct, "bearish_percent": breadth_down_pct,
                },
                "opportunities": opportunities[:10], "watchlist": scanned,
                "risk_usdt_reference": request.risk_usdt,
                "execution": "analysis_only_no_orders_sent",
                "warning": "مدل آزمایشی است؛ همبستگی گذشته تضمین‌کننده همبستگی یا سود آینده نیست. تا پایان بک‌تست و paper trading هیچ سفارش واقعی ارسال نمی‌شود.",
            }
    except HTTPException:
        raise
    except Exception as err:
        raise HTTPException(502, f"Market-regime scan unavailable: {type(err).__name__}: {str(err)[:180]}")

class MarketModelRequest(BaseModel):
    symbol: str
    model: str
    turnover_usdt: float | None = None


@app.post("/api/models/analyze")
async def analyze_market_model(request: MarketModelRequest):
    """Run one of three independent market-specific signal models; analysis only."""
    model = request.model.strip().lower()
    raw_symbol = request.symbol.strip()
    if not raw_symbol or len(raw_symbol) > 40 or not re.fullmatch(r"[A-Za-z0-9_:/-]+", raw_symbol):
        raise HTTPException(400, "invalid symbol")
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as session:
            now_ms = int(time.time() * 1000)
            if model == "futures":
                symbol = re.sub(r"[^A-Za-z0-9]", "", raw_symbol).upper()
                one, five, fifteen = await asyncio.gather(
                    fetch_lbank_ohlcv(session, symbol, "linear", "1m", limit=500),
                    fetch_lbank_ohlcv(session, symbol, "linear", "5m", limit=300),
                    fetch_lbank_ohlcv(session, symbol, "linear", "15m", limit=200),
                )
                one = closed_candles(one, 60_000, now_ms)
                five = closed_candles(five, 300_000, now_ms)
                fifteen = closed_candles(fifteen, 900_000, now_ms)
                report = analyze_futures(one, five, fifteen, symbol)
            elif model in {"spot", "meme"}:
                if "_" in raw_symbol:
                    symbol = raw_symbol.lower()
                elif "/" in raw_symbol:
                    symbol = raw_symbol.replace("/", "_").lower()
                else:
                    raise HTTPException(400, "spot/meme symbol must use BASE_QUOTE format, e.g. btc_usdt")
                if model == "spot":
                    one = await fetch_lbank_ohlcv(session, symbol, "spot", "1h", limit=500)
                    one = closed_candles(one, 3_600_000, now_ms)
                    four = aggregate_four_hour(one, now_ms=now_ms)
                    report = analyze_spot(one, four, raw_symbol.upper())
                else:
                    five, fifteen = await asyncio.gather(
                        fetch_lbank_ohlcv(session, symbol, "spot", "5m", limit=300),
                        fetch_lbank_ohlcv(session, symbol, "spot", "15m", limit=200),
                    )
                    five = closed_candles(five, 300_000, now_ms)
                    fifteen = closed_candles(fifteen, 900_000, now_ms)
                    turnover_24h = sum(
                        float(row[6]) if len(row) > 6 else float(row[5]) * float(row[4])
                        for row in five[-288:]
                    )
                    report = analyze_meme_surge(five, fifteen, raw_symbol.upper(), turnover_24h)
            else:
                raise HTTPException(400, "model must be futures, spot or meme")
        report.update({"exchange":"LBank","generated_at":datetime.now(timezone.utc).isoformat(),
                       "execution":"analysis_only_no_orders_sent"})
        return report
    except HTTPException:
        raise
    except ValueError as err:
        raise HTTPException(400, str(err))
    except Exception as err:
        raise HTTPException(502, f"LBank model data unavailable: {type(err).__name__}: {str(err)[:180]}")


class MarketModelBacktestRequest(BaseModel):
    symbol: str
    model: str
    risk_usdt: float = 10.0
    limit: int = 1000
    fee_rate: float = 0.0006
    slippage_rate: float = 0.0005
    detail_limit: int = 50


@app.post("/api/backtest/market-model")
async def backtest_market_model(request: MarketModelBacktestRequest):
    """Out-of-sample historical replay for futures, spot and meme models; never submits orders."""
    model = request.model.strip().lower()
    raw_symbol = request.symbol.strip()
    if model not in {"futures", "spot", "meme"}:
        raise HTTPException(400, "model must be futures, spot or meme")
    if not raw_symbol or len(raw_symbol) > 40 or not re.fullmatch(r"[A-Za-z0-9_:/-]+", raw_symbol):
        raise HTTPException(400, "invalid symbol")
    if not 0 < request.risk_usdt <= 15:
        raise HTTPException(400, "risk_usdt must be greater than 0 and no more than 15 USDT")
    if not 0 <= request.fee_rate <= 0.01 or not 0 <= request.slippage_rate <= 0.01:
        raise HTTPException(400, "fee_rate and slippage_rate must be between 0 and 0.01")
    if not 1 <= request.detail_limit <= 100:
        raise HTTPException(400, "detail_limit must be between 1 and 100")

    if model == "futures":
        if not 1000 <= request.limit <= 5000:
            raise HTTPException(400, "futures limit must be between 1000 and 5000")
        symbol = re.sub(r"[^A-Za-z0-9]", "", raw_symbol).upper()
        category = "linear"
    else:
        if not 500 <= request.limit <= 5000:
            raise HTTPException(400, "spot/meme limit must be between 500 and 5000")
        if "_" in raw_symbol:
            symbol = raw_symbol.lower()
        elif "/" in raw_symbol:
            symbol = raw_symbol.replace("/", "_").lower()
        else:
            raise HTTPException(400, "spot/meme symbol must use BASE_QUOTE format, e.g. btc_usdt")
        category = "spot"

    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120)) as session:
            if model == "futures":
                one, five, fifteen = await asyncio.gather(
                    fetch_lbank_ohlcv(session, symbol, category, "1m", request.limit),
                    fetch_lbank_ohlcv(session, symbol, category, "5m", request.limit),
                    fetch_lbank_ohlcv(session, symbol, category, "15m", request.limit),
                )
                now_ms = int(time.time() * 1000)
                one = closed_candles(one, 60_000, now_ms)
                five = closed_candles(five, 300_000, now_ms)
                fifteen = closed_candles(fifteen, 900_000, now_ms)
                report = backtest_futures(one, five, fifteen, raw_symbol.upper(),
                    request.risk_usdt, request.fee_rate, request.slippage_rate, request.detail_limit)
            elif model == "spot":
                one = await fetch_lbank_ohlcv(session, symbol, category, "1h", request.limit)
                one = closed_candles(one, 3_600_000, int(time.time() * 1000))
                report = backtest_spot(one, raw_symbol.upper(), request.risk_usdt,
                    request.fee_rate, request.slippage_rate, request.detail_limit)
            else:
                five, fifteen = await asyncio.gather(
                    fetch_lbank_ohlcv(session, symbol, category, "5m", request.limit),
                    fetch_lbank_ohlcv(session, symbol, category, "15m", request.limit),
                )
                now_ms = int(time.time() * 1000)
                five = closed_candles(five, 300_000, now_ms)
                fifteen = closed_candles(fifteen, 900_000, now_ms)
                report = backtest_meme(five, fifteen, raw_symbol.upper(), request.risk_usdt,
                    request.fee_rate, request.slippage_rate, request.detail_limit)
        report.update({
            "exchange": "LBank", "market_type": category,
            "generated_at": datetime.now(timezone.utc).isoformat(),
        })
        return report
    except ValueError as err:
        raise HTTPException(400, str(err))
    except Exception as err:
        raise HTTPException(502, f"LBank market-model backtest unavailable: {type(err).__name__}: {str(err)[:180]}")


class MarketRegimeBacktestRequest(BaseModel):
    scan_limit: int = 10
    days: int = 20
    wallet_balance_usdt: float = 1000.0
    margin_per_trade_usdt: float = 20.0
    max_margin_fraction: float = 0.20
    stop_loss_usdt: float = 15.0
    fee_rate: float = 0.0006
    slippage_rate: float = 0.0005
    correlation_threshold: float = 0.65
    relative_volume_threshold: float = 2.0
    leader_momentum_threshold: float = 0.003
    asset_momentum_threshold: float = 0.002
    breakout_window: int = 16
    candle_close_location_threshold: float = 0.70
    min_atr_cost_multiple: float = 0.0
    exit_confirmation_candles: int = 1
    asset_selection_min_training_trades: int = 8
    asset_selection_top_n: int = 10
    leverage_cap: float | None = 5.0


def _regime_stats(trades, initial_equity=1000.0):
    if not trades:
        return {"trades": 0, "wins": 0, "losses": 0, "win_rate_percent": 0.0,
                "net_pnl_usdt": 0.0, "gross_pnl_usdt": 0.0, "costs_usdt": 0.0,
                "profit_factor": 0.0, "max_drawdown_percent": 0.0}
    wins = [t for t in trades if t["net_pnl_usdt"] > 0]
    losses = [t for t in trades if t["net_pnl_usdt"] <= 0]
    gross_profit = sum(t["net_pnl_usdt"] for t in wins)
    gross_loss = abs(sum(t["net_pnl_usdt"] for t in losses))
    equity, peak, max_dd = float(initial_equity), float(initial_equity), 0.0
    # Drawdown follows realized exits, not entry order, because positions can overlap.
    for trade in sorted(trades, key=lambda t: t.get("exit_time_ms", t.get("entry_time_ms", 0))):
        equity += trade["net_pnl_usdt"]
        peak = max(peak, equity)
        if peak > 0:
            max_dd = max(max_dd, (peak - equity) / peak * 100)
    return {
        "trades": len(trades), "wins": len(wins), "losses": len(losses),
        "win_rate_percent": round(len(wins) / len(trades) * 100, 2),
        "net_pnl_usdt": round(sum(t["net_pnl_usdt"] for t in trades), 4),
        "gross_pnl_usdt": round(sum(t["gross_pnl_usdt"] for t in trades), 4),
        "costs_usdt": round(sum(t["costs_usdt"] for t in trades), 4),
        "profit_factor": round(gross_profit / gross_loss, 4) if gross_loss else None,
        "max_drawdown_percent": round(max_dd, 3),
        "return_percent_on_initial_equity": round(sum(t["net_pnl_usdt"] for t in trades) / initial_equity * 100, 3),
    }


async def _lbank_leverage_for_margin(session, symbol, margin_usdt):
    """Fetch one symbol's LBank risk tiers with a strict timeout and one bounded retry."""
    url = "https://openapi.lbank.com/api/v3/market/risk-limit"
    headers = {"Content-Type": "application/json", "ex-timestamp": str(time.time_ns())}
    last_error = None
    for attempt in range(2):
        try:
            async with session.post(
                url, json={"symbol": symbol}, headers=headers,
                timeout=aiohttp.ClientTimeout(total=12, connect=5, sock_read=8),
            ) as response:
                raw = await response.text()
                if response.status in (429, 500, 502, 503, 504) and attempt == 0:
                    await asyncio.sleep(0.5)
                    continue
                if response.status != 200:
                    raise RuntimeError(f"LBank risk-limit HTTP {response.status} for {symbol}: {raw[:160]}")
            body = json.loads(raw)
            last_error = None
            break
        except (aiohttp.ClientError, asyncio.TimeoutError, json.JSONDecodeError) as err:
            last_error = err
            if attempt == 0:
                await asyncio.sleep(0.4)
                continue
            raise RuntimeError(f"LBank risk-limit timed out/failed for {symbol}: {type(err).__name__}") from err
    if last_error is not None:
        raise RuntimeError(f"LBank risk-limit unavailable for {symbol}")
    if not isinstance(body, dict) or str(body.get("code")) != "200":
        raise RuntimeError(f"LBank risk-limit API error for {symbol}: {raw[:160]}")
    data = body.get("data") or {}
    rows = data.get("list", []) if isinstance(data, dict) else []
    tiers = []
    for row in rows:
        try:
            cap = float(row.get("riskLimitValue") or 0)
            lev = float(row.get("maxLeverage") or 0)
            mmr = float(row.get("maintenanceMargin") or 0)
            if cap > 0 and lev >= 1 and mmr >= 0 and cap >= margin_usdt * lev:
                tiers.append({"risk_limit_usdt": cap, "max_leverage": lev, "maintenance_margin_rate": mmr})
        except (TypeError, ValueError):
            continue
    if not tiers:
        return None
    tier = max(tiers, key=lambda x:x["max_leverage"])
    return {"max_leverage": tier["max_leverage"], "risk_limit_usdt": tier["risk_limit_usdt"],
            "maintenance_margin_rate": tier["maintenance_margin_rate"]}


@app.post("/api/backtest/market-regime")
async def backtest_market_regime(request: MarketRegimeBacktestRequest, job_id: str | None = None):
    """Multi-day historical replay for the CMC leader-correlation strategy. No orders."""
    if not 5 <= request.scan_limit <= 20:
        raise HTTPException(400, "scan_limit must be between 5 and 20")
    if not 20 <= request.days <= 90:
        raise HTTPException(400, "days must be between 20 and 90")
    if not 100 <= request.wallet_balance_usdt <= 10000000:
        raise HTTPException(400, "wallet_balance_usdt must be between 100 and 10000000")
    if not 1 <= request.margin_per_trade_usdt <= request.wallet_balance_usdt:
        raise HTTPException(400, "margin_per_trade_usdt must be between 1 and wallet balance")
    if not 0.01 <= request.max_margin_fraction <= 0.20:
        raise HTTPException(400, "max_margin_fraction must be between 0.01 and 0.20")
    if not 1 <= request.stop_loss_usdt <= request.wallet_balance_usdt:
        raise HTTPException(400, "stop_loss_usdt must be between 1 and wallet balance")
    if not 0 <= request.fee_rate <= 0.01 or not 0 <= request.slippage_rate <= 0.01:
        raise HTTPException(400, "fee_rate and slippage_rate must be between 0 and 0.01")
    if not 0.2 <= request.correlation_threshold <= 0.95:
        raise HTTPException(400, "correlation_threshold must be between 0.2 and 0.95")
    if not 0.5 <= request.relative_volume_threshold <= 10:
        raise HTTPException(400, "relative_volume_threshold must be between 0.5 and 10")
    if not 0.0001 <= request.leader_momentum_threshold <= 0.1:
        raise HTTPException(400, "leader_momentum_threshold must be between 0.0001 and 0.1")
    if not 0.0001 <= request.asset_momentum_threshold <= 0.1:
        raise HTTPException(400, "asset_momentum_threshold must be between 0.0001 and 0.1")
    if not 8 <= request.breakout_window <= 48:
        raise HTTPException(400, "breakout_window must be between 8 and 48")
    if not 0.5 <= request.candle_close_location_threshold <= 0.95:
        raise HTTPException(400, "candle_close_location_threshold must be between 0.5 and 0.95")
    if not 0 <= request.min_atr_cost_multiple <= 10:
        raise HTTPException(400, "min_atr_cost_multiple must be between 0 and 10")
    if not 1 <= request.exit_confirmation_candles <= 3:
        raise HTTPException(400, "exit_confirmation_candles must be between 1 and 3")
    if not 3 <= request.asset_selection_min_training_trades <= 30:
        raise HTTPException(400, "asset_selection_min_training_trades must be between 3 and 30")
    if not 1 <= request.asset_selection_top_n <= request.scan_limit:
        raise HTTPException(400, "asset_selection_top_n must be between 1 and scan_limit")
    if request.leverage_cap is not None and not 1 <= request.leverage_cap <= 100:
        raise HTTPException(400, "leverage_cap must be between 1 and 100")
    try:
        timeout = aiohttp.ClientTimeout(total=60, connect=8, sock_read=20)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            now_ms = int(time.time() * 1000)
            limit = request.days * 24 * 4
            _set_regime_progress(job_id, "دریافت فهرست ۱۰۰ ارز کوین‌مارکت‌کپ", 1, 5)
            async with session.get(
                "https://api.coinmarketcap.com/data-api/v3/cryptocurrency/listing",
                params={"start":"1","limit":"100","sortBy":"market_cap","sortType":"desc",
                        "convert":"USD","cryptoType":"all","tagType":"all","audited":"false"},
                headers={"user-agent":"Mozilla/5.0","accept":"application/json"}
            ) as response:
                raw = await response.text()
                if response.status != 200:
                    raise RuntimeError("CoinMarketCap listing HTTP " + str(response.status))
            cmc_rows = ((json.loads(raw).get("data") or {}).get("cryptoCurrencyList") or [])
            if len(cmc_rows) < 90:
                raise RuntimeError("CoinMarketCap top-100 response incomplete")
            _set_regime_progress(job_id, "دریافت بازار فیوچرز LBank", 2, 5)
            tickers = await fetch_market_tickers(session, "linear")
            ticker_map = {r["symbol"].upper().replace("_",""): r for r in tickers}
            leaders = ["BTCUSDT","ETHUSDT","SOLUSDT"]
            universe, seen = [], set()
            for item in cmc_rows:
                base = str(item.get("symbol") or "").upper()
                sym = base + "USDT"
                if sym in leaders or sym in seen or sym not in ticker_map:
                    continue
                seen.add(sym)
                universe.append({"symbol":sym,"rank":int(item.get("cmcRank") or 999),
                                 "name":item.get("name") or base,
                                 "turnover":float(ticker_map[sym].get("turnover24") or 0)})
            universe.sort(key=lambda x:x["turnover"], reverse=True)
            selected = universe[:request.scan_limit]
            skipped = []
            _set_regime_progress(job_id, "بررسی اهرم و سطح ریسک ۱۰ ارز", 3, 5)
            leverage_semaphore = asyncio.Semaphore(5)
            async def get_leverage(asset):
                async with leverage_semaphore:
                    return await _lbank_leverage_for_margin(session, asset["symbol"], request.margin_per_trade_usdt)
            leverage_results = await asyncio.gather(*(get_leverage(asset) for asset in selected), return_exceptions=True)
            leverage_by_symbol = {}
            leverage_checked = []
            for asset, leverage_info in zip(selected, leverage_results):
                if isinstance(leverage_info, Exception) or not leverage_info:
                    skipped.append({"symbol": asset["symbol"], "reason": "LBank leverage/risk tier unavailable for $20 margin position"})
                    continue
                leverage_by_symbol[asset["symbol"]] = leverage_info
                leverage_checked.append(asset)
            selected = leverage_checked
            _set_regime_progress(job_id, "دریافت کندل‌های ۱۵ دقیقه‌ای و یک‌ساعته", 4, 5)
            semaphore = asyncio.Semaphore(5)
            async def get15(symbol):
                async with semaphore:
                    rows = await fetch_lbank_ohlcv(session, symbol, "linear", "15m", limit=limit,
                                                    request_timeout_seconds=12, max_attempts=2)
                result = closed_candles(rows, 900000, now_ms)
                _set_regime_progress(job_id, f"کندل ۱۵دقیقه‌ای دریافت شد: {symbol} ({len(result)}/{limit})", 4, 5)
                return result
            async def get1h(symbol):
                async with semaphore:
                    rows = await fetch_lbank_ohlcv(session, symbol, "linear", "1h",
                                                    limit=request.days * 24 + 4,
                                                    request_timeout_seconds=12, max_attempts=2)
                return closed_candles(rows, 3600000, now_ms)
            leader_rows = await asyncio.gather(*(get15(s) for s in leaders))
            candidate_rows = await asyncio.gather(*(get15(x["symbol"]) for x in selected), return_exceptions=True)
            hourly_results = await asyncio.gather(*(get1h(x["symbol"]) for x in selected), return_exceptions=True)
            hourly_by_symbol = {
                asset["symbol"]: rows for asset, rows in zip(selected, hourly_results)
                if not isinstance(rows, Exception)
            }
            hourly_errors = [{"symbol": selected[i]["symbol"], "reason": "1h confirmation candles unavailable: " + str(rows)[:160]}
                             for i, rows in enumerate(hourly_results) if isinstance(rows, Exception)]
            skipped.extend(hourly_errors)
            candle_errors = [{"symbol":selected[i]["symbol"],"reason":str(row)[:200]}
                             for i,row in enumerate(candidate_rows) if isinstance(row, Exception)]
            skipped.extend(candle_errors)
            _set_regime_progress(job_id, "تحلیل همبستگی و شبیه‌سازی معاملات", 5, 5)
        _set_regime_progress(job_id, "محاسبه نتایج و کنترل ریسک سبد", 5, 5)
        leader_maps = [_returns_by_time(x) for x in leader_rows]
        shared_leader_times = sorted(set(leader_maps[0]).intersection(leader_maps[1],leader_maps[2]))
        basket = {t:sum(m[t] for m in leader_maps)/3 for t in shared_leader_times}
        basket_times = sorted(basket)
        split_time = basket_times[int(len(basket_times)*0.70)] if len(basket_times)>20 else 0
        all_trades, oos_trades, asset_reports = [], [], []
        candle_asset_reports = []
        for asset, candles in zip(selected, candidate_rows):
            if isinstance(candles, Exception) or len(candles) < 300:
                skipped.append({"symbol":asset["symbol"],"reason":"insufficient historical candles"})
                continue
            returns = _returns_by_time(candles)
            candle_by_ts = {int(c[0]):c for c in candles}
            hourly_rows = hourly_by_symbol.get(asset["symbol"], [])
            times = sorted(set(returns).intersection(basket))
            trades_for_asset=[]
            i=100
            while i < len(times)-13:
                ts=times[i]
                history=times[max(0,i-96):i]
                corr=_pearson_corr([(returns[t],basket[t]) for t in history])
                if corr is None or corr < request.correlation_threshold:
                    i+=1; continue
                prev_ts=times[i-1]
                prior=[candle_by_ts[t] for t in times[max(0,i-request.breakout_window):i] if t in candle_by_ts]
                cur=candle_by_ts.get(ts)
                nxt=candle_by_ts.get(times[i+1]) if i+1<len(times) else None
                if cur is None or nxt is None or len(prior)<request.breakout_window:
                    i+=1; continue
                basket_mom=sum(basket.get(t,0) for t in times[max(0,i-4):i+1])
                coin_mom=sum(returns.get(t,0) for t in times[max(0,i-3):i+1])
                avg_vol=sum(float(c[5]) for c in prior[-20:])/min(20,len(prior))
                vol_ratio=float(cur[5])/avg_vol if avg_vol>0 else 0
                prior_high=max(float(c[2]) for c in prior[-request.breakout_window:])
                prior_low=min(float(c[3]) for c in prior[-request.breakout_window:])
                candle_range=max(1e-12,float(cur[2])-float(cur[3]))
                close_location=(float(cur[4])-float(cur[3]))/candle_range
                direction=None
                if (basket_mom>request.leader_momentum_threshold
                    and coin_mom>request.asset_momentum_threshold
                    and float(cur[4])>prior_high
                    and vol_ratio>=request.relative_volume_threshold
                    and close_location>=request.candle_close_location_threshold):
                    direction="LONG"
                elif (basket_mom< -request.leader_momentum_threshold
                    and coin_mom< -request.asset_momentum_threshold
                    and float(cur[4])<prior_low
                    and vol_ratio>=request.relative_volume_threshold
                    and close_location<=(1-request.candle_close_location_threshold)):
                    direction="SHORT"
                if not direction:
                    i+=1; continue
                entry=float(nxt[1])
                # Cost-aware volatility gate: require recent 15m average true range to
                # exceed estimated round-trip fees+slippage by a configurable multiple.
                atr_ranges=[]
                previous_close=float(prior[0][1])
                for atr_candle in prior[-20:]:
                    atr_high=float(atr_candle[2]); atr_low=float(atr_candle[3]); atr_close=float(atr_candle[4])
                    atr_ranges.append(max(atr_high-atr_low, abs(atr_high-previous_close), abs(atr_low-previous_close)))
                    previous_close=atr_close
                atr_pct=(sum(atr_ranges)/len(atr_ranges))/entry if atr_ranges and entry>0 else 0.0
                estimated_round_trip_cost_rate=2.0*(request.fee_rate+request.slippage_rate)
                if request.min_atr_cost_multiple > 0 and atr_pct < estimated_round_trip_cost_rate*request.min_atr_cost_multiple:
                    i+=1; continue
                leverage_info = leverage_by_symbol.get(asset["symbol"])
                if not leverage_info:
                    i+=1; continue
                exchange_max_leverage = float(leverage_info["max_leverage"])
                leverage = min(exchange_max_leverage, float(request.leverage_cap)) if request.leverage_cap is not None else exchange_max_leverage
                margin = float(request.margin_per_trade_usdt)
                notional = margin * leverage
                qty = notional / entry
                round_trip_cost_rate = 2.0 * (request.fee_rate + request.slippage_rate)
                # The configured stop_loss_usdt is a gross price loss; fees and slippage are deducted separately below.
                stop_pct = request.stop_loss_usdt / notional
                stop=entry*(1-stop_pct if direction=="LONG" else 1+stop_pct)
                entry_index=candles.index(nxt)
                entry_time_ms=int(nxt[0])
                # Exit after the first fully post-entry 1h candle closes in the trade direction.
                first_full_hour=((entry_time_ms+3599999)//3600000)*3600000
                eligible_hours=[h for h in hourly_rows if int(h[0])>=first_full_hour]
                hourly_exit_time=None
                hourly_exit_price=None
                aligned_hour_count=0
                previous_hour_open=None
                for hour in eligible_hours:
                    hour_open=int(hour[0])
                    if previous_hour_open is not None and hour_open != previous_hour_open+3600000:
                        aligned_hour_count=0
                    aligned=(float(hour[4])>float(hour[1])) if direction=="LONG" else (float(hour[4])<float(hour[1]))
                    aligned_hour_count=aligned_hour_count+1 if aligned else 0
                    previous_hour_open=hour_open
                    if aligned_hour_count >= request.exit_confirmation_candles:
                        hourly_exit_time=hour_open+3600000
                        hourly_exit_price=float(hour[4])
                        break
                # Retain the former 12x15m maximum-hold as a safety fallback if no 1h pair forms.
                fallback_index=min(len(candles)-1,entry_index+12)
                fallback_time=int(candles[fallback_index][0])+900000
                planned_exit_time=min(hourly_exit_time,fallback_time) if hourly_exit_time is not None else fallback_time
                use_hourly_exit=hourly_exit_time is not None and hourly_exit_time<=fallback_time
                exit_price=float(hourly_exit_price if use_hourly_exit else candles[fallback_index][4])
                exit_reason="one_hourly_candle" if use_hourly_exit else "max_hold_time"
                exit_time_ms=planned_exit_time
                exit_index=fallback_index
                # Check 15m candles up to the planned exit; the stop takes precedence if touched first.
                for future_index in range(entry_index,min(len(candles),fallback_index+1)):
                    future=candles[future_index]
                    candle_close_time=int(future[0])+900000
                    if candle_close_time>planned_exit_time:
                        break
                    hi,lo=float(future[2]),float(future[3])
                    stop_hit=(lo<=stop) if direction=="LONG" else (hi>=stop)
                    if stop_hit:
                        exit_price=stop
                        exit_reason="stop"
                        exit_time_ms=candle_close_time
                        exit_index=future_index
                        break
                if exit_reason=="two_hourly_candles":
                    exit_time_ms=hourly_exit_time
                gross=(exit_price-entry)*qty*(1 if direction=="LONG" else -1)
                costs=(entry+exit_price)*qty*(request.fee_rate+request.slippage_rate)
                trade={"symbol":asset["symbol"],"direction":direction,"entry_time_ms":int(nxt[0]),
                       "exit_time_ms":int(exit_time_ms), "exit_reason":exit_reason,
                       "correlation":round(corr,4),"volume_ratio":round(vol_ratio,2),
                       "leader_momentum":round(basket_mom,6),"asset_momentum":round(coin_mom,6),
                       "breakout_window":request.breakout_window,"close_location":round(close_location,3),
                       "margin_usdt":margin,"notional_usdt":round(notional,4),"leverage":leverage,
                       "recent_15m_atr_percent":round(atr_pct*100,4),"atr_to_round_trip_cost_multiple":round(atr_pct/estimated_round_trip_cost_rate,3) if estimated_round_trip_cost_rate>0 else None,
                       "max_leverage_tier":leverage_info,"exchange_max_leverage":exchange_max_leverage,
                       "gross_pnl_usdt":gross,"costs_usdt":costs,"net_pnl_usdt":gross-costs}
                trades_for_asset.append(trade)
                i += max(1, min(13, candles.index(nxt)+13-candles.index(cur)))
            all_trades.extend(trades_for_asset)
            oos_trades.extend(t for t in trades_for_asset if t["entry_time_ms"]>=split_time)
            received = len(candles)
            candle_asset_reports.append({"symbol":asset["symbol"],"cmc_rank":asset["rank"],"trades":len(trades_for_asset),
                                          "candles_requested":limit,"candles_received":received,
                                          "history_coverage_pct":round(min(100.0, received/max(1,limit)*100),2),
                                          "history_complete":received >= limit-2,
                                          "net_pnl_usdt":round(sum(t["net_pnl_usdt"] for t in trades_for_asset),4)})
        all_trades.sort(key=lambda x:x["entry_time_ms"])
        raw_candidate_trades = list(all_trades)
        # Recalculate the 20% cross-margin budget from current realized equity at each entry.
        # This prevents the simulator from continuing to allocate $200 after the wallet has drawn down.
        max_open_positions = int((request.wallet_balance_usdt * request.max_margin_fraction) // request.margin_per_trade_usdt)
        accepted_trades, active = [], []
        equity = float(request.wallet_balance_usdt)
        peak_open_positions = 0
        peak_open_margin = 0.0
        skipped_portfolio = []
        for trade in all_trades:
            closing = [x for x in active if x["exit_time_ms"] <= trade["entry_time_ms"]]
            for closed_trade in sorted(closing, key=lambda x:x["exit_time_ms"]):
                equity += float(closed_trade["net_pnl_usdt"])
            active = [x for x in active if x["exit_time_ms"] > trade["entry_time_ms"]]
            if equity <= 0:
                skipped_portfolio.append({"symbol":trade["symbol"],"reason":"wallet_equity_depleted"})
                continue
            dynamic_max_positions = int((equity * request.max_margin_fraction) // request.margin_per_trade_usdt)
            if dynamic_max_positions <= 0 or len(active) >= dynamic_max_positions:
                skipped_portfolio.append({"symbol":trade["symbol"],"reason":"dynamic_20_percent_margin_cap"})
                continue
            projected = active + [trade]
            projected_stop_equity = equity - len(projected) * request.stop_loss_usdt
            projected_maintenance = sum(
                x["notional_usdt"] * float(x["max_leverage_tier"]["maintenance_margin_rate"])
                for x in projected
            )
            if projected_stop_equity <= projected_maintenance:
                skipped_portfolio.append({"symbol":trade["symbol"],"reason":"cross_margin_maintenance_stress"})
                continue
            accepted_trades.append(trade)
            active.append(trade)
            peak_open_positions = max(peak_open_positions, len(active))
            peak_open_margin = max(peak_open_margin, sum(float(x["margin_usdt"]) for x in active))
        all_trades = accepted_trades
        all_trades.sort(key=lambda x:x["entry_time_ms"])
        oos_trades = [t for t in all_trades if t["entry_time_ms"] >= split_time]
        asset_reports = []
        for symbol in sorted(set(t["symbol"] for t in all_trades)):
            symbol_trades = [t for t in all_trades if t["symbol"] == symbol]
            asset_reports.append({"symbol":symbol,"trades":len(symbol_trades),
                                  "net_pnl_usdt":round(sum(t["net_pnl_usdt"] for t in symbol_trades),4)})

        # Strict chronological asset selection: only trades fully closed before the
        # 70% boundary can influence selection. Boundary-overlapping trades are ignored.
        training_trades = [t for t in raw_candidate_trades if int(t["exit_time_ms"]) < split_time]
        baseline_oos_raw = [t for t in raw_candidate_trades if int(t["entry_time_ms"]) >= split_time]
        training_by_symbol = {}
        for symbol in sorted({t["symbol"] for t in training_trades}):
            rows = [t for t in training_trades if t["symbol"] == symbol]
            training_by_symbol[symbol] = {
                "trades": len(rows),
                "wins": sum(1 for t in rows if float(t["net_pnl_usdt"]) > 0),
                "net_pnl_usdt": round(sum(float(t["net_pnl_usdt"]) for t in rows), 4),
                "win_rate_percent": round(sum(1 for t in rows if float(t["net_pnl_usdt"]) > 0) / len(rows) * 100, 2),
            }
        eligible_training = [
            (symbol, stats) for symbol, stats in training_by_symbol.items()
            if stats["trades"] >= request.asset_selection_min_training_trades
            and stats["net_pnl_usdt"] > 0
        ]
        eligible_training.sort(key=lambda item: (item[1]["net_pnl_usdt"], item[1]["win_rate_percent"], item[1]["trades"]), reverse=True)
        selected_training_symbols = [symbol for symbol, _ in eligible_training[:request.asset_selection_top_n]]

        def simulate_oos_portfolio(rows):
            active_rows, accepted_rows, rejected_rows = [], [], []
            cash_equity = float(request.wallet_balance_usdt)
            peak_positions, peak_margin = 0, 0.0
            for candidate in sorted(rows, key=lambda x: int(x["entry_time_ms"])):
                closing = [x for x in active_rows if int(x["exit_time_ms"]) <= int(candidate["entry_time_ms"])]
                for closed_row in sorted(closing, key=lambda x: int(x["exit_time_ms"])):
                    cash_equity += float(closed_row["net_pnl_usdt"])
                active_rows = [x for x in active_rows if int(x["exit_time_ms"]) > int(candidate["entry_time_ms"])]
                if cash_equity <= 0:
                    rejected_rows.append({"symbol": candidate["symbol"], "reason": "wallet_equity_depleted"})
                    continue
                dynamic_limit = int((cash_equity * request.max_margin_fraction) // request.margin_per_trade_usdt)
                if dynamic_limit <= 0 or len(active_rows) >= dynamic_limit:
                    rejected_rows.append({"symbol": candidate["symbol"], "reason": "dynamic_20_percent_margin_cap"})
                    continue
                projected = active_rows + [candidate]
                projected_stop_equity = cash_equity - len(projected) * request.stop_loss_usdt
                projected_maintenance = sum(
                    x["notional_usdt"] * float(x["max_leverage_tier"]["maintenance_margin_rate"])
                    for x in projected
                )
                if projected_stop_equity <= projected_maintenance:
                    rejected_rows.append({"symbol": candidate["symbol"], "reason": "cross_margin_maintenance_stress"})
                    continue
                accepted_rows.append(candidate)
                active_rows.append(candidate)
                peak_positions = max(peak_positions, len(active_rows))
                peak_margin = max(peak_margin, sum(float(x["margin_usdt"]) for x in active_rows))
            return accepted_rows, rejected_rows, peak_positions, round(peak_margin, 4)

        baseline_oos_isolated, baseline_oos_skips, baseline_oos_peak_positions, baseline_oos_peak_margin = simulate_oos_portfolio(baseline_oos_raw)
        selected_oos_raw = [t for t in baseline_oos_raw if t["symbol"] in selected_training_symbols]
        selected_oos, selected_oos_skips, selected_oos_peak_positions, selected_oos_peak_margin = simulate_oos_portfolio(selected_oos_raw)
        baseline_oos_isolated_stats = _regime_stats(baseline_oos_isolated, request.wallet_balance_usdt)
        selected_oos_stats = _regime_stats(selected_oos, request.wallet_balance_usdt)

        # Three expanding-window walk-forward folds: train on the past, then test
        # only the next unseen 20% segment. Training trades must be fully closed
        # before each test window begins; no overlapping boundary trades are used.
        three_fold_walk_forward = []
        fold_specs = [(40, 60), (60, 80), (80, 100)]
        for fold_number, (train_pct, test_end_pct) in enumerate(fold_specs, start=1):
            start_index = min(len(basket_times) - 1, int(len(basket_times) * train_pct / 100))
            end_index = min(len(basket_times), int(len(basket_times) * test_end_pct / 100))
            fold_start_ms = int(basket_times[start_index])
            fold_end_ms = int(basket_times[end_index]) if end_index < len(basket_times) else int(basket_times[-1]) + 1
            fold_training = [t for t in raw_candidate_trades if int(t["exit_time_ms"]) < fold_start_ms]
            fold_test_raw = [t for t in raw_candidate_trades if fold_start_ms <= int(t["entry_time_ms"]) < fold_end_ms]
            fold_training_by_symbol = {}
            for symbol in sorted({t["symbol"] for t in fold_training}):
                rows = [t for t in fold_training if t["symbol"] == symbol]
                fold_training_by_symbol[symbol] = {
                    "trades": len(rows),
                    "net_pnl_usdt": round(sum(float(t["net_pnl_usdt"]) for t in rows), 4),
                    "win_rate_percent": round(sum(1 for t in rows if float(t["net_pnl_usdt"]) > 0) / len(rows) * 100, 2),
                }
            fold_eligible = [
                (symbol, stats) for symbol, stats in fold_training_by_symbol.items()
                if stats["trades"] >= request.asset_selection_min_training_trades and stats["net_pnl_usdt"] > 0
            ]
            fold_eligible.sort(key=lambda item: (item[1]["net_pnl_usdt"], item[1]["win_rate_percent"], item[1]["trades"]), reverse=True)
            fold_selected_symbols = [symbol for symbol, _ in fold_eligible[:request.asset_selection_top_n]]
            fold_baseline, fold_baseline_skips, fold_baseline_peak_positions, fold_baseline_peak_margin = simulate_oos_portfolio(fold_test_raw)
            fold_selected_raw = [t for t in fold_test_raw if t["symbol"] in fold_selected_symbols]
            fold_selected, fold_selected_skips, fold_selected_peak_positions, fold_selected_peak_margin = simulate_oos_portfolio(fold_selected_raw)
            fold_baseline_stats = _regime_stats(fold_baseline, request.wallet_balance_usdt)
            fold_selected_stats = _regime_stats(fold_selected, request.wallet_balance_usdt)
            three_fold_walk_forward.append({
                "fold": fold_number,
                "training_window_percent": f"0-{train_pct}",
                "test_window_percent": f"{train_pct}-{test_end_pct}",
                "training_boundary_ms": fold_start_ms,
                "test_end_ms_exclusive": fold_end_ms,
                "training_closed_trade_count": len(fold_training),
                "training_asset_metrics": fold_training_by_symbol,
                "selected_symbols": fold_selected_symbols,
                "test_candidate_trade_count": len(fold_test_raw),
                "all_assets_test": {
                    **fold_baseline_stats,
                    "portfolio_skipped_trades": len(fold_baseline_skips),
                    "peak_concurrent_positions": fold_baseline_peak_positions,
                    "peak_open_margin_usdt": fold_baseline_peak_margin,
                },
                "selected_assets_test": {
                    **fold_selected_stats,
                    "candidate_trades_before_portfolio": len(fold_selected_raw),
                    "portfolio_skipped_trades": len(fold_selected_skips),
                    "peak_concurrent_positions": fold_selected_peak_positions,
                    "peak_open_margin_usdt": fold_selected_peak_margin,
                },
                "selected_minus_all_assets_net_pnl_usdt": round(fold_selected_stats["net_pnl_usdt"] - fold_baseline_stats["net_pnl_usdt"], 4),
                "no_lookahead_check": "passed: training trades exit strictly before test start; test entries are confined to this fold",
            })
        total_fold_selected_net = round(sum(x["selected_assets_test"]["net_pnl_usdt"] for x in three_fold_walk_forward), 4)
        total_fold_baseline_net = round(sum(x["all_assets_test"]["net_pnl_usdt"] for x in three_fold_walk_forward), 4)
        three_fold_summary = {
            "folds": len(three_fold_walk_forward),
            "selected_assets_combined_test_net_pnl_usdt": total_fold_selected_net,
            "all_assets_combined_test_net_pnl_usdt": total_fold_baseline_net,
            "combined_delta_usdt": round(total_fold_selected_net - total_fold_baseline_net, 4),
            "folds_selected_assets_profitable": sum(1 for x in three_fold_walk_forward if x["selected_assets_test"]["net_pnl_usdt"] > 0),
            "folds_selected_assets_outperformed_all_assets": sum(1 for x in three_fold_walk_forward if x["selected_minus_all_assets_net_pnl_usdt"] > 0),
            "interpretation": "Each fold uses a fresh $1,000 simulated test-period equity; combined PnL is the sum of three independent test windows, not a continuous compounded account.",
            "no_lookahead_check": "passed: each fold's selection uses only trades fully closed before that fold's test window; future fold data never enters earlier selections",
        }
        walk_forward_asset_selection = {
            "method": "rank symbols by net PnL after fees/slippage using only trades fully closed before the chronological 70% split; test selected symbols only on entries at/after the split",
            "training_boundary_ms": split_time,
            "training_trade_count": len(training_trades),
            "minimum_training_trades_per_asset": request.asset_selection_min_training_trades,
            "maximum_selected_assets": request.asset_selection_top_n,
            "training_asset_metrics": training_by_symbol,
            "selected_symbols": selected_training_symbols,
            "selection_note": "Training metrics are signal-level before portfolio caps; OOS comparisons below apply the same portfolio/margin/maintenance constraints from a fresh $1,000 test-period equity.",
            "baseline_oos_isolated": {
                **baseline_oos_isolated_stats,
                "portfolio_skipped_trades": len(baseline_oos_skips),
                "peak_concurrent_positions": baseline_oos_peak_positions,
                "peak_open_margin_usdt": baseline_oos_peak_margin,
            },
            "selected_assets_oos": {
                **selected_oos_stats,
                "candidate_trades_before_portfolio": len(selected_oos_raw),
                "portfolio_skipped_trades": len(selected_oos_skips),
                "peak_concurrent_positions": selected_oos_peak_positions,
                "peak_open_margin_usdt": selected_oos_peak_margin,
            },
            "oos_net_pnl_delta_vs_all_assets_usdt": round(selected_oos_stats["net_pnl_usdt"] - baseline_oos_isolated_stats["net_pnl_usdt"], 4),
            "no_lookahead_check": "passed: selection excludes every training trade whose exit timestamp is not strictly before the split; OOS entries begin at or after the split",
        }
        return {
            "strategy":"cmc_top100_leader_correlation_15m_with_one_closed_1h_candle_exit_v4",
            "rank_source":"CoinMarketCap public top-100 market-cap listing (current ranks)",
            "requested_days":request.days,"candles_requested_per_asset":limit,
            "candles_interval":"15m","candles_cap_per_symbol":9000,
            "lbank_top100_intersection_count":len(universe),"assets_selected":len(selected),
            "assets_with_data":len(candle_asset_reports),"assets_skipped":skipped,
            "candle_data_quality":{
                "assets_with_complete_history":sum(1 for x in candle_asset_reports if x.get("history_complete")),
                "assets_with_partial_history":sum(1 for x in candle_asset_reports if not x.get("history_complete")),
                "actual_candles_received_total":sum(int(x.get("candles_received",0)) for x in candle_asset_reports),
                "per_asset":[{"symbol":x["symbol"],"requested":x["candles_requested"],
                              "received":x["candles_received"],"coverage_pct":x["history_coverage_pct"],
                              "complete":x["history_complete"]} for x in candle_asset_reports]
            },
            "walk_forward_asset_selection":walk_forward_asset_selection,
            "three_fold_walk_forward": {"summary":three_fold_summary,"fold_results":three_fold_walk_forward},
            "timeframe":"15m","correlation_window_returns":96,"correlation_threshold":request.correlation_threshold,
            "filters":{"relative_volume_threshold":request.relative_volume_threshold,
                "leader_momentum_threshold":request.leader_momentum_threshold,
                "asset_momentum_threshold":request.asset_momentum_threshold,
                "breakout_window":request.breakout_window,
                "candle_close_location_threshold":request.candle_close_location_threshold,
                "min_atr_cost_multiple":request.min_atr_cost_multiple},
            "entry_rules":"strong positive/negative leader basket and candidate momentum + configurable multi-bar breakout + elevated relative volume + close near candle extreme + positive correlation; enter at next 15m candle open without 1h pre-entry confirmation",
            "exit_rules":f"gross stop-loss of ${request.stop_loss_usdt:g} per trade excluding fees/slippage; otherwise exit after {request.exit_confirmation_candles} consecutive fully closed 1h candles in trade direction; 12x15m max-hold fallback remains active",
            "exit_confirmation_candles":request.exit_confirmation_candles,
            "portfolio_rules":{"wallet_balance_usdt":request.wallet_balance_usdt,
                "margin_per_trade_usdt":request.margin_per_trade_usdt,
                "max_margin_fraction":request.max_margin_fraction,
                "max_total_open_margin_usdt":round(request.wallet_balance_usdt*request.max_margin_fraction,4),
                "max_open_positions":max_open_positions,"peak_concurrent_positions":peak_open_positions,
                "peak_open_margin_usdt":round(peak_open_margin,4),"portfolio_skipped_trades":len(skipped_portfolio),
                "ending_equity_usdt":round(request.wallet_balance_usdt + sum(t["net_pnl_usdt"] for t in all_trades),4),
                "stop_loss_gross_usdt_per_trade_excluding_costs":request.stop_loss_usdt,
                "take_profit_rule":f"{request.exit_confirmation_candles}_consecutive_fully_closed_1h_candles_in_trade_direction",
                "exit_confirmation_candles":request.exit_confirmation_candles,
                "max_hold_fallback_15m_bars":12,"leverage_cap":request.leverage_cap,"margin_mode":"CROSS_SIMULATION"},
            "leverage_source":"LBank V3 public market/risk-limit maxLeverage and maintenanceMargin tiers",
            "fee_rate_each_side":request.fee_rate,"slippage_rate_each_side":request.slippage_rate,
            "full_sample":_regime_stats(all_trades, request.wallet_balance_usdt),
            "out_of_sample":_regime_stats(oos_trades, request.wallet_balance_usdt),
            "oos_split":"chronological 70/30 by shared leader-basket timestamps",
            "trades":all_trades[:100],"asset_breakdown":asset_reports,
            "limitations":["Current CMC top-100 constituents are applied retrospectively (survivorship bias).",
                           "Entry signals use 15m candles; exits use 1h candles, with a 12x15m maximum-hold fallback.",
                           "OHLCV stop handling is conservative: a stop touched in a 15m candle is assumed before a scheduled 1h-close exit at that same candle boundary.",
                           "A 70/30 split is a preliminary holdout; the separate three-fold expanding-window walk-forward report provides additional chronological holdouts."],
            "execution":"backtest_only_no_orders_sent",
            "generated_at":datetime.now(timezone.utc).isoformat(),
            "data_collection_limits":{"risk_limit_request_timeout_seconds":12,"risk_limit_retries":1,"parallel_risk_requests":5,"parallel_candle_symbols":5,"session_timeout_seconds":60},
            "portfolio_validation":{"max_concurrent_positions":max_open_positions,"max_total_open_margin_usdt":round(request.wallet_balance_usdt*request.max_margin_fraction,4),"requested_candidate_assets":request.scan_limit}
        }
    except HTTPException:
        raise
    except Exception as err:
        raise HTTPException(502, "Market-regime historical replay unavailable: " + type(err).__name__ + ": " + str(err)[:200])


# Long-running leader-correlation backtests are launched separately from the polling request.
REGIME_BACKTEST_JOBS = {}

def _persist_regime_job(job):
    if not job:
        return
    payload = {k:v for k,v in job.items() if k != "task"}
    conn = _paper_db()
    try:
        conn.execute("INSERT INTO regime_backtest_jobs(job_id,status,payload,updated_at) VALUES(?,?,?,?) "
                     "ON CONFLICT(job_id) DO UPDATE SET status=excluded.status,payload=excluded.payload,updated_at=excluded.updated_at",
                     (str(job["job_id"]), str(job.get("status","unknown")), json.dumps(payload, ensure_ascii=False, default=str), datetime.now(timezone.utc).isoformat()))
        conn.commit()
    finally:
        conn.close()

def _set_regime_progress(job_id, stage, completed, total):
    if not job_id:
        return
    job = REGIME_BACKTEST_JOBS.get(job_id)
    if job is not None:
        job["progress"] = {"stage": stage, "completed": int(completed), "total": int(total),
                            "percent": round(int(completed) / max(1, int(total)) * 100)}
        _persist_regime_job(job)

async def _run_regime_backtest_job(job_id: str, request: MarketRegimeBacktestRequest):
    job = REGIME_BACKTEST_JOBS[job_id]
    job["status"] = "running"
    job["started_at"] = datetime.now(timezone.utc).isoformat()
    try:
        result = await backtest_market_regime(request, job_id=job_id)
        job["result"] = result
        _set_regime_progress(job_id, "گزارش نهایی آماده شد", 5, 5)
        job["status"] = "completed"
    except Exception as err:
        job["error"] = {"type": type(err).__name__, "message": str(err)[:500]}
        job["status"] = "failed"
    finally:
        job["finished_at"] = datetime.now(timezone.utc).isoformat()
        _persist_regime_job(job)

@app.post("/api/backtest/market-regime/start")
async def start_market_regime_backtest(request: MarketRegimeBacktestRequest):
    if not 5 <= request.scan_limit <= 20 or not 20 <= request.days <= 90:
        raise HTTPException(400, "scan_limit must be 5..20 and days must be 20..90")
    job_id = str(uuid.uuid4())
    REGIME_BACKTEST_JOBS[job_id] = {
        "job_id": job_id, "status": "queued",
        "progress": {"stage":"در صف اجرا", "completed":0, "total":5, "percent":0},
        "created_at": datetime.now(timezone.utc).isoformat(),
        "request": request.model_dump(),
    }
    _persist_regime_job(REGIME_BACKTEST_JOBS[job_id])
    task = asyncio.create_task(_run_regime_backtest_job(job_id, request))
    REGIME_BACKTEST_JOBS[job_id]["task"] = task
    return {
        "job_id": job_id, "status": "queued",
        "status_url": f"/api/backtest/market-regime/status/{job_id}",
        "message": "Backtest started in background; poll status_url until completed or failed.",
        "execution": "backtest_only_no_orders_sent",
    }

@app.get("/api/backtest/market-regime/status/{job_id}")
async def market_regime_backtest_status(job_id: str):
    job = REGIME_BACKTEST_JOBS.get(job_id)
    if not job:
        conn = _paper_db()
        try:
            row = conn.execute("SELECT payload FROM regime_backtest_jobs WHERE job_id=?", (job_id,)).fetchone()
        finally:
            conn.close()
        if row:
            job = json.loads(row["payload"])
            if job.get("status") in ("queued", "running"):
                job["status"] = "interrupted"
                job["error"] = {"type":"ProcessRestart", "message":"Service restarted before the backtest finished; stored progress is preserved."}
        if not job:
            raise HTTPException(404, "Backtest job not found")
    response = {k: v for k, v in job.items() if k not in ("task", "result")}
    response["execution"] = "backtest_only_no_orders_sent"
    if job.get("status") == "completed":
        response["result"] = job.get("result")
    if job.get("status") in ("failed", "interrupted"):
        response["error"] = job.get("error")
    return response


class ScalpWalkForwardRequest(BaseModel):
    symbol: str = "BTCUSDT"
    category: str = "linear"
    risk_usdt: float = 15.0
    limit_1m: int = 5000
    limit_5m: int = 2000
    limit_15m: int = 1000
    folds: int = 3
    fee_rate: float = 0.0006
    slippage_rate: float = 0.0005


@app.post("/api/backtest/scalp-walk-forward")
async def backtest_scalp_walk_forward(request: ScalpWalkForwardRequest):
    """15m trend + 5m pullback + 1m trigger; LBank futures historical test only."""
    category = request.category.lower().strip()
    if category != "linear":
        raise HTTPException(400, "multi-timeframe scalp backtest is futures-only (linear)")
    if not 1000 <= request.limit_1m <= 5000:
        raise HTTPException(400, "limit_1m must be between 1000 and 5000")
    if not 500 <= request.limit_5m <= 5000 or not 300 <= request.limit_15m <= 5000:
        raise HTTPException(400, "higher-timeframe candle limits are outside allowed bounds")
    if not 2 <= request.folds <= 5:
        raise HTTPException(400, "folds must be between 2 and 5")
    if not 0 < request.risk_usdt <= 15:
        raise HTTPException(400, "risk_usdt must be greater than 0 and no more than 15")
    raw_symbol = request.symbol.strip()
    if not raw_symbol or len(raw_symbol) > 40 or not re.fullmatch(r"[A-Za-z0-9_:/-]+", raw_symbol):
        raise HTTPException(400, "invalid symbol")
    exchange_symbol = re.sub(r"[^A-Za-z0-9]", "", raw_symbol).upper()
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=90)) as session:
            one, five, fifteen = await asyncio.gather(
                fetch_lbank_ohlcv(session, exchange_symbol, "linear", "1m", request.limit_1m),
                fetch_lbank_ohlcv(session, exchange_symbol, "linear", "5m", request.limit_5m),
                fetch_lbank_ohlcv(session, exchange_symbol, "linear", "15m", request.limit_15m),
            )
        report = run_scalp_walk_forward(
            one, five, fifteen, symbol=raw_symbol, risk_usdt=request.risk_usdt,
            fee_rate=request.fee_rate, slippage_rate=request.slippage_rate,
            folds=request.folds,
        )
        report.update({
            "exchange": "LBank", "market_type": "linear",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "timeframe_roles": {
                "15m": "trend direction and strength",
                "5m": "EMA20 pullback and reclaim",
                "1m": "three-bar breakout trigger; entry at next candle open",
            },
        })
        return report
    except ValueError as err:
        raise HTTPException(400, str(err))
    except Exception as err:
        raise HTTPException(502, f"LBank multi-timeframe scalp history unavailable: {type(err).__name__}: {str(err)[:180]}")



@app.post("/api/backtest/strategy-lab")
async def backtest_strategy_lab(request: ScalpWalkForwardRequest):
    """Compare eight established variants with the new AI Hunter X9 model; paper only."""
    category = request.category.lower().strip()
    if category != "linear":
        raise HTTPException(400, "strategy lab is futures-only (linear)")
    if not 1000 <= request.limit_1m <= 5000:
        raise HTTPException(400, "limit_1m must be between 1000 and 5000")
    if not 500 <= request.limit_5m <= 5000 or not 300 <= request.limit_15m <= 5000:
        raise HTTPException(400, "higher-timeframe candle limits are outside allowed bounds")
    if not 2 <= request.folds <= 5:
        raise HTTPException(400, "folds must be between 2 and 5")
    if not 0 < request.risk_usdt <= 15:
        raise HTTPException(400, "risk_usdt must be greater than 0 and no more than 15")
    raw_symbol = request.symbol.strip()
    if not raw_symbol or len(raw_symbol) > 40 or not re.fullmatch(r"[A-Za-z0-9_:/-]+", raw_symbol):
        raise HTTPException(400, "invalid symbol")
    exchange_symbol = re.sub(r"[^A-Za-z0-9]", "", raw_symbol).upper()
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=90)) as session:
            one, five, fifteen = await asyncio.gather(
                fetch_lbank_ohlcv(session, exchange_symbol, "linear", "1m", request.limit_1m),
                fetch_lbank_ohlcv(session, exchange_symbol, "linear", "5m", request.limit_5m),
                fetch_lbank_ohlcv(session, exchange_symbol, "linear", "15m", request.limit_15m),
            )
        report = run_strategy_lab_walk_forward(
            one, five, fifteen, symbol=raw_symbol, risk_usdt=request.risk_usdt,
            fee_rate=request.fee_rate, slippage_rate=request.slippage_rate,
            folds=request.folds,
        )
        report.update({
            "exchange": "LBank", "market_type": "linear",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "timeframe_roles": {
                "15m": "trend and momentum regime",
                "5m": "strategy-specific setup; X9 adds RSI, MACD, relative volume and VWAP",
                "1m": "confirmation trigger and liquidity-sweep detection; entry at next candle open",
            },
            "new_model_details": {
                "name": "AI Hunter X9",
                "minimum_directional_score": 8,
                "maximum_directional_score": 10,
                "factors": ["15m trend", "ADX strength", "5m RSI", "MACD histogram slope",
                            "relative volume", "VWAP position", "1m liquidity sweep",
                            "1m price confirmation"],
                "news_sentiment": "not used in historical backtest; no timestamp-aligned archive is currently available",
                "execution": "paper_only_no_orders_sent",
            },
        })
        return report
    except ValueError as err:
        raise HTTPException(400, str(err))
    except Exception as err:
        raise HTTPException(502, f"LBank strategy lab history unavailable: {type(err).__name__}: {str(err)[:180]}")


class WalkForwardBacktestRequest(BaseModel):
    symbol: str
    category: str = "linear"
    timeframe: str = "4h"
    risk_usdt: float = RISK_USDT_DEFAULT
    limit: int = 3000
    folds: int = 3
    fee_rate: float = 0.0006
    slippage_rate: float = 0.0005


@app.post("/api/backtest/walk-forward")
async def backtest_walk_forward(request: WalkForwardBacktestRequest):
    """Run sequential out-of-sample validation on public LBank candles; paper only."""
    category, timeframe = request.category.lower().strip(), request.timeframe.strip()
    if category not in {"spot", "linear"}:
        raise HTTPException(400, "category must be spot or linear")
    if timeframe not in {"1h", "4h"}:
        raise HTTPException(400, "walk-forward timeframe must be 1h or 4h")
    if request.limit < 100 or request.limit > 5000:
        raise HTTPException(400, "limit must be between 100 and 5000")
    if request.folds < 2 or request.folds > 5:
        raise HTTPException(400, "folds must be between 2 and 5")
    raw_symbol = request.symbol.strip()
    if not raw_symbol or len(raw_symbol) > 40 or not re.fullmatch(r"[A-Za-z0-9_:/-]+", raw_symbol):
        raise HTTPException(400, "invalid symbol")
    if category == "linear":
        exchange_symbol = re.sub(r"[^A-Za-z0-9]", "", raw_symbol).upper()
    elif "_" in raw_symbol:
        exchange_symbol = raw_symbol.lower()
    elif "/" in raw_symbol:
        exchange_symbol = raw_symbol.replace("/", "_").lower()
    else:
        raise HTTPException(400, "spot symbol must use BASE_QUOTE format, e.g. btc_usdt")
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
            candles = await fetch_lbank_ohlcv(session, exchange_symbol, category, timeframe, limit=request.limit)
        report = run_walk_forward_backtest(
            candles, symbol=raw_symbol, timeframe=timeframe, risk_usdt=request.risk_usdt,
            fee_rate=request.fee_rate, slippage_rate=request.slippage_rate, folds=request.folds,
        )
        report.update({"exchange": "LBank", "market_type": category,
                       "generated_at": datetime.now(timezone.utc).isoformat()})
        return report
    except ValueError as err:
        raise HTTPException(400, str(err))
    except Exception as err:
        raise HTTPException(502, f"LBank walk-forward history unavailable: {type(err).__name__}: {str(err)[:180]}")


@app.get("/api/health")
async def health():
    return {"ok": True, "service": APP_NAME, "build_marker": BUILD_MARKER, "flow_scan": "/api/flow/scan", "opportunities": "/api/opportunities", "time": datetime.now(timezone.utc).isoformat()}


@app.get("/api/config")
async def config():
    return {
        "exchange": "LBank",
        "market_types": ["spot", "USDT-margined perpetual swaps"],
        "timeframes": ["15m", "1h", "4h"],
        "news": {"enabled": True, "sources": [name for name, _ in NEWS_FEEDS], "market_wide_radar": "/api/news/radar", "refresh_cache_seconds": 300, "sentiment_is_heuristic": True},
        "default_capital_usdt": 500,
        "default_risk_usdt": RISK_USDT_DEFAULT,
        "scan_limit": SCAN_LIMIT,
        "flow_scan": "/api/flow/scan",
        "opportunities": "/api/opportunities",
        "execution": "signals_only",
        "paper_replay": "/api/backtest/replay",
        "paper_execution_enabled": False,
        "paper_account": "/api/paper/account",
        "paper_sync": "/api/paper/sync",
        "paper_storage": "railway_persistent_volume_sqlite",
    }



class PaperSyncRequest(BaseModel):
    account_id: str
    trades: list[dict[str, Any]]


def _paper_db():
    directory = os.path.dirname(PAPER_DB_PATH)
    if directory:
        os.makedirs(directory, exist_ok=True)
    conn = sqlite3.connect(PAPER_DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS paper_trades (
            account_id TEXT NOT NULL,
            trade_id TEXT NOT NULL,
            payload TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (account_id, trade_id)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_paper_trades_account ON paper_trades(account_id, updated_at)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS regime_backtest_jobs (
            job_id TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            payload TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_regime_jobs_updated ON regime_backtest_jobs(updated_at)")
    return conn


def _paper_account_id(value: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError) as err:
        raise HTTPException(400, "account_id must be a valid UUID") from err


def _paper_account_payload(account_id: str) -> dict[str, Any]:
    conn = None
    try:
        conn = _paper_db()
        rows = conn.execute(
            "SELECT payload FROM paper_trades WHERE account_id=? ORDER BY updated_at ASC",
            (account_id,)
        ).fetchall()
    except Exception as err:
        raise HTTPException(503, f"Paper ledger storage unavailable: {type(err).__name__}") from err
    finally:
        if conn is not None:
            conn.close()

    trades = []
    for row in rows:
        try:
            item = json.loads(row["payload"])
            if isinstance(item, dict):
                trades.append(item)
        except (TypeError, json.JSONDecodeError):
            continue

    closed, opened = [], []
    for trade in trades:
        status = str(trade.get("status", "OPEN")).upper()
        side = str(trade.get("side", "")).upper()
        try:
            entry = float(trade.get("entry", 0))
            remaining = max(0.0, float(trade.get("remaining", 0)))
            last_price = float(trade.get("lastPrice", entry))
            gross = float(trade.get("gross", 0))
            fees = float(trade.get("fees", 0))
            if side not in {"LONG", "SHORT"} or not all(isfinite(x) for x in (entry, remaining, last_price, gross, fees)):
                continue
            entry_fill = entry * (1 + PAPER_SLIPPAGE_RATE if side == "LONG" else 1 - PAPER_SLIPPAGE_RATE)
            if status == "OPEN":
                exit_fill = last_price * (1 - PAPER_SLIPPAGE_RATE if side == "LONG" else 1 + PAPER_SLIPPAGE_RATE)
                unrealized_gross = ((exit_fill - entry_fill) if side == "LONG" else (entry_fill - exit_fill)) * remaining
                estimated_exit_fee = exit_fill * remaining * PAPER_FEE_RATE
                net = gross + unrealized_gross - fees - estimated_exit_fee
                opened.append(trade)
            elif status == "CLOSED":
                net = gross - fees
                closed.append((trade, net))
            else:
                continue
            trade["_server_net_pnl_usdt"] = round(net, 8)
        except (TypeError, ValueError, OverflowError):
            continue

    closed_values = [value for _, value in closed]
    wins = [value for value in closed_values if value > 0]
    losses = [value for value in closed_values if value < 0]
    realized = sum(closed_values)
    unrealized = sum(float(t.get("_server_net_pnl_usdt", 0)) for t in opened)
    gross_profit, gross_loss = sum(wins), abs(sum(losses))
    equity = PAPER_INITIAL_EQUITY + realized + unrealized
    peak = PAPER_INITIAL_EQUITY
    curve = PAPER_INITIAL_EQUITY
    max_dd = 0.0
    for _, pnl in sorted(closed, key=lambda pair: int(pair[0].get("createdAt", 0))):
        curve += pnl
        peak = max(peak, curve)
        if peak > 0:
            max_dd = max(max_dd, (peak - curve) / peak * 100)
    for trade in trades:
        trade.pop("_server_net_pnl_usdt", None)
    return {
        "ok": True,
        "account_id": account_id,
        "storage": "railway_persistent_volume_sqlite",
        "initial_equity_usdt": PAPER_INITIAL_EQUITY,
        "equity_usdt": round(equity, 4),
        "realized_pnl_usdt": round(realized, 8),
        "unrealized_pnl_usdt": round(unrealized, 8),
        "total_pnl_usdt": round(realized + unrealized, 8),
        "return_percent": round((realized + unrealized) / PAPER_INITIAL_EQUITY * 100, 4),
        "open_trades": len(opened),
        "closed_trades": len(closed),
        "total_trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_percent": round(len(wins) / len(closed) * 100, 2) if closed else 0.0,
        "profit_factor": round(gross_profit / gross_loss, 6) if gross_loss else (None if not gross_profit else "infinite"),
        "max_drawdown_percent": round(max_dd, 4),
        "max_open_positions": PAPER_MAX_OPEN_POSITIONS,
        "fee_rate_each_side": PAPER_FEE_RATE,
        "slippage_rate_each_side": PAPER_SLIPPAGE_RATE,
        "trades": trades,
        "execution": "paper_only_no_orders_sent",
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


@app.post("/api/paper/sync")
async def sync_paper_ledger(request: PaperSyncRequest):
    """Merge a device's local virtual-trade ledger into durable Railway SQLite storage."""
    account_id = _paper_account_id(request.account_id)
    if len(request.trades) > 1000:
        raise HTTPException(400, "at most 1000 trades may be synced at once")
    now = datetime.now(timezone.utc).isoformat()
    prepared = []
    seen = set()
    for item in request.trades:
        if not isinstance(item, dict):
            raise HTTPException(400, "each trade must be an object")
        trade_id = str(item.get("id", "")).strip()
        if not trade_id or len(trade_id) > 180 or trade_id in seen:
            raise HTTPException(400, "trade ids must be unique, non-empty strings")
        seen.add(trade_id)
        side = str(item.get("side", "")).upper()
        category = str(item.get("category", "")).lower()
        status = str(item.get("status", "OPEN")).upper()
        if side not in {"LONG", "SHORT"} or category not in {"spot", "linear"} or status not in {"OPEN", "CLOSED"}:
            raise HTTPException(400, "invalid trade side, category or status")
        try:
            numeric = [float(item.get(k, 0)) for k in ("entry", "stop", "tp1", "tp2", "quantity", "remaining", "gross", "fees", "lastPrice")]
            if not all(isfinite(v) for v in numeric) or numeric[0] <= 0 or numeric[4] < 0 or numeric[5] < 0:
                raise ValueError("invalid numeric trade fields")
        except (TypeError, ValueError, OverflowError) as err:
            raise HTTPException(400, "trade contains invalid numeric fields") from err
        prepared.append((account_id, trade_id, json.dumps(item, ensure_ascii=False, allow_nan=False), now))

    conn = None
    try:
        conn = _paper_db()
        conn.executemany("""
            INSERT INTO paper_trades(account_id, trade_id, payload, updated_at)
            VALUES(?,?,?,?)
            ON CONFLICT(account_id, trade_id) DO UPDATE SET
                payload=excluded.payload, updated_at=excluded.updated_at
        """, prepared)
        conn.commit()
    except Exception as err:
        if conn is not None:
            conn.rollback()
        raise HTTPException(503, f"Paper ledger write failed: {type(err).__name__}") from err
    finally:
        if conn is not None:
            conn.close()
    result = _paper_account_payload(account_id)
    result["synced_trades"] = len(prepared)
    return result


@app.get("/api/paper/account")
async def paper_account(account_id: str):
    """Read the persistent virtual-trading account for one app installation."""
    return _paper_account_payload(_paper_account_id(account_id))


@app.get("/api/signals")
async def signals(risk_usdt: float = RISK_USDT_DEFAULT, limit: int = 20):
    if risk_usdt <= 0 or risk_usdt > 15:
        raise HTTPException(400, "risk_usdt must be between 0 and 15 USDT")
    try:
        ex = await get_exchange()
        markets = ex.markets or {}
        swaps = [
            (s, m) for s, m in markets.items()
            if m.get("swap") and m.get("quote") == "USDT" and m.get("active", True)
        ]
        ticker_timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=ticker_timeout) as ticker_session:
            tickers = await fetch_linear_tickers(ticker_session)
        ranked = []
        for symbol, market in swaps:
            ticker = tickers.get(f"{market['base']}/USDT:USDT") or {}
            turnover = num(ticker.get("quoteVolume"))
            last = num(ticker.get("last"))
            if last > 0 and turnover >= MIN_TURNOVER_USDT:
                ranked.append((turnover, symbol, ticker))
        ranked.sort(reverse=True)
        selected = ranked[:max(5, min(SCAN_LIMIT, 100))]
        sem = asyncio.Semaphore(3)
        http_timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=http_timeout) as candle_session:

            async def scan(item):
                turnover, symbol, ticker = item
                async with sem:
                    try:
                        market = ex.market(symbol)
                        c15, c1h, c4h = await asyncio.gather(
                            fetch_lbank_ohlcv(candle_session, f"{market['base']}{market['quote']}", "linear", "15m", limit=100),
                            fetch_lbank_ohlcv(candle_session, f"{market['base']}{market['quote']}", "linear", "1h", limit=100),
                            fetch_lbank_ohlcv(candle_session, f"{market['base']}{market['quote']}", "linear", "4h", limit=100),
                        )
                        candle_ok = min(len(c15), len(c1h), len(c4h)) >= 61
                        rejection = []
                        signal = analyze(symbol, c15, c1h, c4h, ticker, risk_usdt, diagnostics=rejection)
                        return {"signal": signal, "candles_ok": candle_ok, "error": None,
                                "rejection_reason": rejection[0] if rejection else None}
                    except Exception as err:
                        return {"signal": None, "candles_ok": False, "error": type(err).__name__, "error_message": str(err)[:180], "symbol": symbol}

            results = await asyncio.gather(*(scan(x) for x in selected))

        found = [x["signal"] for x in results if x["signal"]]
        found = await attach_news_context(found)
        candle_success = sum(1 for x in results if x["candles_ok"])
        fetch_failures = [x for x in results if x["error"]]
        failure_samples = [{"symbol": x["symbol"], "type": x["error"], "message": x["error_message"]} for x in fetch_failures[:5]]
        rejection_reasons = {}
        for item in results:
            reason = item.get("rejection_reason")
            if reason:
                rejection_reasons[reason] = rejection_reasons.get(reason, 0) + 1
        found.sort(key=lambda x: (x["score"], x["turnover_24h_usdt"]), reverse=True)
        return {
            "exchange": "LBank",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "total_active_usdt_swaps": len(swaps),
            "liquid_markets_considered": len(selected),
            "candle_data_success": candle_success,
            "candle_fetch_failures": len(fetch_failures),
            "failure_types": sorted(set(x["error"] for x in fetch_failures)),
            "failure_samples": failure_samples,
            "analysis_rejected": candle_success - len(found),
            "rejection_reasons": rejection_reasons,
            "signals_found": len(found),
            "risk_usdt": risk_usdt,
            "signals": found[:max(1, min(limit, 50))],
            "note": "این خروجی سیگنال تحلیلی است، نه تضمین سود یا سفارش معاملاتی. داده‌های کندلی و حجم باید پیش از ورود در صرافی بررسی شوند.",
        }
    except Exception as e:
        raise HTTPException(502, f"LBank market data unavailable: {type(e).__name__}: {str(e)[:180]}")


async def fetch_market_tickers(session, category):
    """Read LBank tickers; reuse a very short cache during rapid refreshes."""
    cache_key = (category, MIN_TURNOVER_USDT)
    cached = _cache_get(TICKER_CACHE, cache_key, TICKER_CACHE_TTL_SECONDS)
    if cached is not None:
        return cached
    url = "https://openapi.lbank.com/api/v3/market/tickers-full"
    payload = {"category": category}
    headers = {"Content-Type": "application/json", "ex-timestamp": str(time.time_ns())}
    async with session.post(url, json=payload, headers=headers) as response:
        raw = await response.text()
        if response.status != 200:
            raise RuntimeError(f"LBank {category} ticker HTTP {response.status}: {raw[:250]}")
    try:
        body = json.loads(raw)
    except json.JSONDecodeError as err:
        raise RuntimeError(f"LBank {category} ticker returned non-JSON: {raw[:200]}") from err
    if not isinstance(body, dict) or str(body.get("code")) != "200":
        raise RuntimeError(f"LBank {category} ticker API error: {raw[:250]}")
    data = body.get("data") or {}
    rows = data.get("list", []) if isinstance(data, dict) else data
    result = []
    for row in rows:
        try:
            # V3 tickers-full uses compact keys; accept verbose keys for forward compatibility.
            symbol = str(row.get("s", row.get("symbol", ""))).strip()
            last = num(row.get("c", row.get("lastPrice", row.get("last"))))
            turnover = num(row.get("u", row.get("turnover24", row.get("quoteVolume"))))
            if not symbol or last <= 0 or turnover < MIN_TURNOVER_USDT:
                continue
            if category == "spot":
                normalized = symbol.upper().replace("_", "")
                if not normalized.endswith("USDT") or normalized == "USDT":
                    continue
                display = normalized[:-4] + "/USDT"
            else:
                normalized = symbol.upper().replace("_", "")
                if not normalized.endswith("USDT") or normalized == "USDT":
                    continue
                display = normalized[:-4] + "/USDT:USDT"
            mark_price = num(row.get("m", row.get("markPrice")))
            index_price = num(row.get("i", row.get("indexPrice")))
            funding_raw = row.get("f", row.get("fundingRate"))
            funding_rate = num(funding_raw) if funding_raw not in (None, "") else None
            funding_interval = row.get("fi", row.get("fundingRateInterval"))
            next_funding = row.get("n", row.get("nextFundingRateTime"))
            open_interest_raw = row.get("oi", row.get("openInterest"))
            open_interest = num(open_interest_raw) if open_interest_raw not in (None, "") else None
            timestamp = row.get("t", row.get("ts"))
            result.append({
                "symbol": symbol,
                "normalized_symbol": display,
                "last": last,
                "turnover24": turnover,
                "quoteVolume": turnover,
                "mark_price": mark_price or None,
                "index_price": index_price or None,
                "funding_rate": funding_rate,
                "funding_interval_hours": int(num(funding_interval)) if funding_interval not in (None, "") else None,
                "next_funding_time_ms": int(num(next_funding)) if next_funding not in (None, "") else None,
                "open_interest_contracts": open_interest,
                "open_interest_available": open_interest is not None,
                "timestamp_ms": int(num(timestamp)) if timestamp not in (None, "") else None,
            })
        except (AttributeError, TypeError, ValueError):
            continue
    result.sort(key=lambda x: x["turnover24"], reverse=True)
    _cache_set(TICKER_CACHE, cache_key, result)
    return [dict(row) for row in result]


async def fetch_spot_tickers(session):
    """Compatibility wrapper for the complete LBank spot ticker feed."""
    return [row for row in await fetch_market_tickers(session, "spot")]


async def fetch_linear_tickers(session):
    """Return all liquid LBank linear tickers keyed by normalized base/quote."""
    rows = await fetch_market_tickers(session, "linear")
    return {row["normalized_symbol"]: row for row in rows}


@app.get("/api/spot/markets")
async def spot_markets(limit: int = 50):
    timeout = aiohttp.ClientTimeout(total=20)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            rows = await fetch_spot_tickers(session)
        return {"exchange": "LBank", "market_type": "spot",
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "markets_available": len(rows), "markets": rows[:max(1, min(limit, 100))],
                "note": "اطلاعات عمومی بازار؛ بدون نیاز به کلید API."}
    except Exception as err:
        raise HTTPException(502, f"LBank spot market data unavailable: {type(err).__name__}: {str(err)[:180]}")


@app.get("/api/spot/signals")
async def spot_signals(risk_usdt: float = RISK_USDT_DEFAULT, limit: int = 20):
    if risk_usdt <= 0 or risk_usdt > 15:
        raise HTTPException(400, "risk_usdt must be between 0 and 15 USDT")
    timeout = aiohttp.ClientTimeout(total=25)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            ranked = await fetch_spot_tickers(session)
            selected = ranked[:max(5, min(SCAN_LIMIT, 100))]
            sem = asyncio.Semaphore(3)
            async def scan(item):
                async with sem:
                    try:
                        sym = item["symbol"]
                        c15, c1h, c4h = await asyncio.gather(
                            fetch_lbank_ohlcv(session, sym, "spot", "15m", 100),
                            fetch_lbank_ohlcv(session, sym, "spot", "1h", 100),
                            fetch_lbank_ohlcv(session, sym, "spot", "4h", 100))
                        rejected = []
                        signal = analyze(item["normalized_symbol"], c15, c1h, c4h, item, risk_usdt, diagnostics=rejected)
                        return {"signal": signal, "candles_ok": min(len(c15), len(c1h), len(c4h)) >= 61,
                                "rejection_reason": rejected[0] if rejected else None, "error": None}
                    except Exception as err:
                        return {"signal": None, "candles_ok": False, "rejection_reason": None,
                                "error": type(err).__name__}
            results = await asyncio.gather(*(scan(item) for item in selected))
        found = [x["signal"] for x in results if x["signal"]]
        found = await attach_news_context(found)
        reasons = {}
        for item in results:
            reason = item.get("rejection_reason")
            if reason:
                reasons[reason] = reasons.get(reason, 0) + 1
        found.sort(key=lambda x: (x["score"], x["turnover_24h_usdt"]), reverse=True)
        ok_count = sum(1 for x in results if x["candles_ok"])
        return {"exchange": "LBank", "market_type": "spot",
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "liquid_markets_considered": len(selected), "candle_data_success": ok_count,
                "candle_fetch_failures": sum(1 for x in results if x["error"]),
                "analysis_rejected": ok_count - len(found), "rejection_reasons": reasons,
                "signals_found": len(found), "risk_usdt": risk_usdt,
                "signals": found[:max(1, min(limit, 50))],
                "note": "سیگنال تحلیلی بازار اسپات است؛ سفارش خودکار ثبت نمی‌شود و ورود نیازمند بررسی دستی است."}
    except Exception as err:
        raise HTTPException(502, f"LBank spot scan unavailable: {type(err).__name__}: {str(err)[:180]}")


@app.get("/api/opportunities")
async def combined_opportunities(risk_usdt: float = RISK_USDT_DEFAULT,
                                 markets: int = 10, limit: int = 20):
    """Combine independent spot/futures multi-timeframe signals with sampled large-trade flow."""
    if risk_usdt <= 0 or risk_usdt > 15:
        raise HTTPException(400, "risk_usdt must be between 0 and 15 USDT")
    if markets < 5 or markets > 30:
        raise HTTPException(400, "markets must be between 5 and 30")
    if limit < 1 or limit > 50:
        raise HTTPException(400, "limit must be between 1 and 50")

    # Existing scanners independently analyze 15m/1h/4h candles for each market.
    # Run them concurrently, then enrich their technical results with public flow samples.
    try:
        futures_result, spot_result, flow_result = await asyncio.gather(
            signals(risk_usdt=risk_usdt, limit=limit),
            spot_signals(risk_usdt=risk_usdt, limit=limit),
            flow_hunter_scan(markets=markets, min_notional_usdt=1000,
                             trades_per_market=100, limit=100),
            return_exceptions=True,
        )
        sources = {
            "futures": futures_result,
            "spot": spot_result,
            "flow": flow_result,
        }
        source_errors = {
            name: {"type": type(value).__name__, "message": str(value)[:180]}
            for name, value in sources.items() if isinstance(value, Exception)
        }
        if isinstance(futures_result, Exception) and isinstance(spot_result, Exception):
            raise HTTPException(502, "Both spot and futures technical scanners failed.")

        flow_rows = {}
        if not isinstance(flow_result, Exception):
            for row in flow_result.get("ranked_candidates", []):
                flow_rows[row.get("asset", "").upper()] = row

        opportunities = []
        for market_type, result in (("futures", futures_result), ("spot", spot_result)):
            if isinstance(result, Exception):
                continue
            for signal in result.get("signals", []):
                base = str(signal.get("symbol", "")).split("/")[0].split(":")[0].upper()
                flow = flow_rows.get(base, {})
                market_flow = flow.get("futures_flow" if market_type == "futures" else "spot_flow") or {}
                flow_bias = market_flow.get("flow_bias", "not_available")
                flow_aligned = (
                    (signal.get("direction") == "LONG" and flow_bias == "buy_pressure_in_sample") or
                    (signal.get("direction") == "SHORT" and flow_bias == "sell_pressure_in_sample")
                )
                flow_conflict = (
                    (signal.get("direction") == "LONG" and flow_bias == "sell_pressure_in_sample") or
                    (signal.get("direction") == "SHORT" and flow_bias == "buy_pressure_in_sample")
                )
                technical_score = int(signal.get("score", 0))
                sampled_flow_score = int(flow.get("flow_score", 0)) if flow else None
                combined_score = technical_score
                if sampled_flow_score is not None:
                    combined_score = round(technical_score * 0.75 + sampled_flow_score * 0.25)
                    if flow_aligned:
                        combined_score = min(100, combined_score + 5)
                    elif flow_conflict:
                        combined_score = max(0, combined_score - 10)
                enriched = dict(signal)
                enriched.update({
                    "market_type": market_type,
                    "technical_score": technical_score,
                    "large_trade_flow": {
                        "bias": flow_bias,
                        "aligned_with_signal": flow_aligned,
                        "conflicts_with_signal": flow_conflict,
                        "sampled_flow_score": sampled_flow_score,
                        "large_buy_volume_usdt": market_flow.get("large_buy_volume_usdt"),
                        "large_sell_volume_usdt": market_flow.get("large_sell_volume_usdt"),
                        "sample_confidence": market_flow.get("sample_confidence", "not_available"),
                    },
                    "combined_score": combined_score,
                    "classification_fa": (
                        "تأیید تکنیکال و جریان معاملات هم‌جهت" if flow_aligned else
                        "تعارض جریان معاملات با جهت تحلیل؛ احتیاط" if flow_conflict else
                        "تحلیل تکنیکال؛ جریان معاملات تأیید کافی ندارد"
                    ),
                    "execution": "watch_only_no_order",
                })
                opportunities.append(enriched)

        opportunities.sort(key=lambda x: (
            x["combined_score"], x["technical_score"], x["turnover_24h_usdt"]
        ), reverse=True)
        return {
            "exchange": "LBank",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "engine": "multi_timeframe_cross_market_opportunities_v1",
            "timeframes": ["15m", "1h", "4h"],
            "markets": ["spot", "USDT-margined perpetual futures"],
            "risk_usdt_assumption": risk_usdt,
            "technical_scans": {
                "futures_considered": futures_result.get("liquid_markets_considered", 0) if not isinstance(futures_result, Exception) else 0,
                "spot_considered": spot_result.get("liquid_markets_considered", 0) if not isinstance(spot_result, Exception) else 0,
                "futures_candles_success": futures_result.get("candle_data_success", 0) if not isinstance(futures_result, Exception) else 0,
                "spot_candles_success": spot_result.get("candle_data_success", 0) if not isinstance(spot_result, Exception) else 0,
                "futures_signals": futures_result.get("signals_found", 0) if not isinstance(futures_result, Exception) else 0,
                "spot_signals": spot_result.get("signals_found", 0) if not isinstance(spot_result, Exception) else 0,
                "futures_rejection_reasons": futures_result.get("rejection_reasons", {}) if not isinstance(futures_result, Exception) else {},
                "spot_rejection_reasons": spot_result.get("rejection_reasons", {}) if not isinstance(spot_result, Exception) else {},
            },
            "flow_scan": {
                "markets_scanned": flow_result.get("markets_scanned", 0) if not isinstance(flow_result, Exception) else 0,
                "failures": flow_result.get("scan_failures", 0) if not isinstance(flow_result, Exception) else 0,
                "large_trade_threshold_usdt": flow_result.get("large_trade_threshold_usdt") if not isinstance(flow_result, Exception) else None,
            },
            "flow_observations": (
                flow_result.get("ranked_candidates", [])[:10]
                if not isinstance(flow_result, Exception) else []
            ),
            "flow_observations_note_fa": "این موارد فقط مشاهدات جریان معاملات نمونه‌شده‌اند؛ سیگنال ورود نیستند و ممکن است تأیید تکنیکال نداشته باشند.",
            "source_errors": source_errors,
            "opportunities_found": len(opportunities),
            "opportunities": opportunities[:limit],
            "method_fa": "تحلیل کندل‌های بسته‌شده ۱۵ دقیقه، ۱ ساعت و ۴ ساعت با EMA، RSI، ATR، شکست/بازپس‌گیری محدوده و تأیید حجم؛ سپس تطبیق با نمونه معاملات بزرگ اسپات یا فیوچرز.",
            "limitations_fa": [
                "جریان معاملات فقط نمونه‌ای از معاملات عمومی اخیر LBank است و هویت نهنگ‌ها را مشخص نمی‌کند.",
                "اگر داده جریان معاملات برای یک دارایی موجود نباشد، امتیاز تکنیکال بدون تأیید جریان نمایش داده می‌شود.",
                "حد ورود، حد ضرر و اهداف، سطوح تحلیلی بر پایه آخرین کندل بسته‌شده‌اند و ممکن است با قیمت زنده تفاوت داشته باشند.",
                "این خروجی توصیه قطعی یا سفارش معاملاتی نیست؛ سفارش خودکار ثبت نمی‌شود."
            ],
            "execution": "signals_only_no_automatic_orders",
        }
    except HTTPException:
        raise
    except Exception as err:
        raise HTTPException(502, f"Combined opportunity scan failed: {type(err).__name__}: {str(err)[:180]}")


async def fetch_recent_trades(session, category, symbol, limit=100):
    """Fetch public recent executions for spot or linear futures."""
    payload = {"category": category, "symbol": symbol, "limit": min(max(int(limit), 1), 100)}
    headers = {"Content-Type": "application/json", "ex-timestamp": str(time.time_ns())}
    async with session.post("https://openapi.lbank.com/api/v3/market/trades",
                            json=payload, headers=headers) as response:
        raw = await response.text()
        if response.status != 200:
            raise RuntimeError(f"LBank trades HTTP {response.status}: {raw[:200]}")
    body = json.loads(raw)
    if not isinstance(body, dict) or str(body.get("code")) != "200":
        raise RuntimeError(f"LBank trades API error: {raw[:200]}")
    data = body.get("data") or {}
    return data.get("list", []) if isinstance(data, dict) else data


@app.get("/api/whales")
async def whale_activity(category: str = "linear", symbol: str = "BTCUSDT",
                         min_notional_usdt: float = 10000, limit: int = 100):
    """Detect unusually large public prints; this does not identify wallet owners."""
    if category not in ("spot", "linear"):
        raise HTTPException(400, "category must be spot or linear")
    if min_notional_usdt < 100 or min_notional_usdt > 10000000:
        raise HTTPException(400, "min_notional_usdt must be between 100 and 10000000")
    if limit < 1 or limit > 100:
        raise HTTPException(400, "limit must be between 1 and 100")
    raw_symbol = symbol.strip()
    if not raw_symbol or len(raw_symbol) > 30 or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_" for ch in raw_symbol):
        raise HTTPException(400, "invalid symbol")
    normalized = raw_symbol.lower() if category == "spot" else raw_symbol.upper()
    timeout = aiohttp.ClientTimeout(total=15)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            rows = await fetch_recent_trades(session, category, normalized, limit)
        trades = []
        buy_total = sell_total = large_buy = large_sell = 0.0
        now_ms = int(time.time() * 1000)
        for row in rows:
            try:
                price = num(row.get("price"))
                qty = num(row.get("size"))
                notional = price * qty
                side = str(row.get("side", "")).upper()
                ts = int(float(row.get("ts", 0)))
                if price <= 0 or qty <= 0 or side not in ("BUY", "SELL"):
                    continue
                if side == "BUY":
                    buy_total += notional
                else:
                    sell_total += notional
                is_large = notional >= min_notional_usdt
                if is_large and side == "BUY":
                    large_buy += notional
                elif is_large and side == "SELL":
                    large_sell += notional
                trades.append({"side": side, "price": price, "quantity": qty,
                               "notional_usdt": round(notional, 2), "timestamp_ms": ts,
                               "age_seconds": max(0, round((now_ms-ts)/1000, 1)),
                               "large_trade": is_large})
            except (AttributeError, TypeError, ValueError):
                continue
        large = [t for t in trades if t["large_trade"]]
        trades.sort(key=lambda t: t["timestamp_ms"], reverse=True)
        return {
            "exchange": "LBank", "category": category, "symbol": normalized,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "source": "LBank public recent-trades API",
            "sampled_trades": len(trades), "large_trade_threshold_usdt": min_notional_usdt,
            "large_trade_count": len(large),
            "large_buy_count": sum(1 for t in large if t["side"] == "BUY"),
            "large_sell_count": sum(1 for t in large if t["side"] == "SELL"),
            "large_buy_volume_usdt": round(large_buy, 2),
            "large_sell_volume_usdt": round(large_sell, 2),
            "all_buy_volume_usdt": round(buy_total, 2),
            "all_sell_volume_usdt": round(sell_total, 2),
            "large_trade_net_flow_usdt": round(large_buy-large_sell, 2),
            "large_trades": [t for t in trades if t["large_trade"]][:30],
            "note": "این داده فقط معاملات بزرگِ قابل مشاهده در LBank را نشان می‌دهد؛ هویت یا کیف پول نهنگ مشخص نمی‌شود و کل جریان بازار را پوشش نمی‌دهد."
        }
    except Exception as err:
        raise HTTPException(502, f"LBank recent trades unavailable: {type(err).__name__}: {str(err)[:180]}")


@app.get("/api/whales/scan")
async def scan_large_trade_flows(category: str = "both", min_notional_usdt: float = 1000,
                                 markets: int = 25, trades_per_market: int = 100,
                                 limit: int = 30):
    """Rank large public trade flow across liquid LBank spot and/or linear markets."""
    if category not in ("spot", "linear", "both"):
        raise HTTPException(400, "category must be spot, linear or both")
    if min_notional_usdt < 100 or min_notional_usdt > 10000000:
        raise HTTPException(400, "min_notional_usdt must be between 100 and 10000000")
    if markets < 1 or markets > 60:
        raise HTTPException(400, "markets must be between 1 and 60")
    if trades_per_market < 1 or trades_per_market > 100:
        raise HTTPException(400, "trades_per_market must be between 1 and 100")
    if limit < 1 or limit > 100:
        raise HTTPException(400, "limit must be between 1 and 100")

    timeout = aiohttp.ClientTimeout(total=35)
    output, failures = [], []
    semaphore = asyncio.Semaphore(4)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            market_jobs = []
            if category in ("spot", "both"):
                spot_rows = await fetch_spot_tickers(session)
                for item in spot_rows[:markets]:
                    market_jobs.append(("spot", item["symbol"], item["normalized_symbol"], item["turnover24"]))
            if category in ("linear", "both"):
                ex = await get_exchange()
                all_markets = ex.markets or {}
                tickers = await fetch_linear_tickers(session)
                futures_rows = []
                for ccxt_symbol, market in all_markets.items():
                    if not market.get("swap") or market.get("quote") != "USDT" or not market.get("active", True):
                        continue
                    ticker = tickers.get(f"{market['base']}/USDT:USDT") or {}
                    turnover = num(ticker.get("quoteVolume"))
                    if num(ticker.get("last")) > 0 and turnover >= MIN_TURNOVER_USDT:
                        futures_rows.append((turnover, ccxt_symbol, market))
                futures_rows.sort(reverse=True, key=lambda x: x[0])
                for turnover, ccxt_symbol, market in futures_rows[:markets]:
                    symbol = f"{market['base']}{market['quote']}".upper()
                    market_jobs.append(("linear", symbol, ccxt_symbol, turnover))

            async def inspect_market(job):
                cat, api_symbol, display_symbol, turnover = job
                async with semaphore:
                    try:
                        rows = await fetch_recent_trades(session, cat, api_symbol, trades_per_market)
                        buy_total = sell_total = large_buy = large_sell = 0.0
                        large_count = buy_count = sell_count = 0
                        latest_age = None
                        for row in rows:
                            price, qty = num(row.get("price")), num(row.get("size"))
                            side = str(row.get("side", "")).upper()
                            if price <= 0 or qty <= 0 or side not in ("BUY", "SELL"):
                                continue
                            value = price * qty
                            if side == "BUY":
                                buy_total += value
                            else:
                                sell_total += value
                            if value >= min_notional_usdt:
                                large_count += 1
                                if side == "BUY":
                                    large_buy += value
                                    buy_count += 1
                                else:
                                    large_sell += value
                                    sell_count += 1
                            ts = int(num(row.get("ts")))
                            age = max(0, round((time.time() * 1000 - ts) / 1000, 1)) if ts else None
                            if age is not None:
                                latest_age = age if latest_age is None else min(latest_age, age)
                        large_gross = large_buy + large_sell
                        large_net = large_buy - large_sell
                        flow_ratio = (large_net / large_gross) if large_gross > 0 else 0.0
                        sample_gross = buy_total + sell_total
                        sample_ratio = ((buy_total - sell_total) / sample_gross) if sample_gross > 0 else 0.0
                        if large_count >= 3 and flow_ratio >= 0.15:
                            flow_bias = "buy_pressure_in_sample"
                        elif large_count >= 3 and flow_ratio <= -0.15:
                            flow_bias = "sell_pressure_in_sample"
                        else:
                            flow_bias = "mixed_or_insufficient_sample"
                        confidence = "low" if large_count < 3 else ("medium" if large_count < 10 else "higher_sample_size")
                        # Do not award a meaningful strength score to fewer than 3 large prints.
                        # A single trade can create a misleading +/-100% imbalance.
                        strength = (min(100.0, abs(flow_ratio) * 100.0) * min(1.0, large_count / 10.0)
                                    if large_count >= 3 else 0.0)
                        asset_info = classify_market_asset(display_symbol)
                        return {
                            "category": cat, "symbol": display_symbol,
                            **asset_info,
                            "sampled_trades": len(rows), "turnover_24h_usdt": round(turnover, 2),
                            "large_trade_count": large_count, "large_buy_count": buy_count,
                            "large_sell_count": sell_count,
                            "large_buy_volume_usdt": round(large_buy, 2),
                            "large_sell_volume_usdt": round(large_sell, 2),
                            "large_trade_net_flow_usdt": round(large_net, 2),
                            "large_flow_imbalance_pct": round(flow_ratio * 100, 2),
                            "sample_buy_sell_imbalance_pct": round(sample_ratio * 100, 2),
                            "flow_bias": flow_bias, "sample_confidence": confidence,
                            "flow_strength_score": round(strength, 1),
                            "all_buy_volume_usdt": round(buy_total, 2),
                            "all_sell_volume_usdt": round(sell_total, 2),
                            "latest_trade_age_seconds": latest_age,
                        }, None
                    except Exception as err:
                        return None, {"category": cat, "symbol": display_symbol,
                                      "error": type(err).__name__, "message": str(err)[:160]}

            results = await asyncio.gather(*(inspect_market(job) for job in market_jobs))
        for item, failure in results:
            if item:
                output.append(item)
            if failure:
                failures.append(failure)
        # Keep possible stock/commodity-linked tickers visible but below ordinary crypto candidates.
        output.sort(key=lambda x: (x["standard_crypto_candidate"], x["flow_strength_score"],
                                   x["large_trade_count"], x["large_trade_net_flow_usdt"]), reverse=True)
        asset_review_count = sum(1 for x in output if not x["standard_crypto_candidate"])
        return {
            "exchange": "LBank", "generated_at": datetime.now(timezone.utc).isoformat(),
            "category": category, "source": "LBank public recent-trades API",
            "markets_requested_per_category": markets, "markets_scanned": len(output),
            "market_scan_failures": len(failures), "failure_samples": failures[:10],
            "large_trade_threshold_usdt": min_notional_usdt,
            "trades_sampled_per_market": trades_per_market,
            "ranked_by": "asset_scope_then_confidence_filtered_normalized_large_flow_strength",
            "markets_requiring_asset_review": asset_review_count,
            "markets": output[:limit],
            "note": "جریان معاملات بزرگِ قابل مشاهده در نمونه اخیر هر بازار است؛ کیف پول یا هویت نهنگ مشخص نمی‌شود و این نمونه کل جریان بازار نیست. رتبه‌بندی به‌تنهایی سیگنال خرید یا فروش نیست."
        }
    except Exception as err:
        raise HTTPException(502, f"LBank multi-market whale scan unavailable: {type(err).__name__}: {str(err)[:180]}")


# Public RSS news context. Headlines are context only, never standalone trade signals.
NEWS_FEEDS = [
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("Cointelegraph", "https://cointelegraph.com/rss"),
    ("The Block", "https://www.theblock.co/rss.xml"),
    ("Bitcoin.com News", "https://news.bitcoin.com/feed/"),
    ("Ethereum Foundation", "https://blog.ethereum.org/feed.xml"),
    ("The Defiant", "https://thedefiant.io/feed"),
    ("Decrypt", "https://decrypt.co/feed"),
    ("CryptoSlate", "https://cryptoslate.com/feed/"),
    ("Bitcoin Magazine", "https://bitcoinmagazine.com/feed"),
    ("SEC", "https://www.sec.gov/news/pressreleases.rss"),
]
NEWS_CACHE = {}
NEWS_CACHE_TTL = 300
NEWS_ALIASES = {
    "CRO": ["CRO", "Cronos", "Crypto.com"],
    "BTC": ["BTC", "Bitcoin"],
    "ETH": ["ETH", "Ethereum"],
    "SOL": ["SOL", "Solana"],
    "XRP": ["XRP", "Ripple"],
    "ADA": ["ADA", "Cardano"],
    "DOGE": ["DOGE", "Dogecoin"],
    "BNB": ["BNB", "Binance Coin"],
    "AVAX": ["AVAX", "Avalanche"],
    "LINK": ["LINK", "Chainlink"],
    "HYPE": ["HYPE", "Hyperliquid"],
    "ZEC": ["ZEC", "Zcash"],
}
NEWS_POSITIVE_TERMS = (
    "approval", "approved", "partnership", "合作", "launch", "launched", "listing",
    "listed", "integration", "integrates", "upgrade", "upgraded", "adoption",
    "inflow", "surge", "突破", "افزایش", "همکاری", "عرضه", "ارتقا", "پذیرش",
)
NEWS_NEGATIVE_TERMS = (
    "hack", "hacked", "exploit", "lawsuit", "sued", "ban", "banned", "delist",
    "delisted", "outage", "breach", "investigation", "fraud", "scam", "漏洞",
    "هک", "تحریم", "ممنوعیت", "شکایت", "کلاهبرداری", "حمله",
)


def _xml_child_text(element, suffix):
    for child in list(element):
        if str(child.tag).lower().endswith(suffix.lower()):
            value = child.text or child.attrib.get("href") or ""
            return str(value).strip()
    return ""


def _clean_news_text(value):
    value = html.unescape(str(value or ""))
    value = re.sub(r"<[^>]*>", " ", value)
    return re.sub(r"\s+", " ", value).strip()


class _ArticleTextParser(HTMLParser):
    """Extract article paragraphs while skipping navigation and executable content."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.article_depth = 0
        self.skip_depth = 0
        self.paragraph_depth = 0
        self.current = []
        self.article_paragraphs = []
        self.fallback_paragraphs = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in ("script", "style", "nav", "footer", "header", "aside", "noscript", "svg"):
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        if tag == "article":
            self.article_depth += 1
        if tag == "p":
            self.paragraph_depth += 1
            self.current = []

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in ("script", "style", "nav", "footer", "header", "aside", "noscript", "svg") and self.skip_depth:
            self.skip_depth -= 1
            return
        if self.skip_depth:
            return
        if tag == "p" and self.paragraph_depth:
            paragraph = re.sub(r"\s+", " ", " ".join(self.current)).strip()
            if len(paragraph) > 35:
                (self.article_paragraphs if self.article_depth else self.fallback_paragraphs).append(paragraph)
            self.paragraph_depth -= 1
            self.current = []
        elif tag == "article" and self.article_depth:
            self.article_depth -= 1

    def handle_data(self, data):
        if not self.skip_depth and self.paragraph_depth:
            self.current.append(data)

    def get_text(self):
        article_text = "\n\n".join(self.article_paragraphs)
        fallback_text = "\n\n".join(self.fallback_paragraphs)
        selected = article_text if len(article_text) >= 300 else fallback_text
        return selected[:12000]


def _jsonld_article_bodies(value):
    """Collect articleBody fields from JSON-LD without treating generic metadata as article text."""
    found = []
    if isinstance(value, dict):
        body = value.get("articleBody")
        if isinstance(body, str) and len(body.strip()) >= 300:
            found.append(_clean_news_text(body))
        for child in value.values():
            found.extend(_jsonld_article_bodies(child))
    elif isinstance(value, list):
        for child in value:
            found.extend(_jsonld_article_bodies(child))
    return found


def _extract_jsonld_article_text(raw):
    """Read structured Article/NewsArticle articleBody blocks when publisher markup omits paragraphs."""
    candidates = []
    for match in re.finditer(
        r'<script\b[^>]*type="application/ld\+json"[^>]*>(.*?)</script\s*>',
        raw[:1500000], flags=re.IGNORECASE | re.DOTALL,
    ):
        payload = match.group(1).strip()
        if not payload:
            continue
        try:
            candidates.extend(_jsonld_article_bodies(json.loads(payload)))
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
    candidates = [text for text in candidates if len(text) >= 300]
    if not candidates:
        return ""
    return max(candidates, key=len)[:12000]


async def _fetch_full_article_text(session, url):
    """Fetch article text using JSON-LD articleBody first, then visible article paragraphs."""
    try:
        parsed = urlparse(str(url or ""))
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return ""
        host = parsed.hostname.lower().rstrip(".")
        if host in ("localhost", "127.0.0.1", "::1") or not re.fullmatch(r"[a-z0-9.-]+", host):
            return ""
        timeout = aiohttp.ClientTimeout(total=10, connect=3)
        async with session.get(
            url,
            headers={"User-Agent": "Mozilla/5.0 (compatible; AI-Crypto-Hunter/1.0)"},
            timeout=timeout,
            allow_redirects=False,
        ) as response:
            if response.status != 200 or "html" not in response.headers.get("Content-Type", "").lower():
                return ""
            raw = await response.text(errors="ignore")
        structured = _extract_jsonld_article_text(raw)
        if len(structured) >= 300:
            return structured
        parser = _ArticleTextParser()
        parser.feed(raw[:1500000])
        visible = parser.get_text()
        return visible if len(visible) >= len(structured) else structured
    except Exception:
        return ""


NEWS_TRANSLATION_CACHE = {}
NEWS_TRANSLATION_CACHE_TTL = 86400
NEWS_TRANSLATION_SEMAPHORE = asyncio.Semaphore(2)
ARTICLE_FETCH_SEMAPHORE = asyncio.Semaphore(3)


def _translation_chunks(value, max_chars=1000):
    remaining = value.strip()
    chunks = []
    while remaining:
        if len(remaining) <= max_chars:
            chunks.append(remaining)
            break
        cut = max(remaining.rfind(". ", 0, max_chars), remaining.rfind("! ", 0, max_chars),
                  remaining.rfind("? ", 0, max_chars), remaining.rfind(" ", 0, max_chars))
        if cut < int(max_chars * 0.6):
            cut = max_chars
        chunks.append(remaining[:cut].strip())
        remaining = remaining[cut:].strip()
    return chunks


async def _translate_news_text_fa(value, session):
    text_value = _clean_news_text(value)
    if not text_value:
        return ""
    # Only skip translation when text is already predominantly Persian.
    persian_chars = len(re.findall(r"[\u0600-\u06FF]", text_value))
    if persian_chars >= max(8, int(len(text_value) * 0.55)):
        return text_value

    def translation_quality(original, translated):
        if not original:
            return True
        persian_count = len(re.findall(r"[\u0600-\u06FF]", translated or ""))
        return bool(translated) and translated.strip() != original.strip() and len(translated) >= int(len(original) * 0.5) and persian_count >= max(4, int(len(translated) * 0.16))

    async def translate_with_mymemory(value):
        # MyMemory accepts short requests; split long paragraphs to avoid silent truncation.
        pieces = _translation_chunks(value, max_chars=300)
        async def translate_piece(piece):
            try:
                async with NEWS_TRANSLATION_SEMAPHORE:
                    async with session.get(
                        "https://api.mymemory.translated.net/get",
                        params={"q": piece, "langpair": "en|fa"},
                        timeout=aiohttp.ClientTimeout(total=18, connect=6),
                        headers={"User-Agent": "Mozilla/5.0 (compatible; AI-Crypto-Hunter/1.0)", "Accept": "application/json"},
                    ) as response:
                        if response.status != 200:
                            return ""
                        payload = await response.json(content_type=None)
                result = html.unescape(str((payload.get("responseData") or {}).get("translatedText") or "")).strip()
                return result if translation_quality(piece, result) else ""
            except Exception:
                return ""
        results = await asyncio.gather(*(translate_piece(piece) for piece in pieces))
        if not results or any(not item for item in results):
            return ""
        return "\\n\\n".join(results).strip()

    async def translate_chunk(chunk):
        cached = NEWS_TRANSLATION_CACHE.get(chunk)
        now = time.time()
        if cached and now - cached[0] < NEWS_TRANSLATION_CACHE_TTL:
            return cached[1]
        url = "https://translate.googleapis.com/translate_a/single"
        translated = ""
        try:
            async with NEWS_TRANSLATION_SEMAPHORE:
                async with session.get(
                    url, params={"client": "gtx", "sl": "en", "tl": "fa", "dt": "t", "q": chunk},
                    headers={"User-Agent": "Mozilla/5.0 (compatible; AI-Crypto-Hunter/1.0)", "Accept": "application/json"},
                    timeout=aiohttp.ClientTimeout(total=18, connect=6),
                ) as response:
                    response.raise_for_status()
                    payload = await response.json(content_type=None)
            translated = "".join(
                str(part[0]) for part in (payload[0] or [])
                if isinstance(part, list) and part and part[0]
            ).strip()
        except Exception:
            translated = ""

        # A non-empty provider response can still be mostly untranslated English.
        # Retry weak chunks through a second independent translation provider.
        if not translation_quality(chunk, translated):
            fallback = await translate_with_mymemory(chunk)
            if translation_quality(chunk, fallback):
                translated = fallback
        if translated:
            NEWS_TRANSLATION_CACHE[chunk] = (now, translated)
            return translated
        return chunk

    chunks = _translation_chunks(text_value)
    translated_chunks = await asyncio.gather(*(translate_chunk(chunk) for chunk in chunks))
    return "\n\n".join(translated_chunks).strip()


async def _translate_news_items(items):
    if not items:
        return items
    timeout = aiohttp.ClientTimeout(total=35, connect=8)
    async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
        async def translate_item(item):
            original_title = item.get("title", "")
            original_summary = item.get("summary") or item.get("description", "")
            original_article = item.get("article_text") or ""
            if len(original_article) < 500 and item.get("url") and item.get("_fetch_full_article", True):
                async with ARTICLE_FETCH_SEMAPHORE:
                    fetched = await _fetch_full_article_text(session, item.get("url"))
                if len(fetched) > len(original_article):
                    original_article = fetched
            title_fa, summary_fa, article_fa = await asyncio.gather(
                _translate_news_text_fa(original_title, session),
                _translate_news_text_fa(original_summary, session),
                _translate_news_text_fa(original_article, session) if original_article else asyncio.sleep(0, result=""),
            )

            def translated_ok(original, translated):
                if not original:
                    return True
                persian_chars = len(re.findall(r"[\u0600-\u06FF]", translated or ""))
                return bool(translated) and len(translated) >= int(len(original) * 0.5) and persian_chars >= max(4, int(len(translated) * 0.16))

            article_ok = bool(original_article) and translated_ok(original_article, article_fa)
            article_status = "translated" if article_ok else ("partial_or_unavailable" if original_article else "summary_only")
            return {
                **item,
                "title_original": original_title,
                "summary_original": original_summary,
                "description_original": original_summary,
                "article_text_original": original_article,
                "title": title_fa,
                "summary": summary_fa,
                "description": summary_fa,
                "title_fa": title_fa,
                "summary_fa": summary_fa,
                "description_fa": summary_fa,
                "article_text_fa": article_fa,
                "article_translation_status": article_status,
                "translation_status": "translated" if translated_ok(original_title, title_fa) and translated_ok(original_summary, summary_fa) and (article_ok or not original_article) else "partial_or_unavailable",
            }
        return await asyncio.gather(*(translate_item({**item, "_fetch_full_article": index < 5}) for index, item in enumerate(items)))



def _parse_news_time(value):
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    except Exception:
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).isoformat()
        except Exception:
            return None


NEWS_RELEVANCE_TERMS = (
    "bitcoin", "btc", "ethereum", "ether", "eth", "crypto", "cryptocurrency",
    "blockchain", "altcoin", "stablecoin", "defi", "nft", "web3", "solana",
    "xrp", "ripple", "dogecoin", "doge", "shiba inu", "pepe token", "memecoin",
    "token", "coinbase", "binance", "lbank", "uniswap", "etf", "mining",
    "wallet", "on-chain", "onchain", "smart contract", "layer 2", "layer-2",
)


def _news_relevance_score(text):
    """Transparent keyword relevance gate for market-wide crypto news; not an AI classifier."""
    value = str(text or "").lower()
    return sum(1 for term in NEWS_RELEVANCE_TERMS if term in value)


def _news_category(text):
    t = text.lower()
    if any(x in t for x in ("listing", "listed on", "delisting", "delisted", "فهرست", "لیست")):
        return "listing"
    if any(x in t for x in ("partnership", "partnered", "collaboration", "همکاری", "مشارکت")):
        return "partnership"
    if any(x in t for x in ("upgrade", "hard fork", "mainnet", "testnet", "ارتقا", "شبکه اصلی")):
        return "upgrade"
    if any(x in t for x in ("sec ", "regulation", "regulator", "lawsuit", "court", "قانون", "دادگاه", "مقررات")):
        return "regulatory"
    if any(x in t for x in ("hack", "exploit", "breach", "stolen", "هک", "سرقت")):
        return "security"
    if any(x in t for x in ("fed ", "federal reserve", "inflation", "interest rate", "tariff", "نرخ بهره", "تورم")):
        return "macro"
    return "other"


def _news_sentiment(text):
    t = text.lower()
    positive = sum(1 for word in NEWS_POSITIVE_TERMS if word in t)
    negative = sum(1 for word in NEWS_NEGATIVE_TERMS if word in t)
    if positive == 0 and negative == 0:
        return "unclassified", 0, "low"
    raw = positive - negative
    score = max(-8, min(8, raw * 3))
    label = "positive_hint" if raw > 0 else ("negative_hint" if raw < 0 else "mixed")
    confidence = "medium" if positive + negative >= 2 else "low"
    return label, score, confidence


async def _fetch_news_feed(session, source, url):
    async with session.get(url, headers={"User-Agent": "AI-Crypto-Hunter/1.0 RSS reader"}) as response:
        raw = await response.text()
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}")
    root = ET.fromstring(raw)
    elements = [node for node in root.iter() if str(node.tag).lower().endswith(("item", "entry"))]
    items = []
    for node in elements[:40]:
        title = _clean_news_text(_xml_child_text(node, "title"))
        rss_full_content = _xml_child_text(node, "encoded") or _xml_child_text(node, "content")
        description_raw = _xml_child_text(node, "description") or _xml_child_text(node, "summary") or rss_full_content
        description = _clean_news_text(description_raw)
        article_text = _clean_news_text(rss_full_content) if rss_full_content else ""
        link = _xml_child_text(node, "link")
        if not link:
            for child in list(node):
                if str(child.tag).lower().endswith("link") and child.attrib.get("href"):
                    link = child.attrib["href"]
                    break
        published = (_xml_child_text(node, "pubdate") or _xml_child_text(node, "published")
                     or _xml_child_text(node, "updated") or _xml_child_text(node, "date"))
        if title:
            items.append({"title": title[:350], "summary": description[:3000], "article_text": article_text[:12000], "url": link,
                          "published_at": _parse_news_time(published), "source": source})
    return items


@app.get("/api/news")
async def crypto_news(symbol: str = "BTC", hours: int = 72, limit: int = 20):
    """Fetch recent public crypto headlines and score asset relevance as cautious context."""
    symbol = symbol.strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{2,15}", symbol):
        raise HTTPException(400, "symbol must contain 2-15 letters or numbers")
    if hours < 1 or hours > 168:
        raise HTTPException(400, "hours must be between 1 and 168")
    if limit < 1 or limit > 50:
        raise HTTPException(400, "limit must be between 1 and 50")

    cache_key = (symbol, hours, limit)
    cached = NEWS_CACHE.get(cache_key)
    now = time.time()
    if cached and now - cached[0] < NEWS_CACHE_TTL:
        result = dict(cached[1])
        result["cache_hit"] = True
        return result

    all_market_news = symbol in ("ALL", "MARKET", "CRYPTO")
    aliases = [] if all_market_news else NEWS_ALIASES.get(symbol, [symbol])
    patterns = [re.compile(r"(?<![A-Z0-9])" + re.escape(term) + r"(?![A-Z0-9])", re.IGNORECASE)
                if term.isascii() and term.isalnum() else re.compile(re.escape(term), re.IGNORECASE)
                for term in aliases]
    timeout = aiohttp.ClientTimeout(total=15, connect=6)
    feed_errors, raw_items = [], []
    async with aiohttp.ClientSession(timeout=timeout) as session:
        results = await asyncio.gather(
            *(_fetch_news_feed(session, source, url) for source, url in NEWS_FEEDS),
            return_exceptions=True,
        )
    for (source, _), result in zip(NEWS_FEEDS, results):
        if isinstance(result, Exception):
            feed_errors.append({"source": source, "error": type(result).__name__, "message": str(result)[:140]})
        else:
            raw_items.extend(result)

    cutoff = datetime.now(timezone.utc).timestamp() - hours * 3600
    matched, seen = [], set()
    for item in raw_items:
        searchable = _news_item_search_text(item)
        relevance_score = _news_relevance_score(searchable)
        if all_market_news and relevance_score == 0:
            continue
        if patterns and not any(pattern.search(searchable) for pattern in patterns):
            continue
        published = item["published_at"]
        if published:
            try:
                if datetime.fromisoformat(published).timestamp() < cutoff:
                    continue
            except ValueError:
                pass
        key = re.sub(r"\W+", "", item["title"].lower())
        if key in seen:
            continue
        seen.add(key)
        category = _news_category(searchable)
        sentiment, impact, confidence = _news_sentiment(searchable)
        if category == "security" and sentiment == "unclassified":
            sentiment, impact, confidence = "negative_hint", -5, "low"
        matched.append({
            **item,
            "asset": symbol,
            "category": category,
            "sentiment_hint": sentiment,
            "news_context_score": impact,
            "classification_confidence": confidence,
            "news_relevance_score": relevance_score,
            "is_verified_fact": False,
        })
    matched.sort(key=lambda x: x["published_at"] or "", reverse=True)
    translated_news = await _translate_news_items(matched[:limit])
    response = {
        "exchange": "multi_source_public_rss",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "symbol": symbol, "hours": hours,
        "sources_configured": [name for name, _ in NEWS_FEEDS],
        "sources_succeeded": len(NEWS_FEEDS) - len(feed_errors),
        "source_errors": feed_errors,
        "news_found": len(matched),
        "news": translated_news,
        "scoring_policy": {
            "maximum_context_points": 8,
            "headline_alone_never_creates_trade_signal": True,
            "sentiment_method": "keyword heuristic; not AI fact verification",
            "relevance_method": "crypto-keyword relevance gate for market-wide feed; not AI classification",
            "must_confirm_with": ["price and volume", "multi_timeframe technical structure", "liquidity and spread"],
        },
        "note": "این امتیاز فقط سرنخ خبریِ مبتنی بر کلیدواژه است؛ صحت خبر، اثر واقعی بر قیمت و مثبت یا منفی بودن قطعی را تضمین نمی‌کند. خبر به‌تنهایی سیگنال خرید یا فروش نمی‌سازد."
    }
    NEWS_CACHE[cache_key] = (now, response)
    return response



async def attach_news_context(signals):
    """Add bounded RSS context to technically qualified signals; news never creates a signal."""
    if not signals:
        return signals
    semaphore = asyncio.Semaphore(2)

    async def enrich(signal):
        symbol = str(signal.get("symbol", "")).split("/")[0].split(":")[0].upper()
        async with semaphore:
            try:
                news = await crypto_news(symbol=symbol, hours=72, limit=5)
                entries = news.get("news", [])
                impact = sum(int(num(item.get("news_context_score"))) for item in entries[:3])
                impact = max(-8, min(8, impact))
                signal["technical_score"] = int(signal.get("score", 0))
                signal["news_context_score"] = impact
                signal["combined_score"] = max(0, min(100, signal["technical_score"] + impact))
                signal["news_headlines"] = [
                    {"title": item.get("title_fa") or item.get("title"),
                     "summary": item.get("summary_fa") or item.get("summary"),
                     "source": item.get("source"),
                     "published_at": item.get("published_at"), "url": item.get("url"),
                     "translation_status": item.get("translation_status"),
                     "sentiment_hint": item.get("sentiment_hint")}
                    for item in entries[:3]
                ]
                signal["news_sources_succeeded"] = news.get("sources_succeeded", 0)
                signal["news_status"] = "matched_headlines" if entries else "no_matching_headlines"
            except Exception as err:
                signal["technical_score"] = int(signal.get("score", 0))
                signal["news_context_score"] = 0
                signal["combined_score"] = signal["technical_score"]
                signal["news_headlines"] = []
                signal["news_status"] = "temporarily_unavailable"
                signal["news_error"] = type(err).__name__
        signal["score"] = signal["combined_score"]
        return signal

    # Limit RSS work to the strongest technically qualified candidates.
    enriched = await asyncio.gather(*(enrich(item) for item in signals[:10]))
    return list(enriched) + signals[10:]


# Market-wide catalyst radar: one feed fetch, then cautious asset matching across LBank listings.
RADAR_CACHE = {}
RADAR_CACHE_TTL = 180
RADAR_EXCLUDED_TICKERS = {
    "ONE", "LINK", "GAS", "CAT", "HOT", "ACE", "S", "X", "A", "B", "C",
    "AI", "ON", "IN", "OR", "AND", "THE", "US", "SEC", "ETF", "CEO",
}
RADAR_ASSET_NAMES = {
    **NEWS_ALIASES,
    "TRX": ["TRX", "Tron", "TRON"],
    "DOT": ["DOT", "Polkadot"],
    "LTC": ["LTC", "Litecoin"],
    "BCH": ["BCH", "Bitcoin Cash"],
    "TON": ["TON", "Toncoin", "The Open Network"],
    "SUI": ["SUI", "Sui Network"],
    "SHIB": ["SHIB", "Shiba Inu"],
    "PEPE": ["PEPE", "Pepe token"],
    "UNI": ["UNI", "Uniswap"],
    "NEAR": ["NEAR", "NEAR Protocol"],
    "ATOM": ["ATOM", "Cosmos"],
    "FIL": ["FIL", "Filecoin"],
    "APT": ["APT", "Aptos"],
    "ARB": ["ARB", "Arbitrum"],
    "OP": ["OP", "Optimism"],
    "POL": ["POL", "Polygon"],
    "MATIC": ["MATIC", "Polygon"],
    "XLM": ["XLM", "Stellar"],
    "HBAR": ["HBAR", "Hedera"],
    "ICP": ["ICP", "Internet Computer"],
    "ETC": ["ETC", "Ethereum Classic"],
    "INJ": ["INJ", "Injective"],
    "WIF": ["WIF", "dogwifhat"],
    "BONK": ["BONK", "Bonk"],
    "FLOKI": ["FLOKI", "Floki"],
    "CRO": ["CRO", "Cronos", "Crypto.com"],
}
RADAR_FIGURES = {
    "Elon Musk": ["elon musk", "@elonmusk"],
    "Donald Trump": ["donald trump", "@realDonaldTrump"],
    "CZ": ["changpeng zhao", "cz binance", "@cz_binance"],
    "Vitalik Buterin": ["vitalik buterin", "@vitalikbuterin"],
}

def _news_item_search_text(item):
    """Build matching text while removing RSS publisher and syndication boilerplate."""
    title = str(item.get("title") or "")
    summary = str(item.get("summary") or "")
    source = str(item.get("source") or "")

    # Publisher names in RSS summaries are metadata, not asset mentions.
    if source:
        summary = re.sub(re.escape(source), " ", summary, flags=re.IGNORECASE)

    # Bitcoin Magazine appends a repeated headline and attribution footer;
    # neither should create extra asset matches.
    summary = re.sub(
        r"(?is)\bthis post\b.*?\bfirst appeared on\b.*$",
        " ",
        summary,
    )
    summary = re.sub(
        r"(?is)\bread the full story on\b.*$",
        " ",
        summary,
    )
    if title:
        summary = re.sub(re.escape(title), " ", summary, flags=re.IGNORECASE)

    return (title + " " + summary).strip()


def _radar_patterns():
    # Curated names match in natural prose; raw exchange tickers require an
    # explicit marker/pair notation to avoid matching ordinary words.
    patterns = {}
    for symbol, aliases in RADAR_ASSET_NAMES.items():
        if symbol in RADAR_EXCLUDED_TICKERS:
            continue
        compiled = []
        for alias in aliases:
            alias = str(alias).strip()
            if len(alias) < 3:
                continue
            compiled.append(re.compile(
                r"(?<![A-Z0-9])" + re.escape(alias) + r"(?![A-Z0-9])",
                re.IGNORECASE
            ))
        if compiled:
            patterns[symbol] = compiled

    # Dynamic LBank tickers are accepted only as $TICKER, TICKER/USDT,
    # TICKER-USDT, or TICKERUSDT.
    try:
        ex = exchange
        if ex and ex.markets:
            for market in ex.markets.values():
                base = str(market.get("base") or "").upper()
                if len(base) < 4 or base in RADAR_EXCLUDED_TICKERS or base in patterns:
                    continue
                ticker_pattern = re.compile(
                    r"(?<![A-Z0-9])(?:\$" + re.escape(base)
                    + r"|" + re.escape(base) + r"\s*(?:/|-)\s*USDT"
                    + r"|" + re.escape(base) + r"USDT)(?![A-Z0-9])",
                    re.IGNORECASE
                )
                patterns[base] = [ticker_pattern]
    except Exception:
        pass
    return patterns

def _radar_figure_mentions(text):
    lower = text.lower()
    found = []
    for figure, aliases in RADAR_FIGURES.items():
        if any(alias.lower() in lower for alias in aliases):
            found.append(figure)
    return found

def _radar_persian_category(category):
    return {
        "listing": "لیست‌شدن یا حذف از صرافی",
        "partnership": "همکاری یا مشارکت",
        "upgrade": "ارتقای شبکه یا محصول",
        "regulatory": "خبر حقوقی یا مقرراتی",
        "security": "هک یا رخداد امنیتی",
        "macro": "خبر اقتصاد کلان",
        "other": "سایر رویدادها",
    }.get(category, "سایر رویدادها")



async def _radar_confirm_one_market(session, base, category):
    """Check closed 15m candle volume/price and recent public trade flow for one LBank market."""
    # LBank spot pairs use BASE_quote format (e.g. btc_usdt); linear uses BASEUSDT.
    symbol = f"{base}_usdt" if category == "spot" else f"{base}USDT"
    candle_task = fetch_lbank_ohlcv(session, symbol, category, "15m", limit=60)
    trade_task = fetch_recent_trades(session, category, symbol, limit=100)
    candles, rows = await asyncio.gather(candle_task, trade_task)

    # Ignore the still-forming candle.
    if len(candles) < 22:
        raise RuntimeError("insufficient_15m_candles")
    closed = candles[:-1]
    latest = closed[-1]
    prior_volumes = [num(x[5]) for x in closed[-21:-1]]
    avg_volume = sum(prior_volumes) / len(prior_volumes) if prior_volumes else 0
    volume_ratio = num(latest[5]) / avg_volume if avg_volume > 0 else 0
    price_change_pct = ((latest[4] / latest[1]) - 1) * 100 if latest[1] > 0 else 0

    buy_large = sell_large = 0.0
    large_count = 0
    for row in rows:
        price, qty = num(row.get("price")), num(row.get("size"))
        side = str(row.get("side", "")).upper()
        value = price * qty
        if price <= 0 or qty <= 0 or side not in ("BUY", "SELL"):
            continue
        if value >= 1000:
            large_count += 1
            if side == "BUY":
                buy_large += value
            else:
                sell_large += value

    gross = buy_large + sell_large
    imbalance = ((buy_large - sell_large) / gross * 100) if gross > 0 else 0
    flow = "buy" if large_count >= 3 and imbalance >= 15 else (
        "sell" if large_count >= 3 and imbalance <= -15 else "mixed_or_insufficient"
    )
    direction = "up" if price_change_pct > 0 else ("down" if price_change_pct < 0 else "flat")
    volume_confirmed = volume_ratio >= 1.5
    aligned = (flow == "buy" and direction == "up") or (flow == "sell" and direction == "down")
    money_confirmed = volume_confirmed and aligned
    return {
        "category": category,
        "symbol": f"{base}/USDT",
        "price_change_15m_pct": round(price_change_pct, 3),
        "volume_ratio_15m": round(volume_ratio, 2),
        "large_trade_count": large_count,
        "large_buy_volume_usdt": round(buy_large, 2),
        "large_sell_volume_usdt": round(sell_large, 2),
        "large_trade_imbalance_pct": round(imbalance, 2),
        "large_trade_flow": flow,
        "price_direction_15m": direction,
        "volume_confirmed": volume_confirmed,
        "price_and_large_flow_aligned": aligned,
        "news_plus_money_confirmed": money_confirmed,
        "sample_scope": "آخرین کندل بسته‌شده ۱۵ دقیقه‌ای و حداکثر ۱۰۰ معامله عمومی اخیر",
    }


async def _radar_confirm_asset(session, base, semaphore):
    results = []
    for category in ("spot", "linear"):
        async with semaphore:
            try:
                results.append(await _radar_confirm_one_market(session, base, category))
            except Exception as err:
                results.append({
                    "category": category, "symbol": f"{base}/USDT",
                    "status": "unavailable", "error": type(err).__name__,
                    "message": str(err)[:120],
                })
    return base, results


async def _radar_attach_market_confirmation(alerts):
    """Bounded market checks: at most six distinct matched assets per radar refresh."""
    bases = []
    for alert in alerts:
        for base in alert.get("assets", []):
            if base not in bases:
                bases.append(base)
            if len(bases) >= 6:
                break
        if len(bases) >= 6:
            break
    if not bases:
        return alerts, {"assets_checked": 0, "market_checks": 0, "failures": 0}

    semaphore = asyncio.Semaphore(2)
    timeout = aiohttp.ClientTimeout(total=18, connect=6)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        checked = await asyncio.gather(
            *(_radar_confirm_asset(session, base, semaphore) for base in bases)
        )
    by_asset = {base: rows for base, rows in checked}
    for alert in alerts:
        matched = [by_asset[base] for base in alert.get("assets", []) if base in by_asset]
        flat = [row for group in matched for row in group]
        alert["market_confirmation"] = flat
        confirmed = [row for row in flat if row.get("news_plus_money_confirmed")]
        alert["price_volume_confirmation"] = (
            "confirmed_in_spot_or_futures_sample" if confirmed else
            ("checked_no_confirmation" if flat else "not_checked_asset_outside_top_six")
        )
        alert["news_plus_money_alert"] = bool(confirmed)
    failures = sum(1 for _, rows in checked for row in rows if row.get("status") == "unavailable")
    return alerts, {
        "assets_checked": len(bases),
        "market_checks": sum(len(rows) for _, rows in checked),
        "failures": failures,
        "method": "15m closed candle volume + price direction + recent public large-trade sample",
        "limit": "حداکثر ۶ دارایی یکتا در هر نوبت رادار؛ دو بازار اسپات و فیوچرز",
    }


@app.get("/api/news/radar")
async def market_news_radar(hours: int = 24, limit: int = 50):
    """Market-wide public RSS catalyst radar. It does not claim social or wallet verification."""
    if hours < 1 or hours > 168:
        raise HTTPException(400, "hours must be between 1 and 168")
    if limit < 1 or limit > 100:
        raise HTTPException(400, "limit must be between 1 and 100")
    cache_key = (hours, limit)
    now = time.time()
    cached = RADAR_CACHE.get(cache_key)
    if cached and now - cached[0] < RADAR_CACHE_TTL:
        result = dict(cached[1])
        result["cache_hit"] = True
        return result

    timeout = aiohttp.ClientTimeout(total=18, connect=6)
    errors, raw_items = [], []
    async with aiohttp.ClientSession(timeout=timeout) as session:
        results = await asyncio.gather(
            *(_fetch_news_feed(session, source, url) for source, url in NEWS_FEEDS),
            return_exceptions=True,
        )
    for (source, _), result in zip(NEWS_FEEDS, results):
        if isinstance(result, Exception):
            errors.append({"source": source, "error": type(result).__name__, "message": str(result)[:140]})
        else:
            raw_items.extend(result)

    try:
        await get_exchange()
    except Exception:
        pass
    patterns = _radar_patterns()
    cutoff = datetime.now(timezone.utc).timestamp() - hours * 3600
    alerts, seen = [], set()
    for item in raw_items:
        published = item.get("published_at")
        if published:
            try:
                if datetime.fromisoformat(published).timestamp() < cutoff:
                    continue
            except ValueError:
                pass
        searchable = _news_item_search_text(item)
        assets = []
        for symbol, compiled in patterns.items():
            if any(pattern.search(searchable) for pattern in compiled):
                assets.append(symbol)
        figures = _radar_figure_mentions(searchable)
        # Keep macro and named-public-figure headlines even when no coin ticker is matched.
        category = _news_category(searchable)
        if not assets and not figures and category != "macro":
            continue
        key = re.sub(r"\W+", "", item["title"].lower())
        if key in seen:
            continue
        seen.add(key)
        sentiment, impact, confidence = _news_sentiment(searchable)
        if category == "security" and sentiment == "unclassified":
            sentiment, impact, confidence = "negative_hint", -5, "low"
        if category in ("listing", "partnership", "upgrade") and sentiment == "unclassified":
            sentiment, impact, confidence = "positive_hint", 2, "low"
        if category in ("regulatory", "security") and sentiment == "unclassified":
            sentiment, impact, confidence = "negative_hint", -2, "low"
        alerts.append({
            **item,
            "assets": sorted(set(assets)),
            "figures_mentioned": figures,
            "category": category,
            "category_fa": _radar_persian_category(category),
            "sentiment_hint": sentiment,
            "sentiment_fa": {"positive_hint": "نشانه مثبت", "negative_hint": "نشانه منفی",
                             "mixed": "ترکیبی", "unclassified": "نامشخص"}.get(sentiment, "نامشخص"),
            "news_context_score": impact,
            "classification_confidence": confidence,
            "verification_status": "رسانه‌ای؛ اصل ادعا مستقلاً راستی‌آزمایی نشده",
            "price_volume_confirmation": "not_checked",
            "wallet_claim_policy": "اشاره به کیف پول یا انتقال توکن، مالکیت یا حمایت را ثابت نمی‌کند",
            "importance": "high" if figures or category in ("security", "regulatory", "listing") else "normal",
        })
    alerts, market_confirmation_summary = await _radar_attach_market_confirmation(alerts)
    alerts.sort(key=lambda x: (x["news_plus_money_alert"], x["importance"] == "high", x["published_at"] or ""), reverse=True)
    alerts = await _translate_news_items(alerts[:limit])
    response = {
        "exchange": "multi_source_public_rss",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "hours": hours,
        "sources_configured": [name for name, _ in NEWS_FEEDS],
        "sources_succeeded": len(NEWS_FEEDS) - len(errors),
        "source_errors": errors,
        "raw_headlines_seen": len(raw_items),
        "alerts_found": len(alerts),
        "alerts": alerts[:limit],
        "market_confirmation_summary": market_confirmation_summary,
        "coverage": "دارایی‌های شناخته‌شده و نمادهای بلندتر فهرست‌شده در LBank؛ تطبیق نمادهای کوتاه و مبهم عمداً محدود شده است",
        "social_monitoring": {
            "enabled": False,
            "reason": "برای رصد زنده و قابل اتکای X یا Truth Social به API یا منبع مجاز نیاز است؛ نام چهره در خبر RSS به‌معنای تأیید پست اصلی نیست",
            "figures_detected_in_news": sorted({name for alert in alerts for name in alert["figures_mentioned"]}),
        },
        "wallet_monitoring": {
            "enabled": False,
            "reason": "بدون آدرس عمومیِ تأییدشده و داده آن‌چین، مالکیت شخصی/شرکتی یا حمایت یک فرد قابل اثبات نیست",
        },
        "alert_policy": {
            "news_alert": "خبر مهم می‌تواند پیش از حرکت قیمت نمایش داده شود",
            "news_plus_money_alert": "فقط با هم‌جهتی حرکت قیمت ۱۵ دقیقه‌ای، حجم غیرعادی و جریان معاملات بزرگِ نمونه‌شده نمایش داده می‌شود؛ این هشدار به‌تنهایی دستور معامله نیست",
            "headline_alone_never_creates_trade_signal": True,
        },
        "note": "رادار RSS به‌صورت محدود قیمت و حجم کندل بسته‌شده ۱۵ دقیقه‌ای و معاملات بزرگ عمومی LBank را برای حداکثر ۶ دارایی یکتا بررسی می‌کند. نمونه معاملات کل جریان بازار نیست؛ تأیید بازار تضمین اثر خبر یا سیگنال ورود نیست و خبر به‌تنهایی معامله ایجاد نمی‌کند.",
    }
    RADAR_CACHE[cache_key] = (now, response)
    return response


@app.get("/api/derivatives/metrics")
async def derivatives_metrics(symbol: str = "", limit: int = 25):
    """Return verified LBank linear funding, mark/index and open-interest snapshots."""
    if limit < 1 or limit > 100:
        raise HTTPException(400, "limit must be between 1 and 100")
    requested = re.sub(r"[^A-Z0-9]", "", symbol.upper())
    if requested and not requested.endswith("USDT"):
        requested += "USDT"
    timeout = aiohttp.ClientTimeout(total=25)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            rows = await fetch_market_tickers(session, "linear")
    except Exception as err:
        return {
            "ok": False, "status": "unavailable", "message": str(err)[:300],
            "symbol": symbol or None, "markets": [], "generated_at": datetime.now(timezone.utc).isoformat(),
        }
    if requested:
        rows = [row for row in rows if row["symbol"].upper().replace("_", "") == requested]
    rows = rows[:limit]
    output = []
    for row in rows:
        rate = row.get("funding_rate")
        oi = row.get("open_interest_contracts")
        if rate is None:
            funding_context = "unavailable"
        elif rate >= 0.001:
            funding_context = "positive_extreme_long_crowding_watch"
        elif rate >= 0.0003:
            funding_context = "positive_funding_longs_pay"
        elif rate <= -0.001:
            funding_context = "negative_extreme_short_crowding_watch"
        elif rate <= -0.0003:
            funding_context = "negative_funding_shorts_pay"
        else:
            funding_context = "near_neutral"
        history_key = row["symbol"].upper().replace("_", "")
        history = DERIVATIVES_HISTORY.setdefault(history_key, [])
        now_epoch = time.time()
        added_sample = False
        if oi is not None:
            # Avoid duplicate samples from rapid refreshes; normal app refresh is every 5 minutes.
            if not history or now_epoch - history[-1]["observed_at"] >= 60:
                history.append({
                    "observed_at": now_epoch,
                    "open_interest_contracts": oi,
                    "last_price": row.get("last"),
                })
                del history[:-DERIVATIVES_HISTORY_MAX_SAMPLES]
                added_sample = True
        # Only report a change after two distinct samples at least 60 seconds apart.
        previous = history[-2] if added_sample and len(history) >= 2 else None
        oi_change = oi - previous["open_interest_contracts"] if oi is not None and previous else None
        oi_change_pct = (
            oi_change / previous["open_interest_contracts"] * 100
            if oi_change is not None and previous["open_interest_contracts"] not in (0, None)
            else None
        )
        previous_price = previous.get("last_price") if previous else None
        price_change_pct = (
            (row["last"] - previous_price) / previous_price * 100
            if previous_price not in (None, 0) and oi_change is not None
            else None
        )
        if oi_change_pct is None or price_change_pct is None:
            positioning_context = "collecting_baseline"
        elif price_change_pct > 0.05 and oi_change_pct > 0.05:
            positioning_context = "price_up_oi_up"
        elif price_change_pct < -0.05 and oi_change_pct > 0.05:
            positioning_context = "price_down_oi_up"
        elif price_change_pct > 0.05 and oi_change_pct < -0.05:
            positioning_context = "price_up_oi_down"
        elif price_change_pct < -0.05 and oi_change_pct < -0.05:
            positioning_context = "price_down_oi_down"
        else:
            positioning_context = "mixed_or_flat"
        output.append({
            **row,
            "funding_rate_pct": round(rate * 100, 6) if rate is not None else None,
            "funding_context": funding_context,
            "open_interest_status": "available_snapshot" if oi is not None else "unavailable",
            "open_interest_change_contracts": round(oi_change, 8) if oi_change is not None else None,
            "open_interest_change_pct": round(oi_change_pct, 6) if oi_change_pct is not None else None,
            "price_change_since_previous_pct": round(price_change_pct, 6) if price_change_pct is not None else None,
            "positioning_context": positioning_context,
            "open_interest_previous_observed_at": datetime.fromtimestamp(previous["observed_at"], timezone.utc).isoformat() if previous else None,
            "open_interest_history_samples": len(history),
            "open_interest_change_status": "available" if oi_change is not None else ("collecting_baseline" if oi is not None else "unavailable"),
        })
    return {
        "ok": True, "status": "ok" if output else "no_matching_liquid_market",
        "category": "linear", "symbol": symbol or None,
        "markets_count": len(output), "markets": output,
        "note": "Open interest is a contract-quantity snapshot, not USD notional. Change compares the last two samples collected by this running service (minimum 60 seconds apart; max 48 samples) and resets on service restart. Neither OI nor funding alone is a directional signal.",
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/intelligence/sources")
async def intelligence_sources():
    """Report source integration and credential readiness without exposing secrets."""
    return source_status()


@app.get("/api/intelligence/asset/{symbol}")
async def intelligence_asset(symbol: str):
    """Fetch multi-provider market, on-chain and news context for one asset."""
    try:
        return await asset_intelligence(symbol)
    except ValueError as err:
        raise HTTPException(400, str(err)) from err


@app.on_event("shutdown")
async def shutdown():
    global exchange
    if exchange is not None:
        await exchange.close()
        exchange = None


# Cross-market flow hunter: combines recent large prints with closed 15m price/volume.
FLOW_SCAN_CACHE = {}
FLOW_SCAN_CACHE_TTL = 20

@app.get("/api/flow/scan")
async def flow_hunter_scan(markets: int = 20, min_notional_usdt: float = 1000,
                           trades_per_market: int = 100, limit: int = 30):
    """Combine sampled large trades with closed 15m volume checks; watchlist only."""
    if markets < 5 or markets > 30:
        raise HTTPException(400, "markets must be between 5 and 30")
    if min_notional_usdt < 100 or min_notional_usdt > 10000000:
        raise HTTPException(400, "min_notional_usdt must be between 100 and 10000000")
    if trades_per_market < 20 or trades_per_market > 100:
        raise HTTPException(400, "trades_per_market must be between 20 and 100")
    if limit < 1 or limit > 100:
        raise HTTPException(400, "limit must be between 1 and 100")

    cache_key = (markets, min_notional_usdt, trades_per_market, limit)
    now = time.time()
    cached = FLOW_SCAN_CACHE.get(cache_key)
    if cached and now - cached[0] < FLOW_SCAN_CACHE_TTL:
        result = dict(cached[1])
        result["cache_hit"] = True
        return result

    flow = await scan_large_trade_flows(
        category="both", min_notional_usdt=min_notional_usdt,
        markets=markets, trades_per_market=trades_per_market, limit=100
    )
    if not isinstance(flow, dict):
        raise HTTPException(502, "LBank flow scan returned an invalid response.")

    candidates = {}
    for row in flow.get("markets") or []:
        if not isinstance(row, dict):
            continue
        symbol = str(row.get("symbol") or "")
        base = symbol.split("/")[0].split(":")[0].upper()
        category = str(row.get("category") or "")
        if not base or category not in ("spot", "linear"):
            continue
        candidates.setdefault(base, {})[category] = row

    timeout = aiohttp.ClientTimeout(total=30, connect=8)
    semaphore = asyncio.Semaphore(3)

    async def candle_check(session, base, category, paired):
        if not paired:
            return {
                "status": "not_available_or_not_sampled",
                "reason": "No valid recent-trades market was found for this asset/category."
            }
        symbol = f"{base.lower()}_usdt" if category == "spot" else f"{base}USDT"
        try:
            async with semaphore:
                candles = await fetch_lbank_ohlcv(
                    session, symbol, category, "15m", limit=60
                )
            if len(candles) < 22:
                return {
                    "status": "insufficient_candles",
                    "candles_received": len(candles)
                }
            closed = candles[:-1]
            latest = closed[-1]
            previous = closed[-2]
            prior_volumes = [num(x[5]) for x in closed[-21:-1]]
            average_volume = sum(prior_volumes) / len(prior_volumes) if prior_volumes else 0
            volume_ratio = num(latest[5]) / average_volume if average_volume > 0 else 0
            previous_close = num(previous[4])
            price_change_pct = (
                (num(latest[4]) / previous_close - 1) * 100
                if previous_close > 0 else 0
            )
            return {
                "status": "volume_confirmed" if volume_ratio >= 1.3 else "volume_not_confirmed",
                "volume_ratio": round(volume_ratio, 2),
                "price_change_pct": round(price_change_pct, 3),
                "closed_candle_time": int(latest[0]),
                "candles_received": len(candles)
            }
        except Exception as err:
            return {
                "status": "unavailable",
                "reason": f"{type(err).__name__}: {str(err)[:120]}"
            }

    async with aiohttp.ClientSession(timeout=timeout) as session:
        async def inspect_asset(base, paired):
            spot = paired.get("spot")
            futures = paired.get("linear")
            spot_candle, futures_candle = await asyncio.gather(
                candle_check(session, base, "spot", spot),
                candle_check(session, base, "linear", futures)
            )
            buy_volume = sum(
                num(x.get("large_buy_volume_usdt"))
                for x in (spot, futures) if isinstance(x, dict)
            )
            sell_volume = sum(
                num(x.get("large_sell_volume_usdt"))
                for x in (spot, futures) if isinstance(x, dict)
            )
            large_count = sum(
                int(num(x.get("large_trade_count")))
                for x in (spot, futures) if isinstance(x, dict)
            )
            gross = buy_volume + sell_volume
            net_ratio = (buy_volume - sell_volume) / gross if gross > 0 else 0
            if large_count >= 3 and net_ratio >= 0.15:
                bias = "buy_pressure_in_sample"
            elif large_count >= 3 and net_ratio <= -0.15:
                bias = "sell_pressure_in_sample"
            else:
                bias = "mixed_or_insufficient_sample"
            strengths = [
                num(x.get("flow_strength_score"))
                for x in (spot, futures) if isinstance(x, dict)
            ]
            score = round(sum(strengths) / len(strengths), 1) if strengths else 0
            confidence = (
                "low" if large_count < 3
                else "medium" if large_count < 10
                else "higher_sample_size"
            )
            return {
                "asset": base,
                "flow_score": score,
                "flow_bias": bias,
                "large_buy_volume_usdt": round(buy_volume, 2),
                "large_sell_volume_usdt": round(sell_volume, 2),
                "large_trade_count": large_count,
                "sample_confidence": confidence,
                "spot_flow": spot,
                "futures_flow": futures,
                "spot_15m_check": spot_candle,
                "futures_15m_check": futures_candle,
                "volume_confirmed": (
                    spot_candle.get("status") == "volume_confirmed"
                    or futures_candle.get("status") == "volume_confirmed"
                )
            }

        ranked_candidates = await asyncio.gather(
            *(inspect_asset(base, paired) for base, paired in candidates.items())
        )

    ranked_candidates.sort(
        key=lambda x: (
            x["flow_score"], x["large_trade_count"],
            x["large_buy_volume_usdt"] + x["large_sell_volume_usdt"]
        ),
        reverse=True
    )
    result = {
        "exchange": "LBank",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "markets_requested": markets,
        "markets_scanned": len(ranked_candidates),
        "scan_failures": int(flow.get("market_scan_failures") or 0),
        "large_trade_threshold_usdt": min_notional_usdt,
        "trades_sampled_per_market": trades_per_market,
        "ranked_candidates": ranked_candidates[:limit],
        "source": "LBank public recent-trades API plus closed 15m candles",
        "note": "این خروجی فقط نمونه معاملات عمومی و کندل‌های بسته‌شده را بررسی می‌کند؛ هویت کیف پول یا کل جریان بازار را نشان نمی‌دهد و به‌تنهایی سیگنال خرید یا فروش نیست."
    }
    FLOW_SCAN_CACHE[cache_key] = (time.time(), result)
    return result
