#!/bin/bash
# Repair step for every Kivy-job wheel: bundles the shared libraries an extension needs INTO the wheel.
#   usage (cibuildwheel fills the placeholders): bash repair.sh {wheel} {dest_dir} {ldpaths}
#
# auditwheel copies each needed .so into <package>.libs/ (renamed with a hash, e.g. libffi-c0159df4.so), points the
# extension's NEEDED entry at the new name and sets RUNPATH=$ORIGIN/../<package>.libs, so the device finds the
# library next to the extension and nothing has to be installed separately.
#
# cibuildwheel only tells auditwheel about the NDK's folders ({ldpaths}). A library that a recipe built into the
# build prefix (before_build) is found because the recipe appends that folder to the file named by $PYFORGE_LIBDIRS
# (build_wheels.py creates it per package). The repair step runs in a different environment than before_build
# (it has no PKG_CONFIG_LIBDIR), which is why a file is used to hand the folder over.
set -euo pipefail
WHEEL="$1"; DEST="$2"; LDPATHS="${3:-}"
if [ -n "${PYFORGE_LIBDIRS:-}" ] && [ -s "$PYFORGE_LIBDIRS" ]; then
  EXTRA="$(sort -u "$PYFORGE_LIBDIRS" | paste -sd: -)"
  LDPATHS="$EXTRA${LDPATHS:+:$LDPATHS}"   # the build prefix first, so its copy wins over any system one
fi
echo "repair: searching for libraries in: $LDPATHS"
auditwheel repair --ldpaths "$LDPATHS" -w "$DEST" "$WHEEL"
