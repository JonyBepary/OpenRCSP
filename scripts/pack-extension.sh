#!/usr/bin/env bash
# Package the GNOME Shell extension for extensions.gnome.org (EGO) upload.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UUID="openrcsp@jonybepary.github.io"
EXT_SRC="$ROOT/gnome-extension/$UUID"
DIST_DIR="$ROOT/dist"
OUT_ZIP="$DIST_DIR/$UUID.shell-extension.zip"

for req in metadata.json dbus.js extension.js; do
    [ -f "$EXT_SRC/$req" ] || { echo "Missing $EXT_SRC/$req" >&2; exit 1; }
done

# Ensure only pure GJS, metadata.json, and symbolic SVG icons exist in the extension directory.
unexpected="$(find "$EXT_SRC" -maxdepth 3 -type f ! -name 'metadata.json' ! -name '*.js' ! -path "$EXT_SRC/icons/*.svg")"
if [ -n "$unexpected" ]; then
    echo "Unexpected non-GJS files in $EXT_SRC:" >&2
    echo "$unexpected" >&2
    exit 1
fi

python3 - "$EXT_SRC/metadata.json" "$UUID" <<'PY'
import json, sys
meta = json.load(open(sys.argv[1], encoding="utf-8"))
assert meta.get("uuid") == sys.argv[2], f"uuid mismatch: {meta.get('uuid')}"
for field in ("name", "description", "url", "shell-version", "version"):
    assert field in meta, f"missing metadata.json field: {field}"
assert set(["45", "46", "47", "48", "49"]).issubset(set(meta["shell-version"]))
print("metadata.json OK:", meta["uuid"], "shell-version=", meta["shell-version"])
PY

mkdir -p "$DIST_DIR"
rm -f "$OUT_ZIP"
(cd "$EXT_SRC" && zip -q -r "$OUT_ZIP" metadata.json dbus.js extension.js icons)
echo "Packaged: $OUT_ZIP"
unzip -l "$OUT_ZIP"
