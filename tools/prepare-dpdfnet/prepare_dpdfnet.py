#!/usr/bin/env python3
"""Build-time helper: run `fast-dpdfnet optimize --mode t1` on the DPDFNet baseline model.

This wraps the official fast-dpdfnet CLI
(https://github.com/suyash-singh101/fast-dpdfnet, Apache-2.0,
entry point `fast_dpdfnet.cli:main`) and does NOT reimplement its optimization:

    fast-dpdfnet optimize --mode t1 --model <baseline.onnx> --output-dir <out>

Inputs
------
- `--model`: local path to `dpdfnet_baseline.onnx` (the model declared in
  `engines/dpdfnet/engine.json`). If omitted, the script looks in
  `--models-dir` (default `~/.local/share/avakit/models/dpdfnet/`) for
  `dpdfnet_baseline.onnx`. It never downloads a model by itself.
- `--output-dir`: where the optimized ONNX files are written (default
  `~/avakit-data/models/dpdfnet-t1/`).
- `--fast-dpdfnet`: path to the `fast-dpdfnet` console script (default: the
  `fast-dpdfnet` found on PATH, or `$FAST_DPDFNET_BIN`).

Output
------
`fast-dpdfnet optimize --mode t1` writes (stem = input file name without `.onnx`):
- `<stem>_t1_fp32.onnx`   (T=1 FP32)
- `<stem>_t1_qint8.onnx`  (T=1 PC-QInt8)

Usage
-----
    python3 tools/prepare-dpdfnet/prepare_dpdfnet.py --model /path/to/dpdfnet_baseline.onnx \
        --output-dir /path/to/out

Optional: `--then-copy-to <dir>` copies the generated files into a model directory
(for example an installed `avakit` model dir) after a successful run.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path


def default_model(models_dir: Path) -> Path:
    return models_dir / "dpdfnet_baseline.onnx"


def default_models_dir() -> Path:
    base = os.environ.get("AVAKIT_DATA_DIR") or os.environ.get("XDG_DATA_HOME")
    if base:
        return Path(base) / "avakit" / "models" / "dpdfnet"
    return Path.home() / ".local" / "share" / "avakit" / "models" / "dpdfnet"


def default_output_dir() -> Path:
    base = os.environ.get("AVAKIT_DATA_DIR") or os.environ.get("XDG_DATA_HOME")
    if base:
        return Path(base) / "avakit" / "models" / "dpdfnet-t1"
    return Path.home() / ".local" / "share" / "avakit" / "models" / "dpdfnet-t1"


def build_command(fast_dpdfnet: str, model: Path, output_dir: Path) -> list[str]:
    return [
        fast_dpdfnet,
        "optimize",
        "--mode",
        "t1",
        "--model",
        str(model),
        "--output-dir",
        str(output_dir),
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run fast-dpdfnet optimize --mode t1 on the DPDFNet baseline model."
    )
    parser.add_argument(
        "--model",
        type=Path,
        default=None,
        help="Path to dpdfnet_baseline.onnx (default: <models-dir>/dpdfnet_baseline.onnx)",
    )
    parser.add_argument(
        "--models-dir",
        type=Path,
        default=default_models_dir(),
        help="Directory searched for dpdfnet_baseline.onnx when --model is omitted",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=default_output_dir(),
        help="Directory for the optimized ONNX files",
    )
    parser.add_argument(
        "--fast-dpdfnet",
        default=os.environ.get("FAST_DPDFNET_BIN") or shutil.which("fast-dpdfnet"),
        help="Path to the fast-dpdfnet console script (default: from PATH or $FAST_DPDFNET_BIN)",
    )
    parser.add_argument(
        "--chunk-frames",
        type=int,
        default=None,
        help="Passed through as --chunk-frames (only used by --mode bt; kept for parity with the CLI)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the command that would run and exit without running it",
    )
    parser.add_argument(
        "--then-copy-to",
        type=Path,
        default=None,
        help="Copy generated .onnx files into this directory after a successful run",
    )
    args = parser.parse_args(argv)

    model = args.model if args.model is not None else default_model(Path(args.models_dir))
    if not model.is_file():
        print(
            f"error: model file not found: {model}\n"
            f"Provide --model /path/to/dpdfnet_baseline.onnx (this script never downloads models).",
            file=sys.stderr,
        )
        return 2
    if not args.fast_dpdfnet:
        print(
            "error: fast-dpdfnet not found. Install it in a separate venv "
            "(see tools/prepare-dpdfnet/requirements.txt) or set FAST_DPDFNET_BIN.",
            file=sys.stderr,
        )
        return 2
    fast_dpdfnet = str(args.fast_dpdfnet)
    if not (Path(fast_dpdfnet).is_file() or shutil.which(fast_dpdfnet)):
        print(f"error: fast-dpdfnet executable not found: {fast_dpdfnet}", file=sys.stderr)
        return 2

    cmd = build_command(fast_dpdfnet, model, Path(args.output_dir))
    if args.chunk_frames is not None:
        cmd += ["--chunk-frames", str(args.chunk_frames)]
    print("+ " + " ".join(cmd), flush=True)
    if args.dry_run:
        return 0
    args.output_dir.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(cmd, check=False)
    except OSError as e:
        print(f"error: could not run fast-dpdfnet: {e}", file=sys.stderr)
        return 2
    if proc.returncode != 0:
        print(f"error: fast-dpdfnet exited with code {proc.returncode}", file=sys.stderr)
        return proc.returncode
    out_files = sorted(args.output_dir.glob(f"{model.stem}_t1_*.onnx"))
    if not out_files:
        print(
            f"warning: fast-dpdfnet succeeded but no files matching {model.stem}_t1_*.onnx "
            f"were found in {args.output_dir}",
            file=sys.stderr,
        )
        return 1
    for p in out_files:
        print(f"generated: {p} ({p.stat().st_size} bytes)")
    if args.then_copy_to is not None:
        args.then_copy_to.mkdir(parents=True, exist_ok=True)
        for p in out_files:
            dst = args.then_copy_to / p.name
            shutil.copyfile(p, dst)
            print(f"copied: {dst}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
