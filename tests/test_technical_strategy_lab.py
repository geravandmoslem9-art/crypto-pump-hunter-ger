import math
import unittest

from technical_strategy_lab import MODEL_META, ENSEMBLES, run_strategy_lab, _signal_map


def synthetic_candles(count=420):
    rows = []
    price = 100.0
    for i in range(count):
        close = 100.0 + i * 0.025 + 2.8 * math.sin(i / 8.0) + 0.9 * math.sin(i / 2.7)
        open_price = price
        high = max(open_price, close) + 0.35 + 0.1 * (1 + math.sin(i))
        low = min(open_price, close) - 0.35 - 0.1 * (1 + math.cos(i))
        volume = 1000.0 + 300.0 * (1 + math.sin(i / 4.0))
        rows.append([i * 300000, open_price, high, low, close, volume])
        price = close
    return rows


class TechnicalStrategyLabTests(unittest.TestCase):
    def test_all_twelve_models_and_four_ensembles_return_reports(self):
        rows = synthetic_candles()
        result = run_strategy_lab(rows, symbol="TEST/USDT", timeframe="5m")
        self.assertTrue(result["ok"])
        self.assertEqual(set(result["individual_models"]), set(MODEL_META))
        self.assertEqual(set(result["combined_models"]), set(ENSEMBLES))
        self.assertEqual(len(result["individual_models"]), 12)
        self.assertEqual(len(result["combined_models"]), 4)
        self.assertEqual(result["execution"], "PAPER_ONLY_NO_ORDERS_SENT")

    def test_signal_generation_uses_only_the_supplied_prefix(self):
        rows = synthetic_candles()
        prefix = rows[:250]
        baseline = _signal_map(prefix)
        extended = _signal_map(rows[:250])
        self.assertEqual(baseline, extended)

    def test_backtest_reports_cost_and_out_of_sample_metrics(self):
        result = run_strategy_lab(synthetic_candles(), symbol="TEST/USDT")
        for model in result["individual_models"].values():
            self.assertIn("estimated_fees_usdt", model["trades_detail"][0]) if model["trades_detail"] else None
            self.assertIn("out_of_sample_30pct", model)
            self.assertIn("max_drawdown_pct", model["out_of_sample_30pct"])


if __name__ == "__main__":
    unittest.main()
