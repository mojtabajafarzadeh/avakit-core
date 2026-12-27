#!/usr/bin/env bash
# Build and install avakit-core engines into the host's engines directory:
#   <data_dir>/engines/<id>/{engine.json,engine-<id>}
# where <data_dir> is $AVAKIT_DATA_DIR/avakit, $XDG_DATA_HOME/avakit or ~/.local/share/avakit
# (the same rule as python/avakit/infrastructure/paths.py).
#
# Usage:
#   ./install-engines.sh                  # the six real engines
#   ./install-engines.sh tinyasr echo     # only the listed engines
#
# The build is offline: the native archives must already be provided (see README "Build"):
#   SHERPA_ONNX_ARCHIVE_DIR  for engine-tinyasr and engine-dpdfnet
#   ORT_LIB_PATH             for engine-bina
# engine-llama builds the bundled llama.cpp with cmake, so cmake and a C++ compiler are required.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ -n "${AVAKIT_DATA_DIR:-}" ]; then
  DATA_DIR="$AVAKIT_DATA_DIR/avakit"
elif [ -n "${XDG_DATA_HOME:-}" ]; then
  DATA_DIR="$XDG_DATA_HOME/avakit"
else
  DATA_DIR="$HOME/.local/share/avakit"
fi
ENGINES_DIR="$DATA_DIR/engines"

ids=("$@")
if [ ${#ids[@]} -eq 0 ]; then
  ids=(tinyasr pokka dpdfnet bina llm-api llama)
fi

pkgs=()
for id in "${ids[@]}"; do
  if [ ! -f "$ROOT/engines/$id/engine.json" ]; then
    echo "unknown engine: $id (valid: tinyasr pokka dpdfnet bina llm-api llama echo)" >&2
    exit 2
  fi
  pkgs+=(-p "engine-$id")
done

if [ -z "${SHERPA_ONNX_ARCHIVE_DIR:-}" ] || [ -z "${ORT_LIB_PATH:-}" ]; then
  echo "note: SHERPA_ONNX_ARCHIVE_DIR / ORT_LIB_PATH are not both set; the offline build needs them (see README)." >&2
fi

cd "$ROOT"
cargo build --release "${pkgs[@]}"

for id in "${ids[@]}"; do
  dest="$ENGINES_DIR/$id"
  mkdir -p "$dest"
  cp "$ROOT/engines/$id/engine.json" "$dest/engine.json"
  cp "$ROOT/target/release/engine-$id" "$dest/engine-$id"
  chmod +x "$dest/engine-$id"
  echo "installed $id -> $dest"
done

echo "Engines are discovered at host startup or with POST /api/engines/scan (button «اسکن مجدد»)."
