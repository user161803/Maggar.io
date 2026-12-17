package io.maggar.app

import android.annotation.SuppressLint
import android.app.Activity
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.view.View
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.view.WindowManager
import android.webkit.JavascriptInterface
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.webkit.WebViewAssetLoader
import io.maggar.engine.Host
import io.maggar.engine.Json
import io.maggar.engine.asMap
import java.io.File

/**
 * Una sola pantalla: la misma interfaz web que la app de Linux, servida desde los assets.
 * La ventana habla con el juego (que corre en este mismo móvil) por window.MaggarNative.
 */
class MainActivity : Activity() {
    companion object {
        const val ORIGIN = "https://appassets.androidplatform.net"
        const val START = "$ORIGIN/assets/web/index.html"

        // El juego sigue vivo aunque la actividad se recree (p. ej. al cambiar el tema del sistema)
        @Volatile private var host: Host? = null
        @Volatile private var loop: Thread? = null
        @Volatile var running = true
    }

    private lateinit var web: WebView

    private class FileStorage(private val dir: File) : Host.Storage {
        override fun read(name: String): String? = try { File(dir, name).takeIf { it.exists() }?.readText() } catch (_: Exception) { null }
        override fun write(name: String, text: String) {
            try {
                val tmp = File(dir, "$name.tmp")
                tmp.writeText(text)
                tmp.renameTo(File(dir, name))
            } catch (_: Exception) { /* sin espacio: se intentará la próxima vez */ }
        }
        override fun rename(from: String, to: String) { File(dir, from).renameTo(File(dir, to)) }
    }

    private fun startEngine(): Host {
        host?.let { return it }
        val version = packageManager.getPackageInfo(packageName, 0).versionName ?: "?"
        val h = Host(FileStorage(filesDir), version)
        host = h
        loop = Thread({
            val dt = 1_000_000_000L / 30
            var next = System.nanoTime()
            while (true) {
                if (running) {
                    try { h.tick() } catch (e: Exception) { e.printStackTrace() }
                }
                next += dt
                val wait = next - System.nanoTime()
                if (wait > 0) Thread.sleep(wait / 1_000_000, (wait % 1_000_000).toInt())
                else next = System.nanoTime()
            }
        }, "maggar-game").apply { isDaemon = true; start() }
        return h
    }

    /** Lo que la página llama: MaggarNative.call('{"type":"lobby"}') → JSON. */
    private class Bridge(private val host: Host) {
        @JavascriptInterface
        fun call(json: String): String = try {
            Json.stringify(host.ui(Json.parse(json).asMap() ?: emptyMap()))
        } catch (e: Exception) {
            Json.stringify(mapOf("error" to "internal", "reason" to (e.message ?: e.toString())))
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        val h = startEngine()

        val assets = WebViewAssetLoader.Builder()
            .addPathHandler("/assets/", WebViewAssetLoader.AssetsPathHandler(this))
            .build()
        web = WebView(this)
        web.setBackgroundColor(0xFF08191D.toInt())
        web.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            allowFileAccess = false
            allowContentAccess = false
            mediaPlaybackRequiresUserGesture = true
            setSupportZoom(false)
            builtInZoomControls = false
        }
        web.webViewClient = object : WebViewClient() {
            override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse? =
                assets.shouldInterceptRequest(request.url)

            // Solo se navega dentro de la app: nada de páginas de fuera con acceso al puente
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean =
                !request.url.toString().startsWith("$ORIGIN/")
        }
        web.addJavascriptInterface(Bridge(h), "MaggarNative")
        setContentView(web)
        immersive()
        if (savedInstanceState != null) web.restoreState(savedInstanceState)
        if (web.url == null) web.loadUrl(START)
    }

    @Suppress("DEPRECATION")
    private fun immersive() {
        if (Build.VERSION.SDK_INT >= 30) {
            window.insetsController?.let {
                it.hide(WindowInsets.Type.statusBars() or WindowInsets.Type.navigationBars())
                it.systemBarsBehavior = WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            }
        } else {
            window.decorView.systemUiVisibility = (View.SYSTEM_UI_FLAG_FULLSCREEN or View.SYSTEM_UI_FLAG_HIDE_NAVIGATION or
                View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY or View.SYSTEM_UI_FLAG_LAYOUT_STABLE or
                View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION or View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN)
        }
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) immersive()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        web.saveState(outState)
    }

    // En segundo plano la partida se queda quieta (es de un solo móvil) y se guarda lo aprendido
    override fun onPause() {
        super.onPause()
        running = false
        web.onPause()
        Thread { host?.flush() }.start()
    }

    override fun onResume() {
        super.onResume()
        running = true
        web.onResume()
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        // La página decide: cerrar la consola, dejar de jugar o de mirar… Si no hace nada, a segundo plano.
        web.evaluateJavascript("(window.maggarBack && window.maggarBack()) ? 1 : 0") { handled ->
            if (handled != "1") moveTaskToBack(true)
        }
    }

    override fun onDestroy() {
        if (isFinishing) host?.flush()
        web.destroy()
        super.onDestroy()
    }
}
