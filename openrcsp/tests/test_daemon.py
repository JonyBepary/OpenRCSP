"""Daemon-side tests: push parsing, echo handling, clamping, stream reassembly.

No hardware, BlueZ or D-Bus required.

    cd /home/jony/earbud && python3 -m unittest discover -s openrcsp/tests -t .
"""

from __future__ import annotations

import struct
import unittest

from openrcsp_sdk import state as S
from openrcsp_sdk.protocol import (
    ATTR_BATTERY,
    ATTR_CURRENT_NOISE_MODE,
    ATTR_EQ,
    ATTR_EQ_PRESET,
    ATTR_VOLUME,
    CMD_GET_SYS_INFO,
    CMD_NOTIFY_ADV_INFO,
    CMD_UPDATE_SYS_INFO,
    Attr,
    EqValue,
    FrameDecoder,
    VoiceMode,
    decode_attrs,
    encode_command,
    encode_response,
    set_sysinfo_payload,
    FUNC_PUBLIC,
)


class AdvPushTests(unittest.TestCase):
    def test_captured_notify_adv_info(self) -> None:
        # real payload structure from HOCO EQ34 (PROTOCOL.md §8.2), anonymized MAC
        payload = bytes.fromhex("05d680c0e00d2200112233445502605e0065")
        changes = S.parse_adv_push(payload)
        self.assertEqual(changes["LeftBattery"], 96)
        self.assertEqual(changes["RightBattery"], 94)
        self.assertEqual(changes["CaseBattery"], 0)
        self.assertEqual(changes["Battery"], 94)      # min(96, 94)
        self.assertFalse(changes["Charging"])         # bit7 clear

    def test_charging_bit(self) -> None:
        changes = S.parse_adv_push(bytes([0x80 | 42]))
        self.assertEqual(changes["Battery"], 42)
        self.assertTrue(changes["Charging"])

    def test_ltv_battery_entry(self) -> None:
        # [len=2][type=0][0x80|77]  -> battery 77, charging
        payload = bytes([2, 0, 0x80 | 77, 2, 1, 0x41, 0x42])
        changes = S.parse_adv_push(payload)
        self.assertEqual(changes["Battery"], 77)
        self.assertTrue(changes["Charging"])

    def test_clamps_over_100(self) -> None:
        self.assertEqual(S.clamp_battery(0x7F), 100)
        self.assertEqual(S.clamp_battery(0x00), 0)

    def test_empty_payload(self) -> None:
        self.assertEqual(S.parse_adv_push(b""), {})


class EchoTests(unittest.TestCase):
    def test_update_sysinfo_echo_eq_and_anc(self) -> None:
        vm = VoiceMode(mode=1, left_max=6, right_max=6, left_cur=4, right_cur=4)
        payload = bytes([FUNC_PUBLIC]) + (
            Attr(ATTR_EQ, EqValue(mode=4, dynamic=False,
                                  gains=[0, 0, 0, 4, 4, 4, 0, 2, 3, 4]).encode()).encode()
            + Attr(ATTR_CURRENT_NOISE_MODE, vm.encode()).encode()
            + Attr(ATTR_VOLUME, bytes([19])).encode()
        )
        # 0x09 UpdateSysInfo body is: function + attr TLVs
        changes = S.state_changes_from_attrs(decode_attrs(payload[1:]))
        self.assertEqual(changes["EqPreset"], 4)
        self.assertEqual(changes["AncMode"], 1)
        self.assertEqual(changes["AncMax"], 6)
        self.assertEqual(changes["AncLevel"], 4)
        self.assertEqual(changes["Volume"], 19)

    def test_echo_with_short_attr_is_ignored(self) -> None:
        changes = S.state_changes_from_attrs([Attr(ATTR_CURRENT_NOISE_MODE, b"\x01\x02")])
        self.assertEqual(changes, {})

    def test_echo_bad_eq_payload_does_not_raise(self) -> None:
        changes = S.state_changes_from_attrs([Attr(ATTR_EQ, b"")])
        self.assertEqual(changes, {})


class ClampTests(unittest.TestCase):
    def test_clamp_anc_level(self) -> None:
        self.assertEqual(S.clamp_anc_level(9, 6), 6)
        self.assertEqual(S.clamp_anc_level(-3, 6), 0)
        self.assertEqual(S.clamp_anc_level(3, 0), 0)   # no level control
        self.assertEqual(S.clamp_anc_level(2, 6), 2)

    def test_build_voice_mode_preserves_max(self) -> None:
        st = S.DeviceState(anc_mode=1, anc_max=8, anc_level=5)
        vm = S.build_voice_mode(st, mode=2)
        self.assertEqual(vm.mode, 2)
        self.assertEqual(vm.left_max, 8)
        self.assertEqual(vm.right_max, 8)
        self.assertEqual(vm.left_cur, 5)

    def test_build_voice_mode_level_override_clamped(self) -> None:
        st = S.DeviceState(anc_mode=1, anc_max=4, anc_level=1)
        vm = S.build_voice_mode(st, level=99)
        self.assertEqual(vm.left_cur, 4)
        self.assertEqual(vm.mode, 1)

    def test_state_dbus_dict_keys(self) -> None:
        keys = set(S.DeviceState().as_dbus())
        self.assertEqual(keys, {
            "Connected", "DeviceName", "Battery", "Charging",
            "LeftBattery", "LeftCharging", "RightBattery", "RightCharging",
            "CaseBattery", "CaseCharging",
            "AncMode", "AncLevel", "AncMax", "EqPreset", "EqGains", "EqFreqs", "Volume",
        })


