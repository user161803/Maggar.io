"""
Nodo P2P de Maggar.io para la red local.

Cada jugador ejecuta un nodo. No hay servidor fijo:

  - Quien crea una partida empieza siendo el anfitrión: simula el mundo con la misma lógica
    que server.py y reparte a cada equipo lo que ve su célula.
  - Los demás equipos le mandan sus movimientos y reciben cada segundo una copia completa
    de la partida (mundo, jugadores, bloqueos, claves, lista de equipos).
  - Si el anfitrión se cierra o se cae, el siguiente equipo de la lista (por orden de llegada)
    continúa la partida desde la última copia, y el resto se conecta a él.
  - Las partidas se anuncian por difusión UDP en la red local; también se puede conectar
    dando la IP de cualquier equipo que esté en la partida.

El navegador de cada jugador solo habla con su propio nodo (127.0.0.1).
"""
import hmac
import json
import os
import queue
import secrets
import shlex
import socket
import struct
import threading
import time
import traceback
import zlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import adminkey
import ranking as rankmod
import server as game

PROTO = 1
DISCOVERY_PORT = 47777        # UDP: anuncios de partidas
P2P_PORT = 47777              # TCP: conexión entre equipos (se prueban los siguientes si está ocupado)
HTTP_PORT = 47780             # HTTP en 127.0.0.1: la ventana del juego
PORT_TRIES = 20

BEACON_EVERY = 1.0
GAME_SEEN_FOR = 4.0           # una partida desaparece de la lista si no se anuncia en este tiempo
LEADER_SILENCE = 2.5          # sin noticias del anfitrión en este tiempo → ha caído
FOLLOWER_SILENCE = 6.0        # el anfitrión suelta a un equipo que no da señales
SNAPSHOT_EVERY = 1.0          # copia completa de la partida a todos los equipos
CANDIDATE_WAIT = 3.0          # cuánto se espera a que el siguiente de la lista tome el relevo
MEMBER_RECONNECT = 8.0        # tras un relevo, quien no vuelve en este tiempo sale de la lista
REQUEST_TIMEOUT = 5.0
AWAY_SECONDS = 180.0          # al cerrar la app (p. ej. para actualizarla), los jugadores esperan dormidos
CRASH_AWAY_SECONDS = 60.0     # si un equipo se corta sin avisar
RESUME_AUTO = 180.0           # al abrir, se vuelve solo a la partida si se cerró hace menos de esto
RESUME_MAX_AGE = 24 * 3600    # después, el menú ofrece «Retomar» durante un día
SESSION_SAVE_EVERY = 5.0
MAX_FRAME = 16 << 20
DEFAULT_FOOD = game.FOOD_COUNT
DEFAULT_VIRUSES = game.VIRUS_COUNT
WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")

EXTRA_HELP = """
P2P (this app):
  peers                         Computers in the game, and which one is the host
  notice <text>                 Show a message to every player in the game
  ranking                       All-time ranking of the network (kept between sessions)
  adminpass <new password>      Change the admin password for everyone
  login / logout                (terminal only) Unlock / lock the admin commands
""".rstrip("\n")


def log(*args):
    print(time.strftime("%H:%M:%S"), *args, flush=True)


def lan_ip():
    return game.lan_ip()


# ───────────────────────── Mensajes por TCP ─────────────────────────
# Cada mensaje: 4 bytes de longitud + «J» y JSON, o «Z» y JSON comprimido.
def encode(obj):
    raw = json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    body = b"Z" + zlib.compress(raw, 1) if len(raw) > 4096 else b"J" + raw
    return struct.pack(">I", len(body)) + body


def _recv_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("conexión cerrada")
        buf += chunk
    return bytes(buf)


def read_frame(sock):
    (n,) = struct.unpack(">I", _recv_exact(sock, 4))
    if not 1 <= n <= MAX_FRAME:
        raise ValueError("mensaje de tamaño no válido")
    body = _recv_exact(sock, n)
    data = body[1:]
    if body[:1] == b"Z":
        d = zlib.decompressobj()
        data = d.decompress(data, MAX_FRAME)
        if d.unconsumed_tail:
            raise ValueError("mensaje demasiado grande")
    elif body[:1] != b"J":
        raise ValueError("formato desconocido")
    obj = json.loads(data.decode("utf-8"))
    if not isinstance(obj, dict):
        raise ValueError("formato no válido")
    return obj


class Conn:
    """Conexión con otro equipo: un hilo lee y otro escribe desde una cola."""

    def __init__(self, sock, on_msg, on_close):
        self.sock = sock
        self.ip = sock.getpeername()[0]
        self.on_msg = on_msg
        self.on_close = on_close
        self.q = queue.Queue(maxsize=400)
        self.alive = True
        self.last_rx = time.monotonic()
        self.peer = None
        self.nick = "?"
        self.port = 0
        self._closed = threading.Lock()

    def start(self):
        self.sock.settimeout(None)
        threading.Thread(target=self._reader, daemon=True).start()
        threading.Thread(target=self._writer, daemon=True).start()

    def _reader(self):
        try:
            while self.alive:
                msg = read_frame(self.sock)
                self.last_rx = time.monotonic()
                self.on_msg(self, msg)
        except (OSError, ValueError, ConnectionError):
            pass
        except Exception:
            traceback.print_exc()
        self.close()

    def _writer(self):
        try:
            while True:
                data = self.q.get()
                if data is None or not self.alive:
                    break
                self.sock.sendall(data)
        except OSError:
            pass
        self.close()

    def send(self, obj, droppable=False):
        if not self.alive:
            return False
        data = obj if isinstance(obj, bytes) else encode(obj)
        try:
            if droppable:
                self.q.put_nowait(data)
            else:
                self.q.put(data, timeout=2)
            return True
        except queue.Full:
            if not droppable:
                self.close()
            return False

    def close(self):
        with self._closed:
            if not self.alive:
                return
            self.alive = False
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass
        try:
            self.q.put_nowait(None)
        except queue.Full:
            pass
        self.on_close(self)


def dial(ip, port, timeout=3.0):
    sock = socket.create_connection((ip, port), timeout=timeout)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    sock.settimeout(timeout)
    return sock


class Refused(Exception):
    def __init__(self, reply):
        super().__init__(reply.get("error", "refused"))
        self.reply = reply


# ───────────────────────── Estado de la partida ─────────────────────────
def _round(v, nd=1):
    return round(v, nd) if isinstance(v, float) else v


def make_snapshot():
    """Copia completa de la partida (llamar con game.lock cogido)."""
    players = []
    for p in game.players.values():
        d = {k: v for k, v in p.items() if k != "genome"}
        d["genome"] = None
        d["cells"] = [{k: _round(v) for k, v in c.items()} for c in p["cells"]]
        players.append(d)
    pause = None
    if game.PAUSE is not None:
        info = game.pause_info()
        pause = {"reason": info["reason"], "left": info["left"]}
    return {
        "clock": game.clock(),
        "counter": game._counter,
        "players": players,
        "food": [[round(f["x"], 1), round(f["y"], 1), f["h"]] for f in game.food],
        "viruses": [{k: _round(v) for k, v in vv.items()} for vv in game.viruses],
        "ejected": [{k: _round(v) for k, v in e.items()} for e in game.ejected],
        "pause": pause,
        "food_count": game.FOOD_COUNT,
        "virus_count": game.VIRUS_COUNT,
        "password": game.ACCESS_PASSWORD,
        "ip_bans": dict(game.ip_bans),
        "trusted": list(game.trusted_ips),
        "banned": dict(game.banned),
        "rules": game.rules_dict(),
    }


def _tuple(v):
    return tuple(v) if isinstance(v, list) else v


def restore_snapshot(st, live_peers):
    """Carga una copia en este equipo para continuar la partida (llamar con game.lock cogido).

    Los jugadores de equipos que siguen en la partida tienen unos segundos para volver a
    conectar; los del equipo que se ha ido desaparecen enseguida."""
    now = st["clock"]
    game.resume_game()
    game._paused_total = time.monotonic() - now       # el reloj del juego sigue donde iba
    game.PAUSE = None
    if st.get("pause"):
        game.pause_game(st["pause"]["reason"], st["pause"]["left"] or None)
    game._counter = int(st["counter"]) + 100_000         # ids nuevos que no choquen con los copiados
    game.players.clear()
    neural = False
    for d in st["players"]:
        for key in ("target", "last_pos", "wander"):
            d[key] = _tuple(d.get(key))
        if d["bot"]:
            d["evaluated"] = True        # su vida actual no cuenta para el aprendizaje
            neural = neural or d["kind"] == "neural"
        elif d.get("peer") in live_peers:
            d["last_seen"] = now
        game.players[d["id"]] = d
    game.food[:] = [{"x": x, "y": y, "h": h} for x, y, h in st["food"]]
    game.viruses[:] = st["viruses"]
    game.ejected[:] = st["ejected"]
    game.FOOD_COUNT = st["food_count"]
    game.VIRUS_COUNT = st["virus_count"]
    game.ACCESS_PASSWORD = st["password"]
    game.ip_bans.clear()
    game.ip_bans.update(st["ip_bans"])
    game.trusted_ips[:] = st["trusted"]
    game.banned.clear()
    game.banned.update(st["banned"])
    game.kicked.clear()
    for name, value in (st.get("rules") or {}).items():
        if name in game.RULES:
            game.set_rule(name, value)
    if neural:
        game.ensure_brain()


def reset_world():
    """Mundo vacío para una partida nueva (llamar con game.lock cogido)."""
    game.resume_game()
    game.players.clear()
    game.food.clear()
    game.viruses.clear()
    game.ejected.clear()
    game.kicked.clear()
    game.failed_logins.clear()
    game.ip_bans.clear()
    game.trusted_ips.clear()
    game.banned.clear()
    game.FOOD_COUNT = DEFAULT_FOOD
    game.VIRUS_COUNT = DEFAULT_VIRUSES
    for name, value in game.RULE_DEFAULTS.items():
        game.set_rule(name, value)


