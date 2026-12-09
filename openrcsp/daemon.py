#!/usr/bin/env python3
"""Session D-Bus daemon bridging Hoco RCSP (RFCOMM ch 1) to GNOME Quick Settings.

Architecture (see the project brief):

* **transport** — Bluetooth Classic SPP/RFCOMM channel 1 on the asyncio loop
  (`loop.add_reader`), `BT_SECURITY_MEDIUM` before connect.  BLE is *not* used:
  `PROTOCOL.md` §2.2 shows the `ae00` GATT service is inert for RCSP.
* **protocol** — `openrcsp.protocol` frames; `openrcsp.state` does the pure
  push/attribute decoding (unit-tested).
* **export** — `io.github.jonybepary.OpenRCSP` on the **session bus** at `/io/github/jonybepary/OpenRCSP`.
* **watching** — BlueZ `org.bluez.Device1` `PropertiesChanged` on the **system
  bus**, so the RFCOMM session follows the earbuds' connect/disconnect.

Run:  python -m openrcsp.daemon --simulate     # no hardware, for UI/testing
      python -m openrcsp.daemon                # real device
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import errno
import logging
import os
import signal
import socket
import struct
import time
from typing import Dict, List, Optional, Tuple

from openrcsp_sdk import dialect as dialectmod
try:  # provided by the SDK reference tables (bump the submodule to enable)
    from openrcsp_sdk.reference import describe_status
except ImportError:  # pragma: no cover - older pinned SDK
    def describe_status(code: int) -> str:
        return f"status=0x{code:02X}"
from openrcsp_sdk import attrs as attrlib
from openrcsp_sdk import eq as eqmod
from openrcsp_sdk import state as statemod
from openrcsp_sdk.jieli_auth import PASS, RESET_AUTH, jieli_auth
from openrcsp_sdk.rfcomm_l2cap import L2capRfcomm
from .dbuscompat import (
    BACKEND,
    BusType,
    DBusError,
    MessageBus,
    PropertyAccess,
    RequestNameReply,
    ServiceInterface,
    dbus_property,
    method,
)
from openrcsp_sdk.protocol import (
    ATTR_CURRENT_NOISE_MODE,
    ATTR_EQ,
    ATTR_EQ_PRESET,
    ATTR_VOLUME,
    CMD_DISCONNECT_CLASSIC,
    CMD_GET_ADV_INFO,
    CMD_GET_SYS_INFO,
    CMD_GET_TARGET_INFO,
    CMD_NOTIFY_ADV_INFO,
    CMD_REBOOT_DEVICE,
    CMD_REQUEST_ADV_OP,
    CMD_SET_ADV_INFO,
    CMD_SET_SYS_INFO,
    CMD_UPDATE_SYS_INFO,
    FUNC_PUBLIC,
    Attr,
    EqValue,
    Frame,
    FrameDecoder,
    VoiceMode,
    decode_attrs,
    encode_command,
    get_sysinfo_payload,
    mask_for,
    parse_ltv,
    set_sysinfo_payload,
)

BUS_NAME = "io.github.jonybepary.OpenRCSP"
OBJ_PATH = "/io/github/jonybepary/OpenRCSP"
IFACE_NAME = "io.github.jonybepary.OpenRCSP"

SOL_BLUETOOTH = 274          # <bluetooth/bluetooth.h>
BT_SECURITY = 4
BT_SECURITY_MEDIUM = 2

DEFAULT_MAC = ""
JIELI_VID_TAG = "v05d6"
SPP_UUID = "00001101-0000-1000-8000-00805f9b34fb"
A2DP_SINK_UUID = "0000110b-0000-1000-8000-00805f9b34fb"
JIELI_SERVICE_PREFIXES = ("0000ae00-", "0000ae01-")
REFRESH_INTERVAL = 30.0
_AUTH_FALLBACK_SETTLE_S = 0.8

log = logging.getLogger("openrcsp.daemon")


# --------------------------------------------------------------------------- #
# Transport
# --------------------------------------------------------------------------- #

class AsyncSppClient:
    """Non-blocking RFCOMM ch 1 RCSP client driven by asyncio's event loop."""

    def __init__(self, address: str, channel: int = 1, on_push=None,
                 on_disconnect=None) -> None:
        self.address = address
        self.channel = channel
        self._on_push = on_push
        self._on_disconnect = on_disconnect
        self._sock: Optional[socket.socket] = None
        self._decoder = FrameDecoder()
        self._sn = 0x40
        self._pending: Dict[Tuple[int, int], asyncio.Future] = {}
        self._lock = asyncio.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self.authenticated: bool = False

    # -- lifecycle ---------------------------------------------------------

    async def _open_rfcomm_socket(
        self, loop: asyncio.AbstractEventLoop, timeout: float
    ) -> socket.socket:
        sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM,
                             socket.BTPROTO_RFCOMM)
        try:
            # Request an encrypted/authenticated link before opening the channel.
            sock.setsockopt(SOL_BLUETOOTH, BT_SECURITY,
                            struct.pack("BB", BT_SECURITY_MEDIUM, 0))
        except OSError as exc:  # kernel without BT_SECURITY support
            log.warning("BT_SECURITY not applied: %s", exc)
        sock.settimeout(timeout)
        try:
            await loop.run_in_executor(None, sock.connect, (self.address, self.channel))
        except Exception:
            sock.close()
            raise
        return sock

    async def connect(self, timeout: float = 10.0) -> None:
        loop = asyncio.get_running_loop()
        self._loop = loop
        sock = await self._open_rfcomm_socket(loop, timeout)
        self._sock = sock
        self.authenticated = False
        # RcspAuth must run before the socket becomes non-blocking: standard
        # JieLi buds drop framed RCSP commands until it completes, whereas some
        # dialects (e.g. QcyJlNewDialect) operate unauthenticated.
        try:
            await loop.run_in_executor(None, self._authenticate, sock)
        except ConnectionError as exc:
            log.info(
                "RcspAuth did not complete (%s); reopening clean RFCOMM channel "
                "for unauthenticated dialect handshake",
                exc,
            )
            sock.close()
            self._sock = None
            self.authenticated = False
            self._decoder.reset()
            # Give the kernel RFCOMM stack a brief window to tear down DLCI 2
            # before opening a fresh socket, otherwise connect() raises EBUSY.
            await asyncio.sleep(_AUTH_FALLBACK_SETTLE_S)
            try:
                sock = await self._open_rfcomm_socket(loop, timeout)
            except OSError as retry_exc:
                if retry_exc.errno != errno.EBUSY:
                    raise
                await asyncio.sleep(_AUTH_FALLBACK_SETTLE_S)
                sock = await self._open_rfcomm_socket(loop, timeout)
            self._sock = sock
        except Exception:
            sock.close()
            self._sock = None
            raise
        sock.setblocking(False)
        loop.add_reader(sock.fileno(), self._on_readable)
        state = "authenticated" if self.authenticated else "unauthenticated"
        log.info("RFCOMM ch%d connected (%s) to %s",
                 self.channel, state, self.address)

    def _authenticate(self, sock: socket.socket, timeout: float = 3.0) -> None:
        """Raw challenge/response on the SPP stream (see PROTOCOL.md §11.1)."""
        def read_exact(n: int, limit: float = timeout) -> bytes:
            end = time.monotonic() + limit
            buf = b""
            while len(buf) < n and time.monotonic() < end:
                try:
                    chunk = sock.recv(n - len(buf))
                except socket.timeout:
                    continue
                if not chunk:
                    break
                buf += chunk
            return buf

        sock.sendall(RESET_AUTH)
        time.sleep(0.06)
        challenge = os.urandom(16)
        sock.sendall(b"\x00" + challenge)
        answer = read_exact(17)
        if not answer or answer[0] != 0x01:
            raise ConnectionError("no RcspAuth answer from the device")
        if answer[1:] != jieli_auth(challenge):
            raise ConnectionError("RcspAuth answer failed local E1 verification")
        sock.sendall(PASS)
        dev = read_exact(17)
        if not dev or dev[0] != 0x00:
            raise ConnectionError("no device challenge")
        sock.sendall(b"\x01" + jieli_auth(dev[1:]))
        result = read_exact(5)
        if result != PASS:
            raise ConnectionError(
                f"authentication rejected: {result.hex() if result else 'no answer'}")
        self.authenticated = True
        log.info("RcspAuth complete (kernel RFCOMM)")

    def close(self, reason: str = "closed") -> None:
        sock, self._sock = self._sock, None
        if sock is not None:
            with contextlib.suppress(Exception):
                if self._loop is not None:
                    self._loop.remove_reader(sock.fileno())
            with contextlib.suppress(Exception):
                sock.close()
        pending, self._pending = self._pending, {}
        for fut in pending.values():
            if not fut.done():
                fut.set_exception(ConnectionError(reason))
        if self._on_disconnect is not None:
            self._on_disconnect(reason)

    @property
    def connected(self) -> bool:
        return self._sock is not None

    # -- framing -----------------------------------------------------------

    def _next_sn(self) -> int:
        self._sn = (self._sn + 1) & 0xFF
        return self._sn

    def _send_raw(self, opcode: int, payload: bytes = b"", *,
                  sn: Optional[int] = None, has_response: bool = True) -> int:
        if self._sock is None:
            raise ConnectionError("RFCOMM not connected")
        seq = self._next_sn() if sn is None else sn & 0xFF
        self._sock.sendall(
            encode_command(opcode, payload, sn=seq, has_response=has_response)
        )
        log.debug("tx op=0x%02X sn=%d %s", opcode, seq, payload.hex())
        return seq

    def _on_readable(self) -> None:
        if self._sock is None:
            return
        try:
            data = self._sock.recv(4096)
        except BlockingIOError:
            return
        except OSError as exc:
            log.info("RFCOMM read error: %s", exc)
            self.close(f"read error: {exc}")
            return
        if not data:
            self.close("peer closed")
            return
        log.debug("rx %s", data.hex())

        for frame in self._decoder.feed(data):
            if frame.is_command:
                self._dispatch_push(frame)
            else:
                fut = self._pending.get((frame.opcode, frame.sn))
                if fut is not None and not fut.done():
                    fut.set_result(frame)
                else:
                    log.debug("unmatched response op=0x%02X sn=%d",
                              frame.opcode, frame.sn)

    def _dispatch_push(self, frame: Frame) -> None:
        if frame.opcode == CMD_REQUEST_ADV_OP:
            # Silence the device's periodic 0xC4 retransmits (PROTOCOL.md §10.2)
            with contextlib.suppress(ConnectionError, OSError):
                self._send_raw(CMD_SET_ADV_INFO, b"\x02\x04\x01")
            return
        if self._on_push is not None:
            self._on_push(frame)

    async def request(self, opcode: int, payload: bytes = b"",
                      timeout: float = 2.0) -> Frame:
        async with self._lock:
            if self._sock is None:
                raise ConnectionError("RFCOMM not connected")
            sn = self._send_raw(opcode, payload, has_response=True)
            fut: asyncio.Future = asyncio.get_running_loop().create_future()
            self._pending[(opcode, sn)] = fut
            try:
                frame = await asyncio.wait_for(fut, timeout=timeout)
            finally:
                self._pending.pop((opcode, sn), None)
        if frame.status:
            raise RuntimeError(f"RCSP 0x{opcode:02X} failed: {describe_status(frame.status)}")
        return frame

    async def handshake(self, timeout: float = 3.0) -> Dict[int, bytes]:
        """Read device info. The old `0x06` preamble is the auth *reset* and would
        invalidate the session we just authenticated, so it is never sent here."""
        frame = await self.request(CMD_GET_TARGET_INFO, b"\xff\xff\xff\xff\x00",
                                   timeout=timeout)
        return {a.type: a.data for a in parse_ltv(frame.payload)}


