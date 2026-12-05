#!/usr/bin/env python3
"""Read a failed build log and say what usually fixes it.

    python tools/diagnose_log.py LOG.txt|LOGS.zip      (a GitHub "Download log archive" zip works too)

build_wheels.py also calls report() on every failed package, so the hint appears in the workflow log itself.
The first match is usually the root cause: later errors (for example meson's "Function `sin` not found") are often
fallout from it. A hint is a lead, not a verdict: read the quoted line.
"""
import re
import sys
import zipfile

ANSI = re.compile(r"\x1b\[[0-9;]*m")
STAMP = re.compile(r"^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z ")

# Functions the C library has only in newer Android than the API 24 the wheels target.
NEW_LIBC = {"backtrace", "backtrace_symbols", "backtrace_symbols_fd", "aligned_alloc", "posix_spawn", "getloadavg",
            "mbrtoc16", "mbrtoc32", "c16rtomb", "c32rtomb", "sync_file_range", "pthread_cond_clockwait",
            "glob", "globfree", "fexecve", "getentropy"}

# (name, regex on one line, advice; {1} is the first group). Order matters: earlier = more fundamental.
RULES = [
    ("libpython not linked (meson)",
     r"undefined symbol: (Py\w+|_Py\w+)",
     "Android extensions must link libpython3.x.so. meson-python packages get this automatically (before_build "
     "recipes/meson-libpython.sh + setup-args=--cross-file={libpython_cross}); if this package is not detected as "
     "meson-python, add both lines to its recipe. For setuptools packages check that LDFLAGS reached the build."),
    ("cannot run a test program while cross-compiling",
     r"Can not run test applications in this cross environment|exe_wrapper|cannot run (?:a )?(?:test|executable)",
     "The build tries to RUN a probe. Look at the meson.build line named just above and provide the answer in a cross "
     "file: recipes/numpy-android.cross does it for numpy (longdouble_format = 'IEEE_QUAD_LE'); pass yours with "
     "setup-args=--cross-file={recipes}/<name>.cross in the recipe's config_settings."),
    ("library missing at link time",
     r"ld(?:\.lld)?: error: unable to find library -l([\w.+-]+)",
     "-l{1} is not in the NDK or the Python prefix. If it is a native dependency, build it for Android in the recipe's "
     "before_build (see recipes/libffi.sh) and append its lib folder to $PYFORGE_LIBDIRS so repair.sh bundles it. "
     "If it is python3.x, a meson/-L problem: see recipes/meson-libpython.sh."),
    ("native dependency not found by pkg-config / meson",
     r"Dependency \"([\w.+-]+)\" not found|Package ([\w.+-]+) was not found in the pkg-config search path",
     "A native library ({1}) is missing for Android. Build it in before_build (recipes/libffi.sh is a template: "
     "--host=$CIBW_HOST_TRIPLET --prefix=$PREFIX), make sure its .pc file is under $PREFIX/lib/pkgconfig, and add "
     "$PREFIX/lib to $PYFORGE_LIBDIRS to bundle the .so. If the dependency is optional, disable it with the project's "
     "own switch in config_settings."),
    ("header missing",
     r"fatal error: '?([\w./+-]+\.h)'? file not found",
     "{1} is not in the NDK sysroot or the Python prefix: a native dependency headers are missing. Build the library "
     "in before_build and put its include folder on CFLAGS via the recipe's \"environment\" (CIBW_ENVIRONMENT)."),
    ("package's own before-build / config does not work on Android",
     r"No matching distribution found for (?:scipy-)?openblas",
     "The project's own [tool.cibuildwheel] runs a Linux/macOS step (here a BLAS download). Override it in the recipe: "
     "\"before_build\": \"true\" and, for BLAS, the project's no-BLAS switch in config_settings "
     "(numpy: setup-args=-Dallow-noblas=true)."),
    ("dependency's Android wheel is not available",
     r"pip', 'install', '--only-binary=:all:', '--target', '[^']*xbuild_files'.*?'--no-deps', '([\w.=<>!~-]+)'|"
     r"Installing xbuild-files for ([A-Za-z0-9_-]+)",
     "cibuildwheel needs the Android wheel of {1} (that exact version, the one in the package's build requirements) "
     "before the build starts. build_wheels.py builds a pinned numpy first by itself; otherwise make sure that "
     "version is built earlier in the run (wanted.txt / tools/resolve_deps.py order), and that its own build succeeded."),
    ("wheel needs a library the device does not have",
     r"needs libraries the device does not have: (.+)",
     "A shared library is neither on the device nor inside the wheel. Build it in before_build and append its lib "
     "folder to $PYFORGE_LIBDIRS: repair.sh then bundles it as <package>.libs/. Or link it statically."),
    ("library function missing on the target Android level",
     r"ld(?:\.lld)?: error: undefined symbol: (?!main\b|_start\b)([A-Za-z_]\w*)",
     None),  # handled below: libc function vs. something else
    ("Python.h or build requirement missing",
     r"ModuleNotFoundError: No module named '([\w.]+)'",
     "A build requirement ({1}) is not installed in the build environment (cibuildwheel builds with --no-isolation "
     "and installs the requirements it can): add it to the recipe's before_build with `pip install {1}`."),
]


