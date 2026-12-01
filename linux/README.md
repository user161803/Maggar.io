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
| `peers` | Equipos de la partida, cuál es el anfitrión y qué versión tiene cada uno |
| `adminpass <nueva>` | Cambia la clave de administración para todos |
| `notice <texto>` | Muestra un aviso en la pantalla de todos los jugadores |
| `rules` / `rule <nombre> <valor>` | Ve y cambia las reglas del juego en plena partida (también en la versión web) |

Quien crea la partida empieza con los comandos ya desbloqueados. Si abres `maggar` desde una terminal, también puedes escribir los comandos ahí: primero `login` y después lo que quieras.

## Sysadmin de toda la red

`maggar --admin` abre, en la terminal, un menú para administrar **todas las partidas y todos los equipos de la red local** a la vez. Se maneja con el teclado: ↑/↓ para moverse, Intro para elegir y Esc para volver. Sirve también entrando por SSH en cualquier equipo con la app.

```text
Red local
  ▸ Partidas (2)                 → jugadores, pausa, reglas, bots, comida, virus, avisos,
    Equipos (14)                   claves, bloqueos, consola y terminar la partida
    Acciones en toda la red      → pausar o reanudar todo, aviso a todos, una regla en todas,
    Buscar equipos en una IP…      terminar todas, impedir crear partidas, actualizar todos
    Clave de sysadmin cargada
    Salir
```

| Qué | Dónde |
|---|---|
| **Jugadores** de cualquier partida | Dar, quitar o fijar masa, matar, dividir, congelar, modo dios, velocidad, teletransportar, renombrar, color, expulsar, vetar nombre, bloquear IP |
| **Reglas en caliente** | Tamaño del mapa, velocidad, masa inicial, cuánto más grande hay que ser para comer, máximo de células, masas mínimas para dividirse y soltar masa, masa máxima, pérdida de masa, velocidad de la masa soltada y masa de los virus. Se mantienen aunque cambie el anfitrión |
| **Equipos** | Estado (versión, partida, papel, actualizaciones), impedir que cree partidas o que se una a ellas (se guarda en el equipo), sacarlo de su partida, aviso en su pantalla, forzar que se actualice |
| **Toda la red** | Pausar y reanudar todas las partidas, aviso a todos, cambiar una regla o los bots en todas, terminar todas, impedir o permitir crear partidas en todos los equipos, actualizar todos |

### La clave de sysadmin de fábrica

Para mandar en todo, el menú firma cada petición con la **clave de sysadmin**. El código lleva su parte **pública**, en `linux/maggar/sysadmin_keys.txt`, así que todos los equipos con la app la reconocen sin configurar nada. La parte privada solo existe en el equipo del sysadmin, cifrada con su contraseña.

Para crearla, una sola vez:

```bash
maggar --admin-keygen      # pide una contraseña y guarda la clave en ~/.config/maggar/sysadmin.key
```

Copia la línea que muestra (la clave pública) a `linux/maggar/sysadmin_keys.txt` y publica una versión (`./linux/release.sh …`); las actualizaciones automáticas la llevan a todos los equipos. Para quitar una clave, borra su línea y publica otra versión.

- `maggar --admin-pubkey` vuelve a mostrar la línea.
- `maggar --admin-passwd` cambia la contraseña.
- **Haz una copia de seguridad de `sysadmin.key`:** sin ella no hay forma de recuperar la clave.

Sin la clave de sysadmin, el menú sigue sirviendo para las partidas: pide la clave de admin de cada una al entrar en ella. Para controlar equipos y para las acciones en toda la red, la clave de sysadmin es obligatoria.

**Por qué en el código va solo la parte pública:** el repositorio es público. Si llevara la clave secreta, aunque fuera cifrada, cualquiera podría sacarla, porque el código que la descifra también estaría ahí. Con la clave pública, ver el código no permite firmar nada.

### Cómo se protege

- **La clave de administración no viaja por la red.** De ella se saca una clave privada que solo existe en tu equipo. Los demás guardan solo la clave pública, que no sirve para mandar comandos. Cada comando va firmado (Schnorr sobre el grupo MODP de 2048 bits del RFC 3526) y lleva un reto de un solo uso, así que tampoco se puede capturar y repetir.
- **La clave para entrar** se comprueba con un reto y un HMAC. Así no se manda tal cual y no se le entrega a un equipo que se haga pasar por el anfitrión. Tras 5 intentos fallidos, esa IP tiene que esperar 30 segundos.
- **El sysadmin** firma cada petición con su clave privada sobre un reto de un solo uso que da el equipo de destino, así que una petición capturada no se puede repetir ni mandar a otro equipo. Si una IP manda 5 firmas que no valen seguidas, tiene que esperar 30 segundos. Cada equipo apunta en su registro lo que le pide el sysadmin.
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
maggar --admin                    # menú de sysadmin de toda la red
maggar --admin --peer 10.0.0.5    # … buscando también en esa dirección
```

Si el cortafuegos de Ubuntu (`ufw`) está activado, algo que no viene así de serie, hay que abrir los puertos 47777 a 47796 en UDP y TCP para que los demás te encuentren.
