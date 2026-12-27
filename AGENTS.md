# Repository guidance for coding agents

This file applies to the entire QuadletLens repository.

## Read before changing code

1. Read [`README.md`](README.md) and the task map in [`docs/README.md`](docs/README.md).
2. Read only the guide selected for the task: architecture, typed model, generation, capabilities,
   generators, testing, dependencies, or releases.
3. Read [`docs/decisions/README.md`](docs/decisions/README.md) and only the ADRs relevant to an
   architectural boundary being changed.

Architectural changes require documentation and an ADR update in the same change.

## Scope

QuadletLens owns native Quadlet syntax, typed models, document-set relationships, rendering,
diagnostics, and capability evidence for supported Podman and systemd targets.

It does not own Compose, Kubernetes semantics, runtime inspection, BoxFerry's neutral model, or
cross-format conversion decisions. It must not depend on BoxFerry.

## Origin policy

QuadletLens is implemented from scratch. Do not copy or mechanically translate source from Podlet,
Podman, systemd, or another parser. Public documentation, released source behavior, and commands
from identified versions may inform independent implementation and differential tests.

External fixtures and behavior-oracle results record source, version, command, environment, license,
and expected result.

## Non-negotiable behavior

- Unknown keys and generic systemd sections are never silently discarded.
- Repeated keys and order remain explicit; a map is not a syntax representation.
- Systemd specifiers remain distinct from shell or Compose substitutions.
- Source syntax, typed values, and target validation remain separate layers.
- A capability claim has evidence and a test or an explicit test gap.
- Invalid input returns structured diagnostics and never panics.
- Rendering is deterministic for the same document, target, and options.
- Parsing and rendering never install, enable, start, or otherwise mutate units.

## Development rules

- Use the data-driven catalogue instead of a closed Podman version enum in application logic.
- Model Quadlet features needed by the library contract, not every Podman feature.
- Keep target evaluation independent of the parser.
- Add parser, renderer, capability-boundary, and generator tests where behavior changes.
- Record exact upstream source and observed behavior for capability updates.
- Update compatibility guidance with the implementation.
- Start repository-owned complete YAML documents with `---`.
- Keep release notes concise and link to canonical technical documentation.
- Pin GitHub Actions to full commit SHAs with exact release-tag comments.

## Canonical commands

```console
./scripts/check-all.sh
./scripts/check-files.sh --check
cargo ci-check
cargo ci-catalogue
cargo ci-generators
cargo ci-model
cargo ci-policy
cargo ci-clippy
cargo ci-test
cargo ci-doctest
RUSTDOCFLAGS="-D warnings" cargo ci-doc
cargo +1.98.1 ci-check
cargo +1.98.1 ci-policy
cargo deny check
```

The `ci-*` aliases use locked resolution and all workspace features and targets where applicable.
Local generator execution and the real-world corpus are opt-in tiers. Every Release automatically
and fail-closed runs the reusable full pinned generator matrix plus the tracked-current
application-generator lane; `validation_only` runs the identical gate. This is dry-run generator
evidence only: it never installs, enables, starts, or otherwise executes systemd units or
workloads.

Local generator checks use Podman only, without automatic Docker fallback or required sudo.
Hosted generator checks use the explicit rootful Podman launcher and the same launcher for
exact-run cleanup. Read `docs/generator-matrix.md` for the signed Ubuntu APT prerequisite exception,
recorded outer runtime identity, scoped nested-generator privilege and unchanged inner pins.

## Workspace scope and standing GitHub authorization

The maintainer grants standing authorization for assigned implementation and maintenance work in
these workspace repositories:

- `Strukturpiloten/boxferry`
- `Strukturpiloten/compose-lens`
- `Strukturpiloten/podman-lens`
- `Strukturpiloten/quadlet-lens`
- `Strukturpiloten/boxferry-website`
- `Strukturpiloten/docker-lens`
- `Strukturpiloten/kubernetes-lens`
- `Strukturpiloten/containers`

