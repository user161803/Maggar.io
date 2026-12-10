#!/usr/bin/env python3
"""
Maggar.io — servidor multijugador local.
Solo usa la librería estándar (Python 3.8+).

    python3 server.py

Sin opciones muestra un menú en la terminal para elegir qué hacer: jugar (con bots clásicos,
con bots de IA, con una mezcla o sin bots) o entrenar la IA. También se puede arrancar
directamente con opciones:

    python3 server.py --bots classic              Versión normal: bots de reglas fijas, sin IA
    python3 server.py --bots ia                   Solo bots de IA que aprenden
    python3 server.py --bots mix --ia 6 --classic 2
    python3 server.py --bots none                 Solo jugadores humanos
    python3 server.py --port 8080                 Otro puerto
    python3 server.py --password "mi clave"       Exigir una clave de acceso para entrar
    python3 server.py --train 30 --workers 4      Entrenar la IA 30 minutos con 4 núcleos
    python3 server.py --train                     Entrenar hasta que pulses Ctrl+C

Mientras el servidor está en marcha puedes escribir comandos de administración
(en inglés) en esta misma terminal. Escribe «help» para verlos.

Los bots de IA guardan lo que aprenden en bots_brain.json. Si juegas sin bots de IA,
ese archivo no se lee ni se modifica.
"""
import argparse
import colorsys
import errno
import hmac
import ipaddress
import json
import math
import os
import random
import re
import secrets
import shlex
import socket
import sys
import threading
import time
import traceback
from collections import deque
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

# ───────────────────────── Configuración ─────────────────────────
PORT = 8000
WORLD = 6000
TICK_RATE = 30
DT = 1.0 / TICK_RATE

FOOD_COUNT = 1000
VIRUS_COUNT = 20
VIRUS_MAX = 30
VIRUS_MASS = 100
VIRUS_FEEDS = 7             # disparos de masa para que un virus se duplique
VIRUS_SHOT_SPEED = 1300

START_MASS = 10
MIN_SPLIT_MASS = 35
MIN_EJECT_MASS = 32
EJECT_LOSS = 16             # masa que pierde la célula al pulsar W
EJECT_MASS = 13             # masa que tiene la bolita expulsada
EJECT_SPEED = 900
MAX_CELLS = 16
MAX_CELL_MASS = 22500
EAT_RATIO = 1.01            # hay que ser un 25 % más masivo para comer
DECAY_PER_SEC = 0.000       # pérdida de masa de las células grandes
FRICTION = 0.9              # frenado de impulsos por tick
SPEED = 570                 # velocidad base (px/s de una célula de masa 1)

# Contra «la singularidad» (un jugador tan grande que ocupa el mapa y nadie puede reaparecer)
MAX_SHARE = 0.10            # parte del mapa que puede ocupar un jugador; si se pasa, encoge rápido (0 = sin límite)
SPAWN_SHIELD = 3.0          # segundos tras aparecer en los que no te pueden comer (ni puedes comer a nadie)

NEURAL_BOTS = 6             # bots con red neuronal que aprenden de sus errores
CLASSIC_BOTS = 2            # bots con reglas fijas (rival de referencia para comparar)

# Premios por jugadas difíciles. Solo se premia el resultado, nunca el intento: dividirse o
# soltar masa no da nada por sí solo. El premio total de una vida no puede superar lo que
# el bot creció de verdad, para que no compense hacer trampas. Pon 0 para desactivarlos.
SPLIT_KILL_BONUS = 0.5      # extra por comerse una célula en los 2 s siguientes a dividirse (× su masa)
VIRUS_HIT_BONUS = 150       # extra por reventar a un enemigo con un virus que este bot disparó

TRAIN_NEURAL_BOTS = 12      # bots por mundo al entrenar con --train
TRAIN_CLASSIC_BOTS = 4
PLAYER_TIMEOUT = 6.0

HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
BOT_NAMES = [
    "Ameba", "Burbuja", "Nébula", "Píxel", "Zigzag", "Cometa", "Tofu", "Mochi",
    "Glotón", "Ñam", "Bólido", "Quark", "Gominola", "Plancton", "Croqueta", "Neutrón",
]

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# Dónde se guardan la IA, los bloqueos y los registros. La app de Linux lo cambia a
# ~/.local/share/maggar con la variable MAGGAR_DATA_DIR; por defecto, junto a server.py.
DATA_DIR = os.environ.get("MAGGAR_DATA_DIR") or BASE_DIR
BRAIN_FILE = os.path.join(DATA_DIR, "bots_brain.json")
ACCESS_FILE = os.path.join(DATA_DIR, "access.json")
TRAIN_LOG_FILE = os.path.join(DATA_DIR, "training_log.txt")
TRAIN_CSV_FILE = os.path.join(DATA_DIR, "training_log.csv")

lock = threading.Lock()
PAUSE = None                # None, o {"reason", "since", "until"} mientras la partida está en pausa
_paused_total = 0.0         # segundos que ha pasado la partida en pausa


def game_clock():
    """Reloj del juego: avanza como el real, pero se detiene mientras la partida está en pausa."""
    t = time.monotonic() - _paused_total
    if PAUSE is not None:
        t -= time.monotonic() - PAUSE["since"]
    return t


clock = game_clock          # el modo entrenamiento lo sustituye por uno simulado
BRAIN_ACTIVE = False        # solo se lee y guarda bots_brain.json si hay bots de IA
TRAINING = False
players = {}
food = []
viruses = []
ejected = []
_counter = 0


# ───────────────────────── Utilidades ─────────────────────────
def new_id():
    global _counter
    _counter += 1
    return _counter


def radius(mass):
    return math.sqrt(mass * 100)


def speed(mass):
    """Velocidad en px/s: cuanto más masa, más lento."""
    return SPEED * mass ** -0.35


def merge_delay(mass):
    """Segundos hasta que las células divididas pueden volver a unirse."""
    return 15 + 0.02 * mass


def clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


def num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def random_color():
    r, g, b = colorsys.hsv_to_rgb(random.random(), 0.7, 0.95)
    return "#%02x%02x%02x" % (int(r * 255), int(g * 255), int(b * 255))


def total_mass(p):
    return sum(c["m"] for c in p["cells"])


def center(p):
    cells = p["cells"]
    n = len(cells)
    return sum(c["x"] for c in cells) / n, sum(c["y"] for c in cells) / n


def make_cell(x, y, mass, merge_at=0.0):
    return {"id": new_id(), "x": x, "y": y, "m": mass, "vx": 0.0, "vy": 0.0, "merge_at": merge_at}


def spawn_food():
    food.append({
        "x": random.uniform(20, WORLD - 20),
        "y": random.uniform(20, WORLD - 20),
        "h": random.randrange(360),
    })


def new_virus(x=None, y=None, vx=0.0, vy=0.0):
    if x is None:
        x = random.uniform(300, WORLD - 300)
        y = random.uniform(300, WORLD - 300)
    return {"id": new_id(), "x": x, "y": y, "m": VIRUS_MASS, "feeds": 0, "vx": vx, "vy": vy}


def safe_position(mass):
    """Busca un punto lejos de células más grandes y de virus.

    Se prueban 40 puntos y se queda el que tiene más margen hasta la célula peligrosa más
    cercana: si el mapa está casi lleno, al menos el menos malo (no el último que se probó)."""
    r = radius(mass)
    margin_edge = min(300, WORLD / 4)
    threats = [c for p in players.values() if not p.get("away") for c in p["cells"] if c["m"] > mass]
    best, best_room = (WORLD / 2, WORLD / 2), -1e18
    for _ in range(40):
        x = random.uniform(margin_edge, WORLD - margin_edge)
        y = random.uniform(margin_edge, WORLD - margin_edge)
        room = min((math.hypot(c["x"] - x, c["y"] - y) - radius(c["m"]) for c in threats), default=1e9)
        if any(math.hypot(v["x"] - x, v["y"] - y) < radius(v["m"]) + r + 50 for v in viruses):
            room -= 1000
        if room >= 400:
            return x, y
        if room > best_room:
            best, best_room = (x, y), room
    return best


def shielded(p, now):
    return p.get("shield_until", 0) > now


def is_away(p):
    return bool(p.get("away"))


def set_away(p, seconds):
    """El equipo de este jugador se ha cerrado un momento (p. ej. para actualizarse): se queda
    quieto, sin comer ni que le coman, y no desaparece hasta que pasen estos segundos."""
    p["away"] = {"until": clock() + seconds}
    p["split_req"], p["eject"] = 0, False


def clear_away(p):
    if p.pop("away", None) is not None:
        p["last_seen"] = clock()
        p["shield_until"] = clock() + max(SPAWN_SHIELD, 2.0)   # un respiro al volver


def limit_size(p):
    """Si un jugador ocupa más de MAX_SHARE del mapa, pierde masa rápido hasta volver al límite."""
    if MAX_SHARE <= 0 or not p["cells"]:
        return
    limit = MAX_SHARE * WORLD * WORLD / (100 * math.pi)     # área de una célula = π·100·masa
    total = total_mass(p)
    if total <= limit:
        return
    target = total - (total - limit) * min(1.0, 1.5 * DT)
    f = target / total
    for c in p["cells"]:
        c["m"] *= f


# ───────────────────────── Jugadores ─────────────────────────
def name_taken(name, exclude=None):
    key = name.lower()
    return any(p is not exclude and p["name"].lower() == key for p in players.values())


def unique_name(name, exclude=None):
    """Devuelve el nombre tal cual si está libre; si no, «Ana 2», «Ana 3»…"""
    if not name_taken(name, exclude):
        return name
    n = 2
    while True:
        suffix = f" {n}"
        candidate = name[:15 - len(suffix)].rstrip() + suffix
        if not name_taken(candidate, exclude):
            return candidate
        n += 1


def create_player(name, color, bot=False, kind="neural"):
    pid = ("bot-" if bot else "") + secrets.token_hex(4)
    p = {
        "id": pid, "name": name, "color": color, "bot": bot,
        "kind": kind if bot else None, "genome": None, "evaluated": False,
        "cells": [], "target": (WORLD / 2, WORLD / 2),
        "split_req": 0, "eject": False, "last_eject": 0.0,
        "last_seen": clock(), "alive": False,
        "born": 0.0, "max_mass": 0.0, "eaten": 0, "death": None,
        "respawn_at": 0.0, "next_think": 0.0, "wander": None,
        "last_pos": (WORLD / 2, WORLD / 2),
    }
    players[pid] = p
    spawn_player(p)
    return p


def spawn_player(p):
    now = clock()
    x, y = safe_position(START_MASS)
    p["cells"] = [make_cell(x, y, START_MASS)]
    p["target"] = (x, y)
    p["alive"] = True
    p["born"] = now
    p["max_mass"] = START_MASS
    p["eaten"] = 0
    p["death"] = None
    p["split_req"] = 0
    p["last_pos"] = (x, y)
    p["evaluated"] = False
    p["life_bonus"] = 0.0
    p["life_split_kills"] = p["life_virus_hits"] = p["life_ejects"] = 0
    p["shield_until"] = now + SPAWN_SHIELD
    if p["bot"] and p["kind"] == "neural":
        p["genome"] = BRAIN.assign()


def direction(c, target):
    dx, dy = target[0] - c["x"], target[1] - c["y"]
    d = math.hypot(dx, dy)
    if d < 1:
        return 1.0, 0.0
    return dx / d, dy / d


def split_player(p, now):
    p["last_split_t"] = now
    cells = p["cells"]
    for c in list(cells):
        if len(cells) >= MAX_CELLS:
            break
        if c["m"] < MIN_SPLIT_MASS:
            continue
        ux, uy = direction(c, p["target"])
        half = c["m"] / 2
        c["m"] = half
        r = radius(half)
        n = make_cell(c["x"] + ux * r * 0.5, c["y"] + uy * r * 0.5, half)
        boost = 900 + r * 2.5
        n["vx"], n["vy"] = ux * boost, uy * boost
        t = now + merge_delay(half * 2)
        c["merge_at"] = max(c["merge_at"], t)
        n["merge_at"] = t
        cells.append(n)


def eject_mass(p, now):
    for c in p["cells"]:
        if c["m"] < MIN_EJECT_MASS:
            continue
        ux, uy = direction(c, p["target"])
        a = math.atan2(uy, ux) + random.uniform(-0.15, 0.15)
        ux, uy = math.cos(a), math.sin(a)
        c["m"] -= EJECT_LOSS
        r = radius(c["m"])
        ejected.append({
            "id": new_id(),
            "x": c["x"] + ux * (r + 16), "y": c["y"] + uy * (r + 16),
            "vx": ux * EJECT_SPEED, "vy": uy * EJECT_SPEED,
            "m": EJECT_MASS, "color": p["color"], "born": now, "owner": p["id"],
        })
        p["life_ejects"] = p.get("life_ejects", 0) + 1


