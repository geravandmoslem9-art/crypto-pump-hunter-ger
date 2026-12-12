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

private const val API = "https://openapi.lbank.com"
data class Candle(val time: Long, val high: Double, val low: Double, val close: Double, val volume: Double)
data class Signal(val symbol: String, val side: String, val score: Int, val entry: Double, val stop: Double, val tp1: Double, val tp2: Double, val reasons: String, val volRatio: Double)

private fun post(path: String, body: JSONObject): JSONObject {
    val c = URL(API + path).openConnection() as HttpURLConnection
    c.requestMethod = "POST"
    c.connectTimeout = 15000
    c.readTimeout = 15000
    c.doOutput = true
    c.setRequestProperty("Content-Type", "application/json")
    c.setRequestProperty("ex-timestamp", System.currentTimeMillis().toString() + "000000")
    try {
        c.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
        val stream = if (c.responseCode in 200..299) c.inputStream else c.errorStream
        val result = JSONObject(stream.bufferedReader().use { it.readText() })
        if (result.optInt("code", 200) != 200) error(result.optString("message", "API error"))
        return result
    } finally { c.disconnect() }
}
private fun list(root: JSONObject): org.json.JSONArray {
    return root.optJSONObject("data")?.optJSONArray("list") ?: error("پاسخ API فاقد فهرست داده است")
}
private fun num(o: JSONObject, key: String): Double = o.optString(key).toDoubleOrNull() ?: 0.0
private fun getCandles(symbol: String, interval: String): List<Candle> {
    val req = JSONObject().put("category","linear").put("symbol",symbol).put("interval",interval).put("limit",100)
    val rows = list(post("/api/v3/market/kline", req))
    return (0 until rows.length()).mapNotNull { i ->
        val x = rows.optJSONObject(i) ?: return@mapNotNull null
        Candle(x.optString("timestamp").toLongOrNull() ?: 0L, num(x,"high"), num(x,"low"), num(x,"close"), num(x,"qty"))
    }.sortedBy { it.time }
}
private fun ema(v: List<Double>, p: Int): Double {
    if (v.size < p) return 0.0
    val k = 2.0/(p+1)
    var e = v.take(p).average()
    for (x in v.drop(p)) e = x*k + e*(1-k)
    return e
}
private fun rsi(v: List<Double>): Double {
    if (v.size < 15) return 50.0
    val changes = v.zipWithNext { a,b -> b-a }.takeLast(14)
    val gain = changes.filter { it>0 }.sum()/14.0
    val loss = -changes.filter { it<0 }.sum()/14.0
    if (loss == 0.0) return 100.0
    return 100.0 - 100.0/(1.0+gain/loss)
}
private fun analyze(symbol: String): Signal? {
    val a = getCandles(symbol,"15m")
    val b = getCandles(symbol,"1h")
    if (a.size<55 || b.size<55) return null
    val closes=a.map { it.close }; val hcloses=b.map { it.close }; val price=closes.last()
    val e20=ema(closes,20); val e50=ema(closes,50); val he20=ema(hcloses,20); val he50=ema(hcloses,50)
    val strength=rsi(closes)
    val avgVol=a.dropLast(1).takeLast(20).map { it.volume }.average()
    val vr=if(avgVol>0) a.last().volume/avgVol else 0.0
    val hi=a.dropLast(1).takeLast(20).maxOf { it.high }
    val lo=a.dropLast(1).takeLast(20).minOf { it.low }
    val up=price>e20 && e20>e50 && he20>he50
    val down=price<e20 && e20<e50 && he20<he50
    val longBreak=price>hi; val shortBreak=price<lo
    var score=0
    if(vr>=1.5) score+=25
    if(strength in 52.0..70.0 || strength in 30.0..48.0) score+=20
    if(up || down) score+=25
    if(longBreak || shortBreak) score+=20
    val side=when {
        up && (longBreak || (vr>=1.8 && strength in 52.0..70.0)) -> "LONG"
        down && (shortBreak || (vr>=1.8 && strength in 30.0..48.0)) -> "SHORT"
        else -> return null
    }
    if(score<65) return null
    val atr=a.takeLast(14).map { it.high-it.low }.average().coerceAtLeast(price*0.003)
    val stop=if(side=="LONG") price-1.5*atr else price+1.5*atr
    val tp1=if(side=="LONG") price+1.5*atr else price-1.5*atr
    val tp2=if(side=="LONG") price+2.5*atr else price-2.5*atr
    val why="روند دو تایم‌فریم؛ RSI "+ "%.1f".format(strength)+"؛ حجم "+ "%.2f".format(vr)+" برابر میانگین"
    return Signal(symbol,side,score,price,stop,tp1,tp2,why,vr)
}
private fun scan(): List<Signal> {
    val tickers=list(post("/api/v3/market/tickers",JSONObject().put("category","linear")))
    val candidates=(0 until tickers.length()).mapNotNull { tickers.optJSONObject(it) }
        .filter { it.optString("symbol").endsWith("USDT") && num(it,"turnover24")>=100000.0 }
        .sortedByDescending { num(it,"turnover24") }.take(12)
    return candidates.mapNotNull { t -> try { analyze(t.optString("symbol")) } catch (_:Exception) { null } }.sortedByDescending { it.score }
}
private fun fmt(x:Double)=if(x>=1) "%.5f".format(x) else "%.8f".format(x)

