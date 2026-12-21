package io.maggar.engine

import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min
import kotlin.math.pow
import kotlin.math.sin
import kotlin.math.sqrt

// ───────────────────────── Piezas del mundo ─────────────────────────
class Cell(val id: Int, var x: Double, var y: Double, var m: Double,
           var vx: Double = 0.0, var vy: Double = 0.0, var mergeAt: Double = 0.0)

class Food(var x: Double, var y: Double, var h: Int)

class Virus(val id: Int, var x: Double, var y: Double, var m: Double, var feeds: Int = 0,
            var vx: Double = 0.0, var vy: Double = 0.0, var shooter: String? = null)

class Ejected(val id: Int, var x: Double, var y: Double, var vx: Double, var vy: Double,
              val m: Double, val color: String, val born: Double, val owner: String)

class Death(val maxMass: Int, val time: Int, val eaten: Int) {
    fun toMap() = mapOf("maxMass" to maxMass, "time" to time, "eaten" to eaten)
}

class Player(val id: String, var name: String, var color: String, val bot: Boolean, val kind: String?) {
    val cells = ArrayList<Cell>()
    var tx = 0.0
    var ty = 0.0
    var splitReq = 0
    var eject = false
    var lastEject = 0.0
    var lastSeen = 0.0
    var alive = false
    var born = 0.0
    var maxMass = 0.0
    var eaten = 0
    var death: Death? = null
    var respawnAt = 0.0
    var nextThink = 0.0
    var wanderX: Double? = null
    var wanderY = 0.0
    var lastX = 0.0
    var lastY = 0.0
    var genome: Genome? = null
    var evaluated = false
    var lifeBonus = 0.0
    var lifeSplitKills = 0
    var lifeVirusHits = 0
    var lifeEjects = 0
    var lastSplitT = -1e9
    var lastSplit = 0.0
    var shieldUntil = 0.0
    var awayUntil: Double? = null        // ausente: su equipo se está reiniciando
    var frozen = false
    var god = false
    var speedMult = 1.0
    var baseName: String = name          // para el ranking (sin el « 2» de los repetidos)
    var owner: String = ""               // equipo (fase 2); en un solo móvil, «local»
    // Lo ya apuntado en el ranking
    var rkBorn: Double? = null
    var rkEaten = 0
    var rkT = 0.0
    var rkFrac = 0.0
}

/** Una regla que se puede cambiar en plena partida (como RULES de server.py). */
class Rule(val get: () -> Double, val set: (Double) -> Unit, val lo: Double, val hi: Double,
           val isInt: Boolean, val desc: String)

/**
 * El motor del juego: la misma lógica que server.py (reglas, bots, IA, reglas en caliente,
 * escudo al aparecer, tamaño máximo, ausentes y vistas), sin nada de Android para poder
 * probarlo en el ordenador.
 */
class Game(seed: Long = System.nanoTime()) {
    companion object {
        const val TICK_RATE = 30
        const val DT = 1.0 / TICK_RATE
        const val VIRUS_MAX = 30
        const val VIRUS_FEEDS = 7
        const val VIRUS_SHOT_SPEED = 1300.0
        const val EJECT_LOSS = 16.0
        const val EJECT_MASS = 13.0
        const val FRICTION = 0.9
        const val PLAYER_TIMEOUT = 6.0
        const val SPLIT_KILL_BONUS = 0.5
        const val VIRUS_HIT_BONUS = 150.0
        const val LIFE_EVAL = 300.0
        val BOT_NAMES = listOf(
            "Ameba", "Burbuja", "Nébula", "Píxel", "Zigzag", "Cometa", "Tofu", "Mochi",
            "Glotón", "Ñam", "Bólido", "Quark", "Gominola", "Plancton", "Croqueta", "Neutrón")
        val HEX_COLOR = Regex("^#[0-9a-fA-F]{6}$")
    }

    val rnd = java.util.Random(seed)

    // ───── Reglas (se pueden cambiar en plena partida) ─────
    var world = 6000.0
    var speed = 570.0
    var startMass = 10.0
    var eatRatio = 1.01
    var maxCells = 16
    var minSplit = 35.0
    var minEject = 32.0
    var maxCellMass = 22500.0
    var decay = 0.0
    var ejectSpeed = 900.0
    var virusMass = 100.0
    var maxShare = 0.10
    var spawnShield = 3.0
    var foodCount = 1000
    var virusCount = 20

