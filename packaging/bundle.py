"""Create and verify separate Windows and source archives from a tested EXE. Never overwrites a prior bundle."""

import argparse
from hashlib import sha256
from pathlib import Path
import re
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
COMMON_FILES = {"LICENSE", "README.md", "README.zh-CN.md", "desktop_core/ocr_models/NOTICE.md"}
SOURCE_FILES = {".gitignore", ".gitattributes", "pyproject.toml"}
FOLDERS = {
    "desktop_core": {".py", ".onnx", ".json", ".md"},
    "docs": {".md", ".txt", ".png", ".gif", ".json", ".html"},
    "examples": {".cs", ".ps1", ".py", ".json", ".md"},
    "tests": {".py"},
    "packaging": {".py", ".spec"},
}


def files():
    shared, source = set(COMMON_FILES), set(SOURCE_FILES)
    for directory, extensions in FOLDERS.items():
        for item in (ROOT / directory).rglob("*"):
            relative = item.relative_to(ROOT)
            if item.is_symlink() or any(part.startswith(".") or part == "__pycache__" for part in relative.parts):
                continue
            if not item.is_file() or item.suffix.lower() not in extensions:
                continue
            item.resolve(strict=True).relative_to(ROOT)
            group = shared if directory in {"docs", "examples"} else source
            group.add(relative.as_posix())
    return shared, shared | source


def checksums(entries):
    return "".join(f"{value}  {key}\n" for key, value in sorted(entries.items())).encode("utf-8")


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as handle:
        handle.write(data)


def hashes(contents):
    return {name: sha256(value).hexdigest() for name, value in contents.items()}


def archive(path, prefix, entries):
    with ZipFile(path, mode="x", compression=ZIP_DEFLATED) as bundle:
        for name, data in sorted(entries.items()):
            bundle.writestr(prefix + "/" + name, data,
                            compress_type=ZIP_STORED if name.endswith(".exe") else ZIP_DEFLATED)
    with ZipFile(path) as bundle:
        expected = {prefix + "/" + name: value for name, value in hashes(entries).items()}
        if sorted(bundle.namelist()) != sorted(expected):
            raise RuntimeError("archive member mismatch")
        for item, signature in expected.items():
            if sha256(bundle.read(item)).hexdigest() != signature:
                raise RuntimeError("archive digest mismatch " + item)
    return sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, type=Path)
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--dist", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    version = re.search(r'^version = "([A-Za-z0-9.]+)"$', (ROOT / "pyproject.toml").read_text("utf-8"), re.M)[1]
    if f'__version__ = "{version}"' not in (ROOT / "desktop_core/__init__.py").read_text("utf-8"):
        raise ValueError("package version mismatch")
    binary = args.exe.read_bytes()
    if binary[:2] != b"MZ" or sha256(binary).hexdigest() != args.expected_sha256.lower():
        raise ValueError("unexpected executable")
    stem = "WindowsDesktopDelta-v" + version
    folder = args.dist / ("v" + version)
    portable_zip = args.dist / (stem + "-win-x64.zip")
    source_zip = args.dist / (stem + "-source.zip")
    manifest = args.dist / (stem + "-SHA256SUMS.txt")
    for dest in (folder, portable_zip, source_zip, manifest):
        if dest.exists():
            raise FileExistsError(dest)
    common, all_source = files()
    source = {name: (ROOT / name).read_bytes() for name in sorted(all_source)}
    portable = {name: source[name] for name in common}
    portable["WindowsDesktopDelta.exe"] = binary
    portable["开始使用.txt"] = b"\xef\xbb\xbf" + portable["docs/quickstart.zh-CN.txt"]
    portable["SHA256SUMS.txt"] = checksums(hashes(portable))
    source["SHA256SUMS.txt"] = checksums(hashes(source))
    folder.mkdir(parents=True, exist_ok=False)
    for name, content in sorted(portable.items()):
        put(folder / name, content)
    for name, signature in hashes(portable).items():
        if sha256((folder / name).read_bytes()).hexdigest() != signature:
            raise RuntimeError("extracted digest mismatch " + name)
    totals = {
        (folder / "WindowsDesktopDelta.exe").relative_to(args.dist).as_posix(): sha256(binary).hexdigest(),
        portable_zip.name: archive(portable_zip, stem, portable),
        source_zip.name: archive(source_zip, stem + "-source", source),
    }
    put(manifest, checksums(totals))
    print(checksums(totals).decode(), end="")


if __name__ == "__main__":
    main()
