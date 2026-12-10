"""
Ranking histórico de la red: dura entre sesiones y se comparte entre los equipos.

Cada equipo lo guarda en ~/.local/share/maggar/ranking.json. Cuando dos equipos coinciden en
una partida se pasan su ranking y lo juntan. Para que juntar varias veces (o en cualquier
orden) no cuente nada dos veces:

  - la mejor marca (masa máxima) se junta quedándose con la mayor;
  - los totales (células comidas, segundos jugados, vidas) los lleva cada equipo por separado
    («quién lo contó»), y al juntar se queda el mayor de cada equipo; el total es la suma;
  - «reset» sube la generación: al juntar gana siempre la generación más alta.

Solo cuentan las personas (no los bots).
"""
import json
import os
import threading
import time

MAX_PLAYERS = 300            # se guardan los 300 con mejor marca
SAVE_EVERY = 10.0


def key_of(name):
    return " ".join(str(name).lower().split())[:15]


def _int(v):
    try:
        return max(0, int(v))
    except (TypeError, ValueError):
        return 0


class Ranking:
    def __init__(self, path, node_id):
        self.path = path
        self.node = node_id                  # id fijo de este equipo (no cambia al reiniciar)
        self.lock = threading.Lock()
        self.gen = 0
        self.players = {}                    # clave → {name, best, best_at, c: {equipo: [comidos, s, vidas]}}
        self.dirty = False
        self.last_save = 0.0
        try:
            with open(path, encoding="utf-8") as fh:
                self.merge(json.load(fh), mark_dirty=False)
        except (OSError, ValueError):
            pass

    # ───── Apuntar ─────
    def record(self, name, best=0, eaten=0, secs=0, lives=0):
        k = key_of(name)
        if not k:
            return
        with self.lock:
            e = self.players.setdefault(k, {"name": str(name)[:15], "best": 0, "best_at": "", "c": {}})
            if best > e["best"]:
                e["best"], e["best_at"], e["name"] = int(best), time.strftime("%Y-%m-%d"), str(name)[:15]
            if eaten or secs or lives:
                c = e["c"].setdefault(self.node, [0, 0, 0])
                c[0] += int(eaten)
                c[1] += int(secs)
                c[2] += int(lives)
            self.dirty = True

    # ───── Juntar ─────
    def export(self):
        with self.lock:
            return {"gen": self.gen, "players": json.loads(json.dumps(self.players))}

    def merge(self, other, mark_dirty=True):
        """Junta otro ranking. Devuelve True si ha cambiado algo."""
        if not isinstance(other, dict) or not isinstance(other.get("players"), dict):
            return False
        gen = _int(other.get("gen"))
        changed = False
        with self.lock:
            if gen < self.gen:
                return False
            if gen > self.gen:
                self.gen, self.players, changed = gen, {}, True
            for k, e in list(other["players"].items())[:MAX_PLAYERS * 2]:
                if not isinstance(e, dict) or key_of(k) != k or not k:
                    continue
                mine = self.players.setdefault(k, {"name": str(e.get("name") or k)[:15], "best": 0,
                                                   "best_at": "", "c": {}})
                best = _int(e.get("best"))
                if best > mine["best"]:
                    mine["best"], mine["best_at"] = best, str(e.get("best_at", ""))[:10]
                    mine["name"] = str(e.get("name") or k)[:15]
                    changed = True
                for node, vals in (e.get("c") or {}).items():
                    if not isinstance(vals, list) or len(vals) != 3:
                        continue
                    node = str(node)[:32]
                    cur = mine["c"].setdefault(node, [0, 0, 0])
                    for i in range(3):
                        if _int(vals[i]) > cur[i]:
                            cur[i] = _int(vals[i])
                            changed = True
            if len(self.players) > MAX_PLAYERS:
                keep = sorted(self.players, key=lambda k: self.players[k]["best"], reverse=True)[:MAX_PLAYERS]
                self.players = {k: self.players[k] for k in keep}
            if changed and mark_dirty:
                self.dirty = True
        return changed

    def reset(self, gen=None):
        with self.lock:
            self.gen = max(self.gen + 1, _int(gen))
            self.players = {}
            self.dirty = True
        self.save(force=True)

    # ───── Mostrar ─────
    def rows(self, n=10):
        with self.lock:
            out = []
            for e in self.players.values():
                eaten = sum(c[0] for c in e["c"].values())
                secs = sum(c[1] for c in e["c"].values())
                lives = sum(c[2] for c in e["c"].values())
                out.append({"name": e["name"], "best": e["best"], "best_at": e["best_at"],
                            "eaten": eaten, "minutes": secs // 60, "lives": lives})
        out.sort(key=lambda r: (r["best"], r["eaten"]), reverse=True)
        return out[:n]

    def text(self, n=20):
        rows = self.rows(n)
        if not rows:
            return "The ranking is empty: nobody has played yet (or it was reset)."
        lines = [f"{'#':<3} {'NAME':<16} {'BEST MASS':>9} {'EATEN':>6} {'PLAYED':>8} {'LIVES':>5}  BEST ON"]
        for i, r in enumerate(rows, 1):
            played = f"{r['minutes'] // 60}h{r['minutes'] % 60:02d}" if r["minutes"] >= 60 else f"{r['minutes']} min"
            lines.append(f"{i:<3} {r['name']:<16} {r['best']:>9} {r['eaten']:>6} {played:>8} {r['lives']:>5}  {r['best_at']}")
        return "\n".join(lines)

    # ───── Disco ─────
    def save(self, force=False):
        with self.lock:
            if not self.dirty or (not force and time.monotonic() - self.last_save < SAVE_EVERY):
                return
            data = {"gen": self.gen, "players": self.players}
            self.dirty = False
            self.last_save = time.monotonic()
            text = json.dumps(data, ensure_ascii=False)
        try:
            with open(self.path + ".tmp", "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(self.path + ".tmp", self.path)
        except OSError:
            pass
