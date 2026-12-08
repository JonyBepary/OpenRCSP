# Contributing to OpenRCSP

Thank you for helping grow JieLi RCSP earbud support on Linux!

## Running Local Checks

1. **SDK & App unit tests** (no Bluetooth hardware needed):
   ```bash
   .venv/bin/python -m unittest discover -s sdk/openrcsp_sdk/tests -t sdk -v
   PYTHONPATH=$PWD:$PWD/sdk .venv/bin/python -m unittest discover -s openrcsp/tests -t . -v
   ```

2. **GNOME Shell extension syntax check**:
   ```bash
   node --check gnome-extension/openrcsp@jonybepary.github.io/*.js
   ```

3. **GUI smoke test against the simulated daemon**:
   ```bash
   dbus-run-session -- bash -c '
     PYTHONPATH=$PWD:$PWD/sdk .venv/bin/python -m openrcsp.daemon --simulate --no-bluez --log-level WARNING &
     DPID=$!
     trap "kill $DPID 2>/dev/null || true" EXIT
     sleep 0.8
     PYTHONPATH=$PWD:$PWD/sdk /usr/bin/python3 -m openrcsp.gui --smoke
   '
   ```

4. **AppStream metainfo validation**:
   ```bash
   appstreamcli validate --no-net packaging/flatpak/io.github.jonybepary.OpenRCSP.metainfo.xml
   ```

## Reporting New JieLi Earbud Models

Use the [New Device issue template](.github/ISSUE_TEMPLATE/new-device.yml) and include `bluetoothctl info <MAC>` (feel free to mask your MAC address) plus `openrcsp info <MAC> --raw`.
