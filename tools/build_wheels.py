#!/usr/bin/env python3
"""Build Android wheels (Python 3.14, arm64: the Kivy process's runtime) for a list of requirements.

    python3 tools/build_wheels.py wanted.txt wheelhouse

One requirement per line (``#`` starts a comment). Each one: its source distribution is downloaded from
PyPI and built with cibuildwheel's Android support. A pure-Python package (cibuildwheel refuses those) is built
as a ``py3-none-any`` wheel instead, which serves both of PyForge's Pythons. A package whose source
distribution is incomplete can name a git source in ``overrides.json`` (see below). A package with a file in recipes/ gets its before-build step (for C libraries it needs).
A failure is reported and does not stop the others. Needs ``pip install cibuildwheel`` and, on the CI runner, the Android SDK.
Exit code: 0 = at least one wheel built (or nothing was asked), 1 = every package failed.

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

BUILD = "cp314-android_arm64_v8a"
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


def build_one(req, work, out):
    """Wheel file names added to `out` for one requirement; raises on failure."""
    from packaging.requirements import Requirement
    name = norm(Requirement(req).name)
    src = Path(work) / "sdist"
    src.mkdir(parents=True, exist_ok=True)
    before = set(src.iterdir())
    subprocess.run([sys.executable, "-m", "pip", "download", "--no-deps", "--no-binary", ":all:", "-d", str(src), req],
                   check=True)
    sdists = [p for p in src.iterdir() if p not in before]
    if not sdists:
        raise RuntimeError("no source distribution downloaded")
    source = sdists[0]
    override = load_overrides().get(name)
    if override:  # the sdist is incomplete: build from the project's git checkout at the same version
        version = sdist_version(source)
        checkout = Path(work) / f"git-{name}"
        tag = override.get("tag", "{version}").format(version=version)
        subprocess.run(["git", "clone", "--depth", "1", "--branch", tag, override["git"], str(checkout)], check=True)
        source = checkout
    names = set(p.name for p in Path(out).glob("*.whl"))
    env = dict(os.environ, CIBW_BUILD=BUILD)
    recipe = load_recipe(name)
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
    find_links = [str(Path(out).resolve())] + [x for x in os.environ.get("PIP_FIND_LINKS", "").split() if x]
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
    if recipe:
        print(f"using recipe recipes/{name}.json", flush=True)
    rc, text = run_tee([sys.executable, "-m", "cibuildwheel", "--platform", "android", "--archs", "arm64_v8a",
                        "--output-dir", str(out), str(source)], env=env)
    if rc != 0:
        if PURE_MARKER in text:
            print(f"{req}: pure Python, building a py3-none-any wheel instead", flush=True)
            return build_pure(source, out)
        raise RuntimeError(f"cibuildwheel exited with {rc}")
    added = sorted(p for p in Path(out).glob("*.whl") if p.name not in names)
    for w in added:
        if not w.name.endswith("-none-any.whl"):
            check_wheel(w)  # a wheel that cannot load on the device must fail here, not on the phone
    return [p.name for p in added]


def main(argv):
    if len(argv) != 3:
        sys.exit(__doc__)
    reqs, out = read_requirements(argv[1]), Path(argv[2])
    out.mkdir(parents=True, exist_ok=True)
    built, failed = [], []
    with tempfile.TemporaryDirectory() as work:
        for req in reqs:
            print(f"\n=== {req} ===", flush=True)
            try:
                built += build_one(req, work, out)
            except Exception as e:  # noqa: report and carry on
                print(f"FAILED {req}: {e}", flush=True)
                failed.append(req)
    print("\nBuilt:", ", ".join(built) or "-")
    print("Failed:", ", ".join(failed) or "-")
    return 1 if reqs and not built else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
