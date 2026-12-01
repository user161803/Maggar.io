"""
Menú de sysadmin en la terminal: «maggar --admin».

Se maneja con el teclado: ↑/↓ para moverse, Intro para elegir, Esc o ← para volver, q para
salir. Las listas de partidas, equipos y jugadores se refrescan solas cada segundo.
"""
import curses
import locale
import os
import shlex
import time

import adminkey
import server as game
from sysadmin import Network, SysError, key_path

HELP_KEYS = "↑↓ moverse · Intro elegir · Esc/← volver · q salir"

RULE_NAMES = {
    "world": "lado del mapa, en px",
    "speed": "velocidad base (las células grandes van más lentas)",
    "start_mass": "masa al aparecer",
    "eat_ratio": "cuánto más grande hay que ser para comer (1.25 = 25 %)",
    "max_cells": "máximo de células por jugador al dividirse",
    "min_split": "masa mínima de una célula para dividirse",
    "min_eject": "masa mínima de una célula para soltar masa (W)",
    "max_cell_mass": "masa máxima de una célula",
    "decay": "masa que pierden por segundo las células grandes (0.002 = 0,2 %)",
    "eject_speed": "velocidad de la masa soltada",
    "virus_mass": "masa de los virus nuevos",
}
ROLES = {"leader": "anfitrión", "follower": "jugando (otro es el anfitrión)", "idle": "sin partida",
         "connecting": "cambiando de anfitrión"}
UPDATE_STATES = {"idle": "sin comprobar todavía", "checking": "comprobando", "downloading": "descargando",
                 "ready": "versión nueva lista", "uptodate": "al día", "error": "error al comprobar",
                 "off": "desactivadas"}


class Quit(Exception):
    pass