Do not work on or modify any repository outside this explicit allowlist, including its issues,
pull requests, branches, settings, or workflows. An upstream documentation reference is not
permission to operate on that upstream repository. A newly discovered checkout is not implicitly
in scope.

Routine work within an assignment needs no renewed owner approval. It includes the necessary
tools, permitted worker choices, fixes and CI recovery, clean default-branch synchronization,
scoped worktrees, verified disposable cleanup, conflict resolution that preserves existing work,
the issue and pull request lifecycle, ordinary release preparation, and eligible ordinary
protected merges. The assignment's limits, existing role permissions, required reviews, checks,
and branch and environment protections apply. A later owner instruction may narrow or revoke
the grant.

The grant covers existing automatic website and documentation publication, including Pages,
triggered by an otherwise authorized ordinary protected merge. Follow existing approval checks
and environment protections.

Explicit owner approval is required for deliberate product or container image releases, manual
or direct production deployments and other deliberate deployments, opening or merging release or
deployment pull requests, new or changed deployment paths or behavior, bypass requests, changes to
security controls, privileges, administration or protections, major decisions or commitments outside
the assignment, irreversible loss of unique work, and owner-only access.
Escalate through the Architect, who checks existing grants and permitted alternatives before
asking the owner.

Assign exactly one scoped Integration writer per task for Git, GitHub, and worktree writes. Prefer
the checked-in `integration_worker`. Reload a trusted checkout session and recheck a missing or stale
profile. If it remains unavailable or cannot perform the operation, the Architect may explicitly
name one `gpt-6.2-sol` worker with verified `high` effort and existing permissions as the substitute.
Record the reason and the exact Architect handoff. Include the repository, worktree, intended
writes, expected head and base, work state, and applicable review, check, approval, and merge
eligibility evidence. Confirm that any outgoing writer has stopped before activating a substitute.
Role transfer grants no additional permissions.

The Architect reviews the actual diff and evidence before directing Integration to merge.
Immediately before merging, Integration reads back the exact head and verifies that the pull
request is ready, mergeable, and independently reviewed, that all required checks passed, and
that all required approvals were granted.
Use the normal protected merge or queue with an exact-head safeguard and honor branch protection
without an administrator override. Read back the merged state and merge commit, synchronize local
`main` with `origin/main`, and preserve unrelated work during cleanup.

## GitHub issue-to-PR workflow

For user-requested work within the authorized workspace scope:

