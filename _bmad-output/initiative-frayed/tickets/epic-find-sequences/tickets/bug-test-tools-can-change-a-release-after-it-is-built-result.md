---
title: "Test tools can change a release after it is built"
ticket: 8
status: built
baseline_revision: "c8d0dfcf11c943c0935592c875b7765591bd597612466ec7257c053d02659b1b"
interactive: false
review: "low"
---

## Verification & AC Proof

The change is in `.github/workflows/release.yml` (commit `11b0e8d`). `actionlint` passes. `zizmor --offline` reports nothing.

For BUG-07 a script wrote each `run:` step of the workflow to a file, and `bash -e` ran those files on macOS with CPython 3.15.2, 3.14.10 free-threaded and 3.15.2 free-threaded. Each job had its own directory, and copying the files stood in for the artifact upload and download.

| ID | Implementation | Executed Test / Command | Observed Result |
| --- | --- | --- | --- |
| BUG-01 | `release.yml` job `build`: `uv build`, then the upload | Read of the job | Before the upload: checkout, setup-uv, the tag check with `grep`, and the build |
| BUG-02 | job `test-packages` | The three `test_package.sh` steps on the handed-over files | 210 passed on 3.15, 210 on 3.14t, 210 on 3.15t (source package) |
| BUG-03 | `publish.needs` includes `test-packages` | Read of the job graph | A failed test job skips `publish` (GitHub's rule for `needs`; NOT VERIFIED in a run) |
| BUG-04 | `build.outputs.sha256`, first step of `publish` | The `publish` check on the handed-over files, then on changed copies | Unchanged: exit 0. Changed wheel, changed source package, added file, missing file, no recorded hashes: exit 1 |
| BUG-05 | `test-packages.if`, `publish.if` | Read of the conditions | Without a tag, `build` and `test-packages` run and `publish` does not (NOT VERIFIED in a run) |
| BUG-06 | job permissions | Comparison with the old file | `test-packages` has the workflow's `contents: read`; no job got more |
| BUG-07 | | As above | Recorded in the rows above |

The tests alone don't notice a change: with a module added to the wheel after the build, the 3.14t step still passed (210 tests). Only the hash check stopped it.

## Rulings

- Ruling: The build job sets `enable-cache: false` for setup-uv - jobs that run test tools save to the same cache, so a later build could have used what they wrote - cost if wrong: the build downloads uv's build backend each time.
- Ruling: The new job is called `test-packages` - CI already has a job called `test` - cost if wrong: a name.
- Ruling: The `test-packages` job does not check the hashes itself - BUG-04 is about what is published, and `publish` checks them - cost if wrong: none for what reaches PyPI.

## Review

- Level: low, two inline passes by the builder. No independent review.
- Fixed: the job name.
- Rejected findings: none.
- Not verified: a run on GitHub (nothing was pushed), so also the job conditions, the artifact actions and `sha256sum` on Linux. Re-running failed jobs after a failed test job.

## Outside this ticket

- `.github/workflows/dependabot-auto-merge.yml` still merges small updates, including those of actions that the `build` and `publish` jobs run. The ticket leaves that to the user.
