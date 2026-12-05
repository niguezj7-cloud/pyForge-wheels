"""Reuse wheels that earlier runs already built and published, instead of building them again.

Used by build_wheels.py (Kivy, Python 3.14) and build_chaquopy_wheels.py (Python 3.12). The workflow downloads the
wheels of the gh-pages index into a folder (existing/); a requirement is skipped when that folder (or this run's
wheelhouse) already holds a wheel of the same package at exactly the version that would be built now.
PYFORGE_FORCE (workflow input "force") names packages to rebuild anyway ("all" = everything): needed after a recipe
changes, because an existing wheel is trusted as is.
"""
import os
import re
from pathlib import Path


def norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def forced(name, force=None):
    """True when `name` is listed in PYFORGE_FORCE (or `force`), or the list says 'all'."""
    raw = os.environ.get("PYFORGE_FORCE", "") if force is None else force
    names = {norm(x) for x in re.split(r"[\s,]+", raw) if x}
    return "all" in names or norm(name) in names


def find_existing(name, version, folders, py_tag):
    """Path of a built wheel of name==version usable by this Python, or None.

    py_tag is 'cp314' or 'cp312'. A usable wheel is an arm64 Android wheel of that Python, or a pure py3-none-any one."""
    from packaging.version import InvalidVersion, Version
    try:
        wanted = Version(version)
    except InvalidVersion:
        return None
    for folder in folders:
        if not folder or not Path(folder).is_dir():
            continue
        for wheel in sorted(Path(folder).glob("*.whl")):
            parts = wheel.name[:-len(".whl")].split("-")
            if len(parts) < 5 or norm(parts[0]) != norm(name):
                continue
            python_tag, abi_tag, platform_tag = parts[-3:]
            try:
                if Version(parts[1]) != wanted:
                    continue
            except InvalidVersion:
                continue
            android = platform_tag.startswith("android_") and "arm64_v8a" in platform_tag and python_tag == py_tag
            pure = platform_tag == "any" and abi_tag == "none"
            if android or pure:
                return wheel
    return None
