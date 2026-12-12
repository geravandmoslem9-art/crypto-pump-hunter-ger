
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
import java.util.Locale
import kotlin.math.abs
import kotlin.math.max

data class Candle(
    val high: Double,
    val low: Double,
    val close: Double,
    val volume: Double
)

data class Signal(
    val symbol: String,
    val side: String,
    val score: Int,
    val entry: Double,
    val stop: Double,
    val target1: Double,
    val target2: Double,
    val rsi: Double,
    val volumeRatio: Double,
    val reasons: List<String>
)

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            MaterialTheme(colorScheme = darkColorScheme()) {
                SignalScreen()
            }
        }
    }
}

private fun apiPost(path: String, body: JSONObject): JSONObject {
    val connection = URL(
        "https://openapi.lbank.com$path"
    ).openConnection() as HttpURLConnection

    connection.requestMethod = "POST"
    connection.connectTimeout = 15000
    connection.readTimeout = 20000
    connection.doOutput = true
    connection.setRequestProperty("Content-Type", "application/json")
    connection.setRequestProperty("Accept", "application/json")
    connection.setRequestProperty(
        "ex-timestamp",
        (System.currentTimeMillis() * 1000000L).toString()
    )

    try {
        connection.outputStream.use {
            it.write(body.toString().toByteArray(Charsets.UTF_8))
        }

        val stream = if (connection.responseCode in 200..299) {
            connection.inputStream
        } else {
            connection.errorStream
        }

        val result = JSONObject(
            stream.bufferedReader().use { it.readText() }
        )

        if (connection.responseCode !in 200..299 ||
            result.optInt("code", 200) != 200
        ) {
            throw Exception(result.optString("message", "خطای API"))
        }

        return result
    } finally {
        connection.disconnect()
    }
}

private fun getTickers(): List<JSONObject> {
    val result = apiPost(
        "/api/v3/market/tickers",
        JSONObject().put("category", "linear")
    )

    val list = result.optJSONObject("data")
        ?.optJSONArray("list")
        ?: throw Exception("فهرست بازار دریافت نشد")

    return (0 until list.length()).mapNotNull {
        list.optJSONObject(it)
    }
}

private fun getCandles(
    symbol: String,
    interval: String
): List<Candle> {

    val result = apiPost(
        "/api/v3/market/kline",
        JSONObject()
            .put("category", "linear")
            .put("symbol", symbol)
            .put("interval", interval)
            .put("limit", 100)
    )

    val list = result.optJSONObject("data")
        ?.optJSONArray("list")
        ?: throw Exception("داده کندل دریافت نشد")

    return (0 until list.length()).mapNotNull { i ->
        val item = list.optJSONObject(i) ?: return@mapNotNull null

        Candle(
            high = item.optString("high").toDoubleOrNull() ?: 0.0,
            low = item.optString("low").toDoubleOrNull() ?: 0.0,
            close = item.optString("close").toDoubleOrNull() ?: 0.0,
            volume = (
                item.optString("qty").toDoubleOrNull()
                    ?: item.optString("amount").toDoubleOrNull()
                    ?: 0.0
                )
        )
    }.filter { it.close > 0.0 }.sortedBy { it.close }
}

private fun ema(values: List<Double>, period: Int): Double {
    if (values.isEmpty()) return 0.0

    val factor = 2.0 / (period + 1.0)
    var result = values.first()

    values.drop(1).forEach {
        result = it * factor + result * (1 - factor)
    }

    return result
}

private fun calculateRsi(values: List<Double>): Double {
    if (values.size < 15) return 50.0

    val changes = values.zipWithNext { a, b -> b - a }
        .takeLast(14)

    val gains = changes.filter { it > 0 }.sum() / 14.0
    val losses = changes.filter { it < 0 }
        .sumOf { abs(it) } / 14.0

    if (losses == 0.0) return 100.0

    val rs = gains / losses
    return 100.0 - 100.0 / (1.0 + rs)
}

