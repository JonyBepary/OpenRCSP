# Adding a New Earbud Model or JieLi Chipset

Follow these steps to verify and add support for a new JieLi RCSP device.

## Step 1: Collect Device Fingerprint

Pair and connect the earbuds in Bluetooth, then run:

```bash
bluetoothctl info <MAC>
```

Record:
- Device name
- `Modalias` (e.g., `usb:v05D6p000Ad0100` — JieLi VID is `0x05D6`)
- `UUIDs` (SPP / HFP / A2DP / GATT)

*(Always anonymize personal MAC addresses as `00:11:22:33:44:55` in issues and PRs.)*

## Step 2: Run Read-Only Diagnostics

Using `openrcsp-cli` (from `sdk/`):

```bash
openrcsp-cli info 00:11:22:33:44:55 --raw
openrcsp-cli battery 00:11:22:33:44:55
openrcsp-cli eq-show 00:11:22:33:44:55
```

Check:
1. **Transport:** Does kernel `BTPROTO_RFCOMM` ch 1 connect alongside A2DP, or does the unit use another RFCOMM channel or BLE (`AE01`/`AE02`)?
2. **`RcspAuth`:** Does it complete the E1 handshake?
3. **`GetTargetInfo` (`0x03`):** Note `projectCode` / firmware version.
4. **`VoiceMode`:** Note `AncMax` (`left_max` / `right_max`) — never hard-code `16384`.
5. **`EqPreset`:** Note `EqFreqs` count (e.g., 10 bands vs 5 bands) and which static mode persists custom gains (mode `9` on AC697x).

## Step 3: Where to Open Your PR

- **Works out of the box:** Open a PR directly in **`OpenRCSP`** adding your device row to [`SUPPORTED_DEVICES.md`](../SUPPORTED_DEVICES.md).
- **Needs chipset-specific quirk** (different RFCOMM channel, `0xFF CMD_CUSTOM` tunnel, BLE-only auth, 5-band EQ, different `0xC2` battery layout):
  1. Open a PR in **`OpenRCSP-SDK`** implementing an `RcspDialect` subclass in `openrcsp_sdk/` (`register_dialect()`), keeping `DefaultRcspDialect` untouched, blocking destructive writes (factory reset / clear pairing / rename) by default, and emitting normalized `DeviceState` keys.
  2. Add unit tests + deterministic `GetTargetInfo` and command/response hex test vectors in `spec/test_vectors.json`.
  3. Open a follow-up PR in **`OpenRCSP`** bumping the `sdk/` submodule and updating `SUPPORTED_DEVICES.md` (zero vendor `if/else` hacks in `daemon.py` or `gui.py`).
