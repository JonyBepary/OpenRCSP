# Changelog

All notable changes to **OpenRCSP** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.1.0] - 2026-12-09

### Added
- SDK: vendor reference tables extracted from the official JieLi SDKs
  (`Android/iOS-JL_Bluetooth`, `Android/iOS-JL_OTA`): all 70 RCSP opcodes, 55
  `SYS_INFO_ATTR_*`, 35 `FUNCTION_*` sub-commands, 22 `ATTR_TYPE_*`, 11
  `ADV_TYPE_*`, 72 error codes, 16 chip flags, 7 device types, 20 OTA opcodes
  (`openrcsp_sdk/reference.py`, `spec/jieli_reference.json`).
- SDK: `describe_status()`, `opcode_name()`, `chip_name()`,
  `chip_flag_from_project_code()` and chip-flag aware
  `dialect.select_dialect(..., chip_flag=)`.
- SDK: device-driven OTA (`openrcsp_sdk/ota.py`): `0xE1`–`0xE8` payload
  codecs, file-flag inquire, pulled-block serving, `OtaStateMachine`, vendor
  E2/E6 error mapping, golden vectors and an end-to-end fake-device test.
- Daemon/CLI: RCSP failures now include the vendor error name
  (`status=0x1001 SUB_ERR_PARAMETER`).
- Daemon: additive D-Bus properties `HighBassArg1` (i), `HighBassArg2` (i),
  `LightState` (s) and `FeaturesJson` (s), plus the `GetFeatures()` method
  returning the decoded attribute snapshot. Attribute decoding now runs through
  the SDK's `attrs` module, so every verified public attribute reaches the
  daemon (PROTOCOL.md §26). Existing properties/methods are unchanged.
- Extension: the new properties and `GetFeatures` are declared in the D-Bus
  proxy XML so the UI can consume them.
- Daemon: namespaced decoding. SysInfo replies/pushes now dispatch on the
  namespace byte, so the **music** (`0x01`) and **RTC** (`0x02`) namespaces and
  **ID3** (`0x00`) metadata reach the state, and `0x33 PublicSettings` replies
  decode to brightness/flashlight. New additive properties: `MusicTitle`,
  `MusicArtist`, `MusicAlbum`, `MusicPlaying`, `MusicTime`, `MusicTotal`,
  `PlayMode`, `RtcVersion`, `AlarmIndex`, `Brightness`, `Flashlight`.
- Daemon: additive methods `SetHighBass(i,i)` (attribute 11) and
  `SetLightEnabled(b)` (attribute 7, preserving the last known light state).
- GUI: "Sound & Light" card (bass/treble sliders, light switch) and a
  now-playing line in the device status; the refresh path reads the new
  properties. Extension: now-playing menu item and a Light switch.
- SDK: `state.state_changes_for_function()` (namespace dispatch),
  `state.settings_changes()` (0x33), music refresh request, and `Attrs`
  coverage for the new fields.
- SDK: submodule bumped to **v1.1.0** (vendor reference tables, device-driven
  OTA model with firmware writing disabled, RTC alarms, PublicSettings,
  music/ID3, file-transfer family, attribute parity, namespace-aware state).

### Changed
- SDK: opcode names are now vendor-canonical (`CMD_DISCONNECT_CLASSIC_BLUETOOTH`,
  `CMD_ADV_SETTINGS`, …) with the historical OpenRCSP names kept as aliases;
  `0xFF` is `CMD_EXTRA_CUSTOM` (app/QCY tunnel) and `0xF0` is `CMD_CUSTOM`.
- Docs: `PROTOCOL.md` §15 documents the vendor tables and provenance; the
  verification matrix no longer claims the SPP/auth path is unverified.

## [1.0.0] - 2026-12-09

### Added
- Kernel `BTPROTO_RFCOMM` channel 1 transport + `RcspAuth` (E1 / SAFER+) coexistence alongside A2DP/HFP audio.
- BlueZ `ObjectManager` auto-discovery for JieLi `VID 0x05D6` earbuds (`--mac` / `OPENRCSP_BT_MAC` overrides supported).
- Session D-Bus daemon (`io.github.jonybepary.OpenRCSP`) with `--simulate` mode.
- GNOME Shell 45–49 Quick Settings menu toggle (`Noise Control`) with mode switching, ANC strength slider, battery/EQ header, and app launcher.
- GTK4 / Libadwaita companion app (`openrcsp-gui`) with live biquad EQ curve and 10-band persistent hardware EQ.
- Split pure-Python protocol & CLI library into `OpenRCSP-SDK` (`sdk/` submodule).
- Flatpak manifest, AppStream metainfo, systemd user unit, and EGO packager (`scripts/pack-extension.sh`).
