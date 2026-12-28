package com.aicryptohunter.app

import android.os.Bundle
import android.content.Context
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.pm.PackageManager
import android.os.Build
import android.content.Intent
import android.net.Uri
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.ui.Alignment
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.util.Locale
import java.util.UUID
import java.util.concurrent.TimeUnit
import kotlin.math.abs
import kotlin.math.max

/*
 * AI Crypto Hunter - single-file Android prototype.
 * Sources: public LBank market data and large-trade flow, multi-source crypto RSS news.
 * This app does NOT place orders. Signals are experimental and must be paper-tested.
 */

private fun fetchBackendSourceLines(baseUrl: String): List<String> {
    val clean = baseUrl.trim().trimEnd('/')
    require(clean.startsWith("https://")) { "آدرس سرور باید با https:// شروع شود." }
    val connection = (URL("$clean/api/intelligence/sources").openConnection() as HttpURLConnection).apply {
        requestMethod = "GET"
        connectTimeout = 10000
        readTimeout = 15000
        setRequestProperty("Accept", "application/json")
    }
    try {
        val code = connection.responseCode
        val body = (if (code in 200..299) connection.inputStream else connection.errorStream)
            ?.bufferedReader()?.use { it.readText() }.orEmpty()
        check(code in 200..299) { "سرور پاسخ HTTP $code داد." }
        val root = JSONObject(body)
        val rows = root.optJSONArray("sources") ?: JSONArray()
        val result = mutableListOf<String>()
        result += "منابع ثبت‌شده: ${root.optInt("total_sources")} • زمان بررسی: ${root.optString("generated_at")}"
        result += "وضعیت‌ها از سرور خوانده شده‌اند؛ «آداپتور» به معنی تضمین دریافت زنده نیست."
        for (i in 0 until rows.length()) {
            val row = rows.optJSONObject(i) ?: continue
            val status = row.optString("status")
            val label = when (status) {
                "connected" -> "کلید تنظیم‌شده"
                "needs_api_key" -> "نیازمند کلید API"
                "public_feed_adapter" -> "خبرخوان عمومی؛ نیازمند آزمون زنده"
                "public_api_adapter" -> "آداپتور API عمومی؛ نیازمند آزمون زنده"
                "legacy_or_not_standalone" -> "سرویس مستقل در دسترس نیست"
                "internal_engine" -> "موتور تحلیل داخلی"
                "website_reference_only" -> "فقط مرجع وب"
                "chart_reference_no_public_market_data_api" -> "مرجع نمودار"
                else -> "آداپتور هنوز تکمیل/تأیید نشده"
            }
            result += "${row.optString("name")} • $label\n${row.optString("category")} • ${row.optString("url")}"
        }
        return result
    } finally {
        connection.disconnect()
    }
}

private fun fetchBackendWhaleLines(baseUrl: String): List<String> {
    val clean = baseUrl.trim().trimEnd('/')
    require(clean.startsWith("https://")) { "آدرس سرور باید با https:// شروع شود." }
    val url = "$clean/api/whales/scan?category=both&min_notional_usdt=1000&markets=20&trades_per_market=100&limit=30"
    val root = JSONObject(http("GET", url))
    val rows = root.optJSONArray("markets") ?: JSONArray()
    val result = mutableListOf<String>()
    result += "رادار جریان معاملات بزرگ LBank • بازارهای بررسی‌شده: ${root.optInt("markets_scanned")} • خطاها: ${root.optInt("market_scan_failures")}"
    result += "آستانه معامله بزرگ: ${usd(number(root, "large_trade_threshold_usdt"))} • زمان: ${root.optString("generated_at")}"
    for (i in 0 until rows.length()) {
        val x = rows.optJSONObject(i) ?: continue
        val symbol = x.optString("symbol")
        val category = if (x.optString("category") == "spot") "اسپات" else "فیوچرز"
        val bias = when (x.optString("flow_bias")) {
            "buy_pressure_in_sample" -> "غلبه خرید در نمونه"
            "sell_pressure_in_sample" -> "غلبه فروش در نمونه"
            else -> "ترکیبی یا نمونه ناکافی"
        }
        val net = number(x, "large_trade_net_flow_usdt")
        val confidence = when (x.optString("sample_confidence")) {
            "higher_sample_size" -> "نمونه بزرگ‌تر"
            "medium" -> "متوسط"
            else -> "پایین"
        }
        result += "$symbol • $category • $bias\nخرید بزرگ: ${usd(number(x, "large_buy_volume_usdt"))} | فروش بزرگ: ${usd(number(x, "large_sell_volume_usdt"))}\nخالص نمونه: ${usd(net)} • تعداد معاملات بزرگ: ${x.optInt("large_trade_count")} • اطمینان نمونه: $confidence"
    }
    result += "محدودیت مهم: این‌ها معاملات بزرگِ قابل مشاهده در نمونه اخیر LBank هستند؛ کیف پول یا هویت نهنگ را شناسایی نمی‌کنند و کل بازار را پوشش نمی‌دهند. به‌تنهایی سیگنال خرید یا فروش نیستند."
    if (rows.length() == 0) result += "در این نمونه معامله بزرگی پیدا نشد."
    return result
}

private fun fetchBackendDerivativesLines(baseUrl: String, symbol: String): List<String> {
    val clean = baseUrl.trim().trimEnd('/')
    require(clean.startsWith("https://")) { "آدرس سرور باید با https:// شروع شود." }
    val asset = symbol.uppercase(Locale.US).replace(Regex("[^A-Z0-9]"), "")
        .removeSuffix("USDT").ifBlank { "BTC" }
    val root = JSONObject(http("GET", "$clean/api/derivatives/metrics?symbol=$asset&limit=25"))
    val rows = root.optJSONArray("markets") ?: JSONArray()
    val result = mutableListOf<String>()
    result += "تحلیل مشتقات فیوچرز LBank • $asset • ${root.optString("generated_at")}"
    if (!root.optBoolean("ok", false) || rows.length() == 0) {
        result += "داده مشتقات برای این نماد در دسترس نیست: ${root.optString("status", "unavailable")}"
        result += root.optString("message").takeIf { it.isNotBlank() } ?: "ممکن است نماد در فهرست بازارهای نقدشونده نباشد یا سرویس عمومی موقتاً پاسخ ندهد."
        return result
    }
    for (i in 0 until rows.length()) {
        val x = rows.optJSONObject(i) ?: continue
        val rate = if (x.isNull("funding_rate")) null else number(x, "funding_rate")
        val ratePct = number(x, "funding_rate_pct")
        val fundingText = if (rate == null) "ناموجود" else String.format(Locale.US, "%+.4f%%", ratePct)
        val fundingMeaning = when (x.optString("funding_context")) {
            "positive_funding_longs_pay" -> "فاندینگ مثبت؛ لانگ‌ها به شورت‌ها پرداخت می‌کنند"
            "positive_extreme_long_crowding_watch" -> "فاندینگ مثبتِ بالا؛ احتمال ازدحام لانگ‌ها، هشدار ریسک"
            "negative_funding_shorts_pay" -> "فاندینگ منفی؛ شورت‌ها به لانگ‌ها پرداخت می‌کنند"
            "negative_extreme_short_crowding_watch" -> "فاندینگ منفیِ بالا؛ احتمال ازدحام شورت‌ها، هشدار ریسک"
            "near_neutral" -> "فاندینگ نزدیک خنثی"
            else -> "فاندینگ ناموجود"
        }
        val oiAvailable = x.optBoolean("open_interest_available", false)
        val oiText = if (oiAvailable) String.format(Locale.US, "%.4f قرارداد/واحد", number(x, "open_interest_contracts")) else "ناموجود"
        val oiChangeStatus = x.optString("open_interest_change_status")
        val oiChangeText = if (oiChangeStatus == "available") {
            val delta = number(x, "open_interest_change_contracts")
            val pct = number(x, "open_interest_change_pct")
            String.format(Locale.US, "%+.4f ( %+.3f%% )", delta, pct)
        } else if (oiChangeStatus == "collecting_baseline") {
            "در حال جمع‌آوری نمونه؛ در تازه‌سازی بعدی تغییر محاسبه می‌شود"
        } else "ناموجود"
        val historyCount = x.optInt("open_interest_history_samples")
        val priceChangeText = if (x.isNull("price_change_since_previous_pct")) "ناموجود" else String.format(Locale.US, "%+.3f%%", number(x, "price_change_since_previous_pct"))
        val positioningText = when (x.optString("positioning_context")) {
            "price_up_oi_up" -> "قیمت و OI هر دو بالا: افزایش موقعیت‌ها همراه رشد قیمت؛ جهت قطعی نیست"
            "price_down_oi_up" -> "قیمت پایین و OI بالا: افزایش موقعیت‌ها همراه افت قیمت؛ جهت قطعی نیست"
            "price_up_oi_down" -> "قیمت بالا و OI پایین: احتمال بسته‌شدن شورت‌ها"
            "price_down_oi_down" -> "قیمت و OI هر دو پایین: احتمال بسته‌شدن لانگ‌ها یا کاهش موقعیت‌ها"
            "mixed_or_flat" -> "حرکت ترکیبی یا کم‌دامنه؛ نتیجه روشن نیست"
            else -> "در انتظار نمونه دوم برای تحلیل ترکیبی"
        }
        val mark = if (x.isNull("mark_price")) "ناموجود" else fmt(number(x, "mark_price"))
        val index = if (x.isNull("index_price")) "ناموجود" else fmt(number(x, "index_price"))
        result += "${x.optString("normalized_symbol", x.optString("symbol"))}\nفاندینگ: $fundingText • ${x.optInt("funding_interval_hours")} ساعت\n$fundingMeaning\nOpen Interest: $oiText\nتغییر OI از نمونه قبلی: $oiChangeText • نمونه‌ها: $historyCount\nتغییر قیمت از نمونه قبلی: $priceChangeText\nبرداشت ترکیبی: $positioningText\nMark: $mark • Index: $index\nگردش ۲۴ساعته: ${usd(number(x, "turnover24"))}"
    }
    result += "نکته: تغییر OI از دو نمونه جمع‌آوری‌شده توسط سرور محاسبه می‌شود؛ حداقل فاصله نمونه‌ها ۶۰ ثانیه است و تاریخچه با راه‌اندازی مجدد سرور پاک می‌شود. افزایش OI به‌تنهایی جهت لانگ/شورت را مشخص نمی‌کند و این داده‌ها به‌تنهایی سیگنال نیستند."
    return result
}

private fun fetchBackendOnchainLines(baseUrl: String, symbol: String): List<String> {
    val clean = baseUrl.trim().trimEnd('/')
    require(clean.startsWith("https://")) { "آدرس سرور باید با https:// شروع شود." }
    val asset = symbol.uppercase(Locale.US).replace(Regex("[^A-Z0-9]"), "")
        .removeSuffix("USDT").ifBlank { "BTC" }
    val root = JSONObject(http("GET", "$clean/api/intelligence/asset/$asset"))
    val providers = root.optJSONObject("providers") ?: JSONObject()
    val result = mutableListOf<String>()
    result += "داده‌های عمومی آن‌چین • $asset • ${root.optString("generated_at")}"
    val cm = providers.optJSONObject("coinmetrics")
    if (cm != null && cm.optString("status") == "ok") {
        val rows = cm.optJSONArray("data") ?: JSONArray()
        val latest = rows.optJSONObject(0)
        if (latest != null) {
            result += "Coin Metrics • تاریخ داده: ${latest.optString("time")}\nقیمت ثبت‌شده: ${usd(number(latest, "PriceUSD"))} • آدرس‌های فعال روزانه: ${latest.optString("AdrActCnt", "ناموجود")}"
        } else result += "Coin Metrics پاسخ داد اما ردیف داده‌ای نداشت."
    } else result += "داده Coin Metrics فعلاً در دسترس نیست: ${cm?.optString("message") ?: "نامشخص"}"
    for (name in listOf("coingecko", "coincap", "cointelegraph")) {
        val p = providers.optJSONObject(name) ?: continue
        val label = when(name) { "coingecko" -> "CoinGecko"; "coincap" -> "CoinCap"; else -> "Cointelegraph" }
        result += "$label • ${when(p.optString("status")) { "ok" -> "داده دریافت شد"; "needs_api_key" -> "نیازمند کلید API"; else -> "فعلاً در دسترس نیست" }}"
    }
    result += "توجه: آدرس‌های فعال و قیمت، شاخص‌های فعالیت شبکه‌اند؛ به‌معنای شناسایی کیف پول نهنگ یا جهت قطعی ورود و خروج سرمایه نیستند."
    return result
}

private fun describeNetworkError(error: Throwable): String {
    val chain = generateSequence<Throwable>(error) { it.cause }.take(6).toList()
    val root = chain.lastOrNull() ?: error
    return when {
        chain.any { it is java.net.UnknownHostException } ->
            "DNS: نام دامنه سرور پیدا نشد؛ اتصال اینترنت یا DNS گوشی را بررسی کن."
        chain.any { it is java.net.SocketTimeoutException } ->
            "Timeout: سرور در مهلت مقرر پاسخ نداد؛ دوباره تلاش کن."
        chain.any { it is javax.net.ssl.SSLException } ->
            "SSL: ارتباط امن برقرار نشد؛ تاریخ و ساعت گوشی و شبکه را بررسی کن."
        chain.any { it is java.net.ConnectException } ->
            "اتصال به سرور برقرار نشد؛ شبکه یا دسترسی به سرویس را بررسی کن."
        else -> (error.localizedMessage ?: root.localizedMessage)
            ?.takeIf { it.isNotBlank() } ?: "خطای ${root.javaClass.simpleName}"
    }
}

private const val LBANK = "https://openapi.lbank.com"
private const val NEWS = "https://crypto-hunter-api-production.up.railway.app"
private const val MIN_TURNOVER_USDT = 250000.0
private const val MIN_SIGNAL_SCORE = 85

private data class Candle(val time: Long, val open: Double, val high: Double, val low: Double, val close: Double, val volume: Double)
private data class Article(
    val title: String, val description: String, val url: String, val source: String, val published: String,
    val originalTitle: String = "", val originalDescription: String = "",
    val articleText: String = "", val translationStatus: String = "unknown",
    val originalArticleText: String = ""
) {
    // Keep source-language text for symbol matching and sentiment rules after Persian translation.
    val text: String get() = "$title $description $articleText $originalTitle $originalDescription $originalArticleText".lowercase(Locale.US)
}
private data class WhaleEvent(val asset: String, val type: String, val usd: Double, val title: String, val details: String) {
    val text: String get() = "$type $title $details".lowercase(Locale.US)
}
private data class Signal(// Add preliminary signal fields
    val symbol: String, val side: String, val score: Int, val entry: Double, val stop: Double,
    val target1: Double, val target2: Double, val technical: Int, val whale: Int?, val news: Int?,
    val volumeRatio: Double, val rsi: Double, val reasons: List<String>, val completeness: String,
    val qualified: Boolean = false,
    val decisionReason: String = ""
)
private data class ScanReport(
    val signals: List<Signal>, val status: String, val technicalStatus: String,
    val whaleStatus: String, val newsStatus: String, val checked: Int, val errors: List<String>,
    val articles: List<Article>
)
private data class MarketContext(val ticker: JSONObject, val candles15: List<Candle>, val candles1h: List<Candle>)
private data class MarketInstrument(val symbol: String, val baseCoin: String, val quoteCoin: String, val online: Boolean)

private fun http(method: String, url: String, body: JSONObject? = null, headers: Map<String, String> = emptyMap()): String {
    val conn = (URL(url).openConnection() as HttpURLConnection)
    try {
        conn.requestMethod = method
        conn.connectTimeout = 8000
        conn.readTimeout = 10000
        conn.setRequestProperty("Accept", "application/json")
        headers.forEach { (k, v) -> conn.setRequestProperty(k, v) }
        if (body != null) {
            conn.doOutput = true
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            conn.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
        }
        val code = conn.responseCode
        val stream = if (code in 200..299) conn.inputStream else conn.errorStream
        val text = stream?.bufferedReader()?.use { it.readText() } ?: ""
        
if (code !in 200..299) {
    val contentType = conn.getHeaderField("Content-Type") ?: "نامشخص"
    val server = conn.getHeaderField("Server") ?: "نامشخص"
    val preview = text.replace(Regex("\\s+"), " ").take(500)

    throw IllegalStateException(
        "API_ERROR | URL=$url | HTTP=$code | TYPE=$contentType | SERVER=$server | BODY=$preview"
    )
}

        return text
        } finally { conn.disconnect() }
}

private val lbankRateLock = Any()
private var lastLbankRequestAt = 0L

private fun lbankPost(path: String, body: JSONObject): JSONObject = synchronized(lbankRateLock) {
    // Shared gate for UI scans and background monitoring: stay below 10 requests/second.
    val now = System.currentTimeMillis()
    val waitMs = 130L - (now - lastLbankRequestAt)
    if (waitMs > 0L) Thread.sleep(waitMs)
    lastLbankRequestAt = System.currentTimeMillis()
    val timestamp = (System.currentTimeMillis() * 1_000_000L).toString()
    JSONObject(http("POST", LBANK + path, body, mapOf("ex-timestamp" to timestamp)))
}
private fun getJson(url: String, headers: Map<String, String> = emptyMap()): JSONObject = JSONObject(http("GET", url, null, headers))
private fun number(o: JSONObject, vararg keys: String): Double {
    for (key in keys) {
        val raw = o.opt(key)
        val v = when (raw) { is Number -> raw.toDouble(); is String -> raw.toDoubleOrNull(); else -> null }
        if (v != null && v.isFinite()) return v
    }
    return 0.0
}
private fun arrayAt(root: JSONObject, vararg paths: String): JSONArray? {
    for (path in paths) {
        var cur: Any? = root
        for (part in path.split('.')) cur = (cur as? JSONObject)?.opt(part)
        if (cur is JSONArray) return cur
    }
    return null
}
private fun dataList(root: JSONObject): JSONArray = arrayAt(root, "data.list", "data", "list")
    ?: throw IllegalStateException("پاسخ LBank فهرست داده ندارد: ${root.toString().take(180)}")

private fun loadCandles(symbol: String, interval: String, category: String = "linear"): List<Candle> {
    val req = JSONObject().put("category", category).put("symbol", symbol).put("interval", interval).put("limit", 120)
    val rows = dataList(lbankPost("/api/v3/market/kline", req))
    val out = ArrayList<Candle>()
    for (i in 0 until rows.length()) {
        val x = rows.optJSONObject(i) ?: continue
        val time = number(x, "timestamp", "time", "ts").toLong()
        val close = number(x, "close", "c")
        if (time > 0 && close > 0) out.add(Candle(time, number(x, "open", "o"), number(x, "high", "h"), number(x, "low", "l"), close, number(x, "qty", "volume", "vol")))
    }
    val sorted = out.sortedBy { it.time }
    // Exclude the newest, potentially still-forming candle from indicator calculations.
    return if (sorted.size > 1) sorted.dropLast(1) else sorted
}
private fun ema(values: List<Double>, period: Int): Double {
    if (values.size < period) return 0.0
    val k = 2.0 / (period + 1.0)
    var result = values.take(period).average()
    for (v in values.drop(period)) result = v * k + result * (1.0 - k)
    return result
}
private fun rsi(values: List<Double>, period: Int = 14): Double {
    if (values.size <= period) return 50.0
    val changes = values.zipWithNext { a, b -> b - a }.takeLast(period)
    val gains = changes.filter { it > 0 }.sum() / period
    val losses = -changes.filter { it < 0 }.sum() / period
    if (losses == 0.0) return if (gains == 0.0) 50.0 else 100.0
    val rs = gains / losses
    return 100.0 - 100.0 / (1.0 + rs)
}
private fun atr(c: List<Candle>, period: Int = 14): Double {
    if (c.size < period + 1) return 0.0
    val tr = c.takeLast(period + 1).zipWithNext { prev, cur ->
        max(cur.high - cur.low, max(abs(cur.high - prev.close), abs(cur.low - prev.close)))
    }
    return tr.average()
}
private val knownQuoteCoins = listOf("USDT", "USDC", "FDUSD", "TUSD", "USDP", "DAI", "USD", "BTC", "ETH", "BNB", "EUR", "GBP", "TRY", "BRL", "AUD", "CAD", "JPY", "CHF", "RUB", "IDR", "AED", "MXN", "PLN", "UAH")
private fun compactSymbol(symbol: String): String = symbol.uppercase(Locale.US).replace(Regex("[^A-Z0-9]"), "")
private fun quoteCoinFromSymbol(symbol: String): String? {
    val compact = compactSymbol(symbol)
    return knownQuoteCoins.firstOrNull { compact.endsWith(it) && compact.length > it.length }
}
private fun lbankSymbol(symbol: String, category: String): String {
    if (category != "spot") return compactSymbol(symbol)
    val normalized = symbol.trim().lowercase(Locale.US)
    if (normalized.contains("_")) return normalized
    val compact = compactSymbol(symbol)
    val quote = quoteCoinFromSymbol(compact) ?: "USDT"
    val base = compact.removeSuffix(quote)
    return base.lowercase(Locale.US) + "_" + quote.lowercase(Locale.US)
}
private fun baseAsset(symbol: String): String {
    val raw = symbol.uppercase(Locale.US).trim()
    if (raw.contains("_")) return raw.substringBefore("_").substringBefore("-")
    if (raw.contains("-")) return raw.substringBefore("-")
    val compact = compactSymbol(raw)
    val quote = quoteCoinFromSymbol(compact) ?: return compact
    return compact.removeSuffix(quote)
}
private fun fetchMarketInstruments(category: String): Map<String, MarketInstrument> {
    val rows = dataList(lbankPost("/api/v3/market/symbols", JSONObject().put("category", category)))
    val result = LinkedHashMap<String, MarketInstrument>()
    for (i in 0 until rows.length()) {
        val x = rows.optJSONObject(i) ?: continue
        val symbol = x.optString("symbol").trim()
        val base = x.optString("baseCoin").uppercase(Locale.US).trim()
        val quote = x.optString("quoteCoin").uppercase(Locale.US).trim()
        if (symbol.isBlank() || base.isBlank() || quote.isBlank()) continue
        val status = x.optString("status").lowercase(Locale.US)
        val state = x.optString("state").toIntOrNull() ?: 1
        val online = (status.isBlank() || status == "online") && state == 1
        result[compactSymbol(symbol)] = MarketInstrument(symbol, base, quote, online)
    }
    if (result.isEmpty()) throw IllegalStateException("اطلاعات مشخصات بازار LBank برای $category دریافت نشد")
    return result
}

private fun containsPersian(value: String): Boolean =
    value.any { it in '\u0600'..'\u06FF' || it in '\uFB50'..'\uFDFF' || it in '\uFE70'..'\uFEFF' }

private fun splitForTranslation(input: String, maxChars: Int = 2200): List<String> {
    val chunks = mutableListOf<String>()
    var remaining = input.trim()
    while (remaining.length > maxChars) {
        var cut = remaining.lastIndexOf(' ', maxChars)
        if (cut < maxChars / 2) cut = maxChars
        chunks += remaining.substring(0, cut).trim()
        remaining = remaining.substring(cut).trim()
    }
    if (remaining.isNotBlank()) chunks += remaining
    return chunks
}

