#!/usr/bin/env bash
# Dynamic 1-command cross-distro installer for OpenRCSP.
#
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/JonyBepary/OpenRCSP/main/install.sh | bash
#   ./install.sh [--dry-run] [--no-sudo] [--update] [--uninstall] [--mac AA:BB:CC:DD:EE:FF]
set -euo pipefail

REPO_URL="https://github.com/JonyBepary/OpenRCSP.git"
DEFAULT_INSTALL_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/openrcsp"
UUID="openrcsp@jonybepary.github.io"
APP_ID="io.github.jonybepary.OpenRCSP"
OBJ_PATH="/io/github/jonybepary/OpenRCSP"

DRY_RUN=0
NO_SUDO=0
DO_UNINSTALL=0
DO_UPDATE=0
MAC_ADDR=""

while [ "$#" -gt 0 ]; do
    case "$1" in
        --dry-run)    DRY_RUN=1 ;;
        --no-sudo)    NO_SUDO=1 ;;
        --uninstall)  DO_UNINSTALL=1 ;;
        --update)     DO_UPDATE=1 ;;
        --mac)
            shift
            [ "$#" -gt 0 ] || { echo "Missing value for --mac" >&2; exit 2; }
            MAC_ADDR="$1"
            ;;
        --mac=*)      MAC_ADDR="${1#--mac=}" ;;
        -h|--help)    sed -n '2,7p' "$0"; exit 0 ;;
        *)            echo "Unknown option: $1" >&2; exit 2 ;;
    esac
    shift
done

say()  { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[33m[!]\033[0m %s\n' "$*" >&2; }
err()  { printf '\033[31m[x]\033[0m %s\n' "$*" >&2; }

run_cmd() {
    if [ "$DRY_RUN" -eq 1 ]; then
        printf '[dry-run] %s\n' "$*"
    else
        "$@"
    fi
}

# 1. Resolve target checkout directory (local repo vs curl-pipe)
SCRIPT_DIR=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
    SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

if [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/pyproject.toml" ] && [ -d "$SCRIPT_DIR/openrcsp" ]; then
    INSTALL_DIR="$SCRIPT_DIR"
    IN_CHECKOUT=1
else
    INSTALL_DIR="$DEFAULT_INSTALL_DIR"
    IN_CHECKOUT=0
fi

# 2. Detect OS / package manager
DISTRO_ID="unknown"
DISTRO_LIKE=""
if [ -r /etc/os-release ]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    DISTRO_ID="${ID:-unknown}"
    DISTRO_LIKE="${ID_LIKE:-}"
fi

PKG_MGR="unknown"
PKGS=()
case " $DISTRO_ID $DISTRO_LIKE " in
    *" ubuntu "*|*" debian "*|*" pop "*|*" linuxmint "*)
        PKG_MGR="apt"
        PKGS=(git python3 python3-venv python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1 bluez)
        ;;
    *" fedora "*|*" rhel "*|*" centos "*|*" rocky "*|*" almalinux "*)
        PKG_MGR="dnf"
        PKGS=(git python3 python3-gobject gtk4 libadwaita bluez)
        ;;
    *" arch "*|*" manjaro "*|*" cachyos "*|*" endeavouros "*)
        PKG_MGR="pacman"
        PKGS=(git python python-gobject gtk4 libadwaita bluez bluez-utils)
        ;;
    *" opensuse "*|*" suse "*)
        PKG_MGR="zypper"
        PKGS=(git python3 python3-gobject python3-gobject-Gdk gtk4 typelib-1_0-Gtk-4_0 typelib-1_0-Adw-1 bluez)
        ;;
esac

# 3. Detect desktop environment, GNOME Shell version, and display session
DESKTOP="${XDG_CURRENT_DESKTOP:-unknown}"
SESSION_TYPE="${XDG_SESSION_TYPE:-unknown}"
GNOME_VER=""
GNOME_SUPPORTED=0
EXT_STATUS="skipped (non-GNOME: $DESKTOP)"