class AsyncL2capClient:
    """Async wrapper around `L2capRfcomm` (PN/SABM/MSC/credits + RcspAuth).

    The kernel RFCOMM socket cannot express the bring-up order or the raw auth
    exchange the buds require, so this is the default transport.
    """

    def __init__(self, address: str, on_push=None, on_disconnect=None, **_ignored) -> None:
        self.address = address
        self.link = L2capRfcomm(address)
        self._on_push = on_push
        self._on_disconnect = on_disconnect
        self._decoder = FrameDecoder()
        self._sn = 0x40
        self._pending: Dict[tuple, asyncio.Future] = {}
        self._lock = asyncio.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    @property
    def connected(self) -> bool:
        return self.link.sock is not None and self.link.authenticated

    @property
    def authenticated(self) -> bool:
        return bool(self.link.authenticated)

    async def connect(self, timeout: float = 10.0) -> None:
        loop = asyncio.get_running_loop()
        self._loop = loop
        link = self.link
        await loop.run_in_executor(None, link.open)
        sock = link.sock
        if sock is not None:
            loop.add_reader(sock.fileno(), self._on_readable)
        log.info("L2CAP+RFCOMM authenticated with %s (credits=%d)",
                 self.address, link.tx_credits)

    def close(self, reason: str = "closed") -> None:
        if self.link.sock is not None and self._loop is not None:
            with contextlib.suppress(Exception):
                self._loop.remove_reader(self.link.sock.fileno())
        self.link.close()
        pending, self._pending = self._pending, {}
        for fut in pending.values():
            if not fut.done():
                fut.set_exception(ConnectionError(reason))
        if self._on_disconnect is not None:
            self._on_disconnect(reason)

    def _next_sn(self) -> int:
        self._sn = (self._sn + 1) & 0xFF
        return self._sn

    def _send_raw(self, opcode: int, payload: bytes = b"", *,
                  sn: Optional[int] = None, has_response: bool = True) -> int:
        seq = self._next_sn() if sn is None else sn & 0xFF
        self.link.send(encode_command(opcode, payload, sn=seq,
                                      has_response=has_response))
        return seq

    def _on_readable(self) -> None:
        sock = self.link.sock
        if sock is None:
            return
        try:
            raw = sock.recv(4096)
        except (BlockingIOError, socket.timeout):
            return
        except OSError as exc:
            self.close(f"read error: {exc}")
            return
        if not raw:
            self.close("peer closed")
            return
        inner = self.link._parse_uih(raw)
        if not inner:
            return
        for frame in self._decoder.feed(inner):
            if frame.is_command:
                if frame.opcode == CMD_REQUEST_ADV_OP:
                    with contextlib.suppress(Exception):
                        self._send_raw(CMD_SET_ADV_INFO, b"\x02\x04\x01")
                elif self._on_push is not None:
                    self._on_push(frame)
            else:
                fut = self._pending.get((frame.opcode, frame.sn))
                if fut is not None and not fut.done():
                    fut.set_result(frame)

    async def request(self, opcode: int, payload: bytes = b"",
                      timeout: float = 2.0) -> Frame:
        async with self._lock:
            if not self.connected:
                raise ConnectionError("RFCOMM/L2CAP not connected")
            sn = self._send_raw(opcode, payload, has_response=True)
            fut: asyncio.Future = asyncio.get_running_loop().create_future()
            self._pending[(opcode, sn)] = fut
            try:
                frame = await asyncio.wait_for(fut, timeout=timeout)
            finally:
                self._pending.pop((opcode, sn), None)
        if frame.status:
            raise RuntimeError(f"RCSP 0x{opcode:02X} failed: {describe_status(frame.status)}")
        return frame

    async def handshake(self, timeout: float = 3.0) -> Dict[int, bytes]:
        # authentication already happened inside link.open(); 0x06 would reset it
        frame = await self.request(CMD_GET_TARGET_INFO, b"\xff\xff\xff\xff\x00",
                                   timeout=timeout)
        return {a.type: a.data for a in parse_ltv(frame.payload)}