private fun translateChunkToPersian(source: String): String {
    val encoded = URLEncoder.encode(source, "UTF-8")
    try {
        val response = JSONArray(http("GET", "https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=fa&dt=t&q=$encoded"))
        val chunks = response.optJSONArray(0)
        val translated = buildString {
            if (chunks != null) for (i in 0 until chunks.length()) {
                val part = chunks.optJSONArray(i)?.optString(0).orEmpty()
                if (part.isNotBlank() && part != "null") append(part)
            }
        }.trim()
        if (containsPersian(translated)) return normalizeCryptoPersian(translated)
    } catch (_: Exception) { }

    try {
        val response = getJson("https://api.mymemory.translated.net/get?q=$encoded&langpair=en%7Cfa")
        val translated = response.optJSONObject("responseData")?.optString("translatedText").orEmpty().trim()
        if (containsPersian(translated)) return normalizeCryptoPersian(translated)
    } catch (_: Exception) { }
    return ""
}

private fun translateToPersian(text: String): String {
    if (text.isBlank()) return text
    val persianChars = text.count { it in '\u0600'..'\u06FF' || it in '\uFB50'..'\uFDFF' || it in '\uFE70'..'\uFEFF' }
    val letters = text.count { it.isLetter() }.coerceAtLeast(1)
    if (persianChars.toDouble() / letters > 0.35) return normalizeCryptoPersian(text)
    return normalizeCryptoPersian(
        splitForTranslation(text).joinToString("\n\n") { chunk ->
            translateChunkToPersian(chunk).ifBlank { "ترجمه فارسی این بخش فعلاً در دسترس نیست." }
        }
    )
}

private fun normalizeCryptoPersian(input: String): String {
    val terms = linkedMapOf(
        "بیت کوین" to "بیت‌کوین", "اتریوم" to "اتریوم", "نهنگ ها" to "نهنگ‌ها",
        "صندوق قابل معامله در بورس" to "صندوق قابل معامله بورسی (ETF)",
        "کمیسیون بورس و اوراق بهادار آمریکا" to "کمیسیون بورس آمریکا (SEC)",
        "فدرال رزرو" to "فدرال رزرو", "نقدینگی" to "نقدشوندگی",
        "قراردادهای آتی" to "فیوچرز", "بازار نقدی" to "اسپات",
        "تصفیه" to "لیکوییدیشن", "ورودی" to "ورود سرمایه", "خروجی" to "خروج سرمایه"
    )
    var result = input
    for ((from, to) in terms) result = result.replace(from, to, ignoreCase = true)
    return result
}

private fun fetchNews(): List<Article> {
    // Translate the complete article text supplied by the publisher/API, not just its headline.
    val root = getJson("$NEWS/api/news?symbol=ALL&hours=72&limit=30")
    val rows = arrayAt(root, "news", "data.news", "articles", "data.articles", "data", "results")
        ?: throw IllegalStateException("ساختار پاسخ اخبار قابل‌شناسایی نیست")
    val articles = ArrayList<Article>()
    for (i in 0 until rows.length()) {
        val x = rows.optJSONObject(i) ?: continue
        fun field(vararg keys: String): String {
            for (key in keys) {
                val value = x.optString(key, "").trim()
                if (value.isNotBlank() && value != "null") return value
            }
            return ""
        }

        val rawTitle = field("title_original", "original_title", "title", "headline")
        if (rawTitle.isBlank()) continue
        val rawDescription = field("summary_original", "description_original", "summary", "description", "excerpt")
        val rawArticleText = field("article_text_original", "original_article_text", "full_text", "article_text", "content_full", "body", "fullContent")
        val title = field("title_fa", "headline_fa").ifBlank { translateToPersian(rawTitle) }
        val description = field("summary_fa", "description_fa").ifBlank {
            if (rawDescription.isBlank()) "" else translateToPersian(rawDescription)
        }
        val articleText = field("article_text_fa", "full_text_fa").ifBlank {
            if (rawArticleText.isBlank()) "" else translateToPersian(rawArticleText)
        }
        val url = field("url", "link")
        val source = field("source", "source_name").ifBlank { "منابع خبری رمزارز" }
        val published = field("publishedAt", "published_at", "published", "pubDate", "created_at")
        val translationStatus = when {
            field("article_text_fa", "full_text_fa").isNotBlank() -> "full_text_translated_by_provider"
            rawArticleText.isNotBlank() && containsPersian(articleText) && !articleText.contains("ترجمه فارسی این بخش") -> "full_text_translated_on_device"
            rawArticleText.isNotBlank() -> "full_text_translation_incomplete"
            rawArticleText.isNotBlank() -> "full_text_translation_incomplete"
            else -> "summary_only_no_full_article_from_publisher"
        }
        articles.add(Article(title, description, url, source, published, rawTitle, rawDescription,
            articleText, translationStatus, rawArticleText))
    }
    if (articles.isEmpty()) throw IllegalStateException("منبع خبری پاسخ داد اما خبر قابل‌نمایشی برنگرداند")
    return articles.take(30)
}

private fun fetchWhales(): List<WhaleEvent> {
    // Use the same verified LBank public recent-trades feed as the backend radar.
    // These are sampled exchange trades, not identified wallets or verified whale identities.
    val root = getJson(
        "$NEWS/api/whales/scan?category=both&min_notional_usdt=5000&markets=8&trades_per_market=50&limit=30"
    )
    val rows = arrayAt(root, "markets") ?: JSONArray()
    val events = ArrayList<WhaleEvent>()
    for (i in 0 until rows.length()) {
        val x = rows.optJSONObject(i) ?: continue
        val rawSymbol = x.optString("symbol").uppercase(Locale.US)
        val asset = rawSymbol.substringBefore("/").substringBefore(":")
            .removeSuffix("USDT").removeSuffix("_USDT").trim()
        if (asset.isBlank()) continue
        val buy = number(x, "large_buy_volume_usdt")
        val sell = number(x, "large_sell_volume_usdt")
        val net = number(x, "large_trade_net_flow_usdt")
        val bias = x.optString("flow_bias")
        if (bias == "buy_pressure_in_sample" && net > 0.0) {
            events += WhaleEvent(
                asset, "big_trade", net, "large buy flow",
                "خرید بزرگ ${usd(buy)}؛ فروش بزرگ ${usd(sell)}؛ خالص نمونه ${usd(net)}؛ " +
                    "بازار ${x.optString("category")}؛ معاملات بزرگ ${x.optInt("large_trade_count")}؛ " +
                    "اطمینان نمونه ${x.optString("sample_confidence")}"
            )
        } else if (bias == "sell_pressure_in_sample" && net < 0.0) {
            events += WhaleEvent(
                asset, "big_trade", abs(net), "large sell flow",
                "خرید بزرگ ${usd(buy)}؛ فروش بزرگ ${usd(sell)}؛ خالص نمونه ${usd(net)}؛ " +
                    "بازار ${x.optString("category")}؛ معاملات بزرگ ${x.optInt("large_trade_count")}؛ " +
                    "اطمینان نمونه ${x.optString("sample_confidence")}"
            )
        }
    }
    return events
}

private val positiveWords = listOf("partnership", "adoption", "integration", "launch", "approved", "approval", "etf inflow", "listing", "upgrade", "buyback", "bullish", "funding", "investment", "mainnet", "inflow")
private val negativeWords = listOf("hack", "exploit", "lawsuit", "sued", "delist", "delisting", "investigation", "outage", "insolvency", "bankrupt", "unlock", "dump", "bearish", "breach", "drained", "warning")
private fun newsScore(asset: String, articles: List<Article>): Pair<Int?, List<String>> {
    val matches = articles.filter { a ->
        val text = a.text
        val symbolHit = Regex("(?<![A-Z0-9])${Regex.escape(asset)}(?![A-Z0-9])", RegexOption.IGNORE_CASE).containsMatchIn(text)
        symbolHit || (asset.length >= 4 && text.contains(asset.lowercase(Locale.US)))
    }.take(12)
    if (matches.isEmpty()) return Pair(null, emptyList())
    var score = 0
    matches.forEach { a ->
        val p = positiveWords.count { a.text.contains(it) }
        val n = negativeWords.count { a.text.contains(it) }
        score += (p - n).coerceIn(-2, 2)
    }
    val normalized = (50 + score * 8).coerceIn(0, 100)
    return Pair(normalized, matches.take(2).map { "خبر: ${it.title.take(100)}" })
}
private fun whaleScore(asset: String, events: List<WhaleEvent>): Pair<Int?, List<String>> {
        fun normalize(value: String): String {
        var s = value.uppercase(Locale.US).trim()
        s = s.substringBefore(":")
        s = s.removeSuffix("-PERP").removeSuffix("_PERP")
        s = s.substringBefore("/")
        s = s.removeSuffix("-USDT").removeSuffix("_USDT").removeSuffix("USDT")
        return s.trim('-', '_', '/')
    }
    val target = normalize(asset)

    val matches = events.filter {
        normalize(it.asset) == target
    }

    if (matches.isEmpty()) return Pair(null, emptyList())

    var score = 50
    val reasons = ArrayList<String>()

    matches.forEach { e ->
        val amount = usd(e.usd)

        when (e.type.lowercase(Locale.US)) {
            "dex_buy" -> {
                score += 15
                reasons.add("خرید ثبت‌شده DEX: ${e.asset} ($amount)")
            }
            "dex_sell" -> {
                score -= 15
                reasons.add("فروش ثبت‌شده DEX: ${e.asset} ($amount)")
            }
            "exchange_out" -> {
                reasons.add("خروج از صرافی: ${e.asset} ($amount)؛ جهت معامله قطعی نیست")
            }
            "exchange_in" -> {
                reasons.add("ورود به صرافی: ${e.asset} ($amount)؛ فشار فروش احتمالی")
            }
            "perp_position" -> {
                val d = e.text.lowercase(Locale.US)
                if (d.contains("long") || d.contains("buy")) {
                    score += 10
                    reasons.add("موقعیت لانگ: ${e.asset} ($amount)")
                } else if (d.contains("short") || d.contains("sell")) {
                    score -= 10
                    reasons.add("موقعیت شورت: ${e.asset} ($amount)")
                }
            }
            "big_trade" -> {
                val d = e.text.lowercase(Locale.US)
                // Scale the contribution by sampled net flow; cap each market's impact.
                val weight = (e.usd / 10000.0).toInt().coerceIn(1, 10)
                if (d.contains("buy") || d.contains("large buy")) {
                    score += weight
                    reasons.add("غلبه خرید معاملات بزرگ LBank در نمونه: ${e.asset} ($amount؛ وزن $weight)")
                } else if (d.contains("sell") || d.contains("large sell")) {
                    score -= weight
                    reasons.add("غلبه فروش معاملات بزرگ LBank در نمونه: ${e.asset} ($amount؛ وزن $weight)")
                }
            }
        }
    }

    return Pair(score.coerceIn(0, 100), reasons.distinct().take(6))
}
private fun usd(v: Double): String = if (v >= 1_000_000) "$" + "%.2fM".format(Locale.US, v / 1_000_000) else "$" + "%.0f".format(Locale.US, v)

 
    
private fun technicalSignal(symbol: String, mainCandles: List<Candle>, confirmCandles: List<Candle>, timeframe: String): Signal? {
    if (mainCandles.size < 60 || confirmCandles.size < 60) return null
    val closes = mainCandles.map { it.close }
    val higher = confirmCandles.map { it.close }
    val price = closes.last()
    if (price <= 0.0) return null
    val e20 = ema(closes, 20)
    val e50 = ema(closes, 50)
    val e12 = ema(closes, 12)
    val e26 = ema(closes, 26)
    val he20 = ema(higher, 20)
    val he50 = ema(higher, 50)
    val strength = rsi(closes)
    val volatility = atr(mainCandles)
    if (volatility <= 0.0 || e20 <= 0.0 || e50 <= 0.0) return null
    val current = mainCandles.last()
    val previous = mainCandles.dropLast(1).takeLast(20)
    if (previous.size < 20) return null
    val avgVol = previous.map { it.volume }.average()
    val vr = if (avgVol > 0.0) current.volume / avgVol else 0.0
    val breakoutUp = current.close > previous.maxOf { it.high }
    val breakoutDown = current.close < previous.minOf { it.low }
    val up = price > e20 && e20 > e50 && higher.last() > he20 && he20 > he50
    val down = price < e20 && e20 < e50 && higher.last() < he20 && he20 < he50
    val macdUp = e12 > e26
    val macdDown = e12 < e26
    val extensionAtr = abs(price - e20) / volatility
    val longMomentum = strength in 52.0..68.0
    val shortMomentum = strength in 32.0..48.0
    val longPullback = abs(price - e20) <= volatility * 0.60 && current.close >= current.open
    val shortPullback = abs(price - e20) <= volatility * 0.60 && current.close <= current.open
    val side = when {
        up && macdUp && longMomentum && vr >= 1.5 && extensionAtr <= 1.5 &&
            (breakoutUp || (longPullback && vr >= 1.8)) -> "LONG"
        down && macdDown && shortMomentum && vr >= 1.5 && extensionAtr <= 1.5 &&
            (breakoutDown || (shortPullback && vr >= 1.8)) -> "SHORT"
        else -> return null
    }
    var score = 30
    score += when {
        vr >= 2.5 -> 20
        vr >= 2.0 -> 17
        vr >= 1.8 -> 14
        vr >= 1.5 -> 10
        else -> 0
    }
    score += 15
    if ((side == "LONG" && breakoutUp) || (side == "SHORT" && breakoutDown)) score += 20
    if ((side == "LONG" && macdUp) || (side == "SHORT" && macdDown)) score += 15
    if (extensionAtr <= 0.8) score += 5
    score = score.coerceIn(0, 100)
    val recentSwing = if (side == "LONG") previous.minOf { it.low } else previous.maxOf { it.high }
    val stopDistance = max(volatility * 1.5, abs(price - recentSwing) * 1.05)
    if (stopDistance <= 0.0 || stopDistance / price > 0.04) return null
    val stop = if (side == "LONG") price - stopDistance else price + stopDistance
    val t1 = if (side == "LONG") price + stopDistance * 1.5 else price - stopDistance * 1.5
    val t2 = if (side == "LONG") price + stopDistance * 2.2 else price - stopDistance * 2.2
    val why = listOf(
        "هم‌جهتی روند در ${timeframe} و تایم‌فریم بالاتر",
        "EMA20/50 و MACD هم‌جهت",
        "RSI ${"%.1f".format(Locale.US, strength)} در محدوده غیر افراطی",
        "حجم ${"%.2f".format(Locale.US, vr)} برابر میانگین ۲۰ کندل",
        if ((side == "LONG" && breakoutUp) || (side == "SHORT" && breakoutDown))
            "شکست محدوده ۲۰ کندل با کندل بسته‌شده"
        else "پولبک نزدیک EMA20 با تأیید حجم"
    )
    return Signal(
        symbol, side, score, price, stop, t1, t2, score,
        null, null, vr, strength, why,
        "تکنیکال تأیید شد؛ در انتظار تأیید مستقل خبر یا جریان سرمایه"
    )
}

private fun combine(tech: Signal, w: Pair<Int?, List<String>>, n: Pair<Int?, List<String>>): Signal {
    // Missing feeds are neutral (50), never redistributed to inflate the remaining score.
    val whaleValue = w.first ?: 50
    val newsValue = n.first ?: 50
    val finalScore = (tech.technical * 0.70 + whaleValue * 0.15 + newsValue * 0.15)
        .toInt().coerceIn(0, 100)
    val reasons = tech.reasons + w.second + n.second
    val missing = buildList {
        if (w.first == null) add("داده تأیید نهنگ/جریان سرمایه در دسترس نیست")
        if (n.first == null) add("خبر مرتبط و قابل‌تطبیق در دسترس نیست")
    }
    val completeness = if (missing.isEmpty()) "تکنیکال، خبر و جریان سرمایه بررسی شدند"
        else missing.joinToString("؛ ")
    return tech.copy(score = finalScore, whale = w.first, news = n.first,
        reasons = reasons + missing, completeness = completeness)
}
private fun orderBookQuality(symbol: String, category: String): Pair<Boolean, String> {
    return try {
        val root = lbankPost(
            "/api/v3/market/depth",
            JSONObject().put("category", category).put("symbol", lbankSymbol(symbol, category)).put("depth", 5)
        )
        val book = root.optJSONObject("data") ?: throw IllegalStateException("ساختار دفتر سفارش نامعتبر")
        val bids = book.optJSONArray("bids") ?: throw IllegalStateException("عمق خرید موجود نیست")
        val asks = book.optJSONArray("asks") ?: throw IllegalStateException("عمق فروش موجود نیست")
        fun level(level: Any?): Pair<Double, Double> = when (level) {
            is JSONObject -> Pair(number(level, "price", "p"), number(level, "quantity", "qty", "q"))
            is JSONArray -> Pair(level.optString(0).toDoubleOrNull() ?: 0.0, level.optString(1).toDoubleOrNull() ?: 0.0)
            else -> Pair(0.0, 0.0)
        }
        val bidLevels = (0 until bids.length()).map { level(bids.opt(it)) }.filter { it.first > 0 && it.second > 0 }
        val askLevels = (0 until asks.length()).map { level(asks.opt(it)) }.filter { it.first > 0 && it.second > 0 }
        if (bidLevels.isEmpty() || askLevels.isEmpty()) throw IllegalStateException("دفتر سفارش خالی است")
        val bestBid = bidLevels.first().first
        val bestAsk = askLevels.first().first
        val mid = (bestBid + bestAsk) / 2.0
        if (mid <= 0.0 || bestAsk < bestBid) throw IllegalStateException("قیمت‌های دفتر سفارش نامعتبرند")
        val spreadPct = ((bestAsk - bestBid) / mid) * 100.0
        val depthUsd = (bidLevels.take(5) + askLevels.take(5)).sumOf { it.first * it.second }
        val snapshot = book.optString("snapshotTime").toLongOrNull() ?: 0L
        val ageMs = System.currentTimeMillis() - snapshot
        val stale = snapshot <= 0L || ageMs < -5000L || ageMs > 15000L
        val valid = spreadPct <= 0.20 && depthUsd >= 10000.0 && !stale
        val detail = "اسپرد ${"%.3f".format(Locale.US, spreadPct)}٪؛ عمق پنج سطح دو سمت ${usd(depthUsd)}" +
            if (stale) "؛ دفتر سفارش قدیمی" else ""
        Pair(valid, if (valid) "دفتر سفارش تأیید شد: $detail" else "فیلتر نقدشوندگی رد شد: $detail")
    } catch (e: Exception) {
        Pair(false, "دفتر سفارش/عمق قابل‌تأیید نیست؛ سیگنال به واچ‌لیست محدود شد (${describeNetworkError(e)})")
    }
}

private fun scanAll(category: String = "linear", timeframe: String = "15m"): ScanReport {
    val errors = ArrayList<String>()
    var whaleEvents: List<WhaleEvent> = emptyList()
    var articles: List<Article> = emptyList()
    var whaleStatus = "در حال دریافت"
    var newsStatus = "در حال دریافت"
    try {
        whaleEvents = fetchWhales()
        whaleStatus = "${whaleEvents.size} جریان معاملات بزرگ از LBank دریافت شد (نمونه معاملات عمومی)"
    } catch (e: Exception) {
        whaleStatus = "ناموفق: ${describeNetworkError(e)}"
        errors.add("نهنگ‌ها: $whaleStatus")
    }
    try {
        articles = fetchNews()
        newsStatus = "${articles.size} خبر دریافت شد (منبع خبری عمومی)"
    } catch (e: Exception) {
        newsStatus = "ناموفق: ${describeNetworkError(e)}"
        errors.add("اخبار: $newsStatus")
    }
    // Load the exchange's canonical instrument catalogue so spot symbols retain their real quote asset.
    val instruments = fetchMarketInstruments(category)
    val tickers = dataList(lbankPost(
        "/api/v3/market/tickers-full",
        JSONObject().put("category", category)
    ))
    val tickerRows = (0 until tickers.length()).mapNotNull { tickers.optJSONObject(it) }
    // Convert turnover to a common USD estimate. Stable-quoted markets use 1:1;
    // BTC/ETH/BNB-quoted markets use the corresponding stable-quoted ticker price.
    val quoteUsd = mutableMapOf("USDT" to 1.0, "USDC" to 1.0, "USD" to 1.0)
    tickerRows.forEach { row ->
        val raw = row.optString("s").ifBlank { row.optString("symbol") }
        val instrument = instruments[compactSymbol(raw)] ?: return@forEach
        if (instrument.quoteCoin in setOf("USDT", "USDC", "USD")) {
            val px = number(row, "c", "lastPrice", "last", "price")
            if (px > 0.0) quoteUsd.putIfAbsent(instrument.baseCoin, px)
        }
    }
    val candidates = tickerRows.filter { row ->
        val raw = row.optString("s").ifBlank { row.optString("symbol") }
        val instrument = instruments[compactSymbol(raw)] ?: return@filter false
        if (!instrument.online) return@filter false
        val quoteRate = quoteUsd[instrument.quoteCoin] ?: return@filter false
        val turnoverUsd = number(row, "u", "turnover24", "turnover") * quoteRate
        val bid = number(row, "b", "bid1Price", "bidPrice")
        val ask = number(row, "a", "ask1Price", "askPrice")
        val mid = (bid + ask) / 2.0
        // Some linear tickers legitimately omit bid/ask; the live depth gate below
        // remains mandatory and is the authoritative spread/liquidity check.
        val spreadKnown = bid > 0.0 && ask > 0.0 && mid > 0.0 && ask >= bid
        val spreadAcceptable = !spreadKnown || ((ask - bid) / mid * 100.0 <= 0.20)
        val fundingRaw = row.optString("f", row.optString("fundingRate")).trim()
        val fundingValue = fundingRaw.toDoubleOrNull()
        val fundingKnown = fundingRaw.isNotBlank() && fundingValue != null && fundingValue.isFinite()
        val fundingAcceptable = category != "linear" || !fundingKnown || abs(fundingValue!!) <= 0.0015
        turnoverUsd >= MIN_TURNOVER_USDT && spreadAcceptable && fundingAcceptable
    }.distinctBy { compactSymbol(it.optString("s").ifBlank { it.optString("symbol") }) }
        .sortedByDescending { row ->
            val raw = row.optString("s").ifBlank { row.optString("symbol") }
            val quote = instruments[compactSymbol(raw)]?.quoteCoin ?: ""
            number(row, "u", "turnover24", "turnover") * (quoteUsd[quote] ?: 0.0)
        }
    if (candidates.isEmpty()) {
        throw IllegalStateException("هیچ بازار آنلاین با گردش معادل حداقل ۲۵۰٬۰۰۰ دلار و ارز مظنه قابل‌تبدیل پیدا نشد")
    }
    val results = ArrayList<Signal>()
    var technicalOk = 0
    var qualifiedCount = 0
    candidates.forEach { ticker ->
        val rawSymbol = ticker.optString("s").ifBlank { ticker.optString("symbol") }
        val symbol = instruments[compactSymbol(rawSymbol)]?.symbol ?: lbankSymbol(rawSymbol, category)
        try {
            val confirmTimeframe = when (timeframe) {
                "15m" -> "1h"
                "1h" -> "4h"
                else -> "1d"
            }
            val mainCandles = loadCandles(symbol, timeframe, category)
            val confirmCandles = loadCandles(symbol, confirmTimeframe, category)
            val techSignal = technicalSignal(symbol, mainCandles, confirmCandles, timeframe)
            if (techSignal != null) {
                technicalOk++
                val asset = baseAsset(symbol)
                val w = whaleScore(asset, whaleEvents)
                val n = newsScore(asset, articles)
                val combined = combine(techSignal, w, n)
                val depth = orderBookQuality(symbol, category)
                val enriched = combined.copy(reasons = combined.reasons + depth.second)
                val quoteCoin = instruments[compactSymbol(rawSymbol)]?.quoteCoin ?: ""
                val turnoverUsd = number(ticker, "u", "turnover24", "turnover") * (quoteUsd[quoteCoin] ?: 0.0)
                val hasExternalConfirmation = (w.first ?: 0) >= 60 || (n.first ?: 0) >= 60
                val fundingRaw = ticker.optString("f", ticker.optString("fundingRate")).trim()
                val fundingValue = fundingRaw.toDoubleOrNull()
                val fundingVerified = category != "linear" ||
                    (fundingValue != null && fundingValue.isFinite() && abs(fundingValue) <= 0.0015)
                val qualified = enriched.score >= MIN_SIGNAL_SCORE &&
                    enriched.technical >= 85 &&
                    enriched.volumeRatio >= 1.5 &&
                    turnoverUsd >= MIN_TURNOVER_USDT &&
                    hasExternalConfirmation &&
                    fundingVerified &&
                    depth.first
                if (qualified) qualifiedCount++
                val decision = when {
                    qualified -> "سیگنال محافظه‌کارانه؛ تکنیکال، تأیید مستقل، Funding و دفتر سفارش تأیید شدند"
                    !fundingVerified -> "فقط واچ‌لیست؛ Funding ناموجود/نامعتبر است یا از آستانه ±۰٫۱۵٪ عبور کرده"
                    !depth.first -> "فقط واچ‌لیست؛ اسپرد یا عمق دفتر سفارش قابل‌قبول/قابل‌تأیید نیست"
                    !hasExternalConfirmation -> "فقط واچ‌لیست؛ تأیید مستقل خبر یا جریان سرمایه وجود ندارد"
                    enriched.technical < 85 -> "فقط واچ‌لیست؛ قدرت تکنیکال به حد محافظه‌کارانه نرسیده"
                    else -> "فقط واچ‌لیست؛ امتیاز نهایی کمتر از ۸۵"
                }
                results.add(enriched.copy(qualified = qualified, decisionReason = decision))
            }
        } catch (e: Exception) {
            if (errors.size < 30) errors.add("$symbol: ${describeNetworkError(e)}")
        }
    }
    val marketLabel = if (category == "spot") "اسپات" else "فیوچرز"
    val quoteCoverage = instruments.values.filter { it.online }.map { it.quoteCoin }.distinct().sorted().joinToString(", ")
    val techStatus = "$marketLabel: از ${tickers.length()} تیکر و ${instruments.size} نماد آنلاین؛ ${candidates.size} بازار با گردش معادل حداقل ۲۵۰٬۰۰۰ دلار بررسی شد؛ $technicalOk فرصت تکنیکال اولیه. ارزهای مظنه فهرست‌شده: $quoteCoverage"
    val watchCount = results.size - qualifiedCount
    val status = "اسکن تمام شد؛ $qualifiedCount سیگنال محافظه‌کارانه و $watchCount مورد واچ‌لیست"
    return ScanReport(
        results.sortedWith(compareByDescending<Signal> { it.qualified }.thenByDescending { it.score }),
        status, techStatus, whaleStatus, newsStatus, candidates.size, errors.take(8), articles
    )
}

