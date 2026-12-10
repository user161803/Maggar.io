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

### Modo espectador

En **Partidas en tu red**, debajo de **Unirse**, el botón **Espectar** entra a mirar la partida sin jugador propio. Si la partida tiene clave, la pide igual. Dentro de una partida, el menú tiene también **Mirar sin jugar**.

| Tecla | Qué hace |
|---|---|
| <kbd>←</kbd> <kbd>→</kbd> | Seguir al anterior o al siguiente de la clasificación (también se puede pulsar un nombre) |
| <kbd>Espacio</kbd> | Ver el mapa entero, o volver a seguir a alguien |
| Rueda | Zoom |
| <kbd>Esc</kbd> | Volver al menú (desde ahí se puede **Jugar** o **Salir de la partida**) |

Al empezar, la cámara sigue al primero de la clasificación. El equipo que mira cuenta como uno más de la partida: si el anfitrión se va, puede tomar el relevo, y el espectador sigue mirando.

### Cerrar la app no corta la partida

Al cerrar la ventana se cierra el programa, también cuando se reinicia para actualizarse. Aun así, la partida sigue y se puede retomar:

- **Si eras el anfitrión**, otro equipo sigue con la partida.
- **Tus jugadores no desaparecen:** se quedan dormidos (translúcidos, con 💤) hasta 3 minutos. Mientras tanto, ni comen ni se les puede comer.
- **Si vuelves a abrir la app dentro de esos 3 minutos**, vuelve sola a la partida. En la ventana sale **Seguir jugando como …**, y sigues con la misma masa. Tras actualizarse, la ventana continúa sola.
- **Si eras el único equipo de la partida**, la app la va guardando cada pocos segundos y la reanuda desde ahí, con los bots incluidos.
- **Más tarde, durante un día**, el menú ofrece **Retomar**.
- **Para irte del todo**, sin dejar a tu jugador esperando, usa **Salir de la partida**.

### Ranking histórico

En el menú, **Ranking histórico** muestra a las personas con mayor masa máxima, con sus células comidas, el tiempo jugado y las vidas. Dura entre sesiones (se guarda en `~/.local/share/maggar/ranking.json`) y lo comparten todos los equipos de la red: cuando dos PCs juegan juntos, juntan sus rankings sin contar nada dos veces. Los bots no cuentan.

Se ve también con el comando `ranking`. Solo el sysadmin de la red puede borrarlo, con `ranking reset` en `maggar --admin`, porque es de todos.

### Contra «la singularidad»

Para que un jugador no crezca tanto que ocupe el mapa y nadie pueda reaparecer:

- **Tamaño máximo:** nadie puede ocupar más del 10 % del mapa (regla `max_share`). Si se pasa, pierde masa rápido hasta volver al límite.
- **Escudo al aparecer:** durante 3 segundos (regla `spawn_shield`) no te pueden comer ni puedes comer a nadie. Se ve como un aro discontinuo.
- **Sitio para aparecer:** se aparece en el punto más alejado de las células grandes.

Las dos reglas se cambian en plena partida, por ejemplo con `rule max_share 0.2` o `rule spawn_shield 5`. También funcionan en la versión web.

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

`maggar --admin` abre en la terminal una **consola de sysadmin** para administrar todas las partidas y todos los equipos de la red local. Funciona igual que la consola de una partida: escribes un comando, te contesta, y `help` los lista todos. Sirve también entrando por SSH en cualquier equipo con la app. Con la flecha arriba recuperas los comandos anteriores y con Tab se completan.

```text
sysadmin> games
#   PARTIDA                    ANFITRIÓN              JUG BOTS EQUIPOS  VERSIÓN
1   Recreo 3ºB                 aula-01                  2    4       2  1.1.0
sysadmin> use 1
Usando «Recreo 3ºB» (anfitrión: aula-01). Escribe sus comandos; «use» para dejarla.
sysadmin [Recreo 3ºB]> rule speed 800
Rule speed = 800. Applies right away to everyone.
sysadmin [Recreo 3ºB]> use
sysadmin> all pause 2m merienda
«Recreo 3ºB»: Game paused for 2 min. Players see: "merienda"
sysadmin> node aula-03 nocreate
aula-03: allow_create=no
```

