

package com.aicryptohunter.app

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            CryptoHunterApp()
        }
    }
}

data class CoinSignal(
    val symbol: String,
    val price: String,
    val change: String,
    val score: Int,
    val reason: String
)

@Composable
fun CryptoHunterApp() {
    var selectedTab by remember { mutableStateOf("شکارچی") }

    val coins = listOf(
        CoinSignal("BTC/USDT", "--", "--", 0, "در انتظار دریافت اطلاعات بازار"),
        CoinSignal("ETH/USDT", "--", "--", 0, "در انتظار دریافت اطلاعات بازار"),
        CoinSignal("SOL/USDT", "--", "--", 0, "در انتظار دریافت اطلاعات بازار")
    )

    MaterialTheme {
        Scaffold(
            topBar = {
                TopAppBar(
                    title = {
                        Text("AI CRYPTO HUNTER")
                    }
                )
            },
            bottomBar = {
                NavigationBar {
                    listOf("شکارچی", "بازار", "تنظیمات").forEach { tab ->
                        NavigationBarItem(
                            selected = selectedTab == tab,
                            onClick = { selectedTab = tab },
                            icon = {},
                            label = { Text(tab) }
                        )
                    }
                }
            }
        ) { padding ->
            Column(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(padding)
                    .padding(16.dp)
            ) {
                Text(
                    "شکار فرصت‌های معاملاتی",
                    fontSize = 22.sp
                )

                Spacer(modifier = Modifier.height(8.dp))

                Text(
                    "تحلیل بازار اسپات و فیوچرز LBank",
                    color = Color.Gray
                )

                Spacer(modifier = Modifier.height(20.dp))

                Card(
                    modifier = Modifier.fillMaxWidth()
                ) {
                    Column(modifier = Modifier.padding(16.dp)) {
                        Text("وضعیت موتور تحلیل")
                        Text(
                            "در انتظار اتصال به سرور",
                            color = Color(0xFFFF9800)
                        )
                    }
                }

                Spacer(modifier = Modifier.height(16.dp))

                Text("فهرست ارزهای تحت بررسی", fontSize = 18.sp)

                Spacer(modifier = Modifier.height(8.dp))

                LazyColumn {
                    items(coins) { coin ->
                        Card(
                            modifier = Modifier
                                .fillMaxWidth()
                                .padding(vertical = 5.dp)
                        ) {
                            Column(
                                modifier = Modifier.padding(14.dp)
                            ) {
                                Text(
                                    coin.symbol,
                                    fontSize = 18.sp
                                )
                                Text("قیمت: ${coin.price}")
                                Text("تغییر: ${coin.change}")
                                Text("امتیاز تحلیل: ${coin.score}/100")
                                Text(coin.reason, color = Color.Gray)
                            }
                        }
                    }
                }
            }
        }
    }
}
