#!/bin/sh
# Instala Maggar.io para el usuario actual. No necesita sudo: todo va dentro de tu carpeta personal.
#
#   ~/.local/share/maggar/app        el programa
#   ~/.local/bin/maggar              la orden para abrirlo desde la terminal
#   ~/.local/share/applications      el acceso en el menú de aplicaciones
#   ~/.local/share/maggar            la IA aprendida y los bloqueos (se conservan al reinstalar)
set -eu

SRC_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
DATA_HOME=${XDG_DATA_HOME:-$HOME/.local/share}
PREFIX=$DATA_HOME/maggar/app
BIN_DIR=$HOME/.local/bin
APPS_DIR=$DATA_HOME/applications
ICON_DIR=$DATA_HOME/icons/hicolor/scalable/apps

if [ "$(id -u)" = "0" ]; then
    echo "No hace falta (ni conviene) instalar Maggar.io como root: ejecuta ./install.sh sin sudo."
    exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
    echo "Falta Python 3. En Ubuntu viene instalado de serie; si lo has quitado, pídeselo a quien administre el equipo."
    exit 1
fi
if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)'; then
    echo "Hace falta Python 3.8 o posterior (tienes $(python3 -V 2>&1))."
    exit 1
fi

# La lógica del juego es el mismo server.py de la versión web
if [ -f "$SRC_DIR/maggar/server.py" ]; then
    CORE=$SRC_DIR/maggar/server.py           # paquete descargado
elif [ -f "$SRC_DIR/../server.py" ]; then
    CORE=$SRC_DIR/../server.py               # copia del repositorio
else
    echo "No encuentro server.py. Ejecuta install.sh desde el paquete o desde el repositorio completo."
    exit 1
fi

echo "Instalando Maggar.io en $PREFIX"
mkdir -p "$DATA_HOME/maggar" "$BIN_DIR" "$APPS_DIR" "$ICON_DIR"
rm -rf "$PREFIX.new"
mkdir -p "$PREFIX.new/web"
cp "$SRC_DIR/maggar/maggar.py" "$SRC_DIR/maggar/node.py" "$SRC_DIR/maggar/adminkey.py" "$PREFIX.new/"
cp "$CORE" "$PREFIX.new/server.py"
cp "$SRC_DIR/maggar/web/index.html" "$SRC_DIR/maggar/web/script.js" "$SRC_DIR/maggar/web/styles.css" \
   "$SRC_DIR/maggar/web/icon.svg" "$PREFIX.new/web/"
rm -rf "$PREFIX"
mv "$PREFIX.new" "$PREFIX"

cat > "$BIN_DIR/maggar" <<EOF
#!/bin/sh
exec python3 "$PREFIX/maggar.py" "\$@"
EOF
chmod +x "$BIN_DIR/maggar"

cp "$SRC_DIR/maggar/web/icon.svg" "$ICON_DIR/maggar.svg"

cat > "$APPS_DIR/maggar.desktop" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=Maggar.io
GenericName=Juego de células
Comment=Come, crece y no te dejes comer. Multijugador en red local, sin servidor.
Exec="$BIN_DIR/maggar"
Icon=maggar
Terminal=false
Categories=Game;ArcadeGame;
Keywords=agar;células;multijugador;lan;red local;
StartupNotify=false
EOF
chmod +x "$APPS_DIR/maggar.desktop"

command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true

echo
echo "Listo. Busca «Maggar.io» en el menú de aplicaciones, o escribe: maggar"

case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) echo "  (La orden «maggar» funcionará en la terminal cuando vuelvas a iniciar sesión."
       echo "   Mientras tanto: $BIN_DIR/maggar)" ;;
esac

found_browser=""
for b in google-chrome google-chrome-stable chromium chromium-browser brave-browser microsoft-edge vivaldi firefox xdg-open; do
    if command -v "$b" >/dev/null 2>&1; then found_browser=$b; break; fi
done
if [ -z "$found_browser" ]; then
    echo "Aviso: no he encontrado ningún navegador. El juego se abre en una ventana del navegador."
elif [ "$found_browser" = "firefox" ] || [ "$found_browser" = "xdg-open" ]; then
    echo "  El juego se abrirá en una ventana del navegador. Con Chrome o Chromium instalado se abre"
    echo "  como una aplicación aparte, sin barra de direcciones."
fi

if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
    echo
    echo "El cortafuegos (ufw) está activo: para que te encuentren en la red, quien administre el"
    echo "equipo debe abrir los puertos 47777 a 47796 (UDP y TCP)."
fi
