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

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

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

ANC_DEBOUNCE_MS = 350
EQ_DEBOUNCE_MS = 250

CSS = b"""
.hoco-battery-pill {
    font-weight: 700;
    font-size: 0.82em;
    font-feature-settings: "tnum";
    padding: 2px 9px;
    border-radius: 999px;
    background-color: alpha(@accent_bg_color, 0.16);
    color: @accent_color;
}
.hoco-curve {
    background-color: alpha(currentColor, 0.035);
    border-radius: 10px;
}
.hoco-band-readout {
    font-feature-settings: "tnum";
    font-size: 0.78em;
    font-weight: 600;
    opacity: 0.85;
}
.hoco-pct-readout {
    font-feature-settings: "tnum";
    font-weight: 600;
    min-width: 3.4em;
}
.hoco-bud-pill {
    font-feature-settings: "tnum";
    font-weight: 700;
    font-size: 0.85em;
    padding: 3px 10px;
    border-radius: 999px;
    background-color: alpha(currentColor, 0.08);
}
.hoco-bud-bar trough {
    min-height: 4px;
    border-radius: 999px;
}
.hoco-bud-bar block.filled {
    border-radius: 999px;
}
"""


def _fmt_freq(hz: float) -> str:
    if hz >= 1000:
        v = hz / 1000.0
        return f"{v:.0f}k" if abs(v - round(v)) < 0.01 else f"{v:.1f}k"
    return f"{hz:.0f}"


