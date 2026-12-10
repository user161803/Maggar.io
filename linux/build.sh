#!/bin/sh
# Crea un paquete para repartir: dist/maggar-linux-<versión>.tar.gz
# Quien lo reciba solo tiene que descomprimirlo y ejecutar ./install.sh (sin sudo).
set -eu

HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
VERSION=$(sed -n 's/^VERSION = "\(.*\)"/\1/p' "$HERE/maggar/maggar.py")
NAME=maggar-linux-$VERSION
OUT=$HERE/dist
STAGE=$OUT/$NAME

rm -rf "$STAGE"
mkdir -p "$STAGE/maggar/web"
cp "$HERE/install.sh" "$HERE/uninstall.sh" "$HERE/README.md" "$STAGE/"
cp "$HERE/maggar/maggar.py" "$HERE/maggar/node.py" "$HERE/maggar/adminkey.py" "$HERE/maggar/updater.py" \
   "$HERE/maggar/sysadmin.py" "$HERE/maggar/sysconsole.py" "$HERE/maggar/sysadmin_keys.txt" "$HERE/maggar/ranking.py" "$STAGE/maggar/"
cp "$HERE/../server.py" "$STAGE/maggar/server.py"
cp "$HERE/maggar/web/index.html" "$HERE/maggar/web/script.js" "$HERE/maggar/web/styles.css" \
   "$HERE/maggar/web/icon.svg" "$STAGE/maggar/web/"
chmod +x "$STAGE/install.sh" "$STAGE/uninstall.sh"

tar -C "$OUT" -czf "$OUT/$NAME.tar.gz" "$NAME"
rm -rf "$STAGE"
echo "Paquete creado: $OUT/$NAME.tar.gz"
