<!-- Copyright (c) 2026 The Jaeger Authors. -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

# Hosted-demo releases

Run `make validate` before submitting a configuration change. It compares the six Helmfile application releases to the script-era inputs and checks both application and supplemental resources against the target Kubernetes and chart schemas. The dependency check pairs script and Helmfile chart updates while both engines exist. Which engine deploys is set by [the engine switch](#the-engine-switch); the [migration plan](MIGRATION.md) records which one production runs. [Application validation](helmfile-applications.md) · [Adoption rehearsal](helmfile-companions.md)

A deployment release is a configuration commit plus the chart and tool versions,
Jaeger and HotROD image references and digests, and verification evidence.
`jaegertracing/jaeger` publishes the product images. This repository deploys them;
it does not create a second Jaeger product version or image-publishing pipeline.

## Current stage

The extraction retains the existing shell scripts and Python reconciler.
Manual deployments use a reviewed GitHub environment. The
[script schedule](cutover.md#review-scheduled-scope) runs the same `deploy` job
and reconciler in its own environment, `demo-scheduled`, behind the
`DEMO_SCHEDULE_ENABLED` switch. The same job can run the
[Helmfile engine](#helmfile-engine) instead of the scripts. Scheduled runs take
the scripts until `DEMO_DEPLOY_ENGINE` is `helmfile`, manual runs take Helmfile
unless they set `engine=scripts`, and once a companion release is installed the
scripts refuse to run
([the engine switch](#the-engine-switch),
[Helmfile conversion](https://github.com/jaegertracing/jaeger-demo/issues/1)). The
generated bundle and read-only `plan` operation of the earlier design are retired
([migration plan](MIGRATION.md#execution-contract)).

The current workflow supports these inputs:

| Input | Use |
| --- | --- |
| `expected_config_sha` | Full reviewed configuration SHA. Required with `engine=helmfile`. With `engine=scripts` it activates the restricted single-stack Jaeger handover guards |
| `demo_stack` | `oci`, `otel`, or `all`. Scripts only |
| `otel_deploy_scope` | Component selection; despite its name it also selects OCI `jaeger` or `monitoring`. Scripts only |
| `jaeger_image_tag` | Explicit Jaeger snapshot tag |
| `hotrod_image_tag` | Explicit HotROD snapshot tag |
| `image_tag` | Shared fallback when an independent tag is omitted |
| `engine` | `helmfile` (default) or `scripts`. `scripts` is refused while a `demo-resources` companion release is installed ([the engine switch](#the-engine-switch)) |
| `helmfile_operation` | Helmfile only: `apply` (default) or `install-companion` |
| `companion_namespace` | Helmfile `install-companion` only: `default`, `jaeger`, `opensearch` or `otel-demo`; otherwise `none` |

A reviewed scripts-engine run (`expected_config_sha` set) supplies each stack's
published commit tags, using separate OCI and OTel dispatches when they run
different images, and does not use `latest` or leave image selection implicit.
Default image selection resolves upstream `jaegertracing/jaeger` main, never this
configuration repository's SHA. Jaeger and HotROD tags can differ because they are
published independently. The scripts render tag references, so record the
resolved digests. The Helmfile engine resolves the same tags and, in `digest`
mode, pins both images by digest ([images](#images)).

A manual run that leaves the tags empty requires a published snapshot for upstream
`main` HEAD. When there is none, typically because the upstream CI run for that
commit did not finish, each selected Jaeger component fails before its release is
changed, and the error names the cause. The run continues with the other selected
components, as after any component failure, so a run that also selects a component
other than Jaeger may change the cluster even though it fails. Dispatch again with
`image_tag=latest`, which the resolver verifies and turns into the newest published
commit tag, or with an explicit published commit tag. A missing explicit tag fails
without this hint. Only the daily schedule falls back to the newest published tag
on its own.

The script reconciler can deploy OTel before OCI and continue independent
components after a failure. The stricter OCI-before-OTel failure gate is a Helmfile
requirement, not an extraction guarantee. Existing public smoke checks also do not
replace the complete health acceptance below.

## Release record

Before a production transition, prepare a private operational record containing:

- The merged configuration commit and source-extraction cutoff.
- The exact workflow inputs and selected components/releases.
- Jaeger chart source commit, other chart versions, resolved dependency archives
  and checksums, tool versions and checksums, and pinned Action revisions.
- Independent Jaeger/HotROD image commits, exact references and resolved digests.
- Prior Helm revisions for each affected release, supplemental resource identities
  and captured specs, PVC bindings/capacities, ingress routes and TLS references.
- Rendered changes, explained live drift, a fresh functional baseline, verification
  steps and the exact rollback scope.
- The human-verification decision, time, and hash of the frozen record.

Freeze configuration and all consequential inputs between verification and
execution. If they change, regenerate the record and obtain verification for the
changed consequential inputs. A moving tag or unpinned tool cannot satisfy this
contract merely because its final value appears in a job log. This is an
operational gate; no tool rejects drift automatically. Helmfile adds a live drift
report.

Production and credential-free chart tests pin Helm v4.3.2, the version observed
in the November 17, 2026 core deployment writer. Compare fresh release revisions
and timestamps with that writer evidence before handover; the Cloud Shell client
version is not evidence of the last release writer. Freeze and verify the other
tool versions and checksums in the operational record as well.
`scripts/demo/oci-cli-constraints.txt` pins OCI CLI 3.96.3 and the dependency
versions observed in the same writer, and `scripts/demo/oci-cli-hashes.txt`
repeats those pins with the SHA-256 of every file PyPI publishes for them. Before
any step holds the OCI API key, the workflow installs that file with
`pip install --require-hashes`, so a file or dependency that is not listed stops
the run. The OKE setup action's own pip command then runs under the same
constraints with no package index, so it can only confirm that installation. After
setup, `python scripts/demo/verify_oci_cli.py` checks every pinned distribution and
the CLI executable's version, including when the action's installed marker skips
installation. A rejected tool check cannot start reconciliation.
Credential-free CI runs the same installation and check. The trace-reset and
volume-expansion workflows install, constrain and check the same way after
checkout and before they verify the deployment identity's access.
[Deployer access](deployer-access.md#oci-cli-installation) lists what hash
checking does not cover, chiefly the PyYAML source build, and which steps receive
the API key.
Kubectl follows the live cluster's Kubernetes version; record its exact version
and checksum along with the runner image used for handover. Supply
`expected_config_sha` during the reviewed script handover. The workflow
rejects a different configuration SHA before configuring OKE access. Verify the
dispatched run's `headSha` and retain that evidence. Do not execute a different
configuration revision under an earlier approval.

With a reviewed SHA, only a manual single-stack Jaeger upgrade with explicit
commit tags is permitted. Existing deployed release state, Helm storage/namespace
and required objects are checked before application writes; the Helm commands
cannot fall back to installation. See the [handover permission checks](cutover.md#check-the-restricted-handover-path).
OTel ingress apply or certificate-read failures prevent a successful component
record.
Without a reviewed SHA, ordinary deployment and schedule selection behavior is
unchanged. Scheduling still requires its separate scope/access decision.

After the run, append its URL, actual inputs, changed releases, resulting Helm
revisions, image digests, checks and outcomes. A Helmfile run writes these itself
([deployment record](#deployment-record)). Mark it successful only after the
functional checks pass. The existing `default/jaeger-demo-deployment-revisions`
ConfigMap stores component fingerprints; it is not a complete release record or
an authoritative last-known-good image-digest store.

Keep a sanitized release summary with the configuration history. Keep detailed
operational records privately through migration acceptance and while any recorded
revision remains a supported rollback target. Where that private record is kept,
who can read it and for how long are the maintainer's decision. It was left open
at [final acceptance](#final-acceptance-checklist) and is not recorded here yet; expiring
GitHub logs and artifacts alone are insufficient. Never publish Secret contents,
credentials, raw Helm values or unreviewed configuration payloads.

The public record of a change has three parts, and no separate release notes are
written:

- The [CHANGELOG.md](../CHANGELOG.md) entry says what the merge changed in the
  repository. A merge is not a deployment.
- The dated entry in the
  [migration plan's evidence](MIGRATION.md#current-evidence-and-unresolved-gates)
  says what happened in production, sanitized: the run links, the releases and
  revisions that changed, the checks and who approved.
- The run's [deployment record](#deployment-record) holds the detail for 90 days.

## Change and verification process

1. Open a scoped issue and PR. Run local checks and credential-free CI, update the
   affected documentation, and obtain maintainer review.
2. Merge to main. The extraction must use a history-preserving merge that retains
   both imported authored history and the seed commit. Later PRs follow the
   repository's normal merge policy.
3. Prepare and verify the frozen release record. For the initial transition use
   the checkpoints in [cutover.md](cutover.md). Routine accepted operations do not
   require repeated permission, but access changes, destructive resets and changes
   to the documented invariants need a concrete decision.
4. Deploy only the selected components, using the reviewed inputs. A failed run
   remains failed even if unrelated components succeed.
5. Verify fresh trace write/read, current generated traffic, UI and public routes,
   finite SPM calls and latency under load, Grafana, TLS and the configured analytics
   behavior on both demos. The traffic and SPM evidence must be newer than the
   change: a span or a bucket from before it says nothing about it. The Helmfile engine binds
   its checks to the change itself; after a change made another way, pass its time,
   as in `python3 scripts/demo/stack_health.py --stack otel --since 2026-11-25T16:37:00Z`.
   Compare namespace/release names, Service addresses and
   PVC bindings against the pre-run record.
6. Record the result. Diagnose failures before retrying or rolling back; do not
   promote an unverified result to last-known-good state.

## Daily component updates

The scheduled run is the `deploy` job of `ci-deploy-demo.yml` on `main`, in the
`demo-scheduled` environment. [The engine switch](#the-engine-switch) decides what
that job runs: `scripts/demo/deploy.py` unless the repository variable
`DEMO_DEPLOY_ENGINE` is `helmfile`, and the [Helmfile engine](#helmfile-engine)
while it is. Read the variable before you read a scheduled run, because the two
engines select, verify and record differently:

<!-- not-rehearsed: reads a repository variable from GitHub -->
```bash
gh variable get DEMO_DEPLOY_ENGINE --repo jaegertracing/jaeger-demo
```

Under either engine the run resolves the Jaeger and HotROD snapshot images from
upstream `main` when it starts and uses the reviewed configuration on main.
Renovate proposes chart, image and dependency changes for maintainer review, with
a seven-day release-age policy and manual merges, and the next daily run applies
what was merged. A chart or tool version update cannot merge until a maintainer
pushes the refreshed lock files and the changelog entry to the bot's branch. CI
builds them as a patch for that push
([completing a Renovate update](../CONTRIBUTING.md#completing-a-renovate-update)). Unchanged storage, monitoring and sample-application inputs retain
their current releases.

Generated trace history is disposable. No workflow or script takes or restores a
backup, and no deployment waits for one. Manual and scheduled OpenSearch upgrades
preserve the existing PVC and create no snapshot, restored volume or test Pod. If
the stored format becomes unusable, historical traces are lost. After an
explicitly approved repair, new traffic repopulates the demo. See
[OpenSearch storage maintenance](#opensearch-storage-maintenance).

A chart version and its application version can differ: a chart-only release
repackages the same OpenSearch or Dashboards version. Manual and scheduled runs
require each release to be `deployed` at its chart pin and read the
application version with `helm get metadata`, which uses the Helm release
Secret reads the upgrade already needs.

### With the scripts engine

The run calls `scripts/demo/deploy.py`, as a manual `engine=scripts` run does, and
resolves the Jaeger and HotROD snapshot tags independently. Both Jaeger releases
refresh daily. Each successful component records its fingerprint by merge-patching
only its own key in `default/jaeger-demo-deployment-revisions`; a first manual
install creates the ConfigMap.

| Component | Helm releases | Daily action and checks |
| --- | --- | --- |
| OpenSearch | `opensearch/opensearch`, `opensearch/opensearch-dashboards` | On input changes, upgrade OpenSearch on its existing PVC, wait for the StatefulSet, then upgrade Dashboards and wait for its Deployment. The Dashboards Pod is Ready only when its status API answers 200. Check the database and Dashboards versions against each chart's application version and write/read a fresh trace before recording success. The public Dashboards status is read up to 30 times, two seconds apart, while the route answers 502, 503 or 504 or the connection fails. The engine version is read as the `demo-operator` user, and the public check requires OpenSearch to refuse a write from an anonymous Dashboards session ([OpenSearch credentials](#opensearch-credentials)). After a Dashboards rollout, also run the [console and menu check](../examples/otel-demo/README.md#verifying-the-deployment). |
| OTel Jaeger and HotROD | `jaeger/jaeger` | Refresh published snapshots, verify collector and HotROD endpoints, generator rollout, public query and UI. Check Helm ownership and update HotROD in place. An immutable selector change needs a separate reviewed migration. |
| OTel sample application | `otel-demo/otel-demo` | On input changes, upgrade the reviewed chart and values, then verify the collector agent, frontend and load generator. After a rollout, also run the [control-interface check](../examples/otel-demo/README.md#verifying-the-deployment). |
| OCI Jaeger and HotROD | `default/jaeger` | Refresh published snapshots, verify Jaeger, HotROD and generator rollouts, public HotROD dispatch and the Jaeger services API. Check the UI during post-run verification. |
| OCI monitoring | `default/prometheus` | On input changes, upgrade the reviewed monitoring chart and values, and wait for Grafana rollout. Check the public Grafana health endpoint as part of operator verification. The next scheduled run applies a merged chart or values change unattended; to upgrade under review instead, set `DEMO_SCHEDULE_ENABLED` to `false` before merging and follow [When a change alters a release's objects](#when-a-change-alters-a-releases-objects). |

A scheduled run selects both Jaeger components and every component whose
fingerprint differs from its key in the ConfigMap, including a missing key. It
requires that ConfigMap and the existing releases, and upgrades in place only:
it installs no release and creates no namespace. Both Jaeger releases must have
Helm status `deployed`. Any other release may be `deployed` or `failed`, and a
failed one is upgraded in place. A release in a `pending-*` state is refused until
an operator repairs it. Charts install only from archives whose SHA-256 matches
`scripts/demo/chart-archives.lock.json`, checked before any cluster change. A change
that adds, removes or renames an object is applied like any other once the
deployer role covers it. See
[When a change alters a release's objects](#when-a-change-alters-a-releases-objects).

Once the schedule is enabled, a merged change to the OpenSearch and Dashboards
charts is applied in place by the next scheduled run, on the existing PVC and
without a backup. The run compares the data PVC and its bound volume before and
after the upgrade. To apply an engine upgrade under review instead, merge after
the 13:00 UTC run or pause the schedule, dispatch the manual
`otel` / `opensearch` upgrade, and let it finish. A manual upgrade takes no
backup either, and an OpenSearch engine upgrade cannot be rolled back with Helm.
Its successful result records the OpenSearch fingerprint, so the next
scheduled run does not select OpenSearch again.

An OpenSearch failure holds both dependent OTel components. Independent OCI
updates may succeed in the same run. A failed component keeps its preceding
fingerprint. Inspect each component outcome and its live Helm history before a
retry, especially when OpenSearch upgraded before Dashboards failed.

### With the Helmfile engine

A scheduled Helmfile run is an `apply` in `digest` mode. It refuses `live` mode and
installs no release ([images](#images)). An operator sees four differences from the
scripts:

- **Selection.** No fingerprint selects components. Every run applies all ten
  releases, the six application releases of the table above and the four
  `demo-resources` companions, each alone, and `helm diff` decides which ones
  change. A `deployed` release with an empty diff keeps its revision. A `failed`
  release is synced even when its diff is empty. A release in any other state
  stops the run before a write.
- **Order.** The OCI releases and the OCI checks finish before any OTel release is
  touched, and OTel never starts when OCI fails.
- **Checks.** Each stack is verified even when nothing changed, after its trace
  generator was restarted. The three OTel Certificates must be present and Ready,
  which the scripts only log, and each Jaeger and HotROD workload must run the
  image the run validated. The traffic and SPM evidence of each stack must be
  newer than the start of its checks, which adds three to four minutes per stack
  ([what a Helmfile run does](#what-a-helmfile-run-does), step 5).
- **Record.** Every reconcile, also a refused or failed one, and every image gate
  rejection writes `deploy-record.json`, and the job uploads it. A run that fails
  in an earlier step, such as the toolchain or chart preparation or the access
  check, never reaches reconcile and leaves no record: read the failed step's log
  instead. A stack's component fingerprints are patched only after its checks
  pass, to keep the scripts' ConfigMap current for a later return to them.

[What a Helmfile run does](#what-a-helmfile-run-does) lists the steps and checks,
[when a Helmfile run fails](#when-a-helmfile-run-fails) the failure cases, and
[deployment record](#deployment-record) the fields. The operator checks that the
table names after a rollout (the Dashboards console and menu check, the OTel Demo
control-interface check and the public Grafana health endpoint) do not depend on
the engine.

A merged change to the OpenSearch and Dashboards charts is applied in place by the
next scheduled run under this engine too, on the existing PVC and without a backup,
and the run requires the data claim and its volume to be unchanged afterwards. To
apply it under review instead, merge after the 13:00 UTC run or pause the schedule,
and dispatch a manual `engine=helmfile` apply. That run ignores `demo_stack` and
`otel_deploy_scope` and reconciles all ten releases
([the engine switch](#the-engine-switch)).

### Accepting the first scheduled run

Before activation, review the scope read-only with the schedule disabled. After
activation, use the first actual scheduled run to accept the deployment, and
record its run URL. The scheduled failure notification includes the run ID in
`#jaeger-operations`. Accept the run by the engine it took.

**Scripts engine.** Reconcile the six releases and five component fingerprints
with the pre-run record, and verify fresh traces, public health, TLS and storage
bindings.
[Activation and first-run criteria](cutover.md#review-scheduled-scope)

**Helmfile engine.** Six releases and five fingerprints leave out the four
companions, so accept on the run's own record. A re-run is a new attempt of the
same run with its own artifact, `deploy-record-<run id>-<attempt>`, and the record
names the run but not the attempt. The first block therefore reads the run's
latest attempt, requires the run to be completed and successful, and downloads
only that attempt's record, so an earlier attempt's record cannot stand in for a
later one that failed. It serves a run of either event:

<!-- not-rehearsed: reads the run and downloads its artifact from GitHub -->
```bash
bash -euo pipefail <<'EOF'
: "${RUN_ID:?Set the run ID}"
run=$(gh run view "$RUN_ID" --repo jaegertracing/jaeger-demo --json attempt,event,status,conclusion)
jq -e '.status == "completed" and .conclusion == "success"' <<<"$run"
attempt=$(jq -r .attempt <<<"$run")
gh run download "$RUN_ID" --repo jaegertracing/jaeger-demo \
  --name "deploy-record-$RUN_ID-$attempt" --dir "deploy-record-$RUN_ID-$attempt"
echo "Downloaded the record of attempt $attempt ($(jq -r .event <<<"$run")): set RUN_ATTEMPT=$attempt"
EOF
```

The second block reads that record and requires a scheduled digest-mode apply
that succeeded, verified OCI before OTel, left all ten releases `deployed` and
patched the five fingerprints:

<!-- rehearse: scheduled-record -->
```bash
bash -euo pipefail <<'EOF'
: "${RUN_ID:?Set the scheduled run ID}" "${RUN_ATTEMPT:?Set the attempt the download printed}"
record="deploy-record-$RUN_ID-$RUN_ATTEMPT/deploy-record.json"
jq -e --arg run "$RUN_ID" '
  .run == $run and .event == "schedule" and .outcome == "succeeded"
  and .operation == "apply" and .imageMode == "digest"
  and .verifiedStacks == ["oci", "otel"] and .generatorRestarts == ["oci", "otel"]
  and (.releases | length) == 10 and all(.releases[]; .statusAfter == "deployed")
  and (.fingerprints | length) == 5' "$record"
jq -r '.releases[] | [.id, .revisionBefore, .revisionAfter, .changed] | @tsv' "$record"
echo "Accepted on attempt $RUN_ATTEMPT of run $RUN_ID"
EOF
```

Each `jq -e` check prints `true`, or its block stops there. The
table that follows has the revisions to compare with the
pre-run record: a release whose inputs did not change keeps its revision. The
record's `checks` hold each stack's check results with the running image
references. Then verify fresh traces in both Jaeger instances, the public routes
and their certificates, and that the OpenSearch data claim is still bound to its
volume, as for a scripts run. Keep the run URL and the record in the release
record; the artifact expires after 90 days.

## Failure handling

A manual or scheduled run of the `deploy` job that fails, is cancelled or times
out posts to `#jaeger-operations` with its status. The job is limited to
330 minutes and its reconcile step to 300, which leaves 30 minutes for setup
and the notification.

A trace reset or volume expansion run that fails, is cancelled or times out
posts to the same channel from its own job, with the same fields; a reset also
names its operation, `list` or `reset`, and never its acknowledgment. Every
step of both jobs has its own limit, and the limits together stay a few minutes
under the job limit, so a stalled step, setup included, cannot keep the
notification from running. The reset job is limited to 70 minutes and its reset
step to 40; the script starts no delete after 15 minutes, so a slow reset stops
with an error and still restarts Jaeger before the step limit. The expansion job
is limited to 85 minutes and its expansion step to 55, five more than the
script's own 50-minute wait.

A run that ends before its job starts, for example while it waits for approval
or when a newer pending run replaces it, runs no steps and cannot report itself.
The [run observer](../.github/workflows/demo-run-observer.yml) posts to the same
channel for a deploy, smoke-check, trace-reset or volume-expansion run that was
cancelled, failed, timed out or failed at startup while none of its jobs reached
a runner. It stays silent when a job did start, because that job reports itself.
The observer runs from the workflow file on `main` and does not report its own
failures. A run whose writer job never starts, for example because a reviewer
rejects its approval, is reported too. The reset and volume-expansion workflows
first run a main-branch guard job, which has no notification; the observer does
not count it as a started job.

The deployment, trace-reset and volume-expansion workflows share the
concurrency group `jaeger-otel-demo-opensearch-recovery` with
`cancel-in-progress: false`, so one of them runs at a time and a running writer is
never cancelled. GitHub keeps one waiting run per group: a newer waiting run
cancels an older waiting one. Do not dispatch a manual writer close to 13:00 UTC,
and do not leave a dispatched run waiting for approval across 13:00 UTC; either
can cost the scheduled run or the manual one.

### A waiting run replaced by a newer one

This is accepted behavior
([#102](https://github.com/jaegertracing/jaeger-demo/issues/102)), and
`scripts/demo/workflow_test.py` asserts the setting on all three workflows.
GitHub documents a
[`queue: max`](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#concurrency)
setting that keeps up to 100 waiting runs per group instead of one. It is not
used, because actionlint 1.7.12, the version CI runs and the newest release on
2026-11-24, rejects the key
([rhysd/actionlint#657](https://github.com/rhysd/actionlint/issues/657)). Adopt
it in all three workflows in one change once a released actionlint accepts it.

Until then a writer that waits is cancelled as soon as another writer starts to
wait in the group. The usual case is the 13:00 UTC run waiting behind a long
manual run when someone dispatches a second writer. GitHub does not document
whether a run that waits for `demo-apply` approval already holds the group, so
treat it as holding it: other writers wait behind it, and the rule above applies.

The cancelled run changed nothing in the cluster. The run observer reports a
cancelled deploy, reset or volume-expansion run. When the observer reports a
cancelled scheduled run:

1. Open the run and confirm that its job has no steps and that another writer
   was created while it waited. A run with steps is a different failure; follow
   the rest of this section.
2. Decide whether the update can wait a day. The next scheduled run selects both
   Jaeger components and every component whose fingerprint still differs, so the
   skipped update is applied then and no merged change is lost. If it can wait,
   nothing more is needed.
3. To apply it the same day, first list the writers that are running or waiting
   and let them finish:

   <!-- not-rehearsed: lists workflow runs on GitHub -->
   ```bash
   bash -euo pipefail <<'EOF'
   for workflow in ci-deploy-demo.yml ci-opensearch-reset.yml ci-opensearch-volume-expand.yml; do
     gh api --paginate \
       "repos/jaegertracing/jaeger-demo/actions/workflows/$workflow/runs?per_page=100" \
       --jq '.workflow_runs[] | select(.status != "completed") | {id, event, status, created_at, html_url}'
   done
   EOF
   ```

   Then re-run the cancelled scheduled run. A re-run deploys only while `main` is
   still at the run's commit and stops at its first step otherwise. After a later
   merge, wait for the next scheduled run or dispatch the stack and scope that
   must not wait as a manual run, which needs a `demo-apply` reviewer. A re-run
   or a dispatch waits in the group like any other writer, so start it only when
   the list is empty.

What a failed run leaves behind:

- A failed component's fingerprint is not recorded, so the next run selects and
  retries it. Components that succeeded in the same run keep their new keys.
- An OpenSearch failure blocks the dependent OTel components in that run.
- An OpenSearch component that fails with `Public Dashboards status was
  unavailable after 30 attempts` had already upgraded both releases: the public
  route kept answering 502, 503 or 504, or the connection failed, for the whole
  wait. The message ends with the last status. Check the Dashboards Pod's
  readiness and the ingress before a rerun.
- A scheduled run refuses a release in a `pending-*` state, and a failed Jaeger
  release, until an operator repairs it.
- A run that stops at **Verify the deployment identity's access** changed
  nothing. The credential lacks part of `ops/rbac/deployer.yaml`; an
  administrator applies the role and reruns `check`
  ([deployer access](deployer-access.md)).
- A re-run of a scheduled run deploys only at the current `main` commit. After a
  later merge, wait for the next scheduled run or dispatch manually.

A failure leaves the schedule switch enabled, so the next scheduled run retries.
Set the repository variable `DEMO_SCHEDULE_ENABLED` to `false` to
pause future scheduled jobs while inspecting a failure. Check queued and running
writers separately and let an active Helm transaction finish before rolling back.
Preserve the failed run's diagnostics and compare actual release state with the
recorded prior revisions. Inspect a pending Helm operation before deciding how
to recover it. [Pause and resume the script schedule](cutover.md#review-scheduled-scope).

For an application release, a previously recorded revision can be restored with
`helm rollback` after verifying that its values, images and external dependencies
remain usable. Use the namespace as well as the release name because two releases
are named `jaeger`. Follow the exact recorded rollback procedure, then repeat the
functional checks. Restore supplemental resources and fingerprint state only from
reviewed pre-run captures and only after verifying the resulting deployment.

OpenSearch downgrade, `clean`, `cleanup.sh`, namespace deletion and PVC deletion
are not generic rollback procedures. Storage expansion cannot be reversed by
shrinking the PVC. Disposable trace data allows a separately approved narrow
[reset](#reset-the-trace-data); it does not authorize routine destructive maintenance.

### Symptoms seen on the hosted demo

Diagnose before any retry or rollback
([incidents and escalation](cutover.md#incidents-and-escalation)). Each row is a
failure that happened, with where it is recorded:

| Symptom | Seen cause | What resolved it |
| --- | --- | --- |
| OTel verification fails or the `checkout` trace query finds nothing while every Pod runs; Jaeger logs rejected bulk requests | The OpenSearch data volume passed the flood-stage watermark and the indices became read-only ([#187](https://github.com/jaegertracing/jaeger-demo/issues/187)) | Space freed by the index cleaner; OpenSearch lifts the block itself. The [disk alerts](../examples/otel-demo/README.md#opensearch-disk-alerts) and 7-day [retention](../examples/otel-demo/README.md#index-retention) now come first; the [trace reset](#reset-the-trace-data) is the approved last resort |
| The shop loads, but orders stall and checkout span metrics stop after an OTel demo upgrade | The restarted `flagd` Pod stayed Ready and answered no flag evaluation ([#160](https://github.com/jaegertracing/jaeger-demo/issues/160)) | An administrator deleted the `flagd` Pod. The stack check now needs a completed request and a bucket newer than the change, so a run no longer passes in that state |
| An OpenSearch deployment fails verification just after Helm reports ready | Dashboards answered 503 while it started ([#111](https://github.com/jaegertracing/jaeger-demo/issues/111)) | Fixed: the Dashboards Pod is Ready only when its status API answers, and the check retries the public status read for a bounded time |
| A manual run stops before any change, naming a missing snapshot | Upstream `main` HEAD has no published snapshot ([#110](https://github.com/jaegertracing/jaeger-demo/issues/110)) | Dispatch again with `image_tag=latest` or a published commit tag |
| A run stops at **Verify the deployment identity's access** | A merged change to `ops/rbac/deployer.yaml` is not applied to the cluster | An administrator applies the role and reruns `check` ([changing the role](deployer-access.md#changing-the-role)) |
| A Certificate is not `Ready`, or a public route fails TLS | cert-manager, its issuers and the ingress controller are externally owned | Read the status ([certificate management](../examples/otel-demo/ingress/README.md#certificate-management)) and escalate to the cluster administrator; no workflow repairs them |

## OpenSearch storage maintenance

Generated traces are disposable, so the repository holds no backup or restore
tooling and no deployment is gated on a recovery point
([#76](https://github.com/jaegertracing/jaeger-demo/issues/76)). Routine
maintenance preserves storage:

- **Upgrades** keep the existing data PVC. A scheduled run fails if the claim or
  its bound volume changed during the upgrade.
- **Volume expansion** is the manual
  [Expand OTel Demo OpenSearch Volume](../examples/otel-demo/README.md#opensearch-volume-expansion)
  workflow, approved by a `demo-apply` reviewer.
- **Index retention** removes Jaeger indices older than 7 days
  ([index retention](../examples/otel-demo/README.md#index-retention)).
- **Disk alerts** post to `#jaeger-operations` when the data volume passes 80%
  and 90%, before OpenSearch's flood-stage watermark blocks ingestion at 95%,
  and when its volume metrics are missing. They need the
  `alertmanager-slack-webhook` Secret, which an administrator creates once
  ([OpenSearch disk alerts](../examples/otel-demo/README.md#opensearch-disk-alerts)).

The one destructive operation is the manual [trace reset](#reset-the-trace-data)
below. It deletes trace indices and keeps the data volume. No workflow identity
can delete a PersistentVolumeClaim. Replacing the data volume is a destructive
storage change that no workflow performs: pause the schedule, get explicit
maintainer approval, and have an administrator perform it outside the workflows.

### Reset the trace data

**Reset OTel Demo OpenSearch Trace Data**
([ci-opensearch-reset.yml](../.github/workflows/ci-opensearch-reset.yml)) deletes
the stored Jaeger traces of the OTel demo and nothing else. Use it when the trace
indices are unusable or fill the volume and the 7-day retention cannot be waited
for. It is never part of a deployment. It runs only from a manual dispatch on
`main`, waits for a `demo-apply` reviewer every time, and shares the writers'
concurrency group.

Every name it touches is a constant in
[scripts/demo/opensearch_reset.py](../scripts/demo/opensearch_reset.py). No input
selects a namespace, a Pod, a workload or an index.

| Resource | What the reset does |
| --- | --- |
| Pod `opensearch/opensearch-cluster-single-0`, container `opensearch` | Sends requests to the engine on `localhost:9200` as the `demo-operator` user, whose credentials `curl` reads from a file mounted in that container ([OpenSearch credentials](#opensearch-credentials)). That user's role allows deletion only for index names of the form in the next row, so a rollover index or another name is refused by OpenSearch as well as skipped by the script |
| Indices named `jaeger-main-jaeger-span-<date>`, `-service-`, `-dependencies-` and `-sampling-<date>`, with the date as `YYYY-MM-DD` | Deletes each one by its exact name, one request per index |
| Deployment `jaeger/jaeger` | Restarts it and waits for the rollout |

It deletes no Kubernetes object. The StatefulSet, its Pod, the data claim and the
volume stay, and the freed space returns to that volume. Every other index stays:
the `jaeger-archive-*` indices, the Dashboards saved objects and the index
templates. It needs no access beyond the deployer role
([deployer access](deployer-access.md#what-the-deployer-role-grants)).

1. Dispatch `operation=list` first. After approval the run prints the indices a
   reset would delete and the ones it would keep, and changes nothing.

   <!-- not-rehearsed: dispatches a workflow on GitHub; the opensearch-reset rehearsal runs the operation on kind -->
   ```bash
   gh workflow run ci-opensearch-reset.yml --repo jaegertracing/jaeger-demo --ref main -f operation=list
   ```

2. A reset is a destructive change that needs a concrete maintainer decision
   ([migration plan](MIGRATION.md#release-and-documentation-contract)). Record it,
   then dispatch `operation=reset` and type the acknowledgment exactly, with no
   quotes or extra spaces:

   <!-- not-rehearsed: dispatches a workflow on GitHub; the opensearch-reset rehearsal runs the operation on kind -->
   ```bash
   gh workflow run ci-opensearch-reset.yml --repo jaegertracing/jaeger-demo --ref main \
     -f operation=reset -f 'acknowledgment=delete all Jaeger trace indices in opensearch/opensearch-cluster-single-0'
   ```

   Do not dispatch it close to 13:00 UTC, as for any writer.
3. The run checks the request before it configures cluster access, then checks its
   identity's access, then checks that the Pod is the live Pod of the
   `opensearch-cluster-single` StatefulSet and that the engine is the one-node
   `opensearch-cluster`. Only then does it delete. Afterwards it requires that no
   other index and no Jaeger index template disappeared.
4. It restarts `jaeger/jaeger`. Jaeger writes its index templates at startup and
   remembers the service names it has already recorded, so without a restart the
   Jaeger UI would list no services for up to 12 hours. The run then sends a fresh trace
   through the collector, reads it back, and finds its service in the service list.
5. Verify the demo as in step 5 of the
   [change and verification process](#change-and-verification-process), and record
   the run URL, the deleted index count and the decision in the release record.
   The Jaeger UI shows only traces written after the reset.

The run stops before any change when the acknowledgment differs, when the event
is not a manual dispatch from `main`, when the Pod or the engine is not the
expected one, or when the engine's listing is not what the script expects. A run
that fails after its first delete request still restarts `jaeger/jaeger` before it
reports the error, so the UI does not miss services for 12 hours; if that restart
also fails, the log says so and the Deployment needs a manual
`kubectl -n jaeger rollout restart deployment/jaeger`. A run that fails part-way
can be dispatched again: it deletes what is left and restarts Jaeger. A failed,
cancelled or timed-out run posts to `#jaeger-operations`
([failure handling](#failure-handling)).

The reset needs an OpenSearch that answers. It cannot repair an engine that does
not start, and it does not replace the data volume.

### After the backup tooling was removed

The removal changes `examples/otel-demo/deploy-all.sh`, which is a fingerprint
input of every OTel component, and drops `recovery_policy.py` from the OpenSearch
inputs. The first scheduled run after the merge therefore selects `opensearch`,
`otel-jaeger` and `otel-demo`, and upgrades `opensearch`, `opensearch-dashboards`
and `otel-demo` in place with unchanged charts and values. To do that under
review instead, pause the schedule before merging and dispatch the
`otel` / `opensearch` and `otel` / `otel-demo` upgrades manually
([merging a change](#merging-a-change)).

Two operator steps followed the merge, and neither blocked a deployment. Both
are done on the hosted cluster
([migration plan](MIGRATION.md#current-evidence-and-unresolved-gates)); they stay
here for a cluster that still carries the wider role or the tooling's leftovers.

1. **Apply the reduced role.** `ops/rbac/deployer.yaml` no longer grants the
   `jaeger-demo-recovery` role anything that only the backup and restore tooling
   used. Runs keep passing before the file is applied, because the live role is
   wider than what a run asks for. Until then the administrator's
   `check --identity manual --user` reports the removed access as
   `must not be allowed`. When no writer workflow is running, apply the file and
   require `0 difference(s)` for both identities
   ([changing the role](deployer-access.md#changing-the-role)). The bindings are
   unchanged.
2. **Inspect what the tooling left in the cluster.** Each backup run created a
   VolumeSnapshot `jaeger-os-recovery-<run>`, a restored PersistentVolumeClaim
   `jaeger-os-restore-<run>` and a ConfigMap `jaeger-os-query-<run>` in
   `opensearch`, all labelled `jaegertracing.io/recovery-source=opensearch`, and
   a disposable Pod `jaeger-os-verify-<run>` that it removed afterwards. The first
   run also created the cluster-scoped VolumeSnapshotClass
   `jaeger-opensearch-oci-retain`. Nothing deleted the retained objects, and the
   workflow identities can no longer read them. With `KUBECONFIG` set to an
   administrator kubeconfig, list them first. These commands change nothing:

   <!-- not-rehearsed: lists what the removed backup tooling left, which no rehearsal cluster holds -->
   ```bash
   bash -euo pipefail <<'EOF'
   : "${KUBECONFIG:?Set the administrator kubeconfig}"
   # Each snapshot kind exists only where its own CRD is installed, so each is asked for
   # separately. Any other failure, a denied or failed read included, stops the listing.
   served=$(kubectl api-resources --api-group=snapshot.storage.k8s.io -o name)
   if grep -q '^volumesnapshotclasses\.' <<<"$served"; then
     kubectl get volumesnapshotclass jaeger-opensearch-oci-retain --ignore-not-found
   else
     echo "volumesnapshotclasses: not served by this cluster"
   fi
   if grep -q '^volumesnapshots\.' <<<"$served"; then
     kubectl -n opensearch get volumesnapshots -l jaegertracing.io/recovery-source=opensearch
   else
     echo "volumesnapshots: not served by this cluster"
   fi
   if grep -q '^volumesnapshotcontents\.' <<<"$served"; then
     kubectl get volumesnapshotcontents \
       -o custom-columns='NAME:.metadata.name,CLASS:.spec.volumeSnapshotClassName,POLICY:.spec.deletionPolicy,SNAPSHOT:.spec.volumeSnapshotRef.name,NAMESPACE:.spec.volumeSnapshotRef.namespace'
   else
     echo "volumesnapshotcontents: not served by this cluster"
   fi
   kubectl -n opensearch get persistentvolumeclaims,configmaps,pods -l jaegertracing.io/recovery-source=opensearch
   kubectl -n opensearch get persistentvolumeclaims \
     -o custom-columns='NAME:.metadata.name,VOLUME:.spec.volumeName,CAPACITY:.status.capacity.storage,PHASE:.status.phase'
   echo "The listing is complete"
   EOF
   ```

   An empty answer, or the line that a kind is not served by the cluster, means
   that kind was never created. The listing is complete only when its last line
   says so: any other error stops it, and a stopped listing is no basis for a
   cleanup. Deleting anything found is a separate,
   explicitly approved administrator action, because it is not reversible:

   - A restored claim `jaeger-os-restore-<run>` is a full copy of the data volume
     at the time of the test. Whether its block volume is deleted with it depends
     on the reclaim policy of the bound PersistentVolume.
   - Snapshot contents of the class `jaeger-opensearch-oci-retain` have the
     deletion policy `Retain`. Deleting the VolumeSnapshot and its content leaves
     the OCI block volume backup, which then has to be deleted in OCI. Its
     identifier is the content's `status.snapshotHandle`. That value is private
     infrastructure data: keep it out of issues, pull requests and public logs.
   - The live data claim is `opensearch-cluster-single-opensearch-cluster-single-0`.
     It carries no `jaegertracing.io/recovery-source` label. Never delete it as
     part of this cleanup.
   - Delete by exact name, one object at a time, after reading the list again.
     Record what was found, what was deleted and when in the release record.

## OpenSearch credentials

The OpenSearch security plugin is enabled
([#42](https://github.com/jaegertracing/jaeger-demo/issues/42)). The public
Dashboards route needs no login: a visitor is signed in as the anonymous user,
whose OpenSearch role (`demo_public_read`) can read the Jaeger trace indices and
the Dashboards saved objects and can write nothing. Dashboards saves objects,
workspaces and settings with the visitor's identity, so OpenSearch refuses those
writes. That role is the control; no Dashboards setting is relied on. Every
writer is a named internal user with its own role.

| OpenSearch user | Used by | Secret (namespace/name, keys) |
| --- | --- | --- |
| `jaeger` | Jaeger and its index cleaner | `jaeger/jaeger-opensearch-credentials`: `password` |
| `kibanaserver` | The Dashboards server | `opensearch/opensearch-dashboards-account`: `username`, `password`, `cookie` |
| `workspace-bootstrap` | The sidecar of the Dashboards Pod | `opensearch/opensearch-workspace-bootstrap-curl`: `curlrc` |
| `demo-operator` | `verify_trace.py`, `opensearch_reset.py`, `opensearch-expand-volume.sh`, in the OpenSearch container | `opensearch/opensearch-operator-curl`: `curlrc` |
| `security-admin` | An administrator [changing the security policy](#changing-the-security-policy). Mounted in no Pod | `opensearch/opensearch-security-admin`: `curlrc` |

Two more Secrets hold no account: `opensearch/opensearch-internal-users`
(`internal_users.yml`, the users with their password hashes) and
`opensearch/opensearch-security-certs` (`root-ca.pem`, `node.pem`,
`node-key.pem`). The transport layer requires TLS once the plugin is enabled,
also on one node. The REST port (9200) stays plain HTTP inside the cluster and
has no public route, so the passwords cross the cluster network unencrypted.
That is a recorded exception to the execution contract
([docs/MIGRATION.md](MIGRATION.md#execution-contract)) until
[#219](https://github.com/jaegertracing/jaeger-demo/issues/219) adds TLS there.

- **Where the values live.** Only in those Secrets. They are in no file of this
  repository, no Helm release and no rendered manifest. The roles, the role
  mappings and the authentication settings are not secret: they are reviewed in
  `examples/otel-demo/opensearch-values.yaml` and rendered as the ConfigMap
  `opensearch-security-policy`.
- **Who creates them.** A cluster administrator, once, before the first
  deployment that references them:

  <!-- not-rehearsed: an administrator's command with a placeholder; the opensearch-reset rehearsal calls the same function on kind -->
  ```bash
  python3 scripts/demo/opensearch_security.py bootstrap --context <kubeconfig-context>
  ```

  It creates each absent Secret: a random password per account, the internal
  users with a bcrypt hash of each, and a new CA with one node certificate valid
  for ten years. It hashes with the security plugin's own tool in a one-off Pod
  in the `opensearch` namespace, which reads the passwords on standard input.
  The Pod runs the image of the OpenSearch StatefulSet, or, before one exists,
  the application version of the pinned chart. It needs `openssl`, PyYAML and,
  for that second case, `helm`; `requirements` in place of `bootstrap` checks
  them without a cluster. No value is printed, passed on a command line or
  written to a file. An existing Secret is kept, so a second run changes
  nothing, and an existing `jaeger` password is hashed, not replaced. `status`
  in place of `bootstrap` reports `present`, `absent` or `incomplete` from the
  key names alone and exits non-zero unless every Secret is present. A key with
  an empty value counts as missing. The commands refuse an empty `--context`.
  No workflow identity runs them.
- **What a deployment checks.** Before its first write, a Helmfile apply reads
  the names of the keys that hold a value in each Secret a release references,
  and refuses the run while one is absent, naming it. A Pod that references a
  missing Secret cannot start, and both the OpenSearch StatefulSet and Jaeger's
  Deployment stop the running Pod before they start the replacement.
- **What a deployment verifies.** After the OTel releases, a Helmfile apply's
  public check signs in to Dashboards as a visitor and attempts one saved-object
  write, which OpenSearch must refuse with 403. The 30-minute smoke check does the
  same. A scripts-engine run checks the public Jaeger routes only and does not
  make that attempt, so its success does not show that a visitor cannot write.
- **The Jaeger configuration gate.** The gate accepts one reference,
  `ES_PASSWORD` from the `jaeger` Secret and key in the OTel stack, and gives the
  binary a fixed placeholder, because validation only has to resolve the name. A
  literal `ES_PASSWORD` in that stack fails the gate, as does any other
  environment value that is not a literal.
- **The script path.** An upgrade with `examples/otel-demo/deploy-all.sh` reads
  the Secrets of the releases in its scope before its first change and stops
  while one is missing. `clean`, which only an administrator runs, deletes both
  namespaces with the Secrets, so it creates the namespaces and runs `bootstrap`
  again before it installs anything
  ([OpenSearch credentials](../examples/otel-demo/README.md#opensearch-credentials)).
- **Known gap.** `POST /api/ui_metric/report` on Dashboards stores usage
  counters with the server's own identity (`kibanaserver`), and no Dashboards
  setting removes the route. A visitor can add small counter documents, under
  names the visitor chooses, to the Dashboards index. It cannot change or delete
  an object, and the trace indices are unaffected. The maintainer accepted this
  for [#42](https://github.com/jaegertracing/jaeger-demo/issues/42) on November
  30, 2026; [#220](https://github.com/jaegertracing/jaeger-demo/issues/220)
  tracks refusing the route at the public boundary.

### Enabling the security plugin

The plugin loads the policy and the internal users into its index on the first
start with security enabled, and leaves the existing indices as they are. That
start is one deployment:

1. An administrator runs `bootstrap` and `status` reports every Secret present.
2. Pause the schedule, merge, and dispatch with `engine=helmfile` and
   `expected_config_sha`
   ([When a change alters a release's objects](#when-a-change-alters-a-releases-objects)).
   OpenSearch restarts once, so trace ingestion pauses until it and then
   Dashboards and Jaeger are Ready.
3. The run's own checks cover a fresh trace, the engine version and the refused
   anonymous write. Also run the visitor checks of
   [Verifying the deployment](../examples/otel-demo/README.md#verifying-the-deployment).

Going back needs an order, because with the plugin disabled its index,
`.opendistro_security`, is an ordinary index. An unsecured Dashboards would let
any visitor read the password hashes in it and change the role mappings, and a
later secured start would load that index, not the reviewed policy. So the index
is deleted while no visitor can reach OpenSearch:

1. Pause the schedule. Roll `opensearch` back to the `revisionBefore` of the
   run's record
   ([roll back to a recorded revision](cutover.md#roll-back-to-a-recorded-revision)).
   The application version does not change, so this is not a downgrade.
   Dashboards still has the secured configuration and cannot sign in to an
   unsecured OpenSearch, so the public route serves nothing.
2. Delete the index from inside the OpenSearch container, as the cluster
   administrator, and check that it is gone:

   <!-- not-rehearsed: part of the rollback, which no rehearsal runs -->
   ```bash
   kubectl -n opensearch exec opensearch-cluster-single-0 -c opensearch -- \
     curl -fsS -X DELETE 'http://localhost:9200/.opendistro_security'
   ```

3. Only then roll `opensearch-dashboards` back to its `revisionBefore`, and
   revert the change on `main` before the schedule is enabled again.

A later attempt then starts from the reviewed policy and the Secrets again,
because the plugin initializes an index that does not exist. This order has not
been rehearsed; the kind rehearsal covers the change forward only.

### Changing the security policy

The plugin reads `config.yml`, `roles.yml` and `roles_mapping.yml` only when its
index does not exist. After the first secured start, a merged edit to the roles
or role mappings in `opensearch-values.yaml` changes the ConfigMap and nothing
else: restarting the Pod does not apply it. An administrator applies it:

<!-- not-rehearsed: an administrator's command with a placeholder; the opensearch-reset rehearsal calls the same function on kind -->
```bash
python3 scripts/demo/opensearch_security.py apply --context <kubeconfig-context>
```

It sends each role and role mapping of the committed file to the security REST
API as `security-admin`, from inside the OpenSearch container, with the request
and its credentials on standard input, and prints one HTTP status per entry. It
does not send reserved entries, which the API refuses to change, does not delete
a role that the file no longer has, and does not apply `config.yml`. The
plugin's `securityadmin.sh` cannot be used here, because it needs TLS on the
REST port. Run the visitor checks afterwards. Until someone applies an edit,
the cluster keeps the policy it loaded, which the PR's review cannot see: state
in the PR which edits need this step.

### Replacing the credentials

An administrator replaces one account's password with

<!-- not-rehearsed: an administrator's command with placeholders; the opensearch-reset rehearsal calls the same function on kind -->
```bash
python3 scripts/demo/opensearch_security.py rotate --context <kubeconfig-context> --user <account>
```

for `jaeger`, `kibanaserver`, `workspace-bootstrap`, `demo-operator` or
`security-admin`. It hashes a new random password, sends the hash to the
security REST API as `security-admin`, then replaces the account's Secret and
the account's hash in `opensearch-internal-users`, so that a later first start
of the plugin would load the same password. If a Secret cannot be replaced
after the cluster accepted the hash, it puts the previous password back in the
running cluster and in the account's Secret, and says so. If that cannot be
done either, it names what still holds the new password, and the account's
readers fail until an administrator repairs it. One rotation runs at a time:
the command creates the ConfigMap `opensearch/opensearch-security-rotation`
first and deletes it last, and refuses without changing anything while it
exists. An interrupted rotation leaves it; delete it once no rotation is
running. It prints what to restart: the Jaeger Deployment for
`jaeger`, the Dashboards Deployment for `kibanaserver`, and nothing for the
accounts whose readers take the mounted file on every request. Pause the
schedule for `jaeger` and `kibanaserver`, because the old password stops working
at once and the reader fails until its restart. `bootstrap` never replaces a
password: it refuses to create one for an account whose hash already exists.

The certificates are independent of the accounts: delete
`opensearch-security-certs`, run `bootstrap`, and restart the OpenSearch Pod
during a paused schedule.

## Helmfile engine

[scripts/demo/helmfile_deploy.py](../scripts/demo/helmfile_deploy.py) deploys the
ten releases of `helmfile.yaml` and `helmfile-resources.yaml.gotmpl` from the same
`deploy` job, identities, role and concurrency group as the scripts
([#73](https://github.com/jaegertracing/jaeger-demo/issues/73)). Its first
production use was manual adoption. The [Helmfile adoption](cutover.md#helmfile-adoption)
runbook gives the procedure: the operator shell and checks, the ownership patches
and companion installs in their order, the adoption apply and the no-op that
follows, and the recovery, rollback and de-adoption steps
([#74](https://github.com/jaegertracing/jaeger-demo/issues/74)).

### The engine switch

| Run | Engine |
| --- | --- |
| Scheduled | `helmfile` only while the repository variable `DEMO_DEPLOY_ENGINE` is `helmfile`; otherwise, and while it is unset, the scripts |
| Manual | The `engine` input, default `helmfile` |

The job sets `DEPLOY_ENGINE` from these. With `scripts` the job runs exactly the
script path: the Helmfile steps are skipped and **Reconcile demo components** runs
`deploy.py`.

`DEMO_DEPLOY_ENGINE` is `helmfile` only on a cluster whose manual adoption and
no-op apply are verified ([migration plan](MIGRATION.md) phase 6), and only while
[helmfile/images.yaml](../helmfile/images.yaml) is `mode: digest`: a scheduled run
refuses `live` mode, so with `live` every scheduled run would stop at
**Resolve and validate images**.

The scripts engine refuses to run while Helm holds a `demo-resources` companion
release in any of the four release namespaces
([#158](https://github.com/jaegertracing/jaeger-demo/issues/158)). The companions
own the supplemental ingresses, Services and trace generators, and the scripts
would `kubectl apply` those objects and restart the generators.
`deploy.py` checks before its first write, on every route it has: a scheduled
run, a manual dispatch, the reviewed handover and a clean reinstall.

- **What it reads.** `helm list -n <namespace> --max 0 -o json` for `default`,
  `jaeger`, `opensearch` and `otel-demo`, one namespace at a time, because the
  deployer role cannot list releases across namespaces. A listing can omit a
  release, so a companion that it omits is read by name with
  `helm history demo-resources -n <namespace> --max 1 -o json`, and only Helm's
  own `release: not found` counts as absent. Both identities already hold this
  access ([deployer access](deployer-access.md#helmfile-path)).
- **What counts.** A companion release in any status, a failed first install
  included. The ownership labels and annotations on the objects do not count:
  the guard reads release records only.
- **What a refused run looks like.** **Reconcile demo components** fails with an
  error annotation that names each namespace holding a companion release and its
  status, and says that the Helmfile engine is required. The run has read the
  releases and written nothing: no `kubectl apply`, no `helm upgrade`, no
  generator restart and no fingerprint. Dispatch again with `engine=helmfile`
  and `expected_config_sha`, as below. A release read that fails, for example on
  a denied request, stops the run the same way and is never taken as an absent
  release.
- **Where it runs.** In `deploy.py` itself, not in a workflow step, so a run of
  `scripts/demo/deploy.py` from a shell meets it too. It reads the cluster that
  `kubectl` writes to and Helm's Secret storage: it ignores `HELM_DRIVER`,
  `HELM_NAMESPACE` and the `HELM_KUBE*` variables, which could point Helm at
  another cluster or storage driver where no companion exists.
- **What it does not cover.** A stack script run directly
  (`examples/oci/deploy-all.sh` or `examples/otel-demo/deploy-all.sh`), which no
  workflow does and only an administrator does from a shell
  ([deployer access](deployer-access.md)), does not pass through `deploy.py`.
  On a cluster with a companion release, do not run one.

So on an adopted cluster a manual dispatch with `engine=scripts` is refused, and
so is a scheduled run while `DEMO_DEPLOY_ENGINE` is not `helmfile`.

Going back to the scripts is therefore not a switch flip once a companion is
installed. First pause the schedule and let every queued or running writer finish
([failure handling](#failure-handling)), then complete
[De-adopt companion releases](cutover.md#de-adopt-companion-releases) for each
adopted namespace, and only then unset `DEMO_DEPLOY_ENGINE` or dispatch with
`engine=scripts`. Step 1 of de-adoption deletes the release records, which is
what lifts the refusal; complete the remaining steps as well, because the guard
does not check that the ownership metadata was removed. A verified Helmfile apply patches the five component
fingerprints in `default/jaeger-demo-deployment-revisions` one key at a time, as
`deploy.py` does, so the first script run after that does not select components
only because Helmfile deployed them.

A manual Helmfile run requires `expected_config_sha`, and the first step refuses
the run without it. A reviewer approves it in `demo-apply` as usual:

<!-- not-rehearsed: dispatches a workflow on GitHub; the helmfile-deploy rehearsal runs the reconcile on kind -->
```bash
gh workflow run ci-deploy-demo.yml --repo jaegertracing/jaeger-demo --ref main \
  -f engine=helmfile -f expected_config_sha="$(git rev-parse origin/main)"
```

The Helmfile engine ignores `demo_stack` and `otel_deploy_scope`: every apply
reconciles all ten releases, and helm-diff decides which ones change. The first
install of a companion is a separate dispatch for one namespace, after its
reviewed ownership patches ([cutover](cutover.md#apply-the-ownership-patches)):

<!-- not-rehearsed: dispatches a workflow on GitHub; the helmfile-runbook rehearsal runs the install on kind -->
```bash
gh workflow run ci-deploy-demo.yml --repo jaegertracing/jaeger-demo --ref main \
  -f engine=helmfile -f expected_config_sha="$(git rev-parse origin/main)" \
  -f helmfile_operation=install-companion -f companion_namespace=default
```

It runs `release_phases.install_args`: a plain `helm install` of `demo-resources`,
not atomic and without `--take-ownership`, and only while Helm reports that release
absent. Before it, with reads only, it refuses the run while any release in the four
namespaces is `pending-*`, or present by name but not `deployed` although Helm's
listing omits it (the `unknown` state; a companion that is simply not installed yet
is fine), and unless every object that
[charts/demo-resources/allowlist.yaml](../charts/demo-resources/allowlist.yaml) lists
for that namespace exists and carries exactly the reviewed ownership: the
`app.kubernetes.io/managed-by: Helm` label, the `meta.helm.sh/release-name:
demo-resources` and `meta.helm.sh/release-namespace` annotations and the keep
policy ([companion adoption](helmfile-companions.md)). Helm would otherwise create
a missing object, with a new UID and, for a Service, a new ClusterIP. It then
renders the companion offline with the install's own chart and values and compares
every object with the live one, by GET requests only, using the classification of
the [live drift report](helmfile-applications.md#live-drift-report): an object that
is missing, differs in a way the report cannot explain, or was never adopted
refuses the install. A changed generator pod template is such a difference. A
companion install selects, validates and reads no image (the workflow skips
**Resolve and validate images** and the record says `not used: install-companion`)
and restarts nothing, so no pod template changes. A scheduled run never installs.

### Images

[helmfile/images.yaml](../helmfile/images.yaml) sets the image mode.

- **`live`**, the mode of ownership adoption. Reconcile reads the Jaeger and HotROD references
  of both stacks from the running Deployments with `live_observation.py` and
  renders each one exactly, as a tag. A reference that is not
  `docker.io/<repository>:<tag>` is refused, because any other form would change
  the pod template. The record keeps each reference with its registry digest and
  source commit, and records compatibility as `live: not revalidated`. A scheduled
  run refuses this mode, and so does a manual run with an image tag input. Because
  a live-mode apply is adoption, it first runs the read-only `helmfile diff
  --detailed-exitcode` of every release with the apply's own values and flags, and
  refuses the run if any release would change (or is not `deployed`, which Helmfile
  reports as a change). The diff output stays out of the log.
- **`digest`**, the committed mode since ownership adoption was verified. Its first
  apply changes the Jaeger and HotROD pod templates of both stacks from tag to
  `tag@sha256` references, so those four Deployments roll once. **Resolve and
  validate images** selects the images for the upstream `main` commit that **Resolve
  upstream Jaeger main** already exported as `MAIN_SHA`, with the image tag inputs,
  so the summary and the selection name one commit. It renders both Jaeger releases
  with `helmfile template` and no cluster, and runs the Jaeger configuration gate.
  An incompatible image fails that step, before any step holds the OCI API key.
  The step prints each candidate's public reference, digest and source commit before
  the gate runs, and on a rejection writes `deploy-record.json` and the step summary
  itself, naming the rejected stack, the candidate references and the exception type,
  never rendered values. Reconcile applies only a selection whose compatibility
  receipt matches it and the configuration commit.

In `digest` mode Jaeger and HotROD are resolved separately
(`scripts/demo/promotion_images.py`, through
`scripts/utils/resolve-demo-snapshot-tags.sh`), so the two can come from different
commits, and the record names each:

| Image tag input | Scheduled run | Manual run |
| --- | --- | --- |
| None | The snapshot of upstream `main` HEAD. When that tag is not published, the newest published commit tag | The snapshot of upstream `main` HEAD. When that tag is not published, the run stops at **Resolve and validate images** |
| A commit tag | Not applicable: a scheduled run has no inputs | Exactly that tag. An unpublished tag stops the run; no other image is substituted |
| `latest` | Not applicable | The newest published commit tag, never the moving `latest` tag itself |

### What a Helmfile run does

Before the first step that holds the OCI API key:

1. **Prepare the pinned Helmfile toolchain** verifies Helm 4.3.2, Helmfile 1.8.5,
   helm-diff 3.15.15 and kubeconform against `scripts/demo/helmfile-tools.lock.json`.
2. **Prepare the pinned charts** builds the Jaeger chart, fails unless its checkout
   is at `JAEGER_CHART_COMMIT` of `scripts/demo/jaeger-chart.sh`, checks its
   dependency archives, and writes `.helmfile-locked.yaml` from archives that match
   `scripts/demo/chart-archives.lock.json`. Its Helm calls get no kubeconfig.
3. **Resolve and validate images**, as above.

**Reconcile demo components** then runs `helmfile_deploy.py reconcile`, which uses
the pinned tools for every Helm and Helmfile call:

1. Refuses a run that is not a schedule or a dispatch on `main`, whose checkout is
   not the workflow revision, or whose operation, namespace or image inputs do not
   fit the rules above. It also refuses `HELM_DRIVER` other than Secrets, every
   Kubernetes connection variable Helm reads (`HELM_KUBECONTEXT`, `HELM_NAMESPACE`,
   `HELM_KUBEAPISERVER`, `HELM_KUBETOKEN`, `HELM_KUBEASUSER`, `HELM_KUBEASGROUPS`,
   `HELM_KUBECAFILE`, `HELM_KUBETLS_SERVER_NAME`,
   `HELM_KUBEINSECURE_SKIP_TLS_VERIFY`), `HELM_MAX_HISTORY`, and any
   `HELMFILE_KUBE_CONTEXT`, `HELMFILE_NAMESPACE`, `HELMFILE_ENVIRONMENT` or
   `HELMFILE_HELM_BINARY`, as `diff` does. It checks again that `.helmfile-locked.yaml` is current, that each archive
   it names still matches the lock and that the Jaeger chart is at its pinned commit.
2. Reads, without writing: on an apply the image values and
   `default/jaeger-demo-deployment-revisions`, which it requires; one `helm list`
   per release namespace; `helm history --max 1` for each selected release, which
   must agree with the listing in status and revision; for a companion install the
   checks above; and the OpenSearch data claim and volume. On an apply it also reads
   the key names of each Secret that a release references and an administrator
   creates ([OpenSearch credentials](#opensearch-credentials)), and requires them.
3. Runs `release_phases.run`: a release in any state but `deployed` or `failed`,
   or absent without a requested first install, stops the run here, before any
   write. Then the OCI releases (`default/prometheus`, `default/jaeger`,
   `default/demo-resources`), the OCI checks, the OTel releases in `needs` order
   with their companions last, and the OTel checks. Each release runs alone:

   <!-- not-rehearsed: the engine's own command with placeholders, shown for explanation -->
   ```bash
   helmfile -f .helmfile-locked.yaml --state-values-file <images> \
     -l namespace=<ns>,name=<name> --skip-deps <apply|sync> --concurrency 1 --reset-values \
     --sync-args="--install=false --create-namespace=false" \
     --diff-args=--allow-unreleased=false --suppress-secrets --suppress-diff
   ```

   A companion uses `-f helmfile-resources.yaml.gotmpl` with the values of
   `companion_values.py`, and adds `--server-side=true --force-conflicts` to its
   `--sync-args`. The
   deploy scripts created the supplemental objects with `kubectl apply`, so the
   field manager `kubectl-client-side-apply` owns their fields, and a companion
   release is stored with server-side apply, where changing a field another
   manager owns is a conflict. The companion's reviewed manifest is the whole
   desired state of those objects, so Helm takes each field it sets
   ([#222](https://github.com/jaegertracing/jaeger-demo/issues/222)). The six application releases are not forced. A `deployed` release is applied, so an empty diff changes
   nothing; a `failed` one is synced, even with an empty diff. Each release must be
   `deployed` afterwards, or the run fails there. There is no global
   `--rollback-on-failure`: Helmfile passes it to Helm only for the two Jaeger
   releases, which set `atomic: true`.
4. On an apply in `digest` mode only, restarts the stack's trace generator and waits
   for it before the stack's checks, as the scripts do until
   [#2](https://github.com/jaegertracing/jaeger-demo/issues/2). A `live` mode apply
   and a companion install are adoption steps and restart nothing.
5. Verifies each stack even when nothing changed, and records it as verified as soon
   as its checks pass. Right after the rollouts of an apply, each Jaeger and HotROD
   Deployment of the stack must run exactly the expected reference, and each of its
   ready Pods one of that image's registry digests (`live_observation.py`): the
   validated selection in `digest` mode, the references read at the start in `live`
   mode. A mismatch fails the stack before it is recorded or its fingerprints are
   patched. OCI: rollouts of `jaeger`, `jaeger-hotrod`, `trace-generator`
   and `prometheus-grafana`, then `stack_health.py --stack oci`. OTel: rollouts of
   OpenSearch, Dashboards, Jaeger, HotROD, the generator, the collector agent, the
   frontend and the load generator; the OpenSearch data claim and volume unchanged;
   `verify_trace.py` with the chart versions of `helmfile.yaml`; the Certificates
   `jaeger/jaeger-demo-tls`, `opensearch/opensearch-demo-tls` and
   `otel-demo/otel-demo-tls` present and Ready; then `stack_health.py --stack otel`.
   The Certificate names come from the TLS Secrets of the issuer-annotated Ingresses
   in the companion sources. This is stricter than the scripts, which only log
   Certificate readiness: a missing or unready one fails the run. The `default`
   Certificate is not checked, because the deployer role lists Certificates only in
   the OTel namespaces. OTel never starts when OCI fails.

   Each stack's `stack_health.py` evidence must be newer than the start of that
   stack's checks, which is after its last release and its generator restart
   ([#160](https://github.com/jaegertracing/jaeger-demo/issues/160)): a `frontend`
   or `checkout` server span without an error status started after it, and the SPM bucket with positive
   server calls and finite latency is one whose whole two-minute rate window began
   after it. The server span is the proof that a request completed after the change,
   because a span is stored only once it has ended; for the OTel stack it is a
   `PlaceOrder` order. Another span of the service does not count: its client spans
   keep arriving while its requests hang. A server span that ended with an error
   does not count either: `checkout` ends an order whose charge fails that way. One
   such span is enough, so the check shows that requests can succeed, not how many
   do. It is looked for in the service's 20 newest traces only, so a request that
   succeeded just after the change and was followed by 20 failed or hanging ones
   does not pass: the stack does not work now. The bucket alone would not be that proof
   on the OCI stack, whose span metrics are flushed every 60 seconds and scraped
   every 15, so a window can count calls that ended up to about 75 seconds before
   it began. On the OCI stack even the server span can be a probe: the kubelet's
   liveness and readiness probes request HotROD's `/hotrod`, and each is a
   `frontend` server span, so the span and the bucket stay healthy while dispatches
   hang. The OCI check therefore also completes one dispatch itself
   (`/hotrod/dispatch?customer=123` must name a driver), as the deploy scripts did.
   The OTel stack needs no such request for `checkout`: nothing probes it, and an
   order that hangs leaves no server span. Its check completes a dispatch of its own
   HotROD too, which `checkout` says nothing about. Both requests are part of every
   run of the check, also the routine one of the smoke check
   ([public health checks](helmfile-applications.md#public-health-checks)). No bucket can qualify
   until three to four minutes after the start, so the engine waits once for the
   first one and then tries up to ten times, 30 seconds apart. A healthy run
   therefore takes three to four minutes longer per stack than the checks
   themselves, and a stack with no such bucket fails about eight and a half minutes
   after its checks began, plus the time of the requests. The check proves that
   orders completed in the minutes after the change. It cannot see a fault that
   develops later; the [smoke check](../scripts/demo/README.md#scheduled-smoke-check)
   covers that.
6. On an apply, after a stack's checks pass, patches that stack's component
   fingerprints.

To see what a run would change, run the same preparation and then the read-only
`diff` with a kubeconfig for the cluster. Like reconcile, it first checks that
`.helmfile-locked.yaml` is current and its archives match the lock. It reports a
release that is not `deployed` as changed, because the apply would sync it:

<!-- not-rehearsed: needs the public chart repositories and the registry; the helmfile-deploy rehearsal calls the same functions on kind -->
```bash
bash -euo pipefail <<'EOF'
: "${KUBECONFIG:?Set a kubeconfig for the cluster; diff only reads}"
python3 scripts/demo/helmfile_deploy.py prepare
python3 scripts/demo/helmfile_deploy.py images   # digest mode only
python3 scripts/demo/helmfile_deploy.py diff
EOF
```

The **Helmfile deploy driver rehearsal** CI job runs the driver on a kind cluster
as a user bound to `ops/rbac/deployer.yaml`, with synthetic application charts,
the real `demo-resources` chart and stub image selection, registry lookup, health
and trace checks. Its live-mode pass reads fixture Jaeger and HotROD Deployments and
runs the production rollout, storage and Certificate checks. On a second cluster the
same job runs the adoption runbook's marked commands verbatim, through the
deployer kubeconfig the runbook writes
([how they are rehearsed](cutover.md#how-the-commands-run-and-how-they-are-rehearsed)).

### When a Helmfile run fails

- **A release fails with `Apply failed with N conflict: conflict with "<manager>"`**:
  the release is stored with server-side apply, and another field manager owns a
  field that the upgrade changes. The object with the conflict is not changed;
  objects that Helm applied before it in the same upgrade can be. What the
  release is left as depends on the release. `default/jaeger` and `jaeger/jaeger`
  set `atomic: true`, so Helm rolls the failed upgrade back, and after a
  successful rollback the latest revision is `deployed`, a copy of the previous
  one, with the failed revision below it. Every other release is left `failed`.
  Read `helm history <release> -n <namespace>` before choosing a recovery step
  ([recover a failed release](cutover.md#recover-a-failed-release)). The engine
  forces such a conflict when it applies or syncs a companion release, so from a
  run this names an application release: find what set the field before changing
  anything. A first companion install and a `helm rollback` from the runbook are
  not forced, so a companion can still show it there. The first changed field of an adopted companion object failed this
  way until [#222](https://github.com/jaegertracing/jaeger-demo/issues/222), with `kubectl-client-side-apply` as the manager. Helm owns what
  it sets on those objects, but a field a companion manifest later stops setting
  stays on the object while `kubectl-client-side-apply` still owns it.
- **Refused** (the record's `outcome`): nothing was written. Fix the input or the
  state the error names. A release in a `pending-*` or `unknown` state, or a
  missing application release, needs an operator before any run continues
  ([recover a pending release](cutover.md#recover-a-pending-release)). A listing
  and history that disagree mean another writer was active: let it finish and run
  again.
- **The live image read or the OpenSearch binding read refuses**, for example while
  a Deployment is still rolling out or a Pod is not on its registry digest: this is
  operator repair under the adoption runbook
  ([incidents and escalation](cutover.md#incidents-and-escalation)). Do not fall
  back to the scripts to get past it.
- **Failed** after a write: the releases before the failure were reconciled and
  later ones were not touched. A failed OCI check leaves every OTel release as it
  was. A Jaeger release that fails rolls back by itself (`atomic`); any other
  failed release stays `failed`. In `digest` mode the next run syncs it. In `live`
  mode the next apply is refused, because its read-only diff reports a release
  that is not `deployed` as changed; return the release to its last deployed
  revision first ([recover a failed release](cutover.md#recover-a-failed-release)).
  An upgrade that fails on an immutable StatefulSet field needs
  [its own repair](cutover.md#repair-an-immutable-statefulset-field).
  Fingerprints are patched only for a stack that passed its checks.
- **`otel-demo/otel-demo` fails at Helm's wait and a new `flagd` Pod is not Ready**:
  its readiness probe reads `/readyz` on flagd's management port, which answers 200
  only once the flag file is read, so a `flagd` that starts without syncing never
  joins the Service ([#160](https://github.com/jaegertracing/jaeger-demo/issues/160)).
  The previous `flagd` Pod keeps serving while the new one is unready, so the shop
  keeps working; the release is `failed` and the next `digest` run syncs it again.
  Read the unready Pod's log first: after `starting sync from` a healthy flagd
  logs nothing more, and one whose file never reaches its store warns `timeout
  while waiting for all sync sources` after five seconds. The deployer role cannot
  delete a Pod. An administrator deletes the unready one, and its Deployment starts
  another.
- **A stack's checks fail with no server span without an error, or no SPM bucket,
  newer than the change**: the application stopped completing requests after the
  run's writes, every request since has failed, or its traffic stopped. On the OCI
  stack the check's own dispatch can also fail or time out while the routes and
  spans look healthy; request `https://demo.jaegertracing.io/hotrod/dispatch?customer=123`
  and read the newest `frontend` traces of `GET /hotrod/dispatch`. For the
  OTel stack, open the newest `checkout` traces. An order that hangs has no
  `PlaceOrder` span at all, because a span is stored only once it has ended: its
  trace shows `checkout`'s client spans, such as `oteldemo.CartService/GetCart`,
  without their parent. An order that failed has a `PlaceOrder` span with an
  error. Then look at the Pods of `payment` and `flagd`.
  The record's `evidenceSince` holds the time the failed checks were bound to; pass
  it as `--since` to `stack_health.py` to repeat them.
  The releases are `deployed`, so the next run applies nothing new to them and
  verifies again; fix the cause first.
- **A failed first companion install** leaves revision 1 `failed`. Recover with
  [De-adopt companion releases](cutover.md#de-adopt-companion-releases) step 1,
  then install again.
- To return to the scripts, follow [the engine switch](#the-engine-switch): pause,
  drain the writers and de-adopt first. The general rules above (Slack
  notification, rollback by recorded revision, no OpenSearch downgrade) apply
  unchanged. A rollback to a revision a run recorded, and how it must be paired
  with the schedule or a revert because the next apply re-applies `main`, is in
  [roll back to a recorded revision](cutover.md#roll-back-to-a-recorded-revision).

### Deployment record

Every Helmfile reconcile, including one that fails or is refused, and an image gate
rejection, appends a
summary to the run page and uploads `deploy-record.json` as the artifact
`deploy-record-<run id>-<attempt>`, kept for 90 days. It holds the configuration
commit and upstream Jaeger `main`, the image mode, each stack's Jaeger and HotROD
reference, source commit and digest, the compatibility receipt or `live: not
revalidated`, the tool versions and archive SHA-256 of the toolchain lock, the
chart archive SHA-256s and Jaeger chart commit, each selected release's status and
revision before, method, revision after and whether it changed, the stack check
results with the running image references, the time each stack's health
evidence had to be newer than (`evidenceSince`, written before the stack's checks
start, so a failed verification keeps it; a passed check repeats it as
`evidenceSinceUTC`), the generator restarts, the patched
fingerprints and the outcome. When Helm's history cannot be read after a write,
the revision after and `changed` are recorded as unknown (`null`), never as a
change. A refusing adoption gate is recorded with its name (`live-diff` or
`companion-drift`), the release, and for a companion the identity and class of each
refusing object. A rejected image candidate is recorded as the rejected stack, the
candidate references and digests and the exception type, also when **Resolve and
validate images** fails and reconcile never runs. A
failure is recorded as the operation, release or stack, the exception type and a
fixed message, never the command line, command output or an endpoint. It holds no
Helm value, Secret, diff or storage identifier: anyone who can read the
repository's Actions can read both. On an error the command prints only its type;
the commands' own output above it in the log has the detail. Copy what a rollback needs into the private release record before the
artifact expires.

### Last-known-good state

No store in the cluster or the repository holds a last-known-good deployment. It
is the most recent apply whose record has `outcome: succeeded`: both stacks passed
their checks, and the record names the configuration commit, each image's
reference, source commit and digest, the chart archives, the tool versions and
every release's revision. The fingerprints in
`default/jaeger-demo-deployment-revisions` are patched only after a stack passes,
but they hold no image digest and are not that state. A run that failed or was
refused never becomes last-known-good, whatever it changed.

The newest run of the workflow is not always that apply. It can be a companion
install, or a run that failed and left the cluster in a state no record
verifies. The block walks the runs by the time of their last update, newest
first. It names every run that is newer than the last-known-good apply and did
not succeed, skips a successful run that is not an apply, and stops with an
error at a successful run that has no record (an expired artifact, or a
scripts-engine run), because the state cannot then be read from the records:

<!-- not-rehearsed: reads runs and downloads artifacts from GitHub -->
```bash
bash -euo pipefail <<'EOF'
found=""
while read -r id attempt conclusion; do
  if [ "$conclusion" = skipped ]; then
    continue
  fi
  if [ "$conclusion" != success ]; then
    echo "Run $id (attempt $attempt, ${conclusion:-in progress}) is newer and did not succeed: read it before trusting what follows"
    continue
  fi
  record="deploy-record-$id-$attempt"
  if ! gh run download "$id" --repo jaegertracing/jaeger-demo --name "$record" --dir "$record" 2>/dev/null; then
    echo "Run $id succeeded but has no deployment record; the last-known-good state is not in the records" >&2
    exit 1
  fi
  if jq -e '.outcome == "succeeded" and .operation == "apply"' "$record/deploy-record.json" >/dev/null; then
    found=$record
    break
  fi
  echo "Run $id: not a successful apply, skipped"
done < <(gh run list --repo jaegertracing/jaeger-demo --workflow ci-deploy-demo.yml --limit 40 \
  --json databaseId,attempt,conclusion,updatedAt \
  --jq 'sort_by(.updatedAt) | reverse | .[] | "\(.databaseId) \(.attempt) \(.conclusion)"')
: "${found:?No successful apply among the last 40 runs}"
jq -r '"run \(.run), configuration \(.configCommit)",
  (.images | to_entries[] | .key as $stack | .value | to_entries[]
    | "\($stack) \(.key) \(.value.sourceCommit) \(.value.reference)"),
  (.releases[] | "\(.id) revision \(.revisionAfter)")' "$found/deploy-record.json"
EOF
```

A run named as newer and not successful may have changed the cluster after the
last-known-good apply: a failed apply, an apply that passed and then failed to
upload its record, or a later attempt that failed after an earlier one passed.
The row is the run's latest attempt only. Read that run and its attempts
([when a Helmfile run fails](#when-a-helmfile-run-fails)) before treating the
revisions printed here as what the cluster holds.

How to return to it depends on what has to go back:

- **Images, exactly.** The revisions this record lists for `default/jaeger` and
  `jaeger/jaeger` store the digest-pinned references, so rolling those two
  releases back to them restores the recorded image bytes. The target is each
  release's `revisionAfter` in this record, also when its `changed` is `false`.
  [Roll back to a recorded revision](cutover.md#roll-back-to-a-recorded-revision)
  has the history checks and the rollback command, but its own extraction reads
  `revisionBefore` of the releases a failed run changed, which is the state
  before that run: do not use that extraction here. The next apply resolves
  upstream `main` again and undoes the rollback: set `DEMO_SCHEDULE_ENABLED` to
  `false` first and keep it there for as long as the images must stay.
- **Images, by tag.** A manual apply of the reviewed commit with
  `jaeger_image_tag` and `hotrod_image_tag` set to the recorded source commits
  ([which image a run selects](#images)) resolves those tags again and applies
  whatever digest they name now, before it writes its record. It restores the
  recorded bytes only if neither tag was republished, and the comparison of the
  new record's digests with the recorded ones comes after the change. Use it
  when a rollback is not possible, and treat a differing digest as an incident.
- **Configuration.** The workflow deploys only `main`, and a manual Helmfile run
  only the commit named by `expected_config_sha`. Return to an earlier
  configuration with a reviewed revert on `main`, never by dispatching an old
  commit.
- **Any other release.** The same checks and rollback command, with that
  release's `revisionAfter` from this record. An OpenSearch downgrade is not a
  rollback.

The artifact expires after 90 days. Copy what a return needs into the private
release record while it can still be read.

## Helmfile acceptance

The deploy workflow's [Helmfile engine](#helmfile-engine) runs `helmfile apply` in
place of the scripts, with compatibility checks before mutation, failed-release
retry with empty diffs, pending-state blocking and OCI verification before OTel
mutation. It adds no bundle and no second identity. Its first
ownership adoption freezes live chart/config/image references. A verified no-op
apply follows adoption; digest-reference promotion is a separate deployment.

Verified manual adoption unlocks guarded automation. Final cutover acceptance is
the exit of [phase 7](MIGRATION.md#7-promotion-and-acceptance) and follows the
checklist below. The post-adoption refactors start after it, and core removal
waits for them to merge.

### Final acceptance checklist

The agent collects the evidence; the maintainer who administers the cluster
accepts. Items 1 to 4 are read from GitHub and the public endpoints and need no
cluster credentials. What they show about the cluster itself (release statuses
and revisions, the OpenSearch data claim, the Certificates, the running images,
the identity's access) is what each run checked with its own identity and wrote
to its record and log; nothing here reads the cluster again. Evidence that only
cluster credentials can give, such as an administrator's `check --user` of both
identities or a [live drift report](helmfile-applications.md#live-drift-report),
comes from the maintainer and is named as theirs. Record each result, dated and
sanitized, in the
[migration plan's evidence](MIGRATION.md#current-evidence-and-unresolved-gates).

1. **Scheduled refresh.** One scheduled run through the Helmfile engine in
   `digest` mode, accepted with the two blocks in
   [Accepting the first scheduled run](#accepting-the-first-scheduled-run).
2. **Reviewed Renovate chart update.** One chart update that Renovate opened,
   reviewed and merged, then applied either by a scheduled run or under review
   with the schedule paused
   ([When a change alters a release's objects](#when-a-change-alters-a-releases-objects)).
   It is accepted only when the next scheduled run after it succeeds, checked as
   in item 1. The record of the run that applied it shows `changed: true` for the
   chart's release and the new chart archive.
3. **Healthy no-op.** One `digest` mode apply after adoption whose record shows
   every release unchanged. Upstream publishes a new snapshot most days, so a
   scheduled run usually changes both Jaeger releases. A manual dispatch repeats
   the previous run's inputs when its `expected_config_sha` is the commit that
   run deployed and its `jaeger_image_tag` and `hotrod_image_tag` are the source
   commits in that run's record (`image_tag` alone when both are the same
   commit). Download the record of its latest attempt with the first block of
   [Accepting the first scheduled run](#accepting-the-first-scheduled-run), which
   takes a run of either event, then check that record:

   <!-- rehearse: noop-record -->
   ```bash
   bash -euo pipefail <<'EOF'
   : "${RUN_ID:?Set the ID of the no-op run}" "${RUN_ATTEMPT:?Set the attempt the download printed}"
   record="deploy-record-$RUN_ID-$RUN_ATTEMPT/deploy-record.json"
   jq -e --arg run "$RUN_ID" '
     .run == $run and .outcome == "succeeded" and .operation == "apply" and .imageMode == "digest"
     and .verifiedStacks == ["oci", "otel"] and (.releases | length) == 10
     and all(.releases[]; .statusAfter == "deployed" and .changed == false
       and .revisionBefore == .revisionAfter)
     and .checks.otel.openSearchDataBindingUnchanged == true' "$record"
   jq -r '.images | to_entries[] | .key as $stack | .value | to_entries[]
     | [$stack, .key, .value.sourceCommit, .value.digest] | @tsv' "$record"
   EOF
   ```

   The table it prints names each image's source commit and digest, to compare
   with the previous run's record.
4. **Observation.** At least 24 hours with no unexplained failure. The window
   starts when the run that accepts the last reviewed change (item 2) finishes,
   and it spans at least one further scheduled run. The block lists the smoke
   check, which is scheduled every 30 minutes, and the three workflows that
   change the cluster. It takes every run created inside the window, and every
   run created in the seven days before it that was updated at or after the
   window's start, so a run that waited for approval or for the concurrency
   group and ran inside the window is included. A run created earlier than that
   is not listed. The listing has one row per run, with the latest attempt's
   conclusion and the time of the last update:

   <!-- not-rehearsed: lists workflow runs on GitHub -->
   ```bash
   bash -euo pipefail <<'EOF'
   : "${FROM:?Set the UTC start of the window, for example 2026-11-30T13:20:00Z}"
   : "${TO:?Set the UTC end of the window}"
   early=$(jq -rn --arg from "$FROM" '$from | fromdateiso8601 - 604800 | todateiso8601')
   for workflow in demo-smoke.yml ci-deploy-demo.yml ci-opensearch-reset.yml ci-opensearch-volume-expand.yml; do
     listed=$(gh run list --repo jaegertracing/jaeger-demo --workflow "$workflow" --created "$early..$TO" \
       --limit 1000 --json databaseId,event,conclusion,attempt,createdAt,updatedAt)
     jq -e 'length < 1000' <<<"$listed" >/dev/null || { echo "$workflow: 1000 runs or more, the listing is cut" >&2; exit 1; }
     runs=$(jq --arg from "$FROM" '[.[] | select(.createdAt >= $from or .updatedAt >= $from)]
       | sort_by(.createdAt)' <<<"$listed")
     jq -r --arg workflow "$workflow" \
       '"\($workflow): \(length) run(s), \(map(select(.conclusion == "success" and .attempt == 1)) | length) successful on the first attempt"' <<<"$runs"
     # Every run of a workflow that changes the cluster; of the smoke check only the exceptions.
     jq -r --arg workflow "$workflow" --arg to "$TO" '.[]
       | select($workflow != "demo-smoke.yml" or .conclusion != "success" or .attempt != 1 or .updatedAt > $to)
       | [.databaseId, .event, .conclusion, "attempt \(.attempt)", .createdAt, "updated \(.updatedAt)"] | @tsv' <<<"$runs"
     if [ "$workflow" = demo-smoke.yml ]; then
       # Only a run that passed on its first attempt and finished inside the window counts as a check.
       jq -r --arg from "$FROM" --arg to "$TO" '[$from, (.[] | select(.conclusion == "success" and .attempt == 1
           and .createdAt >= $from and .updatedAt <= $to) | .createdAt), $to]
         | map(fromdateiso8601) | sort | [range(1; length) as $i | .[$i] - .[$i - 1]] | max / 60 | floor
         | "demo-smoke.yml: longest time without a passing check \(.) minute(s)"' <<<"$runs"
     fi
   done
   EOF
   ```

   Every smoke run it lists by ID needs an explanation in the evidence: it did
   not succeed, was skipped because `DEMO_SMOKE_ENABLED` was off, is still in
   progress (an empty conclusion), succeeded only on a later attempt, which
   hides the failed one behind the latest conclusion, or was updated after the
   window ended. For a run with a later attempt, or one updated outside the
   window, the row cannot say what happened inside it: read each attempt with
   `gh run view <id> --attempt <n>` and record the ones that ran in the window.
   The line after them is the longest stretch of the window with no passing
   health check, counted from the window's start, between passing runs, and to
   its end. Only a run that passed on its first attempt and finished inside the
   window shortens it. GitHub delays and sometimes drops
   scheduled runs; a stretch well over an hour means the demo was not shown
   healthy for that long, and the evidence says so. Every run of the three
   writer workflows is listed, successful ones too: each manual deployment,
   reset or volume expansion in the window is named with its reason. GitHub
   does not show a change an administrator made outside the workflows, so the
   maintainer states whether there was one. A failure that needs a production
   change to fix restarts the window after the fix. At the start and at the end
   of the window, check both stacks and how long each public certificate remains
   valid:

   <!-- not-rehearsed: reads the public demo endpoints -->
   ```bash
   bash -euo pipefail <<'EOF'
   python3 scripts/demo/stack_health.py --stack oci
   python3 scripts/demo/stack_health.py --stack otel
   for host in demo.jaegertracing.io jaeger.demo.jaegertracing.io hotrod.demo.jaegertracing.io \
       opensearch.demo.jaegertracing.io shop.demo.jaegertracing.io; do
     # Some openssl builds exit non-zero when s_client's input closes; x509 fails on an empty answer.
     { openssl s_client -connect "$host:443" -servername "$host" </dev/null 2>/dev/null || true; } \
       | openssl x509 -noout -enddate -checkend 1209600
     echo "$host: certificate valid for at least 14 more days"
   done
   EOF
   ```

   Without `--since` these are routine checks. They show the state at that
   moment: the public routes and pages over verified TLS, the Jaeger UI and its
   analytics ID, Grafana database health, Dashboards status, an anonymous
   Dashboards write that must be refused, one HotROD dispatch
   that the check itself completes, a recent span of the stack's service and a
   finite span-metrics bucket over the routine ten-minute rate
   ([public health checks](helmfile-applications.md#public-health-checks)). They
   do not show that a particular change is healthy. That proof is in the record
   of the run that made the change, whose checks were bound to it
   (`evidenceSince`). The loop adds the remaining lifetime of the five public
   certificates.
5. **Documentation and release-process rehearsal.** Each operator procedure is
   backed in one of three ways, and the evidence names which:

   | Procedure | Credential-free test or rehearsal | Production evidence for acceptance |
   | --- | --- | --- |
   | Daily refresh | `helmfile-deploy`; the record check of item 1 in `helmfile_deploy_test.py` | Item 1 |
   | Reviewed chart or configuration change, schedule pause and resume | `helmfile-deploy`, PR render diff | Item 2 |
   | Manual apply with a reviewed commit | `helmfile-deploy`; the record check of item 3 in `helmfile_deploy_test.py` | Item 3 |
   | Ownership patches, companion install, adoption apply | `companion-adoption`, `helmfile-runbook` | The phase 6 adoption |
   | Deployer role change and access check | `deployer-access` | Each run's **Verify the deployment identity's access** step; an administrator's `check --user` of both identities after the last role change, supplied by the maintainer |
   | Failed or pending release, rollback, StatefulSet repair, de-adoption | `release-phases`, `helmfile-runbook` | None; the maintainer decided not to require a production walk-through ([#74](https://github.com/jaegertracing/jaeger-demo/issues/74), recorded in the migration plan) |
   | Trace data reset | `opensearch-reset` | None required; it deletes data and needs its own approval |
   | Volume expansion | `opensearch-expand-volume.test.sh` | None required; it runs only when the volume must grow |

   The rehearsals are the directories of `scripts/demo/rehearsals/`, run by the PR
   CI jobs on kind; the volume expansion script has a shell test instead. `helmfile-runbook` runs the marked blocks of the
   [Helmfile adoption](cutover.md#helmfile-adoption) runbook verbatim. Every bash
   block of this document carries a marker of the same kind
   (`scripts/demo/runbook_blocks.py`), and `make test` fails on a block without
   one. The two blocks marked `rehearse`, the record checks of items 1 and 3, run
   verbatim in `scripts/demo/helmfile_deploy_test.py` against records the engine
   writes, with cases that must fail. Each other block is marked `not-rehearsed`
   with the reason: it dispatches a workflow, reads GitHub or the public
   endpoints, or needs the real charts. Those are proven by the production runs
   in the table, not by a test. A procedure with
   neither a production run nor a walk-through is listed in the evidence as a
   known exception, and the maintainer decides whether it blocks. For the
   documentation itself, `make lint`, `make test` and `make validate` pass at the
   commit under acceptance, and every command, input, variable and file path the
   operator documents name exists at that commit.
6. **Sign-off.** The maintainer records who accepted, when (UTC) and at which
   commit of `main`, and ticks the phase 7 exit criteria in the migration plan.
   An agent does not tick them. Decisions still open at that point are listed
   with the acceptance, among them where the private operational record is kept
   and for how long ([release record](#release-record)).

No workflow deploys through the in-cluster executor, and its code and documents
are not part of this repository. The cluster-side removal of its objects is
described in [executor retirement](executor-retirement.md).

<a id="merging-a-change-to-guarded-files"></a>

## Merging a change

A merged change takes effect at the next scheduled run, which deploys the
configuration on `main` when it starts. No image has to be published or installed
first. When a change must not go out unattended, set `DEMO_SCHEDULE_ENABLED` to
`false` before merging, deploy it with a manual dispatch, verify it, and then
enable the schedule again.

A chart or script that needs Kubernetes access beyond `ops/rbac/deployer.yaml`
fails `scripts/demo/deployer_access_test.py` in the pull request, so the role
changes in the same pull request. A merge does not change the cluster: an
administrator must apply the changed role and rerun `check` before the next run
([Changing the role](deployer-access.md#changing-the-role)). Until then
**Verify the deployment identity's access** stops each run before any change.
Merge such a change after the 13:00 UTC run, or pause the schedule, until the
role is applied.

### When a change alters a release's objects

A chart change that adds, removes or renames an object, or alters a hook or an
RBAC object, no longer needs a manual upgrade before the schedule accepts it. The
next scheduled run upgrades the release in place like any other change. Before
merging, `python3 scripts/demo/chart_objects.py --check` names the objects a chart adds
and the reviewed records it no longer renders, and the role must cover them.

To apply such a change under review rather than unattended, pause the schedule
first, then:

1. Dispatch **Deploy Jaeger Demo to OKE** from `main` (the workflow always runs
   `upgrade`).
   - **Scripts engine**, on a cluster without companion releases: dispatch with
     `engine=scripts` for the affected component. The OTel sample application is `demo_stack=otel` and
     `otel_deploy_scope=otel-demo`. OCI monitoring is `demo_stack=oci` and
     `otel_deploy_scope=monitoring`.
   - **Helmfile engine**: it has no component scope and
     ignores those two inputs. Dispatch an apply of all ten releases with the
     reviewed commit; helm-diff changes only the affected releases:

     <!-- not-rehearsed: dispatches a workflow on GitHub; the helmfile-deploy rehearsal runs the reconcile on kind -->
     ```bash
     gh workflow run ci-deploy-demo.yml --repo jaegertracing/jaeger-demo --ref main \
       -f engine=helmfile -f expected_config_sha="$(git rev-parse origin/main)"
     ```
2. Verify the component as in step 5 of the
   [change and verification process](#change-and-verification-process). For the
   OTel sample application, confirm that <https://shop.demo.jaegertracing.io/>
   loads, that <https://jaeger.demo.jaegertracing.io> shows a fresh `checkout`
   trace, and that `python3 scripts/demo/stack_health.py --stack otel --since <time>`
   passes, where `<time>` is the UTC time the run finished, for example
   `2026-11-25T16:37:00Z`. It can pass from about four minutes after that time.
3. Enable the schedule again and confirm that the next scheduled run succeeds.
   The change is not accepted until it does.

Both paths need an identity with access to the affected release.
[#87](https://github.com/jaegertracing/jaeger-demo/issues/87) records that the
`demo-apply` grants from the script handover covered the two Jaeger releases only,
and that a monitoring upgrade through the workflow failed part-way.
[Deployer access](deployer-access.md) defines the reviewed role for all six
releases. Dispatch step 1 for those components, or let a scheduled run apply
the change, only after an administrator has applied that role and its `check`
command reports no difference.