if command -v gnome-shell >/dev/null 2>&1; then
    GNOME_VER="$(gnome-shell --version 2>/dev/null | awk '{print $3}' || true)"
    GNOME_MAJOR="${GNOME_VER%%.*}"
    if [ -n "$GNOME_MAJOR" ] && [ "$GNOME_MAJOR" -ge 45 ] 2>/dev/null && [ "$GNOME_MAJOR" -le 49 ] 2>/dev/null; then
        GNOME_SUPPORTED=1
        EXT_STATUS="enabled (GNOME $GNOME_VER)"
    elif [ -n "$GNOME_VER" ]; then
        EXT_STATUS="skipped (unsupported GNOME $GNOME_VER; supports 45-49)"
    fi
fi

# Uninstall path
if [ "$DO_UNINSTALL" -eq 1 ]; then
    say "Uninstalling OpenRCSP"
    if [ -f "$INSTALL_DIR/scripts/install.sh" ]; then
        run_cmd bash "$INSTALL_DIR/scripts/install.sh" --uninstall
    else
        warn "Checkout not found at $INSTALL_DIR; cleaning user units directly"
        run_cmd systemctl --user disable --now openrcsp.service 2>/dev/null || true
        run_cmd rm -f "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/openrcsp.service" \
            "${XDG_DATA_HOME:-$HOME/.local/share}/dbus-1/services/$APP_ID.service" \
            "${XDG_DATA_HOME:-$HOME/.local/share}/applications/$APP_ID.desktop" \
            "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps/$APP_ID.svg" \
            "${XDG_DATA_HOME:-$HOME/.local/share}/gnome-shell/extensions/$UUID" \
            "$HOME/.local/bin/openrcsp" "$HOME/.local/bin/openrcsp-daemon" "$HOME/.local/bin/openrcsp-gui"
        run_cmd systemctl --user daemon-reload 2>/dev/null || true
    fi
    if [ "$IN_CHECKOUT" -eq 0 ] && [ -d "$DEFAULT_INSTALL_DIR" ]; then
        run_cmd rm -rf "$DEFAULT_INSTALL_DIR"
    fi
    say "Uninstall complete"
    exit 0
fi

say "Detected platform: distro=$DISTRO_ID pkg=$PKG_MGR desktop=$DESKTOP session=$SESSION_TYPE gnome=${GNOME_VER:-none}"
if [ "$DRY_RUN" -eq 1 ]; then
    say "Dry-run plan:"
    printf '  - Install dir : %s\n' "$INSTALL_DIR"
    printf '  - System pkgs : %s\n' "${PKGS[*]:-manual check (gi + Gtk 4.0 + Adw 1)}"
    printf '  - Extension   : %s\n' "$EXT_STATUS"
    printf '  - MAC override: %s\n' "${MAC_ADDR:-auto-discovery}"
    exit 0
fi

# 4. Install system dependencies
if [ "$PKG_MGR" = "unknown" ]; then
    warn "Unrecognized distro ($DISTRO_ID). Required: git, python3, PyGObject (GTK 4.0 + Libadwaita 1), bluez."
elif [ "$NO_SUDO" -eq 1 ]; then
    warn "--no-sudo set; skipping system package install. Ensure installed: ${PKGS[*]}"
else
    say "Checking/installing system packages via $PKG_MGR"
    case "$PKG_MGR" in
        apt)
            sudo apt-get update -qq
            sudo apt-get install -y "${PKGS[@]}"
            ;;
        dnf)
            sudo dnf install -y "${PKGS[@]}"
            ;;
        pacman)
            sudo pacman -S --needed --noconfirm "${PKGS[@]}"
            ;;
        zypper)
            sudo zypper --non-interactive install "${PKGS[@]}"
            ;;
    esac
fi

# Verify PyGObject + GTK4 + Libadwaita on system python3
if ! /usr/bin/python3 - <<'PY' >/dev/null 2>&1
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw  # noqa: F401
PY
then
    err "System python3 cannot import gi (Gtk 4.0 / Adw 1). Install PyGObject/GTK4/Libadwaita packages and re-run."
    exit 1
fi

