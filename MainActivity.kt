
package com.aicryptohunter.app

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp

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

data class Signal(
    val symbol: String,
    val direction: String,
    val score: Int,
    val entry: String,
    val stop: String,
    val target: String
)


@OptIn(ExperimentalMaterial3Api::class)
@OptIn(ExperimentalMaterial3Api::class)
@Composable

fun HunterScreen() {

    var status by remember {
        mutableStateOf("آماده اسکن بازار LBank")
    }

    val signals = remember {
        emptyList<Signal>()
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = {
                    Text("AI Crypto Hunter")
                }
            )
        }
    ) { padding ->

        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding)
                .padding(16.dp)
        ) {

            Text(
                text = "شکارچی فرصت‌های بازار ارز دیجیتال",
                style = MaterialTheme.typography.titleLarge
            )

            Spacer(Modifier.height(16.dp))

            Text("بازار هدف: LBank Futures")
            Text("تایم‌فریم: ۱۵ دقیقه تا ۱ ساعت")
            Text("سرمایه مبنا: ۵۰۰ تتر")

            Spacer(Modifier.height(20.dp))

            Button(
                onClick = {
                    status = "اتصال به سرور هنوز راه‌اندازی نشده است."
                },
                modifier = Modifier.fillMaxWidth()
            ) {
                Text("اسکن بازار")
            }

            Spacer(Modifier.height(12.dp))

            Text(status)

            Spacer(Modifier.height(20.dp))

            LazyColumn(
                verticalArrangement = Arrangement.spacedBy(10.dp)
            ) {

                items(signals.size) { index ->

                    val signal = signals[index]

                    Card(
                        modifier = Modifier.fillMaxWidth()
                    ) {

                        Column(
                            modifier = Modifier.padding(14.dp)
                        ) {

                            Text(signal.symbol)
                            Text("جهت: ${signal.direction}")
                            Text("امتیاز: ${signal.score}")
                            Text("ورود: ${signal.entry}")
                            Text("حد ضرر: ${signal.stop}")
                            Text("هدف: ${signal.target}")
                        }
                    }
                }
            }

            Spacer(Modifier.height(12.dp))

            Text(
                text = "این نسخه هنوز به داده‌های زنده متصل نیست.",
                style = MaterialTheme.typography.bodySmall
            )
        }
    }
}
