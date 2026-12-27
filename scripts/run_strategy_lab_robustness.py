"""Parameter-robustness screen for the 12-style strategy lab. Paper only."""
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
from technical_strategy_lab import ENSEMBLES, MODEL_META, run_strategy_lab

SYMBOLS = ("BTC", "ETH", "SOL")
TIMEFRAMES = ("15m", "1h")
PARAMETERS = [(a, r) for a in (1.25, 1.5, 1.75) for r in (1.5, 2.0, 2.5)]
COST_PROFILES = {
    "base": {"fee_rate": 0.0006, "slippage_rate": 0.0005},
    "stress_2x": {"fee_rate": 0.0012, "slippage_rate": 0.0010},
}
LIMIT = 2000
INITIAL_EQUITY = 500.0
RISK_USDT = 10.0
MAX_EXPOSURE_PCT = 20.0
MAX_HOLD_BARS = 24


def _all_model_names():
    return list(MODEL_META) + list(ENSEMBLES)


def summarize(results):
    """Summarize independent holdout runs; never add PnL across variants."""
    grouped = defaultdict(list)
    by_market = defaultdict(list)
    for row in results:
        key = row["model"]
        grouped[key].append(row)
        by_market[(row["symbol"], row["timeframe"], key)].append(row)

    summary = []
    for model, rows in grouped.items():
        pnls = [r["net_pnl_usdt"] for r in rows]
        pfs = [r["profit_factor"] for r in rows if isinstance(r["profit_factor"], (int, float))]
        trades = [r["trade_count"] for r in rows]
        base = [r for r in rows if r["cost_profile"] == "base"]
        stress = [r for r in rows if r["cost_profile"] == "stress_2x"]
        positive = sum(p > 0 for p in pnls)
        base_positive = sum(r["net_pnl_usdt"] > 0 for r in base)
        stress_positive = sum(r["net_pnl_usdt"] > 0 for r in stress)
        median_pf = statistics.median(pfs) if pfs else None
        median_trades = statistics.median(trades) if trades else 0
        positive_pct = 100 * positive / len(rows) if rows else 0
        stress_pct = 100 * stress_positive / len(stress) if stress else 0
        passed = (
            median_pf is not None and median_pf >= 1.10
            and positive_pct >= 60
            and stress_pct >= 50
            and median_trades >= 10
        )
        summary.append({
            "model": model,
            "name_fa": MODEL_META.get(model, (model,))[0],
            "variants": len(rows),
            "profitable_variants_pct": round(positive_pct, 2),
            "base_profitable_pct": round(100 * base_positive / len(base), 2) if base else None,
            "stress_profitable_pct": round(stress_pct, 2),
            "median_oos_net_pnl_usdt": round(statistics.median(pnls), 4) if pnls else None,
            "median_profit_factor": round(median_pf, 4) if median_pf is not None else None,
            "median_oos_trade_count": round(median_trades, 2),
            "robust_screen_pass": bool(passed),
            "interpretation": "research_candidate_only" if passed else "not_robust_in_this_screen",
        })
    summary.sort(key=lambda x: (
        x["robust_screen_pass"], x["profitable_variants_pct"],
        x["median_profit_factor"] or 0
    ), reverse=True)

    market_summary = []
    for (symbol, timeframe, model), rows in by_market.items():
        pnls = [r["net_pnl_usdt"] for r in rows]
        pfs = [r["profit_factor"] for r in rows if isinstance(r["profit_factor"], (int, float))]
        market_summary.append({
            "symbol": symbol,
            "timeframe": timeframe,
            "model": model,
            "variants": len(rows),
            "positive_variants": sum(p > 0 for p in pnls),
            "median_net_pnl_usdt": round(statistics.median(pnls), 4),
            "median_profit_factor": round(statistics.median(pfs), 4) if pfs else None,
            "median_trade_count": round(statistics.median([r["trade_count"] for r in rows]), 2),
        })
    return summary, market_summary


