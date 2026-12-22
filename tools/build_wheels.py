#!/usr/bin/env python3
"""Build Android wheels (Python 3.14, arm64: the Kivy process's runtime) for a list of requirements.

    python3 tools/build_wheels.py wanted.txt wheelhouse [existing]

One requirement per line (``#`` starts a comment). Each one: its source distribution is downloaded from
PyPI and built with cibuildwheel's Android support. A pure-Python package (cibuildwheel refuses those) is built
as a ``py3-none-any`` wheel instead, which serves both of PyForge's Pythons. A package whose source
distribution is incomplete can name a git source in ``overrides.json`` (see below). A package with a file in recipes/ gets its before-build step (for C libraries it needs).
A package whose wheel (same version) is already in the optional `existing` folder (the wheels published by earlier runs) is not built again; PYFORGE_FORCE=name[,name]|all rebuilds it (see tools/reuse.py).
A failure is reported and does not stop the others. Needs ``pip install cibuildwheel`` and, on the CI runner, the Android SDK.
Exit code: 0 = at least one wheel built or reused (or nothing was asked), 1 = every package failed.

overrides.json: {"pillow": {"git": "https://github.com/python-pillow/Pillow.git", "tag": "{version}"}}
(the sdist of such a package lacks files its build needs; the tag is the version found on PyPI).
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from reuse import find_existing, forced

BUILD = "cp314-android_arm64_v8a"
PY_TAG = "cp314"
PURE_MARKER = "pure Python wheel was generated"  # cibuildwheel's message for a package with nothing to compile


def norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def read_requirements(path):
    out = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.append(line)
    return out


def load_overrides(path="overrides.json"):
    """{normalized name: {"git": url, "tag": template}}; an absent file means none."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return {norm(k): v for k, v in data.items() if isinstance(v, dict)}


RECIPES = Path(__file__).resolve().parent.parent / "recipes"


