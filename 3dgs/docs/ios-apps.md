# Two SplatCapture iOS editions

2026-10-12: both capture interfaces now expose only standard reconstruction; fast/fine choices and preset selectors were removed.
New video, multi-image, and ZIP jobs use `balanced` (15K). Cloud still sends the officially allowed `{}`
standard-default request; local explicitly sends `quality: "balanced"`. Historical jobs and the backend's three-preset API remain compatible.
Synchronizing shared source and native project resources does not constitute a new Xcode build or device validation; old IPAs do not update automatically.

2026-10-09: cloud client aligned with official platform `32_3DGS_APP_API.md`, version 1.5.3/build 9.
MP4 and image ZIP still share multipart upload. At upload completion, fast/fine send top-level `quality`; standard uses
allowed `{}` for default balanced15K, compatible with the current production service. Fast/fine are not silently downgraded to standard.
The platform then fills A100 Job `algorithm.quality`. Old sessions migrate to the general platform API without probing
`/app/3dgs`; starting reconstruction does not depend on obtaining the original-file download URL. Local client and A100 algorithms are unchanged.
Shared Web builds, interface contracts, and simulated iOS-bridge checks are not Xcode/device acceptance. New unsigned packages are built by
macOS CI; iPhone signing and physical-device validation remain outstanding.

Local and cloud editions are separate Capacitor iOS projects that can coexist on one iPhone. They reuse the client interface, native capture, and file-transfer plugins, and call the same online `main` algorithm service.

New client jobs always use standard 15K, with no preset selector or separate client training parameters. Cloud only asks the platform to dispatch, without preregistering at the algorithm service; local explicitly submits standard quality. App updates do not rewrite the quality of existing jobs.

| Edition | Project | Bundle ID | Data flow |
| --- | --- | --- | --- |
| Local | `apps/mobile-local/ios/App/App.xcodeproj` | `com.guanzhen.splatcapture.local` | A100 API, resumable TUS, jobs/results on local service |
| Cloud | `apps/mobile/ios/App/App.xcodeproj` | `com.guanzhen.splatcapture.cloud` | Platform accounts, cloud multipart upload, cloud jobs/results |

Both editions implement ARKit-guided capture, video-library selection, saving original recordings to Photos, and native large-file upload, while reusing preview-video and 3DGS model interfaces. Existing simulator builds, native unit tests, and dual-App launch checks passed; latest-version and physical-device acceptance remain incomplete. Local caches preview video natively; cloud reads platform-signed preview URLs directly. Cloud's native SOG cache caps each file at 512 MiB; local retains its existing loader. Both expose multi-image/ZIP selection, but the current production platform still rejects cloud ZIP reservations, so real acceptance awaits its update. Devices without ARKit can record with the system camera and select the video in the App.

## Validate on a Mac

Requires macOS, Xcode 26 or later, Node.js, and an available iPhone simulator. Run:

```bash
cd /path/to/3dgs
bash scripts/verify_ios_macos.sh
```

This script rebuilds both clients, synchronizes native projects, builds simulator targets, runs native unit tests, installs and launches both Apps, checks that processes stay alive, captures screenshots after 5 and 30 seconds, and checks that stable screenshots are neither white nor solid-color. Screenshot checks are launch smoke tests, not proof of all-page correctness. After simulator success, check camera permission, ARKit scanning, Photos import, long-video upload/pause/resume, preview video, and SOG rendering on a real iPhone for each edition. Keep the App foregrounded during upload; continued transfer after OS suspension is not guaranteed.

## Export both IPAs

The builder supplies signing material on the Mac. **Never commit certificates, provisioning profiles, private keys, ExportOptions.plist, or platform accounts.**

```bash
cd /path/to/3dgs
IOS_TEAM_ID=<Apple-Team-ID> \
IOS_EXPORT_OPTIONS=/path/outside/repo/ExportOptions.plist \
bash scripts/package_ios_macos.sh
```

