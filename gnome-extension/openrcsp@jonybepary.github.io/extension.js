// OpenRCSP — Full-width Quick Settings ANC slider + launcher for the GTK4 companion app.
//
// GNOME Shell 45–49, ESM only. All Bluetooth/RCSP work lives in the
// `openrcsp-daemon` session D-Bus daemon (io.github.jonybepary.OpenRCSP); this file is a thin proxy.

import GObject from 'gi://GObject';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';
import * as QuickSettings from 'resource:///org/gnome/shell/ui/quickSettings.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

import {BUS_NAME, OBJ_PATH, OpenRcspProxy, getProp} from './dbus.js';

const ANC_MODES = [
    {id: 0, label: 'Off'},
    {id: 1, label: 'Noise Cancellation'},
    {id: 2, label: 'Transparency'},
];

const EQ_PRESETS = [
    'Default', 'Classic', 'Pop', 'Rock', 'Jazz',
    'Country', 'Nandiao', 'Gudian', 'Dianziyue', 'Custom',
];

const DEBOUNCE_MS = 600;
const MIN_WRITE_INTERVAL_MS = 1200;
const APP_DESKTOP_ID = 'io.github.jonybepary.OpenRCSP.desktop';

function clamp01(value) {
    return Math.min(1, Math.max(0, value));
}

function stateForValue(value, ancMax) {
    const v = clamp01(value);
    if (v <= 0.02)
        return {mode: 0, level: 0};
    if (v <= 0.5) {
        const ratio = v / 0.5;
        return {mode: 2, level: ancMax > 0 ? Math.round(ratio * ancMax) : 0};
    }
    const ratio = (v - 0.5) / 0.5;
    return {mode: 1, level: ancMax > 0 ? Math.round(ratio * ancMax) : 0};
}

function valueForState(mode, ancLevel, ancMax) {
    if (mode === 0)
        return 0.0;
    const ratio = ancMax > 0 ? clamp01(ancLevel / ancMax) : 1.0;
    if (mode === 2)
        return Math.max(0.05, 0.5 * ratio);
    if (mode === 1)
        return Math.max(0.52, 0.5 + 0.5 * ratio);
    return 0.0;
}

