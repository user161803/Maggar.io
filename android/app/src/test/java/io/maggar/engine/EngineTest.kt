package io.maggar.engine

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.cos
import kotlin.math.sin

class JsonTest {
    @Test fun roundTrip() {
        val text = """{"a":1,"b":[1.5,-2,"x\"y\n",true,false,null],"c":{"d":"ñ📢"},"e":1.0E-5,"f":12345678901}"""
        val v = Json.parse(text).asMap()!!
        assertEquals(1, v["a"])
        assertEquals(listOf(1.5, -2, "x\"y\n", true, false, null), v["b"])
        assertEquals("ñ📢", v["c"].asMap()!!["d"])
        assertEquals(1e-5, v["e"].asD()!!, 1e-12)
        assertEquals(12345678901L, v["f"])
        assertEquals(v, Json.parse(Json.stringify(v)))
        assertEquals("[3,2.5,null]", Json.stringify(listOf(3.0, 2.5, Double.NaN)))
    }

    @Test fun helpers() {
        assertEquals(5.0, "5".asD())
        assertNull("x".asD())
        assertNull(Double.NaN.asD())
        assertNull("[]".let { Json.parse(it) }.asMap())
    }
}

class BrainTest {
    @Test fun forwardMatchesPython() {
        val w = DoubleArray(Brain.NN_PARAMS) { sin(it * 0.37) * 0.8 }
        val x = DoubleArray(Brain.NN_IN) { cos(it * 1.3) * 0.5 }
        val out = Brain.forward(w, x)
        val expected = doubleArrayOf(-1.4375802621266718, 1.836863311128908, 1.1666794804578897, -1.2173762278136677)
        for (i in out.indices) assertEquals(expected[i], out[i], 1e-12)
    }

    @Test fun sectorsMatchPython() {
        val pts = listOf(1.0 to 0.0, 1.0 to 1.0, 0.0 to 1.0, -1.0 to 1.0, -1.0 to 0.0, -1.0 to -1.0, 0.0 to -1.0,
                         1.0 to -1.0, 1.0 to 0.4, 1.0 to 0.42, -1.0 to -0.0001)
        assertEquals(listOf(0, 1, 2, 3, 4, 5, 6, 7, 0, 1, 4), pts.map { Brain.sectorOf(it.first, it.second) })
    }

    @Test fun learnsAndSavesInLinuxFormat() {
        val g = Game(7)
        g.newWorld(8, 2)
        repeat(30 * 60 * 3) { g.step() }
        // Forzamos el final de unas cuantas vidas para que la reserva aprenda
        for (p in g.players.values) if (p.bot) g.brain.finishLife(p)
        assertTrue(g.brain.pool.isNotEmpty())
        val text = g.brain.toJson()
        val data = Json.parse(text).asMap()!!
        assertEquals(2, data["version"])
        assertEquals(listOf(31, 10, 4), data["shape"])
        val again = Brain(Game(1))
        assertTrue(again.load(text))
        assertEquals(g.brain.pool.size, again.pool.size)
        assertEquals(g.brain.lives, again.lives)
        assertFalse(again.load("""{"version":1}"""))
        assertFalse(again.load("no es json"))
    }
}

class GameTest {
    @Test fun botsPlayForAWhile() {
        val g = Game(42)
        g.newWorld(6, 2)
        assertEquals(8, g.players.size)
        repeat(30 * 120) { g.step() }
        assertEquals(1000, g.food.size)
        assertTrue(g.viruses.size >= 20)
        val grew = g.players.values.any { it.maxMass > 30 }
        assertTrue("algún bot debería haber crecido", grew)
        for (p in g.players.values) for (c in p.cells) {
            val r = g.radius(c.m)
            assertTrue(c.x >= r - 1e-6 && c.x <= g.world - r + 1e-6)
            assertTrue(c.m > 0 && c.m <= g.maxCellMass)
        }
    }

    @Test fun humanEatsFoodAndSplits() {
        val g = Game(3)
        g.newWorld(0, 0)
        val p = g.createPlayer("Ana", "#ff0000")
        p.shieldUntil = 0.0
        g.setRule("start_mass", 100.0)
        g.spawnPlayer(p)
        p.tx = p.cells[0].x + 500; p.ty = p.cells[0].y
        repeat(60) { g.step() }
        p.lastSeen = g.now
        p.splitReq = 1
        g.step()
        assertEquals(2, p.cells.size)
        // La vista lleva lo que pinta la ventana
        val v = g.buildState(p, 800.0, 600.0)
        for (k in listOf("players", "food", "ejected", "viruses", "lb", "rank", "paused", "world", "mass")) assertTrue(k in v)
        assertEquals(1, v["rank"])
    }

    @Test fun shieldedPlayersAreNotEaten() {
        val g = Game(5)
        g.newWorld(0, 0)
        val big = g.createPlayer("Grande", "#00ff00")
        val small = g.createPlayer("Peque", "#0000ff")
        big.cells[0].m = 1000.0
        big.shieldUntil = 0.0
        big.cells[0].x = 3000.0; big.cells[0].y = 3000.0
        small.cells[0].x = 3000.0; small.cells[0].y = 3000.0
        big.tx = 3000.0; big.ty = 3000.0; small.tx = 3000.0; small.ty = 3000.0
        g.step()
        assertEquals(1, small.cells.size)           // tiene escudo al aparecer
        small.shieldUntil = 0.0
        g.step()
        assertTrue(small.cells.isEmpty())
        assertEquals(1, big.eaten)
    }

