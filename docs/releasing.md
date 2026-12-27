# Release process

Release preparation is automated by release-plz. The protected `Release` workflow remains the
only component allowed to publish the crate, create a tag, or create a GitHub release.

## One-time GitHub setup

1. Create one organization-owned GitHub App for the three Strukturpiloten repositories. Disable
   webhooks and grant repository **Contents: read and write** and **Pull requests: read and
   write**.

2. Install the App on `boxferry`, `compose-lens`, and `quadlet-lens`. Whenever repository
   permissions change, review and approve the updated installation permissions in the
   organization before rerunning the workflow.

3. Store the App client ID as the organization Actions variable
   `RELEASE_PLZ_APP_CLIENT_ID`. Store only the private key as the organization Actions secret
   `RELEASE_PLZ_APP_PRIVATE_KEY`. Limit both to these three repositories.

4. Keep the default workflow token read-only. The App token is used only to create or update the
   release pull request so that normal pull-request CI runs.

5. Keep the protected `release` environment, required reviewer, default-branch restriction,
   crates.io trusted publisher, tag ruleset, and immutable-release setting unchanged.

6. Require the stable `Required CI` status check in default-branch protection instead of enumerating
   its implementation jobs individually.

The release-plz configuration disables Cargo publication, Git tags, and GitHub releases. Its only
write operation is the `release-plz-*` preparation branch and pull request. The trusted publisher
continues to identify repository `quadlet-lens`, workflow `release.yml`, and environment
`release`; no crates.io token belongs in GitHub secrets.

## Routine release

1. Merge a reviewed release-worthy code change into the default branch. No release issue, local
   release branch, or manually created release pull request is needed.
2. Review the release-plz pull request. It updates the Cargo version, lockfile, and root
   `CHANGELOG.md`. Normal CI must pass before merge.
3. The Architect obtains explicit owner approval for the product release before Integration merges
   the release-plz pull request. Only a merged pull request whose head starts with `release-plz-`
   dispatches the protected `Release` workflow. The dispatcher retries bounded GitHub
   associated-pull-request metadata before concluding that a push is not a release merge.

4. Release first calls the complete deterministic CI workflow and the reusable native generator
   workflow at the exact candidate SHA. The latter executes the full pinned generator matrix and
   the existing tracked-current application-generator lane. It uploads current-run, task-labelled
   evidence; a missing, failed, cancelled, timed-out, or unexpectedly skipped prerequisite blocks
   the shared fail-closed release gate. The typed `.github/release-policy.json` preserves all four
   independent prerequisites and their exact candidate outputs.

   The change-aware PR classifier is not used to reduce release validation: reusable CI always
   selects every deterministic job for the exact candidate, and the full native lanes remain
   separate mandatory prerequisites.

5. A maintainer can dispatch Release with `validation_only` to run that identical gate without a
   crate publication, tag, draft release, asset, or other release mutation. Shared crate preparation
   runs read-only after the gate. Only the protected final publisher receives release credentials.

6. Approve the `release` environment deployment for a publication run. The final gated job builds
   the package, attaches its attestation/checksum, invokes the common trusted crate publisher and
   publishes the immutable GitHub release. Preparation and publication use the same verified
   candidate; product/native validation never runs with release credentials.

GitHub uses the pull-request title as the squash commit title, so the title is the release
classification contract. Release-plz creates or updates a release pull request only when at least
one unreleased squash commit uses `feat`, `fix`, `perf`, `refactor`, or `revert`, with an optional
scope and optional breaking `!`. For example, `feat(parser): ...`, `fix!: ...`, and
`refactor(model)!: ...` are release-worthy. For intentional pre-1.0 public breaks, use a breaking
title and review the resulting minor version.

Use `docs`, `test`, `ci`, `build`, `style`, or `chore` for non-code work. Those titles and every
unmatched title neither trigger release preparation nor enter generated release notes. A code
change with a non-release title will not be published automatically; dependency updates that
change shipped behavior therefore need a release-worthy title such as `fix(deps): ...`, while
maintenance-only updates remain `chore(deps): ...`.

GitHub release notes are extracted from the matching version section in `CHANGELOG.md`, which is
the only release-history source in the repository. Keep changelog entries short and move technical
detail into the canonical topic documentation.

Release metadata validation selects its context explicitly. The complete local gate and ordinary
PR/main CI use `bash scripts/check-release-metadata.sh --development`, which permits pending
`Unreleased` notes even when a prepared crate version is newer than the last published tag.
Release-plz pull-request CI uses `--release`; every protected Release run, including
`validation_only`, also uses `--release` and requires an empty `Unreleased` section. Calling the
checker without arguments keeps that strict release behavior. Both modes require one `Unreleased`
section, a unique newest release matching the crate version, a dated heading, and usable numbered
release notes. Git tags never select the validation mode.

Record user-visible changes in the single `Unreleased` section. Ordinary product pull requests
must not create a future numbered section, set its date, or bump the crate version. Release-plz
inserts only the dated version heading, with blank lines on both sides; the curated notes below
`Unreleased` thereby become that release's notes exactly once, without duplicate `Added`,
`Changed`, or `Fixed` headings.

Release-plz also owns the generated changelog layout. The non-Rust file checker keeps
`CHANGELOG.md` in Markdownlint and release-structure validation, but `.prettierignore` excludes
only that file from Prettier so generated wrapping cannot make a release pull request fail.

## Recovery

`workflow_dispatch` remains available for release-plz preparation, validation-only evidence, and
protected publication retries. Rerun `Release` from the same default-branch commit after a
transient failure; the workflow verifies an existing tag, replaces only its own draft release, and
skips a crate version already visible on crates.io. Never replace a published tag or release. If a
corrected workflow needs a new commit after an unpublished tag was created, remove only that
unpublished tag before retrying.
