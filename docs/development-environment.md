# Development environment

The supported VS Code setup for library development is the repository Dev Container. Open the
checkout and run **Dev Containers: Reopen in Container**. The default container is unprivileged and
supports normal library, documentation, and repository-policy work.

## Sources of truth

| Concern                               | Source                                   |
| ------------------------------------- | ---------------------------------------- |
| Current Rust toolchain and components | `rust-toolchain.toml`                    |
| Minimum supported Rust                | workspace `rust-version` in `Cargo.toml` |
| Rust dependencies and package version | `Cargo.toml` and `Cargo.lock`            |
| Base image and installed tools        | `.devcontainer/Dockerfile`               |
| Dev Container features                | `.devcontainer/devcontainer-lock.json`   |
| Editor behavior and tasks             | `.vscode/`                               |
| Cargo command definitions             | `.cargo/config.toml`                     |

Do not repeat tool versions in prose. Renovate proposes updates to the checked configuration.

## Daily workflow

For optional complete local validation, run:

```console
./scripts/check-all.sh
```

The script formats repository-owned files before checking them. Use focused commands while editing:

```console
./scripts/check-files.sh --check
cargo fmt --all -- --check
cargo ci-check
cargo ci-model
cargo ci-catalogue
cargo ci-policy
cargo ci-test
cargo ci-doc
```

The VS Code complete task runs the same suite. Planning and change-aware tasks delegate through
`scripts/shared-ci.py` for optional development feedback. The shared manifest and repository policy
retain one implementation for local and hosted selection, typed Python checks and tool ownership.
File checks run Prettier and markdownlint-cli2 from the selected immutable automation source.
The producer owns their npm manifest, lock and package integrity; this repository owns file
selection, `.prettierrc.json`, `.prettierignore` and `.markdownlint.json`. No root npm install is
needed. For an individual tool, use:

```console
python3 scripts/shared-ci.py node-tool --cwd "$PWD" prettier --config .prettierrc.json --no-editorconfig --ignore-path .prettierignore --check README.md
python3 scripts/shared-ci.py node-tool --cwd "$PWD" markdownlint-cli2 --config .markdownlint.json :README.md
```

The Dev Container retains the selected installation at `/opt/quadlet-lens-file-tools`.
Its file checks use the protected image launcher without npm, network access or checkout/target
writes. CLI discovery remains available on the developer and finite probe paths. Startup verifies
both versions and the exact markdownlint library banner from `--help` against the retained lock.
Native amd64 and arm64 acceptance must exercise the actual image with a read-only checkout,
network disabled and a nonroot user; source tests do not replace this evidence. Formatter upgrades
follow the ordinary grouped automation revision, with no separate formatter source pin.

The local gate installs the checksum-verified Actionlint selected by the manifest and puts it
first on `PATH` before linting workflows. Hosted CI uses the same inventory.

SemVer preflight verifies the canonical compiler, exact binary and isolated Cargo home/target
before formatting or tests. Local API validation uses trusted development history. Release uses
the published crate and its own purpose-bound receipt. Shared automation selects the locked
Python tooling for these checks.

Use VS Code Dev Containers with the existing Podman setup and storage; prefer rootless Podman.
Ordinary local validation does not build or qualify an image and requires no new privileged
setup. The recipe selects the candidate Rust toolchain and retains canonical shared Python tools
for verification. Its manifest follows the same immutable automation source as CI; changes to
copied inputs invalidate previous image evidence. Existing nonroot workspace and volume mounts
and the official feature lock remain intact.

CI now qualifies selected candidates on native amd64 and arm64 hosted Podman lanes. A missing
selector runs qualification during the approved trusted-policy transition; the aggregate requires
a fresh exact-candidate receipt. This adds no local image task. Direct image, feature and
Dockerfile tool-ARG proposals remain held pending the real native and App evidence in
[#563](https://github.com/Strukturpiloten/boxferry/issues/563). Source checks and mocked probes
do not establish image readiness, and no updater schedule or publication is activated. Normal
package, compiler and shared-tool metadata retain their canonical automatic owners.

Generator containers and the downloaded real-world corpus remain explicit opt-in tiers:

```console
cargo ci-generators
cargo ci-real-world-quadlet
```

See [Testing](testing.md) before selecting a tier.

## Issue-to-PR contribution workflow

Coding agents follow the issue-to-PR procedure in [`AGENTS.md`](../AGENTS.md). Human contributors
start from synchronized `main`, keep one focused change, review the staged diff, and submit a
linked pull request.

Before committing, pushing, or opening or updating an ordinary pull request, run the applicable
[formatting, lint, and whitespace checks on the changed files](testing.md#local-validation-before-a-pull-request).
Repeat the applicable checks after edits. Local tests and full local CI are optional.

The Architect reviews the diff and evidence. The assigned Integration writer owns Git and GitHub
writes and verifies final changed-file evidence. Other workers stay within their assigned roles.

## Update the container

Direct image and feature proposals remain held by the final rules in
[Renovate configuration](../.github/renovate.json). Rebuilding or changing those definitions needs
the fresh CI qualification tracked in #563. Package locks, the compiler and the existing shared
manifest remain ordinary inputs with one canonical automatic owner; their updates do not prove
image readiness.

## Runtime boundary

The Dev Container does not provide an installed systemd deployment environment and normal tests do
not need one. Exact Podman generators run in isolated containers described by the
[generator matrix](generator-matrix.md).

Add a privileged or host-integrated environment only for a named runtime claim that dry-run
generator output cannot establish. Document its engine, versions, privilege mode, isolation, inputs,
and cleanup before treating its result as evidence.

## Agent-assisted verification

The [QuadletLens agent instructions](../AGENTS.md#agent-roles-and-verification) link to BoxFerry's
canonical agent definitions and describe the local coordination and verification rules.

Verifiers run assigned checks in check mode and report failures without fixing files. When the
complete local suite is assigned, use `./scripts/check-all.sh --check`. The default command (or
`--fix`) formats first. Both modes run the same validation and may update ignored caches and build
artifacts. Integration handles eligible protected merges after the Architect reviews the diff
and evidence, following the [standing authorization](../AGENTS.md#workspace-scope-and-standing-github-authorization).

The shell-runner regression tests target the Linux Dev Container gate. macOS client compatibility
has no CI validation lane.
