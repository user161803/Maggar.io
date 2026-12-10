"""
Modo espectador: un equipo entra a mirar sin jugador propio, sigue al primero o a quien
elija, ve el mapa entero, y sigue mirando aunque cambie el anfitrión.

    python3 -m unittest discover linux/tests
"""
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(os.path.dirname(HERE), "maggar", "maggar.py")
sys.path.insert(0, HERE)
from test_p2p import kill_all, api, free_port, wait_for  # noqa: E402


class SpectatorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="maggar-spectator-test-")
        self.procs, self.http, self.p2p = {}, {}, {}
        self.addCleanup(kill_all, self.procs)
        for n in ("A", "B", "C"):
            self.http[n], self.p2p[n] = free_port(), free_port()
        for n in ("A", "B", "C"):
            cmd = [sys.executable, APP, "--no-window", "--stay", "--no-update", "--name", n,
                   "--data-dir", os.path.join(self.tmp, n), "--http-port", str(self.http[n]),
                   "--p2p-port", str(self.p2p[n]), "--peer", f"127.0.0.1:{self.p2p['A']}"]
            env = dict(os.environ, XDG_STATE_HOME=os.path.join(self.tmp, "state", n))
            self.procs[n] = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for n in self.http:
            wait_for(lambda n=n: api(self.http[n], type="lobby"))

    def tearDown(self):
        for p in self.procs.values():
            if p.poll() is None:
                p.kill()
            p.wait(10)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def view(self, n, **kw):
        return wait_for(lambda: (lambda r: r if r.get("players") else None)(
            api(self.http[n], type="specview", sid="s1", vw=900, vh=600, **kw)), 10)

    def test_watch_without_playing(self):
        A, B, C = self.http["A"], self.http["B"], self.http["C"]
        api(A, type="create", name="Mirar", password="", adminPassword="secreta1", ia=0, classic=3)
        gid = wait_for(lambda: api(C, type="lobby")["games"])[0]["gid"]
        for n in (B, C):
            self.assertEqual(api(n, type="enter", gid=gid, password=""), {"ok": True})
        pa = api(A, type="join", name="Ana", color="#ff0000")["id"]
        api(A, type="update", id=pa, tx=3000, ty=3000)
        self.assertIn("Mass set", api(A, type="admin", line="mass Ana 700")["out"])

        # C mira: sigue al primero (Ana), sin jugador propio
        v = self.view("C")
        self.assertEqual(v["focus"]["n"], "Ana")
        self.assertNotIn("mass", v)
        self.assertEqual(api(A, type="admin", line="list")["out"].count(" human "), 1)
        # Puede seguir a otro y ver el mapa entero
        other = next(x for x in v["lb"] if x["n"] != "Ana")
        self.assertEqual(wait_for(lambda: (lambda r: r if r.get("focus") and r["focus"]["id"] == other["id"] else None)(
            api(C, type="specview", sid="s1", follow=other["id"], vw=900, vh=600)), 10)["focus"]["n"], other["n"])
        whole = wait_for(lambda: (lambda r: r if r.get("players") and r.get("focus") is None else None)(
            api(C, type="specview", sid="s1", overview=True, vw=900, vh=600)), 10)
        self.assertGreater(len(whole["food"]), 500)                 # ve la comida de todo el mapa

        # El anfitrión se va: C sigue mirando con el nuevo anfitrión
        api(A, type="update", id=pa, tx=3000, ty=3000)
        self.procs["A"].send_signal(signal.SIGTERM)
        self.procs["A"].wait(15)
        wait_for(lambda: api(B, type="lobby")["role"] == "leader", 15)
        # (una vista que sigue a alguien solo puede venir del nuevo anfitrión: la última del
        # antiguo era del mapa entero)
        v = wait_for(lambda: (lambda r: r if r.get("focus") and r.get("host") == "B" else None)(
            api(C, type="specview", sid="s1", vw=900, vh=600)), 15)
        self.assertNotEqual(v["focus"]["n"], "Ana")      # Ana está dormida: no se la sigue


if __name__ == "__main__":
    unittest.main()