private data class PaperTrade(
    val id: String, val symbol: String, val category: String, val side: String, val timeframe: String,
    val entry: Double, val stop: Double, val tp1: Double, val tp2: Double, val createdAt: Long,
    val quantity: Double, val remaining: Double, val tp1Hit: Boolean, val gross: Double,
    val fees: Double, val status: String, val lastPrice: Double, val exitReason: String
)
private const val PAPER_PREFS = "paper_trading_v1"
private const val PAPER_RISK_USD = 10.0
private const val PAPER_FEE_RATE = 0.0006
private const val PAPER_SLIPPAGE = 0.0005

private fun paperAccountId(context: Context): String {
    val prefs = context.getSharedPreferences(PAPER_PREFS, Context.MODE_PRIVATE)
    val existing = prefs.getString("account_id", null)
    if (!existing.isNullOrBlank()) return existing
    val created = UUID.randomUUID().toString()
    prefs.edit().putString("account_id", created).apply()
    return created
}

private fun paperTradeJson(t: PaperTrade): JSONObject = JSONObject()
    .put("id", t.id).put("symbol", t.symbol).put("category", t.category)
    .put("side", t.side).put("timeframe", t.timeframe).put("entry", t.entry)
    .put("stop", t.stop).put("tp1", t.tp1).put("tp2", t.tp2)
    .put("createdAt", t.createdAt).put("quantity", t.quantity)
    .put("remaining", t.remaining).put("tp1Hit", t.tp1Hit)
    .put("gross", t.gross).put("fees", t.fees).put("status", t.status)
    .put("lastPrice", t.lastPrice).put("exitReason", t.exitReason)

private fun paperTradeFromJson(o: JSONObject): PaperTrade? = try {
    PaperTrade(o.getString("id"), o.getString("symbol"), o.getString("category"), o.getString("side"),
        o.optString("timeframe", "15m"), o.getDouble("entry"), o.getDouble("stop"), o.getDouble("tp1"),
        o.getDouble("tp2"), o.getLong("createdAt"), o.getDouble("quantity"), o.getDouble("remaining"),
        o.optBoolean("tp1Hit"), o.optDouble("gross"), o.optDouble("fees"), o.optString("status", "OPEN"),
        o.optDouble("lastPrice", o.getDouble("entry")), o.optString("exitReason", ""))
} catch (_: Exception) { null }

private fun fetchRemotePaperAccount(context: Context): JSONObject {
    val accountId = URLEncoder.encode(paperAccountId(context), "UTF-8")
    return JSONObject(http("GET", "$NEWS/api/paper/account?account_id=$accountId"))
}

private fun syncPaperTradesToBackend(context: Context, trades: List<PaperTrade>): JSONObject {
    val arr = JSONArray()
    trades.forEach { arr.put(paperTradeJson(it)) }
    val body = JSONObject().put("account_id", paperAccountId(context)).put("trades", arr)
    return JSONObject(http("POST", "$NEWS/api/paper/sync", body))
}

private fun restorePaperTradesFromBackend(context: Context): Boolean {
    val local = readPaperTrades(context)
    if (local.isNotEmpty()) return false
    val remote = fetchRemotePaperAccount(context).optJSONArray("trades") ?: JSONArray()
    val restored = (0 until remote.length()).mapNotNull { i ->
        remote.optJSONObject(i)?.let { paperTradeFromJson(it) }
    }
    if (restored.isNotEmpty()) writePaperTrades(context, restored)
    return restored.isNotEmpty()
}

private fun readPaperTrades(context: Context): MutableList<PaperTrade> {
    val raw = context.getSharedPreferences(PAPER_PREFS, Context.MODE_PRIVATE).getString("trades", "[]") ?: "[]"
    val arr = try { JSONArray(raw) } catch (_: Exception) { JSONArray() }
    return (0 until arr.length()).mapNotNull { i ->
        val o = arr.optJSONObject(i) ?: return@mapNotNull null
        try {
            PaperTrade(o.getString("id"), o.getString("symbol"), o.getString("category"), o.getString("side"),
                o.optString("timeframe", "15m"), o.getDouble("entry"), o.getDouble("stop"), o.getDouble("tp1"),
                o.getDouble("tp2"), o.getLong("createdAt"), o.getDouble("quantity"), o.getDouble("remaining"),
                o.optBoolean("tp1Hit"), o.optDouble("gross"), o.optDouble("fees"), o.optString("status", "OPEN"),
                o.optDouble("lastPrice", o.getDouble("entry")), o.optString("exitReason", ""))
        } catch (_: Exception) { null }
    }.toMutableList()
}

private fun writePaperTrades(context: Context, trades: List<PaperTrade>) {
    val arr = JSONArray()
    trades.forEach { t ->
        arr.put(JSONObject().put("id", t.id).put("symbol", t.symbol).put("category", t.category)
            .put("side", t.side).put("timeframe", t.timeframe).put("entry", t.entry).put("stop", t.stop)
            .put("tp1", t.tp1).put("tp2", t.tp2).put("createdAt", t.createdAt)
            .put("quantity", t.quantity).put("remaining", t.remaining).put("tp1Hit", t.tp1Hit)
            .put("gross", t.gross).put("fees", t.fees).put("status", t.status)
            .put("lastPrice", t.lastPrice).put("exitReason", t.exitReason))
    }
    context.getSharedPreferences(PAPER_PREFS, Context.MODE_PRIVATE).edit().putString("trades", arr.toString()).apply()
}

private fun capturePaperSignal(context: Context, signal: Signal, category: String, timeframe: String) {
    if (!signal.qualified || signal.score < MIN_SIGNAL_SCORE) return
    if (category == "spot" && signal.side != "LONG") return
    if (signal.entry <= 0.0 || signal.stop <= 0.0 || signal.target1 <= 0.0 || signal.target2 <= 0.0) return
    val valid = if (signal.side == "LONG") signal.stop < signal.entry && signal.entry < signal.target1 && signal.target1 < signal.target2
                else signal.stop > signal.entry && signal.entry > signal.target1 && signal.target1 > signal.target2
    if (!valid) return
    val trades = readPaperTrades(context)
    if (trades.any { it.status == "OPEN" && it.symbol == signal.symbol && it.category == category && it.side == signal.side }) return
    if (trades.count { it.status == "OPEN" } >= 2) return
    val entryFill = signal.entry * if (signal.side == "LONG") (1.0 + PAPER_SLIPPAGE) else (1.0 - PAPER_SLIPPAGE)
    val stopFill = signal.stop * if (signal.side == "LONG") (1.0 - PAPER_SLIPPAGE) else (1.0 + PAPER_SLIPPAGE)
    val grossLossPerUnit = if (signal.side == "LONG") entryFill - stopFill else stopFill - entryFill
    val costPerUnit = grossLossPerUnit + (entryFill + stopFill) * PAPER_FEE_RATE
    if (costPerUnit <= 0.0) return
    // Size the position so the planned stop loss includes estimated fees and slippage.
    val qty = PAPER_RISK_USD / costPerUnit
    val notional = qty * signal.entry
    val now = System.currentTimeMillis()
    val id = "${category}_${signal.symbol}_${signal.side}_$now"
    trades.add(PaperTrade(id, signal.symbol, category, signal.side, timeframe, signal.entry, signal.stop,
        signal.target1, signal.target2, now, qty, qty, false, 0.0, entryFill * qty * PAPER_FEE_RATE,
        "OPEN", signal.entry, ""))
    writePaperTrades(context, trades)
    try { syncPaperTradesToBackend(context, trades) } catch (_: Exception) { /* shown as unsynced in Paper Trading */ }
}

private fun paperExitFill(price: Double, side: String): Double =
    price * if (side == "LONG") (1.0 - PAPER_SLIPPAGE) else (1.0 + PAPER_SLIPPAGE)

private fun updatePaperTrade(t: PaperTrade, price: Double): PaperTrade {
    if (t.status != "OPEN" || price <= 0.0) return t
    var remaining = t.remaining
    var tp1Hit = t.tp1Hit
    var gross = t.gross
    var fees = t.fees
    var status = t.status
    var reason = t.exitReason
    fun close(qtyRequested: Double, level: Double, label: String) {
        val qty = minOf(remaining, qtyRequested)
        if (qty <= 0.0) return
        val fill = paperExitFill(level, t.side)
        gross += if (t.side == "LONG") (fill - t.entry * (1.0 + PAPER_SLIPPAGE)) * qty
                 else (t.entry * (1.0 - PAPER_SLIPPAGE) - fill) * qty
        fees += qty * fill * PAPER_FEE_RATE
        remaining -= qty
        reason = label
    }
    val stopHit = if (t.side == "LONG") price <= t.stop else price >= t.stop
    val firstHit = if (t.side == "LONG") price >= t.tp1 else price <= t.tp1
    val secondHit = if (t.side == "LONG") price >= t.tp2 else price <= t.tp2
    if (stopHit) {
        close(remaining, t.stop, "حد ضرر")
        status = "CLOSED"
    } else {
        if (!tp1Hit && firstHit) {
            close(t.quantity * 0.5, t.tp1, "هدف اول")
            tp1Hit = true
        }
        if (tp1Hit && secondHit && remaining > 0.0) {
            close(remaining, t.tp2, "هدف دوم")
            status = "CLOSED"
        }
    }
    return t.copy(remaining = remaining, tp1Hit = tp1Hit, gross = gross, fees = fees,
        status = status, lastPrice = price, exitReason = reason)
}

private fun paperNetPnl(t: PaperTrade): Double {
    val exitMark = if (t.status == "OPEN") paperExitFill(t.lastPrice, t.side) else 0.0
    val unrealized = if (t.status == "OPEN") {
        if (t.side == "LONG") (exitMark - t.entry * (1.0 + PAPER_SLIPPAGE)) * t.remaining
        else (t.entry * (1.0 - PAPER_SLIPPAGE) - exitMark) * t.remaining
    } else 0.0
    val estimatedExitFee = if (t.status == "OPEN") exitMark * t.remaining * PAPER_FEE_RATE else 0.0
    return t.gross + unrealized - t.fees - estimatedExitFee
}

private fun paperPortfolioLines(context: Context): List<String> {
    var restoredFromServer = false
    if (readPaperTrades(context).isEmpty()) {
        restoredFromServer = try { restorePaperTradesFromBackend(context) } catch (_: Exception) { false }
    }
    val trades = readPaperTrades(context)
    if (trades.isEmpty()) return listOf(
        "حساب آزمایشی LBank • سرمایه آغازین: ۵۰۰ USDT",
        "ریسک برنامه‌ریزی‌شده هر معامله: ۱۰ USDT • حداکثر ۲ معامله باز",
        "کارمزد هر سمت: ۰٫۰۶٪ • لغزش قیمت هر سمت: ۰٫۰۵٪",
        "هنوز سیگنال واجد شرایطی برای ثبت آزمایشی پیدا نشده است.",
        "فقط سیگنال‌های تأییدشده با امتیاز حداقل ۸۵ ثبت می‌شوند؛ هیچ سفارش واقعی ارسال نمی‌شود.",
        try {
            val remote = fetchRemotePaperAccount(context)
            val remoteCount = remote.optInt("total_trades")
            "ذخیره دائمی سرور فعال • $remoteCount معامله ثبت‌شده"
        } catch (_: Exception) { "اتصال به دفتر دائمی سرور هنوز تأیید نشده است." }
    )
    val prices = mutableMapOf<String, Double>()
    val errors = ArrayList<String>()
    listOf("linear", "spot").forEach { category ->
        try {
            val rows = dataList(lbankPost("/api/v3/market/tickers-full", JSONObject().put("category", category)))
            for (i in 0 until rows.length()) {
                val row = rows.optJSONObject(i) ?: continue
                val symbol = compactSymbol(row.optString("s").ifBlank { row.optString("symbol") })
                val price = number(row, "c", "last", "lastPrice", "price")
                if (symbol.isNotBlank() && price > 0.0) prices["$category:$symbol"] = price
            }
        } catch (e: Exception) { errors.add("$category: ${describeNetworkError(e)}") }
    }
    val updated = trades.map { t ->
        val live = prices["${t.category}:${compactSymbol(t.symbol)}"]
        if (live != null) updatePaperTrade(t, live) else t
    }
    writePaperTrades(context, updated)
    val remoteSyncStatus = try {
        val remote = syncPaperTradesToBackend(context, updated)
        val remoteCount = remote.optInt("total_trades")
        "ذخیره دائمی سرور: تأیید شد • $remoteCount معامله ثبت‌شده"
    } catch (e: Exception) {
        val errorText = describeNetworkError(e)
        "هشدار: همگام‌سازی دفتر دائمی انجام نشد؛ داده محلی حفظ شده است ($errorText)."
    }

    val openTrades = updated.filter { it.status == "OPEN" }
    val closedTrades = updated.filter { it.status == "CLOSED" }.sortedBy { it.createdAt }
    val closedPnls = closedTrades.map { paperNetPnl(it) }
    val wins = closedPnls.count { it > 0.0 }
    val losses = closedPnls.count { it < 0.0 }
    val realizedPnl = closedPnls.sum()
    val unrealizedPnl = openTrades.sumOf { paperNetPnl(it) }
    val totalPnl = realizedPnl + unrealizedPnl
    val equity = 500.0 + totalPnl
    val winRate = if (closedTrades.isNotEmpty()) wins * 100.0 / closedTrades.size else 0.0
    val grossWins = closedPnls.filter { it > 0.0 }.sum()
    val grossLosses = -closedPnls.filter { it < 0.0 }.sum()
    val profitFactor = when {
        grossLosses > 0.0 -> "%.2f".format(Locale.US, grossWins / grossLosses)
        grossWins > 0.0 -> "∞"
        else -> "—"
    }
    val expectancy = if (closedPnls.isNotEmpty()) realizedPnl / closedPnls.size else 0.0
    var curve = 500.0
    var peak = curve
    var maxDrawdown = 0.0
    closedPnls.forEach { pnl ->
        curve += pnl
        if (curve > peak) peak = curve
        if (peak > 0.0) maxDrawdown = max(maxDrawdown, (peak - curve) / peak * 100.0)
    }
    val lines = arrayListOf(
        "حساب آزمایشی LBank • سرمایه آغازین: ۵۰۰٫۰۰ USDT",
        "ارزش فعلی حساب با سود/زیان شناور: ${"%.2f".format(Locale.US, equity)} USDT • بازده کل: ${"%.2f".format(Locale.US, totalPnl / 500.0 * 100.0)}٪",
        "سود/زیان تحقق‌یافته: ${"%.4f".format(Locale.US, realizedPnl)} USDT • شناور پس از هزینه خروج تخمینی: ${"%.4f".format(Locale.US, unrealizedPnl)} USDT",
        "معاملات بسته: ${closedTrades.size} • برد: $wins • باخت: $losses • باز: ${openTrades.size}",
        "نرخ برد معاملات بسته: ${"%.2f".format(Locale.US, winRate)}٪ • امید ریاضی هر معامله بسته: ${"%.4f".format(Locale.US, expectancy)} USDT",
        "Profit Factor: $profitFactor • حداکثر افت سرمایه تحقق‌یافته: ${"%.2f".format(Locale.US, maxDrawdown)}٪",
        "ریسک برنامه‌ریزی‌شده هر معامله: ۱۰ USDT • سقف ریسک اسمی هم‌زمان: ۲۰ USDT",
        "کارمزد هر سمت: ۰٫۰۶٪ • لغزش قیمت هر سمت: ۰٫۰۵٪",
        "قیمت‌ها از تیکرهای LBank دریافت می‌شوند؛ این حساب شبیه‌سازی است و سفارش واقعی ارسال نمی‌کند.",
        remoteSyncStatus + if (restoredFromServer) " • سوابق از سرور بازیابی شد" else ""
    )
    if (closedTrades.isEmpty()) lines.add("برای ارزیابی نرخ برد و Profit Factor هنوز معامله بسته‌شده کافی وجود ندارد.")
    if (errors.isNotEmpty()) lines.add("هشدار دریافت قیمت؛ برخی پوزیشن‌ها با آخرین قیمت ذخیره‌شده نمایش داده می‌شوند: " + errors.joinToString("؛ "))
    updated.sortedByDescending { it.createdAt }.forEach { t ->
        val sideFa = if (t.side == "LONG") "لانگ" else "شورت"
        val statusFa = if (t.status == "OPEN") "باز" else "بسته • ${t.exitReason}"
        lines.add("${t.symbol} • ${if (t.category == "linear") "فیوچرز" else "اسپات"} • $sideFa • $statusFa\nورود: ${fmt(t.entry)} • آخرین قیمت: ${fmt(t.lastPrice)}\nحد ضرر: ${fmt(t.stop)} • اهداف: ${fmt(t.tp1)} / ${fmt(t.tp2)}\nهدف اول: ${if (t.tp1Hit) "ثبت شد" else "در انتظار"} • سود/زیان خالص: ${"%.4f".format(Locale.US, paperNetPnl(t))} USDT")
    }
    return lines
}


private fun runMarketModelAnalysisLines(baseUrl: String, rawSymbol: String, model: String): List<String> {
    val clean = baseUrl.trim().trimEnd('/')
    require(clean.startsWith("https://")) { "آدرس سرور باید با https:// شروع شود." }
    val raw = rawSymbol.trim().uppercase(Locale.US)
    require(raw.isNotBlank()) { "نماد ارز را وارد کن." }
    val symbol = when (model) {
        "futures" -> raw.replace(Regex("[^A-Z0-9]"), "").let { if (it.endsWith("USDT")) it else it + "USDT" }
        "spot", "meme" -> raw.replace("/", "_").replace(Regex("[^A-Z0-9_]"), "")
            .let { if (it.contains("_")) it else it.removeSuffix("USDT").trimEnd('_') + "_USDT" }
        else -> throw IllegalArgumentException("مدل انتخاب‌شده معتبر نیست.")
    }
    val root = JSONObject(http("POST", "$clean/api/models/analyze",
        JSONObject().put("model", model).put("symbol", symbol)))
    val signal = root.optString("signal", "UNKNOWN")
    val signalFa = when (signal) {
        "LONG" -> "لانگ احتمالی"
        "SHORT" -> "شورت احتمالی"
        "BUY_CANDIDATE" -> "نامزد خرید اسپات"
        "SURGE_WATCH" -> "هشدار جهش میم‌کوین"
        "WATCHLIST_ONLY" -> "فقط فهرست مراقبت"
        "NO_SETUP" -> "بدون آرایش مناسب"
        "WAIT" -> "فعلاً صبر"
        else -> signal
    }
    val result = mutableListOf<String>()
    result += "تحلیل زنده موتور هوشمند • LBank • $symbol"
    result += "مدل: ${root.optString("model", model)} • سیگنال: $signalFa"
    result += "امتیاز: ${root.optInt("score")}/${root.optInt("max_score")} • زمان: ${root.optString("generated_at")}"
    val levels = root.optJSONObject("levels")
    if (levels != null) {
        result += "مرجع ورود: ${fmt(number(levels, "entry_reference"))} • حد ضرر: ${fmt(number(levels, "stop_loss"))}"
        result += "هدف اول: ${fmt(number(levels, "take_profit_1"))} • هدف دوم: ${fmt(number(levels, "take_profit_2"))}"
    } else result += "سطوح ورود/حدضرر/هدف ارائه نشد؛ این مدل در وضعیت فعلی ورود پیشنهاد نمی‌کند."
    val factors = root.optJSONObject("factors")
    if (factors != null) {
        result += "شاخص‌های بررسی‌شده:"
        val keys = factors.keys()
        while (keys.hasNext()) {
            val key = keys.next()
            result += "• $key: ${factors.opt(key)}"
        }
    }
    val flags = root.optJSONArray("risk_flags")
    if (flags != null && flags.length() > 0) {
        result += "هشدارهای ریسک:"
        for (i in 0 until flags.length()) result += "⚠️ ${flags.optString(i)}"
    }
    root.optString("risk_note").takeIf { it.isNotBlank() }?.let { result += "ریسک: $it" }
    root.optString("warning").takeIf { it.isNotBlank() }?.let { result += "هشدار: $it" }
    root.optString("contract_security").takeIf { it.isNotBlank() }?.let { result += "امنیت قرارداد: $it" }
    result += "وضعیت اجرا: فقط تحلیل؛ هیچ سفارش واقعی ارسال نشده است."
    return result
}

