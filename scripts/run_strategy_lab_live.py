"""Run a real-data, paper-only strategy comparison against recent public LBank candles."""
import asyncio
import json
import os
import sys
from datetime import datetime, timezone

import aiohttp

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from main import fetch_lbank_ohlcv
from technical_strategy_lab import run_strategy_lab


SYMBOLS = ("BTC", "ETH", "SOL")
TIMEFRAMES = ("5m", "15m", "1h")
LIMIT = 2000


async def run():
    output = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "provider": "LBank V3 public market kline",
        "category": "linear",
        "timeframes": list(TIMEFRAMES),
        "requested_candles": LIMIT,
        "execution": "PAPER_ONLY_NO_ORDERS_SENT",
        "markets": [],
    }
    timeout = aiohttp.ClientTimeout(total=45, connect=8)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for timeframe in TIMEFRAMES:
            for base in SYMBOLS:
                item = {"symbol": f"{base}/USDT", "timeframe": timeframe}
                try:
                    candles = await fetch_lbank_ohlcv(
                        session, f"{base}USDT", "linear", timeframe, limit=LIMIT
                    )
                    closed = candles[:-1]
                    report = run_strategy_lab(
                        closed, symbol=f"{base}/USDT", timeframe=timeframe,
                        risk_usdt=10.0, max_exposure_pct=20.0,
                        fee_rate=0.0006, slippage_rate=0.0005,
                        atr_mult=1.5, reward_r=2.0, max_hold_bars=24,
                        initial_equity=500.0, detail_limit=1,
                    )
                    item.update({
                        "status": "completed",
                        "candles_used": report["candles_used"],
                        "period_start_ms": report["period_start_ms"],
                        "period_end_ms": report["period_end_ms"],
                        "individual_models": {
                            key: {
                                "name_fa": value["name_fa"],
                                "signal_count": value["signal_count"],
                                "all_period": value["all_period"],
                                "out_of_sample_30pct": value["out_of_sample_30pct"],
                            }
                            for key, value in report["individual_models"].items()
                        },
                        "combined_models": {
                            key: {
                                "members": value["members"],
                                "minimum_agreeing_models": value["minimum_agreeing_models"],
                                "all_period": value["all_period"],
                                "out_of_sample_30pct": value["out_of_sample_30pct"],
                            }
                            for key, value in report["combined_models"].items()
                        },
                        "oos_ranking": report["oos_ranking"],
                        "assumptions": report["assumptions"],
                        "limitations": report["limitations"],
                    })
                except Exception as exc:
                    item.update({
                        "status": "unavailable",
                        "error_type": type(exc).__name__,
                        "message": str(exc)[:300],
                    })
                output["markets"].append(item)

    output["successful_markets"] = sum(x["status"] == "completed" for x in output["markets"])
    with open("strategy_lab_live_report.json", "w", encoding="utf-8") as handle:
        json.dump(output, handle, ensure_ascii=False, indent=2)
    print(json.dumps(output, ensure_ascii=False, indent=2))
    if output["successful_markets"] == 0:
        raise SystemExit("No LBank markets could be tested; inspect the saved report for provider errors.")


if __name__ == "__main__":
    asyncio.run(run())
