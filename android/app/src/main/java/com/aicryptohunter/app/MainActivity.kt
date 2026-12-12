
package com.aicryptohunter.app

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

private const val LBANK_URL =
    "https://geravandmoslem9-art.github.io/crypto-pump-hunter-ger/data/lbank_tickers.json"

private const val CMC_URL =
    "https://geravandmoslem9-art.github.io/crypto-pump-hunter-ger/data/cmc_listings.json"

data class MarketCoin(
    val name: String,
    val symbol: String,
    val price: Double,
    val change: Double,
    val volume: Double,
    val marketCap: Double = 0.0,
    val rank: Int = 0
)

data class MarketData(
    val lbank: List<MarketCoin>,
    val cmc: List<MarketCoin>,
    val updated: String
)

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            MaterialTheme(colorScheme = darkColorScheme()) {
                HunterScreen()
            }
        }
    }
}

fun fetchJson(url: String): JSONObject {
    val connection = URL(url).openConnection() as HttpURLConnection
    connection.connectTimeout = 15000
    connection.readTimeout = 15000
    connection.requestMethod = "GET"

    try {
        return JSONObject(
            connection.inputStream.bufferedReader().use { it.readText() }
        )
    } finally {
        connection.disconnect()
    }
}

fun number(value: String?): Double {
    return value?.toDoubleOrNull() ?: 0.0
}

fun loadMarketData(): MarketData {
    val lbankJson = fetchJson(LBANK_URL)
    val cmcJson = fetchJson(CMC_URL)

    val lbankArray = lbankJson.optJSONArray("data")
    val lbankList = mutableListOf<MarketCoin>()

    if (lbankArray != null) {
        for (i in 0 until lbankArray.length()) {
            val item = lbankArray.getJSONObject(i)
            val ticker = item.optJSONObject("ticker") ?: continue

            val symbol = item.optString("symbol")
                .uppercase()
                .removeSuffix("_USDT")

            lbankList.add(
                MarketCoin(
                    name = symbol,
                    symbol = symbol,
                    price = number(ticker.optString("latest")),
                    change = number(ticker.optString("change")),
                    volume = number(ticker.optString("turnover"))
                )
            )
        }
    }

    val cmcArray = cmcJson.optJSONArray("data")
    val cmcList = mutableListOf<MarketCoin>()

    if (cmcArray != null) {
        for (i in 0 until cmcArray.length()) {
            val item = cmcArray.getJSONObject(i)
            val quote = item.optJSONObject("quote")
                ?.optJSONObject("USD") ?: continue

            cmcList.add(
                MarketCoin(
                    name = item.optString("name"),
                    symbol = item.optString("symbol"),
                    price = quote.optDouble("price", 0.0),
                    change = quote.optDouble("percent_change_24h", 0.0),
                    volume = quote.optDouble("volume_24h", 0.0),
                    marketCap = quote.optDouble("market_cap", 0.0),
                    rank = item.optInt("cmc_rank", 0)
                )
            )
        }
    }

    return MarketData(
        lbank = lbankList.sortedByDescending { it.volume },
        cmc = cmcList.sortedBy { it.rank },
        updated = lbankJson.optString("updated_at")
    )
}

fun formatNumber(value: Double): String {
    return when {
        value >= 1_000_000_000 ->
            "%.2f B".format(value / 1_000_000_000)
        value >= 1_000_000 ->
            "%.2f M".format(value / 1_000_000)
        value >= 1_000 ->
            "%.2f K".format(value / 1_000)
        else -> "%.8f".format(value)
    }
}
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun HunterScreen() {
    var status by remember { mutableStateOf("در حال دریافت اطلاعات بازار...") }
    var lbank by remember { mutableStateOf(emptyList<MarketCoin>()) }
    var cmc by remember { mutableStateOf(emptyList<MarketCoin>()) }
    var updated by remember { mutableStateOf("") }
    var loading by remember { mutableStateOf(false) }

    val scope = rememberCoroutineScope()

    fun refreshData() {
        scope.launch {
            loading = true
            status = "در حال اتصال به منابع داده..."

            try {
                val result = withContext(Dispatchers.IO) {
                    loadMarketData()
                }

                lbank = result.lbank
                cmc = result.cmc
                updated = result.updated

                status = "دریافت اطلاعات با موفقیت انجام شد."
            } catch (e: Exception) {
                status = "خطا در دریافت اطلاعات: ${e.message}"
            } finally {
                loading = false
            }
        }
    }

    LaunchedEffect(Unit) {
        refreshData()
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("AI Crypto Hunter") }
            )
        }
    ) { padding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding)
                .padding(12.dp)
        ) {
            Text(
                "شکارچی فرصت‌های بازار ارز دیجیتال",
                style = MaterialTheme.typography.titleLarge
            )

            Spacer(Modifier.height(8.dp))

            Text("بازار هدف: LBank")
            Text("منابع اطلاعات: LBank و CoinMarketCap")

            Spacer(Modifier.height(10.dp))

            Button(
                onClick = { refreshData() },
                enabled = !loading,
                modifier = Modifier.fillMaxWidth()
            ) {
                Text(if (loading) "در حال دریافت..." else "به‌روزرسانی اطلاعات بازار")
            }

            Spacer(Modifier.height(8.dp))
            Text(status, style = MaterialTheme.typography.bodyMedium)

            if (updated.isNotBlank()) {
                Text(
                    "آخرین به‌روزرسانی داده‌ها: $updated",
                    style = MaterialTheme.typography.bodySmall
                )
            }

            Spacer(Modifier.height(12.dp))

            LazyColumn(
                modifier = Modifier.weight(1f),
                verticalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                item {
                    Text(
                        "LBank | بازارهای دارای بیشترین حجم",
                        style = MaterialTheme.typography.titleMedium
                    )
                }

                items(lbank.take(20)) { coin ->
                    MarketCard(coin, false)
                }

                item {
                    Spacer(Modifier.height(12.dp))
                    Text(
                        "CoinMarketCap | رتبه‌بندی بازار",
                        style = MaterialTheme.typography.titleMedium
                    )
                }

                items(cmc.take(20)) { coin ->
                    MarketCard(coin, true)
                }
            }

            Text(
                "اطلاعات بازار برای تحلیل است؛ این صفحه هنوز سیگنال قطعی یا سفارش معاملاتی صادر نمی‌کند.",
                style = MaterialTheme.typography.bodySmall
            )
        }
    }
}

@Composable
fun MarketCard(coin: MarketCoin, isCmc: Boolean) {
    Card(modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(12.dp)) {
            Text(
                "${coin.name} (${coin.symbol})",
                style = MaterialTheme.typography.titleMedium
            )

            Text("قیمت: ${formatNumber(coin.price)} USD")
            Text("تغییر ۲۴ ساعته: ${"%.2f".format(coin.change)}%")
            Text("حجم ۲۴ ساعته: ${formatNumber(coin.volume)} USD")

            if (isCmc) {
                Text("رتبه: ${coin.rank}")
                Text("ارزش بازار: ${formatNumber(coin.marketCap)} USD")
            }
        }
    }
}
