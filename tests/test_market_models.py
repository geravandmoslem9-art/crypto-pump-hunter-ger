import unittest
from market_models import analyze_futures, analyze_spot, analyze_meme_surge, aggregate_four_hour, closed_candles


def candles(count, interval, drift=0.01, volume=1000.0):
    rows=[]
    price=100.0
    for i in range(count):
        previous=price
        price *= 1 + drift
        rows.append([i*interval, previous, max(previous,price)*1.002,
                     min(previous,price)*0.998, price, volume*(1+(i%5)*0.1)])
    return rows


class IndependentMarketModelTests(unittest.TestCase):
    def test_futures_model_is_analysis_only(self):
        result=analyze_futures(candles(120,60000),candles(120,300000),candles(120,900000),"BTCUSDT")
        self.assertEqual(result["model"],"futures_hunter_v1")
        self.assertEqual(result["market"],"linear")
        self.assertEqual(result["execution"],"analysis_only_no_orders_sent")
        self.assertIn(result["signal"],{"LONG","SHORT","WAIT"})

    def test_spot_model_never_emits_short(self):
        result=analyze_spot(candles(120,3600000),candles(120,14400000),"BTC_USDT")
        self.assertEqual(result["model"],"spot_trend_hunter_v1")
        self.assertEqual(result["market"],"spot")
        self.assertIn(result["signal"],{"BUY_CANDIDATE","WAIT"})
        self.assertEqual(result["execution"],"analysis_only_no_orders_sent")

    def test_meme_model_reports_risk_flags_and_no_guarantees(self):
        result=analyze_meme_surge(candles(120,300000,drift=0.002,volume=10000),
                                  candles(120,900000,drift=0.002,volume=10000),
                                  "DOGE_USDT",turnover_usdt=100000)
        self.assertEqual(result["model"],"meme_surge_hunter_v1")
        self.assertIn("risk_flags",result)
        self.assertIn("warning",result)
        self.assertEqual(result["execution"],"analysis_only_no_orders_sent")

    def test_four_hour_aggregation_uses_only_complete_bars(self):
        hourly = candles(300, 3600000)
        aggregated = aggregate_four_hour(hourly, now_ms=int(hourly[-1][0] + 3600000))
        self.assertGreaterEqual(len(aggregated), 60)
        self.assertTrue(all(int(row[0]) % 14400000 == 0 for row in aggregated))
        self.assertTrue(all(int(aggregated[i][0])-int(aggregated[i-1][0]) == 14400000
                            for i in range(1, len(aggregated))))

    def test_closed_candles_drops_current_partial_bar(self):
        rows = candles(4, 60000)
        kept = closed_candles(rows, 60000, now_ms=int(rows[-1][0] + 30000))
        self.assertEqual(len(kept), 3)
        self.assertTrue(all(int(row[0]) + 60000 <= rows[-1][0] + 30000 for row in kept))

    def test_insufficient_data_is_rejected(self):
        with self.assertRaises(ValueError):
            analyze_spot(candles(30,3600000),candles(30,14400000),"BTC_USDT")


if __name__ == "__main__":
    unittest.main()
