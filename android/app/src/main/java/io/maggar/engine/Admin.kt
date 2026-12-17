package io.maggar.engine

import kotlin.math.max
import kotlin.math.roundToLong

class AdminError(msg: String) : Exception(msg)

/**
 * Los comandos de administración, con los mismos textos que la consola de server.py.
 * Los que tienen que ver con IPs y con la clave para entrar no tienen sentido todavía en el
 * móvil (en esta versión se juega en un solo teléfono) y lo dicen.
 */
class Admin(private val g: Game, private val hooks: Hooks) {
    interface Hooks {
        fun saveBrain(): String
        fun resetBrain(): String
        fun notice(text: String)
        fun rankingText(): String
        fun changeAdminPassword(newPassword: String): String
    }

    companion object {
        const val DEFAULT_PAUSE_REASON = "El administrador ha pausado la partida."
        const val DEFAULT_KICK_REASON = "Te ha expulsado el administrador."
        const val DEFAULT_BAN_REASON = "Este nombre tiene prohibida la entrada."
        const val NO_NETWORK = "Not available on phones: Bluetooth games have no IPs. Use kick or ban with the player's name."

        val HELP = """
Admin commands (put names with spaces in quotes):

  list                          Connected players, mass and status
  status                        Server summary

  pause [time] [reason]         Freeze the game for everyone (pause 5m dinner,
                                pause 30s, pause brb). Without a time it lasts
                                until "resume". Run again to change time or reason.
  resume                        Unfreeze the game

  mass <player> <value>         Set a player's total mass
  give <player> <amount|%>      Add mass           (give ana 500, give ana 50%)
  shrink <player> <amount|%>    Remove mass        (shrink luis 30%)
  kill <player>                 Kill the player
  split <player>                Force the player to split
  reset [player]                Back to starting mass in a new spot

  freeze <player>               Can't move (run again to unfreeze)
  god <player>                  Can't be eaten (run again to turn off)
  speed <player> <multiplier>   Change speed (1 = normal, 0.1 to 5)
  tp <player> <x> <y>           Teleport to coordinates
  tp <player> <other player>    Teleport next to another player
  rename <player> <name>        Change the player's name
  color <player> <#rrggbb>      Change the player's color

  kick <player> [reason]        Remove from the game (they can rejoin)
  ban <name> [reason]           Block that name from joining and kick it
  unban <name>                  Lift the ban

  bots <n> [neural|classic]     Set how many bots of that type (default: neural)
  brain                         How the learning bots are doing
  brain save                    Save the bot brains now
  brain reset                   Forget everything learned (keeps a backup)
  food <n>                      Set the amount of food on the map
  viruses <n>                   Set the number of viruses
  rules                         Show the game rules that can be changed live
  rule <name> <value>           Change one (rule speed 800, rule world 8000)
  rule <name> default           Back to its default value

<player> can be a name (a prefix works: "ana" finds "Anabel"),
an id from "list", or a group: all, bots, humans.

Mobile app:
  peers                         Phones in the game, and which one is the host
  notice <text>                 Show a message to every player in the game
  ranking                       All-time ranking (kept between sessions)
  adminpass <new password>      Change the admin password
        """.trim('\n')

        /** Como el formato «g» de Python: hasta 6 cifras significativas, sin ceros de sobra. */
        fun fmtG(v: Double): String {
            if (v == 0.0) return "0"
            if (v == Math.rint(v) && Math.abs(v) < 1e6) return v.toLong().toString()
            var s = String.format(java.util.Locale.ROOT, "%.6g", v)
            if ('e' !in s) s = s.trimEnd('0').trimEnd('.')
            return s
        }

        fun parseDuration(text: String): Double? {
            val m = Regex("(\\d+(?:\\.\\d+)?)([smh]?)").matchEntire(text.lowercase()) ?: return null
            val v = m.groupValues[1].toDouble()
            return v * when (m.groupValues[2]) { "s" -> 1.0; "m" -> 60.0; "h" -> 3600.0; else -> 60.0 }
        }

        fun fmtDuration(seconds: Double): String {
            val s = seconds.roundToLong()
            if (s < 60) return "$s s"
            val m = s / 60; val r = s % 60
            if (m < 60) return "$m min" + if (r != 0L) " $r s" else ""
            val h = m / 60; val mm = m % 60
            return "$h h" + if (mm != 0L) " $mm min" else ""
        }

        /** Trocea como shlex.split: respeta comillas simples y dobles. */
        fun split(line: String): List<String> {
            val out = ArrayList<String>()
            val cur = StringBuilder()
            var quote: Char? = null
            var inWord = false
            var i = 0
            while (i < line.length) {
                val c = line[i]
                when {
                    quote != null -> if (c == quote) quote = null
                        else if (c == '\\' && quote == '"' && i + 1 < line.length && line[i + 1] in "\"\\") { cur.append(line[i + 1]); i++ }
                        else cur.append(c)
                    c == '"' || c == '\'' -> { quote = c; inWord = true }
                    c == '\\' && i + 1 < line.length -> { cur.append(line[i + 1]); i++; inWord = true }
                    c.isWhitespace() -> if (inWord) { out.add(cur.toString()); cur.clear(); inWord = false }
                    else -> { cur.append(c); inWord = true }
                }
                i++
            }
            if (quote != null) throw AdminError("No closing quotation")
            if (inWord) out.add(cur.toString())
            return out
        }
    }