    val rules: LinkedHashMap<String, Rule> = linkedMapOf(
        "world" to Rule({ world }, { world = it }, 1000.0, 20000.0, true, "side of the map, in px"),
        "speed" to Rule({ speed }, { speed = it }, 50.0, 3000.0, false, "base speed (bigger cells are slower)"),
        "start_mass" to Rule({ startMass }, { startMass = it }, 1.0, 1000.0, false, "mass when you (re)spawn"),
        "eat_ratio" to Rule({ eatRatio }, { eatRatio = it }, 1.0, 3.0, false, "how much bigger you must be to eat (1.25 = 25 %)"),
        "max_cells" to Rule({ maxCells.toDouble() }, { maxCells = it.toInt() }, 1.0, 64.0, true, "max cells per player after splitting"),
        "min_split" to Rule({ minSplit }, { minSplit = it }, 2.0, 1000.0, false, "min mass of a cell to split"),
        "min_eject" to Rule({ minEject }, { minEject = it }, 2.0, 1000.0, false, "min mass of a cell to eject mass (W)"),
        "max_cell_mass" to Rule({ maxCellMass }, { maxCellMass = it }, 100.0, 200000.0, false, "max mass of a single cell"),
        "decay" to Rule({ decay }, { decay = it }, 0.0, 0.05, false, "mass lost per second by big cells (0.002 = 0.2 %)"),
        "eject_speed" to Rule({ ejectSpeed }, { ejectSpeed = it }, 100.0, 3000.0, false, "speed of ejected mass"),
        "virus_mass" to Rule({ virusMass }, { virusMass = it }, 20.0, 1000.0, false, "mass of new viruses"),
        "max_share" to Rule({ maxShare }, { maxShare = it }, 0.0, 0.5, false, "max part of the map one player can cover (0.1 = 10 %, 0 = no limit)"),
        "spawn_shield" to Rule({ spawnShield }, { spawnShield = it }, 0.0, 30.0, false, "seconds after (re)spawning when you can't be eaten"),
    )
    val ruleDefaults: Map<String, Double> = rules.mapValues { it.value.get() }

    // ───── Estado ─────
    var now = 0.0                          // reloj del juego: avanza DT por paso y se para en pausa
    var pauseReason: String? = null
    var pauseUntil: Double? = null         // reloj de pared (segundos) en que acaba la pausa
    var training = false
    val players = LinkedHashMap<String, Player>()
    val food = ArrayList<Food>()
    val viruses = ArrayList<Virus>()
    val ejected = ArrayList<Ejected>()
    val kicked = LinkedHashMap<String, String>()     // id → motivo (lo ve en su próxima petición)
    val banned = LinkedHashMap<String, String>()     // nombre en minúsculas → motivo
    var counter = 0
    val brain = Brain(this)

    fun newId(): Int = ++counter
    fun uniform(a: Double, b: Double) = a + rnd.nextDouble() * (b - a)

    // ───── Utilidades ─────
    fun radius(mass: Double) = sqrt(mass * 100)
    fun speedOf(mass: Double) = speed * mass.pow(-0.35)
    fun mergeDelay(mass: Double) = 15 + 0.02 * mass
    fun clamp(v: Double, lo: Double, hi: Double) = if (v < lo) lo else if (v > hi) hi else v
    fun totalMass(p: Player) = p.cells.sumOf { it.m }
    fun centerX(p: Player) = p.cells.sumOf { it.x } / p.cells.size
    fun centerY(p: Player) = p.cells.sumOf { it.y } / p.cells.size

    fun randomColor(): String {
        val h = rnd.nextDouble(); val s = 0.7; val v = 0.95
        val i = (h * 6).toInt() % 6; val f = h * 6 - (h * 6).toInt()
        val p = v * (1 - s); val q = v * (1 - f * s); val t = v * (1 - (1 - f) * s)
        val (r, g, b) = when (i) { 0 -> Triple(v, t, p); 1 -> Triple(q, v, p); 2 -> Triple(p, v, t)
            3 -> Triple(p, q, v); 4 -> Triple(t, p, v); else -> Triple(v, p, q) }
        return String.format(java.util.Locale.ROOT, "#%02x%02x%02x", (r * 255).toInt(), (g * 255).toInt(), (b * 255).toInt())
    }

    fun makeCell(x: Double, y: Double, mass: Double, mergeAt: Double = 0.0) = Cell(newId(), x, y, mass, mergeAt = mergeAt)

    fun spawnFood() { food.add(Food(uniform(20.0, world - 20), uniform(20.0, world - 20), rnd.nextInt(360))) }

    fun newVirus(x: Double? = null, y: Double? = null, vx: Double = 0.0, vy: Double = 0.0): Virus {
        val px = x ?: uniform(300.0, world - 300)
        val py = y ?: uniform(300.0, world - 300)
        return Virus(newId(), px, py, virusMass, 0, vx, vy)
    }

    fun shielded(p: Player) = p.shieldUntil > now
    fun isAway(p: Player) = p.awayUntil != null

    fun setAway(p: Player, seconds: Double) {
        p.awayUntil = now + seconds
        p.splitReq = 0
        p.eject = false
    }

    fun clearAway(p: Player) {
        if (p.awayUntil != null) {
            p.awayUntil = null
            p.lastSeen = now
            p.shieldUntil = now + max(spawnShield, 2.0)
        }
    }

    /** El punto, de 40 probados, con más margen hasta la célula peligrosa más cercana. */
    fun safePosition(mass: Double): Pair<Double, Double> {
        val r = radius(mass)
        val edge = min(300.0, world / 4)
        val threats = players.values.filter { !isAway(it) }.flatMap { it.cells }.filter { it.m > mass }
        var best = Pair(world / 2, world / 2)
        var bestRoom = -1e18
        repeat(40) {
            val x = uniform(edge, world - edge)
            val y = uniform(edge, world - edge)
            var room = threats.minOfOrNull { hypot(it.x - x, it.y - y) - radius(it.m) } ?: 1e9
            if (viruses.any { hypot(it.x - x, it.y - y) < radius(it.m) + r + 50 }) room -= 1000
            if (room >= 400) return Pair(x, y)
            if (room > bestRoom) { best = Pair(x, y); bestRoom = room }
        }
        return best
    }

