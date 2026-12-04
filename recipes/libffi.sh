#!/bin/bash
# Builds libffi (static, position independent) for Android into the build's prefix, so that cffi's build finds it
# through pkg-config. Runs inside cibuildwheel's Android environment (CC, CIBW_HOST_TRIPLET, PKG_CONFIG_LIBDIR are set).
#
# Why the clean-up at the end: if the prefix already holds a SHARED libffi (the Python Android build ships one for
# _ctypes), the linker prefers libffi.so over our libffi.a and _cffi_backend.so ends up with
# "NEEDED libffi.so", which the device cannot load ("dlopen failed: library libffi.so not found").
# Removing every shared libffi from the prefix forces the static one.
set -euxo pipefail
VERSION=3.4.6
PREFIX="${PKG_CONFIG_LIBDIR%/lib/pkgconfig}"
cd "$(mktemp -d)"
curl -fsSL "https://github.com/libffi/libffi/releases/download/v${VERSION}/libffi-${VERSION}.tar.gz" | tar xz
cd "libffi-${VERSION}"
if [ "${FFI_SHARED:-0}" = 1 ]; then
  # Shared build: cffi's _cffi_backend.so gets "NEEDED libffi.so"; recipes/repair.sh then bundles libffi.so into the
  # wheel (cffi.libs/) and fixes the extension to load it from there.
  ./configure --host="$CIBW_HOST_TRIPLET" --prefix="$PREFIX" --enable-shared --disable-static --disable-docs
  make -j"${CPU_COUNT:-2}"
  make install
  for d in "$PREFIX/lib" "$PREFIX/lib64"; do
    if ls "$d"/libffi.so* >/dev/null 2>&1; then echo "$d" >> "${PYFORGE_LIBDIRS:?PYFORGE_LIBDIRS is not set}"; fi
  done
  find "$PREFIX" -name 'libffi*.la' -delete || true
  ls -l "$PREFIX"/lib/libffi* || true
  exit 0
fi
./configure --host="$CIBW_HOST_TRIPLET" --prefix="$PREFIX" --disable-shared --enable-static --with-pic --disable-docs
make -j"${CPU_COUNT:-2}"
make install
# libffi's install puts libffi.pc under lib/pkgconfig of the prefix; make sure pkg-config sees ours first
ls -l "$PREFIX"/lib/libffi* || true
find "$PREFIX" \( -name 'libffi.so*' -o -name 'libffi*.la' \) -print -delete || true
ls -l "$PREFIX"/lib/libffi* || true
