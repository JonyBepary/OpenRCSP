"""Daemon-side tests: push parsing, echo handling, clamping, stream reassembly.

No hardware, BlueZ or D-Bus required.

    cd /home/jony/earbud && python3 -m unittest discover -s openrcsp/tests -t .
"""

from __future__ import annotations

import asyncio
import struct
import unittest
from unittest import mock

from openrcsp_sdk import protocol as P
from openrcsp_sdk import qcy_jl_new as Q
from openrcsp_sdk import state as S
from openrcsp_sdk.protocol import (
    ATTR_BATTERY,
    ATTR_CURRENT_NOISE_MODE,
    ATTR_EQ,
    ATTR_EQ_PRESET,
    ATTR_VOLUME,
    CMD_CUSTOM,
    CMD_GET_SYS_INFO,
    CMD_GET_TARGET_INFO,
    CMD_NOTIFY_ADV_INFO,
    CMD_UPDATE_SYS_INFO,
    LTV_NAME,
    LTV_PROTOCOL_VERSION,
    LTV_VID_AND_PID,
    Attr,
    EqValue,
    Frame,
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
            # additive: attribute parity (PROTOCOL.md §26)
            "HighBassArg1", "HighBassArg2", "LightState", "FeaturesJson",
            # additive: namespaced decoding (PROTOCOL.md §28)
            "MusicTitle", "MusicArtist", "MusicAlbum", "MusicPlaying",
            "MusicTime", "MusicTotal", "PlayMode",
            "RtcVersion", "AlarmIndex", "Brightness", "Flashlight",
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


@unittest.skipUnless(_have_dbus(), "needs dbus-next or dbus-fast")
class DialectAuthAttachTests(unittest.IsolatedAsyncioTestCase):
    async def test_unauthenticated_qcy_dialect_attaches_and_controls(self) -> None:
        from openrcsp.daemon import HocoService, SimulatedSppClient

        class _UnauthQcyClient(SimulatedSppClient):
            def __init__(self, *args, **kwargs) -> None:
                super().__init__(*args, **kwargs)
                self._qcy_anc = bytes.fromhex("010302")
                self._qcy_eq = Q.QCY_N20_PRO_PRESETS["default"].encode()
                self._qcy_vol = 5

            async def connect(self, timeout: float = 10.0) -> None:
                await super().connect(timeout=timeout)
                self.authenticated = False

            async def request(self, opcode: int, payload: bytes = b"",
                              timeout: float = 2.0) -> Frame:
                await asyncio.sleep(0.01)
                sn = self._next_sn()

                def rsp(body: bytes, status: int = 0) -> Frame:
                    return Frame(opcode=opcode, is_command=False, has_response=False,
                                 status=status, sn=sn, payload=body)

                if opcode == CMD_GET_TARGET_INFO:
                    ltv = (
                        Attr(LTV_PROTOCOL_VERSION, b"\x20").encode()
                        + Attr(LTV_VID_AND_PID, bytes.fromhex("1c528079")).encode()
                        + Attr(LTV_NAME, b"QCY MeloBuds N20 Pro").encode()
                    )
                    return rsp(ltv)

                if opcode == getattr(P, "CMD_EXTRA_CUSTOM", CMD_CUSTOM):
                    if len(payload) >= 3 and payload[:2] == b"\xfe\x01":
                        cid = payload[2]
                        if cid == Q.QCY_CMD_BATTERY:
                            return rsp(bytes([cid, 3]) + bytes.fromhex("645a00"))
                        if cid == Q.QCY_CMD_ANC:
                            return rsp(bytes([cid, len(self._qcy_anc)]) + self._qcy_anc)
                        if cid == Q.QCY_CMD_EQ_V2:
                            return rsp(bytes([cid, len(self._qcy_eq)]) + self._qcy_eq)
                        if cid == Q.QCY_CMD_TONE_VOLUME:
                            return rsp(bytes([cid, 2, self._qcy_vol, 8]))
                        return rsp(b"")
                    cid, params = Q.decode_item(payload)
                    if cid == Q.QCY_CMD_ANC:
                        self._qcy_anc = params
                    elif cid == Q.QCY_CMD_EQ_V2:
                        self._qcy_eq = params
                    elif cid == Q.QCY_CMD_TONE_VOLUME and params:
                        self._qcy_vol = params[0]
                    return rsp(b"")

                return rsp(b"")

        svc = HocoService("00:11:22:33:44:55", simulate=True)
        svc._client = _UnauthQcyClient(
            "00:11:22:33:44:55",
            on_push=svc._handle_push,
            on_disconnect=svc._handle_disconnect,
        )
        try:
            await svc.attach()
            self.assertEqual(svc._dialect.name, "qcy-jl-new")
            self.assertFalse(svc._dialect.capabilities.requires_rcsp_auth)
            self.assertTrue(svc._state.connected)
            self.assertEqual(svc._state.device_name, "QCY MeloBuds N20 Pro")
            self.assertEqual(svc._state.left_battery, 100)
            self.assertEqual(svc._state.right_battery, 90)
            self.assertEqual(svc._state.anc_mode, 1)
            self.assertEqual(svc._state.anc_level, 2)
            self.assertEqual(svc._state.anc_max, 2)
            self.assertEqual(svc._state.eq_preset, 0)
            self.assertEqual(svc._state.volume, 5)

            await svc.do_set_anc(2, 4)
            self.assertEqual(svc._state.anc_mode, 2)
            await svc.do_set_eq_preset(2)
            self.assertEqual(svc._state.eq_preset, 2)
            await svc.do_set_eq_gains([1, 0, -1, 0, 2, 0, 0, 0, 0, 3])
            self.assertEqual(svc._state.eq_preset, 9)
            await svc.do_set_volume(6)
            self.assertEqual(svc._state.volume, 6)
        finally:
            await svc.detach()

    async def test_unauthenticated_default_dialect_rejected(self) -> None:
        from openrcsp.daemon import HocoService, SimulatedSppClient

        class _UnauthHocoClient(SimulatedSppClient):
            async def connect(self, timeout: float = 10.0) -> None:
                await super().connect(timeout=timeout)
                self.authenticated = False

        svc = HocoService("00:11:22:33:44:55", simulate=True)
        svc._client = _UnauthHocoClient(
            "00:11:22:33:44:55",
            on_push=svc._handle_push,
            on_disconnect=svc._handle_disconnect,
        )
        with self.assertRaises(ConnectionError):
            await svc.attach()
        self.assertFalse(svc._state.connected)
        self.assertFalse(svc._client.connected)

    async def test_async_spp_connect_falls_back_to_clean_socket_on_auth_error(self) -> None:
        import errno
        import openrcsp.daemon as daemon_mod
        from openrcsp.daemon import AsyncSppClient

        loop = asyncio.get_running_loop()
        s1 = mock.MagicMock()
        s1.fileno.return_value = 98
        s2 = mock.MagicMock()
        s2.fileno.return_value = 99

        client = AsyncSppClient("00:11:22:33:44:55")
        with (
            mock.patch.object(daemon_mod, "_AUTH_FALLBACK_SETTLE_S", 0.0),
            mock.patch.object(client, "_open_rfcomm_socket", new=mock.AsyncMock(side_effect=[s1, s2])),
            mock.patch.object(client, "_authenticate", side_effect=ConnectionError("no RcspAuth answer")),
            mock.patch.object(loop, "add_reader") as add_reader_mock,
            mock.patch.object(loop, "remove_reader"),
        ):
            await client.connect()
            s1.close.assert_called_once()
            s2.setblocking.assert_called_once_with(False)
            add_reader_mock.assert_called_once_with(99, client._on_readable)
            self.assertIs(client._sock, s2)
            self.assertFalse(client.authenticated)
            self.assertTrue(client.connected)
            client._sock = None

    async def test_async_spp_connect_retries_ebusy_on_auth_fallback(self) -> None:
        import errno
        import openrcsp.daemon as daemon_mod
        from openrcsp.daemon import AsyncSppClient

        loop = asyncio.get_running_loop()
        s1 = mock.MagicMock()
        s1.fileno.return_value = 96
        s2 = mock.MagicMock()
        s2.fileno.return_value = 97

        client = AsyncSppClient("00:11:22:33:44:55")
        with (
            mock.patch.object(daemon_mod, "_AUTH_FALLBACK_SETTLE_S", 0.0),
            mock.patch.object(
                client,
                "_open_rfcomm_socket",
                new=mock.AsyncMock(
                    side_effect=[s1, OSError(errno.EBUSY, "Device or resource busy"), s2]
                ),
            ),
            mock.patch.object(client, "_authenticate", side_effect=ConnectionError("no device challenge")),
            mock.patch.object(loop, "add_reader") as add_reader_mock,
            mock.patch.object(loop, "remove_reader"),
        ):
            await client.connect()
            s1.close.assert_called_once()
            add_reader_mock.assert_called_once_with(97, client._on_readable)
            self.assertIs(client._sock, s2)
            self.assertTrue(client.connected)
            client._sock = None


class NamespacedFeatureTests(unittest.IsolatedAsyncioTestCase):
    """do_set_high_bass / do_set_light_enabled against the simulated device."""

    async def asyncSetUp(self) -> None:
        from openrcsp.daemon import HocoService

        self.svc = HocoService("84:00:00:00:00:03", simulate=True)
        await self.svc.attach()

    async def asyncTearDown(self) -> None:
        await self.svc.detach()

    async def test_high_bass_roundtrip(self) -> None:
        await self.svc.do_set_high_bass(-2, 4)
        self.assertEqual((self.svc._state.high_bass_arg1,
                          self.svc._state.high_bass_arg2), (-2, 4))

    async def test_light_toggle(self) -> None:
        await self.svc.do_set_light_enabled(True)
        self.assertTrue(self.svc._state.light_state.startswith("state=on"))
        await self.svc.do_set_light_enabled(False)
        self.assertTrue(self.svc._state.light_state.startswith("state=off"))

    async def test_features_snapshot_accumulates(self) -> None:
        await self.svc.do_set_high_bass(1, 2)
        self.assertIn("11", self.svc._state.features_json)

    async def test_anc_guard_rejects_zero_max(self) -> None:
        self.svc._state.anc_max = 0
        self.svc._client._sim_vm = VoiceMode(0, 0, 0, 0, 0)
        with self.assertRaises(RuntimeError):
            await self.svc.do_set_anc(1, 5)
        with self.assertRaises(RuntimeError):
            await self.svc.do_set_anc_level(5)

    async def test_dbus_run_maps_clean_error_names(self) -> None:
        from openrcsp.dbuscompat import DBusError

        async def _raise(exc):
            raise exc

        for exc, expected in (
            (TimeoutError("timed out"), "io.github.jonybepary.OpenRCSP.Error.Timeout"),
            (ConnectionError("lost"), "io.github.jonybepary.OpenRCSP.Error.NotConnected"),
            (RuntimeError("earbuds are not connected"), "io.github.jonybepary.OpenRCSP.Error.NotConnected"),
            (RuntimeError("ANC unavailable"), "io.github.jonybepary.OpenRCSP.Error.DeviceFailed"),
            (ValueError("bad arg"), "io.github.jonybepary.OpenRCSP.Error.InvalidArgs"),
        ):
            with self.subTest(expected=expected):
                with self.assertRaises(DBusError) as ctx:
                    await self.svc._dbus_run(_raise(exc))
                self.assertEqual(ctx.exception.type, expected)


if __name__ == "__main__":
    unittest.main()
