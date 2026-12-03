# OpenTelemetry Demo app + HotRODapp + Jaeger + OpenSearch

> Hosted migration: follow the [handover](../../docs/cutover.md) and
> [release](../../docs/releases.md) runbooks for the existing installation. The
> setup examples below are retained for reference. Do not use `clean` for handover
> or reinstall the shared ingress controller, cert-manager or certificate issuers.

This example provides a one-command deployment of a complete observability stack on Kubernetes:
- Jaeger (all-in-one) for tracing
- OpenSearch and OpenSearch Dashboards
- OpenTelemetry Demo application (multi-service web store)
- HotRod application

It is driven by `deploy-all.sh`, which supports both clean installs and upgrades.

## Prerequisites
- Kubernetes cluster reachable via `kubectl`
- Install `bash`, `git`, `curl`, `kubectl`, `helm`, `python3` and `jq`. The deployment script uses Python to verify each chart archive against `scripts/demo/chart-archives.lock.json` before the first cluster change, and volume expansion and the structured diagnostics use jq.
- Network access to Helm repositories

## Quick start
- Upgrade (default). Without a scope it deploys the `jaeger` scope only (Jaeger
  and HotROD) and expects the OpenSearch service to exist already. It does not
  install OpenSearch or the OpenTelemetry Demo, but it does reapply the Ingress
  objects in the `opensearch` and `otel-demo` namespaces along with Jaeger's:
