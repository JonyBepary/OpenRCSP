// D-Bus proxy for the OpenRCSP session daemon (io.github.jonybepary.OpenRCSP).
import Gio from 'gi://Gio';

export const BUS_NAME = 'io.github.jonybepary.OpenRCSP';
export const OBJ_PATH = '/io/github/jonybepary/OpenRCSP';
export const IFACE_NAME = 'io.github.jonybepary.OpenRCSP';

const DBUS_XML = `
<node>
  <interface name="io.github.jonybepary.OpenRCSP">
    <property name="Connected"  type="b" access="read"/>
    <property name="DeviceName" type="s" access="read"/>
    <property name="Battery"       type="y" access="read"/>
    <property name="Charging"      type="b" access="read"/>
    <property name="LeftBattery"   type="y" access="read"/>
    <property name="LeftCharging"  type="b" access="read"/>
    <property name="RightBattery"  type="y" access="read"/>
    <property name="RightCharging" type="b" access="read"/>
    <property name="CaseBattery"   type="y" access="read"/>
    <property name="CaseCharging"  type="b" access="read"/>
    <property name="AncMode"    type="y" access="read"/>
    <property name="AncLevel"   type="q" access="read"/>
    <property name="AncMax"     type="q" access="read"/>
    <property name="EqPreset"   type="y" access="read"/>
    <property name="Volume"     type="y" access="read"/>
    <method name="SetAnc"><arg name="mode" type="y" direction="in"/><arg name="level" type="q" direction="in"/></method>
    <method name="SetAncMode"><arg name="mode" type="y" direction="in"/></method>
    <method name="SetAncLevel"><arg name="level" type="q" direction="in"/></method>
    <method name="SetEqPreset"><arg name="preset" type="y" direction="in"/></method>
    <method name="SetEqGains"><arg name="gains" type="an" direction="in"/></method>
    <method name="SetVolume"><arg name="value" type="y" direction="in"/></method>
    <method name="GetFeatures"><arg name="json" type="s" direction="out"/></method>
    <method name="SetHighBass">
      <arg name="arg1" type="i" direction="in"/>
      <arg name="arg2" type="i" direction="in"/>
    </method>
    <method name="SetLightEnabled"><arg name="on" type="b" direction="in"/></method>
    <method name="Refresh"/>
    <method name="Reboot"/>
  </interface>
</node>`;

export const OpenRcspProxy = Gio.DBusProxy.makeProxyWrapper(DBUS_XML);

/**
 * Read a cached D-Bus property defensively.
 *
 * @param {Gio.DBusProxy} proxy proxy created from OpenRcspProxy
 * @param {string} name D-Bus property name (e.g. 'Battery')
 * @param {*} fallback value when the property is absent
 * @returns {*} unwrapped property value
 */
export function getProp(proxy, name, fallback = null) {
    let variant = null;
    try {
        variant = proxy.get_cached_property(name);
    } catch (e) {
        variant = null;
    }
    if (variant === null)
        return fallback;
    try {
        return variant.deepUnpack();
    } catch (e) {
        return fallback;
    }
}