    // ───── Jugadores ─────
    fun nameTaken(name: String, exclude: Player? = null) =
        players.values.any { it !== exclude && it.name.lowercase() == name.lowercase() }

    fun uniqueName(name: String, exclude: Player? = null): String {
        if (!nameTaken(name, exclude)) return name
        var n = 2
        while (true) {
            val suffix = " $n"
            val cand = name.take(15 - suffix.length).trimEnd() + suffix
            if (!nameTaken(cand, exclude)) return cand
            n++
        }
    }

    fun createPlayer(name: String, color: String, bot: Boolean = false, kind: String = "neural"): Player {
        val id = (if (bot) "bot-" else "") + String.format(java.util.Locale.ROOT, "%08x", rnd.nextInt())
        val p = Player(id, name, color, bot, if (bot) kind else null)
        p.tx = world / 2; p.ty = world / 2
        p.lastSeen = now
        p.lastX = world / 2; p.lastY = world / 2
        players[id] = p
        spawnPlayer(p)
        return p
    }

    fun spawnPlayer(p: Player) {
        val (x, y) = safePosition(startMass)
        p.cells.clear()
        p.cells.add(makeCell(x, y, startMass))
        p.tx = x; p.ty = y
        p.alive = true
        p.born = now
        p.maxMass = startMass
        p.eaten = 0
        p.death = null
        p.splitReq = 0
        p.lastX = x; p.lastY = y
        p.evaluated = false
        p.lifeBonus = 0.0
        p.lifeSplitKills = 0; p.lifeVirusHits = 0; p.lifeEjects = 0
        p.shieldUntil = now + spawnShield
        if (p.bot && p.kind == "neural") p.genome = brain.assign()
    }

    private fun direction(c: Cell, tx: Double, ty: Double): Pair<Double, Double> {
        val dx = tx - c.x; val dy = ty - c.y
        val d = hypot(dx, dy)
        return if (d < 1) Pair(1.0, 0.0) else Pair(dx / d, dy / d)
    }

    fun splitPlayer(p: Player, now: Double) {
        p.lastSplitT = now
        for (c in ArrayList(p.cells)) {
            if (p.cells.size >= maxCells) break
            if (c.m < minSplit) continue
            val (ux, uy) = direction(c, p.tx, p.ty)
            val half = c.m / 2
            c.m = half
            val r = radius(half)
            val n = makeCell(c.x + ux * r * 0.5, c.y + uy * r * 0.5, half)
            val boost = 900 + r * 2.5
            n.vx = ux * boost; n.vy = uy * boost
            val t = now + mergeDelay(half * 2)
            c.mergeAt = max(c.mergeAt, t)
            n.mergeAt = t
            p.cells.add(n)
        }
    }

    fun ejectMass(p: Player, now: Double) {
        for (c in p.cells) {
            if (c.m < minEject) continue
            var (ux, uy) = direction(c, p.tx, p.ty)
            val a = atan2(uy, ux) + uniform(-0.15, 0.15)
            ux = cos(a); uy = sin(a)
            c.m -= EJECT_LOSS
            val r = radius(c.m)
            ejected.add(Ejected(newId(), c.x + ux * (r + 16), c.y + uy * (r + 16), ux * ejectSpeed, uy * ejectSpeed,
                                EJECT_MASS, p.color, now, p.id))
            p.lifeEjects++
        }
    }

    fun movePlayer(p: Player, now: Double) {
        val cells = p.cells
        for (c in cells) {
            val dx = p.tx - c.x; val dy = p.ty - c.y
            val d = hypot(dx, dy)
            if (d > 0.5) {
                val s = min(d, speedOf(c.m) * p.speedMult * min(1.0, d / 60.0) * DT)
                c.x += dx / d * s; c.y += dy / d * s
            }
            c.x += c.vx * DT; c.y += c.vy * DT
            c.vx *= FRICTION; c.vy *= FRICTION
            if (c.m > 35) c.m -= c.m * decay * DT
        }
        // Colisión entre células propias: se empujan hasta que pueden fusionarse
        val n = cells.size
        loop@ for (i in 0 until n) {
            val a = cells[i]
            if (a.m <= 0) continue
            for (j in i + 1 until n) {
                val b = cells[j]
                if (b.m <= 0) continue
                val ra = radius(a.m); val rb = radius(b.m)
                var dx = b.x - a.x; var dy = b.y - a.y
                var d = hypot(dx, dy)
                if (d >= ra + rb) continue
                if (now >= a.mergeAt && now >= b.mergeAt) {
                    if (d < max(ra, rb)) {
                        val big = if (a.m >= b.m) a else b
                        val small = if (big === a) b else a
                        big.m = min(maxCellMass, big.m + small.m)
                        small.m = 0.0
                        if (small === a) continue@loop
                    }
                    continue
                }
                if (hypot(a.vx, a.vy) > 150 || hypot(b.vx, b.vy) > 150) continue
                if (d < 0.01) {
                    val ang = uniform(0.0, 2 * PI)
                    dx = cos(ang); dy = sin(ang); d = 1.0
                }
                val push = (ra + rb - d) * 0.5
                val ux = dx / d; val uy = dy / d
                val tot = a.m + b.m
                a.x -= ux * push * (b.m / tot); a.y -= uy * push * (b.m / tot)
                b.x += ux * push * (a.m / tot); b.y += uy * push * (a.m / tot)
            }
        }
        cells.removeAll { it.m <= 0 }
        for (c in cells) {
            val r = radius(c.m)
            c.x = clamp(c.x, r, world - r); c.y = clamp(c.y, r, world - r)
        }
    }