private fun analyze(
    symbol: String,
    candles15: List<Candle>,
    candles1h: List<Candle>
): Signal? {

    if (candles15.size < 55 || candles1h.size < 55) {
        return null
    }

    val prices = candles15.map { it.close }
    val prices1h = candles1h.map { it.close }
    val last = candles15.last()

    val fast = ema(prices.takeLast(60), 20)
    val slow = ema(prices.takeLast(60), 50)
    val fast1h = ema(prices1h.takeLast(60), 20)
    val slow1h = ema(prices1h.takeLast(60), 50)

    val rsi = calculateRsi(prices)

    val averageVolume = candles15
        .dropLast(1)
        .takeLast(20)
        .map { it.volume }
        .average()

    if (averageVolume <= 0.0) return null

    val volumeRatio = last.volume / averageVolume

    val atr = candles15
        .takeLast(14)
        .map { it.high - it.low }
        .average()

    if (atr <= 0.0) return null

    var longScore = 0
    var shortScore = 0

    val longReasons = mutableListOf<String>()
    val shortReasons = mutableListOf<String>()

    if (fast > slow) {
        longScore += 20
        longReasons.add("روند ۱۵ دقیقه صعودی")
    }

    if (fast1h > slow1h) {
        longScore += 20
        longReasons.add("تأیید روند یک‌ساعته")
    }

    if (last.close > fast) {
        longScore += 10
        longReasons.add("قیمت بالاتر از EMA20")
    }

    if (rsi in 52.0..70.0) {
        longScore += 20
        longReasons.add("RSI مناسب صعود")
    }

    if (volumeRatio >= 1.3) {
        longScore += 20
        longReasons.add("افزایش حجم معاملات")
    }

    if (last.close >
        candles15.takeLast(6).dropLast(1).maxOf { it.high }
    ) {
        longScore += 10
        longReasons.add("شکست سقف اخیر")
    }

    if (fast < slow) {
        shortScore += 20
        shortReasons.add("روند ۱۵ دقیقه نزولی")
    }

    if (fast1h < slow1h) {
        shortScore += 20
        shortReasons.add("تأیید روند یک‌ساعته")
    }

    if (last.close < fast) {
        shortScore += 10
        shortReasons.add("قیمت پایین‌تر از EMA20")
    }

    if (rsi in 30.0..48.0) {
        shortScore += 20
        shortReasons.add("RSI مناسب نزول")
    }

    if (volumeRatio >= 1.3) {
        shortScore += 20
        shortReasons.add("افزایش حجم معاملات")
    }

    if (last.close <
        candles15.takeLast(6).dropLast(1).minOf { it.low }
    ) {
        shortScore += 10
        shortReasons.add("شکست کف اخیر")
    }

    val isLong =
        fast > slow &&
        fast1h > slow1h &&
        longScore >= 65 &&
        longScore > shortScore

    val isShort =
        fast < slow &&
        fast1h < slow1h &&
        shortScore >= 65 &&
        shortScore > longScore

    if (!isLong && !isShort) return null

    val entry = last.close
    val risk = max(atr * 1.5, entry * 0.003)

    return if (isLong) {
        Signal(
            symbol, "LONG", longScore,
            entry, entry - risk,
            entry + risk * 1.5,
            entry + risk * 2.5,
            rsi, volumeRatio, longReasons
        )
    } else {
        Signal(
            symbol, "SHORT", shortScore,
            entry, entry + risk,
            entry - risk * 1.5,
            entry - risk * 2.5,
            rsi, volumeRatio, shortReasons
        )
    }
}

