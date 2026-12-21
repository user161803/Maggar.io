package io.maggar.engine

import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

/** Una red de mentira: como Nearby, avisa por un hilo aparte y en orden. */
class FakeNet {
    val exec = Executors.newSingleThreadExecutor()
    val sched = Executors.newSingleThreadScheduledExecutor()
    /** Si no es null, cada enlace va a esta velocidad (bytes/s) y con esta latencia: un Bluetooth lento. */
    @Volatile var bytesPerSec: Double? = null
    @Volatile var latencyMs = 0L
    val all = LinkedHashMap<String, FakeTransport>()
    val adverts = LinkedHashMap<String, String>()
    val links = HashSet<Pair<String, String>>()            // (a, b) y (b, a)
    var dropped = 0

    fun transport(id: String) = FakeTransport(this, id).also { all[id] = it }
    fun post(f: () -> Unit) = exec.execute { try { f() } catch (e: Exception) { e.printStackTrace() } }

    fun cut(a: String, b: String) = synchronized(this) {
        if (links.remove(a to b) or links.remove(b to a)) {
            if (System.getenv("NET_DEBUG") != null) Exception("CUT $a-$b").printStackTrace()
            post { all[a]?.listener?.onDisconnected(b) }
            post { all[b]?.listener?.onDisconnected(a) }
        }
    }

    /** El móvil se apaga de golpe. */
    fun kill(id: String) {
        val others = synchronized(this) {
            all[id]!!.dead = true
            adverts.remove(id)
            links.filter { it.first == id }.map { it.second }
        }
        for (o in others) { synchronized(this) { links.remove(id to o); links.remove(o to id) }; post { all[o]?.listener?.onDisconnected(id) } }
        for (t in all.values) if (t.discovering && !t.dead) post { t.listener?.onLost(id) }
    }
}

class FakeTransport(private val net: FakeNet, val id: String) : Transport {
    override var listener: Transport.Listener? = null
    @Volatile var discovering = false
    @Volatile var dead = false
    override fun problem(): Pair<String, String>? = null

    override fun startAdvertising(name: String, info: String) {
        if (dead) return
        synchronized(net) { net.adverts[id] = info }
        for (t in net.all.values) if (t.discovering && !t.dead) net.post { t.listener?.onFound(id, info) }
    }
    override fun stopAdvertising() { synchronized(net) { net.adverts.remove(id) } }
    override fun startDiscovery() {
        discovering = true
        val ads = synchronized(net) { net.adverts.toMap() }
        for ((ep, info) in ads) if (ep != id) net.post { if (discovering) listener?.onFound(ep, info) }
    }
    override fun stopDiscovery() { discovering = false }
    override fun connect(name: String, endpoint: String) {
        val ok = synchronized(net) {
            val other = net.all[endpoint]
            if (dead || other == null || other.dead || endpoint !in net.adverts) false
            else { net.links.add(id to endpoint); net.links.add(endpoint to id); true }
        }
        if (!ok) { net.post { listener?.onConnectFailed(endpoint, "no está") }; return }
        net.post { net.all[endpoint]?.listener?.onConnected(id, true) }
        net.post { listener?.onConnected(endpoint, false) }
    }
    var sent = 0
    var skipped = 0
    private val inFlight = HashMap<String, Int>()
    private val busyUntil = HashMap<String, Long>()
    override fun send(endpoint: String, frame: ByteArray, droppable: Boolean): Boolean {
        if (frame.size > 32768) throw IllegalStateException("Nearby no admite mensajes de ${frame.size} bytes")
        if (dead || !synchronized(net) { (id to endpoint) in net.links }) { net.dropped++; return false }
        // Como NearbyTransport: con 2 mensajes aún en camino, los descartables se saltan
        synchronized(net) {
            val n = inFlight[endpoint] ?: 0
            if (droppable && n >= NearbyLike.MAX_IN_FLIGHT) { skipped++; return false }
            inFlight[endpoint] = n + 1
            sent++
        }
        val copy = frame.copyOf()
        val deliver = {
            net.post {
                synchronized(net) { inFlight[endpoint] = (inFlight[endpoint] ?: 1) - 1 }
                if (synchronized(net) { (id to endpoint) in net.links }) net.all[endpoint]?.listener?.onMessage(id, copy)
            }
        }
        val bw = net.bytesPerSec
        if (bw == null) deliver()
        else {
            // El enlace manda un mensaje detrás de otro: este sale cuando acaba el anterior
            val now = System.nanoTime()
            val at = synchronized(net) {
                val start = maxOf(now, busyUntil[endpoint] ?: 0L)
                (start + (frame.size / bw * 1e9).toLong()).also { busyUntil[endpoint] = it }
            }
            net.sched.schedule({ deliver() }, (at - now) / 1_000_000 + net.latencyMs, TimeUnit.MILLISECONDS)
        }
        return true
    }
    override fun disconnect(endpoint: String) = net.cut(id, endpoint)
    override fun stopAll() { stopAdvertising(); stopDiscovery() }
}

