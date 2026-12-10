"""
Consola de sysadmin de toda la red: «maggar --admin».

Funciona como la consola de una partida (escribes un comando y te contesta), pero alcanza a
todas las partidas y equipos de la red local. Escribe «help» para ver los comandos.
"""
import getpass
import os
import shlex
import time

import adminkey
import node as net
import server as game
from sysadmin import Network, SysError, key_path

HELP = """
Consola de sysadmin de la red (escribe los nombres con espacios entre comillas):

  Ver la red
    games                         Partidas de la red (con un número para nombrarlas)
    nodes                         Equipos de la red (con un número para nombrarlos)
    find <ip[:puerto]>            Buscar equipos también en esa dirección

  Claves
    unlock                        Desbloquear la clave de sysadmin (manda en todo)
    lock                          Volver a bloquearla
    login <partida>               Usar la clave de admin de una partida (solo esa partida)
    keys                          Claves de sysadmin que acepta cada equipo
    keys add <clave pública>      Enviar una clave nueva a todos los equipos, firmada con la tuya
                                  (pega la línea que muestra «maggar --admin-keygen»)
    keys remove <huella>          Retirar una clave en todos los equipos (perdida o robada)
    keys sync                     Pasar a todos los equipos las claves añadidas que les falten

  Partidas
    use <partida>                 Elegir una partida: después escribe sus comandos tal cual
                                  (list, kill ana, pause 5m, rule speed 800…)
    use                           Dejar de usarla
    game <partida> <comando>      Un comando en una partida sin elegirla (game 2 list)
    all <comando>                 Un comando en TODAS las partidas (all pause 5m cenamos,
                                  all notice "Recogemos en 5 minutos", all rule speed 800)
    end <partida|all> [motivo]    Terminar la partida (o todas) para todos
    ranking                       Ranking histórico de la red (dura entre sesiones)
    ranking reset                 Borrarlo en todos los equipos
    merge <partida1> <partida2> [nombre]
                                  Juntar: los jugadores y equipos de partida2 pasan a partida1
                                  con su masa; partida2 desaparece. Con nombre, la renombra.
    split <partida> <nombre1> <nombre2> <jugador|@equipo> [...]
                                  Separar: los jugadores y equipos que indiques van a una partida
                                  nueva (nombre2) con las mismas reglas, claves y bots; el resto
                                  sigue en la original, que pasa a llamarse nombre1.
                                  (split "partida de leo" "leo 1" "leo 2" ana luis @aula-03)
    help game                     Los comandos de partida

  Equipos (necesitan la clave de sysadmin)
    node <equipo|all> status      Versión, partida, papel, límites y actualizaciones
    node <equipo|all> nocreate    Impedir que cree partidas      (create: permitirlo)
    node <equipo|all> nojoin      Impedir que se una a partidas  (join: permitirlo)
    node <equipo|all> leave [motivo]   Sacarlo de su partida
    node <equipo|all> notice <texto>   Aviso en su pantalla
    node <equipo|all> update      Forzar que se actualice (se reinicia si hay versión nueva)

  quit                            Salir

<partida> es el número de «games», el nombre (vale el principio) o el id.
<equipo> es el número de «nodes», el nombre (vale el principio), la IP o IP:puerto.
""".strip("\n")

GAME_HELP_EXTRA = """
P2P (app de Linux):
  peers                         Computers in the game, which one is the host and versions
  notice <text>                 Show a message to every player in the game
  adminpass <new password>      Change the game's admin password for everyone
""".rstrip("\n")

SYS_COMMANDS = ("help", "games", "nodes", "find", "unlock", "lock", "login", "keys", "use", "game", "all", "end",
                "merge", "split", "node", "ranking", "quit", "exit")
GAME_COMMANDS = tuple(sorted(set(game.COMMANDS) | {"peers", "notice", "adminpass"}))
NODE_ACTIONS = ("status", "nocreate", "create", "nojoin", "join", "leave", "notice", "update")

