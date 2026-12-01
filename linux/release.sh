#!/bin/sh
# Publica una versión nueva de la app de Linux:
#
#   ./linux/release.sh 1.2.0
#
# (Sin copia del repositorio: en GitHub, pestaña Actions → «Publicar versión» → Run workflow.)
#
# Cambia VERSION, hace el commit, crea la etiqueta v1.2.0 y lo sube a main. GitHub Actions
# (.github/workflows/release.yml) pasa las pruebas, crea el paquete y lo publica; a partir de
# ahí, cada equipo con la app instalada se actualiza solo.
set -eu

NEW=${1:-}
if ! printf '%s' "$NEW" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+$'; then
    echo "Uso: ./linux/release.sh X.Y.Z   (por ejemplo 1.2.0)"
    exit 1
fi

cd "$(dirname "$0")/.."
APP=linux/maggar/maggar.py
OLD=$(sed -n 's/^VERSION = "\(.*\)"/\1/p' "$APP")

if [ "$(git rev-parse --abbrev-ref HEAD)" != "main" ]; then
    echo "Publica desde la rama main."
    exit 1
fi
if [ -n "$(git status --porcelain)" ]; then
    echo "Hay cambios sin guardar en git. Haz commit (o descártalos) antes de publicar."
    exit 1
fi
git fetch -q origin main
if [ "$(git rev-parse HEAD)" != "$(git rev-parse origin/main)" ]; then
    echo "Tu main no está al día con GitHub (git pull / git push primero)."
    exit 1
fi
if git rev-parse -q --verify "refs/tags/v$NEW" >/dev/null; then
    echo "La versión v$NEW ya existe."
    exit 1
fi
newest=$(printf '%s\n%s\n' "$OLD" "$NEW" | sort -t. -k1,1n -k2,2n -k3,3n | tail -1)
if [ "$NEW" = "$OLD" ] || [ "$newest" != "$NEW" ]; then
    echo "La versión nueva ($NEW) tiene que ser mayor que la actual ($OLD)."
    exit 1
fi

echo "Pasando las pruebas…"
python3 -m unittest discover linux/tests

sed -i "s/^VERSION = \".*\"/VERSION = \"$NEW\"/" "$APP"
git commit -q -m "Versión $NEW" "$APP"
git tag -a "v$NEW" -m "Maggar.io $NEW"
git push -q origin main "v$NEW"
echo "Subida la versión $NEW. GitHub Actions la publicará en unos minutos:"
echo "  https://github.com/$(git remote get-url origin | sed -E 's#.*github.com[:/]##; s#\.git$##')/releases"