    fun eatFood(p: Player) {
        for (c in p.cells) {
            val r = radius(c.m)
            var gained = 0
            for (f in food) {
                val dx = f.x - c.x
                if (dx > r || dx < -r) continue
                val dy = f.y - c.y
                if (dy > r || dy < -r) continue
                if (dx * dx + dy * dy < r * r) {
                    gained++
                    f.x = uniform(20.0, world - 20); f.y = uniform(20.0, world - 20); f.h = rnd.nextInt(360)
                }
            }
            if (gained > 0) c.m = min(maxCellMass, c.m + gained)
        }
    }

    fun updateEjected() {
        for (e in ejected) {
            e.x = clamp(e.x + e.vx * DT, 16.0, world - 16); e.y = clamp(e.y + e.vy * DT, 16.0, world - 16)
            e.vx *= FRICTION; e.vy *= FRICTION
        }
        // Alimentar virus: tras VIRUS_FEEDS impactos dispara un virus nuevo
        val keep = ArrayList<Ejected>()
        for (e in ejected) {
            var fed: Virus? = null
            for (v in viruses) {
                val vr = radius(v.m)
                if (abs(e.x - v.x) < vr && abs(e.y - v.y) < vr && hypot(e.x - v.x, e.y - v.y) < vr) { fed = v; break }
            }
            if (fed == null) { keep.add(e); continue }
            fed.feeds++
            fed.m += EJECT_MASS
            if (fed.feeds >= VIRUS_FEEDS) {
                fed.feeds = 0
                fed.m = virusMass
                if (viruses.size < VIRUS_MAX) {
                    val sp = hypot(e.vx, e.vy)
                    val (ux, uy) = if (sp > 1) Pair(e.vx / sp, e.vy / sp) else {
                        val dx = fed.x - e.x; val dy = fed.y - e.y
                        val d = hypot(dx, dy).let { if (it == 0.0) 1.0 else it }
                        Pair(dx / d, dy / d)
                    }
                    val shot = newVirus(fed.x, fed.y, ux * VIRUS_SHOT_SPEED, uy * VIRUS_SHOT_SPEED)
                    shot.shooter = e.owner
                    viruses.add(shot)
                }
            }
        }
        ejected.clear(); ejected.addAll(keep)
    }

    fun updateViruses() {
        for (v in viruses) {
            if (v.vx != 0.0 || v.vy != 0.0) {
                val r = radius(v.m)
                v.x = clamp(v.x + v.vx * DT, r, world - r); v.y = clamp(v.y + v.vy * DT, r, world - r)
                v.vx *= 0.92; v.vy *= 0.92
                if (abs(v.vx) + abs(v.vy) < 2) { v.vx = 0.0; v.vy = 0.0 }
            }
        }
    }

    fun eatEjected(now: Double) {
        if (ejected.isEmpty()) return
        val cells = players.values.filter { !isAway(it) }.flatMap { it.cells }
        val keep = ArrayList<Ejected>()
        for (e in ejected) {
            if (now - e.born < 0.25) { keep.add(e); continue }
            var eater: Cell? = null
            for (c in cells) {
                if (c.m <= e.m) continue
                val r = radius(c.m)
                val dx = e.x - c.x; val dy = e.y - c.y
                if (abs(dx) < r && abs(dy) < r && dx * dx + dy * dy < r * r) { eater = c; break }
            }
            if (eater != null) eater.m = min(maxCellMass, eater.m + e.m) else keep.add(e)
        }
        ejected.clear(); ejected.addAll(keep)
    }

    /** Una célula grande toca un virus: absorbe su masa y explota en trozos. */
    fun popCell(p: Player, c: Cell, vmass: Double, now: Double) {
        c.m = min(maxCellMass, c.m + vmass)
        val slots = maxCells - p.cells.size
        if (slots <= 0) return
        val pieces = min(slots, (c.m * 0.5 / 12).toInt())
        if (pieces <= 0) return
        val pieceMass = c.m * 0.5 / pieces
        val total = c.m
        c.m -= pieceMass * pieces
        val t = now + mergeDelay(total)
        c.mergeAt = max(c.mergeAt, t)
        val r = radius(c.m)
        val base = uniform(0.0, 2 * PI)
        for (i in 0 until pieces) {
            val a = base + 2 * PI * i / pieces
            val n = makeCell(c.x + cos(a) * r * 0.3, c.y + sin(a) * r * 0.3, pieceMass, t)
            val sp = 750 + uniform(0.0, 150.0)
            n.vx = cos(a) * sp; n.vy = sin(a) * sp
            p.cells.add(n)
        }
    }

