"""Assemble and verify final GitHub release assets from per-platform artifacts."""
from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CHUNK = 1024 * 1024
PLATFORMS = ("linux-x86_64", "windows-x86_64", "macos-arm64")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(CHUNK)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def expected_asset_name(version: str, platform_slug: str) -> str:
    ext = ".exe" if platform_slug == "windows-x86_64" else ""
    return f"avakit-core-{version}-{platform_slug}{ext}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--input", required=True, help="directory with downloaded build artifacts")
    parser.add_argument("--output", required=True, help="output directory for release assets")
    parser.add_argument("--repo", default=str(REPO_ROOT), help="repository root with license files")
    args = parser.parse_args(argv)

    input_dir = Path(args.input).resolve()
    output_dir = Path(args.output).resolve()
    repo = Path(args.repo).resolve()
    if output_dir.exists():
        shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True)

    for platform_slug in PLATFORMS:
        name = expected_asset_name(args.version, platform_slug)
        binary = input_dir / name
        sha_file = input_dir / f"{name}.sha256"
        if not binary.is_file():
            raise RuntimeError(f"missing release asset: {binary}")
        if not sha_file.is_file():
            raise RuntimeError(f"missing checksum file: {sha_file}")
        expected = sha_file.read_text(encoding="utf-8").strip().split()[0].lower()
        actual = sha256_file(binary)
        if actual != expected:
            raise RuntimeError(
                f"sha256 mismatch for {name}: artifact file says {expected}, actual {actual}"
            )
        shutil.copy2(binary, output_dir / name)
        print(f"verified {name} ({actual})")

    for license_name in ("LICENSE", "LICENSE_NOTICES.md"):
        src = repo / license_name
        if not src.is_file():
            raise RuntimeError(f"missing license file: {src}")
        shutil.copy2(src, output_dir / license_name)

    checksums = []
    for path in sorted(output_dir.iterdir()):
        if not path.is_file() or path.name == "SHA256SUMS":
            continue
        checksums.append(f"{sha256_file(path)}  {path.name}\n")
    (output_dir / "SHA256SUMS").write_text("".join(checksums), encoding="utf-8")
    print(f"wrote {output_dir / 'SHA256SUMS'}")
    for line in checksums:
        print("  " + line.strip())
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)