object NearbyLike { const val MAX_IN_FLIGHT = 2 }   // el mismo límite que io.maggar.app.NearbyTransport

class NetTest {
    private val net = FakeNet()
    private val hosts = ArrayList<Host>()
    @Volatile private var ticking = true
    private lateinit var ticker: Thread

    private fun phone(id: String, nick: String): Host =
        Host(HostTest.MemStorage(), "0.2.0", nick, net.transport(id)).also { synchronized(hosts) { hosts.add(it) } }

    @Before fun start() {
        Wire.maxFrame = 3000                     // así también se prueba el troceado de mensajes
        ticker = Thread {
            while (ticking) {
                synchronized(hosts) { hosts.toList() }.forEachIndexed { i, h ->
                    // como en la app: un fallo en un tick se apunta, pero el reloj sigue
                    if (!net.all.values.elementAt(i).dead) try { h.tick() } catch (e: Exception) { System.err.println("TICK-ERROR"); e.printStackTrace() }
                }
                Thread.sleep(33)
            }
        }.apply { isDaemon = true; start() }
    }

    @After fun stop() { ticking = false; ticker.join(1000); net.exec.shutdownNow(); net.sched.shutdownNow(); Wire.maxFrame = 30_000 }

    private fun call(h: Host, vararg kv: Pair<String, Any?>): Map<String, Any?> =
        Json.parse(Json.stringify(h.ui(Json.parse(Json.stringify(mapOf(*kv))).asMap()!!))).asMap()!!

    private fun waitFor(what: String, seconds: Double = 10.0, f: () -> Boolean) {
        val end = System.nanoTime() + (seconds * 1e9).toLong()
        while (System.nanoTime() < end) { if (f()) return; Thread.sleep(50) }
        throw AssertionError("No ha pasado a tiempo: $what")
    }

    private fun enter(h: Host, gid: String, password: String = ""): Map<String, Any?> {
        var r = call(h, "type" to "enter", "gid" to gid, "password" to password)
        while (r["pending"] == true) { Thread.sleep(50); r = call(h, "type" to "enterStatus") }
        return r
    }

    private fun gidSeenBy(h: Host): String {
        waitFor("ver la partida") { call(h, "type" to "lobby")["games"].asList()!!.isNotEmpty() }
        return call(h, "type" to "lobby")["games"].asList()!!.first().asMap()!!["gid"] as String
    }

    private fun play(h: Host, name: String): String {
        val r = call(h, "type" to "join", "name" to name, "color" to "#ff0000")
        return r["id"] as? String ?: throw AssertionError("join: $r")
    }

    private fun view(h: Host, pid: String) = call(h, "type" to "update", "id" to pid, "tx" to 3000, "ty" to 3000, "vw" to 900, "vh" to 600)

    @Test fun radioErrorsTellWhatFixesThem() {
        val fixes = mutableListOf<String>()
        val h = Host(HostTest.MemStorage(), "0.2.0", "Uno", net.transport("x"), askPermissions = { fixes.add(it) })
        fun netOf() = @Suppress("UNCHECKED_CAST") (call(h, "type" to "lobby")["net"] as Map<String, Any?>)
        assertEquals(true, netOf()["ok"])
        h.onError("Activa la ubicación del móvil", "location")
        assertEquals("location", netOf()["fix"])
        assertEquals("Activa la ubicación del móvil", netOf()["reason"])
        // El botón de la pantalla manda el mismo «fix»; tras pulsarlo se vuelve a intentar
        call(h, "type" to "permissions", "fix" to "location")
        assertEquals(listOf("location"), fixes)
        assertEquals(true, netOf()["ok"])
        call(h, "type" to "permissions")
        assertEquals(listOf("location", "permission"), fixes)
    }

