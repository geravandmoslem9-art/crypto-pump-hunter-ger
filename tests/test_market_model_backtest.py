import unittest
from market_model_backtest import _simulate, _stats


class MarketModelBacktestTests(unittest.TestCase):
    def test_stop_wins_if_stop_and_target_touch_same_bar(self):
        rows = [
            [1, 100, 100, 100, 100, 10],
            [2, 100, 120, 80, 105, 10],
        ]
        trade, exit_idx = _simulate(rows, 1, "LONG", 100, 90, 110,
                                    10, 0.0006, 0.0005, 10)
        self.assertEqual(exit_idx, 1)
        self.assertEqual(trade["exit_reason"], "stop_loss")
        self.assertLess(trade["net_pnl_usdt"], 0)

    def test_costs_are_deducted_from_profitable_trade(self):
        rows = [
            [1, 100, 100, 100, 100, 10],
            [2, 100, 120, 99, 115, 10],
        ]
        trade, _ = _simulate(rows, 1, "LONG", 100, 90, 110,
                             10, 0.001, 0.001, 10)
        self.assertEqual(trade["exit_reason"], "take_profit_2")
        self.assertLess(trade["net_pnl_usdt"], trade["gross_pnl_usdt"])

    def test_empty_stats_are_explicit_zero_not_fake_win_rate(self):
        stats = _stats([])
        self.assertEqual(stats["trades"], 0)
        self.assertEqual(stats["win_rate_percent"], 0.0)
        self.assertIsNone(stats["profit_factor"])


if __name__ == "__main__":
    unittest.main()
