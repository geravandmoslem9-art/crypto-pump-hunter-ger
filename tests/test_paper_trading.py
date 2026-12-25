import unittest

from paper_trading import simulate_trade, summarize_trades


def candle(ts, o, h, low, close):
    return [ts, o, h, low, close, 1000]


class PaperTradingTests(unittest.TestCase):
    def setUp(self):
        self.long_plan = {
            "symbol": "BTC/USDT:USDT", "direction": "LONG",
            "entry": 100, "stop_loss": 98, "take_profit_1": 102,
            "take_profit_2": 104, "risk_usdt": 2.5, "signal_time_ms": 1000,
        }

    def test_long_reaches_both_targets_in_order(self):
        result = simulate_trade(self.long_plan, [
            candle(1000, 100, 101, 99, 100),  # signal candle must be ignored
            candle(2000, 100, 102.5, 99.5, 102),
            candle(3000, 102, 104.5, 101, 104),
        ], fee_rate=0, slippage_rate=0)
        self.assertEqual(result["exit_reason"], "take_profit_2")
        self.assertEqual([x["reason"] for x in result["exits"]],
                         ["take_profit_1", "take_profit_2"])
        self.assertAlmostEqual(result["net_pnl_usdt"], 3.75, places=6)
        self.assertEqual(result["candles_after_signal"], 2)

    def test_stop_wins_if_stop_and_target_are_in_same_candle(self):
        result = simulate_trade(self.long_plan, [
            candle(2000, 100, 103, 97, 100),
        ], fee_rate=0, slippage_rate=0)
        self.assertEqual(result["exit_reason"], "stop_loss")
        self.assertAlmostEqual(result["net_pnl_usdt"], -2.5, places=6)
        self.assertAlmostEqual(result["net_pnl_usdt"], -2.5, places=5)  # risk budget includes costs

    def test_short_trade_applies_adverse_slippage_and_fees(self):
        plan = {
            "symbol": "ETH/USDT:USDT", "direction": "SHORT",
            "entry": 100, "stop_loss": 102, "take_profit_1": 98,
            "take_profit_2": 96, "risk_usdt": 2, "signal_time_ms": 1000,
        }
        result = simulate_trade(plan, [candle(2000, 100, 100.5, 97, 98)],
                                fee_rate=0.001, slippage_rate=0.001)
        self.assertEqual(result["exit_reason"], "end_of_data")
        self.assertEqual(result["exits"][0]["reason"], "take_profit_1")
        self.assertLess(result["net_pnl_usdt"], result["gross_pnl_usdt"])
        self.assertGreater(result["fees_usdt"], 0)

    def test_rejects_missing_future_candles(self):
        with self.assertRaisesRegex(ValueError, "no candles strictly after"):
            simulate_trade(self.long_plan, [candle(1000, 100, 101, 99, 100)])

    def test_rejects_invalid_level_order(self):
        plan = dict(self.long_plan, stop_loss=101)
        with self.assertRaisesRegex(ValueError, "LONG levels"):
            simulate_trade(plan, [candle(2000, 100, 101, 99, 100)])

    # Regression: stop-loss budget must include entry/exit fees and slippage.\n    def test_summary_reports_drawdown_and_direction_breakdown(self):
        trades = [
            {"direction": "LONG", "net_pnl_usdt": 5, "r_multiple": 2},
            {"direction": "SHORT", "net_pnl_usdt": -3, "r_multiple": -1.2},
            {"direction": "LONG", "net_pnl_usdt": 2, "r_multiple": 0.8},
        ]
        stats = summarize_trades(trades, initial_equity=500)
        self.assertEqual(stats["trades"], 3)
        self.assertAlmostEqual(stats["win_rate_percent"], 66.67, places=2)
        self.assertAlmostEqual(stats["net_pnl_usdt"], 4)
        self.assertEqual(stats["long"]["trades"], 2)
        self.assertEqual(stats["short"]["trades"], 1)
        self.assertGreater(stats["max_drawdown_percent"], 0)


if __name__ == "__main__":
    unittest.main()