def move_player(p, now):
    cells = p["cells"]
    tx, ty = p["target"]
    for c in cells:
        dx, dy = tx - c["x"], ty - c["y"]
        d = math.hypot(dx, dy)
        if d > 0.5:
            s = min(d, speed(c["m"]) * p.get("speed_mult", 1.0) * min(1.0, d / 60.0) * DT)
            c["x"] += dx / d * s
            c["y"] += dy / d * s
        c["x"] += c["vx"] * DT
        c["y"] += c["vy"] * DT
        c["vx"] *= FRICTION
        c["vy"] *= FRICTION
        if c["m"] > 35:
            c["m"] -= c["m"] * DECAY_PER_SEC * DT

    # Colisión entre células propias: se empujan hasta que pueden fusionarse
    n = len(cells)
    for i in range(n):
        a = cells[i]
        if a["m"] <= 0:
            continue
        for j in range(i + 1, n):
            b = cells[j]
            if b["m"] <= 0:
                continue
            ra, rb = radius(a["m"]), radius(b["m"])
            dx, dy = b["x"] - a["x"], b["y"] - a["y"]
            d = math.hypot(dx, dy)
            if d >= ra + rb:
                continue
            if now >= a["merge_at"] and now >= b["merge_at"]:
                if d < max(ra, rb):
                    big, small = (a, b) if a["m"] >= b["m"] else (b, a)
                    big["m"] = min(MAX_CELL_MASS, big["m"] + small["m"])
                    small["m"] = 0
                    if small is a:
                        break
                continue
            # No empujar mientras una célula sale disparada tras dividirse
            if math.hypot(a["vx"], a["vy"]) > 150 or math.hypot(b["vx"], b["vy"]) > 150:
                continue
            if d < 0.01:
                ang = random.uniform(0, 2 * math.pi)
                dx, dy, d = math.cos(ang), math.sin(ang), 1.0
            push = (ra + rb - d) * 0.5
            ux, uy = dx / d, dy / d
            tot = a["m"] + b["m"]
            a["x"] -= ux * push * (b["m"] / tot)
            a["y"] -= uy * push * (b["m"] / tot)
            b["x"] += ux * push * (a["m"] / tot)
            b["y"] += uy * push * (a["m"] / tot)

    p["cells"] = [c for c in cells if c["m"] > 0]
    for c in p["cells"]:
        r = radius(c["m"])
        c["x"] = clamp(c["x"], r, WORLD - r)
        c["y"] = clamp(c["y"], r, WORLD - r)


def eat_food(p):
    for c in p["cells"]:
        r = radius(c["m"])
        cx, cy = c["x"], c["y"]
        gained = 0
        for f in food:
            dx = f["x"] - cx
            if dx > r or dx < -r:
                continue
            dy = f["y"] - cy
            if dy > r or dy < -r:
                continue
            if dx * dx + dy * dy < r * r:
                gained += 1
                f["x"] = random.uniform(20, WORLD - 20)
                f["y"] = random.uniform(20, WORLD - 20)
                f["h"] = random.randrange(360)
        if gained:
            c["m"] = min(MAX_CELL_MASS, c["m"] + gained)


def update_ejected():
    for e in ejected:
        e["x"] = clamp(e["x"] + e["vx"] * DT, 16, WORLD - 16)
        e["y"] = clamp(e["y"] + e["vy"] * DT, 16, WORLD - 16)
        e["vx"] *= FRICTION
        e["vy"] *= FRICTION

    # Alimentar virus: tras VIRUS_FEEDS impactos dispara un virus nuevo
    keep = []
    for e in ejected:
        fed = None
        for v in viruses:
            vr = radius(v["m"])
            if abs(e["x"] - v["x"]) < vr and abs(e["y"] - v["y"]) < vr \
                    and math.hypot(e["x"] - v["x"], e["y"] - v["y"]) < vr:
                fed = v
                break
        if fed is None:
            keep.append(e)
            continue
        fed["feeds"] += 1
        fed["m"] += EJECT_MASS
        if fed["feeds"] >= VIRUS_FEEDS:
            fed["feeds"] = 0
            fed["m"] = VIRUS_MASS
            if len(viruses) < VIRUS_MAX:
                sp = math.hypot(e["vx"], e["vy"])
                if sp > 1:
                    ux, uy = e["vx"] / sp, e["vy"] / sp
                else:
                    dx, dy = fed["x"] - e["x"], fed["y"] - e["y"]
                    d = math.hypot(dx, dy) or 1
                    ux, uy = dx / d, dy / d
                shot = new_virus(fed["x"], fed["y"], ux * VIRUS_SHOT_SPEED, uy * VIRUS_SHOT_SPEED)
                shot["shooter"] = e.get("owner")
                viruses.append(shot)
    ejected[:] = keep


def update_viruses():
    for v in viruses:
        if v["vx"] or v["vy"]:
            r = radius(v["m"])
            v["x"] = clamp(v["x"] + v["vx"] * DT, r, WORLD - r)
            v["y"] = clamp(v["y"] + v["vy"] * DT, r, WORLD - r)
            v["vx"] *= 0.92
            v["vy"] *= 0.92
            if abs(v["vx"]) + abs(v["vy"]) < 2:
                v["vx"] = v["vy"] = 0.0


def eat_ejected(now):
    if not ejected:
        return
    cells = [c for p in players.values() if not is_away(p) for c in p["cells"]]
    keep = []
    for e in ejected:
        if now - e["born"] < 0.25:
            keep.append(e)
            continue
        eater = None
        for c in cells:
            if c["m"] <= e["m"]:
                continue
            r = radius(c["m"])
            dx, dy = e["x"] - c["x"], e["y"] - c["y"]
            if abs(dx) < r and abs(dy) < r and dx * dx + dy * dy < r * r:
                eater = c
                break
        if eater:
            eater["m"] = min(MAX_CELL_MASS, eater["m"] + e["m"])
        else:
            keep.append(e)
    ejected[:] = keep


