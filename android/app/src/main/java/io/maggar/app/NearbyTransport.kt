package io.maggar.app

import android.Manifest
import android.annotation.SuppressLint
import android.bluetooth.BluetoothManager
import android.content.Context
import android.content.pm.PackageManager
import android.location.LocationManager
import android.os.Build
import android.provider.Settings
import com.google.android.gms.common.ConnectionResult
import com.google.android.gms.common.GoogleApiAvailability
import com.google.android.gms.common.api.ApiException
import com.google.android.gms.nearby.Nearby
import com.google.android.gms.nearby.connection.AdvertisingOptions
import com.google.android.gms.nearby.connection.ConnectionInfo
import com.google.android.gms.nearby.connection.ConnectionLifecycleCallback
import com.google.android.gms.nearby.connection.ConnectionResolution
import com.google.android.gms.nearby.connection.ConnectionsStatusCodes
import com.google.android.gms.nearby.connection.DiscoveredEndpointInfo
import com.google.android.gms.nearby.connection.DiscoveryOptions
import com.google.android.gms.nearby.connection.EndpointDiscoveryCallback
import com.google.android.gms.nearby.connection.Payload
import com.google.android.gms.nearby.connection.PayloadCallback
import com.google.android.gms.nearby.connection.PayloadTransferUpdate
import com.google.android.gms.nearby.connection.Strategy
import io.maggar.engine.Transport
import java.util.concurrent.Executors

/**
 * La red entre móviles con Nearby Connections de Google: Bluetooth para encontrarse y, cuando se
 * puede, Wi‑Fi directo para jugar (más rápido). Sin router ni internet.
 * Estrategia en estrella: un anfitrión y varios invitados.
 */
class NearbyTransport(private val ctx: Context) : Transport {
    companion object {
        const val SERVICE_ID = "io.maggar.game"
        val STRATEGY: Strategy = Strategy.P2P_STAR
        // Con un mensaje ya en camino, los «descartables» (vistas, entradas) se saltan: así nunca se
        // acumula una cola de vistas viejas y el retraso no crece aunque el Bluetooth vaya justo.
        const val MAX_IN_FLIGHT = 2
        const val IN_FLIGHT_EXPIRY_NS = 1_500_000_000L

        private const val FINE = Manifest.permission.ACCESS_FINE_LOCATION
        private const val COARSE = Manifest.permission.ACCESS_COARSE_LOCATION
        /** Nearby ha dicho que la ubicación aproximada no le basta: hace falta la precisa. */
        @Volatile private var needFine = false

        /**
         * Los permisos que se piden. La documentación dice que desde Android 13 basta con
         * «Dispositivos cercanos», pero en móviles reales Google Play Services sigue exigiendo
         * la ubicación para buscar por Bluetooth, así que se pide siempre (la app no la usa).
         */
        fun permissions(): Array<String> = when {
            Build.VERSION.SDK_INT >= 33 -> arrayOf(Manifest.permission.BLUETOOTH_SCAN, Manifest.permission.BLUETOOTH_ADVERTISE,
                Manifest.permission.BLUETOOTH_CONNECT, Manifest.permission.NEARBY_WIFI_DEVICES, FINE, COARSE)
            Build.VERSION.SDK_INT >= 31 -> arrayOf(Manifest.permission.BLUETOOTH_SCAN, Manifest.permission.BLUETOOTH_ADVERTISE,
                Manifest.permission.BLUETOOTH_CONNECT, FINE, COARSE)
            else -> arrayOf(FINE, COARSE)
        }
    }

    private val client = Nearby.getConnectionsClient(ctx)
    // Todos los avisos al juego salen por este hilo, en orden (nunca por el hilo principal)
    private val exec = Executors.newSingleThreadExecutor { Thread(it, "maggar-net").apply { isDaemon = true } }
    private val incoming = HashMap<String, Boolean>()
    private val inFlight = HashMap<Long, Pair<String, Long>>()        // id del mensaje → (destino, cuándo)
    override var listener: Transport.Listener? = null

    private fun post(f: (Transport.Listener) -> Unit) = exec.execute { listener?.let { l -> try { f(l) } catch (e: Exception) { e.printStackTrace() } } }

    private fun granted(p: String) = ctx.checkSelfPermission(p) == PackageManager.PERMISSION_GRANTED

    /** Con la ubicación aproximada basta (salvo que Nearby diga lo contrario); si falta, se piden las dos juntas. */
    fun missingPermissions(): List<String> {
        val others = permissions().filter { it != FINE && it != COARSE && !granted(it) }
        val locationOk = granted(FINE) || (!needFine && granted(COARSE))
        return if (locationOk) others else others + listOf(FINE, COARSE)
    }

