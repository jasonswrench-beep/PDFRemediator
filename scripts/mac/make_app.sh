#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Builds PDF Remediator for Apple-silicon Macs: the runtime (scripts/mac/build-runtime.py), the program window
# (scripts/mac-launcher), the .app around them and, when signed, a .dmg. Runs on a Mac (the GitHub Mac in .github/workflows/mac.yml).
# There is no Tauri here to do the bundling and signing, so this does it.
#
#   scripts/mac/make_app.sh            every program file signed only "ad hoc" (which every Apple-silicon program needs), no .dmg
#   scripts/mac/make_app.sh --sign     every program file signed with the hardened runtime and a timestamp, the app notarized by
#                                      Apple and stapled; then a .dmg, also signed, notarized and stapled. Needs, in the environment:
#                                        APPLE_SIGNING_IDENTITY  "Developer ID Application: Name (TEAMID)", in an unlocked keychain
#                                        APPLE_TEAM_ID, APPLE_ID, APPLE_PASSWORD (an app-specific password)
#
# PDFR_MAC_RUNTIME names an already built runtime folder to use; without it the runtime is built into build/mac/runtime (or that
# folder is reused if it exists). The app is built from the committed source (git archive HEAD), never from uncommitted changes.
# The results go in build/mac/: "PDF Remediator.app" and, when signed, PDF-Remediator.dmg.
set -euo pipefail

SIGN=no
[ "${1:-}" = "--sign" ] && SIGN=yes

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
TARGET=aarch64-apple-darwin
NAME="PDF Remediator"
OUT="$ROOT/build/mac"
APP="$OUT/$NAME.app"
DMG="$OUT/PDF-Remediator.dmg"
MINIMUM_MACOS="$(tr -d ' \r\n' < scripts/mac/minimum-macos.txt)"
VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml | head -1)"
RELEASE="$(sed -n 's/^RELEASE = "\(.*\)"/\1/p' scripts/package-windows.py | head -1)"
[ -n "$VERSION" ] && [ -n "$RELEASE" ] || { echo "No version found in pyproject.toml or scripts/package-windows.py." >&2; exit 1; }
COMMIT="$(git rev-parse HEAD)"
RUNTIME="${PDFR_MAC_RUNTIME:-$OUT/runtime}"
SCRIPTS="$ROOT/scripts/mac"

echo "Building $NAME $RELEASE for $TARGET (macOS $MINIMUM_MACOS or later) from $COMMIT."
if [ ! -d "$RUNTIME" ]; then
  python3 scripts/mac/build-runtime.py "$RUNTIME"
fi

# 1. The program window. The folders of the building computer are kept out of the program, as on Windows.
export MACOSX_DEPLOYMENT_TARGET="$MINIMUM_MACOS"
(
  cd scripts/mac-launcher
  RUSTFLAGS="${RUSTFLAGS:-} --remap-path-prefix=$ROOT=/pdf-remediator --remap-path-prefix=$HOME=/home" \
    cargo build --release --locked --target "$TARGET"
)

# 2. The app: the window in Contents/MacOS; the program, its runtime and its settings in Contents/Resources/app.
rm -rf "$APP" "$OUT/dmg" "$DMG"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/app"
A="$APP/Contents/Resources/app"
cp "scripts/mac-launcher/target/$TARGET/release/pdf-remediator" "$APP/Contents/MacOS/pdf-remediator"
sed -e "s/@VERSION@/$VERSION/g" -e "s/@MINIMUM_MACOS@/$MINIMUM_MACOS/g" "$SCRIPTS/Info.plist" > "$APP/Contents/Info.plist"
plutil -lint "$APP/Contents/Info.plist"
printf 'APPL????' > "$APP/Contents/PkgInfo"
ditto "$RUNTIME" "$A/runtime"
git archive --format=tar HEAD src/pdf_remediator | tar -x -C "$A"
cp "$SCRIPTS/launch_portable.py" "$SCRIPTS/local-runtime.toml" "$A/"
mkdir -p "$A/NOTICES"
cp LICENSE NOTICE THIRD-PARTY-NOTICES.md "$A/NOTICES/"
cp -R third-party/licenses "$A/NOTICES/licenses"

