#!/usr/bin/env bash
# Install OpenRCSP (session D-Bus daemon + GTK4 app + GNOME Quick Settings extension).
#
#   scripts/install.sh              # install, enable and start everything
#   scripts/install.sh --install    # same as default
#   scripts/install.sh --no-start   # install files only
#   scripts/install.sh --uninstall  # remove user files (keeps the checkout)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UUID="openrcsp@jonybepary.github.io"
APP_ID="io.github.jonybepary.OpenRCSP"
EXT_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/gnome-shell/extensions"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
DBUS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/dbus-1/services"
APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICON_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps"

DO_START=1
DO_UNINSTALL=0
SKIP_EXT=0
for arg in "$@"; do
    case "$arg" in
        --install)        DO_START=1 ;;
        --no-start)       DO_START=0 ;;
        --uninstall)      DO_UNINSTALL=1 ;;
        --skip-extension) SKIP_EXT=1 ;;
        -h|--help)        sed -n '2,8p' "$0"; exit 0 ;;
        *) echo "unknown option: $arg" >&2; exit 2 ;;
    esac
done

say() { printf '\033[1m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[33m[!]\033[0m %s\n' "$*" >&2; }

pick_python() {
    local candidates=(
        "${OPENRCSP_PYTHON:-}"
        "$ROOT/.venv/bin/python"
        "$(command -v python3 || true)"
    )
    for py in "${candidates[@]}"; do
        if [ -z "$py" ] || [ ! -x "$py" ]; then
            continue
        fi
        if "$py" - <<'PY' >/dev/null 2>&1
import importlib.util as u
raise SystemExit(0 if (u.find_spec("dbus_next") or u.find_spec("dbus_fast")) else 1)
PY
        then
            printf '%s\n' "$py"
            return 0
        fi
    done
    return 1
}

render() {
    sed -e "s|@PYTHON@|$PY|g" -e "s|@ROOT@|$ROOT|g" "$1" > "$2"
}

if [ "$DO_UNINSTALL" -eq 1 ]; then
    say "removing OpenRCSP user files"
    systemctl --user disable --now openrcsp.service 2>/dev/null || true
    rm -f "$UNIT_DIR/openrcsp.service" "$DBUS_DIR/$APP_ID.service"
    systemctl --user daemon-reload 2>/dev/null || true
    gnome-extensions disable "$UUID" 2>/dev/null || true
    rm -f "$EXT_DIR/$UUID" "$HOME/.local/bin/openrcsp" "$HOME/.local/bin/openrcsp-daemon" \
          "$HOME/.local/bin/openrcsp-gui" "$APPS_DIR/$APP_ID.desktop" \
          "$ICON_DIR/$APP_ID.svg"
    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database "$APPS_DIR" 2>/dev/null || true
    fi
    say "done — reload GNOME Shell to drop the indicator"
    exit 0
fi

if ! PY="$(pick_python)"; then
    cat >&2 <<'EOF'
[!] No interpreter with dbus-next / dbus-fast found.

    Install one in a local venv, e.g.:
        python3 -m venv .venv && ./.venv/bin/pip install dbus-next
    Then re-run scripts/install.sh, or set OPENRCSP_PYTHON=/path/to/python.
EOF
    exit 1
fi
say "python: $PY"

PYTHONPATH="$ROOT:$ROOT/sdk" "$PY" - <<'PY' || { echo "[!] openrcsp does not import"; exit 1; }
import openrcsp_sdk.protocol, openrcsp_sdk.eq, openrcsp.daemon  # noqa: F401
print("    openrcsp + openrcsp_sdk imports OK")
PY

if [ "$SKIP_EXT" -eq 0 ]; then
    say "installing GNOME extension -> $EXT_DIR/$UUID"
    mkdir -p "$EXT_DIR"
    ln -sfn "$ROOT/gnome-extension/$UUID" "$EXT_DIR/$UUID"
else
    say "skipping GNOME extension (--skip-extension)"
fi

say "installing systemd user unit -> $UNIT_DIR/openrcsp.service"
mkdir -p "$UNIT_DIR"
render "$ROOT/systemd/openrcsp.service" "$UNIT_DIR/openrcsp.service"

say "installing launchers -> $HOME/.local/bin/openrcsp{,-daemon,-gui}"
mkdir -p "$HOME/.local/bin"
cat > "$HOME/.local/bin/openrcsp" <<LAUNCHER
#!/bin/sh
export PYTHONPATH="$ROOT:$ROOT/sdk"
exec "$PY" -m openrcsp_sdk.cli "\$@"
LAUNCHER
cat > "$HOME/.local/bin/openrcsp-daemon" <<LAUNCHER
#!/bin/sh
export PYTHONPATH="$ROOT:$ROOT/sdk"
exec "$PY" -m openrcsp.daemon "\$@"
LAUNCHER
cat > "$HOME/.local/bin/openrcsp-gui" <<LAUNCHER
#!/bin/sh
export PYTHONPATH="$ROOT:$ROOT/sdk"
exec /usr/bin/python3 -m openrcsp.gui "\$@"
LAUNCHER
chmod +x "$HOME/.local/bin/openrcsp" "$HOME/.local/bin/openrcsp-daemon" "$HOME/.local/bin/openrcsp-gui"

say "installing desktop entry & icon -> $APPS_DIR/$APP_ID.desktop"
mkdir -p "$APPS_DIR" "$ICON_DIR"
cp "$ROOT/desktop/icons/$APP_ID.svg" "$ICON_DIR/$APP_ID.svg"
cp "$ROOT/desktop/$APP_ID.desktop" "$APPS_DIR/$APP_ID.desktop"
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -f -t "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor" 2>/dev/null || true
fi
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APPS_DIR" 2>/dev/null || true
fi

say "installing D-Bus activation -> $DBUS_DIR/$APP_ID.service"
mkdir -p "$DBUS_DIR"
render "$ROOT/dbus/$APP_ID.service" "$DBUS_DIR/$APP_ID.service"

systemctl --user daemon-reload

if [ "$DO_START" -eq 1 ]; then
    say "starting openrcsp.service"
    systemctl --user enable openrcsp.service
    systemctl --user restart openrcsp.service || warn "service failed to start (see: journalctl --user -u openrcsp -n 50)"
    sleep 1
    if [ "$SKIP_EXT" -eq 0 ]; then
        if gnome-extensions list 2>/dev/null | grep -qx "$UUID"; then
            say "enabling extension $UUID"
            gnome-extensions enable "$UUID" || warn "could not enable the extension"
        else
            warn "GNOME Shell does not see $UUID yet; run: gnome-extensions enable $UUID"
        fi
    fi
fi

cat <<EOF

Verify:
  openrcsp-gui
  systemctl --user status openrcsp --no-pager
  busctl --user introspect $APP_ID /io/github/jonybepary/OpenRCSP
EOF