    /**
     * Con un Bluetooth lento (15 KB/s, 40 ms) el invitado no debe ir cada vez más atrasado: lo que
     * cambia en el anfitrión le llega en menos de un segundo, y su dirección también al anfitrión.
     */
    @Test fun slowBluetoothKeepsDelayLow() {
        Wire.maxFrame = 30_000                    // tamaño real de Nearby
        net.bytesPerSec = 15_000.0
        net.latencyMs = 40
        val a = phone("A", "Ana")
        val b = phone("B", "Bea")
        call(a, "type" to "create", "name" to "Lenta", "adminPassword" to "secreta", "ia" to 6, "classic" to 2)
        assertEquals(true, enter(b, gidSeenBy(b))["ok"])
        play(a, "Ana")
        val pb = play(b, "Bea")
        assertEquals(true, call(a, "type" to "adminLogin", "password" to "secreta")["ok"])
        // Que no se la coman los bots mientras se mide (no es lo que se prueba)
        assertTrue(a.adminRun("god Bea").startsWith("God"))
        // La ventana de Bea pregunta 30 veces por segundo, como en el móvil
        val tx = java.util.concurrent.atomic.AtomicReference(3000.0)
        val running = java.util.concurrent.atomic.AtomicBoolean(true)
        val last = java.util.concurrent.atomic.AtomicReference<Map<String, Any?>>(emptyMap())
        val ui = Thread {
            while (running.get()) {
                last.set(call(b, "type" to "update", "id" to pb, "tx" to tx.get(), "ty" to 3000, "vw" to 900, "vh" to 450))
                Thread.sleep(33)
            }
        }.apply { isDaemon = true; start() }
        try {
            Thread.sleep(8000)                       // que dé tiempo a que se forme cola, si se forma
            // De anfitrión a invitado
            var t0 = System.nanoTime()
            val out = a.adminRun("mass Bea 800")
            assertTrue(out, out.startsWith("Mass"))
            waitFor("Bea ve su masa nueva", 5.0) { (last.get()["mass"].asI() ?: 0) >= 700 }
            val down = (System.nanoTime() - t0) / 1e6
            // De invitado a anfitrión
            tx.set(100.0)
            t0 = System.nanoTime()
            waitFor("el anfitrión recibe la dirección de Bea", 5.0) { runCatching { a.game?.players?.get(pb)?.tx }.getOrNull() == 100.0 }
            val up = (System.nanoTime() - t0) / 1e6
            println("RETRASO bajada=${down.toInt()} ms subida=${up.toInt()} ms")
            assertTrue("bajada $down ms", down < 1000)
            assertTrue("subida $up ms", up < 1000)
        } finally { running.set(false); ui.join(1000) }
    }

    @Test fun wireChunksBigMessages() {
        val big = mapOf("t" to "x", "data" to (1..5000).map { listOf(it, it * 1.5, "abc$it") })
        val frames = Wire.encode(big)
        assertTrue(frames.size > 1)
        assertTrue(frames.all { it.size <= Wire.maxFrame })
        val r = Wire.Reader()
        var out: Map<String, Any?>? = null
        for (f in frames.reversed()) out = r.feed(f) ?: out      // aunque lleguen desordenados
        assertEquals(Json.parse(Json.stringify(big)), out)
        assertEquals(mapOf("t" to "y"), Wire.Reader().feed(Wire.encode(mapOf("t" to "y")).single()))
        assertNull(Wire.Reader().feed(byteArrayOf('Z'.code.toByte(), 1, 2, 3)))
        assertEquals(Advert("0123abcd", true, "Partida de Ana", "Pixel"), Advert.parse(Advert("0123abcd", true, "Partida de Ana", "Pixel").encode()))
        assertNull(Advert.parse("otra cosa"))
    }

