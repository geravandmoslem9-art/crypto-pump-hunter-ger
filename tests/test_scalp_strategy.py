import unittest

from scalp_strategy import run_scalp_backtest, run_scalp_walk_forward


def candles(count, interval_ms, base=100.0):
    rows = []
    price = base
    for i in range(count):
        previous = price
        price += 0.04
        rows.append([1_700_000_000_000 + i * interval_ms,
                     previous, price + 0.04, previous - 0.02, price, 1000.0 + (i % 7) * 10])
    return rows


class MultiTimeframeScalpTests(unittest.TestCase):
    def test_strategy_is_paper_only_and_uses_three_timeframes(self):
        one = candles(900, 60_000)
        five = candles(300, 300_000)
        fifteen = candles(150, 900_000)
        result = run_scalp_backtest(one, five, fifteen, symbol="BTCUSDT", risk_usdt=15)
        self.assertEqual(result["execution"], "paper_only_no_orders_sent")
        self.assertEqual(result["candles_used"], {"1m": 900, "5m": 300, "15m": 150})
        self.assertEqual(result["risk_usdt_per_trade"], 15)
        self.assertIn("max_drawdown_percent", result["stats"])
        self.assertTrue(all(t["execution"] == "paper_only" for t in result["trades"]))

    def test_walk_forward_has_three_sequential_folds(self):
        one = candles(1200, 60_000)
        five = candles(500, 300_000)
        fifteen = candles(250, 900_000)
        result = run_scalp_walk_forward(one, five, fifteen, symbol="BTCUSDT", folds=3)
        self.assertEqual(len(result["folds"]), 3)
        self.assertEqual(result["execution"], "paper_only_no_orders_sent")
        self.assertEqual(result["out_of_sample"]["trades"],
                         sum(x["out_of_sample_trades"] for x in result["folds"]))

    def test_risk_budget_cannot_exceed_15(self):
        with self.assertRaisesRegex(ValueError, "no more than 15"):
            run_scalp_backtest(candles(150, 60_000), candles(100, 300_000),
                               candles(100, 900_000), symbol="BTCUSDT", risk_usdt=16)


if __name__ == "__main__":
    unittest.main()
