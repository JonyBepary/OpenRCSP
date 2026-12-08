# Changelog

All notable changes to **OpenRCSP** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.0] - 2026-12-09

### Added
- Kernel `BTPROTO_RFCOMM` channel 1 transport + `RcspAuth` (E1 / SAFER+) coexistence alongside A2DP/HFP audio.
- BlueZ `ObjectManager` auto-discovery for JieLi `VID 0x05D6` earbuds (`--mac` / `OPENRCSP_BT_MAC` overrides supported).
- Session D-Bus daemon (`io.github.jonybepary.OpenRCSP`) with `--simulate` mode.
- GNOME Shell 45–49 Quick Settings menu toggle (`Noise Control`) with mode switching, ANC strength slider, battery/EQ header, and app launcher.
- GTK4 / Libadwaita companion app (`openrcsp-gui`) with live biquad EQ curve and 10-band persistent hardware EQ.
- Split pure-Python protocol & CLI library into `OpenRCSP-SDK` (`sdk/` submodule).
- Flatpak manifest, AppStream metainfo, systemd user unit, and EGO packager (`scripts/pack-extension.sh`).