```bash path=null start=null
./deploy-all.sh
# or explicitly
./deploy-all.sh upgrade
```
- Specify Jaeger all-in-one image tag:
```bash path=null start=null
./deploy-all.sh upgrade <image-tag>
# Example
./deploy-all.sh upgrade latest
```
- Full-stack upgrade of an existing installation (OpenSearch, Jaeger and the
  OpenTelemetry Demo). The OpenSearch step upgrades in place on the existing
  volume and takes no backup; see [OpenSearch updates](#opensearch-updates). This
  is not fresh-cluster setup:
```bash path=null start=null
JAEGER_DEMO_DEPLOY_SCOPE=all ./deploy-all.sh upgrade
```
- Clean install (removes previous releases/namespaces, then installs everything):

> **Warning: `clean` is destructive. Do not run it against the hosted demo cluster.** The deploy workflow does not offer it, and its identities cannot create or delete namespaces; only an administrator runs it from a shell ([deployer access](../../docs/deployer-access.md)).
> `./deploy-all.sh clean` uninstalls the `opensearch`, `opensearch-dashboards`, `jaeger` and `otel-demo` Helm releases, deletes all ingress resources in the `jaeger`, `opensearch` and `otel-demo` namespaces, then deletes those three namespaces. Deleting the `opensearch` namespace removes the OpenSearch data PersistentVolumeClaim and the stored traces. It also removes any VolumeSnapshot and restored PersistentVolumeClaim that the removed backup tooling left in that namespace. VolumeSnapshotContent objects with `deletionPolicy: Retain`, and the OCI backups behind them, survive, while content with `Delete` is removed together with its backup; see [what the removed tooling may have left](../../docs/releases.md#after-the-backup-tooling-was-removed). The script takes no backup, no backup tooling exists, and whether the underlying volume survives depends on the reclaim policy of the bound PersistentVolume. A destructive reset of the hosted installation requires explicit maintainer approval. See [Operations and releases](../../README.md#operations-and-releases) and [Failure handling](../../docs/releases.md#failure-handling).

```bash path=null start=null
./deploy-all.sh clean
```

Environment variables:
- ROLLOUT_TIMEOUT: rollout wait timeout in seconds (default 600)
- OPENSEARCH_DASHBOARDS_HELM_TIMEOUT: Helm wait timeout for OpenSearch Dashboards (default 60m)

```bash path=null start=null
ROLLOUT_TIMEOUT=900 ./deploy-all.sh upgrade
```

An upgrade that includes Jaeger needs the `jaeger-opensearch-credentials` Secret
first; see [OpenSearch credentials](#opensearch-credentials).

## What gets deployed
- Namespace `opensearch`:
  - OpenSearch (single node) StatefulSet
  - OpenSearch Dashboards Deployment. OpenSearch runs without authentication and
    the hosted Dashboards route is public, so the Dev Tools console and Index
    Management are disabled. Other bundled plugins can still write to the
    cluster; do not treat the hosted Dashboards as read-only.
    The Dashboards container is Ready only when its status API
    (`/api/status` on port 5601) answers 200. While Dashboards starts, a
    placeholder server on that port answers every path with 503, so the
    chart's port check reported Ready too early. Only the readiness probe
    changes; the startup and liveness probes keep the chart's port check.
    Workspaces and Explore (the new Discover, with PPL) are enabled. A
    `workspace-bootstrap` sidecar in the Dashboards pod checks every minute
    (every 15 seconds while waiting) that the Observability workspace and its
    `jaeger-main-jaeger-span-*` index pattern exist and recreates them, because
    any visitor can delete them and a fresh install has no span index until
    Jaeger runs. It does not affect the Dashboards container's readiness. The
    `defaultWorkspace` setting is fixed to Observability, so `/` lands there
    even after a visitor creates another workspace. Read
    its state with
    `kubectl -n opensearch logs deploy/opensearch-dashboards -c workspace-bootstrap`.
    The multiple data source feature stays disabled: it would let visitors
    make the Dashboards pod connect to in-cluster addresses.
- Namespace `jaeger`:
  - Jaeger all-in-one Deployment with OpenSearch-backed trace storage
  - HOTROD application
  - Jaeger Query ClusterIP service (jaeger-query-clusterip)
- Namespace `otel-demo`:
  - OpenTelemetry Demo (frontend, load-generator, and supporting services).
    The load generator runs headless and the flagd-ui sidecar is removed: the
    public `/loadgen/` and `/feature` routes have no backend, and the feature
    flags stay at their reviewed `demo.flagd.json` content. `flagd` has a
    readiness probe on `/readyz` of its management port (8014), which the chart
    does not set: its Pod is Ready only after it has read that file.


## Verifying the deployment
- Pods status:
```bash path=null start=null
kubectl get pods -n opensearch
kubectl get pods -n jaeger
kubectl get pods -n otel-demo
```
- Services:
```bash path=null start=null
kubectl get svc -n opensearch
kubectl get svc -n jaeger
kubectl get svc -n otel-demo
```
- Dashboards console and Index Management are disabled. After a Dashboards
  rollout, the hosted Dashboards must load, its menu must show neither Dev
  Tools nor Index Management, and this read-only console probe must return
  `404`:
```bash path=null start=null
curl -s -o /dev/null -w '%{http_code}\n' -X POST -H 'osd-xsrf: true' \
  'https://opensearch.demo.jaegertracing.io/api/console/proxy?path=/&method=GET'
```
- The Observability workspace exists, and the hosted Dashboards root redirects
  into it. The first read-only check below must print `true` and the second
  must end in `/w/observability/app/workspace_navigation`. Then open **Logs** in the
  workspace: `jaeger-main-jaeger-span-*` must be selected and show recent spans.
```bash path=null start=null
curl -s 'https://opensearch.demo.jaegertracing.io/api/workspaces/observability' | jq -e .success
curl -s -o /dev/null -w '%{redirect_url}\n' 'https://opensearch.demo.jaegertracing.io/'
```
- The load generator web UI and the feature-flag UI are disabled. After an
  OTel demo rollout, both control routes must return `503` while the shop
  itself keeps loading:
```bash path=null start=null
curl -s -o /dev/null -w '%{http_code}\n' 'https://shop.demo.jaegertracing.io/loadgen/'
curl -s -o /dev/null -w '%{http_code}\n' 'https://shop.demo.jaegertracing.io/feature'
```


## Automatic port-forward using scrpit
 - OpenSearch Dashboards:
```bash path=null start=null
./start-port-forward.sh
```


## Customization
- Helm values provided in this directory:
  - `opensearch-values.yaml`
  - `opensearch-dashboard-values.yaml`
  - `jaeger-values.yaml`
  - `jaeger-config.yaml`
  - `otel-demo-values.yaml`
  - `jaeger-query-service.yaml`

You can adjust these files and re-run `./deploy-all.sh upgrade` to apply changes.

### UI analytics

Both public Jaeger demos use the shared [UI configuration](../oci/ui-config.json)
with GA4 measurement ID `G-S88L6V684T` and JavaScript error tracking enabled.
`deploy-all.sh` passes this file to Helm as `uiconfig`; Jaeger Query reads it
from `/etc/jaeger/ui-config/ui-config.json`.

The measurement ID belongs to **CNCF Projects → jaegertracing.io - GA4**, which
also collects the main website's traffic. To separate the reports while retaining
all collected data, use these saved comparisons under **Admin → Data display →
Comparisons**. Set the dimension to **Hostname**, the match type to **exactly
matches**, and select the hostnames as alternative values in the same condition:

| Comparison | Hostnames |
| --- | --- |
| Jaeger Website | `jaegertracing.io`, `www.jaegertracing.io` |
| Jaeger Demos | `demo.jaegertracing.io`, `jaeger.demo.jaegertracing.io` |

Apply the comparison from the comparison picker at the top of a report.
**All Users** continues to include website and demo traffic. Add **Hostname**
as a report dimension to distinguish the two demos, including pages with the same
path. These comparisons apply to existing data as well as new events.
See [Google's comparison documentation](https://support.google.com/analytics/answer/9269518?hl=en).

After deployment, check that each demo page's HTML contains the measurement ID.
In a browser with analytics requests allowed, verify that the page loads
`www.googletagmanager.com/gtag/js?id=G-S88L6V684T` and sends Google Analytics
collection requests with the same ID and the demo's page URL. Confirm receipt
in GA4 Realtime, then verify the Hostname breakdown after the data is processed.
A hostname may only become selectable for a saved comparison after GA4 has
received events for it.

### OpenSearch updates

Generated demo traces are disposable. No workflow or script takes or restores a
backup, and no upgrade waits for a recovery point
([#76](https://github.com/jaegertracing/jaeger-demo/issues/76)). When
OpenSearch inputs change, the 13:00 UTC hosted job upgrades the existing
OpenSearch StatefulSet and Dashboards Deployment in that order. It checks the
live source PVC binding before and after the operation, waits for readiness,
verifies the running database and public Dashboards versions, and sends a fresh
trace through Jaeger. The public Dashboards status is read up to 30 times, two
seconds apart, while the route answers 502, 503 or 504 or the connection fails;
after that the OpenSearch component fails with the last status. A manual `engine=scripts`, `demo_stack=otel`, `otel_deploy_scope=opensearch`
dispatch from `main` runs the same upgrade and checks after a `demo-apply`
reviewer approves it, without the binding comparison. Routine upgrades
preserve storage. An OpenSearch engine upgrade cannot be rolled back with Helm.
If an incompatible database change makes historical traces unusable, those
traces are lost. Pause further updates and get approval before resetting or
replacing a volume
([OpenSearch storage maintenance](../../docs/releases.md#opensearch-storage-maintenance)).

Check the existing database workload's memory and disk headroom before an
upgrade.

### OpenSearch volume expansion

The manual `Expand OTel Demo OpenSearch Volume` workflow expands only the
existing OpenSearch PVC to 100Gi. It verifies the expected StatefulSet, pod,
PVC, StorageClass, and OCI CSI driver, then uses a preconditioned JSON Patch and
waits for both Kubernetes and OpenSearch to report the expanded filesystem. It
does not restart or replace the workload and is idempotent after a successful
expansion.

The live PVC intentionally remains larger than the 10Gi StatefulSet claim
template after this operation. Kubernetes does not permit updating that
template in place, and changing it during the OpenSearch Helm upgrade would
fail on an immutable StatefulSet field. Reconcile the template separately only
after the staged version upgrade and soak. PVC expansion cannot be rolled back
or shrunk.

### Trace data reset

The manual `Reset OTel Demo OpenSearch Trace Data` workflow deletes the daily
`jaeger-main-jaeger-{span,service,dependencies,sampling}-<date>` indices through
the OpenSearch API, restarts Jaeger and verifies a fresh trace. It needs a typed
acknowledgment and a `demo-apply` reviewer, keeps the data volume, the
`jaeger-archive-*` indices and the Dashboards saved objects, and deletes no
Kubernetes object. See
[Reset the trace data](../../docs/releases.md#reset-the-trace-data).

### Index retention

Jaeger writes one OpenSearch index per day, and OpenSearch has no TTL. The
`esIndexCleaner` block in `jaeger-values.yaml` enables the Jaeger chart's
CronJob, which runs `jaeger-es-index-cleaner` daily and deletes
`jaeger-main-jaeger-{span,service,dependencies,sampling}-<date>` indices older
than 7 days. The `jaeger-archive-*` indices are not touched. The cleaner's
`index-prefix` must be `jaeger-main`, the same `index_prefix` in
`jaeger-config.yaml`. The pinned 2.23.0 cleaner appends a dash and then
matches `<prefix>jaeger-{span,service,dependencies,sampling}-<date>`.
`jaeger-values.test.sh` checks that the two stay in sync.

Without retention the data volume eventually passes the OpenSearch flood-stage
watermark (95% disk), which makes the indices read-only and stops trace
ingestion while every pod still reports `Running`. To size retention, keep
`numberOfDays` plus one times the daily index size under the 85% low watermark
of the volume: the cleaner runs once a day, on the chart's `55 23 * * *`
schedule, and the current day's index is still growing. Read the daily index
sizes with
`curl -s 'localhost:9200/_cat/indices/jaeger-main-*?h=index,store.size&s=index'`
in the `opensearch` container, and recheck them after a chart or load generator
change ([#187](https://github.com/jaegertracing/jaeger-demo/issues/187)).

The Jaeger deployment uses `jaeger-config.yaml` to configure the Jaeger v2
`jaeger_storage` extension against the in-cluster OpenSearch service. The Helm
chart storage type is set to `elasticsearch` for compatibility with the chart's
persistent-storage wiring, while the Jaeger runtime config points at OpenSearch.

### OpenSearch credentials

Jaeger and its index cleaner authenticate to OpenSearch as the user `jaeger`. The
password is in the Secret `jaeger-opensearch-credentials` (key `password`) in the
`jaeger` namespace, which no chart and no script in this directory creates.
OpenSearch still runs without authentication and ignores it, but the Jaeger and
cleaner Pods reference the Secret and cannot start without it.

On the hosted demo a cluster administrator creates it once
([OpenSearch credentials](../../docs/releases.md#opensearch-credentials)). On your
own cluster:

- **Upgrade.** `./deploy-all.sh upgrade` with a scope that includes Jaeger reads
  the Secret before its first change and stops while it is missing. Create it
  first:

  ```bash path=null start=null
  kubectl create namespace jaeger --dry-run=client -o yaml | kubectl apply -f -
  python3 ../../scripts/demo/opensearch_security.py bootstrap --context "$(kubectl config current-context)"
  ```

- **Clean install.** `./deploy-all.sh clean` deletes the `jaeger` namespace and
  the Secret with it, then creates the namespace and the Secret again before it
  installs anything. It needs no separate step.

### OpenSearch disk alerts

The monitoring release (`examples/oci/monitoring-values.yaml`) alerts on the
OpenSearch data volume before the watermarks block trace ingestion
([#190](https://github.com/jaegertracing/jaeger-demo/issues/190)). Prometheus
reads the kubelet's volume metrics for the `opensearch` namespace and measures
use as OpenSearch does, one minus available bytes over capacity:

| Alert | Fires | Severity |
| --- | --- | --- |
| `OpenSearchDataVolumeFillingUp` | Above 80% for 15 minutes, before the 85% low watermark | warning |
| `OpenSearchDataVolumeHighWatermark` | Above 90% for 5 minutes, at the high watermark | critical |
| `OpenSearchDataVolumeStatsMissing` | No volume metrics for the namespace for 1 hour | warning |

The third alert fires when the other two cannot. The watermarks are OpenSearch's
defaults; `opensearch-values.yaml` does not change them, and the monitoring test
fails if it starts to.

Alertmanager posts these alerts, and resolutions, to `#jaeger-operations`. It
routes only alerts labelled `notify: slack` there; every other alert, Watchdog
included, stays on the chart's `null` receiver. The webhook is the one the
workflows use as `SLACK_WEBHOOK_URL`. Alertmanager reads it from the key `url`
of the Secret `alertmanager-slack-webhook` in `default`, which the chart does
not render, so the URL is not in the repository or the Helm release. An
administrator creates the Secret once, with the webhook URL from the Slack app
configuration (GitHub does not return a secret's value). `read -rs` takes the
pasted URL without echoing it, and `printf` passes it on stdin without a
trailing newline and without putting it in a process argument:

```bash
read -rs SLACK_WEBHOOK_URL
```

```bash
printf '%s' "$SLACK_WEBHOOK_URL" | kubectl -n default create secret generic alertmanager-slack-webhook --from-file=url=/dev/stdin && unset SLACK_WEBHOOK_URL
```

The Secret is mounted as an optional volume,
so Alertmanager starts without it, and each Slack notification fails and is
logged until it exists. Kubernetes refreshes the mounted file after the Secret
changes, so rotating the webhook needs no restart.

When an alert fires:

1. Read the daily index sizes (see [index retention](#index-retention)) and
   compare `numberOfDays` plus one day against the 85% low watermark.
2. If a chart or load generator change raised the daily size, reduce
   retention or the load in a reviewed change. The cleaner runs at 23:55 UTC.
3. If the volume reached 95% and ingestion stopped, OpenSearch lifts the
   read-only block on its own once use falls below the 90% high watermark.
   To free space before the cleaner runs, use the approved
   [trace data reset](#trace-data-reset) or
   [volume expansion](#opensearch-volume-expansion).

## Clean-up

> These teardown examples delete workloads and the stored traces.
> Use them only for an explicitly approved teardown. No backup tooling exists,
> so nothing they delete can be restored.

- Clean uninstall using cleanup.sh :
```bash path=null start=null
./cleanup.sh
```
- Manual teardown:
```bash path=null start=null
helm uninstall opensearch -n opensearch || true
helm uninstall opensearch-dashboards -n opensearch || true
helm uninstall jaeger -n jaeger || true
helm uninstall otel-demo -n otel-demo || true
kubectl delete namespace opensearch jaeger otel-demo --ignore-not-found=true
```
