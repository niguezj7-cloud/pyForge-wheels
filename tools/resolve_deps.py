#!/usr/bin/env python3
"""Expand a requirements file with everything those packages need that has to be built.

    python3 tools/resolve_deps.py wanted.txt all.txt

Reads each package's dependencies from PyPI (the release's ``requires_dist``; for a source-only release the
sdist's PKG-INFO), evaluates the environment markers for Android (Python 3.12 and 3.14, arm64) and follows them
all the way down. The output lists, dependencies first:
  * every package you asked for, and
  * every dependency without a pure-Python wheel on PyPI (a compiled or source-only package).
A dependency that already has a pure wheel on PyPI is left out (PyForge installs it from there), and so are the
ones the runtimes provide (kivy, pyjnius, ...). The Build wheels jobs then build the output file, so installing
one package finds the whole tree in your wheels repo.
"""
import email.parser
import io
import json
import re
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

PROVIDED = {"kivy", "pyjnius", "jnius", "android"}  # shipped with the runtimes, never installed from an index
ENVS = [
    {"python_version": v, "python_full_version": v + ".0", "implementation_name": "cpython",
     "platform_python_implementation": "CPython", "implementation_version": v + ".0", "sys_platform": "android",
     "platform_system": "Android", "os_name": "posix", "platform_machine": "aarch64", "platform_release": "",
     "platform_version": ""}
    for v in ("3.12", "3.14")
]


def norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def default_fetch(url):
    return urllib.request.urlopen(url, timeout=60).read()


def read_requirements(path):
    out = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.append(line)
    return out


def pick_release(req, fetch):
    """(version, files) of the newest release satisfying req, or None when PyPI has none."""
    from packaging.version import InvalidVersion, Version
    try:
        data = json.loads(fetch(f"https://pypi.org/pypi/{req.name}/json"))
    except Exception:
        return None
    best = None
    for ver, files in data.get("releases", {}).items():
        try:
            v = Version(ver)
        except InvalidVersion:
            continue
        files = [f for f in files if not f.get("yanked")]
        if not files or (v.is_prerelease and not req.specifier.prereleases):
            continue
        if req.specifier.contains(v, prereleases=True) and (best is None or v > best[0]):
            best = (v, files)
    return (str(best[0]), best[1]) if best else None


def has_pure_wheel(files):
    return any(f["packagetype"] == "bdist_wheel" and f["filename"].endswith("-none-any.whl") for f in files)


def pkg_info_requires(data, filename):
    """Requires-Dist lines from the PKG-INFO inside an sdist."""
    if filename.endswith(".zip"):
        z = zipfile.ZipFile(io.BytesIO(data))
        name = next((n for n in z.namelist() if n.count("/") == 1 and n.endswith("/PKG-INFO")), None)
        text = z.read(name).decode("utf-8", "replace") if name else ""
    else:
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            m = next((m for m in t.getmembers() if m.name.count("/") == 1 and m.name.endswith("/PKG-INFO")), None)
            text = t.extractfile(m).read().decode("utf-8", "replace") if m else ""
    return email.parser.Parser().parsestr(text).get_all("Requires-Dist") or []


def requires_of(req, version, files, fetch):
    """Raw Requires-Dist strings of one release."""
    try:
        info = json.loads(fetch(f"https://pypi.org/pypi/{req.name}/{version}/json"))["info"]
        if info.get("requires_dist") is not None:
            return info["requires_dist"]
    except Exception:
        pass
    sdist = next((f for f in files if f["packagetype"] == "sdist"), None)
    if sdist:
        try:
            return pkg_info_requires(fetch(sdist["url"]), sdist["filename"])
        except Exception:
            pass
    return []


def wanted_on_android(dep, extras):
    """True when the dependency applies on Android for at least one of the two Pythons."""
    if dep.marker is None:
        return True
    return any(dep.marker.evaluate(dict(env, extra=extra)) for env in ENVS for extra in [""] + sorted(extras))


def resolve(requirements, fetch=default_fetch, log=print):
    """Ordered requirement lines to build, dependencies first."""
    from packaging.requirements import Requirement
    order, specs, names, state = [], {}, {}, {}  # state: 1 = in progress, 2 = done
    asked = set()

    def visit(req, top, parent=None):
        key = norm(req.name)
        specs.setdefault(key, set())
        if str(req.specifier):
            specs[key].add(str(req.specifier))
        names.setdefault(key, req.name)
        if top:
            asked.add(key)
        if key in PROVIDED or state.get(key):
            return
        if key.startswith("chaquopy-"):  # Chaquopy's own native-library packages: not on PyPI, only on its index
            log(f"{req.name}: Chaquopy's own library package, not buildable from PyPI, skipped")
            state[key] = 2
            return
        state[key] = 1
        rel = pick_release(req, fetch)
        if rel is None:
            log(f"{req.name}: not found on PyPI, listed as is" + (f" (needed by {parent})" if parent else ""))
            if key in asked:
                order.append(key)
            state[key] = 2
            return
        version, files = rel
        for raw in requires_of(req, version, files, fetch):
            try:
                dep = Requirement(raw)
            except Exception:
                continue
            if wanted_on_android(dep, req.extras):
                visit(dep, False, req.name)
        if key in asked or not has_pure_wheel(files):
            order.append(key)
        else:
            log(f"{req.name} {version}: pure wheel on PyPI, not built")
        state[key] = 2

    for line in requirements:
        visit(Requirement(line), True)
    out = []
    for key in order:
        if key not in [norm(n.split()[0]) for n in out]:
            joined = ",".join(sorted(specs[key]))
            out.append(f"{names[key]}{joined}")
    return out


def main(argv):
    if len(argv) != 3:
        sys.exit(__doc__)
    reqs = read_requirements(argv[1])
    out = resolve(reqs)
    Path(argv[2]).write_text("".join(line + "\n" for line in out), encoding="utf-8")
    extra = len(out) - len(reqs)
    print(f"{len(reqs)} requested, {max(extra, 0)} dependencies to build as well:")
    print("".join(f"  {line}\n" for line in out), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
