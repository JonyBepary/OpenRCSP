// OpenRCSP — Quick Settings menu toggle + launcher for the GTK4 companion app.
//
// GNOME Shell 45–49, ESM only. All Bluetooth/RCSP work lives in the
// `openrcsp-daemon` session D-Bus daemon (io.github.jonybepary.OpenRCSP); this file is a thin proxy.

import GObject from 'gi://GObject';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import St from 'gi://St';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';
import * as QuickSettings from 'resource:///org/gnome/shell/ui/quickSettings.js';
import * as Slider from 'resource:///org/gnome/shell/ui/slider.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

import {BUS_NAME, OBJ_PATH, OpenRcspProxy, getProp} from './dbus.js';

const ANC_MODES = [
    {id: 0, label: 'Off', shortLabel: 'Off'},
    {id: 1, label: 'Noise Cancellation', shortLabel: 'ANC'},
    {id: 2, label: 'Transparency', shortLabel: 'Transp.'},
];

const EQ_PRESETS = [
    'Default', 'Classic', 'Pop', 'Rock', 'Jazz',
    'Country', 'Nandiao', 'Gudian', 'Dianziyue', 'Custom',
];

const DEBOUNCE_MS = 180;
const APP_DESKTOP_ID = 'io.github.jonybepary.OpenRCSP.desktop';