class EqStateTests(unittest.TestCase):
    """EqGains / EqFreqs handling (daemon properties are pure state reads)."""

    def test_eq_value_sets_gains_and_preset(self) -> None:
        value = EqValue(mode=9, dynamic=False,
                        gains=[1, -2, 3, -4, 5, -6, 7, -8, 9, -10])
        changes = S.state_changes_from_attrs([Attr(ATTR_EQ, value.encode())])
        self.assertEqual(changes["EqPreset"], 9)
        self.assertEqual(changes["EqGains"], [1, -2, 3, -4, 5, -6, 7, -8, 9, -10])

    def test_preset_attribute_sets_freqs(self) -> None:
        from openrcsp_sdk.protocol import EqPreset

        freqs = [30, 60, 120, 250, 500, 1000, 2000, 4000, 8000, 16000]
        body = bytearray([len(freqs)])
        for f in freqs:
            body += f.to_bytes(2, "big")
        body += bytes([0]) + bytes([0] * 10)
        changes = S.state_changes_from_attrs([Attr(ATTR_EQ_PRESET, bytes(body))])
        self.assertEqual(changes["EqFreqs"], freqs)
        self.assertEqual(EqPreset.decode(bytes(body)).freqs, freqs)

    def test_preset_without_freqs_is_ignored(self) -> None:
        self.assertEqual(S.state_changes_from_attrs([Attr(ATTR_EQ_PRESET, b"\x00")]), {})

    def test_defaults_are_lists_not_shared(self) -> None:
        a, b = S.DeviceState(), S.DeviceState()
        a.eq_gains.append(5)
        self.assertEqual(b.eq_gains, [])
        from openrcsp_sdk import eq as eqmod
        self.assertEqual(len(eqmod.DEFAULT_FREQS), 10)


class StreamTests(unittest.TestCase):
    """FrameDecoder used by the daemon must survive arbitrary TCP/RFCOMM splits."""

    def test_split_across_every_boundary(self) -> None:
        frames = [
            encode_command(CMD_GET_SYS_INFO, bytes([FUNC_PUBLIC, 0, 0, 0, 0x10]), sn=1),
            encode_response(CMD_GET_SYS_INFO, sn=1, payload=bytes([FUNC_PUBLIC])),
            encode_command(CMD_UPDATE_SYS_INFO, b"\xff", sn=2),
        ]
        blob = b"".join(frames)
        for cut in range(1, len(blob)):
            dec = FrameDecoder()
            got = dec.feed(blob[:cut]) + dec.feed(blob[cut:])
            self.assertEqual(len(got), 3, f"cut at {cut}")
            self.assertEqual([f.sn for f in got], [1, 1, 2])

    def test_daemon_style_byte_by_byte(self) -> None:
        blob = encode_command(CMD_NOTIFY_ADV_INFO, bytes.fromhex("05d680c0e00d22"), sn=4)
        dec = FrameDecoder()
        out = []
        for byte in blob:
            out.extend(dec.feed(bytes([byte])))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].opcode, CMD_NOTIFY_ADV_INFO)

    def test_garbage_between_frames(self) -> None:
        good = encode_command(CMD_GET_SYS_INFO, b"\xff", sn=9)
        dec = FrameDecoder()
        out = dec.feed(b"\x00\x11\x22" + good + b"\x33")
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].sn, 9)


class PayloadShapeTests(unittest.TestCase):
    def test_set_sysinfo_payload_layout(self) -> None:
        vm = VoiceMode(mode=1, left_max=6, right_max=6, left_cur=3, right_cur=3)
        payload = set_sysinfo_payload(
            FUNC_PUBLIC, [Attr(ATTR_CURRENT_NOISE_MODE, vm.encode())])
        self.assertEqual(payload[0], 0xFF)
        self.assertEqual(payload[1], 10)            # len = 1 + 9 bytes
        self.assertEqual(payload[2], ATTR_CURRENT_NOISE_MODE)
        self.assertEqual(len(payload), 2 + 10)

    def test_eq_write_wire_example(self) -> None:
        # PROTOCOL.md §7.3: mode 0 + Classic gains
        value = EqValue(mode=0, dynamic=False,
                        gains=[0, 8, 8, 4, 0, 0, 0, 0, 2, 2])
        payload = set_sysinfo_payload(FUNC_PUBLIC, [Attr(ATTR_EQ, value.encode())])
        self.assertEqual(payload.hex(), "ff0c040000080804000000000202")

    def test_battery_attr_roundtrip(self) -> None:
        attr = Attr(ATTR_BATTERY, bytes([88]))
        decoded, used = Attr.decode_one(attr.encode())
        self.assertEqual(decoded.type, ATTR_BATTERY)
        self.assertEqual(decoded.data, b"\x58")
        self.assertEqual(used, len(attr.encode()))