    /** null = no hay Bluetooth; si no, si está encendido. */
    @SuppressLint("MissingPermission")
    private fun bluetoothOn(): Boolean? = try {
        (ctx.getSystemService(Context.BLUETOOTH_SERVICE) as? BluetoothManager)?.adapter?.isEnabled
    } catch (e: Exception) { true }

    private fun locationOn(): Boolean = try {
        if (Build.VERSION.SDK_INT >= 28) (ctx.getSystemService(Context.LOCATION_SERVICE) as LocationManager).isLocationEnabled
        else @Suppress("DEPRECATION") (Settings.Secure.getInt(ctx.contentResolver, Settings.Secure.LOCATION_MODE) != Settings.Secure.LOCATION_MODE_OFF)
    } catch (e: Exception) { true }

    override fun problem(): Pair<String, String>? {
        val gms = GoogleApiAvailability.getInstance().isGooglePlayServicesAvailable(ctx)
        if (gms != ConnectionResult.SUCCESS) return Pair("gms",
            "Para jugar con otros móviles hace falta Google Play Services (no lo tienen, por ejemplo, los Huawei recientes). Puedes jugar en este móvil contra los bots.")
        val missing = missingPermissions()
        if (missing.isEmpty()) {
            when (bluetoothOn()) {
                null -> return Pair("nobt", "Este móvil no tiene Bluetooth: solo puedes jugar contra los bots.")
                false -> return Pair("bluetooth", "El Bluetooth está apagado. Enciéndelo para buscar partidas cerca.")
                true -> {}
            }
            // Hasta Android 11, buscar por Bluetooth exige la ubicación encendida
            if (Build.VERSION.SDK_INT < 31 && !locationOn())
                return Pair("location", "Activa la ubicación del móvil: en tu versión de Android hace falta para buscar por Bluetooth (Maggar.io no la usa).")
            return null
        }
        val onlyPrecise = needFine && granted(COARSE) && missing.all { it == FINE || it == COARSE }
        return Pair("permission", when {
            onlyPrecise -> "Para buscar por Bluetooth, Android pide la ubicación precisa: al dar el permiso elige «Precisa» (Maggar.io no usa tu ubicación)."
            Build.VERSION.SDK_INT >= 31 -> "Para encontrar partidas cerca, Maggar.io necesita los permisos de «Dispositivos cercanos» y «Ubicación» (Android los pide para el Bluetooth; la app no usa tu ubicación)."
            else -> "Para encontrar partidas cerca, Maggar.io necesita el permiso de «Ubicación» (Android lo pide para el Bluetooth; la app no usa tu ubicación)."
        })
    }

    /** Falló buscar o anunciar: se explica y se dice qué lo arregla. */
    private fun fail(e: Exception) {
        val code = (e as? ApiException)?.statusCode
        if (code == ConnectionsStatusCodes.MISSING_PERMISSION_ACCESS_FINE_LOCATION ||
            code == ConnectionsStatusCodes.MISSING_PERMISSION_ACCESS_COARSE_LOCATION) {
            if (code == ConnectionsStatusCodes.MISSING_PERMISSION_ACCESS_FINE_LOCATION) needFine = true
            when {
                // problem() ya lo dirá con el botón «Dar permiso»
                missingPermissions().isNotEmpty() -> post { it.onError("Falta el permiso de ubicación (Android lo pide para el Bluetooth).", "permission") }
                !locationOn() -> post { it.onError("Activa la ubicación del móvil: Android la exige para buscar por Bluetooth (Maggar.io no la usa).", "location") }
                else -> post { it.onError("Android no deja buscar por Bluetooth sin la ubicación. Revisa que esté activada y que Maggar.io tenga el permiso de ubicación precisa.", "location") }
            }
            return
        }
        @Suppress("DEPRECATION")
        val fix = if (code == ConnectionsStatusCodes.STATUS_BLUETOOTH_ERROR || code == ConnectionsStatusCodes.STATUS_RADIO_ERROR) "bluetooth" else "retry"
        describe(e).takeIf { it.isNotEmpty() }?.let { t -> post { it.onError(t, fix) } }
    }

