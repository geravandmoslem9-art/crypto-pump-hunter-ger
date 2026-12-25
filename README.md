# AI Crypto Hunter

Advanced LBank spot/futures market analysis, multi-source crypto intelligence, whale/flow monitoring, Persian news context, backtesting and paper trading. The app does not place automatic orders.

## Multi-source intelligence API

- `GET /api/intelligence/sources` — integration catalog and readiness status for providers from the Bit24 and Wallex research lists.
- `GET /api/intelligence/asset/{symbol}` — fetch available market/on-chain/news context for a ticker such as `BTC` or `ETH`.

Provider credentials must be configured as backend environment variables (never in Android source or public GitHub files). Current supported key names include:

- `COINGECKO_API_KEY` — CoinGecko Demo/Pro API
- `COINCAP_API_KEY` — CoinCap API v3

Other credential-based sources are listed with their exact environment-variable names by `/api/intelligence/sources`; their adapters are not represented as connected until implemented and tested. Public adapters currently include Cointelegraph RSS and Coin Metrics Community API. TradingView is a chart reference, not a public data API; Skew is treated as a legacy/Coinbase Prime reference. ChatGPT is the internal analysis layer, not an external data provider.

### Provider status is explicit

The API distinguishes connected, key-required, public-feed, public-API, website-reference, legacy and pending-adapter states. Missing data is returned as unavailable; it is never fabricated or silently treated as neutral confirmation. Provider outputs are research context and do not independently create trade signals.

## Existing endpoints

- `/api/health`
- `/api/config`
- `/api/signals`
- `/api/flow/scan`
- `/api/news/radar`
- `/api/intelligence/sources`
- `/api/intelligence/asset/{symbol}`
- `/docs`

## Safety

Backtests and paper trading are simulations only. Signals require independent review; there is no guarantee of profit. API keys must be stored in the hosting provider's secret/environment settings.
