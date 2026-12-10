"""
Prueba de la partida P2P con tres equipos en esta misma máquina:
clave para entrar, comandos de admin firmados y relevo cuando el anfitrión se cae.

    python3 -m unittest discover linux/tests
"""
import json
import random
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "maggar", "maggar.py")


_given = set()


def free_port():
    """Un puerto libre FUERA del rango de puertos efímeros (32768-60999 en Linux): si no, una
    conexión saliente de otro equipo de la prueba podría quitárselo antes de que lo use."""
    while True:
        port = random.randrange(20000, 30000)
        if port in _given:
            continue
        try:
            with socket.socket() as s:
                s.bind(("127.0.0.1", port))
        except OSError:
            continue
        _given.add(port)
        return port


def kill_all(procs):
    """Apaga los equipos de una prueba (también si su arranque falló a medias)."""
    for p in (procs.values() if isinstance(procs, dict) else procs):
        if p.poll() is None:
            p.kill()
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            pass


def api(port, **payload):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api", data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=20).read())


def wait_for(fn, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            value = fn()
            if value:
                return value
        except OSError:
            pass
        time.sleep(0.2)
    raise AssertionError("se acabó el tiempo de espera")


class P2PTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="maggar-p2p-test-")
        self.procs = {}
        self.addCleanup(kill_all, self.procs)
        self.http = {}
        first = None
        for name in ("A", "B", "C"):
            p2p, http = free_port(), free_port()
            first = first or p2p
            env = dict(os.environ, XDG_STATE_HOME=os.path.join(self.tmp, "state", name))
            self.procs[name] = subprocess.Popen(
                [sys.executable, APP, "--no-window", "--stay", "--no-update", "--name", name,
                 "--data-dir", os.path.join(self.tmp, name), "--p2p-port", str(p2p), "--http-port", str(http),
                 "--peer", f"127.0.0.1:{first}"],
                env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.http[name] = http
        for name in self.http:
            wait_for(lambda n=name: api(self.http[n], type="lobby"))

    def tearDown(self):
        for p in self.procs.values():
            if p.poll() is None:
                p.terminate()
        for p in self.procs.values():
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_game_admin_and_failover(self):
        A, B, C = self.http["A"], self.http["B"], self.http["C"]
        self.assertEqual(api(A, type="create", name="Prueba", password="pizza", adminPassword="secreta1",
                             ia=0, classic=2), {"ok": True})
        game = wait_for(lambda: api(B, type="lobby")["games"])[0]
        self.assertTrue(game["pw"])
        wait_for(lambda: api(C, type="lobby")["games"])

        self.assertEqual(api(B, type="enter", gid=game["gid"], password="mala")["error"], "bad_password")
        self.assertEqual(api(B, type="enter", gid=game["gid"], password="pizza"), {"ok": True})
        self.assertEqual(api(C, type="enter", gid=game["gid"], password="pizza"), {"ok": True})

        ids = {port: api(port, type="join", name=n, color="#3b82f6")["id"] for port, n in ((A, "Ana"), (B, "Bea"), (C, "Carl"))}
        stop = threading.Event()
        errors = []

        def play(port):      # cada jugador sigue moviéndose, como haría su ventana
            while not stop.is_set():
                try:
                    res = api(port, type="update", id=ids[port], tx=3000, ty=3000, vw=900, vh=600)
                    if "error" in res and port != A:
                        errors.append(res)
                except OSError:
                    if port != A:
                        errors.append("sin respuesta")
                time.sleep(1 / 30)
        threads = [threading.Thread(target=play, args=(p,), daemon=True) for p in ids]
        for t in threads:
            t.start()
        try:
            # Admin: sin clave, bloqueado; con clave mala, rechazado; con la buena, firma y funciona
            self.assertIn("Locked", api(C, type="admin", line="list")["out"])
            self.assertEqual(api(C, type="adminLogin", password="nope")["error"], "admin")
            self.assertEqual(api(C, type="adminLogin", password="secreta1"), {"ok": True})
            self.assertIn("Carl: ", api(C, type="admin", line="mass Carl 700")["out"])
            time.sleep(1.5)                              # que llegue una copia de la partida a todos

            os.kill(self.procs["A"].pid, signal.SIGKILL)  # el anfitrión desaparece de golpe
            wait_for(lambda: api(B, type="lobby")["role"] == "leader")
            wait_for(lambda: api(C, type="lobby")["game"]["host"] == "B")
            out = api(C, type="admin", line="list")["out"]
            carl = next(line for line in out.splitlines() if " Carl " in line)
            self.assertGreaterEqual(int(carl.split()[4]), 700)   # conserva la masa
            self.assertIn("B", api(C, type="admin", line="peers")["out"])
        finally:
            stop.set()
            for t in threads:
                t.join(5)
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