const OpenRcspSlider = GObject.registerClass(
class OpenRcspSlider extends QuickSettings.QuickSlider {
    constructor(proxy, extPath) {
        const iconFor = file => Gio.FileIcon.new(
            Gio.File.new_for_path(`${extPath}/icons/${file}`)
        );
        const modeIcons = new Map([
            [0, iconFor('anc-off-symbolic.svg')],
            [1, iconFor('anc-on-symbolic.svg')],
            [2, iconFor('anc-transparency-symbolic.svg')],
        ]);

        super({
            gicon: modeIcons.get(0),
            menuEnabled: true,
        });

        this._modeIcons = modeIcons;
        this._proxy = proxy;
        this._ancItems = new Map();
        this._debounceId = 0;
        this._cooldownId = 0;
        this._syncing = false;
        this._inFlight = false;
        this._pendingTarget = null;
        this._lastWriteMs = 0;

        this.slider.accessible_name = 'Noise Control';

        this.connectObject('icon-clicked', () => {
            if (!getProp(this._proxy, 'Connected', false))
                return;
            const ancMax = Number(getProp(this._proxy, 'AncMax', 0));
            if (ancMax < 2)
                return;
            const mode = Number(getProp(this._proxy, 'AncMode', 0));
            this._sendAnc(mode === 0 ? 1 : 0, mode === 0 ? ancMax : 0);
        }, this);

        this._buildMenu();

        this.slider.connectObject(
            'notify::value', () => this._onSliderChanged(),
            'drag-end', () => this._commitSliderValue(),
            this
        );
        this._proxy.connectObject('g-properties-changed', () => this._sync(), this);
        this._sync();
    }

    // ------------------------------------------------------------------ menu

    _buildMenu() {
        this.menu.setHeader(this._modeIcons.get(0), 'OpenRCSP', 'Disconnected');

        for (const {id, label} of ANC_MODES) {
            const item = new PopupMenu.PopupMenuItem(label);
            item.connectObject('activate', () => {
                const ancMax = Number(getProp(this._proxy, 'AncMax', 0));
                if (ancMax < 2)
                    return;
                this._sendAnc(id, id === 0 ? 0 : ancMax);
            }, this);
            this.menu.addMenuItem(item);
            this._ancItems.set(id, item);
        }

        this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        this._nowPlayingItem = new PopupMenu.PopupMenuItem('Nothing playing');
        this._nowPlayingItem.setSensitive(false);
        this._nowPlayingItem.visible = false;
        this.menu.addMenuItem(this._nowPlayingItem);

        this._lightItem = new PopupMenu.PopupSwitchMenuItem('Light', false);
        this._lightItem.connectObject('toggled', (_item, state) => {
            if (!this._syncing)
                this._call('SetLightEnabled', state);
        }, this);
        this._lightItem.visible = false;
        this.menu.addMenuItem(this._lightItem);

        this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        this._openItem = new PopupMenu.PopupMenuItem('Open Equalizer & Controls…');
        this._openItem.connectObject('activate', () => this._openApp(), this);
        this.menu.addMenuItem(this._openItem);
    }

    // --------------------------------------------------------------- helpers

    _openApp() {
        try {
            const info = Gio.DesktopAppInfo.new(APP_DESKTOP_ID);
            if (info !== null) {
                info.launch([], null);
                return;
            }
        } catch (e) {
            console.debug(`[openrcsp] desktop launch failed: ${e.message}`);
        }
        try {
            Gio.Subprocess.new(['openrcsp-gui'], Gio.SubprocessFlags.NONE);
        } catch (e) {
            console.error(`[openrcsp] cannot launch openrcsp-gui: ${e.message}`);
        }
    }

    _call(method, ...args) {
        if (!getProp(this._proxy, 'Connected', false))
            return;
        const fn = this._proxy[`${method}Remote`];
        if (typeof fn !== 'function') {
            console.error(`[openrcsp] proxy missing ${method}Remote()`);
            return;
        }
        try {
            fn.call(this._proxy, ...args, (_result, error) => {
                if (error)
                    console.error(`[openrcsp] ${method} failed: ${error.message}`);
            });
        } catch (e) {
            console.error(`[openrcsp] ${method} threw: ${e.message}`);
        }
    }

    _schedulePendingWrite(delayMs) {
        if (this._cooldownId)
            GLib.Source.remove(this._cooldownId);
        this._cooldownId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, delayMs, () => {
            this._cooldownId = 0;
            const next = this._pendingTarget;
            this._pendingTarget = null;
            if (next && getProp(this._proxy, 'Connected', false))
                this._sendAnc(next.mode, next.level);
            return GLib.SOURCE_REMOVE;
        });
    }

    _sendAnc(mode, level) {
        if (!getProp(this._proxy, 'Connected', false)) {
            this._pendingTarget = null;
            return;
        }
        const ancMax = Number(getProp(this._proxy, 'AncMax', 0));
        if (ancMax < 2) {
            this._pendingTarget = null;
            return;
        }
        if (this._inFlight) {
            this._pendingTarget = {mode, level};
            return;
        }

        const nowMs = GLib.get_monotonic_time() / 1000;
        const elapsed = nowMs - this._lastWriteMs;
        if (this._lastWriteMs > 0 && elapsed < MIN_WRITE_INTERVAL_MS) {
            this._pendingTarget = {mode, level};
            this._schedulePendingWrite(Math.ceil(MIN_WRITE_INTERVAL_MS - elapsed));
            return;
        }

        const fn = mode === 0 ? this._proxy.SetAncModeRemote : this._proxy.SetAncRemote;
        if (typeof fn !== 'function') {
            console.error(`[openrcsp] proxy missing ${mode === 0 ? 'SetAncModeRemote' : 'SetAncRemote'}()`);
            return;
        }
        this._inFlight = true;
        this._lastWriteMs = nowMs;
        const args = mode === 0 ? [0] : [mode, level];
        fn.call(this._proxy, ...args, (_result, error) => {
            this._inFlight = false;
            this._lastWriteMs = GLib.get_monotonic_time() / 1000;
            if (error) {
                // Never retry-storm on failure or disconnect.
                this._pendingTarget = null;
                console.error(`[openrcsp] SetAnc failed: ${error.message}`);
                return;
            }
            if (this._pendingTarget !== null && getProp(this._proxy, 'Connected', false)) {
                this._schedulePendingWrite(MIN_WRITE_INTERVAL_MS);
            } else {
                this._pendingTarget = null;
            }
        });
    }

    _commitSliderValue() {
        if (this._debounceId) {
            GLib.Source.remove(this._debounceId);
            this._debounceId = 0;
        }
        if (!getProp(this._proxy, 'Connected', false))
            return;

        const ancMax = Number(getProp(this._proxy, 'AncMax', 0));
        if (ancMax < 2)
            return;
        const {mode, level} = stateForValue(this.slider.value, ancMax);
        this._syncing = true;
        if (mode === 0)
            this.slider.value = 0.0;
        this._icon.gicon = this._modeIcons.get(mode) ?? this._modeIcons.get(0);
        this._syncing = false;

        const currentMode = Number(getProp(this._proxy, 'AncMode', 0));
        const currentLevel = Number(getProp(this._proxy, 'AncLevel', 0));
        if (mode !== currentMode || (mode !== 0 && level !== currentLevel))
            this._sendAnc(mode, level);
    }

    _onSliderChanged() {
        if (this._syncing)
            return;
        const ancMax = Number(getProp(this._proxy, 'AncMax', 0));
        // Preview the mode icon while dragging; never flood RFCOMM mid-drag.
        const {mode} = stateForValue(this.slider.value, ancMax);
        this._icon.gicon = this._modeIcons.get(mode) ?? this._modeIcons.get(0);

        if (this.slider._dragging)
            return;

        if (this._debounceId)
            GLib.Source.remove(this._debounceId);
        this._debounceId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, DEBOUNCE_MS, () => {
            this._debounceId = 0;
            this._commitSliderValue();
            return GLib.SOURCE_REMOVE;
        });
    }

    // ------------------------------------------------------------------ sync

    _sync() {
        this._syncing = true;

        const connected = Boolean(getProp(this._proxy, 'Connected', false));
        this.visible = connected;
        if (!connected) {
            const offIcon = this._modeIcons.get(0);
            this._icon.gicon = offIcon;
            this.menu.setHeader(offIcon, 'OpenRCSP', 'Disconnected');
            this.slider.value = 0;
            this.slider.reactive = false;
            this._syncing = false;
            return;
        }

        const name = getProp(this._proxy, 'DeviceName', 'RCSP Earbuds');
        const battery = Number(getProp(this._proxy, 'Battery', 0));
        const charging = Boolean(getProp(this._proxy, 'Charging', false));
        const lPct = Number(getProp(this._proxy, 'LeftBattery', 0));
        const lChg = Boolean(getProp(this._proxy, 'LeftCharging', false));
        const rPct = Number(getProp(this._proxy, 'RightBattery', 0));
        const rChg = Boolean(getProp(this._proxy, 'RightCharging', false));
        const cPct = Number(getProp(this._proxy, 'CaseBattery', 0));
        const cChg = Boolean(getProp(this._proxy, 'CaseCharging', false));
        const mode = Number(getProp(this._proxy, 'AncMode', 0));
        const ancMax = Number(getProp(this._proxy, 'AncMax', 0));
        const ancLevel = Number(getProp(this._proxy, 'AncLevel', 0));
        const eqPreset = Number(getProp(this._proxy, 'EqPreset', 0));

        const modeLabel = ANC_MODES.find(m => m.id === mode)?.label ?? 'Off';
        const pct = ancMax > 0 ? Math.round(Math.min(1, Math.max(0, ancLevel / ancMax)) * 100) : 0;
        const modeIcon = this._modeIcons.get(mode) ?? this._modeIcons.get(0);

        let batteryText;
        if (lPct > 0 || rPct > 0) {
            const parts = [];
            if (lPct > 0 || lChg)
                parts.push(`L ${lPct}%${lChg ? '⚡' : ''}`);
            if (rPct > 0 || rChg)
                parts.push(`R ${rPct}%${rChg ? '⚡' : ''}`);
            if (cPct > 0 || cChg)
                parts.push(`Case ${cPct}%${cChg ? '⚡' : ''}`);
            batteryText = parts.join(' · ');
        } else {
            batteryText = `${battery}%${charging ? ' ⚡' : ''}`;
        }

        this._icon.gicon = modeIcon;
        this.menu.setHeader(
            modeIcon,
            name,
            `${modeLabel}${mode !== 0 ? ` ${pct}%` : ''} · ${batteryText} · EQ: ${EQ_PRESETS[eqPreset] ?? 'Custom'}`
        );

        const ancReady = ancMax >= 2;
        this.slider.reactive = ancReady;
        this.slider.can_focus = ancReady;
        this.slider.opacity = ancReady ? 255 : 140;
        if (!this.slider._dragging)
            this.slider.value = valueForState(mode, ancLevel, ancMax);

        for (const [id, item] of this._ancItems) {
            item.setOrnament(id === mode
                ? PopupMenu.Ornament.DOT
                : PopupMenu.Ornament.NONE);
        }

        const title = String(getProp(this._proxy, 'MusicTitle', '') ?? '');
        const artist = String(getProp(this._proxy, 'MusicArtist', '') ?? '');
        const playing = Boolean(getProp(this._proxy, 'MusicPlaying', false));
        if (title) {
            this._nowPlayingItem.label.text =
                `${playing ? '▶' : '❙❙'} ${artist ? `${artist} – ` : ''}${title}`;
            this._nowPlayingItem.visible = true;
        } else {
            this._nowPlayingItem.visible = false;
        }

        const lightText = String(getProp(this._proxy, 'LightState', '') ?? '');
        const lightOn = lightText.startsWith('state=on') || lightText.startsWith('state=setting');
        this._lightItem.visible = lightText.length > 0;
        this._lightItem.setToggleState(lightOn);

        this._syncing = false;
    }

    // --------------------------------------------------------------- cleanup

    destroy() {
        if (this._debounceId) {
            GLib.Source.remove(this._debounceId);
            this._debounceId = 0;
        }
        if (this._cooldownId) {
            GLib.Source.remove(this._cooldownId);
            this._cooldownId = 0;
        }
        this._pendingTarget = null;
        this._proxy.disconnectObject(this);
        this._ancItems.clear();
        super.destroy();
    }
});

