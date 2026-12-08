# 4D — Mobile Capture and 3D Gaussian Splatting

4D is a 3D Gaussian Splatting (3DGS) reconstruction system for the BNB Smart Chain (BSC) ecosystem.

4D provides mobile capture clients, reconstruction services, and tools for turning
phone videos and image collections into viewable 3D Gaussian Splatting (3DGS)
assets. It covers guided recording, source upload, camera reconstruction, Gaussian
training, artifact delivery, and interactive viewing.

The public implementation lives in [`3dgs/`](3dgs/README.md). This is a source
release: it does not include access to a hosted reconstruction service, private
capture datasets, internal installers, production credentials, or signing keys.

## External services required

**The current cloud App depends on an external data platform.** Login, uploads,
task management, and cloud result retrieval require a compatible platform API
and operator-provided access. That platform is not included in this repository.
The App cannot complete the cloud workflow by connecting only to a GPU worker.

3DGS reconstruction additionally requires configured GPU tools, model assets,
and service infrastructure. A clean-machine standalone end-to-end setup has not
yet been validated; cloning or building this source does not make the complete
system ready to use.

See [dependency and configuration details](3dgs/README.md#external-platform-dependency).

## What you can build

- **Guided mobile capture:** Android and iOS recording workflows for objects and
  rooms, with coverage guidance and on-device preview where supported.
- **Video and image reconstruction:** select usable frames, estimate cameras,
  train Gaussian splats, and export artifacts.
- **Cloud processing:** authenticated job dispatch, progress reporting,
  cancellation, source downloads, artifact uploads, and completion callbacks.
- **Model viewing:** interactive compressed splats, downloadable models, and
  camera-trajectory preview videos.
- **Recapture experiments:** add overlapping observations to a retained source
  reconstruction and rebuild the model without replacing the original input.

Guidance previews are not the final trained model. Reconstruction quality depends
on overlap, sharpness, texture, exposure, camera motion, scene motion, and available
compute. Reflective, transparent, low-texture, or moving subjects can fail.

## Architecture

```text
Phone recording / image collection
                  |
       Mobile or browser client
                  |
    Source storage / platform dispatch
                  |
         Reconstruction service
                  |
    Frame selection and camera mapping
                  |
       Gaussian training and export
                  |
       PLY / SOG / preview MP4
                  |
        Storage and client viewer
```

The current documented pipeline combines Sharp Frames selection, a COLMAP
main map, SuperPoint/LightGlue registration, and Brush-based Gaussian training.
The detailed algorithm, budgets, and output semantics are described in the
[reconstruction overview](3dgs/README.md#algorithm-pipeline). Historical experiment
reports describe their own configurations; they are not guarantees for every job
or a substitute for the current runtime configuration.

## Repository layout

| Path | Contents |
| --- | --- |
| [`3dgs/apps/mobile`](3dgs/apps/mobile) | Cloud-oriented React, TypeScript, and Capacitor client |
| [`3dgs/apps/mobile-local`](3dgs/apps/mobile-local) | Historical local-service client |
| [`3dgs/apps/ios-native`](3dgs/apps/ios-native) | Native iOS capture, upload, and cache integration |
| [`3dgs/apps/android-guidance`](3dgs/apps/android-guidance) | Native Android capture and guidance |
| [`3dgs/services/backend`](3dgs/services/backend) | Python API, workers, job execution, and platform integration |
| [`3dgs/scripts`](3dgs/scripts) | Build, validation, reconstruction, and deployment utilities |
| [`3dgs/infra`](3dgs/infra) | Deployment examples; configure for your infrastructure |
| [`3dgs/models/mobile-depth`](3dgs/models/mobile-depth) | Bundled preview-model assets and associated notices |
| [`3dgs/docs`](3dgs/docs) | Architecture, protocols, operations, and implementation notes |
| [`3dgs/experiments`](3dgs/experiments) | Historical methods and resource measurements |
| `3dgs/third_party` | Pinned upstream Git submodules |

## Requirements

Requirements depend on the component being built:

- **Backend development:** Python 3.10 or later and an isolated Python environment.
  Production jobs also need the configured database, queue/storage services, GPU
  runtime, reconstruction binaries, and model dependencies.
- **Web client:** a Node.js version compatible with the pinned Vite/Capacitor
  dependencies, npm, and a browser with the required graphics support.
- **Android:** Android SDK, a compatible JDK/Gradle environment, and a supported
  device for ARCore guidance. Gallery imports have different requirements from
  live guided capture.
- **iOS:** macOS, Xcode, and a supported iPhone for native capture. Device builds
  require your own Apple signing setup.
- **Reconstruction:** the documented deployment uses NVIDIA GPU infrastructure.
  A frontend build alone does not install or validate the GPU pipeline.

See [deployment requirements](3dgs/infra/a100/README.md) and the
[pinned runtime inputs](3dgs/pins.env) before provisioning compute.

## Getting started

### 1. Clone the source

```sh
git clone --recurse-submodules https://github.com/4DLabsOfficial/4D.git
cd 4D
```

For an existing clone:

```sh
git submodule update --init --recursive
```

Submodules have their own licenses and revision histories. Review their terms
before using or redistributing their source and artifacts.

### 2. Prepare the backend development environment

```sh
cd 3dgs
python3 -m venv .venv/backend
.venv/backend/bin/python -m pip install -e 'services/backend[dev]'
```

This installs the Python service package and test dependencies. It does **not**
install COLMAP, CUDA, training toolchains, all model weights, or a production
storage/queue stack. Configure those using the [service deployment guide](3dgs/infra/a100/README.md).

### 3. Configure and build the cloud client

From `3dgs/`:

```sh
cd apps/mobile
npm ci
cp .env.example .env.local
# Edit .env.local to use your own HTTPS platform and service endpoints.
npm run build
npm run dev
```

Example domains ending in `.invalid` and addresses in `192.0.2.0/24` are
non-production documentation placeholders. Replace them with your own deployment.
All `VITE_*` values are public client configuration: never put service tokens,
passwords, or private signing material in them.

The cloud client expects the platform API contract described in the
[platform integration guide](3dgs/docs/hyperdata-cloud-integration.md). This
repository does not provide hosted accounts or permission to access another
operator's platform.

### 4. Build native clients

From `3dgs/apps/mobile` after configuring the frontend:

```sh
npm run android
# On macOS:
npm run ios
```

These commands build web assets, synchronize Capacitor, and open the native
project. Complete device signing and platform-specific configuration in the IDE.
The public app namespace is `com.labs4d.splatcapture`; cloud and local variants
use distinct suffixes. Public builds are not in-place updates for historical
private packages and require their own signing identities.

Refer to [Android guidance](3dgs/apps/android-guidance/README.md) and
[iOS build instructions](3dgs/docs/ios-cloud-m1.md) for native dependencies.

## Running a reconstruction

1. Configure authenticated platform access and the backend worker/runtime.
2. Record one static scene with overlapping views, or prepare an image dataset.
3. Upload through the client/platform workflow.
4. Let the platform dispatch the processing job and track its progress.
5. Inspect the resulting model and quality reports before accepting the output.

| Artifact | Meaning |
| --- | --- |
| `model.ply` | Full Gaussian model output |
| `model.sog` | Compressed model for interactive viewing |
| `model.mp4` | Rendered camera-trajectory preview, not the original recording |
| `summary.json` | Job configuration, reconstruction statistics, and metrics |

API details: [mobile service](3dgs/docs/mobile-api.md),
[public progress and errors](3dgs/docs/3dgs-public-progress-and-errors.md), and
[recapture integration](3dgs/docs/recapture-platform-api.md).

## Validation

From `3dgs/`, run backend tests in an isolated development environment:

```sh
.venv/backend/bin/python -m pytest services/backend/tests
```

The frontend build performs TypeScript checking and bundling. Additional checks
live under `3dgs/scripts`. Inspect a script before running it: some are static
checks, while others contact live infrastructure, upload data, dispatch GPU jobs,
or change deployment state. Use test credentials and disposable data for those.
Successful compilation is not evidence of real-device or GPU acceptance.

## Privacy and security

- Public examples use neutral account names and deployment placeholders.
- Do not commit personal captures, location metadata, real account identifiers,
  credentials, private keys, provisioning profiles, or operational logs.
- Keep long-lived algorithm/storage credentials on the server. Apply authorization
  to every user dataset and artifact operation.
- Native signing keys and internal APK/IPA packages are not distributed here.
- Historical reports are reference material, not current service endpoints.

See [publication and synchronization](MIGRATION.md). If sensitive information was
already published, deleting it from the working tree does not erase older Git
objects; credential rotation and any history cleanup are separate operations.

## Contributing

Describe the affected component and provide a minimal reproduction with synthetic
or consented, anonymized data. Keep changes focused, document configuration/API
changes, and report exactly which checks were run. Do not attach production logs,
access tokens, private scenes, or identifying device information to public issues.

## Licensing and third-party components

Except where otherwise noted, the first-party source code and documentation in
this repository are licensed under the [Apache License 2.0](LICENSE).

Third-party code, submodules, model weights, reconstruction tools, and datasets
remain subject to their respective licenses. The Apache-2.0 license for this
project does not replace those terms or grant additional rights to those assets.
Review the [third-party notices](3dgs/THIRD_PARTY_NOTICES.md) and each dependency's
license before use or redistribution.
