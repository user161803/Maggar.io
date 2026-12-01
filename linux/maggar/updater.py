"""
Actualizaciones automáticas de la app de Linux.

Las versiones se publican como «releases» del repositorio de GitHub (las crea el workflow
.github/workflows/release.yml al subir una etiqueta vX.Y.Z). Cada una lleva el paquete
maggar-linux-X.Y.Z.tar.gz y un archivo SHA256SUMS.

  1. Al abrir la app (y luego cada pocas horas mientras está abierta) se pregunta a GitHub
     cuál es la última versión publicada.
  2. Si es más nueva, se descarga, se comprueba su SHA-256 y se guarda en
     ~/.local/share/maggar/updates.
  3. Se instala al abrir la app, o al momento con el botón «Reiniciar y actualizar»: se
     guarda una copia de la versión actual (app.prev) y se ejecuta el install.sh del
     paquete nuevo. Si falla, se deja la versión anterior.

Las actualizaciones solo vienen de GitHub por HTTPS, nunca de otros equipos de la partida.
`maggar --rollback` vuelve a la versión anterior y no vuelve a instalar la que falló.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

REPO = "user161803/Maggar.io"
RELEASES_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
CHECK_EVERY = 6 * 3600          # como mucho, una consulta a GitHub cada 6 horas
BACKGROUND_TICK = 600
MAX_PACKAGE = 20 << 20
MAX_MEMBERS = 300
USER_AGENT = "maggar-updater"


def parse_version(text):
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", (text or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None


def fmt(v):
    return ".".join(str(x) for x in v)


class UpdateError(Exception):
    pass


class NoReleases(UpdateError):
    """GitHub no tiene todavía ninguna versión publicada (responde 404)."""


def _check_url(url):
    """Solo HTTPS (o HTTP a esta misma máquina, para las pruebas)."""
    p = urllib.parse.urlparse(url)
    if p.scheme == "https" or (p.scheme == "http" and p.hostname in ("127.0.0.1", "localhost")):
        return
    raise UpdateError(f"dirección no permitida: {url}")


def _get(url, limit, timeout):
    _check_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/octet-stream, application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as res:
        _check_url(res.geturl())                       # también después de las redirecciones
        data = res.read(limit + 1)
    if len(data) > limit:
        raise UpdateError("la descarga es demasiado grande")
    return data


def safe_extract(tar_path, dest):
    """Descomprime solo archivos y carpetas normales, sin rutas que se salgan de dest."""
    with tarfile.open(tar_path, "r:gz") as tf:
        members = tf.getmembers()
        if len(members) > MAX_MEMBERS:
            raise UpdateError("el paquete tiene demasiados archivos")
        total = 0
        for m in members:
            parts = m.name.split("/")
            if m.name.startswith("/") or ".." in parts or not (m.isfile() or m.isdir()):
                raise UpdateError(f"el paquete contiene una ruta no permitida: {m.name}")
            total += m.size
        if total > 4 * MAX_PACKAGE:
            raise UpdateError("el paquete descomprimido es demasiado grande")
        for m in members:
            target = os.path.join(dest, *[p for p in m.name.split("/") if p and p != "."])
            if m.isdir():
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with tf.extractfile(m) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
            os.chmod(target, 0o755 if m.mode & 0o111 else 0o644)


def _read_version(app_py):
    try:
        with open(app_py, encoding="utf-8") as fh:
            m = re.search(r'^VERSION = "([^"]+)"', fh.read(), re.M)
    except OSError:
        return None
    return parse_version(m.group(1)) if m else None


class Updater:
    def __init__(self, version, app_dir, data_dir, state_dir, log=print):
        self.current = parse_version(version)
        self.app_dir = os.path.realpath(app_dir)
        self.data_dir = data_dir
        self.updates_dir = os.path.join(data_dir, "updates")
        self.state_file = os.path.join(state_dir, "update.json")
        self.settings_file = os.path.join(data_dir, "settings.json")
        self.url = os.environ.get("MAGGAR_UPDATE_URL") or RELEASES_URL
        self.log = log
        self.lock = threading.Lock()
        self.status = {"state": "idle"}       # idle | checking | downloading | ready | uptodate | error | off

    # ───── ¿Se puede actualizar sola? ─────
    def managed(self):
        """Solo se actualiza la copia que instaló install.sh, no una copia del repositorio."""
        data_home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
        return self.app_dir == os.path.realpath(os.path.join(data_home, "maggar", "app"))

    def enabled(self):
        if os.environ.get("MAGGAR_NO_UPDATE") == "1":
            return False
        return self._load(self.settings_file).get("auto_update", True)

    def set_enabled(self, on):
        settings = self._load(self.settings_file)
        settings["auto_update"] = bool(on)
        self._save(self.settings_file, settings)

    # ───── Estado guardado ─────
    @staticmethod
    def _load(path):
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    @staticmethod
    def _save(path, data):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        os.replace(tmp, path)

    def state(self):
        return self._load(self.state_file)

    def _update_state(self, **changes):
        st = self.state()
        st.update(changes)
        self._save(self.state_file, st)

    def due(self):
        return time.time() - float(self.state().get("last_check", 0)) >= CHECK_EVERY

    def skipped(self):
        """Versión que se quitó con --rollback: no se vuelve a instalar."""
        try:
            with open(os.path.join(self.data_dir, "skip-version"), encoding="utf-8") as fh:
                return parse_version(fh.read())
        except OSError:
            return None

    # ───── Consultar y descargar ─────
    def check(self, timeout=10):
        """Devuelve la versión publicada más nueva que la instalada, o None."""
        with self.lock:
            self.status = {"state": "checking"}
        try:
            rel = json.loads(_get(self.url, 1 << 20, timeout).decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                with self.lock:
                    self.status = {"state": "uptodate"}
                raise NoReleases("todavía no hay ninguna versión publicada en GitHub")
            raise UpdateError(f"GitHub respondió con un error ({e.code})")
        finally:
            self._update_state(last_check=time.time())
        version = parse_version(rel.get("tag_name"))
        if version is None:
            raise UpdateError(f"etiqueta de versión no válida: {rel.get('tag_name')!r}")
        self._update_state(latest=fmt(version))
        if version <= self.current or version == self.skipped():
            with self.lock:
                self.status = {"state": "uptodate", "latest": fmt(version)}
            return None
        name = f"maggar-linux-{fmt(version)}.tar.gz"
        assets = {a.get("name"): a.get("browser_download_url") for a in rel.get("assets") or []}
        if name not in assets or "SHA256SUMS" not in assets:
            raise UpdateError(f"la versión {fmt(version)} no tiene el paquete o SHA256SUMS")
        return {"version": version, "name": name, "url": assets[name], "sums": assets["SHA256SUMS"],
                "notes": str(rel.get("body") or "")[:4000]}

    def download(self, rel, timeout=60):
        """Descarga el paquete, comprueba su SHA-256 y lo deja preparado para instalar."""
        with self.lock:
            self.status = {"state": "downloading", "version": fmt(rel["version"])}
        sums = _get(rel["sums"], 64 << 10, timeout).decode("utf-8", "replace")
        expected = None
        for line in sums.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1].lstrip("*") == rel["name"]:
                expected = parts[0].lower()
        if not expected or not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise UpdateError("SHA256SUMS no tiene la suma del paquete")
        data = _get(rel["url"], MAX_PACKAGE, timeout)
        if hashlib.sha256(data).hexdigest() != expected:
            raise UpdateError("la suma SHA-256 del paquete no coincide; se descarta")
        os.makedirs(self.updates_dir, exist_ok=True)
        path = os.path.join(self.updates_dir, rel["name"])
        with open(path + ".part", "wb") as fh:
            fh.write(data)
        os.replace(path + ".part", path)
        for old in os.listdir(self.updates_dir):          # paquetes anteriores ya no hacen falta
            if old != rel["name"] and old.endswith(".tar.gz"):
                try:
                    os.remove(os.path.join(self.updates_dir, old))
                except OSError:
                    pass
        self._update_state(staged={"version": fmt(rel["version"]), "path": path, "sha256": expected},
                           error=None)
        with self.lock:
            self.status = {"state": "ready", "version": fmt(rel["version"])}
        self.log(f"Versión {fmt(rel['version'])} descargada; se instalará al reiniciar Maggar.io.")
        return path

    def staged(self):
        """Paquete ya descargado y comprobado, si es más nuevo que lo instalado."""
        st = self.state().get("staged")
        if not isinstance(st, dict):
            return None
        version = parse_version(st.get("version"))
        path = st.get("path", "")
        if version is None or version <= self.current or version == self.skipped() \
                or os.path.dirname(os.path.realpath(path)) != os.path.realpath(self.updates_dir):
            return None
        try:
            with open(path, "rb") as fh:
                if hashlib.sha256(fh.read()).hexdigest() != st.get("sha256"):
                    return None
        except OSError:
            return None
        return dict(st, version=version)

    # ───── Instalar ─────
    def apply(self, staged):
        """Instala el paquete preparado. Devuelve True si ha ido bien."""
        version = staged["version"]
        work = tempfile.mkdtemp(prefix="install-", dir=self.updates_dir)
        prev = self.app_dir + ".prev"
        try:
            safe_extract(staged["path"], work)
            root = os.path.join(work, f"maggar-linux-{fmt(version)}")
            installer = os.path.join(root, "install.sh")
            if not os.path.isfile(installer):
                raise UpdateError("el paquete no tiene install.sh")
            if _read_version(os.path.join(root, "maggar", "maggar.py")) != version:
                raise UpdateError("la versión de dentro del paquete no coincide")
            shutil.rmtree(prev, ignore_errors=True)
            shutil.copytree(self.app_dir, prev, symlinks=True)       # install.sh también la deja en app.prev
            env = dict(os.environ, MAGGAR_UPDATING="1")
            res = subprocess.run(["sh", installer], cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 universal_newlines=True, timeout=120, env=env)
            if res.returncode != 0:
                raise UpdateError(f"install.sh terminó con error:\n{res.stdout.strip()}")
            if _read_version(os.path.join(self.app_dir, "maggar.py")) != version:
                raise UpdateError("después de instalar, la versión no es la esperada")
        except (UpdateError, OSError, tarfile.TarError, subprocess.SubprocessError) as e:
            self.log(f"No se pudo instalar la versión {fmt(version)}: {e}")
            if os.path.isdir(prev) and _read_version(os.path.join(self.app_dir, "maggar.py")) != self.current:
                shutil.rmtree(self.app_dir, ignore_errors=True)
                shutil.copytree(prev, self.app_dir, symlinks=True)
            self._update_state(staged=None, error=f"{fmt(version)}: {e}")
            with self.lock:
                self.status = {"state": "error", "error": str(e)}
            return False
        finally:
            shutil.rmtree(work, ignore_errors=True)
        try:
            os.remove(staged["path"])
        except OSError:
            pass
        self._update_state(staged=None, error=None, installed=fmt(version), installed_at=time.time())
        self.log(f"Maggar.io actualizado a la versión {fmt(version)}.")
        return True

    # ───── Uso desde la app ─────
    def at_startup(self, timeout=3):
        """Al abrir: instala lo que haya pendiente o lo que se publique. True si hay que reiniciar."""
        if not (self.managed() and self.enabled()):
            return False
        staged = self.staged()
        if staged is None and self.due():
            try:
                rel = self.check(timeout=timeout)
                if rel is not None:
                    self.download(rel, timeout=max(timeout, 15))
                    staged = self.staged()
            except (UpdateError, OSError, ValueError) as e:
                self._note_error(e)
        return staged is not None and self.apply(staged)

    def start_background(self):
        """Mientras la app está abierta, mira de vez en cuando si hay versión nueva y la descarga."""
        if not (self.managed() and self.enabled()):
            with self.lock:
                self.status = {"state": "off"}
            return
        st = self.staged()
        if st is not None:
            with self.lock:
                self.status = {"state": "ready", "version": fmt(st["version"])}

        def loop():
            while True:
                try:
                    if self.staged() is None and self.due():
                        rel = self.check()
                        if rel is not None:
                            self.download(rel)
                except (UpdateError, OSError, ValueError) as e:
                    self._note_error(e)
                time.sleep(BACKGROUND_TICK)
        threading.Thread(target=loop, daemon=True).start()

    def _note_error(self, e):
        self.log(f"Comprobando actualizaciones: {e}")
        with self.lock:
            self.status = {"state": "error", "error": str(e)}

    def info(self):
        with self.lock:
            out = dict(self.status)
        out["current"] = fmt(self.current)
        return out
