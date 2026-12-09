# OpenRCSP Agent & Contributor Guide

This repository contains the Linux desktop application (`openrcsp-gui`), session D-Bus daemon (`openrcsp-daemon`), GNOME Shell Quick Settings extension, cross-distro `install.sh`, and Flatpak packaging.

## 1. Where Should a PR Go? (Strict Repo Boundary)

- **PR to [OpenRCSP-SDK](https://github.com/JonyBepary/OpenRCSP-SDK) first** for: RCSP opcodes/TLVs, `RcspAuth` variants, chipset quirks (`AC697x`, `AC695x`, `AC700x`, `AC701x`), transport framing (`RFCOMM` / `L2CAP` / `BLE`), EQ math/exporters, `PROTOCOL.md`, and `spec/test_vectors.json`.
  - Then open a follow-up PR in `OpenRCSP` bumping the `sdk/` submodule.
- **PR to `OpenRCSP`** for: Session D-Bus daemon (`io.github.jonybepary.OpenRCSP`), BlueZ auto-discovery, GTK4/Libadwaita GUI, GNOME Quick Settings extension, new desktop frontends (KDE Plasma, Waybar/Hyprland, Cinnamon), `install.sh` distro support, Flatpak/packaging, and `SUPPORTED_DEVICES.md`.

## 2. Non-Negotiable PR Guardrails

1. **Clean-room IP & privacy:** Never commit `.apk`, `.apks`, `.so` binaries, decompiled vendor Java, or raw `.btsnoop` captures containing personal MAC addresses. Anonymize MACs (`00:11:22:33:44:55`) in tests, issues, and docs.
2. **Golden vector contract (Rust migration safety):** Every new opcode, attribute parser, chipset quirk, or framing fix in `OpenRCSP-SDK` MUST add deterministic hex test vector(s) to `spec/test_vectors.json` and pass `test_vectors.py` with zero external dependencies.
3. **Hardware invariants:**
   - Do not break simultaneous A2DP audio + kernel `BTPROTO_RFCOMM` ch 1 on verified devices.
   - Never send `0x06 01` (`RESET_AUTH`) after `RcspAuth` completes.
   - Never hard-code `AncMax` or gate features on `FunctionInfo.functionMask` (can be `0x00000000`).
   - Keep `OpenRCSP-SDK` core (`protocol.py`, `jieli_auth.py`, `eq.py`, `state.py`, `dialect.py`) pure Python stdlib.
   - New chipsets/dialects must implement `RcspDialect` + `register_dialect()` in `OpenRCSP-SDK` (never add vendor `if/else` hacks in `daemon.py` or `gui.py`), preserve `DefaultRcspDialect`, and block destructive writes by default.
4. **D-Bus & GNOME EGO stability:**
   - Treat `io.github.jonybepary.OpenRCSP` D-Bus properties/methods as a stable contract (additive changes only in minor releases).
   - Keep `gnome-extension/` 100% pure GJS (`Gio.DBusProxy`, ESM `constructor()`, `connectObject()`/`disconnectObject()`, zero bundled Python/binaries) so it stays compliant with `extensions.gnome.org` review rules.

## 3. Mandatory Pre-PR Verification Commands

```bash
PYTHONPATH=sdk .venv/bin/python -m unittest discover -s openrcsp/tests -t . -v
PYTHONPATH=sdk .venv/bin/python -m unittest discover -s sdk/openrcsp_sdk/tests -t sdk -v
node --check gnome-extension/openrcsp@jonybepary.github.io/*.js
bash -n install.sh scripts/*.sh && shellcheck -x install.sh scripts/*.sh
xvfb-run -a dbus-run-session -- openrcsp-gui --smoke
appstreamcli validate --no-net packaging/flatpak/io.github.jonybepary.OpenRCSP.metainfo.xml
```
