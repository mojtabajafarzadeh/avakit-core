# License notices / attributions

Main license of the avakit-core source tree: **GPL-3.0-or-later** (see `LICENSE`).
Bundled/vendored and external components of avakit-core:

| Component | Version / source | License | Notes |
|---|---|---|---|
| tinyasr (vendored from VoxaLocal commit `8d642644`, based on `dkaraush/tinyasr` `42d8e11`) | `engines/tinyasr/vendor/tinyasr/` | GPL-3.0-or-later | Streaming ASR; includes Silero VAD inference code |
| Silero VAD (model `silero_vad.onnx`) | https://github.com/snakers4/silero-vad | MIT | VAD weights used by tinyasr |
| pokka / pokka-core | 1.0.5, https://github.com/bgub/pokka commit `13eb32dabc2c258e466e2f7f9c36a4fe9d13f4f0` | Apache-2.0 | TTS inference engine |
| Mimi (Kyutai) | via pokka | CC-BY-4.0 | Voice codec / encoder used by pokka |
| Persian voice preset `fa` (Mana-TTS) | `MahtaFetrat/Mana-TTS` | CC0-1.0 | Built-in voice in pokka bundle |
| sherpa-onnx / sherpa-onnx-sys | 2.0.4, https://github.com/k2-fsa/sherpa-onnx | Apache-2.0 | Denoise inference wrapper |
| ONNX Runtime (via `ort` / `ort-sys`) | `ort` 2.0.0-rc.15, https://github.com/pykeio/ort ; runtime https://github.com/microsoft/onnxruntime | MIT (ORT), MIT/Apache-2.0 (`ort`) | Statically linked by engines that use `ort` |
| DPDFNet | Ceva-IP/DPDFNet, Apache-2.0 | Apache-2.0 | Speech enhancement model (baseline); attribution to Ceva-IP |
| fast-dpdfnet | https://github.com/suyash-singh101/fast-dpdfnet | Apache-2.0 | Build-time optimization |
| Bina 0.4 Microscopy (Rust) | `Reza2kn/Bina-0.4-Microscopy-Rust` sha `126d4cc09035b60b204cdb08fa1e68588fa36b8e` | **CC BY-NC 4.0** | **Non-commercial only.** Separately distributed as an optional model pack, not part of the GPL distribution. Pipeline ported in `engines/bina/src/main.rs`. |
| pypdfium2 | 5.16.0, https://github.com/pypdfium2-team/pypdfium2 | BSD-3-Clause / Apache-2.0 | PDF rendering; bundles PDFium |
| PDFium and bundled third-party libraries (from `bblanchon/pdfium-binaries` release `chromium/8230`, `licenses/` folder) | https://github.com/bblanchon/pdfium-binaries | BSD-3-Clause (PDFium) and licenses of bundled libraries (lcms, abseil, dragonbox, simdutf, ...) | See the `licenses/` directory of the pdfium-binaries release |
| ffmpeg / ffprobe | system tool | LGPL-2.1+/GPL (depends on build) | External dependency used by the host for audio decode/resample; not bundled |
| Rust crates | see `Cargo.lock` | MIT/Apache-2.0 (most: serde, serde_json, thiserror, anyhow, image, ...) | Exact versions pinned in `Cargo.lock` |
| Python packages | see `python/requirements.txt` | FastAPI MIT, Uvicorn BSD-3-Clause, Pydantic MIT, pytest MIT, ... | Not bundled in the repo |

Model files are not distributed inside git (AGENTS.md rule 6). They are downloaded with an explicit
user click and their `url`, `sha256` and `size` are declared in each engine's `engine.json`.
