"""
Cliente del sysadmin de la red: descubre los equipos y partidas de la red local y les manda
peticiones firmadas. Lo usa la consola de sysadmin (sysconsole.py, «maggar --admin»).

Dos formas de firmar:
  - con la clave de sysadmin de fábrica (archivo ~/.config/maggar/sysadmin.key, cifrado con
    tu contraseña): vale para todas las partidas y para controlar los equipos;
  - con la clave de administración de una partida: solo para esa partida.
"""
import json
import os
import socket
import threading
import time

import adminkey
import node as net

NODE_SEEN_FOR = 5.0


def key_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "maggar", "sysadmin.key")


def save_key_file(data, path=None):
    path = path or key_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.replace(path + ".tmp", path)
    return path


def load_key_file(path=None):
    with open(path or key_path(), encoding="utf-8") as fh:
        return json.load(fh)


class SysError(Exception):
    pass


class Network:
    """Lo que se ve de la red: equipos (por su anuncio) y las partidas que llevan."""

    def __init__(self, peers=()):
        self.lock = threading.Lock()
        self.nodes = {}                      # peer → info del equipo + ip + seen
        self.manual = set(peers)
        self.factory_x = None                # clave privada de sysadmin (tras desbloquearla)
        self.factory_pub = None
        self.game_keys = {}                  # gid → clave privada de admin de esa partida
        self.listening = self._listen()
        threading.Thread(target=self._probe_loop, daemon=True).start()

    # ───── Descubrimiento ─────
    def _listen(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
        try:
            s.bind(("", net.DISCOVERY_PORT))
        except OSError:
            s.close()
            return False

        def loop():
            while True:
                try:
                    data, addr = s.recvfrom(65535)
                    msg = json.loads(data.decode("utf-8"))
                    if isinstance(msg, dict) and msg.get("maggar") == net.PROTO:
                        self._saw(msg, addr[0])
                except (OSError, ValueError, UnicodeDecodeError):
                    time.sleep(0.05)
        threading.Thread(target=loop, daemon=True).start()
        return True

    def _saw(self, msg, ip):
        info = msg.get("node")
        game = msg.get("game")
        if not isinstance(info, dict) and isinstance(game, dict) and isinstance(game.get("peer"), str):
            # Equipo con la versión 1.0.0: solo anuncia su partida y no tiene canal de sysadmin
            info = {"peer": game["peer"], "nick": str(game.get("host", "?")), "port": game.get("port", 0),
                    "version": "1.0", "role": "leader", "gid": game.get("gid"), "game": game.get("name"),
                    "policy": {}, "old": True}
        if not isinstance(info, dict) or not isinstance(info.get("peer"), str):
            return
        entry = dict(info, ip=ip, seen=time.monotonic())
        game = msg.get("game")
        entry["hosting"] = game if isinstance(game, dict) else None
        with self.lock:
            # Un equipo que se reinicia vuelve con otro id en la misma dirección: el viejo sobra
            for peer in [p for p, n in self.nodes.items()
                         if p != info["peer"] and n["port"] == entry["port"]
                         and (n["ip"] == ip or n["nick"] == entry["nick"])]:
                if self.nodes[peer]["seen"] <= entry["seen"]:
                    del self.nodes[peer]
            self.nodes[info["peer"]] = entry

    def _probe_loop(self):
        while True:
            for ip, port in list(self.manual):
                try:
                    self._saw(self.sysinfo(ip, port), ip)
                except (OSError, ValueError, ConnectionError, SysError):
                    pass
            time.sleep(2.0)

    def refresh(self):
        """Pregunta ya a todos los equipos conocidos (sin esperar a su próximo anuncio)."""
        with self.lock:
            known = {(n["ip"], n["port"]) for n in self.nodes.values()}
        threads = []
        for ip, port in known | set(self.manual):
            def ask(ip=ip, port=port):
                try:
                    self._saw(self.sysinfo(ip, port), ip)
                except ConnectionRefusedError:
                    # Ese equipo ya no está (p. ej. el anfitrión que se acaba de ir): olvidarlo
                    with self.lock:
                        for peer in [p for p, n in self.nodes.items() if (n["ip"], n["port"]) == (ip, port)]:
                            del self.nodes[peer]
                except (OSError, ValueError, ConnectionError, SysError):
                    pass
            t = threading.Thread(target=ask, daemon=True)
            t.start()
            threads.append(t)
        for t in threads:
            t.join(3)

    def add_address(self, text):
        addr = net.parse_addr(text)
        if addr is None:
            raise SysError(f"«{text}» no es una dirección válida.")
        self.manual.add(addr)
        return addr

    def node_list(self):
        now = time.monotonic()
        with self.lock:
            fresh = [n for n in self.nodes.values() if now - n["seen"] < NODE_SEEN_FOR]
        return sorted(fresh, key=lambda n: (n["nick"].lower(), n["ip"], n["port"]))

    def games(self):
        out = {}
        for n in self.node_list():
            g = n.get("hosting")
            if g and (g["gid"] not in out or g.get("epoch", 0) > out[g["gid"]].get("epoch", 0)):
                out[g["gid"]] = dict(g, ip=n["ip"], port=n["port"], host=n["nick"], version=n.get("version"),
                                     old=bool(n.get("old")))
        return sorted(out.values(), key=lambda g: g["name"].lower())

    def game(self, gid):
        return next((g for g in self.games() if g["gid"] == gid), None)

    # ───── Peticiones ─────
    @staticmethod
    def sysinfo(ip, port):
        sock = net.dial(ip, port, timeout=2.0)
        try:
            sock.sendall(net.encode({"t": "sysinfo"}))
            reply = net.read_frame(sock)
        finally:
            sock.close()
        if reply.get("t") != "sysinfo":
            raise SysError("respuesta inesperada")
        return reply

    def unlock(self, password, path=None):
        data = load_key_file(path)
        self.factory_x = adminkey.unseal_private(data, password)
        self.factory_pub = data["pub"]

    def unlock_game(self, game, password):
        """Clave de admin de una partida: se comprueba al usarla (el anfitrión dirá si vale)."""
        info = self.sysinfo(game["ip"], game["port"])
        salt = info.get("admin_salt")
        if not salt:
            raise SysError("Ese equipo ya no es el anfitrión de la partida.")
        x = adminkey.private_key(password, salt)
        res = self._send(game["ip"], game["port"], {"op": "gamestate", "gid": game["gid"]}, "game", x)
        if not res.get("ok"):
            raise SysError("Clave de administración incorrecta.")
        self.game_keys[game["gid"]] = x

    def can_sign_game(self, gid):
        return self.factory_x is not None or gid in self.game_keys

    def _send(self, ip, port, cmd, auth, x, timeout=30.0):
        sock = net.dial(ip, port, timeout=5.0)
        try:
            sock.sendall(net.encode({"t": "syschal"}))
            chal = net.read_frame(sock)
            if chal.get("t") == "sysres":
                return chal                      # bloqueado por demasiados fallos
            if chal.get("t") != "syschal":
                raise SysError("respuesta inesperada")
            e, s = adminkey.sign(x, adminkey.sys_message(chal["peer"], chal["nonce"], cmd))
            sock.sendall(net.encode({"t": "sysreq", "cmd": cmd, "auth": auth, "e": e, "s": s}))
            sock.settimeout(timeout)
            return net.read_frame(sock)
        finally:
            sock.close()

    def game_request(self, game, cmd):
        """Petición a una partida (al equipo que hace de anfitrión, siguiéndolo si ha cambiado)."""
        if game.get("old"):
            raise SysError(f"«{game['name']}» la lleva un equipo con la versión 1.0, que no se puede administrar "
                           "desde aquí. Actualízalo a la 1.1 (una vez a mano; después se actualiza solo).")
        cmd = dict(cmd, gid=game["gid"])
        if self.factory_x is not None:
            auth, x = "factory", self.factory_x
        elif game["gid"] in self.game_keys:
            auth, x = "game", self.game_keys[game["gid"]]
        else:
            raise SysError("Hace falta la clave de sysadmin o la de admin de esa partida.")
        ip, port = game["ip"], game["port"]
        for _ in range(3):
            try:
                res = self._send(ip, port, cmd, auth, x)
            except (OSError, ValueError, ConnectionError) as e:
                fresh = self.game(game["gid"])
                if fresh and (fresh["ip"], fresh["port"]) != (ip, port):
                    ip, port = fresh["ip"], fresh["port"]
                    continue
                raise SysError(f"No responde el anfitrión de «{game['name']}» ({e}).")
            if res.get("error") == "not_host" and res.get("leader"):
                ip, port = res["leader"]["ip"] or ip, int(res["leader"]["port"])
                continue
            return self.explain(res, game.get("host", "?")) if auth == "factory" else res
        raise SysError(f"No encuentro al anfitrión de «{game['name']}».")

    def explain(self, res, who):
        """Cambia los errores de clave por una explicación de qué hacer."""
        err = res.get("error")
        if err not in ("no_keys", "bad_signature") or self.factory_x is None:
            return res
        fp = adminkey.fingerprint(self.factory_pub) if self.factory_pub else "?"
        if err == "no_keys":
            text = (f"{who} no trae ninguna clave de sysadmin de fábrica: tiene una versión anterior a la que "
                    f"incluye la tuya.")
        else:
            text = f"{who} no acepta tu clave ({fp}): tiene una versión que no la incluye."
        text += (" Se actualizará solo la próxima vez que se abra (si ya hay publicada una versión con tu "
                 "clave), o puedes instalarla a mano con install.sh.")
        return dict(res, out=text)

    def node_request(self, node, cmd):
        if node.get("old"):
            raise SysError(f"{node['nick']} tiene la versión 1.0: hay que actualizarlo a mano una vez.")
        if self.factory_x is None:
            raise SysError("Para controlar equipos hace falta la clave de sysadmin.")
        try:
            return self.explain(self._send(node["ip"], node["port"], cmd, "factory", self.factory_x), node["nick"])
        except (OSError, ValueError, ConnectionError) as e:
            raise SysError(f"No responde {node['nick']} ({e}).")

    def admin(self, game, line):
        res = self.game_request(game, {"op": "admin", "line": line})
        return res.get("out", "")

    # ───── Acciones en toda la red ─────
    def for_all_games(self, cmd):
        out = []
        for g in self.games():
            try:
                res = self.game_request(g, cmd)
                out.append(f"«{g['name']}»: {res.get('out', 'ok')}")
            except SysError as e:
                out.append(f"«{g['name']}»: {e}")
        return "\n".join(out) or "No hay ninguna partida en la red."

    def for_all_nodes(self, cmd):
        out = []
        for n in self.node_list():
            try:
                res = self.node_request(n, cmd)
                out.append(res.get("out") or f"{n['nick']}: ok")
            except SysError as e:
                out.append(str(e))
        return "\n".join(out) or "No se ve ningún equipo en la red."