def pop_cell(p, c, vmass, now):
    """Una célula grande toca un virus: absorbe su masa y explota en trozos."""
    c["m"] = min(MAX_CELL_MASS, c["m"] + vmass)
    slots = MAX_CELLS - len(p["cells"])
    if slots <= 0:
        return
    pieces = min(slots, int(c["m"] * 0.5 // 12))
    if pieces <= 0:
        return
    piece_mass = c["m"] * 0.5 / pieces
    total = c["m"]
    c["m"] -= piece_mass * pieces
    t = now + merge_delay(total)
    c["merge_at"] = max(c["merge_at"], t)
    r = radius(c["m"])
    base = random.uniform(0, 2 * math.pi)
    for i in range(pieces):
        a = base + 2 * math.pi * i / pieces
        n = make_cell(c["x"] + math.cos(a) * r * 0.3, c["y"] + math.sin(a) * r * 0.3, piece_mass, t)
        sp = 750 + random.uniform(0, 150)
        n["vx"], n["vy"] = math.cos(a) * sp, math.sin(a) * sp
        p["cells"].append(n)


def virus_hits(now):
    gone = set()
    for p in players.values():
        if is_away(p) or shielded(p, now):
            continue
        for c in list(p["cells"]):
            r = radius(c["m"])
            for v in viruses:
                if v["id"] in gone or c["m"] < v["m"] * 1.33:
                    continue
                vr = radius(v["m"])
                if math.hypot(c["x"] - v["x"], c["y"] - v["y"]) < r - vr * 0.4:
                    gone.add(v["id"])
                    pop_cell(p, c, v["m"], now)
                    shooter = players.get(v.get("shooter"))
                    if shooter is not None and shooter is not p:
                        shooter["life_virus_hits"] = shooter.get("life_virus_hits", 0) + 1
                        shooter["life_bonus"] = shooter.get("life_bonus", 0.0) + VIRUS_HIT_BONUS
                    break
    if gone:
        viruses[:] = [v for v in viruses if v["id"] not in gone]


def player_collisions():
    now = clock()
    # Los ausentes y los recién aparecidos (con escudo) ni comen ni son comidos
    allc = [(p, c) for p in players.values() if not is_away(p) and not shielded(p, now) for c in p["cells"]]
    allc.sort(key=lambda t: -t[1]["m"])
    for i, (pa, a) in enumerate(allc):
        if a["m"] <= 0:
            continue
        ra = radius(a["m"])
        for j in range(i + 1, len(allc)):
            pb, b = allc[j]
            if pb is pa or b["m"] <= 0 or a["m"] < b["m"] * EAT_RATIO or pb.get("god"):
                continue
            lim = ra - radius(b["m"]) * 0.4
            dx, dy = b["x"] - a["x"], b["y"] - a["y"]
            if abs(dx) > lim or abs(dy) > lim:
                continue
            if dx * dx + dy * dy < lim * lim:
                if now - pa.get("last_split_t", -1e9) < 2.0:
                    pa["life_split_kills"] = pa.get("life_split_kills", 0) + 1
                    pa["life_bonus"] = pa.get("life_bonus", 0.0) + b["m"] * SPLIT_KILL_BONUS
                a["m"] = min(MAX_CELL_MASS, a["m"] + b["m"])
                b["m"] = 0
                pa["eaten"] += 1
                ra = radius(a["m"])
    for p in players.values():
        p["cells"] = [c for c in p["cells"] if c["m"] > 0]


def check_deaths(now):
    for p in players.values():
        if p["cells"]:
            p["max_mass"] = max(p["max_mass"], total_mass(p))
            p["last_pos"] = center(p)
            if p["bot"] and not p["evaluated"] and now - p["born"] >= LIFE_EVAL:
                finish_life(p)
                if TRAINING:
                    spawn_player(p)   # al entrenar se recicla para probar otro cerebro
        elif p["alive"]:
            p["alive"] = False
            if p["bot"]:
                finish_life(p)
            p["death"] = {
                "maxMass": round(p["max_mass"]),
                "time": round(now - p["born"]),
                "eaten": p["eaten"],
            }
            p["respawn_at"] = now + 3
        elif p["bot"] and now >= p["respawn_at"]:
            spawn_player(p)


def replenish():
    while len(food) < FOOD_COUNT:
        spawn_food()
    while len(viruses) < VIRUS_COUNT:
        viruses.append(new_virus())


# ───────────────────────── Bots ─────────────────────────
def classic_think(p, now):
    if now < p["next_think"]:
        return
    p["next_think"] = now + random.uniform(0.2, 0.35)
    me = max(p["cells"], key=lambda c: c["m"])
    mx, my, mm = me["x"], me["y"], me["m"]
    mr = radius(mm)

    fx = fy = 0.0
    prey, prey_score, prey_d = None, 0.0, 0.0
    for q in players.values():
        if q is p:
            continue
        for c in q["cells"]:
            dx, dy = c["x"] - mx, c["y"] - my
            d = math.hypot(dx, dy) or 1.0
            if c["m"] > mm * EAT_RATIO and d < radius(c["m"]) + mr + 350:
                fx -= dx / (d * d)
                fy -= dy / (d * d)
            elif mm > c["m"] * EAT_RATIO and d < 700:
                s = c["m"] / d
                if s > prey_score:
                    prey, prey_score, prey_d = c, s, d
    if mm > VIRUS_MASS * 1.33:
        for v in viruses:
            dx, dy = v["x"] - mx, v["y"] - my
            d = math.hypot(dx, dy) or 1.0
            if d < mr + radius(v["m"]) + 120:
                fx -= dx / (d * d) * 0.8
                fy -= dy / (d * d) * 0.8

    if fx or fy:
        n = math.hypot(fx, fy) or 1.0
        tx, ty = mx + fx / n * 600, my + fy / n * 600
    elif prey:
        tx, ty = prey["x"], prey["y"]
        if (len(p["cells"]) < 4 and mm / 2 > prey["m"] * EAT_RATIO
                and prey_d < radius(mm / 2) * 4 and random.random() < 0.5):
            p["split_req"] = 1
    else:
        best, bd = None, 1200.0 ** 2
        for f in food:
            d2 = (f["x"] - mx) ** 2 + (f["y"] - my) ** 2
            if d2 < bd:
                best, bd = f, d2
        if best:
            tx, ty = best["x"], best["y"]
        else:
            if not p["wander"] or math.hypot(p["wander"][0] - mx, p["wander"][1] - my) < 100:
                p["wander"] = (random.uniform(200, WORLD - 200), random.uniform(200, WORLD - 200))
            tx, ty = p["wander"]
    p["target"] = (clamp(tx, 0, WORLD), clamp(ty, 0, WORLD))


# ───────────────────────── Cerebro de los bots (neuroevolución) ─────────────────────────
# Cada bot «neural» lleva una red neuronal pequeña que puntúa las 8 direcciones que le rodean.
# La misma red se aplica a cada dirección (ve lo que hay en ella y en sus dos vecinas), así
# que aprende igual hacia cualquier lado y tiene pocos pesos que ajustar.
#
# Aprenden por evolución: cuando un bot muere (o tras LIFE_EVAL segundos vivo) se apunta la
# masa máxima que alcanzó. Los mejores cerebros se guardan en una «reserva» y en bots_brain.json;
# cada bot que reaparece recibe una copia mutada de uno bueno, y los malos van desapareciendo.

SECTORS = 8
SECTOR_DIRS = [(math.cos(i * 2 * math.pi / SECTORS), math.sin(i * 2 * math.pi / SECTORS))
               for i in range(SECTORS)]
# Lo que el bot percibe en cada dirección. Las 6 primeras son las de la versión 1 y van en
# el mismo orden, para poder conservar los cerebros ya entrenados.
FEATURE_NAMES = [
    "amenaza",               # algo más grande que yo
    "presa",                 # algo más pequeño que yo
    "presa_salto",           # presa que alcanzo dividiéndome
    "comida",
    "virus_peligro",         # virus en el que reventaría
    "pared",
    "amenaza_salto",         # alguien que puede dividirse y comerme desde donde está
    "amenaza_viene",         # amenaza que se mueve hacia mí
    "virus",                 # cualquier virus (para esconderse o usarlo)
    "virus_disparable",      # virus con un enemigo grande detrás: si lo alimento, le revienta
    "masa_suelta",           # masa expulsada que puedo comerme
    "mis_celulas",           # parte de mi propia masa que está en esa dirección
]
FEATS = len(FEATURE_NAMES)
GLOBAL_NAMES = ["masa", "celulas", "puede_dividirse", "peligro_max",
                "peligro_salto_max", "puede_soltar_masa", "espera_fusion"]
GLOBALS = len(GLOBAL_NAMES)
NN_IN = FEATS * 2 + GLOBALS
NN_HID = 10
# Por dirección: ganas de ir, ganas de dividirse hacia ella, ganas de soltar masa hacia ella,
# y ganas de frenar (acercar el objetivo, como un humano que pone el ratón encima de su célula)
NN_OUT = 4
NN_PARAMS = NN_HID * NN_IN + NN_HID + NN_OUT * NN_HID + NN_OUT
POOL_SIZE = 24
FITS_KEPT = 10        # vidas que se recuerdan de cada cerebro de la reserva
# Con tus reglas la suerte pesa mucho, así que un cerebro no demuestra nada con una sola vida.
# Su nota se calcula como si ya hubiera jugado PRIOR_LIVES vidas «normales» (de PRIOR_FITNESS):
# una vida con suerte sube poco la nota; varias vidas buenas seguidas la suben de verdad.
PRIOR_FITNESS = 300
PRIOR_LIVES = 2
LIFE_EVAL = 300.0
BRAIN_VERSION = 2
SAVE_BRAIN_EVERY = 30.0

# Forma de la red de la versión 1 (6 sensores por dirección, 4 globales, 2 salidas)
V1_FEATS, V1_GLOBALS, V1_OUT = 6, 4, 2
V1_IN = V1_FEATS * 2 + V1_GLOBALS


def migrate_v1(w):
    """Amplía un cerebro de la versión 1 sin perder lo aprendido: lo nuevo empieza a cero."""
    new = [0.0] * NN_PARAMS
    in_map = ([i for i in range(V1_FEATS)]
              + [FEATS + i for i in range(V1_FEATS)]
              + [2 * FEATS + i for i in range(V1_GLOBALS)])
    k = 0
    for j in range(NN_HID):
        for i in range(V1_IN):
            new[j * NN_IN + in_map[i]] = w[k]
            k += 1
    b1 = NN_HID * NN_IN
    for j in range(NN_HID):
        new[b1 + j] = w[k]
        k += 1
    w2 = b1 + NN_HID
    for o in range(V1_OUT):
        for j in range(NN_HID):
            new[w2 + o * NN_HID + j] = w[k]
            k += 1
    b2 = w2 + NN_OUT * NN_HID
    for o in range(V1_OUT):
        new[b2 + o] = w[k]
        k += 1
    return new


def sector_of(dx, dy):
    a = math.atan2(dy, dx) + math.pi / SECTORS
    return int((a % (2 * math.pi)) / (2 * math.pi / SECTORS)) % SECTORS


def sense(p, me, now):
    """Lo que «ve» el bot, resumido por direcciones, con la misma información que un humano."""
    mx, my, mm = me["x"], me["y"], me["m"]
    mr = radius(mm)
    view = 900 + mr * 2
    half_r = radius(mm / 2)
    f = [[0.0] * FEATS for _ in range(SECTORS)]
    THREAT, PREY, JUMP, FOOD, VDANGER, WALL, SPLIT_THREAT, COMING, VIRUS, VSHOT, EJECT, OWN = range(FEATS)
    big_enemies = []    # células enemigas en las que reventaría un virus

    for q in players.values():
        if q is p:
            continue
        tqx, tqy = q["target"]
        q_can_split = len(q["cells"]) < MAX_CELLS
        for c in q["cells"]:
            if c["m"] > VIRUS_MASS * 1.33:
                big_enemies.append(c)
            dx, dy = c["x"] - mx, c["y"] - my
            reach = view + mr + 1600
            if dx > reach or dx < -reach or dy > reach or dy < -reach:
                continue
            d = math.hypot(dx, dy) or 1.0
            cr = radius(c["m"])
            edge = d - cr - mr
            if edge > view:
                continue
            clos = 1.0 - max(0.0, edge) / view
            s = sector_of(dx, dy)
            v = f[s]
            if c["m"] > mm * EAT_RATIO:
                v[THREAT] = max(v[THREAT], clos)
                # ¿Viene hacia mí? (hacia dónde apunta su dueño)
                hx, hy = tqx - c["x"], tqy - c["y"]
                hn = math.hypot(hx, hy)
                if hn > 1:
                    approach = (hx * -dx + hy * -dy) / (hn * d)
                    if approach > 0:
                        v[COMING] = max(v[COMING], clos * approach)
                # ¿Podría dividirse y alcanzarme?
                if q_can_split and c["m"] >= MIN_SPLIT_MASS and c["m"] / 2 > mm * EAT_RATIO:
                    jump_reach = (900 + radius(c["m"] / 2) * 2.5) / 3 + cr + mr
                    if d < jump_reach * 1.2:
                        v[SPLIT_THREAT] = max(v[SPLIT_THREAT], 1.0 - d / (jump_reach * 1.2))
            elif mm > c["m"] * EAT_RATIO:
                v[PREY] = max(v[PREY], clos)
                if mm / 2 > c["m"] * EAT_RATIO and d < half_r * 4 + cr:
                    v[JUMP] = max(v[JUMP], clos)

    foodc = [0] * SECTORS
    for fd in food:
        dx = fd["x"] - mx
        if dx > 600 or dx < -600:
            continue
        dy = fd["y"] - my
        if dy > 600 or dy < -600:
            continue
        if dx * dx + dy * dy < 360000:
            foodc[sector_of(dx, dy)] += 1
    for s in range(SECTORS):
        f[s][FOOD] = min(1.0, foodc[s] / 12)

    for e in ejected:
        if e["m"] >= mm:
            continue
        dx, dy = e["x"] - mx, e["y"] - my
        edge = math.hypot(dx, dy) - mr
        if edge < view:
            s = sector_of(dx, dy)
            f[s][EJECT] = max(f[s][EJECT], 1.0 - max(0.0, edge) / view)

    dangerous = mm > VIRUS_MASS * 1.33
    can_eject = mm >= MIN_EJECT_MASS
    for vr_ in viruses:
        dx, dy = vr_["x"] - mx, vr_["y"] - my
        d = math.hypot(dx, dy) or 1.0
        vrad = radius(vr_["m"])
        edge = d - vrad - mr
        if edge > view:
            continue
        clos = 1.0 - max(0.0, edge) / view
        s = sector_of(dx, dy)
        f[s][VIRUS] = max(f[s][VIRUS], clos)
        if dangerous:
            f[s][VDANGER] = max(f[s][VDANGER], clos)
        if can_eject and edge < 700:
            # ¿Hay un enemigo grande justo detrás del virus, en la línea de tiro?
            ux, uy = dx / d, dy / d
            for c in big_enemies:
                ex, ey = c["x"] - vr_["x"], c["y"] - vr_["y"]
                ed = math.hypot(ex, ey)
                if 1 < ed < 900 and (ex * ux + ey * uy) / ed > 0.92 and c["m"] > vr_["m"] * 1.33:
                    f[s][VSHOT] = max(f[s][VSHOT], clos)
                    break

    for s, (ux, uy) in enumerate(SECTOR_DIRS):
        t = float("inf")
        if ux > 1e-9:
            t = min(t, (WORLD - mx) / ux)
        elif ux < -1e-9:
            t = min(t, -mx / ux)
        if uy > 1e-9:
            t = min(t, (WORLD - my) / uy)
        elif uy < -1e-9:
            t = min(t, -my / uy)
        f[s][WALL] = clamp(1.0 - (t - mr) / view, 0.0, 1.0)

    total = total_mass(p)
    merge_wait = 0.0
    for c in p["cells"]:
        if c is not me:
            dx, dy = c["x"] - mx, c["y"] - my
            if dx or dy:
                f[sector_of(dx, dy)][OWN] += c["m"] / total
        merge_wait = max(merge_wait, c["merge_at"] - now)

    max_threat = max(v[THREAT] for v in f)
    max_split_threat = max(v[SPLIT_THREAT] for v in f)
    can_split = 1.0 if mm >= MIN_SPLIT_MASS and len(p["cells"]) < MAX_CELLS else 0.0
    glob = [math.log(mm) / math.log(MAX_CELL_MASS), len(p["cells"]) / MAX_CELLS, can_split,
            max_threat, max_split_threat, 1.0 if can_eject else 0.0,
            clamp(merge_wait / 30.0, 0.0, 1.0) if len(p["cells"]) > 1 else 0.0]
    return f, glob


def forward(w, x):
    """Red de una capa oculta: entrada → tanh → salida. Los pesos van en una lista plana."""
    k = 0
    hid = []
    for _ in range(NN_HID):
        acc = 0.0
        for xi in x:
            acc += w[k] * xi
            k += 1
        hid.append(acc)
    for j in range(NN_HID):
        hid[j] = math.tanh(hid[j] + w[k])
        k += 1
    out = []
    for _ in range(NN_OUT):
        acc = 0.0
        for h in hid:
            acc += w[k] * h
            k += 1
        out.append(acc)
    for o in range(NN_OUT):
        out[o] += w[k]
        k += 1
    return out


class Brain:
    def __init__(self):
        self.pool = []                      # los mejores cerebros, de mejor a peor
        self.next_id = 1
        self.lives = 0                      # vidas de las que ha aprendido
        self.recent = deque(maxlen=200)     # (tipo de bot, masa máxima, …) de las últimas vidas
        self.round_lives = []               # vidas de la ronda de entrenamiento en curso
        self.dirty = False

    @staticmethod
    def score(g):
        n = len(g["fits"])
        return (sum(g["fits"]) + PRIOR_FITNESS * PRIOR_LIVES) / (n + PRIOR_LIVES)

    def _new(self, w, parent=None, trial="child"):
        g = {"id": self.next_id, "w": w, "parent": parent, "trial": trial}
        self.next_id += 1
        return g

    @staticmethod
    def _copy(g, trial):
        """El mismo cerebro de la reserva, sin cambios, para volver a probarlo."""
        return {"id": g["id"], "w": list(g["w"]), "parent": g["parent"], "trial": trial}

    def _random_weights(self):
        return [random.gauss(0, 0.6) for _ in range(NN_PARAMS)]

    def _tournament(self):
        group = random.sample(self.pool, min(3, len(self.pool)))
        return max(group, key=self.score)

    @staticmethod
    def _mutate(w):
        out = list(w)
        for i in range(len(out)):
            r = random.random()
            if r < 0.005:
                out[i] = random.gauss(0, 0.6)
            elif r < 0.08:
                out[i] += random.gauss(0, 0.12)
        return out

    def assign(self):
        """Elige el cerebro para un bot que (re)aparece."""
        if len(self.pool) < 6:
            if self.pool and random.random() < 0.5:
                parent = self._tournament()
                return self._new(self._mutate(parent["w"]), parent["id"])
            return self._new(self._random_weights(), trial="random")

        if not TRAINING:
            # Partida normal: casi siempre cerebros ya probados, para que jueguen bien.
            # De vez en cuando un hijo, para que sigan aprendiendo mientras jugáis.
            if random.random() < 0.75:
                return self._copy(random.choice(self.pool[:5]), "elite")
            return self._child()

        r = random.random()
        if r < 0.35:
            # Volver a probar los cerebros con pocas vidas, empezando por los que menos tienen,
            # para saber si fueron buenos o tuvieron suerte
            unsure = [g for g in self.pool if len(g["fits"]) < 5]
            if unsure:
                fewest = min(len(g["fits"]) for g in unsure)
                return self._copy(random.choice([g for g in unsure if len(g["fits"]) == fewest]), "retest")
            return self._copy(random.choice(self.pool[:3]), "elite")
        if r < 0.45:
            return self._copy(random.choice(self.pool[:3]), "elite")
        if r < 0.50:
            return self._new(self._random_weights(), trial="random")
        return self._child()

    def _child(self):
        a = self._tournament()
        w = a["w"]
        if random.random() < 0.3:
            b = self._tournament()
            w = [x if random.random() < 0.5 else y for x, y in zip(a["w"], b["w"])]
        return self._new(self._mutate(w), a["id"])

    def record(self, genome, fitness):
        self.lives += 1
        self.dirty = True
        for g in self.pool:
            if g["id"] == genome["id"]:
                g["fits"] = (g["fits"] + [fitness])[-FITS_KEPT:]
                g["evals"] = g.get("evals", len(g["fits"]) - 1) + 1
                break
        else:
            self.pool.append({"id": genome["id"], "w": genome["w"], "fits": [fitness], "evals": 1,
                              "parent": genome.get("parent")})
        self.pool.sort(key=self.score, reverse=True)
        del self.pool[POOL_SIZE:]

    def to_json(self):
        return json.dumps({
            "version": BRAIN_VERSION, "shape": [NN_IN, NN_HID, NN_OUT],
            "next_id": self.next_id, "lives": self.lives,
            "pool": [{"id": g["id"], "parent": g["parent"], "evals": g.get("evals", len(g["fits"])),
                      "fits": [round(f, 1) for f in g["fits"]],
                      "w": [round(x, 5) for x in g["w"]]} for g in self.pool],
        })

    def load(self, path=BRAIN_FILE):
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            print("No saved bot brains yet: neural bots start from scratch.")
            return
        except (OSError, ValueError):
            data = None

        migrated = False
        if (isinstance(data, dict) and data.get("version") == 1
                and data.get("shape") == [V1_IN, NN_HID, V1_OUT]):
            v1_params = NN_HID * V1_IN + NN_HID + V1_OUT * NN_HID + V1_OUT
            for g in data["pool"]:
                if len(g.get("w", [])) == v1_params:
                    g["w"] = migrate_v1(g["w"])
            data["version"], data["shape"] = BRAIN_VERSION, [NN_IN, NN_HID, NN_OUT]
            migrated = True

        if (not isinstance(data, dict) or data.get("version") != BRAIN_VERSION
                or data.get("shape") != [NN_IN, NN_HID, NN_OUT]):
            backup = path + ".old"
            try:
                os.replace(path, backup)
            except OSError:
                pass
            print(f"bots_brain.json doesn't match this version; moved it to {backup} and starting fresh.")
            return
        self.pool = [g for g in data["pool"] if len(g.get("w", [])) == NN_PARAMS and g.get("fits")]
        for g in self.pool:
            g.setdefault("evals", len(g["fits"]))
        self.next_id = data.get("next_id", 1)
        self.lives = data.get("lives", 0)
        self.pool.sort(key=self.score, reverse=True)
        print(f"Loaded {len(self.pool)} bot brains (learned from {self.lives} lives).")
        if migrated:
            print("Upgraded them to the new version: they keep what they knew and can now learn "
                  "to eject mass, shoot viruses, sense split attacks and brake.")
            self.dirty = True

    def summary(self):
        neural = [r[1] for r in self.recent if r[0] == "neural"]
        classic = [r[1] for r in self.recent if r[0] == "classic"]
        avg = lambda xs: f"{sum(xs) / len(xs):.0f}" if xs else "–"
        text = f"{self.lives} lives learned from, {len(self.pool)} brains in the pool."
        if self.pool:
            g = self.pool[0]
            text += (f" Best brain #{g['id']}: average peak mass {sum(g['fits']) / len(g['fits']) + START_MASS:.0f}"
                     f" over {len(g['fits'])} {'life' if len(g['fits']) == 1 else 'lives'}.")
        proven = [r[1] for r in self.recent if r[0] == "neural" and len(r) > 5 and r[5] == "proven"]
        text += (f" Recent average peak mass: neural {avg(neural)} ({len(neural)} lives; proven brains"
                 f" {avg(proven)}), classic {avg(classic)} ({len(classic)} lives).")
        tricks = [r for r in self.recent if r[0] == "neural"]
        if tricks:
            per100 = lambda i: 100 * sum(r[i] for r in tricks) / len(tricks)
            text += (f" Tricks per 100 neural lives: {per100(2):.0f} split kills,"
                     f" {per100(3):.0f} virus hits, {per100(4):.0f} mass ejects.")
        return text


BRAIN = Brain()


def save_brain(text):
    tmp = BRAIN_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, BRAIN_FILE)


def ensure_brain():
    """Carga bots_brain.json la primera vez que se necesita un bot de IA en una partida."""
    global BRAIN_ACTIVE
    if not BRAIN_ACTIVE:
        BRAIN.load()
        BRAIN_ACTIVE = True


def brain_file_info():
    """Resumen corto del archivo de IA, sin cargarlo, para el menú de inicio."""
    try:
        with open(BRAIN_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        return f"entrenada con {data.get('lives', 0)} vidas ({len(data.get('pool', []))} cerebros guardados)"
    except FileNotFoundError:
        return "sin entrenar todavía (no hay bots_brain.json)"
    except (OSError, ValueError):
        return "bots_brain.json no se puede leer"


def brain_snapshot():
    """Devuelve el JSON del cerebro si ha cambiado (llamar con el lock cogido)."""
    if not BRAIN_ACTIVE or not BRAIN.dirty:
        return None
    BRAIN.dirty = False
    return BRAIN.to_json()


def finish_life(p):
    """Cierra la «vida» de un bot y, si es neuronal, enseña el resultado a la reserva."""
    if p["evaluated"]:
        return
    p["evaluated"] = True
    growth = p["max_mass"] - START_MASS
    bonus = min(p.get("life_bonus", 0.0), max(growth, 50.0))
    trial = p["genome"].get("trial", "child") if p["kind"] == "neural" and p["genome"] else ""
    life = (p["kind"], p["max_mass"], p.get("life_split_kills", 0),
            p.get("life_virus_hits", 0), p.get("life_ejects", 0),
            "proven" if trial in ("retest", "elite") else "new")
    BRAIN.recent.append(life)
    BRAIN.round_lives.append(life)
    if p["kind"] == "neural" and p["genome"]:
        BRAIN.record(p["genome"], growth + bonus)


def neural_think(p, now):
    if now < p["next_think"]:
        return
    p["next_think"] = now + random.uniform(0.15, 0.25)
    if p["genome"] is None:
        p["genome"] = BRAIN.assign()
    me = max(p["cells"], key=lambda c: c["m"])
    feats, glob = sense(p, me, now)
    w = p["genome"]["w"]

    outs = []
    for s in range(SECTORS):
        left, right = feats[(s - 1) % SECTORS], feats[(s + 1) % SECTORS]
        x = feats[s] + [(a + b) * 0.5 for a, b in zip(left, right)] + glob
        outs.append(forward(w, x))

    best = max(range(SECTORS), key=lambda s: outs[s][0])
    top = outs[best][0]
    vx = vy = 0.0
    for s in range(SECTORS):
        k = math.exp(max(-20.0, (outs[s][0] - top) * 3))
        vx += k * SECTOR_DIRS[s][0]
        vy += k * SECTOR_DIRS[s][1]
    n = math.hypot(vx, vy)
    if n < 1e-6:
        vx, vy, n = SECTOR_DIRS[best][0], SECTOR_DIRS[best][1], 1.0

    _, split_o, eject_o, brake_o = outs[best]
    # Frenar: con 0 apunta lejos (como antes); cuanto más alto, más cerca pone el objetivo
    dist = 10 + 590 / (1 + math.exp(brake_o - 3))
    tx, ty = me["x"] + vx / n * dist, me["y"] + vy / n * dist
    p["target"] = (clamp(tx, 0, WORLD), clamp(ty, 0, WORLD))

    # Dividirse: como un humano que pulsa Espacio una o varias veces seguidas
    if split_o > 0 and glob[2] and now - p.get("last_split", 0.0) > 0.5:
        p["split_req"] = 1 + (split_o > 1.5) + (split_o > 3.0)
        p["last_split"] = now

    # Soltar masa: como mantener pulsada la W mientras dure la decisión
    p["eject"] = eject_o > 0 and glob[5] > 0

ROUND_SECONDS = 120   # duración real de cada ronda de entrenamiento


class TrainLog:
    """Escribe el registro del entrenamiento en pantalla, en training_log.txt y en training_log.csv."""
    CSV_COLUMNS = ["time", "session", "round", "real_min", "sim_min", "neural_lives", "classic_lives",
                   "neural_avg_peak", "classic_avg_peak", "proven_lives", "proven_avg_peak",
                   "mutant_lives", "mutant_avg_peak", "best_life_peak", "split_kills_per100",
                   "virus_hits_per100", "ejects_per100", "best_brain_id", "best_brain_avg_peak",
                   "new_brains_in_pool", "total_lives"]

    def __init__(self):
        self.round = 0
        self.record = 0.0
        self.total_sim = 0.0
        self.best_id = None
        self.session = time.strftime("%Y-%m-%d %H:%M")
        try:
            self.txt = open(TRAIN_LOG_FILE, "a", encoding="utf-8")
            header = ",".join(self.CSV_COLUMNS)
            if os.path.exists(TRAIN_CSV_FILE):
                with open(TRAIN_CSV_FILE, encoding="utf-8") as fh:
                    if fh.readline().strip() != header:
                        # Columnas antiguas: se guarda aparte para no mezclar formatos
                        os.replace(TRAIN_CSV_FILE, TRAIN_CSV_FILE[:-4] + time.strftime("_before_%Y%m%d-%H%M.csv"))
            new_csv = not os.path.exists(TRAIN_CSV_FILE)
            self.csv = open(TRAIN_CSV_FILE, "a", encoding="utf-8")
            if new_csv:
                self.csv.write(header + "\n")
        except OSError as e:
            print("Couldn't open the training log files:", e)
            self.txt = self.csv = None

    def line(self, text=""):
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        out = f"[{stamp}] {text}" if text else ""
        print(out, flush=True)
        if self.txt:
            self.txt.write(out + "\n")
            self.txt.flush()

    def session_start(self, mode, minutes, neural, classic):
        limit = f"{minutes:g} real {'minute' if minutes == 1 else 'minutes'}" if minutes else "until Ctrl+C"
        self.line()
        self.line("=" * 60)
        self.line(f"TRAINING SESSION STARTED ({mode}, {limit})")
        self.line(f"  Bots per world: {neural} neural, {classic} classic")
        self.line(f"  Bonuses: split kill x{SPLIT_KILL_BONUS:g} of eaten mass, virus hit +{VIRUS_HIT_BONUS:g}")
        self.line(f"  Selection: a brain's score counts {PRIOR_LIVES} extra average lives ({PRIOR_FITNESS}), "
                  f"keeps its last {FITS_KEPT} lives")
        self.line(f"  Rules: eat ratio {EAT_RATIO:g}, mass decay {DECAY_PER_SEC:g}/s")
        self.line(f"  Starting point: {BRAIN.lives} lives learned from, {len(BRAIN.pool)} brains in the pool")
        self.line("=" * 60)
        if BRAIN.pool:
            self.best_id = BRAIN.pool[0]["id"]

    def round_start(self, workers=1):
        self.round += 1
        where = f" on {workers} cores" if workers > 1 else ""
        self.line(f"── Round {self.round} started{where}")

    def round_end(self, lives, real_secs, sim_secs, pool_before, partial=False):
        self.total_sim += sim_secs
        neural = [r for r in lives if r[0] == "neural"]
        classic = [r for r in lives if r[0] == "classic"]
        avg = lambda xs: sum(r[1] for r in xs) / len(xs) if xs else 0.0
        per100 = lambda i: 100 * sum(r[i] for r in neural) / len(neural) if neural else 0.0
        n_avg, c_avg = avg(neural), avg(classic)
        proven = [r for r in neural if len(r) > 5 and r[5] == "proven"]
        mutants = [r for r in neural if not (len(r) > 5 and r[5] == "proven")]
        p_avg, m_avg = avg(proven), avg(mutants)
        best_life = max((r[1] for r in lives), default=0.0)
        best_kind = next((r[0] for r in lives if r[1] == best_life), "")
        new_in_pool = len({g["id"] for g in BRAIN.pool} - pool_before)
        top = BRAIN.pool[0] if BRAIN.pool else None
        top_avg = sum(top["fits"]) / len(top["fits"]) + START_MASS if top else 0.0

        title = "stopped early" if partial else "finished"
        self.line(f"── Round {self.round} {title}: {real_secs / 60:.1f} real min, "
                  f"{sim_secs / 60:.0f} simulated min")
        self.line(f"   Lives: {len(neural)} neural, {len(classic)} classic")
        if neural and classic:
            self.line(f"   Average peak mass: neural {n_avg:.0f}, classic {c_avg:.0f} "
                      f"(neural at {100 * n_avg / max(c_avg, 1):.0f}% of classic)")
        elif neural:
            self.line(f"   Average peak mass: neural {n_avg:.0f}")
        if proven:
            vs = f" ({100 * p_avg / max(c_avg, 1):.0f}% of classic)" if classic else ""
            self.line(f"   Proven brains (re-tests of the pool): {p_avg:.0f} over {len(proven)} lives{vs}")
        if mutants:
            self.line(f"   New mutants being tried out: {m_avg:.0f} over {len(mutants)} lives")
        if lives:
            self.line(f"   Best life this round: {best_life:.0f} ({best_kind})")
        if neural:
            self.line(f"   Tricks per 100 neural lives: {per100(2):.0f} split kills, "
                      f"{per100(3):.0f} virus hits, {per100(4):.0f} mass ejects")
        if top:
            self.line(f"   Pool: {new_in_pool} new {'brain' if new_in_pool == 1 else 'brains'} entered "
                      f"the top {POOL_SIZE}; best is #{top['id']} "
                      f"(average peak {top_avg:.0f} over {len(top['fits'])} "
                      f"{'life' if len(top['fits']) == 1 else 'lives'})")
        if top and top["id"] != self.best_id:
            self.line(f"   ★ NEW BEST BRAIN: #{top['id']}")
            self.best_id = top["id"]
        if best_kind == "neural" and best_life > self.record:
            if self.record:
                self.line(f"   ★ NEW SESSION RECORD for a neural bot: {best_life:.0f} (was {self.record:.0f})")
            self.record = best_life
        h, m = divmod(int(self.total_sim // 60), 60)
        self.line(f"   Total: {BRAIN.lives} lives learned from, {h}h{m:02d} simulated this session")

        if self.csv:
            row = [time.strftime("%Y-%m-%d %H:%M:%S"), self.session, self.round, f"{real_secs / 60:.2f}",
                   f"{sim_secs / 60:.1f}", len(neural), len(classic), f"{n_avg:.0f}", f"{c_avg:.0f}",
                   len(proven), f"{p_avg:.0f}", len(mutants), f"{m_avg:.0f}",
                   f"{best_life:.0f}", f"{per100(2):.1f}", f"{per100(3):.1f}", f"{per100(4):.1f}",
                   top["id"] if top else "", f"{top_avg:.0f}", new_in_pool, BRAIN.lives]
            self.csv.write(",".join(str(x) for x in row) + "\n")
            self.csv.flush()

    def session_end(self, real_secs, stopped):
        h, m = divmod(int(self.total_sim // 60), 60)
        self.line("=" * 60)
        self.line(f"TRAINING SESSION {'STOPPED' if stopped else 'FINISHED'} after {real_secs / 60:.1f} real minutes, "
                  f"{self.round} {'round' if self.round == 1 else 'rounds'}")
        self.line(f"  Simulated {h}h{m:02d} of play ({self.total_sim / max(real_secs, 1e-9):.0f}x speed)")
        self.line(f"  {BRAIN.summary()}")
        self.line(f"  Brains saved to {BRAIN_FILE}")
        self.line("=" * 60)
        for fh in (self.txt, self.csv):
            if fh:
                fh.close()


def _setup_training_world(neural, classic):
    players.clear()
    food.clear()
    viruses.clear()
    ejected.clear()
    for _ in range(FOOD_COUNT):
        spawn_food()
    for _ in range(VIRUS_COUNT):
        viruses.append(new_virus())
    for kind, n in (("neural", neural), ("classic", classic)):
        for _ in range(n):
            create_player(unique_name(random.choice(BOT_NAMES)), random_color(), bot=True, kind=kind)


def train(minutes, neural=TRAIN_NEURAL_BOTS, classic=TRAIN_CLASSIC_BOTS):
    """Partidas solo de bots, sin red y lo más rápido posible, para que aprendan."""
    global clock, TRAINING
    sim = [0.0]
    clock = lambda: sim[0]
    TRAINING = True
    BRAIN.load()
    log = TrainLog()
    log.session_start("1 core", minutes, neural, classic)
    _setup_training_world(neural, classic)

    start = time.perf_counter()
    stopped = False
    try:
        while not minutes or time.perf_counter() - start < minutes * 60:
            log.round_start()
            BRAIN.round_lives = []
            pool_before = {g["id"] for g in BRAIN.pool}
            r_start, s_start = time.perf_counter(), sim[0]
            try:
                while time.perf_counter() - r_start < ROUND_SECONDS:
                    if minutes and time.perf_counter() - start >= minutes * 60:
                        break
                    sim[0] += DT
                    step()
            except KeyboardInterrupt:
                stopped = True
            log.round_end(BRAIN.round_lives, time.perf_counter() - r_start, sim[0] - s_start,
                          pool_before, partial=stopped)
            save_brain(BRAIN.to_json())
            if stopped:
                break
    except KeyboardInterrupt:
        stopped = True
    save_brain(BRAIN.to_json())
    log.session_end(time.perf_counter() - start, stopped)


def _ignore_sigint():
    import signal
    signal.signal(signal.SIGINT, signal.SIG_IGN)


def _train_worker(job):
    """Se ejecuta en otro proceso: entrena un mundo propio durante unos segundos."""
    global clock, TRAINING
    pool, next_id, seconds, seed, neural, classic = job
    random.seed(seed)
    sim = [0.0]
    clock = lambda: sim[0]
    TRAINING = True
    BRAIN.__init__()
    BRAIN.pool = pool
    BRAIN.next_id = next_id
    _setup_training_world(neural, classic)
    start = time.perf_counter()
    while time.perf_counter() - start < seconds:
        sim[0] += DT
        step()
    return {"pool": BRAIN.pool, "next_id": BRAIN.next_id, "lives": BRAIN.lives,
            "round_lives": BRAIN.round_lives, "sim": sim[0]}


def _merge_results(results, id_base):
    """Junta lo que ha aprendido cada núcleo en una sola reserva de cerebros."""
    by_id = {g["id"]: dict(g) for g in BRAIN.pool}
    original = {g["id"]: (list(g["fits"]), g.get("evals", len(g["fits"]))) for g in BRAIN.pool}
    renumber = {}
    lives = []
    for res in results:
        BRAIN.lives += res["lives"]
        BRAIN.recent.extend(res["round_lives"])
        lives.extend(res["round_lives"])
        for g in res["pool"]:
            gid = g["id"]
            if gid in original:
                old_fits, old_evals = original[gid]
                added = g.get("evals", len(g["fits"])) - old_evals
                if added > 0:
                    merged = by_id[gid]
                    merged["fits"] = (merged["fits"] + g["fits"][-min(added, FITS_KEPT):])[-FITS_KEPT:]
                    merged["evals"] = merged.get("evals", len(old_fits)) + added
            elif gid >= id_base:
                if gid not in renumber:
                    renumber[gid] = BRAIN.next_id
                    BRAIN.next_id += 1
                    fresh = dict(g)
                    fresh["id"] = renumber[gid]
                    by_id[fresh["id"]] = fresh
    BRAIN.pool = sorted(by_id.values(), key=BRAIN.score, reverse=True)[:POOL_SIZE]
    BRAIN.dirty = True
    return lives


def train_parallel(minutes, workers, neural=TRAIN_NEURAL_BOTS, classic=TRAIN_CLASSIC_BOTS):
    """Varios mundos a la vez, uno por núcleo; al final de cada ronda se juntan los mejores cerebros."""
    import multiprocessing as mp
    BRAIN.load()
    log = TrainLog()
    log.session_start(f"{workers} cores", minutes, neural, classic)
    log.line(f"  Each core trains its own world; results are combined every {ROUND_SECONDS / 60:g} minutes.")
    log.line("  Ctrl+C stops: the round in progress is lost, everything before it is saved.")
    start = time.perf_counter()
    stopped = False
    with mp.Pool(workers, initializer=_ignore_sigint) as procs:
        try:
            while True:
                elapsed = time.perf_counter() - start
                if minutes and elapsed >= minutes * 60:
                    break
                secs = ROUND_SECONDS if not minutes else min(ROUND_SECONDS, minutes * 60 - elapsed)
                log.round_start(workers)
                pool_before = {g["id"] for g in BRAIN.pool}
                id_base = BRAIN.next_id + 10_000_000
                jobs = [(BRAIN.pool, id_base + i * 10_000_000, secs, random.randrange(1 << 30), neural, classic)
                        for i in range(workers)]
                r_start = time.perf_counter()
                results = procs.map_async(_train_worker, jobs).get(timeout=secs + 600)
                lives = _merge_results(results, id_base)
                save_brain(BRAIN.to_json())
                log.round_end(lives, time.perf_counter() - r_start, sum(r["sim"] for r in results),
                              pool_before)
        except KeyboardInterrupt:
            stopped = True
            log.line(f"── Round {log.round} interrupted: its results are discarded.")
            procs.terminate()
    save_brain(BRAIN.to_json())
    log.session_end(time.perf_counter() - start, stopped)


# ───────────────────────── Bucle de juego ─────────────────────────
def step():
    now = clock()
    for pid in [pid for pid, p in players.items()
                if not p["bot"] and now - p["last_seen"] > PLAYER_TIMEOUT
                and not (p.get("away") and p["away"]["until"] > now)]:
        del players[pid]

    for p in players.values():
        if not p["cells"] or p.get("frozen") or is_away(p):
            continue
        if p["bot"]:
            if p["kind"] == "neural":
                neural_think(p, now)
            else:
                classic_think(p, now)
        if p["split_req"] > 0:
            p["split_req"] -= 1
            split_player(p, now)
        if p["eject"] and now - p["last_eject"] >= 0.1:
            p["last_eject"] = now
            eject_mass(p, now)
        move_player(p, now)
        eat_food(p)
        limit_size(p)

    update_ejected()
    update_viruses()
    eat_ejected(now)
    virus_hits(now)
    player_collisions()
    check_deaths(now)
    replenish()


def game_loop():
    nxt = time.perf_counter()
    last_save = time.perf_counter()
    while True:
        try:
            with lock:
                if PAUSE is not None and PAUSE["until"] is not None and time.monotonic() >= PAUSE["until"]:
                    resume_game()
                    print("\nThe pause is over: the game has resumed.\n> ", end="", flush=True)
                if PAUSE is None:
                    step()
        except Exception:
            traceback.print_exc()
        if BRAIN_ACTIVE and time.perf_counter() - last_save > SAVE_BRAIN_EVERY:
            last_save = time.perf_counter()
            with lock:
                text = brain_snapshot()
            if text:
                try:
                    save_brain(text)
                except OSError as e:
                    print("Couldn't save the bot brains:", e)
        nxt += DT
        delay = nxt - time.perf_counter()
        if delay > 0:
            time.sleep(delay)
        else:
            nxt = time.perf_counter()


# ───────────────────────── Estado para el cliente ─────────────────────────
def build_view(cx, cy, vw, vh, me=None):
    """Lo que se ve desde el punto (cx, cy): un rectángulo de 2·vw × 2·vh."""
    now = clock()
    x0, x1, y0, y1 = cx - vw, cx + vw, cy - vh, cy + vh

    def visible(x, y, r):
        return x + r > x0 and x - r < x1 and y + r > y0 and y - r < y1

    out_players = []
    for q in players.values():
        cs = []
        for c in q["cells"]:
            r = radius(c["m"])
            if q is me or visible(c["x"], c["y"], r):
                cs.append([c["id"], round(c["x"], 1), round(c["y"], 1), round(r, 1)])
        if cs:
            entry = {"id": q["id"], "n": q["name"], "c": q["color"], "cells": cs}
            if is_away(q):
                entry["a"] = 1          # ausente: se dibuja translúcido
            elif shielded(q, now):
                entry["s"] = 1          # con escudo: se dibuja con un aro
            out_players.append(entry)

    ranking = sorted((q for q in players.values() if q["cells"]), key=total_mass, reverse=True)
    return {
        "players": out_players,
        "food": [[round(f["x"]), round(f["y"]), f["h"]] for f in food if visible(f["x"], f["y"], 10)],
        "ejected": [[e["id"], round(e["x"], 1), round(e["y"], 1), e["color"]]
                    for e in ejected if visible(e["x"], e["y"], 20)],
        "viruses": [[v["id"], round(v["x"], 1), round(v["y"], 1), round(radius(v["m"]), 1)]
                    for v in viruses if visible(v["x"], v["y"], radius(v["m"]))],
        "lb": [dict({"id": q["id"], "n": q["name"], "m": int(total_mass(q))}, **({"a": 1} if is_away(q) else {}))
               for q in ranking[:10]],
        "rank": next((i + 1 for i, q in enumerate(ranking) if q is me), 0),
        "paused": pause_info(),
        "world": WORLD,
    }


def build_state(p, vw, vh):
    cx, cy = center(p) if p["cells"] else p["last_pos"]
    out = build_view(cx, cy, vw, vh, me=p)
    out["mass"] = int(total_mass(p))
    return out


def build_spectator_view(follow, overview, vw, vh):
    """Lo que ve un espectador: sigue a un jugador (o al primero) o mira el mapa entero."""
    alive = sorted((q for q in players.values() if q["cells"] and not is_away(q)), key=total_mass, reverse=True)
    if overview or not alive:
        half = WORLD / 2
        out = build_view(half, half, half + 200, half + 200)
        out["cam"] = [half, half]
        out["focus"] = None
        return out
    target = next((q for q in alive if q["id"] == follow), alive[0])
    cx, cy = center(target)
    out = build_view(cx, cy, vw, vh)
    out["cam"] = [round(cx, 1), round(cy, 1)]
    out["focus"] = {"id": target["id"], "n": target["name"], "m": int(total_mass(target)),
                    "r": round(sum(radius(c["m"]) for c in target["cells"]), 1),
                    "pos": alive.index(target) + 1}
    return out


def handle(data, ip="?"):
    kind = data.get("type")
    now = clock()

    reason = ip_ban_reason(ip)
    if reason is not None:
        return {"error": "ip_banned", "reason": reason}

    if kind == "info":
        return {"password": ACCESS_PASSWORD is not None and not is_trusted(ip)}

    if kind == "join":
        refused = check_password(data, ip)
        if refused:
            return refused
        wanted = str(data.get("name") or "").strip()[:15] or "Jugador"
        if wanted.lower() in banned:
            return {"error": "banned", "reason": banned[wanted.lower()]}
        old = players.get(str(data.get("id")))
        if old and not old["bot"]:
            del players[old["id"]]
        name = str(data.get("name") or "").strip()[:15] or "Jugador"
        color = data.get("color")
        if not isinstance(color, str) or not HEX_COLOR.match(color):
            color = random_color()
        p = create_player(unique_name(name), color)
        p["ip"] = ip
        return {"id": p["id"], "world": WORLD, "name": p["name"]}

    pid = data.get("id")
    if isinstance(pid, str) and pid in kicked:
        return {"error": "kicked", "reason": kicked.pop(pid)}
    p = players.get(pid) if isinstance(pid, str) else None
    if p is None or p["bot"]:
        return {"error": "unknown_player"}

    if kind == "leave":
        del players[pid]
        return {"ok": True}

    if kind == "update":
        p["last_seen"] = now
        if not p["alive"]:
            return {"dead": p["death"]}
        vw = clamp(num(data.get("vw")) or 1200, 200, 4000)
        vh = clamp(num(data.get("vh")) or 800, 200, 4000)
        if PAUSE is not None:
            p["eject"] = False
            return build_state(p, vw, vh)
        tx, ty = num(data.get("tx")), num(data.get("ty"))
        if tx is not None and ty is not None:
            p["target"] = (clamp(tx, -500, WORLD + 500), clamp(ty, -500, WORLD + 500))
        split = int(clamp(num(data.get("split")) or 0, 0, 4))
        p["split_req"] = min(4, p["split_req"] + split)
        p["eject"] = bool(data.get("eject"))
        vw = clamp(num(data.get("vw")) or 1200, 200, 4000)
        vh = clamp(num(data.get("vh")) or 800, 200, 4000)
        return build_state(p, vw, vh)

    return {"error": "bad_request"}


# ───────────────────────── Pausa ─────────────────────────
DEFAULT_PAUSE_REASON = "El administrador ha pausado la partida."


def pause_game(reason, seconds=None):
    """Pausa la partida (o cambia el motivo y la duración si ya lo estaba)."""
    global PAUSE
    now = time.monotonic()
    since = PAUSE["since"] if PAUSE is not None else now
    PAUSE = {"reason": reason, "since": since, "until": now + seconds if seconds else None}


def resume_game():
    global PAUSE, _paused_total
    if PAUSE is not None:
        _paused_total += time.monotonic() - PAUSE["since"]
        PAUSE = None


def pause_info():
    if PAUSE is None:
        return None
    left = None if PAUSE["until"] is None else max(0, int(PAUSE["until"] - time.monotonic()))
    return {"reason": PAUSE["reason"], "left": left}


def parse_duration(text):
    """«30s», «5m», «1h» o un número suelto (minutos) → segundos. None si no es una duración."""
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([smh]?)", text.lower())
    if not m:
        return None
    value = float(m.group(1))
    return value * {"s": 1, "m": 60, "h": 3600, "": 60}[m.group(2)]


def fmt_duration(seconds):
    seconds = int(round(seconds))
    if seconds < 60:
        return f"{seconds} s"
    m, s_ = divmod(seconds, 60)
    if m < 60:
        return f"{m} min" + (f" {s_} s" if s_ else "")
    h, m = divmod(m, 60)
    return f"{h} h" + (f" {m} min" if m else "")


# ───────────────────────── Admin console ─────────────────────────
kicked = {}   # id → reason (shown to the player on their next request)
banned = {}   # lowercase name → reason

# Clave de acceso: si no es None, hay que darla para entrar en la partida
ACCESS_PASSWORD = None
MAX_LOGIN_FAILS = 5          # intentos fallidos seguidos desde un mismo equipo…
LOGIN_LOCK_SECONDS = 30      # …antes de tener que esperar esto
failed_logins = {}           # ip → [fallos seguidos, bloqueado hasta]

# IPs bloqueadas y de confianza (no necesitan clave). Se guardan en access.json junto con
# los vetos por nombre, así que siguen activos al reiniciar el servidor.
ip_bans = {}                 # red («192.168.1.50/32», «192.168.1.0/24»…) → motivo
trusted_ips = []             # redes que entran sin clave
_net_cache = {}


def parse_net(text):
    """Convierte «192.168.1.50» o «192.168.1.0/24» en una red. Lanza ValueError si no es válida."""
    net = ipaddress.ip_network(text.strip(), strict=False)
    if net.version == 6 and net.prefixlen == 128 and net.network_address.ipv4_mapped:
        net = ipaddress.ip_network(str(net.network_address.ipv4_mapped))
    return net


def net_text(net):
    """Una IP suelta se muestra sin «/32»."""
    return str(net.network_address) if net.num_addresses == 1 else str(net)


def _net(text):
    net = _net_cache.get(text)
    if net is None:
        net = _net_cache[text] = parse_net(text)
    return net


def _addr(ip):
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return None
    if addr.version == 6 and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr


def ip_ban_reason(ip):
    """Motivo del bloqueo si esa IP está bloqueada; None si no."""
    addr = _addr(ip)
    if addr is None:
        return None
    for text, reason in ip_bans.items():
        net = _net(text)
        if addr.version == net.version and addr in net:
            return reason
    return None


def is_trusted(ip):
    addr = _addr(ip)
    if addr is None:
        return False
    return any(addr.version == _net(t).version and addr in _net(t) for t in trusted_ips)


def load_access():
    try:
        with open(ACCESS_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return
    except (OSError, ValueError):
        print("access.json can't be read; starting without saved bans or trusted IPs.")
        return
    for text, reason in (data.get("ip_bans") or {}).items():
        try:
            ip_bans[net_text(parse_net(text))] = str(reason)
        except ValueError:
            pass
    for text in data.get("trusted_ips") or []:
        try:
            t = net_text(parse_net(text))
            if t not in trusted_ips:
                trusted_ips.append(t)
        except ValueError:
            pass
    for name, reason in (data.get("name_bans") or {}).items():
        banned[str(name).lower()] = str(reason)


def save_access():
    data = {"ip_bans": ip_bans, "trusted_ips": trusted_ips, "name_bans": banned}
    tmp = ACCESS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, ACCESS_FILE)


def check_password(data, ip):
    """Devuelve None si puede entrar, o la respuesta de error que hay que darle."""
    if ACCESS_PASSWORD is None or is_trusted(ip):
        return None
    now = time.monotonic()
    entry = failed_logins.setdefault(ip, [0, 0.0])
    if entry[1] > now:
        return {"error": "too_many_attempts", "wait": int(entry[1] - now) + 1}
    given = data.get("password")
    if not isinstance(given, str) or not given:
        return {"error": "bad_password", "left": MAX_LOGIN_FAILS - entry[0]}   # sin clave: no cuenta como intento
    if hmac.compare_digest(given.encode("utf-8"), ACCESS_PASSWORD.encode("utf-8")):
        failed_logins.pop(ip, None)
        return None
    entry[0] += 1
    if entry[0] >= MAX_LOGIN_FAILS:
        entry[0], entry[1] = 0, now + LOGIN_LOCK_SECONDS
        print(f"\nToo many wrong passwords from {ip}: blocked for {LOGIN_LOCK_SECONDS} s.")
        return {"error": "too_many_attempts", "wait": LOGIN_LOCK_SECONDS}
    return {"error": "bad_password", "left": MAX_LOGIN_FAILS - entry[0]}

# Reasons shown to players default to Spanish, since the game UI is in Spanish.
DEFAULT_KICK_REASON = "Te ha expulsado el administrador."
DEFAULT_BAN_REASON = "Este nombre tiene prohibida la entrada."
DEFAULT_IP_BAN_REASON = "Tu conexión tiene prohibida la entrada a esta partida."

ADMIN_HELP = """
Admin commands (put names with spaces in quotes):

  list                          Connected players, mass and status
  status                        Server summary

  pause [time] [reason]         Freeze the game for everyone (pause 5m dinner,
                                pause 30s, pause brb). Without a time it lasts
                                until "resume". Run again to change time or reason.
  resume                        Unfreeze the game

  mass <player> <value>         Set a player's total mass
  give <player> <amount|%>      Add mass           (give ana 500, give ana 50%)
  shrink <player> <amount|%>    Remove mass        (shrink luis 30%)
  kill <player>                 Kill the player
  split <player>                Force the player to split
  reset [player]                Back to starting mass in a new spot

  freeze <player>               Can't move (run again to unfreeze)
  god <player>                  Can't be eaten (run again to turn off)
  speed <player> <multiplier>   Change speed (1 = normal, 0.1 to 5)
  tp <player> <x> <y>           Teleport to coordinates
  tp <player> <other player>    Teleport next to another player
  rename <player> <name>        Change the player's name
  color <player> <#rrggbb>      Change the player's color

  kick <player> [reason]        Remove from the game (they can rejoin)
  ban <name> [reason]           Block that name from joining and kick it
  unban <name>                  Lift the ban
  ipban <ip|range|player> [reason]
                                Block an IP or a range (192.168.1.50, 192.168.1.0/24),
                                or the IP of a connected player. Kicks them at once.
  ipunban <ip|range>            Lift an IP ban
  ipbans                        List IP bans
  trust <ip|range|player>       That IP can join without the password
  untrust <ip|range>            It needs the password again
  trusted                       List IPs that don't need the password
  password                      Show the access password
  password <new password>       Set or change it (players already inside stay)
  password off                  Remove it: anyone on your network can join

  bots <n> [neural|classic]     Set how many bots of that type (default: neural)
  brain                         How the learning bots are doing
  brain save                    Save the bot brains now
  brain reset                   Forget everything learned (keeps a backup)
  food <n>                      Set the amount of food on the map
  viruses <n>                   Set the number of viruses
  rules                         Show the game rules that can be changed live
  rule <name> <value>           Change one (rule speed 800, rule world 8000)
  rule <name> default           Back to its default value

<player> can be a name (a prefix works: "ana" finds "Anabel"),
an id from "list", or a group: all, bots, humans.
""".strip("\n")


class AdminError(Exception):
    pass


def find_targets(token):
    t = token.lower()
    if t == "all":
        found = list(players.values())
    elif t == "bots":
        found = [p for p in players.values() if p["bot"]]
    elif t == "humans":
        found = [p for p in players.values() if not p["bot"]]
    elif token in players:
        found = [players[token]]
    else:
        found = [p for p in players.values() if p["name"].lower() == t]
        if not found:
            found = [p for p in players.values() if p["name"].lower().startswith(t)]
        if len(found) > 1:
            names = ", ".join(f"{p['name']} ({p['id']})" for p in found)
            raise AdminError(f'"{token}" matches several players: {names}. Use the id.')
    if not found:
        raise AdminError(f'No player matches "{token}". Type "list".')
    return found


def find_one(token):
    found = find_targets(token)
    if len(found) > 1:
        raise AdminError("This command only works on one player, not a group.")
    return found[0]


def need(args, n, usage):
    if len(args) < n:
        raise AdminError(f"Usage: {usage}")


def parse_number(text, what="number"):
    v = num(text)
    if v is None:
        raise AdminError(f'"{text}" is not a valid {what}.')
    return v


def parse_amount(text, total):
    if text.endswith("%"):
        return total * parse_number(text[:-1], "percentage") / 100
    return parse_number(text)


def set_total_mass(p, target):
    total = total_mass(p)
    if total <= 0:
        raise AdminError(f"{p['name']} is dead right now.")
    target = max(1.0, target)
    f = target / total
    for c in p["cells"]:
        c["m"] = clamp(c["m"] * f, 1.0, MAX_CELL_MASS)
    return int(total), int(total_mass(p))


def alive_targets(token):
    found = [p for p in find_targets(token) if p["cells"]]
    if not found:
        raise AdminError("None of those players are alive right now.")
    return found


def describe(found):
    if len(found) <= 4:
        return ", ".join(p["name"] for p in found)
    return f"{len(found)} players"


def cmd_help(args):
    return ADMIN_HELP


def cmd_list(args):
    if not players:
        return "Nobody is in the game."
    rows = sorted(players.values(), key=total_mass, reverse=True)
    lines = [f"{'ID':<14} {'NAME':<16} {'TYPE':<7} {'IP':<15} {'MASS':>7} {'CELLS':>5}  STATUS"]
    for p in rows:
        flags = []
        if not p["cells"]:
            flags.append("dead")
        if p.get("frozen"):
            flags.append("frozen")
        if p.get("god"):
            flags.append("god")
        if p.get("speed_mult", 1.0) != 1.0:
            flags.append(f"speed x{p['speed_mult']:g}")
        if p["bot"] and p["kind"] == "neural" and p["genome"]:
            flags.append(f"brain #{p['genome']['id']}")
        if not p["bot"] and is_trusted(p.get("ip", "")):
            flags.append("trusted IP")
        ip = "-" if p["bot"] else p.get("ip", "?")
        lines.append(f"{p['id']:<14} {p['name']:<16} {p['kind'] if p['bot'] else 'human':<7} {ip:<15} "
                     f"{int(total_mass(p)):>7} {len(p['cells']):>5}  {', '.join(flags)}")
    return "\n".join(lines)


def cmd_pause(args):
    seconds = None
    if args:
        seconds = parse_duration(args[0])
        if seconds is not None:
            args = args[1:]
            if seconds <= 0:
                raise AdminError("The pause has to last more than 0 seconds.")
    reason = " ".join(args).strip() or (PAUSE["reason"] if PAUSE else DEFAULT_PAUSE_REASON)
    was_paused = PAUSE is not None
    pause_game(reason, seconds)
    how_long = f"for {fmt_duration(seconds)}" if seconds else 'until you type "resume"'
    verb = "Pause updated" if was_paused else "Game paused"
    return f'{verb} {how_long}. Players see: "{reason}"'


def cmd_resume(args):
    if PAUSE is None:
        raise AdminError("The game isn't paused.")
    resume_game()
    return "Game resumed."


def cmd_status(args):
    humans = sum(1 for p in players.values() if not p["bot"])
    bots = len(players) - humans
    paused = ""
    if PAUSE is not None:
        info = pause_info()
        paused = "PAUSED" + (f" ({fmt_duration(info['left'])} left)" if info["left"] is not None else "") + ". "
    return (paused +f"{humans} {'human' if humans == 1 else 'humans'} and {bots} {'bot' if bots == 1 else 'bots'}. "
            f"Food: {len(food)}/{FOOD_COUNT}. "
            f"Viruses: {len(viruses)}/{VIRUS_COUNT}. Banned: {', '.join(banned) or 'nobody'}.")


def cmd_mass(args):
    need(args, 2, "mass <player> <value>")
    value = parse_number(args[1])
    out = []
    for p in alive_targets(args[0]):
        before, after = set_total_mass(p, value)
        out.append(f"{p['name']}: {before} → {after}")
    return "Mass set. " + "; ".join(out)


def cmd_give(args):
    need(args, 2, "give <player> <amount|%>")
    out = []
    for p in alive_targets(args[0]):
        total = total_mass(p)
        before, after = set_total_mass(p, total + parse_amount(args[1], total))
        out.append(f"{p['name']}: {before} → {after}")
    return "Mass added. " + "; ".join(out)


def cmd_shrink(args):
    need(args, 2, "shrink <player> <amount|%>")
    out = []
    for p in alive_targets(args[0]):
        total = total_mass(p)
        target = max(START_MASS, total - parse_amount(args[1], total))
        before, after = set_total_mass(p, target)
        out.append(f"{p['name']}: {before} → {after}")
    return "Mass removed. " + "; ".join(out)


def cmd_kill(args):
    need(args, 1, "kill <player>")
    found = alive_targets(args[0])
    for p in found:
        p["cells"] = []
    return f"Killed: {describe(found)}. Bots respawn on their own; humans see their death screen."


def cmd_split(args):
    need(args, 1, "split <player>")
    found = alive_targets(args[0])
    now = clock()
    for p in found:
        split_player(p, now)
    return f"Split: {describe(found)}."


def cmd_reset(args):
    found = find_targets(args[0] if args else "all")
    for p in found:
        spawn_player(p)
    return f"Reset to mass {START_MASS}: {describe(found)}."


def toggle(args, key, usage, on_text, off_text):
    need(args, 1, usage)
    found = find_targets(args[0])
    new_value = not all(p.get(key) for p in found)
    for p in found:
        p[key] = new_value
    return f"{on_text if new_value else off_text}: {describe(found)}."


def cmd_freeze(args):
    return toggle(args, "frozen", "freeze <player>", "Frozen", "Unfrozen")


def cmd_god(args):
    return toggle(args, "god", "god <player>", "God mode on", "God mode off")


def cmd_speed(args):
    need(args, 2, "speed <player> <multiplier>")
    mult = clamp(parse_number(args[1]), 0.1, 5.0)
    found = find_targets(args[0])
    for p in found:
        p["speed_mult"] = mult
    return f"Speed x{mult:g}: {describe(found)}."


def cmd_tp(args):
    need(args, 2, "tp <player> <x> <y>  or  tp <player> <other player>")
    found = alive_targets(args[0])
    if len(args) >= 3:
        dest = (clamp(parse_number(args[1]), 0, WORLD), clamp(parse_number(args[2]), 0, WORLD))
        where = f"to ({int(dest[0])}, {int(dest[1])})"
    else:
        other = find_one(args[1])
        if not other["cells"]:
            raise AdminError(f"{other['name']} is dead right now.")
        dest = center(other)
        where = f"next to {other['name']}"
    for p in found:
        cx, cy = center(p)
        for c in p["cells"]:
            r = radius(c["m"])
            c["x"] = clamp(c["x"] - cx + dest[0], r, WORLD - r)
            c["y"] = clamp(c["y"] - cy + dest[1], r, WORLD - r)
            c["vx"] = c["vy"] = 0.0
        p["target"] = dest
    return f"Teleported {describe(found)} {where}."


def cmd_rename(args):
    need(args, 2, "rename <player> <new name>")
    p = find_one(args[0])
    old = p["name"]
    new = " ".join(args[1:]).strip()[:15]
    if not new:
        raise AdminError("The new name can't be empty.")
    if name_taken(new, exclude=p):
        raise AdminError(f'Someone is already called "{new}".')
    p["name"] = new
    return f"{old} is now called {new}."


def cmd_color(args):
    need(args, 2, "color <player> <#rrggbb>")
    if not HEX_COLOR.match(args[1]):
        raise AdminError("The color must look like #rrggbb, for example #ff3366.")
    found = find_targets(args[0])
    for p in found:
        p["color"] = args[1].lower()
    return f"Color changed: {describe(found)}."


def cmd_kick(args):
    need(args, 1, "kick <player> [reason]")
    reason = " ".join(args[1:]) or DEFAULT_KICK_REASON
    found = find_targets(args[0])
    for p in found:
        del players[p["id"]]
        if not p["bot"]:
            kicked[p["id"]] = reason
    return f"Kicked: {describe(found)}."


def cmd_ban(args):
    need(args, 1, "ban <name> [reason]")
    name = args[0].strip().lower()
    reason = " ".join(args[1:]) or DEFAULT_BAN_REASON
    banned[name] = reason
    gone = [p for p in list(players.values()) if not p["bot"] and p["name"].lower() == name]
    for p in gone:
        del players[p["id"]]
        kicked[p["id"]] = reason
    save_access()
    extra = " and kicked from the game" if gone else ""
    return f'Banned "{args[0]}"{extra}. Saved in access.json, so it stays after a restart.'


def resolve_net(token):
    """Una IP, un rango o el nombre de un jugador conectado → (texto de la red, descripción)."""
    try:
        net = parse_net(token)
        return net_text(net), net_text(net)
    except ValueError:
        if re.fullmatch(r"[0-9a-fA-F:./]+", token) and ("." in token or ":" in token):
            raise AdminError(f'"{token}" is not a valid IP or range (e.g. 192.168.1.50 or 192.168.1.0/24).')
    p = find_one(token)
    if p["bot"]:
        raise AdminError(f"{p['name']} is a bot: bots don't have an IP.")
    if not p.get("ip"):
        raise AdminError(f"I don't know {p['name']}'s IP.")
    net = parse_net(p["ip"])
    return net_text(net), f"{net_text(net)} ({p['name']})"


def players_on(text):
    net = _net(text)
    out = []
    for p in players.values():
        addr = _addr(p.get("ip", "")) if not p["bot"] else None
        if addr is not None and addr.version == net.version and addr in net:
            out.append(p)
    return out


def cmd_ipban(args):
    need(args, 1, "ipban <ip|range|player> [reason]")
    text, desc = resolve_net(args[0])
    reason = " ".join(args[1:]) or DEFAULT_IP_BAN_REASON
    ip_bans[text] = reason
    gone = players_on(text)
    for p in gone:
        del players[p["id"]]
        kicked[p["id"]] = reason
    save_access()
    msg = f"IP banned: {desc}."
    if gone:
        msg += f" Kicked: {describe(gone)}."
    if _addr("127.0.0.1") in _net(text):
        msg += " Careful: that includes this computer (localhost)."
    if text in trusted_ips:
        msg += " It was also trusted; the ban wins."
    return msg + " Saved in access.json."


def cmd_ipunban(args):
    need(args, 1, "ipunban <ip|range>")
    try:
        text = net_text(parse_net(args[0]))
    except ValueError:
        raise AdminError(f'"{args[0]}" is not an IP or range. Type "ipbans" to see them.')
    if ip_bans.pop(text, None) is None:
        raise AdminError(f'{text} was not banned. Type "ipbans" to see the bans.')
    save_access()
    return f"{text} can connect again."


def cmd_ipbans(args):
    if not ip_bans:
        return "No IP bans."
    return "\n".join(f"{t:<20} {r}" for t, r in ip_bans.items())


def cmd_trust(args):
    need(args, 1, "trust <ip|range|player>")
    text, desc = resolve_net(args[0])
    if text in trusted_ips:
        return f"{desc} was already trusted."
    trusted_ips.append(text)
    save_access()
    extra = "" if ACCESS_PASSWORD else ' (there is no password right now; set one with "password <new>")'
    return f"{desc} can now join without the password{extra}. Saved in access.json."


def cmd_untrust(args):
    need(args, 1, "untrust <ip|range>")
    try:
        text = net_text(parse_net(args[0]))
    except ValueError:
        raise AdminError(f'"{args[0]}" is not an IP or range. Type "trusted" to see them.')
    if text not in trusted_ips:
        raise AdminError(f'{text} was not trusted. Type "trusted" to see the list.')
    trusted_ips.remove(text)
    save_access()
    return f"{text} needs the password again."


def cmd_trusted(args):
    if not trusted_ips:
        return "No trusted IPs: everyone needs the password (if there is one)."
    return "Join without the password: " + ", ".join(trusted_ips)


def cmd_password(args):
    global ACCESS_PASSWORD
    if not args:
        if ACCESS_PASSWORD is None:
            return 'No access password: anyone on your network can join. Set one with "password <new password>".'
        return f'Access password: "{ACCESS_PASSWORD}"'
    if len(args) == 1 and args[0].lower() == "off":
        ACCESS_PASSWORD = None
        return "Access password removed: anyone on your network can join."
    new = " ".join(args).strip()
    if len(new) > 64:
        raise AdminError("The password can be at most 64 characters long.")
    ACCESS_PASSWORD = new
    failed_logins.clear()
    return f'Access password set to "{new}". Players already in the game stay; new ones need it.'


def cmd_unban(args):
    need(args, 1, "unban <name>")
    if banned.pop(args[0].strip().lower(), None) is None:
        raise AdminError(f'"{args[0]}" was not banned.')
    save_access()
    return f'"{args[0]}" can join again.'


def cmd_bots(args):
    need(args, 1, "bots <number> [neural|classic]")
    kind = args[1].lower() if len(args) > 1 else "neural"
    if kind not in ("neural", "classic"):
        raise AdminError('The bot type must be "neural" or "classic".')
    target = int(clamp(parse_number(args[0]), 0, 50))
    if kind == "neural" and target > 0:
        ensure_brain()
    bots = [p for p in players.values() if p["bot"] and p["kind"] == kind]
    if len(bots) > target:
        bots.sort(key=total_mass)
        for p in bots[:len(bots) - target]:
            del players[p["id"]]
    else:
        free = [n for n in BOT_NAMES if not name_taken(n)]
        random.shuffle(free)
        for _ in range(target - len(bots)):
            name = free.pop() if free else unique_name("Bot")
            create_player(name, random_color(), bot=True, kind=kind)
    return f"There are now {target} {kind} bots."


def cmd_brain(args):
    if not BRAIN_ACTIVE:
        return 'There are no AI bots in this game, so bots_brain.json is untouched. Add some with "bots 4 neural".'
    sub = args[0].lower() if args else ""
    if sub == "":
        return BRAIN.summary()
    if sub == "save":
        save_brain(BRAIN.to_json())
        BRAIN.dirty = False
        return f"Saved to {BRAIN_FILE}."
    if sub == "reset":
        if os.path.exists(BRAIN_FILE):
            os.replace(BRAIN_FILE, BRAIN_FILE + ".bak")
        BRAIN.__init__()
        for p in players.values():
            if p["bot"] and p["kind"] == "neural":
                p["genome"] = BRAIN.assign()
                p["evaluated"] = True   # su vida actual ya no cuenta
        return "Bot brains reset. The old file was kept as bots_brain.json.bak."
    raise AdminError("Usage: brain  |  brain save  |  brain reset")


def cmd_food(args):
    global FOOD_COUNT
    need(args, 1, "food <number>")
    FOOD_COUNT = int(clamp(parse_number(args[0]), 0, 5000))
    del food[FOOD_COUNT:]
    return f"Food on the map: {FOOD_COUNT}."


def cmd_viruses(args):
    global VIRUS_COUNT
    need(args, 1, "viruses <number>")
    VIRUS_COUNT = int(clamp(parse_number(args[0]), 0, VIRUS_MAX))
    del viruses[VIRUS_COUNT:]
    return f"Viruses on the map: {VIRUS_COUNT} (max {VIRUS_MAX})."


# ───────── Reglas que se pueden cambiar en plena partida ─────────
# nombre → (variable global, mínimo, máximo, es entero, descripción)
RULES = {
    "world":         ("WORLD", 1000, 20000, True, "side of the map, in px"),
    "speed":         ("SPEED", 50, 3000, False, "base speed (bigger cells are slower)"),
    "start_mass":    ("START_MASS", 1, 1000, False, "mass when you (re)spawn"),
    "eat_ratio":     ("EAT_RATIO", 1.0, 3.0, False, "how much bigger you must be to eat (1.25 = 25 %)"),
    "max_cells":     ("MAX_CELLS", 1, 64, True, "max cells per player after splitting"),
    "min_split":     ("MIN_SPLIT_MASS", 2, 1000, False, "min mass of a cell to split"),
    "min_eject":     ("MIN_EJECT_MASS", 2, 1000, False, "min mass of a cell to eject mass (W)"),
    "max_cell_mass": ("MAX_CELL_MASS", 100, 200000, False, "max mass of a single cell"),
    "decay":         ("DECAY_PER_SEC", 0.0, 0.05, False, "mass lost per second by big cells (0.002 = 0.2 %)"),
    "eject_speed":   ("EJECT_SPEED", 100, 3000, False, "speed of ejected mass"),
    "virus_mass":    ("VIRUS_MASS", 20, 1000, False, "mass of new viruses"),
    "max_share":     ("MAX_SHARE", 0.0, 0.5, False, "max part of the map one player can cover (0.1 = 10 %, 0 = no limit)"),
    "spawn_shield":  ("SPAWN_SHIELD", 0, 30, False, "seconds after (re)spawning when you can't be eaten"),
}
RULE_DEFAULTS = {name: globals()[var] for name, (var, *_rest) in RULES.items()}


def rules_dict():
    return {name: globals()[var] for name, (var, *_rest) in RULES.items()}


def set_rule(name, value):
    """Cambia una regla y adapta lo que ya hay en el mapa. Devuelve el valor aplicado."""
    var, lo, hi, is_int, _ = RULES[name]
    value = clamp(value, lo, hi)
    value = int(round(value)) if is_int else float(value)
    globals()[var] = value
    if name == "world":
        # Todo lo que haya quedado fuera del mapa nuevo vuelve dentro
        for p in players.values():
            for c in p["cells"]:
                r = min(radius(c["m"]), value / 2)
                c["x"], c["y"] = clamp(c["x"], r, value - r), clamp(c["y"], r, value - r)
            p["target"] = (clamp(p["target"][0], 0, value), clamp(p["target"][1], 0, value))
            if p.get("wander"):
                p["wander"] = None
        for f in food:
            if f["x"] > value - 20 or f["y"] > value - 20:
                f["x"], f["y"] = random.uniform(20, value - 20), random.uniform(20, value - 20)
        for v in viruses + ejected:
            v["x"], v["y"] = clamp(v["x"], 20, value - 20), clamp(v["y"], 20, value - 20)
    return value


def cmd_rules(args):
    lines = [f"{'RULE':<14} {'VALUE':>10} {'DEFAULT':>10}  WHAT"]
    for name, (var, lo, hi, is_int, desc) in RULES.items():
        cur, default = globals()[var], RULE_DEFAULTS[name]
        mark = "*" if cur != default else " "
        lines.append(f"{name:<14} {cur:>10g}{mark}{default:>10g}  {desc} ({lo:g} to {hi:g})")
    lines.append("* = changed. Change with: rule <name> <value>   or   rule <name> default")
    return "\n".join(lines)


def cmd_rule(args):
    need(args, 2, "rule <name> <value|default>   (type \"rules\" to see them)")
    name = args[0].lower()
    if name not in RULES:
        raise AdminError(f'Unknown rule "{args[0]}". Type "rules" to see them.')
    value = RULE_DEFAULTS[name] if args[1].lower() == "default" else parse_number(args[1])
    applied = set_rule(name, value)
    extra = " (clamped to its limits)" if applied != value else ""
    return f"Rule {name} = {applied:g}{extra}. Applies right away to everyone."


COMMANDS = {
    "help": cmd_help, "?": cmd_help,
    "list": cmd_list,
    "status": cmd_status,
    "pause": cmd_pause,
    "resume": cmd_resume, "unpause": cmd_resume,
    "mass": cmd_mass,
    "give": cmd_give,
    "shrink": cmd_shrink,
    "kill": cmd_kill,
    "split": cmd_split,
    "reset": cmd_reset,
    "freeze": cmd_freeze, "unfreeze": cmd_freeze,
    "god": cmd_god,
    "speed": cmd_speed,
    "tp": cmd_tp,
    "rename": cmd_rename,
    "color": cmd_color,
    "kick": cmd_kick,
    "ban": cmd_ban,
    "unban": cmd_unban,
    "password": cmd_password,
    "ipban": cmd_ipban,
    "ipunban": cmd_ipunban,
    "ipbans": cmd_ipbans,
    "trust": cmd_trust,
    "untrust": cmd_untrust,
    "trusted": cmd_trusted,
    "bots": cmd_bots,
    "brain": cmd_brain,
    "food": cmd_food,
    "viruses": cmd_viruses,
    "rules": cmd_rules,
    "rule": cmd_rule,
}


def run_admin_command(line):
    """Run one console line and return the reply text."""
    try:
        parts = shlex.split(line)
    except ValueError as e:
        return f"Error: {e}"
    if not parts:
        return ""
    fn = COMMANDS.get(parts[0].lower())
    if fn is None:
        return f'Unknown command "{parts[0]}". Type "help".'
    try:
        with lock:
            return fn(parts[1:])
    except AdminError as e:
        return f"Error: {e}"
    except Exception:
        traceback.print_exc()
        return "Unexpected error while running the command (details above)."


def admin_console():
    while True:
        try:
            line = input("> ")
        except (EOFError, KeyboardInterrupt):
            return   # no terminal (for example, started in the background)
        out = run_admin_command(line.strip())
        if out:
            print(out)


# ───────────────────────── HTTP ─────────────────────────
class Handler(SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=BASE_DIR, **kwargs)

    def log_message(self, fmt, *args):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def _blocked(self):
        """Si la IP está bloqueada, responde con un aviso y devuelve True."""
        with lock:
            reason = ip_ban_reason(self.client_address[0])
        if reason is None:
            return False
        safe = reason.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        body = ("<!DOCTYPE html><meta charset='utf-8'><title>Bloqueado</title>"
                "<body style='font-family:sans-serif;background:#06161a;color:#e6f6f2;padding:3rem'>"
                f"<h1>No puedes entrar en esta partida</h1><p>{safe}</p></body>").encode("utf-8")
        self.send_response(403)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        return True

    def do_GET(self):
        if not self._blocked():
            super().do_GET()

    def do_HEAD(self):
        if not self._blocked():
            super().do_HEAD()

    def do_POST(self):
        if self.path != "/api":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            if length > 10_000:
                raise ValueError("payload demasiado grande")
            data = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(data, dict):
                raise ValueError("formato inválido")
        except (ValueError, json.JSONDecodeError):
            self.send_error(400)
            return
        with lock:
            res = handle(data, self.client_address[0])
        body = json.dumps(res, separators=(",", ":")).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def ask_choice(title, options, default):
    print(f"\n{title}")
    for i, (label, desc) in enumerate(options, 1):
        print(f"  {i}) {label:<17}{desc}")
    while True:
        answer = input(f"Elige [{default}]: ").strip()
        if not answer:
            return default
        if answer.isdigit() and 1 <= int(answer) <= len(options):
            return int(answer)
        print("  Escribe uno de los números de la lista.")


def ask_int(prompt, default, lo, hi, blank_hint=None):
    shown = blank_hint if default is None else str(default)
    while True:
        answer = input(f"{prompt} [{shown}]: ").strip()
        if not answer:
            return default
        if answer.isdigit() and lo <= int(answer) <= hi:
            return int(answer)
        print(f"  Escribe un número entre {lo} y {hi}.")


def launcher():
    """Menú de inicio en la terminal. Devuelve la configuración elegida o None para salir."""
    print()
    print("  ╭───────────────────────────╮")
    print("  │         maggar.io         │")
    print("  ╰───────────────────────────╯")
    print(f"  IA: {brain_file_info()}")

    action = ask_choice("¿Qué quieres hacer?", [
        ("Jugar", "abrir el servidor para jugar"),
        ("Entrenar la IA", "partidas solo de bots, a toda velocidad"),
        ("Salir", ""),
    ], 1)
    if action == 3:
        return None

    if action == 2:
        cores = os.cpu_count() or 1
        minutes = ask_int("\n¿Cuántos minutos?", None, 1, 1_000_000, blank_hint="Intro = hasta Ctrl+C")
        workers = ask_int(f"¿Cuántos núcleos del procesador? (tienes {cores})", max(1, cores - 1), 1, cores)
        cmd = "python3 server.py --train" + (f" {minutes}" if minutes else "") + (f" --workers {workers}" if workers > 1 else "")
        print(f"\nLa próxima vez puedes ir directo con:  {cmd}")
        return {"action": "train", "minutes": minutes, "workers": workers}

    kind = ask_choice("¿Qué bots quieres en la partida?", [
        ("Clásicos", "reglas fijas, sin IA (la versión normal)"),
        ("IA que aprende", "usan y mejoran bots_brain.json"),
        ("Mezcla", "bots de IA y clásicos a la vez"),
        ("Sin bots", "solo jugadores humanos"),
    ], 3)
    n_ia = n_classic = 0
    if kind == 1:
        n_classic = ask_int("\n¿Cuántos bots clásicos?", 8, 1, 50)
    elif kind == 2:
        n_ia = ask_int("\n¿Cuántos bots de IA?", 8, 1, 50)
    elif kind == 3:
        n_ia = ask_int("\n¿Cuántos bots de IA?", NEURAL_BOTS, 0, 50)
        n_classic = ask_int("¿Cuántos bots clásicos?", CLASSIC_BOTS, 0, 50)
    port = ask_int("\nPuerto", PORT, 1, 65535)
    while True:
        password = input("Clave de acceso para entrar (Intro = sin clave): ").strip()
        if len(password) <= 64:
            break
        print("  La clave puede tener como mucho 64 caracteres.")
    if password:
        load_access()
        current = ", ".join(trusted_ips) or "ninguno"
        print("\n¿Qué equipos pueden entrar sin clave? Escribe IPs o rangos separados por comas")
        print("  (por ejemplo: 127.0.0.1, 192.168.1.20). 127.0.0.1 es este mismo PC.")
        while True:
            answer = input(f"Sin clave [ahora: {current}] (Intro = dejarlo así, - = ninguno): ").strip()
            if not answer:
                break
            if answer == "-":
                trusted_ips.clear()
                save_access()
                break
            try:
                nets = [net_text(parse_net(t)) for t in answer.split(",") if t.strip()]
            except ValueError as e:
                print(f"  {e}. Prueba otra vez.")
                continue
            trusted_ips[:] = nets
            save_access()
            break

    if n_ia and n_classic:
        bots_text, flag = f"{n_ia} bots de IA y {n_classic} clásicos", f"--bots mix --ia {n_ia} --classic {n_classic}"
    elif n_ia:
        bots_text, flag = f"{n_ia} bots de IA", f"--bots ia --ia {n_ia}"
    elif n_classic:
        bots_text, flag = f"{n_classic} bots clásicos, sin IA", f"--bots classic --classic {n_classic}"
    else:
        bots_text, flag = "sin bots", "--bots none"
    print(f"\nPartida: {bots_text}, puerto {port}, " + (f"clave de acceso «{password}»." if password else "sin clave de acceso."))
    if password and trusted_ips:
        print(f"Entran sin clave: {', '.join(trusted_ips)}")
    if password:
        flag += f" --password {shlex.quote(password)}"
    print(f"La próxima vez puedes ir directo con:  python3 server.py {flag}" + (f" --port {port}" if port != 8000 else ""))
    if input("¿Empezamos? [S/n]: ").strip().lower() in ("n", "no"):
        return None
    return {"action": "play", "ia": n_ia, "classic": n_classic, "port": port, "password": password or None}


def run_game(port, n_ia, n_classic, password=None):
    global PORT, ACCESS_PASSWORD
    PORT = port
    ACCESS_PASSWORD = password or None
    # Abrir el puerto lo primero: si está ocupado, avisar sin cargar nada más
    try:
        server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    except OSError as e:
        if e.errno == errno.EADDRINUSE:
            print(f"El puerto {PORT} ya lo está usando otro programa (¿quizá otro server.py abierto?).")
            print("  Ciérralo, o arranca en otro puerto:  python3 server.py --port 8080")
            print(f"  Para ver qué programa es (Linux):     ss -ltnp | grep :{PORT}")
            return
        raise

    load_access()
    if n_ia:
        ensure_brain()
    for _ in range(FOOD_COUNT):
        spawn_food()
    for _ in range(VIRUS_COUNT):
        viruses.append(new_virus())
    names = random.sample(BOT_NAMES, len(BOT_NAMES))
    for i in range(n_ia + n_classic):
        name = names[i] if i < len(names) else unique_name("Bot")
        create_player(name, random_color(), bot=True, kind="neural" if i < n_ia else "classic")

    threading.Thread(target=game_loop, daemon=True).start()
    server.daemon_threads = True
    if n_ia and n_classic:
        bots_text = f"{n_ia} bots de IA y {n_classic} clásicos"
    elif n_ia:
        bots_text = f"{n_ia} bots de IA"
    elif n_classic:
        bots_text = f"{n_classic} bots clásicos (sin IA)"
    else:
        bots_text = "sin bots"
    print(f"Maggar.io en marcha, {bots_text}")
    print(f"  Este equipo:  http://localhost:{PORT}")
    print(f"  Red local:    http://{lan_ip()}:{PORT}")
    if ACCESS_PASSWORD:
        print(f"  Clave de acceso: «{ACCESS_PASSWORD}» (pásasela a quien quieras que entre)")
    else:
        print("  Sin clave de acceso: cualquiera en tu red puede entrar")
    if ACCESS_PASSWORD and trusted_ips:
        print(f"  Entran sin clave: {', '.join(trusted_ips)}")
    if ip_bans:
        print(f"  IPs bloqueadas: {', '.join(ip_bans)}")
    print('Type "help" to see the admin commands. Ctrl+C to stop.')
    threading.Thread(target=admin_console, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if BRAIN_ACTIVE:
            with lock:
                text = BRAIN.to_json()
            try:
                save_brain(text)
                print("Bot brains saved.")
            except OSError as e:
                print("Couldn't save the bot brains:", e)


def main():
    parser = argparse.ArgumentParser(
        description="Servidor de Maggar.io. Sin opciones muestra un menú para elegir la partida.")
    parser.add_argument("--bots", choices=["classic", "ia", "mix", "none"],
                        help="qué bots hay: classic (versión normal, sin IA), ia, mix o none")
    parser.add_argument("--ia", type=int, metavar="N", help="número de bots de IA")
    parser.add_argument("--classic", type=int, metavar="N", help="número de bots clásicos")
    parser.add_argument("--port", type=int, metavar="PUERTO", help=f"puerto (por defecto {PORT})")
    parser.add_argument("--train", nargs="?", type=float, const=0.0, metavar="MINUTOS",
                        help="entrenar la IA; sin minutos, hasta que pulses Ctrl+C")
    parser.add_argument("--workers", type=int, default=1, metavar="N", help="núcleos para entrenar")
    parser.add_argument("--password", metavar="CLAVE", help="clave de acceso obligatoria para entrar")
    parser.add_argument("--menu", action="store_true", help="mostrar el menú aunque haya otras opciones")
    args = parser.parse_args()

    if args.port is not None and not 1 <= args.port <= 65535:
        parser.error("el puerto tiene que estar entre 1 y 65535")
    if args.password is not None and len(args.password.strip()) > 64:
        parser.error("la clave puede tener como mucho 64 caracteres")
    for name in ("ia", "classic"):
        value = getattr(args, name)
        if value is not None and not 0 <= value <= 50:
            parser.error(f"--{name} tiene que estar entre 0 y 50")

    use_menu = args.menu or (len(sys.argv) == 1 and sys.stdin.isatty())
    if use_menu:
        try:
            config = launcher()
        except (KeyboardInterrupt, EOFError):
            print()
            return
        if config is None:
            return
        if config["action"] == "train":
            minutes, workers = config["minutes"], config["workers"]
        else:
            run_game(config["port"], config["ia"], config["classic"], config["password"])
            return
    elif args.train is not None:
        minutes, workers = (args.train or None), max(1, args.workers)
    else:
        bots = args.bots or ("mix" if args.ia is None and args.classic is None else None)
        if bots is None:   # solo se dieron --ia y/o --classic
            n_ia, n_classic = args.ia or 0, args.classic or 0
        elif bots == "classic":
            n_ia, n_classic = 0, 8 if args.classic is None else args.classic
        elif bots == "ia":
            n_ia, n_classic = 8 if args.ia is None else args.ia, 0
        elif bots == "mix":
            n_ia = NEURAL_BOTS if args.ia is None else args.ia
            n_classic = CLASSIC_BOTS if args.classic is None else args.classic
        else:
            n_ia = n_classic = 0
        run_game(args.port or PORT, n_ia, n_classic, (args.password or "").strip() or None)
        return

    if workers > 1:
        train_parallel(minutes, workers)
    else:
        train(minutes)


if __name__ == "__main__":
    main()
