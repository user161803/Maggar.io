# Maggar.io para Android

App nativa con el mismo juego que la versión de ordenador. Está en pruebas.

## Fases

1. **Fase 1 (esta):** el juego completo en un solo móvil: motor, bots clásicos y de IA (aprenden y guardan lo aprendido), consola de administración con clave, modo espectador y ranking histórico. Sin red.
2. **Fase 2:** partidas entre varios móviles por Bluetooth y Wi‑Fi directo con [Nearby Connections](https://developers.google.com/nearby/connections/overview) de Google, sin router ni internet. Un móvil hace de anfitrión y, si se va, otro toma el relevo, como en la app de Linux.
3. **Fase 3:** pulir (notificaciones, iconos, ajustes) y, si se quiere, publicar en Google Play.

Para la fase 2 los móviles necesitarán Android 7.0+, servicios de Google Play, Bluetooth y Wi‑Fi encendidos y el permiso de «Dispositivos cercanos» (o ubicación en Android 7–11).

## Cómo está hecha

| Carpeta / archivo | Qué es |
|---|---|
| `app/src/main/java/io/maggar/engine/` | El motor, en Kotlin puro (sin nada de Android, se prueba en el ordenador) |
| `Game.kt` | Reglas del juego: una traducción fiel de `server.py` (mismas constantes, fórmulas, reglas en caliente, escudo, tamaño máximo…) |
| `Brain.kt` | Bots de IA: la misma red neuronal y evolución; lee y escribe el mismo `bots_brain.json` que el ordenador |
| `Admin.kt` | Los comandos de administración, con los mismos textos |
| `AdminKey.kt` | La clave de administración: misma derivación (PBKDF2) y firmas Schnorr que `adminkey.py`, para que en la fase 2 móviles y ordenadores se entiendan |
| `Ranking.kt` | El ranking histórico, mismo formato que `ranking.json` |
| `Host.kt` | El «nodo» del móvil: responde a la ventana con la misma API que el nodo de Linux (`lobby`, `create`, `join`, `update`, `specview`, `admin`…) |
| `app/src/main/java/io/maggar/app/MainActivity.kt` | Una sola pantalla: un WebView con la interfaz y el bucle del juego a 30 Hz |
| `../linux/maggar/web/` | La interfaz (HTML, JS y CSS), compartida con la app de Linux. Se copia a la app al compilar. En el móvil habla con el juego por `window.MaggarNative` en vez de por HTTP |

Lo que guarda la app (en su carpeta privada): `bots_brain.json`, `ranking.json` y `node_id`. En segundo plano la partida se queda quieta.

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
