"""
Prueba del sysadmin de la red con tres equipos en esta máquina: clave de fábrica y clave de
partida, reglas en caliente que sobreviven al relevo del anfitrión, avisos, límites por
equipo, sacar a un equipo, terminar la partida y firmas que no valen.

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
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.join(os.path.dirname(HERE), "maggar")
TMP = tempfile.mkdtemp(prefix="maggar-sysadmin-test-")
os.environ.setdefault("MAGGAR_DATA_DIR", TMP)
sys.path.insert(0, APP_DIR)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
import adminkey  # noqa: E402
import sysadmin  # noqa: E402
import sysconsole  # noqa: E402
from test_p2p import kill_all, api, free_port, wait_for  # noqa: E402


class SysadminTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = TMP
        cls.x = adminkey.new_private_key()
        keys = os.path.join(cls.tmp, "keys.txt")
        with open(keys, "w") as fh:
            fh.write(f"# prueba\n{adminkey.public_key(cls.x)}  # sysadmin de prueba\n")
        cls.procs, cls.http, cls.p2p = {}, {}, {}
        cls.addClassCleanup(kill_all, cls.procs)
        for name in ("A", "B", "C"):
            cls.p2p[name], cls.http[name] = free_port(), free_port()
            env = dict(os.environ, MAGGAR_SYSADMIN_KEYS=keys, XDG_STATE_HOME=os.path.join(cls.tmp, "state", name))
            cls.procs[name] = subprocess.Popen(
                [sys.executable, os.path.join(APP_DIR, "maggar.py"), "--no-window", "--stay", "--no-update",
                 "--name", name, "--data-dir", os.path.join(cls.tmp, name), "--p2p-port", str(cls.p2p[name]),
                 "--http-port", str(cls.http[name]), "--peer", f"127.0.0.1:{cls.p2p['A']}"],
                env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for name in cls.http:
            wait_for(lambda n=name: api(cls.http[n], type="lobby"))
        cls.peers = [("127.0.0.1", p) for p in cls.p2p.values()]

    @classmethod
    def tearDownClass(cls):
        for p in cls.procs.values():
            if p.poll() is None:
                p.terminate()
            p.wait(10)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def network(self, factory=True):
        net = sysadmin.Network(self.peers)
        if factory:
            net.factory_x = self.x
        return net

    def test_everything(self):
        A, B, C = self.http["A"], self.http["B"], self.http["C"]
        self.assertEqual(api(A, type="create", name="Sala", password="", adminPassword="secreta1",
                             ia=0, classic=1), {"ok": True})
        gid = wait_for(lambda: api(B, type="lobby")["games"])[0]["gid"]
        self.assertEqual(api(B, type="enter", gid=gid, password=""), {"ok": True})
        wait_for(lambda: api(C, type="lobby")["games"])
        self.assertEqual(api(C, type="enter", gid=gid, password=""), {"ok": True})

        net = self.network()
        g = wait_for(lambda: net.game(gid))
        self.assertEqual(len(wait_for(lambda: len(net.node_list()) == 3 and net.node_list())), 3)

        # La consola de sysadmin, como la usaría una persona
        con = sysconsole.Console(net, confirm=lambda q: True)
        self.assertIn("node <equipo|all> status", con.run_line("help"))
        self.assertIn("rule <name> <value>", con.run_line("help game"))
        self.assertIn("Sala", con.run_line("games"))
        self.assertIn("anfitrión de «Sala»", con.run_line("nodes"))
        self.assertIn("comando de partida", con.run_line("list"))
        self.assertIn("Usando «Sala»", con.run_line("use 1"))
        self.assertEqual(con.prompt(), "sysadmin [Sala]> ")
        self.assertIn("classic", con.run_line("list"))                # la lista de la partida
        self.assertIn("Speed x2", con.run_line("speed all 2"))
        self.assertIn("Game paused", con.run_line("pause 5m cenamos"))
        self.assertIn("Game resumed", con.run_line('game Sala resume'))
        self.assertIn("«Sala»: Rule start_mass = 20", con.run_line("all rule start_mass 20"))
        self.assertIn("Papel:             jugando", con.run_line("node B status"))
        self.assertIn("allow_create=no", con.run_line("node all nocreate"))
        self.assertIn("allow_create=yes", con.run_line("node all create"))
        self.assertIn("Message shown", con.run_line('game 1 notice "Hola a todos"'))
        self.assertTrue(wait_for(lambda: api(C, type="lobby")["notice"] == "📢 Hola a todos"))
        self.assertIn("Ya no hay ninguna partida", con.run_line("use"))
        self.assertIn("Comando desconocido", con.run_line("blah"))
        self.assertIn("Error: No veo ninguna partida", con.run_line("game nada list"))
        api(C, type="join", name="Carla", color="#123456")
        self.assertIn("Carla", wait_for(lambda: "Carla" in con.run_line("ranking") and con.run_line("ranking"), 10))
        con.run_line("game 1 kick Carla")       # si siguiera jugando, volvería a contar (o ya se fue sola)
        self.assertEqual(con.run_line("ranking reset").count("ranking reset"), 3)
        self.assertNotIn("Carla", con.run_line("ranking"))

        # Reglas en caliente con la clave de fábrica
        self.assertIn("speed = 900", net.admin(g, "rule speed 900"))
        state = net.game_request(g, {"op": "gamestate"})["data"]
        self.assertEqual(state["rules"]["speed"]["value"], 900)
        self.assertEqual(len(state["machines"]), 3)

        # Aviso a todos los jugadores
        net.game_request(g, {"op": "gamenotice", "text": "Cenamos en 5 minutos"})
        self.assertTrue(wait_for(lambda: "Cenamos" in api(C, type="lobby")["notice"]))   # (no el aviso anterior)

        # Límites por equipo
        b = next(n for n in net.node_list() if n["nick"] == "B")
        self.assertTrue(net.node_request(b, {"op": "policy", "allow_create": False})["ok"])
        res = api(B, type="create", name="X", adminPassword="abcd", ia=0, classic=0)
        self.assertIn("sysadmin", res.get("reason", ""))
        net.node_request(b, {"op": "policy", "allow_create": True})
        status = net.node_request(b, {"op": "status"})["data"]
        self.assertEqual(status["role"], "follower")

        # Sin clave de fábrica: la de la partida vale para la partida, no para los equipos
        guest = self.network(factory=False)
        g2 = wait_for(lambda: guest.game(gid))
        with self.assertRaises(sysadmin.SysError):
            guest.unlock_game(g2, "mala")
        guest.unlock_game(g2, "secreta1")
        self.assertIn("Sala", guest.admin(g2, "peers"))
        with self.assertRaises(sysadmin.SysError):
            guest.node_request(b, {"op": "status"})

        # Una clave de fábrica que no está en la lista no sirve
        intruder = self.network(factory=False)
        intruder.factory_x = adminkey.new_private_key()
        self.assertEqual(intruder.game_request(g, {"op": "admin", "line": "kill all"})["error"], "bad_signature")
        self.assertEqual(intruder.node_request(b, {"op": "leave"})["error"], "bad_signature")

        # El anfitrión se cae: la regla cambiada sigue en el nuevo anfitrión
        time.sleep(1.5)
        os.kill(self.procs["A"].pid, signal.SIGKILL)
        wait_for(lambda: api(B, type="lobby")["role"] == "leader")
        g = wait_for(lambda: net.game(gid) if net.game(gid) and net.game(gid)["host"] == "B" else None)
        self.assertEqual(net.game_request(g, {"op": "gamestate"})["data"]["rules"]["speed"]["value"], 900)

        # Sacar a C de la partida y terminar la partida
        c = next(n for n in net.node_list() if n["nick"] == "C")
        self.assertTrue(net.node_request(c, {"op": "leave"})["ok"])
        wait_for(lambda: api(C, type="lobby")["game"] is None)
        self.assertTrue(net.game_request(g, {"op": "endgame", "reason": "Fin"})["ok"])
        wait_for(lambda: api(B, type="lobby")["game"] is None)


if __name__ == "__main__":
    unittest.main()
