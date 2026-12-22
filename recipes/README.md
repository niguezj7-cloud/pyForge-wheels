# Recipes for the Kivy job (Python 3.14)

`tools/build_wheels.py` looks for `recipes/<normalized package name>.json` and, if there is one, passes it to cibuildwheel:

    {"before_build": "bash {recipes}/libffi.sh",   // runs before the build, inside the Android build environment
     "environment": "FOO=bar",                      // optional CIBW_ENVIRONMENT
     "before_all": "true",                          // optional CIBW_BEFORE_ALL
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

**Meson packages (numpy, pandas, scipy, ...) are handled automatically.** `build_wheels.py` reads the package's
`build-backend` from its sdist; for `mesonpy` it adds, to whatever the recipe says, `before_build` =
`recipes/meson-libpython.sh` and the setting `setup-args=--cross-file={libpython_cross}`. They are needed because an Android
extension must link `libpython3.x.so` (the build uses `-Wl,--no-undefined`) and meson does not add it. Do NOT pass
`-Dc_link_args=-lpython3.14` yourself: it replaces the exported LDFLAGS (including the `-L` folder holding libpython) and every
meson link test then fails. Consequences: a meson package with nothing special needs no recipe at all, and a recipe lists only
what is special about its package (numpy.json has no libpython lines). The package's own `config-settings` are replaced by the
recipe's (cibuildwheel offers no merge), so copy over any the build needs. `{"auto": "off"}` in a recipe turns all this off.

**numpy and `backtrace`.** numpy's temporary-elision code calls `backtrace()`, which Android's libc only has from API 33, so
linking `_multiarray_umath` fails ("undefined symbol: backtrace"). `recipes/numpy-no-backtrace.sh` (a before_build step, run in the
extracted sdist) switches that block off so numpy uses its built-in fallback; only a small optimisation for in-place array
expressions is lost. It stops the build if numpy's source no longer matches, so a new numpy release cannot silently skip it.

## Adding a package: the workflow

1. Add it to `wanted.txt` and run the workflow. Dependencies are built first (`tools/resolve_deps.py`).
2. If it fails, the log ends with `diagnose: likely causes`: the cause and the recipe line that usually fixes it
   (`tools/diagnose_log.py` does the same on a downloaded log or log zip: `python tools/diagnose_log.py logs.zip`).
3. Put the fix in `recipes/<package>.json` (keys: `before_build`, `environment`, `config_settings`, `repair_wheel`, `auto`).
   Typical fixes, in the order they are usually needed:
   - the project's own Linux/macOS before-build step breaks: `"before_build": "true"` plus its no-BLAS-style switch
   - the build runs a probe that cannot run when cross-compiling: a `.cross` file with the answer (`numpy-android.cross`)
   - a native library is missing: build it in `before_build` (`libffi.sh` is the template) and append its lib folder to `$PYFORGE_LIBDIRS` so `repair.sh` bundles the `.so`
   - a libc function does not exist at API 24: patch the block out in `before_build` (`numpy-no-backtrace.sh`)
4. Only step 3's patches are package-specific; everything else is shared, so each new package usually needs less than the last.

## Not building twice

- **Reuse:** the workflow downloads the wheels already published on `gh-pages` into `existing/`. A package whose same version
  (and Python/ABI) is there is not built again (`tools/reuse.py`); the log says `reusing <wheel>`. A new release of a package
  is a new version, so it is built.
- **Rebuild on purpose:** run the workflow with the `force` input (`numpy opencv-python`, or `all`). Needed after a recipe
  change, because an existing wheel is trusted as is.
- **Pinned build-time numpy:** cibuildwheel installs the Android numpy wheel of exactly the version in the package's build
  environment. opencv-python pins `numpy==2.3.2` there, so `build_wheels.py` reads the pins from the package's
  `pyproject.toml` and builds (or reuses) that numpy version first. Several numpy versions can live in the wheelhouse side by side.