const OpenRcspIndicator = GObject.registerClass(
class OpenRcspIndicator extends QuickSettings.SystemIndicator {
    constructor(proxy, extPath) {
        super();
        this._slider = new OpenRcspSlider(proxy, extPath);
        this.quickSettingsItems.push(this._slider);
    }

    destroy() {
        for (const item of this.quickSettingsItems)
            item.destroy();
        super.destroy();
    }
});

export default class OpenRcspExtension extends Extension {
    enable() {
        this._proxy = new OpenRcspProxy(
            Gio.DBus.session,
            BUS_NAME,
            OBJ_PATH,
            (proxy, error) => {
                if (error) {
                    console.error(`[openrcsp] cannot reach ${BUS_NAME}: ${error.message}`);
                    return;
                }
                this._indicator?._slider?._sync();
            },
            null,
            Gio.DBusProxyFlags.NONE
        );
        this._indicator = new OpenRcspIndicator(this._proxy, this.path);

        const qs = Main.panel.statusArea.quickSettings;
        // Span 2 columns (full width) and keep directly beneath the system sliders.
        qs.addExternalIndicator(this._indicator, 2);

        this._grid = qs.menu?._grid ?? null;
        this._qsMenu = qs.menu ?? null;
        this._placing = false;
        this._placeSlider();

        if (this._grid)
            this._grid.connectObject('child-added', () => this._placeSlider(), this);
        if (this._qsMenu) {
            this._qsMenu.connectObject('open-state-changed', (_m, isOpen) => {
                if (isOpen)
                    this._placeSlider();
            }, this);
        }
    }