    private fun need(args: List<String>, n: Int, usage: String) { if (args.size < n) throw AdminError("Usage: $usage") }
    private fun parseNumber(text: String, what: String = "number"): Double =
        text.trim().toDoubleOrNull()?.takeIf { it.isFinite() } ?: throw AdminError("\"$text\" is not a valid $what.")
    private fun parseAmount(text: String, total: Double) =
        if (text.endsWith("%")) total * parseNumber(text.dropLast(1), "percentage") / 100 else parseNumber(text)

    fun findTargets(token: String): List<Player> {
        val t = token.lowercase()
        var found: List<Player> = when {
            t == "all" -> g.players.values.toList()
            t == "bots" -> g.players.values.filter { it.bot }
            t == "humans" -> g.players.values.filter { !it.bot }
            token in g.players -> listOf(g.players[token]!!)
            else -> {
                var f = g.players.values.filter { it.name.lowercase() == t }
                if (f.isEmpty()) f = g.players.values.filter { it.name.lowercase().startsWith(t) }
                if (f.size > 1) throw AdminError("\"$token\" matches several players: ${f.joinToString(", ") { "${it.name} (${it.id})" }}. Use the id.")
                f
            }
        }
        if (found.isEmpty()) throw AdminError("No player matches \"$token\". Type \"list\".")
        return found
    }

    private fun findOne(token: String): Player {
        val f = findTargets(token)
        if (f.size > 1) throw AdminError("This command only works on one player, not a group.")
        return f[0]
    }

    private fun aliveTargets(token: String): List<Player> {
        val f = findTargets(token).filter { it.cells.isNotEmpty() }
        if (f.isEmpty()) throw AdminError("None of those players are alive right now.")
        return f
    }

    private fun describe(found: List<Player>) = if (found.size <= 4) found.joinToString(", ") { it.name } else "${found.size} players"

    private fun setTotalMass(p: Player, target: Double): Pair<Int, Int> {
        val total = g.totalMass(p)
        if (total <= 0) throw AdminError("${p.name} is dead right now.")
        val f = max(1.0, target) / total
        for (c in p.cells) c.m = g.clamp(c.m * f, 1.0, g.maxCellMass)
        return Pair(total.toInt(), g.totalMass(p).toInt())
    }

