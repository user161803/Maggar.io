# maggar.io

Juego multijugador de células para jugar en red local. Come, crece y no te dejes comer.

El servidor está escrito en Python usando solo la librería estándar: no hace falta instalar nada. Los jugadores entran desde el navegador.

> **¿Sin servidor?** También hay una [app para Linux](linux/README.md) que se instala sin sudo y juega en red local en modo P2P: si el equipo que hace de anfitrión se va, otro sigue la partida. Los comandos de administración se protegen con una contraseña.

## Requisitos

- Python 3.8 o posterior (o PyPy, que suele ir más rápido)
- Un navegador moderno para cada jugador
- Todos los jugadores en la misma red local

## Cómo jugar

```bash
python3 server.py
```

Sin opciones aparece un menú en la terminal para elegir:

- **Jugar**, con bots clásicos (reglas fijas), bots de IA que aprenden, una mezcla o sin bots
- **Entrenar la IA**, con partidas solo de bots a toda velocidad

El servidor muestra dos direcciones al arrancar:

- `http://localhost:8000` para jugar desde el mismo equipo
- `http://<tu-ip>:8000` para el resto de equipos de tu red

### Controles

| Tecla | Acción |
|---|---|
| Ratón | Mover la célula |
| Espacio | Dividirse |
| W | Soltar masa |
| Rueda | Zoom |

## Opciones de arranque

```bash
python3 server.py --bots classic                  # bots de reglas fijas, sin IA
python3 server.py --bots ia --ia 8                # solo bots de IA
python3 server.py --bots mix --ia 6 --classic 2   # mezcla
python3 server.py --bots none                     # solo jugadores humanos
python3 server.py --port 8080                     # otro puerto
python3 server.py --password "mi clave"           # exigir clave para entrar
python3 server.py --help                          # todas las opciones
```

## Consola de administración

Mientras el servidor está en marcha, se pueden escribir comandos en la misma terminal. Escribe `help` para ver la lista completa. Algunos ejemplos:

```text
list                     jugadores, IPs, masa y estado
give ana 50%             darle masa a un jugador
shrink luis 30%          quitarle masa
kill luis                eliminar a un jugador
freeze ana / god ana     congelar / hacer inmortal
tp ana luis              teletransportar
pause 5m cenamos         pausar la partida 5 minutos
resume                   reanudar
kick luis                expulsar
ban luis                 vetar un nombre
ipban luis               bloquear la IP de un jugador
trust 192.168.1.20       esa IP entra sin clave
password nueva           cambiar la clave de acceso
bots 4 neural            cambiar el número de bots
```

`<jugador>` puede ser un nombre (vale el principio), un id de `list` o un grupo: `all`, `bots` o `humans`.

## Acceso

- **Clave de acceso:** se fija en el menú de inicio, con `--password` o con el comando `password`.
- **IPs de confianza:** las que añadas con `trust` entran sin clave.
- **Bloqueos:** los hay por nombre (`ban`) y por IP o rango (`ipban 192.168.1.0/24`).

Los bloqueos y las IPs de confianza se guardan en `access.json`. Ese archivo no se sube al repositorio, porque contiene IPs de tu red.

> El juego usa HTTP sin cifrar dentro de la red local. La clave sirve para que no entre cualquiera, pero no uses una contraseña que uses en otros sitios.

## Bots de IA

Los bots de IA usan una red neuronal pequeña y aprenden por evolución: los cerebros que llegan más lejos se reproducen con pequeñas mutaciones. Lo aprendido se guarda en `bots_brain.json`, y siguen aprendiendo también durante las partidas normales.

Para entrenarlos sin jugadores y mucho más rápido:

```bash
python3 server.py --train 60               # 60 minutos
python3 server.py --train                  # hasta pulsar Ctrl+C
python3 server.py --train --workers 8      # usando 8 núcleos
```

Cada sesión de entrenamiento escribe un registro en `training_log.txt` y una fila por ronda en `training_log.csv`, que se puede abrir en una hoja de cálculo para ver la evolución.

No ejecutes a la vez el entrenamiento y una partida: los dos escriben en `bots_brain.json`.

## Archivos

| Archivo | Qué es |
|---|---|
| `server.py` | Servidor, lógica del juego, bots, IA y consola |
| `index.html`, `script.js`, `styles.css` | El cliente que se abre en el navegador |
| `bots_brain.json` | Lo que ha aprendido la IA (se crea al usarla) |
| `access.json` | Bloqueos e IPs de confianza (privado, se crea al usarlos) |
| `linux/` | App de escritorio para Linux con P2P (ver [linux/README.md](linux/README.md)) |
