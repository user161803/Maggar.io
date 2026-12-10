"""
Prueba de principio a fin de las actualizaciones automáticas, sin tocar GitHub:

  - instala la versión actual en una carpeta personal falsa;
  - fabrica un paquete «más nuevo» con build.sh y lo sirve desde un servidor local
    que imita la API de releases de GitHub;
  - comprueba maggar --update, el reinicio con actualización al abrir, --rollback,
    que se rechaza un paquete con la suma SHA-256 mal y que no se descomprimen rutas peligrosas.

    python3 -m unittest discover linux/tests
"""
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

LINUX = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(LINUX)
sys.path.insert(0, os.path.join(LINUX, "maggar"))
import updater  # noqa: E402



def read(path, mode="r"):
    with open(path, mode, **({} if "b" in mode else {"encoding": "utf-8"})) as fh:
        return fh.read()


CURRENT = re.search(r'^VERSION = "([^"]+)"', read(os.path.join(LINUX, "maggar", "maggar.py")), re.M).group(1)


def bump(version):
    a, b, c = updater.parse_version(version)
    return f"{a}.{b}.{c + 1}"


sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_p2p import free_port  # noqa: E402  (fuera del rango de puertos efímeros)


def installed_version(env):
    app = os.path.join(env["XDG_DATA_HOME"], "maggar", "app", "maggar.py")
    return re.search(r'^VERSION = "([^"]+)"', read(app), re.M).group(1)


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class UpdaterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="maggar-update-test-")
        home = os.path.join(cls.tmp, "home")
        os.makedirs(home)
        cls.env = {
            "HOME": home, "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "XDG_DATA_HOME": os.path.join(home, "share"), "XDG_STATE_HOME": os.path.join(home, "state"),
            "MAGGAR_ALLOW_ROOT": "1",
        }
        cls.new = bump(CURRENT)

        # Paquete «nuevo»: la misma app con la versión subida
        src = os.path.join(cls.tmp, "src")
        shutil.copytree(LINUX, os.path.join(src, "linux"), ignore=shutil.ignore_patterns("dist", "__pycache__", "tests"))
        shutil.copy(os.path.join(REPO, "server.py"), src)
        app_py = os.path.join(src, "linux", "maggar", "maggar.py")
        text = read(app_py).replace(f'VERSION = "{CURRENT}"', f'VERSION = "{cls.new}"')
        with open(app_py, "w", encoding="utf-8") as fh:
            fh.write(text)
        subprocess.run(["sh", os.path.join(src, "linux", "build.sh")], check=True, stdout=subprocess.DEVNULL)
        # Imita las descargas de GitHub: releases/latest/download/SHA256SUMS y
        # releases/download/vX.Y.Z/<paquete>
        cls.www = os.path.join(cls.tmp, "www")
        cls.latest = os.path.join(cls.www, "releases", "latest", "download")
        cls.assets = os.path.join(cls.www, "releases", "download", f"v{cls.new}")
        os.makedirs(cls.latest)
        os.makedirs(cls.assets)
        cls.pkg = f"maggar-linux-{cls.new}.tar.gz"
        shutil.copy(os.path.join(src, "linux", "dist", cls.pkg), cls.assets)

        port = free_port()
        cls.server = ThreadingHTTPServer(("127.0.0.1", port), lambda *a, **k: Quiet(*a, directory=cls.www, **k))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{port}"
        cls.env["MAGGAR_UPDATE_BASE"] = f"{base}/releases"
        cls.write_release(good_sum=True)

    @classmethod
    def write_release(cls, good_sum):
        digest = hashlib.sha256(read(os.path.join(cls.assets, cls.pkg), "rb")).hexdigest()
        if not good_sum:
            digest = "0" * 64
        for folder in (cls.latest, cls.assets):
            with open(os.path.join(folder, "SHA256SUMS"), "w") as fh:
                fh.write(f"{digest}  {cls.pkg}\n")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def install_current(self):
        data = os.path.join(self.env["XDG_DATA_HOME"], "maggar")
        for d in ("app", "app.prev", "updates"):
            shutil.rmtree(os.path.join(data, d), ignore_errors=True)
        for f in (os.path.join(data, "skip-version"), os.path.join(self.env["XDG_STATE_HOME"], "maggar", "update.json")):
            if os.path.exists(f):
                os.remove(f)
        subprocess.run(["sh", os.path.join(LINUX, "install.sh")], env=self.env, check=True, stdout=subprocess.DEVNULL)
        self.assertEqual(installed_version(self.env), CURRENT)

    def maggar(self, *args):
        launcher = os.path.join(self.env["HOME"], ".local", "bin", "maggar")
        return subprocess.run([launcher, *args], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              universal_newlines=True, timeout=120)

    def test_update_command_and_rollback(self):
        self.install_current()
        out = self.maggar("--check-update").stdout
        self.assertIn(f"Hay una versión nueva: {self.new}", out)
        self.assertEqual(installed_version(self.env), CURRENT)

        res = self.maggar("--update")
        self.assertEqual(res.returncode, 0, res.stdout)
        self.assertEqual(installed_version(self.env), self.new)

        res = self.maggar("--rollback")
        self.assertEqual(res.returncode, 0, res.stdout)
        self.assertEqual(installed_version(self.env), CURRENT)
        out = self.maggar("--update").stdout
        self.assertIn("--rollback", out)                       # la versión quitada no se reinstala
        self.assertEqual(installed_version(self.env), CURRENT)

    def test_bad_checksum_is_rejected(self):
        self.install_current()
        self.write_release(good_sum=False)
        try:
            res = self.maggar("--update")
        finally:
            self.write_release(good_sum=True)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("SHA-256", res.stdout)
        self.assertEqual(installed_version(self.env), CURRENT)

    def test_update_on_start_restarts_new_version(self):
        self.install_current()
        http_port = free_port()
        launcher = os.path.join(self.env["HOME"], ".local", "bin", "maggar")
        proc = subprocess.Popen([launcher, "--no-window", "--stay", "--name", "t", "--http-port", str(http_port),
                                 "--p2p-port", str(free_port())], env=self.env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            version = None
            deadline = time.time() + 30
            while time.time() < deadline and version != self.new:
                time.sleep(0.5)
                try:
                    req = urllib.request.Request(f"http://127.0.0.1:{http_port}/api", data=b'{"type":"lobby"}',
                                                 headers={"Content-Type": "application/json"})
                    version = json.loads(urllib.request.urlopen(req, timeout=2).read()).get("version")
                except OSError:
                    pass
            self.assertEqual(version, self.new)
            self.assertEqual(installed_version(self.env), self.new)
            self.assertEqual(proc.poll(), None)                # sigue en marcha tras reiniciarse
        finally:
            proc.terminate()
            proc.wait(10)

    def test_unsafe_archive_is_rejected(self):
        bad = os.path.join(self.tmp, "bad.tar.gz")
        with tarfile.open(bad, "w:gz") as tf:
            data = b"echo hola"
            info = tarfile.TarInfo("../../fuera.sh")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        dest = os.path.join(self.tmp, "extract")
        os.makedirs(dest, exist_ok=True)
        with self.assertRaises(updater.UpdateError):
            updater.safe_extract(bad, dest)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "fuera.sh")))

    def test_only_https_or_localhost(self):
        with self.assertRaises(updater.UpdateError):
            updater._check_url("http://192.168.1.5/releases/latest/download/SHA256SUMS")
        updater._check_url("https://api.github.com/repos/x/y/releases/latest")


if __name__ == "__main__":
    unittest.main()
