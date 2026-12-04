# Recipes for the Kivy job (Python 3.14)

`tools/build_wheels.py` looks for `recipes/<normalized package name>.json` and, if there is one, passes it to cibuildwheel:

    {"before_build": "bash {recipes}/libffi.sh",   // runs before the build, inside the Android build environment
     "environment": "FOO=bar"}                      // optional CIBW_ENVIRONMENT

`{recipes}` is replaced by this folder's absolute path. The scripts can use the variables cibuildwheel exports
(CC, CIBW_HOST_TRIPLET, PKG_CONFIG_LIBDIR, ...); install libraries under `${PKG_CONFIG_LIBDIR%/lib/pkgconfig}` and
pkg-config finds them. Add a recipe whenever a build log says a C library is missing.

## Bundling shared libraries (`.so`) into the wheel

Every Kivy-job wheel goes through `recipes/repair.sh` (set by `tools/build_wheels.py` as `CIBW_REPAIR_WHEEL_COMMAND`).
It runs `auditwheel repair`, which copies each needed `.so` into `<package>.libs/`, renames it with a hash, points the
extension at it and sets `RUNPATH=$ORIGIN/../<package>.libs`. `build_wheels.py` then checks that nothing is left that the device lacks.

To bundle a library your recipe built, make `before_build` append its folder to the file `$PYFORGE_LIBDIRS`:

    echo "$PREFIX/lib" >> "$PYFORGE_LIBDIRS"

`cffi.json` does this through `FFI_SHARED=1 bash {recipes}/libffi.sh` (a shared libffi, bundled as `cffi.libs/libffi-<hash>.so`).
Drop the `FFI_SHARED=1` to get the old behaviour: libffi linked statically into `_cffi_backend.so`, nothing extra in the wheel.
A recipe can replace the repair command with a `"repair_wheel"` entry.
