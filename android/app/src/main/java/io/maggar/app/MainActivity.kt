package io.maggar.app

import android.annotation.SuppressLint
import android.app.Activity
import android.bluetooth.BluetoothAdapter
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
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
        @Volatile private var current: MainActivity? = null
        @Volatile private var serviceOn = false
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

    /** El nombre del móvil (el que se ve en Bluetooth), para que los demás sepan quién es el anfitrión. */
    private fun deviceName(): String =
        (try { Settings.Global.getString(contentResolver, "device_name") } catch (_: Exception) { null })
            ?.takeIf { it.isNotBlank() }?.take(20) ?: Build.MODEL.take(20)

    private fun startEngine(): Host {
        host?.let { return it }
        val app = applicationContext
        val version = packageManager.getPackageInfo(packageName, 0).versionName ?: "?"
        val h = Host(FileStorage(filesDir), version, deviceName(), NearbyTransport(app),
                     askPermissions = { fix -> current?.let { a -> a.runOnUiThread { a.fixNetwork(fix) } } })
        host = h
        loop = Thread({
            val dt = 1_000_000_000L / 30
            var next = System.nanoTime()
            var n = 0L
            while (true) {
                try { h.tick() } catch (e: Exception) { e.printStackTrace() }
                if (++n % 30 == 0L) syncService(app, h)

                next += dt
                val wait = next - System.nanoTime()
                if (wait > 0) Thread.sleep(wait / 1_000_000, (wait % 1_000_000).toInt())
                else next = System.nanoTime()
            }
        }, "maggar-game").apply { isDaemon = true; start() }
        return h
    }

    /** Servicio en primer plano mientras haya partida con red (ver GameService). */
    private fun syncService(app: android.content.Context, h: Host) {
        val want = h.role != "idle" && h.networked()
        if (want == serviceOn) return
        try {
            val i = Intent(app, GameService::class.java)
            if (want) {
                i.putExtra("text", if (h.role == "leader") "Eres el anfitrión de una partida" else "Partida en curso con otros móviles")
                if (Build.VERSION.SDK_INT >= 26) app.startForegroundService(i) else app.startService(i)
            } else app.stopService(i)
            serviceOn = want
        } catch (e: Exception) {
            e.printStackTrace()          // p. ej. Android no deja arrancarlo desde segundo plano: se reintentará
        }
    }

    /** El botón del aviso de la sala: hace lo que arregla ese aviso. */
    fun fixNetwork(fix: String) {
        when (fix) {
            "location" -> openSettings(Settings.ACTION_LOCATION_SOURCE_SETTINGS)
            "bluetooth" -> enableBluetooth()
            "permission" -> askPermissions(true)
            else -> host?.netChanged()               // «Reintentar»
        }
    }

    private fun openSettings(action: String) {
        try { startActivity(Intent(action)) }
        catch (e: Exception) { openAppSettings() }
    }

    private fun openAppSettings() {
        try { startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName"))) }
        catch (e: Exception) { e.printStackTrace() }
    }

    @SuppressLint("MissingPermission")
    private fun enableBluetooth() {
        // Android pregunta «¿Activar Bluetooth?»; si no deja (algunos fabricantes), se abren sus ajustes
        try { startActivityForResult(Intent(BluetoothAdapter.ACTION_REQUEST_ENABLE), 2) }
        catch (e: Exception) { openSettings(Settings.ACTION_BLUETOOTH_SETTINGS) }
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        host?.netChanged()
    }

    private val permPrefs by lazy { getSharedPreferences("permissions", MODE_PRIVATE) }

    /**
     * Pide los permisos para buscar móviles cerca. Si Android ya no deja preguntar (se negaron
     * con «No volver a preguntar», o dos veces), abre los ajustes de la app para darlos a mano.
     * Lo ya preguntado se guarda en disco: si Android cierra la app (p. ej. al cambiar permisos en
     * Ajustes), el botón sigue sabiendo que tiene que abrir los ajustes.
     */
    @SuppressLint("InlinedApi")      // POST_NOTIFICATIONS solo se usa con SDK ≥ 33
    fun askPermissions(fromButton: Boolean) {
        val missing = NearbyTransport(applicationContext).missingPermissions().toMutableList()
        val asked = permPrefs.getStringSet("asked", emptySet())!!.toMutableSet()
        val notif = android.Manifest.permission.POST_NOTIFICATIONS
        if (missing.isEmpty()) {
            // La notificación de «partida en marcha» se pide una sola vez, sin insistir
            if (Build.VERSION.SDK_INT >= 33 && notif !in asked && checkSelfPermission(notif) != PackageManager.PERMISSION_GRANTED) {
                permPrefs.edit().putStringSet("asked", asked + notif).apply()
                requestPermissions(arrayOf(notif), 1)
            }
            host?.netChanged()
            return
        }
        val blocked = missing.any { it in asked && !shouldShowRequestPermissionRationale(it) }
        if (blocked) {
            if (fromButton) openAppSettings()
            return
        }
        if (Build.VERSION.SDK_INT >= 33 && notif !in asked && checkSelfPermission(notif) != PackageManager.PERMISSION_GRANTED) missing.add(notif)
        permPrefs.edit().putStringSet("asked", asked + missing).apply()
        requestPermissions(missing.toTypedArray(), 1)
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        host?.netChanged()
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
        current = this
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
        if (savedInstanceState == null) askPermissions(false)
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

    // En segundo plano: una partida sin nadie más se queda quieta; con otros móviles sigue (tus
    // jugadores quedan «ausentes» unos minutos). Y se guarda lo aprendido.
    override fun onPause() {
        super.onPause()
        host?.setForeground(false)
        web.onPause()
        Thread { host?.flush() }.start()
    }

    override fun onResume() {
        super.onResume()
        current = this
        host?.setForeground(true)
        host?.netChanged()             // por si ha encendido el Bluetooth o dado permisos en los ajustes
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
        if (isFinishing) Thread { host?.leaveGame() }.start()     // al cerrar la app, otro móvil sigue la partida
        if (current === this) current = null
        web.destroy()
        super.onDestroy()
    }
}