    _placeSlider() {
        if (this._placing)
            return;
        const qs = Main.panel.statusArea.quickSettings;
        const grid = this._grid;
        const slider = this._indicator?._slider;
        if (!grid || !slider || slider.get_parent() !== grid)
            return;

        this._placing = true;
        try {
            const anchor = qs._brightness?.quickSettingsItems?.at(-1)
                ?? qs._volumeInput?.quickSettingsItems?.at(-1)
                ?? qs._volumeOutput?.quickSettingsItems?.at(-1);
            if (anchor && anchor.get_parent() === grid) {
                if (slider.get_previous_sibling() !== anchor) {
                    grid.set_child_above_sibling(slider, anchor);
                    grid.queue_relayout();
                }
            } else {
                const firstToggle = grid.get_children().find(
                    c => c !== slider && c instanceof QuickSettings.QuickToggle
                );
                if (firstToggle && slider.get_next_sibling() !== firstToggle) {
                    grid.set_child_below_sibling(slider, firstToggle);
                    grid.queue_relayout();
                }
            }
        } finally {
            this._placing = false;
        }
    }

    disable() {
        this._grid?.disconnectObject(this);
        this._qsMenu?.disconnectObject(this);
        this._grid = null;
        this._qsMenu = null;
        this._indicator?.destroy();
        this._indicator = null;
        this._proxy = null;
    }
}
