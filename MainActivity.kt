package com.cryptopumphunter.app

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

data class Signal(
    val symbol: String, val direction: String, val score: Int,
    val entry: String, val stop: String, val tp1: String, val tp2: String,
    val rsi: String, val volume: String, val reasons: String
)

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent { HunterScreen() }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun HunterScreen() {
    var apiUrl by remember { mutableStateOf("https://YOUR-RENDER-SERVICE.onrender.com") }
    var status by remember { mutableStateOf("آدرس سرور Render را وارد کن") }
    var loading by remember { mutableStateOf(false) }
    var signals by remember { mutableStateOf(listOf<Signal>()) }
    val scope = rememberCoroutineScope()

    MaterialTheme(colorScheme = darkColorScheme()) {
        Scaffold(topBar = {
            TopAppBar(title = { Text("AI Crypto Hunter") })
        }) { pad ->
            Column(Modifier.fillMaxSize().padding(pad).padding(16.dp)) {
                Text("شکارچی سیگنال فیوچرز LBank", style = MaterialTheme.typography.titleLarge)
                Spacer(Modifier.height(8.dp))
                OutlinedTextField(
                    value = apiUrl, onValueChange = { apiUrl = it },
                    label = { Text("آدرس سرور Render") }, singleLine = true,
                    modifier = Modifier.fillMaxWidth()
                )
                Spacer(Modifier.height(8.dp))
                Text("سرمایه مبنا: ۵۰۰ USDT | ریسک هر معامله: حداکثر ۲٫۵ USDT")
                Spacer(Modifier.height(8.dp))
                Button(
                    onClick = {
                        scope.launch {
                            loading = true
                            status = "در حال دریافت داده‌های LBank..."
                            try {
                                val result = withContext(Dispatchers.IO) {
                                    fetchSignals(apiUrl.trim().trimEnd('/') + "/api/signals")
                                }
                                signals = result
                                status = "اسکن تمام شد؛ ${result.size} سیگنال معتبر در فهرست فعلی"
                            } catch (e: Exception) {
                                status = "خطا: ${e.message ?: "اتصال برقرار نشد"}"
                            } finally { loading = false }
                        }
                    },
                    enabled = !loading && apiUrl.startsWith("https://"),
                    modifier = Modifier.fillMaxWidth()
                ) { Text(if (loading) "در حال اسکن..." else "اسکن بازار و دریافت سیگنال") }
                Spacer(Modifier.height(8.dp))
                Text(status, style = MaterialTheme.typography.bodyMedium)
                Spacer(Modifier.height(12.dp))
                if (signals.isEmpty() && !loading) {
                    Text("هنوز سیگنالی دریافت نشده است. ابتدا سرور Render را راه‌اندازی و آدرس آن را وارد کن.")
                }
                LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    items(signals) { s ->
                        Card(Modifier.fillMaxWidth()) {
                            Column(Modifier.padding(14.dp)) {
                                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                                    Text(s.symbol, style = MaterialTheme.typography.titleMedium)
                                    Text("${s.direction}  •  ${s.score}/100")
                                }
                                Text("ورود: ${s.entry}")
                                Text("حد ضرر: ${s.stop}")
                                Text("هدف ۱: ${s.tp1}   |   هدف ۲: ${s.tp2}")
                                Text("RSI: ${s.rsi}   |   نسبت حجم: ${s.volume}x")
                                Spacer(Modifier.height(4.dp))
                                Text(s.reasons)
                            }
                        }
                    }
                }
                Spacer(Modifier.height(8.dp))
                Text("سیگنال‌ها صرفاً تحلیلی‌اند؛ پیش از معامله قیمت، اسپرد و حد ضرر را در LBank کنترل کن. برنامه سفارش خودکار ثبت نمی‌کند.",
                    style = MaterialTheme.typography.bodySmall)
            }
        }
    }
}

suspend fun fetchSignals(endpoint: String): List<Signal> = withContext(Dispatchers.IO) {
    val conn = (URL(endpoint).openConnection() as HttpURLConnection).apply {
        requestMethod = "GET"
        connectTimeout = 15000
        readTimeout = 45000
    }
    try {
        if (conn.responseCode !in 200..299) error("HTTP ${conn.responseCode}")
        val body = conn.inputStream.bufferedReader().use { it.readText() }
        val root = JSONObject(body)
        val arr = root.getJSONArray("signals")
        (0 until arr.length()).map { i ->
            val x = arr.getJSONObject(i)
            val reasons = x.getJSONArray("reasons")
            Signal(
                x.optString("symbol"), x.optString("direction"), x.optInt("score"),
                x.optString("entry"), x.optString("stop_loss"),
                x.optString("take_profit_1"), x.optString("take_profit_2"),
                x.optString("rsi_15m"), x.optString("volume_ratio"),
                (0 until reasons.length()).joinToString(" • ") { reasons.optString(it) }
            )
        }
    } finally { conn.disconnect() }
}