private fun runMarketModelBacktestLines(baseUrl: String, rawSymbol: String, model: String): List<String> {
    val clean = baseUrl.trim().trimEnd('/')
    require(clean.startsWith("https://")) { "آدرس سرور باید با https:// شروع شود." }
    val raw = rawSymbol.trim().uppercase(Locale.US)
    require(raw.isNotBlank()) { "نماد ارز را وارد کن." }
    val symbol = when (model) {
        "futures" -> raw.replace(Regex("[^A-Z0-9]"), "").let { if (it.endsWith("USDT")) it else it + "USDT" }
        "spot", "meme" -> raw.replace("/", "_").replace(Regex("[^A-Z0-9_]"), "")
            .let { if (it.contains("_")) it else it.removeSuffix("USDT").trimEnd('_') + "_USDT" }
        else -> throw IllegalArgumentException("مدل بک‌تست نامعتبر است.")
    }
    val limit = if (model == "futures") 1000 else if (model == "spot") 1000 else 500
    val root = JSONObject(http("POST", "$clean/api/backtest/market-model",
        JSONObject().put("model", model).put("symbol", symbol).put("limit", limit)
            .put("risk_usdt", 15.0).put("fee_rate", 0.0006).put("slippage_rate", 0.0005)
            .put("detail_limit", 50)))
    check(root.optBoolean("ok", false)) { "پاسخ بک‌تست معتبر نیست." }
    fun metrics(key: String): JSONObject = root.optJSONObject(key) ?: JSONObject()
    fun fmtStats(label: String, x: JSONObject): List<String> {
        val pf = if (x.isNull("profit_factor")) "نامشخص" else x.opt("profit_factor").toString()
        return listOf(
            "📊 $label",
            "تعداد معاملات: ${x.optInt("trades")} • برد: ${x.optInt("wins")} • باخت: ${x.optInt("losses")}",
            "درصد برد: ${x.optDouble("win_rate_percent")}٪",
            "سود/زیان خالص: ${usd(number(x, "net_pnl_usdt"))}",
            "Profit Factor: $pf • حداکثر افت سرمایه: ${x.optDouble("max_drawdown_percent")}٪",
            "میانگین خالص هر معامله: ${usd(number(x, "average_net_pnl_usdt"))}"
        )
    }
    val history = root.optJSONObject("history") ?: JSONObject()
    val costs = root.optJSONObject("costs") ?: JSONObject()
    val result = mutableListOf<String>()
    result += "بک‌تست تاریخی LBank • ${root.optString("model")} • $symbol"
    result += "تعداد کندل معتبر: ${history.optInt("candles_received")} • شروع: ${history.optString("start_utc")} • پایان: ${history.optString("end_utc")}"
    result += "ریسک هر معامله: ${usd(number(costs, "position_sizing").let { 10.0 })} • کارمزد هر سمت: 0.06٪ • لغزش هر سمت: 0.05٪"
    result += fmtStats("کل دوره", metrics("full_sample"))
    result += fmtStats("آزمون خارج از نمونه (۳۰٪ پایانی)", metrics("out_of_sample"))
    result += "⚠️ این خروجی شبیه‌سازی تاریخی است؛ تضمین سود یا پیش‌بینی آینده نیست."
    result += "جزئیات معاملات (آخرین معاملات)"
    val trades = root.optJSONArray("trades_detail") ?: JSONArray()
    for (i in 0 until trades.length()) {
        val t = trades.optJSONObject(i) ?: continue
        result += "${t.optString("side")} • ورود ${fmt(number(t, "entry"))} • خروج ${fmt(number(t, "exit"))}\nحدضرر ${fmt(number(t, "stop_loss"))} • هدف ${fmt(number(t, "take_profit"))}\nنتیجه: ${usd(number(t, "net_pnl_usdt"))} • ${t.optString("exit_reason")} • ${t.optString("net_r_multiple")}R"
    }
    val method = root.optJSONArray("methodology") ?: JSONArray()
    for (i in 0 until method.length()) result += "روش: ${method.optString(i)}"
    val limitations = root.optJSONArray("limitations") ?: JSONArray()
    for (i in 0 until limitations.length()) result += "محدودیت: ${limitations.optString(i)}"
    result += "حالت اجرا: فقط بک‌تست تاریخی؛ هیچ سفارشی ارسال نشده است."
    return result
}

private fun runMultiTimeframeScalpBacktest(baseUrl: String, symbolInput: String, modelFilter: String = "all"): List<String> {
    val clean = baseUrl.trim().trimEnd('/')
    require(clean.startsWith("https://")) { "آدرس سرور باید با https:// شروع شود." }
    val raw = symbolInput.trim().uppercase(Locale.US)
    require(raw.isNotBlank()) { "نماد ارز را وارد کن؛ مثل BTC یا ETH." }
    val symbol = compactSymbol(raw)
    val request = JSONObject()
        .put("symbol", symbol).put("category", "linear").put("risk_usdt", 15.0)
        .put("limit_1m", 3000).put("limit_5m", 1200).put("limit_15m", 600)
        .put("folds", 3).put("fee_rate", 0.0006).put("slippage_rate", 0.0005)
    val root = JSONObject(http("POST", "$clean/api/backtest/strategy-lab", request))
    val result = mutableListOf<String>()
    result += "آزمایشگاه ۹ مدل فیوچرز LBank • $symbol"
    result += "مقایسه منصفانه: هشت مدل قبلی و AI Hunter X9 روی داده‌ها و سه بخش خارج از نمونه یکسان آزمایش شده‌اند."
    val used = root.optJSONObject("strategies")?.optJSONObject("raschke_pullback")
        ?.optJSONObject("candles_used") ?: JSONObject()
    result += "داده‌ها: ${used.optInt("1m")} کندل ۱m • ${used.optInt("5m")} کندل ۵m • ${used.optInt("15m")} کندل ۱۵m"
    val variants = listOf(
        "adaptive_hybrid" to "ترکیبی تطبیقی روند/شکست",
        "raschke_pullback" to "پولبک EMA20 رشکه",
        "donchian_breakout" to "شکست کانال دانچیان",
        "elder_impulse" to "ایمپالس الدر",
        "reverse_adaptive_hybrid" to "نسخه معکوس ترکیبی تطبیقی",
        "reverse_raschke_pullback" to "نسخه معکوس پولبک رشکه",
        "reverse_donchian_breakout" to "نسخه معکوس شکست دانچیان",
        "reverse_elder_impulse" to "نسخه معکوس ایمپالس الدر",
        "ai_hunter_x9" to "AI Hunter X9 • شکار نقدینگی چندعاملی",
    )
    for ((key, label) in variants) {
        if (modelFilter != "all" && modelFilter != key) continue
        val variant = root.optJSONObject("strategies")?.optJSONObject(key) ?: continue
        val stats = variant.optJSONObject("out_of_sample") ?: JSONObject()
        val pf = stats.opt("profit_factor")
        val pfText = when (pf) {
            is Number -> String.format(Locale.US, "%.3f", pf.toDouble())
            "infinite" -> "∞"
            else -> "—"
        }
        result += "──────────"
        result += label
        result += "معاملات خارج نمونه: ${stats.optInt("trades")} • نرخ برد: ${String.format(Locale.US, "%.2f", number(stats, "win_rate_percent"))}٪"
        result += "سود/زیان خالص: ${String.format(Locale.US, "%+.2f", number(stats, "net_pnl_usdt"))} USDT • PF: $pfText"
        result += "افت سرمایه: ${String.format(Locale.US, "%.2f", number(stats, "max_drawdown_percent"))}٪ • امید ریاضی: ${String.format(Locale.US, "%+.3f", number(stats, "expectancy_usdt"))} USDT"
        if (key == "ai_hunter_x9") {
            result += "حداقل امتیاز ورود: ۸ از ۱۰ • روند ۱۵m + RSI/MACD/حجم/VWAP در ۵m + شکار نقدینگی در ۱m"
            val x9Trades = variant.optJSONArray("trades") ?: JSONArray()
            if (x9Trades.length() > 0) {
                val lastX9 = x9Trades.optJSONObject(x9Trades.length() - 1) ?: JSONObject()
                val factors = lastX9.optJSONObject("x9_factors") ?: JSONObject()
                result += "امتیاز آخرین سیگنال آزمایشی: ${lastX9.optInt("x9_score")} از ۱۰ • نوع شکار: ${factors.optString("liquidity_sweep", "نامشخص")}"
            } else {
                result += "در این نمونه هیچ سیگنال X9 با امتیاز کافی پیدا نشد؛ این یعنی عدم ورود، نه خطای سیستم."
            }
        }
        val folds = variant.optJSONArray("folds") ?: JSONArray()
        for (i in 0 until folds.length()) {
            val fold = folds.optJSONObject(i) ?: continue
            val fs = fold.optJSONObject("stats") ?: JSONObject()
            result += "بخش ${fold.optInt("fold")}: ${fold.optInt("out_of_sample_trades")} معامله • خالص ${String.format(Locale.US, "%+.2f", number(fs, "net_pnl_usdt"))} USDT"
        }
    }
    val ranking = root.optJSONArray("ranking_by_oos_profit_factor_then_net_pnl") ?: JSONArray()
    if (ranking.length() > 0) result += "رتبه‌بندی اولیه بر اساس PF و سود خالص: " +
        (0 until ranking.length()).joinToString(" ← ") { ranking.optString(it) }
    result += "شرط عبور: سود خالص مثبت، PF بالاتر از ۱٫۱۵، افت سرمایه کمتر از ۱۰٪ و حداقل ۵۰ معامله خارج از نمونه."
    result += "کارمزد هر سمت ۰٫۰۶٪ • لغزش هر سمت ۰٫۰۵٪ • فاندینگ و کیفیت اجرای زنده مدل نشده‌اند."
    result += "ریسک اسمی هر معامله ۱۵ USDT است؛ سقف تضمینی زیان نیست و معادل ۳٪ سرمایه آزمایشی ۵۰۰ دلاری است."
    result += "فقط بک‌تست تاریخی؛ هیچ سفارش واقعی یا آزمایشی به حساب LBank ارسال نشده است."
    return result
}

private fun runStrategyBacktest(symbolInput: String, category: String, timeframe: String, limit: Int): List<String> {
    val raw = symbolInput.trim().uppercase(Locale.US)
    if (raw.isBlank()) throw IllegalArgumentException("نماد ارز را وارد کن؛ مثل BTC یا ETH.")
    if (timeframe !in setOf("1h", "4h")) throw IllegalArgumentException("تایم‌فریم بک‌تست باید ۱ یا ۴ ساعت باشد.")
    if (limit !in setOf(250, 500, 1000)) throw IllegalArgumentException("تعداد کندل انتخاب‌شده معتبر نیست.")
    val symbol = if (category == "spot") {
        val normalized = raw.replace("/", "_").replace("-", "_")
        if (normalized.contains("_")) normalized.lowercase(Locale.US)
        else {
            val quote = quoteCoinFromSymbol(raw) ?: "USDT"
            raw.removeSuffix(quote).lowercase(Locale.US) + "_" + quote.lowercase(Locale.US)
        }
    } else compactSymbol(raw)

    val request = JSONObject().put("category", category).put("symbol", symbol)
        .put("interval", timeframe).put("limit", limit).put("type", "market")
    val response = lbankPost("/api/v3/market/kline", request)
    if (response.optString("code") != "200") {
        throw IllegalStateException("LBank داده تاریخی را تأیید نکرد: " + response.optString("msg", response.toString().take(180)))
    }
    val rawRows = dataList(response)
    val candles = ArrayList<Candle>()
    for (index in 0 until rawRows.length()) {
        val row = rawRows.optJSONObject(index) ?: continue
        var timestamp = number(row, "timestamp", "ts", "time").toLong()
        if (timestamp in 1..999999999999L) timestamp *= 1000L
        val open = number(row, "open", "o")
        val high = number(row, "high", "h")
        val low = number(row, "low", "l")
        val close = number(row, "close", "c")
        val volume = number(row, "volume", "qty", "vol", "amount")
        if (timestamp > 0L && open > 0.0 && high > 0.0 && low > 0.0 && close > 0.0) {
            candles.add(Candle(timestamp, open, high, low, close, volume))
        }
    }
    val rows = candles.distinctBy { it.time }.sortedBy { it.time }
    if (rows.size < 80) throw IllegalStateException("فقط " + rows.size + " کندل معتبر دریافت شد؛ حداقل ۸۰ کندل لازم است.")

    data class SimTrade(
        val direction: String, val signalTime: Long, val entryTime: Long, val exitTime: Long,
        val entry: Double, val stop: Double, val tp1: Double, val tp2: Double,
        val net: Double, val r: Double, val reason: String
    )
    val trades = ArrayList<SimTrade>()
    var i = 60
    while (i < rows.size - 1) {
        val history = rows.subList(0, i + 1)
        val closes = history.map { it.close }
        val volumes = history.map { it.volume }
        val fast = ema(closes.takeLast(60), 20)
        val slow = ema(closes.takeLast(60), 50)
        val strength = rsi(closes.takeLast(30))
        val priorVolumes = volumes.takeLast(21).dropLast(1)
        val averageVolume = if (priorVolumes.isNotEmpty()) priorVolumes.average() else 0.0
        val volumeRatio = if (averageVolume > 0.0) volumes.last() / averageVolume else 0.0
        if (volumeRatio < 1.2) { i++; continue }
        val direction = when {
            fast > slow && strength in 52.0..68.0 -> "LONG"
            fast < slow && strength in 32.0..48.0 -> "SHORT"
            else -> null
        }
        if (direction == null || (category == "spot" && direction == "SHORT")) { i++; continue }

        val signal = rows[i]
        val entryBar = rows[i + 1]
        val entry = entryBar.open
        val volatility = atr(history.takeLast(16))
        if (entry <= 0.0 || volatility <= 0.0) { i++; continue }
        val distance = max(volatility * 1.2, entry * 0.0025)
        val stop = if (direction == "LONG") entry - distance else entry + distance
        val target1 = if (direction == "LONG") entry + distance else entry - distance
        val target2 = if (direction == "LONG") entry + 2.0 * distance else entry - 2.0 * distance
        val entryFill = entry * (if (direction == "LONG") 1.0 + PAPER_SLIPPAGE else 1.0 - PAPER_SLIPPAGE)
        val stopFill = stop * (if (direction == "LONG") 1.0 - PAPER_SLIPPAGE else 1.0 + PAPER_SLIPPAGE)
        val grossLossPerUnit = if (direction == "LONG") entryFill - stopFill else stopFill - entryFill
        val lossPerUnitWithCosts = grossLossPerUnit + (entryFill + stopFill) * PAPER_FEE_RATE
        if (lossPerUnitWithCosts <= 0.0) { i++; continue }
        val quantity = PAPER_RISK_USD / lossPerUnitWithCosts
        var remaining = quantity
        var gross = 0.0
        var fees = entryFill * quantity * PAPER_FEE_RATE
        var firstTargetDone = false
        var exitReason = "end_of_data"
        var lastIndex = rows.lastIndex
        fun closePosition(requestedQty: Double, price: Double) {
            val qty = minOf(requestedQty, remaining)
            if (qty <= 0.0) return
            val fill = price * (if (direction == "LONG") 1.0 - PAPER_SLIPPAGE else 1.0 + PAPER_SLIPPAGE)
            gross += (if (direction == "LONG") fill - entryFill else entryFill - fill) * qty
            fees += fill * qty * PAPER_FEE_RATE
            remaining -= qty
        }
        for (j in (i + 1) until rows.size) {
            val bar = rows[j]
            val stopHit = if (direction == "LONG") bar.low <= stop else bar.high >= stop
            val firstHit = if (direction == "LONG") bar.high >= target1 else bar.low <= target1
            val secondHit = if (direction == "LONG") bar.high >= target2 else bar.low <= target2
            if (stopHit) {
                closePosition(remaining, stop)
                exitReason = "stop_loss"; lastIndex = j
                break
            }
            if (!firstTargetDone && firstHit) {
                closePosition(quantity * 0.5, target1)
                firstTargetDone = true
            }
            if (firstTargetDone && remaining > quantity * 1e-10 && secondHit) {
                closePosition(remaining, target2)
                exitReason = "take_profit_2"; lastIndex = j
                break
            }
            if (remaining <= quantity * 1e-10) {
                exitReason = "take_profit_2"; lastIndex = j
                break
            }
        }
        if (remaining > quantity * 1e-10) closePosition(remaining, rows[lastIndex].close)
        val net = gross - fees
        trades.add(SimTrade(direction, signal.time, entryBar.time, rows[lastIndex].time, entryFill,
            stop, target1, target2, net, net / PAPER_RISK_USD, exitReason))
        i = max(lastIndex + 1, i + 1)
    }

    val wins = trades.count { it.net > 0.0 }
    val losses = trades.count { it.net < 0.0 }
    val netPnl = trades.sumOf { it.net }
    val grossWins = trades.filter { it.net > 0.0 }.sumOf { it.net }
    val grossLosses = -trades.filter { it.net < 0.0 }.sumOf { it.net }
    val profitFactor = when {
        grossLosses > 0.0 -> "%.2f".format(Locale.US, grossWins / grossLosses)
        grossWins > 0.0 -> "∞"
        else -> "—"
    }
    var equity = 500.0
    var peak = equity
    var maxDrawdown = 0.0
    trades.forEach { trade ->
        equity += trade.net
        if (equity > peak) peak = equity
        if (peak > 0.0) maxDrawdown = max(maxDrawdown, (peak - equity) / peak * 100.0)
    }
    val longTrades = trades.filter { it.direction == "LONG" }
    val shortTrades = trades.filter { it.direction == "SHORT" }
    val winRate = if (trades.isNotEmpty()) wins * 100.0 / trades.size else 0.0
    val expectancy = if (trades.isNotEmpty()) netPnl / trades.size else 0.0
    val dateFormat = java.text.SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.US)
    val lines = arrayListOf(
        "بک‌تست تاریخی LBank • " + symbol + " • " + if (category == "linear") "فیوچرز" else "اسپات",
        "منبع: API مستقیم LBank • محاسبات روی گوشی • " + rows.size + " کندل از سقف درخواستی " + limit,
        "تایم‌فریم: " + timeframe + " • بازه: " + dateFormat.format(java.util.Date(rows.first().time)) + " تا " + dateFormat.format(java.util.Date(rows.last().time)),
        "استراتژی: EMA20/50 + RSI14 + حجم نسبی حداقل ۱٫۲ • ورود کندل بعدی • حد ضرر ۱٫۲ ATR • خروج نصف در ۱R و نصف در ۲R",
        "سرمایه فرضی آغازین: ۵۰۰ USDT • بودجه ریسک هر معامله: " + fmt(PAPER_RISK_USD) + " USDT",
        "تعداد معاملات: " + trades.size + " • برد: " + wins + " • باخت: " + losses,
        "نرخ برد: " + "%.2f".format(Locale.US, winRate) + "٪ • سود/زیان خالص: " + fmt(netPnl) + " USDT",
        "سرمایه نهایی فرضی: " + fmt(equity) + " USDT • امید ریاضی هر معامله: " + fmt(expectancy) + " USDT",
        "Profit Factor: " + profitFactor + " • حداکثر افت سرمایه: " + "%.2f".format(Locale.US, maxDrawdown) + "٪",
        "لانگ: " + longTrades.size + " معامله • خالص " + fmt(longTrades.sumOf { it.net }) + " USDT",
        "شورت: " + shortTrades.size + " معامله • خالص " + fmt(shortTrades.sumOf { it.net }) + " USDT",
        "کارمزد هر سمت: " + (PAPER_FEE_RATE * 100.0) + "٪ • اسلیپیج هر سمت: " + (PAPER_SLIPPAGE * 100.0) + "٪",
        "اجرای صرفاً آزمایشی؛ هیچ سفارش واقعی ارسال نشده است."
    )
    trades.take(40).forEach { trade ->
        lines.add(trade.direction + " • ورود " + fmt(trade.entry) + " • حد ضرر " + fmt(trade.stop) +
            " • اهداف " + fmt(trade.tp1) + " / " + fmt(trade.tp2) + " • خروج " + trade.reason +
            " • خالص " + fmt(trade.net) + " USDT • " + "%.2f".format(Locale.US, trade.r) + "R")
    }
    lines.add("محدودیت: شبیه‌سازی OHLC است؛ اگر حد ضرر و هدف در یک کندل لمس شوند، حد ضرر مقدم فرض می‌شود.")
    lines.add("محدودیت: کارمزد و لغزش قیمت تخمینی‌اند و تاریخچه در دسترس LBank ممکن است از تعداد درخواستی کمتر باشد.")
    lines.add("محدودیت: این استراتژی مبنای پژوهشی است و سودآوری آن تضمین یا اعتبارسنجی نشده است.")
    return lines
}
private fun fmt(v: Double): String = if (v >= 1) "%.6f".format(Locale.US, v) else "%.9f".format(Locale.US, v)

private fun marketLines(category: String): List<String> {
    val instruments = fetchMarketInstruments(category)
    val rows = dataList(lbankPost("/api/v3/market/tickers-full", JSONObject().put("category", category)))
    val tickerRows = (0 until rows.length()).mapNotNull { rows.optJSONObject(it) }
    val quoteUsd = mutableMapOf("USDT" to 1.0, "USDC" to 1.0, "USD" to 1.0)
    tickerRows.forEach { ticker ->
        val raw = ticker.optString("s").ifBlank { ticker.optString("symbol") }
        val instrument = instruments[compactSymbol(raw)] ?: return@forEach
        if (instrument.quoteCoin in setOf("USDT", "USDC", "USD")) {
            val price = number(ticker, "c", "last", "lastPrice", "price", "close")
            if (price > 0.0) quoteUsd.putIfAbsent(instrument.baseCoin, price)
        }
    }
    return tickerRows.mapNotNull { ticker ->
        val raw = ticker.optString("s").ifBlank { ticker.optString("symbol") }
        val instrument = instruments[compactSymbol(raw)] ?: return@mapNotNull null
        if (!instrument.online || raw.isBlank()) return@mapNotNull null
        val turnover = number(ticker, "u", "turnover24", "turnover", "vol")
        val rate = quoteUsd[instrument.quoteCoin]
        val turnoverLabel = if (rate != null) {
            "گردش ۲۴ساعته تقریبی " + usd(turnover * rate)
        } else {
            "گردش ۲۴ساعته " + String.format(Locale.US, "%.4f", turnover) +
                " " + instrument.quoteCoin + " (نرخ تبدیل USD موجود نیست)"
        }
        Triple(raw, number(ticker, "c", "last", "lastPrice", "price", "close"), turnover * (rate ?: 0.0)) to turnoverLabel
    }.sortedByDescending { it.first.third }.map { pair ->
        val market = pair.first
        market.first + " | قیمت " + fmt(market.second) + " " +
            (instruments[compactSymbol(market.first)]?.quoteCoin ?: "") + " | " + pair.second
    }
}
private fun dexLines(): List<String> {
    val output = LinkedHashMap<String, String>()
    try {
        val boosts = JSONArray(http("GET","https://api.dexscreener.com/token-boosts/latest/v1"))
        for (i in 0 until boosts.length()) {
            val x = boosts.optJSONObject(i) ?: continue
            val address = x.optString("tokenAddress")
            val chain = x.optString("chainId")
            if (address.isNotBlank()) {
                val key = "$chain:$address"
                output[key] = "🔥 توکن دارای Boost جدید • $chain\nآدرس: $address\nمقدار Boost: ${number(x,"totalAmount","amount")}\nhttps://dexscreener.com/$chain/$address\nBoost تبلیغاتی است و به‌معنای خرید واقعی یا اعتبار پروژه نیست."
            }
        }
    } catch (_: Exception) { }
    try {
        val profiles = JSONArray(http("GET","https://api.dexscreener.com/token-profiles/latest/v1"))
        for (i in 0 until profiles.length()) {
            val x = profiles.optJSONObject(i) ?: continue
            val address = x.optString("tokenAddress")
            val chain = x.optString("chainId")
            if (address.isNotBlank()) {
                val key = "$chain:$address"
                if (!output.containsKey(key)) output[key] = "🆕 پروفایل تازه • ${x.optString("symbol").ifBlank { address.take(12) }} • $chain\nآدرس: $address\n${x.optString("url")}\nپروفایل تازه؛ امنیت یا خرید نهنگ را ثابت نمی‌کند."
            }
        }
    } catch (e: Exception) {
        if (output.isEmpty()) throw e
    }
    if (output.isEmpty()) return listOf("فعلاً توکن تازه‌ای از منابع عمومی دریافت نشد.")
    return output.values.take(60)
}

