package io.maggar.engine

import java.io.ByteArrayOutputStream
import java.util.zip.Deflater
import java.util.zip.Inflater

/**
 * Cómo viajan los mensajes entre móviles: JSON, comprimido si es grande, y troceado si no cabe
 * en un mensaje de Nearby (32 KB).
 *   'J' + JSON
 *   'Z' + JSON comprimido (deflate)
 *   'C' + id (4 bytes) + trozo (2) + total (2) + datos  → al juntarlos sale un 'J' o un 'Z'
 */
object Wire {
    var maxFrame = 30_000                 // margen bajo los 32 KB de Nearby (las pruebas lo bajan)
    const val MAX_MESSAGE = 4 * 1024 * 1024
    private var nextId = 1

    fun encode(obj: Any?): List<ByteArray> {
        val raw = Json.stringify(obj).toByteArray(Charsets.UTF_8)
        val body = if (raw.size > 1024) byteArrayOf('Z'.code.toByte()) + deflate(raw) else byteArrayOf('J'.code.toByte()) + raw
        if (body.size <= maxFrame) return listOf(body)
        val chunk = maxFrame - 9
        val count = (body.size + chunk - 1) / chunk
        require(count < 65536) { "mensaje demasiado grande" }
        val id = synchronized(this) { nextId++ }
        return (0 until count).map { i ->
            val part = body.copyOfRange(i * chunk, minOf(body.size, (i + 1) * chunk))
            byteArrayOf('C'.code.toByte(), (id ushr 24).toByte(), (id ushr 16).toByte(), (id ushr 8).toByte(), id.toByte(),
                (i ushr 8).toByte(), i.toByte(), (count ushr 8).toByte(), count.toByte()) + part
        }
    }

    private fun deflate(b: ByteArray): ByteArray {
        val d = Deflater(1)
        d.setInput(b); d.finish()
        val out = ByteArrayOutputStream(b.size / 3 + 16)
        val buf = ByteArray(8192)
        while (!d.finished()) out.write(buf, 0, d.deflate(buf))
        d.end()
        return out.toByteArray()
    }

    private fun inflate(b: ByteArray, off: Int): ByteArray {
        val inf = Inflater()
        inf.setInput(b, off, b.size - off)
        val out = ByteArrayOutputStream(b.size * 4)
        val buf = ByteArray(8192)
        try {
            while (!inf.finished()) {
                val n = inf.inflate(buf)
                if (n == 0 && (inf.needsInput() || inf.needsDictionary())) break
                out.write(buf, 0, n)
                if (out.size() > MAX_MESSAGE) throw IllegalArgumentException("mensaje demasiado grande")
            }
        } finally { inf.end() }
        return out.toByteArray()
    }

    /** Junta los trozos de un mismo remitente. Devuelve el mensaje cuando está completo. */
    class Reader {
        private val parts = HashMap<Int, Array<ByteArray?>>()

        fun feed(frame: ByteArray): Map<String, Any?>? = try { read(frame) } catch (_: Exception) { null }

        private fun read(frame: ByteArray): Map<String, Any?>? {
            if (frame.isEmpty()) return null
            return when (frame[0].toInt().toChar()) {
                'J' -> parse(String(frame, 1, frame.size - 1, Charsets.UTF_8))
                'Z' -> parse(String(inflate(frame, 1), Charsets.UTF_8))
                'C' -> {
                    if (frame.size < 9) return null
                    fun u(i: Int) = frame[i].toInt() and 0xff
                    val id = (u(1) shl 24) or (u(2) shl 16) or (u(3) shl 8) or u(4)
                    val idx = (u(5) shl 8) or u(6)
                    val count = (u(7) shl 8) or u(8)
                    if (count == 0 || idx >= count || count.toLong() * maxFrame > MAX_MESSAGE * 2L) return null
                    if (parts.size > 8 && id !in parts) parts.clear()          // trozos perdidos: se olvidan
                    val arr = parts.getOrPut(id) { arrayOfNulls(count) }
                    if (arr.size != count) { parts.remove(id); return null }
                    arr[idx] = frame.copyOfRange(9, frame.size)
                    if (arr.any { it == null }) return null
                    parts.remove(id)
                    val all = ByteArrayOutputStream()
                    arr.forEach { all.write(it!!) }
                    val body = all.toByteArray()
                    if (body.isNotEmpty() && body[0].toInt().toChar() != 'C') read(body) else null
                }
                else -> null
            }
        }

        private fun parse(text: String): Map<String, Any?>? = try { Json.parse(text).asMap() } catch (_: Exception) { null }
    }
}

/** Lo que el juego necesita de la red. En el móvil es Nearby Connections; en las pruebas, una red simulada. */
interface Transport {
    interface Listener {
        /** Se ha visto una partida cerca: info es lo que anuncia (ver Advert). */
        fun onFound(endpoint: String, info: String)
        fun onLost(endpoint: String)
        fun onConnected(endpoint: String, incoming: Boolean)
        fun onConnectFailed(endpoint: String, reason: String)
        fun onDisconnected(endpoint: String)
        fun onMessage(endpoint: String, frame: ByteArray)
        /** fix: qué puede arreglarlo («retry», «permission», «location» = encender la ubicación). */
        fun onError(text: String, fix: String = "retry")
    }

    var listener: Listener?
    /** null si se puede usar; si no, (código, explicación). Código «permission» = falta un permiso. */
    fun problem(): Pair<String, String>?
    fun startAdvertising(name: String, info: String)
    fun stopAdvertising()
    fun startDiscovery()
    fun stopDiscovery()
    fun connect(name: String, endpoint: String)
    /**
     * droppable: se puede descartar si la conexión va atrasada (vistas, entradas, copias).
     * Devuelve false si se ha descartado (para reintentarlo luego si importa, p. ej. una división).
     */
    fun send(endpoint: String, frame: ByteArray, droppable: Boolean): Boolean
    fun disconnect(endpoint: String)
    fun stopAll()
}

/** Lo que anuncia el anfitrión: «M1|gid|clave(0/1)|nombre|anfitrión». */
data class Advert(val gid: String, val pw: Boolean, val name: String, val host: String) {
    fun encode() = "M1|$gid|${if (pw) 1 else 0}|${clean(name, 24)}|${clean(host, 15)}"

    companion object {
        private fun clean(s: String, n: Int) = s.replace('|', '/').take(n)
        fun parse(info: String): Advert? {
            val p = info.split('|')
            if (p.size < 5 || p[0] != "M1" || !p[1].matches(Regex("[0-9a-f]{8,32}"))) return null
            return Advert(p[1], p[2] == "1", p[3], p[4])
        }
    }
}
