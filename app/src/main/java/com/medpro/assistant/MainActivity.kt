package com.medpro.assistant

import android.Manifest
import android.content.pm.PackageManager
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.Surface
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalLayoutDirection
import androidx.compose.ui.unit.LayoutDirection
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import com.medpro.assistant.ui.AssistantApp
import com.medpro.assistant.video.ProofVideoExporter
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch

class MainActivity : ComponentActivity() {
    companion object {
        private val exportLaunched = java.util.concurrent.atomic.AtomicBoolean(false)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO)
            != PackageManager.PERMISSION_GRANTED
        ) {
            ActivityCompat.requestPermissions(this, arrayOf(Manifest.permission.RECORD_AUDIO), 41)
        }

        // Proof-video export trigger (CI/emulator): --ez export_proof true
        // Optional: --es turn_asset test_turn.json --es out_name test_board.mp4
        // Single-flight across activity recreations: only the first trigger
        // launches (and finishes); duplicates must not finish() mid-export.
        if (intent?.getBooleanExtra("export_proof", false) == true) {
            if (exportLaunched.compareAndSet(false, true)) {
                val turnAsset = intent.getStringExtra("turn_asset") ?: "proof_turn.json"
                val outName = intent.getStringExtra("out_name") ?: "proof_board.mp4"
                CoroutineScope(Dispatchers.Main).launch {
                    ProofVideoExporter.export(this@MainActivity, turnAsset, outName)
                    finish()
                }
            }
            return
        }

        setContent {
            CompositionLocalProvider(LocalLayoutDirection provides LayoutDirection.Rtl) {
                Surface(Modifier.fillMaxSize()) { AssistantApp() }
            }
        }
    }
}
