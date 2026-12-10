"""
Claves de sysadmin repartidas por la red: «keys add», que llegue a un equipo que estaba
apagado al jugar con los demás, «keys remove», y que nadie sin una clave válida cuele la suya.

    python3 -m unittest discover linux/tests
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.join(os.path.dirname(HERE), "maggar")
TMP = tempfile.mkdtemp(prefix="maggar-keys-test-")
os.environ.setdefault("MAGGAR_DATA_DIR", TMP)
for path in (APP_DIR, HERE, os.path.dirname(os.path.dirname(HERE))):
    sys.path.insert(0, path)
import adminkey  # noqa: E402
import sysadmin  # noqa: E402
import sysconsole  # noqa: E402
from test_p2p import kill_all, api, free_port, wait_for  # noqa: E402


class KeysTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = adminkey.new_private_key()                 # la clave «de fábrica» de la prueba
        cls.keys = os.path.join(TMP, "keys.txt")
        with open(cls.keys, "w") as fh:
            fh.write(adminkey.public_key(cls.f) + "\n")
        cls.procs, cls.http, cls.p2p = {}, {}, {}
        cls.addClassCleanup(kill_all, cls.procs)

    @classmethod
    def tearDownClass(cls):
        for p in cls.procs.values():
            if p.poll() is None:
                p.terminate()
            p.wait(10)
        shutil.rmtree(TMP, ignore_errors=True)

    def start(self, n, peer=None):
        self.p2p[n], self.http[n] = free_port(), free_port()
        env = dict(os.environ, MAGGAR_SYSADMIN_KEYS_FILE=self.keys, XDG_STATE_HOME=os.path.join(TMP, "state", n))
        cmd = [sys.executable, os.path.join(APP_DIR, "maggar.py"), "--no-window", "--stay", "--no-update",
               "--name", n, "--data-dir", os.path.join(TMP, n), "--p2p-port", str(self.p2p[n]),
               "--http-port", str(self.http[n])]
        if peer:
            cmd += ["--peer", f"127.0.0.1:{self.p2p[peer]}"]
        self.procs[n] = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        wait_for(lambda: api(self.http[n], type="lobby"))

    def console(self, x):
        net = sysadmin.Network([("127.0.0.1", p) for p in self.p2p.values()])
        net.factory_x, net.factory_pub = x, adminkey.public_key(x)
        return net, sysconsole.Console(net, confirm=lambda q: True)

    def test_keys_travel_through_the_network(self):
        self.start("A")
        self.start("B", "A")
        api(self.http["A"], type="create", name="Sala", password="", adminPassword="secreta1", ia=0, classic=1)

        n = adminkey.new_private_key()
        n_pub, n_fp = adminkey.public_key(n), adminkey.fingerprint(adminkey.public_key(n))
        line = f"{n_pub}  # sysadmin, 2026-12-03, {n_fp}"

        # Con la clave nueva aún no se puede mandar nada
        net_n, con_n = self.console(n)
        wait_for(lambda: len(net_n.node_list()) == 2)
        self.assertIn("no acepta tu clave", con_n.run_line("node A status"))
        self.assertIn("todos: añádela", con_n.run_line("keys"))

        # «keys add» desde una clave que ya vale: la aceptan al momento
        net_f, con_f = self.console(self.f)
        wait_for(lambda: len(net_f.node_list()) == 2)
        out = con_f.run_line(f"keys add {line}")
        self.assertIn(f"now accepts {n_fp}", out)
        self.assertIn("Papel", con_n.run_line("node A status"))
        self.assertIn("Rule speed = 700", con_n.run_line("game Sala rule speed 700"))

        # Un equipo que estaba apagado la recibe al unirse a una partida con los demás
        self.start("C", "A")
        net_c, con_c = self.console(n)
        wait_for(lambda: any(x["nick"] == "C" for x in net_c.node_list()))
        self.assertIn("no acepta tu clave", con_c.run_line("node C status"))
        gid = wait_for(lambda: api(self.http["C"], type="lobby")["games"])[0]["gid"]
        self.assertEqual(api(self.http["C"], type="enter", gid=gid, password=""), {"ok": True})
        wait_for(lambda: "Papel" in con_c.run_line("node C status"), 10)
        # … y la conserva aunque se reinicie
        self.procs["C"].terminate()
        self.procs["C"].wait(10)
        self.start_again("C")
        self.assertIn("Papel", con_c.run_line("node C status"))

        # Una clave «firmada» por alguien sin clave válida no entra
        intruder = adminkey.new_private_key()
        bad = adminkey.make_trust_record("add", adminkey.public_key(intruder), intruder, seq=99)
        b = next(x for x in net_f.node_list() if x["nick"] == "B")
        self.assertIn("no changes", net_f.node_request(b, {"op": "trust", "records": [bad]})["out"])

        # Retirarla: deja de valer en todos, y no se puede retirar la última
        out = con_f.run_line(f"keys remove {n_fp}")
        self.assertIn(f"no longer accepts {n_fp}", out)
        self.assertIn("no acepta tu clave", con_n.run_line("node B status"))
        f_fp = adminkey.fingerprint(adminkey.public_key(self.f))
        self.assertIn("única clave", con_f.run_line(f"keys remove {f_fp}"))
        self.assertIn(f_fp, con_f.run_line("keys"))

    def start_again(self, n):
        env = dict(os.environ, MAGGAR_SYSADMIN_KEYS_FILE=self.keys, XDG_STATE_HOME=os.path.join(TMP, "state", n))
        cmd = [sys.executable, os.path.join(APP_DIR, "maggar.py"), "--no-window", "--stay", "--no-update",
               "--name", n, "--data-dir", os.path.join(TMP, n), "--p2p-port", str(self.p2p[n]),
               "--http-port", str(self.http[n])]
        self.procs[n] = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        wait_for(lambda: api(self.http[n], type="lobby"))


if __name__ == "__main__":
    unittest.main()
