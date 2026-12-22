#!/usr/bin/env python3
"""Build Android wheels for Chaquopy's Python 3.12 (PyForge's own interpreter), arm64, with Chaquopy's build-wheel.py.

    python3 tools/build_chaquopy_wheels.py wanted.txt wheelhouse path/to/chaquopy-checkout [existing]

The tool lives in the Chaquopy repository (server/pypi/build-wheel.py, documented in README-old.md there). It
takes a recipe directory per package: for each requirement this writes a minimal one (``meta.yaml`` with the
name and the newest matching PyPI version; the sources are then taken from PyPI), runs the tool and copies the
wheel to the output folder. A failure is reported and does not stop the others. Needs Linux x86-64, the Android
SDK (ANDROID_HOME), ``patch``, ``patchelf``, the tool's requirements.txt and the Chaquopy target downloaded
(see .github/workflows/build-wheels.yml). Packages whose own build needs other compiled packages (scipy needs
numpy, say) need those built first and put in the checkout's ``server/pypi/dist/<name>``.
Where Chaquopy's own checkout already has a recipe for a package, that recipe is used as is (it pins the version its
patches fit and lists the C libraries it needs); a requirement that version doesn't satisfy is reported.
Pure-Python packages are skipped here: build_wheels.py (the kivy job) makes their ``py3-none-any`` wheel,
which serves both Pythons. overrides.json (see build_wheels.py) can name a git source for a package.
Exit code: 0 = at least one wheel built or skipped (or nothing was asked), 1 = every package failed.
"""
import io
import json
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

from reuse import find_existing, forced

NATIVE_INDEX = "https://chaquo.com/pypi-13.1/"  # what PyForge's Pip also reads
PYTHON = "3.12"
PY_TAG = "cp312"
ABI = "arm64-v8a"


def norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def load_overrides(path="overrides.json"):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return {norm(k): v for k, v in data.items() if isinstance(v, dict)}


def read_requirements(path):
    out = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.append(line)
    return out


def newest_release(req_text, fetch=None):
    """(name, version, sdist url): the newest PyPI release with a source distribution that satisfies the requirement."""
    from packaging.requirements import Requirement
    from packaging.version import InvalidVersion, Version
    req = Requirement(req_text)
    fetch = fetch or (lambda url: urllib.request.urlopen(url, timeout=60).read())
    data = json.loads(fetch(f"https://pypi.org/pypi/{req.name}/json"))
    best = None
    for ver, files in data.get("releases", {}).items():
        try:
            v = Version(ver)
        except InvalidVersion:
            continue
        if v.is_prerelease and not req.specifier.prereleases:
            continue
        if not req.specifier.contains(v, prereleases=True):
            continue
        sdist = next((f for f in files if f["packagetype"] == "sdist" and not f.get("yanked")), None)
        if sdist is None:
            continue
        if best is None or v > best[0]:
            best = (v, sdist.get("url", ""))
    if best is None:
        raise RuntimeError(f"no source release of {req.name} matches {req.specifier or 'any version'}")
    return req.name, str(best[0]), best[1]


def newest_version(req_text, fetch=None):
    """(name, version) of newest_release."""
    name, version, _ = newest_release(req_text, fetch)
    return name, version


COMPILED_SUFFIXES = (".c", ".cc", ".cpp", ".cxx", ".pyx", ".pxd", ".rs", ".f", ".f90", ".f95", ".pyf")
COMPILED_NAMES = {"cargo.toml", "cmakelists.txt", "meson.build"}
SKIP_DIRS = {"doc", "docs", "test", "tests", "example", "examples"}


def looks_pure(member_names):
    """True when a source distribution has nothing to compile (no C/C++/Cython/Rust/Fortran sources)."""
    for n in member_names:
        parts = n.replace("\\", "/").split("/")[1:]  # drop the top folder
        if not parts or any(p.lower() in SKIP_DIRS for p in parts[:-1]):
            continue
        base = parts[-1].lower()
        if base in COMPILED_NAMES or base.endswith(COMPILED_SUFFIXES):
            return False
    return True


def sdist_names(data, filename):
    """File names inside a downloaded sdist (.tar.gz/.tgz/.zip)."""
    if filename.endswith(".zip"):
        return zipfile.ZipFile(io.BytesIO(data)).namelist()
    with tarfile.open(fileobj=io.BytesIO(data)) as t:
        return t.getnames()


def on_chaquopy_index(name, version, fetch=None):
    """True when Chaquopy's own index serves this version as an Android cp312 arm64 wheel (PyForge installs it from there)."""
    import html.parser

    class Links(html.parser.HTMLParser):
        def __init__(self):
            super().__init__()
            self.links = []

        def handle_starttag(self, tag, attrs):
            if tag == "a":
                self.links += [v for k, v in attrs if k == "href" and v]

    fetch = fetch or (lambda url: urllib.request.urlopen(url, timeout=60).read())
    try:
        page = fetch(f"{NATIVE_INDEX}{norm(name)}/").decode("utf-8", "replace")
    except Exception:
        return False
    p = Links()
    p.feed(page)
    for href in p.links:
        fn = href.partition("#")[0].rsplit("/", 1)[-1]
        parts = fn[:-4].split("-") if fn.endswith(".whl") else []
        if len(parts) >= 5 and parts[1] == version and "cp312" in parts[-3] and "android" in parts[-1] \
                and parts[-1].endswith("arm64_v8a"):
            return True
    return False


