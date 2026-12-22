#!/bin/bash
# Builds libjpeg-turbo and FreeType (shared) for Android into the build's prefix, and describes the NDK's zlib to
# pkg-config, which is how Pillow's setup.py finds all three. repair.sh then bundles the two libraries into the wheel.
set -euxo pipefail
JPEG=3.1.2
FREETYPE=2-14-1
PREFIX="${PKG_CONFIG_LIBDIR%/lib/pkgconfig}"
CLANG="${CC%% *}"
NDK="${CLANG%/toolchains/*}"
SYSROOT="${CLANG%/bin/*}/sysroot"

android_cmake() {  # <source dir> <extra cmake options...>
  local src="$1"; shift
  cmake -S "$src" -B "$src/build" \
    -DCMAKE_TOOLCHAIN_FILE="$NDK/build/cmake/android.toolchain.cmake" \
    -DANDROID_ABI=arm64-v8a -DANDROID_PLATFORM=android-24 \
    -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$PREFIX" -DCMAKE_INSTALL_LIBDIR=lib "$@"
  cmake --build "$src/build" -j"${CPU_COUNT:-2}"
  cmake --install "$src/build"
}

cd "$(mktemp -d)"
curl -fsSL "https://github.com/libjpeg-turbo/libjpeg-turbo/releases/download/${JPEG}/libjpeg-turbo-${JPEG}.tar.gz" | tar xz
android_cmake "libjpeg-turbo-${JPEG}" -DENABLE_SHARED=ON -DENABLE_STATIC=OFF -DWITH_TURBOJPEG=OFF

curl -fsSL "https://github.com/freetype/freetype/archive/refs/tags/VER-${FREETYPE}.tar.gz" | tar xz
android_cmake "freetype-VER-${FREETYPE}" -DBUILD_SHARED_LIBS=ON -DFT_DISABLE_HARFBUZZ=TRUE -DFT_DISABLE_PNG=TRUE \
  -DFT_DISABLE_BZIP2=TRUE -DFT_DISABLE_BROTLI=TRUE -DFT_DISABLE_ZLIB=TRUE

# zlib is part of Android: only its header and link stub are needed. Kept apart so it is never bundled.
Z="$PREFIX/pyforge-zlib"
mkdir -p "$Z/include" "$Z/lib" "$PREFIX/lib/pkgconfig"
cp "$SYSROOT/usr/include/zlib.h" "$SYSROOT/usr/include/zconf.h" "$Z/include/"
cp "$SYSROOT/usr/lib/aarch64-linux-android/24/libz.so" "$Z/lib/"
printf 'Name: zlib\nDescription: Android zlib\nVersion: 1.3\nLibs: -L%s -lz\nCflags: -I%s\n' \
  "$Z/lib" "$Z/include" > "$PREFIX/lib/pkgconfig/zlib.pc"

echo "$PREFIX/lib" >> "${PYFORGE_LIBDIRS:?PYFORGE_LIBDIRS is not set}"
