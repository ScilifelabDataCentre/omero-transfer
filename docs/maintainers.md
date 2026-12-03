# For maintainers

## Other platforms

`omero-py` needs `zeroc-ice` 3.6.5, which does not build reliably from source, so
[pyproject.toml](../pyproject.toml) pins prebuilt Glencoe Software wheels for Python 3.12 under
`[tool.uv.sources]`. For another platform or a newer build, add or change the URL there using the
[macOS releases](https://github.com/glencoesoftware/zeroc-ice-py-macos-universal2/releases) or
[Linux releases](https://github.com/glencoesoftware/zeroc-ice-py-linux-x86_64/releases), keeping
the `cp312` tag in line with `requires-python`, then run `uv lock`.

## Archive layout repair

`omero-cli-transfer` 1.3.2 passes the image's own folder to `omero download`, which then
recreates the fileset's sub-folders inside it. A file imported from inside a folder therefore
ends up under that folder twice, while `transfer.xml` records it once, and unpack cannot find it.
[scripts/fix_archive.py](../scripts/fix_archive.py), run by `unpack.sh` and `fix.sh`, reads the
archive's file list, and only when it finds such a repeated folder extracts the archive, moves
the files back and rewrites it. Once a fixed `omero-cli-transfer` is pinned in
[pyproject.toml](../pyproject.toml), it always reports the layout as OK and can be removed.

## Checking the scripts

```bash
uv run --group dev shellcheck scripts/*.sh   # static check
scripts/check.sh                             # runtime check
```

Run both. Shellcheck does not flag a call to a function that no longer exists, and an unbound
variable only surfaces when the line is reached, so `scripts/check.sh` is what catches a helper
left behind by a refactor.

## Cutting a release

Bump `version` in [pyproject.toml](../pyproject.toml), commit it, then tag and push:

```bash
git tag v0.2.0
git push origin v0.2.0
```

[The release workflow](../.github/workflows/release.yml) checks the tag against
`pyproject.toml`, runs shellcheck, and publishes a release with auto-generated notes. The tag
must match the version exactly or the workflow fails, so bump the version first.

Only tags of the form `vMAJOR.MINOR.PATCH` trigger it.
