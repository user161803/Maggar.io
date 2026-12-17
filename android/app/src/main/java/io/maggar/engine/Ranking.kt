package io.maggar.engine

import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * Ranking histórico (igual que ranking.py del ordenador, mismo JSON): dura entre sesiones.
 *  - la mejor marca se junta quedándose con la mayor;
 *  - los totales (comidos, segundos, vidas) los lleva cada equipo por separado y al juntar
 *    se queda el mayor de cada equipo; el total es la suma;
 *  - «reset» sube la generación: al juntar gana la generación más alta.
 * Solo cuentan las personas (no los bots).
 */
class Ranking(private val node: String) {
    companion object {
        const val MAX_PLAYERS = 300
        fun keyOf(name: String) = name.lowercase().split(Regex("\\s+")).filter { it.isNotEmpty() }.joinToString(" ").take(15)
        private fun nn(v: Any?): Long = maxOf(0L, v.asD()?.toLong() ?: 0L)
    }

    class Entry(var name: String, var best: Long = 0, var bestAt: String = "",
                val c: LinkedHashMap<String, LongArray> = LinkedHashMap())

    var gen = 0L
    val players = LinkedHashMap<String, Entry>()
    var dirty = false
    var stamp = 0L                      // sube con cada cambio (para saber si hay que repartirlo)

    private fun today() = SimpleDateFormat("yyyy-MM-dd", Locale.ROOT).format(Date())

    @Synchronized
    fun record(name: String, best: Long = 0, eaten: Long = 0, secs: Long = 0, lives: Long = 0) {
        val k = keyOf(name)
        if (k.isEmpty()) return
        val e = players.getOrPut(k) { Entry(name.take(15)) }
        if (best > e.best) { e.best = best; e.bestAt = today(); e.name = name.take(15) }
        if (eaten != 0L || secs != 0L || lives != 0L) {
            val c = e.c.getOrPut(node) { LongArray(3) }
            c[0] += eaten; c[1] += secs; c[2] += lives
        }
        dirty = true
        stamp++
    }

    @Synchronized
    fun export(): Map<String, Any?> = linkedMapOf("gen" to gen, "players" to players.mapValues { (_, e) ->
        linkedMapOf("name" to e.name, "best" to e.best, "best_at" to e.bestAt,
                    "c" to e.c.mapValues { it.value.toList() })
    })

    /** Junta otro ranking. Devuelve true si ha cambiado algo. */
    @Synchronized
    fun merge(other: Any?, markDirty: Boolean = true): Boolean {
        val o = other.asMap() ?: return false
        val ps = o["players"].asMap() ?: return false
        val g = nn(o["gen"])
        var changed = false
        if (g < gen) return false
        if (g > gen) { gen = g; players.clear(); changed = true }
        for ((k, v) in ps.entries.take(MAX_PLAYERS * 2)) {
            val e = v.asMap() ?: continue
            if (k.isEmpty() || keyOf(k) != k) continue
            val mine = players.getOrPut(k) { Entry(((e["name"] as? String) ?: k).take(15)) }
            val best = nn(e["best"])
            if (best > mine.best) {
                mine.best = best
                mine.bestAt = ((e["best_at"] as? String) ?: "").take(10)
                mine.name = ((e["name"] as? String) ?: k).take(15)
                changed = true
            }
            for ((nodeId, vals) in e["c"].asMap() ?: emptyMap()) {
                val l = vals.asList() ?: continue
                if (l.size != 3) continue
                val cur = mine.c.getOrPut(nodeId.take(32)) { LongArray(3) }
                for (i in 0 until 3) {
                    val x = nn(l[i])
                    if (x > cur[i]) { cur[i] = x; changed = true }
                }
            }
        }
        if (players.size > MAX_PLAYERS) {
            val keep = players.entries.sortedByDescending { it.value.best }.take(MAX_PLAYERS).map { it.key }.toSet()
            players.keys.retainAll(keep)
        }
        if (changed && markDirty) dirty = true
        if (changed) stamp++
        return changed
    }

    @Synchronized
    fun reset() { gen += 1; players.clear(); dirty = true; stamp++ }

    @Synchronized
    fun rows(n: Int = 10): List<Map<String, Any?>> = players.values.map { e ->
        val eaten = e.c.values.sumOf { it[0] }
        val secs = e.c.values.sumOf { it[1] }
        val lives = e.c.values.sumOf { it[2] }
        linkedMapOf<String, Any?>("name" to e.name, "best" to e.best, "best_at" to e.bestAt,
                                  "eaten" to eaten, "minutes" to secs / 60, "lives" to lives)
    }.sortedWith(compareByDescending<Map<String, Any?>> { it["best"] as Long }.thenByDescending { it["eaten"] as Long }).take(n)

    fun text(n: Int = 20): String {
        val rows = rows(n)
        if (rows.isEmpty()) return "The ranking is empty: nobody has played yet (or it was reset)."
        val sb = StringBuilder(String.format(java.util.Locale.ROOT, "%-3s %-16s %9s %6s %8s %5s  BEST ON", "#", "NAME", "BEST MASS", "EATEN", "PLAYED", "LIVES"))
        rows.forEachIndexed { i, r ->
            val m = r["minutes"] as Long
            val played = if (m >= 60) String.format(java.util.Locale.ROOT, "%dh%02d", m / 60, m % 60) else "$m min"
            sb.append('\n').append(String.format(java.util.Locale.ROOT, "%-3d %-16s %9d %6d %8s %5d  %s", i + 1, r["name"], r["best"], r["eaten"], played, r["lives"], r["best_at"]))
        }
        return sb.toString()
    }

    fun toJson(): String = Json.stringify(export())
}
