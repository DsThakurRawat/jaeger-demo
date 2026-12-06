<!-- Copyright (c) 2026 The Jaeger Authors. -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

# Contributing

Open an issue describing the requested change before a PR. Keep one issue per PR,
update documentation alongside behavior, and retain existing copyright/license
headers. New files use the current-year Jaeger copyright and Apache-2.0 SPDX
identifier. Maintainers review changes under
[CODEOWNERS](.github/CODEOWNERS) and the organization
[AI Usage Policy](AI_POLICY.md).

Sign each new commit with `git commit -s`. Capitalize the first word after a
conventional prefix, for example `fix(deploy): Resolve the core image commit`.
Pull requests merge into `main` as one squash commit; merge commits and rebase
merges are disabled in the repository settings. A PR with several commits lands
under its title, so write the PR title in the same conventional form. The squash
body lists the PR's commit messages; when you edit it, keep every `Signed-off-by`
line. GitHub deletes a merged PR's head branch in this repository; restore it from
the PR page if you need it. Branches on forks, Renovate's included, and your local
branches are not deleted. The extraction PR used a history-preserving merge; see
[extraction.md](docs/extraction.md). Do not rewrite imported authored commits to
make them look newly contributed.

## Changelog

Add an entry to [CHANGELOG.md](CHANGELOG.md) in the same PR for any change an
operator or contributor would notice: deployed configuration, image or chart pins,
workflows, alerts, scripts, commands and runbooks. Typo fixes, test-only refactors
and changes that only restate existing behavior need no entry.

- Put the entry under the UTC date the PR merges, creating the heading at the top
  if needed. If the final branch update before merge lands on a later date, move
  the entry to that date's heading.
- Use the Keep a Changelog category (Added, Changed, Fixed, Removed, Security) and
  write one or two sentences about the effect, not the implementation.
- End with the PR link and `fixes` or `refs` the issue, matching the PR body.
- A merge is not a deployment. Record production evidence in the release record
  and [docs/MIGRATION.md](docs/MIGRATION.md), not in the changelog.

The `Changelog entry` check enforces this on every PR. It fails when a changed
file other than a test (`*_test.py`, `*.test.sh`) or `CHANGELOG.md` has no new
entry under a date and category heading. Rewording or moving an existing entry
does not count as a new one. For a change that needs no entry, a maintainer applies
the `skip-changelog` label, which reruns the check. The check also validates the
heading structure (dates newest first, known categories) and warns when a new
entry is not under today's UTC date or does not link the PR yet. Run it locally
before pushing:

```bash
python3 scripts/demo/changelog_check.py origin/main HEAD
```

## Local checks

Install Bash, Python 3.9 or later with PyYAML, Git, jq, Helm, ShellCheck, actionlint and ruff
(`python3 -m pip install -r scripts/utils/lint-requirements.txt`). Keep production
kubeconfig and cloud credentials out of the test environment. Obtain shunit2:

```bash
git clone --branch v2.1.8 --depth 1 https://github.com/kward/shunit2.git .tools/shunit2
export SHUNIT2="$PWD/.tools/shunit2"
make lint
make test
```

`make check` runs `lint`, `test` and `renovate-discovery` in that order.

Every bash block in `docs/releases.md`, and in the Helmfile adoption section of
`docs/cutover.md`, needs a marker comment on the line before its fence:
`<!-- rehearse: <id> -->`, `<!-- not-rehearsed: <reason> -->` or
`<!-- session: <reason> -->`. `make test` fails on a block without one, on a
block of several commands that is not one `bash -euo pipefail <<'EOF'` script,
and on a script that reads a documented variable without guarding it.
[scripts/demo/runbook_blocks.py](scripts/demo/runbook_blocks.py) describes the
markers and says which test runs each rehearsed block.

The tests mock deployment commands and render pinned public charts. Public network
access is required for the chart repositories, but no production credentials are
used. Install the constrained Python libraries in a virtual environment with
`python3 -m pip install -c scripts/demo/oci-cli-constraints.txt PyYAML`.
The suite passes on Python 3.9 with only the constrained PyYAML installed. The
full constrained OCI CLI, which the `Demo tests` CI check installs with
`--require-hashes` from `scripts/demo/oci-cli-hashes.txt`, needs Python 3.13 or
later; local checks do not install it. The `pycparser` and `multidict` pins need
3.11, and below 3.13 three pins require `typing_extensions`, which the files do
not pin and hash checking therefore refuses. If a change or regenerated
constraints raise either minimum, update this section and the README Development
section.
The same shell/Python suites run in the `Demo tests` CI check. New behavior
needs tests; bugs need regression coverage. Preserve imported test assertions.

