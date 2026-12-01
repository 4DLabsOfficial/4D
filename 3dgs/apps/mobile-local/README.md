# SplatCapture local Android app

This directory contains the local-storage Android client that talks directly to
the A100 reconstruction API and TUS upload endpoint. It intentionally remains
separate from `apps/mobile`, which is the HyperData cloud-storage client.

Build the bundled APK with explicit endpoints:

```bash
VITE_API_BASE_URL=http://47.100.214.203:7080/gsplat \
VITE_TUS_ENDPOINT=http://47.100.214.203:7080/uploads/files \
npm run cap:sync

cd android
./gradlew testDebugUnitTest lintDebug assembleDebug
```

The Android application id is `com.guanzhen.splatcapture.local`, so it can be
installed alongside the cloud client.

On Android, both gallery-selected videos and guided recordings are copied into
the app cache and uploaded by the bundled serial OkHttp TUS client. Guided
recordings are also published unchanged to the system album under
`Movies/SplatCapture`; deleting the upload cache does not delete the album copy.