def load_recipe(name, folder=None):
    """recipes/<name>.json as a dict of cibuildwheel settings ({} when the package has none)."""
    folder = Path(folder or RECIPES)
    try:
        data = json.loads((folder / f"{norm(name)}.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return {k: v.replace("{recipes}", str(folder.resolve())) for k, v in data.items() if isinstance(v, str)}


def read_pyproject(source):
    """Text of pyproject.toml from an sdist file (.tar.gz / .zip) or a checkout folder ('' when it cannot be read)."""
    import tarfile
    import zipfile
    source = Path(source)
    try:
        if source.is_dir():
            return (source / "pyproject.toml").read_text(encoding="utf-8")
        if source.suffix == ".zip":
            with zipfile.ZipFile(source) as z:
                member = next((n for n in z.namelist() if n.count("/") == 1 and n.endswith("/pyproject.toml")), None)
                return z.read(member).decode("utf-8", "replace") if member else ""
        with tarfile.open(source) as t:
            member = next((m for m in t.getmembers()
                           if m.name.count("/") == 1 and m.name.endswith("/pyproject.toml")), None)
            return t.extractfile(member).read().decode("utf-8", "replace") if member else ""
    except (OSError, tarfile.TarError, zipfile.BadZipFile):
        return ""


def build_backend(source):
    """build-system.build-backend of an sdist file or a checkout folder ('' when it cannot be read)."""
    m = re.search(r"""^\s*build-backend\s*=\s*["']([^"']+)["']""", read_pyproject(source), re.M)
    return m.group(1) if m else ""


# cibuildwheel's Android support installs the Android wheel of these packages, at the very version the build
# environment got, before building a package that needs them at build time (its "xbuild-files" table).
XBUILD_PACKAGES = {"numpy"}


def xbuild_pins(source):
    """[(name, version)] for build requirements of `source` on an XBUILD_PACKAGES package pinned to one exact version.

    A project can pin its build-time numpy (opencv-python: numpy==2.3.2). cibuildwheel then needs the Android wheel
    of exactly that version, which an unrelated, newer numpy wheel does not satisfy. An unpinned requirement is left
    alone: the newest release is built, as the dependency order already does."""
    try:
        import tomllib
        from packaging.requirements import InvalidRequirement, Requirement
        requires = tomllib.loads(read_pyproject(source)).get("build-system", {}).get("requires", [])
    except Exception:  # noqa: no tomllib (Python < 3.11), broken file, ...: nothing to pin
        return []
    pins = []
    for text in requires:
        try:
            req = Requirement(text)
        except InvalidRequirement:
            continue
        if norm(req.name) not in XBUILD_PACKAGES:
            continue
        if req.marker and not req.marker.evaluate({"python_version": "3.14", "python_full_version": "3.14.0"}):
            continue
        specs = list(req.specifier)
        if len(specs) == 1 and specs[0].operator in ("==", "===") and "*" not in specs[0].version:
            pins.append((norm(req.name), specs[0].version))
    return pins


def apply_auto_defaults(recipe, backend):
    """The settings every package of a kind needs, added to its recipe: (recipe, notes to print).

    meson-python packages (numpy, pandas, scipy, ...) must link libpython: recipes/meson-libpython.sh (before_build)
    writes a meson cross file and setup-args=--cross-file=... passes it. A recipe only adds what is special about its
    package. {"auto": "off"} in a recipe turns this off (then the recipe must do everything itself)."""
    recipe = dict(recipe)
    if recipe.get("auto") == "off":
        return recipe, ["auto defaults are off for this package"]
    notes = []
    if backend == "mesonpy":
        helper = f"bash {RECIPES.resolve()}/meson-libpython.sh"
        before = recipe.get("before_build", "")
        if "meson-libpython.sh" not in before:
            recipe["before_build"] = f"{helper} && {before}" if before else helper
            notes.append("meson-python package: linking libpython through recipes/meson-libpython.sh")
        settings = recipe.get("config_settings", "")
        if "{libpython_cross}" not in settings:
            recipe["config_settings"] = (settings + " " if settings else "") + "setup-args=--cross-file={libpython_cross}"
            if not settings:
                notes.append("meson-python package: the project's own config-settings are replaced by the cross-file "
                             "setting (add them to a recipe's config_settings if needed)")
    return recipe, notes


def sdist_version(filename):
    """'pillow-13.0.0.tar.gz' -> '13.0.0'."""
    stem = re.sub(r"\.(tar\.gz|tar\.bz2|tar\.xz|tgz|zip)$", "", Path(filename).name)
    return stem.rsplit("-", 1)[1]


def run_tee(cmd, env=None, cwd=None):
    """Run, echo the output as it comes, and also return it: (exit code, text)."""
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                         env=env, cwd=cwd)
    lines = []
    for line in p.stdout:
        print(line, end="", flush=True)
        lines.append(line)
    p.wait()
    return p.returncode, "".join(lines)


def build_pure(source, out):
    """py3-none-any wheel of a pure-Python source (sdist file or folder); raises if it is not pure."""
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps", "-w", tmp, str(source)], check=True)
        wheels = sorted(Path(tmp).glob("*.whl"))
        if not wheels or not all(w.name.endswith("-none-any.whl") for w in wheels):
            raise RuntimeError("not a pure-Python package after all: " + ", ".join(w.name for w in wheels))
        for w in wheels:
            shutil.copy2(w, Path(out) / w.name)
        return [w.name for w in wheels]


def needed_libs(wheel):
    """{extension file: [NEEDED library names]} of every .so in a wheel (uses binutils' readelf)."""
    import zipfile
    result = {}
    with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(wheel) as z:
        for member in z.namelist():
            if not member.endswith(".so"):
                continue
            target = Path(tmp) / Path(member).name
            target.write_bytes(z.read(member))
            res = subprocess.run(["readelf", "-d", str(target)], capture_output=True, text=True)
            result[member] = re.findall(r"\(NEEDED\)\s+Shared library: \[([^\]]+)\]", res.stdout)
    return result


# Libraries every Android device (or the Kivy runtime) provides; anything else a wheel needs must sit inside the wheel.
SYSTEM_LIBS = re.compile(r"^(libc|libm|libdl|liblog|libz|libpython3[\d.]*|libandroid|libGLESv\d|libEGL|libOpenSLES|"
                         r"libstdc\+\+|libc\+\+_shared|libjnigraphics|libmediandk|libvulkan)\.so(\.\d+)*$")


def check_wheel(wheel):
    """Raise when an extension in the wheel needs a shared library nobody will provide (e.g. libffi.so).

    A library the repair step bundled (e.g. cffi.libs/libffi-c0159df4.so) is provided: it sits in the wheel."""
    import zipfile
    with zipfile.ZipFile(wheel) as z:
        bundled = {Path(n).name for n in z.namelist() if n.endswith(".so")}
    bad = {}
    for member, libs in needed_libs(wheel).items():
        missing = [l for l in libs if not SYSTEM_LIBS.match(l) and l not in bundled]
        if missing:
            bad[member] = missing
    if bad:
        raise RuntimeError(f"{Path(wheel).name} needs libraries the device does not have: {bad}")


def forced_pin_done(dep, version, done_pins):
    """True when this run already tried to build dep==version (so a failed attempt is not repeated for each package)."""
    key = (dep, version)
    if key in done_pins:
        return True
    done_pins.add(key)
    return False


def build_one(req, work, out, existing=None, reused=None, done_pins=None):
    """Wheel file names added to `out` for one requirement; raises on failure.

    A wheel of the same version found in `existing` (or already in `out`) is reused instead: its name is appended to
    `reused` and nothing is built. A build requirement pinned to one numpy version is built first (xbuild_pins)."""
    done_pins = set() if done_pins is None else done_pins
    from packaging.requirements import Requirement
    name = norm(Requirement(req).name)
    src = Path(tempfile.mkdtemp(prefix=f"sdist-{name}-", dir=work))  # own folder: pip skips a file it already has
    before = set(src.iterdir())
    subprocess.run([sys.executable, "-m", "pip", "download", "--no-deps", "--no-binary", ":all:", "-d", str(src), req],
                   check=True)
    sdists = [p for p in src.iterdir() if p not in before]
    if not sdists:
        raise RuntimeError("no source distribution downloaded")
    source = sdists[0]
    version = sdist_version(source)
    if not forced(name):
        have = find_existing(name, version, [existing, out], PY_TAG)
        if have:
            print(f"{name} {version}: reusing {have.name} (built earlier; PYFORGE_FORCE={name} rebuilds it)", flush=True)
            if reused is not None:
                reused.append(have.name)
            return []
    pin_wheels = []
    for dep, dep_version in xbuild_pins(source):
        if not find_existing(dep, dep_version, [existing, out], PY_TAG) and not forced_pin_done(dep, dep_version, done_pins):
            print(f"{name} {version} builds against {dep}=={dep_version}: building that Android wheel first", flush=True)
            pin_wheels += build_one(f"{dep}=={dep_version}", work, out, existing, reused, done_pins)
    override = load_overrides().get(name)
    if override:  # the sdist is incomplete: build from the project's git checkout at the same version
        checkout = Path(work) / f"git-{name}"
        tag = override.get("tag", "{version}").format(version=version)
        subprocess.run(["git", "clone", "--depth", "1", "--branch", tag, override["git"], str(checkout)], check=True)
        source = checkout
    names = set(p.name for p in Path(out).glob("*.whl"))
    env = dict(os.environ, CIBW_BUILD=BUILD)
    recipe = load_recipe(name)
    has_recipe = bool(recipe)
    recipe, notes = apply_auto_defaults(recipe, build_backend(source))
    for note in notes:
        print(f"auto: {note}", flush=True)
    if recipe.get("before_all"):  # replaces the package's own [tool.cibuildwheel] before-all
        env["CIBW_BEFORE_ALL"] = recipe["before_all"]
    if recipe.get("before_build"):
        env["CIBW_BEFORE_BUILD"] = recipe["before_build"]
    if recipe.get("environment"):
        env["CIBW_ENVIRONMENT"] = recipe["environment"]
    if recipe.get("config_settings"):  # replaces the package's own [tool.cibuildwheel] config-settings
        env["CIBW_CONFIG_SETTINGS"] = recipe["config_settings"]
    # Android tests need an emulator, and projects such as numpy and pandas configure test commands: never run them.
    env["CIBW_TEST_SKIP"] = "*"
    # Wheels built earlier in this run (a package's dependencies come first) are what cibuildwheel's
    # "Installing xbuild-files for numpy" and the build requirements must find, e.g. pandas needs numpy's Android wheel.
    find_links = [str(Path(out).resolve())] + ([str(Path(existing).resolve())] if existing else []) + \
        [x for x in os.environ.get("PIP_FIND_LINKS", "").split() if x]
    env["PIP_FIND_LINKS"] = " ".join(find_links)
    # Every wheel goes through recipes/repair.sh: libraries a recipe built (listed in the PYFORGE_LIBDIRS file) are
    # bundled into the wheel. A recipe can replace the whole command with a "repair_wheel" entry.
    # meson packages: recipes/meson-libpython.sh writes this cross file (before_build); recipes pass it as {libpython_cross}
    libpython_cross = (Path(work) / f"meson-libpython-{name}.cross").resolve()
    env["PYFORGE_MESON_CROSS"] = str(libpython_cross)
    for key in ("CIBW_BEFORE_BUILD", "CIBW_CONFIG_SETTINGS"):
        if key in env:
            env[key] = env[key].replace("{libpython_cross}", str(libpython_cross))
    libdirs = Path(work) / f"libdirs-{name}.txt"
    libdirs.write_text("", encoding="utf-8")
    env["PYFORGE_LIBDIRS"] = str(libdirs)
    env["CIBW_REPAIR_WHEEL_COMMAND"] = recipe.get("repair_wheel") or \
        f"bash {RECIPES.resolve()}/repair.sh {{wheel}} {{dest_dir}} {{ldpaths}}"
    if has_recipe:
        print(f"using recipe recipes/{name}.json", flush=True)
    rc, text = run_tee([sys.executable, "-m", "cibuildwheel", "--platform", "android", "--archs", "arm64_v8a",
                        "--output-dir", str(out), str(source)], env=env)
    if rc != 0:
        if PURE_MARKER in text:
            print(f"{req}: pure Python, building a py3-none-any wheel instead", flush=True)
            return pin_wheels + build_pure(source, out)
        try:
            from diagnose_log import report
            report(text)  # point at the likely cause and the recipe line that usually fixes it
        except Exception as e:  # noqa: a diagnosis problem must never hide the build failure
            print(f"(could not analyse the log: {e})", flush=True)
        raise RuntimeError(f"cibuildwheel exited with {rc}")
    added = sorted(p for p in Path(out).glob("*.whl") if p.name not in names)
    for w in added:
        if not w.name.endswith("-none-any.whl"):
            check_wheel(w)  # a wheel that cannot load on the device must fail here, not on the phone
    return pin_wheels + [p.name for p in added]


def main(argv):
    if len(argv) not in (3, 4):
        sys.exit(__doc__)
    reqs, out = read_requirements(argv[1]), Path(argv[2])
    existing = Path(argv[3]) if len(argv) == 4 else None
    out.mkdir(parents=True, exist_ok=True)
    built, reused, failed = [], [], []
    with tempfile.TemporaryDirectory() as work:
        for req in reqs:
            print(f"\n=== {req} ===", flush=True)
            try:
                built += build_one(req, work, out, existing, reused)
            except Exception as e:  # noqa: report and carry on
                print(f"FAILED {req}: {e}", flush=True)
                failed.append(req)
    print("\nBuilt:", ", ".join(built) or "-")
    print("Reused (already built earlier):", ", ".join(reused) or "-")
    print("Failed:", ", ".join(failed) or "-")
    return 1 if reqs and not built and not reused else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