# ───────────────────────── Nodo ─────────────────────────
class Node:
    def __init__(self, nick, p2p_port=P2P_PORT, http_port=HTTP_PORT, peers=(), version="?", updater=None):
        self.peer = secrets.token_hex(6)
        self.version = version
        self.updater = updater
        self.restart_requested = False
        self.nick = nick[:24]
        self.lock = threading.RLock()
        self.role = "idle"               # idle | leader | follower | connecting
        self.config = None               # partida actual: gid, nombre, sales, clave pública admin
        self.epoch = 0                   # sube cada vez que cambia el anfitrión
        self.members = []                # equipos de la partida, por orden de llegada
        self.leader = None               # {"peer", "nick", "ip", "port"} del anfitrión actual
        self.leader_conn = None
        self.last_snap = None            # última copia recibida (si no somos el anfitrión)
        self.join_password = ""          # clave para entrar que dio el usuario de este equipo
        self.views = {}                  # id de jugador → lo que ve (para la ventana de este equipo)
        self.view_time = {}
        self.local = {}                  # jugadores creados desde este equipo: id → {name, color}
        self.aliases = {}                # id antiguo → id nuevo si hubo que volver a entrar
        self.kicked_local = {}
        self.pending = {}                # peticiones al anfitrión que esperan respuesta
        self.admin_x = None              # clave privada de admin (en memoria, tras «login»)
        self.found = {}                  # partidas vistas en la red: gid → anuncio
        self.manual = set(tuple(p) for p in peers)
        self.followers = {}              # (anfitrión) peer → Conn
        self.viewports = {}              # (anfitrión) id → (vw, vh)
        self.spectators = {}             # (anfitrión) (equipo, id de ventana) → qué mira
        self.challenges = {}             # (anfitrión) reto de admin → caduca
        self.loop_gen = 0
        self.ping_ms = None
        self.notice = ""                 # aviso para mostrar en la ventana (cambio de anfitrión…)
        self.notice_at = 0.0
        self.ui_seen = 0.0
        self.ui_closing = 0.0
        self.node_id = stable_node_id()          # fijo entre reinicios (para el ranking)
        self.ranking = rankmod.Ranking(_data_path("ranking.json"), self.node_id)
        self.saved_session = load_session()      # partida guardada al cerrar (para retomarla)
        self.session_lock = threading.Lock()     # que dos guardados no se pisen
        self.notice_for = 6.0
        self.started = time.time()
        self.policy = load_policy()       # lo que el sysadmin permite hacer a este equipo
        self.factory_base = adminkey.load_factory_keys()       # las del código
        self.trust_all = load_trust()                           # registros recibidos (válidos o pendientes)
        self.trust_records = []                                 # los válidos (los que se reenvían)
        self.factory_keys = list(self.factory_base)             # todas las que acepta ahora
        self._recompute_trust()
        self.sys_fails = {}               # ip → [fallos seguidos, bloqueado hasta]
        self.merge_tickets = {}           # (anfitrión) permiso de un solo uso para recibir otra partida
        self.stopping = False
        self._listen(p2p_port)
        self.http = self._http(http_port)
        self._udp()
        threading.Thread(target=self._housekeeping, daemon=True).start()

    # ───── Puertos ─────
    def _listen(self, port):
        for p in range(port, port + PORT_TRIES):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("0.0.0.0", p))
            except OSError:
                s.close()
                continue
            s.listen(16)
            self.tcp = s
            self.p2p_port = p
            threading.Thread(target=self._accept_loop, daemon=True).start()
            return
        raise OSError(f"No hay ningún puerto TCP libre entre {port} y {port + PORT_TRIES - 1}.")

    def _http(self, port):
        node = self

        class Handler(LocalHandler):
            pass
        Handler.node = node
        for p in range(port, port + PORT_TRIES):
            try:
                srv = ThreadingHTTPServer(("127.0.0.1", p), Handler)
            except OSError:
                continue
            srv.daemon_threads = True
            self.http_port = p
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            return srv
        raise OSError(f"No hay ningún puerto libre para la ventana entre {port} y {port + PORT_TRIES - 1}.")

    def _udp(self):
        self.udp = None
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            s.bind(("", DISCOVERY_PORT))
        except OSError as e:
            log(f"No puedo escuchar anuncios en UDP {DISCOVERY_PORT} ({e}); usa «conectar por IP».")
            s.close()
            return
        self.udp = s
        threading.Thread(target=self._udp_loop, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.http_port}/"

    # ───── Descubrimiento ─────
    def _game_info(self):
        """Lo que se anuncia de la partida que llevamos (solo el anfitrión)."""
        with game.lock:
            humans = sum(1 for p in game.players.values() if not p["bot"])
            bots = len(game.players) - humans
            pw = game.ACCESS_PASSWORD is not None
        c = self.config
        order = next((m["order"] for m in self.members if m["peer"] == self.peer), 0)
        return {"gid": c["gid"], "name": c["name"], "host": self.nick, "humans": humans, "bots": bots,
                "pw": pw, "epoch": self.epoch, "order": order, "peer": self.peer, "port": self.p2p_port,
                "machines": len(self.members)}

    def _beacon(self):
        with self.lock:
            msg = {"maggar": PROTO, "node": self._node_public()}
            if self.role == "leader" and self.config is not None:
                msg["game"] = self._game_info()
        return json.dumps(msg).encode("utf-8")

    def _send_beacon(self):
        data = self._beacon()
        if data is None or self.udp is None:
            return
        targets = {"255.255.255.255", "127.255.255.255"}
        ip = lan_ip()
        if ip.count(".") == 3 and not ip.startswith("127."):
            targets.add(ip.rsplit(".", 1)[0] + ".255")     # la mayoría de redes de casa son /24
        for t in targets:
            try:
                self.udp.sendto(data, (t, DISCOVERY_PORT))
            except OSError:
                pass

    def _udp_loop(self):
        while not self.stopping:
            try:
                data, addr = self.udp.recvfrom(65535)
                msg = json.loads(data.decode("utf-8"))
                info = msg.get("game") if isinstance(msg, dict) and msg.get("maggar") == PROTO else None
                if isinstance(info, dict) and isinstance(info.get("gid"), str):
                    self._saw_game(info, addr[0])
            except (OSError, ValueError, UnicodeDecodeError):
                time.sleep(0.05)

    def _saw_game(self, info, ip):
        if info.get("peer") == self.peer:
            return
        try:
            port = int(info["port"])
            epoch = int(info.get("epoch", 0))
        except (KeyError, TypeError, ValueError):
            return
        entry = dict(info, ip=ip, port=port, epoch=epoch, seen=time.monotonic())
        with self.lock:
            old = self.found.get(info["gid"])
            if old is None or epoch >= old["epoch"] or time.monotonic() - old["seen"] > GAME_SEEN_FOR:
                self.found[info["gid"]] = entry
            # Dos anfitriones para la misma partida (la red se cortó un momento): manda el de
            # relevo más reciente; si empatan, el que llegó antes a la partida.
            if self.role == "leader" and self.config and info["gid"] == self.config["gid"]:
                mine = (self.epoch, -self._my_order())
                theirs = (epoch, -int(info.get("order", 0)))
                if theirs > mine:
                    log(f"Hay otro anfitrión más reciente ({info.get('host')}); me uno a él.")
                    threading.Thread(target=self._demote, args=(ip, port), daemon=True).start()

    def _my_order(self):
        return next((m["order"] for m in self.members if m["peer"] == self.peer), 0)

    def _probe_manual(self):
        """Pregunta por TCP a las direcciones añadidas a mano qué partida tienen."""
        for ip, port in list(self.manual):
            try:
                sock = dial(ip, port, timeout=1.0)
                try:
                    sock.sendall(encode({"t": "info"}))
                    reply = read_frame(sock)
                finally:
                    sock.close()
            except (OSError, ValueError, ConnectionError):
                continue
            info = reply.get("game")
            if isinstance(info, dict):
                if info.get("redirect"):
                    self.manual.add((info["ip"] or ip, int(info["port"])))
                    continue
                self._saw_game(info, ip)

    def games(self):
        now = time.monotonic()
        with self.lock:
            for gid in [g for g, e in self.found.items() if now - e["seen"] > GAME_SEEN_FOR]:
                del self.found[gid]
            out = [{"gid": e["gid"], "name": e.get("name", "?"), "host": e.get("host", "?"),
                    "humans": e.get("humans", 0), "bots": e.get("bots", 0), "pw": bool(e.get("pw")),
                    "addr": f"{e['ip']}:{e['port']}"} for e in self.found.values()]
        return sorted(out, key=lambda g: g["name"].lower())

    # ───── Bucle de mantenimiento ─────
    def _housekeeping(self):
        last_beacon = last_probe = last_ping = last_session = 0.0
        while not self.stopping:
            now = time.monotonic()
            try:
                if now - last_beacon >= BEACON_EVERY:
                    last_beacon = now
                    self._send_beacon()
                if self.manual and self.role in ("idle",) and now - last_probe >= 2.0:
                    last_probe = now
                    threading.Thread(target=self._probe_manual, daemon=True).start()
                with self.lock:
                    role, conn = self.role, self.leader_conn
                if role == "follower" and conn is not None:
                    if now - conn.last_rx > LEADER_SILENCE:
                        log("El anfitrión no responde.")
                        conn.close()
                    elif now - last_ping >= 1.0:
                        last_ping = now
                        conn.send({"t": "ping", "at": now}, droppable=True)
                if role == "leader":
                    self._leader_housekeeping(now)
                if role in ("leader", "follower") and now - last_session >= SESSION_SAVE_EVERY:
                    last_session = now
                    threading.Thread(target=self.save_session, daemon=True).start()
                    self.ranking.save()
            except Exception:
                traceback.print_exc()
            time.sleep(0.1)

    # ════════════════════ Crear, entrar y salir ════════════════════
    def create_game(self, name, join_password, admin_password, n_ia, n_classic):
        name = (name or "").strip()[:30] or f"Partida de {self.nick}"
        if not self.policy.get("allow_create", True):
            raise ValueError("El sysadmin ha desactivado crear partidas en este equipo.")
        if not admin_password:
            raise ValueError("Hace falta una clave de administración.")
        salt = adminkey.new_salt()
        x = adminkey.private_key(admin_password, salt)
        config = {"gid": secrets.token_hex(8), "name": name, "admin_salt": salt,
                  "admin_pub": adminkey.public_key(x), "join_salt": adminkey.new_salt()}
        self.leave_game()
        with game.lock:
            reset_world()
            game.load_access()
            game.ACCESS_PASSWORD = join_password or None
            if n_ia:
                game.ensure_brain()
            for _ in range(game.FOOD_COUNT):
                game.spawn_food()
            for _ in range(game.VIRUS_COUNT):
                game.viruses.append(game.new_virus())
            names = list(game.BOT_NAMES)
            game.random.shuffle(names)
            for i in range(n_ia + n_classic):
                bot_name = names[i] if i < len(names) else game.unique_name("Bot")
                game.create_player(bot_name, game.random_color(), bot=True,
                                   kind="neural" if i < n_ia else "classic")
        with self.lock:
            self.config = config
            self.epoch = 1
            self.join_password = join_password or ""
            self.members = [{"peer": self.peer, "nick": self.nick, "ip": "", "port": self.p2p_port, "order": 0,
                             "version": self.version}]
            self.leader = {"peer": self.peer, "nick": self.nick, "ip": "127.0.0.1", "port": self.p2p_port}
            self.admin_x = x
            self.role = "leader"
            self._start_loop()
        log(f"Partida «{name}» creada. Este equipo es el anfitrión.")
        return config

    def enter_game(self, ip, port, gid, password):
        """Entra en una partida de otro equipo. Lanza Refused si no le dejan."""
        if not self.policy.get("allow_join", True):
            raise Refused({"error": "policy", "reason": "El sysadmin ha desactivado unirse a partidas en este equipo."})
        self.leave_game()
        with self.lock:
            self.join_password = password or ""
        try:
            self._connect(ip, port, gid, resume=False)
        except Refused:
            with self.lock:
                self.role = "idle"
            raise
        except (OSError, ValueError, ConnectionError) as e:
            with self.lock:
                self.role = "idle"
            raise Refused({"error": "unreachable", "reason": f"No se puede conectar con {ip}:{port} ({e})."})

    def leave_game(self, away=0.0):
        """Sale de la partida. Si somos el anfitrión, otro equipo toma el relevo al momento.

        Con away > 0 (se cierra la app, p. ej. para actualizarla) los jugadores de este equipo
        no se van: se quedan dormidos ese tiempo esperando a que vuelva. Sin away, se borra la
        partida guardada: el usuario ha decidido salir."""
        with self.lock:
            role = self.role
            self.role = "idle"
            self.loop_gen += 1
            conn, self.leader_conn = self.leader_conn, None
            followers = list(self.followers.values())
            self.followers.clear()
        if not away:
            # Después de dejar el papel (así ningún guardado nuevo empieza) y esperando al que
            # estuviera a medias: si no, podría volver a escribir la partida recién borrada.
            with self.session_lock:
                forget_session()
                self.saved_session = None
        if role == "leader" and followers:
            with game.lock:
                for pid in [pid for pid, p in game.players.items() if p.get("peer") == self.peer]:
                    if away:
                        game.set_away(game.players[pid], away)
                    else:
                        del game.players[pid]
                state = make_snapshot()
            with self.lock:
                members = [m for m in self.members if m["peer"] != self.peer]
                msg = encode({"t": "handover", "epoch": self.epoch, "config": self.config,
                              "members": members, "state": state, "leader": self._leader_public()})
            for c in followers:
                c.send(msg)
            time.sleep(0.3)
            log("He dejado la partida; otro equipo sigue como anfitrión.")
        for c in followers:
            c.close()
        if conn is not None:
            conn.send({"t": "bye", "away": away})
            time.sleep(0.1)
            conn.close()
        if role == "leader":
            self._save_brain()
        with self.lock:
            self.config = None
            self.members = []
            self.leader = None
            self.last_snap = None
            self.views.clear()
            self.local.clear()
            self.aliases.clear()
            self.admin_x = None
            self.ping_ms = None
            self._fail_pending()

    def shutdown(self):
        """Se cierra la app: la partida no se corta (otro sigue de anfitrión y los jugadores de
        este equipo esperan dormidos); al volver a abrirla, se retoma."""
        if self.config is not None:
            self.save_session()
            self.leave_game(away=AWAY_SECONDS)
        self.ranking.save(force=True)
        self.stopping = True
        try:
            self.http.shutdown()
        except Exception:
            pass

    # ───── Partida guardada (para retomarla al volver a abrir la app) ─────
    def save_session(self):
        # El guardado de cada 5 s y el de al cerrar pueden coincidir: uno detrás de otro
        with self.session_lock:
            self._save_session()

    def _save_session(self):
        with self.lock:
            if self.config is None or self.role not in ("leader", "follower", "connecting"):
                return
            sess = {"saved_at": time.time(), "gid": self.config["gid"], "config": self.config,
                    "epoch": self.epoch, "role": self.role, "join_password": self.join_password,
                    "local": dict(self.local),
                    "leader": {"ip": self.leader["ip"], "port": self.leader["port"]}
                    if self.leader and self.role != "leader" else None,
                    "members": [dict(self._member_view(m), ip=m.get("ip") or "")
                                for m in self.members if m["peer"] != self.peer]}
            if self.role == "leader":
                with game.lock:
                    sess["state"] = make_snapshot()
            else:
                sess["state"] = self.last_snap
        write_session(sess)
        self.saved_session = sess

    def resume_info(self):
        s = self.saved_session
        if not isinstance(s, dict) or self.config is not None:
            return None
        age = time.time() - float(s.get("saved_at", 0))
        if age > RESUME_MAX_AGE or not isinstance(s.get("config"), dict):
            return None
        return {"name": s["config"].get("name", "?"), "age": int(age), "players": len(s.get("local") or {})}

    def resume(self):
        """Vuelve a la partida guardada: con quien la siga teniendo o, si ya no la tiene nadie,
        continuándola en este equipo desde la copia guardada."""
        s = self.saved_session
        if self.resume_info() is None:
            return False
        name, gid = s["config"]["name"], s["gid"]
        with self.lock:
            self.join_password = s.get("join_password") or ""
            self.local = {pid: dict(info) for pid, info in (s.get("local") or {}).items()}
            for pid in self.local:
                self.view_time[pid] = time.monotonic()
            self.role = "connecting"
        self._notify(f"Volviendo a «{name}»…", 10)
        cands = []
        if s.get("leader"):
            cands.append((s["leader"]["ip"], int(s["leader"]["port"])))
        for m in s.get("members") or []:
            if m.get("ip") and (m["ip"], int(m["port"])) not in cands:
                cands.append((m["ip"], int(m["port"])))
        for ip, port in cands:
            if port == self.p2p_port and ip in ("127.0.0.1", lan_ip()):
                continue
            try:
                self._connect(ip, port, gid, resume=True, timeout=2.0)
                self._notify(f"Has vuelto a «{name}».", 8)
                return True
            except (Refused, OSError, ValueError, ConnectionError):
                continue
        state = s.get("state")
        if not isinstance(state, dict):
            with self.lock:
                self.role, self.local = "idle", {}
            self._notify(f"La partida «{name}» ya no está en la red.", 10)
            forget_session()
            self.saved_session = None
            return False
        me = {"peer": self.peer, "nick": self.nick, "ip": "", "port": self.p2p_port, "order": 0,
              "version": self.version}
        others = [dict(m, order=i + 1) for i, m in enumerate(s.get("members") or [])]
        self._become_host(s["config"], state, [me] + others, int(s.get("epoch", 1)) + 1)
        with game.lock:
            for pid in list(self.local):
                p = game.players.get(pid)
                if p is not None:
                    p["peer"] = self.peer
                    game.clear_away(p)
        self._notify(f"Partida «{name}» retomada en este equipo.", 8)
        log(f"Partida «{name}» retomada desde la copia guardada.")
        return True

    def _save_brain(self):
        if game.BRAIN_ACTIVE:
            with game.lock:
                text = game.BRAIN.to_json()
            try:
                game.save_brain(text)
            except OSError as e:
                log("No se pudo guardar la IA:", e)

    def _leader_public(self):
        return {"peer": self.peer, "nick": self.nick, "port": self.p2p_port}

    # ════════════════════ Lado del equipo que se une ════════════════════
    def _connect(self, ip, port, gid, resume, hops=0, timeout=3.0):
        """Conecta con el anfitrión de la partida gid y se queda como equipo seguidor."""
        sock = dial(ip, port, timeout)
        try:
            with self.lock:
                pids = list(self.local)
            sock.sendall(encode({"t": "hello", "v": PROTO, "gid": gid, "peer": self.peer, "nick": self.nick,
                                 "port": self.p2p_port, "resume": resume, "pids": pids, "app": self.version,
                                 "trust": self.trust_records, "ranking": self.ranking.export()}))
            msg = read_frame(sock)
            if msg.get("t") == "redirect" and hops < 3:
                sock.close()
                return self._connect(msg.get("ip") or ip, int(msg["port"]), gid, resume, hops + 1)
            if msg.get("t") == "refused":
                raise Refused(msg)
            if msg.get("t") != "challenge":
                raise ValueError("respuesta inesperada")
            proof = ""
            if msg.get("need_pw"):
                if not self.join_password:
                    raise Refused({"error": "bad_password", "left": msg.get("left")})
                key = adminkey.join_key(self.join_password, msg["salt"])
                proof = adminkey.join_proof(key, msg["nonce"])
            sock.sendall(encode({"t": "auth", "proof": proof}))
            welcome = read_frame(sock)
            if welcome.get("t") == "refused":
                raise Refused(welcome)
            if welcome.get("t") != "welcome":
                raise ValueError("respuesta inesperada")
        except BaseException:
            sock.close()
            raise
        conn = Conn(sock, self._on_leader_msg, self._on_leader_closed)
        conn.peer = welcome["leader"]["peer"]
        with self.lock:
            self.role = "follower"
            self.leader_conn = conn
            self.leader = dict(welcome["leader"], ip=ip, port=port)
            self._apply_snap(welcome, ip)
        conn.start()
        log(f"Conectado a la partida «{self.config['name']}» (anfitrión: {self.leader['nick']}).")
        self._rejoin_missing(welcome["state"])

    def _apply_snap(self, msg, leader_ip):
        """Guarda la copia de la partida que manda el anfitrión (con self.lock cogido)."""
        old_pub = self.config["admin_pub"] if self.config else None
        self.config = msg["config"]
        self.epoch = msg["epoch"]
        self.members = msg["members"]
        for m in self.members:
            if not m.get("ip"):
                m["ip"] = leader_ip
        self.last_snap = msg["state"]
        if msg.get("trust"):
            threading.Thread(target=self.merge_trust, args=(msg["trust"],), daemon=True).start()
        if msg.get("ranking"):
            self.ranking.merge(msg["ranking"])
        pw = msg["state"].get("password")
        self.join_password = pw or ""
        if old_pub is not None and old_pub != self.config["admin_pub"] and self.admin_x is not None:
            self.admin_x = None
            self._notify("La clave de administración ha cambiado: vuelve a identificarte.")

    def _rejoin_missing(self, state):
        """Tras cambiar de anfitrión, vuelve a meter a los jugadores de este equipo que se perdieron."""
        present = {p["id"] for p in state["players"]}
        with self.lock:
            missing = [(pid, dict(info)) for pid, info in self.local.items() if pid not in present]
        for pid, info in missing:
            try:
                res = self.request({"t": "join", "name": info["name"], "color": info["color"]})
            except Exception:
                continue
            if res.get("id"):
                with self.lock:
                    self.local.pop(pid, None)
                    self.local[res["id"]] = info
                    self.aliases[pid] = res["id"]
                    for old, new in list(self.aliases.items()):
                        if new == pid:
                            self.aliases[old] = res["id"]

    def _on_leader_msg(self, conn, msg):
        t = msg.get("t")
        if t == "views":
            now = time.monotonic()
            with self.lock:
                if conn is not self.leader_conn:
                    return
                for pid, v in msg["v"].items():
                    self.views[pid] = v
                    self.view_time[pid] = now
                for pid, reason in msg.get("kicked", {}).items():
                    if pid in self.local:
                        self.kicked_local[pid] = reason
        elif t == "snap":
            with self.lock:
                if conn is self.leader_conn:
                    self._apply_snap(msg, conn.ip)
        elif t == "re":
            entry = self.pending.get(msg.get("req"))
            if entry is not None:
                entry[1] = msg
                entry[0].set()
        elif t == "pong":
            self.ping_ms = (time.monotonic() - float(msg.get("at", 0))) * 1000
        elif t == "handover":
            with self.lock:
                if conn is not self.leader_conn:
                    return
                leader_ip = conn.ip
                self._apply_snap(msg, leader_ip)
                self.leader_conn = None
            self._notify(f"{msg['leader'].get('nick', 'El anfitrión')} ha salido; buscando nuevo anfitrión…")
            conn.close()
            threading.Thread(target=self._failover, args=(msg["leader"]["peer"], False), daemon=True).start()
        elif t == "notice":
            with self.lock:
                if conn is not self.leader_conn:
                    return
            self._notify(str(msg.get("text", ""))[:300], 15)
        elif t == "gameover":
            reason = str(msg.get("reason") or "La partida ha terminado.")[:300]
            with self.lock:
                if conn is not self.leader_conn:
                    return
                self.leader_conn = None
                self.role = "idle"
                self.config = None
                for pid in self.local:
                    self.kicked_local[pid] = reason
            conn.close()
            self._notify(reason, 15)
        elif t == "move":
            # El sysadmin ha juntado o separado partidas: este equipo pasa a otra
            with self.lock:
                if conn is not self.leader_conn:
                    return
                self.leader_conn = None
                self.role = "connecting"
                target = (msg.get("ip") or conn.ip, int(msg["port"]), msg["gid"])
            conn.close()
            self._notify(str(msg.get("text") or "Cambiando de partida…"), 10)
            threading.Thread(target=self._move_to, args=target, daemon=True).start()
        elif t == "spawn":
            # Al separar una partida, a este equipo le toca ser el anfitrión de la nueva
            with self.lock:
                if conn is not self.leader_conn:
                    return
                self.leader_conn = None
            conn.close()
            self._become_host(msg["config"], msg["state"], msg["members"], int(msg.get("epoch", 1)), msg.get("bots"))
            self._notify(f"La partida se ha separado: ahora estás en «{msg['config']['name']}» "
                         "y tu equipo hace de anfitrión.", 12)
        elif t == "kicked_peer":
            with self.lock:
                if conn is not self.leader_conn:
                    return
                self.leader_conn = None
                self.role = "idle"
                self.config = None
                for pid in self.local:
                    self.kicked_local[pid] = msg.get("reason") or game.DEFAULT_IP_BAN_REASON
            conn.close()

    def _on_leader_closed(self, conn):
        with self.lock:
            if conn is not self.leader_conn or self.stopping:
                return
            self.leader_conn = None
            old = conn.peer
        self._notify("Se ha perdido el anfitrión; buscando quién sigue la partida…")
        threading.Thread(target=self._failover, args=(old,), daemon=True).start()

    def _failover(self, old_leader, maybe_alive=True):
        """El anfitrión ya no está: el siguiente equipo de la lista continúa la partida."""
        with self.lock:
            if self.role not in ("follower", "connecting") or self.config is None or self.last_snap is None:
                return
            self.role = "connecting"
            self._fail_pending()
            gid = self.config["gid"]
            old = dict(self.leader or {})
            candidates = sorted((m for m in self.members if m["peer"] != old_leader), key=lambda m: m["order"])
        if maybe_alive and old.get("ip"):
            # Quizá solo se cortó nuestra conexión: probar una vez con el mismo anfitrión.
            try:
                self._connect(old["ip"], old["port"], gid, resume=True, timeout=1.0)
                self._notify("Conexión recuperada.")
                return
            except Exception:
                pass
        for m in candidates:
            if m["peer"] == self.peer:
                self._promote(old_leader)
                return
            deadline = time.monotonic() + CANDIDATE_WAIT
            while time.monotonic() < deadline:
                with self.lock:
                    if self.role != "connecting":
                        return
                try:
                    self._connect(m["ip"], m["port"], gid, resume=True)
                    self._notify(f"Ahora hace de anfitrión {self.leader['nick']}.")
                    return
                except Refused as e:
                    if e.reply.get("error") not in ("not_ready", "no_game"):
                        self._lost_game(e.reply.get("reason") or "No te han dejado volver a la partida.")
                        return
                except (OSError, ValueError, ConnectionError):
                    pass
                time.sleep(0.4)
        self._promote(old_leader)

    def _lost_game(self, reason):
        with self.lock:
            self.role = "idle"
            self.config = None
            for pid in self.local:
                self.kicked_local[pid] = reason

    def _promote(self, old_leader):
        """Este equipo pasa a ser el anfitrión con la última copia de la partida."""
        with self.lock:
            if self.role != "connecting":
                return
            snap = self.last_snap
            live = {m["peer"] for m in self.members if m["peer"] != old_leader}
            with game.lock:
                reset_world()
                restore_snapshot(snap, live)
            now = time.monotonic()
            self.epoch += 1
            members = []
            for m in self.members:
                if m["peer"] == old_leader:
                    continue
                m = dict(m)
                if m["peer"] == self.peer:
                    m["ip"] = ""
                else:
                    m["pending_until"] = now + MEMBER_RECONNECT
                members.append(m)
            self.members = members
            self.leader = {"peer": self.peer, "nick": self.nick, "ip": "127.0.0.1", "port": self.p2p_port}
            self.role = "leader"
            self._start_loop()
        log(f"Este equipo es ahora el anfitrión (relevo nº {self.epoch - 1}).")
        self._notify("Ahora tu equipo hace de anfitrión de la partida.")

    def _demote(self, ip, port):
        """Había dos anfitriones: este cede y se une al otro."""
        with self.lock:
            if self.role != "leader":
                return
            gid = self.config["gid"]
            self.role = "connecting"
            self.loop_gen += 1
            followers = list(self.followers.values())
            self.followers.clear()
        for c in followers:
            c.close()
        self._save_brain()
        try:
            self._connect(ip, port, gid, resume=True)
        except Exception as e:
            log("No pude unirme al otro anfitrión:", e)
            with self.lock:
                if self.role == "connecting":
                    self.role = "leader"
                    self._start_loop()

    def _fail_pending(self):
        for entry in list(self.pending.values()):
            entry[1] = {"error": "host_changed"}
            entry[0].set()

    def _notify(self, text, seconds=6.0):
        self.notice = text
        self.notice_at = time.monotonic()
        self.notice_for = seconds
        log(text)

    def request(self, msg, timeout=REQUEST_TIMEOUT):
        """Manda una petición al anfitrión y espera la respuesta."""
        with self.lock:
            role, conn = self.role, self.leader_conn
        if role == "leader":
            return self.leader_handle(self.peer, lan_ip(), msg)
        if role != "follower" or conn is None:
            return {"error": "no_host"}
        req = secrets.token_hex(6)
        entry = [threading.Event(), None]
        self.pending[req] = entry
        try:
            conn.send(dict(msg, req=req))
            if not entry[0].wait(timeout):
                return {"error": "timeout"}
            return entry[1]
        finally:
            self.pending.pop(req, None)

    # ════════════════════ Lado del anfitrión ════════════════════
    def _accept_loop(self):
        while not self.stopping:
            try:
                sock, addr = self.tcp.accept()
            except OSError:
                time.sleep(0.1)
                continue
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            threading.Thread(target=self._handshake, args=(sock, addr[0]), daemon=True).start()

    def _handshake(self, sock, ip):
        sock.settimeout(5.0)
        try:
            hello = read_frame(sock)
            if hello.get("t") == "mergein":
                sock.sendall(encode(self._merge_in(hello, ip)))
                sock.close()
                return
            if hello.get("t") in ("sysinfo", "syschal"):
                self._sys_session(sock, ip, hello)
                return
            if hello.get("t") == "info":
                sock.sendall(encode({"t": "info", "game": self._info_for_probe()}))
                sock.close()
                return
            if hello.get("t") != "hello":
                raise ValueError("saludo no válido")
            if hello.get("trust"):
                self.merge_trust(hello["trust"])
            if hello.get("ranking"):
                self.ranking.merge(hello["ranking"])
            reply = self._check_hello(hello, ip)
            sock.sendall(encode(reply))
            if reply["t"] != "challenge":
                sock.close()
                return
            auth = read_frame(sock)
            refused = self._check_auth(hello, auth, reply, ip)
            if refused:
                sock.sendall(encode(refused))
                sock.close()
                return
            conn = Conn(sock, self._on_follower_msg, self._on_follower_closed)
            conn.peer, conn.nick, conn.port = hello["peer"], str(hello.get("nick", "?"))[:24], int(hello["port"])
            with self.lock:
                if self.role != "leader":
                    sock.close()
                    return
                old = self.followers.pop(conn.peer, None)
                member = next((m for m in self.members if m["peer"] == conn.peer), None)
                if member is None:
                    order = max((m["order"] for m in self.members), default=-1) + 1
                    member = {"peer": conn.peer, "order": order}
                    self.members.append(member)
                member.update(nick=conn.nick, ip=ip, port=conn.port, version=str(hello.get("app", "?"))[:16])
                member.pop("pending_until", None)
                self.followers[conn.peer] = conn
                with game.lock:
                    for pid in hello.get("pids") or []:
                        p = game.players.get(pid)
                        if p is not None and not p["bot"]:
                            p["peer"], p["ip"] = conn.peer, ip
                            game.clear_away(p)
                    welcome = self._snap_msg("welcome", make_snapshot())
            if old is not None:
                old.close()
            sock.sendall(encode(welcome))
            conn.start()
            log(f"{conn.nick} ({ip}) se ha unido a la partida.")
        except (OSError, ValueError, KeyError, TypeError, ConnectionError):
            try:
                sock.close()
            except OSError:
                pass

    def _info_for_probe(self):
        with self.lock:
            if self.role == "leader" and self.config:
                return self._game_info()
            if self.role == "follower" and self.leader:
                return {"redirect": True, "ip": self.leader["ip"], "port": self.leader["port"]}
        return None

    def _check_hello(self, hello, ip):
        if hello.get("v") != PROTO:
            return {"t": "refused", "error": "version",
                    "reason": "Ese equipo tiene otra versión de Maggar.io. Instalad la misma versión."}
        with self.lock:
            role, config = self.role, self.config
            if config is None or hello.get("gid") != config["gid"]:
                return {"t": "refused", "error": "no_game", "reason": "Esa partida ya no está en este equipo."}
            if role == "follower":
                # Alguien cree que el anfitrión ha caído y que nos toca a nosotros. Si seguimos
                # oyendo al anfitrión, le mandamos con él; si no, tomamos el relevo ya.
                conn = self.leader_conn
                if conn is not None and time.monotonic() - conn.last_rx < 1.0:
                    return {"t": "redirect", "ip": self.leader["ip"], "port": self.leader["port"]}
                if not hello.get("resume"):
                    return {"t": "refused", "error": "not_ready", "reason": "Ese equipo no es el anfitrión."}
                if conn is not None:
                    conn.close()       # _on_leader_closed → _failover → _promote
                return {"t": "refused", "error": "not_ready"}
            if role != "leader":
                return {"t": "refused", "error": "not_ready"}
            known = any(m["peer"] == hello.get("peer") for m in self.members)
        with game.lock:
            reason = game.ip_ban_reason(ip)
            if reason is not None:
                return {"t": "refused", "error": "ip_banned", "reason": reason}
            need_pw = game.ACCESS_PASSWORD is not None and not game.is_trusted(ip) \
                and not (hello.get("resume") and known)
            entry = game.failed_logins.get(ip, [0, 0.0])
            if need_pw and entry[1] > time.monotonic():
                return {"t": "refused", "error": "too_many_attempts", "wait": int(entry[1] - time.monotonic()) + 1}
        return {"t": "challenge", "nonce": secrets.token_hex(16), "salt": config["join_salt"],
                "need_pw": need_pw, "left": game.MAX_LOGIN_FAILS - entry[0]}

    def _check_auth(self, hello, auth, challenge, ip):
        if not challenge["need_pw"]:
            return None
        with game.lock:
            password = game.ACCESS_PASSWORD
        key = adminkey.join_key(password or "", self.config["join_salt"])
        expected = adminkey.join_proof(key, challenge["nonce"])
        given = auth.get("proof")
        with game.lock:
            if isinstance(given, str) and hmac.compare_digest(given, expected):
                game.failed_logins.pop(ip, None)
                return None
            entry = game.failed_logins.setdefault(ip, [0, 0.0])
            entry[0] += 1
            if entry[0] >= game.MAX_LOGIN_FAILS:
                entry[0], entry[1] = 0, time.monotonic() + game.LOGIN_LOCK_SECONDS
                log(f"Demasiadas claves incorrectas desde {ip}: bloqueado {game.LOGIN_LOCK_SECONDS} s.")
                return {"t": "refused", "error": "too_many_attempts", "wait": game.LOGIN_LOCK_SECONDS}
            return {"t": "refused", "error": "bad_password", "left": game.MAX_LOGIN_FAILS - entry[0]}

    def _snap_msg(self, kind, state):
        members = [{k: v for k, v in m.items() if k != "pending_until"} for m in self.members]
        return {"t": kind, "epoch": self.epoch, "config": self.config, "members": members,
                "state": state, "leader": self._leader_public(), "trust": self.trust_records,
                "ranking": self.ranking.export()}

    def _on_follower_msg(self, conn, msg):
        t = msg.get("t")
        if t == "ping":
            conn.send({"t": "pong", "at": msg.get("at")}, droppable=True)
            return
        if t == "bye" and msg.get("away"):
            self._mark_away(conn.peer, min(float(msg["away"]), 600.0))
            conn.close()
            return
        if t == "bye":
            conn.close()
            return
        reply = self.leader_handle(conn.peer, conn.ip, msg)
        if reply is not None and "req" in msg:
            reply["t"], reply["req"] = "re", msg["req"]
            conn.send(reply)

    def _mark_away(self, peer, seconds):
        with game.lock:
            for p in game.players.values():
                if not p["bot"] and p.get("peer") == peer and not p.get("away"):
                    game.set_away(p, seconds)

    def _on_follower_closed(self, conn):
        with self.lock:
            if self.followers.get(conn.peer) is conn:
                if self.role == "leader" and not self.stopping:
                    self._mark_away(conn.peer, CRASH_AWAY_SECONDS)   # quizá vuelva enseguida
                del self.followers[conn.peer]
                self.members = [m for m in self.members if m["peer"] != conn.peer]
                log(f"{conn.nick} ha salido de la partida.")
        # Sus jugadores desaparecen solos al dejar de recibir movimientos (PLAYER_TIMEOUT).

    def leader_handle(self, peer, ip, msg):
        """Atiende una petición de un equipo (o de este mismo). Devuelve la respuesta o None."""
        t = msg.get("t")
        if t == "in":
            self._apply_input(peer, msg)
            return None
        if t == "join":
            return self._join_player(peer, ip, msg)
        if t == "spec":
            self._register_spectator(peer, msg)
            return None
        if t == "leave":
            with game.lock:
                p = game.players.get(msg.get("pid"))
                if p is not None and p.get("peer") == peer:
                    del game.players[p["id"]]
            return {"ok": True}
        if t == "achal":
            nonce = secrets.token_hex(16)
            with self.lock:
                now = time.monotonic()
                self.challenges = {n: exp for n, exp in self.challenges.items() if exp > now}
                self.challenges[nonce] = now + 30
            return {"nonce": nonce}
        if t == "admin":
            return {"out": self._run_signed(peer, msg)}
        return {"error": "bad_request"}

    def _apply_input(self, peer, msg):
        with game.lock:
            p = game.players.get(msg.get("pid"))
            if p is None or p["bot"] or p.get("peer") != peer:
                return
            p["last_seen"] = game.clock()
            vw = game.clamp(game.num(msg.get("vw")) or 1200, 200, 4000)
            vh = game.clamp(game.num(msg.get("vh")) or 800, 200, 4000)
            self.viewports[p["id"]] = (vw, vh)
            if not p["alive"] or game.PAUSE is not None:
                p["eject"] = False
                return
            tx, ty = game.num(msg.get("tx")), game.num(msg.get("ty"))
            if tx is not None and ty is not None:
                w = game.WORLD
                p["target"] = (game.clamp(tx, -500, w + 500), game.clamp(ty, -500, w + 500))
            split = int(game.clamp(game.num(msg.get("split")) or 0, 0, 4))
            p["split_req"] = min(4, p["split_req"] + split)
            p["eject"] = bool(msg.get("eject"))

    def _register_spectator(self, peer, msg):
        sid = str(msg.get("sid") or "")[:16]
        if not sid:
            return
        with game.lock:
            self.spectators[(peer, sid)] = {
                "follow": msg.get("follow") if isinstance(msg.get("follow"), str) else None,
                "overview": bool(msg.get("overview")),
                "vw": game.clamp(game.num(msg.get("vw")) or 1200, 200, 4000),
                "vh": game.clamp(game.num(msg.get("vh")) or 800, 200, 4000),
                "seen": time.monotonic()}

    def _join_player(self, peer, ip, msg):
        with game.lock:
            reason = game.ip_ban_reason(ip)
            if reason is not None:
                return {"error": "ip_banned", "reason": reason}
            name = str(msg.get("name") or "").strip()[:15] or "Jugador"
            if name.lower() in game.banned:
                return {"error": "banned", "reason": game.banned[name.lower()]}
            old = game.players.get(str(msg.get("old")))
            if old is not None and not old["bot"] and old.get("peer") == peer:
                del game.players[old["id"]]
            color = msg.get("color")
            if not isinstance(color, str) or not game.HEX_COLOR.match(color):
                color = game.random_color()
            p = game.create_player(game.unique_name(name), color)
            p["ip"], p["peer"] = ip, peer
            p["base_name"] = name                # para el ranking (sin el « 2» de los repetidos)
            return {"id": p["id"], "world": game.WORLD, "name": p["name"]}

    def _run_signed(self, peer, msg):
        line, nonce = msg.get("line"), msg.get("nonce")
        if not isinstance(line, str) or not isinstance(nonce, str):
            return "Error: bad admin request."
        with self.lock:
            fresh = self.challenges.pop(nonce, 0) > time.monotonic()
            gid, pub = self.config["gid"], self.config["admin_pub"]
            who = next((m.get("nick", "?") for m in self.members if m["peer"] == peer), "?")
        if not fresh:
            return "Error: the admin challenge expired. Try again."
        if not adminkey.verify(pub, adminkey.admin_message(gid, nonce, line), msg.get("e"), msg.get("s")):
            log(f"Firma de admin no válida desde {who}.")
            return "Error: wrong admin signature (is the admin password right?)."
        log(f"[admin {who}] {line}")
        return self._admin_command(line)

    def _admin_command(self, line):
        parts = line.split()
        cmd = parts[0].lower() if parts else ""
        if cmd in ("help", "?"):
            return game.ADMIN_HELP + "\n\n" + EXTRA_HELP.strip("\n")
        if cmd == "peers":
            return self._peers_text()
        if cmd == "ranking":
            if len(parts) > 1 and parts[1].lower() == "reset":
                return ("Only the network sysadmin can reset the ranking, because it is shared by every "
                        "computer: maggar --admin, then «ranking reset».")
            return self.ranking.text(20)
        if cmd == "notice":
            text = line.split(None, 1)[1].strip() if len(parts) > 1 else ""
            try:
                text = " ".join(shlex.split(text))      # notice "Hola a todos" → sin comillas
            except ValueError:
                pass
            if not text:
                return "Usage: notice <text>"
            self.broadcast_notice(text)
            return "Message shown to every player in the game."
        if cmd == "__adminkey" and len(parts) == 3:
            with self.lock:
                self.config = dict(self.config, admin_salt=parts[1], admin_pub=parts[2])
            return "Admin password changed for everyone. Log in again with the new one."
        out = game.run_admin_command(line)
        return out.replace("Saved in access.json", "Saved in the host's access.json")

    def _peers_text(self):
        with self.lock:
            rows = sorted(self.members, key=lambda m: m["order"])
            lines = [f"Game «{self.config['name']}», host change #{self.epoch - 1}.",
                     f"{'#':<3} {'COMPUTER':<24} {'ADDRESS':<22} {'VERSION':<9} ROLE"]
            for i, m in enumerate(rows):
                role = "host" if m["peer"] == self.peer else ("reconnecting" if m.get("pending_until") else "")
                addr = f"{m.get('ip') or lan_ip()}:{m.get('port')}"
                lines.append(f"{i + 1:<3} {m.get('nick', '?'):<24} {addr:<22} {m.get('version', '?'):<9} {role}")
        lines.append("If the host leaves, the next computer on the list takes over.")
        return "\n".join(lines)

    def _start_loop(self):
        self.loop_gen += 1
        gen = self.loop_gen
        threading.Thread(target=self._leader_loop, args=(gen,), daemon=True).start()

    def _leader_loop(self, gen):
        nxt = time.perf_counter()
        last_snap = last_save = time.perf_counter()
        while self.loop_gen == gen and not self.stopping:
            t0 = time.perf_counter()
            views = {}
            kicked = {}
            snap = None
            rank_updates = []
            try:
                with game.lock:
                    if game.PAUSE is not None and game.PAUSE["until"] is not None \
                            and time.monotonic() >= game.PAUSE["until"]:
                        game.resume_game()
                    if game.PAUSE is None:
                        game.step()
                    for p in game.players.values():
                        if p["bot"]:
                            continue
                        if p["alive"]:
                            vw, vh = self.viewports.get(p["id"], (1200, 800))
                            v = game.build_state(p, vw, vh)
                        else:
                            v = {"dead": p["death"]}
                        views.setdefault(p.get("peer"), {})[p["id"]] = v
                    if game.kicked:
                        kicked = dict(game.kicked)
                        game.kicked.clear()
                    for pid in list(self.viewports):
                        if pid not in game.players:
                            del self.viewports[pid]
                    # Espectadores: lo que ve cada uno (se olvida al que deja de pedirlo)
                    mono = time.monotonic()
                    for key, sp in list(self.spectators.items()):
                        if mono - sp["seen"] > 3.0:
                            del self.spectators[key]
                            continue
                        views.setdefault(key[0], {})["spec:" + key[1]] = game.build_spectator_view(
                            sp["follow"], sp["overview"], sp["vw"], sp["vh"])
                    if t0 - last_snap >= SNAPSHOT_EVERY:
                        rank_updates = ranking_tick()
                        last_snap = t0
                        snap = make_snapshot()
                with self.lock:
                    if self.loop_gen != gen:
                        break
                    now = time.monotonic()
                    for pid, v in views.get(self.peer, {}).items():
                        self.views[pid] = v
                        self.view_time[pid] = now
                    for pid, reason in kicked.items():
                        if pid in self.local:
                            self.kicked_local[pid] = reason
                    followers = list(self.followers.values())
                    snap_bytes = encode(self._snap_msg("snap", snap)) if snap is not None else None
                for u in rank_updates:
                    self.ranking.record(**u)
                for c in followers:
                    c.send({"t": "views", "v": views.get(c.peer, {}), "kicked": kicked}, droppable=True)
                    if snap_bytes is not None:
                        c.send(snap_bytes, droppable=True)
            except Exception:
                traceback.print_exc()
            if game.BRAIN_ACTIVE and time.perf_counter() - last_save > game.SAVE_BRAIN_EVERY:
                last_save = time.perf_counter()
                with game.lock:
                    text = game.brain_snapshot()
                if text:
                    try:
                        game.save_brain(text)
                    except OSError as e:
                        log("No se pudo guardar la IA:", e)
            nxt += game.DT
            delay = nxt - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            else:
                nxt = time.perf_counter()

    def _leader_housekeeping(self, now):
        with self.lock:
            stale = [c for c in self.followers.values() if now - c.last_rx > FOLLOWER_SILENCE]
            gone = [m for m in self.members if m.get("pending_until") and m["pending_until"] < now]
            if gone:
                self.members = [m for m in self.members if m not in gone]
        for c in stale:
            log(f"{c.nick} no responde; lo desconecto.")
            c.close()
        # Equipos cuya IP se ha bloqueado: fuera de la partida.
        with game.lock:
            banned = [(c, game.ip_ban_reason(c.ip)) for c in list(self.followers.values())]
        for c, reason in banned:
            if reason is not None:
                c.send({"t": "kicked_peer", "reason": reason})
                threading.Timer(0.3, c.close).start()

    # ════════════════════ Sysadmin de la red ════════════════════
    # Cualquier equipo atiende, en su mismo puerto TCP, peticiones del menú de sysadmin
    # («maggar --admin»). Cada petición usa su propia conexión: el equipo da un reto de un
    # solo uso y la petición tiene que venir firmada sobre ese reto, con una clave de
    # sysadmin de fábrica (sysadmin_keys.txt) o, para lo que afecta solo a una partida,
    # con la clave de administración de esa partida.
    FACTORY_ONLY = ("mergeprep", "mergeinto", "splitgame")     # tocan varias partidas o equipos
    GAME_OPS = ("admin", "gamestate", "endgame", "gamenotice") + FACTORY_ONLY
    NODE_OPS = ("status", "policy", "leave", "notice", "update", "trust", "ranking", "rankreset")

    def _node_public(self):
        """Lo que cualquiera ve de este equipo en la red (llamar con self.lock cogido)."""
        game_name = self.config["name"] if self.config else None
        upd = self.updater.info() if self.updater else {}
        return {"peer": self.peer, "nick": self.nick, "port": self.p2p_port, "version": self.version,
                "role": self.role, "gid": self.config["gid"] if self.config else None, "game": game_name,
                "policy": dict(self.policy), "uptime": int(time.time() - self.started),
                "update": upd.get("state"), "sysadmin_keys": len(self.factory_keys),
                "keys": [adminkey.fingerprint(k) for k in self.factory_keys]}

    def _sys_session(self, sock, ip, first):
        if first.get("t") == "sysinfo":
            with self.lock:
                info = {"t": "sysinfo", "node": self._node_public()}
                if self.role == "leader" and self.config:
                    info["game"] = self._game_info()
                    info["admin_salt"] = self.config["admin_salt"]
                elif self.role == "follower" and self.leader:
                    info["leader"] = {"ip": self.leader["ip"], "port": self.leader["port"]}
            sock.sendall(encode(info))
            sock.close()
            return
        fails = self.sys_fails.get(ip, [0, 0.0])
        if fails[1] > time.monotonic():
            sock.sendall(encode({"t": "sysres", "ok": False, "error": "locked",
                                 "out": f"Too many bad signatures from {ip}; wait {int(fails[1] - time.monotonic()) + 1} s."}))
            sock.close()
            return
        nonce = secrets.token_hex(16)
        sock.sendall(encode({"t": "syschal", "nonce": nonce, "peer": self.peer}))
        req = read_frame(sock)
        cmd = req.get("cmd")
        if req.get("t") != "sysreq" or not isinstance(cmd, dict):
            raise ValueError("petición de sysadmin no válida")
        reply = self._sys_verify_and_run(ip, nonce, req, cmd)
        reply["t"] = "sysres"
        sock.settimeout(30)
        sock.sendall(encode(reply))
        sock.close()

    def _sys_verify_and_run(self, ip, nonce, req, cmd):
        op = cmd.get("op")
        if op not in self.GAME_OPS + self.NODE_OPS:
            return {"ok": False, "error": "bad_op", "out": f"Unknown operation {op!r}."}
        message = adminkey.sys_message(self.peer, nonce, cmd)
        e, s = req.get("e"), req.get("s")
        auth = req.get("auth")
        with self.lock:
            config, role = self.config, self.role
            leader = dict(self.leader) if self.leader else None
        if op in self.GAME_OPS:
            if config is None or cmd.get("gid") != config["gid"]:
                return {"ok": False, "error": "no_game", "out": "That game isn't on this computer any more."}
            if role != "leader":
                out = {"ok": False, "error": "not_host", "out": "This computer isn't the host of that game."}
                if leader:
                    out["leader"] = {"ip": leader["ip"], "port": leader["port"]}
                return out
        if auth == "factory":
            ok = any(adminkey.verify(k, message, e, s) for k in self.factory_keys)
        elif auth == "game" and op in self.GAME_OPS and op not in self.FACTORY_ONLY:
            ok = adminkey.verify(config["admin_pub"], message, e, s)
        else:
            ok = False
        if not ok:
            entry = self.sys_fails.setdefault(ip, [0, 0.0])
            entry[0] += 1
            if entry[0] >= 5:
                entry[0], entry[1] = 0, time.monotonic() + 30
            log(f"Firma de sysadmin no válida desde {ip} ({op}).")
            if auth == "factory" and not self.factory_keys:
                return {"ok": False, "error": "no_keys", "out": "This computer has no factory sysadmin keys."}
            return {"ok": False, "error": "bad_signature", "out": "Wrong signature: that key or password isn't accepted here."}
        self.sys_fails.pop(ip, None)
        who = "sysadmin" if auth == "factory" else "game admin"
        log(f"[{who} {ip}] {op} {cmd.get('line') or cmd.get('text') or ''}".rstrip())
        try:
            return getattr(self, "_sysop_" + op)(cmd)
        except Exception as exc:
            traceback.print_exc()
            return {"ok": False, "error": "internal", "out": f"Error: {exc}"}

    def _sysop_admin(self, cmd):
        line = str(cmd.get("line") or "").strip()[:500]
        if not line:
            return {"ok": False, "out": "Empty command."}
        return {"ok": True, "out": self._admin_command(line)}

    def _sysop_gamestate(self, cmd):
        with game.lock:
            players = []
            for p in sorted(game.players.values(), key=game.total_mass, reverse=True):
                players.append({"id": p["id"], "name": p["name"], "kind": p["kind"] if p["bot"] else "human",
                                "ip": p.get("ip", ""), "mass": int(game.total_mass(p)), "cells": len(p["cells"]),
                                "alive": bool(p["cells"]), "frozen": bool(p.get("frozen")), "god": bool(p.get("god")),
                                "speed": p.get("speed_mult", 1.0), "peer": p.get("peer")})
            rules = {name: {"value": value, "default": game.RULE_DEFAULTS[name], "min": spec[1], "max": spec[2],
                            "desc": spec[4]} for name, value, spec in
                     ((n, v, game.RULES[n]) for n, v in game.rules_dict().items())}
            data = {"players": players, "rules": rules, "pause": game.pause_info(),
                    "food": game.FOOD_COUNT, "viruses": game.VIRUS_COUNT,
                    "password": game.ACCESS_PASSWORD is not None,
                    "ip_bans": dict(game.ip_bans), "banned": dict(game.banned), "trusted": list(game.trusted_ips)}
        with self.lock:
            data["name"] = self.config["name"]
            data["host_changes"] = self.epoch - 1
            data["machines"] = [{"nick": m.get("nick", "?"), "ip": m.get("ip") or lan_ip(), "port": m.get("port"),
                                 "version": m.get("version", "?"), "host": m["peer"] == self.peer,
                                 "peer": m["peer"]}
                                for m in sorted(self.members, key=lambda m: m["order"])]
        return {"ok": True, "data": data}

    def _sysop_endgame(self, cmd):
        reason = str(cmd.get("reason") or "").strip()[:200] or "El administrador ha terminado la partida."
        name = self.config["name"] if self.config else "?"
        threading.Thread(target=self.end_game, args=(reason,), daemon=True).start()
        return {"ok": True, "out": f"Game «{name}» ended for everyone."}

    def _sysop_gamenotice(self, cmd):
        text = str(cmd.get("text") or "").strip()[:300]
        if not text:
            return {"ok": False, "out": "Empty message."}
        self.broadcast_notice(text)
        return {"ok": True, "out": "Message shown to every player in the game."}

    def _sysop_ranking(self, cmd):
        return {"ok": True, "out": self.ranking.text(int(cmd.get("n") or 20)), "data": {"gen": self.ranking.gen}}

    def _sysop_rankreset(self, cmd):
        self.ranking.reset(cmd.get("gen"))
        return {"ok": True, "out": f"{self.nick}: ranking reset", "data": {"gen": self.ranking.gen}}

    def _sysop_trust(self, cmd):
        before = set(self.factory_keys)
        self.merge_trust(cmd.get("records") or [])
        added = [adminkey.fingerprint(k) for k in self.factory_keys if k not in before]
        gone = [adminkey.fingerprint(k) for k in before if k not in self.factory_keys]
        parts = []
        if added:
            parts.append("now accepts " + ", ".join(added))
        if gone:
            parts.append("no longer accepts " + ", ".join(gone))
        return {"ok": True, "out": f"{self.nick}: " + ("; ".join(parts) or "no changes"),
                "data": {"keys": [adminkey.fingerprint(k) for k in self.factory_keys]}}

    # ───── Claves de sysadmin que llegan por la red ─────
    def _recompute_trust(self):
        trusted, valid = adminkey.compute_trusted(self.factory_base, self.trust_all)
        self.factory_keys = trusted
        self.trust_records = valid

    def merge_trust(self, records):
        """Añade registros de claves firmados (de la consola o de otro equipo). Comprueba cada firma."""
        if not isinstance(records, list):
            return
        with self.lock:
            seen = {r.get("e") for r in self.trust_all}
            fresh = [r for r in records[:200] if isinstance(r, dict) and r.get("e") and r.get("e") not in seen]
            if not fresh:
                return
            before = set(self.factory_keys)
            # Se guardan también los que aún no se pueden comprobar (llegó antes la clave que la
            # que la firma): se vuelven a mirar cada vez que llega un registro nuevo.
            self.trust_all = (self.trust_all + fresh)[-200:]
            self._recompute_trust()
            changed = set(self.factory_keys) != before
            save_trust(self.trust_all)
        if changed:
            log("Claves de sysadmin aceptadas ahora: " + ", ".join(adminkey.fingerprint(k) for k in self.factory_keys))

    def _sysop_status(self, cmd):
        with self.lock:
            info = self._node_public()
            info["players_here"] = len(self.local)
            info["trusted"] = list(self.factory_keys)
            info["trust"] = list(self.trust_records)
            info["host"] = self.leader["nick"] if self.leader else None
            info["address"] = f"{lan_ip()}:{self.p2p_port}"
        if self.updater:
            info["update_info"] = self.updater.info()
        return {"ok": True, "data": info}

    def _sysop_policy(self, cmd):
        changed = []
        for key in ("allow_create", "allow_join"):
            if isinstance(cmd.get(key), bool):
                self.policy[key] = cmd[key]
                changed.append(f"{key}={'yes' if cmd[key] else 'no'}")
        save_policy(self.policy)
        if changed:
            self._notify("El sysadmin ha cambiado lo que se puede hacer en este equipo.", 10)
        return {"ok": True, "out": f"{self.nick}: " + (", ".join(changed) or "no changes"), "data": dict(self.policy)}

    def _sysop_leave(self, cmd):
        with self.lock:
            if self.config is None:
                return {"ok": True, "out": f"{self.nick} isn't in any game."}
            name = self.config["name"]
            reason = str(cmd.get("reason") or "").strip()[:200] or "El sysadmin te ha sacado de la partida."
            for pid in self.local:
                self.kicked_local[pid] = reason
        threading.Thread(target=self.leave_game, daemon=True).start()
        self._notify(reason, 15)
        return {"ok": True, "out": f"{self.nick} has left «{name}» (if it was the host, another computer carries on)."}

    def _sysop_notice(self, cmd):
        text = str(cmd.get("text") or "").strip()[:300]
        if not text:
            return {"ok": False, "out": "Empty message."}
        self._notify("📢 " + text, 15)
        return {"ok": True, "out": f"Message shown on {self.nick}."}

    def _sysop_update(self, cmd):
        upd = self.updater
        if upd is None or not upd.managed():
            return {"ok": False, "out": f"{self.nick} doesn't update itself (it's not an install.sh copy)."}
        import updater as updmod
        try:
            staged = upd.staged()
            if staged is None:
                rel = upd.check(timeout=10)
                if rel is None:
                    return {"ok": True, "out": f"{self.nick} already has the latest version ({self.version})."}
                upd.download(rel, timeout=30)
                staged = upd.staged()
        except (updmod.UpdateError, OSError, ValueError) as exc:
            return {"ok": False, "out": f"{self.nick}: couldn't update ({exc})."}
        if staged is None:
            return {"ok": False, "out": f"{self.nick}: the download didn't check out."}
        self._notify("El sysadmin está actualizando este equipo; se reinicia en un momento.", 15)
        threading.Timer(2.0, self._request_restart).start()
        return {"ok": True, "out": f"{self.nick}: installing {updmod.fmt(staged['version'])} and restarting."}

    def _request_restart(self):
        self.restart_requested = True

    # ───── Juntar y separar partidas ─────
    # merge: el anfitrión de la partida que desaparece manda sus jugadores (con su masa) al de
    #        la otra, con un permiso de un solo uso que da el destino, y luego todos sus equipos
    #        se conectan allí («move»).
    # split: el anfitrión prepara la partida nueva con los jugadores elegidos y se la da a uno
    #        de sus equipos («spawn»); el resto de equipos elegidos se conecta a él («move»).
    #        Si el propio anfitrión va a la nueva, cede la original a los que se quedan.
    TIME_FIELDS = ("born", "last_eject", "next_think", "last_split", "last_split_t", "respawn_at", "last_seen")

    def _too_old(self, peers=None):
        """Equipos (de la lista) con una versión que no sabe cambiar de partida."""
        return [m.get("nick", "?") for m in self.members
                if (peers is None or m["peer"] in peers) and not version_at_least(m.get("version"), (1, 1, 0))]

    def _member_view(self, m):
        out = {k: v for k, v in m.items() if k != "pending_until"}
        if m["peer"] == self.peer:
            out["ip"] = ""
        return out

    def _sysop_mergeprep(self, cmd):
        ticket = secrets.token_hex(16)
        with self.lock:
            now = time.monotonic()
            self.merge_tickets = {t: exp for t, exp in self.merge_tickets.items() if exp > now}
            self.merge_tickets[ticket] = now + 60
            name = str(cmd.get("name") or "").strip()[:30]
            if name:
                self.config = dict(self.config, name=name)
        return {"ok": True, "data": {"ticket": ticket}}

    def _sysop_mergeinto(self, cmd):
        dest = cmd.get("dest") or {}
        with self.lock:
            if dest.get("gid") == self.config["gid"]:
                return {"ok": False, "out": "A game can't be merged into itself."}
            old = self._too_old()
            name = self.config["name"]
            members = [self._member_view(m) for m in self.members]
            for m in members:
                if not m["ip"]:
                    m["ip"] = lan_ip()
        if old:
            return {"ok": False, "out": f"These computers have an old version and can't move: {', '.join(old)}."}
        with game.lock:
            clock = game.clock()
            humans = [{k: v for k, v in p.items() if k != "genome"} for p in game.players.values() if not p["bot"]]
        try:
            sock = dial(dest["ip"], int(dest["port"]), timeout=5.0)
            try:
                sock.sendall(encode({"t": "mergein", "gid": dest["gid"], "ticket": dest.get("ticket"),
                                     "clock": clock, "players": humans, "members": members, "from": name}))
                reply = read_frame(sock)
            finally:
                sock.close()
        except (OSError, ValueError, ConnectionError, KeyError) as e:
            return {"ok": False, "out": f"Couldn't reach the other game's host ({e})."}
        if not reply.get("ok"):
            return {"ok": False, "out": "The other game refused: " + str(reply.get("error", "?"))}
        target = (dest["ip"], int(dest["port"]), dest["gid"])
        text = f"«{name}» se ha juntado con «{reply.get('name', '?')}»."
        with self.lock:
            followers = list(self.followers.values())
            self.followers.clear()
        for c in followers:
            c.send({"t": "move", "ip": dest["ip"], "port": int(dest["port"]), "gid": dest["gid"], "text": text})
        threading.Thread(target=self._leave_and_move, args=(followers, target, text), daemon=True).start()
        return {"ok": True, "out": f"«{name}» merged into «{reply.get('name', '?')}»: "
                                   f"{len(humans)} players and {len(members)} computers moved."}

    def _leave_and_move(self, conns, target, text):
        """El anfitrión deja su partida (sin pasársela a nadie) y se conecta a otra."""
        time.sleep(0.4)                 # que les llegue el «move» antes de cerrar
        for c in conns:
            c.close()
        with self.lock:
            self.loop_gen += 1          # para el bucle de anfitrión
            self.role = "connecting"
        self._save_brain()
        self._notify(text, 10)
        self._move_to(*target)

    def _move_to(self, ip, port, gid):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not self.stopping:
            with self.lock:
                if self.role != "connecting":
                    return
            try:
                self._connect(ip, port, gid, resume=True)
                return
            except Refused as e:
                if e.reply.get("error") not in ("not_ready", "no_game"):
                    self._lost_game(e.reply.get("reason") or "No te han dejado entrar en la otra partida.")
                    return
            except (OSError, ValueError, ConnectionError):
                pass
            time.sleep(0.4)
        self._lost_game("No se ha podido pasar a la otra partida.")

    def _merge_in(self, msg, ip):
        """Recibe los jugadores y equipos de otra partida que se junta con esta."""
        with self.lock:
            ok = (self.role == "leader" and self.config and msg.get("gid") == self.config["gid"]
                  and self.merge_tickets.pop(str(msg.get("ticket")), 0) > time.monotonic())
            name = self.config["name"] if self.config else "?"
        if not ok:
            log(f"Petición de juntar partidas rechazada desde {ip}.")
            return {"t": "mergeres", "ok": False, "error": "bad_ticket"}
        moved = 0
        with game.lock:
            delta = game.clock() - float(msg.get("clock", 0))
            for d in msg.get("players") or []:
                if not isinstance(d, dict) or d.get("bot") or d.get("id") in game.players:
                    continue
                for key in ("target", "last_pos", "wander"):
                    d[key] = _tuple(d.get(key))
                for key in self.TIME_FIELDS:
                    if isinstance(d.get(key), (int, float)):
                        d[key] += delta
                d["last_seen"] = game.clock()
                if isinstance(d.get("_rk"), dict):
                    d["_rk"]["born"], d["_rk"]["t"] = d.get("born"), game.clock()
                d.pop("away", None)
                d["name"] = game.unique_name(str(d.get("name", "Jugador"))[:15])
                d["genome"] = None
                cells = d.get("cells") or []
                if cells:
                    total = sum(c["m"] for c in cells)
                    cx = sum(c["x"] for c in cells) / len(cells)
                    cy = sum(c["y"] for c in cells) / len(cells)
                    nx, ny = game.safe_position(total)
                    for c in cells:
                        c["merge_at"] = c.get("merge_at", 0) + delta
                        r = game.radius(c["m"])
                        c["x"] = game.clamp(c["x"] - cx + nx, r, game.WORLD - r)
                        c["y"] = game.clamp(c["y"] - cy + ny, r, game.WORLD - r)
                    d["target"] = d["last_pos"] = (nx, ny)
                game.players[d["id"]] = d
                moved += 1
        with self.lock:
            now = time.monotonic()
            order = max((m["order"] for m in self.members), default=-1)
            for m in msg.get("members") or []:
                if isinstance(m, dict) and m.get("peer") and not any(x["peer"] == m["peer"] for x in self.members):
                    order += 1
                    self.members.append({"peer": m["peer"], "nick": str(m.get("nick", "?"))[:24],
                                         "ip": m.get("ip") or ip, "port": int(m.get("port", P2P_PORT)),
                                         "version": str(m.get("version", "?"))[:16], "order": order,
                                         "pending_until": now + 2 * MEMBER_RECONNECT})
        log(f"La partida «{msg.get('from')}» se ha juntado con esta ({moved} jugadores).")
        self.broadcast_notice(f"Los jugadores de «{msg.get('from')}» se unen a la partida.")
        return {"t": "mergeres", "ok": True, "name": name}

    def _sysop_splitgame(self, cmd):
        peers2 = set(cmd.get("peers") or [])
        name1 = str(cmd.get("name1") or "").strip()[:30]
        name2 = str(cmd.get("name2") or "").strip()[:30]
        if not name1 or not name2:
            return {"ok": False, "out": "Both new games need a name."}
        with self.lock:
            members = sorted(self.members, key=lambda m: m["order"])
            all_peers = {m["peer"] for m in members}
            if not peers2 or not peers2 <= all_peers:
                return {"ok": False, "out": "Pick at least one computer of this game for the new one."}
            if peers2 == all_peers:
                return {"ok": False, "out": "Every computer would go to the new game: just rename it instead."}
            old = self._too_old()
            if old:
                return {"ok": False, "out": f"These computers have an old version and can't move: {', '.join(old)}."}
            members2 = [self._member_view(m) for m in members if m["peer"] in peers2]
            members1 = [self._member_view(m) for m in members if m["peer"] not in peers2]
            config1 = dict(self.config, name=name1)
            config2 = dict(self.config, gid=secrets.token_hex(8), name=name2)
        with game.lock:
            snap = make_snapshot()
            bots = {"neural": sum(1 for p in game.players.values() if p["bot"] and p["kind"] == "neural"),
                    "classic": sum(1 for p in game.players.values() if p["bot"] and p["kind"] == "classic")}
        group2 = [p for p in snap["players"] if not p["bot"] and p.get("peer") in peers2]
        state2 = dict(snap, players=group2, food=[], viruses=[], ejected=[], pause=None)
        state1 = dict(snap, players=[p for p in snap["players"] if p["bot"] or p.get("peer") not in peers2])
        host2 = members2[0]
        moved_text = f"La partida se ha separado: ahora estás en «{name2}»."
        if host2["peer"] != self.peer:
            # Este equipo se queda en la original; uno de los elegidos crea la nueva
            with game.lock:
                for p in group2:
                    game.players.pop(p["id"], None)
            with self.lock:
                self.config = config1
                self.members = [m for m in self.members if m["peer"] not in peers2]
                conns = [self.followers.pop(peer) for peer in list(self.followers) if peer in peers2]
            for c in conns:
                if c.peer == host2["peer"]:
                    c.send({"t": "spawn", "config": config2, "state": state2, "members": members2,
                            "epoch": 1, "bots": bots})
                else:
                    c.send({"t": "move", "ip": host2["ip"], "port": host2["port"], "gid": config2["gid"],
                            "text": moved_text})
            threading.Timer(0.4, lambda: [c.close() for c in conns]).start()
            self._notify(f"La partida se ha separado: sigues en «{name1}».", 10)
        else:
            # El anfitrión se va a la nueva: cede la original a los que se quedan. Primero pasa a
            # la nueva y después cede la original; al revés, durante un instante habría dos
            # anfitriones de la original y este equipo podría unirse al otro por error.
            with self.lock:
                conns = list(self.followers.values())
                self.followers.clear()
                epoch1 = self.epoch + 1
                me = self._leader_public()
            self._become_host(config2, state2, members2, 1, bots)
            handover = encode({"t": "handover", "epoch": epoch1, "config": config1, "members": members1,
                               "state": state1, "leader": me})
            for c in conns:
                if c.peer in peers2:
                    c.send({"t": "move", "ip": "", "port": self.p2p_port, "gid": config2["gid"],
                            "text": moved_text})
                else:
                    c.send(handover)
            time.sleep(0.4)
            for c in conns:
                c.close()
            self._notify(moved_text, 10)
        log(f"Partida separada en «{name1}» y «{name2}».")
        return {"ok": True, "out": f"Split into «{name1}» ({len(members1)} computers, "
                                   f"{len(state1['players']) - sum(bots.values())} players) and «{name2}» "
                                   f"({len(members2)} computers, {len(group2)} players, host {host2.get('nick')})."}

    def _become_host(self, config, state, members, epoch, bots=None):
        """Pasa a ser el anfitrión de una partida a partir de una copia (al separar partidas)."""
        with self.lock:
            self.loop_gen += 1
            stale, self.leader_conn = self.leader_conn, None
            if stale is not None:
                stale.close()            # por si seguía conectado como invitado a otra partida
            live = {m["peer"] for m in members}
            with game.lock:
                reset_world()
                restore_snapshot(state, live)
                for kind in ("neural", "classic"):
                    for _ in range(int((bots or {}).get(kind, 0))):
                        if kind == "neural":
                            game.ensure_brain()
                        free = [n for n in game.BOT_NAMES if not game.name_taken(n)]
                        game.create_player(game.random.choice(free) if free else game.unique_name("Bot"),
                                           game.random_color(), bot=True, kind=kind)
            now = time.monotonic()
            self.members = []
            for m in members:
                m = dict(m)
                if m["peer"] == self.peer:
                    m["ip"] = ""
                    m["version"] = self.version
                else:
                    m["pending_until"] = now + 2 * MEMBER_RECONNECT
                self.members.append(m)
            self.config = config
            self.epoch = epoch
            self.followers = {}
            self.leader_conn = None
            self.leader = {"peer": self.peer, "nick": self.nick, "ip": "127.0.0.1", "port": self.p2p_port}
            self.role = "leader"
            self._start_loop()
        log(f"Este equipo es el anfitrión de «{config['name']}».")

    def broadcast_notice(self, text):
        """Aviso en la pantalla de todos los jugadores de la partida (solo el anfitrión)."""
        text = "📢 " + text[:300]
        with self.lock:
            followers = list(self.followers.values())
        for c in followers:
            c.send({"t": "notice", "text": text})
        self._notify(text, 15)

    def end_game(self, reason):
        """Termina la partida para todos (solo el anfitrión): nadie toma el relevo."""
        with self.lock:
            if self.role != "leader":
                return
            followers = list(self.followers.values())
            self.followers.clear()            # así leave_game no le pasa la partida a nadie
            for pid in self.local:
                self.kicked_local[pid] = reason
        with self.lock:
            old = {m["peer"] for m in self.members if not version_at_least(m.get("version"), (1, 1, 0))}
        for c in followers:
            # Un equipo 1.0 no entiende «gameover»: «kicked_peer» le deja igual, sin partida
            c.send({"t": "kicked_peer" if c.peer in old else "gameover", "reason": reason})
        time.sleep(0.3)
        for c in followers:
            c.close()
        self.leave_game()
        self._notify(reason, 15)
        log("Partida terminada por el administrador.")

    # ════════════════════ Administración (desde este equipo) ════════════════════
    def admin_login(self, password):
        with self.lock:
            config = self.config
        if config is None:
            raise ValueError("No estás en ninguna partida.")
        x = adminkey.private_key(password, config["admin_salt"])
        if adminkey.public_key(x) != config["admin_pub"]:
            raise ValueError("Clave de administración incorrecta.")
        with self.lock:
            self.admin_x = x

    def admin_logout(self):
        with self.lock:
            self.admin_x = None

    def admin_run(self, line):
        line = line.strip()
        if not line:
            return ""
        if line.split()[0].lower() in ("help", "?"):
            return game.ADMIN_HELP + "\n\n" + EXTRA_HELP.strip("\n")
        with self.lock:
            x, config = self.admin_x, self.config
        if config is None:
            return "You're not in a game."
        if x is None:
            return 'Locked: log in with the admin password first.'
        if line.split()[0].lower() == "adminpass":
            new = line[len(line.split()[0]):].strip()
            if len(new) < 4:
                return "Usage: adminpass <new password> (at least 4 characters)."
            salt = adminkey.new_salt()
            new_x = adminkey.private_key(new, salt)
            out = self._signed(x, config, f"__adminkey {salt} {adminkey.public_key(new_x)}")
            if out.startswith("Admin password changed"):
                with self.lock:
                    self.admin_x = new_x
                    if self.config:
                        self.config = dict(self.config, admin_salt=salt, admin_pub=adminkey.public_key(new_x))
                return "Admin password changed for everyone."
            return out
        return self._signed(x, config, line)

    def _signed(self, x, config, line):
        for _ in range(3):
            res = self.request({"t": "achal"})
            if res.get("error") in ("host_changed", "no_host", "timeout"):
                time.sleep(1.0)
                continue
            nonce = res.get("nonce")
            if not nonce:
                return "Error: no answer from the host."
            e, s = adminkey.sign(x, adminkey.admin_message(config["gid"], nonce, line))
            res = self.request({"t": "admin", "line": line, "nonce": nonce, "e": e, "s": s}, timeout=15)
            if res.get("error") in ("host_changed", "no_host", "timeout"):
                time.sleep(1.0)
                continue
            return res.get("out", "Error: no answer from the host.")
        return "Error: couldn't reach the host. Try again in a moment."

    # ════════════════════ Lo que pide la ventana ════════════════════
    def resolve(self, pid):
        with self.lock:
            seen = set()
            while pid in self.aliases and pid not in seen:
                seen.add(pid)
                pid = self.aliases[pid]
        return pid

    def ui(self, data):
        kind = data.get("type")
        if kind == "closing":           # la ventana se está cerrando (o recargando)
            self.ui_closing = time.monotonic()
            return {"ok": True}
        if kind == "app":               # otro «maggar» comprueba si ya hay uno abierto
            return {"app": "maggar", "proto": PROTO}
        self.ui_seen = time.monotonic()
        if kind == "update":
            return self._ui_update(data)
        if kind == "specview":
            return self._ui_specview(data)
        if kind == "lobby":
            return self._ui_lobby()
        if kind == "join":
            return self._ui_join(data)
        if kind == "leave":
            pid = self.resolve(data.get("id"))
            with self.lock:
                self.local.pop(pid, None)
            self.request({"t": "leave", "pid": pid}, timeout=1)
            return {"ok": True}
        if kind == "create":
            try:
                ia = int(game.clamp(game.num(data.get("ia")) or 0, 0, 50))
                classic = int(game.clamp(game.num(data.get("classic")) or 0, 0, 50))
                admin_pw = str(data.get("adminPassword") or "")
                join_pw = str(data.get("password") or "").strip()[:64]
                if len(admin_pw) < 4:
                    return {"error": "admin_password", "reason": "La clave de administración necesita al menos 4 caracteres."}
                self.create_game(str(data.get("name") or ""), join_pw, admin_pw, ia, classic)
            except Exception as e:
                traceback.print_exc()
                return {"error": "create", "reason": str(e)}
            return {"ok": True}
        if kind == "enter":
            return self._ui_enter(data)
        if kind == "probe":
            addr = parse_addr(str(data.get("addr") or ""))
            if addr is None:
                return {"error": "bad_addr", "reason": "Escribe una IP, por ejemplo 192.168.1.20 o 192.168.1.20:47777."}
            self.manual.add(addr)
            threading.Thread(target=self._probe_manual, daemon=True).start()
            return {"ok": True}
        if kind == "exitgame":
            threading.Thread(target=self.leave_game, daemon=True).start()
            return {"ok": True}
        if kind == "adminLogin":
            try:
                self.admin_login(str(data.get("password") or ""))
            except ValueError as e:
                return {"error": "admin", "reason": str(e)}
            return {"ok": True}
        if kind == "resume":
            threading.Thread(target=self.resume, daemon=True).start()
            return {"ok": True}
        if kind == "adminLogout":
            self.admin_logout()
            return {"ok": True}
        if kind == "admin":
            return {"out": self.admin_run(str(data.get("line") or "")[:500])}
        if kind == "quit":
            threading.Thread(target=self._quit_soon, daemon=True).start()
            return {"ok": True}
        if kind == "restartUpdate":
            if self.updater is None or self.updater.staged() is None:
                return {"error": "no_update", "reason": "No hay ninguna actualización preparada."}
            self.restart_requested = True       # el programa principal instala y vuelve a arrancar
            return {"ok": True}
        if kind == "info":
            return {"password": False}
        return {"error": "bad_request"}

    def _quit_soon(self):
        time.sleep(0.2)
        self.shutdown()

    def _ui_lobby(self):
        with self.lock:
            game_info = None
            if self.config is not None:
                game_info = {"gid": self.config["gid"], "name": self.config["name"],
                             "host": self.leader["nick"] if self.leader else "?",
                             "machines": len(self.members), "leader": self.role == "leader"}
            notice = self.notice if time.monotonic() - self.notice_at < self.notice_for else ""
            return {"nick": self.nick, "role": self.role, "game": game_info, "games": self.games(),
                    "admin": self.admin_x is not None, "notice": notice,
                    "address": f"{lan_ip()}:{self.p2p_port}", "version": self.version,
                    "ranking": self.ranking.rows(10), "saved": self.resume_info(),
                    "mine": [{"id": pid, "name": info.get("name", "?"),
                              "alive": isinstance(self.views.get(pid), dict) and "players" in self.views[pid]}
                             for pid, info in self.local.items()],
                    "policy": dict(self.policy),
                    "update": self.updater.info() if self.updater else None}

    def _ui_enter(self, data):
        gid = data.get("gid")
        with self.lock:
            entry = self.found.get(gid) if isinstance(gid, str) else None
        if entry is None:
            return {"error": "gone", "reason": "Esa partida ya no aparece en la red."}
        try:
            self.enter_game(entry["ip"], entry["port"], gid, str(data.get("password") or ""))
        except Refused as e:
            return dict(e.reply, error=e.reply.get("error", "refused"))
        return {"ok": True}

    def _ui_join(self, data):
        name = str(data.get("name") or "").strip()[:15] or "Jugador"
        color = data.get("color")
        old = self.resolve(data.get("id")) if data.get("id") else None
        res = self.request({"t": "join", "name": name, "color": color, "old": old})
        if res.get("id"):
            with self.lock:
                if old:
                    self.local.pop(old, None)
                self.local[res["id"]] = {"name": name, "color": color}
                self.view_time[res["id"]] = time.monotonic()
        elif res.get("error") in ("no_host", "timeout", "host_changed"):
            return {"error": "no_host"}
        return res

    def _ui_specview(self, data):
        """El modo espectador de la ventana: pide lo que ve y dice a quién sigue."""
        sid = str(data.get("sid") or "")[:16]
        with self.lock:
            role = self.role
            conn = self.leader_conn
            key = "spec:" + sid
            view = self.views.get(key)
            age = time.monotonic() - self.view_time.get(key, 0)
            host = self.leader["nick"] if self.leader else ""
            notice = self.notice if time.monotonic() - self.notice_at < self.notice_for else ""
        if role == "idle" or not sid:
            return {"error": "no_game"}
        msg = {"t": "spec", "sid": sid, "follow": data.get("follow"), "overview": bool(data.get("overview")),
               "vw": data.get("vw"), "vh": data.get("vh")}
        if role == "leader":
            self._register_spectator(self.peer, msg)
        elif role == "follower" and conn is not None:
            conn.send(msg, droppable=True)
        if view is None or age > 5:
            return {"wait": True, "reconnecting": role == "connecting", "notice": notice}
        out = dict(view)
        out.update(host=host, notice=notice, reconnecting=role == "connecting" or (role == "follower" and age > 0.6),
                   net=None if role == "leader" else (round(self.ping_ms) if self.ping_ms is not None else None))
        return out

    def _ui_update(self, data):
        pid = self.resolve(data.get("id"))
        with self.lock:
            if pid in self.kicked_local:
                self.local.pop(pid, None)
                return {"error": "kicked", "reason": self.kicked_local.pop(pid)}
            if pid not in self.local:
                return {"error": "unknown_player"}
            role = self.role
            view = self.views.get(pid)
            # Sin ninguna vista aún (p. ej. recién recuperado al volver a abrir la app), se cuenta
            # desde ahora: si no, parecería que lleva siglos sin noticias y se daría por perdido
            age = time.monotonic() - self.view_time.setdefault(pid, time.monotonic())
            host = self.leader["nick"] if self.leader else ""
            notice = self.notice if time.monotonic() - self.notice_at < self.notice_for else ""
        if role == "idle":
            return {"error": "no_game"}
        msg = {"t": "in", "pid": pid, "tx": data.get("tx"), "ty": data.get("ty"),
               "split": data.get("split"), "eject": data.get("eject"), "vw": data.get("vw"), "vh": data.get("vh")}
        if role == "leader":
            self._apply_input(self.peer, msg)
        elif role == "follower":
            with self.lock:
                conn = self.leader_conn
            if conn is not None:
                conn.send(msg, droppable=True)
        reconnecting = role == "connecting"
        if age > 8 and not reconnecting:
            with self.lock:
                self.local.pop(pid, None)
            return {"error": "unknown_player"}
        if view is None:
            return {"wait": True, "reconnecting": reconnecting, "notice": notice}
        out = dict(view)
        out["host"] = host
        out["net"] = None if role == "leader" else (round(self.ping_ms) if self.ping_ms is not None else None)
        out["reconnecting"] = reconnecting or (role == "follower" and age > 0.6)
        out["notice"] = notice
        out["id"] = pid
        return out


