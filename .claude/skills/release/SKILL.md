---
name: release
description: Tag a version and publish onefinance to PyPI. Publishing cannot be undone.
disable-model-invocation: true
---

# Release onefinance

A pushed `v*` tag starts `.github/workflows/publish.yml`. It builds the sdist and
wheel, runs `tests/smoke_test.py` on both, checks that the built version equals
the tag, and uploads to PyPI with trusted publishing (no token in the repo).
PyPI rejects a second upload of a version, so a pushed tag cannot be redone.

## Steps

1. Check the state: `git status --short`, `git fetch`, and
   `git log --oneline <last tag>..HEAD`. The tag points at a commit, so an
   uncommitted file (for example a FEEDBACK.md edit from the user) does not go
   into the release; leave it alone and say so.
2. Choose the version from the commits since the last tag: a patch for fixes
   only; a minor for new features, new runtime dependencies or changed output.
3. Run `scripts/check.sh`.
4. Tag the commit: `git tag vX.Y.Z -a -m "vX.Y.Z: <summary>" <sha>`.
5. Push the branch, then the tag: `git push origin main`, `git push origin vX.Y.Z`.
6. Watch both runs: `gh run list --limit 2`, then `gh run watch <id> --exit-status`
   for "Python package" and "Publish release to PyPI".
7. Confirm PyPI: `curl -s https://pypi.org/pypi/onefinance/json` and read
   `info.version`.

## If the publish run fails

Do not delete or move the tag. Fix the cause on `main` and release the next
patch version.

## Local dry run (optional)

```bash
rm -rf dist && uv build
uv run --isolated --no-project --with dist/onefinance-*-py3-none-any.whl tests/smoke_test.py
uv run --isolated --no-project --with dist/onefinance-*.tar.gz tests/smoke_test.py
```

Between releases the built version is a dev string such as `0.5.2.dev3+g<sha>`.