# 5. Clone or update checkout
if [ "$IN_CHECKOUT" -eq 0 ]; then
    if [ -d "$INSTALL_DIR/.git" ]; then
        say "Updating existing checkout in $INSTALL_DIR"
        git -C "$INSTALL_DIR" pull --ff-only
        git -C "$INSTALL_DIR" submodule update --init --recursive
    else
        say "Cloning OpenRCSP into $INSTALL_DIR"
        mkdir -p "$(dirname "$INSTALL_DIR")"
        git clone --recurse-submodules "$REPO_URL" "$INSTALL_DIR"
    fi
elif [ "$DO_UPDATE" -eq 1 ]; then
    say "Updating checkout in $INSTALL_DIR"
    git -C "$INSTALL_DIR" pull --ff-only
    git -C "$INSTALL_DIR" submodule update --init --recursive
fi

# 6. Create/update .venv with --system-site-packages
if [ ! -d "$INSTALL_DIR/.venv" ]; then
    say "Creating Python virtual environment (--system-site-packages)"
    python3 -m venv --system-site-packages "$INSTALL_DIR/.venv"
fi
say "Installing Python dependencies (dbus-next, openrcsp-sdk, openrcsp)"
"$INSTALL_DIR/.venv/bin/pip" install -q --upgrade pip
"$INSTALL_DIR/.venv/bin/pip" install -q dbus-next -e "$INSTALL_DIR/sdk" -e "$INSTALL_DIR"

# 7. Delegate file & service installation to scripts/install.sh
INSTALL_ARGS=(--install)
if [ "$GNOME_SUPPORTED" -eq 0 ]; then
    INSTALL_ARGS+=(--skip-extension)
fi
bash "$INSTALL_DIR/scripts/install.sh" "${INSTALL_ARGS[@]}"

# Apply optional --mac override cleanly as systemd drop-in
DROPIN_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/openrcsp.service.d"
if [ -n "$MAC_ADDR" ]; then
    say "Configuring explicit Bluetooth MAC override ($MAC_ADDR)"
    mkdir -p "$DROPIN_DIR"
    cat > "$DROPIN_DIR/override.conf" <<EOF
[Service]
Environment=OPENRCSP_BT_MAC=$MAC_ADDR
EOF
    systemctl --user daemon-reload
    systemctl --user restart openrcsp.service || true
fi

# 8. Post-install health check
SVC_STATE="$(systemctl --user is-active openrcsp.service 2>/dev/null || echo inactive)"
DBUS_OK="no"
if command -v busctl >/dev/null 2>&1 && busctl --user introspect "$APP_ID" "$OBJ_PATH" >/dev/null 2>&1; then
    DBUS_OK="yes"
fi
GUI_OK="no"
if "$HOME/.local/bin/openrcsp-gui" --smoke >/dev/null 2>&1; then
    GUI_OK="yes"
fi
EXT_INFO="n/a"
if [ "$GNOME_SUPPORTED" -eq 1 ] && command -v gnome-extensions >/dev/null 2>&1; then
    EXT_INFO="$(gnome-extensions info "$UUID" 2>/dev/null | awk -F': ' '/State:/ {print $2}' || echo unknown)"
fi

printf '\n\033[1mOpenRCSP Installation Summary\033[0m\n'
printf '  Checkout       : %s\n' "$INSTALL_DIR"
printf '  Daemon service : %s (D-Bus ready: %s)\n' "$SVC_STATE" "$DBUS_OK"
printf '  GTK4 GUI smoke : %s\n' "$GUI_OK"
printf '  GNOME extension: %s (state: %s)\n' "$EXT_STATUS" "$EXT_INFO"
printf '  Uninstall      : %s --uninstall\n' "$INSTALL_DIR/install.sh"

if [ "$GNOME_SUPPORTED" -eq 1 ]; then
    if [ "$SESSION_TYPE" = "wayland" ]; then
        printf '\n\033[33m[!]\033[0m Wayland detected: log out and back in if the Quick Settings ANC slider does not appear immediately.\n'
    elif [ "$SESSION_TYPE" = "x11" ]; then
        printf '\n\033[33m[!]\033[0m X11 detected: press Alt+F2, type "r", and press Enter to reload GNOME Shell if needed.\n'
    fi
fi