ROLES = {"leader": "anfitrión", "follower": "jugando (otro es el anfitrión)", "idle": "sin partida",
         "connecting": "cambiando de anfitrión"}
UPDATE_STATES = {"idle": "sin comprobar todavía", "checking": "comprobando", "downloading": "descargando",
                 "ready": "versión nueva lista", "uptodate": "al día", "error": "error al comprobar",
                 "off": "desactivadas"}


class ConsoleError(Exception):
    pass


def plural(n, one, many):
    return f"{n} {one if n == 1 else many}"


class Console:
    def __init__(self, network, key_file=None, ask_password=getpass.getpass, confirm=None):
        self.net = network
        self.key_file = key_file or key_path()
        self.ask_password = ask_password
        self.confirm = confirm or (lambda q: input(q + " (s/n) ").strip().lower() in ("s", "si", "sí", "y"))
        self.current = None          # gid de la partida elegida con «use»
        self.last_games = []
        self.last_nodes = []

    # ───── Prompt ─────
    def prompt(self):
        g = self.net.game(self.current) if self.current else None
        if self.current and g is None:
            return "sysadmin [partida terminada]> "
        return f"sysadmin [{g['name']}]> " if g else "sysadmin> "

    # ───── Una línea ─────
    def run_line(self, line):
        line = line.strip()
        if not line or line.startswith("#"):
            return ""
        try:
            parts = shlex.split(line)
        except ValueError as e:
            return f"Error: {e}"
        cmd = parts[0].lower()
        try:
            if cmd == "split" and len(parts) < 4:
                # «split ana» es el comando de partida (obligar a dividirse); el de sysadmin lleva más
                if self.current:
                    return self.game_line(self.pick_game(self.current), line)
                return ("Uso: split <partida> <nombre1> <nombre2> <jugador|@equipo> [...]   "
                        "(«split <jugador>», dentro de una partida, la obliga a dividirse)")
            if cmd in SYS_COMMANDS and not (cmd in ("quit", "exit")):
                return getattr(self, "cmd_" + cmd)(parts[1:], line)
            if self.current:
                return self.game_line(self.pick_game(self.current), line)
            if cmd in GAME_COMMANDS:
                return (f'«{cmd}» es un comando de partida: elige una con «use <partida>», '
                        f'o escribe «game <partida> {line}» o «all {line}».')
            return f'Comando desconocido «{parts[0]}». Escribe «help».'
        except (ConsoleError, SysError) as e:
            return f"Error: {e}"

    # ───── Elegir partidas y equipos ─────
    def pick_game(self, token, retry=True):
        try:
            return self._pick_game(token)
        except ConsoleError:
            if not retry:
                raise
            self.net.refresh()          # quizá acaba de cambiar (merge, split, relevo…)
            return self._pick_game(token)

    def _pick_game(self, token):
        games = self.net.games()
        t = token.lstrip("#")
        if t.isdigit():
            source = self.last_games or games
            i = int(t) - 1
            if not 0 <= i < len(source):
                raise ConsoleError(f"No hay partida número {t}. Escribe «games».")
            gid = source[i]["gid"]
            found = [g for g in games if g["gid"] == gid]
        else:
            found = [g for g in games if g["gid"] == token]
            if not found:
                low = token.lower()
                found = [g for g in games if g["name"].lower() == low] or \
                        [g for g in games if g["name"].lower().startswith(low)]
        if not found:
            raise ConsoleError(f"No veo ninguna partida «{token}». Escribe «games».")
        if len(found) > 1:
            raise ConsoleError(f"«{token}» vale para varias: {', '.join(g['name'] for g in found)}. Usa el número.")
        return found[0]

    def pick_nodes(self, token):
        try:
            return self._pick_nodes(token)
        except ConsoleError:
            self.net.refresh()
            return self._pick_nodes(token)

    def _pick_nodes(self, token):
        nodes = self.net.node_list()
        if token.lower() == "all":
            if not nodes:
                raise ConsoleError("No se ve ningún equipo en la red.")
            return nodes
        t = token.lstrip("#")
        if t.isdigit():
            source = self.last_nodes or nodes
            i = int(t) - 1
            if not 0 <= i < len(source):
                raise ConsoleError(f"No hay equipo número {t}. Escribe «nodes».")
            peer = source[i]["peer"]
            found = [n for n in nodes if n["peer"] == peer]
        else:
            low = token.lower()
            found = [n for n in nodes if f"{n['ip']}:{n['port']}" == token] or \
                    [n for n in nodes if n["ip"] == token] or \
                    [n for n in nodes if n["nick"].lower() == low] or \
                    [n for n in nodes if n["nick"].lower().startswith(low)]
        if not found:
            raise ConsoleError(f"No veo ningún equipo «{token}». Escribe «nodes».")
        if len(found) > 1:
            names = ", ".join(f"{n['nick']} ({n['ip']}:{n['port']})" for n in found)
            raise ConsoleError(f"«{token}» vale para varios: {names}. Usa el número o IP:puerto.")
        return found

    # ───── Comandos de partida ─────
    def game_line(self, g, line):
        word = line.split()[0].lower()
        if word in ("help", "?"):
            return self.cmd_help(["game"], line)
        if word == "adminpass":
            new = line[len(line.split()[0]):].strip()
            if len(new) < 4:
                return "Uso: adminpass <nueva clave> (al menos 4 caracteres)."
            salt = adminkey.new_salt()
            x = adminkey.private_key(new, salt)
            out = self.net.admin(g, f"__adminkey {salt} {adminkey.public_key(x)}")
            if out.startswith("Admin password changed"):
                self.net.game_keys[g["gid"]] = x
            return out
        return self.net.admin(g, line)

    # ───── Comandos de sysadmin ─────
    def cmd_help(self, args, line):
        if args and args[0].lower() in ("game", "partida"):
            text = game.ADMIN_HELP.replace("Admin commands", "Game commands") + "\n\n" + GAME_HELP_EXTRA
            return text + "\n\nÚsalos tras «use <partida>», o con «game <partida> …» o «all …»."
        return HELP

    def cmd_games(self, args, line):
        self.net.refresh()
        games = self.net.games()
        self.last_games = games
        if not games:
            return "No se ve ninguna partida en la red (prueba «find <ip>» si la red bloquea los anuncios)."
        rows = [f"{'#':<3} {'PARTIDA':<26} {'ANFITRIÓN':<22} {'JUG':>3} {'BOTS':>4} {'EQUIPOS':>7}  VERSIÓN"]
        for i, g in enumerate(games, 1):
            mark = "*" if g["gid"] == self.current else " "
            lock = "  con clave" if g.get("pw") else ""
            rows.append(f"{i:<2}{mark} {g['name'][:26]:<26} {g['host'][:22]:<22} {g['humans']:>3} {g['bots']:>4} "
                        f"{g.get('machines', 1):>7}  {g.get('version', '?')}{lock}")
        signed = "con la clave de sysadmin" if self.net.factory_x is not None else \
            "sin clave de sysadmin: usa «unlock» o «login <partida>»"
        return "\n".join(rows) + f"\n({plural(len(games), 'partida', 'partidas')}; {signed})"

    def cmd_nodes(self, args, line):
        self.net.refresh()
        nodes = self.net.node_list()
        self.last_nodes = nodes
        if not nodes:
            return "No se ve ningún equipo en la red (prueba «find <ip>»)."
        mine = adminkey.fingerprint(self.net.factory_pub) if self.net.factory_pub else None
        rows = [f"{'#':<3} {'EQUIPO':<22} {'DIRECCIÓN':<21} {'VERSIÓN':<8} {'ESTADO':<32} {'TU CLAVE':<9} LÍMITES"]
        for i, n in enumerate(nodes, 1):
            if n["role"] == "leader":
                where = f"anfitrión de «{n.get('game')}»"
            elif n.get("game"):
                where = f"en «{n['game']}»"
            else:
                where = "sin partida"
            pol = n.get("policy") or {}
            limits = [t for t, on in (("no crea", not pol.get("allow_create", True)),
                                      ("no se une", not pol.get("allow_join", True))) if on]
            if n.get("old") or mine is None or "keys" not in n:
                trust = "-"
            else:
                trust = "sí" if mine in n["keys"] else "NO"
            rows.append(f"{i:<3} {n['nick'][:22]:<22} {n['ip'] + ':' + str(n['port']):<21} "
                        f"{n.get('version', '?'):<8} {where[:32]:<32} {trust:<9} {', '.join(limits) or '-'}")
        out = "\n".join(rows) + f"\n({plural(len(nodes), 'equipo', 'equipos')})"
        if mine and any(n.get("keys") is not None and mine not in n["keys"] for n in nodes):
            out += ("\nLos que dicen «NO» tienen una versión sin tu clave: se actualizarán solos la próxima vez "
                    "que se abran (si ya hay publicada una versión con tu clave), o a mano con install.sh.")
        return out

    def cmd_find(self, args, line):
        if not args:
            raise ConsoleError("Uso: find <ip[:puerto]>")
        ip, port = self.net.add_address(args[0])
        return f"Buscando en {ip}:{port}; si hay un equipo, saldrá en «nodes» en un par de segundos."

    def cmd_unlock(self, args, line):
        if self.net.factory_x is not None:
            return "La clave de sysadmin ya está desbloqueada."
        if not os.path.exists(self.key_file):
            raise ConsoleError(f"No hay clave en {self.key_file}. Créala con: maggar --admin-keygen")
        password = self.ask_password("Contraseña de la clave de sysadmin: ")
        try:
            self.net.unlock(password, self.key_file)
        except ValueError as e:
            raise ConsoleError(str(e))
        return f"Clave de sysadmin desbloqueada ({adminkey.fingerprint(self.net.factory_pub)})."

    def cmd_lock(self, args, line):
        self.net.factory_x = None
        self.net.factory_pub = None
        self.net.game_keys.clear()
        return "Claves bloqueadas."

    def cmd_login(self, args, line):
        if not args:
            raise ConsoleError("Uso: login <partida>")
        g = self.pick_game(" ".join(args))
        password = self.ask_password(f"Clave de admin de «{g['name']}»: ")
        for attempt in range(2):
            try:
                self.net.unlock_game(g, password)
                return f"Puedes administrar «{g['name']}» con su clave de admin."
            except (OSError, ConnectionError) as e:
                if attempt:
                    raise ConsoleError(f"No responde el anfitrión de «{g['name']}» ({e}).")
                self.net.refresh()           # quizá acaba de cambiar de anfitrión
                g = self.pick_game(g["gid"])
            except ValueError as e:
                raise ConsoleError(str(e))

    def cmd_use(self, args, line):
        if not args or args[0].lower() in ("none", "-"):
            self.current = None
            return "Ya no hay ninguna partida elegida."
        g = self.pick_game(" ".join(args))
        self.current = g["gid"]
        extra = "" if self.net.can_sign_game(g["gid"]) else \
            " Aviso: aún no puedes mandarle comandos; usa «unlock» o «login»."
        return f"Usando «{g['name']}» (anfitrión: {g['host']}). Escribe sus comandos; «use» para dejarla.{extra}"

    def cmd_game(self, args, line):
        if len(args) < 2:
            raise ConsoleError("Uso: game <partida> <comando>")
        g = self.pick_game(args[0])
        return self.game_line(g, " ".join(shlex.quote(a) for a in args[1:]))

    def cmd_all(self, args, line):
        if not args:
            raise ConsoleError("Uso: all <comando de partida>   (all pause 5m, all notice hola, all rule speed 800)")
        rest = line.split(None, 1)[1]
        if args[0].lower() in ("adminpass", "help"):
            raise ConsoleError(f"«{args[0]}» no se puede mandar a todas las partidas a la vez.")
        games = self.net.games()
        if not games:
            return "No se ve ninguna partida en la red."
        out = []
        for g in games:
            try:
                out.append(f"«{g['name']}»: {self.net.admin(g, rest)}")
            except SysError as e:
                out.append(f"«{g['name']}»: Error: {e}")
        return "\n".join(out)

    def cmd_end(self, args, line):
        if not args:
            raise ConsoleError("Uso: end <partida|all> [motivo]")
        reason = " ".join(args[1:])
        targets = self.net.games() if args[0].lower() == "all" else [self.pick_game(args[0])]
        if not targets:
            return "No se ve ninguna partida en la red."
        names = ", ".join(f"«{g['name']}»" for g in targets)
        if not self.confirm(f"¿Terminar {names} para todos sus jugadores?"):
            return "Cancelado."
        out = []
        for g in targets:
            try:
                res = self.net.game_request(g, {"op": "endgame", "reason": reason})
                out.append(res.get("out", ""))
            except SysError as e:
                out.append(f"«{g['name']}»: Error: {e}")
            if g["gid"] == self.current:
                self.current = None
        return "\n".join(out)

    def need_factory(self, what):
        if self.net.factory_x is None:
            raise ConsoleError(f"{what} necesita la clave de sysadmin: escribe «unlock».")

    def cmd_merge(self, args, line):
        if len(args) < 2:
            raise ConsoleError("Uso: merge <partida1> <partida2> [nombre nuevo]")
        self.need_factory("Juntar partidas")
        dest, src = self.pick_game(args[0]), self.pick_game(args[1])
        if dest["gid"] == src["gid"]:
            raise ConsoleError("Son la misma partida.")
        name = " ".join(args[2:]).strip()
        result = f"«{name}»" if name else f"«{dest['name']}»"
        if not self.confirm(f"Los jugadores de «{src['name']}» pasan a «{dest['name']}» y quedará solo "
                            f"{result}. ¿Seguir?"):
            return "Cancelado."
        prep = self.net.game_request(dest, {"op": "mergeprep", "name": name})
        if not prep.get("ok"):
            return "Error: " + prep.get("out", "el destino no acepta")
        dest_addr = {"gid": dest["gid"], "ip": dest["ip"], "port": dest["port"], "ticket": prep["data"]["ticket"]}
        res = self.net.game_request(src, {"op": "mergeinto", "dest": dest_addr})
        if src["gid"] == self.current:
            self.current = dest["gid"]
        return res.get("out", "") if res.get("ok") else "Error: " + res.get("out", "sin respuesta")

    def cmd_split(self, args, line):
        self.need_factory("Separar partidas")
        g = self.pick_game(args[0])
        name1, name2, picks = args[1], args[2], args[3:]
        res = self.net.game_request(g, {"op": "gamestate"})
        if not res.get("ok"):
            return "Error: " + res.get("out", "sin respuesta")
        st = res["data"]
        humans = [p for p in st["players"] if p["kind"] == "human"]
        machines = {m["peer"]: m for m in st["machines"]}
        peers2, chosen, whole = set(), set(), set()
        for token in picks:
            if token.startswith("@"):
                low = token[1:].lower()
                found = [m for m in machines.values() if m["nick"].lower() == low] or \
                        [m for m in machines.values() if m["nick"].lower().startswith(low)]
                what = "equipo"
            else:
                low = token.lower()
                found = [p for p in humans if p["id"] == token or p["name"].lower() == low] or \
                        [p for p in humans if p["name"].lower().startswith(low)]
                what = "jugador"
            if not found:
                raise ConsoleError(f"No hay ningún {what} «{token}» en «{g['name']}».")
            if len(found) > 1:
                names = ", ".join(x.get("name") or x["nick"] for x in found)
                raise ConsoleError(f"«{token}» vale para varios: {names}.")
            peers2.add(found[0]["peer"])
            (whole if token.startswith("@") else chosen).add(found[0].get("id") or found[0]["peer"])
        # Un equipo no puede estar en dos partidas: sus jugadores van todos juntos
        for peer in peers2 - whole:
            mine = [p for p in humans if p.get("peer") == peer]
            if any(p["id"] not in chosen for p in mine):
                names = ", ".join(p["name"] for p in mine)
                raise ConsoleError(f"{names} juegan en el mismo equipo ({machines[peer]['nick']}) y no se pueden "
                                   f"separar. Nómbralos a todos o usa @{machines[peer]['nick']}.")

        def describe(peers):
            parts = []
            for peer in peers:
                names = [p["name"] for p in humans if p.get("peer") == peer]
                parts.append(f"{machines[peer]['nick']} ({', '.join(names) or 'sin jugadores'})")
            return "; ".join(parts) or "ningún equipo"
        stay = [m["peer"] for m in st["machines"] if m["peer"] not in peers2]
        if not stay:
            raise ConsoleError("Todos los equipos irían a la nueva: no hace falta separar.")
        question = (f"«{g['name']}» se separa en:\n  «{name1}»: {describe(stay)}\n"
                    f"  «{name2}»: {describe(sorted(peers2, key=lambda x: list(machines).index(x)))}\n¿Seguir?")
        if not self.confirm(question):
            return "Cancelado."
        res = self.net.game_request(g, {"op": "splitgame", "name1": name1, "name2": name2, "peers": sorted(peers2)})
        return res.get("out", "") if res.get("ok") else "Error: " + res.get("out", "sin respuesta")

    def cmd_keys(self, args, line):
        sub = args[0].lower() if args else ""
        if sub == "":
            return self.keys_table()
        if sub not in ("add", "remove", "sync"):
            raise ConsoleError("Uso: keys | keys add <clave pública> | keys remove <huella> | keys sync")
        self.need_factory("Cambiar las claves de los equipos")
        nodes = [n for n in self.net.node_list() if not n.get("old")]
        if not nodes:
            raise ConsoleError("No se ve ningún equipo en la red (prueba «find <ip>»).")
        known, trusted = self.collect_trust(nodes)
        if sub == "add":
            text = line.split(None, 2)[2] if len(line.split(None, 2)) > 2 else ""
            try:
                pub = adminkey.parse_public_key(text)
            except ValueError as e:
                raise ConsoleError(str(e))
            note = text.split("#", 1)[1].strip() if "#" in text else ""
            records = known + [adminkey.make_trust_record("add", pub, self.net.factory_x, note,
                                                          adminkey.next_seq(known))]
            title = f"Clave {adminkey.fingerprint(pub)} enviada a los equipos:"
        elif sub == "remove":
            if len(args) < 2:
                raise ConsoleError("Uso: keys remove <huella>   (las huellas salen en «keys»)")
            fp = args[1].lower()
            matches = [k for k in trusted if adminkey.fingerprint(k) == fp or adminkey.fingerprint(k).startswith(fp)]
            if len(matches) != 1:
                raise ConsoleError(f"No reconozco la huella «{args[1]}». Mira «keys».")
            pub = matches[0]
            if set(trusted) == {pub}:
                raise ConsoleError("Es la única clave que aceptan los equipos: añade otra antes de retirarla.")
            mine = pub == self.net.factory_pub
            if not self.confirm(f"¿Retirar la clave {adminkey.fingerprint(pub)} en todos los equipos?"
                                + (" Es la que estás usando: después no podrás mandar nada con ella." if mine else "")):
                return "Cancelado."
            records = known + [adminkey.make_trust_record("revoke", pub, self.net.factory_x,
                                                          seq=adminkey.next_seq(known))]
            title = f"Clave {adminkey.fingerprint(pub)} retirada en los equipos:"
        else:
            records = known
            title = "Claves sincronizadas:"
        out = [title]
        for n in nodes:
            try:
                res = self.net.node_request(n, {"op": "trust", "records": records})
                out.append("  " + (res.get("out") if res.get("ok") else f"Error: {res.get('out')}"))
            except SysError as e:
                out.append(f"  Error: {e}")
        if sub != "sync":
            out.append("Los equipos que ahora estén apagados la recibirán al jugar con cualquiera de estos.")
        return "\n".join(out)

    def collect_trust(self, nodes):
        """Registros de claves y claves aceptadas que conocen los equipos (para no perder ninguno)."""
        records, trusted = {}, set()
        for n in nodes:
            try:
                res = self.net.node_request(n, {"op": "status"})
            except SysError:
                continue
            if res.get("ok"):
                for r in res["data"].get("trust", []):
                    records[r.get("e")] = r
                trusted |= set(res["data"].get("trusted", []))
        return list(records.values()), sorted(trusted)

    def keys_table(self):
        self.net.refresh()
        nodes = [n for n in self.net.node_list() if n.get("keys") is not None]
        if not nodes:
            return "No se ve ningún equipo que diga qué claves acepta."
        mine = adminkey.fingerprint(self.net.factory_pub) if self.net.factory_pub else None
        fps = sorted({fp for n in nodes for fp in n["keys"]})
        rows = [f"{'HUELLA':<22} {'LA ACEPTAN':<12} EQUIPOS QUE NO"]
        for fp in fps:
            missing = [n["nick"] for n in nodes if fp not in n["keys"]]
            mark = " (la tuya)" if fp == mine else ""
            rows.append(f"{fp + mark:<22} {len(nodes) - len(missing)} de {len(nodes):<6} {', '.join(missing) or '-'}")
        if mine and mine not in fps:
            rows.append(f"{mine + ' (la tuya)':<22} 0 de {len(nodes):<6} todos: añádela con «keys add» desde una clave que valga")
        return "\n".join(rows)

    def cmd_ranking(self, args, line):
        if self.current and not args:
            return self.game_line(self.pick_game(self.current), "ranking")
        self.need_factory("El ranking de la red")
        nodes = [n for n in self.net.node_list() if not n.get("old")]
        if not nodes:
            raise ConsoleError("No se ve ningún equipo en la red.")
        if args and args[0].lower() == "reset":
            if not self.confirm("¿Borrar el ranking histórico en todos los equipos de la red?"):
                return "Cancelado."
            gens = []
            for n in nodes:
                try:
                    res = self.net.node_request(n, {"op": "ranking", "n": 1})
                    gens.append(int(res.get("data", {}).get("gen", 0)))
                except (SysError, ValueError):
                    pass
            gen = max(gens, default=0) + 1
            out = []
            for n in nodes:
                try:
                    out.append(self.net.node_request(n, {"op": "rankreset", "gen": gen}).get("out", ""))
                except SysError as e:
                    out.append(f"Error: {e}")
            out.append("Los equipos que ahora estén apagados lo borrarán al jugar con cualquiera de estos.")
            return "\n".join(out)
        # El de cualquier equipo vale (se van juntando al jugar); se pide al que más tenga
        best = ""
        for n in nodes:
            try:
                text = self.net.node_request(n, {"op": "ranking", "n": 20}).get("out", "")
            except SysError:
                continue
            if text.count("\n") > best.count("\n"):
                best = text
        return best or "El ranking está vacío."

    def cmd_node(self, args, line):
        if len(args) < 2 or args[1].lower() not in NODE_ACTIONS:
            raise ConsoleError("Uso: node <equipo|all> <" + "|".join(NODE_ACTIONS) + ">   (escribe «help»)")
        if self.net.factory_x is None:
            raise ConsoleError("Controlar equipos necesita la clave de sysadmin: escribe «unlock».")
        nodes = self.pick_nodes(args[0])
        action = args[1].lower()
        text = " ".join(args[2:])
        cmd = {"status": {"op": "status"},
               "nocreate": {"op": "policy", "allow_create": False}, "create": {"op": "policy", "allow_create": True},
               "nojoin": {"op": "policy", "allow_join": False}, "join": {"op": "policy", "allow_join": True},
               "leave": {"op": "leave", "reason": text}, "notice": {"op": "notice", "text": text},
               "update": {"op": "update"}}[action]
        if action == "notice" and not text:
            raise ConsoleError("Uso: node <equipo|all> notice <texto>")
        if action in ("leave", "update") and len(nodes) > 1:
            what = "sacar de su partida a" if action == "leave" else "actualizar (y reiniciar si hay versión nueva)"
            if not self.confirm(f"¿{what.capitalize()} {plural(len(nodes), 'equipo', 'equipos')}?"):
                return "Cancelado."
        out = []
        for n in nodes:
            try:
                res = self.net.node_request(n, cmd)
            except SysError as e:
                out.append(f"Error: {e}")
                continue
            if action == "status" and res.get("ok"):
                out.append(format_status(res["data"]))
            else:
                out.append(res.get("out", "") if res.get("ok") else f"Error: {res.get('out', 'sin respuesta')}")
        return "\n\n".join(out) if action == "status" else "\n".join(out)


