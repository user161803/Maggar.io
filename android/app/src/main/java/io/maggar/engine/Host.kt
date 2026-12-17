package io.maggar.engine

import java.math.BigInteger
import kotlin.math.max

/**
 * El «nodo» del móvil (fase 1): una partida en este mismo teléfono, con la misma API que la
 * ventana usa en el ordenador (lobby, create, join, update, specview, admin…). Cuando lleguen
 * las partidas por Bluetooth (fase 2), aquí se conectará la red.
 */
class Host(private val storage: Storage, val version: String, private val clock: () -> Double = { System.nanoTime() / 1e9 }) {
    interface Storage {
        fun read(name: String): String?
        fun write(name: String, text: String)
        fun rename(from: String, to: String)
    }

    companion object {
        const val BRAIN_FILE = "bots_brain.json"
        const val RANKING_FILE = "ranking.json"
        const val NODE_FILE = "node_id"
        const val SAVE_BRAIN_EVERY = 30.0
        const val SAVE_RANKING_EVERY = 10.0
        const val PHASE2 = "Las partidas entre varios móviles (por Bluetooth) llegarán en la próxima versión."
    }

    private class Config(val gid: String, val name: String, var adminSalt: String, var adminPub: String)

    private val lock = Any()
    var game: Game? = null
        private set
    private var config: Config? = null
    private var adminX: BigInteger? = null
    private val local = LinkedHashMap<String, String>()         // jugadores de este móvil: id → nombre
    private val kickedLocal = LinkedHashMap<String, String>()
    private var notice = ""
    private var noticeUntil = 0.0
    private var lastRank = 0.0
    private var lastBrainSave = 0.0
    private var lastRankSave = 0.0
    private var brainText: String? = storage.read(BRAIN_FILE)
    val nodeId: String = storage.read(NODE_FILE)?.trim()?.takeIf { it.matches(Regex("[0-9a-f]{16}")) }
        ?: AdminKey.newSalt().take(16).also { storage.write(NODE_FILE, it) }
    val ranking = Ranking(nodeId).also { r -> storage.read(RANKING_FILE)?.let { runCatching { r.merge(Json.parse(it), markDirty = false) } } }

    // ════════════ Bucle (lo llama un hilo 30 veces por segundo) ════════════
    fun tick() {
        var brainOut: String? = null
        var rankOut: String? = null
        synchronized(lock) {
            val g = game ?: return@synchronized
            g.tick()
            g.kicked.entries.removeIf { (pid, reason) -> if (pid in local) { kickedLocal[pid] = reason; local.remove(pid) }; true }
            val now = clock()
            if (now - lastRank >= 1.0) { lastRank = now; rankingTick(g) }
            if (now - lastBrainSave >= SAVE_BRAIN_EVERY) { lastBrainSave = now; brainOut = brainSnapshot(g) }
            if (now - lastRankSave >= SAVE_RANKING_EVERY && ranking.dirty) { lastRankSave = now; ranking.dirty = false; rankOut = ranking.toJson() }
        }
        brainOut?.let { storage.write(BRAIN_FILE, it) }
        rankOut?.let { storage.write(RANKING_FILE, it) }
    }

    private fun brainSnapshot(g: Game): String? {
        if (!g.brain.dirty) return null
        g.brain.dirty = false
        return g.brain.toJson().also { brainText = it }
    }

    /** Lo que han hecho las personas desde la última vez (como ranking_tick de node.py). */
    private fun rankingTick(g: Game) {
        val now = g.now
        val paused = g.pauseReason != null
        for (p in g.players.values) {
            if (p.bot) continue
            if (p.rkBorn != p.born) {
                p.rkBorn = p.born; p.rkEaten = 0; p.rkT = now; p.rkFrac = 0.0
                if (p.cells.isNotEmpty()) ranking.record(p.baseName, lives = 1)
            }
            if (g.isAway(p)) { p.rkT = now; continue }
            val eaten = max(0, p.eaten - p.rkEaten)
            p.rkEaten = p.eaten
            val frac = p.rkFrac + if (p.cells.isNotEmpty() && !paused) max(0.0, now - p.rkT) else 0.0
            val secs = frac.toLong()
            p.rkFrac = frac - secs; p.rkT = now
            ranking.record(p.baseName, best = p.maxMass.toLong(), eaten = eaten.toLong(), secs = secs)
        }
    }

    /** Guarda lo pendiente (al salir de la app). */
    fun flush() {
        var brainOut: String?
        var rankOut: String? = null
        synchronized(lock) {
            brainOut = game?.let { brainSnapshot(it) }
            if (ranking.dirty) { ranking.dirty = false; rankOut = ranking.toJson() }
        }
        brainOut?.let { storage.write(BRAIN_FILE, it) }
        rankOut?.let { storage.write(RANKING_FILE, it) }
    }

