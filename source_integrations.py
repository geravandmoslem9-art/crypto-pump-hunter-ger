"""Multi-source crypto intelligence adapters.

API credentials are read only from environment variables; never expose keys to clients.
Unavailable/paid providers are reported explicitly and never replaced with fabricated data.
"""
import asyncio
import os
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any

import aiohttp

SOURCE_CATALOG = [
    {"id":"glassnode","name":"Glassnode","category":"onchain","env":"GLASSNODE_API_KEY","url":"https://studio.glassnode.com/","mode":"api_key"},
    {"id":"messari","name":"Messari","category":"fundamental","env":"MESSARI_API_KEY","url":"https://messari.io/","mode":"api_key"},
    {"id":"lunarcrush","name":"LunarCrush","category":"social","env":"LUNARCRUSH_API_KEY","url":"https://lunarcrush.com/","mode":"api_key"},
    {"id":"coinmarketcap","name":"CoinMarketCap","category":"market_data","env":"COINMARKETCAP_API_KEY","url":"https://coinmarketcap.com/api/","mode":"api_key"},
    {"id":"santiment","name":"Santiment","category":"onchain_social","env":"SAN_API_KEY","url":"https://academy.santiment.net/","mode":"api_key"},
    {"id":"coingecko","name":"CoinGecko","category":"market_data","env":"COINGECKO_API_KEY","url":"https://docs.coingecko.com/","mode":"adapter"},
    {"id":"coinmarketcal","name":"CoinMarketCal","category":"events","env":"COINMARKETCAL_API_KEY","url":"https://coinmarketcal.com/","mode":"api_key"},
    {"id":"cointelegraph","name":"Cointelegraph","category":"news","url":"https://cointelegraph.com/","mode":"rss"},
    {"id":"theblock","name":"The Block","category":"news","url":"https://www.theblock.co/","mode":"rss"},
    {"id":"bitcoincomnews","name":"Bitcoin.com News","category":"news","url":"https://news.bitcoin.com/","mode":"rss"},
    {"id":"ethereumfoundation","name":"Ethereum Foundation Blog","category":"protocol_news","url":"https://blog.ethereum.org/","mode":"rss"},
    {"id":"thedefiant","name":"The Defiant","category":"defi_news","url":"https://thedefiant.io/","mode":"rss"},
    {"id":"cryptomiso","name":"CryptoMiso","category":"developer_activity","url":"https://cryptomiso.com/","mode":"website"},
    {"id":"skew","name":"Skew / Coinbase Prime","category":"derivatives","url":"https://prime.coinbase.com/","mode":"legacy"},
    {"id":"coincap","name":"CoinCap","category":"market_data","env":"COINCAP_API_KEY","url":"https://pro.coincap.io/api-docs/","mode":"adapter"},
    {"id":"coincheckup","name":"CoinCheckup","category":"fundamental_social","url":"https://coincheckup.com/","mode":"website"},
    {"id":"cryptocompare","name":"CryptoCompare / CoinDesk Data","category":"market_data","env":"CRYPTOCOMPARE_API_KEY","url":"https://data.coindesk.com/","mode":"api_key"},
    {"id":"worldcoinindex","name":"WorldCoinIndex","category":"market_data","env":"WORLDCOININDEX_API_KEY","url":"https://www.worldcoinindex.com/","mode":"api_key"},
    {"id":"cryptorank","name":"CryptoRank","category":"fundraising","env":"CRYPTORANK_API_KEY","url":"https://cryptorank.io/","mode":"api_key"},
    {"id":"intotheblock","name":"IntoTheBlock","category":"onchain","env":"INTOTHEBLOCK_API_KEY","url":"https://www.intotheblock.com/","mode":"api_key"},
    {"id":"tokenmetrics","name":"Token Metrics","category":"ai_research","env":"TOKENMETRICS_API_KEY","url":"https://www.tokenmetrics.com/","mode":"api_key"},
    {"id":"bitdegree","name":"BitDegree Analytics","category":"research","url":"https://www.bitdegree.org/","mode":"website"},
    {"id":"chatgpt","name":"ChatGPT analysis engine","category":"ai_analysis","url":"https://chatgpt.com/","mode":"internal"},
    {"id":"wallex","name":"Wallex research/news","category":"iranian_research","url":"https://wallex.ir/","mode":"website"},
    {"id":"coinmetrics","name":"Coin Metrics Community","category":"onchain_market","url":"https://community-api.coinmetrics.io/v4/","mode":"public_api"},
    {"id":"coinglass","name":"CoinGlass","category":"derivatives","env":"COINGLASS_API_KEY","url":"https://www.coinglass.com/","mode":"api_key"},
    {"id":"cryptoquant","name":"CryptoQuant","category":"exchange_flows","env":"CRYPTOQUANT_API_KEY","url":"https://cryptoquant.com/","mode":"api_key"},
    {"id":"coindance","name":"Coin Dance","category":"bitcoin_network","url":"https://coin.dance/","mode":"website"},
    {"id":"tradingview","name":"TradingView","category":"charts_technical","url":"https://www.tradingview.com/","mode":"chart_reference"},
]