private fun memeCoinRadarLines(): List<String> {
    val candidates = LinkedHashMap<String, Pair<String, String>>()
    val errors = mutableListOf<String>()
    for (endpoint in listOf("token-boosts/latest/v1", "token-profiles/latest/v1")) {
        try {
            val rows = JSONArray(http("GET", "https://api.dexscreener.com/$endpoint"))
            for (i in 0 until rows.length()) {
                val x = rows.optJSONObject(i) ?: continue
                val chain = x.optString("chainId")
                val address = x.optString("tokenAddress")
                if (chain.isNotBlank() && address.isNotBlank()) candidates["$chain:$address"] = chain to address
            }
        } catch (e: Exception) { errors += "$endpoint: ${describeNetworkError(e)}" }
    }
    if (candidates.isEmpty()) return listOf(
        "رادار میم‌کوین: فهرست توکن‌های تازه از DexScreener دریافت نشد.",
        "این وضعیت به معنی نبود فرصت نیست؛ منبع داده در دسترس نبود."
    ) + errors.take(2)
    data class Candidate(
        val symbol: String, val chain: String, val url: String, val liquidity: Double,
        val volume24h: Double, val volume1h: Double, val change1h: Double,
        val txns1h: Int, val buys1h: Int, val sells1h: Int, val ageHours: Double
    )
    val ranked = mutableListOf<Pair<Int, Candidate>>()
    for ((chain, address) in candidates.values.take(18)) {
        try {
            val pairs = JSONArray(http("GET", "https://api.dexscreener.com/token-pairs/v1/$chain/$address"))
            val pair = (0 until pairs.length()).mapNotNull { pairs.optJSONObject(it) }
                .filter { it.optString("chainId") == chain }
                .maxByOrNull { number(it.optJSONObject("liquidity") ?: JSONObject(), "usd") } ?: continue
            val liquidity = number(pair.optJSONObject("liquidity") ?: JSONObject(), "usd")
            val volume = pair.optJSONObject("volume") ?: JSONObject()
            val changes = pair.optJSONObject("priceChange") ?: JSONObject()
            val h1 = (pair.optJSONObject("txns") ?: JSONObject()).optJSONObject("h1") ?: JSONObject()
            val buys = h1.optInt("buys"); val sells = h1.optInt("sells"); val total = buys + sells
            val vol1h = number(volume, "h1"); val vol24h = number(volume, "h24")
            val change1h = number(changes, "h1")
            val created = pair.optLong("pairCreatedAt")
            val age = if (created > 0) ((System.currentTimeMillis() - created).coerceAtLeast(0L) / 3600000.0) else 0.0
            val base = pair.optJSONObject("baseToken") ?: JSONObject()
            val symbol = base.optString("symbol").ifBlank { address.take(10) }
            val url = pair.optString("url").ifBlank { "https://dexscreener.com/$chain/$address" }
            var score = 0
            score += when { liquidity >= 100000 -> 25; liquidity >= 25000 -> 15; liquidity >= 10000 -> 8; else -> 0 }
            score += when { vol24h >= 500000 -> 20; vol24h >= 100000 -> 12; vol24h >= 25000 -> 6; else -> 0 }
            score += when { vol1h >= 25000 -> 15; vol1h >= 5000 -> 8; else -> 0 }
            score += when { total >= 100 -> 15; total >= 30 -> 8; else -> 0 }
            if (change1h in 1.0..18.0) score += 10
            if (buys > sells && total >= 20) score += 10
            if (age >= 6.0) score += 5
            if (liquidity < 5000 || total < 5 || change1h > 80.0 || change1h < -35.0) score -= 20
            ranked += score.coerceIn(0, 100) to Candidate(symbol, chain, url, liquidity, vol24h, vol1h, change1h, total, buys, sells, age)
        } catch (_: Exception) { }
    }
    if (ranked.isEmpty()) return listOf("توکن‌های کاندید پیدا شدند، اما داده جفت‌ارز و نقدشوندگی برای ارزیابی دریافت نشد.")
    val top = ranked.sortedByDescending { it.first }.take(12)
    val out = mutableListOf<String>()
    out += "رادار میم‌کوین • ${top.size} جفت‌ارز بررسی‌شده • منبع داده: DexScreener"
    out += "امتیاز فقط رتبه‌بندی اولیه شتاب/ریسک است؛ پیش‌بینی قطعی رشد یا توصیه خرید نیست."
    for ((score, c) in top) {
        val risk = when {
            c.liquidity < 10000 || c.txns1h < 10 -> "ریسک بسیار بالا: نقدشوندگی یا تعداد معاملات کم"
            c.change1h > 35 -> "هشدار: حرکت یک‌ساعته بیش‌ازحد داغ؛ خطر تعقیب قیمت"
            c.ageHours in 0.0..6.0 -> "ریسک بالا: جفت‌ارز بسیار تازه"
            else -> "نیازمند بررسی قرارداد، مالکیت و تمرکز هولدرها"
        }
        val flow = if (c.buys1h > c.sells1h) "غلبه خرید" else if (c.sells1h > c.buys1h) "غلبه فروش" else "تعادل/نمونه ناکافی"
        out += "${c.symbol} • امتیاز رادار $score/100 • ${c.chain}\n" +
            "نقدشوندگی: ${usd(c.liquidity)} • حجم ۲۴ساعته: ${usd(c.volume24h)} • حجم ۱ساعته: ${usd(c.volume1h)}\n" +
            "تغییر ۱ساعته: ${String.format(Locale.US, "%+.2f%%", c.change1h)} • معاملات: ${c.txns1h} (خرید ${c.buys1h}/فروش ${c.sells1h})\n" +
            "جریان: $flow • سن جفت‌ارز: ${if (c.ageHours > 0) String.format(Locale.US, "%.1f ساعت", c.ageHours) else "نامشخص"}\n" +
            "$risk\n${c.url}"
    }
    out += "هشدار: Boost تبلیغاتی، خرید واقعی را ثابت نمی‌کند. پیش از هر تصمیم، قرارداد، امکان فروش، مالیات توکن، قفل نقدینگی، مالکیت و تمرکز هولدرها باید جداگانه بررسی شوند."
    return out
}

private fun analyzeOneAsset(raw: String, category: String, timeframe: String): List<String> {
    val cleaned = raw.uppercase(Locale.US).replace(Regex("[^A-Z0-9]"), "")
    if (cleaned.isBlank()) return listOf("نماد ارز را وارد کن؛ مثل BTC")
    val symbol = if (quoteCoinFromSymbol(cleaned) != null) cleaned else cleaned + "USDT"
    val rows = dataList(lbankPost("/api/v3/market/tickers-full", JSONObject().put("category", category)))
    val ticker = (0 until rows.length()).mapNotNull { rows.optJSONObject(it) }.firstOrNull {
        it.optString("s").ifBlank { it.optString("symbol") }.replace(Regex("[^A-Z0-9]"), "").equals(symbol, true)
    } ?: throw IllegalStateException(symbol + " در بازار انتخابی LBank پیدا نشد.")
    val marketSymbol = lbankSymbol(symbol, category)
    val main = loadCandles(marketSymbol, timeframe, category)
    val confirmTf = if (timeframe == "15m") "1h" else if (timeframe == "1h") "4h" else "1d"
    val confirm = loadCandles(marketSymbol, confirmTf, category)
    val closes = main.map { it.close }
    val e20 = ema(closes, 20); val e50 = ema(closes, 50); val strength = rsi(closes)
    val tech = technicalSignal(marketSymbol, main, confirm, timeframe)
    val out = ArrayList<String>()
    out.add("تحلیل اختصاصی " + symbol + " • " + (if (category == "spot") "اسپات" else "فیوچرز"))
    out.add("قیمت: " + fmt(number(ticker, "c", "last", "lastPrice", "price")) + " USDT")
    out.add("تایم‌فریم: " + timeframe + " • تأیید: " + confirmTf)
    out.add("RSI: " + "%.1f".format(Locale.US, strength) + " • EMA20: " + fmt(e20) + " • EMA50: " + fmt(e50))
    if (tech == null) out.add("سیگنال معتبر فعلاً وجود ندارد؛ شرایط تکنیکال ورود کامل نیست.")
    else {
        out.add("سناریوی تکنیکال: " + tech.side + " • امتیاز " + tech.technical + "/100")
        out.add("ورود مرجع: " + fmt(tech.entry) + " • حد ضرر: " + fmt(tech.stop) + " • اهداف: " + fmt(tech.target1) + " / " + fmt(tech.target2))
        out.add(tech.reasons.joinToString("؛ "))
    }
    try {
        val w = whaleScore(baseAsset(symbol), fetchWhales())
        out.add("نهنگ‌ها: " + (w.first?.toString() ?: "داده مرتبط موجود نیست"))
        out.addAll(w.second)
    } catch (e: Exception) { out.add("داده نهنگ: " + (describeNetworkError(e))) }
    try {
        val n = newsScore(baseAsset(symbol), fetchNews())
        out.add("اخبار مرتبط: " + (n.first?.toString() ?: "خبر مرتبط پیدا نشد"))
        out.addAll(n.second)
    } catch (e: Exception) { out.add("اخبار: " + (describeNetworkError(e))) }
    out.add("تحلیل آزمایشی است؛ پیش از معامله واقعی، در Paper Trading اعتبارسنجی شود.")
    return out
}

private val trackedPeople = listOf("elon musk","vitalik","cz","changpeng zhao","donald trump","jerome powell","michael saylor","arthur hayes","justin sun","cathie wood")
private val breakingNewsTerms = listOf("breaking", "urgent", "just in", "hack", "exploit", "hacked", "security breach", "bankrupt", "insolvency", "liquidation", "halted", "suspended")
private val marketNewsTerms = listOf("federal reserve", "fed ", "interest rate", "inflation", "cpi", "fomc", "etf", "sec ", "regulation", "regulatory", "congress", "treasury", "macro", "tariff", "recession", "dollar index")
private val projectNewsTerms = listOf("listing", "delisting", "mainnet", "testnet", "upgrade", "protocol", "partnership", "integration", "token", "airdrop", "exchange", "binance", "coinbase", "lbank", "ethereum", "bitcoin", "solana", "launch")
private fun newsImpactAnalysis(a: Article): String {
    val t = a.text.lowercase(Locale.US)
    val positive = listOf("approval", "approved", "adoption", "partnership", "integration", "listing", "inflow", "buyback", "upgrade", "mainnet", "etf inflow", "investment", "launch").count { t.contains(it) }
    val negative = listOf("hack", "exploit", "breach", "lawsuit", "sued", "delisting", "delist", "outage", "insolvency", "bankrupt", "unlock", "drained", "investigation", "ban", "fine", "liquidation").count { t.contains(it) }
    val macro = listOf("federal reserve", "fed ", "inflation", "interest rate", "tariff", "recession", "treasury").any { t.contains(it) }
    val security = listOf("hack", "exploit", "breach", "drained", "stolen").any { t.contains(it) }
    val regulatory = listOf("sec ", "regulation", "regulator", "lawsuit", "court", "ban", "fine").any { t.contains(it) }
    val score = positive - negative
    val direction = when {
        security || score <= -2 -> "احتمالاً منفی"
        score >= 2 -> "احتمالاً مثبت"
        macro && t.contains("inflation") -> "دوپهلو؛ وابسته به برداشت بازار از تورم و نرخ بهره"
        else -> "نامشخص یا خنثی"
    }
    val magnitude = when {
        security || abs(score) >= 3 || regulatory -> "بالقوه زیاد، اما نیازمند تأیید"
        abs(score) == 2 || macro -> "متوسط"
        else -> "کم یا نامشخص"
    }
    val confidence = when {
        security || abs(score) >= 3 -> "متوسط (قاعده‌محور)"
        abs(score) >= 1 || macro || regulatory -> "پایین تا متوسط (قاعده‌محور)"
        else -> "پایین"
    }
    val rationale = when {
        security -> "ریسک امنیتی می‌تواند اعتماد، نقدشوندگی و فشار فروش دارایی یا پلتفرم مرتبط را افزایش دهد."
        regulatory -> "خبر نظارتی ممکن است دسترسی صرافی‌ها، جریان سرمایه و ریسک حقوقی پروژه‌ها را تغییر دهد؛ جهت نهایی به جزئیات تصمیم بستگی دارد."
        macro -> "خبر کلان از مسیر انتظارات نرخ بهره و اشتهای ریسک بر بازار رمزارز اثر می‌گذارد؛ واکنش می‌تواند برخلاف برداشت اولیه از تیتر باشد."
        score > 0 -> "نشانه‌های پذیرش، همکاری یا توسعه می‌توانند تقاضا و توجه بازار را تقویت کنند؛ تحقق اثر به اجرا و جریان سرمایه وابسته است."
        score < 0 -> "نشانه‌های منفی می‌توانند اعتماد و نقدشوندگی را تضعیف کنند؛ شدت اثر به گستره رویداد و دارایی‌های درگیر بستگی دارد."
        else -> "از متن خبر جهت روشن و قابل اتکایی استخراج نشد؛ از ساختن سیگنال صرفاً بر پایه تیتر خودداری می‌شود."
    }
    val altEffect = if (security || regulatory || score < 0) "منفی‌تر برای پروژه/توکن مستقیماً درگیر؛ سایر آلت‌کوین‌ها نامشخص" else if (score > 0) "مثبت احتمالی برای توکن مرتبط؛ سرایت به بقیه آلت‌کوین‌ها تأیید نشده" else "نامشخص"
    val btcEffect = if (macro || regulatory) direction else "اثر مستقیم بر BTC از این خبر مشخص نیست"
    val memeEffect = if (macro) "وابسته به اشتهای ریسک؛ معمولاً حساس و پرنوسان" else "اثر مستقیم قابل اثبات نیست؛ میم‌کوین‌ها ممکن است مستقل حرکت کنند"
    return "تحلیل اثر خبر • الگوریتمی و غیرهوش‌مصنوعی\nجهت کلی: $direction • شدت بالقوه: $magnitude • اطمینان: $confidence\nبیت‌کوین: $btcEffect\nآلت‌کوین‌ها: $altEffect\nمیم‌کوین‌ها: $memeEffect\nافق ۵–۱۵ دقیقه: واکنش اولیه نامطمئن؛ فقط با حجم و کندل تأیید شود.\nافق ۱–۴ ساعت: $direction در صورت تأیید جریان سرمایه و تداوم واکنش قیمت.\nافق ۲۴ ساعت: اثر وابسته به اجرای خبر، جزئیات و اخبار متضاد؛ جهت قطعی نیست.\nمنطق: $rationale\nابطال/احتیاط: خبر تکذیب شود، جزئیات تغییر کند، یا قیمت با حجم معتبر خلاف جهت حرکت کند.\nواکنش واقعی قیمت: در این کارت هنوز با داده قیمتِ هم‌زمان تطبیق داده نشده؛ تیتر را معادل حرکت بازار ندان."
}

private fun categorizedNewsLines(label: String, articles: List<Article>): List<String> {
    val result = ArrayList<String>()
    result.add("اخبار دسته «$label»: ${articles.size}")
    result.add("ترجمه فارسی و تحلیل اثر هر خبر نمایش داده می‌شود. تحلیل اثر، الگوریتمی و قاعده‌محور است؛ نه نظر قطعی بازار و نه خروجی مدل زبانی.")
    if (articles.isEmpty()) result.add("در خبرهای دریافت‌شده، موردی با معیارهای این دسته پیدا نشد.")
    articles.forEach { a ->
        result.add("📰 ${a.title}\nخلاصه فارسی: ${a.description}\n" +
            (if (a.articleText.isNotBlank()) "متن کامل فارسی:\n${a.articleText}\n" else "متن کامل فارسی از ناشر در دسترس نبود؛ فقط خلاصه ترجمه شده است.\n") +
            "${newsImpactAnalysis(a)}\nوضعیت ترجمه: ${a.translationStatus}\nمنبع: ${a.source} • ${a.published}\nعنوان اصلی: ${a.originalTitle}\n${a.url}")
    }
    return result
}
private fun articleMatches(article: Article, terms: List<String>): Boolean =
    terms.any { term -> article.text.contains(term, ignoreCase = true) }

private fun strategyLibraryLines(): List<String> = listOf(
    "کتابخانه استراتژی‌ها • راهنمای انتخاب و آزمایش",
    "این بخش فهرست روش‌های معاملاتی را معرفی می‌کند؛ نمایش یک روش به معنی فعال‌بودن یا سودده‌بودن آن نیست. هر روش باید با داده تاریخی، کارمزد، لغزش و آزمون خارج از نمونه ارزیابی شود.",
    "۱) تعقیب روند (Trend Following)\nبازار: اسپات و فیوچرز • تایم‌فریم: ۱۵دقیقه تا ۴ساعت\nمنطق: هم‌جهتی EMA20 و EMA50، شیب EMA200 و ADX؛ ورود فقط پس از تثبیت روند و خروج با شکست ساختار یا حدضرر.\nریسک: در بازار خنثی سیگنال‌های کاذب زیاد می‌شود.",
    "۲) شکست مقاومت/حمایت (Breakout)\nبازار: اسپات و فیوچرز • تایم‌فریم: ۵دقیقه تا ۴ساعت\nمنطق: بسته‌شدن کندل بیرون محدوده با حجم بالاتر از میانگین؛ ترجیحاً ورود پس از retest سطح شکسته‌شده.\nریسک: شکست جعلی؛ ورود روی سایه کندل ممنوع.",
    "۳) پولبک در روند (Pullback / Retest)\nبازار: اسپات و فیوچرز • تایم‌فریم: ۵دقیقه و ۱۵دقیقه\nمنطق: ابتدا روند و حرکت معتبر، سپس اصلاح کم‌حجم به حمایت/مقاومت یا VWAP و ورود پس از کندل تأیید.\nریسک: اصلاح ممکن است به برگشت کامل روند تبدیل شود.",
    "۴) جهش حجم و بازگشت (Volume Spike + Reversal)\nبازار: آلت‌کوین و میم‌کوین فیوچرز • تایم‌فریم: ۱۵دقیقه/۵دقیقه\nمنطق: حجم غیرعادی و حرکت اولیه، انتظار برای پولبک کنترل‌شده و تأیید برگشت؛ همین ایده در اسکنر پولبک حجم برنامه به‌صورت آزمایشی پیاده شده است.\nریسک: نقدشوندگی کم، اسلیپیج و پامپ‌ودامپ.",
    "۵) بازگشت به میانگین (Mean Reversion)\nبازار: بیشتر بازارهای نقدشونده • تایم‌فریم: ۵دقیقه تا ۱ساعت\nمنطق: فاصله غیرعادی از VWAP/باند بولینگر همراه با ضعف مومنتوم؛ ورود فقط پس از نشانه برگشت.\nریسک: در روندهای قدرتمند، قیمت می‌تواند مدت زیادی در ناحیه افراطی بماند.",
    "۶) فشردگی و انبساط نوسان (Bollinger Squeeze)\nبازار: اسپات و فیوچرز • تایم‌فریم: ۱۵دقیقه تا ۴ساعت\nمنطق: کاهش پهنای باند و سپس شکست همراه حجم؛ جهت معامله را شکست معتبر تعیین می‌کند.\nریسک: فشردگی به‌تنهایی جهت حرکت را پیش‌بینی نمی‌کند.",
    "۷) واگرایی RSI/MACD\nبازار: اسپات و فیوچرز • تایم‌فریم: ۱۵دقیقه تا ۴ساعت\nمنطق: اختلاف سقف/کف قیمت با مومنتوم؛ فقط با تأیید ساختار قیمت یا شکست خط روند وارد شو.\nریسک: واگرایی می‌تواند چندین بار در خلاف جهت روند باقی بماند.",
    "۸) جریان سفارش و معاملات بزرگ (Order Flow / Large Trades)\nبازار: عمدتاً فیوچرز • تایم‌فریم: لحظه‌ای تا ۱۵دقیقه\nمنطق: مقایسه فشار خرید و فروش، حجم معاملات بزرگ و واکنش قیمت در سطوح مهم.\nریسک: نمونه معاملات قابل مشاهده الزاماً هویت نهنگ یا کل جریان بازار را نشان نمی‌دهد.",
    "۹) مشتقات و ازدحام موقعیت‌ها (Open Interest / Funding)\nبازار: فیوچرز • تایم‌فریم: ۵دقیقه تا ۴ساعت\nمنطق: ترکیب تغییر OI، قیمت، فاندینگ و لیکوییدیشن برای تشخیص ازدحام لانگ/شورت؛ به‌تنهایی جهت قطعی نمی‌دهد.\nریسک: داده OI و فاندینگ ممکن است ناقص یا با تأخیر باشد.",
    "۱۰) معامله بر اساس خبر و رویداد (News Catalyst)\nبازار: BTC، آلت‌کوین و میم‌کوین • افق: ۵دقیقه تا ۲۴ساعت\nمنطق: راستی‌آزمایی منبع، تشخیص دارایی‌های متأثر، سنجش مثبت/منفی/خنثی بودن اثر و مقایسه واکنش واقعی بازار با انتظار.\nریسک: خبر ممکن است از قبل در قیمت لحاظ شده باشد یا شایعه باشد.",
    "۱۱) مومنتوم میم‌کوین و توکن تازه (Meme Momentum)\nبازار: توکن‌های پرنوسان • تایم‌فریم: ۱دقیقه تا ۱۵دقیقه\nمنطق: رشد حجم و نقدشوندگی، شتاب قیمت، توزیع معاملات و بررسی امنیت/نقدینگی قرارداد؛ ورود بعد از تثبیت یا پولبک.\nریسک: دستکاری، نقدینگی خروج ناکافی، قرارداد مخرب و لغزش شدید.",
    "۱۲) شبکه‌ای/پله‌ای (Grid) و خرید پله‌ای (DCA)\nبازار: عمدتاً اسپات و بازار رنج • افق: چندساعته تا چندروزه\nمنطق: تقسیم ورود و خروج به پله‌های ازپیش‌تعریف‌شده؛ فقط در محدوده و با سقف سرمایه مشخص.\nریسک: در روند یک‌طرفه می‌تواند موجودی را در زیان انباشته کند.",
    "وضعیت اجرا: روش‌های بالا در این صفحه معرفی شده‌اند. تنها مدل‌هایی که در بخش آزمایشگاه/بک‌تست انتخاب و واقعاً اجرا می‌شوند، نتیجه قابل‌اندازه‌گیری دارند. تا زمان اثبات با بک‌تست و Paper Trading، هیچ‌کدام مجوز معامله واقعی نیستند."
)

