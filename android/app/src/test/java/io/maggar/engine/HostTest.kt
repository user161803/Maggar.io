package io.maggar.engine

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class HostTest {
    class MemStorage : Host.Storage {
        val files = HashMap<String, String>()
        override fun read(name: String) = files[name]
        override fun write(name: String, text: String) { files[name] = text }
        override fun rename(from: String, to: String) { files.remove(from)?.let { files[to] = it } }
    }

    private fun call(h: Host, vararg kv: Pair<String, Any?>): Map<String, Any?> =
        // Pasa por JSON en los dos sentidos, como desde la página
        Json.parse(Json.stringify(h.ui(Json.parse(Json.stringify(mapOf(*kv))).asMap()!!))).asMap()!!

    @Test fun wholeSessionOnOnePhone() {
        val st = MemStorage()
        val h = Host(st, "0.1.0")
        var l = call(h, "type" to "lobby")
        assertNull(l["game"])
        assertEquals("0.1.0", l["version"])
        assertEquals(true, l["mobile"])
        assertEquals("phase2", call(h, "type" to "enter", "gid" to "x")["error"])

        assertEquals("admin_password", call(h, "type" to "create", "adminPassword" to "abc")["error"])
        assertEquals(true, call(h, "type" to "create", "name" to "Prueba", "adminPassword" to "secreta", "ia" to 3, "classic" to 1)["ok"])
        l = call(h, "type" to "lobby")
        assertEquals("Prueba", l["game"].asMap()!!["name"])
        assertEquals(true, l["admin"])          // quien la crea ya puede administrarla

        val j = call(h, "type" to "join", "name" to "Ana", "color" to "#3b82f6")
        val pid = j["id"] as String
        repeat(30) { h.tick() }
        val v = call(h, "type" to "update", "id" to pid, "tx" to 100, "ty" to 100, "vw" to 900, "vh" to 600)
        assertNotNull(v["players"])
        assertEquals(pid, v["id"])
        assertEquals("este móvil", v["host"])
        assertEquals(true, call(h, "type" to "lobby")["mine"].asList()!!.single().asMap()!!["alive"])

        // Un segundo jugador con el mismo nombre se llama «Ana 2»
        assertEquals("Ana 2", call(h, "type" to "join", "name" to "Ana")["name"])

        // Consola de administración
        assertTrue(h.adminRun("list").contains("Ana"))
        assertTrue(h.adminRun("rule speed 800").startsWith("Rule speed = 800"))
        assertTrue(h.adminRun("pause 1m cenamos").startsWith("Game paused for 1 min"))
        assertEquals("cenamos", call(h, "type" to "update", "id" to pid)["paused"].asMap()!!["reason"])
        assertEquals("Game resumed.", h.adminRun("resume"))
        assertTrue(h.adminRun("notice \"Hola a todos\"").startsWith("Message shown"))
        assertEquals("📢 Hola a todos", call(h, "type" to "lobby")["notice"])
        assertTrue(h.adminRun("ipban 1.2.3.4").startsWith("Not available"))
        assertTrue(h.adminRun("bots 5 classic").contains("5 classic"))
        assertTrue(h.adminRun("frobnicate").startsWith("Unknown command"))
        assertTrue(h.adminRun("kick \"Ana 2\" adiós").startsWith("Kicked: Ana 2"))

        // Bloquear y desbloquear con la clave
        call(h, "type" to "adminLogout")
        assertTrue(h.adminRun("list").startsWith("Locked"))
        assertEquals("admin", call(h, "type" to "adminLogin", "password" to "mala")["error"])
        assertEquals(true, call(h, "type" to "adminLogin", "password" to "secreta")["ok"])
        assertEquals("Admin password changed for everyone.", h.adminRun("adminpass nuevaclave"))
        call(h, "type" to "adminLogout")
        assertEquals("admin", call(h, "type" to "adminLogin", "password" to "secreta")["error"])
        assertEquals(true, call(h, "type" to "adminLogin", "password" to "nuevaclave")["ok"])

        // Espectador
        val sv = call(h, "type" to "specview", "sid" to "abc", "follow" to null, "overview" to false, "vw" to 800, "vh" to 600)
        assertNotNull(sv["cam"])

        // Expulsado: lo ve en su siguiente petición
        h.adminRun("kick Ana fuera")
        h.tick()
        val k = call(h, "type" to "update", "id" to pid)
        assertEquals("kicked", k["error"]); assertEquals("fuera", k["reason"])

        // El ranking apunta a las personas
        val p2 = call(h, "type" to "join", "name" to "Luis")["id"] as String
        repeat(70) { call(h, "type" to "update", "id" to p2); h.tick(); Thread.sleep(20) }
        h.flush()
        assertTrue(st.files[Host.RANKING_FILE]!!.contains("luis"))

        // Salir guarda lo que han aprendido los bots
        assertEquals(true, call(h, "type" to "exitgame")["ok"])
        assertNull(call(h, "type" to "lobby")["game"])
        assertFalse(call(h, "type" to "lobby")["admin"] as Boolean)
        assertEquals("no_game", call(h, "type" to "update", "id" to p2)["error"])

        // Una sesión nueva lee el ranking y el id del equipo guardados
        val h2 = Host(st, "0.1.0")
        assertEquals(h.nodeId, h2.nodeId)
        assertTrue(call(h2, "type" to "lobby")["ranking"].asList()!!.any { it.asMap()!!["name"] == "Luis" })
    }

    @Test fun adminSplitQuotes() {
        assertEquals(listOf("kick", "Ana López", "por", "spam"), Admin.split("kick \"Ana López\" por spam"))
        assertEquals(listOf("a", "b c"), Admin.split("a 'b c'"))
        assertEquals("800", Admin.fmtG(800.0)); assertEquals("1.01", Admin.fmtG(1.01)); assertEquals("0.002", Admin.fmtG(0.002))
        assertEquals("5 min", Admin.fmtDuration(300.0)); assertEquals("1 h 30 min", Admin.fmtDuration(5400.0))
    }
}
