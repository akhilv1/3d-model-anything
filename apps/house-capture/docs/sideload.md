# Build and sideload on your iPhone and iPad

The capture app is one universal app (`TARGETED_DEVICE_FAMILY = 1,2`): the same build installs
on iPhone and iPad. Scanning needs LiDAR (iPhone Pro, iPad Pro); other devices can open and
view scans. iOS/iPadOS 17 or later.

## One-time setup (yours)

1. On the Mac that builds (for example the Mac mini): Xcode, signed in under
   **Xcode → Settings → Apple Accounts** with your Apple developer account, and XcodeGen
   (`brew install xcodegen`).
2. Copy `Signing.local.xcconfig.example` to `Signing.local.xcconfig` (Git-ignored) and set:
   - `HOUSE_CAPTURE_BUNDLE_ID`: your own identifier, e.g. `com.<company>.housecapture`.
     It must differ from the App Store app's `com.wesbos.housecapture`.
   - `DEVELOPMENT_TEAM`: your 10-character team ID.
3. On each iPhone/iPad: connect it once by cable (or pair it in Xcode's
   **Devices and Simulators**), trust the Mac, and turn on
   **Settings → Privacy & Security → Developer Mode**.
4. For builds that install without Xcode (IPA files), register each device's identifier
   in your developer account. Automatic signing does this for devices Xcode has seen.

## Build and install

From the repository root on the Mac:

```sh
apps/house-capture/scripts/build-ios.sh devices                 # names/identifiers of connected devices
apps/house-capture/scripts/build-ios.sh install "Akhil's iPad"   # archive (Release) + install directly
apps/house-capture/scripts/build-ios.sh ipa                     # signed IPA in apps/house-capture/build/export/
```

`install` signs with your team and installs the Release build on that device over USB or
the local network. `ipa` exports a file you can install on any registered device with Apple
Configurator, Finder, or `xcrun devicectl device install app --device <id> <ipa>`.
`EXPORT_METHOD=release-testing` gives an ad hoc build for a list of registered devices.

Development-signed apps run until the provisioning profile expires (a year with a paid
account; 7 days with a free Apple ID, which also limits you to a few apps). Rebuild and
reinstall to renew; app data survives when the bundle identifier stays the same.

## Continuous build (GitHub Actions)

`.github/workflows/ios-build.yml` runs on changes to `apps/house-capture/` and on demand.
It compiles the app and its tests without signing and keeps
`HouseCapture-unsigned.ipa` for 14 days. It uses no secrets. An unsigned IPA does not install
as is: re-sign it with a sideloading tool that signs with your Apple ID, or use the local
`ipa`/`install` commands above, which are the simpler path for your own devices.

Signing in CI later would need your distribution certificate and profile stored as
repository secrets; that is not set up here on purpose.

## Troubleshooting

- "No profiles for … were found": open the generated `HouseCapture.xcodeproj` once in Xcode,
  select the HouseCapture target, and let automatic signing create the profile.
- "Developer Mode disabled" or "Untrusted Developer": enable Developer Mode (step 3); for
  free accounts, trust your developer certificate under **Settings → General → VPN & Device
  Management**.
- After changing `project.yml`, the script regenerates the Xcode project; local signing
  settings live in `Signing.local.xcconfig` and are kept.
