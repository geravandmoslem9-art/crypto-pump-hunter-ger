import unittest

from backtest_strategy import _adx, run_strategy_backtest, run_walk_forward_backtest


def make_candles(count=180):
    rows = []
    price = 100.0
    for i in range(count):
        change = 0.18 if (i % 24) < 18 else -0.08
        previous = price
        price = max(10.0, price + change)
        high = max(previous, price) + 0.35
        low = min(previous, price) - 0.35
        volume = 1000.0 if i % 10 else 1800.0
        rows.append([1_700_000_000_000 + i * 14_400_000, previous, high, low, price, volume])
    return rows


class StrategyBacktestTests(unittest.TestCase):
    # Regression coverage for the conservative, paper-only strategy rules.
    def test_returns_paper_only_report_and_metrics(self):
        result = run_strategy_backtest(make_candles(), symbol="BTCUSDT", risk_usdt=10)
        self.assertEqual(result["execution"], "paper_only_no_orders_sent")
        self.assertEqual(result["risk_usdt_per_trade"], 10)
        self.assertEqual(result["candles_used"], 180)
        self.assertIn("max_drawdown_percent", result["stats"])
        self.assertIn("long", result["stats"])
        self.assertIn("short", result["stats"])
        self.assertTrue(all(x["execution"] == "paper_only" for x in result["trades"]))

    def test_adx_is_finite_and_non_negative(self):
        value = _adx(make_candles(100))
        self.assertGreaterEqual(value, 0)
        self.assertLessEqual(value, 100)

    def test_walk_forward_uses_only_each_fold_test_signals(self):
        result = run_walk_forward_backtest(make_candles(240), symbol="BTCUSDT", folds=3)
        self.assertEqual(result["execution"], "paper_only_no_orders_sent")
        self.assertEqual(len(result["folds"]), 3)
        self.assertEqual(result["out_of_sample"]["trades"],
                         sum(f["out_of_sample_trades"] for f in result["folds"]))
        self.assertTrue(all(x["execution"] == "paper_only" for x in result["trades"]))

    def test_walk_forward_rejects_short_history(self):
        with self.assertRaisesRegex(ValueError, "at least"):
            run_walk_forward_backtest(make_candles(120), symbol="BTCUSDT", folds=3)

    def test_rejects_insufficient_history(self):
        with self.assertRaisesRegex(ValueError, "at least 80"):
            run_strategy_backtest(make_candles(50), symbol="BTCUSDT")

    def test_rejects_non_positive_risk(self):
        with self.assertRaisesRegex(ValueError, "risk_usdt"):
            run_strategy_backtest(make_candles(), symbol="BTCUSDT", risk_usdt=0)


if __name__ == "__main__":
    unittest.main()
