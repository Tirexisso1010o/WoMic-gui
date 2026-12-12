#!/bin/sh
# Install WoMic-gui for the current user - no root required.
#
#   ./install.sh
#
# Creates ~/.local/bin/womic-gui, a menu entry and an icon.  Re-run it after
# moving the checkout (the launcher and the menu entry store absolute paths).
set -eu

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
bindir="${XDG_BIN_HOME:-$HOME/.local/bin}"
appsdir="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
icondir="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps"

mkdir -p "$bindir" "$appsdir" "$icondir"

command -v python3 >/dev/null 2>&1 || {
    echo "install.sh: python3 is required (3.10+ with tkinter)" >&2
    exit 1
}
python3 -c 'import tkinter' 2>/dev/null || {
    echo "install.sh: python3-tk (tkinter) is missing - install your distro's python3-tk package" >&2
    exit 1
}

ln -sfn "$here/bin/womic-gui" "$bindir/womic-gui"
chmod +x "$here/bin/womic-gui" "$here/install.sh"
echo "launcher : $bindir/womic-gui -> $here/bin/womic-gui"

sed "s|^Exec=.*|Exec=$here/bin/womic-gui|" \
    "$here/desktop/womic-gui.desktop" > "$appsdir/womic-gui.desktop"
echo "menu item: $appsdir/womic-gui.desktop"

cp "$here/assets/womic-gui.svg" "$icondir/womic-gui.svg"
echo "icon     : $icondir/womic-gui.svg"

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$appsdir" 2>/dev/null || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -f -t "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor" 2>/dev/null || true
fi

case ":${PATH:-}:" in
    *":$bindir:"*) ;;
    *) echo "note     : add $bindir to PATH to run 'womic-gui' by name" ;;
esac

echo
echo "Next steps:"
echo "  1. python3 -m womic_gui --check          (see what is missing)"
echo "  2. sudo modprobe snd-aloop               (or the button inside the app)"
echo "  3. start WO Mic on the phone, then launch WoMic-gui"