    fun virusHits(now: Double) {
        val gone = HashSet<Int>()
        for (p in players.values) {
            if (isAway(p) || shielded(p)) continue
            for (c in ArrayList(p.cells)) {
                val r = radius(c.m)
                for (v in viruses) {
                    if (v.id in gone || c.m < v.m * 1.33) continue
                    val vr = radius(v.m)
                    if (hypot(c.x - v.x, c.y - v.y) < r - vr * 0.4) {
                        gone.add(v.id)
                        popCell(p, c, v.m, now)
                        val shooter = v.shooter?.let { players[it] }
                        if (shooter != null && shooter !== p) {
                            shooter.lifeVirusHits++
                            shooter.lifeBonus += VIRUS_HIT_BONUS
                        }
                        break
                    }
                }
            }
        }
        if (gone.isNotEmpty()) viruses.removeAll { it.id in gone }
    }

    fun playerCollisions() {
        // Los ausentes y los recién aparecidos (con escudo) ni comen ni son comidos
        val allc = players.values.filter { !isAway(it) && !shielded(it) }
            .flatMap { p -> p.cells.map { Pair(p, it) } }.sortedByDescending { it.second.m }
        for (i in allc.indices) {
            val (pa, a) = allc[i]
            if (a.m <= 0) continue
            var ra = radius(a.m)
            for (j in i + 1 until allc.size) {
                val (pb, b) = allc[j]
                if (pb === pa || b.m <= 0 || a.m < b.m * eatRatio || pb.god) continue
                val lim = ra - radius(b.m) * 0.4
                val dx = b.x - a.x; val dy = b.y - a.y
                if (abs(dx) > lim || abs(dy) > lim) continue
                if (dx * dx + dy * dy < lim * lim) {
                    if (now - pa.lastSplitT < 2.0) {
                        pa.lifeSplitKills++
                        pa.lifeBonus += b.m * SPLIT_KILL_BONUS
                    }
                    a.m = min(maxCellMass, a.m + b.m)
                    b.m = 0.0
                    pa.eaten++
                    ra = radius(a.m)
                }
            }
        }
        for (p in players.values) p.cells.removeAll { it.m <= 0 }
    }

    fun checkDeaths(now: Double) {
        for (p in ArrayList(players.values)) {
            if (p.cells.isNotEmpty()) {
                p.maxMass = max(p.maxMass, totalMass(p))
                p.lastX = centerX(p); p.lastY = centerY(p)
                if (p.bot && !p.evaluated && now - p.born >= LIFE_EVAL) {
                    brain.finishLife(p)
                    if (training) spawnPlayer(p)
                }
            } else if (p.alive) {
                p.alive = false
                if (p.bot) brain.finishLife(p)
                p.death = Death(Math.round(p.maxMass).toInt(), Math.round(now - p.born).toInt(), p.eaten)
                p.respawnAt = now + 3
            } else if (p.bot && now >= p.respawnAt) {
                spawnPlayer(p)
            }
        }
    }

    fun replenish() {
        while (food.size < foodCount) spawnFood()
        while (viruses.size < virusCount) viruses.add(newVirus())
    }

    /** Si un jugador ocupa más de maxShare del mapa, pierde masa rápido hasta volver al límite. */
    fun limitSize(p: Player) {
        if (maxShare <= 0 || p.cells.isEmpty()) return
        val limit = maxShare * world * world / (100 * PI)
        val total = totalMass(p)
        if (total <= limit) return
        val target = total - (total - limit) * min(1.0, 1.5 * DT)
        val f = target / total
        for (c in p.cells) c.m *= f
    }

    // ───── Un paso de la simulación ─────
    fun step() {
        now += DT
        players.values.removeAll { !it.bot && now - it.lastSeen > PLAYER_TIMEOUT && !(it.awayUntil?.let { u -> u > now } ?: false) }
        for (p in ArrayList(players.values)) {
            if (p.cells.isEmpty() || p.frozen || isAway(p)) continue
            if (p.bot) {
                if (p.kind == "neural") brain.think(p, now) else classicThink(p, now)
            }
            if (p.splitReq > 0) { p.splitReq--; splitPlayer(p, now) }
            if (p.eject && now - p.lastEject >= 0.1) { p.lastEject = now; ejectMass(p, now) }
            movePlayer(p, now)
            eatFood(p)
            limitSize(p)
        }
        updateEjected()
        updateViruses()
        eatEjected(now)
        virusHits(now)
        playerCollisions()
        checkDeaths(now)
        replenish()
    }

