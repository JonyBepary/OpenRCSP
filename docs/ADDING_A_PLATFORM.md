# Adding a New Desktop Platform or Linux Distro

## 1. Adding a New Desktop UI (KDE Plasma, Waybar/Hyprland, Cinnamon, etc.)

All desktop frontends **must** talk to the session D-Bus daemon (`io.github.jonybepary.OpenRCSP` at `/io/github/jonybepary/OpenRCSP`) instead of re-implementing Bluetooth or RCSP sockets.

- **Offline development & testing:** Run the daemon in simulation mode with no hardware:
  ```bash
  ./.venv/bin/python -m openrcsp.daemon --simulate --no-bluez --log-level INFO
  ```
- **D-Bus contract:** Consume read-only properties (`Connected`, `DeviceName`, `Battery`, `Charging`, `LeftBattery`, `RightBattery`, `CaseBattery`, `AncMode`, `AncLevel`, `AncMax`, `EqPreset`, `EqGains`, `EqFreqs`, `Volume`) and methods (`SetAnc`, `SetAncMode`, `SetAncLevel`, `SetEqPreset`, `SetEqGains`, `SetVolume`, `Refresh`).
- **Installer integration:** Wire optional desktop detection into [`install.sh`](../install.sh) so non-matching desktops skip unrelated extensions cleanly.

## 2. Adding a New Linux Distro / Package Manager

1. Add a distro `ID` / `ID_LIKE` branch in [`install.sh`](../install.sh) mapping `PKG_MGR` and `PKGS` (`git`, `python3`, `PyGObject`, `GTK 4.0`, `Libadwaita 1`, `bluez`).
2. Verify locally:
   ```bash
   bash -n install.sh scripts/*.sh
   shellcheck -x install.sh scripts/*.sh
   ./install.sh --dry-run
   ```