**Ver la red**

| Comando | Qué hace |
|---|---|
| `help` | Lista los comandos de sysadmin |
| `help game` | Lista los comandos de partida |
| `games` | Partidas de la red, numeradas |
| `nodes` | Equipos de la red, numerados, con su estado y límites |
| `find <ip[:puerto]>` | Busca equipos también en esa dirección (si la red bloquea los anuncios) |

**Claves**

| Comando | Qué hace |
|---|---|
| `unlock` | Desbloquea la clave de sysadmin, que manda en todo |
| `lock` | Vuelve a bloquear las claves |
| `login <partida>` | Usa la clave de admin de una partida (solo para esa partida) |

**Partidas**

| Comando | Qué hace |
|---|---|
| `use <partida>` | Elige una partida: después escribes sus comandos tal cual (`list`, `kill ana`, `pause 5m`, `rule speed 800`…) |
| `use` | Deja de usarla |
| `game <partida> <comando>` | Un comando en una partida sin elegirla (`game 2 list`) |
| `all <comando>` | Un comando en **todas** las partidas (`all pause 5m cenamos`, `all notice "Recogemos"`, `all rule speed 800`, `all bots 4 neural`) |
| `end <partida\|all> [motivo]` | Termina la partida, o todas, para todos (pide confirmación) |
| `merge <partida1> <partida2> [nombre]` | **Junta** dos partidas: los jugadores y equipos de la 2 pasan a la 1 con su masa, y la 2 desaparece. Con nombre, la renombra |
| `split <partida> <nombre1> <nombre2> <jugador\|@equipo> …` | **Separa** una partida: los jugadores o equipos que indiques van a una partida nueva (`nombre2`) con las mismas reglas, claves y bots; el resto sigue en la original, que pasa a llamarse `nombre1` |

**Equipos** (necesitan la clave de sysadmin)

| Comando | Qué hace |
|---|---|
| `node <equipo\|all> status` | Versión, partida, papel, límites y actualizaciones |
| `node <equipo\|all> nocreate` / `create` | Impide o permite que cree partidas (se guarda en el equipo) |
| `node <equipo\|all> nojoin` / `join` | Impide o permite que se una a partidas |
| `node <equipo\|all> leave [motivo]` | Lo saca de su partida |
| `node <equipo\|all> notice <texto>` | Muestra un aviso en su pantalla |
| `node <equipo\|all> update` | Fuerza que se actualice (se reinicia si hay versión nueva) |

Para salir, `quit`.

**Juntar y separar partidas** (necesitan la clave de sysadmin):

```text
sysadmin> merge "partida de leo" "partida de David" "Todos juntos"
«partida de David» merged into «Todos juntos»: 3 players and 2 computers moved.
sysadmin> split "Todos juntos" "partida de leo1" "partida de leo2" Ana Luis @aula-03
«Todos juntos» se separa en:
  «partida de leo1»: aula-01 (Leo), aula-02 (David)
  «partida de leo2»: aula-04 (Ana), aula-05 (Luis), aula-03 (sin jugadores)
¿Seguir? (s/n) s
```

- **Quién va a cada una.** En `split`, cada nombre es un jugador y `@nombre` es un equipo entero. Un equipo solo puede estar en una partida, así que dos jugadores del mismo ordenador van juntos: si nombras solo a uno, la consola te avisa. La consola enseña el reparto y pide confirmación.
- **Durante el cambio**, los jugadores siguen jugando: conservan su masa, su ventana se reconecta sola y les sale un aviso con su nueva partida.
- **En `merge`**, los recién llegados aparecen en un sitio seguro del mapa de destino, y los bots de la partida que desaparece se quedan fuera.
- **En `split`**, la partida nueva empieza con el mismo número de bots que la original y la aloja uno de los equipos que van a ella. Si el anfitrión va a la nueva, la original pasa al siguiente equipo de los que se quedan.
- **Versiones.** Hace falta que todos los equipos implicados tengan la versión 1.1 o posterior; si no, la consola dice cuáles.
- **Dentro de una partida (`use`)**, `split <jugador>` sigue siendo el comando del juego que obliga a dividirse: el de separar partidas lleva al menos cuatro palabras.

