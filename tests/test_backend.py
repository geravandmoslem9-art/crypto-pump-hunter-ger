import unittest

from main import analyze, atr, classify_market_asset, ema, num, rsi


class IndicatorTests(unittest.TestCase):
    def test_ema_returns_none_for_insufficient_history(self):
        self.assertIsNone(ema([1.0], 2))

    def test_ema_calculates_recursively(self):
        self.assertAlmostEqual(ema([1.0, 2.0, 3.0], 2), 2.5555555556, places=8)

    def test_rsi_flat_market_is_neutral(self):
        self.assertEqual(rsi([10.0] * 30), 50.0)

    def test_rsi_rising_and_falling_extremes(self):
        self.assertEqual(rsi([float(i) for i in range(30)]), 100.0)
        self.assertEqual(rsi([float(30 - i) for i in range(30)]), 0.0)

    def test_atr_uses_true_range(self):
        candles = [
            [1, 10, 12, 9, 11, 100],
            [2, 11, 13, 10, 12, 100],
            [3, 12, 14, 11, 13, 100],
        ]
        self.assertAlmostEqual(atr(candles, 2), 3.0)

    def test_num_rejects_non_finite_values(self):
        self.assertEqual(num("nan", 7.0), 7.0)
        self.assertEqual(num("inf", 7.0), 7.0)

    def test_asset_class_heuristic_flags_equity_like_symbols(self):
        self.assertFalse(classify_market_asset("AAPL/USDT")["standard_crypto_candidate"])
        self.assertTrue(classify_market_asset("BTC/USDT")["standard_crypto_candidate"])

    def test_analyzer_rejects_insufficient_candles_with_reason(self):
        candles = [[i, 1, 2, 0.5, 1, 100] for i in range(60)]
        reasons = []
        result = analyze("BTC/USDT", candles, candles, candles, {}, 2.5, diagnostics=reasons)
        self.assertIsNone(result)
        self.assertEqual(reasons, ["insufficient_candles"])


if __name__ == "__main__":
    unittest.main()