    // ───── Bots de reglas fijas ─────
    fun classicThink(p: Player, now: Double) {
        if (now < p.nextThink) return
        p.nextThink = now + uniform(0.2, 0.35)
        val me = p.cells.maxByOrNull { it.m } ?: return
        val mx = me.x; val my = me.y; val mm = me.m
        val mr = radius(mm)
        var fx = 0.0; var fy = 0.0
        var prey: Cell? = null; var preyScore = 0.0; var preyD = 0.0
        for (q in players.values) {
            if (q === p) continue
            for (c in q.cells) {
                val dx = c.x - mx; val dy = c.y - my
                val d = hypot(dx, dy).let { if (it == 0.0) 1.0 else it }
                if (c.m > mm * eatRatio && d < radius(c.m) + mr + 350) {
                    fx -= dx / (d * d); fy -= dy / (d * d)
                } else if (mm > c.m * eatRatio && d < 700) {
                    val s = c.m / d
                    if (s > preyScore) { prey = c; preyScore = s; preyD = d }
                }
            }
        }
        if (mm > virusMass * 1.33) {
            for (v in viruses) {
                val dx = v.x - mx; val dy = v.y - my
                val d = hypot(dx, dy).let { if (it == 0.0) 1.0 else it }
                if (d < mr + radius(v.m) + 120) { fx -= dx / (d * d) * 0.8; fy -= dy / (d * d) * 0.8 }
            }
        }
        var tx: Double; var ty: Double
        if (fx != 0.0 || fy != 0.0) {
            val n = hypot(fx, fy).let { if (it == 0.0) 1.0 else it }
            tx = mx + fx / n * 600; ty = my + fy / n * 600
        } else if (prey != null) {
            tx = prey.x; ty = prey.y
            if (p.cells.size < 4 && mm / 2 > prey.m * eatRatio && preyD < radius(mm / 2) * 4 && rnd.nextDouble() < 0.5) p.splitReq = 1
        } else {
            var best: Food? = null; var bd = 1200.0 * 1200.0
            for (f in food) {
                val d2 = (f.x - mx) * (f.x - mx) + (f.y - my) * (f.y - my)
                if (d2 < bd) { best = f; bd = d2 }
            }
            if (best != null) { tx = best.x; ty = best.y } else {
                val wx = p.wanderX
                if (wx == null || hypot(wx - mx, p.wanderY - my) < 100) {
                    p.wanderX = uniform(200.0, world - 200); p.wanderY = uniform(200.0, world - 200)
                }
                tx = p.wanderX!!; ty = p.wanderY
            }
        }
        p.tx = clamp(tx, 0.0, world); p.ty = clamp(ty, 0.0, world)
    }

    // ───── Pausa ─────
    fun pauseGame(reason: String, seconds: Double?) {
        pauseReason = reason
        pauseUntil = seconds?.let { System.currentTimeMillis() / 1000.0 + it }
    }

    fun resumeGame() { pauseReason = null; pauseUntil = null }

    fun pauseInfo(): Map<String, Any?>? {
        val r = pauseReason ?: return null
        val left = pauseUntil?.let { max(0, (it - System.currentTimeMillis() / 1000.0).toInt()) }
        return mapOf("reason" to r, "left" to left)
    }

    /** Lo que hace el bucle en cada paso: acabar la pausa si toca, y avanzar si no hay pausa. */
    fun tick() {
        val until = pauseUntil
        if (pauseReason != null && until != null && System.currentTimeMillis() / 1000.0 >= until) resumeGame()
        if (pauseReason == null) step()
    }

    // ───── Reglas ─────
    fun setRule(name: String, value: Double): Double {
        val r = rules[name] ?: throw IllegalArgumentException(name)
        var v = clamp(value, r.lo, r.hi)
        if (r.isInt) v = Math.round(v).toDouble()
        r.set(v)
        if (name == "world") {
            for (p in players.values) {
                for (c in p.cells) {
                    val rr = min(radius(c.m), v / 2)
                    c.x = clamp(c.x, rr, v - rr); c.y = clamp(c.y, rr, v - rr)
                }
                p.tx = clamp(p.tx, 0.0, v); p.ty = clamp(p.ty, 0.0, v)
                p.wanderX = null
            }
            for (f in food) if (f.x > v - 20 || f.y > v - 20) { f.x = uniform(20.0, v - 20); f.y = uniform(20.0, v - 20) }
            for (vr in viruses) { vr.x = clamp(vr.x, 20.0, v - 20); vr.y = clamp(vr.y, 20.0, v - 20) }
            for (e in ejected) { e.x = clamp(e.x, 20.0, v - 20); e.y = clamp(e.y, 20.0, v - 20) }
        }
        return v
    }

    // ───── Mundo nuevo ─────
    fun newWorld(neural: Int, classic: Int) {
        players.clear(); food.clear(); viruses.clear(); ejected.clear(); kicked.clear()
        resumeGame()
        repeat(foodCount) { spawnFood() }
        repeat(virusCount) { viruses.add(newVirus()) }
        val names = BOT_NAMES.shuffled(rnd)
        for (i in 0 until neural + classic) {
            val name = if (i < names.size) names[i] else uniqueName("Bot")
            createPlayer(name, randomColor(), bot = true, kind = if (i < neural) "neural" else "classic")
        }
    }

