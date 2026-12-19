#!/usr/bin/env bash
# Build the 3D Model Anything capture app for iPhone and iPad (one universal app) and get it
# onto your own devices. Runs on a Mac with Xcode and XcodeGen (brew install xcodegen).
#
#   apps/house-capture/scripts/build-ios.sh unsigned          # compile check + unsigned IPA (no Apple account)
#   apps/house-capture/scripts/build-ios.sh archive           # signed .xcarchive with your team
#   apps/house-capture/scripts/build-ios.sh ipa               # archive + export a signed IPA for your registered devices
#   apps/house-capture/scripts/build-ios.sh install [device]  # archive + install on a connected iPhone/iPad
#   apps/house-capture/scripts/build-ios.sh devices           # list devices Xcode can install to
#
# Signing comes from apps/house-capture/Signing.local.xcconfig (Git-ignored):
#   HOUSE_CAPTURE_BUNDLE_ID = com.yourcompany.housecapture
#   DEVELOPMENT_TEAM = ABCDE12345
# EXPORT_METHOD (ipa only): debugging (default; registered devices), release-testing (ad hoc), enterprise.
# Outputs go to apps/house-capture/build/ (Git-ignored). See docs/sideload.md.
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BUILD="$APP_DIR/build"
PROJECT="$APP_DIR/HouseCapture.xcodeproj"
SCHEME=HouseCapture
ARCHIVE="$BUILD/HouseCapture.xcarchive"
LOCAL="$APP_DIR/Signing.local.xcconfig"
cmd="${1:-}"

die() { echo "error: $*" >&2; exit 1; }
setting() { [[ -f "$LOCAL" ]] && sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*\([^[:space:]/]*\).*/\1/p" "$LOCAL" | tail -1; }

generate() {
  command -v xcodebuild >/dev/null || die "xcodebuild not found: run this on a Mac with Xcode installed"
  command -v xcodegen >/dev/null || die "xcodegen not found: brew install xcodegen"
  (cd "$APP_DIR" && xcodegen generate --quiet)
  xcodebuild -version | head -1
}

need_signing() {
  local team bundle
  team="$(setting DEVELOPMENT_TEAM)"; bundle="$(setting HOUSE_CAPTURE_BUNDLE_ID)"
  [[ -n "$team" && "$team" != YOUR_TEAM_ID ]] || die "set DEVELOPMENT_TEAM in $LOCAL (see docs/sideload.md)"
  [[ -n "$bundle" && "$bundle" != com.wesbos.housecapture ]] || die "set your own HOUSE_CAPTURE_BUNDLE_ID in $LOCAL"
  TEAM="$team"
}

archive() {
  need_signing
  rm -rf "$ARCHIVE"
  xcodebuild archive -project "$PROJECT" -scheme "$SCHEME" -configuration Release \
    -destination 'generic/platform=iOS' -archivePath "$ARCHIVE" -allowProvisioningUpdates
  echo "archive: $ARCHIVE"
}

case "$cmd" in
  unsigned)
    generate
    rm -rf "$BUILD/derived" "$BUILD/Payload"
    xcodebuild build -project "$PROJECT" -scheme "$SCHEME" -configuration Release \
      -destination 'generic/platform=iOS' -derivedDataPath "$BUILD/derived" \
      CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO CODE_SIGN_IDENTITY=""
    # The tests compile too, against the simulator SDK (no device or signing needed).
    xcodebuild build-for-testing -project "$PROJECT" -scheme "$SCHEME" -configuration Debug \
      -destination 'generic/platform=iOS Simulator' -derivedDataPath "$BUILD/derived-sim" \
      CODE_SIGNING_ALLOWED=NO
    mkdir -p "$BUILD/Payload"
    cp -R "$BUILD/derived/Build/Products/Release-iphoneos/HouseCapture.app" "$BUILD/Payload/"
    (cd "$BUILD" && rm -f HouseCapture-unsigned.ipa && zip -qry HouseCapture-unsigned.ipa Payload)
    echo "unsigned IPA (must be signed before it installs): $BUILD/HouseCapture-unsigned.ipa"
    ;;
  archive)
    generate; archive ;;
  ipa)
    generate; archive
    method="${EXPORT_METHOD:-debugging}"
    plist="$BUILD/ExportOptions.plist"
    cat > "$plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>method</key><string>$method</string>
  <key>teamID</key><string>$TEAM</string>
  <key>signingStyle</key><string>automatic</string>
  <key>compileBitcode</key><false/>
  <key>thinning</key><string>&lt;none&gt;</string>
</dict></plist>
PLIST
    rm -rf "$BUILD/export"
    xcodebuild -exportArchive -archivePath "$ARCHIVE" -exportPath "$BUILD/export" \
      -exportOptionsPlist "$plist" -allowProvisioningUpdates
    ls "$BUILD/export"/*.ipa
    ;;
  install)
    device="${2:-}"
    if [[ -z "$device" ]]; then xcrun devicectl list devices; die "pass the device name or identifier from the list above"; fi
    generate; archive
    xcrun devicectl device install app --device "$device" "$ARCHIVE/Products/Applications/HouseCapture.app"
    ;;
  devices)
    xcrun devicectl list devices ;;
  *)
    sed -n '2,17p' "$0"; exit 2 ;;
esac