def version_at_least(text, minimum):
    try:
        return tuple(int(x) for x in str(text).split(".")[:3]) >= minimum
    except ValueError:
        return False          # «?»: un equipo 1.0.0, que no decía su versión


def _data_path(name):
    return os.path.join(os.environ.get("MAGGAR_DATA_DIR") or ".", name)


def stable_node_id():
    path = _data_path("node_id")
    try:
        with open(path, encoding="utf-8") as fh:
            value = fh.read().strip()
        if len(value) >= 8:
            return value[:32]
    except OSError:
        pass
    value = secrets.token_hex(8)
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(value)
    except OSError:
        pass
    return value


def load_session():
    try:
        with open(_data_path("session.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) and data.get("gid") else None
    except (OSError, ValueError):
        return None


def write_session(sess):
    """Guarda la partida (con su clave para entrar: solo la puede leer tu usuario)."""
    path = _data_path("session.json")
    try:
        fd = os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(sess, fh, separators=(",", ":"))
        os.replace(path + ".tmp", path)
    except (OSError, TypeError, ValueError) as e:
        log("No se pudo guardar la partida:", e)


def forget_session():
    try:
        os.remove(_data_path("session.json"))
    except OSError:
        pass


def ranking_tick():
    """Cada segundo (con game.lock cogido): lo que han hecho las personas desde la última vez."""
    now = game.clock()
    paused = game.PAUSE is not None
    out = []
    for p in game.players.values():
        if p["bot"]:
            continue
        name = p.get("base_name") or p["name"]
        rk = p.get("_rk")
        if not isinstance(rk, dict) or rk.get("born") != p.get("born"):
            rk = p["_rk"] = {"born": p.get("born"), "eaten": 0, "t": now, "frac": 0.0}
            if p["cells"]:
                out.append({"name": name, "lives": 1})
        if p.get("away"):
            rk["t"] = now
            continue
        eaten = max(0, int(p.get("eaten", 0)) - int(rk.get("eaten", 0)))
        rk["eaten"] = int(p.get("eaten", 0))
        frac = float(rk.get("frac", 0.0)) + (max(0.0, now - float(rk.get("t", now))) if p["cells"] and not paused else 0.0)
        secs = int(frac)
        rk["frac"], rk["t"] = frac - secs, now
        out.append({"name": name, "best": int(p.get("max_mass", 0)), "eaten": eaten, "secs": secs})
    return out


def _trust_file():
    return os.path.join(os.environ.get("MAGGAR_DATA_DIR") or ".", "sysadmin_trust.json")


def load_trust():
    try:
        with open(_trust_file(), encoding="utf-8") as fh:
            data = json.load(fh)
        return [r for r in data.get("records", []) if isinstance(r, dict)]
    except (OSError, ValueError, AttributeError):
        return []


def save_trust(records):
    path = _trust_file()
    try:
        with open(path + ".tmp", "w", encoding="utf-8") as fh:
            json.dump({"records": records}, fh, indent=2)
        os.replace(path + ".tmp", path)
    except OSError as e:
        log("No se pudo guardar sysadmin_trust.json:", e)


def _policy_file():
    return os.path.join(os.environ.get("MAGGAR_DATA_DIR") or ".", "policy.json")


def load_policy():
    policy = {"allow_create": True, "allow_join": True}
    try:
        with open(_policy_file(), encoding="utf-8") as fh:
            data = json.load(fh)
        for key in policy:
            if isinstance(data.get(key), bool):
                policy[key] = data[key]
    except (OSError, ValueError, AttributeError):
        pass
    return policy


def save_policy(policy):
    path = _policy_file()
    try:
        with open(path + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(policy, fh, indent=2)
        os.replace(path + ".tmp", path)
    except OSError as e:
        log("No se pudo guardar policy.json:", e)


def parse_addr(text):
    text = text.strip()
    if not text:
        return None
    host, _, port = text.rpartition(":") if text.count(":") == 1 else (text, "", "")
    try:
        port = int(port) if port else P2P_PORT
        if not 1 <= port <= 65535:
            return None
        ip = socket.gethostbyname(host)
    except (ValueError, OSError):
        return None
    return ip, port


# ───────────────────────── HTTP local (solo 127.0.0.1) ─────────────────────────
class LocalHandler(SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    node = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=WEB_DIR, **kwargs)

    def log_message(self, fmt, *args):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        super().end_headers()

    def _host_ok(self):
        # Solo la ventana del juego: evita que una web cualquiera hable con el nodo
        # (rebinding de DNS) comprobando que el Host es esta misma máquina.
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
        return host in ("127.0.0.1", "localhost", "::1")

    def do_GET(self):
        if not self._host_ok():
            self.send_error(403)
            return
        super().do_GET()

    def do_HEAD(self):
        if not self._host_ok():
            self.send_error(403)
            return
        super().do_HEAD()

    def do_POST(self):
        if self.path != "/api" or not self._host_ok():
            self.send_error(404)
            return
        if not (self.headers.get("Content-Type") or "").startswith("application/json"):
            self.send_error(415)     # obliga a que otra web tenga que pasar por CORS (y no lo permitimos)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            if length > 20_000:
                raise ValueError("demasiado grande")
            data = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(data, dict):
                raise ValueError("formato")
        except ValueError:
            self.send_error(400)
            return
        try:
            res = self.node.ui(data)
        except Exception:
            traceback.print_exc()
            res = {"error": "internal"}
        body = json.dumps(res, separators=(",", ":")).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
