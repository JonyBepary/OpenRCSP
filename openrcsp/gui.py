#!/usr/bin/env python3
"""Hoco Control — GTK4 / Libadwaita companion app for the HOCO EQ34 Plus ANC.

Everything goes through the `hoco-rcsp` session daemon on the session bus
(`io.github.jonybepary.OpenRCSP`); this app never touches Bluetooth.  The daemon owns the
userspace RFCOMM/L2CAP transport and the RcspAuth handshake.

    openrcsp-gui                 # or: python3 -m openrcsp.gui
    openrcsp-gui --simulate      # talk to a daemon started with --simulate

Requires PyGObject with GTK 4 and Adw 1 (system python3 on Ubuntu).
"""

from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import List, Optional

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from openrcsp_sdk import eq as eqmod  # noqa: E402

APP_ID = "io.github.jonybepary.OpenRCSP"
BUS_NAME = "io.github.jonybepary.OpenRCSP"
OBJ_PATH = "/io/github/jonybepary/OpenRCSP"
IFACE_NAME = "io.github.jonybepary.OpenRCSP"
DESKTOP_ID = "io.github.jonybepary.OpenRCSP.desktop"

PRESET_NAMES = [name for _mode, (name, _g) in sorted(eqmod.PRESETS.items())][:9]
PRESET_NAMES.append("Custom")

ANC_MODES = [
    (0, "Off"),
    (1, "ANC"),
    (2, "Transparency"),
]

ASSETS_DIR = Path(__file__).resolve().parent / "assets"

ANC_DEBOUNCE_MS = 700
EQ_DEBOUNCE_MS = 450

CSS = b"""
.hoco-conn-dot {
    min-width: 8px;
    min-height: 8px;
    border-radius: 999px;
    background-color: alpha(@window_fg_color, 0.25);
}
.hoco-conn-dot.connected {
    background-color: #2ec27e;
}
.hoco-card {
    padding: 14px;
}
.hoco-bud-pill {
    font-variant-numeric: tabular-nums;
    font-feature-settings: "tnum";
    font-weight: 700;
    font-size: 0.85em;
    padding: 2px 9px;
    border-radius: 999px;
    background-color: alpha(@window_fg_color, 0.08);
}
.hoco-bud-bar trough {
    min-height: 5px;
    border-radius: 999px;
    background-color: alpha(@window_fg_color, 0.12);
}
.hoco-bud-bar block.filled {
    border-radius: 999px;
    background-color: @accent_bg_color;
    border-color: @accent_bg_color;
}
.hoco-mode-btn {
    font-weight: 600;
    padding: 6px 10px;
    min-width: 0;
}
.hoco-mode-btn.hoco-mode-active {
    background-color: @accent_bg_color;
    color: @accent_fg_color;
}
.hoco-dimmed {
    opacity: 0.45;
}
.hoco-curve {
    background-color: alpha(@window_fg_color, 0.035);
    border-radius: 10px;
}
.hoco-band-readout {
    font-variant-numeric: tabular-nums;
    font-feature-settings: "tnum";
    font-size: 0.78em;
    font-weight: 600;
    opacity: 0.75;
}
.hoco-band-readout.hoco-band-active {
    color: @accent_color;
    opacity: 1.0;
}
.hoco-band-scale.hoco-band-active highlight {
    background-color: @accent_bg_color;
}
.hoco-pct-readout {
    font-variant-numeric: tabular-nums;
    font-feature-settings: "tnum";
    font-weight: 600;
    min-width: 3.4em;
}
"""


def _fmt_freq(hz: float) -> str:
    if hz >= 1000:
        v = hz / 1000.0
        return f"{v:.0f}k" if abs(v - round(v)) < 0.01 else f"{v:.1f}k"
    return f"{hz:.0f}"


