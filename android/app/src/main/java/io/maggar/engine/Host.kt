package io.maggar.engine

import java.math.BigInteger
import java.util.Timer
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlin.concurrent.schedule
import kotlin.math.max

/**
 * El «nodo» del móvil: responde a la ventana con la misma API que el nodo de la app de Linux
 * (lobby, create, enter, join, update, specview, admin…) y, si hay red, juega con otros móviles.
 *
 *  - Anfitrión («leader»): corre la partida, se anuncia por Bluetooth y manda a cada móvil lo que
 *    ven sus jugadores. Cada segundo les manda también el estado entero («snap»).
 *  - Invitado («follower»): manda lo que hace su jugador y pinta lo que le llega.
 *  - Relevo: si el anfitrión se va o se pierde, el siguiente móvil de la lista continúa la partida
 *    con el último estado y los demás se reconectan a él («connecting» mientras tanto).
 */
class Host(
    private val storage: Storage,
    val version: String,
    val nick: String = "Este móvil",
    private val transport: Transport? = null,
    private val clock: () -> Double = { System.nanoTime() / 1e9 },
    private val askPermissions: (fix: String) -> Unit = {},
) : Transport.Listener {
    interface Storage {
        fun read(name: String): String?
        fun write(name: String, text: String)
        fun rename(from: String, to: String)
    }

    companion object {
        const val BRAIN_FILE = "bots_brain.json"
        const val RANKING_FILE = "ranking.json"
        const val NODE_FILE = "node_id"
        const val PROTO = 1
        const val SAVE_BRAIN_EVERY = 30.0
        const val SAVE_RANKING_EVERY = 10.0
        const val MAX_PEERS = 7                 // Nearby (estrella) admite pocos móviles a la vez
        const val MAX_PLAYERS_PER_PEER = 4
        const val VIEW_EVERY = 2                // vistas a 15 por segundo (la ventana interpola)
        const val SNAP_EVERY = 2.0              // copia (ligera) de la partida para el relevo
        const val INPUT_EVERY = 1.0 / 15        // el invitado manda su dirección como mucho 15 veces/s
        const val SPEC_EVERY = 0.5
        const val RANK_EVERY = 10.0
        const val ENTER_TIMEOUT = 25.0
        const val AWAY_ON_DROP = 20.0           // si se corta un móvil, sus jugadores le esperan esto
        const val AWAY_BACKGROUND = 180.0       // app en segundo plano
        const val FAILOVER_STEP = 8.0           // el 2.º de la lista espera esto antes de hacerse anfitrión…
        const val MAX_LOGIN_FAILS = 5
        const val LOGIN_LOCK = 30.0
    }

    private class Config(val gid: String, val name: String, var adminSalt: String, var adminPub: String,
                         val joinSalt: String?, val joinKey: String?) {
        fun toMap() = linkedMapOf("gid" to gid, "name" to name, "admin_salt" to adminSalt, "admin_pub" to adminPub,
                                  "join_salt" to joinSalt, "join_key" to joinKey)
        companion object {
            fun from(m: Map<String, Any?>?): Config? {
                m ?: return null
                return Config(m["gid"] as? String ?: return null, m["name"] as? String ?: "Partida",
                              m["admin_salt"] as? String ?: return null, m["admin_pub"] as? String ?: return null,
                              m["join_salt"] as? String, m["join_key"] as? String)
            }
        }
    }

    private data class Member(val node: String, val nick: String, val order: Int) {
        fun toMap() = linkedMapOf("node" to node, "nick" to nick, "order" to order)
    }

    private class Peer(val endpoint: String, val nonce: String) {
        var ok = false
        var node = ""
        var nick = "?"
        val adminNonces = HashMap<String, Double>()
        val kicked = LinkedHashMap<String, String>()
    }

    private class Found(val endpoint: String, val ad: Advert, val seen: Double)
    private class Enter(val gid: String, val password: String, val endpoint: String, val started: Double) {
        var result: Map<String, Any?>? = null
    }
    private class Failover(val gid: String, val started: Double, val rank: Int, val oldLeader: String) {
        var connecting: String? = null
    }
    private class Spec(val sid: String, val follow: String?, val overview: Boolean, val vw: Double, val vh: Double, val seen: Double)
    private class Pending { val latch = CountDownLatch(1); @Volatile var result: Map<String, Any?>? = null }

    private val lock = Any()
    private val timer = Timer("maggar-host", true)

    // ───── Estado común ─────
    @Volatile var role = "idle"                 // idle | leader | follower | connecting
        private set
    var game: Game? = null
        private set
    private var config: Config? = null
    private var adminX: BigInteger? = null
    private var foreground = true
    private val local = LinkedHashMap<String, String>()           // jugadores de este móvil: id → nombre
    private val kickedLocal = LinkedHashMap<String, String>()
    private var notice = ""
    private var noticeUntil = 0.0
    private var members = ArrayList<Member>()
    private var myOrder = 0
    private var epoch = 0
    private val readers = HashMap<String, Wire.Reader>()
    private var netError = ""
    private var netFix = "retry"
    private var netErrorAt = 0.0

    // ───── Anfitrión ─────
    private val peers = LinkedHashMap<String, Peer>()             // endpoint → móvil
    private var nextOrder = 1
    private var prevOrders = HashMap<String, Int>()
    private val viewports = HashMap<String, Pair<Double, Double>>()
    private val specs = HashMap<Pair<String, String>, Spec>()     // (endpoint, sid) → espectador
    private val failedJoins = HashMap<String, Pair<Int, Double>>()
    private var tickCount = 0L
    private var lastSnapAt = 0.0
    private var snapHumans = ""          // jugadores humanos en la última copia: si cambian, copia nueva ya
    private var lastRankAt = 0.0
    private var rankSentStamp = -1L

    // ───── Invitado ─────
    private var leaderEp: String? = null
    private var leaderNode = ""
    private var leaderNick = ""
    private val views = HashMap<String, Map<String, Any?>>()
    private val viewTime = HashMap<String, Double>()
    private var lastSnap: Map<String, Any?>? = null
    private val pending = HashMap<Int, Pending>()
    private var nextRid = 1
    private var pingMs: Int? = null
    private var lastPing = 0.0
    private var awaySent = false
    /** Lo último que este móvil ha mandado al anfitrión por cada jugador suyo (para no saturar el Bluetooth). */
    private class Sent(var split: Int = 0, var eject: Boolean = false, var at: Double = -1e9)
    private val sentInput = HashMap<String, Sent>()
    private val sentSpec = HashMap<String, Triple<Any?, Boolean, Double>>()

    // ───── Buscar y entrar ─────
    private val found = LinkedHashMap<String, Found>()           // gid → partida vista
    private var discovering = false
    private var lastDiscoveryTry = -1e9
    private var enter: Enter? = null
    private var failover: Failover? = null

    // ───── Guardado ─────
    private var lastRank = 0.0
    private var lastBrainSave = 0.0
    private var lastRankSave = 0.0
    private var brainText: String? = storage.read(BRAIN_FILE)
    val nodeId: String = storage.read(NODE_FILE)?.trim()?.takeIf { it.matches(Regex("[0-9a-f]{16}")) }
        ?: AdminKey.newSalt().take(16).also { storage.write(NODE_FILE, it) }
    val ranking = Ranking(nodeId).also { r -> storage.read(RANKING_FILE)?.let { runCatching { r.merge(Json.parse(it), markDirty = false) } } }

    init { transport?.listener = this }

    private fun later(seconds: Double, f: () -> Unit) { timer.schedule((seconds * 1000).toLong()) { try { f() } catch (_: Exception) {} } }

    /** Cuántas veces se ha conectado cada móvil: un corte programado solo vale para su conexión. */
    private val connGen = HashMap<String, Int>()
    /** Conexiones abiertas. Al cortar una nosotros, sale de aquí al momento. */
    private val connected = HashSet<String>()

    /**
     * Corta la conexión con ep. El aviso de «desconectado» que llegará luego se ignora: si mientras
     * tanto el mismo móvil vuelve a conectarse (p. ej. tras equivocarse de clave), ese aviso viejo
     * no debe tumbar la conexión nueva.
     */
    private fun drop(ep: String) {
        connected.remove(ep)
        transport?.disconnect(ep)
    }

    /**
     * Corta la conexión con ep dentro de un rato (para que antes llegue el último mensaje). Si en ese
     * rato el mismo móvil se ha vuelto a conectar (p. ej. tras equivocarse de clave), no se corta la
     * conexión nueva: eso le hacía creer que el anfitrión había desaparecido y partía la partida.
     */
    private fun disconnectLater(ep: String, seconds: Double) {
        val gen = synchronized(lock) { connGen[ep] ?: 0 }
        later(seconds) { synchronized(lock) { if ((connGen[ep] ?: 0) == gen) drop(ep) } }
    }

    private fun send(ep: String, msg: Map<String, Any?>, droppable: Boolean = false): Boolean {
        val t = transport ?: return false
        val frames = Wire.encode(msg)
        var ok = true
        for (f in frames) ok = t.send(ep, f, droppable && frames.size == 1) && ok
        return ok
    }

    private fun sendFrames(ep: String, frames: List<ByteArray>, droppable: Boolean) {
        val t = transport ?: return
        for (f in frames) t.send(ep, f, droppable && frames.size == 1)
    }

    private fun setNotice(text: String, seconds: Double) { notice = text; noticeUntil = clock() + seconds }
    private fun currentNotice() = if (clock() < noticeUntil) notice else ""

    // ════════════ Bucle (lo llama un hilo 30 veces por segundo) ════════════
    fun tick() {
        var brainOut: String? = null
        var rankOut: String? = null
        synchronized(lock) {
            tickCount++
            val now = clock()
            manageDiscovery(now)
            enter?.let { e ->
                if (e.result == null && now - e.started > ENTER_TIMEOUT) {
                    e.result = mapOf("error" to "timeout", "reason" to "No se ha podido conectar con la partida. Acércate al otro móvil y prueba otra vez.")
                    drop(e.endpoint)
                }
            }
            when (role) {
                "leader" -> leaderTick(now)
                "follower" -> followerTick(now)
                "connecting" -> failoverTick(now)
            }
            val g = game
            if (g != null && now - lastBrainSave >= SAVE_BRAIN_EVERY) { lastBrainSave = now; brainOut = brainSnapshot(g) }
            if (now - lastRankSave >= SAVE_RANKING_EVERY && ranking.dirty) { lastRankSave = now; ranking.dirty = false; rankOut = ranking.toJson() }
        }
        brainOut?.let { storage.write(BRAIN_FILE, it) }
        rankOut?.let { storage.write(RANKING_FILE, it) }
    }

    private fun manageDiscovery(now: Double) {
        val t = transport ?: return
        val want = (role == "idle" && enter == null && foreground) || (role == "connecting" && failover != null)
        if (want && !discovering) {
            if (t.problem() != null || now - lastDiscoveryTry < 5.0) return
            lastDiscoveryTry = now
            discovering = true
            t.startDiscovery()
        } else if (!want && discovering) {
            discovering = false
            t.stopDiscovery()
            found.clear()
        }
    }

    private fun leaderTick(now: Double) {
        val g = game ?: return
        val anyPeer = peers.values.any { it.ok }
        if (foreground || anyPeer) g.tick()
        // Expulsados: a quien sea de este móvil se le dice en su próxima petición; a los demás, a su móvil
        if (g.kicked.isNotEmpty()) {
            // (el jugador ya no está en la partida: se avisa a todos los móviles y cada uno mira si es suyo)
            for ((pid, reason) in g.kicked) {
                if (pid in local) { kickedLocal[pid] = reason; local.remove(pid) }
                else peers.values.filter { it.ok }.forEach { it.kicked[pid] = reason }
            }
            g.kicked.clear()
        }
        if (now - lastRank >= 1.0) { lastRank = now; rankingTick(g) }
        if (!anyPeer) return
        // Vistas para cada móvil
        if (tickCount % VIEW_EVERY == 0L) {
            specs.entries.removeIf { now - it.value.seen > 3.0 }
            for (peer in peers.values) {
                if (!peer.ok) continue
                val v = LinkedHashMap<String, Any?>()
                for (p in g.players.values) {
                    if (p.bot || p.owner != peer.node) continue
                    val (vw, vh) = viewports[p.id] ?: Pair(1200.0, 800.0)
                    v[p.id] = if (p.alive) g.buildState(p, vw, vh) else mapOf("dead" to p.death?.toMap())
                }
                for ((key, sp) in specs) if (key.first == peer.endpoint) v["spec:" + sp.sid] = g.buildSpectatorView(sp.follow, sp.overview, sp.vw, sp.vh)
                send(peer.endpoint, mapOf("t" to "views", "v" to v), droppable = true)
                if (peer.kicked.isNotEmpty()) {
                    send(peer.endpoint, mapOf("t" to "kicked", "pids" to LinkedHashMap(peer.kicked)))
                    peer.kicked.clear()
                }
            }
        }
        // Estado entero, por si hay que tomar el relevo
        val humans = g.players.values.filter { !it.bot }.map { it.id }.sorted().joinToString(",")
        if (now - lastSnapAt >= SNAP_EVERY || humans != snapHumans) {
            lastSnapAt = now
            snapHumans = humans
            val frames = Wire.encode(snapMsg(g))
            for (peer in peers.values) if (peer.ok) sendFrames(peer.endpoint, frames, droppable = true)
        }
        if (now - lastRankAt >= RANK_EVERY && ranking.stamp != rankSentStamp) {
            lastRankAt = now
            rankSentStamp = ranking.stamp
            val frames = Wire.encode(mapOf("t" to "rank", "data" to ranking.export()))
            for (peer in peers.values) if (peer.ok) sendFrames(peer.endpoint, frames, droppable = false)
        }
    }

    private fun snapMsg(g: Game) = linkedMapOf("t" to "snap", "epoch" to epoch, "config" to config?.toMap(),
        "members" to allMembers().map { it.toMap() }, "leader" to nodeId, "state" to g.snapshot(light = true))

    private fun allMembers(): List<Member> =
        if (role == "leader") listOf(Member(nodeId, nick, myOrder)) + peers.values.filter { it.ok }.map { Member(it.node, it.nick, prevOrders[it.node] ?: 0) }
        else members

    private fun followerTick(now: Double) {
        val ep = leaderEp ?: return
        if (now - lastPing >= 1.0) {
            lastPing = now
            send(ep, mapOf("t" to "ping", "ts" to now), droppable = true)
        }
        if (!foreground && !awaySent) { awaySent = true; send(ep, mapOf("t" to "away", "secs" to AWAY_BACKGROUND)) }
    }

    private fun failoverTick(now: Double) {
        val f = failover ?: return
        val waited = now - f.started
        if (f.connecting == null && waited > f.rank * FAILOVER_STEP) {
            // Nadie ha tomado el relevo antes que yo: lo tomo yo
            val snap = lastSnap
            if (snap != null) { becomeLeader(snap, f.oldLeader); return }
        }
        if (waited > f.rank * FAILOVER_STEP + 20.0) lostGame("Se ha perdido la partida: no ha aparecido ningún móvil que la continúe.")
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

    /** La app pasa a segundo plano o vuelve. */
    fun setForeground(fg: Boolean) = synchronized(lock) {
        if (foreground == fg) return@synchronized
        foreground = fg
        if (!fg) {
            game?.let { g -> if (role == "leader") for (pid in local.keys) g.players[pid]?.let { g.setAway(it, AWAY_BACKGROUND) } }
        } else {
            awaySent = false
        }
    }

    /** ¿Puede jugar con otros móviles? (hay red y permisos) */
    fun networked(): Boolean = transport?.problem() == null && transport != null

    /** Han cambiado los permisos o el Bluetooth: se vuelve a intentar buscar en seguida. */
    fun netChanged() = synchronized(lock) { lastDiscoveryTry = -1e9; netError = "" }

    // ════════════ Crear, entrar y salir ════════════
    fun createGame(name: String, adminPassword: String, ia: Int, classic: Int, joinPassword: String = "", seed: Long = System.nanoTime()) {
        val salt = AdminKey.newSalt()
        val x = AdminKey.privateKey(adminPassword, salt)          // tarda un poco: fuera del lock
        val joinSalt = if (joinPassword.isNotEmpty()) AdminKey.newSalt() else null
        val joinKey = joinSalt?.let { AdminKey.joinKey(joinPassword, it) }
        val g = Game(seed)
        brainText?.let { g.brain.load(it) }
        g.newWorld(ia, classic)
        synchronized(lock) {
            game?.let { old -> brainSnapshot(old)?.let { storage.write(BRAIN_FILE, it) } }
            game = g
            config = Config(AdminKey.newSalt().take(16), name.trim().take(30).ifEmpty { "Partida de $nick" }, salt, AdminKey.publicKey(x), joinSalt, joinKey)
            adminX = x
            role = "leader"
            epoch = 1; myOrder = 0; nextOrder = 1; prevOrders = HashMap()
            local.clear(); kickedLocal.clear(); peers.clear(); specs.clear(); members = arrayListOf()
            startAdvertising()
        }
    }

    private fun startAdvertising() {
        val c = config ?: return
        val t = transport ?: return
        if (t.problem() != null) return
        t.startAdvertising(nick, Advert(c.gid, c.joinKey != null, c.name, nick).encode())
    }

    fun leaveGame() {
        var out: String?
        synchronized(lock) {
            val t = transport
            when (role) {
                "leader" -> {
                    val g = game
                    val ok = peers.values.filter { it.ok }
                    if (g != null && ok.isNotEmpty()) {
                        // Antes de irse, deja el estado más reciente para que otro móvil siga
                        val frames = Wire.encode(snapMsg(g))
                        val bye = Wire.encode(mapOf("t" to "bye", "handover" to true))
                        for (p in ok) { sendFrames(p.endpoint, frames, false); sendFrames(p.endpoint, bye, false) }
                    }
                    t?.stopAdvertising()
                    val eps = peers.keys.toList()
                    eps.forEach { disconnectLater(it, 0.8) }
                }
                "follower", "connecting" -> {
                    leaderEp?.let { ep -> send(ep, mapOf("t" to "bye")); disconnectLater(ep, 0.5) }
                    failover?.connecting?.let { drop(it) }
                }
            }
            out = game?.let { brainSnapshot(it) }
            resetToIdle()
        }
        out?.let { storage.write(BRAIN_FILE, it) }
        flush()
    }

    private fun resetToIdle() {
        failPending()
        game = null; config = null; adminX = null; role = "idle"
        local.clear(); kickedLocal.clear(); peers.clear(); specs.clear(); members = arrayListOf()
        views.clear(); viewTime.clear(); sentInput.clear(); sentSpec.clear(); lastSnap = null; leaderEp = null; leaderNode = ""; leaderNick = ""
        failover = null; pingMs = null; readers.clear()
    }

    private fun lostGame(reason: String) {
        failover?.connecting?.let { drop(it) }
        leaderEp?.let { drop(it) }
        resetToIdle()
        setNotice(reason, 15.0)
    }

    private fun failPending() {
        for (p in pending.values) { p.result = mapOf("error" to "host_changed"); p.latch.countDown() }
        pending.clear()
    }

    // ════════════ Relevo ════════════
    private fun leaderGone(handover: Boolean) {
        val snap = lastSnap
        val old = leaderNode
        leaderEp = null
        failPending()
        if (snap == null || config == null) { lostGame("Se ha perdido la conexión con la partida."); return }
        val candidates = members.filter { it.node != old }.sortedBy { it.order }
        val rank = candidates.indexOfFirst { it.node == nodeId }.let { if (it < 0) candidates.size else it }
        if (rank == 0) { becomeLeader(snap, old); return }
        role = "connecting"
        failover = Failover(config!!.gid, clock(), rank, old)
        lastDiscoveryTry = -1e9
        setNotice(if (handover) "El anfitrión ha salido: buscando el móvil que sigue la partida…" else "Se ha perdido el anfitrión: buscando quién sigue la partida…", 10.0)
    }

    private fun becomeLeader(snap: Map<String, Any?>, oldLeader: String) {
        val g = Game()
        brainText?.let { g.brain.load(it) }
        g.restore(snap["state"].asMap() ?: emptyMap())
        // Los jugadores del anfitrión que se ha ido desaparecen; los de los demás móviles les esperan
        g.players.values.removeIf { !it.bot && it.owner == oldLeader }
        for (p in g.players.values) if (!p.bot && p.owner != nodeId) g.setAway(p, AWAY_ON_DROP)
        for (pid in local.keys.toList()) if (pid !in g.players) local.remove(pid)
        prevOrders = HashMap(members.associate { it.node to it.order })
        nextOrder = (members.maxOfOrNull { it.order } ?: 0) + 1
        myOrder = prevOrders[nodeId] ?: 0
        game = g
        role = "leader"
        epoch++
        failover?.connecting?.let { drop(it) }
        failover = null
        peers.clear(); specs.clear(); readers.clear()
        views.clear(); viewTime.clear()
        lastSnapAt = 0.0
        startAdvertising()
        setNotice("Ahora este móvil es el anfitrión de la partida.", 8.0)
    }

    // ════════════ Red: lo que avisa el transporte ════════════
    override fun onFound(endpoint: String, info: String) = synchronized(lock) {
        val ad = Advert.parse(info) ?: return@synchronized
        found[ad.gid] = Found(endpoint, ad, clock())
        val f = failover
        if (role == "connecting" && f != null && f.connecting == null && ad.gid == f.gid) {
            f.connecting = endpoint
            transport?.connect(nick, endpoint)
        }
    }

    override fun onLost(endpoint: String) = synchronized(lock) { found.values.removeIf { it.endpoint == endpoint }; Unit }

    override fun onError(text: String, fix: String) = synchronized(lock) {
        netError = text; netFix = fix; netErrorAt = clock()
        discovering = false
    }

    override fun onConnected(endpoint: String, incoming: Boolean) = synchronized(lock) {
        connGen[endpoint] = (connGen[endpoint] ?: 0) + 1
        connected.add(endpoint)
        readers[endpoint] = Wire.Reader()
        if (!incoming) return@synchronized               // salimos nosotros: esperamos el reto del anfitrión
        if (role != "leader" || config == null) { drop(endpoint); return@synchronized }
        if (peers.size >= MAX_PEERS) {
            send(endpoint, mapOf("t" to "refused", "error" to "full", "reason" to "La partida está llena (como mucho ${MAX_PEERS + 1} móviles)."))
            disconnectLater(endpoint, 1.0)
            return@synchronized
        }
        val nonce = AdminKey.newSalt()
        peers[endpoint] = Peer(endpoint, nonce)
        send(endpoint, mapOf("t" to "chal", "nonce" to nonce, "gid" to config!!.gid, "salt" to config!!.joinSalt, "proto" to PROTO))
    }

    override fun onConnectFailed(endpoint: String, reason: String) = synchronized(lock) {
        val e = enter
        if (e != null && e.endpoint == endpoint && e.result == null) {
            e.result = mapOf("error" to "connect", "reason" to "No se ha podido conectar: $reason")
        }
        val f = failover
        if (f != null && f.connecting == endpoint) f.connecting = null      // se reintentará al volver a verla
    }

    override fun onDisconnected(endpoint: String) = synchronized(lock) {
        readers.remove(endpoint)
        if (!connected.remove(endpoint)) return@synchronized     // ya la habíamos cortado nosotros
        when (role) {
            "leader" -> {
                val peer = peers.remove(endpoint) ?: return@synchronized
                specs.keys.removeIf { it.first == endpoint }
                if (peer.ok) {
                    game?.let { g -> for (p in g.players.values) if (!p.bot && p.owner == peer.node && !g.isAway(p)) g.setAway(p, AWAY_ON_DROP) }
                }
            }
            "follower" -> if (endpoint == leaderEp) leaderGone(handover = false)
            "connecting" -> failover?.let { if (it.connecting == endpoint) it.connecting = null }
            else -> {
                val e = enter
                if (e != null && e.endpoint == endpoint && e.result == null)
                    e.result = mapOf("error" to "connect", "reason" to "Se ha cortado la conexión con la partida.")
            }
        }
    }

    override fun onMessage(endpoint: String, frame: ByteArray) {
        var chal: Map<String, Any?>? = null
        synchronized(lock) {
            val msg = (readers.getOrPut(endpoint) { Wire.Reader() }).let { r -> try { r.feed(frame) } catch (_: Exception) { null } } ?: return
            if (msg["t"] == "chal") chal = msg
            else if (role == "leader") onLeaderMsg(endpoint, msg)
            else onFollowerMsg(endpoint, msg)
        }
        chal?.let { answerChallenge(endpoint, it) }
    }

    // ───── Invitado: responder al reto del anfitrión (fuera del lock: la clave tarda un poco) ─────
    private fun answerChallenge(endpoint: String, msg: Map<String, Any?>) {
        val nonce = msg["nonce"] as? String ?: return
        val salt = msg["salt"] as? String
        var key: String? = null
        var password: String? = null
        var resume: List<String> = emptyList()
        var isFailover = false
        synchronized(lock) {
            val e = enter
            val f = failover
            when {
                e != null && e.endpoint == endpoint && e.result == null -> password = e.password
                f != null && f.connecting == endpoint -> { key = config?.joinKey; resume = local.keys.toList(); isFailover = true }
                else -> { drop(endpoint); return }
            }
            if ((msg["proto"].asI() ?: 0) != PROTO) {
                e?.result = mapOf("error" to "version", "reason" to "Ese móvil tiene otra versión de Maggar.io. Actualizad los dos a la misma.")
                drop(endpoint)
                return
            }
        }
        if (salt != null && key == null) key = password?.let { if (it.isEmpty()) null else AdminKey.joinKey(it, salt) }
        val proof = if (salt != null) key?.let { AdminKey.joinProof(it, nonce) } else null
        send(endpoint, linkedMapOf("t" to "hello", "proto" to PROTO, "version" to version, "node" to nodeId, "nick" to nick,
            "gid" to msg["gid"], "proof" to proof, "resume" to resume, "failover" to isFailover))
    }

    // ───── Invitado: lo que manda el anfitrión ─────
    private fun onFollowerMsg(ep: String, msg: Map<String, Any?>) {
        when (msg["t"]) {
            "welcome" -> {
                val c = Config.from(msg["config"].asMap()) ?: return
                val e = enter
                val f = failover
                if (e != null && e.endpoint == ep) {
                    e.result = mapOf("ok" to true)
                    enter = null
                    config = c
                    local.clear(); kickedLocal.clear(); views.clear(); viewTime.clear()
                } else if (f != null && f.connecting == ep && config?.gid == c.gid) {
                    failover = null
                    val resumed = msg["resumed"].asList()?.mapNotNull { it as? String }?.toSet() ?: emptySet()
                    local.keys.retainAll(resumed)
                    config = c
                    setNotice("Partida recuperada: ahora el anfitrión es ${msg["nick"] ?: "otro móvil"}.", 6.0)
                } else { drop(ep); return }
                role = "follower"
                leaderEp = ep
                leaderNode = msg["node"] as? String ?: ""
                leaderNick = msg["nick"] as? String ?: "?"
                epoch = msg["epoch"].asI() ?: 1
                members = ArrayList(msg["members"].asList()?.mapNotNull { memberFrom(it) } ?: emptyList())
                awaySent = false
                lastPing = 0.0
                send(ep, mapOf("t" to "rank", "data" to ranking.export()))
            }
            "refused" -> {
                val e = enter
                if (e != null && e.endpoint == ep) e.result = msg.filterKeys { it != "t" }
                else if (failover?.connecting == ep) lostGame(msg["reason"] as? String ?: "El nuevo anfitrión no te ha dejado volver.")
                drop(ep)
            }
            else -> {
                if (ep != leaderEp) return
                when (msg["t"]) {
                    "views" -> {
                        val now = clock()
                        msg["v"].asMap()?.forEach { (k, v) -> v.asMap()?.let { views[k] = it; viewTime[k] = now } }
                    }
                    "kicked" -> msg["pids"].asMap()?.forEach { (pid, reason) ->
                        if (pid in local) { local.remove(pid); kickedLocal[pid] = reason.toString() }
                    }
                    "snap" -> {
                        lastSnap = msg
                        Config.from(msg["config"].asMap())?.let { c -> if (c.gid == config?.gid) config = c }
                        msg["members"].asList()?.let { l -> members = ArrayList(l.mapNotNull { memberFrom(it) }) }
                        epoch = msg["epoch"].asI() ?: epoch
                    }
                    "notice" -> setNotice(msg["text"] as? String ?: "", 15.0)
                    "rank" -> ranking.merge(msg["data"])
                    "pong" -> msg["ts"].asD()?.let { pingMs = ((clock() - it) * 1000).toInt().coerceAtLeast(1) }
                    "re" -> msg["rid"].asI()?.let { rid -> pending.remove(rid)?.let { it.result = msg; it.latch.countDown() } }
                    "bye" -> leaderGone(handover = msg["handover"] == true)
                }
            }
        }
    }

    private fun memberFrom(v: Any?): Member? {
        val m = v.asMap() ?: return null
        return Member(m["node"] as? String ?: return null, m["nick"] as? String ?: "?", m["order"].asI() ?: 99)
    }

    // ───── Anfitrión: lo que mandan los móviles ─────
    private fun onLeaderMsg(ep: String, msg: Map<String, Any?>) {
        val peer = peers[ep] ?: return
        val g = game ?: return
        val c = config ?: return
        val now = clock()
        if (msg["t"] == "hello") { hello(peer, msg, g, c, now); return }
        if (!peer.ok) return
        fun reply(extra: Map<String, Any?>) = send(ep, LinkedHashMap<String, Any?>(extra).also { it["t"] = "re"; it["rid"] = msg["rid"] })
        when (msg["t"]) {
            "in" -> {
                val p = g.players[msg["pid"] as? String] ?: return
                if (p.bot || p.owner != peer.node) return
                applyInput(g, p, msg)
            }
            "join" -> {
                val name = ((msg["name"] as? String) ?: "").trim().take(15).ifEmpty { "Jugador" }
                g.banned[name.lowercase()]?.let { reply(mapOf("error" to "banned", "reason" to it)); return }
                (msg["old"] as? String)?.let { old -> g.players[old]?.takeIf { !it.bot && it.owner == peer.node }?.let { g.players.remove(it.id) } }
                if (g.players.values.count { !it.bot && it.owner == peer.node } >= MAX_PLAYERS_PER_PEER) {
                    reply(mapOf("error" to "full", "reason" to "Demasiados jugadores desde ese móvil.")); return
                }
                val color = (msg["color"] as? String)?.takeIf { Game.HEX_COLOR.matches(it) } ?: g.randomColor()
                val p = g.createPlayer(g.uniqueName(name), color)
                p.baseName = name; p.owner = peer.node
                reply(mapOf("id" to p.id, "world" to g.world.toInt(), "name" to p.name))
            }
            "leave" -> g.players[msg["pid"] as? String]?.takeIf { !it.bot && it.owner == peer.node }?.let { g.players.remove(it.id) }
            "spec" -> {
                val sid = (msg["sid"] as? String ?: return).take(16)
                if (specs.keys.count { it.first == ep } >= 4 && (ep to sid) !in specs) return
                specs[ep to sid] = Spec(sid, msg["follow"] as? String, msg["overview"] == true,
                    g.clamp(msg["vw"].asD() ?: 1200.0, 200.0, 4000.0), g.clamp(msg["vh"].asD() ?: 800.0, 200.0, 4000.0), now)
            }
            "ping" -> send(ep, mapOf("t" to "pong", "ts" to msg["ts"]), droppable = true)
            "away" -> {
                val secs = (msg["secs"].asD() ?: AWAY_ON_DROP).coerceIn(1.0, AWAY_BACKGROUND)
                for (p in g.players.values) if (!p.bot && p.owner == peer.node) g.setAway(p, secs)
            }
            "achal" -> {
                peer.adminNonces.entries.removeIf { now - it.value > 60 }
                if (peer.adminNonces.size > 20) return
                val nonce = AdminKey.newSalt()
                peer.adminNonces[nonce] = now
                reply(mapOf("nonce" to nonce))
            }
            "admin" -> {
                val line = (msg["line"] as? String ?: "").take(1500)     // «__adminkey» lleva una clave pública larga
                val nonce = msg["nonce"] as? String ?: ""
                val issued = peer.adminNonces.remove(nonce)
                val ok = issued != null && now - issued < 60 &&
                    AdminKey.verify(c.adminPub, AdminKey.adminMessage(c.gid, nonce, line), msg["e"] as? String ?: "", msg["s"] as? String ?: "")
                reply(mapOf("out" to if (ok) runAdmin(line) else "Error: the admin signature isn't valid (wrong password?). Log in again."))
            }
            "rank" -> ranking.merge(msg["data"])
            "bye" -> {
                g.players.values.removeIf { !it.bot && it.owner == peer.node }
                peers.remove(ep)
                specs.keys.removeIf { it.first == ep }
                disconnectLater(ep, 0.5)
            }
        }
    }

    private fun hello(peer: Peer, msg: Map<String, Any?>, g: Game, c: Config, now: Double) {
        val ep = peer.endpoint
        fun refuse(m: Map<String, Any?>) {
            send(ep, LinkedHashMap<String, Any?>(m).also { it["t"] = "refused" })
            peers.remove(ep)
            disconnectLater(ep, 1.0)
        }
        if (peer.ok) return
        val node = (msg["node"] as? String ?: "").take(32)
        if (node.isEmpty() || node == nodeId) { refuse(mapOf("error" to "bad_request", "reason" to "Petición no válida.")); return }
        if ((msg["proto"].asI() ?: 0) != PROTO) { refuse(mapOf("error" to "version", "reason" to "Ese móvil tiene otra versión de Maggar.io. Actualizad los dos a la misma.")); return }
        if (msg["gid"] != c.gid) { refuse(mapOf("error" to "gone", "reason" to "Esa partida ya no existe.")); return }
        if (c.joinKey != null) {
            val (fails, until) = failedJoins[node] ?: Pair(0, 0.0)
            if (now < until) { refuse(mapOf("error" to "too_many_attempts", "wait" to (until - now).toInt() + 1)); return }
            val proof = msg["proof"] as? String
            if (proof == null || !AdminKey.sameText(proof, AdminKey.joinProof(c.joinKey, peer.nonce))) {
                val n = fails + 1
                failedJoins[node] = if (n >= MAX_LOGIN_FAILS) Pair(0, now + LOGIN_LOCK) else Pair(n, 0.0)
                refuse(mapOf("error" to "bad_password", "left" to max(0, MAX_LOGIN_FAILS - n),
                             "reason" to if (proof == null) "Esta partida necesita una clave." else "Clave incorrecta."))
                return
            }
            failedJoins.remove(node)
        }
        // Si ese móvil ya estaba conectado por otro camino, se queda la conexión nueva
        peers.values.filter { it !== peer && it.node == node }.forEach { old -> peers.remove(old.endpoint); drop(old.endpoint) }
        peer.ok = true
        peer.node = node
        peer.nick = (msg["nick"] as? String ?: "?").take(30)
        if (node !in prevOrders) prevOrders[node] = nextOrder++
        val resumed = ArrayList<String>()
        for (pid in msg["resume"].asList() ?: emptyList()) {
            val p = g.players[pid as? String ?: continue] ?: continue
            if (!p.bot && p.owner == node) { g.clearAway(p); p.lastSeen = g.now; resumed.add(p.id) }
        }
        send(ep, linkedMapOf("t" to "welcome", "config" to c.toMap(), "epoch" to epoch, "node" to nodeId, "nick" to nick,
            "members" to allMembers().map { it.toMap() }, "resumed" to resumed))
        sendFrames(ep, Wire.encode(snapMsg(g)), false)
        sendFrames(ep, Wire.encode(mapOf("t" to "rank", "data" to ranking.export())), false)
        if (msg["failover"] != true) setNotice("${peer.nick} se ha unido a la partida.", 5.0)
    }

    private fun applyInput(g: Game, p: Player, data: Map<String, Any?>) {
        p.lastSeen = g.now
        if (g.isAway(p)) g.clearAway(p)
        val vw = g.clamp(data["vw"].asD() ?: 1200.0, 200.0, 4000.0)
        val vh = g.clamp(data["vh"].asD() ?: 800.0, 200.0, 4000.0)
        viewports[p.id] = Pair(vw, vh)
        if (!p.alive) return
        if (g.pauseReason == null) {
            val tx = data["tx"].asD(); val ty = data["ty"].asD()
            if (tx != null && ty != null) { p.tx = g.clamp(tx, -500.0, g.world + 500); p.ty = g.clamp(ty, -500.0, g.world + 500) }
            val split = g.clamp(data["split"].asD() ?: 0.0, 0.0, 4.0).toInt()
            p.splitReq = minOf(4, p.splitReq + split)
            p.eject = data["eject"] == true
        } else {
            p.eject = false
        }
    }

    // ════════════ Lo que pide la ventana ════════════
    fun ui(data: Map<String, Any?>): Map<String, Any?> = when (data["type"]) {
        "closing", "quit", "resume" -> mapOf("ok" to true)
        "app" -> mapOf("app" to "maggar", "proto" to PROTO)
        "info" -> mapOf("password" to false)
        "lobby" -> lobby()
        "create" -> create(data)
        "enter" -> enterGame(data)
        "enterStatus" -> enterStatus()
        "probe" -> mapOf("error" to "bad_addr", "reason" to "En el móvil las partidas se buscan solas por Bluetooth.")
        "permissions" -> { askPermissions(data["fix"] as? String ?: "permission"); netChanged(); mapOf("ok" to true) }
        "join" -> join(data)
        "leave" -> leavePlayer(data)
        "update" -> update(data)
        "specview" -> specview(data)
        "exitgame" -> { leaveGame(); mapOf("ok" to true) }
        "adminLogin" -> adminLogin(data["password"] as? String ?: "")
        "adminLogout" -> synchronized(lock) { adminX = null; mapOf("ok" to true) }
        "admin" -> mapOf("out" to adminRun(((data["line"] as? String) ?: "").take(500)))
        "restartUpdate" -> mapOf("error" to "no_update", "reason" to "No hay ninguna actualización preparada.")
        else -> mapOf("error" to "bad_request")
    }

    private fun netInfo(): Map<String, Any?> {
        val t = transport ?: return mapOf("ok" to false, "reason" to "Este móvil no puede buscar partidas.")
        t.problem()?.let { (code, reason) -> return mapOf("ok" to false, "reason" to reason, "fix" to code) }
        if (netError.isNotEmpty() && clock() - netErrorAt < 30) return mapOf("ok" to false, "reason" to netError, "fix" to netFix)
        return mapOf("ok" to true)
    }

    private fun lobby(): Map<String, Any?> = synchronized(lock) {
        val c = config
        val inGame = c != null && role != "idle"
        val now = clock()
        linkedMapOf(
            "nick" to nick, "role" to role,
            "game" to if (inGame) linkedMapOf("gid" to c!!.gid, "name" to c.name,
                "host" to if (role == "leader") nick else leaderNick, "machines" to if (role == "leader") 1 + peers.values.count { it.ok } else members.size,
                "leader" to (role == "leader")) else null,
            "games" to if (role == "idle") found.values.filter { now - it.seen < 600 }.map { f ->
                linkedMapOf("gid" to f.ad.gid, "name" to f.ad.name, "host" to f.ad.host, "pw" to f.ad.pw, "humans" to null, "bots" to null)
            } else emptyList<Any>(),
            "admin" to (adminX != null), "notice" to currentNotice(),
            "address" to "", "version" to version, "mobile" to true, "net" to netInfo(),
            "ranking" to ranking.rows(10), "saved" to null,
            "mine" to local.map { (pid, name) -> linkedMapOf("id" to pid, "name" to name,
                "alive" to if (role == "leader") game?.players?.get(pid)?.cells?.isNotEmpty() == true
                           else views[pid]?.containsKey("players") == true) },
            "policy" to emptyMap<String, Any>(), "update" to null)
    }

    private fun create(data: Map<String, Any?>): Map<String, Any?> {
        val adminPw = data["adminPassword"] as? String ?: ""
        if (adminPw.length < 4) return mapOf("error" to "admin_password", "reason" to "La clave de administración necesita al menos 4 caracteres.")
        if (role != "idle") leaveGame()
        val ia = (data["ia"].asD() ?: 0.0).coerceIn(0.0, 50.0).toInt()
        val classic = (data["classic"].asD() ?: 0.0).coerceIn(0.0, 50.0).toInt()
        createGame(data["name"] as? String ?: "", adminPw, ia, classic, ((data["password"] as? String) ?: "").trim().take(64))
        return mapOf("ok" to true)
    }

    private fun enterGame(data: Map<String, Any?>): Map<String, Any?> = synchronized(lock) {
        if (transport == null) return@synchronized mapOf("error" to "gone", "reason" to "Este móvil no puede conectarse a otras partidas.")
        if (role != "idle") return@synchronized mapOf("error" to "busy", "reason" to "Sal antes de la partida en la que estás.")
        if (enter?.result == null && enter != null) return@synchronized mapOf("pending" to true)
        val f = found[data["gid"] as? String] ?: return@synchronized mapOf("error" to "gone", "reason" to "Esa partida ya no aparece cerca.")
        enter = Enter(f.ad.gid, ((data["password"] as? String) ?: "").take(64), f.endpoint, clock())
        discovering = false
        transport.stopDiscovery()
        transport.connect(nick, f.endpoint)
        mapOf("pending" to true)
    }

    private fun enterStatus(): Map<String, Any?> = synchronized(lock) {
        val e = enter ?: return@synchronized if (role == "follower") mapOf("ok" to true) else mapOf("error" to "gone", "reason" to "No se ha podido entrar.")
        val r = e.result ?: return@synchronized mapOf("pending" to true)
        enter = null
        if (r["ok"] != true) lastDiscoveryTry = -1e9
        r
    }

    private fun request(msg: Map<String, Any?>, timeout: Double = 6.0): Map<String, Any?> {
        val (ep, rid, p) = synchronized(lock) {
            val ep = leaderEp
            if (role != "follower" || ep == null) return mapOf("error" to "no_host")
            val rid = nextRid++
            val p = Pending()
            pending[rid] = p
            Triple(ep, rid, p)
        }
        send(ep, LinkedHashMap(msg).also { it["rid"] = rid })
        p.latch.await((timeout * 1000).toLong(), TimeUnit.MILLISECONDS)
        synchronized(lock) { pending.remove(rid) }
        return p.result ?: mapOf("error" to "timeout")
    }

    private fun join(data: Map<String, Any?>): Map<String, Any?> {
        val name = ((data["name"] as? String) ?: "").trim().take(15).ifEmpty { "Jugador" }
        val color = data["color"] as? String
        val old = data["id"] as? String
        if (synchronized(lock) { role } == "follower") {
            val res = request(mapOf("t" to "join", "name" to name, "color" to color, "old" to old?.takeIf { synchronized(lock) { it in local } }))
            val id = res["id"] as? String
            synchronized(lock) {
                if (id != null) {
                    old?.let { local.remove(it) }
                    local[id] = res["name"] as? String ?: name
                    viewTime[id] = clock()
                } else if (res["error"] in setOf("no_host", "timeout", "host_changed")) return mapOf("error" to "no_host")
            }
            return res.filterKeys { it != "t" && it != "rid" }
        }
        return synchronized(lock) {
            val g = game ?: return@synchronized mapOf("error" to "no_host")
            if (role != "leader") return@synchronized mapOf("error" to "no_host")
            g.banned[name.lowercase()]?.let { return@synchronized mapOf("error" to "banned", "reason" to it) }
            old?.let { o -> if (o in local) { local.remove(o); g.players[o]?.takeIf { !it.bot }?.let { g.players.remove(it.id) } } }
            val c = (color)?.takeIf { Game.HEX_COLOR.matches(it) } ?: g.randomColor()
            val p = g.createPlayer(g.uniqueName(name), c)
            p.baseName = name
            p.owner = nodeId
            local[p.id] = p.name
            linkedMapOf("id" to p.id, "world" to g.world.toInt(), "name" to p.name)
        }
    }

    private fun leavePlayer(data: Map<String, Any?>): Map<String, Any?> = synchronized(lock) {
        val pid = data["id"] as? String ?: return@synchronized mapOf("ok" to true)
        local.remove(pid)
        if (role == "leader") game?.players?.remove(pid)
        else leaderEp?.let { send(it, mapOf("t" to "leave", "pid" to pid)) }
        mapOf("ok" to true)
    }

    private fun update(data: Map<String, Any?>): Map<String, Any?> = synchronized(lock) {
        val pid = data["id"] as? String
        kickedLocal.remove(pid)?.let { return@synchronized mapOf("error" to "kicked", "reason" to it) }
        if (role == "idle") return@synchronized mapOf("error" to "no_game")
        if (pid == null || pid !in local) return@synchronized mapOf("error" to "unknown_player")
        when (role) {
            "leader" -> {
                val g = game!!
                val p = g.players[pid] ?: run { local.remove(pid); return@synchronized mapOf("error" to "unknown_player") }
                applyInput(g, p, data)
                if (!p.alive) return@synchronized mapOf("dead" to p.death?.toMap())
                val (vw, vh) = viewports[pid]!!
                g.buildState(p, vw, vh).also {
                    it["host"] = nick; it["net"] = null; it["reconnecting"] = false
                    it["notice"] = currentNotice(); it["id"] = pid
                }
            }
            "follower", "connecting" -> {
                val now = clock()
                // La ventana pregunta 30 veces por segundo, pero por Bluetooth se manda como mucho
                // 15 veces (antes si se divide o se suelta masa). Si el envío se descarta por ir
                // atrasado, la división queda pendiente para el siguiente.
                val s = sentInput.getOrPut(pid) { Sent() }
                s.split = minOf(4, s.split + (data["split"].asD() ?: 0.0).toInt().coerceAtLeast(0))
                val eject = data["eject"] == true
                if (role == "follower" && (s.split > 0 || eject != s.eject || now - s.at >= INPUT_EVERY)) leaderEp?.let { ep ->
                    if (send(ep, mapOf("t" to "in", "pid" to pid, "tx" to data["tx"], "ty" to data["ty"], "split" to s.split,
                                       "eject" to eject, "vw" to data["vw"], "vh" to data["vh"]), droppable = true)) {
                        s.split = 0; s.eject = eject; s.at = now
                    }
                }
                val reconnecting = role == "connecting"
                val age = now - viewTime.getOrPut(pid) { now }
                if (age > 8 && !reconnecting) { local.remove(pid); return@synchronized mapOf("error" to "unknown_player") }
                val v = views[pid] ?: return@synchronized mapOf("wait" to true, "reconnecting" to reconnecting, "notice" to currentNotice())
                LinkedHashMap(v).also {
                    it["host"] = leaderNick; it["net"] = pingMs ?: 0
                    it["reconnecting"] = reconnecting || age > 1.0
                    it["notice"] = currentNotice(); it["id"] = pid
                }
            }
            else -> mapOf("error" to "no_game")
        }
    }

    private fun specview(data: Map<String, Any?>): Map<String, Any?> = synchronized(lock) {
        val sid = ((data["sid"] as? String) ?: "").take(16)
        when (role) {
            "leader" -> {
                val g = game!!
                val vw = g.clamp(data["vw"].asD() ?: 1200.0, 200.0, 4000.0)
                val vh = g.clamp(data["vh"].asD() ?: 800.0, 200.0, 4000.0)
                g.buildSpectatorView(data["follow"] as? String, data["overview"] == true, vw, vh).also {
                    it["host"] = nick; it["net"] = null; it["reconnecting"] = false; it["notice"] = currentNotice()
                }
            }
            "follower", "connecting" -> {
                if (sid.isEmpty()) return@synchronized mapOf("error" to "no_game")
                val follow = data["follow"]; val overview = data["overview"] == true
                val last = sentSpec[sid]
                val now = clock()
                if (role == "follower" && (last == null || last.first != follow || last.second != overview || now - last.third >= SPEC_EVERY)) leaderEp?.let { ep ->
                    if (send(ep, mapOf("t" to "spec", "sid" to sid, "follow" to follow, "overview" to overview,
                                       "vw" to data["vw"], "vh" to data["vh"]), droppable = true)) sentSpec[sid] = Triple(follow, overview, now)
                }
                val key = "spec:$sid"
                val age = clock() - (viewTime[key] ?: 0.0)
                val v = views[key]
                if (v == null || age > 5) return@synchronized mapOf("wait" to true, "reconnecting" to (role == "connecting"), "notice" to currentNotice())
                LinkedHashMap(v).also {
                    it["host"] = leaderNick; it["net"] = pingMs ?: 0
                    it["reconnecting"] = role == "connecting" || age > 1.0; it["notice"] = currentNotice()
                }
            }
            else -> mapOf("error" to "no_game")
        }
    }

    // ════════════ Administración ════════════
    private fun adminLogin(password: String): Map<String, Any?> {
        val c = synchronized(lock) { config.takeIf { role != "idle" } } ?: return mapOf("error" to "admin", "reason" to "No estás en ninguna partida.")
        val x = AdminKey.privateKey(password, c.adminSalt)
        if (AdminKey.publicKey(x) != c.adminPub) return mapOf("error" to "admin", "reason" to "Clave de administración incorrecta.")
        synchronized(lock) { if (config?.gid == c.gid) adminX = x }
        return mapOf("ok" to true)
    }

    fun adminRun(line: String): String {
        val l = line.trim()
        if (l.isEmpty()) return ""
        val cmd = l.split(Regex("\\s+"))[0].lowercase()
        if (cmd == "help" || cmd == "?") return Admin.HELP
        val (c, x, r) = synchronized(lock) { Triple(config, adminX, role) }
        if (c == null || r == "idle") return "You're not in a game."
        if (x == null) return "Locked: log in with the admin password first."
        var newX: BigInteger? = null
        val toRun = if (cmd == "adminpass") {
            val new = l.substring(cmd.length).trim()
            if (new.length < 4) return "Usage: adminpass <new password> (at least 4 characters)."
            val salt = AdminKey.newSalt()
            newX = AdminKey.privateKey(new, salt)
            "__adminkey $salt ${AdminKey.publicKey(newX)}"
        } else l
        val out = if (r == "leader") synchronized(lock) { runAdmin(toRun) } else signed(x, c, toRun)
        if (newX != null) {
            if (!out.startsWith("Admin password changed")) return out
            synchronized(lock) { adminX = newX }
            return "Admin password changed for everyone."
        }
        return out
    }

    /** Un comando firmado, enviado al anfitrión (como _signed de node.py). */
    private fun signed(x: BigInteger, c: Config, line: String): String {
        repeat(3) {
            val res = request(mapOf("t" to "achal"))
            if (res["error"] in setOf("host_changed", "no_host", "timeout")) { Thread.sleep(1000); return@repeat }
            val nonce = res["nonce"] as? String ?: return "Error: no answer from the host."
            val (e, s) = AdminKey.sign(x, AdminKey.adminMessage(c.gid, nonce, line))
            val out = request(mapOf("t" to "admin", "line" to line, "nonce" to nonce, "e" to e, "s" to s), timeout = 15.0)
            if (out["error"] in setOf("host_changed", "no_host", "timeout")) { Thread.sleep(1000); return@repeat }
            return out["out"] as? String ?: "Error: no answer from the host."
        }
        return "Error: couldn't reach the host. Try again in a moment."
    }

    /** Ejecuta un comando en el anfitrión (con el lock cogido). */
    private fun runAdmin(line: String): String {
        val g = game ?: return "You're not in a game."
        val c = config ?: return "You're not in a game."
        val parts = line.trim().split(Regex("\\s+"))
        when (parts[0].lowercase()) {
            "__adminkey" -> {
                if (parts.size != 3) return "Error: bad request."
                c.adminSalt = parts[1]; c.adminPub = parts[2]
                lastSnapAt = 0.0                     // que los demás móviles lo sepan en seguida
                return "Admin password changed for everyone. Log in again with the new one."
            }
            "peers" -> {
                val sb = StringBuilder("Phones in the game:\n  * $nick (host, this phone)")
                for (p in peers.values) if (p.ok) sb.append("\n  - ${p.nick}  (${g.players.values.count { it.owner == p.node && !it.bot }} players)")
                return sb.toString()
            }
        }
        return Admin(g, hooks(g)).run(line)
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
        override fun notice(text: String) {
            val t = "📢 " + text.take(300)
            setNotice(t, 15.0)
            for (p in peers.values) if (p.ok) send(p.endpoint, mapOf("t" to "notice", "text" to t))
        }
        override fun rankingText() = ranking.text(20)
        override fun changeAdminPassword(newPassword: String) = "Use adminpass from the admin console."
    }
}