class HocoClient:
    """Thin synchronous wrapper around the daemon's D-Bus interface."""

    def __init__(self, on_change=None) -> None:
        self._on_change = on_change
        self.proxy: Optional[Gio.DBusProxy] = None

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
        self.proxy.call(
            method,
            params or GLib.Variant("()", ()),
            Gio.DBusCallFlags.NONE,
            3000,
            None,
            self._on_call_done,
            method,
        )
        return True

    def _on_call_done(self, proxy: Gio.DBusProxy, result: Gio.AsyncResult, method: str) -> None:
        try:
            proxy.call_finish(result)
        except GLib.Error as exc:
            print(f"openrcsp-gui: {method} failed: {exc.message}", file=sys.stderr)

    def set_anc_mode(self, mode: int) -> None:
        self.call("SetAncMode", GLib.Variant("(y)", (mode,)))

    def set_anc_level(self, level: int) -> None:
        self.call("SetAncLevel", GLib.Variant("(q)", (level,)))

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
        self.set_content_height(96)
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
        style = self.get_style_context()
        fg = style.get_color()
        ok, accent = style.lookup_color("accent_bg_color")
        if not ok:
            accent = fg

        # subtle horizontal ±6 dB guides + 0 dB center line
        cr.set_line_width(1.0)
        for db in (-6.0, 6.0):
            y = self._y(db, height)
            cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.10)
            cr.move_to(0, y)
            cr.line_to(width, y)
            cr.stroke()

        for hz in (20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000):
            x = self._x(hz, width)
            cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.14)
            cr.move_to(x, 0)
            cr.line_to(x, height)
            cr.stroke()

        zero_y = height / 2.0
        cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.32)
        cr.move_to(0, zero_y)
        cr.line_to(width, zero_y)
        cr.stroke()

        points = eqmod.curve_db(self._gains, self._freqs, points=[
            20.0 * (20000.0 / 20.0) ** (i / 96.0) for i in range(97)
        ])
        coords = [(self._x(hz, width), self._y(db, height)) for hz, db in points]

        # translucent fill between curve and 0 dB line
        if coords:
            cr.move_to(coords[0][0], zero_y)
            for x, y in coords:
                cr.line_to(x, y)
            cr.line_to(coords[-1][0], zero_y)
            cr.close_path()
            cr.set_source_rgba(accent.red, accent.green, accent.blue, 0.18)
            cr.fill()

        # main curve stroke
        cr.set_source_rgba(accent.red, accent.green, accent.blue, 0.96)
        cr.set_line_width(2.4)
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
        self._eq_debounce = 0

        self.set_default_size(640, 780)
        self.set_size_request(360, 420)
        self.set_title("OpenRCSP")
        self.set_icon_name("io.github.jonybepary.OpenRCSP")

        self._build_header()
        self._build_body()

        self._client._on_change = self._sync
        self._sync()

    # ------------------------------------------------------------- header

    def _build_header(self) -> None:
        header = Adw.HeaderBar()

        self._title_label = Gtk.Label(label="OpenRCSP")
        self._title_label.add_css_class("title-4")
        self._battery_label = Gtk.Label(label="")
        self._battery_label.add_css_class("hoco-battery-pill")

        title_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title_box.set_valign(Gtk.Align.CENTER)
        title_box.append(self._title_label)
        title_box.append(self._battery_label)
        header.set_title_widget(title_box)

        menu = Gio.Menu()
        menu.append("Refresh", "win.refresh")
        menu.append("Reboot earbuds", "win.reboot")
        menu_button = Gtk.MenuButton()
        menu_button.set_icon_name("open-menu-symbolic")
        menu_button.set_menu_model(menu)
        menu_button.set_tooltip_text("More actions")
        header.pack_end(menu_button)

        refresh_button = Gtk.Button(icon_name="view-refresh-symbolic")
        refresh_button.set_tooltip_text("Refresh status")
        refresh_button.connect("clicked", lambda *_: self._client.refresh())
        header.pack_start(refresh_button)

        for name, cb in (("refresh", lambda *_: self._client.refresh()),
                         ("reboot", lambda *_: self._client.reboot())):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _a, _p, fn=cb: fn())
            self.add_action(action)

        self._toolbar = Adw.ToolbarView()
        self._toolbar.add_top_bar(header)
        self.set_content(self._toolbar)

    # --------------------------------------------------------------- body

    def _build_body(self) -> None:
        self._stack = Gtk.Stack()
        self._stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._stack.add_named(self._build_disconnected(), "disconnected")
        self._stack.add_named(self._build_controls(), "controls")
        self._toolbar.set_content(self._stack)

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
        page = Adw.PreferencesPage()
        page.add(self._build_device_group())
        page.add(self._build_anc_group())
        page.add(self._build_eq_group())
        return page

    def _build_device_group(self) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup()

        row = Adw.PreferencesRow()
        row.set_activatable(False)
        row.set_focusable(False)

        outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=18)
        outer.set_margin_top(14)
        outer.set_margin_bottom(14)
        outer.set_margin_start(16)
        outer.set_margin_end(16)
        outer.set_valign(Gtk.Align.CENTER)

        # Left column: transparent pair of buds + L/R battery directly underneath
        buds_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        buds_col.set_valign(Gtk.Align.CENTER)
        buds_col.set_halign(Gtk.Align.CENTER)

        svg_path = ASSETS_DIR / "earbuds-pair.svg"
        if svg_path.exists():
            pic = Gtk.Picture.new_for_file(Gio.File.new_for_path(str(svg_path)))
            pic.set_content_fit(Gtk.ContentFit.CONTAIN)
            pic.set_size_request(152, 74)
            pic.set_can_shrink(True)
            buds_col.append(pic)

        lr_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        lr_row.set_halign(Gtk.Align.CENTER)
        lr_row.set_homogeneous(True)

        self._left_bar, self._left_badge = self._make_bud_meter("L --%")
        self._right_bar, self._right_badge = self._make_bud_meter("R --%")
        lr_row.append(self._left_badge["box"])
        lr_row.append(self._right_badge["box"])
        buds_col.append(lr_row)
        outer.append(buds_col)

        # Right column: model name, transport/chipset info, live mode + case
        info_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        info_col.set_valign(Gtk.Align.CENTER)
        info_col.set_hexpand(True)

        self._device_model_label = Gtk.Label(label="OpenRCSP", xalign=0.0)
        self._device_model_label.add_css_class("title-3")
        self._device_model_label.set_wrap(True)
        info_col.append(self._device_model_label)

        self._device_meta_label = Gtk.Label(
            label="JieLi RCSP · RFCOMM ch 1 · 10-Band EQ",
            xalign=0.0,
        )
        self._device_meta_label.add_css_class("dim-label")
        self._device_meta_label.add_css_class("caption")
        self._device_meta_label.set_wrap(True)
        info_col.append(self._device_meta_label)

        self._device_status_label = Gtk.Label(label="", xalign=0.0)
        self._device_status_label.add_css_class("caption")
        self._device_status_label.set_wrap(True)
        info_col.append(self._device_status_label)

        self._case_badge_label = Gtk.Label(label="", xalign=0.0)
        self._case_badge_label.add_css_class("hoco-bud-pill")
        self._case_badge_label.set_halign(Gtk.Align.START)
        self._case_badge_label.set_visible(False)
        info_col.append(self._case_badge_label)

        outer.append(info_col)
        row.set_child(outer)
        group.add(row)
        return group

    def _make_bud_meter(self, initial_text: str):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_size_request(68, -1)

        bar = Gtk.LevelBar.new_for_interval(0.0, 100.0)
        bar.set_mode(Gtk.LevelBarMode.CONTINUOUS)
        bar.add_css_class("hoco-bud-bar")
        bar.set_value(0.0)

        lbl = Gtk.Label(label=initial_text)
        lbl.add_css_class("hoco-bud-pill")

        box.append(bar)
        box.append(lbl)
        return bar, {"box": box, "label": lbl}

    def _build_anc_group(self) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title="Noise Control")

        # segmented Off | ANC | Transparency
        row = Adw.ActionRow(title="Mode")
        row.set_activatable(False)
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        box.add_css_class("linked")
        self._anc_buttons = {}
        first = None
        for mode, label in ANC_MODES:
            button = Gtk.ToggleButton(label=label)
            if first is None:
                first = button
            else:
                button.set_group(first)
            button.connect("toggled", self._on_anc_mode_toggled, mode)
            box.append(button)
            self._anc_buttons[mode] = button
        row.add_suffix(box)
        group.add(row)

        # strength
        self._anc_row = Adw.ActionRow(title="Strength")
        self._anc_row.set_activatable(False)
        strength_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        strength_box.set_valign(Gtk.Align.CENTER)
        strength_box.set_hexpand(True)
        self._anc_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 16384, 1)
        self._anc_scale.set_draw_value(False)
        self._anc_scale.set_hexpand(True)
        self._anc_scale.set_size_request(130, -1)
        self._anc_scale.connect("value-changed", self._on_anc_scale)
        self._anc_pct_label = Gtk.Label(label="0 %", xalign=1.0)
        self._anc_pct_label.add_css_class("hoco-pct-readout")
        self._anc_pct_label.add_css_class("dim-label")
        strength_box.append(self._anc_scale)
        strength_box.append(self._anc_pct_label)
        self._anc_row.add_suffix(strength_box)
        group.add(self._anc_row)
        return group

    def _build_eq_group(self) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(
            title="Equalizer",
            description="10 bands · drag a slider to switch to Custom",
        )

        preset_row = Adw.ActionRow(title="Preset")
        preset_row.set_activatable(False)
        preset_controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        preset_controls.set_valign(Gtk.Align.CENTER)
        self._preset_drop = Gtk.DropDown.new_from_strings(PRESET_NAMES)
        self._preset_drop.connect("notify::selected", self._on_preset_selected)
        flat_button = Gtk.Button(label="Flat")
        flat_button.set_tooltip_text("Reset all 10 bands to 0 dB")
        flat_button.connect("clicked", self._on_flat)
        preset_controls.append(self._preset_drop)
        preset_controls.append(flat_button)
        preset_row.add_suffix(preset_controls)
        group.add(preset_row)

        curve_row = Adw.PreferencesRow()
        curve_row.set_activatable(False)
        curve_row.set_child(self._build_curve_area())
        group.add(curve_row)

        bands_row = Adw.PreferencesRow()
        bands_row.set_activatable(False)
        bands_row.set_child(self._build_bands())
        group.add(bands_row)
        return group

    def _build_curve_area(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_margin_top(8)
        box.set_margin_bottom(6)
        box.set_margin_start(10)
        box.set_margin_end(10)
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
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        box.set_homogeneous(True)
        box.set_margin_top(6)
        box.set_margin_bottom(8)
        box.set_margin_start(6)
        box.set_margin_end(6)

        self._band_scales: List[Gtk.Scale] = []
        self._band_labels: List[Gtk.Label] = []
        self._band_freq_labels: List[Gtk.Label] = []

        for _idx in range(eqmod.EQ_BANDS):
            column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            column.set_hexpand(True)

            readout = Gtk.Label(label="+0")
            readout.add_css_class("hoco-band-readout")
            column.append(readout)

            scale = Gtk.Scale.new_with_range(Gtk.Orientation.VERTICAL, -12, 12, 1)
            scale.set_inverted(True)          # +12 dB at the top
            scale.set_draw_value(False)
            scale.set_size_request(20, 108)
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

        return box

    # ------------------------------------------------------------- handlers

    def _on_anc_mode_toggled(self, button: Gtk.ToggleButton, mode: int) -> None:
        if self._syncing or not button.get_active():
            return
        self._client.set_anc_mode(mode)

    def _on_anc_scale(self, scale: Gtk.Scale) -> None:
        if self._syncing:
            return
        target = int(round(scale.get_value()))
        self._anc_pct_label.set_text(f"{self._percent(target)} %")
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
        self._band_labels[idx].set_text(f"{value:+d}")
        if self._syncing:
            return
        # manual edit -> Custom slot
        self._syncing = True
        self._preset_drop.set_selected(len(PRESET_NAMES) - 1)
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
        self._syncing = True
        for scale, label, value in zip(self._band_scales, self._band_labels, gains):
            scale.set_value(int(value))
            label.set_text(f"{int(value):+d}")
        self._syncing = False
        self._curve.set_data(list(gains), self._current_freqs())

    # ---------------------------------------------------------------- sync

    def _sync(self) -> None:
        connected = self._client.connected
        self._stack.set_visible_child_name("controls" if connected else "disconnected")
        if not connected:
            self._title_label.set_text("OpenRCSP")
            self._battery_label.set_text("Not connected")
            return

        self._syncing = True
        try:
            name = str(self._client.prop("DeviceName", "RCSP Earbuds"))
            self._title_label.set_text(name)
            self._device_model_label.set_text(name)
            battery = int(self._client.prop("Battery", 0) or 0)
            charging = bool(self._client.prop("Charging", False))
            l_pct = int(self._client.prop("LeftBattery", 0) or 0)
            l_chg = bool(self._client.prop("LeftCharging", False))
            r_pct = int(self._client.prop("RightBattery", 0) or 0)
            r_chg = bool(self._client.prop("RightCharging", False))
            c_pct = int(self._client.prop("CaseBattery", 0) or 0)
            c_chg = bool(self._client.prop("CaseCharging", False))

            if l_pct > 0 or r_pct > 0:
                parts = []
                if l_pct > 0 or l_chg:
                    parts.append(f"L {l_pct}%{' ⚡' if l_chg else ''}")
                if r_pct > 0 or r_chg:
                    parts.append(f"R {r_pct}%{' ⚡' if r_chg else ''}")
                if c_pct > 0 or c_chg:
                    parts.append(f"Case {c_pct}%{' ⚡' if c_chg else ''}")
                self._battery_label.set_text(" · ".join(parts))
                self._left_bar.set_value(float(l_pct))
                self._left_badge["label"].set_text(f"L {l_pct}%{' ⚡' if l_chg else ''}")
                self._right_bar.set_value(float(r_pct))
                self._right_badge["label"].set_text(f"R {r_pct}%{' ⚡' if r_chg else ''}")
            else:
                self._battery_label.set_text(f"{battery}%{' ⚡' if charging else ''}")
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
            mode_name = dict(ANC_MODES).get(mode, "Off")
            preset_name = PRESET_NAMES[preset] if 0 <= preset < len(PRESET_NAMES) else "Custom"
            self._device_status_label.set_text(
                f"{mode_name}{f' {self._percent(level)}%' if anc_max > 0 and mode != 0 else ''}"
                f" · EQ: {preset_name} · Vol: {vol}"
            )

            button = self._anc_buttons.get(mode)
            if button is not None:
                button.set_active(True)

            self._anc_scale.set_range(0, max(anc_max, 1))
            self._anc_scale.set_value(min(level, max(anc_max, 1)))
            self._anc_scale.set_sensitive(anc_max > 0 and mode != 0)
            self._anc_pct_label.set_text(f"{self._percent(level)} %")

            freqs = list(self._client.prop("EqFreqs", []) or eqmod.DEFAULT_FREQS)
            gains = list(self._client.prop("EqGains", []) or [0] * eqmod.EQ_BANDS)
            preset = int(self._client.prop("EqPreset", 0) or 0)

            if 0 < preset < len(PRESET_NAMES) - 1 and all(int(g) == 0 for g in gains):
                gains = eqmod.preset_gains(preset)

            self._apply_gains(gains[: eqmod.EQ_BANDS])
            self._curve.set_data(gains, freqs)
            for label, hz in zip(self._band_freq_labels, freqs):
                label.set_text(_fmt_freq(hz))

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
        print(f"smoke: title={w._title_label.get_text()!r} battery={w._battery_label.get_text()!r}")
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
