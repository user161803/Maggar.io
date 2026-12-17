package io.maggar.engine

import kotlin.math.PI
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.exp
import kotlin.math.hypot
import kotlin.math.ln
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sin
import kotlin.math.tanh

/** Un cerebro: los pesos de la red y de quién viene. */
class Genome(val id: Int, val w: DoubleArray, val parent: Int?, val trial: String)

/** Un cerebro de la reserva, con las notas de sus últimas vidas. */
class PoolEntry(val id: Int, var w: DoubleArray, val parent: Int?, var fits: MutableList<Double>, var evals: Int)

/**
 * Los bots que aprenden (neuroevolución), igual que en server.py: una red pequeña puntúa las
 * 8 direcciones; los mejores cerebros se guardan en una reserva y cada bot que reaparece recibe
 * uno bueno o una copia mutada. El JSON es el mismo que bots_brain.json del ordenador.
 */
class Brain(private val g: Game) {
    companion object {
        const val SECTORS = 8
        const val FEATS = 12
        const val GLOBALS = 7
        const val NN_IN = FEATS * 2 + GLOBALS
        const val NN_HID = 10
        const val NN_OUT = 4
        const val NN_PARAMS = NN_HID * NN_IN + NN_HID + NN_OUT * NN_HID + NN_OUT
        const val POOL_SIZE = 24
        const val FITS_KEPT = 10
        const val PRIOR_FITNESS = 300.0
        const val PRIOR_LIVES = 2
        const val BRAIN_VERSION = 2
        val SECTOR_DX = DoubleArray(SECTORS) { cos(it * 2 * PI / SECTORS) }
        val SECTOR_DY = DoubleArray(SECTORS) { sin(it * 2 * PI / SECTORS) }

        // Índices de los sensores de cada dirección (mismo orden que FEATURE_NAMES)
        const val THREAT = 0; const val PREY = 1; const val JUMP = 2; const val FOOD = 3
        const val VDANGER = 4; const val WALL = 5; const val SPLIT_THREAT = 6; const val COMING = 7
        const val VIRUS = 8; const val VSHOT = 9; const val EJECT = 10; const val OWN = 11

        fun score(e: PoolEntry) = (e.fits.sum() + PRIOR_FITNESS * PRIOR_LIVES) / (e.fits.size + PRIOR_LIVES)

        fun forward(w: DoubleArray, x: DoubleArray): DoubleArray {
            var k = 0
            val hid = DoubleArray(NN_HID)
            for (j in 0 until NN_HID) {
                var acc = 0.0
                for (xi in x) { acc += w[k] * xi; k++ }
                hid[j] = acc
            }
            for (j in 0 until NN_HID) { hid[j] = tanh(hid[j] + w[k]); k++ }
            val out = DoubleArray(NN_OUT)
            for (o in 0 until NN_OUT) {
                var acc = 0.0
                for (h in hid) { acc += w[k] * h; k++ }
                out[o] = acc
            }
            for (o in 0 until NN_OUT) { out[o] += w[k]; k++ }
            return out
        }

        fun sectorOf(dx: Double, dy: Double): Int {
            val a = atan2(dy, dx) + PI / SECTORS
            val m = ((a % (2 * PI)) + 2 * PI) % (2 * PI)
            return (m / (2 * PI / SECTORS)).toInt() % SECTORS
        }
    }

    val pool = ArrayList<PoolEntry>()
    var nextId = 1
    var lives = 0
    var dirty = false
    private val recent = ArrayDeque<DoubleArray>()   // [neural?1:0, masa máx, divisiones, virus, eyecciones, probado?1:0]

    private fun gauss(sd: Double) = g.rnd.nextGaussian() * sd

    private fun newGenome(w: DoubleArray, parent: Int? = null, trial: String = "child") = Genome(nextId++, w, parent, trial)
    private fun copyOf(e: PoolEntry, trial: String) = Genome(e.id, e.w.copyOf(), e.parent, trial)
    private fun randomWeights() = DoubleArray(NN_PARAMS) { gauss(0.6) }

    private fun tournament(): PoolEntry {
        val group = pool.shuffled(g.rnd).take(min(3, pool.size))
        return group.maxByOrNull { score(it) }!!
    }

    private fun mutate(w: DoubleArray): DoubleArray {
        val out = w.copyOf()
        for (i in out.indices) {
            val r = g.rnd.nextDouble()
            if (r < 0.005) out[i] = gauss(0.6) else if (r < 0.08) out[i] += gauss(0.12)
        }
        return out
    }

