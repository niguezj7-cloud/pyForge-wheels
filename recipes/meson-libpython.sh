#!/bin/bash
# before_build helper for meson-based packages (numpy, pandas, scipy, ...).
# An Android extension module must link libpython3.x.so (PEP 738), and meson does not add it. Passing
# -Dc_link_args=-lpython3.14 on the command line REPLACES the LDFLAGS cibuildwheel exports (they carry the -L folder of
# libpython, -Wl,--no-undefined, -lm ...), so every meson link test then fails. This script writes a meson cross file
# whose link args are those same LDFLAGS plus -lpython3.x; the recipe passes it with setup-args=--cross-file=...
# Runs as before_build (it has LDFLAGS and PKG_CONFIG_LIBDIR, which the later build steps do not export to us).
set -euo pipefail
OUT="${PYFORGE_MESON_CROSS:?PYFORGE_MESON_CROSS is not set}"
python - "$OUT" <<'PY'
import glob, os, re, shlex, sys
flags = shlex.split(os.environ["LDFLAGS"])
libdir = os.path.normpath(os.path.join(os.environ["PKG_CONFIG_LIBDIR"].split(":")[0], ".."))
libs = sorted(glob.glob(os.path.join(libdir, "libpython3*.so")))
if not libs:
    sys.exit(f"no libpython3*.so in {libdir}")
name = re.match(r"lib(python3[\d.]*)\.so$", os.path.basename(libs[0])).group(1)
args = ", ".join(repr(a) for a in flags + [f"-l{name}"])
with open(sys.argv[1], "w") as f:
    f.write(f"[built-in options]\nc_link_args = [{args}]\ncpp_link_args = [{args}]\n")
print(f"meson-libpython: wrote {sys.argv[1]} (links -l{name}, search path {libdir})")
PY