async def run():
    output = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "provider": "LBank V3 public market kline",
        "execution": "PAPER_ONLY_NO_ORDERS_SENT",
        "symbols": list(SYMBOLS),
        "timeframes": list(TIMEFRAMES),
        "requested_candles_per_market": LIMIT,
        "parameter_grid": [{"atr_mult": a, "reward_r": r} for a, r in PARAMETERS],
        "cost_profiles": COST_PROFILES,
        "risk_usdt_per_trade": RISK_USDT,
        "max_wallet_exposure_pct": MAX_EXPOSURE_PCT,
        "initial_equity_per_isolated_run": INITIAL_EQUITY,
        "max_hold_bars": MAX_HOLD_BARS,
        "markets": [],
        "runs": [],
    }
    timeout = aiohttp.ClientTimeout(total=60, connect=10)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for timeframe in TIMEFRAMES:
            for base in SYMBOLS:
                symbol = f"{base}/USDT"
                market = {"symbol": symbol, "timeframe": timeframe}
                try:
                    candles = await fetch_lbank_ohlcv(
                        session, f"{base}USDT", "linear", timeframe, limit=LIMIT
                    )
                    closed = candles[:-1]
                    market.update({
                        "status": "completed",
                        "candles_used": max(0, len(closed)),
                        "period_start_ms": int(closed[0][0]) if closed else None,
                        "period_end_ms": int(closed[-1][0]) if closed else None,
                    })
                    for atr_mult, reward_r in PARAMETERS:
                        for cost_name, costs in COST_PROFILES.items():
                            report = run_strategy_lab(
                                closed, symbol=symbol, timeframe=timeframe,
                                risk_usdt=RISK_USDT, max_exposure_pct=MAX_EXPOSURE_PCT,
                                fee_rate=costs["fee_rate"],
                                slippage_rate=costs["slippage_rate"],
                                atr_mult=atr_mult, reward_r=reward_r,
                                max_hold_bars=MAX_HOLD_BARS,
                                initial_equity=INITIAL_EQUITY, detail_limit=0,
                            )
                            for group_name in ("individual_models", "combined_models"):
                                for model, value in report[group_name].items():
                                    stats = value["out_of_sample_30pct"]
                                    output["runs"].append({
                                        "symbol": symbol,
                                        "timeframe": timeframe,
                                        "group": group_name,
                                        "model": model,
                                        "name_fa": value.get("name_fa", model),
                                        "atr_mult": atr_mult,
                                        "reward_r": reward_r,
                                        "cost_profile": cost_name,
                                        "trade_count": stats["trade_count"],
                                        "win_rate_pct": stats["win_rate_pct"],
                                        "net_pnl_usdt": stats["net_pnl_usdt"],
                                        "profit_factor": stats["profit_factor"],
                                        "max_drawdown_pct": stats["max_drawdown_pct"],
                                        "expectancy_usdt": stats["expectancy_usdt"],
                                    })
                except Exception as exc:
                    market.update({
                        "status": "unavailable",
                        "error_type": type(exc).__name__,
                        "message": str(exc)[:300],
                    })
                output["markets"].append(market)

    successful = sum(m["status"] == "completed" for m in output["markets"])
    individual = [r for r in output["runs"] if r["group"] == "individual_models"]
    ensembles = [r for r in output["runs"] if r["group"] == "combined_models"]
    output["successful_markets"] = successful
    output["individual_summary"], output["individual_market_summary"] = summarize(individual)
    output["ensemble_summary"], output["ensemble_market_summary"] = summarize(ensembles)
    output["screen_rule"] = (
        "Research screen only: median PF >= 1.10, >=60% profitable variants, "
        ">=50% profitable under doubled fees/slippage, and median holdout trades >=10. "
        "Passing is not proof of future profitability."
    )
    output["limitations"] = [
        "The same recent market window is reused across parameter variants; this is a robustness screen, not independent validation.",
        "The 70/30 chronological holdout is not a multi-fold walk-forward test.",
        "Each model/parameter/cost run is an isolated simulation; PnL must not be summed as a portfolio.",
        "Fees and slippage are estimates; funding, liquidation mechanics, spread and actual fills are not modeled.",
        "Only BTC, ETH and SOL perpetual OHLCV are tested; the result does not establish performance on other assets or forex.",
        "Subjective technical schools are rule-based research proxies, not canonical discretionary implementations.",
        "No exchange orders or wallet access are used.",
    ]
    with open("strategy_lab_robustness_report.json", "w", encoding="utf-8") as handle:
        json.dump(output, handle, ensure_ascii=False, indent=2)
    print(json.dumps({
        "successful_markets": successful,
        "run_count": len(output["runs"]),
        "individual_summary": output["individual_summary"],
        "ensemble_summary": output["ensemble_summary"],
    }, ensure_ascii=False, indent=2))
    if successful == 0:
        raise SystemExit("No LBank markets could be tested; inspect market errors.")


if __name__ == "__main__":
    asyncio.run(run())