1. Inspect status and the complete diff; preserve unrelated changes.
2. Search for a duplicate issue and create one focused issue if needed.
3. Fetch `origin/main`, verify local `main`, and create `TheRealBecks/issue<NUMBER>`.
4. Implement and review without staging unrelated paths.
5. Run applicable formatting, lint, and whitespace checks on the changed files after the final
   edit, before committing, pushing, or opening or updating an ordinary pull request. Follow the
   [changed-file checks](docs/testing.md#local-validation-before-a-pull-request). Local tests and
   full local CI are optional for ordinary pull requests. Follow any explicitly assigned
   validation and release qualification requirements.
6. Stage explicit paths, run `git diff --cached --check`, review the staged diff, and create one
   intentional commit.
7. Push and open a ready pull request containing `Closes #<NUMBER>`.
8. Use release-worthy Conventional Commit types only for shipped behavior. Use `docs`, `test`,
   `ci`, `build`, `style`, or `chore` for maintenance so release-plz ignores it.
9. Read the pull request back and report the issue, branch, commit, validation, URL, and checks.

The assigned Integration writer owns Git and GitHub writes, verifies final changed-file evidence,
and handles staging and pull request readback. The Architect reviews the diff and evidence.
Other workers stay within their assigned research, implementation, review, or verification roles.

## Agent roles and verification

Follow the [shared agent collaboration guide](docs/development/orca-agents.md) for role selection,
runtime admission, team capacity, and handoffs. BoxFerry and the five Lens projects share one
engineering workflow with project-specific tests and product boundaries. QuadletLens task
assignments and the local permissions above govern checkout access, Git and GitHub writes, and
external actions.

Use the six approved profiles below with the local [Codex configuration](.codex/config.toml).

- [`implementation_worker`](.codex/agents/implementation-worker.toml)
- [`integration_worker`](.codex/agents/integration-worker.toml)
- [`presentation_worker`](.codex/agents/presentation-worker.toml)
- [`reviewer`](.codex/agents/reviewer.toml)
- [`specification_researcher`](.codex/agents/specification-researcher.toml)
- [`verifier`](.codex/agents/verifier.toml)

Delegate only bounded tasks with independently verifiable results. Define the shared contract and
explicit repository, checkout, and file ownership before delegation. The Architect reviews every
diff and owns cross-repository API decisions.

- Never run two writers in one checkout. Use separate assigned repositories or worktrees for
  concurrent implementation. Research and review remain read-only.
- After writing finishes, the reviewer checks the original requirements and independent expected
  results. The verifier runs the assigned checks and reports failures without formatting or
  editing tracked files. Ordinary pull requests require the applicable changed-file formatting,
  lint, and whitespace checks. Run local tests or full local CI only when assigned.
- Run at most one complete gate or heavy runtime suite at a time across this workspace. Agent
  concurrency is not permission for competing builds.

When using the complete local suite, `./scripts/check-all.sh` formats before checking and
`./scripts/check-all.sh --check` runs the same checks without formatting. A later edit invalidates
the result for the previous content.

## Cross-repository workflow version policy

- Keep equivalent local development tasks, GitHub PR, main, and release workflow definitions aligned across BoxFerry, ComposeLens, PodmanLens, QuadletLens, DockerLens, and the website where responsibilities match. Before a change, identify the canonical definition and every affected consumer; coordinate updates and document justified repository-specific differences.
- Reuse common scripts, actions, and workflows without making Lens product libraries depend on BoxFerry. Preserve native conformance, least privilege, exact-candidate evidence, resource budgets, and cleanup. One repository passing does not establish that a shared rollout is complete.
- Every added or changed software dependency or operational tool/runtime pin needs an explicit version and immutable integrity information where the ecosystem supports it:
  - Container images: readable version tag plus immutable digest.
  - GitHub Actions and reusable workflows: full commit SHA plus exact release-tag comment.
  - Downloaded tools: version plus verified checksum for the selected artifact.
  - Package dependencies: policy-compliant version declarations, lockfiles, and integrity records.
    Document justified exceptions when integrity metadata is unavailable; never invent a checksum, replace a reviewed pin with a floating reference, or weaken existing admission controls.
- Whenever a pin or definition is added, changed, moved, or removed, review Renovate in the same change: canonical ownership, manager paths, extraction, grouping, approvals, and regression coverage. Update configuration and affected consumers together. If no configuration edit is needed, record verified extraction evidence and the reason in the issue or PR. Avoid duplicate managers for the same operational pin; keep historical evidence and intentional fixtures outside automatic update streams.
- Follow the existing validation gates and the standing authorization boundaries above.

## Code discovery

For code discovery, use an available codebase-memory graph first; otherwise use CodeGraph only if
the repository already has a usable index. Do not create an index without user authorization.
If neither graph is available or a query cannot answer the question, use `rg` and targeted reads.
For string literals, configuration, scripts, and documentation, start with `rg` directly.

## After an authorized merge

Integration reads back the merged state and exact merge commit, then fast-forwards the primary
checkout to `origin/main` when clean and safe. Preserve local changes and divergent commits.
Before removing the recorded task worktree, verify that it is inactive, that its exact head was
included in the merge, and that its index, tracked, untracked, and ignored files contain no
unpreserved work. Use `git worktree remove <recorded-path>` and delete the verified merged local
issue branch with `git branch --delete --force TheRealBecks/issue<NUMBER>`. Run
`git worktree prune --verbose` and read back `git worktree list --porcelain` and
`git status --short --branch`; do not leave stale task worktree registrations.