Successful output contains `SplatCapture-Local.ipa` and `SplatCapture-Cloud.ipa`. Use Xcode for personal-device testing; distribution requires Apple's Ad Hoc or TestFlight signing workflow. Configure signing capabilities separately for both Bundle IDs. HTTP research deployments require the existing App Transport Security exceptions in each `Info.plist`; before production distribution, deploy HTTPS for local/platform entry points and narrow those exceptions.

Linux `node scripts/test_ios_bridges.mjs`, `npm run ios:sync`, and frontend tests validate structure/contracts only; **they do not replace Xcode compilation or real iPhone tests**.

## Validation status (2026-10-02)

- Both TypeScript/Vite clients built and iOS projects synchronized: passed.
- iOS JS-bridge contracts, native-plugin registration, and permission declarations: passed.
- Simulated cloud-platform API regression: passed, without real uploads or algorithm jobs.
- Local/cloud layouts and buttons under Web, simulated Android bridge, and simulated iOS bridge: passed.
- Under simulated iOS bridges, cloud reconstruction-record DOM/styles matched local metrics; real-media-fixture video played at 1x, retry worked, and SOG rendered in browser: passed. This was Chromium regression, not Safari/WKWebView device acceptance.
- Latest GitHub macOS / Xcode 26.6 cloud build: [run #7, source 75aa9ba](https://github.com/Guanzhen-C/3dgs/actions/runs/36988454542), build time 13 minutes 03 seconds. Both simulator Apps compiled; 7 Swift unit tests, installation/launch of distinct Bundle IDs, process/stable-screenshot checks, and both device-architecture Release packages passed. Networking used URLProtocol mocks and does not prove real-service uploads.
- Fixed Swift dictionary-tuple compatibility, Cordova dependency in standalone SwiftPM tests, CRLF header validation, and streamed-request-body reading in test stubs discovered during cloud-native validation.
- Run #6 showed a white local-client screenshot 5 seconds after launch, prompting stable-screenshot and nonempty-frame checks. Both 30-second screenshots in run #7 passed and manually showed complete login pages without persistent white screens. This proves only that these simulator cold launches loaded pages, not physical-device startup timing or other-page acceptance.
- The latest two IPAs/screenshots were downloaded to `/home/cgz/SplatCapture-iOS/20261002-75aa9ba/`. `unsigned/SplatCapture-Local-UNSIGNED.ipa` and `unsigned/SplatCapture-Cloud-UNSIGNED.ipa` passed ZIP integrity, Bundle ID, and arm64 executable checks, with version 1.0; neither contains a provisioning profile. `screenshots/mobile-local-ready.png` and `screenshots/mobile-ready.png` were manually reviewed.
- No signed IPA was produced; iPhone capture/large-file upload/WebGL acceptance was not completed, and no installer was sent through WeChat.

Capture does not record audio. ARKit coverage guidance is client assistance and neither submits poses nor changes server reconstruction. Native upload supports foreground pause/resume and brief background grace, not indefinite background transfer. Imported MOV files are remuxed to MP4 without re-encoding. Remuxed files use their actual modification times to avoid reusing stale multipart records. Privacy declarations identify user-uploaded photos/videos as app-functionality data; production distribution still requires a full review of accounts, uploaded content, and dependency privacy disclosures.

## Without a Mac

The repository's `iOS unsigned build` GitHub Actions workflow runs on iOS-related `main` changes and can be dispatched manually from the default branch. GitHub macOS runners compile both simulator projects, run native tests, and compile both device-architecture Apps. Successful runs publish `SplatCapture-iOS-UNSIGNED` artifacts containing `SplatCapture-Local-UNSIGNED.ipa` and `SplatCapture-Cloud-UNSIGNED.ipa`.

These **unsigned IPAs cannot be installed directly on an iPhone** and are not TestFlight releases. They demonstrate cloud device-architecture compilation or can later be signed in a trusted environment. The workflow reads no Apple ID, certificates, or platform accounts and does not touch live reconstruction services. No iOS device was available, so ARKit capture and real upload had not passed physical-device acceptance.