class SimulatedSppClient(AsyncSppClient):
    """In-process fake device for UI development and `busctl` verification."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.authenticated = True
        self._sim_vm = statemod.build_voice_mode(
            statemod.DeviceState(anc_max=6, anc_mode=1, anc_level=3))
        self._sim_eq = EqValue(mode=0, dynamic=False, gains=eqmod.preset_gains(0))
        self._sim_volume = 12

    async def connect(self, timeout: float = 10.0) -> None:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._loop = asyncio.get_running_loop()
        log.info("simulated device ready (%s)", self.address)
        if self._on_push is not None:
            # synthetic 0xC2 NotifyAdvInfo: L=85%, R=80%, Case=60% charging
            adv = bytes.fromhex("05d680c0e00d2200112233445502") + bytes([85, 80, 0x80 | 60, 0x65])
            self._on_push(Frame(opcode=CMD_NOTIFY_ADV_INFO, is_command=True,
                                has_response=False, sn=4, payload=adv))

    def _authenticate(self, sock: socket.socket, timeout: float = 3.0) -> None:
        """Raw challenge/response on the SPP stream (see PROTOCOL.md §11.1)."""
        def read_exact(n: int, limit: float = timeout) -> bytes:
            end = time.monotonic() + limit
            buf = b""
            while len(buf) < n and time.monotonic() < end:
                try:
                    chunk = sock.recv(n - len(buf))
                except socket.timeout:
                    continue
                if not chunk:
                    break
                buf += chunk
            return buf

        sock.sendall(RESET_AUTH)
        time.sleep(0.06)
        challenge = os.urandom(16)
        sock.sendall(b"\x00" + challenge)
        answer = read_exact(17)
        if not answer or answer[0] != 0x01:
            raise ConnectionError("no RcspAuth answer from the device")
        if answer[1:] != jieli_auth(challenge):
            raise ConnectionError("RcspAuth answer failed local E1 verification")
        sock.sendall(PASS)
        dev = read_exact(17)
        if not dev or dev[0] != 0x00:
            raise ConnectionError("no device challenge")
        sock.sendall(b"\x01" + jieli_auth(dev[1:]))
        result = read_exact(5)
        if result != PASS:
            raise ConnectionError(
                f"authentication rejected: {result.hex() if result else 'no answer'}")
        self.authenticated = True
        log.info("RcspAuth complete (kernel RFCOMM)")

    def close(self, reason: str = "closed") -> None:
        sock, self._sock = self._sock, None
        if sock is not None:
            sock.close()
        if self._on_disconnect is not None:
            self._on_disconnect(reason)

    async def request(self, opcode: int, payload: bytes = b"",
                      timeout: float = 2.0) -> Frame:
        await asyncio.sleep(0.01)
        sn = self._next_sn()

        def rsp(body: bytes, status: int = 0) -> Frame:
            return Frame(opcode=opcode, is_command=False, has_response=False,
                         status=status, sn=sn, payload=body)

        if opcode == CMD_GET_ADV_INFO:
            return rsp(bytes([4, 0, 85, 80, 0x80 | 60]))
        if opcode == CMD_GET_TARGET_INFO:
            name = b"HOCO EQ34 Plus ANC"
            ltv = (bytes([2, 0, 0x20])                    # protocol version 2.0
                   + bytes([5, 1, 0, 0, 0, 1])            # system info
                   + bytes([len(name) + 1, 16]) + name    # device name
                   + bytes([5, 13, 0x01, 0x10, 0x02, 0x1C]))  # MTU 272/540
            return rsp(ltv)
        if opcode == CMD_GET_SYS_INFO:
            fn = payload[0]
            mask = int.from_bytes(payload[1:5], "big") if len(payload) >= 5 else 0
            out = bytearray([fn])
            if mask & (1 << ATTR_CURRENT_NOISE_MODE):
                out += Attr(ATTR_CURRENT_NOISE_MODE, self._sim_vm.encode()).encode()
            if mask & (1 << ATTR_EQ):
                out += Attr(ATTR_EQ, self._sim_eq.encode()).encode()
            if mask & (1 << ATTR_VOLUME):
                out += Attr(ATTR_VOLUME, bytes([self._sim_volume])).encode()
            if mask & (1 << ATTR_EQ_PRESET):
                from openrcsp_sdk.protocol import EqPreset, EqPresetEntry
                freqs = [31, 63, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]
                body = bytearray([len(freqs)])
                for f in freqs:
                    body += f.to_bytes(2, "big")
                body += bytes([self._sim_eq.mode & 0x7F])
                body += bytes((g & 0xFF) for g in self._sim_eq.gains)
                out += Attr(ATTR_EQ_PRESET, bytes(body)).encode()
            return rsp(bytes(out))
        if opcode == CMD_SET_SYS_INFO:
            for attr in decode_attrs(payload[1:]):
                if attr.type == ATTR_CURRENT_NOISE_MODE and len(attr.data) == 9:
                    self._sim_vm = VoiceMode.decode(attr.data)
                elif attr.type == ATTR_EQ:
                    self._sim_eq = EqValue.decode(attr.data)
                elif attr.type == ATTR_VOLUME and attr.data:
                    self._sim_volume = int(attr.data[0])
            return rsp(b"")
        return rsp(b"", status=0)


# --------------------------------------------------------------------------- #
# D-Bus service
# --------------------------------------------------------------------------- #

class HocoService(ServiceInterface):
    def __init__(self, address: str, simulate: bool = False,
                 transport: str = "kernel") -> None:
        super().__init__(IFACE_NAME)
        self.address = address
        self._state = statemod.DeviceState()
        if simulate or transport == "simulate":
            cls = SimulatedSppClient
        elif transport == "l2cap":
            cls = AsyncL2capClient
        else:
            cls = AsyncSppClient
        self.transport = "simulate" if simulate else transport
        self._client = cls(address, on_push=self._handle_push,
                           on_disconnect=self._handle_disconnect)
        self._dialect = dialectmod.select_dialect({})
        self._attaching = False
        self.audio_suspended = False
        self._last_anc_write_at = 0.0

    # -- state plumbing ----------------------------------------------------

    def _publish(self, changes: Dict[str, object]) -> None:
        dirty = {}
        for key, value in changes.items():
            if getattr(self._state, _attr_name(key), None) != value:
                dirty[key] = value
        if not dirty:
            return
        for key, value in dirty.items():
            setattr(self._state, _attr_name(key), value)
        log.info("state %s", dirty)
        with contextlib.suppress(Exception):
            self.emit_properties_changed(dirty)

    def _handle_push(self, frame: Frame) -> None:
        changes = self._dialect.decode_push(frame, self._state)
        if changes:
            self._publish(changes)

    def _handle_disconnect(self, reason: str) -> None:
        log.info("device disconnected: %s", reason)
        self._publish({"Connected": False})

    # -- session -----------------------------------------------------------

    async def attach(self) -> None:
        if self._attaching or self._client.connected:
            return
        self._attaching = True
        try:
            await self._client.connect()
            info = await self._client.handshake()
            self._dialect = dialectmod.select_dialect(info)
            if (
                self._dialect.capabilities.requires_rcsp_auth
                and not getattr(self._client, "authenticated", True)
            ):
                raise ConnectionError(
                    f"Dialect {self._dialect.name!r} requires RcspAuth, "
                    "but authentication did not complete"
                )
            self._state.features.clear()
            changes: Dict[str, object] = {"Connected": True, "FeaturesJson": "{}"}
            name = info.get(16)
            if name:
                changes["DeviceName"] = name.decode("utf-8", "replace").strip("\x00")
            self._publish(changes)
            await self.refresh_state()
        except Exception:
            if self._client.connected:
                self._client.close("attach failed")
            raise
        finally:
            self._attaching = False
        self.audio_suspended = False

    async def detach(self) -> None:
        self._client.close("daemon shutdown")
        self._publish({"Connected": False})
        if self.audio_suspended:
            with contextlib.suppress(Exception):
                await set_audio_profiles(self._client.address, connect=True)
            self.audio_suspended = False
            log.info("audio profiles restored")

    async def _send_dialect_requests(
        self, reqs: List[dialectmod.RcspRequest], *, decode: bool = True
    ) -> None:
        for req in reqs:
            if not req.has_response:
                self._client._send_raw(req.opcode, req.payload, has_response=False)
                continue
            frame = await self._client.request(
                req.opcode, req.payload, timeout=req.timeout
            )
            if decode and frame.payload:
                changes = self._dialect.decode_response(
                    req.opcode, frame.payload, self._state
                )
                if changes:
                    self._publish(changes)

    async def refresh_state(self) -> None:
        reqs = self._dialect.build_refresh_requests(self._state)
        if not reqs:
            return
        # First request is the primary state read; subsequent ones (ADV/freqs) are best-effort.
        await self._send_dialect_requests(reqs[:1], decode=True)
        for req in reqs[1:]:
            try:
                await self._send_dialect_requests([req], decode=True)
            except Exception as exc:
                log.debug("optional refresh request 0x%02X failed: %s", req.opcode, exc)

    async def _ensure_anc_state(self) -> None:
        """Read the current VoiceMode first so max/level values survive a write."""
        reqs = self._dialect.build_ensure_anc_requests(self._state)
        if reqs:
            await self._send_dialect_requests(reqs, decode=True)

    # -- Properties (read-only) -------------------------------------------

    @dbus_property(PropertyAccess.READ)
    def Connected(self) -> "b":
        return self._state.connected

    @dbus_property(PropertyAccess.READ)
    def DeviceName(self) -> "s":
        return self._state.device_name

    @dbus_property(PropertyAccess.READ)
    def Battery(self) -> "y":
        return self._state.battery

    @dbus_property(PropertyAccess.READ)
    def Charging(self) -> "b":
        return self._state.charging

    @dbus_property(PropertyAccess.READ)
    def LeftBattery(self) -> "y":
        return self._state.left_battery

    @dbus_property(PropertyAccess.READ)
    def LeftCharging(self) -> "b":
        return self._state.left_charging

    @dbus_property(PropertyAccess.READ)
    def RightBattery(self) -> "y":
        return self._state.right_battery

    @dbus_property(PropertyAccess.READ)
    def RightCharging(self) -> "b":
        return self._state.right_charging

    @dbus_property(PropertyAccess.READ)
    def CaseBattery(self) -> "y":
        return self._state.case_battery

    @dbus_property(PropertyAccess.READ)
    def CaseCharging(self) -> "b":
        return self._state.case_charging

    @dbus_property(PropertyAccess.READ)
    def AncMode(self) -> "y":
        return self._state.anc_mode

    @dbus_property(PropertyAccess.READ)
    def AncLevel(self) -> "q":
        return self._state.anc_level

    @dbus_property(PropertyAccess.READ)
    def AncMax(self) -> "q":
        return self._state.anc_max

    @dbus_property(PropertyAccess.READ)
    def EqPreset(self) -> "y":
        return self._state.eq_preset

    @dbus_property(PropertyAccess.READ)
    def EqGains(self) -> "an":
        return list(self._state.eq_gains)

    @dbus_property(PropertyAccess.READ)
    def EqFreqs(self) -> "aq":
        return list(self._state.eq_freqs) or list(eqmod.DEFAULT_FREQS)

    @dbus_property(PropertyAccess.READ)
    def HighBassArg1(self) -> "i":
        return self._state.high_bass_arg1

    @dbus_property(PropertyAccess.READ)
    def HighBassArg2(self) -> "i":
        return self._state.high_bass_arg2

    @dbus_property(PropertyAccess.READ)
    def LightState(self) -> "s":
        return self._state.light_state

    @dbus_property(PropertyAccess.READ)
    def FeaturesJson(self) -> "s":
        return self._state.features_json

    @dbus_property(PropertyAccess.READ)
    def MusicTitle(self) -> "s":
        return self._state.music_title

    @dbus_property(PropertyAccess.READ)
    def MusicArtist(self) -> "s":
        return self._state.music_artist

    @dbus_property(PropertyAccess.READ)
    def MusicAlbum(self) -> "s":
        return self._state.music_album

    @dbus_property(PropertyAccess.READ)
    def MusicPlaying(self) -> "b":
        return self._state.music_playing

    @dbus_property(PropertyAccess.READ)
    def MusicTime(self) -> "u":
        return int(self._state.music_time)

    @dbus_property(PropertyAccess.READ)
    def MusicTotal(self) -> "u":
        return int(self._state.music_total)

    @dbus_property(PropertyAccess.READ)
    def PlayMode(self) -> "y":
        return int(self._state.play_mode)

    @dbus_property(PropertyAccess.READ)
    def RtcVersion(self) -> "y":
        return int(self._state.rtc_version)

    @dbus_property(PropertyAccess.READ)
    def AlarmIndex(self) -> "y":
        return int(self._state.alarm_index)

    @dbus_property(PropertyAccess.READ)
    def Brightness(self) -> "y":
        return int(self._state.brightness) & 0xFF

    @dbus_property(PropertyAccess.READ)
    def Flashlight(self) -> "b":
        return self._state.flashlight

    @dbus_property(PropertyAccess.READ)
    def Volume(self) -> "y":
        return self._state.volume

    # -- Method implementations (plain async, reusable/testable) -----------

    async def _pace_anc_write(self, min_interval: float = 1.0) -> None:
        if self.transport == "simulate":
            return
        now = time.monotonic()
        wait = min_interval - (now - self._last_anc_write_at)
        if self._last_anc_write_at > 0.0 and wait > 0:
            await asyncio.sleep(wait)
        self._last_anc_write_at = time.monotonic()

    async def do_set_anc(self, mode: int, level: int) -> None:
        """Set ANC mode and strength via the active dialect."""
        self._require_connection()
        await self._ensure_anc_state()
        if self._state.anc_max <= 0:
            raise RuntimeError("ANC unavailable: device has not reported AncMax > 0")
        await self._pace_anc_write()
        await self._send_dialect_requests(
            self._dialect.build_set_anc(int(mode), int(level), self._state),
            decode=False,
        )
        self._publish({
            "AncMode": int(mode),
            "AncLevel": statemod.clamp_anc_level(int(level), self._state.anc_max),
        })

    async def do_set_anc_mode(self, mode: int) -> None:
        self._require_connection()
        await self._ensure_anc_state()
        if self._state.anc_max <= 0:
            raise RuntimeError("ANC unavailable: device has not reported AncMax > 0")
        await self._pace_anc_write()
        await self._send_dialect_requests(
            self._dialect.build_set_anc(int(mode), None, self._state),
            decode=False,
        )
        self._publish({"AncMode": int(mode)})

    async def do_set_anc_level(self, level: int) -> None:
        self._require_connection()
        await self._ensure_anc_state()
        if self._state.anc_max <= 0:
            raise RuntimeError("ANC strength unavailable: device has not reported AncMax > 0")
        await self._pace_anc_write()
        await self._send_dialect_requests(
            self._dialect.build_set_anc(self._state.anc_mode, int(level), self._state),
            decode=False,
        )
        self._publish({"AncLevel": statemod.clamp_anc_level(int(level), self._state.anc_max)})

    async def do_set_eq_preset(self, preset: int) -> None:
        self._require_connection()
        await self._send_dialect_requests(
            self._dialect.build_set_eq_preset(int(preset), self._state),
            decode=False,
        )
        self._publish({"EqPreset": int(preset)})

    async def do_set_eq_gains(self, gains: List[int]) -> None:
        """Custom 10-band EQ: static mode 9 is the slot that persists gains."""
        self._require_connection()
        clamped = eqmod.clamp_gains([int(g) for g in gains])
        await self._send_dialect_requests(
            self._dialect.build_set_eq_gains(clamped, self._state),
            decode=False,
        )
        self._publish({"EqPreset": 9, "EqGains": clamped})

    async def do_set_volume(self, value: int) -> None:
        self._require_connection()
        await self._send_dialect_requests(
            self._dialect.build_set_volume(int(value), self._state),
            decode=False,
        )
        self._publish({"Volume": int(value)})

    def _require_connection(self) -> None:
        if not self._client.connected:
            raise RuntimeError("earbuds are not connected (RCSP session not attached)")

    async def do_refresh(self) -> None:
        self._require_connection()
        await self.refresh_state()

    async def do_reboot(self) -> None:
        self._require_connection()
        self._client._send_raw(CMD_REBOOT_DEVICE, b"\x00", has_response=False)

    # -- D-Bus methods (thin wrappers) -------------------------------------

    async def _dbus_run(self, coro):
        try:
            return await coro
        except DBusError:
            raise
        except TimeoutError as exc:
            raise DBusError(
                f"{IFACE_NAME}.Error.Timeout",
                str(exc) or "RCSP request timed out",
            ) from exc
        except ConnectionError as exc:
            raise DBusError(f"{IFACE_NAME}.Error.NotConnected", str(exc)) from exc
        except ValueError as exc:
            raise DBusError(f"{IFACE_NAME}.Error.InvalidArgs", str(exc)) from exc
        except RuntimeError as exc:
            msg = str(exc)
            err_name = (
                f"{IFACE_NAME}.Error.NotConnected"
                if "not connected" in msg.lower()
                else f"{IFACE_NAME}.Error.DeviceFailed"
            )
            raise DBusError(err_name, msg) from exc

    @method()
    async def SetAnc(self, mode: "y", level: "q"):
        await self._dbus_run(self.do_set_anc(int(mode), int(level)))

    @method()
    async def SetAncMode(self, mode: "y"):
        await self._dbus_run(self.do_set_anc_mode(int(mode)))

    @method()
    async def SetAncLevel(self, level: "q"):
        await self._dbus_run(self.do_set_anc_level(int(level)))

    @method()
    async def SetEqPreset(self, preset: "y"):
        await self._dbus_run(self.do_set_eq_preset(int(preset)))

    @method()
    async def SetEqGains(self, gains: "an"):
        await self._dbus_run(self.do_set_eq_gains([int(g) for g in gains]))

    @method()
    async def SetVolume(self, value: "y"):
        await self._dbus_run(self.do_set_volume(int(value)))

    async def do_set_high_bass(self, arg1: int, arg2: int) -> None:
        """Write bass/treble (attribute 11). Reversible; range is not vendor-declared."""
        self._require_connection()
        attr = attrlib.high_bass_attr(int(arg1), int(arg2))
        await self._client.request(
            CMD_SET_SYS_INFO, set_sysinfo_payload(FUNC_PUBLIC, [attr]))
        self._apply_attrs([attr])

    async def do_set_light_enabled(self, on: bool) -> None:
        """Switch the light on/off, preserving the last known light state."""
        self._require_connection()
        light = self._state.light
        if light is None:
            light = attrlib.default_light(on=bool(on))
        light.switch_state = 1 if on else 0
        attr = attrlib.light_attr(light)
        await self._client.request(
            CMD_SET_SYS_INFO, set_sysinfo_payload(FUNC_PUBLIC, [attr]))
        self._apply_attrs([attr])

    def _apply_attrs(self, attrs) -> None:
        changes = statemod.state_changes_from_attrs(list(attrs), self._state)
        if changes:
            self._publish(changes)

    @method()
    async def SetHighBass(self, arg1: "i", arg2: "i"):
        await self._dbus_run(self.do_set_high_bass(int(arg1), int(arg2)))

    @method()
    async def SetLightEnabled(self, on: "b"):
        await self._dbus_run(self.do_set_light_enabled(bool(on)))

    @method()
    async def GetFeatures(self) -> "s":
        """Decoded attribute snapshot (JSON).

        Additive helper for UIs/tools: maps attribute id -> description for every
        attribute decoded this session (PROTOCOL.md §26).  Not a stable contract.
        """
        return self._state.features_json

    @method()
    async def Refresh(self):
        await self._dbus_run(self.do_refresh())

    @method()
    async def Reboot(self):
        await self._dbus_run(self.do_reboot())


def _attr_name(prop: str) -> str:
    """D-Bus property name -> DeviceState field name."""
    special = {
        "AncMode": "anc_mode",
        "AncLevel": "anc_level",
        "AncMax": "anc_max",
        "EqPreset": "eq_preset",
        "EqGains": "eq_gains",
        "EqFreqs": "eq_freqs",
        "DeviceName": "device_name",
        "Battery": "battery",
        "Charging": "charging",
        "LeftBattery": "left_battery",
        "LeftCharging": "left_charging",
        "RightBattery": "right_battery",
        "RightCharging": "right_charging",
        "CaseBattery": "case_battery",
        "CaseCharging": "case_charging",
        "Connected": "connected",
        "Volume": "volume",
        "HighBassArg1": "high_bass_arg1",
        "HighBassArg2": "high_bass_arg2",
        "LightState": "light_state",
        "FeaturesJson": "features_json",
        "MusicTitle": "music_title",
        "MusicArtist": "music_artist",
        "MusicAlbum": "music_album",
        "MusicPlaying": "music_playing",
        "MusicTime": "music_time",
        "MusicTotal": "music_total",
        "PlayMode": "play_mode",
        "RtcVersion": "rtc_version",
        "AlarmIndex": "alarm_index",
        "Brightness": "brightness",
        "Flashlight": "flashlight",
    }
    return special.get(prop, prop.lower())


# --------------------------------------------------------------------------- #
# BlueZ watcher (system bus)
# --------------------------------------------------------------------------- #

def _unwrap_variant(value):
    return value.value if hasattr(value, "value") else value


def select_rcsp_device(objects: dict) -> Optional[str]:
    """Pick a connected JieLi RCSP device MAC from BlueZ GetManagedObjects().

    Prefers devices whose Modalias contains ``v05D6`` (JieLi USB/BT VID 0x05D6),
    falling back to connected devices exposing SPP + A2DP or JieLi AE00/AE01 UUIDs.
    """
    fallback: Optional[str] = None
    for _path, ifaces in (objects or {}).items():
        dev = ifaces.get("org.bluez.Device1")
        if not dev or not bool(_unwrap_variant(dev.get("Connected", False))):
            continue
        addr = str(_unwrap_variant(dev.get("Address", "")) or "").strip()
        if not addr:
            continue
        modalias = str(_unwrap_variant(dev.get("Modalias", "")) or "").lower()
        if JIELI_VID_TAG in modalias:
            return addr
        uuids = {str(u).lower() for u in (_unwrap_variant(dev.get("UUIDs", [])) or [])}
        has_spp_audio = SPP_UUID in uuids and A2DP_SINK_UUID in uuids
        has_jieli_uuid = any(u.startswith(JIELI_SERVICE_PREFIXES) for u in uuids)
        if fallback is None and (has_spp_audio or has_jieli_uuid):
            fallback = addr
    return fallback


async def discover_rcsp_device(bus: MessageBus) -> Optional[str]:
    from .dbuscompat import Message

    reply = await bus.call(Message(
        destination="org.bluez", path="/",
        interface="org.freedesktop.DBus.ObjectManager",
        member="GetManagedObjects"))
    if getattr(reply, "error_name", None):
        log.warning("GetManagedObjects failed: %s", reply.error_name)
        return None
    objects = reply.body[0] if reply.body else {}
    return select_rcsp_device(objects)


async def find_device_path(bus: MessageBus, address: str) -> Optional[str]:
    from .dbuscompat import Message

    reply = await bus.call(Message(
        destination="org.bluez", path="/",
        interface="org.freedesktop.DBus.ObjectManager",
        member="GetManagedObjects"))
    if getattr(reply, "error_name", None):
        log.warning("GetManagedObjects failed: %s", reply.error_name)
        return None
    objects = reply.body[0] if reply.body else {}

    want = address.upper()
    for path, ifaces in objects.items():
        dev = ifaces.get("org.bluez.Device1")
        if dev and str(_unwrap_variant(dev.get("Address", ""))).upper() == want:
            return path
    return None


async def watch_bluez(address: str, on_connected, on_disconnected,
                      on_discovered=None) -> None:
    """Follow `org.bluez.Device1.Connected` (or auto-discover JieLi earbuds).

    Polls every 2 s (BlueZ re-creates device objects, which invalidates proxies)
    and only fires on transitions, so the RFCOMM session follows the buds.
    """
    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    last: Optional[bool] = None
    active_address = address.strip()
    while True:
        try:
            if not address.strip():
                found = await discover_rcsp_device(bus)
                if found:
                    if found != active_address:
                        active_address = found
                        log.info("Auto-discovered JieLi RCSP device: %s", active_address)
                        if on_discovered is not None:
                            on_discovered(active_address)
                    connected = True
                else:
                    connected = False if active_address else None
            else:
                connected = await _device_connected(bus, active_address)
        except Exception as exc:                # pragma: no cover - host dependent
            log.debug("BlueZ poll failed: %s", exc)
            connected = None
        if connected is not None and connected != last:
            log.info("BlueZ Connected=%s", connected)
            last = connected
            try:
                if connected:
                    await on_connected()
                else:
                    await on_disconnected()
            except Exception as exc:
                log.warning("transition handler failed: %s", exc)
        await asyncio.sleep(2.0)


AUDIO_PROFILES = (
    "0000110b-0000-1000-8000-00805f9b34fb",   # A2DP sink
    "0000111e-0000-1000-8000-00805f9b34fb",   # HFP/handsfree
)


async def set_audio_profiles(address: str, connect: bool) -> None:
    """Expose or hide the audio profiles while we grab the control channel.

    PSM 3 is refused while an audio profile is up; the RFCOMM session can be
    established with the profiles down and then coexists with A2DP.
    """
    from .dbuscompat import Message

    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    try:
        path = await find_device_path(bus, address)
        if path is None:
            return
        member = "ConnectProfile" if connect else "DisconnectProfile"
        for uuid in AUDIO_PROFILES:
            r = await bus.call(Message(destination="org.bluez", path=path,
                                       interface="org.bluez.Device1", member=member,
                                       signature="s", body=[uuid]))
            if getattr(r, "error_name", None):
                log.debug("%s %s: %s", member, uuid[:8], r.error_name)
            await asyncio.sleep(0.2)
    finally:
        with contextlib.suppress(Exception):
            bus.disconnect()


async def bounce_device(address: str, wait: float = 3.0) -> None:
    """Disconnect and reconnect the device to clear a stale RFCOMM mux.

    The buds keep a single RFCOMM session per ACL; after many short-lived
    sessions (or an aborted one) PSM 3 answers `Connection refused` until the
    ACL is rebuilt.  Audio drops for a moment and reconnects by itself.
    """
    from .dbuscompat import Message

    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    try:
        path = await find_device_path(bus, address)
        if path is None:
            log.warning("cannot bounce: BlueZ does not know %s", address)
            return
        log.info("bouncing ACL for %s (stale RFCOMM mux)", address)
        for member in ("Disconnect", "Connect"):
            r = await bus.call(Message(destination="org.bluez", path=path,
                                       interface="org.bluez.Device1", member=member))
            if getattr(r, "error_name", None):
                log.debug("%s: %s", member, r.error_name)
            await asyncio.sleep(wait if member == "Disconnect" else 0.0)
    finally:
        with contextlib.suppress(Exception):
            bus.disconnect()


async def _device_connected(bus: MessageBus, address: str) -> Optional[bool]:
    from .dbuscompat import Message

    reply = await bus.call(Message(
        destination="org.bluez", path="/",
        interface="org.freedesktop.DBus.ObjectManager",
        member="GetManagedObjects"))
    if getattr(reply, "error_name", None):
        return None
    want = address.upper()

    def unwrap(value):
        return value.value if hasattr(value, "value") else value

    for _path, ifaces in (reply.body[0] if reply.body else {}).items():
        dev = ifaces.get("org.bluez.Device1")
        if dev and str(unwrap(dev.get("Address", ""))).upper() == want:
            return bool(unwrap(dev.get("Connected", False)))
    return None


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #

async def run(args: argparse.Namespace) -> None:
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    log.info("starting daemon (%s backend, simulate=%s)", BACKEND, args.simulate)

    initial_address = args.address.strip()
    if args.simulate and not initial_address:
        initial_address = "00:11:22:33:44:55"
    bus = await MessageBus(bus_type=BusType.SESSION).connect()
    service = HocoService(initial_address, simulate=args.simulate,
                          transport=getattr(args, "transport", "kernel"))
    bus.export(OBJ_PATH, service)
    reply = await bus.request_name(BUS_NAME)
    if reply != RequestNameReply.PRIMARY_OWNER:
        log.error("cannot own %s (reply=%s): another daemon is already running",
                  BUS_NAME, reply)
        bus.disconnect()
        return
    log.info("exported %s at %s", BUS_NAME, OBJ_PATH)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)

    attach_task: Optional[asyncio.Task] = None

    async def safe_attach() -> None:
        """Keep trying while the buds are connected.

        PSM 3 is refused while BlueZ is still bringing the audio profiles up, so a
        short fixed retry budget is not enough: retry with a capped backoff until
        we own a session or the device goes away.
        """
        delay = 2.0
        attempt = 0
        refusals = 0
        audio_suspended = False
        while not stop.is_set():
            if service._client.connected:
                return
            attempt += 1
            try:
                await service.attach()
                log.info("attached after %d attempt(s)", attempt)
                if audio_suspended:
                    service.audio_suspended = True
                    log.info("audio profiles stay suspended while the control "
                             "session is held (A2DP would drop it); they are "
                             "restored when the daemon stops")
                return
            except Exception as exc:
                message = str(exc)
                log.info("attach attempt %d failed: %s (retrying in %.0fs)",
                         attempt, message, delay)
                refusals += 1
                if refusals % 2 == 0 and args.transport == "l2cap":
                    # A2DP/HFP being up is what blocks PSM 3: drop the audio
                    # profiles, grab the control channel, then restore audio.
                    log.info("suspending audio profiles to reach the control channel")
                    with contextlib.suppress(Exception):
                        await set_audio_profiles(args.address, connect=False)
                    audio_suspended = True
                    delay = 2.0
                    continue
            await asyncio.sleep(delay)
            delay = min(delay * 1.5, 15.0)

    def start_attach() -> None:
        nonlocal attach_task
        if service._client.connected or service._attaching:
            return
        if attach_task is not None and not attach_task.done():
            return
        attach_task = asyncio.create_task(safe_attach())

    async def on_bluez_connected() -> None:
        start_attach()

    async def on_bluez_disconnected() -> None:
        nonlocal attach_task
        if attach_task is not None and not attach_task.done():
            attach_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await attach_task
        await service.detach()

    async def ensure_attached() -> None:
        """Watchdog: the SPP socket can die while the ACL stays up (no BlueZ
        transition fires then), so poll and re-attach."""
        while not stop.is_set():
            await asyncio.sleep(8.0)
            if (
                service._client.connected
                or service._attaching
                or not service.address
                or (attach_task is not None and not attach_task.done())
            ):
                continue
            try:
                bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
                connected = await _device_connected(bus, service.address)
                with contextlib.suppress(Exception):
                    bus.disconnect()
            except Exception:
                continue
            if connected:
                log.info("session lost but device is connected: re-attaching")
                start_attach()

    async def refresher() -> None:
        while not stop.is_set():
            await asyncio.sleep(REFRESH_INTERVAL)
            if service._client.connected:
                with contextlib.suppress(Exception):
                    await service.refresh_state()

    tasks: List[asyncio.Task] = [
        asyncio.create_task(refresher()),
        asyncio.create_task(ensure_attached()),
    ]
    def _set_address(new_addr: str) -> None:
        service.address = new_addr
        service._client.address = new_addr

    if not args.no_bluez:
        tasks.append(asyncio.create_task(
            watch_bluez(args.address, on_bluez_connected, on_bluez_disconnected,
                        on_discovered=_set_address)))
    else:
        if not service.address and not args.simulate:
            log.error("no --mac / OPENRCSP_BT_MAC provided with --no-bluez")
            return
        await safe_attach()

    try:
        await stop.wait()
    finally:
        if attach_task is not None and not attach_task.done():
            attach_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await attach_task
        for task in tasks:
            task.cancel()
        await service.detach()
        with contextlib.suppress(Exception):
            bus.disconnect()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mac", "--address", dest="address",
                        default=os.environ.get("OPENRCSP_BT_MAC", DEFAULT_MAC),
                        help="earbud MAC (default: $OPENRCSP_BT_MAC or BlueZ v05D6 auto-discovery)")
    parser.add_argument("--channel", type=int, default=1, help="RFCOMM channel (default 1)")
    parser.add_argument("--simulate", action="store_true",
                        help="run against an in-process fake device")
    parser.add_argument("--transport", choices=["kernel", "l2cap"],
                        default=os.environ.get("OPENRCSP_TRANSPORT", "kernel"),
                        help="kernel SPP (default: shares the PSM 3 mux with HFP, "
                             "keeps audio alive) or userspace L2CAP (needs audio off)")
    parser.add_argument("--no-bluez", action="store_true",
                        help="do not watch BlueZ; attach once at startup")
    parser.add_argument("--log-level", default=os.environ.get("OPENRCSP_LOG_LEVEL", "INFO"))
    args = parser.parse_args(argv)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run(args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
