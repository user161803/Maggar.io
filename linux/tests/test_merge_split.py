"""
Juntar y separar partidas con cuatro equipos y sus jugadores moviéndose sin parar:
la masa se conserva y nadie se queda fuera.

    python3 -m unittest discover linux/tests
"""
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.join(os.path.dirname(HERE), "maggar")
TMP = tempfile.mkdtemp(prefix="maggar-merge-test-")
os.environ.setdefault("MAGGAR_DATA_DIR", TMP)
for path in (APP_DIR, HERE, os.path.dirname(os.path.dirname(HERE))):
    sys.path.insert(0, path)
import adminkey  # noqa: E402
import sysadmin  # noqa: E402
import sysconsole  # noqa: E402
from test_p2p import kill_all, api, free_port, wait_for  # noqa: E402

NAMES = {"A": "Ana", "B": "Bea", "C": "Carl", "D": "Dani"}


class MergeSplitTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.x = adminkey.new_private_key()
        keys = os.path.join(TMP, "keys.txt")
        with open(keys, "w") as fh:
            fh.write(adminkey.public_key(cls.x) + "\n")
        cls.procs, cls.http, cls.p2p = {}, {}, {}
        cls.addClassCleanup(kill_all, cls.procs)
        for n in NAMES:
            cls.p2p[n], cls.http[n] = free_port(), free_port()
        for n in NAMES:
            env = dict(os.environ, MAGGAR_SYSADMIN_KEYS=keys, XDG_STATE_HOME=os.path.join(TMP, "state", n))
            cls.procs[n] = subprocess.Popen(
                [sys.executable, os.path.join(APP_DIR, "maggar.py"), "--no-window", "--stay", "--no-update",
                 "--name", n, "--data-dir", os.path.join(TMP, n), "--p2p-port", str(cls.p2p[n]),
                 "--http-port", str(cls.http[n])] + sum((["--peer", f"127.0.0.1:{cls.p2p[m]}"] for m in "AC"), []),
                env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for n in NAMES:
            wait_for(lambda n=n: api(cls.http[n], type="lobby"))

    @classmethod
    def tearDownClass(cls):
        for p in cls.procs.values():
            if p.poll() is None:
                p.terminate()
            p.wait(10)
        shutil.rmtree(TMP, ignore_errors=True)

    def lobby(self, n):
        return api(self.http[n], type="lobby")

    def game_of(self, n):
        g = self.lobby(n)["game"]
        return (g["name"], g["host"]) if g else None

    def test_merge_and_split(self):
        H = self.http
        api(H["A"], type="create", name="Leo", password="uno", adminPassword="secreta1", ia=0, classic=1)
        api(H["C"], type="create", name="David", password="dos", adminPassword="secreta2", ia=0, classic=2)
        games = wait_for(lambda: len(self.lobby("B")["games"]) == 2 and self.lobby("B")["games"])
        gid = {g["name"]: g["gid"] for g in games}
        self.assertEqual(api(H["B"], type="enter", gid=gid["Leo"], password="uno"), {"ok": True})
        self.assertEqual(api(H["D"], type="enter", gid=gid["David"], password="dos"), {"ok": True})

        ids = {n: api(H[n], type="join", name=NAMES[n], color="#3b82f6")["id"] for n in NAMES}
        stop = threading.Event()
        errors = []

        def play(n):        # cada ventana sigue pidiendo su estado, como en el juego de verdad
            while not stop.is_set():
                try:
                    res = api(H[n], type="update", id=ids[n], tx=3000, ty=3000 + 400 * "ABCD".index(n), vw=900, vh=600)
                    if res.get("id"):
                        ids[n] = res["id"]
                    if "error" in res:
                        errors.append((n, res))
                except OSError as e:
                    errors.append((n, str(e)))
                time.sleep(1 / 20)
        threads = [threading.Thread(target=play, args=(n,), daemon=True) for n in NAMES]
        for t in threads:
            t.start()

        net = sysadmin.Network([("127.0.0.1", self.p2p[n]) for n in NAMES])
        net.factory_x = self.x
        con = sysconsole.Console(net, confirm=lambda q: True)
        wait_for(lambda: len(net.games()) == 2 and len(net.node_list()) == 4)
        try:
            self.assertIn("Mass set", con.run_line("game David mass Carl 600"))

            # Juntar: los de «David» pasan a «Leo», que se renombra
            out = con.run_line('merge Leo David "Leo y David"')
            self.assertIn("merged", out)
            for n in NAMES:
                wait_for(lambda n=n: self.game_of(n) == ("Leo y David", "A"), 15)
            self.assertEqual(len(wait_for(lambda: len(net.games()) == 1 and net.games())), 1)
            listing = con.run_line('game "Leo y David" list')
            for name in NAMES.values():
                self.assertIn(name, listing)
            carl = next(line for line in listing.splitlines() if " Carl " in line)
            self.assertGreaterEqual(int(carl.split()[4]), 600)      # conserva la masa

            # «split ana» dentro de una partida sigue siendo el comando del juego
            con.run_line('use "Leo y David"')
            self.assertIn("Split", con.run_line("split all"))     # (alguno estará vivo: los bots reaparecen)
            con.run_line("use")

            # Separar llevándose al anfitrión (A): la original sigue con B como anfitrión
            out = con.run_line('split "Leo y David" Uno Dos Ana Carl')
            self.assertIn("Split into «Uno»", out)
            for n, expected in (("A", ("Dos", "A")), ("C", ("Dos", "A")), ("B", ("Uno", "B")), ("D", ("Uno", "B"))):
                wait_for(lambda n=n, e=expected: self.game_of(n) == e, 15)
            dos = con.run_line("game Dos list")
            self.assertIn("Ana", dos)
            self.assertIn("Carl", dos)
            self.assertNotIn("Bea", dos)
            self.assertIn("Bea", con.run_line("game Uno list"))
            carl = next(line for line in dos.splitlines() if " Carl " in line)
            self.assertGreaterEqual(int(carl.split()[4]), 600)

            # Separar sin el anfitrión: D crea la nueva y B sigue en la original
            out = con.run_line("split Uno Uno-a Uno-b @D")
            self.assertIn("host D", out)
            wait_for(lambda: self.game_of("D") == ("Uno-b", "D"), 15)
            wait_for(lambda: self.game_of("B") == ("Uno-a", "B"), 15)
            self.assertIn("Dani", con.run_line("game Uno-b list"))
            self.assertEqual(len(wait_for(lambda: len(net.games()) == 3 and net.games())), 3)

            # Errores claros
            self.assertIn("Error", con.run_line("split Dos X Y Nadie"))
            self.assertIn("Todos los equipos", con.run_line("split Uno-b X Y Dani"))
            time.sleep(1.0)
        finally:
            stop.set()
            for t in threads:
                t.join(5)
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
