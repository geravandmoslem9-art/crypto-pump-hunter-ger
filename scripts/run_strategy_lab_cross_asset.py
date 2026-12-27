"""Cross-asset walk-forward paper validation for the 12-style strategy lab."""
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
from technical_strategy_lab import MODEL_META, run_strategy_lab

# Broad, liquid-market sample. Failed/unlisted contracts are reported, never silently dropped.
SYMBOLS = ("BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "ADA", "LINK", "AVAX", "LTC")
TIMEFRAMES = ("15m", "1h")
LIMIT, WINDOW, STEP, FOLDS = 2000, 900, 270, 3
COSTS = {
    "base": {"fee_rate": 0.0006, "slippage_rate": 0.0005},
    "stress_2x": {"fee_rate": 0.0012, "slippage_rate": 0.0010},
}
PARAMS = {"atr_mult": 1.5, "reward_r": 2.0, "max_hold_bars": 24}
RISK, EXPOSURE, EQUITY = 10.0, 20.0, 500.0


def summarize(rows, keys):
    groups = defaultdict(list)
    for row in rows:
        groups[tuple(row[k] for k in keys) + (row["model"],)].append(row)
    out = []
    for key, items in groups.items():
        base = [x for x in items if x["cost_profile"] == "base"]
        stress = [x for x in items if x["cost_profile"] == "stress_2x"]
        pfs = [x["profit_factor"] for x in base if isinstance(x["profit_factor"], (int, float))]
        median_pf = statistics.median(pfs) if pfs else None
        base_rate = 100 * sum(x["net_pnl_usdt"] > 0 for x in base) / len(base) if base else 0
        stress_rate = 100 * sum(x["net_pnl_usdt"] > 0 for x in stress) / len(stress) if stress else 0
        median_trades = statistics.median([x["trade_count"] for x in base]) if base else 0
        passed = bool(median_pf is not None and median_pf >= 1.10 and base_rate >= 60
                      and stress_rate >= 50 and median_trades >= 5)
        record = dict(zip(keys, key[:-1]))
        model = key[-1]
        record.update({
            "model": model,
            "name_fa": MODEL_META.get(model, (model,))[0],
            "observations": len(items) // 2,
            "base_profitable_pct": round(base_rate, 2),
            "stress_profitable_pct": round(stress_rate, 2),
            "median_base_oos_net_pnl_usdt": round(statistics.median([x["net_pnl_usdt"] for x in base]), 4) if base else None,
            "median_base_profit_factor": round(median_pf, 4) if median_pf is not None else None,
            "median_base_trade_count": round(median_trades, 2),
            "screen_pass": passed,
        })
        out.append(record)
    out.sort(key=lambda x: (x["screen_pass"], x["base_profitable_pct"],
                            x["median_base_profit_factor"] or 0), reverse=True)
    return out


async def run():
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "provider": "LBank V3 public market kline",
        "execution": "PAPER_ONLY_NO_ORDERS_SENT",
        "symbols_requested": list(SYMBOLS), "timeframes": list(TIMEFRAMES),
        "candles_requested_per_market": LIMIT,
        "fold_design": {
            "folds": FOLDS, "window_candles": WINDOW,
            "train_candles": 630, "holdout_candles": 270,
            "holdout_blocks_non_overlapping_within_market_timeframe": True,
            "start_offsets": [0, STEP, STEP * 2],
            "fixed_parameters": PARAMS,
        },
        "risk_usdt_per_trade": RISK, "max_wallet_exposure_pct": EXPOSURE,
        "initial_equity_per_isolated_run": EQUITY,
        "cost_profiles": COSTS, "markets": [], "fold_runs": [],
    }
    timeout = aiohttp.ClientTimeout(total=75, connect=12)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for tf in TIMEFRAMES:
            for base in SYMBOLS:
                symbol = f"{base}/USDT"
                market = {"symbol": symbol, "timeframe": tf}
                try:
                    candles = await fetch_lbank_ohlcv(session, f"{base}USDT", "linear", tf, limit=LIMIT)
                    candles = candles[:-1]  # exclude the still-forming candle
                    market.update({
                        "status": "completed", "candles_used": len(candles),
                        "period_start_ms": int(candles[0][0]) if candles else None,
                        "period_end_ms": int(candles[-1][0]) if candles else None,
                    })
                    if len(candles) < WINDOW + STEP * (FOLDS - 1):
                        raise ValueError(f"only {len(candles)} closed candles; need at least {WINDOW + STEP * (FOLDS - 1)}")
                    for fold in range(FOLDS):
                        start = fold * STEP
                        window = candles[start:start + WINDOW]
                        if len(window) != WINDOW:
                            raise ValueError(f"fold {fold + 1} has {len(window)} candles")
                        for cost_name, cost in COSTS.items():
                            result = run_strategy_lab(
                                window, symbol=symbol, timeframe=tf,
                                risk_usdt=RISK, max_exposure_pct=EXPOSURE,
                                fee_rate=cost["fee_rate"], slippage_rate=cost["slippage_rate"],
                                atr_mult=PARAMS["atr_mult"], reward_r=PARAMS["reward_r"],
                                max_hold_bars=PARAMS["max_hold_bars"],
                                initial_equity=EQUITY, detail_limit=0,
                            )
                            for group, result_key in (("individual", "individual_models"),
                                                      ("ensemble", "combined_models")):
                                for model, value in result[result_key].items():
                                    stats = value["out_of_sample_30pct"]
                                    report["fold_runs"].append({
                                        "symbol": symbol, "timeframe": tf, "fold": fold + 1,
                                        "holdout_start_ms": result["split"]["out_of_sample_start_ms"],
                                        "holdout_end_ms": int(window[-1][0]),
                                        "group": group, "model": model,
                                        "name_fa": value.get("name_fa", model),
                                        "cost_profile": cost_name,
                                        "trade_count": stats["trade_count"],
                                        "win_rate_pct": stats["win_rate_pct"],
                                        "net_pnl_usdt": stats["net_pnl_usdt"],
                                        "profit_factor": stats["profit_factor"],
                                        "max_drawdown_pct": stats["max_drawdown_pct"],
                                        "expectancy_usdt": stats["expectancy_usdt"],
                                    })
                except Exception as exc:
                    market.update({"status": "unavailable", "error_type": type(exc).__name__,
                                   "message": str(exc)[:300]})
                report["markets"].append(market)

    successful = [m for m in report["markets"] if m["status"] == "completed"]
    individual = [r for r in report["fold_runs"] if r["group"] == "individual"]
    ensembles = [r for r in report["fold_runs"] if r["group"] == "ensemble"]
    report["successful_markets"] = len(successful)
    report["unavailable_markets"] = [m for m in report["markets"] if m["status"] != "completed"]
    report["individual_overall"] = summarize(individual, ["group"])
    report["ensemble_overall"] = summarize(ensembles, ["group"])
    report["by_market_timeframe"] = summarize(report["fold_runs"], ["symbol", "timeframe", "group"])
    report["limitations"] = [
        "This expands cross-sectional coverage, not the historical length beyond the exchange API's returned candles.",
        "Three holdout blocks are disjoint within each market/timeframe; training windows overlap by design.",
        "Fixed parameters are used; no per-asset or per-fold optimization is performed.",
        "Fees/slippage are estimates; funding, spread, liquidation, contract constraints and actual fills are not modeled.",
        "Each model/market/fold/cost run is isolated; PnL must not be summed as a portfolio.",
        "Results are research screening only and do not establish future profitability.",
        "No exchange orders, wallet access or live trading are used.",
    ]
    with open("strategy_lab_cross_asset_report.json", "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps({
        "successful_markets": report["successful_markets"],
        "requested_markets": len(SYMBOLS) * len(TIMEFRAMES),
        "fold_run_count": len(report["fold_runs"]),
        "individual_overall": report["individual_overall"],
        "ensemble_overall": report["ensemble_overall"],
        "unavailable_markets": report["unavailable_markets"],
    }, ensure_ascii=False, indent=2))
    if not successful:
        raise SystemExit("No LBank markets could be tested.")


if __name__ == "__main__":
    asyncio.run(run())