class UI:
    def __init__(self, scr, network):
        self.scr = scr
        self.net = network
        self.message = ""
        curses.curs_set(0)
        curses.use_default_colors()
        try:
            curses.init_pair(1, curses.COLOR_CYAN, -1)     # títulos
            curses.init_pair(2, curses.COLOR_BLACK, curses.COLOR_CYAN)   # selección
            curses.init_pair(3, curses.COLOR_YELLOW, -1)   # avisos
            curses.init_pair(4, curses.COLOR_RED, -1)      # errores
            curses.init_pair(5, curses.COLOR_GREEN, -1)    # bien
        except curses.error:
            pass

    # ───── Dibujo ─────
    def put(self, y, x, text, attr=0):
        h, w = self.scr.getmaxyx()
        if 0 <= y < h and x < w:
            try:
                self.scr.addnstr(y, x, text, max(0, w - x - 1), attr)
            except curses.error:
                pass

    def frame(self, title, subtitle=""):
        self.scr.erase()
        h, w = self.scr.getmaxyx()
        key = "clave de sysadmin ✓" if self.net.factory_x is not None else "sin clave de sysadmin"
        self.put(0, 0, " maggar.io · sysadmin de la red ".ljust(w), curses.color_pair(2) | curses.A_BOLD)
        self.put(0, max(0, w - len(key) - 2), key, curses.color_pair(2))
        self.put(2, 2, title, curses.color_pair(1) | curses.A_BOLD)
        if subtitle:
            self.put(3, 2, subtitle, curses.A_DIM)
        if self.message:
            color = 4 if self.message.startswith(("Error", "No ")) else 3
            self.put(h - 2, 2, self.message, curses.color_pair(color))
        self.put(h - 1, 0, (" " + HELP_KEYS).ljust(w), curses.A_REVERSE)

    # ───── Piezas ─────
    def menu(self, title, items_fn, subtitle_fn=None):
        """Lista para elegir. items_fn() → [(texto, valor)]; se vuelve a pedir cada segundo."""
        pos = 0
        top = 0
        self.scr.timeout(1000)
        while True:
            items = items_fn()
            subtitle = subtitle_fn() if subtitle_fn else ""
            self.frame(title, subtitle)
            h, _ = self.scr.getmaxyx()
            first = 5 if subtitle else 4
            rows = max(1, h - first - 3)
            pos = min(pos, max(0, len(items) - 1))
            top = min(max(top, pos - rows + 1), pos)
            if not items:
                self.put(first, 4, "(nada todavía…)", curses.A_DIM)
            for i, (label, _value) in enumerate(items[top:top + rows]):
                sel = top + i == pos
                self.put(first + i, 2, ("▸ " if sel else "  ") + label,
                         curses.color_pair(2) | curses.A_BOLD if sel else 0)
            self.scr.refresh()
            k = self.scr.getch()
            if k == -1:
                continue
            self.message = ""
            if k in (curses.KEY_UP, ord("k")):
                pos = max(0, pos - 1)
            elif k in (curses.KEY_DOWN, ord("j")):
                pos = min(len(items) - 1, pos + 1)
            elif k == curses.KEY_PPAGE:
                pos = max(0, pos - rows)
            elif k == curses.KEY_NPAGE:
                pos = min(len(items) - 1, pos + rows)
            elif k in (10, 13, curses.KEY_ENTER, curses.KEY_RIGHT) and items:
                return items[pos][1]
            elif k in (27, curses.KEY_LEFT, curses.KEY_BACKSPACE, 127):
                return None
            elif k in (ord("q"), ord("Q")):
                raise Quit()

    def ask(self, prompt, secret=False, default=""):
        """Pide un texto en la parte de abajo. None si se cancela con Esc."""
        self.scr.timeout(-1)
        curses.curs_set(1)
        text = default
        try:
            while True:
                h, w = self.scr.getmaxyx()
                self.put(h - 3, 0, " " * (w - 1))
                shown = "•" * len(text) if secret else text
                line = f" {prompt}: {shown}"
                self.put(h - 3, 0, line[-(w - 2):], curses.A_BOLD)
                self.scr.move(h - 3, min(w - 2, len(line)))
                self.scr.refresh()
                k = self.scr.get_wch()
                if k in ("\n", "\r", curses.KEY_ENTER):
                    return text
                if k in ("\x1b",):
                    return None
                if k in (curses.KEY_BACKSPACE, "\x7f", "\b"):
                    text = text[:-1]
                elif isinstance(k, str) and k.isprintable():
                    text += k
        finally:
            curses.curs_set(0)
            self.scr.timeout(1000)

    def ask_number(self, prompt, default=""):
        while True:
            text = self.ask(prompt, default=str(default))
            if text is None:
                return None
            try:
                return float(text.replace(",", "."))
            except ValueError:
                self.message = "Error: escribe un número."

    def confirm(self, question):
        answer = self.ask(question + " (s/n)")
        return answer is not None and answer.strip().lower() in ("s", "si", "sí", "y", "yes")

    def show(self, title, text):
        """Texto largo con desplazamiento; cualquier tecla que no sea ↑↓ vuelve."""
        lines = text.splitlines() or [""]
        top = 0
        self.scr.timeout(-1)
        while True:
            self.frame(title)
            h, _ = self.scr.getmaxyx()
            rows = h - 7
            for i, line in enumerate(lines[top:top + rows]):
                self.put(4 + i, 2, line)
            if len(lines) > rows:
                self.put(h - 3, 2, f"líneas {top + 1}-{min(len(lines), top + rows)} de {len(lines)} (↑↓ RePág AvPág)",
                         curses.A_DIM)
            self.scr.refresh()
            k = self.scr.getch()
            if k in (curses.KEY_UP, ord("k")):
                top = max(0, top - 1)
            elif k in (curses.KEY_DOWN, ord("j")):
                top = min(max(0, len(lines) - rows), top + 1)
            elif k == curses.KEY_PPAGE:
                top = max(0, top - rows)
            elif k == curses.KEY_NPAGE:
                top = min(max(0, len(lines) - rows), top + rows)
            elif k in (ord("q"), ord("Q")):
                raise Quit()
            else:
                self.scr.timeout(1000)
                return

    def busy(self, text):
        h, w = self.scr.getmaxyx()
        self.put(h - 2, 2, (text + "…").ljust(w - 4), curses.color_pair(3))
        self.scr.refresh()

    def run(self, title, fn, *args):
        """Ejecuta una petición mostrando «trabajando…» y enseña el resultado."""
        self.busy("Enviando")
        try:
            out = fn(*args)
        except SysError as e:
            self.message = f"Error: {e}"
            return None
        if isinstance(out, dict):
            out = out.get("out", "")
        if out and ("\n" in out or len(out) > 100):
            self.show(title, out)
        elif out:
            self.message = out
        return out

    # ════════════════════ Pantallas ════════════════════
    def main(self):
        while True:
            choice = self.menu("Red local", lambda: [
                (f"Partidas ({len(self.net.games())})", "games"),
                (f"Equipos ({len(self.net.node_list())})", "nodes"),
                ("Acciones en toda la red", "network"),
                ("Buscar equipos en una IP…", "probe"),
                ("Desbloquear la clave de sysadmin" if self.net.factory_x is None
                 else f"Clave de sysadmin cargada ({adminkey.fingerprint(self.net.factory_pub)})", "key"),
                ("Salir", "quit"),
            ], lambda: "" if self.net.listening else "Aviso: no puedo escuchar los anuncios (UDP 47777); usa «Buscar en una IP».")
            if choice is None:
                continue                # Esc en el menú principal no cierra (para salir: «Salir» o q)
            if choice == "quit":
                return
            getattr(self, "screen_" + choice)()

    def screen_probe(self):
        text = self.ask("IP (o IP:puerto) de un equipo con Maggar.io")
        if text:
            try:
                ip, port = self.net.add_address(text)
                self.message = f"Buscando en {ip}:{port}; si hay un equipo, aparecerá en unos segundos."
            except SysError as e:
                self.message = f"Error: {e}"

    def screen_key(self):
        if self.net.factory_x is not None:
            self.message = "La clave ya está cargada."
            return
        password = self.ask("Contraseña de la clave de sysadmin", secret=True)
        if password is None:
            return
        self.busy("Comprobando")
        try:
            self.net.unlock(password, getattr(self.net, "key_file", None))
            self.message = "Clave de sysadmin desbloqueada."
        except FileNotFoundError:
            self.message = f"No hay clave en {key_path()}. Créala con: maggar --admin-keygen"
        except ValueError as e:
            self.message = f"Error: {e}"

    # ───── Partidas ─────
    def screen_games(self):
        def items():
            return [(f"{g['name'][:28]:<28}  {g['host'][:20]:<20}  {g['humans']:>2} jug. {g['bots']:>2} bots"
                     f"  {g.get('machines', 1)} eq.  v{g.get('version', '?')}{'  🔒' if g.get('pw') else ''}", g["gid"])
                    for g in self.net.games()]
        while True:
            gid = self.menu("Partidas de la red", items,
                            lambda: f"{'NOMBRE':<28}  {'ANFITRIÓN':<20}  JUGADORES     EQUIPOS")
            if gid is None:
                return
            self.screen_game(gid)

    def need_game_key(self, g):
        if self.net.can_sign_game(g["gid"]):
            return True
        password = self.ask(f"Clave de admin de «{g['name']}» (o desbloquea la de sysadmin)", secret=True)
        if not password:
            return False
        self.busy("Comprobando")
        try:
            self.net.unlock_game(g, password)
            return True
        except (SysError, OSError, ValueError) as e:
            self.message = f"Error: {e}"
            return False

    def state_of(self, g):
        try:
            res = self.net.game_request(g, {"op": "gamestate"})
        except SysError as e:
            self.message = f"Error: {e}"
            return None
        if not res.get("ok"):
            self.message = "Error: " + res.get("out", "sin respuesta")
            return None
        return res["data"]

    def screen_game(self, gid):
        g = self.net.game(gid)
        if g is None or not self.need_game_key(g):
            return
        cache = {"t": 0, "state": None}

        def state():
            if time.monotonic() - cache["t"] > 1.5:
                fresh = self.net.game(gid) or g
                cache["state"], cache["t"], cache["g"] = self.state_of(fresh), time.monotonic(), fresh
            return cache["state"]

        def items():
            st = state()
            if st is None:
                return [("(no responde: puede que la partida haya terminado)", None)]
            paused = st["pause"]
            humans = sum(1 for p in st["players"] if p["kind"] == "human")
            return [
                (f"Jugadores ({humans} personas, {len(st['players']) - humans} bots)", "players"),
                ("Reanudar la partida" if paused else "Pausar la partida…", "resume" if paused else "pause"),
                ("Reglas del juego", "rules"),
                (f"Bots, comida ({st['food']}) y virus ({st['viruses']})", "world"),
                ("Aviso a todos los jugadores…", "notice"),
                (f"Clave para entrar: {'sí' if st['password'] else 'no'}…", "password"),
                ("Cambiar la clave de admin de la partida…", "adminpass"),
                (f"Bloqueos ({len(st['ip_bans'])} IPs, {len(st['banned'])} nombres)", "bans"),
                (f"Equipos de la partida ({len(st['machines'])})", "machines"),
                ("Consola de comandos", "console"),
                ("Terminar la partida para todos…", "end"),
            ]

        def subtitle():
            st = cache["state"]
            if not st:
                return ""
            pause = st["pause"]
            text = f"Anfitrión: {next((m['nick'] for m in st['machines'] if m['host']), '?')}"
            text += f" · relevos: {st['host_changes']}"
            if pause:
                text += f" · EN PAUSA: {pause['reason']}"
            return text

        while True:
            choice = self.menu(f"Partida «{g['name']}»", items, subtitle)
            if choice is None:
                return
            cur = cache.get("g") or g
            cache["t"] = 0
            self.game_action(cur, choice, cache["state"])

    def game_action(self, g, choice, st):
        admin = lambda line: self.run(line, self.net.admin, g, line)    # noqa: E731
        if choice == "players":
            self.screen_players(g)
        elif choice == "pause":
            dur = self.ask("¿Cuánto tiempo? (30s, 5m, 1h; vacío = hasta reanudar)")
            if dur is None:
                return
            reason = self.ask("Motivo que verán los jugadores (vacío = el de siempre)")
            if reason is None:
                return
            admin(f"pause {dur.strip()} {reason}".replace("  ", " ").strip())
        elif choice == "resume":
            admin("resume")
        elif choice == "rules":
            self.screen_rules(g)
        elif choice == "world":
            self.screen_world(g)
        elif choice == "notice":
            text = self.ask("Aviso")
            if text:
                self.run("Aviso", self.net.game_request, g, {"op": "gamenotice", "text": text})
        elif choice == "password":
            text = self.ask("Nueva clave para entrar (vacío = sin clave)", secret=True)
            if text is not None:
                admin(f"password {shlex.quote(text)}" if text else "password off")
        elif choice == "adminpass":
            new = self.ask("Nueva clave de admin (mínimo 4)", secret=True)
            if not new or len(new) < 4:
                self.message = "Error: al menos 4 caracteres." if new else ""
                return
            if self.ask("Repítela", secret=True) != new:
                self.message = "Error: no coinciden."
                return
            salt = adminkey.new_salt()
            x = adminkey.private_key(new, salt)
            out = self.run("Clave de admin", self.net.admin, g, f"__adminkey {salt} {adminkey.public_key(x)}")
            if out and out.startswith("Admin password changed"):
                self.net.game_keys[g["gid"]] = x
        elif choice == "bans":
            text = "\n\n".join(self.net.admin(g, c) for c in ("ipbans", "trusted"))
            text += "\n\nNombres vetados: " + (", ".join(st["banned"]) if st and st["banned"] else "ninguno")
            text += "\n\nPara quitar un bloqueo, en la consola: ipunban <ip>, unban <nombre>, untrust <ip>"
            self.show("Bloqueos", text)
        elif choice == "machines":
            self.run("Equipos de la partida", self.net.admin, g, "peers")
        elif choice == "console":
            self.screen_console(g)
        elif choice == "end":
            if self.confirm(f"¿Terminar «{g['name']}» para todos?"):
                reason = self.ask("Motivo (vacío = el de siempre)") or ""
                self.run("Terminar", self.net.game_request, g, {"op": "endgame", "reason": reason})

    def screen_players(self, g):
        cache = {"t": 0, "players": []}

        def items():
            if time.monotonic() - cache["t"] > 1.0:
                st = self.state_of(self.net.game(g["gid"]) or g)
                cache["players"], cache["t"] = (st["players"] if st else []), time.monotonic()
            rows = []
            for p in cache["players"]:
                flags = [f for f, on in (("muerto", not p["alive"]), ("congelado", p["frozen"]),
                                          ("dios", p["god"]), (f"vel x{p['speed']:g}", p["speed"] != 1)) if on]
                rows.append((f"{p['name'][:16]:<16} {p['kind']:<8} {p['mass']:>7} {p['cells']:>3}  "
                             f"{p['ip'] or '-':<15} {', '.join(flags)}", p))
            return rows
        while True:
            p = self.menu(f"Jugadores de «{g['name']}»", items,
                          lambda: f"{'NOMBRE':<16} {'TIPO':<8} {'MASA':>7} {'CÉL':>3}  {'IP':<15} ESTADO")
            if p is None:
                return
            self.screen_player(g, p)

    def screen_player(self, g, p):
        pid = p["id"]
        actions = [("Dar masa…", "give"), ("Quitar masa…", "shrink"), ("Fijar masa…", "mass"),
                   ("Matar", "kill"), ("Obligar a dividirse", "split"), ("Reiniciar (masa inicial)", "reset"),
                   ("Congelar / descongelar", "freeze"), ("Modo dios sí / no", "god"), ("Velocidad…", "speed"),
                   ("Llevar junto a otro jugador…", "tp"), ("Renombrar…", "rename"), ("Color…", "color"),
                   ("Expulsar…", "kick")]
        if p["kind"] == "human":
            actions += [("Vetar su nombre…", "ban"), ("Bloquear su IP…", "ipban"), ("Que entre sin clave (su IP)", "trust")]
        while True:
            a = self.menu(f"{p['name']} ({p['kind']}, masa {p['mass']})", lambda: actions)
            if a is None:
                return
            line = None
            if a in ("give", "shrink"):
                amount = self.ask("Cantidad (500) o porcentaje (50%)")
                line = f"{a} {pid} {amount}" if amount else None
            elif a == "mass":
                v = self.ask_number("Masa total")
                line = f"mass {pid} {v:g}" if v is not None else None
            elif a == "speed":
                v = self.ask_number("Multiplicador (0.1 a 5; 1 = normal)", 1)
                line = f"speed {pid} {v:g}" if v is not None else None
            elif a == "tp":
                other = self.ask("Nombre del otro jugador")
                line = f"tp {pid} {shlex.quote(other)}" if other else None
            elif a == "rename":
                new = self.ask("Nombre nuevo", default=p["name"])
                line = f"rename {pid} {shlex.quote(new)}" if new else None
            elif a == "color":
                c = self.ask("Color (#rrggbb)", default="#")
                line = f"color {pid} {c}" if c and c != "#" else None
            elif a in ("kick", "ban", "ipban"):
                reason = self.ask("Motivo que verá (vacío = el de siempre)")
                if reason is None:
                    continue
                target = shlex.quote(p["name"]) if a == "ban" else pid
                line = f"{a} {target} {reason}".strip()
            elif a == "trust":
                line = f"trust {pid}"
            else:
                line = f"{a} {pid}"
            if line:
                self.run(line, self.net.admin, g, line)
                if a in ("kick", "ban", "ipban"):
                    return

    def screen_rules(self, g):
        cache = {"t": 0, "rules": {}}

        def items():
            if time.monotonic() - cache["t"] > 1.5:
                st = self.state_of(self.net.game(g["gid"]) or g)
                cache["rules"], cache["t"] = (st["rules"] if st else {}), time.monotonic()
            return [(f"{name:<14} {r['value']:>10g}{'*' if r['value'] != r['default'] else ' '} "
                     f"(defecto {r['default']:g})  {RULE_NAMES.get(name, r['desc'])}", name)
                    for name, r in cache["rules"].items()]
        while True:
            name = self.menu(f"Reglas de «{g['name']}»", items, lambda: "* = cambiada. Se aplican al momento a todos.")
            if name is None:
                return
            r = cache["rules"][name]
            v = self.ask(f"{name} ({r['min']:g} a {r['max']:g}; «default» = {r['default']:g})", default=f"{r['value']:g}")
            if v:
                self.run("Regla", self.net.admin, g, f"rule {name} {v}")
                cache["t"] = 0

    def screen_world(self, g):
        items = [("Bots de IA…", "neural"), ("Bots clásicos…", "classic"), ("Cantidad de comida…", "food"),
                 ("Cantidad de virus…", "viruses"), ("Cómo va la IA de los bots", "brain")]
        while True:
            a = self.menu(f"Bots, comida y virus de «{g['name']}»", lambda: items)
            if a is None:
                return
            if a == "brain":
                self.run("IA de los bots", self.net.admin, g, "brain")
                continue
            v = self.ask_number({"neural": "Número de bots de IA", "classic": "Número de bots clásicos",
                                 "food": "Comida en el mapa (0 a 5000)", "viruses": "Virus (0 a 30)"}[a])
            if v is None:
                continue
            line = f"bots {int(v)} {a}" if a in ("neural", "classic") else f"{a} {int(v)}"
            self.run(line, self.net.admin, g, line)

    def screen_console(self, g):
        log = [f"Consola de «{g['name']}». Los mismos comandos que en server.py; «help» para verlos. Esc para salir."]
        while True:
            self.frame(f"Consola · {g['name']}")
            h, _ = self.scr.getmaxyx()
            lines = [ln for block in log for ln in block.splitlines()]
            for i, line in enumerate(lines[-(h - 8):]):
                self.put(4 + i, 2, line, curses.color_pair(1) if line.startswith("> ") else 0)
            self.scr.refresh()
            line = self.ask(">")
            if line is None:
                return
            if not line.strip():
                continue
            self.busy("Enviando")
            try:
                out = self.net.admin(self.net.game(g["gid"]) or g, line.strip())
            except SysError as e:
                out = f"Error: {e}"
            log += ["> " + line.strip(), out]

    # ───── Equipos ─────
    def node_label(self, n):
        if n["role"] == "leader":
            where = f"anfitrión de «{n.get('game')}»"
        elif n.get("game"):
            where = f"en «{n['game']}»"
        else:
            where = "sin partida"
        pol = n.get("policy") or {}
        flags = [t for t, on in (("no crea", not pol.get("allow_create", True)),
                                  ("no se une", not pol.get("allow_join", True))) if on]
        return (f"{n['nick'][:22]:<22} {n['ip'] + ':' + str(n['port']):<21} v{n.get('version', '?'):<7} "
                f"{where[:30]:<30} {', '.join(flags)}")

    def screen_nodes(self):
        while True:
            n = self.menu("Equipos de la red", lambda: [(self.node_label(n), n["peer"]) for n in self.net.node_list()],
                          lambda: f"{'EQUIPO':<22} {'DIRECCIÓN':<21} {'VERSIÓN':<8} {'ESTADO':<30} LÍMITES")
            if n is None:
                return
            self.screen_node(n)

    def screen_node(self, peer):
        def node():
            return next((n for n in self.net.node_list() if n["peer"] == peer), None)

        def items():
            n = node()
            if n is None:
                return [("(este equipo ya no se ve en la red)", None)]
            pol = n.get("policy") or {}
            return [
                ("Estado", "status"),
                ("Impedir que cree partidas" if pol.get("allow_create", True) else "Permitir que cree partidas", "create"),
                ("Impedir que se una a partidas" if pol.get("allow_join", True) else "Permitir que se una a partidas", "join"),
                ("Sacarlo de su partida…", "leave"),
                ("Aviso en su pantalla…", "notice"),
                ("Forzar que se actualice", "update"),
            ]
        while True:
            a = self.menu("Equipo", items, lambda: self.node_label(node()) if node() else "")
            n = node()
            if a is None or n is None:
                return
            if self.net.factory_x is None:
                self.message = "Error: para controlar equipos hace falta desbloquear la clave de sysadmin."
                continue
            pol = n.get("policy") or {}
            if a == "status":
                res = self.run_node(n, {"op": "status"})
                if res and res.get("ok"):
                    self.show(f"Estado de {n['nick']}", format_status(res["data"]))
            elif a == "create":
                self.run_node(n, {"op": "policy", "allow_create": not pol.get("allow_create", True)}, show=True)
            elif a == "join":
                self.run_node(n, {"op": "policy", "allow_join": not pol.get("allow_join", True)}, show=True)
            elif a == "leave":
                reason = self.ask("Motivo que verá (vacío = el de siempre)")
                if reason is not None:
                    self.run_node(n, {"op": "leave", "reason": reason}, show=True)
            elif a == "notice":
                text = self.ask("Aviso")
                if text:
                    self.run_node(n, {"op": "notice", "text": text}, show=True)
            elif a == "update":
                self.busy("Buscando versión nueva")
                self.run_node(n, {"op": "update"}, show=True)

    def run_node(self, n, cmd, show=False):
        self.busy("Enviando")
        try:
            res = self.net.node_request(n, cmd)
        except SysError as e:
            self.message = f"Error: {e}"
            return None
        if show or not res.get("ok"):
            self.message = res.get("out", "")
        return res

    # ───── Toda la red ─────
    def screen_network(self):
        items = [("Pausar todas las partidas…", "pause"), ("Reanudar todas las partidas", "resume"),
                 ("Aviso a todos los jugadores…", "notice"), ("Cambiar una regla en todas las partidas…", "rule"),
                 ("Poner los bots de todas las partidas…", "bots"), ("Terminar todas las partidas…", "end"),
                 ("Impedir crear partidas en todos los equipos", "nocreate"),
                 ("Permitir crear partidas en todos los equipos", "create"),
                 ("Forzar que se actualicen todos los equipos", "update")]
        while True:
            a = self.menu("Acciones en toda la red", lambda: items,
                          lambda: f"{plural(len(self.net.games()), 'partida', 'partidas')} y "
                                  f"{plural(len(self.net.node_list()), 'equipo', 'equipos')} a la vista")
            if a is None:
                return
            if self.net.factory_x is None:
                self.message = "Error: las acciones en toda la red necesitan la clave de sysadmin."
                continue
            if a == "pause":
                dur = self.ask("¿Cuánto tiempo? (30s, 5m, 1h; vacío = hasta reanudar)")
                if dur is None:
                    continue
                reason = self.ask("Motivo") or ""
                line = f"pause {dur.strip()} {reason}".replace("  ", " ").strip()
                self.run_all("Pausar", {"op": "admin", "line": line})
            elif a == "resume":
                self.run_all("Reanudar", {"op": "admin", "line": "resume"})
            elif a == "notice":
                text = self.ask("Aviso para todos")
                if text:
                    self.run_all("Aviso", {"op": "gamenotice", "text": text})
            elif a == "rule":
                name = self.menu("¿Qué regla?", lambda: [(f"{n:<14} {RULE_NAMES.get(n, spec[4])}", n) for n, spec in game.RULES.items()])
                if name:
                    v = self.ask(f"Valor para {name} en todas («default» = por defecto)")
                    if v:
                        self.run_all("Regla", {"op": "admin", "line": f"rule {name} {v}"})
            elif a == "bots":
                kind = self.menu("¿Qué bots?", lambda: [("Bots de IA", "neural"), ("Bots clásicos", "classic")])
                if kind:
                    v = self.ask_number("¿Cuántos en cada partida?")
                    if v is not None:
                        self.run_all("Bots", {"op": "admin", "line": f"bots {int(v)} {kind}"})
            elif a == "end":
                if self.confirm("¿Terminar TODAS las partidas de la red?"):
                    reason = self.ask("Motivo") or ""
                    self.run_all("Terminar", {"op": "endgame", "reason": reason})
            elif a in ("nocreate", "create"):
                self.show("Crear partidas", self.wait(self.net.for_all_nodes, {"op": "policy", "allow_create": a == "create"}))
            elif a == "update":
                if self.confirm("Los equipos que tengan versión nueva se reiniciarán. ¿Seguir?"):
                    self.show("Actualizar", self.wait(self.net.for_all_nodes, {"op": "update"}))

    def wait(self, fn, *args):
        self.busy("Enviando a todos")
        return fn(*args)

    def run_all(self, title, cmd):
        self.show(title, self.wait(self.net.for_all_games, cmd))