    // ───── Relevo: todo el estado de la partida, para que otro móvil la continúe ─────
    /**
     * El estado completo (sin los cerebros de los bots: el nuevo anfitrión les da los suyos).
     * light: sin comida ni masa suelta (la comida se vuelve a sembrar al restaurar), para mandarlo
     * por Bluetooth: pasa de ~9 KB a ~1–2 KB.
     */
    fun snapshot(light: Boolean = false): Map<String, Any?> {
        fun r(d: Double) = Math.round(d * 10) / 10.0
        return linkedMapOf(
            "now" to now, "counter" to counter,
            "rules" to rules.mapValues { it.value.get() },
            "food_count" to foodCount, "virus_count" to virusCount,
            "pause" to pauseReason?.let { linkedMapOf("reason" to it, "left" to pauseUntil?.let { u -> u - System.currentTimeMillis() / 1000.0 }) },
            "banned" to LinkedHashMap(banned),
            "food" to if (light) emptyList() else food.map { listOf(Math.round(it.x), Math.round(it.y), it.h) },
            "viruses" to viruses.map { listOf(it.id, r(it.x), r(it.y), r(it.m), it.feeds, r(it.vx), r(it.vy), it.shooter) },
            "ejected" to if (light) emptyList<Any>() else ejected.map { listOf(it.id, r(it.x), r(it.y), r(it.vx), r(it.vy), it.m, it.color, it.born, it.owner) },
            "players" to players.values.map { p ->
                linkedMapOf(
                    "id" to p.id, "name" to p.name, "base" to p.baseName, "color" to p.color, "bot" to p.bot, "kind" to p.kind,
                    "owner" to p.owner, "cells" to p.cells.map { listOf(it.id, r(it.x), r(it.y), it.m, r(it.vx), r(it.vy), it.mergeAt) },
                    "tx" to r(p.tx), "ty" to r(p.ty), "alive" to p.alive, "born" to p.born, "max" to p.maxMass,
                    "eaten" to p.eaten, "death" to p.death?.toMap(), "respawn" to p.respawnAt, "shield" to p.shieldUntil,
                    "away" to p.awayUntil, "frozen" to p.frozen, "god" to p.god, "speed" to p.speedMult,
                    "last" to listOf(r(p.lastX), r(p.lastY)))
            })
    }

    fun restore(st: Map<String, Any?>) {
        now = st["now"].asD() ?: 0.0
        counter = st["counter"].asI() ?: 0
        st["rules"].asMap()?.forEach { (k, v) -> if (k in rules) v.asD()?.let { rules[k]!!.set(it) } }
        foodCount = st["food_count"].asI() ?: foodCount
        virusCount = st["virus_count"].asI() ?: virusCount
        resumeGame()
        st["pause"].asMap()?.let { pz -> pauseGame((pz["reason"] as? String) ?: "", pz["left"].asD()?.coerceAtLeast(0.0)) }
        banned.clear(); st["banned"].asMap()?.forEach { (k, v) -> banned[k] = v.toString() }
        food.clear()
        st["food"].asList()?.forEach { f -> f.asList()?.let { food.add(Food(it[0].asD() ?: 0.0, it[1].asD() ?: 0.0, it[2].asI() ?: 0)) } }
        viruses.clear()
        st["viruses"].asList()?.forEach { v -> v.asList()?.let {
            viruses.add(Virus(it[0].asI() ?: newId(), it[1].asD() ?: 0.0, it[2].asD() ?: 0.0, it[3].asD() ?: virusMass,
                it[4].asI() ?: 0, it[5].asD() ?: 0.0, it[6].asD() ?: 0.0, it.getOrNull(7) as? String)) } }
        ejected.clear()
        st["ejected"].asList()?.forEach { e -> e.asList()?.let {
            ejected.add(Ejected(it[0].asI() ?: newId(), it[1].asD() ?: 0.0, it[2].asD() ?: 0.0, it[3].asD() ?: 0.0, it[4].asD() ?: 0.0,
                it[5].asD() ?: EJECT_MASS, it[6] as? String ?: "#888888", it[7].asD() ?: now, it[8] as? String ?: "")) } }
        players.clear()
        for (item in st["players"].asList() ?: emptyList()) {
            val m = item.asMap() ?: continue
            val id = m["id"] as? String ?: continue
            val bot = m["bot"] == true
            val p = Player(id, m["name"] as? String ?: "?", m["color"] as? String ?: "#888888", bot, m["kind"] as? String)
            p.baseName = m["base"] as? String ?: p.name
            p.owner = m["owner"] as? String ?: ""
            m["cells"].asList()?.forEach { c -> c.asList()?.let {
                p.cells.add(Cell(it[0].asI() ?: newId(), it[1].asD() ?: 0.0, it[2].asD() ?: 0.0, it[3].asD() ?: 1.0,
                    it[4].asD() ?: 0.0, it[5].asD() ?: 0.0, it[6].asD() ?: 0.0)) } }
            p.tx = m["tx"].asD() ?: world / 2; p.ty = m["ty"].asD() ?: world / 2
            p.alive = m["alive"] == true; p.born = m["born"].asD() ?: now
            p.maxMass = m["max"].asD() ?: 0.0; p.eaten = m["eaten"].asI() ?: 0
            p.death = m["death"].asMap()?.let { Death(it["maxMass"].asI() ?: 0, it["time"].asI() ?: 0, it["eaten"].asI() ?: 0) }
            p.respawnAt = m["respawn"].asD() ?: 0.0; p.shieldUntil = m["shield"].asD() ?: 0.0
            p.awayUntil = m["away"].asD()
            p.frozen = m["frozen"] == true; p.god = m["god"] == true; p.speedMult = m["speed"].asD() ?: 1.0
            m["last"].asList()?.let { p.lastX = it[0].asD() ?: 0.0; p.lastY = it[1].asD() ?: 0.0 }
            p.lastSeen = now
            if (bot && p.kind == "neural") { p.genome = brain.assign(); p.evaluated = true }   // su vida actual ya no cuenta
            players[id] = p
        }
        while (food.size < foodCount) spawnFood()
        val maxId = maxOf(players.values.flatMap { it.cells }.maxOfOrNull { it.id } ?: 0,
                          viruses.maxOfOrNull { it.id } ?: 0, ejected.maxOfOrNull { it.id } ?: 0)
        counter = maxOf(counter, maxId)
    }

