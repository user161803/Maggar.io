#!/usr/bin/env python3
"""
Maggar.io para Linux: juego en red local sin servidor central.

    maggar                    Abre el juego en una ventana
    maggar --train 60         Entrena la IA 60 minutos (sin ventana)
    maggar --update           Busca e instala ya la última versión
    maggar --help             Todas las opciones

Los datos (IA aprendida, bloqueos y registros) se guardan en ~/.local/share/maggar.
"""
import argparse
import getpass
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time

APP_DIR = os.path.dirname(os.path.abspath(__file__))
VERSION = "1.1.0"


def data_dir(override=None):
    base = override or os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "maggar")
    base = os.path.abspath(os.path.expanduser(base))
    os.makedirs(base, exist_ok=True)
    return base


def state_dir():
    base = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "maggar")
    os.makedirs(base, exist_ok=True)
    return base


def log_file():
    path = os.path.join(state_dir(), "maggar.log")
    try:
        if os.path.getsize(path) > 1_000_000:
            os.replace(path, path + ".1")
    except OSError:
        pass
    return path


def find_core():
    """server.py va junto a la app al instalarla; en el repositorio está dos carpetas más arriba."""
    for d in (APP_DIR, os.path.dirname(os.path.dirname(APP_DIR))):
        if os.path.isfile(os.path.join(d, "server.py")):
            if d not in sys.path:
                sys.path.insert(0, d)
            return
    sys.exit("No encuentro server.py. Reinstala Maggar.io con install.sh.")


BROWSERS_APP_MODE = ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
                     "brave-browser", "microsoft-edge", "vivaldi"]


def open_window(url):
    """Abre el juego en una ventana propia si hay un navegador tipo Chrome; si no, en el navegador por defecto."""
    env = dict(os.environ)
    for name in BROWSERS_APP_MODE:
        exe = shutil.which(name)
        if exe:
            try:
                subprocess.Popen([exe, f"--app={url}", "--new-window", "--window-size=1280,800"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True, env=env)
                return name
            except OSError:
                continue
    for cmd in (["firefox", "--new-window", url], ["xdg-open", url], ["gio", "open", url]):
        if shutil.which(cmd[0]):
            try:
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True, env=env)
                return cmd[0]
            except OSError:
                continue
    return None


def console(node):
    """Comandos de administración en la terminal (si se arrancó desde una)."""
    print('Escribe "login" para desbloquear los comandos de administración y "help" para verlos.')
    while not node.stopping:
        try:
            line = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            return
        if not line:
            continue
        word = line.split()[0].lower()
        if word == "login":
            try:
                node.admin_login(getpass.getpass("Clave de administración: "))
                print("Comandos de administración desbloqueados.")
            except ValueError as e:
                print(e)
            except (EOFError, KeyboardInterrupt):
                print()
            continue
        if word == "logout":
            node.admin_logout()
            print("Comandos de administración bloqueados.")
            continue
        if word in ("quit", "exit"):
            node.shutdown()
            return
        print(node.admin_run(line))


def already_running(port):
    """Si ya hay un Maggar.io abierto en este equipo, devuelve su dirección."""
    import json
    import urllib.request
    url = f"http://127.0.0.1:{port}/"
    try:
        req = urllib.request.Request(url + "api", data=b'{"type":"app"}',
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=1.0) as res:
            if json.loads(res.read()).get("app") == "maggar":
                return url
    except (OSError, ValueError):
        pass
    return None


def make_updater():
    import updater
    return updater.Updater(VERSION, APP_DIR, os.environ["MAGGAR_DATA_DIR"], state_dir(),
                           log=lambda text: print(time.strftime("%H:%M:%S"), text, flush=True))


def restart(extra):
    """Vuelve a arrancar el programa (ya con la versión nueva, si se acaba de instalar)."""
    argv = [a for a in sys.argv[1:] if a not in ("--after-update", "--keep-window")]
    sys.stdout.flush()
    os.execv(sys.executable, [sys.executable, os.path.join(APP_DIR, "maggar.py")] + argv + extra)


def update_command(args):
    """maggar --update / --check-update / --auto-update."""
    upd = make_updater()
    if args.auto_update is not None:
        upd.set_enabled(args.auto_update == "on")
        print("Actualizaciones automáticas " + ("activadas." if args.auto_update == "on" else
              "desactivadas. Puedes actualizar a mano con: maggar --update"))
        return
    import updater
    print(f"Versión instalada: {VERSION}")
    try:
        rel = upd.check(timeout=15)
    except (updater.UpdateError, OSError, ValueError) as e:
        sys.exit(f"No se ha podido consultar GitHub: {e}")
    if rel is None:
        latest = upd.state().get("latest")
        skipped = upd.skipped()
        if skipped and latest == updater.fmt(skipped):
            print(f"La última versión publicada es la {latest}, que quitaste con --rollback.")
        else:
            print("Ya tienes la última versión.")
        return
    print(f"Hay una versión nueva: {updater.fmt(rel['version'])}")
    if args.check_update:
        return
    if not upd.managed():
        sys.exit("Esta copia no se instaló con install.sh (¿es el repositorio?). Actualízala con git pull.")
    if already_running(args.http_port):
        sys.exit("Cierra Maggar.io antes de actualizar (o pulsa «Reiniciar y actualizar» en su ventana).")
    try:
        upd.download(rel)
    except (updater.UpdateError, OSError) as e:
        sys.exit(f"No se ha podido descargar: {e}")
    staged = upd.staged()
    if staged is None or not upd.apply(staged):
        sys.exit("No se ha podido instalar. La versión anterior sigue funcionando; mira el registro.")
    print("Listo.")