    private fun child(): Genome {
        val a = tournament()
        var w = a.w
        if (g.rnd.nextDouble() < 0.3) {
            val b = tournament()
            w = DoubleArray(w.size) { if (g.rnd.nextDouble() < 0.5) a.w[it] else b.w[it] }
        }
        return newGenome(mutate(w), a.id)
    }

    /** Elige el cerebro para un bot que (re)aparece (partida normal, no entrenamiento). */
    fun assign(): Genome {
        if (pool.size < 6) {
            if (pool.isNotEmpty() && g.rnd.nextDouble() < 0.5) {
                val parent = tournament()
                return newGenome(mutate(parent.w), parent.id)
            }
            return newGenome(randomWeights(), trial = "random")
        }
        if (g.rnd.nextDouble() < 0.75) return copyOf(pool[g.rnd.nextInt(min(5, pool.size))], "elite")
        return child()
    }

    fun record(genome: Genome, fitness: Double) {
        lives++
        dirty = true
        val e = pool.firstOrNull { it.id == genome.id }
        if (e != null) {
            e.fits = (e.fits + fitness).takeLast(FITS_KEPT).toMutableList()
            e.evals++
        } else {
            pool.add(PoolEntry(genome.id, genome.w, genome.parent, mutableListOf(fitness), 1))
        }
        pool.sortByDescending { score(it) }
        while (pool.size > POOL_SIZE) pool.removeAt(pool.size - 1)
    }

    /** Cierra la «vida» de un bot y, si es neuronal, enseña el resultado a la reserva. */
    fun finishLife(p: Player) {
        if (p.evaluated) return
        p.evaluated = true
        val growth = p.maxMass - g.startMass
        val bonus = min(p.lifeBonus, max(growth, 50.0))
        val genome = p.genome
        val neural = p.kind == "neural" && genome != null
        recent.addLast(doubleArrayOf(if (p.kind == "neural") 1.0 else 0.0, p.maxMass, p.lifeSplitKills.toDouble(),
            p.lifeVirusHits.toDouble(), p.lifeEjects.toDouble(),
            if (genome != null && (genome.trial == "retest" || genome.trial == "elite")) 1.0 else 0.0))
        while (recent.size > 200) recent.removeFirst()
        if (neural) record(genome!!, growth + bonus)
    }