**Cómo nombrarlos:**
- `<partida>` es el número de `games`, el nombre (vale el principio) o el id.
- `<equipo>` es el número de `nodes`, el nombre (vale el principio), la IP o `IP:puerto`.
- Los nombres con espacios van entre comillas.

**Comandos de partida:** son los mismos que en la consola de `server.py` y en la de <kbd>F2</kbd>: `list`, `status`, `pause`, `resume`, `mass`, `give`, `shrink`, `kill`, `split`, `reset`, `freeze`, `god`, `speed`, `tp`, `rename`, `color`, `kick`, `ban`, `unban`, `ipban`, `ipunban`, `ipbans`, `trust`, `untrust`, `trusted`, `password`, `bots`, `brain`, `food`, `viruses`, `rules`, `rule`, `peers`, `notice` y `adminpass`. Escribe `help game` para ver cómo se usan.

Las reglas que se pueden cambiar en plena partida son `world`, `speed`, `start_mass`, `eat_ratio`, `max_cells`, `min_split`, `min_eject`, `max_cell_mass`, `decay`, `eject_speed`, `virus_mass`, `max_share` (tamaño máximo de un jugador) y `spawn_shield` (escudo al aparecer). `rules` muestra sus valores y márgenes, y se mantienen aunque cambie el anfitrión.

### Las claves de sysadmin

Para mandar en todo, la consola firma cada petición con una **clave de sysadmin**. Un equipo acepta dos tipos de claves:

- **Las de fábrica.** Su parte **pública** va en el código (`linux/maggar/sysadmin_keys.txt`), así que la reconocen todos los equipos con la app, sin configurar nada.
- **Las añadidas por la red** con `keys add`, firmadas con una clave que ya valga.

La parte privada de cada clave solo existe en el PC de su sysadmin, cifrada con su contraseña.

Para crear una clave:

```bash
maggar --admin-keygen      # pide una contraseña y guarda la clave en ~/.config/maggar/sysadmin.key
```

Muestra una línea larga, que es la clave pública. Para que la acepten todos los equipos, **sin publicar ninguna versión**, abre `maggar --admin` en un PC con una clave que ya valga y escribe:

```text
sysadmin> unlock
sysadmin> keys add <la línea larga>
Clave a073-96f4-1cfa-52d0 enviada a los equipos:
  aula-01: now accepts a073-96f4-1cfa-52d0
  aula-02: now accepts a073-96f4-1cfa-52d0
```

| Comando | Qué hace |
|---|---|
| `keys` | Qué claves acepta cada equipo y cuáles no |
| `keys add <clave pública>` | Envía una clave nueva a todos los equipos, firmada con la tuya; la aceptan al momento y la guardan |
| `keys remove <huella>` | Retira una clave en todos los equipos (perdida o robada). Solo esa: las que se añadieron con ella siguen valiendo |
| `keys sync` | Pasa a todos los equipos las claves añadidas o retiradas que les falten |

**Ranking histórico:** `ranking` lo muestra, y `ranking reset` lo borra en todos los equipos (pide confirmación).

- **Equipos que estaban apagados** o que se instalan más tarde: reciben las claves añadidas y las retiradas en cuanto juegan con cualquier equipo que ya las tenga. Cada equipo comprueba la firma antes de aceptarlas.
- **Una clave retirada** no puede volver a añadirse ni firmar nada más.
- **Nunca te quedas sin claves:** no se puede retirar la última que acepta la red.
- **La primera clave** no tiene ninguna anterior que la firme, así que va en el código y llega con una versión publicada.

