import unittest

from scalp_strategy import run_scalp_backtest, run_scalp_walk_forward, run_strategy_lab_walk_forward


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
        if result["trades"]:
            for field in ("position_notional_usdt", "stop_distance_percent",
                          "estimated_entry_fee_usdt", "estimated_stop_fee_usdt",
                          "estimated_round_trip_slippage_usdt"):
                self.assertIn(field, result["trades"][0])
            self.assertGreater(result["trades"][0]["position_notional_usdt"], 0)

    def test_walk_forward_has_three_sequential_folds(self):
        one = candles(1500, 60_000)
        five = candles(500, 300_000)
        fifteen = candles(250, 900_000)
        result = run_scalp_walk_forward(one, five, fifteen, symbol="BTCUSDT", folds=3)
        self.assertEqual(len(result["folds"]), 3)
        self.assertEqual(result["execution"], "paper_only_no_orders_sent")
        self.assertEqual(result["out_of_sample"]["trades"],
                         sum(x["out_of_sample_trades"] for x in result["folds"]))

    def test_strategy_lab_compares_four_fixed_paper_strategies(self):
        one = candles(2000, 60_000)
        five = candles(600, 300_000)
        fifteen = candles(350, 900_000)
        result = run_strategy_lab_walk_forward(
            one, five, fifteen, symbol="BTCUSDT", risk_usdt=15, folds=3
        )
        base_modes = {"adaptive_hybrid", "raschke_pullback", "donchian_breakout", "elder_impulse"}
        expected = base_modes | {f"reverse_{mode}" for mode in base_modes} | {"ai_hunter_x9"}
        self.assertEqual(set(result["strategies"]), expected)
        self.assertEqual(result["new_model"], "ai_hunter_x9")
        self.assertEqual(result["execution"], "paper_only_no_orders_sent")
        self.assertEqual(set(result["original_modes"]), base_modes)
        self.assertEqual(set(result["reversed_modes"]), {f"reverse_{mode}" for mode in base_modes})
        for key, strategy in result["strategies"].items():
            self.assertEqual(strategy["execution"], "paper_only_no_orders_sent")
            self.assertEqual(len(strategy["folds"]), 3)
            if key.startswith("reverse_"):
                self.assertEqual(strategy["direction_mode"], "reversed")
                self.assertEqual(strategy["strategy_mode"], key.removeprefix("reverse_"))
            else:
                self.assertEqual(strategy["direction_mode"], "original")
                self.assertEqual(strategy["strategy_mode"], key)

    def test_risk_budget_cannot_exceed_15(self):
        with self.assertRaisesRegex(ValueError, "no more than 15"):
            run_scalp_backtest(candles(150, 60_000), candles(100, 300_000),
                               candles(100, 900_000), symbol="BTCUSDT", risk_usdt=16)


if __name__ == "__main__":
    unittest.main()