def existing_recipe_version(pypi_dir, name):
    """Version pinned by Chaquopy's own recipe for this package, or None when the checkout has no recipe for it.

    Chaquopy ships tested recipes (patches, the C libraries a package needs, a version the patches fit) for the hard
    packages: numpy, opencv, cffi, ... Overwriting one with a generated recipe loses all of that."""
    f = Path(pypi_dir) / "packages" / norm(name) / "meta.yaml"
    if not f.is_file():
        return None
    text = f.read_text(encoding="utf-8")
    m = (re.search(r"\{%-?\s*set\s+version\s*=\s*[\"']([^\"']+)[\"']", text)
         or re.search(r"^\s*version:\s*[\"']?([^\"'\s{#]+)", text, re.M))
    return m.group(1) if m else ""


def write_recipe(pypi_dir, name, version, git=None, tag=None):
    d = Path(pypi_dir) / "packages" / norm(name)
    d.mkdir(parents=True, exist_ok=True)
    text = f"package:\n  name: {norm(name)}\n  version: \"{version}\"\n\n"
    if git:  # the sdist is incomplete: build from the project's git checkout
        text += f"source:\n  git_url: {git}\n  git_rev: \"{tag or version}\"\n\n"
    (d / "meta.yaml").write_text(text + "build:\n  number: 0\n", encoding="utf-8")
    return d


def build_one(req, pypi_dir, out, existing=None):
    """Wheel names copied to `out` for one requirement; None when there is nothing to build; raises on failure.

    A wheel of the same version in `existing` (the wheels published earlier) is reused: it goes into the tool's
    dist folder, where a later package that needs it finds it, and nothing is built or copied to `out`."""
    from packaging.requirements import Requirement
    pypi_dir = Path(pypi_dir)
    wanted = Requirement(req)
    override = load_overrides().get(norm(wanted.name))
    have = existing_recipe_version(pypi_dir, wanted.name)
    if have is not None:  # Chaquopy's own recipe: use it as is, at the version it pins
        name, override = wanted.name, None  # overrides.json must not replace a tested Chaquopy recipe
        if have and not wanted.specifier.contains(have, prereleases=True):
            raise RuntimeError(f"Chaquopy's own recipe builds {name} {have}, which does not satisfy "
                               f"{wanted.specifier}; a newer version needs a newer recipe from Chaquopy")
        if have and on_chaquopy_index(name, have):
            print(f"{name} {have} (Chaquopy's recipe) is already on Chaquopy's index: PyForge installs it from there",
                  flush=True)
            return None
        print(f"using Chaquopy's own recipe for {name} {have}", flush=True)
    else:
        name, version, sdist = newest_release(req)
        if not override and on_chaquopy_index(name, version):
            print(f"{name} {version} is already on Chaquopy's index: nothing to build for PyForge's own Python",
                  flush=True)
            return None
        if not override and sdist:
            data = urllib.request.urlopen(sdist, timeout=120).read()
            if looks_pure(sdist_names(data, sdist)):
                print(f"{name} {version} is pure Python: the kivy job builds its py3-none-any wheel "
                      "(it serves both Pythons)", flush=True)
                return None
        if override:
            tag = override.get("tag", "{version}").format(version=version)
            write_recipe(pypi_dir, name, version, override["git"], tag)
        else:
            write_recipe(pypi_dir, name, version)
    version_now = have if have is not None else version  # the version about to be built
    dist = pypi_dir / "dist"
    if version_now and not forced(name):
        done = find_existing(name, version_now, [existing, out], PY_TAG)
        if done:
            print(f"{name} {version_now}: reusing {done.name} (built earlier; PYFORGE_FORCE={name} rebuilds it)",
                  flush=True)
            target = dist / norm(name)
            target.mkdir(parents=True, exist_ok=True)
            shutil.copy2(done, target / done.name)
            return None
    before = set(dist.rglob("*.whl")) if dist.exists() else set()
    subprocess.run([sys.executable, "build-wheel.py", "--python", PYTHON, "--abi", ABI, norm(name)],
                   cwd=pypi_dir, check=True)
    new = sorted(set(dist.rglob("*.whl")) - before)
    if not new:
        raise RuntimeError("the tool finished but produced no wheel")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    for w in new:
        shutil.copy2(w, out / w.name)
    return [w.name for w in new]


def main(argv):
    if len(argv) not in (4, 5):
        sys.exit(__doc__)
    reqs, out, checkout = read_requirements(argv[1]), Path(argv[2]), Path(argv[3])
    existing = Path(argv[4]) if len(argv) == 5 else None
    pypi_dir = checkout / "server" / "pypi"
    out.mkdir(parents=True, exist_ok=True)
    built, skipped, failed = [], [], []
    for req in reqs:
        print(f"\n=== {req} (Chaquopy {PYTHON}) ===", flush=True)
        try:
            got = build_one(req, pypi_dir, out, existing)
            if got is None:
                skipped.append(req)
            else:
                built += got
        except Exception as e:  # noqa: report and carry on
            print(f"FAILED {req}: {e}", flush=True)
            failed.append(req)
    print("\nBuilt:", ", ".join(built) or "-")
    print("Skipped (pure Python, already on Chaquopy, or built earlier):", ", ".join(skipped) or "-")
    print("Failed:", ", ".join(failed) or "-")
    return 1 if reqs and not built and not skipped else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