private const val VOLUME_LONG_PREFS = "volume_long_strategy_v1"
private const val VOLUME_LONG_NOTIONAL_USDT = 20.0
private const val VOLUME_LONG_MAX_EXPOSURE_FRACTION = 0.20
private const val VOLUME_LONG_ENTRY_VOLUME_RATIO = 2.0
private const val VOLUME_LONG_PULLBACK_MIN_RETRACE = 0.15
private const val VOLUME_LONG_PULLBACK_MAX_RETRACE = 0.45
private const val VOLUME_LONG_PULLBACK_VOLUME_MAX_RATIO = 0.90
private const val VOLUME_LONG_LOW_VOLUME_RATIO = 1.0
private const val VOLUME_LONG_STOP_LOSS_USDT = 20.0
private const val VOLUME_LONG_FEE_RATE = 0.0006
private const val VOLUME_LONG_SLIPPAGE = 0.0005
private const val VOLUME_LONG_WORK_NAME = "crypto_hunter_volume_long_paper"
private data class VolumeLongCandidate(val symbol:String,val entry:Double,val volumeRatio:Double,val pullbackRatio:Double,val lastHourTime:Long)

private fun readVolumeLongTrades(context:Context):MutableList<JSONObject>{
    val raw=context.getSharedPreferences(VOLUME_LONG_PREFS,Context.MODE_PRIVATE).getString("trades","[]")?:"[]"
    val arr=try{JSONArray(raw)}catch(_:Exception){JSONArray()}
    val out=mutableListOf<JSONObject>()
    for(i in 0 until arr.length())arr.optJSONObject(i)?.let{out.add(JSONObject(it.toString()))}
    return out
}
private fun writeVolumeLongTrades(context:Context,trades:List<JSONObject>){
    val arr=JSONArray();trades.forEach{arr.put(it)}
    context.getSharedPreferences(VOLUME_LONG_PREFS,Context.MODE_PRIVATE).edit().putString("trades",arr.toString()).apply()
}
private fun findVolumeLongCandidates():List<VolumeLongCandidate>{
    val instruments=fetchMarketInstruments("linear")
    // Include both established altcoins and meme coins; only Bitcoin and non-crypto/tokenized markets are excluded.
    val nonCryptoAssets=setOf(
        "BTC","TSLA","AAPL","AMZN","META","MSFT","NVDA","GOOGL","GOOG","COIN","MSTR","HOOD",
        "NFLX","AMD","INTC","BABA","ORCL","PLTR","TSM","AVGO","CRM","DIS","NKE","BA","JPM","SOXL","SOXS","SNDK","SKHYNIX","SPCX","TSLL","TQQQ","SQQQ","NVDL","NVDX","MSTU","MSTX","CONL","CONY","MUSTOCK","MINIMAX","KORU","RBLX","FTNT","INTU","ADBE","CSCO","QCOM","MU","TXN","IBM","SAP","UBER","LYFT","PYPL","SQ","SHOP","SNOW","CRWD","PANW","NOW","ABNB","CVX","XOM","PFE","MRNA","WMT","COST","KO","PEP","MCD","SBUX","TGT","HD","LOW","GE","HON","LMT","RTX","F","GM","RIVN","LCID","FSLR","PLUG",
        "GOLD","SILVER","XAU","XAG","XAUT","PAXG","XBR","XTI","OIL","BRENT","WTI","USO",
        "SPX","NDX","US30","NAS100","DJI","QQQ","SPY","GLD","SLV","COPPER","HG"
    )
    fun excludedBase(raw:String):Boolean{
        val base=raw.uppercase(Locale.US).trim()
        return base in nonCryptoAssets ||
            base.startsWith("STOCK") || base.startsWith("XAU") || base.startsWith("XAG")
    }
    val rows=dataList(lbankPost("/api/v3/market/tickers-full",JSONObject().put("category","linear")))
    val ranked=(0 until rows.length()).mapNotNull{rows.optJSONObject(it)}.filter{row->
        val raw=row.optString("s").ifBlank{row.optString("symbol")}
        val instrument=instruments[compactSymbol(raw)]
        instrument!=null&&instrument.online&&instrument.quoteCoin=="USDT"&&
            instrument.baseCoin!="BTC"&&!excludedBase(instrument.baseCoin)&&
            number(row,"u","turnover24","turnover")>=MIN_TURNOVER_USDT
    }.sortedByDescending{number(it,"u","turnover24","turnover")}.take(35)
    val found=mutableListOf<VolumeLongCandidate>()
    for(ticker in ranked){
        val raw=ticker.optString("s").ifBlank{ticker.optString("symbol")}
        val symbol=instruments[compactSymbol(raw)]?.symbol?:lbankSymbol(raw,"linear")
        try{
            val m15=loadCandles(symbol,"15m","linear")
            val m5=loadCandles(symbol,"5m","linear")
            val h1=loadCandles(symbol,"1h","linear")
            // All candle lists contain fully closed candles only.
            if(m15.size<25||m5.size<25||h1.size<22)continue

            // Detect a multi-candle impulse (2-6 consecutive 15m candles), not just one green candle.
            // The final or penultimate candle must make the impulse high; the move must be >=0.6%.
            data class Impulse(val startIndex:Int,val endIndex:Int,val peakIndex:Int,val baseLow:Double,val peak:Double,val range:Double,val volumeRatio:Double)
            var best:Impulse?=null
            val earliest=(m15.lastIndex-12).coerceAtLeast(20)
            for(endIndex in m15.lastIndex downTo earliest){
                for(length in 2..6){
                    val startIndex=endIndex-length+1
                    if(startIndex<20)continue
                    val bars=m15.subList(startIndex,endIndex+1)
                    val peakIndex=startIndex+bars.indices.maxByOrNull{bars[it].high}!!
                    if(peakIndex<endIndex-1)continue
                    val baseLow=bars.take((peakIndex-startIndex).coerceAtLeast(1)).minOf{it.low}
                    val peak=m15[peakIndex].high
                    val range=peak-baseLow
                    if(baseLow<=0.0||range/baseLow<0.006)continue
                    val baseline=m15.subList(startIndex-20,startIndex).map{it.volume}.average()
                    val impulseVolume=bars.map{it.volume}.average()
                    val ratio=if(baseline>0.0)impulseVolume/baseline else 0.0
                    if(ratio<1.5)continue
                    val candidate=Impulse(startIndex,endIndex,peakIndex,baseLow,peak,range,ratio)
                    if(best==null||candidate.endIndex>best!!.endIndex||
                        (candidate.endIndex==best!!.endIndex&&candidate.range/candidate.baseLow>best!!.range/best!!.baseLow))best=candidate
                }
            }
            val impulse=best?:continue
            val peakTime=m15[impulse.peakIndex].time

            // Earlier entry: accept a shallower 15%-45% pullback, but only within 6 closed 5m bars.
            // This prevents waiting through a deep retracement or entering after a stale impulse.
            val afterPeak=m5.filter{it.time>peakTime}.take(7)
            if(afterPeak.size<2||afterPeak.size>6)continue

            // Use the first valid green reversal candle, not an arbitrary later candle.
            val baseline5=m5.filter{it.time<=peakTime}.takeLast(20).map{it.volume}.average()
            if(baseline5<=0.0)continue
            var candidate:VolumeLongCandidate?=null
            for(confirmIndex in 1 until afterPeak.size){
                val confirmation=afterPeak[confirmIndex]
                val pullbackBars=afterPeak.subList(0,confirmIndex)
                val pullbackLow=pullbackBars.minOf{it.low}
                if(pullbackLow<=impulse.baseLow)continue
                val retracement=(impulse.peak-pullbackLow)/impulse.range
                if(retracement !in VOLUME_LONG_PULLBACK_MIN_RETRACE..VOLUME_LONG_PULLBACK_MAX_RETRACE)continue
                val pullbackVolume=pullbackBars.map{it.volume}.average()
                if(pullbackVolume>=baseline5*VOLUME_LONG_PULLBACK_VOLUME_MAX_RATIO)continue
                val previous=afterPeak[confirmIndex-1]
                val confirmed=confirmation.close>confirmation.open&&confirmation.close>previous.high
                if(!confirmed||confirmation.close<=0.0)continue
                candidate=VolumeLongCandidate(symbol,confirmation.close,impulse.volumeRatio,retracement,h1.last().time)
                break
            }
            if(candidate!=null)found+=candidate
        }catch(_:Exception){/* unavailable data is not an entry signal */}
    }
    return found.sortedByDescending{it.volumeRatio}
}
private fun runVolumeLongCycle(context:Context,walletBalance:Double):List<String>{
    require(walletBalance.isFinite()&&walletBalance>0.0){"موجودی کیف پول باید عددی مثبت باشد."}
    val trades=readVolumeLongTrades(context);val events=mutableListOf<String>()
    for(trade in trades.filter{it.optBoolean("is_open",false)}){
        val symbol=trade.optString("symbol")
        try{
            val hourly=loadCandles(symbol,"1h","linear");if(hourly.size<22)continue
            val last=hourly.last();val avg=hourly.takeLast(21).dropLast(1).map{it.volume}.average()
            val ratio=if(avg>0.0)last.volume/avg else 0.0
            val entry=trade.optDouble("entry",0.0);val qty=trade.optDouble("quantity",0.0);val entryFees=trade.optDouble("entry_fees",0.0)
            var low=trade.optInt("low_volume_hour_count",0);var processed=trade.optLong("last_processed_hour",0L)
            if(last.time>processed){low=if(ratio<VOLUME_LONG_LOW_VOLUME_RATIO)low+1 else 0;processed=last.time}
            val exitFill=last.close*(1.0-VOLUME_LONG_SLIPPAGE)
            val gross=(exitFill-entry)*qty
            val net=gross-entryFees-exitFill*qty*VOLUME_LONG_FEE_RATE
            val stop=gross<=-VOLUME_LONG_STOP_LOSS_USDT;val exit=low>=2
            trade.put("last_price",last.close).put("last_volume_ratio",ratio).put("low_volume_hour_count",low).put("last_processed_hour",processed)
            if(stop||exit){
                val reason=if(stop)"سقف زیان ۲۰ دلار" else "افت حجم در دو کندل بسته‌شده یک‌ساعته"
                trade.put("is_open",false).put("exit_price",exitFill).put("exit_time",System.currentTimeMillis()).put("exit_reason",reason).put("net_pnl_usdt",net)
                events+="بسته شد: $symbol • $reason • نتیجه خالص تقریبی ${usd(net)}"
            }else events+="نگهداری: $symbol • حجم یک‌ساعته ${String.format(Locale.US,"%.2f",ratio)}x • شمارش کم‌حجمی $low/2"
        }catch(e:Exception){events+="داده $symbol در دسترس نبود؛ موقعیت باز باقی ماند: ${describeNetworkError(e)}"}
    }
    val maxPositions=((walletBalance*VOLUME_LONG_MAX_EXPOSURE_FRACTION)/VOLUME_LONG_NOTIONAL_USDT).toInt().coerceAtLeast(0)
    val slots=(maxPositions-trades.count{it.optBoolean("is_open",false)}).coerceAtLeast(0)
    if(slots>0){
        val candidates=findVolumeLongCandidates()
        val openSymbols=trades.filter{it.optBoolean("is_open",false)}.map{it.optString("symbol")}.toSet()
        candidates.filter{it.symbol !in openSymbols}.take(slots).forEach{c->
            val entry=c.entry*(1.0+VOLUME_LONG_SLIPPAGE);val qty=VOLUME_LONG_NOTIONAL_USDT/entry;val now=System.currentTimeMillis()
            trades+=JSONObject().put("id","volume_long_${c.symbol}_$now").put("symbol",c.symbol).put("side","LONG").put("category","linear")
                .put("entry",entry).put("quantity",qty).put("notional_usdt",VOLUME_LONG_NOTIONAL_USDT)
                .put("entry_fees",VOLUME_LONG_NOTIONAL_USDT*VOLUME_LONG_FEE_RATE).put("opened_at",now).put("last_price",c.entry)
                .put("last_volume_ratio",c.volumeRatio).put("pullback_ratio",c.pullbackRatio).put("low_volume_hour_count",0).put("last_processed_hour",c.lastHourTime).put("is_open",true)
            events+="لانگ آزمایشی باز شد: ${c.symbol} • ارزش ۲۰ دلار • حجم جهش ${String.format(Locale.US,"%.2f",c.volumeRatio)}x • پولبک ${String.format(Locale.US,"%.0f",c.pullbackRatio*100)}٪ • تأیید ۵دقیقه‌ای • بدون سفارش واقعی"
        }
    }else if(maxPositions==0)events+="موجودی کمتر از ۱۰۰ دلار است؛ ظرفیت موقعیت ۲۰دلاری وجود ندارد."
    writeVolumeLongTrades(context,trades)
    val opened=trades.filter{it.optBoolean("is_open",false)};val closed=trades.filter{!it.optBoolean("is_open",true)}
    val used=opened.sumOf{it.optDouble("notional_usdt",0.0)};val pnl=closed.sumOf{it.optDouble("net_pnl_usdt",0.0)}
    return listOf(
        "لانگ هوشمند حجم • اجرای آزمایشی",
        "موجودی مبنا: ${usd(walletBalance)} • سقف درگیری ۲۰٪: ${usd(walletBalance*0.20)}",
        "حداکثر موقعیت‌ها: $maxPositions × ۲۰ دلار • باز: ${opened.size} • ظرفیت باقی‌مانده: ${(maxPositions-opened.size).coerceAtLeast(0)}",
        "ارزش موقعیت‌های باز: ${usd(used)} • سود/زیان تحقق‌یافته: ${usd(pnl)}",
        "ورود: جهش پیوسته ۲ تا ۶ کندل بسته‌شده ۱۵دقیقه‌ای با رشد حداقل ۰٫۶٪ و میانگین حجم حداقل ۱٫۵ برابر ۲۰ کندل قبل؛ سپس اصلاح سریع ۱۵ تا ۴۵٪ کل حرکت با حجم ۵دقیقه‌ای کمتر از ۹۰٪ میانگین ۲۰ کندل قبل؛ ورود فقط پس از کندل سبز بسته‌شده ۵دقیقه‌ای که سقف کندل قبلی را بشکند.",
        "خروج: دو کندل کامل یک‌ساعته متوالی با حجم کمتر از میانگین ۲۰ کندل قبلی؛ با بازگشت حجم، شمارش صفر می‌شود. قراردادهای سهام، کالا و میم‌کوین حذف‌اند.",
        "حد زیان هر موقعیت ۲۰ دلار ناخالص (۱۰۰٪ ارزش موقعیت) • شبیه‌سازی بدون اهرم • کارمزد جداگانه.",
        "فقط حساب آزمایشی؛ هیچ سفارش واقعی به LBank ارسال نمی‌شود."
    )+events+opened.map{"${it.optString("symbol")} • ورود ${fmt(it.optDouble("entry",0.0))} • قیمت ${fmt(it.optDouble("last_price",0.0))} • حجم ${String.format(Locale.US,"%.2f",it.optDouble("last_volume_ratio",0.0))}x • افت حجم ${it.optInt("low_volume_hour_count")}/2"}
}
private fun scheduleVolumeLongMonitoring(context:Context,enabled:Boolean){
    val manager=WorkManager.getInstance(context.applicationContext)
    if(!enabled){manager.cancelUniqueWork(VOLUME_LONG_WORK_NAME);return}
    val constraints=Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()
    val request=PeriodicWorkRequestBuilder<VolumeLongWorker>(15,TimeUnit.MINUTES).setConstraints(constraints).build()
    manager.enqueueUniquePeriodicWork(VOLUME_LONG_WORK_NAME,ExistingPeriodicWorkPolicy.UPDATE,request)
}
class VolumeLongWorker(appContext:Context,params:WorkerParameters):CoroutineWorker(appContext,params){
    override suspend fun doWork():Result{
        val prefs=applicationContext.getSharedPreferences(VOLUME_LONG_PREFS,Context.MODE_PRIVATE)
        if(!prefs.getBoolean("enabled",false))return Result.success()
        val wallet=prefs.getString("wallet_balance","1000")?.toDoubleOrNull()?:1000.0
        return try{withContext(Dispatchers.IO){runVolumeLongCycle(applicationContext,wallet)};Result.success()}catch(_:Exception){Result.retry()}
    }
}

private const val SMART_ALERT_CHANNEL = "crypto_hunter_smart_alerts"
private fun ensureSmartAlertChannel(context: Context) {
    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        val channel = NotificationChannel(SMART_ALERT_CHANNEL, "هشدارهای هوشمند کریپتو هانتر", NotificationManager.IMPORTANCE_HIGH)
        channel.description = "سیگنال‌های معتبر، خبرهای فوری ترجمه‌شده و رویدادهای بزرگ بازار"
        manager.createNotificationChannel(channel)
    }
}
private fun postSmartAlert(context: Context, enabled: Boolean, title: String, body: String, eventKey: String) {
    if (!enabled) return
    if (Build.VERSION.SDK_INT >= 33 && context.checkSelfPermission("android.permission.POST_NOTIFICATIONS") != PackageManager.PERMISSION_GRANTED) return
    val prefs = context.getSharedPreferences("smart_alert_history", Context.MODE_PRIVATE)
    val key = "sent_v2_" + eventKey.hashCode().toString()
    val now = System.currentTimeMillis()
    val lastSentAt = prefs.getLong(key, 0L)
    if (lastSentAt > 0L && now - lastSentAt < 4 * 60 * 60 * 1000L) return
    val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
    val builder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) Notification.Builder(context, SMART_ALERT_CHANNEL) else Notification.Builder(context)
    val notification = builder.setSmallIcon(android.R.drawable.ic_dialog_info)
        .setContentTitle(title.take(90)).setContentText(body.take(180))
        .setStyle(Notification.BigTextStyle().bigText(body.take(900)))
        .setAutoCancel(true).setPriority(Notification.PRIORITY_HIGH).build()
    try {
        manager.notify(key.hashCode(), notification)
        prefs.edit().putLong(key, now).apply()
    } catch (_: SecurityException) { }
}

private const val SMART_ALERT_WORK_NAME = "crypto_hunter_smart_alert_monitor"

private fun scheduleSmartAlertMonitoring(context: Context, enabled: Boolean) {
    val workManager = WorkManager.getInstance(context.applicationContext)
    if (!enabled) {
        workManager.cancelUniqueWork(SMART_ALERT_WORK_NAME)
        return
    }
    val constraints = Constraints.Builder()
        .setRequiredNetworkType(NetworkType.CONNECTED)
        .build()
    val request = PeriodicWorkRequestBuilder<SmartAlertWorker>(15, TimeUnit.MINUTES)
        .setConstraints(constraints)
        .build()
    workManager.enqueueUniquePeriodicWork(
        SMART_ALERT_WORK_NAME,
        ExistingPeriodicWorkPolicy.UPDATE,
        request
    )
}

class SmartAlertWorker(appContext: Context, params: WorkerParameters) : CoroutineWorker(appContext, params) {
    override suspend fun doWork(): Result {
        val prefs = applicationContext.getSharedPreferences("smart_alert_settings", Context.MODE_PRIVATE)
        if (!prefs.getBoolean("enabled", false)) return Result.success()
        if (Build.VERSION.SDK_INT >= 33 &&
            applicationContext.checkSelfPermission("android.permission.POST_NOTIFICATIONS") != PackageManager.PERMISSION_GRANTED
        ) return Result.success()

        return try {
            ensureSmartAlertChannel(applicationContext)
            withContext(Dispatchers.IO) {
                listOf("linear", "spot").forEach { category ->
                    val report = scanAll(category, "15m")
                    report.signals.filter { it.qualified && it.score >= MIN_SIGNAL_SCORE }.forEach { signal ->
                        val sideFa = if (signal.side == "LONG") "لانگ" else "شورت"
                        postSmartAlert(
                            applicationContext, true,
                            "فرصت معتبر ${if (category == "linear") "فیوچرز" else "اسپات"} • ${signal.symbol}",
                            "$sideFa • امتیاز ${signal.score} از ۱۰۰ • ورود ${fmt(signal.entry)} • حدضرر ${fmt(signal.stop)} • هدف اول ${fmt(signal.target1)}",
                            "signal:$category:${signal.symbol}:${signal.side}"
                        )
                    }
                    report.articles.filter { articleMatches(it, breakingNewsTerms) }.forEach { article ->
                        postSmartAlert(
                            applicationContext, true,
                            "خبر فوری رمزارز • ترجمه فارسی",
                            "${article.title} • ${article.description.take(500)} • منبع: ${article.source}",
                            "breaking:${article.url.ifBlank { article.originalTitle }}"
                        )
                    }
                }
            }
            Result.success()
        } catch (_: Exception) {
            Result.retry()
        }
    }
}

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        ensureSmartAlertChannel(this)
        val enabled = getSharedPreferences("smart_alert_settings", Context.MODE_PRIVATE).getBoolean("enabled", false)
        scheduleSmartAlertMonitoring(this, enabled)
        val volumeEnabled = getSharedPreferences(VOLUME_LONG_PREFS, Context.MODE_PRIVATE).getBoolean("enabled", false)
        scheduleVolumeLongMonitoring(this, volumeEnabled)
        setContent { MaterialTheme(colorScheme = hunterColorScheme()) { HunterScreen() } }
    }
}

