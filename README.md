# avakit-core

Core of **avakit**, a local, offline engine host for Persian/English speech and text processing:

- **Engine Protocol v1** (`crates/engine-protocol`) — framed stdin/stdout protocol for sidecar engines;
- **engine-sdk** (`crates/engine-sdk`) — runtime that turns an `Engine` implementation into a sidecar process;
- **text helpers** (`crates/fa-text`) — Persian normalization, digits and Jalali dates;
- **summarize helpers** (`crates/summarize-common`) — chunking and map-reduce for summarization engines;
- **engines** (`engines/{echo,tinyasr,pokka,dpdfnet,bina,llm-api,llama,tinytranslate}`) — reference and real engines, each shipped
  as a separate executable with an `engine.json` manifest (the two `summarize` engines are an
  OpenAI-compatible API client and a built-in llama.cpp runner for GGUF models; `tinytranslate` is
  a local translation engine with modular language packs);
- **conformance tool** (`tools/engine-conformance`) and DPDFNet prep tool (`tools/prepare-dpdfnet`);
- **Python host API** (`python/avakit`) — FastAPI + WebSocket + SQLite service that discovers engines, runs jobs,
  stores artifacts, manages model downloads and exposes `/api/*` and `/ws*`.

The web UI lives in the [avakit](https://github.com/mojtabajafarzadeh/avakit) repository, which consumes
this repository as a separate checkout (sibling `../avakit-core` or `core/` directory). Any other interface
(a Windows desktop app, a CLI, a mobile client, …) can use this project in either of two ways:

1. **Talk HTTP/WebSocket to the host API** — run the FastAPI app (`avakit.main:create_app`) and call `/api/*`
   and `/ws` / `/ws/mic`; `/api/health`, `/api/engines`, `/api/jobs`, `/api/artifacts`, `/api/models`, …
   (see [`docs/integration.md`](docs/integration.md) and [`docs/protocol.md`](docs/protocol.md)).
2. **Run engines directly** — spawn an engine executable and speak Engine Protocol v1 over stdin/stdout, or link
   the `engine-protocol` / `engine-sdk` / `fa-text` crates.

## Layout

```
Cargo.toml / Cargo.lock       Rust workspace (crates/, engines/, tools/engine-conformance)
crates/                       engine-protocol, engine-sdk, fa-text, summarize-common
engines/                      echo, tinyasr, pokka, dpdfnet, bina, llm-api, llama, tinytranslate (manifest + source)
python/                       avakit core Python package ("avakit-core") + tests
  avakit/                     domain / application / infrastructure / presentation
  tests/                      host, engine and protocol tests
docs/                         protocol.md, add-engine.md, architecture.md, integration.md, decisions/
install-engines.sh            build engine binaries and install them into <data_dir>/engines
VERSION                       release version of avakit-core (e.g. 0.0.2)
python/packaging/             single-file release packaging scripts, spec, pinned release deps
docs/releases/                release notes
```

## Install and run the host API

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r python/requirements.txt
pip install -e python

# build + install engines (offline build needs the native archives, see docs/architecture.md §14;
# engine-llama compiles the bundled llama.cpp and needs cmake + a C++ compiler + clang/libclang-dev)
./install-engines.sh echo

uvicorn avakit.main:create_app --factory --host 127.0.0.1 --port 8765
```

`create_app(settings=None, token=None, token_provided=False, extra_routers=(), static_dir=None)` is the
integration entry point:

- `settings` — `avakit.config.Settings` (`data_dir` defaults to `~/.local/share/avakit`, overridable with
  `AVAKIT_DATA_DIR`); the same data directory layout is shared with the avakit app;
- `token` / `token_provided` — session token; every `/api/*` request except `/api/health` requires
  `X-Avakit-Token` (or `?token=` for media/WebSocket URLs);
- `extra_routers` — additional FastAPI routers mounted before the SPA fallback (the avakit app adds the
  `/api/notices` license router this way);
- `static_dir` — optional directory with a built SPA (`index.html` + `assets/`); when given, unknown
  non-API paths fall back to `index.html`.

Per-interface data directories: pass `Settings(data_dir=...)` or set `AVAKIT_DATA_DIR` so each interface can keep
its own engines, models, artifacts and database.

## Release executables

GitHub releases publish one self-contained executable per platform (`Linux x86_64`, `Windows x86_64`,
`macOS arm64`). Each binary contains the Python host, all eight Rust engines (including `echo`), `pypdfium2`/Pillow,
a static `ffmpeg` and license files; engines/ffmpeg are extracted atomically into the data directory on first run.
Models are still downloaded by explicit user action and are not bundled. Build/publish is automated by
`.github/workflows/release.yml` and the scripts in `python/packaging/`.

```bash
./avakit-core-0.0.2-linux-x86_64 --version      # avakit-core 0.0.2
./avakit-core-0.0.2-linux-x86_64 --check        # check ffmpeg, pypdfium2, Pillow and engines
./avakit-core-0.0.2-linux-x86_64 --host 127.0.0.1 --port 8765 --data-dir ~/avakit-data
```

`--data-dir DIR` follows the same convention as `AVAKIT_DATA_DIR` (data lives in `DIR/avakit`). `--token` sets the
API token; otherwise `AVAKIT_TOKEN` or a generated token is printed on startup. The macOS binary is ad-hoc signed
only and Windows binaries are not commercially signed; see `docs/releases/v0.0.2.md` for notes.

## Environment variables

| Variable | Meaning |
|---|---|
| `AVAKIT_HOST`, `AVAKIT_PORT` | host/port used by `Settings.from_env()`, the run scripts and `avakit-core` |
| `AVAKIT_DATA_DIR` | base data directory (`<dir>/avakit` holds `engines/`, `models/`, `artifacts/`, `logs/`, `avakit.db`) |
| `AVAKIT_TOKEN` | API session token used when `--token` is not given |
| `AVAKIT_FFMPEG_BIN` | explicit ffmpeg executable path (overrides the bundled/data-dir ffmpeg) |
| `AVAKIT_HF_ENDPOINT` | Hugging Face endpoint base URL (default `https://huggingface.co`) |
| `AVAKIT_ALLOW_NO_AVX2` | let engines start on x86_64 CPUs without AVX2 |
| `BINA_SEQUENTIAL` | run bina's two detector branches sequentially |
| `SHERPA_ONNX_ARCHIVE_DIR`, `ORT_LIB_PATH` | offline native archives for building engines |

## Tests

```bash
cargo fmt --check
cargo clippy --workspace -- -D warnings
cargo test --workspace
cd python && python3 -m pytest
```

The two summarization engines (`llm-api`, `llama`) and `tinytranslate` only make network requests when a
user runs a job or downloads a model: `llm-api` calls the OpenAI-compatible endpoint configured in its
settings or in a model defined through `POST /api/models/install-api`, everything else stays offline after
models are downloaded. An optional TinyTranslate real-model smoke test runs only when
`AVAKIT_TEST_TINYTRANSLATE_DIR` points to a directory containing the `.ttpack` packs.

The Python test suite builds `engine-echo` from source (`cargo build -p engine-echo`) and uses `ffmpeg`.
Release tests also cover the CLI, bundled resource extraction, ffmpeg resolution and Windows cross-platform helpers.
Release builds are smoke-tested per platform (`--version`, `--check`, server health/engines, echo audio job and clean shutdown).

## License

GPL-3.0-or-later. Component notices are in [`LICENSE_NOTICES.md`](LICENSE_NOTICES.md); models are not stored in
git and are downloaded by explicit user action from the URLs declared in each `engine.json`.