    private fun describe(e: Exception): String {
        val code = (e as? ApiException)?.statusCode
        return when (code) {
            ConnectionsStatusCodes.STATUS_BLUETOOTH_ERROR -> "Enciende el Bluetooth para buscar partidas."
            ConnectionsStatusCodes.STATUS_RADIO_ERROR -> "Enciende el Bluetooth y el Wi‑Fi para buscar partidas."
            ConnectionsStatusCodes.MISSING_PERMISSION_ACCESS_COARSE_LOCATION,
            ConnectionsStatusCodes.MISSING_PERMISSION_ACCESS_FINE_LOCATION -> "Falta el permiso de ubicación (Android lo pide para el Bluetooth)."
            ConnectionsStatusCodes.STATUS_ALREADY_DISCOVERING, ConnectionsStatusCodes.STATUS_ALREADY_ADVERTISING -> ""
            else -> "Problema con el Bluetooth (${code ?: e.message}). Prueba a apagarlo y encenderlo."
        }
    }

    private val lifecycle = object : ConnectionLifecycleCallback() {
        override fun onConnectionInitiated(endpointId: String, info: ConnectionInfo) {
            synchronized(incoming) { incoming[endpointId] = info.isIncomingConnection }
            client.acceptConnection(endpointId, payloads)
        }

        override fun onConnectionResult(endpointId: String, result: ConnectionResolution) {
            val inc = synchronized(incoming) { incoming[endpointId] ?: false }
            if (result.status.isSuccess) post { it.onConnected(endpointId, inc) }
            else post { it.onConnectFailed(endpointId, if (result.status.statusCode == ConnectionsStatusCodes.STATUS_CONNECTION_REJECTED) "rechazada" else "código ${result.status.statusCode}") }
        }

        override fun onDisconnected(endpointId: String) {
            synchronized(inFlight) { inFlight.values.removeIf { it.first == endpointId } }
            post { it.onDisconnected(endpointId) }
        }
    }

    private val payloads = object : PayloadCallback() {
        override fun onPayloadReceived(endpointId: String, payload: Payload) {
            if (payload.type != Payload.Type.BYTES) return
            val bytes = payload.asBytes() ?: return
            post { it.onMessage(endpointId, bytes) }
        }

        override fun onPayloadTransferUpdate(endpointId: String, update: PayloadTransferUpdate) {
            if (update.status != PayloadTransferUpdate.Status.IN_PROGRESS) synchronized(inFlight) { inFlight.remove(update.payloadId) }
        }
    }

    private val discovery = object : EndpointDiscoveryCallback() {
        override fun onEndpointFound(endpointId: String, info: DiscoveredEndpointInfo) {
            if (info.serviceId == SERVICE_ID) post { it.onFound(endpointId, info.endpointName) }
        }
        override fun onEndpointLost(endpointId: String) = post { it.onLost(endpointId) }
    }

    override fun startAdvertising(name: String, info: String) {
        client.startAdvertising(info, SERVICE_ID, lifecycle, AdvertisingOptions.Builder().setStrategy(STRATEGY).build())
            .addOnFailureListener { e -> fail(e) }
    }

    override fun stopAdvertising() = client.stopAdvertising()

    override fun startDiscovery() {
        client.startDiscovery(SERVICE_ID, discovery, DiscoveryOptions.Builder().setStrategy(STRATEGY).build())
            .addOnFailureListener { e -> fail(e) }
    }

    override fun stopDiscovery() = client.stopDiscovery()

    override fun connect(name: String, endpoint: String) {
        client.requestConnection(name, endpoint, lifecycle)
            .addOnFailureListener { e ->
                val code = (e as? ApiException)?.statusCode
                if (code != ConnectionsStatusCodes.STATUS_ALREADY_CONNECTED_TO_ENDPOINT)
                    post { it.onConnectFailed(endpoint, describe(e).ifEmpty { "código $code" }) }
            }
    }

    override fun send(endpoint: String, frame: ByteArray, droppable: Boolean): Boolean {
        val now = System.nanoTime()
        synchronized(inFlight) {
            // Lo que lleva más de 3 s sin confirmarse se da por perdido (para no atascarse)
            inFlight.values.removeIf { now - it.second > IN_FLIGHT_EXPIRY_NS }
            if (droppable && inFlight.values.count { it.first == endpoint } >= MAX_IN_FLIGHT) return false   // va atrasado: se salta
        }
        val p = Payload.fromBytes(frame)
        synchronized(inFlight) { inFlight[p.id] = Pair(endpoint, now) }
        client.sendPayload(endpoint, p).addOnFailureListener { synchronized(inFlight) { inFlight.remove(p.id) } }
        return true
    }

    override fun disconnect(endpoint: String) {
        client.disconnectFromEndpoint(endpoint)
        // Nearby no avisa de las desconexiones que pedimos nosotros
        post { it.onDisconnected(endpoint) }
    }

    override fun stopAll() = client.stopAllEndpoints()
}
