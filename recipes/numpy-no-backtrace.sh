#!/bin/bash
# before_build patch for numpy on Android: switch off numpy's "temporary elision" optimisation.
# It calls backtrace(), which Android's libc only has from API 33; the wheel targets API 24, so linking
# _multiarray_umath fails with "undefined symbol: backtrace" (and on a real device it would fail to load).
# numpy's meson check says backtrace is missing, but the code is still compiled in (the macro HAVE_BACKTRACE
# presumably comes from Python's own pyconfig.h), so make numpy take its built-in "no backtrace" fallback.
# usage: bash numpy-no-backtrace.sh {package}      (cibuildwheel fills in {package})
set -euo pipefail
python - "${1:?package dir}/numpy/_core/src/multiarray/temp_elide.c" <<'PY'
import sys
path = sys.argv[1]
src = open(path, encoding="utf-8").read()
old = "#if defined HAVE_BACKTRACE && defined HAVE_DLFCN_H"
if src.count(old) != 1:
    sys.exit(f"numpy-no-backtrace: expected exactly one {old!r} in {path}; numpy changed, update this patch")
open(path, "w", encoding="utf-8").write(src.replace(old, "#if 0  /* patched by pyforge-wheels: no backtrace() before Android API 33 */"))
print("numpy-no-backtrace: patched", path)
PY