    // ───── Lo que «ve» el bot ─────
    fun sense(p: Player, me: Cell, now: Double): Pair<Array<DoubleArray>, DoubleArray> {
        val mx = me.x; val my = me.y; val mm = me.m
        val mr = g.radius(mm)
        val view = 900 + mr * 2
        val halfR = g.radius(mm / 2)
        val f = Array(SECTORS) { DoubleArray(FEATS) }
        val bigEnemies = ArrayList<Cell>()
        val eat = g.eatRatio

        for (q in g.players.values) {
            if (q === p) continue
            val qCanSplit = q.cells.size < g.maxCells
            for (c in q.cells) {
                if (c.m > g.virusMass * 1.33) bigEnemies.add(c)
                val dx = c.x - mx; val dy = c.y - my
                val reach = view + mr + 1600
                if (dx > reach || dx < -reach || dy > reach || dy < -reach) continue
                val d = hypot(dx, dy).let { if (it == 0.0) 1.0 else it }
                val cr = g.radius(c.m)
                val edge = d - cr - mr
                if (edge > view) continue
                val clos = 1.0 - max(0.0, edge) / view
                val v = f[sectorOf(dx, dy)]
                if (c.m > mm * eat) {
                    v[THREAT] = max(v[THREAT], clos)
                    val hx = q.tx - c.x; val hy = q.ty - c.y
                    val hn = hypot(hx, hy)
                    if (hn > 1) {
                        val approach = (hx * -dx + hy * -dy) / (hn * d)
                        if (approach > 0) v[COMING] = max(v[COMING], clos * approach)
                    }
                    if (qCanSplit && c.m >= g.minSplit && c.m / 2 > mm * eat) {
                        val jumpReach = (900 + g.radius(c.m / 2) * 2.5) / 3 + cr + mr
                        if (d < jumpReach * 1.2) v[SPLIT_THREAT] = max(v[SPLIT_THREAT], 1.0 - d / (jumpReach * 1.2))
                    }
                } else if (mm > c.m * eat) {
                    v[PREY] = max(v[PREY], clos)
                    if (mm / 2 > c.m * eat && d < halfR * 4 + cr) v[JUMP] = max(v[JUMP], clos)
                }
            }
        }

        val foodc = IntArray(SECTORS)
        for (fd in g.food) {
            val dx = fd.x - mx
            if (dx > 600 || dx < -600) continue
            val dy = fd.y - my
            if (dy > 600 || dy < -600) continue
            if (dx * dx + dy * dy < 360000) foodc[sectorOf(dx, dy)]++
        }
        for (s in 0 until SECTORS) f[s][FOOD] = min(1.0, foodc[s] / 12.0)

        for (e in g.ejected) {
            if (e.m >= mm) continue
            val dx = e.x - mx; val dy = e.y - my
            val edge = hypot(dx, dy) - mr
            if (edge < view) {
                val s = sectorOf(dx, dy)
                f[s][EJECT] = max(f[s][EJECT], 1.0 - max(0.0, edge) / view)
            }
        }

        val dangerous = mm > g.virusMass * 1.33
        val canEject = mm >= g.minEject
        for (vr in g.viruses) {
            val dx = vr.x - mx; val dy = vr.y - my
            val d = hypot(dx, dy).let { if (it == 0.0) 1.0 else it }
            val edge = d - g.radius(vr.m) - mr
            if (edge > view) continue
            val clos = 1.0 - max(0.0, edge) / view
            val s = sectorOf(dx, dy)
            f[s][VIRUS] = max(f[s][VIRUS], clos)
            if (dangerous) f[s][VDANGER] = max(f[s][VDANGER], clos)
            if (canEject && edge < 700) {
                val ux = dx / d; val uy = dy / d
                for (c in bigEnemies) {
                    val ex = c.x - vr.x; val ey = c.y - vr.y
                    val ed = hypot(ex, ey)
                    if (ed > 1 && ed < 900 && (ex * ux + ey * uy) / ed > 0.92 && c.m > vr.m * 1.33) {
                        f[s][VSHOT] = max(f[s][VSHOT], clos)
                        break
                    }
                }
            }
        }

        val world = g.world
        for (s in 0 until SECTORS) {
            val ux = SECTOR_DX[s]; val uy = SECTOR_DY[s]
            var t = Double.POSITIVE_INFINITY
            if (ux > 1e-9) t = min(t, (world - mx) / ux) else if (ux < -1e-9) t = min(t, -mx / ux)
            if (uy > 1e-9) t = min(t, (world - my) / uy) else if (uy < -1e-9) t = min(t, -my / uy)
            f[s][WALL] = g.clamp(1.0 - (t - mr) / view, 0.0, 1.0)
        }

        val total = g.totalMass(p)
        var mergeWait = 0.0
        for (c in p.cells) {
            if (c !== me) {
                val dx = c.x - mx; val dy = c.y - my
                if (dx != 0.0 || dy != 0.0) f[sectorOf(dx, dy)][OWN] += c.m / total
            }
            mergeWait = max(mergeWait, c.mergeAt - now)
        }

        val maxThreat = f.maxOf { it[THREAT] }
        val maxSplitThreat = f.maxOf { it[SPLIT_THREAT] }
        val canSplit = if (mm >= g.minSplit && p.cells.size < g.maxCells) 1.0 else 0.0
        val glob = doubleArrayOf(
            ln(mm) / ln(g.maxCellMass), p.cells.size.toDouble() / g.maxCells, canSplit,
            maxThreat, maxSplitThreat, if (canEject) 1.0 else 0.0,
            if (p.cells.size > 1) g.clamp(mergeWait / 30.0, 0.0, 1.0) else 0.0)
        return Pair(f, glob)
    }

    fun think(p: Player, now: Double) {
        if (now < p.nextThink) return
        p.nextThink = now + g.uniform(0.15, 0.25)
        val genome = p.genome ?: assign().also { p.genome = it }
        val me = p.cells.maxByOrNull { it.m } ?: return
        val (feats, glob) = sense(p, me, now)
        val w = genome.w

        val outs = Array(SECTORS) { s ->
            val left = feats[(s - 1 + SECTORS) % SECTORS]; val right = feats[(s + 1) % SECTORS]
            val x = DoubleArray(NN_IN)
            for (i in 0 until FEATS) { x[i] = feats[s][i]; x[FEATS + i] = (left[i] + right[i]) * 0.5 }
            for (i in 0 until GLOBALS) x[2 * FEATS + i] = glob[i]
            forward(w, x)
        }
        var best = 0
        for (s in 1 until SECTORS) if (outs[s][0] > outs[best][0]) best = s
        val top = outs[best][0]
        var vx = 0.0; var vy = 0.0
        for (s in 0 until SECTORS) {
            val k = exp(max(-20.0, (outs[s][0] - top) * 3))
            vx += k * SECTOR_DX[s]; vy += k * SECTOR_DY[s]
        }
        var n = hypot(vx, vy)
        if (n < 1e-6) { vx = SECTOR_DX[best]; vy = SECTOR_DY[best]; n = 1.0 }

        val splitO = outs[best][1]; val ejectO = outs[best][2]; val brakeO = outs[best][3]
        val dist = 10 + 590 / (1 + exp(brakeO - 3))
        p.tx = g.clamp(me.x + vx / n * dist, 0.0, g.world)
        p.ty = g.clamp(me.y + vy / n * dist, 0.0, g.world)

        if (splitO > 0 && glob[2] != 0.0 && now - p.lastSplit > 0.5) {
            p.splitReq = 1 + (if (splitO > 1.5) 1 else 0) + (if (splitO > 3.0) 1 else 0)
            p.lastSplit = now
        }
        p.eject = ejectO > 0 && glob[5] > 0
    }