    @Test fun twoPhonesPasswordAdminAndSpectator() {
        val a = phone("A", "Móvil de Ana")
        val b = phone("B", "Móvil de Bea")
        assertEquals(true, call(a, "type" to "create", "name" to "Cerca", "adminPassword" to "secreta", "password" to "abre", "ia" to 2, "classic" to 1)["ok"])
        val gid = gidSeenBy(b)
        val ad = call(b, "type" to "lobby")["games"].asList()!!.first().asMap()!!
        assertEquals("Cerca", ad["name"]); assertEquals(true, ad["pw"]); assertEquals("Móvil de Ana", ad["host"])

        // Clave mal, y luego bien
        val bad = enter(b, gid, "mala")
        assertEquals("bad_password", bad["error"]); assertEquals(4, bad["left"])
        waitFor("volver a verla") { call(b, "type" to "lobby")["games"].asList()!!.isNotEmpty() }
        assertEquals(true, enter(b, gid, "abre")["ok"])
        val lb = call(b, "type" to "lobby")
        assertEquals("follower", lb["role"]); assertEquals("Móvil de Ana", lb["game"].asMap()!!["host"])

        // Los dos juegan y se ven
        val pa = play(a, "Ana")
        val pb = play(b, "Bea")
        waitFor("vista de Bea") { view(b, pb)["players"] != null }
        waitFor("Bea ve a Ana") { (view(b, pb)["lb"].asList() ?: emptyList()).any { it.asMap()!!["n"] == "Ana" } }
        assertTrue((view(a, pa)["lb"].asList()!!).any { it.asMap()!!["n"] == "Bea" })
        assertEquals(2, call(a, "type" to "lobby")["game"].asMap()!!["machines"])

        // Admin desde el invitado: comandos firmados que ejecuta el anfitrión
        assertTrue(b.adminRun("list").startsWith("Locked"))
        assertEquals("admin", call(b, "type" to "adminLogin", "password" to "mala")["error"])
        assertEquals(true, call(b, "type" to "adminLogin", "password" to "secreta")["ok"])
        val list = b.adminRun("list")
        assertTrue(list, list.contains("Ana") && list.contains("Bea"))
        assertTrue(b.adminRun("peers").contains("Móvil de Bea"))
        assertTrue(b.adminRun("notice hola").startsWith("Message shown"))
        waitFor("aviso en B") { call(b, "type" to "lobby")["notice"] == "📢 hola" }
        assertEquals("Admin password changed for everyone.", b.adminRun("adminpass otraclave"))
        waitFor("clave nueva en A") { call(a, "type" to "adminLogout"); call(a, "type" to "adminLogin", "password" to "otraclave")["ok"] == true }

        // Espectador desde el invitado
        waitFor("vista de espectador") {
            call(b, "type" to "specview", "sid" to "s1", "follow" to null, "overview" to false, "vw" to 800, "vh" to 600)["cam"] != null
        }

        // Expulsar a Bea desde el anfitrión
        assertTrue(a.adminRun("kick Bea fuera").startsWith("Kicked"))
        var lastSeen: Any? = null
        try { waitFor("Bea expulsada") { val v = view(b, pb); lastSeen = v["error"] ?: v.keys; v["error"] == "kicked" } }
        catch (e: AssertionError) { throw AssertionError("${e.message}; B respondía $lastSeen; rol ${b.role}; lista: ${a.adminRun("list")}") }

        // El ranking llega a los dos
        val pb2 = play(b, "Bea")
        repeat(40) { view(b, pb2); Thread.sleep(50) }
        waitFor("ranking compartido", 15.0) { call(b, "type" to "lobby")["ranking"].asList()!!.any { it.asMap()!!["name"] == "Bea" } }
    }

    @Test fun hostDiesAndTheNextPhoneContinues() {
        val a = phone("A", "Ana")
        val b = phone("B", "Bea")
        val c = phone("C", "Carlos")
        call(a, "type" to "create", "name" to "Relevo", "adminPassword" to "secreta", "ia" to 3, "classic" to 0)
        val gid = gidSeenBy(b)
        assertEquals(true, enter(b, gid)["ok"])
        assertEquals(gid, gidSeenBy(c))
        assertEquals(true, enter(c, gid)["ok"])
        play(a, "Ana")
        val pb = play(b, "Bea")
        val pc = play(c, "Carlos")
        waitFor("vistas") { view(b, pb)["players"] != null && view(c, pc)["players"] != null }
        Thread.sleep(1500)                                  // que llegue al menos una instantánea con los tres

        net.kill("A")
        waitFor("B es el nuevo anfitrión") { b.role == "leader" }
        waitFor("C vuelve a la partida", 15.0) { c.role == "follower" }
        assertEquals("Bea", call(c, "type" to "lobby")["game"].asMap()!!["host"])
        // Los jugadores de B y C siguen (los mismos), el de A ya no
        waitFor("C sigue jugando") { val v = view(c, pc); v["players"] != null && v["reconnecting"] == false }
        val names = view(b, pb)["lb"].asList()!!.map { it.asMap()!!["n"] }
        assertTrue(names.toString(), "Bea" in names && "Carlos" in names && "Ana" !in names)
        // Los bots siguen en la partida
        assertTrue(b.game!!.players.values.count { it.bot } == 3)
    }

    @Test fun hostLeavesNicelyAndHandsOver() {
        val a = phone("A", "Ana")
        val b = phone("B", "Bea")
        call(a, "type" to "create", "name" to "Salida", "adminPassword" to "secreta", "ia" to 1, "classic" to 0)
        assertEquals(true, enter(b, gidSeenBy(b))["ok"])
        val pb = play(b, "Bea")
        waitFor("vista") { view(b, pb)["players"] != null }
        call(a, "type" to "exitgame")
        assertEquals("idle", a.role)
        waitFor("B sigue la partida") { b.role == "leader" }
        assertNotNull(view(b, pb)["players"])
        // Y A la ve en su lista, para volver a entrar
        waitFor("A ve la partida de B") { call(a, "type" to "lobby")["games"].asList()!!.isNotEmpty() }
        assertEquals("Bea", call(a, "type" to "lobby")["games"].asList()!!.first().asMap()!!["host"])
    }
}
