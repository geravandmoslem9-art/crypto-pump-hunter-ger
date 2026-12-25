import os
import unittest
from unittest.mock import patch

from source_integrations import SOURCE_CATALOG, source_status


class SourceCatalogTests(unittest.TestCase):
    def test_catalog_has_all_wallex_article_sources(self):
        ids = {item["id"] for item in SOURCE_CATALOG}
        expected = {
            "glassnode","messari","lunarcrush","coinmarketcap","santiment",
            "coingecko","coinmarketcal","cointelegraph","cryptomiso","skew",
            "coincap","coincheckup","cryptocompare","worldcoinindex","cryptorank",
            "intotheblock","tokenmetrics","bitdegree","chatgpt","wallex","coinmetrics","coinglass","cryptoquant","coindance","tradingview","theblock","bitcoincomnews","ethereumfoundation","thedefiant",
        }
        self.assertTrue(expected.issubset(ids))

    def test_missing_keys_are_reported_without_exposing_values(self):
        with patch.dict(os.environ, {}, clear=True):
            result = source_status()
        coingecko = next(x for x in result["sources"] if x["id"] == "coingecko")
        self.assertEqual(coingecko["status"], "needs_api_key")
        self.assertNotIn("env", coingecko)
        self.assertEqual(result["total_sources"], len(SOURCE_CATALOG))

    def test_public_and_legacy_sources_are_distinguished(self):
        result = source_status()
        by_id = {x["id"]:x for x in result["sources"]}
        self.assertEqual(by_id["cointelegraph"]["status"], "public_feed_adapter")
        self.assertEqual(by_id["skew"]["status"], "legacy_or_not_standalone")


if __name__ == "__main__":
    unittest.main()
