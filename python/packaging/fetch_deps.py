"""Download and verify pinned native build dependencies for a release build.

Writes the paths needed by cargo build scripts and the release packager to $GITHUB_ENV
when running in GitHub Actions (or prints them when not).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import lzma
import os
import platform
import shutil
import sys
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEPS_FILE = HERE / "release_deps.json"
CHUNK = 1024 * 1024


def detect_platform() -> str:
    system = platform.system().lower()
    machine = platform.machine().lower()
    if system == "linux" and machine in ("x86_64", "amd64"):
        return "linux-x86_64"
    if system == "windows" and machine in ("amd64", "x86_64"):
        return "windows-x86_64"
    if system == "darwin" and machine in ("arm64", "aarch64"):
        return "macos-arm64"
    raise RuntimeError(f"unsupported build host: {system}/{machine}")


def load_platform_deps(platform_slug: str) -> dict:
    data = json.loads(DEPS_FILE.read_text(encoding="utf-8"))
    platforms = data.get("platforms", {})
    if platform_slug not in platforms:
        raise RuntimeError(f"unknown release platform: {platform_slug}")
    entry = dict(platforms[platform_slug])
    entry["_all"] = data
    return entry


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(CHUNK)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def download(url: str, destination: Path, expected_sha256: str, attempts: int = 3) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_file() and sha256_file(destination) == expected_sha256:
        print(f"cached {destination.name}")
        return destination
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        part = destination.with_name(destination.name + ".part")
        try:
            print(f"downloading {destination.name} (attempt {attempt})")
            req = urllib.request.Request(url, headers={"User-Agent": "avakit-core-release-builder"})
            with urllib.request.urlopen(req, timeout=180) as resp, open(part, "wb") as out:
                while True:
                    chunk = resp.read(CHUNK)
                    if not chunk:
                        break
                    out.write(chunk)
            digest = sha256_file(part)
            if digest != expected_sha256:
                part.unlink(missing_ok=True)
                raise RuntimeError(
                    f"sha256 mismatch for {destination.name}: got {digest}, expected {expected_sha256}"
                )
            os.replace(part, destination)
            return destination
        except Exception as e:  # noqa: BLE001
            last_error = e
            part.unlink(missing_ok=True)
            if attempt < attempts:
                time.sleep(2 * attempt)
    raise RuntimeError(f"failed to download {url}: {last_error}")


def extract_lzma2_tar(archive: Path, destination: Path) -> None:
    """Extract a raw LZMA2-compressed tar archive (the format used by ort-sys binaries)."""
    destination.mkdir(parents=True, exist_ok=True)
    fd, tar_name = tempfile.mkstemp(prefix="avakit-ort-", suffix=".tar", dir=str(destination.parent))
    os.close(fd)
    tar_path = Path(tar_name)
    try:
        decompressor = lzma.LZMADecompressor(
            format=lzma.FORMAT_RAW,
            filters=[{"id": lzma.FILTER_LZMA2, "dict_size": 1 << 26}],
        )
        with open(archive, "rb") as src, open(tar_path, "wb") as out:
            while True:
                chunk = src.read(CHUNK)
                if not chunk:
                    break
                data = decompressor.decompress(chunk)
                if data:
                    out.write(data)
                if decompressor.eof:
                    break
        with tarfile.open(tar_path, "r:") as tf:
            try:
                tf.extractall(destination, filter="data")
            except TypeError:  # Python < 3.12 fallback
                tf.extractall(destination)
    finally:
        tar_path.unlink(missing_ok=True)


def write_env(values: dict[str, str]) -> None:
    github_env = os.environ.get("GITHUB_ENV")
    lines = [f"{key}={value}" for key, value in values.items() if value is not None]
    if github_env:
        with open(github_env, "a", encoding="utf-8") as f:
            for line in lines:
                f.write(line + "\n")
    for line in lines:
        print(line)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", default=None, help="release platform slug (default: host)")
    parser.add_argument("--dest", default=".release-deps", help="download/extraction directory")
    args = parser.parse_args(argv)

    platform_slug = args.platform or detect_platform()
    deps = load_platform_deps(platform_slug)
    dest = Path(args.dest).resolve()
    downloads = dest / "downloads"
    downloads.mkdir(parents=True, exist_ok=True)

    sherpa = deps["sherpa"]
    sherpa_dir = dest / "sherpa-onnx"
    sherpa_dir.mkdir(parents=True, exist_ok=True)
    sherpa_archive = sherpa_dir / sherpa["filename"]
    download(sherpa["url"], sherpa_archive, sherpa["sha256"])

    ort = deps["ort"]
    ort_archive = download(ort["url"], downloads / ort["filename"], ort["sha256"])
    ort_root = dest / "ort"
    ort_lib_dir = ort_root / "lib"
    if ort_lib_dir.is_dir():
        shutil.rmtree(ort_lib_dir)
    extract_lzma2_tar(ort_archive, ort_lib_dir)
    lib_name = ort.get("lib_name", "libonnxruntime.a")
    direct = ort_lib_dir / lib_name
    if direct.is_file():
        ort_lib_path = ort_lib_dir
    else:
        matches = list(ort_lib_dir.rglob(lib_name))
        if not matches:
            raise RuntimeError(
                f"{lib_name} was not found after extracting {ort['filename']} into {ort_lib_dir}"
            )
        ort_lib_path = matches[0].parent

    ffmpeg = deps["ffmpeg"]
    ffmpeg_dir = dest / "ffmpeg"
    ffmpeg_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg_wheel = ffmpeg_dir / ffmpeg["wheel"]
    download(ffmpeg["url"], ffmpeg_wheel, ffmpeg["sha256"])

    env = {
        "AVAKIT_RELEASE_PLATFORM": platform_slug,
        "SHERPA_ONNX_ARCHIVE_DIR": str(sherpa_dir),
        "ORT_LIB_PATH": str(ort_lib_path),
        "AVAKIT_FFMPEG_WHEEL": str(ffmpeg_wheel),
    }
    write_env(env)
    print(
        json.dumps(
            {
                "platform": platform_slug,
                "sherpa_archive": str(sherpa_archive),
                "ort_lib_path": str(ort_lib_path),
                "ffmpeg_wheel": str(ffmpeg_wheel),
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)
