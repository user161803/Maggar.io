# Maggar.io para Android

App nativa con el mismo juego que la versión de ordenador. Está en pruebas.

## Fases

1. **Fase 1 (hecha, v0.1):** el juego completo en un solo móvil: motor, bots clásicos y de IA (aprenden y guardan lo aprendido), consola de administración con clave, modo espectador y ranking histórico.
2. **Fase 2 (hecha, v0.2):** partidas entre varios móviles por Bluetooth y Wi‑Fi directo con [Nearby Connections](https://developers.google.com/nearby/connections/overview) de Google, sin router ni internet. Un móvil hace de anfitrión y, si se va o se apaga, otro toma el relevo. Joystick para moverse.
3. **Fase 3:** pulir (ajustes, sonido…), jugar móviles con ordenadores y, si se quiere, publicar en Google Play.

### Qué necesitan los móviles

Android 7.0 o superior, servicios de Google Play, Bluetooth encendido (y mejor también el Wi‑Fi, aunque no esté conectado a ninguna red) la ubicación del móvil activada y los permisos de «Dispositivos cercanos» (Android 12+) y «Ubicación». Según la documentación de Google, desde Android 13 no haría falta la ubicación, pero en móviles reales Google Play Services la sigue exigiendo («Falta el permiso de ubicación»), así que la app la pide siempre; no la usa para nada. Si Nearby rechaza la aproximada, se pide la precisa; si la ubicación está apagada, el botón abre sus ajustes. Todos con la misma versión de la app. Como mucho 8 móviles por partida.

### Cómo funciona la red

- Quien crea la partida es el **anfitrión**: hace correr el juego (bots incluidos) y la anuncia. Los demás la ven en «Partidas cerca», se conectan y le mandan hacia dónde van (como mucho 15 veces por segundo); él les devuelve lo que ven 15 veces por segundo (comprimido y troceado si hace falta).
- **Retraso:** las vistas y las direcciones son «descartables»: si ya hay 2 mensajes en camino hacia un móvil, la siguiente se salta en vez de ponerse a la cola. Así, si el Bluetooth va justo, se ven menos imágenes por segundo pero siempre recientes, en lugar de cada vez más atrasadas. Una división o soltar masa nunca se pierde: si su mensaje se salta, va en el siguiente. La prueba `slowBluetoothKeepsDelayLow` simula un enlace de 15 KB/s con 40 ms y exige menos de 1 s en cada sentido (da ~110 ms). Con el Wi‑Fi encendido en los dos móviles, Nearby pasa la conexión a Wi‑Fi directo, que es mucho más rápido.
- La clave de la partida (si tiene) no viaja: el anfitrión manda un reto y el móvil responde con una prueba derivada de la clave (PBKDF2 + HMAC). Tras 5 fallos seguidos, ese móvil espera 30 s.
- La clave de administración tampoco viaja: los comandos se firman en el móvil que los manda (Schnorr, como en Linux) y el anfitrión comprueba la firma, con un número de un solo uso para que no se puedan repetir.
- **Suavidad:** a un invitado le llegan 15 imágenes por segundo o menos, y a ráfagas. Para que no vaya a tirones, cada imagen lleva el reloj del juego (`t`) y la pantalla calcula con él la velocidad de cada célula y la sigue moviendo entre imagen e imagen (hasta 0,4 s), corrigiendo poco a poco al llegar la real. Con el servidor de Linux (sin `t`, 30 imágenes por segundo en la red de casa) se pinta como siempre.
- **Relevo:** cada 2 segundos (y en cuanto entra o sale alguien) el anfitrión manda a todos una copia ligera de la partida, sin la comida, que se vuelve a sembrar (~1–2 KB en vez de ~9 KB). Si desaparece, el siguiente móvil (por orden de llegada) la recupera desde esa copia y se pone a anunciarla; los demás se reconectan a él y conservan sus células. Si el anfitrión sale por el menú, pasa el testigo antes de irse.
- Mientras haya partida en red, una notificación fija («Partida en marcha») evita que Android corte la conexión al apagar la pantalla. Si el anfitrión pasa a segundo plano, la partida sigue para los demás y su célula queda quieta.
- Un corte de conexión programado (tras una clave mal, al despedirse…) solo afecta a la conexión para la que se programó: si el mismo móvil vuelve a entrar enseguida, no se le tumba la nueva.
- El comando `peers` de la consola lista los móviles conectados. Los comandos de IPs (`trust`, `ip`…) no existen en el móvil.

## Cómo está hecha

| Carpeta / archivo | Qué es |
|---|---|
| `app/src/main/java/io/maggar/engine/` | El motor, en Kotlin puro (sin nada de Android, se prueba en el ordenador) |
| `Game.kt` | Reglas del juego: una traducción fiel de `server.py` (mismas constantes, fórmulas, reglas en caliente, escudo, tamaño máximo…) |
| `Brain.kt` | Bots de IA: la misma red neuronal y evolución; lee y escribe el mismo `bots_brain.json` que el ordenador |
| `Admin.kt` | Los comandos de administración, con los mismos textos |
| `AdminKey.kt` | La clave de administración: misma derivación (PBKDF2) y firmas Schnorr que `adminkey.py`, para que en la fase 2 móviles y ordenadores se entiendan |
| `Ranking.kt` | El ranking histórico, mismo formato que `ranking.json` |
| `Host.kt` | El «nodo» del móvil: responde a la ventana con la misma API que el nodo de Linux (`lobby`, `create`, `join`, `update`, `specview`, `admin`…) y hace de anfitrión o de invitado en la red, con el relevo |
| `Wire.kt` | Formato de los mensajes (JSON, comprimido y troceado si es grande) y la interfaz `Transport`, para poder probar la red sin móviles |
| `app/.../NearbyTransport.kt` | El `Transport` de verdad, con Nearby Connections (estrategia `P2P_STAR`) y los permisos según la versión de Android |
| `app/.../GameService.kt` | El servicio en primer plano (la notificación) que mantiene viva la conexión |
| `app/src/main/java/io/maggar/app/MainActivity.kt` | Una sola pantalla: un WebView con la interfaz y el bucle del juego a 30 Hz |
| `../linux/maggar/web/` | La interfaz (HTML, JS y CSS), compartida con la app de Linux. Se copia a la app al compilar. En el móvil habla con el juego por `window.MaggarNative` en vez de por HTTP |

Lo que guarda la app (en su carpeta privada): `bots_brain.json`, `ranking.json` y `node_id`. Una partida de un solo móvil se queda quieta en segundo plano.

Las pruebas de `NetTest.kt` simulan varios móviles con una red falsa (mensajes en orden, cortes, móviles que mueren) y comprueban la clave de la partida, la administración firmada desde un invitado, el espectador, la muerte del anfitrión y el relevo ordenado. **Aún no se ha probado con móviles de verdad.**

## Compilar

Hace falta JDK 17 o posterior y el SDK de Android (platform 35 y build-tools 35):

```bash
cd android
echo "sdk.dir=$HOME/Android/Sdk" > local.properties   # o exporta ANDROID_HOME
./gradlew testDebugUnitTest        # pruebas del motor (en el ordenador, sin móvil)
./gradlew assembleRelease          # → app/build/outputs/apk/release/app-release.apk
```

Para probar la interfaz en un navegador del ordenador contra el motor de Kotlin:

```bash
MAGGAR_DEV_SERVER=28123 MAGGAR_DEV_SECONDS=600 ./gradlew testDebugUnitTest --tests io.maggar.engine.DevServer --rerun
# y abre http://127.0.0.1:28123 con este fragmento antes de cargar la página (p. ej. con Playwright):
# window.MaggarNative = { call(s) { const x = new XMLHttpRequest(); x.open('POST', '/api', false); x.send(s); return x.responseText; } }
```

## Publicar una versión

El workflow `.github/workflows/android.yml` pasa las pruebas y compila el APK en cada cambio. Al llegar a `main` publica la versión que diga `versionName` en `app/build.gradle.kts` como release `android-vX.Y.Z` (si no existe ya). Para sacar otra versión, sube `versionName` **y** `versionCode`.

Se publica sin marcarla como «la última», porque la app de Linux busca sus actualizaciones en la última release.

## Firma

El APK se firma con `app/debug.keystore`, una clave **de pruebas** que está en el repositorio (contraseña `android`) para que cada versión se pueda instalar encima de la anterior. Como el repositorio es público, cualquiera podría firmar un APK con ella: sirve para probar, no para distribuir a gente que no conoces. Antes de repartir la app de verdad:

1. Crea una clave propia en tu ordenador: `keytool -genkeypair -keystore maggar.jks -alias maggar -keyalg RSA -keysize 4096 -validity 10000` (y guárdala bien: sin ella no se pueden publicar actualizaciones).
2. Súbela como secretos del repositorio (Settings → Secrets and variables → Actions): el archivo en base64 y sus contraseñas.
3. En el workflow, decodifica el archivo y define `MAGGAR_KEYSTORE`, `MAGGAR_KEYSTORE_PASSWORD`, `MAGGAR_KEY_ALIAS` y `MAGGAR_KEY_PASSWORD`; `app/build.gradle.kts` la usará en lugar de la de pruebas.

Al cambiar de clave, hay que desinstalar la versión de pruebas antes de instalar la nueva.