@Composable
private fun HunterScreen() {
    val tabs = listOf("فیوچرز","اسپات","اخبار افراد","اخبار بازار","اخبار پروژه‌ها","اخبار فوری","خریدهای بزرگ","LBank","DEX","تحلیل ارز","Paper Trading","بک‌تست","منابع داده","مشتقات و فاندینگ","نمودار حرفه‌ای","آزمایشگاه استراتژی","آزمایشگاه بک‌تست","لانگ هوشمند حجم","استراتژی‌ها","آزمایشگاه مقایسه","تحلیل میم‌کوین")
    val context = LocalContext.current
    var tab by remember { mutableIntStateOf(0) }
    var timeframe by remember { mutableStateOf("15m") }
    var lastAutoLoadKey by remember { mutableStateOf("") }
    var query by remember { mutableStateOf("") }
    var symbolInput by remember { mutableStateOf("BTC") }
    var manualCategory by remember { mutableStateOf("linear") }
    var backtestSymbol by remember { mutableStateOf("BTC") }
    var backtestCategory by remember { mutableStateOf("linear") }
    var backtestTimeframe by remember { mutableStateOf("4h") }
    var backtestLimit by remember { mutableIntStateOf(1000) }
    var marketModel by remember { mutableStateOf("futures") }
    var strategyModel by remember { mutableStateOf("all") }
    var autoRefresh by remember { mutableStateOf(context.getSharedPreferences("smart_alert_settings", Context.MODE_PRIVATE).getBoolean("enabled", false)) }
    var smartAlerts by remember { mutableStateOf(context.getSharedPreferences("smart_alert_settings", Context.MODE_PRIVATE).getBoolean("enabled", false)) }
    var volumeWalletInput by remember { mutableStateOf(context.getSharedPreferences(VOLUME_LONG_PREFS, Context.MODE_PRIVATE).getString("wallet_balance", "1000") ?: "1000") }
    var volumeLongEnabled by remember { mutableStateOf(context.getSharedPreferences(VOLUME_LONG_PREFS, Context.MODE_PRIVATE).getBoolean("enabled", false)) }
    var backendUrl by remember { mutableStateOf(context.getSharedPreferences("backend_settings", Context.MODE_PRIVATE).getString("base_url", "https://crypto-hunter-api-production.up.railway.app") ?: "https://crypto-hunter-api-production.up.railway.app") }
    var lastUpdated by remember { mutableStateOf("هنوز به‌روزرسانی نشده") }
    val cachedLines = remember { mutableStateMapOf<Int, List<String>>() }
    var busy by remember { mutableStateOf(false) }
    var status by remember { mutableStateOf("برای دریافت اطلاعات، تازه‌سازی را بزن.") }
    var lines by remember { mutableStateOf<List<String>>(emptyList()) }
    var chartCandles by remember { mutableStateOf<List<Candle>>(emptyList()) }
    var menuExpanded by remember { mutableStateOf(false) }
    var showEma20 by remember { mutableStateOf(true) }
    var showEma50 by remember { mutableStateOf(true) }
    var showBollinger by remember { mutableStateOf(false) }
    var expandedSummary by remember { mutableIntStateOf(-1) }
    val scope = rememberCoroutineScope()
    fun refresh() {
        if (busy) return
        scope.launch {
            var nextChart: List<Candle>? = null
            busy = true; status = "در حال دریافت داده از منابع عمومی..."
            try {
                lines = withContext(Dispatchers.IO) {
                    when(tab) {
                        0,1 -> {
                            val r = scanAll(if(tab==0) "linear" else "spot", timeframe)
                            r.signals.filter { it.qualified && it.score >= MIN_SIGNAL_SCORE }.forEach { signal ->
                                capturePaperSignal(context, signal, if (tab == 0) "linear" else "spot", timeframe)
                                val sideFa = if (signal.side == "LONG") "لانگ" else "شورت"
                                postSmartAlert(context, smartAlerts, "سیگنال معتبر • ${signal.symbol}",
                                    "$sideFa • امتیاز ${signal.score} از ۱۰۰ • ورود ${fmt(signal.entry)} • حدضرر ${fmt(signal.stop)} • هدف اول ${fmt(signal.target1)}",
                                    "signal:${signal.symbol}:${signal.side}:${signal.score}:${signal.entry}:${signal.stop}")
                            }
                            r.articles.filter { articleMatches(it, breakingNewsTerms) }.forEach { article ->
                                postSmartAlert(context, smartAlerts, "خبر فوری رمزارز • ترجمه فارسی",
                                    "${article.title} • ${article.description.take(500)} • منبع: ${article.source}",
                                    "breaking:${article.url.ifBlank { article.originalTitle }}")
                            }
                            listOf(r.status,r.technicalStatus,r.newsStatus,r.whaleStatus) + r.errors.take(4) +
                                (if (r.articles.isNotEmpty()) listOf("📰 خبرهای دریافت‌شده (برای دیدن جزئیات، کارت «خبر دریافت شد» را لمس کن)") +
                                    r.articles.map { a -> "📰 "+a.title+"\nخلاصه فارسی: "+a.description+"\n"+
                                    (if(a.articleText.isNotBlank()) "متن کامل فارسی:\n"+a.articleText+"\n" else "متن کامل ناشر دریافت نشد؛ فقط خلاصه ترجمه شده است.\n")+
                                    "وضعیت ترجمه: "+a.translationStatus+"\nمنبع: "+a.source+" • "+a.published+"\n"+a.url }
                                 else listOf("برای این اسکن خبر قابل‌نمایشی دریافت نشد.")) +
                                r.signals.map { s -> s.symbol+" • "+(if(s.side=="LONG") "لانگ" else "شورت")+" • امتیاز "+s.score+"/100\nورود "+fmt(s.entry)+" | حدضرر "+fmt(s.stop)+"\nهدف‌ها "+fmt(s.target1)+" / "+fmt(s.target2)+"\nنسبت سود به زیان "+String.format(Locale.US,"%.2fR",abs(s.target1-s.entry)/abs(s.entry-s.stop))+"\nRSI "+s.rsi+" | حجم "+s.volumeRatio+"x\n"+s.decisionReason+"\n"+s.reasons.joinToString("؛ ") }
                        }
                        2 -> {
                            val n=fetchNews()
                            categorizedNewsLines("افراد اثرگذار", n.filter { a -> trackedPeople.any { a.text.contains(it, ignoreCase=true) } })
                        }
                        3 -> {
                            val n=fetchNews()
                            categorizedNewsLines("اقتصاد و بازار کلان", n.filter { articleMatches(it, marketNewsTerms) })
                        }
                        4 -> {
                            val n=fetchNews()
                            categorizedNewsLines("پروژه‌ها و صرافی‌ها", n.filter { articleMatches(it, projectNewsTerms) })
                        }
                        5 -> {
                            val n=fetchNews()
                            categorizedNewsLines("فوری و هشدارهای مهم", n.filter { articleMatches(it, breakingNewsTerms) })
                        }
                        6 -> fetchBackendWhaleLines(backendUrl) + fetchBackendOnchainLines(backendUrl, symbolInput)
                        7 -> marketLines("spot").map { "اسپات • "+it } + marketLines("linear").map { "فیوچرز • "+it }
                        8 -> dexLines()
                        10 -> paperPortfolioLines(context)
                        11 -> runStrategyBacktest(backtestSymbol, backtestCategory, backtestTimeframe, backtestLimit)
                        15 -> runMultiTimeframeScalpBacktest(backendUrl, backtestSymbol)
                        16 -> runMarketModelBacktestLines(backendUrl, backtestSymbol, marketModel)
                        17 -> runVolumeLongCycle(context, volumeWalletInput.toDoubleOrNull() ?: 1000.0)
                        18 -> strategyLibraryLines()
                        19 -> runMultiTimeframeScalpBacktest(backendUrl, backtestSymbol, strategyModel)
                        20 -> memeCoinRadarLines()
                        12 -> fetchBackendSourceLines(backendUrl)
                        13 -> fetchBackendDerivativesLines(backendUrl, symbolInput)
                        14 -> {
                            val raw = symbolInput.trim().uppercase(Locale.US)
                            val normalized = if (quoteCoinFromSymbol(raw) != null) raw else raw + "USDT"
                            nextChart = loadCandles(lbankSymbol(normalized, manualCategory), timeframe, manualCategory)
                            listOf("نمودار زنده LBank • " + normalized + " • " + timeframe + " • " + (nextChart?.size ?: 0) + " کندل")
                        }
                        else -> analyzeOneAsset(symbolInput, manualCategory, timeframe)
                    }
                }
                if (tab == 14) chartCandles = nextChart ?: emptyList()
                cachedLines[tab] = lines
                lastUpdated = java.text.SimpleDateFormat("HH:mm:ss", Locale.getDefault()).format(java.util.Date())
                status = "به‌روزرسانی شد • "+lines.size+" مورد"
            } catch(e:Exception) {
                val chain = generateSequence<Throwable>(e) { it.cause }.take(5).toList()
                val root = chain.last()
                val detail = when {
                    chain.any { it is java.net.UnknownHostException } ->
                        "نام دامنه سرور در DNS گوشی پیدا نشد؛ اینترنت/DNS یا فیلترشکن را بررسی کن."
                    chain.any { it is java.net.SocketTimeoutException } ->
                        "اتصال برقرار شد اما سرور در زمان مجاز پاسخ نداد؛ دوباره تلاش کن."
                    chain.any { it is javax.net.ssl.SSLException } ->
                        "خطای ارتباط امن SSL رخ داد؛ تاریخ و ساعت گوشی و شبکه را بررسی کن."
                    chain.any { it is java.net.ConnectException } ->
                        "ارتباط با سرور برقرار نشد؛ شبکه یا دسترسی به Railway را بررسی کن."
                    else -> (e.localizedMessage ?: root.localizedMessage ?: root.javaClass.simpleName)
                        .takeIf { it.isNotBlank() } ?: e.javaClass.simpleName
                }
                status = "خطا: $detail"
                lines = listOf(status, "جزئیات فنی: ${e.javaClass.simpleName} • علت ریشه‌ای: ${root.javaClass.simpleName}")
            }
            busy=false
        }
    }
    LaunchedEffect(tab, timeframe, busy) {
        val key = "$tab:$timeframe"
        if (!busy && lastAutoLoadKey != key) {
            delay(250)
            lastAutoLoadKey = key
            refresh()
        }
    }
    LaunchedEffect(autoRefresh, tab, timeframe) {
        if (autoRefresh) {
            while (true) {
                delay(300_000L)
                if (!busy) refresh()
            }
        }
    }
    val sectionColors = listOf(Color(0xFF2DD4BF),Color(0xFF60A5FA),Color(0xFFA78BFA),Color(0xFFFBBF24),Color(0xFFF472B6),Color(0xFFFB7185),Color(0xFF4ADE80),Color(0xFF22D3EE),Color(0xFFA78BFA),Color(0xFF38BDF8),Color(0xFF14B8A6),Color(0xFFFB923C),Color(0xFF94A3B8),Color(0xFFEAB308),Color(0xFF2DD4BF),Color(0xFFFB7185),Color(0xFF38BDF8),Color(0xFF4ADE80),Color(0xFFA78BFA),Color(0xFF2DD4BF),Color(0xFFF472B6))
    val sectionIcons = listOf("↗","◈","♟","◉","◇","⚡","🐋","▦","◎","⌕","▤","▥","⚙","⇄","▥","◷","📈","🚀","🧭","⚖️","🐸")
    Column(Modifier.fillMaxSize().background(Color(0xFF080F1D))) {
        Column(Modifier.fillMaxWidth().background(Color(0xFF101A2B)).padding(16.dp)) {
            Text("AI CRYPTO HUNTER",style=MaterialTheme.typography.headlineSmall,color=MaterialTheme.colorScheme.primary)
            Text("رادار چندبازاره • تحلیل و پایش، بدون سفارش خودکار",style=MaterialTheme.typography.bodySmall)
        }
        Row(Modifier.fillMaxWidth().padding(horizontal=12.dp, vertical=8.dp), verticalAlignment=androidx.compose.ui.Alignment.CenterVertically, horizontalArrangement=Arrangement.spacedBy(10.dp)) {
            Box {
                Button(onClick={menuExpanded=true},colors=ButtonDefaults.buttonColors(containerColor=Color(0xFF153B4A)),shape=RoundedCornerShape(14.dp)) {
                    Text("☰  منوی اصلی  ▾",color=Color(0xFF99F6E4),fontWeight=FontWeight.Bold)
                }
                DropdownMenu(
                    expanded=menuExpanded,
                    onDismissRequest={menuExpanded=false},
                    modifier=Modifier.background(Color(0xFF0B1424)).width(292.dp)
                ) {
                    Column(Modifier.fillMaxWidth().padding(horizontal=12.dp, vertical=10.dp)) {
                        Text("AI CRYPTO HUNTER", color=Color(0xFF2DD4BF), fontWeight=FontWeight.ExtraBold, fontSize=14.sp)
                        Text("مرکز هوشمند بازار رمزارز", color=Color(0xFF94A3B8), fontSize=10.sp)
                    }
                    Divider(color=Color(0xFF263449))
                    val menuGroups = listOf(
                        "بازار و تحلیل" to listOf(0,1,9,14,13),
                        "میم‌کوین و توکن‌های نوظهور" to listOf(20,8),
                        "اخبار و جریان سرمایه" to listOf(2,3,4,5,6),
                        "صرافی و منابع داده" to listOf(7,12),
                        "مدیریت سرمایه و معاملات آزمایشی" to listOf(10,17),
                        "بک‌تست و ارزیابی مدل‌ها" to listOf(11,15,16,19),
                        "استراتژی‌ها" to listOf(18)
                    )
                    menuGroups.forEach { group ->
                        Text(group.first, Modifier.padding(start=16.dp, top=10.dp, bottom=4.dp), color=Color(0xFF94A3B8), fontSize=11.sp, fontWeight=FontWeight.Bold)
                        group.second.forEach { i ->
                            DropdownMenuItem(
                                modifier=Modifier.padding(horizontal=7.dp, vertical=2.dp),
                                text={
                                    Row(
                                        Modifier.fillMaxWidth()
                                            .background(if(tab==i) sectionColors[i].copy(alpha=0.16f) else Color(0xFF111C2E), RoundedCornerShape(12.dp))
                                            .padding(horizontal=10.dp, vertical=7.dp),
                                        verticalAlignment=androidx.compose.ui.Alignment.CenterVertically,
                                        horizontalArrangement=Arrangement.spacedBy(12.dp)
                                    ) {
                                        Box(Modifier.background(sectionColors[i].copy(alpha=0.20f), RoundedCornerShape(10.dp)).padding(9.dp)) {
                                            Text(sectionIcons[i], color=sectionColors[i], fontSize=17.sp, fontWeight=FontWeight.Bold)
                                        }
                                        Column(Modifier.weight(1f)) {
                                            Text(tabs[i], color=if(tab==i) sectionColors[i] else Color(0xFFE2E8F0), fontWeight=if(tab==i) FontWeight.Bold else FontWeight.Medium, fontSize=13.sp)
                                            Text(when(i) {
                                                0 -> "سیگنال و قراردادهای دائمی"
                                                16 -> "آزمون سه موتور فیوچرز، اسپات و میم‌کوین"
                                                18 -> "کتابخانه روش‌های تحلیل و معامله"
                                                19 -> "مقایسه نتایج پنج مدل بک‌تست"
                                                1 -> "بازار نقدی و فرصت‌ها"
                                                2,3,4,5 -> "رصد خبر و رویدادهای اثرگذار"
                                                6 -> "جریان معاملات بزرگ"
                                                9 -> "تحلیل تکنیکال، خبر و جریان سرمایه برای نماد انتخابی"
                                                20 -> "رادار میم‌کوین: حجم، نقدشوندگی، معاملات و ریسک پامپ‌ودامپ"
                                                8 -> "پروفایل توکن‌های تازه و Boostهای DexScreener"
                                                10 -> "سبد آزمایشی و مدیریت ریسک"
                                                11 -> "آزمون راهبرد روی داده تاریخی"
                                                13 -> "فاندینگ و موقعیت‌های باز"
                                                14 -> "نمودار و اندیکاتورها"
                                                else -> "داده‌ها و ابزارهای بازار"
                                            }, color=Color(0xFF94A3B8), fontSize=9.sp)
                                        }
                                        if(tab==i) Text("●", color=sectionColors[i], fontSize=12.sp)
                                    }
                                },
                                onClick={
                                    tab=i; lines=cachedLines[i] ?: emptyList(); query=""; menuExpanded=false
                                    status=if(cachedLines.containsKey(i)) "نمایش آخرین داده ذخیره‌شده" else "در حال دریافت اطلاعات..."
                                },
                                colors=MenuDefaults.itemColors(textColor=Color.White)
                            )
                        }
                    }
                }
            }
            Column(Modifier.weight(1f)) {
                Text(tabs[tab],color=sectionColors[tab.coerceIn(sectionColors.indices)],fontWeight=FontWeight.Bold)
                Text("بخش انتخاب‌شده",color=Color(0xFF94A3B8),fontSize=10.sp)
            }
            Text(if(busy) "SYNC" else "LIVE",color=if(busy) Color(0xFFFBBF24) else Color(0xFF34D399),fontWeight=FontWeight.Bold,fontSize=10.sp)
        }
        if (tab == 12) {
            OutlinedTextField(value=backendUrl,onValueChange={backendUrl=it},
                modifier=Modifier.fillMaxWidth().padding(horizontal=12.dp),singleLine=true,
                label={Text("آدرس سرور بک‌اند (HTTPS)")},
                placeholder={Text("https://your-api-domain.example")})
            Row(Modifier.fillMaxWidth().padding(horizontal=12.dp),horizontalArrangement=Arrangement.spacedBy(8.dp)) {
                Button(onClick={
                    context.getSharedPreferences("backend_settings",Context.MODE_PRIVATE).edit().putString("base_url",backendUrl.trim().trimEnd('/')).apply()
                    lines=emptyList(); refresh()
                },enabled=!busy && backendUrl.startsWith("https://")) { Text("ذخیره و بررسی منابع") }
                OutlinedButton(onClick={
                    backendUrl=""
                    context.getSharedPreferences("backend_settings",Context.MODE_PRIVATE).edit().remove("base_url").apply()
                    lines=emptyList();status="آدرس سرور پاک شد."
                }) { Text("پاک‌کردن") }
            }
            Text("آدرس سرور را فقط پس از استقرار بک‌اند وارد کن. کلیدهای API نباید در اپ یا GitHub قرار بگیرند.",
                Modifier.padding(horizontal=14.dp),style=MaterialTheme.typography.labelSmall,color=MaterialTheme.colorScheme.secondary)
        }
        if (tab == 0 || tab == 1 || tab == 9 || tab == 14) {
            Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(horizontal=12.dp, vertical=4.dp), horizontalArrangement=Arrangement.spacedBy(8.dp)) {
                listOf("15m" to "۱۵ دقیقه", "1h" to "۱ ساعت", "4h" to "۴ ساعت").forEach { (value, label) ->
                    FilterChip(selected=timeframe==value,onClick={if(timeframe!=value){timeframe=value;lines=emptyList();status="تایم‌فریم تغییر کرد؛ اسکن تازه آغاز می‌شود."}},label={Text(label)})
                }
            }
        }
        if (tab == 9 || tab == 14) {
            OutlinedTextField(value = symbolInput, onValueChange = { symbolInput = it.uppercase(Locale.US) },
                modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp), singleLine = true,
                label = { Text("نماد ارز؛ مثل BTC، ETH یا SOLUSDT") })
            Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(horizontal = 12.dp, vertical = 4.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                FilterChip(selected = manualCategory == "linear", onClick = { manualCategory = "linear" }, label = { Text("فیوچرز") })
                FilterChip(selected = manualCategory == "spot", onClick = { manualCategory = "spot" }, label = { Text("اسپات") })
                Button(onClick = { lines = emptyList(); refresh() }, enabled = !busy) { Text("تحلیل همین ارز") }
            }
        }
        if (tab == 14) {
            Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(horizontal=12.dp, vertical=5.dp),horizontalArrangement=Arrangement.spacedBy(7.dp)) {
                FilterChip(selected=showEma20,onClick={showEma20=!showEma20},label={Text("EMA 20")})
                FilterChip(selected=showEma50,onClick={showEma50=!showEma50},label={Text("EMA 50")})
                FilterChip(selected=showBollinger,onClick={showBollinger=!showBollinger},label={Text("Bollinger")})
            }
            if(chartCandles.isNotEmpty()) {
                CandleChartCard(chartCandles,showEma20,showEma50,showBollinger)
                val closes=chartCandles.map{it.close}
                val macd=ema(closes.takeLast(60),12)-ema(closes.takeLast(60),26)
                val avgVol=chartCandles.takeLast(21).dropLast(1).map{it.volume}.average()
                val volRatio=if(avgVol>0) chartCandles.last().volume/avgVol else 0.0
                Row(Modifier.fillMaxWidth().padding(horizontal=12.dp),horizontalArrangement=Arrangement.spacedBy(7.dp)) {
                    MetricTile("RSI 14",String.format(Locale.US,"%.1f",rsi(closes)),Color(0xFF22D3EE),Modifier.weight(1f))
                    MetricTile("MACD",fmt(macd),Color(0xFFA78BFA),Modifier.weight(1f))
                    MetricTile("VOL / AVG",String.format(Locale.US,"%.2fx",volRatio),Color(0xFFFBBF24),Modifier.weight(1f))
                }
            } else {
                Card(Modifier.fillMaxWidth().padding(12.dp),colors=CardDefaults.cardColors(containerColor=Color(0xFF111C2E))) {
                    Column(Modifier.padding(16.dp)) { Text("نمودار هنوز بارگذاری نشده",color=Color.White); Text("نماد را وارد کن و تحلیل را بزن.",color=Color(0xFF94A3B8)) }
                }
            }
        }
        if (tab == 11) {
            OutlinedTextField(value = backtestSymbol, onValueChange = { backtestSymbol = it.uppercase(Locale.US) },
                modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp), singleLine = true,
                label = { Text("نماد ارز؛ مثل BTC یا ETHUSDT") })
            Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(horizontal = 12.dp, vertical = 4.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                FilterChip(selected = backtestCategory == "linear", onClick = { backtestCategory = "linear" }, label = { Text("فیوچرز") })
                FilterChip(selected = backtestCategory == "spot", onClick = { backtestCategory = "spot" }, label = { Text("اسپات") })
            }
            Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(horizontal = 12.dp, vertical = 4.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                FilterChip(selected = backtestTimeframe == "1h", onClick = { backtestTimeframe = "1h" }, label = { Text("۱ ساعت") })
                FilterChip(selected = backtestTimeframe == "4h", onClick = { backtestTimeframe = "4h" }, label = { Text("۴ ساعت") })
                listOf(250, 500, 1000).forEach { count ->
                    FilterChip(selected = backtestLimit == count, onClick = { backtestLimit = count }, label = { Text("$count کندل") })
                }
            }
            Button(onClick = { lines = emptyList(); refresh() }, enabled = !busy, modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp)) {
                Text(if (busy) "در حال اجرای بک‌تست..." else "اجرای بک‌تست تاریخی")
            }
            Text("دریافت مستقیم کندل‌های تاریخی از LBank • محاسبات روی گوشی • ریسک فرضی هر معامله ۱۵ دلار • بدون سفارش واقعی",
                Modifier.padding(horizontal = 14.dp), style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.secondary)
        }

        if (tab == 16) {
            OutlinedTextField(value = backtestSymbol, onValueChange = { backtestSymbol = it.uppercase(Locale.US) },
                modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp), singleLine = true,
                label = { Text("نماد ارز؛ BTC، ETH، SOL یا DOGE") })
            Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(horizontal = 12.dp, vertical = 6.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                FilterChip(selected = marketModel == "futures", onClick = { marketModel = "futures"; lines = emptyList() }, label = { Text("فیوچرز") })
                FilterChip(selected = marketModel == "spot", onClick = { marketModel = "spot"; lines = emptyList() }, label = { Text("اسپات") })
                FilterChip(selected = marketModel == "meme", onClick = { marketModel = "meme"; lines = emptyList() }, label = { Text("شکار میم‌کوین") })
            }
            Card(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp),
                colors = CardDefaults.cardColors(containerColor = Color(0xFF142238)), shape = RoundedCornerShape(15.dp)) {
                Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                    Text("آزمایشگاه سه موتور هوشمند", color = Color(0xFF2DD4BF), fontWeight = FontWeight.Bold)
                    Text(when(marketModel) {
                        "futures" -> "BTCUSDT • تایم‌فریم‌های ۱، ۵ و ۱۵ دقیقه • لانگ و شورت"
                        "spot" -> "BTC_USDT • روند ۴ ساعته و شکست ۱ ساعته • فقط خرید"
                        else -> "DOGE_USDT • جهش حجم و قیمت در ۵ و ۱۵ دقیقه • فقط خرید"
                    }, color = Color.White, style = MaterialTheme.typography.bodySmall)
                    Text("ریسک فرضی ۱۵ دلار در هر معامله • کارمزد و لغزش قیمت لحاظ می‌شود • ۳۰٪ پایانی خارج از نمونه",
                        color = Color(0xFFFBBF24), style = MaterialTheme.typography.labelSmall)
                }
            }
            Button(onClick = {
                if (!busy) scope.launch {
                    busy = true
                    lines = emptyList()
                    status = "در حال اجرای تحلیل زنده با موتور انتخاب‌شده..."
                    try {
                        lines = withContext(Dispatchers.IO) {
                            runMarketModelAnalysisLines(backendUrl, backtestSymbol, marketModel)
                        }
                        cachedLines[tab] = lines
                        lastUpdated = java.text.SimpleDateFormat("HH:mm:ss", Locale.getDefault()).format(java.util.Date())
                        status = "تحلیل زنده تکمیل شد • ${lines.size} مورد"
                    } catch (e: Exception) {
                        status = "تحلیل زنده ناموفق بود: ${describeNetworkError(e)}"
                        lines = listOf(status)
                    } finally {
                        busy = false
                    }
                }
            }, enabled = !busy, modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp)) {
                Text(if (busy) "در حال تحلیل..." else "تحلیل زنده با موتور انتخاب‌شده")
            }
            Button(onClick = { lines = emptyList(); refresh() }, enabled = !busy,
                modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp)) {
                Text(if (busy) "در حال دریافت داده و اجرای بک‌تست..." else "اجرای بک‌تست تاریخی")
            }
            Text("نتیجه از سرور Railway و داده تاریخی LBank دریافت می‌شود. هیچ سفارش واقعی ارسال نمی‌شود.",
                Modifier.padding(horizontal = 14.dp), style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.secondary)
        }
        if (tab == 19) {
            OutlinedTextField(value=backtestSymbol,onValueChange={backtestSymbol=it.uppercase(Locale.US)},
                modifier=Modifier.fillMaxWidth().padding(horizontal=12.dp),singleLine=true,
                label={Text("نماد فیوچرز؛ مثل BTC، ETH یا SOLUSDT")})
            Text("مدل مورد آزمایش",Modifier.padding(start=14.dp,top=8.dp),color=Color(0xFF2DD4BF),fontWeight=FontWeight.Bold)
            Column(Modifier.fillMaxWidth().padding(horizontal=12.dp),verticalArrangement=Arrangement.spacedBy(6.dp)) {
                listOf(
                    "all" to "مقایسه هر ۹ مدل",
                    "adaptive_hybrid" to "ترکیبی تطبیقی روند/شکست",
                    "raschke_pullback" to "پولبک EMA20 رشکه",
                    "donchian_breakout" to "شکست کانال دانچیان",
                    "elder_impulse" to "ایمپالس الدر",
                    "reverse_adaptive_hybrid" to "معکوس ترکیبی تطبیقی",
                    "reverse_raschke_pullback" to "معکوس پولبک رشکه",
                    "reverse_donchian_breakout" to "معکوس شکست دانچیان",
                    "reverse_elder_impulse" to "معکوس ایمپالس الدر",
                    "ai_hunter_x9" to "AI Hunter X9 • شکار نقدینگی"
                ).forEach { (key,label) ->
                    FilterChip(selected=strategyModel==key,onClick={strategyModel=key;lines=emptyList()},label={Text(label)})
                }
            }
            Card(Modifier.fillMaxWidth().padding(12.dp),colors=CardDefaults.cardColors(containerColor=Color(0xFF142238)),shape=RoundedCornerShape(15.dp)) {
                Column(Modifier.padding(12.dp),verticalArrangement=Arrangement.spacedBy(5.dp)) {
                    Text("معیارهای ارزیابی",color=Color(0xFF2DD4BF),fontWeight=FontWeight.Bold)
                    Text("نرخ برد • سود خالص پس از کارمزد و لغزش • Profit Factor • افت سرمایه • امید ریاضی • آزمون خارج از نمونه و پایداری در چند بخش زمانی",color=Color.White,style=MaterialTheme.typography.bodySmall)
                    Text("داده ۱، ۵ و ۱۵ دقیقه LBank • ریسک فرضی ۱۵ USDT • فقط بک‌تست، بدون سفارش واقعی",color=Color(0xFFFBBF24),style=MaterialTheme.typography.labelSmall)
                }
            }
            Button(onClick={lines=emptyList();refresh()},enabled=!busy,modifier=Modifier.fillMaxWidth().padding(horizontal=12.dp)) {
                Text(if(busy) "در حال آزمایش..." else if(strategyModel=="all") "مقایسه همه استراتژی‌ها" else "آزمایش استراتژی انتخاب‌شده")
            }
            Text("در حالت انتخاب یک مدل، سرور همان مجموعه آزمون مشترک را اجرا می‌کند و فقط نتیجه مدل انتخاب‌شده نمایش داده می‌شود. برای رتبه‌بندی همه مدل‌ها «مقایسه همه مدل‌ها» را انتخاب کن.",Modifier.padding(horizontal=14.dp),style=MaterialTheme.typography.labelSmall,color=MaterialTheme.colorScheme.secondary)
        }
        if (tab == 17) {
            val wallet=volumeWalletInput.toDoubleOrNull()?:0.0
            val maxPositions=if(wallet>0.0)(wallet*0.20/20.0).toInt() else 0
            Card(Modifier.fillMaxWidth().padding(horizontal=12.dp,vertical=6.dp),colors=CardDefaults.cardColors(containerColor=Color(0xFF142238)),shape=RoundedCornerShape(16.dp)){
                Column(Modifier.padding(14.dp),verticalArrangement=Arrangement.spacedBy(7.dp)){
                    Text("لانگ هوشمند حجم • فقط آزمایشی",color=Color(0xFF4ADE80),fontWeight=FontWeight.Bold)
                    Text("ورود: جهش ۱۵دقیقه‌ای با حجم ≥۲ برابر؛ انتظار پولبک سریع ۱۵ تا ۴۵٪ حداکثر در ۶ کندل ۵دقیقه‌ای با افت حجم؛ سپس تأیید کندل سبز ۵دقیقه‌ای.",color=Color.White)
                    Text("خروج پس از دو کندل کامل یک‌ساعته کم‌حجم؛ اگر حجم برگردد شمارش صفر می‌شود.",color=Color.White)
                    Text("هر موقعیت ۲۰ دلار • حداکثر درگیری ۲۰٪ موجودی • حد زیان هر موقعیت ۲۰ دلار ناخالص.",color=Color(0xFFFBBF24))
                }
            }
            OutlinedTextField(value=volumeWalletInput,onValueChange={volumeWalletInput=it.filter{c->c.isDigit()||c=='.'}},
                modifier=Modifier.fillMaxWidth().padding(horizontal=12.dp),singleLine=true,label={Text("موجودی مبنا به USDT")})
            Row(Modifier.fillMaxWidth().padding(horizontal=14.dp),horizontalArrangement=Arrangement.SpaceBetween){
                Text("سقف تعداد موقعیت: $maxPositions × ۲۰ دلار",color=Color(0xFF4ADE80),fontWeight=FontWeight.Bold)
                Text("سقف سرمایه: ${usd(wallet*0.20)}",color=Color.White)
            }
            Row(Modifier.fillMaxWidth().padding(horizontal=14.dp),verticalAlignment=androidx.compose.ui.Alignment.CenterVertically){
                Column(Modifier.weight(1f)){
                    Text("پایش خودکار آزمایشی",color=Color.White,fontWeight=FontWeight.Bold)
                    Text("بررسی دوره‌ای ۱۵دقیقه‌ای؛ خروج بر پایه کندل بسته‌شده ۱ساعته",color=Color(0xFF94A3B8),fontSize=10.sp)
                }
                Switch(checked=volumeLongEnabled,onCheckedChange={enabled->
                    val valid=volumeWalletInput.toDoubleOrNull()?.let{it>0.0}?:false
                    if(enabled&&!valid)status="موجودی معتبر وارد کن." else {
                        volumeLongEnabled=enabled
                        context.getSharedPreferences(VOLUME_LONG_PREFS,Context.MODE_PRIVATE).edit().putBoolean("enabled",enabled).putString("wallet_balance",volumeWalletInput).apply()
                        scheduleVolumeLongMonitoring(context,enabled)
                        status=if(enabled)"پایش آزمایشی لانگ حجم فعال شد." else "پایش آزمایشی متوقف شد."
                    }
                })
            }
            Button(onClick={
                context.getSharedPreferences(VOLUME_LONG_PREFS,Context.MODE_PRIVATE).edit().putString("wallet_balance",volumeWalletInput).apply()
                lines=emptyList();refresh()
            },enabled=!busy&&maxPositions>0,modifier=Modifier.fillMaxWidth().padding(horizontal=12.dp)){
                Text(if(busy)"در حال اسکن..." else "اجرای چرخه و بررسی موقعیت‌ها")
            }
            Text("۱۰۰۰ دلار = حداکثر ۱۰ موقعیت؛ ۲۰۰۰ دلار = حداکثر ۲۰ موقعیت. هر موقعیت ۲۰ دلار. سفارش واقعی ارسال نمی‌شود.",
                Modifier.padding(horizontal=14.dp),style=MaterialTheme.typography.labelSmall,color=MaterialTheme.colorScheme.secondary)
        }
        if (tab == 15) {
            OutlinedTextField(value = backtestSymbol, onValueChange = { backtestSymbol = it.uppercase(Locale.US) },
                modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp), singleLine = true,
                label = { Text("نماد فیوچرز؛ مثل BTC، ETH یا SOLUSDT") })
            Card(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 6.dp),
                colors = CardDefaults.cardColors(containerColor = Color(0xFF142238))) {
                Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                    Text("AI Hunter X9 • موتور چندعاملی فیوچرز", color = Color(0xFF2DD4BF), fontWeight = FontWeight.Bold)
                    Text("۱۵ دقیقه: تشخیص روند و قدرت ADX", color = Color.White)
                    Text("۵ دقیقه: RSI، MACD، حجم نسبی و VWAP", color = Color.White)
                    Text("۱ دقیقه: شکار نقدینگی، شکست جعلی و تأیید قیمت", color = Color.White)
                    Text("حداقل امتیاز ورود ۸ از ۱۰ • ریسک اسمی: ۱۵ USDT • سه مرحله خارج از نمونه",
                        color = Color(0xFFFBBF24), style = MaterialTheme.typography.labelSmall)
                }
            }
            Button(onClick = { lines = emptyList(); refresh() }, enabled = !busy,
                modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp)) {
                Text(if (busy) "در حال دریافت داده و بک‌تست..." else "اجرای بک‌تست چندتایم‌فریمی")
            }
            Text("این بخش فقط تست تاریخی است؛ سفارش واقعی ارسال نمی‌کند. نتیجه منفی به معنی توقف استراتژی است.",
                Modifier.padding(horizontal = 14.dp), style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.secondary)
        }
        Row(Modifier.fillMaxWidth().padding(10.dp),horizontalArrangement=Arrangement.SpaceBetween) {
            Column(Modifier.weight(1f)) { Text(status,style=MaterialTheme.typography.bodySmall); Text("آخرین دریافت: $lastUpdated",style=MaterialTheme.typography.labelSmall,color=MaterialTheme.colorScheme.secondary) }
            OutlinedButton(onClick={refresh()},enabled=!busy){Text(if(busy) "دریافت..." else "تازه‌سازی")}
        }
        Row(Modifier.fillMaxWidth().padding(horizontal=14.dp), horizontalArrangement=Arrangement.SpaceBetween, verticalAlignment=androidx.compose.ui.Alignment.CenterVertically) {
            Row(verticalAlignment=androidx.compose.ui.Alignment.CenterVertically) {
                Switch(checked=autoRefresh,onCheckedChange={autoRefresh=it})
                Spacer(Modifier.width(6.dp))
                Text("پایش خودکار",style=MaterialTheme.typography.bodySmall)
            }
            Text(if(autoRefresh) "فعال • هر ۵ دقیقه هنگام بازبودن برنامه" else "دریافت دستی",style=MaterialTheme.typography.labelSmall,color=MaterialTheme.colorScheme.secondary)
        }
        Row(Modifier.fillMaxWidth().padding(horizontal=14.dp), horizontalArrangement=Arrangement.SpaceBetween, verticalAlignment=androidx.compose.ui.Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text("اعلان هوشمند فارسی",style=MaterialTheme.typography.bodyMedium)
                Text("سیگنال معتبر • خبر فوری • رویداد بزرگ",style=MaterialTheme.typography.labelSmall,color=MaterialTheme.colorScheme.secondary)
            }
            Switch(checked=smartAlerts,onCheckedChange={ enabled ->
                if (enabled && Build.VERSION.SDK_INT >= 33 &&
                    context.checkSelfPermission("android.permission.POST_NOTIFICATIONS") != PackageManager.PERMISSION_GRANTED
                ) (context as? MainActivity)?.requestPermissions(arrayOf("android.permission.POST_NOTIFICATIONS"), 7101)
                smartAlerts=enabled
                autoRefresh=enabled
                context.getSharedPreferences("smart_alert_settings", Context.MODE_PRIVATE).edit().putBoolean("enabled",enabled).apply()
                scheduleSmartAlertMonitoring(context, enabled)
            })
        }
        OutlinedTextField(value=query,onValueChange={query=it},modifier=Modifier.fillMaxWidth().padding(horizontal=12.dp),singleLine=true,placeholder={Text("جست‌وجو در نماد، خبر یا آدرس...")},leadingIcon={Text("⌕")})
        if(busy) LinearProgressIndicator(Modifier.fillMaxWidth())
        val summaryIndexes = lines.indices.filter { i ->
            val value = lines[i].lowercase(Locale.ROOT)
            value.contains("خبر دریافت شد") || value.contains("خبرهای دریافت‌شده") ||
                value.contains("خبرهای دریافت شده") || value.contains("برای دیدن جزئیات") ||
                value.contains("رویداد دریافت شد") ||
                value.startsWith("اخبار افراد شاخص:") || value.startsWith("کل اخبار:") ||
                value.startsWith("رویدادها:")
        }
        val visibleIndexes = lines.indices.filter { i ->
            (query.isBlank() || lines[i].contains(query,ignoreCase=true)) &&
                (summaryIndexes.isEmpty() || i in summaryIndexes || expandedSummary in summaryIndexes)
        }
        LazyColumn(Modifier.weight(1f).fillMaxWidth().padding(horizontal=12.dp),verticalArrangement=Arrangement.spacedBy(8.dp)) {
            if(lines.isEmpty()) item {
                Card(Modifier.fillMaxWidth()) { Column(Modifier.padding(16.dp)) {
                    Text(tabs[tab],style=MaterialTheme.typography.titleLarge)
                    Text(when(tab){
                        0 -> "اسکن قراردادهای دائمی LBank در ۱۵ دقیقه و ۱ ساعت، همراه با حجم، RSI، خبر و جریان بزرگ."
                        1 -> "اسکن مستقل بازار اسپات LBank با تحلیل و سطوح اختصاصی."
                        2 -> "خبرهای مربوط به افراد اثرگذار بازار رمزارز."
                        3 -> "اخبار فدرال رزرو، تورم، ETF، قوانین و اقتصاد کلان."
                        4 -> "خبرهای لیست‌شدن، به‌روزرسانی پروژه‌ها، همکاری‌ها و صرافی‌ها."
                        5 -> "هشدارهای فوری امنیتی، هک، توقف خدمات و رویدادهای پرریسک."
                        6 -> "رویدادهای بزرگ خرید/فروش و جابه‌جایی؛ نه ادعای شناسایی قطعی کیف‌پول نهنگ."
                        13 -> "فاندینگ، Open Interest، قیمت Mark و Index قراردادهای دائمی LBank؛ با تفسیر فارسی و اعلام صریح داده‌های ناموجود."
                        7 -> "فهرست بازارهای اسپات و قراردادهای دائمی LBank با قیمت و گردش."
                        8 -> "پروفایل توکن‌های تازه در DexScreener؛ بررسی قرارداد و نقدشوندگی ضروری است."
                        10 -> "حساب آزمایشی با سرمایه فرضی ۵۰۰ دلار؛ سیگنال‌های معتبر خودکار ثبت و با قیمت LBank پایش می‌شوند."
                        15 -> "بک‌تست اسکالپ فیوچرز با روند ۱۵ دقیقه، پولبک ۵ دقیقه و تأیید ورود ۱ دقیقه؛ فقط آزمایشی و بدون سفارش واقعی."
                        16 -> "مقایسه مستقل موتورهای فیوچرز، اسپات و میم‌کوین با داده تاریخی، کارمزد، لغزش و آزمون خارج از نمونه."
                         17 -> "پایش آزمایشی لانگ: جهش حجم، پولبک ۳۰ تا ۶۰٪، تأیید برگشت در ۵ دقیقه و خروج با دو کندل یک‌ساعته کم‌حجم."
                        18 -> "فهرست استراتژی‌های روند، شکست، پولبک، حجم، نهنگ، مشتقات، خبر و میم‌کوین."
                        19 -> "مقایسه ۹ مدل فیوچرز روی داده تاریخی LBank و آزمون خارج از نمونه."
                        else -> "نماد هر ارز را وارد کن تا تکنیکال، اخبار مرتبط و رویدادهای نهنگ آن بررسی شود."
                    })
                    Spacer(Modifier.height(8.dp)); Text("با ورود به این بخش، داده‌ها خودکار دریافت می‌شوند؛ در صورت نیاز تازه‌سازی را بزن.",color=MaterialTheme.colorScheme.secondary)
                } }
            }
            items(visibleIndexes) { index ->
                val line = lines[index]
                val isSummary = index in summaryIndexes
                val isExpanded = expandedSummary == index
                val urlMatch = Regex("https?://[^\\s]+").find(line)?.value?.trimEnd('.',',',')')
                Card(Modifier.fillMaxWidth().then(
                    if (isSummary || urlMatch != null) Modifier.clickable {
                        if (isSummary) expandedSummary = if (isExpanded) -1 else index
                        else try { context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(urlMatch))) } catch (_: Exception) { }
                    } else Modifier
                )) {
                    Column(Modifier.padding(12.dp)) {
                        Text(line,style=MaterialTheme.typography.bodyMedium)
                        if (isSummary) Text(
                            if (isExpanded) "فهرست خبرها باز است؛ برای بستن لمس کن" else "برای نمایش خبرها و متن ترجمه‌شده لمس کن",
                            style=MaterialTheme.typography.labelSmall,color=MaterialTheme.colorScheme.primary
                        )
                        else if(urlMatch!=null) Text("برای بازکردن لینک لمس کن",style=MaterialTheme.typography.labelSmall,color=MaterialTheme.colorScheme.primary)
                    }
                }
            }
            if(lines.isNotEmpty() && visibleIndexes.isEmpty()) item { Text("موردی با این عبارت پیدا نشد.",Modifier.padding(16.dp)) }
        }
        NavigationBar {
            listOf(0,1,2,10,14).forEach { i ->
                NavigationBarItem(selected=tab==i,onClick={tab=i;lines=cachedLines[i] ?: emptyList();query="";status=if(cachedLines.containsKey(i)) "نمایش آخرین داده ذخیره‌شده" else "برای بارگذاری این بخش، تازه‌سازی را بزن."},icon={Text(sectionIcons[i],color=sectionColors[i])},label={Text(if(i==14) "نمودار" else if(i==16) "بک‌تست AI" else tabs[i],maxLines=1)})
            }
        }
    }
}

