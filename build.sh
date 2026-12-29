#!/bin/bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"
APP=$(python -c 'from metadata import const; print(const.APP_DESC)')
VERSION=$(python -c 'from metadata import const; print(const.APP_VERSION)')
SRC="$ROOT/artifacts/client/$APP.app"
DST="$ROOT/artifacts/installers"
DMG="$APP-macos-v$VERSION.dmg"
VOL="$APP Installer"
BGP="$ROOT/schematic/resources/images/macos/app_macos_bg.png"

test -d "$SRC"
mkdir -p "$DST"
WORK=$(mktemp -d "$DST/.dmg-XXXXXXXX")
trap 'rm -rf "$WORK"' EXIT
mkdir "$WORK/volume"
ditto "$SRC" "$WORK/volume/$APP.app"
if command -v create-dmg >/dev/null && test -f "$BGP"; then
  create-dmg --volname "$VOL" --window-pos 240 140 --window-size 500 350 \
    --icon-size 100 --background "$BGP" --icon "$APP.app" 125 175 \
    --app-drop-link 375 175 --format UDZO --no-internet-enable \
    "$WORK/$DMG" "$WORK/volume"
else
  ln -s /Applications "$WORK/volume/Applications"
  hdiutil create -quiet -volname "$VOL" -fs HFS+ -format UDZO -srcfolder "$WORK/volume" "$WORK/$DMG"
fi
hdiutil verify -quiet "$WORK/$DMG"
mv -f "$WORK/$DMG" "$DST/$DMG"
printf 'DMG 已生成 %s\n' "$DST/$DMG"