def format_status(d):
    up = d.get("uptime", 0)
    upd = d.get("update_info") or {}
    pol = d.get("policy") or {}
    return "\n".join([
        f"{d.get('nick')}  ({d.get('address')})",
        f"  Versión:           {d.get('version')}   actualizaciones: {UPDATE_STATES.get(upd.get('state'), '-')}"
        + (f" ({upd['version']})" if upd.get("version") else ""),
        f"  En marcha desde:   hace {up // 3600} h {up % 3600 // 60} min",
        f"  Partida:           {d.get('game') or '(ninguna)'}" + (f"  · anfitrión: {d.get('host')}" if d.get("game") else ""),
        f"  Papel:             {ROLES.get(d.get('role'), d.get('role'))}",
        f"  Jugadores aquí:    {d.get('players_here', 0)}",
        f"  Puede crear:       {'sí' if pol.get('allow_create', True) else 'no'}",
        f"  Puede unirse:      {'sí' if pol.get('allow_join', True) else 'no'}",
        f"  Claves de fábrica: {d.get('sysadmin_keys', 0)}",
    ])


def _setup_readline(history_file):
    """Historial (flecha arriba) y completar con Tab, si la terminal lo permite."""
    try:
        import readline
    except ImportError:
        return None
    words = sorted(set(SYS_COMMANDS) | set(GAME_COMMANDS) | set(NODE_ACTIONS) | {"all"})

    def complete(text, state):
        matches = [w + " " for w in words if w.startswith(text)]
        return matches[state] if state < len(matches) else None
    readline.set_completer(complete)
    readline.parse_and_bind("tab: complete")
    try:
        readline.read_history_file(history_file)
    except OSError:
        pass
    return readline


