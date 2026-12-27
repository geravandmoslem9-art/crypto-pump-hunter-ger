"""Three non-overlapping chronological holdout folds for the 12-style paper lab."""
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

SYMBOLS = ("BTC", "ETH", "SOL")
TIMEFRAMES = ("15m", "1h")
LIMIT = 2000
WINDOW = 900
STEP = 270
FOLDS = 3
COSTS = {
    "base": {"fee_rate": 0.0006, "slippage_rate": 0.0005},
    "stress_2x": {"fee_rate": 0.0012, "slippage_rate": 0.0010},
}
PARAMS = {"atr_mult": 1.5, "reward_r": 2.0, "max_hold_bars": 24}
RISK = 10.0
EXPOSURE = 20.0
EQUITY = 500.0


def _summarize(rows):
    grouped = defaultdict(list)
    for row in rows:
        grouped[(row["group"], row["model"])].append(row)
    result = []
    for (group, model), items in grouped.items():
        base = [x for x in items if x["cost_profile"] == "base"]
        stress = [x for x in items if x["cost_profile"] == "stress_2x"]
        pfs = [x["profit_factor"] for x in base if isinstance(x["profit_factor"], (int, float))]
        median_pf = statistics.median(pfs) if pfs else None
        median_trades = statistics.median([x["trade_count"] for x in base]) if base else 0
        base_positive = sum(x["net_pnl_usdt"] > 0 for x in base)
        stress_positive = sum(x["net_pnl_usdt"] > 0 for x in stress)
        base_rate = 100 * base_positive / len(base) if base else 0
        stress_rate = 100 * stress_positive / len(stress) if stress else 0
        passed = bool(median_pf is not None and median_pf >= 1.10
                       and base_rate >= 60 and stress_rate >= 50
                       and median_trades >= 5)
        result.append({
            "group": group, "model": model,
            "name_fa": MODEL_META.get(model, (model,))[0],
            "fold_market_cost_observations": len(items),
            "base_profitable_pct": round(base_rate, 2),
            "stress_profitable_pct": round(stress_rate, 2),
            "median_base_oos_net_pnl_usdt": round(statistics.median([x["net_pnl_usdt"] for x in base]), 4) if base else None,
            "median_base_profit_factor": round(median_pf, 4) if median_pf is not None else None,
            "median_base_trade_count": round(median_trades, 2),
            "walk_forward_screen_pass": passed,
            "interpretation": "research_candidate_only" if passed else "not_robust_in_walk_forward_screen",
        })
    result.sort(key=lambda x: (x["walk_forward_screen_pass"], x["base_profitable_pct"],
                              x["median_base_profit_factor"] or 0), reverse=True)
    return result


async def run():
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "provider": "LBank V3 public market kline",
        "execution": "PAPER_ONLY_NO_ORDERS_SENT",
        "symbols": list(SYMBOLS), "timeframes": list(TIMEFRAMES),
        "candles_requested_per_market": LIMIT,
        "fold_design": {
            "folds": FOLDS, "window_candles": WINDOW,
            "train_candles_per_fold": int(WINDOW * 0.70),
            "holdout_candles_per_fold": WINDOW - int(WINDOW * 0.70),
            "holdout_blocks_non_overlapping": True,
            "fold_windows_start_offsets": [0, STEP, STEP * 2],
            "parameters_fixed_before_folds": PARAMS,
        },
        "risk_usdt_per_trade": RISK, "max_wallet_exposure_pct": EXPOSURE,
        "initial_equity_per_isolated_run": EQUITY,
        "cost_profiles": COSTS, "markets": [], "fold_runs": [],
    }
    timeout = aiohttp.ClientTimeout(total=60, connect=10)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for tf in TIMEFRAMES:
            for base in SYMBOLS:
                symbol = f"{base}/USDT"
                market = {"symbol": symbol, "timeframe": tf}
                try:
                    candles = await fetch_lbank_ohlcv(session, f"{base}USDT", "linear", tf, limit=LIMIT)
                    candles = candles[:-1]
                    market.update({"status": "completed", "candles_used": len(candles)})
                    for fold in range(FOLDS):
                        start = fold * STEP
                        window = candles[start:start + WINDOW]
                        if len(window) != WINDOW:
                            raise ValueError(f"fold {fold + 1} has {len(window)} candles; expected {WINDOW}")
                        for cost_name, cost in COSTS.items():
                            result = run_strategy_lab(
                                window, symbol=symbol, timeframe=tf,
                                risk_usdt=RISK, max_exposure_pct=EXPOSURE,
                                fee_rate=cost["fee_rate"], slippage_rate=cost["slippage_rate"],
                                atr_mult=PARAMS["atr_mult"], reward_r=PARAMS["reward_r"],
                                max_hold_bars=PARAMS["max_hold_bars"],
                                initial_equity=EQUITY, detail_limit=0,
                            )
                            for group_name, key in (("individual", "individual_models"), ("ensemble", "combined_models")):
                                for model, value in result[key].items():
                                    stats = value["out_of_sample_30pct"]
                                    report["fold_runs"].append({
                                        "symbol": symbol, "timeframe": tf,
                                        "fold": fold + 1,
                                        "holdout_start_ms": result["split"]["out_of_sample_start_ms"],
                                        "holdout_end_ms": int(window[-1][0]),
                                        "group": group_name, "model": model,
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
    report["successful_markets"] = sum(x["status"] == "completed" for x in report["markets"])
    report["individual_summary"] = _summarize([x for x in report["fold_runs"] if x["group"] == "individual"])
    report["ensemble_summary"] = _summarize([x for x in report["fold_runs"] if x["group"] == "ensemble"])
    report["limitations"] = [
        "Three chronological holdout blocks are disjoint within each market/timeframe; training windows overlap by design.",
        "Parameters are fixed before folds; no per-fold parameter optimization is performed.",
        "This is a screening test, not a fully independent multi-year or regime-diverse validation.",
        "Fees/slippage are estimates; funding, spread, liquidation, contract constraints and actual fills are not modeled.",
        "OHLCV-based strategy proxies do not reproduce discretionary expert interpretation or tick-level market profile.",
        "Each model/fold/cost run is isolated; PnL must not be summed as a portfolio.",
        "No exchange orders, wallet access or live trading are used.",
    ]
    with open("strategy_lab_walk_forward_report.json", "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps({
        "successful_markets": report["successful_markets"],
        "fold_run_count": len(report["fold_runs"]),
        "individual_summary": report["individual_summary"],
        "ensemble_summary": report["ensemble_summary"],
    }, ensure_ascii=False, indent=2))
    if report["successful_markets"] == 0:
        raise SystemExit("No LBank markets could be tested.")


if __name__ == "__main__":
    asyncio.run(run())