class HocoClient:
    """Thin synchronous wrapper around the daemon's D-Bus interface."""

    def __init__(self, on_change=None, on_error=None) -> None:
        self._on_change = on_change
        self._on_error = on_error
        self.proxy: Optional[Gio.DBusProxy] = None
        self._anc_in_flight = False
        self._anc_pending: Optional[tuple] = None
        self._eq_in_flight = False
        self._eq_pending: Optional[tuple] = None

    # -- lifecycle ---------------------------------------------------------

    def connect(self, cancellable: Optional[Gio.Cancellable] = None) -> bool:
        try:
            self.proxy = Gio.DBusProxy.new_for_bus_sync(
                Gio.BusType.SESSION,
                Gio.DBusProxyFlags.NONE,
                None,
                BUS_NAME,
                OBJ_PATH,
                IFACE_NAME,
                cancellable,
            )
        except GLib.Error as exc:
            print(f"openrcsp-gui: cannot reach {BUS_NAME}: {exc.message}", file=sys.stderr)
            self.proxy = None
            return False
        self.proxy.connect("g-properties-changed", lambda *_: self._changed())
        return True

    def _changed(self) -> None:
        if self._on_change is not None:
            self._on_change()

    # -- properties --------------------------------------------------------

    def prop(self, name: str, default=None):
        if self.proxy is None:
            return default
        variant = self.proxy.get_cached_property(name)
        if variant is None:
            return default
        try:
            value = variant.unpack()
        except Exception:
            return default
        # GetAll() caches each property inside a variant; unwrap once more
        if isinstance(value, GLib.Variant):
            try:
                value = value.unpack()
            except Exception:
                return default
        return value

    @property
    def connected(self) -> bool:
        return bool(self.prop("Connected", False))

    # -- methods -----------------------------------------------------------

    def call(self, method: str, params: Optional[GLib.Variant] = None) -> bool:
        if self.proxy is None:
            return False
        if method in ("SetAnc", "SetAncMode", "SetAncLevel"):
            if self._anc_in_flight:
                self._anc_pending = (method, params)
                return True
            self._anc_in_flight = True
        elif method in ("SetEqPreset", "SetEqGains"):
            if self._eq_in_flight:
                self._eq_pending = (method, params)
                return True
            self._eq_in_flight = True
        self.proxy.call(
            method,
            params or GLib.Variant("()", ()),
            Gio.DBusCallFlags.NONE,
            4000,
            None,
            self._on_call_done,
            method,
        )
        return True

    def _on_call_done(self, proxy: Gio.DBusProxy, result: Gio.AsyncResult, method: str) -> None:
        ok = True
        err_msg = ""
        try:
            proxy.call_finish(result)
        except GLib.Error as exc:
            ok = False
            err_msg = exc.message
            print(f"openrcsp-gui: {method} failed: {err_msg}", file=sys.stderr)

        if method in ("SetAnc", "SetAncMode", "SetAncLevel"):
            self._anc_in_flight = False
            pending, self._anc_pending = self._anc_pending, None
            if ok and pending is not None:
                self.call(*pending)
            else:
                self._changed()
        elif method in ("SetEqPreset", "SetEqGains"):
            self._eq_in_flight = False
            pending, self._eq_pending = self._eq_pending, None
            if ok and pending is not None:
                self.call(*pending)
            else:
                self._changed()

        if not ok and self._on_error is not None:
            self._on_error(method, err_msg)

    def set_anc_mode(self, mode: int) -> None:
        self.call("SetAncMode", GLib.Variant("(y)", (mode,)))

    def set_anc_level(self, level: int) -> None:
        self.call("SetAncLevel", GLib.Variant("(q)", (level,)))

    def set_high_bass(self, arg1: int, arg2: int) -> None:
        self.call("SetHighBass", GLib.Variant("(ii)", (int(arg1), int(arg2))))

    def set_light_enabled(self, on: bool) -> None:
        self.call("SetLightEnabled", GLib.Variant("(b)", (bool(on),)))

    def set_eq_preset(self, preset: int) -> None:
        self.call("SetEqPreset", GLib.Variant("(y)", (preset,)))

    def set_eq_gains(self, gains: List[int]) -> None:
        self.call("SetEqGains", GLib.Variant("(an)", (gains,)))

    def refresh(self) -> None:
        self.call("Refresh")

    def reboot(self) -> None:
        self.call("Reboot")


class Curve(Gtk.DrawingArea):
    """Summed biquad magnitude response, 20 Hz–20 kHz, ±15 dB."""

    DB_RANGE = 15.0

    def __init__(self) -> None:
        super().__init__()
        self._gains: List[int] = [0] * eqmod.EQ_BANDS
        self._freqs: List[int] = list(eqmod.DEFAULT_FREQS)
        self.set_content_width(0)
        self.set_content_height(115)
        self.set_hexpand(True)
        self.add_css_class("hoco-curve")
        self.set_draw_func(self._draw)

    def set_data(self, gains: List[int], freqs: List[int]) -> None:
        if gains:
            self._gains = list(gains)[: eqmod.EQ_BANDS]
        if freqs:
            self._freqs = list(freqs)[: eqmod.EQ_BANDS]
        self.queue_draw()

    # -- drawing -----------------------------------------------------------

    def _x(self, hz: float, width: int) -> float:
        lo, hi = math.log10(20.0), math.log10(20000.0)
        return (math.log10(max(20.0, min(20000.0, hz))) - lo) / (hi - lo) * width

    def _y(self, db: float, height: int) -> float:
        db = max(-self.DB_RANGE, min(self.DB_RANGE, db))
        return height / 2.0 - db / self.DB_RANGE * (height / 2.0)

    def _draw(self, _area, cr, width: int, height: int) -> None:
        fg = self.get_color()
        accent = fg
        sm = Adw.StyleManager.get_default()
        if hasattr(sm, "get_accent_color_rgba"):
            accent = sm.get_accent_color_rgba()

        # subtle horizontal ±6 dB guides + dashed 0 dB centerline + left dB labels
        cr.set_line_width(1.0)
        for db in (-6.0, 6.0):
            y = self._y(db, height)
            cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.10)
            cr.move_to(0, y)
            cr.line_to(width, y)
            cr.stroke()

        for hz in (20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000):
            x = self._x(hz, width)
            cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.12)
            cr.move_to(x, 0)
            cr.line_to(x, height)
            cr.stroke()

        zero_y = height / 2.0
        cr.save()
        cr.set_dash([4.0, 4.0])
        cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.30)
        cr.move_to(0, zero_y)
        cr.line_to(width, zero_y)
        cr.stroke()
        cr.restore()

        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
        cr.set_font_size(9.5)
        cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.45)
        for label, y_pos in (("+12", 11.0), ("0", zero_y - 3.0), ("-12", height - 4.0)):
            cr.move_to(6.0, y_pos)
            cr.show_text(label)

        points = eqmod.curve_db(self._gains, self._freqs, points=[
            20.0 * (20000.0 / 20.0) ** (i / 96.0) for i in range(97)
        ])
        coords = [(self._x(hz, width), self._y(db, height)) for hz, db in points]

        # vertical alpha gradient fill down to 0 dB baseline
        if coords:
            grad = cairo.LinearGradient(0, 0, 0, height)
            grad.add_color_stop_rgba(0.0, accent.red, accent.green, accent.blue, 0.28)
            grad.add_color_stop_rgba(0.5, accent.red, accent.green, accent.blue, 0.08)
            grad.add_color_stop_rgba(1.0, accent.red, accent.green, accent.blue, 0.22)
            cr.move_to(coords[0][0], zero_y)
            for x, y in coords:
                cr.line_to(x, y)
            cr.line_to(coords[-1][0], zero_y)
            cr.close_path()
            cr.set_source(grad)
            cr.fill()

        # main curve stroke
        cr.set_source_rgba(accent.red, accent.green, accent.blue, 0.96)
        cr.set_line_width(2.2)
        for idx, (x, y) in enumerate(coords):
            if idx == 0:
                cr.move_to(x, y)
            else:
                cr.line_to(x, y)
        cr.stroke()

        # band markers
        for hz, gain in zip(self._freqs, self._gains):
            x, y = self._x(hz, width), self._y(float(gain), height)
            cr.set_source_rgba(accent.red, accent.green, accent.blue, 0.95)
            cr.arc(x, y, 3.0, 0, 2 * math.pi)
            cr.fill()


