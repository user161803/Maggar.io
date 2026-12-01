# Maggar.io para Linux (P2P, sin servidor)

Versión de escritorio de maggar.io. Cada jugador la instala en su equipo y las partidas funcionan en la red local **sin un servidor central**: si el equipo que hace de anfitrión se cierra o se cae, otro continúa la partida sin perder nada.

Usa la misma lógica de juego, los mismos bots y la misma IA que `server.py`.

## Instalar (sin sudo)

Desde el repositorio:

```bash
./linux/install.sh
```

Desde el paquete (`maggar-linux-<versión>.tar.gz`, se crea con `./linux/build.sh`):

```bash
tar xzf maggar-linux-1.0.0.tar.gz
cd maggar-linux-1.0.0
./install.sh
```

Después busca **Maggar.io** en el menú de aplicaciones o escribe `maggar` en una terminal.

Requisitos: Ubuntu 20.04 o posterior (o cualquier Linux con Python 3.8+) y un navegador. Con Chrome, Chromium, Brave o Edge el juego se abre en una ventana propia, sin barra de direcciones. Con Firefox se abre en una ventana del navegador.

Todo se instala en tu carpeta personal:

| Ruta | Qué es |
|---|---|
| `~/.local/share/maggar/app/` | El programa |
| `~/.local/bin/maggar` | La orden para abrirlo |
| `~/.local/share/applications/maggar.desktop` | El acceso del menú |
| `~/.local/share/maggar/` | IA aprendida (`bots_brain.json`) y bloqueos (`access.json`) |
| `~/.local/state/maggar/maggar.log` | Registro, cuando se abre desde el menú |

