# Third-party notices

This repository integrates or invokes the following upstream projects. Their
respective licenses apply to their code and distributed artifacts.

- [gsplat](https://github.com/nerfstudio-project/gsplat), Apache-2.0
- [HY-World-2.0 / WorldMirror 2.0](https://github.com/Tencent-Hunyuan/HY-World-2.0),
  Tencent Hunyuan Community License in its repository; model weights and outputs
  remain subject to the upstream terms.
- [PPISP](https://github.com/NVlabs/ppisp), NVIDIA source license in its repository
- [Graphdeco gaussian-splatting](https://github.com/graphdeco-inria/gaussian-splatting), custom research license
- [COLMAP](https://github.com/colmap/colmap), BSD-3-Clause
- [Sharp Frames](https://github.com/Reflct/sharp-frames-python), MIT. The video
  frame experiment invokes unchanged focus scoring and Best-N selection from
  revision `95fca3ce2e86d3f6004bf8dfa65c073ac8ced7c1`. Its copyright and license
  are retained in `third_party/sharp-frames/LICENSE`.
- [LightGlue](https://github.com/cvg/LightGlue), Apache-2.0. The opt-in indoor
  experiment uses a separately installed, revision- and hash-pinned official
  SIFT matcher; its isolated runtime includes the upstream license.
- [tusd](https://github.com/tus/tusd), MIT
- [tus-js-client](https://github.com/tus/tus-js-client), MIT
- [PlayCanvas Engine](https://github.com/playcanvas/engine), MIT
- [PlayCanvas React](https://github.com/playcanvas/react), MIT
- [PlayCanvas splat-transform](https://github.com/playcanvas/splat-transform), MIT
- [OOOsplat](https://github.com/ooolabdev/ooosplat), Apache-2.0. Ordinary generation
  uses the pinned `third_party/ooosplat` core. The isolated recapture driver directly
  compiles modules from `third_party/ooosplat-recapture` at revision
  `82d46203635dfb338f8fa5118c9c09bd66f905ec`; the upstream source and license remain
  in that submodule. The desktop UI and MCP server are not started by this driver.
- [OOOBrush](https://github.com/ooolabdev/OOOBrush), Apache-2.0, an upstream Brush
  derivative. Its separately verified engine is invoked for Gaussian training;
  its source attribution and binary licensing remain applicable.

See each linked project for the complete license text and any model, dataset, or
commercial-use restrictions. In particular, dependency licenses are not
automatically replaced by a license for this repository.
