"""
Paso de la versión 1.0.0 a la actual, como lo haría alguien de verdad:

  - instala la 1.0.0 (sacada del historial de git), la usa (IA aprendida, un veto) y la cierra;
  - instala la versión actual encima: tiene que conservar los datos, no dejar archivos viejos,
    guardar la anterior para --rollback y negarse si el juego está abierto;
  - una red mixta 1.0 / actual: jugar juntos, relevo del anfitrión en los dos sentidos y que
    el sysadmin vea las partidas 1.0 pero no intente manejarlas.

Necesita el historial de git (en GitHub Actions: fetch-depth: 0); si no está, se salta.

    python3 -m unittest discover linux/tests
"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
LINUX = os.path.dirname(HERE)
REPO = os.path.dirname(LINUX)
V1_COMMIT = "bcd4a83"
LEADER_WAIT = 8.0        # «App para Linux con P2P…»: la versión 1.0.0
TMP = tempfile.mkdtemp(prefix="maggar-upgrade-test-")
os.environ.setdefault("MAGGAR_DATA_DIR", TMP)
for path in (os.path.join(LINUX, "maggar"), HERE, REPO):
    sys.path.insert(0, path)
import sysadmin  # noqa: E402
import sysconsole  # noqa: E402
from test_p2p import kill_all, api, free_port, wait_for  # noqa: E402


def have_v1():
    try:
        subprocess.run(["git", "-C", REPO, "cat-file", "-e", V1_COMMIT + "^{commit}"], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except (OSError, subprocess.CalledProcessError):
        return False


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def version_of(app_py):
    return re.search(r'^VERSION = "([^"]+)"', read(app_py), re.M).group(1)


@unittest.skipUnless(have_v1(), "no está el historial de git con la versión 1.0.0")
class UpgradeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.v1 = os.path.join(TMP, "v1")
        os.makedirs(cls.v1)
        archive = subprocess.run(["git", "-C", REPO, "archive", V1_COMMIT], check=True, stdout=subprocess.PIPE).stdout
        subprocess.run(["tar", "-x", "-C", cls.v1], input=archive, check=True)
        # El instalador 1.0.0 no deja instalar como root (pasa en contenedores y en CI): solo para la prueba
        inst = os.path.join(cls.v1, "linux", "install.sh")
        with open(inst, encoding="utf-8") as fh:
            text = fh.read().replace('if [ "$(id -u)" = "0" ]; then', "if false; then")
        with open(inst, "w", encoding="utf-8") as fh:
            fh.write(text)
        cls.current = version_of(os.path.join(LINUX, "maggar", "maggar.py"))
        cls.procs = []
        cls.addClassCleanup(kill_all, cls.procs)

    @classmethod
    def tearDownClass(cls):
        for p in cls.procs:
            if p.poll() is None:
                p.kill()
            p.wait(10)
        shutil.rmtree(TMP, ignore_errors=True)

    def home(self, name):
        h = os.path.join(TMP, name)
        os.makedirs(h, exist_ok=True)
        return {"HOME": h, "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "XDG_DATA_HOME": os.path.join(h, "share"), "XDG_STATE_HOME": os.path.join(h, "state"),
                "MAGGAR_ALLOW_ROOT": "1", "MAGGAR_NO_UPDATE": "1"}

    def start(self, launcher_or_py, env, name, http, p2p, *extra):
        cmd = [launcher_or_py] if launcher_or_py.endswith("maggar") else [sys.executable, launcher_or_py]
        p = subprocess.Popen(cmd + ["--no-window", "--stay", "--name", name, "--http-port", str(http),
                                    "--p2p-port", str(p2p), *extra],
                             env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        wait_for(lambda: api(http, type="lobby"))
        return p

    def test_upgrade_keeps_data_and_is_clean(self):
        env = self.home("user")
        data = os.path.join(env["XDG_DATA_HOME"], "maggar")
        app = os.path.join(data, "app")
        launcher = os.path.join(env["HOME"], ".local", "bin", "maggar")
        subprocess.run(["sh", os.path.join(self.v1, "linux", "install.sh")], env=env, check=True,
                       stdout=subprocess.DEVNULL)
        self.assertEqual(version_of(os.path.join(app, "maggar.py")), "1.0.0")

        # Usar la 1.0.0: partida con bots de IA, un veto, y cerrarla (guarda la IA al salir)
        http, p2p = free_port(), free_port()
        proc = self.start(launcher, env, "v1", http, p2p)
        api(http, type="create", name="Vieja", password="", adminPassword="secreta1", ia=3, classic=0)
        self.assertIn("Banned", api(http, type="admin", line='ban "Troll" fuera')["out"])

        # Instalar encima con el juego abierto: se niega
        res = subprocess.run(["sh", os.path.join(LINUX, "install.sh")], env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, universal_newlines=True)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("está abierto", res.stdout)
        self.assertEqual(version_of(os.path.join(app, "maggar.py")), "1.0.0")

        proc.send_signal(signal.SIGTERM)
        proc.wait(15)
        brain = json.loads(read(os.path.join(data, "bots_brain.json")))
        access = json.loads(read(os.path.join(data, "access.json")))
        self.assertIn("troll", access["name_bans"])
        v1_files = set(os.listdir(app))

        # Instalar la versión actual encima
        res = subprocess.run(["sh", os.path.join(LINUX, "install.sh")], env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, universal_newlines=True)
        self.assertEqual(res.returncode, 0, res.stdout)
        self.assertIn("sustituye a la versión 1.0.0", res.stdout)
        self.assertEqual(version_of(os.path.join(app, "maggar.py")), self.current)
        expected = {"maggar.py", "node.py", "adminkey.py", "updater.py", "sysadmin.py", "sysconsole.py",
                    "sysadmin_keys.txt", "ranking.py", "server.py", "web"}
        self.assertEqual(set(os.listdir(app)) - {"__pycache__"}, expected)        # nada viejo suelto
        self.assertEqual(set(os.listdir(os.path.join(app, "web"))), {"index.html", "script.js", "styles.css", "icon.svg"})
        self.assertEqual(set(os.listdir(app + ".prev")) - {"__pycache__"}, v1_files - {"__pycache__"})
        self.assertIn("--rollback", read(launcher))
        self.assertIn('Exec="', read(os.path.join(env["XDG_DATA_HOME"], "applications", "maggar.desktop")))
        # Los datos siguen igual
        self.assertEqual(json.loads(read(os.path.join(data, "bots_brain.json"))), brain)
        self.assertEqual(json.loads(read(os.path.join(data, "access.json"))), access)
        out = subprocess.run([launcher, "--version"], env=env, stdout=subprocess.PIPE, universal_newlines=True).stdout
        self.assertIn(self.current, out)

        # La versión nueva arranca con la IA y el veto de antes
        http, p2p = free_port(), free_port()
        proc = self.start(launcher, env, "v11", http, p2p)
        api(http, type="create", name="Nueva", password="", adminPassword="secreta1", ia=2, classic=0)
        self.assertIn("troll", api(http, type="admin", line="status")["out"])
        self.assertIn("lives learned", api(http, type="admin", line="brain")["out"])
        proc.terminate()
        proc.wait(15)

        # Y se puede volver a la 1.0.0 si hiciera falta
        res = subprocess.run([launcher, "--rollback"], env=env, stdout=subprocess.PIPE, universal_newlines=True)
        self.assertEqual(res.returncode, 0)
        self.assertEqual(version_of(os.path.join(app, "maggar.py")), "1.0.0")

    def test_mixed_network(self):
        v1_py = os.path.join(self.v1, "linux", "maggar", "maggar.py")
        new_py = os.path.join(LINUX, "maggar", "maggar.py")
        ports = {n: (free_port(), free_port()) for n in ("old", "new", "new2")}
        envs = {n: dict(os.environ, XDG_STATE_HOME=os.path.join(TMP, "mixed", n)) for n in ports}
        peer = f"127.0.0.1:{ports['old'][1]}"
        procs = {}
        for n, py in (("old", v1_py), ("new", new_py), ("new2", new_py)):
            extra = ["--data-dir", os.path.join(TMP, "mixed", n), "--peer", peer]
            if n != "old":
                extra.append("--no-update")
            procs[n] = self.start(py, envs[n], n, ports[n][0], ports[n][1], *extra)
        H = {n: ports[n][0] for n in ports}

        # La 1.0 crea la partida y las nuevas se unen
        # Sin bots: la 1.0 no tiene escudo al aparecer y un bot podría comerse al jugador nuevo
        api(H["old"], type="create", name="Mixta", password="", adminPassword="secreta1", ia=0, classic=0)
        gid = wait_for(lambda: api(H["new"], type="lobby")["games"])[0]["gid"]
        self.assertEqual(api(H["new"], type="enter", gid=gid, password=""), {"ok": True})
        wait_for(lambda: api(H["new2"], type="lobby")["games"])
        self.assertEqual(api(H["new2"], type="enter", gid=gid, password=""), {"ok": True})
        pid = api(H["new"], type="join", name="Nuevo", color="#ff0000")["id"]
        self.assertIn("players", wait_for(lambda: api(H["new"], type="update", id=pid, tx=1, ty=1).get("players") and
                                          api(H["new"], type="update", id=pid, tx=1, ty=1)))
        # Su ventana sigue mandando movimientos durante toda la prueba (si no, la 1.0 lo
        # borraría a los 6 s sin señales mientras se hacen las comprobaciones del sysadmin)
        stop = threading.Event()

        def keep_playing():
            while not stop.is_set():
                try:
                    api(H["new"], type="update", id=pid, tx=1, ty=1)
                except OSError:
                    pass
                time.sleep(0.2)
        threading.Thread(target=keep_playing, daemon=True).start()
        self.addCleanup(stop.set)

        # El sysadmin ve la partida 1.0 pero no intenta manejarla
        net = sysadmin.Network([("127.0.0.1", ports[n][1]) for n in ports])
        con = sysconsole.Console(net, confirm=lambda q: True)
        self.assertIn("Mixta", wait_for(lambda: "Mixta" in con.run_line("games") and con.run_line("games")))
        self.assertIn("versión 1.0", con.run_line("game Mixta list"))
        self.assertIn("1.0", con.run_line("nodes"))

        # El anfitrión 1.0 se cae: sigue una de las nuevas, con el jugador dentro
        time.sleep(1.5)
        procs["old"].kill()
        wait_for(lambda: api(H["new"], type="lobby")["role"] == "leader", 15)
        res = wait_for(lambda: (lambda r: r if r.get("players") else None)(
            api(H["new"], type="update", id=pid, tx=1, ty=1)), 10)
        self.assertIn("players", res)

        # Ahora una partida nueva con un equipo 1.0 dentro: no se separa, y al terminarla
        # el equipo 1.0 se queda sin partida (no la resucita él solo)
        old2 = self.start(v1_py, envs["old"], "old2", free_port(), free_port(),
                          "--data-dir", os.path.join(TMP, "mixed", "old2"), "--peer", f"127.0.0.1:{ports['new'][1]}")
        old2_http = int(old2.args[old2.args.index("--http-port") + 1])
        wait_for(lambda: api(old2_http, type="lobby")["games"])
        self.assertEqual(api(old2_http, type="enter", gid=gid, password=""), {"ok": True})
        self.assertIn("Error", con.run_line("split Mixta A B @new2"))    # sin clave de sysadmin
        net.factory_x = sysadmin.adminkey.new_private_key()                  # aunque la tuviera…
        out = con.run_line("split Mixta A B @new2")
        self.assertIn("Error", out)
        net.factory_x = None
        con.ask_password = lambda prompt: "secreta1"
        self.assertIn("Puedes administrar", con.run_line("login Mixta"))
        self.assertIn("ended", con.run_line("end Mixta"))
        wait_for(lambda: api(old2_http, type="lobby")["game"] is None, 10)
        time.sleep(LEADER_WAIT)                       # tiempo de sobra para que intentara resucitarla
        self.assertIsNone(api(old2_http, type="lobby")["game"])
        self.assertEqual(api(old2_http, type="lobby")["role"], "idle")

if __name__ == "__main__":
    unittest.main()