    /** Ejecuta una línea y devuelve la respuesta (lo que se vería en la consola). */
    fun run(line: String): String {
        val parts = try { split(line) } catch (e: AdminError) { return "Error: ${e.message}" }
        if (parts.isEmpty()) return ""
        val args = parts.drop(1)
        return try {
            when (parts[0].lowercase()) {
                "help", "?" -> HELP
                "list" -> list()
                "status" -> status()
                "pause" -> pause(args)
                "resume", "unpause" -> { if (g.pauseReason == null) throw AdminError("The game isn't paused."); g.resumeGame(); "Game resumed." }
                "mass" -> { need(args, 2, "mass <player> <value>"); val v = parseNumber(args[1])
                    "Mass set. " + aliveTargets(args[0]).joinToString("; ") { p -> setTotalMass(p, v).let { "${p.name}: ${it.first} → ${it.second}" } } }
                "give" -> { need(args, 2, "give <player> <amount|%>")
                    "Mass added. " + aliveTargets(args[0]).joinToString("; ") { p -> val t = g.totalMass(p)
                        setTotalMass(p, t + parseAmount(args[1], t)).let { "${p.name}: ${it.first} → ${it.second}" } } }
                "shrink" -> { need(args, 2, "shrink <player> <amount|%>")
                    "Mass removed. " + aliveTargets(args[0]).joinToString("; ") { p -> val t = g.totalMass(p)
                        setTotalMass(p, max(g.startMass, t - parseAmount(args[1], t))).let { "${p.name}: ${it.first} → ${it.second}" } } }
                "kill" -> { need(args, 1, "kill <player>"); val f = aliveTargets(args[0]); f.forEach { it.cells.clear() }
                    "Killed: ${describe(f)}. Bots respawn on their own; humans see their death screen." }
                "split" -> { need(args, 1, "split <player>"); val f = aliveTargets(args[0]); f.forEach { g.splitPlayer(it, g.now) }
                    "Split: ${describe(f)}." }
                "reset" -> { val f = findTargets(args.firstOrNull() ?: "all"); f.forEach { g.spawnPlayer(it) }
                    "Reset to mass ${fmtG(g.startMass)}: ${describe(f)}." }
                "freeze", "unfreeze" -> { need(args, 1, "freeze <player>"); val f = findTargets(args[0])
                    val v = !f.all { it.frozen }; f.forEach { it.frozen = v }; "${if (v) "Frozen" else "Unfrozen"}: ${describe(f)}." }
                "god" -> { need(args, 1, "god <player>"); val f = findTargets(args[0])
                    val v = !f.all { it.god }; f.forEach { it.god = v }; "${if (v) "God mode on" else "God mode off"}: ${describe(f)}." }
                "speed" -> { need(args, 2, "speed <player> <multiplier>"); val m = g.clamp(parseNumber(args[1]), 0.1, 5.0)
                    val f = findTargets(args[0]); f.forEach { it.speedMult = m }; "Speed x${fmtG(m)}: ${describe(f)}." }
                "tp" -> tp(args)
                "rename" -> rename(args)
                "color" -> { need(args, 2, "color <player> <#rrggbb>")
                    if (!Game.HEX_COLOR.matches(args[1])) throw AdminError("The color must look like #rrggbb, for example #ff3366.")
                    val f = findTargets(args[0]); f.forEach { it.color = args[1].lowercase() }; "Color changed: ${describe(f)}." }
                "kick" -> { need(args, 1, "kick <player> [reason]"); val reason = args.drop(1).joinToString(" ").ifEmpty { DEFAULT_KICK_REASON }
                    val f = findTargets(args[0]); for (p in f) { g.players.remove(p.id); if (!p.bot) g.kicked[p.id] = reason }
                    "Kicked: ${describe(f)}." }
                "ban" -> ban(args)
                "unban" -> { need(args, 1, "unban <name>")
                    if (g.banned.remove(args[0].trim().lowercase()) == null) throw AdminError("\"${args[0]}\" was not banned.")
                    "\"${args[0]}\" can join again." }
                "ipban", "ipunban", "ipbans", "trust", "untrust", "trusted" -> NO_NETWORK
                "password" -> "On phones the join password is chosen when the game is created and can't be shown or changed afterwards."
                "bots" -> bots(args)
                "brain" -> when (args.firstOrNull()?.lowercase() ?: "") {
                    "" -> g.brain.summary()
                    "save" -> hooks.saveBrain()
                    "reset" -> hooks.resetBrain()
                    else -> throw AdminError("Usage: brain  |  brain save  |  brain reset")
                }
                "food" -> { need(args, 1, "food <number>"); g.foodCount = g.clamp(parseNumber(args[0]), 0.0, 5000.0).toInt()
                    while (g.food.size > g.foodCount) g.food.removeAt(g.food.size - 1); "Food on the map: ${g.foodCount}." }
                "viruses" -> { need(args, 1, "viruses <number>"); g.virusCount = g.clamp(parseNumber(args[0]), 0.0, Game.VIRUS_MAX.toDouble()).toInt()
                    while (g.viruses.size > g.virusCount) g.viruses.removeAt(g.viruses.size - 1)
                    "Viruses on the map: ${g.virusCount} (max ${Game.VIRUS_MAX})." }
                "rules" -> rules()
                "rule" -> rule(args)
                "notice" -> { val text = args.joinToString(" ").trim(); if (text.isEmpty()) "Usage: notice <text>"
                    else { hooks.notice(text); "Message shown to every player in the game." } }
                "ranking" -> if (args.firstOrNull()?.lowercase() == "reset")
                    "Only the network sysadmin can reset the ranking, because it is shared by every computer: maggar --admin, then «ranking reset»."
                    else hooks.rankingText()
                "adminpass" -> { val new = line.trim().let { it.substring(it.split(Regex("\\s+"))[0].length).trim() }
                    if (new.length < 4) "Usage: adminpass <new password> (at least 4 characters)." else hooks.changeAdminPassword(new) }
                else -> "Unknown command \"${parts[0]}\". Type \"help\"."
            }
        } catch (e: AdminError) {
            "Error: ${e.message}"
        }
    }