# Python's compiled files are made now, so that Python never needs to write any inside the signed app (it also runs with -B).
# unchecked-hash: the files are used as they are, whatever the dates of the sources, which never change inside a signed app.
"$A/runtime/python/bin/python3" -I -B -m compileall -q -j 0 --invalidation-mode unchecked-hash \
  "$A/runtime/python/lib/python3.14" "$A/src"

# The icon, from the PNG sizes in the program's .ico (16 to 256 pixels) and, for 512 and 1024, the SVG drawn by Quick Look.
ICONSET="$OUT/AppIcon.iconset"
rm -rf "$ICONSET"
mkdir -p "$ICONSET"
python3 - "$ROOT/src/pdf_remediator/web_assets/PDFRemediator.ico" "$ICONSET" <<'PY'
import struct, sys
from pathlib import Path
data = Path(sys.argv[1]).read_bytes()
count = struct.unpack("<HHH", data[:6])[2]
sizes = {}
for index in range(count):
    width, _, _, _, _, _, size, offset = struct.unpack("<BBBBHHII", data[6 + 16 * index:22 + 16 * index])
    if data[offset:offset + 4] == b"\x89PNG":
        sizes[width or 256] = data[offset:offset + size]
names = {16: ["icon_16x16.png"], 32: ["icon_16x16@2x.png", "icon_32x32.png"], 64: ["icon_32x32@2x.png"],
         128: ["icon_128x128.png"], 256: ["icon_128x128@2x.png", "icon_256x256.png"]}
for pixels, files in names.items():
    for name in files:
        (Path(sys.argv[2]) / name).write_bytes(sizes[pixels])
PY
LOOK="$OUT/icon-render"
rm -rf "$LOOK" && mkdir -p "$LOOK"
if qlmanage -t -s 1024 -o "$LOOK" "$ROOT/src/pdf_remediator/web_assets/PDFRemediator.svg" >/dev/null 2>&1 && [ -s "$LOOK/PDFRemediator.svg.png" ]; then
  sips -z 1024 1024 "$LOOK/PDFRemediator.svg.png" --out "$ICONSET/icon_512x512@2x.png" >/dev/null
  sips -z 512 512 "$LOOK/PDFRemediator.svg.png" --out "$ICONSET/icon_512x512.png" >/dev/null
  cp "$ICONSET/icon_512x512.png" "$ICONSET/icon_256x256@2x.png"
else
  echo "Quick Look could not draw the SVG; the icon stops at 256 pixels."
fi
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/AppIcon.icns"
rm -rf "$ICONSET" "$LOOK"

# Nothing of the building computer's folders may be in the window program (the same check as the Windows release).
if strings "$APP/Contents/MacOS/pdf-remediator" | grep -F -e "$HOME" -e "$ROOT" >/dev/null; then
  echo "The program names a folder of the building computer:" >&2
  strings "$APP/Contents/MacOS/pdf-remediator" | grep -F -e "$HOME" -e "$ROOT" | head -5 >&2
  exit 1
fi

# 3. Every program and library inside, signed one by one before the app itself (never with --deep). Signed builds use the hardened
# runtime and a timestamp; the Java programs get Entitlements-java.plist (just-in-time compiling), nothing else gets any.
if [ "$SIGN" = yes ]; then
  : "${APPLE_SIGNING_IDENTITY:?APPLE_SIGNING_IDENTITY is needed to sign}"
  : "${APPLE_TEAM_ID:?APPLE_TEAM_ID is needed to notarize}"
  : "${APPLE_ID:?APPLE_ID is needed to notarize}"
  : "${APPLE_PASSWORD:?APPLE_PASSWORD is needed to notarize}"
