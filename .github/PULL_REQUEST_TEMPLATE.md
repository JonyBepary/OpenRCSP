## Summary
<!-- Briefly describe what this PR changes and why. -->

## PR Type
- [ ] New Device / Chipset
- [ ] New Platform / Desktop UI
- [ ] Bug Fix
- [ ] Protocol / SDK (should land in `OpenRCSP-SDK` first)
- [ ] Docs / Packaging

## Hardware Tested
- [ ] `--simulate` only (no hardware)
- [ ] Real device tested (model + chipset: `...`)

## Guardrail Checklist
- [ ] Followed [AGENTS.md](../../AGENTS.md) boundaries, D-Bus contract, and EGO compliance
- [ ] Unit tests pass (`sdk/openrcsp_sdk/tests` and `openrcsp/tests`)
- [ ] GNOME extension passes `node --check` and `./scripts/pack-extension.sh` (if modified)
- [ ] Shell scripts pass `bash -n install.sh scripts/*.sh` and `shellcheck -x install.sh scripts/*.sh` (if modified)
- [ ] GTK4 UI passes `--smoke` against `--simulate` (if modified)
- [ ] No personal MAC addresses, `.btsnoop` traces, or vendor binaries included