    @Test fun maxShareShrinks() {
        val g = Game(9)
        g.newWorld(0, 0)
        val p = g.createPlayer("Enorme", "#123456")
        p.cells[0].m = 20000.0
        val limit = g.maxShare * g.world * g.world / (100 * Math.PI)
        repeat(30 * 10) { p.lastSeen = g.now; g.step() }
        assertTrue(g.totalMass(p) < limit * 1.05)
    }

    @Test fun pauseStopsTheClock() {
        val g = Game(1)
        g.newWorld(2, 0)
        g.pauseGame("cena", null)
        val t = g.now
        repeat(10) { g.tick() }
        assertEquals(t, g.now, 0.0)
        assertNotNull(g.pauseInfo())
        g.resumeGame()
        g.tick()
        assertTrue(g.now > t)
    }

    @Test fun spectatorView() {
        val g = Game(11)
        g.newWorld(3, 0)
        g.step()
        val v = g.buildSpectatorView(null, false, 800.0, 600.0)
        assertNotNull(v["focus"])
        assertEquals(2, (v["cam"] as List<*>).size)
        val all = g.buildSpectatorView(null, true, 800.0, 600.0)
        assertNull(all["focus"])
    }

    @Test fun worldRuleKeepsThingsInside() {
        val g = Game(2)
        g.newWorld(5, 0)
        repeat(30) { g.step() }
        assertEquals(2000.0, g.setRule("world", 2000.0), 0.0)
        for (p in g.players.values) for (c in p.cells) assertTrue(c.x <= 2000 && c.y <= 2000)
        assertEquals(1000.0, g.setRule("world", 10.0), 0.0)
    }
}

class AdminKeyTest {
    private val salt = "00112233445566778899aabbccddeeff"
    private val pub = "31e567e1d3fc751ee36d90d35b63f01e5768c4d6af9a07cdf0e8ef87828a68c4a68773795c2884d8e98d7ef843052020f0f577a943ca2107234f5ced5dc461ed4b7710dc92acbd5367e2adcf211ebab386c88c0cd0ed727f8f6a1d22fc76f54ee3e125385ee3d52c07ff8863e93c3fb3921206731371fb178c6b2a177964c103d35c192279aec63ae749b5b4d6b303adf9529ee23b64942962a601465b5a307b3bf0c747086afc19e5bd2406364180eb2299f13ced959b75be3ce9c522c78ffaa036ca5d219f4d1b27989f36c8a9dbd10ea00f791ca48ab0bdeaa57771387128b7c1fc2c0a705a222eec909fa0cfdb79a43974ad8b06b52297e382b20f0c70ed"

    @Test fun sameKeysAsTheLinuxApp() {
        val x = AdminKey.privateKey("clave-de-prueba", salt)
        assertEquals("4e3d184bd65a6000850b3e4e177b63178d59ae134f6f5da0f9e3ec7804a0d63cf56c7f7d18e6b93c1ac30b747cbffdd36d9c409d7b7a8c170ae227a42e089ffc", x.toString(16))
        assertEquals(pub, AdminKey.publicKey(x))
        val (e, s) = AdminKey.sign(x, "hola")
        assertTrue(AdminKey.verify(pub, "hola", e, s))
        assertFalse(AdminKey.verify(pub, "adiós", e, s))
    }

    @Test fun verifiesASignatureMadeInPython() {
        val e = "3860d6ca7dffbc7e693f23ad91b5a1f14d13b00b199ad206e899d79ef0369be0"
        val s = "7989396642c634d613cff8c6cef6910af84f7162627df4c890679dd45185e1434baee1dea00820183e924667809301e2c1cf2381dd89503a7f6221441198eb4094ed4b0ea4f409ccdc43fad591364b87245551030a4096eafa0825a494a413202457d60af2ec6a3e9d2920a6842a3cc51533b52da98ef329a69f93509e28db617cb7d42c7750dcd460d20b12cd871684a9b90fee27ff4ede13619a40b281fcf352b3b18c9ff90687dc88f91077730de1815fef88c39ba32af39c3cd646931448c5417b1683af00efee8d25931dd377920bd90c90edb1b8a1e4f8d4edf05c6f197fb1ddfd6dd684f2e26756d71ba653deb1151fd6ab8ddb35a4bfdf8312afade5"
        assertTrue(AdminKey.verify(pub, "maggar-admin|g|n|list", e, s))
        assertFalse(AdminKey.verify(pub, "maggar-admin|g|n|kill all", e, s))
    }
}

class RankingTest {
    @Test fun mergeDoesNotCountTwice() {
        val a = Ranking("aaaa")
        a.record("Ana", best = 500, eaten = 3, secs = 60, lives = 1)
        val b = Ranking("bbbb")
        b.record("ana", best = 300, eaten = 2, secs = 30, lives = 1)
        b.merge(a.export()); b.merge(a.export())
        val row = b.rows(5).single()
        assertEquals(500L, row["best"]); assertEquals(5L, row["eaten"]); assertEquals(2L, row["lives"]); assertEquals(1L, row["minutes"])
        // Ida y vuelta por JSON (el mismo formato que ranking.json del ordenador)
        val c = Ranking("cccc")
        assertTrue(c.merge(Json.parse(b.toJson())))
        assertEquals(b.rows(5), c.rows(5))
        // Una generación nueva (reset) gana
        a.reset()
        assertTrue(c.merge(a.export()))
        assertTrue(c.rows(5).isEmpty())
        assertFalse(c.merge(Json.parse(b.toJson())))
        assertTrue(a.text().startsWith("The ranking is empty"))
    }
}