private fun scanMarket(): List<Signal> {
    val markets = getTickers()
        .filter {
            it.optString("symbol")
                .uppercase(Locale.US).endsWith("USDT")
        }
        .filter {
            (it.optString("turnover24")
                .toDoubleOrNull() ?: 0.0) >= 100000.0
        }
        .sortedByDescending {
            it.optString("turnover24")
                .toDoubleOrNull() ?: 0.0
        }
        .take(15)

    val signals = mutableListOf<Signal>()

    for (market in markets) {
        val symbol = market.optString("symbol")
            .uppercase(Locale.US)

        try {
            val m15 = getCandles(symbol, "15m")
            val h1 = getCandles(symbol, "1h")

            analyze(symbol, m15, h1)?.let {
                signals.add(it)
            }

            Thread.sleep(150)
        } catch (_: Exception) {
            // بازارهایی که داده معتبر ندارند نادیده گرفته می‌شوند.
        }
    }

    return signals.sortedByDescending { it.score }
}

private fun formatPrice(value: Double): String {
    return String.format(Locale.US, "%.8f", value)
        .trimEnd('0').trimEnd('.')
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SignalScreen() {

    var signals by remember {
        mutableStateOf(emptyList<Signal>())
    }

    var status by remember {
        mutableStateOf("برای شروع، اسکن بازار را بزنید.")
    }

    var loading by remember {
        mutableStateOf(false)
    }

    val scope = rememberCoroutineScope()

    fun refresh() {
        scope.launch {
            loading = true
            status = "در حال بررسی بازارهای فیوچرز LBank..."

            try {
                signals = withContext(Dispatchers.IO) {
                    scanMarket()
                }

                status = if (signals.isEmpty()) {
                    "سیگنالی با شرایط تعیین‌شده پیدا نشد."
                } else {
                    "تعداد سیگنال‌های احتمالی: ${signals.size}"
                }

            } catch (e: Exception) {
                status = "خطا در دریافت اطلاعات: ${e.message}"
            } finally {
                loading = false
            }
        }
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("AI Crypto Hunter") }
            )
        }
    ) { padding ->

        Column(
            Modifier
                .fillMaxSize()
                .padding(padding)
                .padding(12.dp)
        ) {

            Text(
                "شکار سیگنال فیوچرز LBank",
                style = MaterialTheme.typography.titleLarge
            )

            Text("تحلیل ۱۵ دقیقه با تأیید روند یک‌ساعته")

            Spacer(Modifier.height(12.dp))

            Button(
                onClick = { refresh() },
                enabled = !loading,
                modifier = Modifier.fillMaxWidth()
            ) {
                Text(
                    if (loading) "در حال اسکن..."
                    else "شروع اسکن سیگنال‌ها"
                )
            }

            Spacer(Modifier.height(10.dp))

            Text(status)

            Spacer(Modifier.height(10.dp))

            LazyColumn(
                Modifier.weight(1f),
                verticalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                items(signals) { signal ->

                    Card(Modifier.fillMaxWidth()) {
                        Column(Modifier.padding(12.dp)) {

                            Text(
                                "${signal.symbol} | ${signal.side}",
                                style = MaterialTheme.typography.titleLarge
                            )

                            Text("قدرت سیگنال: ${signal.score}/100")
                            Text("قیمت ورود: ${formatPrice(signal.entry)}")
                            Text("حد ضرر: ${formatPrice(signal.stop)}")
                            Text("هدف اول: ${formatPrice(signal.target1)}")
                            Text("هدف دوم: ${formatPrice(signal.target2)}")

                            Text(
                                "RSI: ${"%.1f".format(Locale.US, signal.rsi)}"
                            )

                            Text(
                                "نسبت حجم: ${"%.1f".format(Locale.US, signal.volumeRatio)} برابر"
                            )

                            Spacer(Modifier.height(5.dp))

                            Text("دلایل سیگنال:")

                            signal.reasons.forEach {
                                Text("• $it")
                            }
                        }
                    }
                }
            }

            Text(
                "سیگنال‌ها آزمایشی‌اند؛ اخبار و داده نهنگ‌ها هنوز لحاظ نشده‌اند. برنامه سفارش خودکار ثبت نمی‌کند.",
                style = MaterialTheme.typography.bodySmall
            )
        }
    }
}
