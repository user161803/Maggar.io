# maggar.io

Juego multijugador de células para jugar en red local. Come, crece y no te dejes comer.

Hay dos formas de jugar en el ordenador. Las dos comparten la misma lógica de juego, los mismos bots y la misma IA, y están escritas en Python usando solo la librería estándar, así que no hace falta instalar nada más. Además hay una [app para Android](#app-para-android-en-pruebas) (en pruebas) con el mismo juego.

| | [Versión web](#versión-web-con-servidor) | [App para Linux](#app-para-linux-p2p) |
|---|---|---|
| **Cómo funciona** | Un equipo ejecuta `server.py` y los demás entran desde el navegador | Cada jugador instala la app; la partida pasa de un equipo a otro sin servidor fijo |
| **Si se apaga el equipo principal** | Se acaba la partida | Otro equipo la continúa sin perder nada |
| **Qué necesitan los jugadores** | Solo un navegador (vale cualquier sistema, también móviles) | Linux con Python 3.8+ y un navegador |
| **Instalación** | Ninguna | `./linux/install.sh`, sin sudo |
| **Administración** | En la terminal del servidor | Desde cualquier equipo con la clave de administración (<kbd>F2</kbd>) |
| **Sysadmin de toda la red** | — | Consola en la terminal (`maggar --admin`) para todas las partidas y equipos |
| **Actualizaciones** | `git pull` en el equipo del servidor | Automáticas, desde las *releases* de GitHub |

Requisitos comunes: Python 3.8 o posterior y todos los jugadores en la misma red local.

### Controles

| Tecla | Acción |
|---|---|
| Ratón | Mover la célula |
| Espacio | Dividirse |
| W | Soltar masa |
| Rueda | Zoom |
| F2 | Consola de administración (solo en la app de Linux) |

En pantallas táctiles (y en la app de Android) te mueves con un joystick (pon el dedo y arrastra), aparecen botones para dividirse y soltar masa, y el zoom se hace con dos dedos.

---

## Versión web (con servidor)

```bash
python3 server.py
```

Sin opciones aparece un menú en la terminal para elegir:

- **Jugar**, con bots clásicos (reglas fijas), bots de IA que aprenden, una mezcla o sin bots
- **Entrenar la IA**, con partidas solo de bots a toda velocidad

El servidor muestra dos direcciones al arrancar:

- `http://localhost:8000` para jugar desde el mismo equipo
- `http://<tu-ip>:8000` para el resto de equipos de tu red

Funciona con PyPy, que suele ir más rápido.

### Opciones de arranque

```bash
python3 server.py --bots classic                  # bots de reglas fijas, sin IA
python3 server.py --bots ia --ia 8                # solo bots de IA
python3 server.py --bots mix --ia 6 --classic 2   # mezcla
python3 server.py --bots none                     # solo jugadores humanos
python3 server.py --port 8080                     # otro puerto
python3 server.py --password "mi clave"           # exigir clave para entrar
python3 server.py --help                          # todas las opciones
```

### Consola de administración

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
rules                    reglas del juego que se pueden cambiar en plena partida
rule speed 800           cambiar una (velocidad, tamaño del mapa, masa inicial…)
```

Contra «la singularidad», es decir, que un jugador crezca tanto que ocupe el mapa y nadie pueda reaparecer, hay tres medidas:

- **Tamaño máximo:** nadie puede ocupar más del 10 % del mapa (`rule max_share`).
- **Escudo al aparecer:** durante 3 segundos no te pueden comer (`rule spawn_shield`).
- **Sitio para aparecer:** se aparece en el punto más alejado de las células grandes.

`<jugador>` puede ser un nombre (vale el principio), un id de `list` o un grupo: `all`, `bots` o `humans`.

### Acceso

- **Clave de acceso:** se fija en el menú de inicio, con `--password` o con el comando `password`.
- **IPs de confianza:** las que añadas con `trust` entran sin clave.
- **Bloqueos:** los hay por nombre (`ban`) y por IP o rango (`ipban 192.168.1.0/24`).

Los bloqueos y las IPs de confianza se guardan en `access.json`. Ese archivo no se sube al repositorio, porque contiene IPs de tu red.

> El juego usa HTTP sin cifrar dentro de la red local. La clave sirve para que no entre cualquiera, pero no uses una contraseña que uses en otros sitios.

---

## App para Linux (P2P)

Cada jugador instala la app en su equipo. No hay servidor fijo: quien crea la partida hace de anfitrión y, si se cierra o se cae, el siguiente equipo continúa la partida desde la copia que todos reciben cada segundo.

### Instalar (sin sudo)

```bash
./linux/install.sh
```

O con el paquete para repartir, que se crea con `./linux/build.sh`:

```bash
tar xzf maggar-linux-1.0.0.tar.gz
cd maggar-linux-1.0.0
./install.sh
```

Se instala en `~/.local` y aparece **Maggar.io** en el menú de aplicaciones; también se abre con la orden `maggar`. Con Chrome o Chromium el juego se abre en una ventana propia; con Firefox, en una ventana del navegador. Para desinstalar: `./linux/uninstall.sh`.

### Jugar

1. Uno de vosotros pulsa **Crear partida** y elige una clave para entrar (opcional), una **clave de administración** y los bots.
2. A los demás les aparece en **Partidas en tu red**. Si no aparece, pueden usar **Conectar por IP**.
3. Al cerrar la app, también para actualizarse, la partida no se corta. Si eras el anfitrión, otro equipo sigue con ella. Tu jugador espera dormido hasta 3 minutos, y al volver a abrir la app sigues donde lo dejaste. Si eras el único equipo, la partida se reanuda desde la copia guardada.
4. Un **ranking histórico** compartido por toda la red guarda las mejores marcas entre sesiones.
5. **Modo espectador:** debajo de **Unirse**, **Espectar** entra a mirar sin jugar. La cámara sigue al primero; con las flechas se cambia a quién seguir y con <kbd>Espacio</kbd> se ve el mapa entero.

### Administración

Pulsa <kbd>F2</kbd> desde cualquier equipo de la partida, escribe la clave de administración y usa los mismos comandos que en la versión web, además de:

```text
peers                    equipos de la partida y cuál es el anfitrión
adminpass nueva          cambiar la clave de administración para todos
```

La clave de administración nunca viaja por la red: cada comando va firmado con una clave que se deriva de ella y no se puede capturar y repetir. El tráfico del juego, en cambio, no va cifrado: es para jugar entre conocidos.

### Sysadmin de toda la red

`maggar --admin` abre en la terminal una **consola de sysadmin** que funciona como la de una partida (escribes comandos; `help` los lista), pero alcanza a **todas las partidas y todos los equipos** de la red local:

```text
games / nodes                 ver las partidas y los equipos de la red
use <partida>                 elegir una partida y escribir sus comandos tal cual (kill ana, rule speed 800…)
game <partida> <comando>      un comando en una partida concreta
all <comando>                 un comando en todas las partidas (all pause 5m, all notice "…")
end <partida|all> [motivo]    terminar partidas
merge <p1> <p2> [nombre]      juntar: los de p2 pasan a p1 con su masa
split <p> <n1> <n2> <jugadores|@equipos>
                              separar: los elegidos van a una partida nueva (n2)
node <equipo|all> <acción>    status, nocreate/create, nojoin/join, leave, notice, update
```

Para mandar en todo se usa una **clave de sysadmin**, que se crea con `maggar --admin-keygen`. La primera va en el código (`linux/maggar/sysadmin_keys.txt`) y llega con las actualizaciones. Las siguientes se reparten por la red, sin publicar nada: con `keys add <clave pública>` desde una clave que ya valga. Los detalles están en [linux/README.md](linux/README.md#sysadmin-de-toda-la-red).

### Actualizaciones automáticas

La app se actualiza sola desde las [releases de GitHub](https://github.com/user161803/Maggar.io/releases): al abrirse, o con el botón **Reiniciar y actualizar** si la versión nueva llega mientras juegas. Antes de instalar se comprueba la suma SHA-256 y se guarda la versión anterior; `maggar --rollback` vuelve a ella y `maggar --auto-update off` desactiva las actualizaciones.

Para publicar una versión nueva basta con subir el número de `VERSION` en `linux/maggar/maggar.py` en `main`: GitHub Actions pasa las pruebas, crea el paquete y lo publica solo. También se puede lanzar a mano desde la pestaña **Actions** (**Publicar versión** → **Run workflow**) o con `./linux/release.sh 1.2.0`.

### Más opciones

```bash
maggar --peer 192.168.1.20        # buscar partidas también en esa dirección
maggar --train 60 --workers 4     # entrenar la IA sin ventana
maggar --help                     # todas las opciones
```

Los detalles (puertos, cómo funciona el relevo, seguridad) están en [linux/README.md](linux/README.md).

---

## App para Android (en pruebas)

Una app con el mismo juego, los mismos bots con IA, la misma consola de administración y el ranking histórico. Se juega solo contra los bots o **con otros móviles cercanos por Bluetooth**, sin wifi ni internet (hasta 8 móviles). Los móviles todavía no pueden jugar con los ordenadores.

**Instalar:** en el móvil, abre la [página de versiones](https://github.com/user161803/Maggar.io/releases), busca la última **«Maggar.io para Android»** y descarga el archivo `maggar-android-….apk`. Al abrirlo, Android pedirá permiso para instalar apps de fuera de Google Play (se da al navegador o al gestor de archivos). Necesita Android 7.0 o superior.

**Jugar:** crea una partida (con los bots que quieras) y pulsa *Jugar*. Pon el dedo en cualquier sitio y arrástralo: aparece un **joystick** y tu célula va hacia ahí (cuanto más lejos, más recto); al soltar, se para. Con dos dedos haces zoom; **÷** divide tu célula y **W** suelta masa (mantenlo pulsado). El botón *atrás* te lleva al menú; tu célula sigue unos segundos en la partida por si vuelves.

**Con otros móviles:** todos con la misma versión, Bluetooth y ubicación encendidos, y los permisos de «Dispositivos cercanos» y «Ubicación» (la app los pide; Android exige la ubicación para buscar por Bluetooth, pero Maggar.io no la usa). Uno crea la partida y los demás la ven en *Partidas cerca*. Si quien la creó se va o se queda sin batería, otro móvil toma el relevo y la partida sigue. Necesita los servicios de Google Play. Las partidas en red aún no se han probado en móviles reales: si algo falla, cuéntalo.

**Administración:** en el menú, *Administración*, con la clave que pusiste al crear la partida. Son los mismos comandos que en el ordenador (`help` para verlos); los de IPs y la clave de entrada aún no aplican.

Cómo está hecha, cómo compilarla y qué viene después: [android/README.md](android/README.md).

---

## Bots de IA

Los bots de IA usan una red neuronal pequeña y aprenden por evolución: los cerebros que llegan más lejos se reproducen con pequeñas mutaciones. Lo aprendido se guarda en `bots_brain.json`, y siguen aprendiendo también durante las partidas normales. En la app de Linux aprenden en el equipo que hace de anfitrión, y cada equipo guarda su propio archivo.

Para entrenarlos sin jugadores y mucho más rápido:

```bash
python3 server.py --train 60               # 60 minutos (en la app: maggar --train 60)
python3 server.py --train                  # hasta pulsar Ctrl+C
python3 server.py --train --workers 8      # usando 8 núcleos
```

Cada sesión de entrenamiento escribe un registro en `training_log.txt` y una fila por ronda en `training_log.csv`, que se puede abrir en una hoja de cálculo para ver la evolución.

No ejecutes a la vez el entrenamiento y una partida: los dos escriben en `bots_brain.json`.

## Archivos

| Archivo | Qué es |
|---|---|
| `server.py` | Servidor de la versión web y lógica del juego, bots, IA y comandos (la app de Linux también la usa) |
| `index.html`, `script.js`, `styles.css` | El cliente de la versión web |
| `android/` | La app para Android: motor del juego en Kotlin, la ventana (la misma que la de Linux) y pruebas ([android/README.md](android/README.md)) |
| `linux/` | La app para Linux: instalador, nodo P2P, actualizaciones, su ventana y pruebas ([linux/README.md](linux/README.md)) |
| `.github/workflows/` | Pruebas en cada cambio y publicación de versiones de la app |
| `bots_brain.json` | Lo que ha aprendido la IA (se crea al usarla; en la app, en `~/.local/share/maggar`) |
| `access.json` | Bloqueos e IPs de confianza (privado, se crea al usarlos) |
