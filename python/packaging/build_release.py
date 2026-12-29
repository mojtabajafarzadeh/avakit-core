"""Build a single-file avakit-core release executable for the current platform.

Stages the release Rust engines and the pinned static ffmpeg next to license files, generates
`bundle.json`, runs PyInstaller with `avakit-core.spec`, signs the macOS binary ad-hoc and writes
the final asset plus its `.sha256` file into `dist/`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
ENGINE_IDS = ("echo", "tinyasr", "pokka", "dpdfnet", "bina", "llm-api", "llama", "tinytranslate")
CHUNK = 1024 * 1024
VC_RUNTIME_NAMES = (
    "vcruntime140.dll",
    "vcruntime140_1.dll",
    "msvcp140.dll",
    "msvcp140_1.dll",
    "msvcp140_2.dll",
    "concrt140.dll",
    "vcomp140.dll",
)


def detect_platform() -> str:
    system = platform.system().lower()
    machine = platform.machine().lower()
    if system == "linux" and machine in ("x86_64", "amd64"):
        return "linux-x86_64"
    if system == "windows" and machine in ("amd64", "x86_64"):
        return "windows-x86_64"
    if system == "darwin" and machine in ("arm64", "aarch64"):
        return "macos-arm64"
    raise RuntimeError(f"unsupported release build host: {system}/{machine}")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(CHUNK)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def read_version(repo: Path) -> str:
    path = repo / "VERSION"
    if not path.is_file():
        raise RuntimeError(f"VERSION file not found: {path}")
    version = path.read_text(encoding="utf-8").strip()
    if not version:
        raise RuntimeError("VERSION file is empty")
    return version


def find_vc_runtime_dlls() -> dict[str, Path]:
    """Locate Visual C++ runtime DLLs that Windows engine executables need next to them."""
    install_roots: list[Path] = []
    vswhere = Path(
        os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    ) / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
    if vswhere.is_file():
        proc = subprocess.run(
            [
                str(vswhere),
                "-latest",
                "-products",
                "*",
                "-requires",
                "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                "-property",
                "installationPath",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        for line in proc.stdout.splitlines():
            root = Path(line.strip())
            if root.is_dir():
                install_roots.append(root)
    for base in (
        Path(r"C:\Program Files\Microsoft Visual Studio"),
        Path(r"C:\Program Files (x86)\Microsoft Visual Studio"),
    ):
        if base.is_dir():
            install_roots.extend(p for p in base.iterdir() if p.is_dir())
    if os.environ.get("VCToolsRedistDir"):
        install_roots.append(Path(os.environ["VCToolsRedistDir"]))

    redist_dirs: list[Path] = []
    for root in install_roots:
        for pattern in (
            "VC/Redist/MSVC/*/x64/Microsoft.VC*.CRT",
            "x64/Microsoft.VC*.CRT",
            "Microsoft.VC*.CRT",
        ):
            try:
                redist_dirs.extend(p for p in root.glob(pattern) if p.is_dir())
            except OSError:
                pass
    for base in (Path(sys.base_prefix), Path(sys.executable).resolve().parent):
        if base.is_dir():
            redist_dirs.append(base)

    found: dict[str, Path] = {}
    for directory in redist_dirs:
        for name in VC_RUNTIME_NAMES:
            if name in found:
                continue
            candidate = directory / name
            if candidate.is_file():
                found[name] = candidate
    missing = [n for n in ("vcruntime140.dll", "msvcp140.dll") if n not in found]
    if missing:
        raise RuntimeError(
            "Visual C++ runtime DLLs not found next to Visual Studio redist: "
            f"{', '.join(missing)} (searched {len(redist_dirs)} directories)"
        )
    return found


def build_engines(repo: Path, env: dict[str, str]) -> None:
    cmd = ["cargo", "build", "--release", "--locked"]
    for engine_id in ENGINE_IDS:
        cmd.extend(["-p", f"engine-{engine_id}"])
    print("+ " + " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=str(repo), env=env, check=True)


def _sidecar_libraries(release_dir: Path, windows: bool) -> list[Path]:
    if not release_dir.is_dir():
        return []
    suffixes = (".dll",) if windows else (".dylib", ".so")
    libs = []
    for path in sorted(release_dir.iterdir()):
        if path.is_file() and path.name.lower().endswith(suffixes):
            libs.append(path)
    return libs


def extract_ffmpeg(wheel: Path, bundle_bin: Path, bundle_licenses: Path, windows: bool) -> str:
    ffmpeg_name = "ffmpeg.exe" if windows else "ffmpeg"
    destination = bundle_bin / ffmpeg_name
    with zipfile.ZipFile(wheel) as zf:
        names = zf.namelist()
        binaries = [
            n
            for n in names
            if n.startswith("imageio_ffmpeg/binaries/")
            and not n.endswith("/")
            and Path(n).name.startswith("ffmpeg")
        ]
        if len(binaries) != 1:
            raise RuntimeError(
                f"expected one ffmpeg binary in {wheel.name}, found {binaries!r}"
            )
        bundle_bin.mkdir(parents=True, exist_ok=True)
        with zf.open(binaries[0]) as src, open(destination, "wb") as dst:
            shutil.copyfileobj(src, dst, length=CHUNK)
        if not windows:
            os.chmod(destination, 0o755)
        license_entries = [
            n
            for n in names
            if "dist-info/" in n and Path(n).name.upper().startswith("LICENSE")
        ]
        if license_entries:
            license_dest = bundle_licenses / "imageio-ffmpeg-LICENSE.txt"
            bundle_licenses.mkdir(parents=True, exist_ok=True)
            with zf.open(sorted(license_entries)[0]) as src, open(license_dest, "wb") as dst:
                shutil.copyfileobj(src, dst)
    return f"bin/{ffmpeg_name}"


def stage_bundle(
    repo: Path, staging: Path, version: str, platform_slug: str, ffmpeg_wheel: Path
) -> tuple[Path, str]:
    windows = platform_slug == "windows-x86_64"
    bundle = staging / "bundle"
    if bundle.exists():
        shutil.rmtree(bundle)
    bundle.mkdir(parents=True)
    engines_dir = bundle / "engines"
    engines_dir.mkdir()
    bin_dir = bundle / "bin"
    licenses_dir = bundle / "licenses"
    licenses_dir.mkdir()
    executable_rels: set[str] = set()

    release_dir = repo / "target" / "release"
    sidecars = _sidecar_libraries(release_dir, windows)
    vc_dlls = find_vc_runtime_dlls() if windows else {}
    if sidecars:
        print("bundling sidecar libraries:", ", ".join(p.name for p in sidecars))
    if vc_dlls:
        print("bundling VC++ runtime DLLs:", ", ".join(sorted(vc_dlls)))

    for engine_id in ENGINE_IDS:
        manifest_path = repo / "engines" / engine_id / "engine.json"
        if not manifest_path.is_file():
            raise RuntimeError(f"engine manifest not found: {manifest_path}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("id") != engine_id:
            raise RuntimeError(f"manifest id mismatch in {manifest_path}")
        exec_name = str(manifest["exec"])
        binary_name = exec_name
        if windows and not binary_name.lower().endswith(".exe"):
            binary_name += ".exe"
        binary_src = release_dir / binary_name
        if not binary_src.is_file():
            raise RuntimeError(f"built engine binary not found: {binary_src}")

        engine_out = engines_dir / engine_id
        engine_out.mkdir()
        shutil.copy2(manifest_path, engine_out / "engine.json")
        shutil.copy2(binary_src, engine_out / binary_name)
        if not windows:
            os.chmod(engine_out / binary_name, 0o755)
        executable_rels.add(f"engines/{engine_id}/{binary_name}")
        for lib in sidecars:
            shutil.copy2(lib, engine_out / lib.name)
        for dll in vc_dlls.values():
            shutil.copy2(dll, engine_out / dll.name)

    ffmpeg_rel = extract_ffmpeg(ffmpeg_wheel, bin_dir, licenses_dir, windows)
    executable_rels.add(ffmpeg_rel)

    for src_name, dest_name in (
        ("LICENSE", "LICENSE"),
        ("LICENSE_NOTICES.md", "LICENSE_NOTICES.md"),
    ):
        src = repo / src_name
        if not src.is_file():
            raise RuntimeError(f"missing license file: {src}")
        shutil.copy2(src, licenses_dir / dest_name)
    ffmpeg_notice = HERE / "FFMPEG_NOTICE.txt"
    if ffmpeg_notice.is_file():
        shutil.copy2(ffmpeg_notice, licenses_dir / "FFMPEG_NOTICE.txt")

    files: dict[str, dict[str, object]] = {}
    id_lines: list[str] = []
    for path in sorted(p for p in bundle.rglob("*") if p.is_file()):
        rel = path.relative_to(bundle).as_posix()
        if rel == "bundle.json":
            continue
        digest = sha256_file(path)
        size = path.stat().st_size
        files[rel] = {
            "sha256": digest,
            "size": size,
            "executable": rel in executable_rels,
        }
        id_lines.append(f"{rel}:{digest}\n")
    bundle_id = hashlib.sha256("".join(id_lines).encode("utf-8")).hexdigest()
    metadata = {
        "version": version,
        "platform": platform_slug,
        "id": bundle_id,
        "files": files,
    }
    (bundle / "bundle.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return bundle, bundle_id


def run_pyinstaller(repo: Path, bundle: Path, staging: Path, version: str, platform_slug: str) -> Path:
    spec = HERE / "avakit-core.spec"
    dist_dir = staging / "pyinstaller-dist"
    work_dir = staging / "pyinstaller-work"
    for d in (dist_dir, work_dir):
        if d.exists():
            shutil.rmtree(d)
    env = os.environ.copy()
    env["AVAKIT_PACKAGE_BUNDLE"] = str(bundle)
    env["AVAKIT_PACKAGE_VERSION"] = version
    env["AVAKIT_PACKAGE_PLATFORM"] = platform_slug
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(work_dir),
        str(spec),
    ]
    print("+ " + " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=str(repo), env=env, check=True)
    binary_name = "avakit-core.exe" if platform_slug == "windows-x86_64" else "avakit-core"
    built = dist_dir / binary_name
    if not built.is_file():
        raise RuntimeError(f"PyInstaller did not produce {built}")
    return built


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", default=None, help="release version (default: VERSION file)")
    parser.add_argument("--platform", default=None, help="release platform slug (default: host)")
    parser.add_argument("--staging", default=None, help="staging directory (default: build/release)")
    parser.add_argument("--output-dir", default=None, help="output directory (default: dist)")
    parser.add_argument("--ffmpeg-wheel", default=None, help="path to pinned imageio-ffmpeg wheel")
    args = parser.parse_args(argv)

    repo = REPO_ROOT
    version = read_version(repo)
    if args.version and args.version != version:
        raise RuntimeError(
            f"--version {args.version} does not match VERSION file ({version})"
        )
    platform_slug = args.platform or os.environ.get("AVAKIT_RELEASE_PLATFORM") or detect_platform()
    deps = json.loads((HERE / "release_deps.json").read_text(encoding="utf-8"))
    if platform_slug not in deps.get("platforms", {}):
        raise RuntimeError(f"unknown release platform: {platform_slug}")
    windows = platform_slug == "windows-x86_64"
    ffmpeg_wheel_value = args.ffmpeg_wheel or os.environ.get("AVAKIT_FFMPEG_WHEEL")
    if not ffmpeg_wheel_value:
        raise RuntimeError("ffmpeg wheel path is required (--ffmpeg-wheel or AVAKIT_FFMPEG_WHEEL)")
    ffmpeg_wheel = Path(ffmpeg_wheel_value).resolve()
    if not ffmpeg_wheel.is_file():
        raise RuntimeError(f"ffmpeg wheel not found: {ffmpeg_wheel}")
    expected_ffmpeg_sha = deps["platforms"][platform_slug]["ffmpeg"]["sha256"]
    actual_ffmpeg_sha = sha256_file(ffmpeg_wheel)
    if actual_ffmpeg_sha != expected_ffmpeg_sha:
        raise RuntimeError(
            f"ffmpeg wheel sha256 mismatch: got {actual_ffmpeg_sha}, expected {expected_ffmpeg_sha}"
        )

    staging = Path(args.staging).resolve() if args.staging else repo / "build" / "release"
    output_dir = Path(args.output_dir).resolve() if args.output_dir else repo / "dist"
    staging.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    build_engines(repo, os.environ.copy())
    bundle, bundle_id = stage_bundle(repo, staging, version, platform_slug, ffmpeg_wheel)
    print(f"prepared resource bundle {bundle_id} in {bundle}", flush=True)
    built = run_pyinstaller(repo, bundle, staging, version, platform_slug)

    asset_template = deps["platforms"][platform_slug]["asset"]
    asset_name = asset_template.format(version=version)
    asset_path = output_dir / asset_name
    shutil.copy2(built, asset_path)
    if not windows:
        os.chmod(asset_path, 0o755)
    if platform.system().lower() == "darwin":
        subprocess.run(["xattr", "-cr", str(asset_path)], check=False)
        subprocess.run(
            ["codesign", "--force", "--sign", "-", "--timestamp=none", str(asset_path)],
            check=True,
        )
        subprocess.run(["codesign", "--verify", "--verbose=2", str(asset_path)], check=True)

    digest = sha256_file(asset_path)
    sha_path = asset_path.with_name(asset_path.name + ".sha256")
    sha_path.write_text(f"{digest}  {asset_name}\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "asset": str(asset_path),
                "sha256": digest,
                "size": asset_path.stat().st_size,
                "platform": platform_slug,
                "bundle_id": bundle_id,
            },
            indent=2,
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)