    private fun setNotice(text: String, seconds: Double) { notice = text; noticeUntil = clock() + seconds }
    private fun currentNotice() = if (clock() < noticeUntil) notice else ""

    // ════════════ Crear y salir ════════════
    fun createGame(name: String, adminPassword: String, ia: Int, classic: Int, seed: Long = System.nanoTime()) {
        val salt = AdminKey.newSalt()
        val x = AdminKey.privateKey(adminPassword, salt)          // tarda un poco: fuera del lock
        val g = Game(seed)
        brainText?.let { g.brain.load(it) }
        g.newWorld(ia, classic)
        synchronized(lock) {
            game?.let { old -> brainSnapshot(old)?.let { storage.write(BRAIN_FILE, it) } }
            game = g
            config = Config(AdminKey.newSalt(), name.trim().take(30).ifEmpty { "Partida" }, salt, AdminKey.publicKey(x))
            adminX = x
            local.clear(); kickedLocal.clear()
        }
    }

    fun leaveGame() {
        val out: String?
        synchronized(lock) {
            out = game?.let { brainSnapshot(it) }
            game = null; config = null; adminX = null
            local.clear(); kickedLocal.clear()
        }
        out?.let { storage.write(BRAIN_FILE, it) }
        flush()
    }

    // ════════════ Lo que pide la ventana ════════════
    fun ui(data: Map<String, Any?>): Map<String, Any?> = when (data["type"]) {
        "closing", "quit", "resume" -> mapOf("ok" to true)
        "app" -> mapOf("app" to "maggar", "proto" to 1)
        "info" -> mapOf("password" to false)
        "lobby" -> lobby()
        "create" -> create(data)
        "join" -> join(data)
        "leave" -> synchronized(lock) { (data["id"] as? String)?.let { local.remove(it); game?.players?.remove(it) }; mapOf("ok" to true) }
        "update" -> update(data)
        "specview" -> specview(data)
        "exitgame" -> { leaveGame(); mapOf("ok" to true) }
        "enter", "probe" -> mapOf("error" to "phase2", "reason" to PHASE2)
        "adminLogin" -> adminLogin(data["password"] as? String ?: "")
        "adminLogout" -> synchronized(lock) { adminX = null; mapOf("ok" to true) }
        "admin" -> mapOf("out" to adminRun(((data["line"] as? String) ?: "").take(500)))
        "restartUpdate" -> mapOf("error" to "no_update", "reason" to "No hay ninguna actualización preparada.")
        else -> mapOf("error" to "bad_request")
    }

    private fun lobby(): Map<String, Any?> = synchronized(lock) {
        val c = config
        linkedMapOf(
            "nick" to "Este móvil", "role" to if (c != null) "leader" else "idle",
            "game" to c?.let { linkedMapOf("gid" to it.gid, "name" to it.name, "host" to "este móvil", "machines" to 1, "leader" to true) },
            "games" to emptyList<Any>(), "admin" to (adminX != null), "notice" to currentNotice(),
            "address" to "", "version" to version, "mobile" to true,
            "ranking" to ranking.rows(10), "saved" to null,
            "mine" to local.map { (pid, name) -> linkedMapOf("id" to pid, "name" to name,
                "alive" to (game?.players?.get(pid)?.cells?.isNotEmpty() == true)) },
            "policy" to emptyMap<String, Any>(), "update" to null)
    }

    private fun create(data: Map<String, Any?>): Map<String, Any?> {
        val adminPw = data["adminPassword"] as? String ?: ""
        if (adminPw.length < 4) return mapOf("error" to "admin_password", "reason" to "La clave de administración necesita al menos 4 caracteres.")
        val ia = (data["ia"].asD() ?: 0.0).coerceIn(0.0, 50.0).toInt()
        val classic = (data["classic"].asD() ?: 0.0).coerceIn(0.0, 50.0).toInt()
        createGame(data["name"] as? String ?: "", adminPw, ia, classic)
        return mapOf("ok" to true)
    }

    private fun join(data: Map<String, Any?>): Map<String, Any?> = synchronized(lock) {
        val g = game ?: return@synchronized mapOf("error" to "no_host")
        val name = ((data["name"] as? String) ?: "").trim().take(15).ifEmpty { "Jugador" }
        g.banned[name.lowercase()]?.let { return@synchronized mapOf("error" to "banned", "reason" to it) }
        (data["id"] as? String)?.let { old -> if (old in local) { local.remove(old); g.players[old]?.takeIf { !it.bot }?.let { g.players.remove(it.id) } } }
        val color = (data["color"] as? String)?.takeIf { Game.HEX_COLOR.matches(it) } ?: g.randomColor()
        val p = g.createPlayer(g.uniqueName(name), color)
        p.baseName = name
        p.owner = "local"
        local[p.id] = p.name
        linkedMapOf("id" to p.id, "world" to g.world.toInt(), "name" to p.name)
    }