    private fun list(): String {
        if (g.players.isEmpty()) return "Nobody is in the game."
        val sb = StringBuilder(String.format(java.util.Locale.ROOT, "%-14s %-16s %-7s %7s %5s  STATUS", "ID", "NAME", "TYPE", "MASS", "CELLS"))
        for (p in g.players.values.sortedByDescending { g.totalMass(it) }) {
            val flags = ArrayList<String>()
            if (p.cells.isEmpty()) flags.add("dead")
            if (p.frozen) flags.add("frozen")
            if (p.god) flags.add("god")
            if (p.speedMult != 1.0) flags.add("speed x${fmtG(p.speedMult)}")
            if (g.isAway(p)) flags.add("away")
            p.genome?.let { if (p.bot && p.kind == "neural") flags.add("brain #${it.id}") }
            sb.append('\n').append(String.format(java.util.Locale.ROOT, "%-14s %-16s %-7s %7d %5d  %s", p.id, p.name, if (p.bot) p.kind else "human",
                g.totalMass(p).toInt(), p.cells.size, flags.joinToString(", ")))
        }
        return sb.toString()
    }

    private fun status(): String {
        val humans = g.players.values.count { !it.bot }
        val bots = g.players.size - humans
        var paused = ""
        g.pauseInfo()?.let { info -> paused = "PAUSED" + ((info["left"] as Int?)?.let { " (${fmtDuration(it.toDouble())} left)" } ?: "") + ". " }
        return paused + "$humans ${if (humans == 1) "human" else "humans"} and $bots ${if (bots == 1) "bot" else "bots"}. " +
            "Food: ${g.food.size}/${g.foodCount}. Viruses: ${g.viruses.size}/${g.virusCount}. " +
            "Banned: ${g.banned.keys.joinToString(", ").ifEmpty { "nobody" }}."
    }

    private fun pause(argsIn: List<String>): String {
        var args = argsIn
        var seconds: Double? = null
        if (args.isNotEmpty()) {
            seconds = parseDuration(args[0])
            if (seconds != null) {
                args = args.drop(1)
                if (seconds <= 0) throw AdminError("The pause has to last more than 0 seconds.")
            }
        }
        val reason = args.joinToString(" ").trim().ifEmpty { g.pauseReason ?: DEFAULT_PAUSE_REASON }
        val was = g.pauseReason != null
        g.pauseGame(reason, seconds)
        val howLong = if (seconds != null) "for ${fmtDuration(seconds)}" else "until you type \"resume\""
        return "${if (was) "Pause updated" else "Game paused"} $howLong. Players see: \"$reason\""
    }

