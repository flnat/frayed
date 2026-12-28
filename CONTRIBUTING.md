# Contributing

## Set up

You need [uv](https://docs.astral.sh/uv/). It fetches free-threaded Python 3.14 by itself.

```sh
uv sync
uv run pytest -n auto
uv run ruff format && uv run ruff check && uv run mypy
uv run --isolated --python 3.15 --only-group docs zensical serve
```

The [architecture](_bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md) says which module does what, and why.

A change to what frayed reports needs two tests: one with the bug and one with the fixed code. Both must give the same result on 30 runs out of 30, so never rely on lucky timing.

## Pull requests

Pull requests are squash-merged, so each one becomes a single commit on `main` with the pull request title as its message. release-please builds the version and the changelog from these titles. They follow [Conventional Commits](https://www.conventionalcommits.org):

- `feat: ...` and `fix: ...` appear in the changelog and lead to a release.
- `feat!: ...` marks a breaking change.
- `docs:`, `ci:`, `test:`, `refactor:`, `build:` and `chore:` don't lead to a release.

If a pull request holds several changes for the changelog, list them in its description. They replace the title in the changelog:

```text
BEGIN_COMMIT_OVERRIDE
fix: first change

fix: second change
END_COMMIT_OVERRIDE
```

## Releases

release-please keeps a release pull request open with the next version and changelog. **Merging it publishes to PyPI**, once the package has passed the tests.

If a build fails after the merge, rerun the failed jobs of the Release workflow. An uploaded version can't be replaced.
