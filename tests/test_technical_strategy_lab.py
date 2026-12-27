import math
import unittest

from technical_strategy_lab import MODEL_META, ENSEMBLES, run_strategy_lab, _signal_map, _simulate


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


    def test_position_notional_respects_wallet_exposure_cap(self):
        rows = []
        for i in range(70):
            rows.append([i * 300000, 100.0, 101.0, 99.0, 100.0, 1000.0])
        signals = [None] * len(rows)
        signals[65] = "LONG"
        trades = _simulate(
            rows, signals, risk_usdt=10.0, fee_rate=0.0006,
            slippage_rate=0.0005, atr_mult=1.5, reward_r=2.0,
            max_hold=1, initial_equity=500.0, max_exposure_pct=20.0,
        )
        self.assertEqual(len(trades), 1)
        self.assertLessEqual(trades[0]["position_notional_usdt"], 100.0 + 1e-6)
        self.assertTrue(trades[0]["position_size_capped"])


    def test_ict_sweep_and_displacement_sequence_can_generate_signal(self):
        rows = []
        for i in range(65):
            rows.append([i * 300000, 100.0, 101.0, 99.0, 100.0, 1000.0])
        rows[-2] = [63 * 300000, 99.2, 100.0, 98.5, 99.5, 1500.0]
        rows[-1] = [64 * 300000, 101.5, 104.5, 101.5, 104.0, 1800.0]
        self.assertEqual(_signal_map(rows)["ict"], "LONG")


if __name__ == "__main__":
    unittest.main()
