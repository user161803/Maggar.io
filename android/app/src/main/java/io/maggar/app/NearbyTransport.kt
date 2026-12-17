package io.maggar.app

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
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
        const val MAX_IN_FLIGHT = 3            // mensajes «descartables» pendientes antes de saltarse alguno

        fun permissions(): Array<String> = when {
            Build.VERSION.SDK_INT >= 33 -> arrayOf(Manifest.permission.BLUETOOTH_SCAN, Manifest.permission.BLUETOOTH_ADVERTISE,
                Manifest.permission.BLUETOOTH_CONNECT, Manifest.permission.NEARBY_WIFI_DEVICES)
            Build.VERSION.SDK_INT >= 31 -> arrayOf(Manifest.permission.BLUETOOTH_SCAN, Manifest.permission.BLUETOOTH_ADVERTISE,
                Manifest.permission.BLUETOOTH_CONNECT, Manifest.permission.ACCESS_FINE_LOCATION)
            Build.VERSION.SDK_INT >= 29 -> arrayOf(Manifest.permission.ACCESS_FINE_LOCATION)
            else -> arrayOf(Manifest.permission.ACCESS_COARSE_LOCATION)
        }
    }

    private val client = Nearby.getConnectionsClient(ctx)
    // Todos los avisos al juego salen por este hilo, en orden (nunca por el hilo principal)
    private val exec = Executors.newSingleThreadExecutor { Thread(it, "maggar-net").apply { isDaemon = true } }
    private val incoming = HashMap<String, Boolean>()
    private val inFlight = HashMap<Long, Pair<String, Long>>()        // id del mensaje → (destino, cuándo)
    override var listener: Transport.Listener? = null

    private fun post(f: (Transport.Listener) -> Unit) = exec.execute { listener?.let { l -> try { f(l) } catch (e: Exception) { e.printStackTrace() } } }

    fun missingPermissions(): List<String> =
        permissions().filter { ctx.checkSelfPermission(it) != PackageManager.PERMISSION_GRANTED }

    override fun problem(): Pair<String, String>? {
        val gms = GoogleApiAvailability.getInstance().isGooglePlayServicesAvailable(ctx)
        if (gms != ConnectionResult.SUCCESS) return Pair("gms",
            "Para jugar con otros móviles hace falta Google Play Services (no lo tienen, por ejemplo, los Huawei recientes). Puedes jugar en este móvil contra los bots.")
        if (missingPermissions().isNotEmpty()) return Pair("permission",
            "Para encontrar partidas cerca, Maggar.io necesita el permiso de «Dispositivos cercanos»" +
                (if (Build.VERSION.SDK_INT < 31) " (en tu versión de Android se llama «Ubicación»)." else "."))
        return null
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
            .addOnFailureListener { e -> describe(e).takeIf { it.isNotEmpty() }?.let { t -> post { it.onError(t) } } }
    }

    override fun stopAdvertising() = client.stopAdvertising()

    override fun startDiscovery() {
        client.startDiscovery(SERVICE_ID, discovery, DiscoveryOptions.Builder().setStrategy(STRATEGY).build())
            .addOnFailureListener { e -> describe(e).takeIf { it.isNotEmpty() }?.let { t -> post { it.onError(t) } } }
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

    override fun send(endpoint: String, frame: ByteArray, droppable: Boolean) {
        val now = System.nanoTime()
        synchronized(inFlight) {
            // Lo que lleva más de 3 s sin confirmarse se da por perdido (para no atascarse)
            inFlight.values.removeIf { now - it.second > 3_000_000_000L }
            if (droppable && inFlight.values.count { it.first == endpoint } >= MAX_IN_FLIGHT) return   // va atrasado: se salta esta vista
        }
        val p = Payload.fromBytes(frame)
        synchronized(inFlight) { inFlight[p.id] = Pair(endpoint, now) }
        client.sendPayload(endpoint, p).addOnFailureListener { synchronized(inFlight) { inFlight.remove(p.id) } }
    }

    override fun disconnect(endpoint: String) {
        client.disconnectFromEndpoint(endpoint)
        // Nearby no avisa de las desconexiones que pedimos nosotros
        post { it.onDisconnected(endpoint) }
    }

    override fun stopAll() = client.stopAllEndpoints()
}
