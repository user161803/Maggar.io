#!/bin/sh
# Desinstala Maggar.io del usuario actual.
#   ./uninstall.sh          quita el programa y conserva la IA aprendida y los bloqueos
#   ./uninstall.sh --todo   lo quita todo, también los datos
set -eu

DATA_HOME=${XDG_DATA_HOME:-$HOME/.local/share}
STATE_HOME=${XDG_STATE_HOME:-$HOME/.local/state}

rm -rf "$DATA_HOME/maggar/app" "$DATA_HOME/maggar/app.prev" "$DATA_HOME/maggar/app.bad" "$DATA_HOME/maggar/updates"
rm -f "$HOME/.local/bin/maggar" \
      "$DATA_HOME/applications/maggar.desktop" \
      "$DATA_HOME/icons/hicolor/scalable/apps/maggar.svg"
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$DATA_HOME/applications" >/dev/null 2>&1 || true

if [ "${1:-}" = "--todo" ] || [ "${1:-}" = "--all" ]; then
    rm -rf "$DATA_HOME/maggar" "$STATE_HOME/maggar"
    echo "Maggar.io desinstalado, con todos sus datos."
else
    echo "Maggar.io desinstalado."
    if [ -d "$DATA_HOME/maggar" ]; then
        echo "Se conservan la IA aprendida y los bloqueos en $DATA_HOME/maggar"
        echo "(./uninstall.sh --todo para borrarlos también)."
    fi
fi