    private fun update(data: Map<String, Any?>): Map<String, Any?> = synchronized(lock) {
        val pid = data["id"] as? String
        kickedLocal.remove(pid)?.let { return@synchronized mapOf("error" to "kicked", "reason" to it) }
        val g = game ?: return@synchronized mapOf("error" to "no_game")
        val p = g.players[pid]
        if (pid == null || pid !in local || p == null) { local.remove(pid); return@synchronized mapOf("error" to "unknown_player") }
        p.lastSeen = g.now
        if (!p.alive) return@synchronized mapOf("dead" to p.death?.toMap())
        val vw = g.clamp(data["vw"].asD() ?: 1200.0, 200.0, 4000.0)
        val vh = g.clamp(data["vh"].asD() ?: 800.0, 200.0, 4000.0)
        if (g.pauseReason == null) {
            val tx = data["tx"].asD(); val ty = data["ty"].asD()
            if (tx != null && ty != null) { p.tx = g.clamp(tx, -500.0, g.world + 500); p.ty = g.clamp(ty, -500.0, g.world + 500) }
            val split = g.clamp(data["split"].asD() ?: 0.0, 0.0, 4.0).toInt()
            p.splitReq = minOf(4, p.splitReq + split)
            p.eject = data["eject"] == true
        } else {
            p.eject = false
        }
        g.buildState(p, vw, vh).also {
            it["host"] = "este móvil"; it["net"] = null; it["reconnecting"] = false
            it["notice"] = currentNotice(); it["id"] = pid
        }
    }

    private fun specview(data: Map<String, Any?>): Map<String, Any?> = synchronized(lock) {
        val g = game ?: return@synchronized mapOf("error" to "no_game")
        val vw = g.clamp(data["vw"].asD() ?: 1200.0, 200.0, 4000.0)
        val vh = g.clamp(data["vh"].asD() ?: 800.0, 200.0, 4000.0)
        g.buildSpectatorView(data["follow"] as? String, data["overview"] == true, vw, vh).also {
            it["host"] = "este móvil"; it["net"] = null; it["reconnecting"] = false; it["notice"] = currentNotice()
        }
    }

    // ════════════ Administración ════════════
    private fun adminLogin(password: String): Map<String, Any?> {
        val c = synchronized(lock) { config } ?: return mapOf("error" to "admin", "reason" to "No estás en ninguna partida.")
        val x = AdminKey.privateKey(password, c.adminSalt)
        if (AdminKey.publicKey(x) != c.adminPub) return mapOf("error" to "admin", "reason" to "Clave de administración incorrecta.")
        synchronized(lock) { if (config === c) adminX = x }
        return mapOf("ok" to true)
    }

    fun adminRun(line: String): String {
        val l = line.trim()
        if (l.isEmpty()) return ""
        val cmd = l.split(Regex("\\s+"))[0].lowercase()
        if (cmd == "help" || cmd == "?") return Admin.HELP
        val (c, x) = synchronized(lock) { Pair(config, adminX) }
        if (c == null) return "You're not in a game."
        if (x == null) return "Locked: log in with the admin password first."
        if (cmd == "adminpass") {
            val new = l.substring(cmd.length).trim()
            if (new.length < 4) return "Usage: adminpass <new password> (at least 4 characters)."
            val salt = AdminKey.newSalt()
            val nx = AdminKey.privateKey(new, salt)
            synchronized(lock) {
                if (config !== c) return "You're not in a game."
                c.adminSalt = salt; c.adminPub = AdminKey.publicKey(nx); adminX = nx
            }
            return "Admin password changed for everyone."
        }
        return synchronized(lock) {
            val g = game ?: return@synchronized "You're not in a game."
            Admin(g, hooks(g)).run(l)
        }
    }

    private fun hooks(g: Game) = object : Admin.Hooks {
        override fun saveBrain(): String {
            val text = g.brain.toJson()
            g.brain.dirty = false
            brainText = text
            storage.write(BRAIN_FILE, text)
            return "Saved to $BRAIN_FILE."
        }
        override fun resetBrain(): String {
            if (storage.read(BRAIN_FILE) != null) storage.rename(BRAIN_FILE, "$BRAIN_FILE.bak")
            g.brain.reset()
            brainText = null
            for (p in g.players.values) if (p.bot && p.kind == "neural") { p.genome = g.brain.assign(); p.evaluated = true }
            return "Bot brains reset. The old file was kept as bots_brain.json.bak."
        }
        override fun notice(text: String) = setNotice("📢 " + text.take(300), 15.0)
        override fun rankingText() = ranking.text(20)
        override fun changeAdminPassword(newPassword: String) = "Use adminpass from the admin console."
    }
}
