# Recipes for the Kivy job (Python 3.14)

`tools/build_wheels.py` looks for `recipes/<normalized package name>.json` and, if there is one, passes it to cibuildwheel:

    {"before_build": "bash {recipes}/libffi.sh",   // runs before the build, inside the Android build environment
     "environment": "FOO=bar"}                      // optional CIBW_ENVIRONMENT

`{recipes}` is replaced by this folder's absolute path. The scripts can use the variables cibuildwheel exports
(CC, CIBW_HOST_TRIPLET, PKG_CONFIG_LIBDIR, ...); install libraries under `${PKG_CONFIG_LIBDIR%/lib/pkgconfig}` and
pkg-config finds them. Add a recipe whenever a build log says a C library is missing.
