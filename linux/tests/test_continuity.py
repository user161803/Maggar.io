"""
Cerrar la app (p. ej. para actualizarla) no corta la partida, y al volver a abrirla se retoma:
reiniciar un invitado, reiniciar al anfitrión y reiniciar al único equipo de la partida.
También: el ranking histórico se comparte entre equipos y se guarda entre sesiones.

    python3 -m unittest discover linux/tests
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(os.path.dirname(HERE), "maggar", "maggar.py")
sys.path.insert(0, HERE)
from test_p2p import kill_all, api, free_port, wait_for  # noqa: E402


class ContinuityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="maggar-continuity-test-")
        self.procs, self.ports = {}, {}
        self.addCleanup(kill_all, self.procs)

    def tearDown(self):
        for p in self.procs.values():
            if p.poll() is None:
                p.kill()
            p.wait(10)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def start(self, n, peer=None):
        if n not in self.ports:
            self.ports[n] = (free_port(), free_port())
        http, p2p = self.ports[n]
        cmd = [sys.executable, APP, "--no-window", "--stay", "--no-update", "--name", n,
               "--data-dir", os.path.join(self.tmp, n), "--http-port", str(http), "--p2p-port", str(p2p)]
        if peer:
            cmd += ["--peer", f"127.0.0.1:{self.ports[peer][1]}"]
        env = dict(os.environ, XDG_STATE_HOME=os.path.join(self.tmp, "state", n))
        self.procs[n] = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        wait_for(lambda: api(http, type="lobby"))
        return http

    def stop(self, n):
        """Cerrar la app como al cerrar su ventana o al actualizarse (SIGTERM, no a lo bruto)."""
        self.procs[n].send_signal(signal.SIGTERM)
        self.procs[n].wait(15)

    CORNERS = {}

    def play(self, http, pid, seconds=0.0):
        # Cada jugador va a su rincón del mapa: si fueran al mismo punto, uno podría comerse
        # trozos del otro (p. ej. tras reventar con un virus) y la masa no sería la esperada
        tx, ty = self.CORNERS.setdefault(pid, [(1200, 1200), (4800, 4800), (1200, 4800)][len(self.CORNERS) % 3])
        end = time.time() + seconds
        res = api(http, type="update", id=pid, tx=tx, ty=ty)
        while time.time() < end:
            res = api(http, type="update", id=pid, tx=tx, ty=ty)
            time.sleep(0.1)
        return res

    def mass_of(self, http, pid):
        res = wait_for(lambda: (lambda r: r if r.get("players") else None)(api(http, type="update", id=pid)), 10)
        return res["mass"]

    def admin(self, http, line):
        return api(http, type="admin", line=line)["out"]

    def test_restart_guest_host_and_alone(self):
        A = self.start("A")
        B = self.start("B", "A")
        api(A, type="create", name="Larga", password="clave", adminPassword="secreta1", ia=0, classic=1)
        gid = wait_for(lambda: api(B, type="lobby")["games"])[0]["gid"]
        self.assertEqual(api(B, type="enter", gid=gid, password="clave"), {"ok": True})
        pa = api(A, type="join", name="Ana", color="#ff0000")["id"]
        pb = api(B, type="join", name="Bea", color="#00ff00")["id"]
        self.play(A, pa)
        self.play(B, pb, 0.5)
        self.admin(A, "mass Bea 600")
        self.admin(A, "mass Ana 400")
        self.play(B, pb, 1.5)                 # que B tenga la partida guardada

        # 1) Se reinicia el invitado (B): su jugadora espera dormida y al volver sigue con su masa
        self.stop("B")
        self.play(A, pa, 8)                   # más que los 6 s tras los que antes desaparecía
        self.assertIn("Bea", self.admin(A, "list"))
        B = self.start("B", "A")
        wait_for(lambda: api(B, type="lobby")["game"], 15)
        mine = wait_for(lambda: [m for m in api(B, type="lobby")["mine"] if m["alive"]], 10)
        self.assertEqual(mine[0]["id"], pb)
        self.assertGreaterEqual(self.mass_of(B, pb), 590)
        self.play(B, pb, 2)

        # 2) Se reinicia el anfitrión (A): B sigue la partida, Ana espera y A vuelve como invitado
        self.play(A, pa, 1.5)
        self.stop("A")
        wait_for(lambda: api(B, type="lobby")["role"] == "leader", 15)
        self.play(B, pb, 3)
        A = self.start("A", "B")
        wait_for(lambda: api(A, type="lobby")["game"], 15)
        self.assertEqual(api(A, type="lobby")["role"], "follower")
        self.assertGreaterEqual(self.mass_of(A, pa), 390)
        self.play(A, pa, 1)

        # 3) El ranking se comparte y dura: los dos equipos ven a Ana y a Bea
        for http in (A, B):
            names = wait_for(lambda h=http: (lambda r: r if {"Ana", "Bea"} <= {x["name"] for x in r} else None)(
                api(h, type="lobby")["ranking"]), 10)
            bea = next(x for x in names if x["name"] == "Bea")
            self.assertGreaterEqual(bea["best"], 600)
        self.stop("A")
        with open(os.path.join(self.tmp, "A", "ranking.json"), encoding="utf-8") as fh:
            saved = json.load(fh)
        self.assertIn("bea", saved["players"])

        # 4) El único equipo que queda (B) se reinicia: retoma la partida él solo desde lo guardado
        self.play(B, pb, 2)
        self.stop("B")
        B = self.start("B")
        wait_for(lambda: (api(B, type="lobby")["game"] or {}).get("leader"), 15)
        self.assertGreaterEqual(self.mass_of(B, pb), 590)
        self.assertEqual(api(B, type="lobby")["game"]["name"], "Larga")

        # 5) «Salir de la partida» sí se va del todo: no queda nada que retomar
        api(B, type="exitgame")
        wait_for(lambda: api(B, type="lobby")["game"] is None, 10)
        self.stop("B")
        B = self.start("B")
        time.sleep(2)
        lobby = api(B, type="lobby")
        self.assertIsNone(lobby["game"])
        self.assertIsNone(lobby["saved"])
        self.assertTrue(any(x["name"] == "Bea" for x in lobby["ranking"]))   # el ranking sí se queda


if __name__ == "__main__":
    unittest.main()
