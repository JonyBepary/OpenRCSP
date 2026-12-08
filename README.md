<p align="center">
  <img src="docs/assets/banner.svg" alt="OpenRCSP Banner" width="100%" />
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License: MIT" /></a>
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB.svg" alt="Python 3.10+" />
  <img src="https://img.shields.io/badge/GNOME-45--49-4A86CF.svg" alt="GNOME 45–49" />
  <a href="https://github.com/JonyBepary/OpenRCSP/actions/workflows/ci.yml"><img src="https://github.com/JonyBepary/OpenRCSP/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
</p>

Native Linux control for **JieLi RCSP** Bluetooth earbuds (ANC, Transparency, Strength, Battery, and 10-band persistent hardware EQ) — pure Python backend over kernel `BTPROTO_RFCOMM` + `RcspAuth` (E1 / SAFER+), a **GTK4 / Libadwaita** companion app, and a **GNOME Shell 45–49** Quick Settings extension.

---

## Screenshots

| GNOME Quick Settings | GTK4 / Libadwaita Companion App |
| :---: | :---: |
| ![Quick Settings](docs/assets/quick-settings.png) | ![Equalizer Window](docs/assets/eq-window.png) |

> *TODO: Capture `docs/assets/quick-settings.png` and `docs/assets/eq-window.png` before tagging `v1.0.0`.*

---

## Features

- **Simultaneous A2DP Audio + Live Control:** Uses kernel `BTPROTO_RFCOMM` channel 1 + `RcspAuth` alongside BlueZ A2DP/HFP without dropping music playback.
- **Auto-Discovery:** Automatically discovers connected JieLi earbuds (`VID 0x05D6`) via BlueZ `ObjectManager` (`--mac` / `OPENRCSP_BT_MAC` optional).
- **Noise Control:** Switch **Off / ANC / Transparency** and adjust **ANC Strength** live from GNOME Quick Settings or the desktop app.
- **10-Band Persistent Hardware EQ:** Real-time biquad response curve, factory presets, custom bands (`-12` to `+12 dB`) saved on the earbuds, plus PipeWire / CamillaDSP export via CLI.
- **Battery & Charging Status:** Live battery percentage and charging indicator in both Quick Settings and the header bar.

---

## Quick Install

### Ubuntu / Native Linux

```bash
git clone --recurse-submodules https://github.com/JonyBepary/OpenRCSP.git
cd OpenRCSP
python3 -m venv .venv
./.venv/bin/pip install dbus-next
./scripts/install.sh --install
```

### Flatpak *(Flathub pending)*

```bash
flatpak-builder --user --install --force-clean build-dir \
  packaging/flatpak/io.github.jonybepary.OpenRCSP.yml
flatpak run io.github.jonybepary.OpenRCSP
```

### GNOME Shell Extension *(EGO pending)*

```bash
./scripts/pack-extension.sh
# Upload dist/openrcsp@jonybepary.github.io.shell-extension.zip to extensions.gnome.org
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

- Pure-Python SDK & CLI: **[OpenRCSP-SDK](https://github.com/JonyBepary/OpenRCSP-SDK)** (included as [`sdk/`](sdk/))
- Protocol & Auth specification: [sdk/PROTOCOL.md](sdk/PROTOCOL.md)
- Verified hardware list: [SUPPORTED_DEVICES.md](SUPPORTED_DEVICES.md)

---

## Disclaimer

OpenRCSP is an independent, clean-room interoperability project and is **not affiliated with, endorsed by, or associated with** Zhuhai JieLi Technology, HOCO, or any earbud manufacturer.