def run(peers=(), password=None, key_file=None, history_file=None):
    network = Network(peers)
    if password is not None:
        network.unlock(password, key_file)
    console = Console(network, key_file)
    rl = _setup_readline(history_file) if history_file else None
    print("Consola de sysadmin de la red. Escribe «help» para ver los comandos y «quit» para salir.")
    if network.factory_x is not None:
        print(f"Clave de sysadmin desbloqueada ({adminkey.fingerprint(network.factory_pub)}).")
    if not network.listening:
        print(f"Aviso: no puedo escuchar los anuncios (UDP {net.DISCOVERY_PORT}); usa «find <ip>».")
    time.sleep(2.0)       # que lleguen los primeros anuncios de la red
    print(f"Se ven {plural(len(network.games()), 'partida', 'partidas')} y "
          f"{plural(len(network.node_list()), 'equipo', 'equipos')}.")
    try:
        while True:
            try:
                line = input(console.prompt())
            except KeyboardInterrupt:
                print()
                continue
            except EOFError:
                print()
                break
            if line.strip().lower() in ("quit", "exit"):
                break
            out = console.run_line(line)
            if out:
                print(out)
    finally:
        if rl is not None:
            try:
                rl.set_history_length(500)
                rl.write_history_file(history_file)
            except OSError:
                pass