@Composable
private fun MetricTile(label:String,value:String,tint:Color,modifier:Modifier=Modifier) {
    Card(modifier,colors=CardDefaults.cardColors(containerColor=Color(0xFF142238)),shape=RoundedCornerShape(13.dp)) {
        Column(Modifier.padding(10.dp)) {
            Text(label,color=Color(0xFF94A3B8),fontSize=10.sp)
            Text(value,color=tint,fontWeight=FontWeight.Bold,fontSize=14.sp,maxLines=1)
        }
    }
}
@Composable
private fun CandleChartCard(candles:List<Candle>,showEma20:Boolean,showEma50:Boolean,showBollinger:Boolean) {
    val visible=candles.takeLast(70); val closes=visible.map{it.close}
    val e20=emaSeries(closes,20); val e50=emaSeries(closes,50)
    val upper=closes.indices.map { i -> val w=closes.take(i+1).takeLast(20); val m=w.average(); if(w.size<2) closes[i] else m+2.0*kotlin.math.sqrt(w.map{(it-m)*(it-m)}.average()) }
    val lower=closes.indices.map { i -> val w=closes.take(i+1).takeLast(20); val m=w.average(); if(w.size<2) closes[i] else m-2.0*kotlin.math.sqrt(w.map{(it-m)*(it-m)}.average()) }
    Card(Modifier.fillMaxWidth().padding(horizontal=12.dp,vertical=5.dp),colors=CardDefaults.cardColors(containerColor=Color(0xFF111C2E)),shape=RoundedCornerShape(18.dp)) {
        Column(Modifier.padding(12.dp)) {
            Row(Modifier.fillMaxWidth(),horizontalArrangement=Arrangement.SpaceBetween) {
                Text("PRICE ACTION",color=Color.White,fontWeight=FontWeight.Bold,fontSize=12.sp)
                Text("LBank • OHLC",color=Color(0xFF94A3B8),fontSize=10.sp)
            }
            Canvas(Modifier.fillMaxWidth().height(220.dp).padding(top=8.dp)) {
                if(visible.size<2) return@Canvas
                val left=8f; val right=size.width-8f; val top=8f; val bottom=size.height-12f
                val low=visible.minOf{it.low}; val high=visible.maxOf{it.high}; val span=(high-low).takeIf{it>0} ?: 1.0
                fun py(v:Double)=bottom-(((v-low)/span).toFloat()*(bottom-top))
                repeat(5){n -> val yy=top+(bottom-top)*n/4f; drawLine(Color(0xFF263449),Offset(left,yy),Offset(right,yy),1f)}
                val step=(right-left)/visible.size
                visible.forEachIndexed { i,c ->
                    val x=left+step*(i+.5f); val rising=c.close>=c.open; val tint=if(rising) Color(0xFF22C55E) else Color(0xFFEF4444)
                    drawLine(tint,Offset(x,py(c.high)),Offset(x,py(c.low)),1.4f)
                    val y1=minOf(py(c.open),py(c.close)); val y2=maxOf(py(c.open),py(c.close))
                    drawRect(tint,Offset(x-step*.29f,y1),Size(maxOf(2f,step*.58f),maxOf(2f,y2-y1)))
                    val maxVol=visible.maxOf{it.volume}.takeIf{it>0} ?: 1.0; val vh=(c.volume/maxVol).toFloat()*20f
                    drawRect(tint.copy(alpha=.28f),Offset(x-step*.22f,bottom-vh),Size(step*.44f,vh))
                }
                fun plot(values:List<Double>,tint:Color) {
                    val p=Path(); values.forEachIndexed { i,v -> val x=left+step*(i+.5f); if(i==0)p.moveTo(x,py(v)) else p.lineTo(x,py(v)) }
                    drawPath(p,tint,style=androidx.compose.ui.graphics.drawscope.Stroke(width=2f))
                }
                if(showEma20) plot(e20,Color(0xFF22D3EE))
                if(showEma50) plot(e50,Color(0xFFFBBF24))
                if(showBollinger) { plot(upper,Color(0xFFA78BFA)); plot(lower,Color(0xFFA78BFA)) }
            }
            Row(Modifier.fillMaxWidth(),horizontalArrangement=Arrangement.spacedBy(12.dp)) {
                Text("● EMA20",color=Color(0xFF22D3EE),fontSize=10.sp)
                Text("● EMA50",color=Color(0xFFFBBF24),fontSize=10.sp)
                Text("● Bollinger",color=Color(0xFFA78BFA),fontSize=10.sp)
                Text("● Volume",color=Color(0xFF22C55E),fontSize=10.sp)
            }
        }
    }
}
private fun emaSeries(values:List<Double>,period:Int):List<Double> {
    if(values.isEmpty()) return emptyList()
    val alpha=2.0/(period+1.0); var current=values.first()
    return values.mapIndexed { i,v -> if(i>0) current=v*alpha+current*(1-alpha); current }
}
private fun hunterColorScheme()=darkColorScheme(
    primary=Color(0xFF2DD4BF),onPrimary=Color(0xFF042F2E),secondary=Color(0xFF60A5FA),
    tertiary=Color(0xFFA78BFA),background=Color(0xFF080F1D),surface=Color(0xFF111C2E),
    surfaceVariant=Color(0xFF1E293B),onBackground=Color(0xFFE5E7EB),onSurface=Color(0xFFE5E7EB),
    outline=Color(0xFF475569)
)
