<p align="center">
  <img src="docs/assets/banner.svg" alt="OpenRCSP Banner" width="100%" />
</p>

<p align="center">
  <a href="https://github.com/JonyBepary/OpenRCSP/releases/tag/v1.0.0"><img src="https://img.shields.io/github/v/release/JonyBepary/OpenRCSP" alt="Release" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License: MIT" /></a>
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB.svg" alt="Python 3.10+" />
  <img src="https://img.shields.io/badge/GNOME-45--49-4A86CF.svg" alt="GNOME 45–49" />
  <a href="https://github.com/JonyBepary/OpenRCSP/actions/workflows/ci.yml"><img src="https://github.com/JonyBepary/OpenRCSP/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
</p>

Native Linux control for **JieLi RCSP** Bluetooth earbuds (ANC, Transparency, Strength, Battery, and 10-band persistent hardware EQ), built with a pure-Python backend over kernel `BTPROTO_RFCOMM` + `RcspAuth` (E1 / SAFER+), a **GTK4 / Libadwaita** companion app, and a **GNOME Shell 45–49** Quick Settings extension.

## Screenshots

| GNOME Quick Settings | GTK4 / Libadwaita Companion App |
| :---: | :---: |
| <img src="docs/assets/quick-settings.png" alt="Quick Settings ANC Slider" width="360" /> | <img src="docs/assets/eq-window.png" alt="OpenRCSP Equalizer Window" width="420" /> |

---

## Features

- **Simultaneous A2DP Audio + Live Control:** Uses kernel `BTPROTO_RFCOMM` channel 1 + `RcspAuth` alongside BlueZ A2DP/HFP without dropping music playback.
- **BlueZ Auto-Discovery:** Automatically detects connected JieLi earbuds (`VID 0x05D6`) via BlueZ `ObjectManager` (`--mac` / `OPENRCSP_BT_MAC` optional).
- **Noise Control:** Switch **Off / ANC / Transparency** and adjust **ANC Strength** live from GNOME Quick Settings or the desktop app.
- **10-Band Persistent Hardware EQ:** Real-time biquad response curve, factory presets, custom bands (`-12` to `+12 dB`) saved on the earbuds, plus PipeWire / CamillaDSP export via CLI.
- **Battery & Charging Status:** Live battery percentage and charging indicator in both Quick Settings and the header bar.

---

## Quick Install

### One-Command Installer (Ubuntu, Fedora, Arch, openSUSE)

Detects your distro package manager, installs GTK4 / Libadwaita bindings, sets up the Python virtual environment + D-Bus daemon, and enables the GNOME Shell 45–49 Quick Settings extension (skipping it cleanly on non-GNOME desktops):

```bash
curl -fsSL https://raw.githubusercontent.com/JonyBepary/OpenRCSP/main/install.sh | bash
```

Preview without making changes or uninstall cleanly:

```bash
curl -fsSL https://raw.githubusercontent.com/JonyBepary/OpenRCSP/main/install.sh | bash -s -- --dry-run
~/.local/share/openrcsp/install.sh --uninstall
```

<details>
<summary>Manual install (Ubuntu / Debian)</summary>

1. Install GTK4 / Libadwaita Python bindings (Ubuntu 24.04+):

```bash
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1
```

2. Clone and install OpenRCSP (daemon, CLI, GUI, and GNOME Quick Settings extension):

```bash
git clone --recurse-submodules https://github.com/JonyBepary/OpenRCSP.git
cd OpenRCSP
./install.sh
```

*(Alternatively, download the GNOME Shell extension zip directly from the [v1.0.0 Release](https://github.com/JonyBepary/OpenRCSP/releases/tag/v1.0.0).)*

</details>

### Flatpak *(Flathub pending)*

```bash
flatpak-builder --user --install --force-clean build-dir \
  packaging/flatpak/io.github.jonybepary.OpenRCSP.yml
flatpak run io.github.jonybepary.OpenRCSP
```

---

## Requirements & Troubleshooting

- **GNOME Shell 45–49 extension not appearing right away:** Log out and back in (Wayland) so GNOME Shell discovers the newly linked `openrcsp@jonybepary.github.io` extension, then run `gnome-extensions enable openrcsp@jonybepary.github.io`.
- **ANC / RCSP requests time out or drop (`[Errno 110]`):** Check that PipeWire has not switched the earbuds from `a2dp-sink` into `headset-head-unit` (HFP SCO) because a background dictation or voice app is capturing from the earbud mic. Keep the system default input on your PC mic (or switch the Bluetooth card back to A2DP in Sound Settings / `wpctl set-profile`).
- **Daemon logs:** `journalctl --user -u openrcsp -n 50 --no-pager`
- **Test UI without hardware:**
  ```bash
  ./.venv/bin/python -m openrcsp.daemon --simulate --no-bluez
  openrcsp-gui
  ```

---

## Architecture

```text
Kernel RFCOMM ch 1 + RcspAuth (openrcsp.daemon)
        │
        ▼  Session D-Bus (io.github.jonybepary.OpenRCSP)
   ┌────┴────────────────────────────────────────┐
   ▼                                             ▼
GNOME Shell 45–49 Extension              GTK4 / Libadwaita App
(openrcsp@jonybepary.github.io)          (openrcsp-gui)
```

- Pure-Python SDK & CLI: **[OpenRCSP-SDK](https://github.com/JonyBepary/OpenRCSP-SDK)** (included at [`sdk/`](sdk/))
- Protocol & Auth specification: [sdk/PROTOCOL.md](sdk/PROTOCOL.md)
- Verified hardware list: [SUPPORTED_DEVICES.md](SUPPORTED_DEVICES.md)

---

## Packaging & Maintainers

- Build EGO extension bundle (`dist/openrcsp@jonybepary.github.io.shell-extension.zip`): `./scripts/pack-extension.sh`
- See [CONTRIBUTING.md](CONTRIBUTING.md) for local CI checks (`unittest`, `node --check`, `appstreamcli validate`, and `--simulate` smoke tests).

---

## Roadmap

- [ ] Publish on **Flathub** (`io.github.jonybepary.OpenRCSP`)
- [ ] Publish extension on **GNOME Shell Extensions (EGO)**
- [ ] Expand [SUPPORTED_DEVICES.md](SUPPORTED_DEVICES.md) for more JieLi AC697x / AC70xx earbuds
- [ ] Optional Rust daemon backend (v2)

---

## Disclaimer

OpenRCSP is an independent, clean-room interoperability project and is **not affiliated with, endorsed by, or associated with** Zhuhai JieLi Technology, HOCO, or any earbud manufacturer.