def plural(n, one, many):
    return f"{n} {one if n == 1 else many}"


def format_status(d):
    up = d.get("uptime", 0)
    upd = d.get("update_info") or {}
    pol = d.get("policy") or {}
    lines = [
        f"Equipo:            {d.get('nick')}  ({d.get('address')})",
        f"Versión:           {d.get('version')}   actualizaciones: {UPDATE_STATES.get(upd.get('state'), '-')}"
        + (f" ({upd['version']})" if upd.get("version") else ""),
        f"En marcha desde:   hace {up // 3600} h {up % 3600 // 60} min",
        f"Partida:           {d.get('game') or '(ninguna)'}" + (f"  · anfitrión: {d.get('host')}" if d.get("game") else ""),
        f"Papel:             {ROLES.get(d.get('role'), d.get('role'))}",
        f"Jugadores aquí:    {d.get('players_here', 0)}",
        f"Puede crear:       {'sí' if pol.get('allow_create', True) else 'no'}",
        f"Puede unirse:      {'sí' if pol.get('allow_join', True) else 'no'}",
        f"Claves de fábrica: {d.get('sysadmin_keys', 0)}",
    ]
    return "\n".join(lines)


def run(peers=(), password=None, key_file=None):
    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")      # que Esc responda al momento
    network = Network(peers)
    network.key_file = key_file
    if password is not None:
        network.unlock(password, key_file)

    def body(scr):
        ui = UI(scr, network)
        try:
            ui.main()
        except Quit:
            pass
    curses.wrapper(body)
