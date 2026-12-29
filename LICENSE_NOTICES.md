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
| llama.cpp (built into `engine-llama` via `llama-cpp-sys-2`) | https://github.com/ggml-org/llama.cpp (bundled with crate `llama-cpp-sys-2` 0.1.161 from `llama-cpp-2` commit `e7af607ebd5ec2932709ef918c17cca2f9b0fce4`) | MIT | Local GGUF inference; compiled into the engine binary |
| llama-cpp-2 / llama-cpp-sys-2 | 0.1.161, https://github.com/utilityai/llama-cpp-rs | MIT OR Apache-2.0 | Rust bindings used by `engines/llama` |
| ureq | 3.x, https://github.com/algesten/ureq | MIT OR Apache-2.0 | HTTP client used by `engines/llm-api` for a user-configured OpenAI-compatible endpoint |
| Qwen2.5-1.5B-Instruct (Q4_K_M GGUF) | `Qwen/Qwen2.5-1.5B-Instruct-GGUF` commit `91cad51170dc346986eccefdc2dd33a9da36ead9` | **Apache-2.0** | Default summarization model for `llama`; commercial use allowed. Downloaded on demand, not bundled. |
| tinytranslate (library and models) | https://github.com/dkaraush/tinytranslate commit `7a5531ca12c0712394664dd7dc9f94d888c9a6c5` | **Apache-2.0** | Local translation engine (`engines/tinytranslate`); model packs (`core.ttpack` and per-language `.ttpack` files) are downloaded on demand, not bundled. |
| Bina 0.4 Microscopy (Rust) | `Reza2kn/Bina-0.4-Microscopy-Rust` sha `126d4cc09035b60b204cdb08fa1e68588fa36b8e` | **CC BY-NC 4.0** | **Non-commercial only.** The engine code (`engines/bina/src/main.rs`) is compiled into the release binaries and the models are downloaded separately; both are under CC BY-NC 4.0. |
| pypdfium2 | 5.16.0, https://github.com/pypdfium2-team/pypdfium2 | BSD-3-Clause / Apache-2.0 | PDF rendering; bundles PDFium (included in release binaries) |
| PDFium and bundled third-party libraries (from `bblanchon/pdfium-binaries` release `chromium/8230`, `licenses/` folder) | https://github.com/bblanchon/pdfium-binaries | BSD-3-Clause (PDFium) and licenses of bundled libraries (lcms, abseil, dragonbox, simdutf, ...) | See the `licenses/` directory of the pdfium-binaries release; bundled in the `pypdfium2` wheel |
| ffmpeg (static executable) | imageio-ffmpeg `0.8.2` wheels: FFmpeg 9.0.2 (Linux x86_64 BtbN GPL build, Windows x86_64 Gyan essentials build), FFmpeg 9.0 (macOS arm64 osxexperts build) | GPL (these static builds) | Bundled in release binaries and extracted to `<data_dir>/bin/ffmpeg[.exe]`; see `python/packaging/FFMPEG_NOTICE.txt` for build/source links |
| imageio-ffmpeg | 0.8.2, https://github.com/imageio/imageio-ffmpeg | BSD-2-Clause | Wrapper used to obtain the pinned static ffmpeg binaries at build time; license text is embedded in release binaries |
| PyInstaller | 6.22.3, https://github.com/pyinstaller/pyinstaller | GPL-2.0-or-later with a special exception allowing distribution of built programs under any license | Builds the single-file release executables; its bootloader is included in them |
| CPython | 3.12, https://www.python.org/ | PSF License | Python interpreter bundled in release executables |
| Bundled Python packages | see `python/packaging/release_requirements.txt` (FastAPI, Starlette, Uvicorn, Pydantic, httpx, websockets, pypdfium2, Pillow, ...) | MIT / BSD-3-Clause / Apache-2.0 / MIT-CMU (Pillow) | Included in release executables |
| Rust crates | see `Cargo.lock` | MIT/Apache-2.0 (most: serde, serde_json, thiserror, anyhow, image, ...) | Exact versions pinned in `Cargo.lock`; compiled into the engine binaries |
| Python packages (development) | see `python/requirements.txt` | FastAPI MIT, Uvicorn BSD-3-Clause, Pydantic MIT, pytest MIT, ... | Not bundled in the repo |

Model files are not distributed inside git (AGENTS.md rule 6). They are downloaded with an explicit
user click and their `url`, `sha256` and `size` are declared in each engine's `engine.json`.