`make lint` runs ShellCheck for shared and example scripts and the node pool
initialization script in `ops/oke`, actionlint for workflows, JSON
syntax validation, and ruff for Python with the rules in `ruff.toml`. The script
handover uses the production writer's Helm version. The toolchain and schema
checks for Helmfile adoption are documented below.

## Dependency pins with a second location

Renovate updates the first location of a pin only. Each second location below fails
a test with the command or files to change, so a bump PR cannot pass CI and fail at
deployment.

- **Chart versions.** After a chart pin changes in either `deploy-all.sh`, run
  `python3 scripts/utils/update-chart-archives.py` and commit the resulting
  `scripts/demo/chart-archives.lock.json`. It downloads each of the four pinned archives,
  requires its SHA-256 to equal the digest in the publisher's `index.yaml`, and
  rewrites the `charts` map only. `--check` changes nothing and exits non-zero with
  the differences; the `Demo tests` CI job runs it. The deploy scripts enforce
  this lock: `scripts/demo/chart_archives.py` pulls each chart at
  its pinned version from the publisher and installs it only when the archive's
  SHA-256 matches, and `scripts/demo/jaeger-chart.sh` checks the Jaeger chart's
  built dependencies against `jaegerDependencies`. Helmfile enforces the lock too:
  `python3 scripts/demo/chart_archives.py state <dir>` pulls each repository chart of
  `helmfile.yaml` through the same check and writes the ignored
  `.helmfile-locked.yaml`, whose `chart:` fields are the verified local archives and
  which has no `repositories:`. It also requires each release's `version` to equal
  its `deploy-all.sh` pin and lock entry. `make validate` renders from that state.
  The update script never changes
  `jaegerDependencies`; maintain those entries by hand when the Jaeger chart
  commit changes its `Chart.lock`.
- **Helm and Kubernetes versions.** `scripts/demo/version_literals_test.py` reads
  the versions in `scripts/demo/helmfile-tools.lock.json` and lists every other
  literal that disagrees. Change all listed files in one commit. The kubectl
  download in the `deployer-access` job of `.github/workflows/ci.yml` is one of
  them and carries a literal SHA-256; replace it with the digest of the new
  release in the same commit.
- **kind.** The `adoption`, `deployer-access` and `operations` jobs in `.github/workflows/ci.yml`
  read the kind version, its SHA-256 and the `kindest/node` image from the workflow-level
  `env` definition (`KIND_VERSION`, `KIND_SHA256` and `KIND_NODE_IMAGE`). Change the three
  values together: `KIND_SHA256` is the SHA-256 of `kind-linux-amd64` from the kind release,
  and the node image's version follows the Kubernetes schema version above. The documented
  rehearsal command in `docs/helmfile-companions.md` carries the same image, and
  `scripts/demo/workflow_test.py` fails on a literal left in a job or a drifted doc copy.