La app se actualiza sola (ver [Actualizaciones automáticas](#actualizaciones-automáticas)). También puedes actualizar a mano volviendo a ejecutar `install.sh` con un paquete más nuevo: la IA y los bloqueos se conservan. Para desinstalar, ejecuta `./uninstall.sh`; si quieres borrar también los datos, `./uninstall.sh --todo`.

## Jugar

1. Uno de vosotros pulsa **Crear partida** y elige:
   - una **clave para entrar** (opcional);
   - una **clave de administración** (obligatoria; es la que da acceso a los comandos);
   - cuántos bots de IA y clásicos quiere.
2. A los demás les aparece la partida en **Partidas en tu red** y pulsan **Unirse**.
3. Si no aparece (hay redes que bloquean los anuncios), usad **Conectar por IP** con la dirección que se ve abajo en la ventana de quien está en la partida, por ejemplo `192.168.1.20:47777`.

Los controles son los de siempre: ratón para moverte, <kbd>Espacio</kbd> para dividirte, <kbd>W</kbd> para soltar masa y la rueda para el zoom.

Al cerrar la ventana se cierra el programa. Si eras el anfitrión, otro equipo sigue con la partida.

## Administración

Pulsa <kbd>F2</kbd> (o **Administración** en el menú) desde **cualquier equipo** de la partida, escribe la clave de administración y usa los mismos comandos que en la consola de `server.py`: `list`, `give ana 50%`, `kill luis`, `pause 5m cenamos`, `kick`, `ban`, `ipban`, `password`, `bots 4 neural`, etc. Escribe `help` para verlos todos.

Comandos nuevos de esta versión:

| Comando | Qué hace |
|---|---|
| `peers` | Equipos de la partida y cuál es el anfitrión |
| `adminpass <nueva>` | Cambia la clave de administración para todos |

Quien crea la partida empieza con los comandos ya desbloqueados. Si abres `maggar` desde una terminal, también puedes escribir los comandos ahí: primero `login` y después lo que quieras.

### Cómo se protege

- **La clave de administración no viaja por la red.** De ella se saca una clave privada que solo existe en tu equipo. Los demás guardan solo la clave pública, que no sirve para mandar comandos. Cada comando va firmado (Schnorr sobre el grupo MODP de 2048 bits del RFC 3526) y lleva un reto de un solo uso, así que tampoco se puede capturar y repetir.
- **La clave para entrar** se comprueba con un reto y un HMAC. Así no se manda tal cual y no se le entrega a un equipo que se haga pasar por el anfitrión. Tras 5 intentos fallidos, esa IP tiene que esperar 30 segundos.
- **Límites:** el tráfico entre equipos no va cifrado y cualquier equipo de la partida puede llegar a ser anfitrión, así que alguien que modifique el programa podría hacer trampas. Es un juego para jugar entre conocidos en casa o en clase, no para una red en la que no confíes. Usa una clave de administración que no uses en otros sitios.

## Cómo funciona el P2P

- **Anuncios:** el anfitrión anuncia la partida por difusión UDP (puerto 47777) en la red local.
- **Conexión:** cada equipo se conecta por TCP al anfitrión (puerto 47777, o el siguiente libre hasta el 47796). Le manda sus movimientos y recibe lo que ve su célula 30 veces por segundo.
- **Copia de la partida:** cada segundo, todos los equipos reciben una copia completa: mundo, jugadores, pausa, bloqueos, claves y la lista de equipos por orden de llegada.
- **Relevo:**
  - Si el anfitrión se cierra, avisa y el siguiente de la lista continúa al instante.
  - Si se cuelga o se va de la red, los demás lo notan en unos 2,5 segundos y el siguiente que responda continúa desde la última copia.
  - Si vuelve, ve que ya hay un anfitrión más reciente y se une como uno más.
- **La ventana** solo habla con el programa de su propio equipo, en `127.0.0.1:47780`. Nadie más en la red puede usarla.

Los bots de IA aprenden en el equipo que hace de anfitrión en cada momento, y cada equipo guarda su propio `bots_brain.json`.

## Actualizaciones automáticas

Las versiones nuevas se publican en las [releases de GitHub](https://github.com/user161803/Maggar.io/releases), y cada equipo las instala solo:

- **Al abrir Maggar.io** se mira si hay una versión nueva (como mucho una vez cada 6 horas). Si la hay, se descarga, se instala y el juego se abre ya actualizado. Sin conexión a internet, se abre la versión que tengas y no pasa nada.
- **Mientras está abierto**, también se mira cada pocas horas. Si llega una versión nueva, se descarga y aparece un aviso con el botón **Reiniciar y actualizar**. Si no lo pulsas, se instala la próxima vez que abras el juego.
- Conviene que todos tengáis la misma versión: un equipo con otra versión del protocolo no puede unirse a la partida. Con `peers` ves qué versión tiene cada equipo.

Antes de instalar se comprueba la suma SHA-256 del paquete y que no contenga rutas peligrosas, y se guarda una copia de la versión anterior. Si la instalación falla, se deja la que había. Las actualizaciones solo se descargan de GitHub por HTTPS, nunca de otros equipos de la partida; eso sí, quien controle el repositorio de GitHub controla lo que se instala.

```bash
maggar --check-update     # solo mirar si hay versión nueva
maggar --update           # instalarla ya (con el juego cerrado)
maggar --rollback         # volver a la versión anterior (esa versión ya no se reinstala sola)
maggar --auto-update off  # desactivar las actualizaciones automáticas (on para volver a activarlas)
maggar --no-update        # abrir sin buscar actualizaciones esta vez
```

Si instalaste la versión 1.0.0, que aún no se actualizaba sola, instala una vez a mano un paquete más nuevo; a partir de ahí, ya no hace falta.

### Publicar una versión

Para quien mantiene el repositorio, desde `main`, sin cambios pendientes:

```bash
./linux/release.sh 1.2.0
```

Pasa las pruebas, sube `VERSION`, crea la etiqueta `v1.2.0` y lo sube todo. Después, GitHub Actions (`.github/workflows/release.yml`) vuelve a pasar las pruebas, crea `maggar-linux-1.2.0.tar.gz` y `SHA256SUMS` y publica la *release*. Desde ese momento, los equipos empiezan a actualizarse.

Las pruebas también se pueden pasar a mano: `python3 -m unittest discover linux/tests`. Prueban la partida P2P (clave, comandos de admin y relevo del anfitrión) y las actualizaciones de principio a fin con un servidor local que imita a GitHub. En cada cambio a `main` se pasan solas con Python 3.8 y 3.12.

## Opciones

```bash
maggar --help                     # todas las opciones
maggar --peer 192.168.1.20        # buscar partidas también en esa dirección
maggar --name "Portátil de Ana"   # nombre de este equipo en la red
maggar --no-window --stay         # sin ventana (abre tú la dirección que muestra)
maggar --train 60 --workers 4     # entrenar la IA 60 minutos con 4 núcleos
maggar --update                   # instalar ya la última versión
```

Si el cortafuegos de Ubuntu (`ufw`) está activado, algo que no viene así de serie, hay que abrir los puertos 47777 a 47796 en UDP y TCP para que los demás te encuentren.
