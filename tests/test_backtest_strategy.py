import unittest

from backtest_strategy import run_strategy_backtest


def make_candles(count=180):
    rows = []
    price = 100.0
    for i in range(count):
        # Deterministic rising market with periodic pullbacks and volume bursts.
        change = 0.18 if (i % 24) < 18 else -0.08
        previous = price
        price = max(10.0, price + change)
        high = max(previous, price) + 0.35
        low = min(previous, price) - 0.35
        volume = 1000.0 if i % 10 else 1800.0
        rows.append([1_700_000_000_000 + i * 14_400_000, previous, high, low, price, volume])
    return rows


class StrategyBacktestTests(unittest.TestCase):
    def test_returns_paper_only_report_and_metrics(self):
        result = run_strategy_backtest(make_candles(), symbol="BTCUSDT", risk_usdt=10)
        self.assertEqual(result["execution"], "paper_only_no_orders_sent")
        self.assertEqual(result["risk_usdt_per_trade"], 10)
        self.assertEqual(result["candles_used"], 180)
        self.assertIn("max_drawdown_percent", result["stats"])
        self.assertIn("long", result["stats"])
        self.assertIn("short", result["stats"])

    def test_rejects_insufficient_history(self):
        with self.assertRaisesRegex(ValueError, "at least 80"):
            run_strategy_backtest(make_candles(50), symbol="BTCUSDT")

    def test_rejects_non_positive_risk(self):
        with self.assertRaisesRegex(ValueError, "risk_usdt"):
            run_strategy_backtest(make_candles(), symbol="BTCUSDT", risk_usdt=0)


if __name__ == "__main__":
    unittest.main()
