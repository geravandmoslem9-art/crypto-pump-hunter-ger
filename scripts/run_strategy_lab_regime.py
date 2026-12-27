"""Regime-conditioned walk-forward validation. Paper-only; never sends orders."""
import asyncio
import json
import os
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timezone

import aiohttp

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from main import fetch_lbank_ohlcv
from technical_strategy_lab import MODEL_META, ENSEMBLES, run_strategy_lab

SYMBOLS = ("BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "ADA", "LINK", "AVAX", "LTC")
TIMEFRAMES = ("15m", "1h")
LIMIT, WINDOW, STEP, FOLDS = 2000, 900, 270, 3
COSTS = {
    "base": {"fee_rate": 0.0006, "slippage_rate": 0.0005},
    "stress_2x": {"fee_rate": 0.0012, "slippage_rate": 0.0010},
}
PARAMS = {"atr_mult": 1.5, "reward_r": 2.0, "max_hold_bars": 24}
RISK, EXPOSURE, EQUITY = 10.0, 20.0, 500.0
ALL_MODELS = {**{k: "individual" for k in MODEL_META},
              **{k: "ensemble" for k in ENSEMBLES}}


def _ema(values, period):
    alpha = 2.0 / (period + 1.0)
    value = values[0]
    for x in values[1:]:
        value = alpha * x + (1.0 - alpha) * value
    return value


def _atr_pct(rows, end, period=14):
    start = max(1, end - period + 1)
    trs = []
    for i in range(start, end + 1):
        _, _, high, low, _, _ = rows[i]
        prev_close = rows[i - 1][4]
        trs.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
    close = rows[end][4]
    return (sum(trs) / len(trs) / close) if trs and close > 0 else 0.0


def classify_regime(rows, idx):
    """Causal OHLCV proxy: only candles up to the closed signal candle are used."""
    if idx < 65:
        return "range"
    closes = [float(r[4]) for r in rows[:idx + 1]]
    recent = closes[-50:]
    ema20, ema50 = _ema(recent[-20:], 20), _ema(recent, 50)
    net_move = abs(closes[-1] - closes[-21])
    path = sum(abs(closes[j] - closes[j - 1]) for j in range(len(closes) - 20, len(closes)))
    efficiency = net_move / path if path > 0 else 0.0
    current_vol = _atr_pct(rows, idx)
    prior_vols = [_atr_pct(rows, j) for j in range(max(65, idx - 100), idx)]
    median_vol = statistics.median(prior_vols) if prior_vols else current_vol
    vol_ratio = current_vol / median_vol if median_vol > 0 else 1.0
    if vol_ratio >= 1.5:
        return "high_volatility"
    if efficiency >= 0.35 and closes[-1] > ema20 and ema20 > ema50:
        return "trend_up"
    if efficiency >= 0.35 and closes[-1] < ema20 and ema20 < ema50:
        return "trend_down"
    return "range"


def _stats(trades):
    pnls = [float(t["net_pnl_usdt"]) for t in trades]
    wins = [x for x in pnls if x > 0]
    losses = [x for x in pnls if x < 0]
    gross_win, gross_loss = sum(wins), abs(sum(losses))
    return {
        "trade_count": len(pnls),
        "win_rate_pct": round(100 * len(wins) / len(pnls), 2) if pnls else None,
        "net_pnl_usdt": round(sum(pnls), 4),
        "profit_factor": round(gross_win / gross_loss, 4) if gross_loss else ("infinite" if gross_win else None),
        "expectancy_usdt": round(statistics.mean(pnls), 4) if pnls else None,
    }


def summarize(trades, keys):
    groups = defaultdict(list)
    for row in trades:
        groups[tuple(row[k] for k in keys)].append(row)
    result = []
    for key, items in groups.items():
        record = dict(zip(keys, key))
        for cost_name in ("base", "stress_2x"):
            selected = [x for x in items if x["cost_profile"] == cost_name]
            record[cost_name] = _stats(selected)
        result.append(record)
    result.sort(key=lambda x: (
        x.get("base", {}).get("net_pnl_usdt", -1e9),
        x.get("base", {}).get("trade_count", 0)), reverse=True)
    return result


async def run():
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "provider": "LBank V3 public market kline",
        "execution": "PAPER_ONLY_NO_ORDERS_SENT",
        "symbols": list(SYMBOLS), "timeframes": list(TIMEFRAMES),
        "folds": FOLDS, "window_candles": WINDOW, "holdout_candles": 270,
        "fixed_parameters": PARAMS, "risk_usdt_per_trade": RISK,
        "max_wallet_exposure_pct": EXPOSURE, "initial_equity_per_isolated_run": EQUITY,
        "cost_profiles": COSTS, "markets": [], "trades_by_regime": [],
    }
    timeout = aiohttp.ClientTimeout(total=75, connect=12)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for tf in TIMEFRAMES:
            for base in SYMBOLS:
                symbol = f"{base}/USDT"
                market = {"symbol": symbol, "timeframe": tf}
                try:
                    candles = await fetch_lbank_ohlcv(session, f"{base}USDT", "linear", tf, limit=LIMIT)
                    candles = candles[:-1]
                    if len(candles) < WINDOW + STEP * (FOLDS - 1):
                        raise ValueError(f"only {len(candles)} closed candles")
                    market.update({"status": "completed", "candles_used": len(candles)})
                    for fold in range(FOLDS):
                        start = fold * STEP
                        window = candles[start:start + WINDOW]
                        # Re-run only the holdout segment, retaining 65 warm-up candles so
                        # signals at the first OOS candle are identical and causal.
                        split = max(100, int(len(window) * 0.70))
                        oos = window[split - 65:]
                        for cost_name, cost in COSTS.items():
                            result = run_strategy_lab(
                                oos, symbol=symbol, timeframe=tf,
                                risk_usdt=RISK, max_exposure_pct=EXPOSURE,
                                fee_rate=cost["fee_rate"], slippage_rate=cost["slippage_rate"],
                                atr_mult=PARAMS["atr_mult"], reward_r=PARAMS["reward_r"],
                                max_hold_bars=PARAMS["max_hold_bars"],
                                initial_equity=EQUITY, detail_limit=10000,
                            )
                            for model, group in ALL_MODELS.items():
                                source = result["individual_models"] if group == "individual" else result["combined_models"]
                                details = source[model].get("trades_detail", [])
                                for trade in details:
                                    ts = int(trade["signal_time_ms"])
                                    idx = next((i for i, row in enumerate(oos) if int(row[0]) == ts), None)
                                    if idx is None:
                                        continue
                                    report["trades_by_regime"].append({
                                        "symbol": symbol, "timeframe": tf, "fold": fold + 1,
                                        "group": group, "model": model,
                                        "regime": classify_regime(oos, idx),
                                        "cost_profile": cost_name,
                                        "signal_time_ms": ts,
                                        "net_pnl_usdt": float(trade["net_pnl_usdt"]),
                                    })
                except Exception as exc:
                    market.update({"status": "unavailable", "error_type": type(exc).__name__,
                                   "message": str(exc)[:300]})
                report["markets"].append(market)
    report["successful_markets"] = sum(x["status"] == "completed" for x in report["markets"])
    report["unavailable_markets"] = [x for x in report["markets"] if x["status"] != "completed"]
    report["by_model_regime"] = summarize(report["trades_by_regime"], ["group", "model", "regime"])
    report["by_market_model_regime"] = summarize(
        report["trades_by_regime"], ["symbol", "timeframe", "group", "model", "regime"])
    report["limitations"] = [
        "Regime labels are causal OHLCV proxies, not canonical market-regime labels.",
        "High volatility is a separate bucket; it takes precedence over trend/range labels.",
        "Each market/fold/model/cost simulation is isolated; PnL must not be summed as a portfolio.",
        "Three holdout blocks are disjoint within each market/timeframe; historical depth is bounded by the exchange API.",
        "Funding, spread, liquidation, contract constraints and actual fills are not modeled.",
        "The classifier uses only closed candles available at the signal timestamp; no future candles are used.",
        "Research screening only; no live orders, wallet access or production deployment.",
    ]
    with open("strategy_lab_regime_report.json", "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps({
        "successful_markets": report["successful_markets"],
        "requested_markets": len(SYMBOLS) * len(TIMEFRAMES),
        "classified_trades": len(report["trades_by_regime"]),
        "top_model_regimes": report["by_model_regime"][:20],
        "unavailable_markets": report["unavailable_markets"],
    }, ensure_ascii=False, indent=2))
    if not report["successful_markets"]:
        raise SystemExit("No LBank markets could be tested.")


if __name__ == "__main__":
    asyncio.run(run())
