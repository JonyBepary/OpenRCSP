# Supported Devices

| Brand & Model | Chipset / VID | Transport | Verified Features | Status |
| :--- | :--- | :--- | :--- | :--- |
| **HOCO EQ34 Plus ANC** | JieLi AC697x (`0x05D6`) | Kernel `BTPROTO_RFCOMM` ch 1 + `RcspAuth` | L/R/Case Battery, ANC/Transparency + Strength, 10-Band Hardware EQ | **Verified** |
| **QCY MeloBuds N20 Pro** (`HT20S`) | JieLi (`0x05D6`, VID `0x521C`, PID `0x8079`) | Kernel `BTPROTO_RFCOMM` ch 1 (`0xFF` `JL_NEW`) | L/R/Case Battery, ANC Scenes/Transparency, 10-Band EQ v2, LDAC/Multipoint | **Verified (SDK)** |

Have another JieLi RCSP earbud model? Open a [New Device issue](.github/ISSUE_TEMPLATE/new-device.yml) with your `bluetoothctl info` output!
