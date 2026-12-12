"""
Build the Autodesk App Store submission zip: dist/SpindleLimit-<version>.zip.

The zip holds the SpindleLimit/ add-in folder with only what Fusion needs to run
it: tests, editor settings and caches are left out. The version comes from
SpindleLimit.manifest - bump it there before every resubmission.

    python3 tools/package.py
"""
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ADDIN = ROOT / "SpindleLimit"
DIST = ROOT / "dist"

EXCLUDE_DIRS = {".vscode", "__pycache__", ".pytest_cache"}
EXCLUDE_FILES = {".DS_Store", "launch.json"}


def wanted(path: Path) -> bool:
    rel = path.relative_to(ADDIN)
    if any(part in EXCLUDE_DIRS for part in rel.parts):
        return False
    name = path.name
    return not (name in EXCLUDE_FILES or name.startswith("test_") or name.endswith(".pyc"))


def main() -> int:
    manifest = json.loads((ADDIN / "SpindleLimit.manifest").read_text())
    if not manifest.get("author"):
        print("manifest 'author' is empty", file=sys.stderr)
        return 1
    version = manifest["version"]

    files = sorted(p for p in ADDIN.rglob("*") if p.is_file() and wanted(p))
    for required in ("SpindleLimit.py", "SpindleLimit.manifest", "spindle_limit_core.py",
                     manifest["iconFilename"]):
        if ADDIN / required not in files:
            print(f"missing from package: {required}", file=sys.stderr)
            return 1

    DIST.mkdir(exist_ok=True)
    out = DIST / f"SpindleLimit-{version}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            z.write(f, Path("SpindleLimit") / f.relative_to(ADDIN))
    print(f"{out.relative_to(ROOT)}  ({len(files)} files)")
    for f in files:
        print(f"  SpindleLimit/{f.relative_to(ADDIN)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