def run_app(args):
    if not args.no_window and not args.new_instance and not args.keep_window:
        url = already_running(args.http_port)
        if url:
            print(f"Maggar.io ya está abierto; abro otra ventana: {url}")
            open_window(url)
            return
    upd = make_updater()
    if not args.after_update and not args.no_update:
        if upd.at_startup():
            restart(["--after-update"])
    import node as nodemod
    nick = (args.name or os.environ.get("USER") or socket.gethostname() or "Equipo").strip()
    if args.name is None:
        nick = f"{nick}@{socket.gethostname()}"
    peers = []
    for text in args.peer or []:
        addr = nodemod.parse_addr(text)
        if addr is None:
            sys.exit(f"--peer {text}: no es una dirección válida.")
        peers.append(addr)
    try:
        node = nodemod.Node(nick, p2p_port=args.p2p_port, http_port=args.http_port, peers=peers,
                            version=VERSION, updater=upd)
    except OSError as e:
        sys.exit(str(e))

    print(f"Maggar.io {VERSION} en marcha.")
    print(f"  Ventana del juego:  {node.url}")
    print(f"  Este equipo en la red:  {nodemod.lan_ip()}:{node.p2p_port}  (los demás pueden «conectar por IP» con esto)")
    print(f"  Datos: {os.environ['MAGGAR_DATA_DIR']}")

    if not args.no_update:
        upd.start_background()
    if not args.no_window and not args.keep_window:
        if open_window(node.url) is None:
            print(f"No he encontrado un navegador. Abre {node.url} a mano.")

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    if sys.stdin is not None and sys.stdin.isatty():
        threading.Thread(target=console, args=(node,), daemon=True).start()

    # El programa se cierra solo cuando se cierra la ventana del juego.
    auto_exit = (not args.no_window or args.keep_window) and not args.stay
    started = time.monotonic()
    try:
        while not stop.is_set() and not node.stopping:
            stop.wait(0.5)
            if node.restart_requested:
                break
            if auto_exit:
                now = time.monotonic()
                closed = node.ui_closing > node.ui_seen and now - node.ui_closing > 3
                idle = now - (node.ui_seen or started)
                if closed or idle > (90 if not node.ui_seen else 20):
                    print("La ventana del juego se ha cerrado; salgo.")
                    break
    except KeyboardInterrupt:
        pass
    node.shutdown()
    if node.restart_requested:
        # «Reiniciar y actualizar» desde la ventana: instalar y volver a arrancar en la misma ventana
        staged = upd.staged()
        if staged is not None:
            upd.apply(staged)
        node.http.server_close()
        restart(["--after-update", "--keep-window"])
    print("Hasta pronto.")


def main():
    parser = argparse.ArgumentParser(prog="maggar", description="Maggar.io: juego de células en red local, sin servidor central.")
    parser.add_argument("--name", metavar="NOMBRE", help="cómo se ve este equipo en la red (por defecto usuario@equipo)")
    parser.add_argument("--peer", action="append", metavar="IP[:PUERTO]",
                        help="buscar partidas también en esta dirección (si la red bloquea los anuncios)")
    parser.add_argument("--p2p-port", type=int, default=47777, metavar="PUERTO", help="puerto TCP entre equipos (47777)")
    parser.add_argument("--http-port", type=int, default=47780, metavar="PUERTO", help="puerto local de la ventana (47780)")
    parser.add_argument("--no-window", action="store_true", help="no abrir la ventana (ábrela tú con la dirección que se muestra)")
    parser.add_argument("--stay", action="store_true", help="no cerrar el programa al cerrar la ventana")
    parser.add_argument("--new-instance", action="store_true", help="abrir otro programa aunque ya haya uno abierto")
    parser.add_argument("--data-dir", metavar="CARPETA", help="dónde guardar la IA y los bloqueos")
    parser.add_argument("--train", nargs="?", type=float, const=0.0, metavar="MINUTOS",
                        help="entrenar la IA sin ventana; sin minutos, hasta Ctrl+C")
    parser.add_argument("--workers", type=int, default=1, metavar="N", help="núcleos para entrenar")
    parser.add_argument("--update", action="store_true", help="buscar e instalar ya la última versión")
    parser.add_argument("--check-update", action="store_true", help="solo mirar si hay una versión nueva")
    parser.add_argument("--auto-update", choices=["on", "off"], help="activar o desactivar las actualizaciones automáticas")
    parser.add_argument("--no-update", action="store_true", help="no buscar actualizaciones esta vez")
    parser.add_argument("--after-update", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--keep-window", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--version", action="version", version=f"maggar {VERSION}")
    args = parser.parse_args()

    os.environ["MAGGAR_DATA_DIR"] = data_dir(args.data_dir)
    interactive = args.update or args.check_update or args.auto_update
    if not interactive and (sys.stdout is None or not sys.stdout.isatty()):
        # Lanzado desde el menú de aplicaciones: lo que se escribiría en la terminal va a un registro.
        out = open(log_file(), "a", buffering=1, encoding="utf-8")
        sys.stdout = sys.stderr = out
    find_core()
    sys.path.insert(0, APP_DIR)

    if args.update or args.check_update or args.auto_update:
        update_command(args)
        return
    if args.train is not None:
        import server
        minutes = args.train or None
        if args.workers > 1:
            server.train_parallel(minutes, args.workers)
        else:
            server.train(minutes)
        return
    run_app(args)


if __name__ == "__main__":
    main()