class HocoWindow(Adw.ApplicationWindow):
    def __init__(self, client: HocoClient, **kwargs) -> None:
        super().__init__(**kwargs)
        self._client = client
        self._syncing = False
        self._anc_debounce = 0
        self._sound_debounce = 0
        self._eq_debounce = 0

        self.set_default_size(820, 620)
        self.set_size_request(360, 480)
        self.set_title("OpenRCSP")
        self.set_icon_name("io.github.jonybepary.OpenRCSP")

        self._build_header()
        self._build_body()
        self._install_breakpoint()

        self._client._on_change = self._sync
        self._client._on_error = self._on_dbus_error
        self._sync()

    # ------------------------------------------------------------- header

    def _build_header(self) -> None:
        header = Adw.HeaderBar()

        self._conn_dot = Gtk.Box()
        self._conn_dot.add_css_class("hoco-conn-dot")
        self._conn_dot.set_valign(Gtk.Align.CENTER)

        self._title_label = Gtk.Label(label="OpenRCSP")
        self._title_label.add_css_class("title-4")
        self._title_label.set_ellipsize(Pango.EllipsizeMode.END)

        title_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title_box.set_valign(Gtk.Align.CENTER)
        title_box.append(self._conn_dot)
        title_box.append(self._title_label)
        header.set_title_widget(title_box)

        menu = Gio.Menu()
        menu.append("Sound & Light…", "win.sound_light")
        menu.append("Device Info…", "win.device_info")
        menu.append("Reboot Earbuds", "win.reboot")
        menu.append("About OpenRCSP", "win.about")
        menu_button = Gtk.MenuButton()
        menu_button.set_icon_name("open-menu-symbolic")
        menu_button.set_menu_model(menu)
        menu_button.set_tooltip_text("More actions")
        header.pack_end(menu_button)

        refresh_button = Gtk.Button(icon_name="view-refresh-symbolic")
        refresh_button.set_tooltip_text("Refresh status")
        refresh_button.connect("clicked", lambda *_: self._client.refresh())
        header.pack_start(refresh_button)

        for name, cb in (
            ("refresh", lambda *_: self._client.refresh()),
            ("sound_light", self._show_sound_light),
            ("device_info", self._show_device_info),
            ("reboot", lambda *_: self._client.reboot()),
            ("about", self._show_about),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _a, _p, fn=cb: fn())
            self.add_action(action)

        self._toolbar = Adw.ToolbarView()
        self._toolbar.add_top_bar(header)
        self.set_content(self._toolbar)

    def _install_breakpoint(self) -> None:
        cond = Adw.BreakpointCondition.parse("max-width: 680sp")
        bp = Adw.Breakpoint.new(cond)
        bp.add_setter(self._top_row, "orientation", Gtk.Orientation.VERTICAL)
        self.add_breakpoint(bp)

    def _show_sound_light(self) -> None:
        card = self._build_sound_card()
        hb1 = int(self._client.prop("HighBassArg1", 0) or 0)
        hb2 = int(self._client.prop("HighBassArg2", 0) or 0)
        self._syncing = True
        try:
            self._bass_scale.set_value(max(-12, min(12, hb1)))
            self._treble_scale.set_value(max(-12, min(12, hb2)))
            light_text = str(self._client.prop("LightState", "") or "")
            light_on = light_text.startswith("state=on") or light_text.startswith("state=setting")
            self._light_switch.set_active(light_on)
            self._light_label.set_text(
                f"Light {'on' if light_on else 'off'}"
                + (f" · {light_text.split('mode=')[-1]}" if light_on else "")
            )
        finally:
            self._syncing = False

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(12)
        box.set_margin_bottom(14)
        box.set_margin_start(14)
        box.set_margin_end(14)
        box.append(card)

        tv = Adw.ToolbarView()
        tv.add_top_bar(Adw.HeaderBar())
        tv.set_content(box)

        dlg = Adw.Dialog()
        dlg.set_title("Sound & Light")
        dlg.set_content_width(380)
        dlg.set_child(tv)
        dlg.present(self)

    def _show_device_info(self) -> None:
        name = str(self._client.prop("DeviceName", "OpenRCSP"))
        anc_max = int(self._client.prop("AncMax", 0) or 0)
        freqs = list(self._client.prop("EqFreqs", []) or eqmod.DEFAULT_FREQS)
        freq_str = ", ".join(_fmt_freq(f) for f in freqs)
        body = (
            f"Model: {name}\n"
            f"Protocol: JieLi RCSP · RFCOMM ch 1 · VID 0x05D6\n"
            f"ANC Max Scale: {anc_max}\n"
            f"EQ Bands ({len(freqs)}): {freq_str}"
        )
        dlg = Adw.AlertDialog.new("Device Info", body)
        dlg.add_response("close", "Close")
        dlg.set_default_response("close")
        dlg.present(self)

    def _show_about(self) -> None:
        dlg = Adw.AlertDialog.new(
            "About OpenRCSP",
            "Native Linux ANC, Transparency, Battery & 10-Band Hardware EQ for JieLi RCSP earbuds.",
        )
        dlg.add_response("close", "Close")
        dlg.set_default_response("close")
        dlg.present(self)

    # --------------------------------------------------------------- body

    def _build_body(self) -> None:
        self._stack = Gtk.Stack()
        self._stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._stack.add_named(self._build_disconnected(), "disconnected")
        self._stack.add_named(self._build_controls(), "controls")
        self._toast_overlay = Adw.ToastOverlay()
        self._toast_overlay.set_child(self._stack)
        self._toolbar.set_content(self._toast_overlay)

    def _on_dbus_error(self, method: str, message: str) -> None:
        if getattr(self, "_toast_overlay", None) is None:
            return
        short = message.split(":")[-1].strip() or message
        toast = Adw.Toast.new(f"{method}: {short}")
        toast.set_timeout(3)
        self._toast_overlay.add_toast(toast)

    def _build_disconnected(self) -> Gtk.Widget:
        page = Adw.StatusPage()
        page.set_icon_name("bluetooth-disabled-symbolic")
        page.set_title("Earbuds Not Connected")
        page.set_description(
            "Connect your JieLi RCSP earbuds in Bluetooth settings.\n"
            "This window switches back automatically."
        )
        button = Gtk.Button(label="Retry")
        button.add_css_class("pill")
        button.add_css_class("suggested-action")
        button.set_halign(Gtk.Align.CENTER)
        button.connect("clicked", lambda *_: self._client.refresh())
        page.set_child(button)
        return page

    def _build_controls(self) -> Gtk.Widget:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        root.set_margin_top(12)
        root.set_margin_bottom(14)
        root.set_margin_start(14)
        root.set_margin_end(14)

        self._top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self._top_row.set_homogeneous(False)
        self._top_row.append(self._build_device_card())
        self._top_row.append(self._build_anc_card())

        root.append(self._top_row)
        root.append(self._build_eq_card())

        clamp = Adw.Clamp()
        clamp.set_maximum_size(960)
        clamp.set_tightening_threshold(680)
        clamp.set_child(root)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_propagate_natural_height(False)
        scroll.set_child(clamp)
        return scroll

    def _build_sound_card(self) -> Gtk.Widget:
        """Bass/treble (attribute 11) and the light switch (attribute 7)."""
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add_css_class("card")
        card.add_css_class("hoco-card")

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        head.append(Gtk.Label(label="Sound & Light", xalign=0.0))
        self._light_label = Gtk.Label(label="Light off", xalign=1.0)
        self._light_label.add_css_class("dim-label")
        self._light_label.set_hexpand(True)
        self._light_label.set_halign(Gtk.Align.END)
        self._light_switch = Gtk.Switch()
        self._light_switch.set_valign(Gtk.Align.CENTER)
        self._light_switch.connect("state-set", self._on_light_toggled)
        head.append(self._light_label)
        head.append(self._light_switch)
        card.append(head)

        self._bass_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, -12, 12, 1)
        self._bass_scale.set_draw_value(True)
        self._bass_scale.set_hexpand(True)
        self._bass_scale.connect("value-changed", self._on_bass_scale)
        bass_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bass_row.append(Gtk.Label(label="Bass", xalign=0.0, width_chars=5))
        bass_row.append(self._bass_scale)
        card.append(bass_row)

        self._treble_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, -12, 12, 1)
        self._treble_scale.set_draw_value(True)
        self._treble_scale.set_hexpand(True)
        self._treble_scale.connect("value-changed", self._on_treble_scale)
        treble_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        treble_row.append(Gtk.Label(label="Treble", xalign=0.0, width_chars=5))
        treble_row.append(self._treble_scale)
        card.append(treble_row)
        return card

    def _build_device_card(self) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add_css_class("card")
        card.add_css_class("hoco-card")
        card.set_hexpand(True)
        card.set_valign(Gtk.Align.FILL)

        svg_path = ASSETS_DIR / "earbuds-pair.svg"
        if svg_path.exists():
            pic = Gtk.Picture.new_for_file(Gio.File.new_for_path(str(svg_path)))
            pic.set_content_fit(Gtk.ContentFit.CONTAIN)
            pic.set_size_request(112, 54)
            pic.set_can_shrink(True)
            pic.set_halign(Gtk.Align.CENTER)
            card.append(pic)

        lr_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        lr_row.set_homogeneous(True)
        lr_row.set_hexpand(True)

        self._left_bar, self._left_badge = self._make_bud_meter("L --%")
        self._right_bar, self._right_badge = self._make_bud_meter("R --%")
        lr_row.append(self._left_badge["box"])
        lr_row.append(self._right_badge["box"])
        card.append(lr_row)

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        footer.set_halign(Gtk.Align.CENTER)
        self._device_status_label = Gtk.Label(label="Connected · Vol 0")
        self._device_status_label.add_css_class("dim-label")
        self._device_status_label.add_css_class("caption")
        self._device_status_label.set_ellipsize(Pango.EllipsizeMode.END)
        footer.append(self._device_status_label)

        self._case_badge_label = Gtk.Label(label="")
        self._case_badge_label.add_css_class("hoco-bud-pill")
        self._case_badge_label.set_visible(False)
        footer.append(self._case_badge_label)

        card.append(footer)
        return card

    def _make_bud_meter(self, initial_text: str):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_hexpand(True)

        bar = Gtk.LevelBar.new_for_interval(0.0, 100.0)
        bar.set_mode(Gtk.LevelBarMode.CONTINUOUS)
        bar.add_css_class("hoco-bud-bar")
        bar.set_value(0.0)

        lbl = Gtk.Label(label=initial_text)
        lbl.add_css_class("hoco-bud-pill")
        lbl.set_halign(Gtk.Align.CENTER)

        box.append(bar)
        box.append(lbl)
        return bar, {"box": box, "label": lbl}

    def _build_anc_card(self) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        card.add_css_class("card")
        card.add_css_class("hoco-card")
        card.set_hexpand(True)
        card.set_valign(Gtk.Align.FILL)

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title = Gtk.Label(label="Noise Control", xalign=0.0)
        title.add_css_class("heading")
        title.set_hexpand(True)
        self._anc_live_label = Gtk.Label(label="Off", xalign=1.0)
        self._anc_live_label.add_css_class("dim-label")
        self._anc_live_label.add_css_class("caption")
        self._anc_live_label.set_ellipsize(Pango.EllipsizeMode.END)
        hdr.append(title)
        hdr.append(self._anc_live_label)
        card.append(hdr)

        # full-width linked segmented Off | ANC | Transparency (natural sizing)
        mode_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        mode_box.add_css_class("linked")
        mode_box.set_homogeneous(False)
        mode_box.set_hexpand(True)
        self._anc_buttons = {}
        first = None
        for mode, label in ANC_MODES:
            button = Gtk.ToggleButton(label=label)
            button.add_css_class("hoco-mode-btn")
            button.set_hexpand(True)
            if first is None:
                first = button
            else:
                button.set_group(first)
            button.connect("toggled", self._on_anc_mode_toggled, mode)
            mode_box.append(button)
            self._anc_buttons[mode] = button
        card.append(mode_box)

        # strength row
        self._strength_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self._strength_box.set_valign(Gtk.Align.CENTER)
        self._strength_box.set_vexpand(True)

        strength_lbl = Gtk.Label(label="Strength", xalign=0.0)
        self._anc_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 16384, 1)
        self._anc_scale.set_draw_value(False)
        self._anc_scale.set_hexpand(True)
        self._anc_scale.connect("value-changed", self._on_anc_scale)
        self._anc_pct_label = Gtk.Label(label="0%", xalign=1.0)
        self._anc_pct_label.add_css_class("hoco-pct-readout")
        self._anc_pct_label.add_css_class("dim-label")

        self._strength_box.append(strength_lbl)
        self._strength_box.append(self._anc_scale)
        self._strength_box.append(self._anc_pct_label)
        card.append(self._strength_box)
        return card

    def _build_eq_card(self) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add_css_class("card")
        card.add_css_class("hoco-card")
        card.set_vexpand(True)

        # single-line header
        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        hdr_left = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        hdr_left.set_hexpand(True)
        hdr_left.set_valign(Gtk.Align.CENTER)

        title = Gtk.Label(label="Equalizer", xalign=0.0)
        title.add_css_class("heading")
        self._eq_badge = Gtk.Label(label="10-Band")
        self._eq_badge.add_css_class("dim-label")
        self._eq_badge.add_css_class("caption")
        hdr_left.append(title)
        hdr_left.append(self._eq_badge)

        preset_controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        preset_controls.set_valign(Gtk.Align.CENTER)
        self._preset_drop = Gtk.DropDown.new_from_strings(PRESET_NAMES)
        self._preset_drop.connect("notify::selected", self._on_preset_selected)
        flat_button = Gtk.Button(label="Flat")
        flat_button.add_css_class("flat")
        flat_button.set_tooltip_text("Reset all 10 bands to 0 dB")
        flat_button.connect("clicked", self._on_flat)
        preset_controls.append(self._preset_drop)
        preset_controls.append(flat_button)

        hdr.append(hdr_left)
        hdr.append(preset_controls)
        card.append(hdr)

        card.append(self._build_curve_area())
        card.append(self._build_bands())
        return card

    def _build_curve_area(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self._curve = Curve()
        box.append(self._curve)
        axis = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        for hz in ("20", "100", "1k", "10k", "20k"):
            label = Gtk.Label(label=hz, xalign=0.5, hexpand=True)
            label.add_css_class("dim-label")
            label.add_css_class("caption")
            axis.append(label)
        box.append(axis)
        return box

    def _build_bands(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        box.set_homogeneous(True)
        box.set_vexpand(True)

        self._band_scales: List[Gtk.Scale] = []
        self._band_labels: List[Gtk.Label] = []
        self._band_freq_labels: List[Gtk.Label] = []

        for _idx in range(eqmod.EQ_BANDS):
            column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            column.set_hexpand(True)
            column.set_vexpand(True)

            readout = Gtk.Label(label="+0")
            readout.add_css_class("hoco-band-readout")
            column.append(readout)

            scale = Gtk.Scale.new_with_range(Gtk.Orientation.VERTICAL, -12, 12, 1)
            scale.set_inverted(True)          # +12 dB at the top
            scale.set_draw_value(False)
            scale.set_value(0)
            scale.add_css_class("hoco-band-scale")
            scale.set_size_request(-1, 124)
            scale.set_hexpand(True)
            scale.set_vexpand(True)
            scale.connect("value-changed", self._on_band_changed, _idx)
            column.append(scale)

            freq_label = Gtk.Label(label="")
            freq_label.add_css_class("dim-label")
            freq_label.add_css_class("caption")
            column.append(freq_label)

            box.append(column)
            self._band_scales.append(scale)
            self._band_labels.append(readout)
            self._band_freq_labels.append(freq_label)

        bands_scroll = Gtk.ScrolledWindow()
        bands_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        bands_scroll.set_propagate_natural_height(True)
        bands_scroll.set_vexpand(True)
        bands_scroll.set_child(box)
        return bands_scroll

    # ------------------------------------------------------------- handlers

    def _on_anc_mode_toggled(self, button: Gtk.ToggleButton, mode: int) -> None:
        if self._syncing or not button.get_active():
            return
        if self._anc_debounce:
            GLib.source_remove(self._anc_debounce)
            self._anc_debounce = 0
        anc_max = int(self._client.prop("AncMax", 0) or 0)
        usable = anc_max > 0 and mode != 0
        for m_id, btn in self._anc_buttons.items():
            if m_id == mode:
                btn.add_css_class("hoco-mode-active")
            else:
                btn.remove_css_class("hoco-mode-active")
        self._anc_scale.set_sensitive(usable)
        if usable:
            self._strength_box.remove_css_class("hoco-dimmed")
        else:
            self._strength_box.add_css_class("hoco-dimmed")
        mode_name = dict(ANC_MODES).get(mode, "Off")
        cur = int(round(self._anc_scale.get_value()))
        self._anc_live_label.set_text(
            f"{mode_name} · {self._percent(cur)}%" if usable else mode_name
        )
        self._client.set_anc_mode(mode)

    def _on_bass_scale(self, scale: Gtk.Scale) -> None:
        self._queue_high_bass()

    def _on_treble_scale(self, scale: Gtk.Scale) -> None:
        self._queue_high_bass()

    def _queue_high_bass(self) -> None:
        if self._syncing:
            return
        if self._sound_debounce:
            GLib.source_remove(self._sound_debounce)
        self._sound_debounce = GLib.timeout_add(ANC_DEBOUNCE_MS, self._send_high_bass)

    def _send_high_bass(self) -> bool:
        self._sound_debounce = 0
        self._client.set_high_bass(round(self._bass_scale.get_value()),
                                   round(self._treble_scale.get_value()))
        return GLib.SOURCE_REMOVE

    def _on_light_toggled(self, _switch, state: bool) -> bool:
        if not self._syncing:
            self._client.set_light_enabled(state)
        return False

    def _on_anc_scale(self, scale: Gtk.Scale) -> None:
        if self._syncing:
            return
        target = int(round(scale.get_value()))
        self._anc_pct_label.set_text(f"{self._percent(target)}%")
        if self._anc_debounce:
            GLib.source_remove(self._anc_debounce)
        self._anc_debounce = GLib.timeout_add(ANC_DEBOUNCE_MS, self._send_anc_level, target)

    def _send_anc_level(self, level: int) -> bool:
        self._anc_debounce = 0
        self._client.set_anc_level(level)
        return GLib.SOURCE_REMOVE

    def _on_preset_selected(self, drop: Gtk.DropDown, _param) -> None:
        if self._syncing:
            return
        idx = int(drop.get_selected())
        if idx < 0 or idx >= len(eqmod.PRESETS) - 1:      # "Custom" selected
            return
        self._client.set_eq_preset(idx)

    def _on_band_changed(self, scale: Gtk.Scale, idx: int) -> None:
        value = int(round(scale.get_value()))
        lbl = self._band_labels[idx]
        lbl.set_text(f"{value:+d}")
        if value != 0:
            lbl.add_css_class("hoco-band-active")
            scale.add_css_class("hoco-band-active")
        else:
            lbl.remove_css_class("hoco-band-active")
            scale.remove_css_class("hoco-band-active")
        if self._syncing:
            return
        # manual edit -> Custom slot
        self._syncing = True
        self._preset_drop.set_selected(len(PRESET_NAMES) - 1)
        self._eq_badge.set_text("Custom")
        self._syncing = False
        self._curve.set_data(self._current_gains(), self._current_freqs())
        if self._eq_debounce:
            GLib.source_remove(self._eq_debounce)
        self._eq_debounce = GLib.timeout_add(EQ_DEBOUNCE_MS, self._send_eq_gains)

    def _send_eq_gains(self) -> bool:
        self._eq_debounce = 0
        self._client.set_eq_gains(self._current_gains())
        return GLib.SOURCE_REMOVE

    def _on_flat(self, _button) -> None:
        self._apply_gains([0] * eqmod.EQ_BANDS)
        self._client.set_eq_gains([0] * eqmod.EQ_BANDS)

    # ------------------------------------------------------------- helpers

    def _current_gains(self) -> List[int]:
        return [int(round(s.get_value())) for s in self._band_scales]

    def _current_freqs(self) -> List[int]:
        freqs = self._client.prop("EqFreqs", None)
        return list(freqs) if freqs else list(eqmod.DEFAULT_FREQS)

    def _percent(self, level: int) -> int:
        anc_max = int(self._client.prop("AncMax", 0) or 0)
        if anc_max <= 0:
            return 0
        return int(round(level / anc_max * 100))

    def _apply_gains(self, gains: List[int]) -> None:
        prev_sync = self._syncing
        self._syncing = True
        try:
            for scale, label, value in zip(self._band_scales, self._band_labels, gains):
                v = int(value)
                scale.set_value(v)
                label.set_text(f"{v:+d}")
                if v != 0:
                    label.add_css_class("hoco-band-active")
                    scale.add_css_class("hoco-band-active")
                else:
                    label.remove_css_class("hoco-band-active")
                    scale.remove_css_class("hoco-band-active")
        finally:
            self._syncing = prev_sync
        self._curve.set_data(list(gains), self._current_freqs())

    # ---------------------------------------------------------------- sync

    def _sync(self) -> None:
        connected = self._client.connected
        self._stack.set_visible_child_name("controls" if connected else "disconnected")
        if not connected:
            self._conn_dot.remove_css_class("connected")
            self._title_label.set_text("OpenRCSP")
            return

        self._conn_dot.add_css_class("connected")
        self._syncing = True
        try:
            name = str(self._client.prop("DeviceName", "RCSP Earbuds"))
            self._title_label.set_text(name)
            battery = int(self._client.prop("Battery", 0) or 0)
            charging = bool(self._client.prop("Charging", False))
            l_pct = int(self._client.prop("LeftBattery", 0) or 0)
            l_chg = bool(self._client.prop("LeftCharging", False))
            r_pct = int(self._client.prop("RightBattery", 0) or 0)
            r_chg = bool(self._client.prop("RightCharging", False))
            c_pct = int(self._client.prop("CaseBattery", 0) or 0)
            c_chg = bool(self._client.prop("CaseCharging", False))

            if l_pct > 0 or r_pct > 0:
                self._left_bar.set_value(float(l_pct))
                self._left_badge["label"].set_text(f"L {l_pct}%{' ⚡' if l_chg else ''}")
                self._right_bar.set_value(float(r_pct))
                self._right_badge["label"].set_text(f"R {r_pct}%{' ⚡' if r_chg else ''}")
            else:
                self._left_bar.set_value(float(battery))
                self._left_badge["label"].set_text(f"L {battery}%{' ⚡' if charging else ''}")
                self._right_bar.set_value(float(battery))
                self._right_badge["label"].set_text(f"R {battery}%{' ⚡' if charging else ''}")

            if c_pct > 0 or c_chg:
                self._case_badge_label.set_text(f"Case {c_pct}%{' ⚡' if c_chg else ''}")
                self._case_badge_label.set_visible(True)
            else:
                self._case_badge_label.set_visible(False)

            anc_max = int(self._client.prop("AncMax", 0) or 0)
            mode = int(self._client.prop("AncMode", 0) or 0)
            level = int(self._client.prop("AncLevel", 0) or 0)
            vol = int(self._client.prop("Volume", 0) or 0)
            preset = int(self._client.prop("EqPreset", 0) or 0)

            title = str(self._client.prop("MusicTitle", "") or "")
            artist = str(self._client.prop("MusicArtist", "") or "")
            playing = bool(self._client.prop("MusicPlaying", False))
            status = f"Connected · Vol {vol}"
            if title:
                track = f"{artist} – {title}" if artist else title
                status += f" · {'▶' if playing else '❙❙'} {track}"
            self._device_status_label.set_text(status)

            mode_name = dict(ANC_MODES).get(mode, "Off")
            usable = anc_max > 0 and mode != 0
            anc_editing = (
                self._anc_debounce != 0
                or self._client._anc_in_flight
                or self._client._anc_pending is not None
            )
            if not anc_editing:
                self._anc_live_label.set_text(
                    f"{mode_name} · {self._percent(level)}%" if usable else mode_name
                )
                for m_id, btn in self._anc_buttons.items():
                    if m_id == mode:
                        btn.set_active(True)
                        btn.add_css_class("hoco-mode-active")
                    else:
                        btn.remove_css_class("hoco-mode-active")

                self._anc_scale.set_range(0, max(anc_max, 1))
                self._anc_scale.set_value(min(level, max(anc_max, 1)))
                self._anc_scale.set_sensitive(usable)
                self._anc_pct_label.set_text(f"{self._percent(level)}%")
                if usable:
                    self._strength_box.remove_css_class("hoco-dimmed")
                else:
                    self._strength_box.add_css_class("hoco-dimmed")

            eq_editing = (
                self._eq_debounce != 0
                or self._client._eq_in_flight
                or self._client._eq_pending is not None
            )
            if not eq_editing:
                freqs = list(self._client.prop("EqFreqs", []) or eqmod.DEFAULT_FREQS)
                gains = list(self._client.prop("EqGains", []) or [0] * eqmod.EQ_BANDS)

                if 0 < preset < len(PRESET_NAMES) - 1 and all(int(g) == 0 for g in gains):
                    gains = eqmod.preset_gains(preset)

                self._apply_gains(gains[: eqmod.EQ_BANDS])
                self._curve.set_data(gains, freqs)
                for label, hz in zip(self._band_freq_labels, freqs):
                    label.set_text(_fmt_freq(hz))

                self._eq_badge.set_text("Custom" if preset == len(PRESET_NAMES) - 1 else "10-Band")
                if 0 <= preset < len(PRESET_NAMES):
                    self._preset_drop.set_selected(preset)
        finally:
            self._syncing = False


class HocoApp(Adw.Application):
    def __init__(self, smoke: bool = False) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)
        self._window: Optional[HocoWindow] = None
        self._client = HocoClient()
        self._smoke = smoke

    def do_activate(self) -> None:
        if self._window is None:
            display = Gdk.Display.get_default()
            if display is not None:
                provider = Gtk.CssProvider()
                provider.load_from_data(CSS)
                Gtk.StyleContext.add_provider_for_display(
                    display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            if self._client.proxy is None:
                self._client.connect()
            self._window = HocoWindow(self._client, application=self)
            self._window.connect("close-request", self._on_close)
        if self._smoke:
            self._report_smoke()
            GLib.idle_add(self.quit)
            return
        self._window.present()

    def _report_smoke(self) -> None:
        """Build-only self test: verify the widget tree against the daemon."""
        w = self._window
        conn = self._client.connected
        print(f"smoke: connected={conn} stack={w._stack.get_visible_child_name()}")
        print(f"smoke: bands={len(w._band_scales)} freqs="
              f"{[lbl.get_text() for lbl in w._band_freq_labels]}")
        print(f"smoke: gains={w._current_gains()} preset_drop={len(PRESET_NAMES)} items")
        print(f"smoke: anc buttons={len(w._anc_buttons)} scale_range="
              f"{w._anc_scale.get_adjustment().get_lower():.0f}.."
              f"{w._anc_scale.get_adjustment().get_upper():.0f}")
        bat_str = (f"{w._left_badge['label'].get_text()} · {w._right_badge['label'].get_text()}"
                   if conn else "Not connected")
        print(f"smoke: title={w._title_label.get_text()!r} battery={bat_str!r}")
        min_w, nat_w, _, _ = w._stack.measure(Gtk.Orientation.HORIZONTAL, -1)
        print(f"smoke: min_width={min_w} nat_width={nat_w}")
        assert min_w < 450, f"root min_width={min_w} >= 450 (breaks Adw.Breakpoint at 680sp)"
        # exercise the handlers without touching hardware
        w._apply_gains([3, -2, 1, 0, 4, -4, 2, 0, 6, -6])
        print(f"smoke: curve points={len(eqmod.curve_db(w._current_gains()))}")

    def _on_close(self, *_args) -> bool:
        self._window = None
        return False


def main(argv: Optional[List[str]] = None) -> int:
    args = list(argv if argv is not None else sys.argv)
    smoke = "--smoke" in args
    if smoke:
        args = [a for a in args if a != "--smoke"]
    app = HocoApp(smoke=smoke)
    return app.run(args)


if __name__ == "__main__":
    raise SystemExit(main())
