# pyforge-wheels

Public repo that builds Android wheels for PyForge and serves them as a package index with GitHub Pages.
It holds no PyForge code. The wheels are built from public PyPI sources.

1. Settings -> Actions -> General -> Workflow permissions: Read and write.
2. Actions -> Build wheels -> Run workflow (list packages, or leave empty to use `wanted.txt`).
3. Settings -> Pages -> Source: Deploy from a branch -> `gh-pages` / root.
4. In PyForge: Settings -> Wheels index = `https://<owner>.github.io/pyforge-wheels/simple/`

Packages whose PyPI source is incomplete can name a git source in `overrides.json`.

Don't put private package names in `wanted.txt` or the workflow input: this repo is public.