const OpenRcspToggle = GObject.registerClass(
class OpenRcspToggle extends QuickSettings.QuickMenuToggle {
    constructor(proxy) {
        super({
            title: 'Noise Control',
            iconName: 'audio-headphones-symbolic',
            toggleMode: false,
        });

        this._proxy = proxy;
        this._ancItems = new Map();
        this._debounceId = 0;
        this._syncing = false;

        this.connectObject('clicked', () => {
            if (!getProp(this._proxy, 'Connected', false))
                return;
            const mode = Number(getProp(this._proxy, 'AncMode', 0));
            this._call('SetAncMode', mode === 0 ? 1 : 0);
        }, this);

        this._buildMenu();

        this._proxy.connectObject('g-properties-changed', () => this._sync(), this);
        this._sync();
    }

    // ------------------------------------------------------------------ menu

    _buildMenu() {
        this.menu.setHeader('audio-headphones-symbolic', 'OpenRCSP', 'Disconnected');

        for (const {id, label} of ANC_MODES) {
            const item = new PopupMenu.PopupMenuItem(label);
            item.connectObject('activate', () => this._call('SetAncMode', id), this);
            this.menu.addMenuItem(item);
            this._ancItems.set(id, item);
        }

        this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        this._sliderItem = new PopupMenu.PopupBaseMenuItem({activate: false});
        const sliderBox = new St.BoxLayout({
            vertical: false,
            x_expand: true,
            style: 'spacing: 10px;',
        });
        const strengthLabel = new St.Label({
            text: 'Strength',
            y_align: 2, // Clutter.ActorAlign.CENTER
        });
        this._slider = new Slider.Slider(0);
        this._slider.x_expand = true;
        this._slider.connectObject('notify::value', () => this._onSliderChanged(), this);
        this._pctLabel = new St.Label({
            text: '0%',
            y_align: 2,
            style: 'min-width: 3.2em; text-align: right;',
        });
        sliderBox.add_child(strengthLabel);
        sliderBox.add_child(this._slider);
        sliderBox.add_child(this._pctLabel);
        this._sliderItem.add_child(sliderBox);
        this.menu.addMenuItem(this._sliderItem);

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
        const fn = this._proxy[`${method}Remote`];
        if (typeof fn !== 'function') {
            console.error(`[openrcsp] proxy has no ${method}Remote()`);
            return;
        }
        fn.call(this._proxy, ...args, (_result, error) => {
            if (error)
                console.error(`[openrcsp] ${method} failed: ${error.message}`);
        });
    }

    _onSliderChanged() {
        if (this._syncing)
            return;
        const ancMax = Number(getProp(this._proxy, 'AncMax', 0));
        const mode = Number(getProp(this._proxy, 'AncMode', 0));
        if (!ancMax || mode === 0)
            return;

        const target = Math.round(this._slider.value * ancMax);
        const pct = Math.round(this._slider.value * 100);
        this._pctLabel.text = `${pct}%`;

        if (this._debounceId)
            GLib.Source.remove(this._debounceId);
        this._debounceId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, DEBOUNCE_MS, () => {
            this._debounceId = 0;
            this._call('SetAncLevel', target);
            return GLib.SOURCE_REMOVE;
        });
    }

    // ------------------------------------------------------------------ sync

    _sync() {
        this._syncing = true;

        const connected = Boolean(getProp(this._proxy, 'Connected', false));
        this.visible = connected;
        if (!connected) {
            this.checked = false;
            this.subtitle = 'Disconnected';
            this.menu.setHeader('audio-headphones-symbolic', 'OpenRCSP', 'Disconnected');
            this._slider.value = 0;
            this._slider.reactive = false;
            this._pctLabel.text = '0%';
            this._syncing = false;
            return;
        }

        const name = getProp(this._proxy, 'DeviceName', 'RCSP Earbuds');
        const battery = Number(getProp(this._proxy, 'Battery', 0));
        const charging = Boolean(getProp(this._proxy, 'Charging', false));
        const mode = Number(getProp(this._proxy, 'AncMode', 0));
        const ancMax = Number(getProp(this._proxy, 'AncMax', 0));
        const ancLevel = Number(getProp(this._proxy, 'AncLevel', 0));
        const eqPreset = Number(getProp(this._proxy, 'EqPreset', 0));

        const modeInfo = ANC_MODES.find(m => m.id === mode) ?? ANC_MODES[0];
        const pct = ancMax > 0 ? Math.round(Math.min(1, Math.max(0, ancLevel / ancMax)) * 100) : 0;

        this.checked = mode !== 0;
        this.subtitle = mode === 0
            ? `Off · ${battery}%`
            : `${modeInfo.shortLabel} · ${pct}%`;

        this.menu.setHeader(
            'audio-headphones-symbolic',
            name,
            `${modeInfo.label} · ${battery}%${charging ? ' ⚡' : ''} · EQ: ${EQ_PRESETS[eqPreset] ?? 'Custom'}`
        );

        const usable = ancMax > 0 && mode !== 0;
        this._slider.reactive = usable;
        this._slider.can_focus = usable;
        this._sliderItem.sensitive = usable;
        this._slider.value = ancMax > 0 ? Math.min(1, Math.max(0, ancLevel / ancMax)) : 0;
        this._pctLabel.text = `${pct}%`;

        for (const [id, item] of this._ancItems) {
            item.setOrnament(id === mode
                ? PopupMenu.Ornament.DOT
                : PopupMenu.Ornament.NONE);
        }

        this._syncing = false;
    }

    // --------------------------------------------------------------- cleanup

    destroy() {
        if (this._debounceId) {
            GLib.Source.remove(this._debounceId);
            this._debounceId = 0;
        }
        this._proxy.disconnectObject(this);
        this._ancItems.clear();
        super.destroy();
    }
});

const OpenRcspIndicator = GObject.registerClass(
class OpenRcspIndicator extends QuickSettings.SystemIndicator {
    constructor(proxy) {
        super();
        this._toggle = new OpenRcspToggle(proxy);
        this.quickSettingsItems.push(this._toggle);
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
                this._indicator?._toggle?._sync();
            },
            null,
            Gio.DBusProxyFlags.NONE
        );
        this._indicator = new OpenRcspIndicator(this._proxy);
        Main.panel.statusArea.quickSettings.addExternalIndicator(this._indicator);
    }

    disable() {
        this._indicator?.destroy();
        this._indicator = null;
        this._proxy = null;
    }
}