def source_status() -> dict[str, Any]:
    rows = []
    for source in SOURCE_CATALOG:
        row = {k:v for k,v in source.items() if k != "env"}
        env_name = source.get("env")
        if source["mode"] == "adapter":
            row["status"] = "connected" if env_name and os.getenv(env_name) else "needs_api_key"
        elif source["mode"] == "rss":
            row["status"] = "public_feed_adapter"
        elif source["mode"] == "public_api":
            row["status"] = "public_api_adapter"
        elif source["mode"] == "legacy":
            row["status"] = "legacy_or_not_standalone"
        elif source["mode"] == "internal":
            row["status"] = "internal_engine"
        elif source["mode"] == "website":
            row["status"] = "website_reference_only"
        else:
            row["status"] = "needs_api_key" if env_name and not os.getenv(env_name) else "credentials_configured_adapter_pending"
        row["credential_variable"] = env_name if env_name else None
        rows.append(row)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total_sources": len(rows),
        "sources": rows,
        "security": "API keys are server-side environment variables and are never returned.",
        "note": "A listed website is not considered API-connected until its official API adapter is implemented and tested.",
    }

async def _get_json(session: aiohttp.ClientSession, url: str, headers=None, params=None):
    async with session.get(url, headers=headers or {}, params=params or {}) as response:
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}")
        return await response.json(content_type=None)

async def _coingecko(session, symbol: str):
    key = os.getenv("COINGECKO_API_KEY")
    if not key:
        return {"status":"needs_api_key","required":"COINGECKO_API_KEY"}
    data = await _get_json(
        session, "https://api.coingecko.com/api/v3/coins/markets",
        headers={"x-cg-demo-api-key":key},
        params={"vs_currency":"usd","symbols":symbol.lower(),"order":"market_cap_desc","per_page":20,"page":1,"sparkline":"false"},
    )
    rows = data if isinstance(data, list) else []
    exact = [row for row in rows if str(row.get("symbol", "")).upper() == symbol.upper()]
    return {"status":"ok","provider":"CoinGecko","data":exact[:10],
            "match_policy":"exact_symbol_only","matches":len(exact)}

async def _coincap(session, symbol: str):
    key = os.getenv("COINCAP_API_KEY")
    if not key:
        return {"status":"needs_api_key","required":"COINCAP_API_KEY"}
    data = await _get_json(
        session, "https://rest.coincap.io/v3/assets",
        headers={"Authorization":f"Bearer {key}"},
        params={"search":symbol.upper(),"limit":10},
    )
    rows = data.get("data", []) if isinstance(data, dict) else []
    exact = [row for row in rows if str(row.get("symbol", "")).upper() == symbol.upper()]
    return {"status":"ok","provider":"CoinCap","data":exact[:10],
            "match_policy":"exact_symbol_only","matches":len(exact)}

async def _coinmetrics(session, symbol: str):
    asset = symbol.lower()
    data = await _get_json(
        session, "https://community-api.coinmetrics.io/v4/timeseries/asset-metrics",
        params={"assets":asset,"metrics":"PriceUSD,AdrActCnt","frequency":"1d","page_size":1},
    )
    rows = data.get("data", []) if isinstance(data,dict) else []
    return {"status":"ok","provider":"Coin Metrics Community","data":rows}

async def _cointelegraph(session, symbol: str):
    async with session.get("https://cointelegraph.com/rss") as response:
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}")
        raw = await response.text()
    root = ET.fromstring(raw)
    token = symbol.upper()
    aliases = {"BTC": ("BITCOIN",), "ETH": ("ETHEREUM", "ETHER")}.get(token, ())
    import re
    ticker_pattern = re.compile(r"(?<![A-Z0-9])" + re.escape(token) + r"(?![A-Z0-9])")
    items = []
    for item in root.findall(".//item"):
        title = item.findtext("title") or ""
        description = item.findtext("description") or ""
        text = (title + " " + description).upper()
        if ticker_pattern.search(text) or any(alias in text for alias in aliases):
            items.append({
                "title":title,"description":description[:500],
                "url":item.findtext("link") or "",
                "published_at":item.findtext("pubDate") or "",
                "source":"Cointelegraph RSS",
            })
        if len(items) >= 10:
            break
    return {"status":"ok","provider":"Cointelegraph","data":items}

async def asset_intelligence(symbol: str) -> dict[str, Any]:
    clean = symbol.strip().upper().replace("/USDT","").replace("USDT","")
    if not clean or len(clean) > 20 or not clean.isalnum():
        raise ValueError("symbol must be a base-asset ticker such as BTC or ETH")
    timeout = aiohttp.ClientTimeout(total=15, connect=5)
    connector = aiohttp.TCPConnector(limit=4)
    async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
        jobs = {
            "coingecko":_coingecko(session,clean),
            "coincap":_coincap(session,clean),
            "coinmetrics":_coinmetrics(session,clean),
            "cointelegraph":_cointelegraph(session,clean),
        }
        names = list(jobs)
        results = await asyncio.gather(*jobs.values(), return_exceptions=True)
    providers = {}
    for name, result in zip(names,results):
        if isinstance(result,Exception):
            providers[name] = {"status":"unavailable","error":type(result).__name__,"message":str(result)[:160]}
        else:
            providers[name] = result
    return {
        "symbol":clean,
        "generated_at":datetime.now(timezone.utc).isoformat(),
        "providers_queried":len(providers),
        "providers_succeeded":sum(1 for x in providers.values() if x.get("status")=="ok"),
        "providers":providers,
        "signal_policy":"No trade signal is created from a single provider; missing sources remain unavailable and are not imputed.",
    }
