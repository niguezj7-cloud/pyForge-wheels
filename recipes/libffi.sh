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
./configure --host="$CIBW_HOST_TRIPLET" --prefix="$PREFIX" --disable-shared --enable-static --with-pic --disable-docs
make -j"${CPU_COUNT:-2}"
make install
# libffi's install puts libffi.pc under lib/pkgconfig of the prefix; make sure pkg-config sees ours first
ls -l "$PREFIX"/lib/libffi* || true
find "$PREFIX" \( -name 'libffi.so*' -o -name 'libffi*.la' \) -print -delete || true
ls -l "$PREFIX"/lib/libffi* || true