class MainActivity: ComponentActivity() {
    override fun onCreate(savedInstanceState:Bundle?) {
        super.onCreate(savedInstanceState)
        setContent { MaterialTheme(colorScheme=darkColorScheme()) { SignalScreen() } }
    }
}
@Composable
fun SignalScreen() {
    var status by remember { mutableStateOf("برای دریافت سیگنال، اسکن را شروع کن.") }
    var signals by remember { mutableStateOf(emptyList<Signal>()) }
    var busy by remember { mutableStateOf(false) }
    val scope=rememberCoroutineScope()
    Column(Modifier.fillMaxSize().padding(16.dp)) {
        Text("AI Crypto Hunter",style=MaterialTheme.typography.headlineMedium)
        Text("تحلیل فیوچرز LBank | تایم‌فریم ۱۵ دقیقه و ۱ ساعت")
        Spacer(Modifier.height(12.dp))
        Button(onClick={
            scope.launch {
                busy=true; status="در حال دریافت داده و تحلیل کندل‌ها..."
                try {
                    signals=withContext(Dispatchers.IO) { scan() }
                    status=if(signals.isEmpty()) "در این اسکن سیگنال واجد شرایط پیدا نشد." else "اسکن تمام شد؛ تعداد سیگنال‌ها: "+signals.size
                } catch(e:Exception) { status="خطا: "+(e.message ?: "نامشخص") }
                busy=false
            }
        },enabled=!busy,modifier=Modifier.fillMaxWidth()) { Text(if(busy) "در حال اسکن..." else "شروع اسکن سیگنال‌ها") }
        Spacer(Modifier.height(10.dp))
        Text(status)
        Spacer(Modifier.height(10.dp))
        LazyColumn(verticalArrangement=Arrangement.spacedBy(10.dp)) {
            items(signals) { s ->
                Card(Modifier.fillMaxWidth()) {
                    Column(Modifier.padding(12.dp)) {
                        Text(s.symbol+" | "+s.side,style=MaterialTheme.typography.titleLarge)
                        Text("امتیاز: "+s.score+"/100 | افزایش حجم: "+"%.2f".format(s.volRatio)+"x")
                        Text("ورود تقریبی: "+fmt(s.entry))
                        Text("حد ضرر: "+fmt(s.stop))
                        Text("هدف اول: "+fmt(s.tp1))
                        Text("هدف دوم: "+fmt(s.tp2))
                        Text(s.reasons)
                    }
                }
            }
        }
        Spacer(Modifier.height(8.dp))
        Text("نسخه آزمایشی تکنیکال؛ اخبار، نهنگ‌ها، کارمزد و لغزش قیمت لحاظ نشده‌اند. سفارش خودکار ارسال نمی‌شود. ابتدا فقط آزمایشی بررسی کن.",style=MaterialTheme.typography.bodySmall)
    }
}