    // ───── Guardar y cargar (mismo formato que bots_brain.json) ─────
    private fun r(x: Double, nd: Int): Double { val f = Math.pow(10.0, nd.toDouble()); return Math.round(x * f) / f }

    fun toJson(): String = Json.stringify(linkedMapOf(
        "version" to BRAIN_VERSION, "shape" to listOf(NN_IN, NN_HID, NN_OUT),
        "next_id" to nextId, "lives" to lives,
        "pool" to pool.map { e ->
            linkedMapOf("id" to e.id, "parent" to e.parent, "evals" to e.evals,
                        "fits" to e.fits.map { r(it, 1) }, "w" to e.w.map { r(it, 5) })
        }))

    /** Carga un bots_brain.json. Devuelve false si no vale (otra versión o roto). */
    fun load(text: String): Boolean {
        val data = try { Json.parse(text).asMap() } catch (e: Exception) { null } ?: return false
        if (data["version"].asI() != BRAIN_VERSION) return false
        val shape = data["shape"].asList()?.map { it.asI() }
        if (shape != listOf(NN_IN, NN_HID, NN_OUT)) return false
        pool.clear()
        for (item in data["pool"].asList() ?: emptyList()) {
            val m = item.asMap() ?: continue
            val w = m["w"].asList()?.map { it.asD() ?: 0.0 } ?: continue
            val fits = m["fits"].asList()?.mapNotNull { it.asD() } ?: continue
            if (w.size != NN_PARAMS || fits.isEmpty()) continue
            val id = m["id"].asI() ?: continue
            pool.add(PoolEntry(id, w.toDoubleArray(), m["parent"].asI(), fits.toMutableList(), m["evals"].asI() ?: fits.size))
        }
        nextId = max(data["next_id"].asI() ?: 1, (pool.maxOfOrNull { it.id } ?: 0) + 1)
        lives = data["lives"].asI() ?: 0
        pool.sortByDescending { score(it) }
        return true
    }

    fun reset() {
        pool.clear(); nextId = 1; lives = 0; recent.clear(); dirty = true
    }

    fun summary(): String {
        fun avg(xs: List<Double>) = if (xs.isEmpty()) "–" else String.format(java.util.Locale.ROOT, "%.0f", xs.average())
        val neural = recent.filter { it[0] == 1.0 }.map { it[1] }
        val classic = recent.filter { it[0] == 0.0 }.map { it[1] }
        val sb = StringBuilder("$lives lives learned from, ${pool.size} brains in the pool.")
        if (pool.isNotEmpty()) {
            val e = pool[0]
            sb.append(" Best brain #${e.id}: average peak mass ${String.format(java.util.Locale.ROOT, "%.0f", e.fits.average() + g.startMass)}" +
                      " over ${e.fits.size} ${if (e.fits.size == 1) "life" else "lives"}.")
        }
        val proven = recent.filter { it[0] == 1.0 && it[5] == 1.0 }.map { it[1] }
        sb.append(" Recent average peak mass: neural ${avg(neural)} (${neural.size} lives; proven brains" +
                  " ${avg(proven)}), classic ${avg(classic)} (${classic.size} lives).")
        val tricks = recent.filter { it[0] == 1.0 }
        if (tricks.isNotEmpty()) {
            fun per100(i: Int) = String.format(java.util.Locale.ROOT, "%.0f", 100 * tricks.sumOf { it[i] } / tricks.size)
            sb.append(" Tricks per 100 neural lives: ${per100(2)} split kills, ${per100(3)} virus hits, ${per100(4)} mass ejects.")
        }
        return sb.toString()
    }
}
