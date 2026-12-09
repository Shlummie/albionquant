"""Build dist/Siphoned-<version>.zip for Windows users.

The archive holds one top-level "Siphoned" folder with the launcher, the
program package, the documentation and AlbionMultiboxer.exe. It never
contains a data folder, database or log, so extracting it can't overwrite
anyone's saved settings or records.

Run from the project root:  python tools/build_release.py
The multiboxer is compiled here, so the .NET SDK (dotnet) must be installed;
the built program itself only needs the .NET Framework 4.8 that Windows includes.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from siphoned import __version__  # noqa: E402

FILES = ["Siphoned.bat", "Siphoned.pyw", "README.md", "CHANGELOG.md", "LICENSE", "tools/refresh_metadata.py",
         "tools/bm_scan.py"]
FOLDERS = ["siphoned", "docs"]
SKIP_PARTS = {"__pycache__"}
SKIP_SUFFIXES = {".pyc", ".pyo", ".log", ".tmp"}
# A user's records: refuse to build rather than ship them.
PRIVATE_SUFFIXES = {".sqlite3", ".sqlite3-wal", ".sqlite3-shm", ".db"}
PRIVATE_NAMES = {"launcher.json"}
MULTIBOXER_PROJECT = ROOT / "multiboxer" / "AlbionMultiboxer.csproj"
MULTIBOXER_FILES = ["AlbionMultiboxer.exe", "AlbionMultiboxer.exe.config"]


def release_files(root=ROOT):
    for name in FILES:
        yield root / name
    for folder in FOLDERS:
        for path in sorted((root / folder).rglob("*")):
            if path.is_file() and not SKIP_PARTS & set(path.parts) and path.suffix not in SKIP_SUFFIXES:
                yield path


def build_multiboxer(output):
    dotnet = shutil.which("dotnet")
    if not dotnet:
        raise RuntimeError("Building AlbionMultiboxer.exe needs the .NET SDK: https://dotnet.microsoft.com/download")
    result = subprocess.run([dotnet, "build", str(MULTIBOXER_PROJECT), "-c", "Release", "-o", str(output),
                             "-nologo", "-v", "quiet", "-nodeReuse:false", "-p:UseSharedCompilation=false",
                             "--disable-build-servers"],
                            stdin=subprocess.DEVNULL, creationflags=0x08000000 if os.name == "nt" else 0)  # NO_WINDOW
    if result.returncode != 0:
        raise RuntimeError(f"AlbionMultiboxer.exe did not compile (dotnet exit code {result.returncode}).")
    return [Path(output) / name for name in MULTIBOXER_FILES]


def build(target=None, root=ROOT):
    target = Path(target or root / "dist" / f"Siphoned-{__version__}.zip")
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".partial")
    count = 0
    with tempfile.TemporaryDirectory() as compiled:
        multiboxer = build_multiboxer(compiled)  # first: a failed compile writes nothing
        try:
            with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
                for path in release_files(root):
                    relative = path.relative_to(root)
                    if ("data" in relative.parts[:-1] or path.suffix.lower() in PRIVATE_SUFFIXES
                            or path.name.lower() in PRIVATE_NAMES):
                        raise RuntimeError(f"{relative} looks like saved user data and must never be packaged.")
                    archive.write(path, Path("Siphoned") / relative)
                    count += 1
                for path in multiboxer:
                    archive.write(path, Path("Siphoned") / path.name)  # beside Siphoned.bat
                    count += 1
            os.replace(partial, target)  # an interrupted build never leaves a half-written release
        finally:
            partial.unlink(missing_ok=True)
    print(f"Wrote {target} ({count} files, {target.stat().st_size / 1024:.0f} KB)")
    return target


if __name__ == "__main__":
    try:
        build()
    except (RuntimeError, OSError) as error:
        print(f"Release not built: {error}")
        sys.exit(1)