fi
LIST="$OUT/macho-files.txt"
python3 "$SCRIPTS/macho.py" "$APP/Contents/Resources" > "$LIST"
echo "$(wc -l < "$LIST" | tr -d ' ') program and library files to sign inside the app."
export SIGN SCRIPTS
sign_one() {
  local file="$1" entitlements=()
  case "$file" in
    */runtime/java/bin/*|*/runtime/java/lib/jspawnhelper) entitlements=(--entitlements "$SCRIPTS/Entitlements-java.plist") ;;
  esac
  if [ "$SIGN" = yes ]; then
    codesign --force --options runtime --timestamp "${entitlements[@]}" -s "$APPLE_SIGNING_IDENTITY" "$file"
  else
    codesign --force "${entitlements[@]}" -s - "$file"
  fi
}
export -f sign_one
tr '\n' '\0' < "$LIST" | xargs -0 -n 1 -P 6 bash -c 'sign_one "$0"'
# Each must now carry a valid signature (and, signed, the hardened runtime and a timestamp).
while IFS= read -r file; do
  codesign --verify --strict "$file" || { echo "Not validly signed: $file" >&2; exit 1; }
  if [ "$SIGN" = yes ]; then
    details="$(codesign -dv --verbose=2 "$file" 2>&1)"
    grep -q 'flags=.*runtime' <<<"$details" || { echo "No hardened runtime: $file" >&2; exit 1; }
    grep -q '^Timestamp=' <<<"$details" || { echo "No timestamp: $file" >&2; exit 1; }
  fi
done < "$LIST"

# 4. The manifest: every file of the program with its SHA-256, after signing (the signatures are part of the files), before the app's
# own seal. The Check for updates button reads the release from it.
python3 - "$A" "$RELEASE" "$VERSION" "$COMMIT" "$MINIMUM_MACOS" <<'PY'
import hashlib, json, os, sys
from pathlib import Path
root, release, version, commit, minimum = Path(sys.argv[1]), *sys.argv[2:]
files = {}
for path in sorted(root.rglob("*")):
    relative = path.relative_to(root).as_posix()
    if path.is_symlink():
        files[relative] = "link:" + os.readlink(path)
    elif path.is_file():
        files[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
manifest = {"schema": "mac-internal-package-1", "product": "PDF Remediator", "release": release, "release_status": "internal-unqualified",
            "redistribution_cleared": False, "version": version, "architecture": "arm64", "minimum_macos": minimum,
            "source_commit": commit, "ai_enabled": False, "ocr_enabled": True, "files": files}
(root / "package-manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
print(f"Manifest: {len(files)} files.")
PY

# 5. The app itself.
if [ "$SIGN" = no ]; then
  codesign --force -s - "$APP"
  codesign --verify --deep --strict "$APP"
  echo "Built (unsigned): $APP"
  exit 0
fi

notarize() {
  # Sends one file to Apple's notary service and waits. On a refusal, Apple's log says why.
  local file="$1" result id
  result="$(xcrun notarytool submit "$file" --apple-id "$APPLE_ID" --password "$APPLE_PASSWORD" --team-id "$APPLE_TEAM_ID" --wait --output-format json)"
  echo "$result"
  id="$(printf '%s' "$result" | sed -n 's/.*"id" *: *"\([^"]*\)".*/\1/p' | head -1)"
  if ! printf '%s' "$result" | grep -q '"status" *: *"Accepted"'; then
    [ -n "$id" ] && xcrun notarytool log "$id" --apple-id "$APPLE_ID" --password "$APPLE_PASSWORD" --team-id "$APPLE_TEAM_ID" || true
    echo "Apple's notary service did not accept $(basename "$file")." >&2
    exit 1
  fi
  # Accepted can still come with warnings; show them.
  [ -n "$id" ] && xcrun notarytool log "$id" --apple-id "$APPLE_ID" --password "$APPLE_PASSWORD" --team-id "$APPLE_TEAM_ID" || true
}

codesign --force --options runtime --timestamp --entitlements "$SCRIPTS/Entitlements-app.plist" -s "$APPLE_SIGNING_IDENTITY" "$APP"
codesign --verify --deep --strict --verbose=2 "$APP"
ZIP="$OUT/app-for-notary.zip"
ditto -c -k --keepParent "$APP" "$ZIP"
notarize "$ZIP"
rm -f "$ZIP"
xcrun stapler staple "$APP"

# 6. The .dmg around the stapled app, with a link to Applications to drag it to; signed, notarized and stapled too.
STAGE="$OUT/dmg"
mkdir -p "$STAGE"
ditto "$APP" "$STAGE/$NAME.app"
ln -s /Applications "$STAGE/Applications"
hdiutil create -volname "$NAME" -srcfolder "$STAGE" -ov -format UDZO "$DMG"
rm -rf "$STAGE"
codesign --force --timestamp -s "$APPLE_SIGNING_IDENTITY" "$DMG"
notarize "$DMG"
xcrun stapler staple "$DMG"
echo "Built, signed and notarized: $DMG"