def clean(text):
    return "\n".join(STAMP.sub("", ANSI.sub("", line)) for line in text.splitlines())


def advice_for(name, match, rule_advice):
    groups = [g for g in match.groups() if g] or [""]
    first = groups[0]
    if rule_advice is not None:
        return rule_advice.replace("{1}", first)
    if first in NEW_LIBC:
        return (f"{first}() exists in Android's libc only from a newer API than the wheels' API 24, so even if it "
                f"linked it would fail to load on older phones. Switch off the code that calls it with a before_build "
                f"patch (recipes/numpy-no-backtrace.sh is a template) or pick a package version without it.")
    return (f"{first} is undefined at link time. If it is a libc/libm function, check whether the NDK has it at API 24 "
            f"(then a before_build patch, as recipes/numpy-no-backtrace.sh does); if it is from another library, "
            f"link that library (cross file link args, see recipes/meson-libpython.sh).")


# Lines that mark a real failure. Meson's configure step and cibuildwheel print many harmless probe failures
# ("unable to find library -lopenblas", "dependency ... found: NO") on a build that goes on to succeed, so the rules
# only look near one of these lines, not everywhere in the log.
ANCHOR = re.compile(r"^FAILED: |\bERROR: |^Error: cibuildwheel|##\[error\]|needs libraries the device does not have")
WINDOW_BEFORE, WINDOW_AFTER = 60, 40


def diagnose(text):
    """[(line number, rule name, the log line, advice)] — one entry per rule, at its first occurrence near a failure."""
    lines = clean(text).splitlines()
    anchors = [i for i, line in enumerate(lines) if ANCHOR.search(line)]
    near = set()
    for i in anchors:
        near.update(range(max(0, i - WINDOW_BEFORE), min(len(lines), i + WINDOW_AFTER + 1)))
    found = []
    for name, pattern, rule_advice in RULES:
        rx = re.compile(pattern)
        for i in sorted(near):
            m = rx.search(lines[i])
            if m:
                found.append((i + 1, name, lines[i].strip()[:200], advice_for(name, m, rule_advice)))
                break
    # Many link probes failing on libpython means the -L folder was lost (something replaced LDFLAGS).
    probes = [i for i, line in enumerate(lines) if re.search(r"unable to find library -lpython3", line)]
    if len(probes) >= 3:
        found = [f for f in found if f[1] != "library missing at link time" or "-lpython3" not in f[2]]
        found.append((probes[0] + 1, "libpython not found by every link test",
                      lines[probes[0]].strip()[:200],
                      "Every meson link test fails on -lpython3.x: the -L folder holding libpython is missing from the link "
                      "arguments. Something replaced LDFLAGS (for example -Dc_link_args=... on the command line). Use "
                      "recipes/meson-libpython.sh, which keeps LDFLAGS and adds -lpython3.x."))
    found.sort()  # earliest line first: the root cause usually comes before its fallout
    if not found and anchors:
        first = anchors[0]
        found.append((first + 1, "first failure (no known pattern)", lines[first].strip()[:200],
                      "Not a known pattern. Read the lines around it: the compiler or linker message just above is the cause."))
    return found


def report(text, out=print):
    found = diagnose(text)
    if not found:
        out("diagnose: no known failure pattern found; look for the first 'FAILED:' / 'error:' line in the log")
        return found
    out("\ndiagnose: likely causes (earliest first):")
    for number, name, line, advice in found:
        out(f"  [{name}] log line {number}: {line}\n      -> {advice}")
    return found


def read_log(path):
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            names = sorted((n for n in z.namelist() if n.endswith(".txt") and "/" not in n and n[0].isdigit()),
                           key=lambda n: -z.getinfo(n).file_size)
            return "\n".join(z.read(n).decode("utf-8", "replace") for n in names)
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    report(read_log(sys.argv[1]))