- `maggar --admin-pubkey` vuelve a mostrar la línea.
- `maggar --admin-passwd` cambia la contraseña.
- **Haz una copia de seguridad de `sysadmin.key`:** sin ella no hay forma de recuperar la clave.

Sin la clave de sysadmin, la consola sigue sirviendo para las partidas: con `login <partida>` usas la clave de admin de cada una. Para controlar equipos y para las acciones en toda la red, la clave de sysadmin es obligatoria.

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

### Pasar de la 1.0 a la 1.1

La 1.0.0 aún no se actualizaba sola, así que hay que instalar la 1.1 **una vez a mano** en cada equipo. A partir de ahí, las siguientes versiones llegan solas.

1. Cierra Maggar.io. Si está abierto, el instalador se niega y te lo dice.
2. Descomprime el paquete de la 1.1 y ejecuta `./install.sh`, sin sudo, como siempre.

Se conservan la IA aprendida (`bots_brain.json`), los bloqueos y vetos (`access.json`) y el acceso del menú. No queda ningún archivo de la versión anterior mezclado con los nuevos: la 1.0 se guarda aparte, y `maggar --rollback` vuelve a ella.

Mientras unos equipos tienen la 1.0 y otros la 1.1, pueden jugar juntos y el relevo del anfitrión funciona en los dos sentidos. Lo que no se puede es usar el sysadmin con los equipos 1.0: la consola ve sus partidas pero avisa de que hay que actualizarlos, y `merge` y `split` se niegan si hay alguno implicado. Las reglas cambiadas con `rule` vuelven a sus valores por defecto si un equipo 1.0 pasa a ser anfitrión.

Todo esto lo comprueba `linux/tests/test_upgrade.py`, que instala la 1.0.0 sacada del historial de git, la usa y la actualiza.

### Publicar una versión

Se publica la versión que diga `VERSION` en `linux/maggar/maggar.py`, **sola, en cuanto ese número cambia en `main`**: GitHub Actions pasa las pruebas, crea el paquete y lo publica, y los equipos se actualizan al abrir el juego. También se puede lanzar a mano, de dos formas.

**Desde la web de GitHub, sin git ni terminal:**

1. Si hace falta, sube primero el número de `VERSION` en `linux/maggar/maggar.py`. Se puede editar en la web: lápiz, cambiar el número y *Commit changes* en `main`.
2. Ve a la pestaña **Actions**, elige **Publicar versión** a la izquierda y pulsa **Run workflow** con la rama `main`.

**Desde una copia del repositorio**, en `main` y sin cambios pendientes:

```bash
./linux/release.sh 1.2.0
```

Este script pasa las pruebas, sube `VERSION`, crea la etiqueta `v1.2.0` y lo sube todo.

En los dos casos, GitHub Actions (`.github/workflows/release.yml`) pasa las pruebas, crea `maggar-linux-X.Y.Z.tar.gz` y `SHA256SUMS` y publica la *release*. Desde ese momento, los equipos empiezan a actualizarse. Si se intenta publicar dos veces la misma versión, se niega.

Las pruebas también se pueden pasar a mano: `python3 -m unittest discover linux/tests`. Prueban la partida P2P (clave, comandos de admin y relevo del anfitrión) y las actualizaciones de principio a fin con un servidor local que imita a GitHub. En cada cambio a `main` se pasan solas con Python 3.8 y 3.12.

## Opciones

```bash
maggar --help                     # todas las opciones
maggar --peer 192.168.1.20        # buscar partidas también en esa dirección
maggar --name "Portátil de Ana"   # nombre de este equipo en la red
maggar --no-window --stay         # sin ventana (abre tú la dirección que muestra)
maggar --train 60 --workers 4     # entrenar la IA 60 minutos con 4 núcleos
maggar --update                   # instalar ya la última versión
maggar --admin                    # consola de sysadmin de toda la red
maggar --admin --peer 10.0.0.5    # … buscando también en esa dirección
```

Si el cortafuegos de Ubuntu (`ufw`) está activado, algo que no viene así de serie, hay que abrir los puertos 47777 a 47796 en UDP y TCP para que los demás te encuentren.
