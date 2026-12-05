# Recipes for the Kivy job (Python 3.14)

`tools/build_wheels.py` looks for `recipes/<normalized package name>.json` and, if there is one, passes it to cibuildwheel:

    {"before_build": "bash {recipes}/libffi.sh",   // runs before the build, inside the Android build environment
     "environment": "FOO=bar",                      // optional CIBW_ENVIRONMENT
     "config_settings": "setup-args=-Dfoo=true"}    // optional CIBW_CONFIG_SETTINGS (replaces the project's own)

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

## Projects' own cibuildwheel settings

cibuildwheel also reads the `[tool.cibuildwheel]` table of the package being built, written for Linux/macOS/Windows.
numpy's, for example, runs a before-build script that downloads OpenBLAS and builds with BLAS required, which has no Android
wheel, so `numpy.json` replaces both (a no-op before-build; `allow-noblas=true`). `build_wheels.py` also sets
`CIBW_TEST_SKIP=*` (Android tests need an emulator) and `PIP_FIND_LINKS=<wheelhouse>`, so a package built later in the same run
(pandas) finds its dependencies' Android wheels (numpy) there. List dependencies first (`resolve_deps.py` does).

`numpy.json` also passes `numpy-android.cross`: numpy's meson build runs a test program to learn the `long double` format,
which a cross build cannot do, so the file states it (`IEEE_QUAD_LE` for arm64 Android). Other packages that fail with
"Can not run test applications in this cross environment" need a similar entry in a cross file.

**Meson packages (numpy, pandas, scipy, ...) and libpython.** An Android extension module must link `libpython3.14.so`
(the build uses `-Wl,--no-undefined`), and meson does not add it, so every extension fails to link with
"undefined symbol: PyExc_..." / "PyMem_...". Do NOT pass `-Dc_link_args=-lpython3.14`: it replaces the exported LDFLAGS
(including the `-L` folder holding libpython) and all meson's own link tests then fail ("unable to find library
-lpython3.14", "Function `sin` not found"). Instead `before_build` runs `recipes/meson-libpython.sh`, which writes a meson
cross file with the LDFLAGS plus `-lpython3.x`, and `config_settings` passes it: `setup-args=--cross-file={libpython_cross}`
(`build_wheels.py` fills in the path). Copy both lines for any other meson-based package.
Note `config_settings` in a recipe REPLACES the project's own, so keep what it set (pandas: `compile-args=-v`).

**numpy and `backtrace`.** numpy's temporary-elision code calls `backtrace()`, which Android's libc only has from API 33, so
linking `_multiarray_umath` fails ("undefined symbol: backtrace"). `recipes/numpy-no-backtrace.sh` (a before_build step, run in the
extracted sdist) switches that block off so numpy uses its built-in fallback; only a small optimisation for in-place array
expressions is lost. It stops the build if numpy's source no longer matches, so a new numpy release cannot silently skip it.
