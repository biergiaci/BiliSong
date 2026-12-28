"""Prune Chaquopy's Python requirements archives to reduce the APK size.

Removes tests, documentation, C/Cython headers and numpy's build-time
subpackages from ``requirements-common.imy``.  Runtime packages themselves
are kept intact.
"""
from __future__ import annotations

import sys
import zipfile
from pathlib import Path


_DROP_EXTENSIONS = (
    ".pyi",
    ".pxd",
    ".pyx",
    ".c",
    ".h",
    ".cpp",
    ".f",
    ".f90",
    ".pyf",
    ".md",
    ".rst",
)

# numpy subpackages used only at build time or as optional developer APIs.
# The mobile recogniser uses numpy.core / numpy.lib / numpy.fft, which stay.
_DROP_NUMPY_PREFIXES = (
    "numpy/distutils/",
    "numpy/f2py/",
    "numpy/typing/",
    "numpy/testing/",
    "numpy/array_api/",
    "numpy/core/include/",
)

# numpy.core._add_newdocs registers docstrings on numpy.core._multiarray_tests
# at import time, which imports this extension module even when no test is run.
# Dropping it makes `import numpy` fail on Android with
# "No module named 'numpy.core._multiarray_tests'".
_KEEP_RUNTIME_TEST_MODULES = (
    "numpy/core/_multiarray_tests",
)


def should_drop(name: str) -> bool:
    parts = name.split("/")
    if any(part in ("tests", "test") for part in parts[:-1]):
        return True
    base = parts[-1]
    if base.startswith("test_") and base.endswith((".pyc", ".py")):
        return True
    if name.startswith(_DROP_NUMPY_PREFIXES):
        return True
    if name.endswith(_DROP_EXTENSIONS):
        return True
    if name.endswith(".so") and "_tests" in base:
        if any(name.startswith(prefix) for prefix in _KEEP_RUNTIME_TEST_MODULES):
            return False
        return True
    return False


def prune_archive(path: Path) -> tuple[int, int, int]:
    """Return (original bytes, new bytes, removed entries)."""
    original_size = path.stat().st_size
    temp = path.with_suffix(path.suffix + ".pruned")
    removed = 0
    kept = 0
    try:
        with zipfile.ZipFile(path) as source, zipfile.ZipFile(
            temp, "w", allowZip64=True
        ) as target:
            for info in source.infolist():
                if not info.is_dir() and should_drop(info.filename):
                    removed += 1
                    continue
                if info.is_dir():
                    new_info = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                    new_info.external_attr = info.external_attr
                    target.writestr(new_info, b"")
                else:
                    target.writestr(info, source.read(info.filename))
                kept += 1
        temp.replace(path)
    finally:
        if temp.exists():
            temp.unlink()
    return original_size, path.stat().st_size, removed


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage: prune_python_requirements.py <requirements-dir>")
        return 2
    root = Path(argv[1])
    if not root.exists():
        return 0
    changed = False
    for archive in sorted(root.rglob("requirements-common.imy")):
        old, new, removed = prune_archive(archive)
        print(
            f"[prune-python] {archive}: {old / 1048576:.2f} MB -> "
            f"{new / 1048576:.2f} MB, removed {removed} entries"
        )
        changed = changed or removed > 0
    return 0 if changed or root.exists() else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