    // ───── Lo que se ve ─────
    private fun r1(d: Double) = Math.round(d * 10) / 10.0

    fun ranking(): List<Player> = players.values.filter { it.cells.isNotEmpty() }.sortedByDescending { totalMass(it) }

    /** Lo que se ve desde (cx, cy): un rectángulo de 2·vw × 2·vh. */
    fun buildView(cx: Double, cy: Double, vw: Double, vh: Double, me: Player? = null): MutableMap<String, Any?> {
        val x0 = cx - vw; val x1 = cx + vw; val y0 = cy - vh; val y1 = cy + vh
        fun visible(x: Double, y: Double, r: Double) = x + r > x0 && x - r < x1 && y + r > y0 && y - r < y1
        val outPlayers = ArrayList<Any?>()
        for (q in players.values) {
            val cs = ArrayList<Any?>()
            for (c in q.cells) {
                val r = radius(c.m)
                if (q === me || visible(c.x, c.y, r)) cs.add(listOf(c.id, r1(c.x), r1(c.y), r1(r)))
            }
            if (cs.isNotEmpty()) {
                val e = linkedMapOf<String, Any?>("id" to q.id, "n" to q.name, "c" to q.color, "cells" to cs)
                if (isAway(q)) e["a"] = 1 else if (shielded(q)) e["s"] = 1
                outPlayers.add(e)
            }
        }
        val rank = ranking()
        return linkedMapOf(
            "players" to outPlayers,
            "food" to food.filter { visible(it.x, it.y, 10.0) }.map { listOf(Math.round(it.x), Math.round(it.y), it.h) },
            "ejected" to ejected.filter { visible(it.x, it.y, 20.0) }.map { listOf(it.id, r1(it.x), r1(it.y), it.color) },
            "viruses" to viruses.filter { visible(it.x, it.y, radius(it.m)) }.map { listOf(it.id, r1(it.x), r1(it.y), r1(radius(it.m))) },
            "lb" to rank.take(10).map { q ->
                linkedMapOf<String, Any?>("id" to q.id, "n" to q.name, "m" to totalMass(q).toInt()).also { if (isAway(q)) it["a"] = 1 }
            },
            "rank" to (rank.indexOfFirst { it === me } + 1),
            "paused" to pauseInfo(),
            "world" to world.toInt(),
            // Reloj del juego: la ventana calcula con él la velocidad de cada célula y la sigue
            // moviendo entre una imagen y la siguiente (si no, en un invitado iría a tirones)
            "t" to Math.round(now * 1000) / 1000.0,
        )
    }

    fun buildState(p: Player, vw: Double, vh: Double): MutableMap<String, Any?> {
        val cx = if (p.cells.isNotEmpty()) centerX(p) else p.lastX
        val cy = if (p.cells.isNotEmpty()) centerY(p) else p.lastY
        return buildView(cx, cy, vw, vh, me = p).also { it["mass"] = totalMass(p).toInt() }
    }

    /** Lo que ve un espectador: sigue a un jugador (o al primero) o mira el mapa entero. */
    fun buildSpectatorView(follow: String?, overview: Boolean, vw: Double, vh: Double): MutableMap<String, Any?> {
        val alive = players.values.filter { it.cells.isNotEmpty() && !isAway(it) }.sortedByDescending { totalMass(it) }
        if (overview || alive.isEmpty()) {
            val half = world / 2
            return buildView(half, half, half + 200, half + 200).also { it["cam"] = listOf(half, half); it["focus"] = null }
        }
        val target = alive.firstOrNull { it.id == follow } ?: alive[0]
        val cx = centerX(target); val cy = centerY(target)
        return buildView(cx, cy, vw, vh).also {
            it["cam"] = listOf(r1(cx), r1(cy))
            it["focus"] = linkedMapOf("id" to target.id, "n" to target.name, "m" to totalMass(target).toInt(),
                                      "r" to r1(target.cells.sumOf { c -> radius(c.m) }), "pos" to alive.indexOf(target) + 1)
        }
    }
}
