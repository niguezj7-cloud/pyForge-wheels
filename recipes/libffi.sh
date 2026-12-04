#!/bin/bash
# Builds libffi (static, position independent) for Android into the build's prefix, so that cffi's build finds it
# through pkg-config. Runs inside cibuildwheel's Android environment (CC, CIBW_HOST_TRIPLET, PKG_CONFIG_LIBDIR are set).
set -euxo pipefail
VERSION=3.4.6
PREFIX="${PKG_CONFIG_LIBDIR%/lib/pkgconfig}"
cd "$(mktemp -d)"
curl -fsSL "https://github.com/libffi/libffi/releases/download/v${VERSION}/libffi-${VERSION}.tar.gz" | tar xz
cd "libffi-${VERSION}"
./configure --host="$CIBW_HOST_TRIPLET" --prefix="$PREFIX" --disable-shared --enable-static --with-pic --disable-docs
make -j"${CPU_COUNT:-2}"
make install