    private fun tp(args: List<String>): String {
        need(args, 2, "tp <player> <x> <y>  or  tp <player> <other player>")
        val found = aliveTargets(args[0])
        val dx: Double; val dy: Double; val where: String
        if (args.size >= 3) {
            dx = g.clamp(parseNumber(args[1]), 0.0, g.world); dy = g.clamp(parseNumber(args[2]), 0.0, g.world)
            where = "to (${dx.toInt()}, ${dy.toInt()})"
        } else {
            val other = findOne(args[1])
            if (other.cells.isEmpty()) throw AdminError("${other.name} is dead right now.")
            dx = g.centerX(other); dy = g.centerY(other)
            where = "next to ${other.name}"
        }
        for (p in found) {
            val cx = g.centerX(p); val cy = g.centerY(p)
            for (c in p.cells) {
                val r = g.radius(c.m)
                c.x = g.clamp(c.x - cx + dx, r, g.world - r); c.y = g.clamp(c.y - cy + dy, r, g.world - r)
                c.vx = 0.0; c.vy = 0.0
            }
            p.tx = dx; p.ty = dy
        }
        return "Teleported ${describe(found)} $where."
    }

    private fun rename(args: List<String>): String {
        need(args, 2, "rename <player> <new name>")
        val p = findOne(args[0])
        val old = p.name
        val new = args.drop(1).joinToString(" ").trim().take(15)
        if (new.isEmpty()) throw AdminError("The new name can't be empty.")
        if (g.nameTaken(new, p)) throw AdminError("Someone is already called \"$new\".")
        p.name = new
        return "$old is now called $new."
    }

    private fun ban(args: List<String>): String {
        need(args, 1, "ban <name> [reason]")
        val name = args[0].trim().lowercase()
        val reason = args.drop(1).joinToString(" ").ifEmpty { DEFAULT_BAN_REASON }
        g.banned[name] = reason
        val gone = g.players.values.filter { !it.bot && it.name.lowercase() == name }
        for (p in gone) { g.players.remove(p.id); g.kicked[p.id] = reason }
        return "Banned \"${args[0]}\"${if (gone.isNotEmpty()) " and kicked from the game" else ""}."
    }

    private fun bots(args: List<String>): String {
        need(args, 1, "bots <number> [neural|classic]")
        val kind = args.getOrNull(1)?.lowercase() ?: "neural"
        if (kind != "neural" && kind != "classic") throw AdminError("The bot type must be \"neural\" or \"classic\".")
        val target = g.clamp(parseNumber(args[0]), 0.0, 50.0).toInt()
        val bots = g.players.values.filter { it.bot && it.kind == kind }
        if (bots.size > target) {
            for (p in bots.sortedBy { g.totalMass(it) }.take(bots.size - target)) g.players.remove(p.id)
        } else {
            val free = Game.BOT_NAMES.filter { !g.nameTaken(it) }.shuffled(g.rnd).toMutableList()
            repeat(target - bots.size) {
                val name = if (free.isNotEmpty()) free.removeAt(free.size - 1) else g.uniqueName("Bot")
                g.createPlayer(name, g.randomColor(), bot = true, kind = kind)
            }
        }
        return "There are now $target $kind bots."
    }

    private fun rules(): String {
        val sb = StringBuilder(String.format(java.util.Locale.ROOT, "%-14s %10s %10s  WHAT", "RULE", "VALUE", "DEFAULT"))
        for ((name, r) in g.rules) {
            val cur = r.get(); val def = g.ruleDefaults[name]!!
            sb.append('\n').append(String.format(java.util.Locale.ROOT, "%-14s %10s%s%10s  %s (%s to %s)", name, fmtG(cur), if (cur != def) "*" else " ",
                fmtG(def), r.desc, fmtG(r.lo), fmtG(r.hi)))
        }
        sb.append("\n* = changed. Change with: rule <name> <value>   or   rule <name> default")
        return sb.toString()
    }

    private fun rule(args: List<String>): String {
        need(args, 2, "rule <name> <value|default>   (type \"rules\" to see them)")
        val name = args[0].lowercase()
        if (name !in g.rules) throw AdminError("Unknown rule \"${args[0]}\". Type \"rules\" to see them.")
        val value = if (args[1].lowercase() == "default") g.ruleDefaults[name]!! else parseNumber(args[1])
        val applied = g.setRule(name, value)
        val extra = if (applied != value) " (clamped to its limits)" else ""
        return "Rule $name = ${fmtG(applied)}$extra. Applies right away to everyone."
    }
}