- **Chart objects.** The deployer role is derived from the object inventory in
  `ops/rbac/chart-objects.json`. After a chart pin changes, run
  `python3 scripts/demo/helmfile_tools.py run -- python3 scripts/demo/chart_objects.py --check`.
  Without cluster access it renders the six releases the way the scripts install them
  and the ten Helmfile releases from the lock-verified `.helmfile-locked.yaml`, fails
  when the two paths differ, renders the four companions again as their first
  `helm install`, and lists every object and Helmfile release that has no record. It also fails when the inventory's `chartArchiveSHA256` differs from
  `scripts/demo/chart-archives.lock.json`, so a chart bump runs `--write` too.
  `--write` adds the records and copies the archive list; review them, then update
  `ops/rbac/deployer.yaml` until `deployer_access_test.py` passes
  ([deployer access](docs/deployer-access.md#changing-the-role)). Both modes
  also render the CRDs with `--include-crds` and fail when their names differ from
  the named CRD `get` grant that the drift report uses; change that grant and
  `MONITORING_CRDS` in `scripts/demo/deployer_access.py` together. The
  `Helmfile render and adoption rehearsal` CI job runs the check.
- **OCI CLI.** `scripts/demo/oci-cli-constraints.txt` records what the deployment
  runner installed, including packages already present, not only new ones (see its
  header). To regenerate it, take the full `pip freeze` output of the runner that
  performed the deployment after `oci-cli` was installed, keep the license header and
  provenance comment with the new run URL, and replace the pins. Update the literal
  assertions in `scripts/demo/verify_oci_cli_test.py` (`oci-cli`, `oci` and
  `python-dateutil`) in the same commit. Then run
  `python3 scripts/utils/update-oci-cli-hashes.py` and commit
  `scripts/demo/oci-cli-hashes.txt`, which the workflows install with
  `pip install --require-hashes`. The script asks PyPI for the SHA-256 of every
  file of each pinned release; `--check` changes nothing and exits non-zero when
  the file is stale. `scripts/demo/update_oci_cli_hashes_test.py` fails while the
  two files pin different versions. The install command builds only PyYAML from
  source ([deployer access](docs/deployer-access.md#oci-cli-installation)); when
  the pinned PyYAML has a wheel for the runner's Python, remove
  `--no-binary PyYAML` from the workflows that install the OCI CLI and
  `scripts/demo/workflow_test.py`.

## Renovate discovery

The `Renovate discovery` CI check validates configuration and verifies actual
extraction of every hosted dependency location. It runs the pinned
`ghcr.io/renovatebot/renovate` image, which Renovate updates itself. With Docker
available, reproduce it without credentials:

```bash
make renovate-discovery
```

The script runs the configuration validator, the extraction, and the checker. Set
`CONTAINER_ENGINE=podman` to use Podman instead of Docker. Preserve paired
OpenSearch/Dashboards 3.x updates. Do not duplicate dependency bumps already managed
by automation.

## Completing a Renovate update

Renovate runs as Mend's hosted app, through the organization's `forking-renovate`
installation, which works from the bot's own fork. `renovate.json` restricts no
update to a schedule: the repository default and the rule for the hosted demo paths
are both `at any time`, so every run of the app can raise an update. Mend starts
those runs, not this repository. Its
[plan table](https://docs.renovatebot.com/mend-hosted/overview/#resources-and-scheduling)
lists a run every four hours for an active repository on the community plans, and
that is what makes the check daily or better. Each Renovate PR links the job log of
the runs that happened. A release is proposed once it is seven days old, a fix for
a vulnerability alert at once, and nothing is automerged.

An image tag, digest or requirements update needs only its changelog entry. Two
hook images in `examples/oci/monitoring-values.yaml` are the exception:
`renovate.json` disables their tag updates, so Renovate raises their digests only.
The kubectl tag moves with the Kubernetes pins that
`scripts/demo/version_literals_test.py` lists. The `kube-webhook-certgen` tag moves
with the kube-prometheus-stack chart: `scripts/demo/oci_test.py` fails until it
equals the chart's default, so change it in the chart update's PR. Both values are
`tag@sha256:...` pins, and the digest decides what is pulled: change the digest
with the tag, or the old image still deploys. No test checks that the digest
belongs to the tag. The registry returns the digest of a tag's multi-architecture
index in the `docker-content-digest` header of
`curl -fsSIL -H 'Accept: application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json' https://registry.k8s.io/v2/kubectl/manifests/<tag>`.
For `ghcr.io/jkroepke/kube-webhook-certgen`, first take an anonymous token from
`https://ghcr.io/token?scope=repository:jkroepke/kube-webhook-certgen:pull` and
send it as `Authorization: Bearer <token>` to
`https://ghcr.io/v2/jkroepke/kube-webhook-certgen/manifests/<tag>`. A chart or tool
version update also leaves a
[second location](#dependency-pins-with-a-second-location) stale, and its checks fail
until a maintainer pushes the refreshed files to the bot's branch. CI builds those
files; the push stays with a maintainer. The hosted app runs no repository command
([post-upgrade tasks](https://docs.renovatebot.com/configuration-options/#postupgradetasks)
are blocked there by default), and its branches are on the bot's fork, which a
workflow of this repository cannot push to.

The `Pin refresh patch` job of
[pin-refresh.yml](.github/workflows/pin-refresh.yml) runs on each Renovate PR that
changes `helmfile.yaml`, a `deploy-all.sh`, `scripts/demo/helmfile-tools.lock.json`
or `scripts/demo/jaeger-chart.sh`. On the PR head it runs
`python3 scripts/demo/pin_refresh.py`, which refreshes the files of the table in
step 2 and adds a changelog entry that names each moved pin, and it uploads the diff
as the artifact `pin-refresh-patch`. The job reads the repository and nothing else:
it holds no secret and cannot commit, push or comment. It passes whether or not it
found something to refresh, and it fails when a refresh command fails or a file
other than the four below changed.

1. Open the `Pin refresh patch` check of the PR. Its summary lists what the refresh
   changed and has these commands with the run and the commit it ran on filled in.
   They check out the bot's branch, download the patch and stage it. Read it before
   you commit it:

   ```bash
   bash -euo pipefail <<'EOF'
   gh pr checkout <number>
   if [ "$(git rev-parse HEAD)" != <commit> ]; then
     echo "HEAD is not <commit>, the commit this patch was built on." >&2
     exit 1
   fi
   dir=$(mktemp -d)
   gh run download <run> --repo jaegertracing/jaeger-demo --name pin-refresh-patch --dir "$dir"
   git apply --stat "$dir/pin-refresh.patch"
   git apply --index "$dir/pin-refresh.patch"
   EOF
   git diff --cached
   ```

   A patch belongs to the commit it was built on. When Renovate updates the PR after
   the run, the lock files it left alone still take an older patch cleanly, with the
   previous version's checksums and changelog entry. The commands therefore apply
   nothing unless the branch is at that commit; use the summary of the PR's latest
   `Pin refresh` run instead.

   The bot allows maintainer edits, and `gh pr checkout` sets the branch up to push
   to its fork. The patch touches at most `CHANGELOG.md`,
   `scripts/demo/chart-archives.lock.json`, `ops/rbac/chart-objects.json` and
   `scripts/demo/helmfile-tools.lock.json`; do not apply one that touches anything
   else. It applies to the head it was built on. Until someone else pushes to the
   branch, Renovate recreates it when it conflicts with `main` or a newer version
   passes the release age, and each new head gets a new run and a new patch.

2. Review the diff, and finish what the patch does not cover. The table has the
   command the job ran for each kind of update; run it by hand when a run has no
   patch, for example on a branch cut before the job existed.

   | The PR changes | The job runs | In the patch | Still by hand |
   | --- | --- | --- | --- |
   | A chart version in `helmfile.yaml` and its `deploy-all.sh` | `python3 scripts/utils/update-chart-archives.py`, then `python3 scripts/demo/helmfile_tools.py run -- python3 scripts/demo/chart_objects.py --write` | `scripts/demo/chart-archives.lock.json` and `ops/rbac/chart-objects.json` | A role change, when the inventory gained records |
   | A tool version in `scripts/demo/helmfile-tools.lock.json` | `python3 scripts/demo/helmfile_tools.py refresh <tool>` with `helm`, `helmfile`, `helm-diff` or `kubeconform`, then the inventory command above | The lock's checksums | For Helm, each literal that `scripts/demo/version_literals_test.py` lists. For helm-diff, the release named in `scripts/demo/deployer_access.py`, once its requests are read again; `scripts/demo/deployer_access_test.py` fails until then |
   | The Jaeger chart commit in `scripts/demo/jaeger-chart.sh` | The inventory command above | `ops/rbac/chart-objects.json` when the render changed | The changelog entry. When the commit changes the chart's `Chart.lock`, also the `jaegerDependencies` of the chart lock, first: the inventory command builds the chart and fails while its dependencies differ from that list, so the job fails and attaches no patch until they are pushed |

   Run `make helmfile-tools` after a tool version update: it downloads the new
   archives against the refreshed checksums and starts each tool.

   New records in `ops/rbac/chart-objects.json` mean the chart added or renamed
   objects. `--write` removes no record. When the CRD names changed it still writes
   the inventory and exits with status 3, and the job summary says that the named
   grant has to change; the chart objects entry of
   [dependency pins with a second location](#dependency-pins-with-a-second-location)
   has the rest. If the deployer role has to change, change `ops/rbac/deployer.yaml`
   in the PR until `scripts/demo/deployer_access_test.py` passes. An administrator
   applies it after the merge and before the next scheduled run
   ([changing the role](docs/deployer-access.md#changing-the-role)).

   No test covers prose. Search for the old version and correct each place that
   describes the current pin, such as the toolchain versions in `docs/releases.md`,
   the values URL at the top of `examples/otel-demo/otel-demo-values.yaml` and the
   object counts in this file. Leave the changelog and the dated records in
   `docs/MIGRATION.md` as they are:

   ```bash
   git grep -nF '<old version>'
   ```

3. Finish the [changelog](#changelog) entry in `CHANGELOG.md`. The patch adds one
   under `Changed` and the UTC date of the run that names the old and the new
   version and links the PR. Add what the next deployment replaces, and move the
   entry if the merge lands on a later date. The job adds no entry when the
   changelog already links the PR or when no lock names a new version. When `main`
   gains a section for the same date before the merge, updating the branch
   conflicts in `CHANGELOG.md`; keep both entries under the one date heading.

4. Commit with `git commit -s`, run the checks and push:

   ```bash
   make lint
   make test
   python3 scripts/demo/changelog_check.py origin/main HEAD
   git push
   ```

5. Keep the branch current yourself from here. After a push by anyone else, Renovate
   [stops updating the branch](https://docs.renovatebot.com/updating-rebasing/#no-rebasing-if-you-have-made-edits).
   Use `gh pr update-branch <number>` when `main` moves. Do not tick the rebase
   checkbox in the PR body: Renovate then recreates the branch without your commits.

6. Get a review from another maintainer. Branch protection on `main` requires an
   approval from someone other than the last pusher, so the maintainer who pushed
   cannot approve the PR. Without a second code owner, a maintainer on the rule's
   review bypass list merges it; the required checks still apply. Read the rule
   with `gh api repos/jaegertracing/jaeger-demo/branches/main/protection`.

7. Squash-merge under a subject in the repository's form. Renovate's titles are not
   capitalized after the prefix, so set it, for example
   `chore(deps): Update kube-prometheus-stack to 93.9.0`.

A merge is not a deployment. The next scheduled run applies a merged chart change
unattended; to upgrade under review instead, pause the schedule before merging
([daily component updates](docs/releases.md#daily-component-updates)).

## Production changes

Tests and PRs require no production access. Keep production workflows main-only. Scheduled deployment requires the
[activation and verification procedure](docs/cutover.md#review-scheduled-scope). The Kubernetes access both deployment identities hold is defined in [ops/rbac/deployer.yaml](ops/rbac/deployer.yaml); a change to it is an access change that an administrator applies after review ([deployer access](docs/deployer-access.md)). Repository
protection and DCO/Renovate app coverage must be verified, not inferred from files.

The first access transition, script handover, Helmfile adoption and final
acceptance require human verification of concrete inputs and evidence. Subsequent
routine operations follow the accepted [release process](docs/releases.md).
Never place credentials, raw secrets or unreviewed live configuration in a commit,
issue, PR or test fixture.

## Helmfile adoption tooling

Local commands and the credential-free CI check use the same [toolchain lock](scripts/demo/helmfile-tools.lock.json).
It pins Helm 4.3.2, the major and version recorded by the deployment writer, plus
Helmfile, helm-diff and kubeconform. Linux and macOS on amd64 and arm64 are supported.
Python 3, curl and PyYAML are required. No Kubernetes or Oracle credentials are needed
to verify tools or validate a local render.

```bash
make helmfile-tools
python3 scripts/demo/helmfile_tools.py run -- helmfile --version
make validate-manifests MANIFESTS='rendered-applications.yaml rendered-companions.yaml'
```

The wrapper downloads official release archives into the ignored `.tools/helmfile-archives`
cache, checks SHA-256 on every use, and extracts the pinned executable and diff plugin
into a temporary directory for each command. It selects that plugin explicitly. The
`run` subcommand inherits the caller's environment, including any configured kubeconfig.
Use credential-free inputs for local render and validation. The cache includes the
hash-verified Kubernetes OpenAPI specification when running schema validation.

Pass complete YAML streams with the monitoring chart's CRDs included. The validator
uses the upstream Kubernetes v1.37.0 OpenAPI definitions and the exact served CRD
schemas in those streams. It checks exact API group, version and kind, applies
strict field and type checks, and fails on missing schemas. Native optional fields
accept Kubernetes' null-as-omitted representation. Server-side defaulting, CEL and
webhook behavior are tested against Kubernetes during adoption rehearsals.
The credential-free rehearsal renders 222 application objects plus 12 supplemental
objects at the current pins and validates all 234, including ten CRDs, with zero skips.

Renovate discovers all four tool releases and opens reviewable updates. For a version
change, refresh that tool's checksums from its official release and review the lock diff:

```bash
python3 scripts/demo/helmfile_tools.py refresh helmfile
make helmfile-tools
```

The SHA-256 keys include the version, so changing a version alone fails verification.
For a Kubernetes version update, select the production API version and review the
SHA-256 of `api/openapi-spec/swagger.json` from that tagged release. Verify the
combined render and include the changes to versions, checksums and validation results
in the release record.
