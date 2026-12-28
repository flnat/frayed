---
id: 8
type: bug
title: "Test tools can change a release after it is built"
parent: epic-find-sequences
covers: []
invariants: []
context: [_bmad-output/initiative-frayed/tickets/epic-find-sequences/review-rewriter.md, _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md]
after: []
refined: true
hitl: false
risk: medium
severity: P2
---

# Test tools can change a release after it is built

## Description

The release workflow builds the packages, tests them in the same job and uploads them for publishing only afterwards. Any test tool, or one of its dependencies, could change the packages in between.

## Reproduction

Finding F25 in the review. Its author changed the wheel from a test-time plugin in a copy, and `scripts/test_package.sh` still succeeded.

## Cause Hypothesis

`.github/workflows/release.yml`, job `build`: `scripts/test_package.sh` installs and runs pytest-xdist, mypy, ruff and their dependencies before the upload step.

## Acceptance Criteria

- **BUG-01 — Upload first:** The packages shall be uploaded as an artifact before any tool other than the build itself is installed or run.
- **BUG-02 — Tests elsewhere:** The packages shall be tested in a separate job, on the same Python versions as today, with the uploaded files.
- **BUG-03 — Tests decide:** IF a package test fails, THEN nothing shall be published.
- **BUG-04 — Same files:** IF a file to be published does not have the SHA-256 that the build job recorded as its job output, THEN nothing shall be published.
- **BUG-05 — Other runs:** Pull requests and manual runs shall still build and test without publishing.
- **BUG-06 — Least rights:** No job shall have more permissions than today.
- **BUG-07 — Regression proof:** The builder shall run the jobs' shell steps locally, once with unchanged files and once with a changed wheel, and record both results.

## References

- parent — _bmad-output/initiative-frayed/tickets/epic-find-sequences/epic-find-sequences.md
- review — _bmad-output/initiative-frayed/tickets/epic-find-sequences/review-rewriter.md

## Notes

- Decision: 2026-12-28 — BUG-04 is there because a test job could replace an artifact of the same run. It can't change the output of another job.
- Decision: 2026-12-28 — This reaches `main` before the reviews of the alpha do, because the repository is public.
- Out of scope: which updates Dependabot merges by itself. That is the user's choice.