def _have_dbus() -> bool:
    try:
        import openrcsp.daemon  # noqa: F401
        return True
    except Exception:
        return False


@unittest.skipUnless(_have_dbus(), "needs dbus-next or dbus-fast")
class ServiceTests(unittest.IsolatedAsyncioTestCase):
    """Exercise the daemon's methods against the in-process simulated device."""

    async def asyncSetUp(self) -> None:
        from openrcsp.daemon import HocoService

        self.svc = HocoService("84:00:00:00:00:01", simulate=True)
        await self.svc.attach()

    async def asyncTearDown(self) -> None:
        await self.svc.detach()

    async def test_attach_populates_state(self) -> None:
        st = self.svc._state
        self.assertTrue(st.connected)
        self.assertEqual(st.device_name, "HOCO EQ34 Plus ANC")
        self.assertEqual(st.left_battery, 85)
        self.assertEqual(st.right_battery, 80)
        self.assertEqual(st.case_battery, 60)
        self.assertTrue(st.case_charging)
        self.assertEqual(st.battery, 80)
        self.assertFalse(st.charging)
        self.assertEqual(st.anc_max, 6)
        self.assertEqual(st.anc_mode, 1)

    async def test_set_anc_mode_preserves_max(self) -> None:
        await self.svc.do_set_anc_mode(2)
        self.assertEqual(self.svc._state.anc_mode, 2)
        self.assertEqual(self.svc._state.anc_max, 6)

    async def test_set_anc_level_clamped_to_max(self) -> None:
        await self.svc.do_set_anc_level(99)
        self.assertEqual(self.svc._state.anc_level, 6)

    async def test_set_eq_preset_and_gains(self) -> None:
        await self.svc.do_set_eq_preset(4)
        self.assertEqual(self.svc._state.eq_preset, 4)
        await self.svc.do_set_eq_gains([1, 2, 3, 4, 5, 6, 7, 8, 9, 10])
        self.assertEqual(self.svc._state.eq_preset, 9)   # custom slot

    async def test_set_eq_gains_writes_mode_9(self) -> None:
        gains = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
        await self.svc.do_set_eq_gains(gains)
        self.assertEqual(self.svc._state.eq_gains, gains)
        self.assertEqual(self.svc._state.eq_preset, 9)

    async def test_eq_freqs_from_device(self) -> None:
        await self.svc.refresh_state()
        self.assertEqual(self.svc._state.eq_freqs,
                         [31, 63, 125, 250, 500, 1000, 2000, 4000, 8000, 16000])

    async def test_set_volume(self) -> None:
        await self.svc.do_set_volume(21)
        self.assertEqual(self.svc._state.volume, 21)

    async def test_disconnect_marks_state(self) -> None:
        await self.svc.detach()
        self.assertFalse(self.svc._state.connected)


class DiscoveryTests(unittest.TestCase):
    def test_select_rcsp_device_prefers_jieli_modalias(self) -> None:
        from openrcsp.daemon import select_rcsp_device

        objects = {
            "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_01": {
                "org.bluez.Device1": {
                    "Address": "AA:BB:CC:DD:EE:01",
                    "Connected": True,
                    "Modalias": "usb:v046DpC52Bd0001",
                    "UUIDs": [
                        "00001101-0000-1000-8000-00805f9b34fb",
                        "0000110b-0000-1000-8000-00805f9b34fb",
                    ],
                }
            },
            "/org/bluez/hci0/dev_00_11_22_33_44_55": {
                "org.bluez.Device1": {
                    "Address": "00:11:22:33:44:55",
                    "Connected": True,
                    "Modalias": "bluetooth:v05D6p000Ad0200",
                    "UUIDs": [],
                }
            },
        }
        self.assertEqual(select_rcsp_device(objects), "00:11:22:33:44:55")

    def test_select_rcsp_device_ignores_disconnected(self) -> None:
        from openrcsp.daemon import select_rcsp_device

        objects = {
            "/org/bluez/hci0/dev_00_11_22_33_44_55": {
                "org.bluez.Device1": {
                    "Address": "00:11:22:33:44:55",
                    "Connected": False,
                    "Modalias": "bluetooth:v05D6p000Ad0200",
                }
            }
        }
        self.assertIsNone(select_rcsp_device(objects))


if __name__ == "__main__":
    unittest.main()
