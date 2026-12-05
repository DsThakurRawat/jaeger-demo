#!/usr/bin/env python3
# Copyright (c) 2026 The Jaeger Authors.
# SPDX-License-Identifier: Apache-2.0

"""Deploy the hosted demo with Helmfile, the engine the deploy workflow runs when DEPLOY_ENGINE is helmfile.

  prepare    Build the Jaeger chart and the lock-verified .helmfile-locked.yaml. No cluster access.
  images     digest mode: resolve the snapshots, render both Jaeger releases without a cluster and run
             the Jaeger configuration gate. live mode: nothing to do.
  diff       Read-only: print which of the ten releases Helmfile would change.
  reconcile  Reconcile the ten releases OCI before OTel, verify both stacks and write deploy-record.json.

Every Helm and Helmfile call uses the pinned toolchain: the command re-runs itself through
helmfile_tools.py run unless that toolchain is already first on PATH.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

import yaml

import chart_archives
import companion_ownership
import companion_values
import deploy
import helmfile_selection
import live_observation
import promotion_images
import release_phases
import stack_health
import verify_trace


ROOT = Path(__file__).resolve().parents[2]
HELMFILE_TOOLS = ROOT / "scripts/demo/helmfile_tools.py"
TOOLS_LOCK = ROOT / "scripts/demo/helmfile-tools.lock.json"
JAEGER_CHART = ROOT / "scripts/demo/jaeger-chart.sh"
# Paths below are relative to the configuration root.
WORK = ".tools/helmfile-deploy"
SOURCE = "helmfile.yaml"
APPLICATIONS = ".helmfile-locked.yaml"
COMPANIONS = "helmfile-resources.yaml.gotmpl"
COMPANION_CHART = "charts/demo-resources"
IMAGE_CONFIG = "helmfile/images.yaml"
JAEGER_CHARTS = ".tools/helm-charts"
CHART_ARCHIVES = ".tools/chart-archives"
RECORD = "deploy-record.json"
SELECTION = "image-selection.json"
RECEIPT = "image-compatibility.json"
LIVE_VALUES = "live-images.json"
COMPANION_VALUES = "companions.json"
GATE = "image-gate.json"
# A live_drift reason that still leaves a write besides ownership: the companion was never adopted.
UNADOPTED = "companion-unadopted"

MODES = ("live", "digest")
OPERATIONS = ("apply", "install-companion")
EVENTS = ("schedule", "workflow_dispatch")
NOT_REVALIDATED = "live: not revalidated"
NOT_USED = "not used: install-companion"
COMMIT = re.compile(r"[0-9a-f]{40}")
IMAGE_INPUTS = ("JAEGER_DEMO_IMAGE_TAG", "JAEGER_DEMO_JAEGER_IMAGE_TAG", "JAEGER_DEMO_HOTROD_IMAGE_TAG")
# Environment that would point Helm or Helmfile at another storage driver, context, namespace,
# environment or binary than the ones the driver passes explicitly.
# Every variable Helm 4.3.2 reads into its Kubernetes connection (pkg/cli/environment.go) or its
# release history, and Helmfile's own context overrides. Any of them could point a write at another
# server, identity or namespace than the kubeconfig the workflow configured.
HELM_OVERRIDES = ("HELM_KUBECONTEXT", "HELM_NAMESPACE", "HELM_KUBETOKEN", "HELM_KUBEASUSER", "HELM_KUBEASGROUPS",
                  "HELM_KUBEAPISERVER", "HELM_KUBECAFILE", "HELM_KUBETLS_SERVER_NAME",
                  "HELM_KUBEINSECURE_SKIP_TLS_VERIFY", "HELM_MAX_HISTORY", "HELMFILE_KUBE_CONTEXT",
                  "HELMFILE_NAMESPACE", "HELMFILE_ENVIRONMENT", "HELMFILE_HELM_BINARY")
# Every release runs alone, upgrades in place and never installs or creates a namespace. Values
# come only from the state, so --reset-values drops anything an earlier writer set by hand. There
# is no global --rollback-on-failure: each release's own atomic setting applies.
SYNC_ARGS = "--install=false --create-namespace=false"
# The deploy scripts created the supplemental objects with kubectl apply, so the field manager
# kubectl-client-side-apply owns their fields. A companion release is stored with server-side
# apply, where changing a field another manager owns is a conflict unless it is forced: the first
# changed generator image failed every run that way (#222). The reviewed manifest is the whole
# desired state of these objects, so a companion upgrade forces the conflict and Helm takes
# ownership of each field it sets. It names --server-side=true, the method the first install
# stores, because Helm rejects --force-conflicts when its default, auto, resolves to client-side
# apply. An application release keeps Helm's defaults.
COMPANION_SYNC_ARGS = SYNC_ARGS + " --server-side=true --force-conflicts"


def flags(kind):
    sync = COMPANION_SYNC_ARGS if kind == "companion" else SYNC_ARGS
    return ["--concurrency", "1", "--reset-values", "--sync-args=" + sync,
            "--diff-args=--allow-unreleased=false", "--suppress-secrets", "--suppress-diff"]


WORKLOADS = {"jaeger": "jaeger", "hotrod": "jaeger-hotrod"}
GENERATOR = {"oci": "default", "otel": "jaeger"}
OCI_ROLLOUTS = (("default", "deployment", "jaeger"), ("default", "deployment", "jaeger-hotrod"),
                ("default", "deployment", "trace-generator"), ("default", "deployment", "prometheus-grafana"))
OTEL_ROLLOUTS = (("opensearch", "statefulset", "opensearch-cluster-single"),
                 ("opensearch", "deployment", "opensearch-dashboards"), ("jaeger", "deployment", "jaeger"),
                 ("jaeger", "deployment", "jaeger-hotrod"), ("jaeger", "deployment", "trace-generator"),
                 ("otel-demo", "daemonset", "otel-collector-agent"), ("otel-demo", "deployment", "frontend"),
                 ("otel-demo", "deployment", "load-generator"))
# The deployer role lists Certificates in these namespaces only.
CERTIFICATE_NAMESPACES = ("jaeger", "opensearch", "otel-demo")
ISSUER_ANNOTATIONS = ("cert-manager.io/cluster-issuer", "cert-manager.io/issuer")
KINDS = {"ConfigMap": "configmap", "Service": "service", "Deployment": "deployment.apps",
         "Ingress": "ingress.networking.k8s.io"}
HEALTH_ATTEMPTS, HEALTH_DELAY = 10, 30
REEXEC = "JAEGER_DEMO_HELMFILE_DEPLOY_PINNED"
# What the record and summary say when a step fails. Never the exception text, which can carry
# command lines, endpoints, object names or command output.
FAILURES = {"guards": "Reading the configuration failed", "charts": "Verifying the locked charts failed",
            "images": "Reading the image values failed", "read": "Reading the release state failed",
            "adoption": "The adoption no-op check could not be completed",
            "reconcile": "The Helm or Helmfile command for this release failed",
            "restart": "Restarting the trace generator failed", "verify": "The stack checks failed",
            "fingerprints": "Recording the component fingerprints failed"}


class Refused(ValueError):
    """The run stops before any change. Its message is fixed text that names only reviewed identifiers."""


class Failed(RuntimeError):
    """A check failed after a change. Its message is fixed text that names only reviewed identifiers."""


def require(condition, message):
    if not condition:
        raise Refused(message)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def run_command(args, *, check=True, capture=False, env=None, cwd=None):
    """Run one command. Captured output is returned to the caller and never printed here."""
    pipe = subprocess.PIPE if capture else None
    return subprocess.run([str(arg) for arg in args], check=check, text=True, env=env, cwd=cwd,
                          stdout=pipe, stderr=pipe)


def workdir(root):
    path = Path(root) / WORK
    path.mkdir(parents=True, exist_ok=True)
    return path


def image_mode(root):
    config = yaml.safe_load((Path(root) / IMAGE_CONFIG).read_text())
    require(isinstance(config, dict) and set(config) == {"mode"} and config["mode"] in MODES,
            f"{IMAGE_CONFIG} must set mode to one of {', '.join(MODES)}")
    return config["mode"]


def offline_env():
    return dict(os.environ, KUBECONFIG=os.devnull)


def kube_version():
    return json.loads(TOOLS_LOCK.read_text())["kubernetesSchema"]["version"].removeprefix("v")


def jaeger_chart_commit():
    return re.search(r'^JAEGER_CHART_COMMIT="([0-9a-f]{40})"$', JAEGER_CHART.read_text(), re.MULTILINE)[1]


def chart_checkout_head(path):
    result = subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else None


def check_helm_context(env):
    """Like handover.check_helm_context: Helm and Helmfile use only what the driver passes them."""
    require(env.get("HELM_DRIVER", "") in ("", "secret", "secrets"), "Helm must keep releases in Secrets; unset HELM_DRIVER")
    for name in HELM_OVERRIDES:
        require(not env.get(name), f"Unset {name}: the driver names every release's namespace and uses the current context")


def refuse_live_inputs(env):
    require(env.get("GITHUB_EVENT_NAME") != "schedule",
            "A scheduled Helmfile run resolves its images: live mode is for manual adoption runs only")
    given = [name for name in IMAGE_INPUTS if env.get(name)]
    require(not given, "live mode reuses the live images; remove the image tag inputs " + ", ".join(given))


def release_rows(root):
    """All ten releases in execution order: OCI then OTel, applications in needs order, companions last."""
    releases = yaml.safe_load((Path(root) / SOURCE).read_text())["releases"]
    rows = []
    for stack in ("oci", "otel"):
        rows += [{"id": key, "kind": "application"} for key in helmfile_selection.selection(stack, "all", releases)]
        rows += [{"id": ns + "/" + release_phases.COMPANION, "kind": "companion"}
                 for ns in release_phases.NAMESPACES if release_phases.stack_of(ns + "/") == stack]
    return rows


def chart_versions(root):
    return {r["namespace"] + "/" + r["name"]: str(r.get("version", ""))
            for r in yaml.safe_load((Path(root) / SOURCE).read_text())["releases"]}


def expected_certificates(root):
    """The Certificates cert-manager keeps for the OTel routes: one per TLS Secret of an issuer-annotated Ingress."""
    expected = set()
    for ns, values in companion_values.source_values(root)["companions"].items():
        if ns not in CERTIFICATE_NAMESPACES:
            continue
        for obj in values["objects"]:
            annotations = obj["metadata"].get("annotations") or {}
            if obj["kind"] == "Ingress" and set(ISSUER_ANNOTATIONS) & set(annotations):
                expected.update((ns, tls["secretName"]) for tls in obj["spec"].get("tls", []))
    return sorted(expected)


def verify_locked_charts(root, head=chart_checkout_head):
    """Check, just before use, that the derived state is current and installs only locked archives."""
    root = Path(root)
    state = root / APPLICATIONS
    require(state.is_file(), f"{APPLICATIONS} is missing; run helmfile_deploy.py prepare first")
    text = state.read_text()
    require(f"# {SOURCE} sha256: {sha256((root / SOURCE).read_bytes())}\n" in text,
            f"{APPLICATIONS} is stale: {SOURCE} changed after prepare")
    require(f"# {chart_archives.LOCK} sha256: {sha256((root / chart_archives.LOCK).read_bytes())}\n" in text,
            f"{APPLICATIONS} is stale: {chart_archives.LOCK} changed after prepare")
    lock = chart_archives.load_lock(root)
    verified = {}
    for release in yaml.safe_load(text)["releases"]:
        chart = release["chart"]
        if chart.endswith(".tgz"):
            path = (root / chart).resolve()
            require(lock["charts"].get(path.name) == sha256(path.read_bytes()),
                    f"{path.name} differs from its reviewed SHA-256")
            verified[path.name] = lock["charts"][path.name]
        else:
            require(chart == "./" + JAEGER_CHARTS + "/charts/jaeger", f"Unexpected local chart {chart}")
    require(set(verified) == set(lock["charts"]), "The derived state does not use every locked chart archive")
    commit = jaeger_chart_commit()
    require(head(root / JAEGER_CHARTS) == commit, f"The Jaeger chart checkout is not at the pinned commit {commit}")
    chart_archives.dependencies(root / JAEGER_CHARTS / "charts/jaeger/charts", root=root)
    return {"charts": verified, "jaegerChartCommit": commit, "jaegerDependencies": lock["jaegerDependencies"]}


def tool_versions():
    tools = json.loads(TOOLS_LOCK.read_text())["tools"]
    try:
        import helmfile_tools
        platform = helmfile_tools.host()
    except ValueError:
        platform = None
    return {name: {"version": entry["version"],
                   "sha256": entry["sha256"].get(f"{entry['version']}/{platform}") if platform else None}
            for name, entry in tools.items()}


def git_head(root, run):
    head = run(["git", "-C", root, "rev-parse", "HEAD"], capture=True).stdout.strip()
    require(COMMIT.fullmatch(head), "Cannot read the configuration commit")
    return head


# ---------------------------------------------------------------- prepare

def prepare(root=ROOT, run=run_command, locked_state=chart_archives.locked_state, head=chart_checkout_head):
    """Verify every chart the engine installs. Reaches public chart sources only, never a cluster."""
    root = Path(root)
    charts = root / JAEGER_CHARTS
    charts.parent.mkdir(parents=True, exist_ok=True)
    run(["bash", "-c", 'set -euo pipefail; source "$1"; prepare_jaeger_chart "$2"', "prepare", JAEGER_CHART, charts],
        env=offline_env())
    commit = jaeger_chart_commit()
    require(head(charts) == commit, f"The Jaeger chart checkout is not at the pinned commit {commit}")
    chart_archives.dependencies(charts / "charts/jaeger/charts", root=root)
    archives = root / CHART_ARCHIVES
    archives.mkdir(parents=True, exist_ok=True)

    def pull(args, **kwargs):
        # helm pull needs no cluster; give it none.
        return subprocess.run(args, env=offline_env(), **kwargs)

    state = locked_state(root, archives, run=pull)
    verified = verify_locked_charts(root, head=head)
    print(f"{Path(state).name} installs only lock-verified archives: {', '.join(sorted(verified['charts']))}")
    return verified


# ---------------------------------------------------------------- images

def images(env, root=ROOT, run=run_command, resolve=None, validate=None):
    """digest mode: resolve, render offline and validate before any credential-holding step."""
    root = Path(root)
    work = workdir(root)
    for name in (SELECTION, RECEIPT, GATE):
        (work / name).unlink(missing_ok=True)
    mode = image_mode(root)
    if (env.get("HELMFILE_OPERATION") or "apply") == "install-companion":
        # A companion install renders no application release, so it selects and validates no image.
        require(env.get("GITHUB_EVENT_NAME") != "schedule", "Only a manual dispatch installs a companion release")
        print("install-companion uses no image values: nothing to resolve or validate")
        return None
    if mode == "live":
        refuse_live_inputs(env)
        print(f"Image mode live: reconcile reads the live references; compatibility is recorded as '{NOT_REVALIDATED}'")
        return None
    event = env.get("GITHUB_EVENT_NAME", "")
    core = env.get("MAIN_SHA") or None
    # The workflow resolved upstream main once, before this step. Select images for that commit.
    require(core is None or COMMIT.fullmatch(core), "MAIN_SHA is not a full commit")
    require(core or env.get("GITHUB_ACTIONS") != "true", "MAIN_SHA is required: run Resolve upstream Jaeger main first")
    overrides = {"jaeger": env.get("JAEGER_DEMO_JAEGER_IMAGE_TAG") or None,
                 "hotrod": env.get("JAEGER_DEMO_HOTROD_IMAGE_TAG") or None}
    selection = (resolve or promotion_images.resolve)(event, overrides, core_main=core)
    require(core is None or selection.get("coreMain") == core, "The image selection names another upstream main commit")
    data = (json.dumps(selection, indent=2, sort_keys=True) + "\n").encode()
    (work / SELECTION).write_bytes(data)
    renders = {}
    for stack in promotion_images.STACKS:
        renders[stack] = run(["helmfile", "-f", root / APPLICATIONS, "--state-values-file", work / SELECTION,
                              "--skip-deps", "-l", f"stack={stack},component=jaeger", "template", "--skip-needs",
                              "--kube-version", kube_version()],
                             capture=True, env=offline_env(), cwd=root).stdout.encode()
    candidate = {name: {k: image.get(k) for k in ("reference", "digest", "sourceCommit")}
                 for name, image in selection["sources"].items()}
    # Name the candidate before the gate, so a rejection identifies it. Public references only.
    for name, image in candidate.items():
        print(f"Validating {name} {image['reference']} ({image['digest']}, source {image['sourceCommit']}) "
              f"against the {' and '.join(promotion_images.STACKS)} renders", flush=True)
    try:
        receipt = (validate or promotion_images.validate)(data, sha256(data), renders, "docker")
    except Exception as error:
        rejected = re.search(r"the (oci|otel) configuration", str(error))
        gate = {"operation": "validate", "rejectedStack": rejected[1] if rejected else None,
                "images": candidate, "configCommit": selection.get("configCommit"),
                "coreMain": selection.get("coreMain"), "type": type(error).__name__}
        print(f"The Jaeger configuration gate rejected the candidate for stack {gate['rejectedStack'] or 'unknown'}",
              flush=True)
        record_gate_failure(env, root, gate)
        raise
    (work / RECEIPT).write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
    for name, image in selection["sources"].items():
        print(f"{name}: {image['reference']} from {image['sourceCommit']} validated against both renders")
    return receipt


def record_gate_failure(env, root, gate):
    """Keep a sanitized gate failure for reconcile, and a record and summary for this run already,
    because the workflow stops at the images step and reconcile does not run."""
    (workdir(root) / GATE).write_text(json.dumps(gate, indent=2, sort_keys=True) + "\n")
    record = {"engine": "helmfile", "event": env.get("GITHUB_EVENT_NAME"), "run": env.get("GITHUB_RUN_ID"),
              "outcome": "refused", "imageMode": "digest", "configCommit": gate.get("configCommit"),
              "coreMain": gate.get("coreMain"), "imageGate": gate,
              "releases": [], "verifiedStacks": [], "checks": {}, "fingerprints": [], "generatorRestarts": [],
              "evidenceSince": {},
              "error": {"operation": "images", "release": None, "stack": gate.get("rejectedStack"), "type": gate["type"],
                        "message": "The Jaeger configuration gate rejected the candidate images"}}
    (Path(root) / RECORD).write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
    if env.get("GITHUB_STEP_SUMMARY"):
        with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as output:
            output.write(summary(record))


def digest_images(root, head):
    """The selection and receipt the images step wrote, checked against each other and this commit."""
    work = Path(root) / WORK
    if not (work / RECEIPT).is_file() and (work / GATE).is_file():
        raise Refused("The Jaeger configuration gate rejected the candidate images; nothing to apply")
    require((work / SELECTION).is_file() and (work / RECEIPT).is_file(),
            "No validated image selection; the images step must pass before reconcile")
    data = (work / SELECTION).read_bytes()
    selection = json.loads(data)
    receipt = json.loads((work / RECEIPT).read_text())
    require(receipt.get("selectionSHA256") == sha256(data), "The compatibility receipt is for another selection")
    require(selection.get("configCommit") == head and receipt.get("configCommit") == head,
            "The image selection was made for another configuration commit")
    require(set(receipt.get("checks", {})) == set(promotion_images.STACKS)
            and all(c.get("result") == "passed" for c in receipt["checks"].values()),
            "The compatibility receipt does not pass both stacks")
    sources = selection["sources"]
    record = {stack: {name: {k: sources[name][k] for k in ("reference", "sourceCommit", "digest")}
                      for name in promotion_images.REPOS} for stack in promotion_images.STACKS}
    expected = {stack: {name: expected_image(sources[name]["reference"], sources[name]["tag"], sources[name])
                        for name in promotion_images.REPOS} for stack in promotion_images.STACKS}
    return work / SELECTION, record, receipt, selection.get("coreMain"), expected


def expected_image(reference, tag, source):
    """What a running workload must show: its reference, and a Pod image ID of one of the two digests."""
    return {"reference": reference, "tag": tag, "sourceCommit": source["sourceCommit"], "digest": source["digest"],
            "platformManifest": source.get("platformManifest") or source["digest"]}


def live_image_values(observed, policies):
    """State values that render each live reference exactly, as a tag, the record and the expected images."""
    values, record, expected = {}, {}, {}
    for stack in promotion_images.STACKS:
        values[stack], record[stack], expected[stack] = {}, {}, {}
        for name, repo in promotion_images.REPOS.items():
            image = observed[stack][name]
            match = re.fullmatch(r"docker\.io/" + re.escape(repo) + r":([\w][\w.-]{0,127})", image["reference"], re.ASCII)
            # The chart renders docker.io/<repository>:<tag>. Any other live form would change the pod template.
            require(match, f"The live {stack} {name} reference is not a tag in the form the Helmfile render produces")
            policy = policies[stack][name]
            require(policy in ("Always", "IfNotPresent", "Never"), f"Unexpected live {stack} {name} pull policy")
            values[stack][name] = {"repository": repo, "tag": match[1], "pullPolicy": policy}
            record[stack][name] = {k: image[k] for k in ("reference", "sourceCommit", "digest")}
            expected[stack][name] = expected_image(image["reference"], match[1], image)
    return {"images": values}, record, expected


def cluster_reader(run):
    """A GET-only reader of the current kubeconfig context (live_observation.reader)."""
    kubeconfig = os.environ.get("KUBECONFIG") or str(Path.home() / ".kube/config")
    require(os.pathsep not in kubeconfig, "Use a single kubeconfig file")
    context = run(["kubectl", "config", "current-context"], capture=True).stdout.strip()
    return live_observation.reader(kubeconfig, context)


def read_live_images(run, resolve_image=promotion_images.registry_image, open_reader=None):
    """Read the live Jaeger and HotROD references of both stacks with GET requests only."""
    resolved = {}

    def remember(repo, tag, **kwargs):
        # Keep the platform manifest too: a running Pod can report either digest.
        resolved[repo, tag] = source = resolve_image(repo, tag, **kwargs)
        return source

    with (open_reader or (lambda: cluster_reader(run)))() as get:
        observed = live_observation.snapshot(get, [], list(promotion_images.STACKS), resolve_image=remember)["images"]
        policies = {}
        for stack, ns in promotion_images.STACKS.items():
            policies[stack] = {}
            for name, workload in WORKLOADS.items():
                spec = get(f"/apis/apps/v1/namespaces/{ns}/deployments/{workload}")["spec"]["template"]["spec"]
                container, = [c for c in spec["containers"] if c["name"] == workload]
                policies[stack][name] = container.get("imagePullPolicy")
    for stack in observed.values():
        for name, image in stack.items():
            repo = promotion_images.REPOS[name]
            sources = [s for (r, _), s in resolved.items() if r == repo and s.get("digest") == image["digest"]]
            image["platformManifest"] = sources[0].get("platformManifest") if sources else None
    return observed, policies


def resolve_values(mode, root, head, run, live_images, env):
    """Return the application state values file, the image record, the compatibility entry, core main
    and the images each stack's workloads must run afterwards."""
    work = workdir(root)
    if mode == "digest":
        return digest_images(root, head)
    observed, policies = (live_images or read_live_images)(run)
    values, record, expected = live_image_values(observed, policies)
    path = work / LIVE_VALUES
    path.write_text(json.dumps(values, indent=2, sort_keys=True) + "\n")
    core = env.get("MAIN_SHA") if COMMIT.fullmatch(env.get("MAIN_SHA", "")) else None
    return path, record, NOT_REVALIDATED, core, expected


# ---------------------------------------------------------------- Helm state

def release_command(root, row, method, values, companions):
    """The Helmfile command that selects one release, without the flags of a write."""
    ns, name = row["id"].split("/")
    if row["kind"] == "companion":
        state, state_values = Path(root) / COMPANIONS, companions
    else:
        state, state_values = Path(root) / APPLICATIONS, values
    return ["helmfile", "-f", state, "--state-values-file", state_values, "-l", f"namespace={ns},name={name}",
            "--skip-deps", method]


def helmfile_command(root, row, method, values, companions):
    return release_command(root, row, method, values, companions) + flags(row["kind"])


def history(run, key):
    """The latest Helm revision of a release, or None only when Helm reports it not found."""
    ns, name = key.split("/")
    result = run(["helm", "history", name, "-n", ns, "--max", "1", "-o", "json"], check=False, capture=True)
    if result.returncode:
        if "release: not found" in (result.stderr or ""):
            return None
        # The log keeps Helm's own message; the record and the exception do not.
        print((result.stderr or "").strip()[-500:], file=sys.stderr, flush=True)
        raise Failed(f"helm history of {key} failed")
    entry, = json.loads(result.stdout)
    return {"revision": int(entry["revision"]), "status": entry["status"], "chart": entry.get("chart"),
            "appVersion": entry.get("app_version")}


def listings(run):
    return {ns: json.loads(run(["helm", *release_phases.list_args(ns)], capture=True).stdout or "[]")
            for ns in release_phases.NAMESPACES}


def listed_releases(found):
    return {ns + "/" + entry["name"]: entry for ns, entries in found.items() for entry in entries}


def check_listing_agrees(rows, found, before):
    """The named history is read after the listing. A disagreement means a write in between: stop."""
    listed = listed_releases(found)
    for row in rows:
        key = row["id"]
        if key in listed:
            named = before[key]
            require(named is not None and named["status"] == listed[key]["status"]
                    and named["revision"] == int(listed[key]["revision"]),
                    f"{key} changed between its listing and its history; another writer may be active")


def companion_preflight(run, namespace):
    """A first install may only take over existing allowlisted objects that carry the reviewed ownership.

    Helm would create a missing object, with a new UID and, for a Service, a new ClusterIP.
    """
    allowlist = yaml.safe_load(companion_ownership.ALLOWLIST.read_text())
    for kind, names in allowlist[namespace].items():
        for name in names:
            live = run(["kubectl", "-n", namespace, "get", KINDS[kind], name, "--ignore-not-found", "-o", "json"],
                       capture=True).stdout
            require(live.strip(), f"{namespace}/{kind}/{name} is missing: a first companion install only adopts existing objects")
            try:
                patch = companion_ownership.ownership_patch(namespace, kind, name, json.loads(live))
            except ValueError:
                raise Refused(f"{namespace}/{kind}/{name} has foreign or conflicting ownership") from None
            require(patch == [], f"{namespace}/{kind}/{name} lacks the reviewed demo-resources ownership; "
                    "apply the ownership patches first (docs/cutover.md)")


# Secrets an administrator creates outside Git and a release only references
# (docs/releases.md#opensearch-credentials). A Pod that names a missing one cannot start.
REQUIRED_SECRETS = {
    "opensearch/opensearch": (("opensearch-security-certs", ("root-ca.pem", "node.pem", "node-key.pem")),
                              ("opensearch-internal-users", ("internal_users.yml",)),
                              ("opensearch-operator-curl", ("curlrc",))),
    "opensearch/opensearch-dashboards": (("opensearch-dashboards-account", ("username", "password", "cookie")),
                                         ("opensearch-workspace-bootstrap-curl", ("curlrc",))),
    "jaeger/jaeger": (("jaeger-opensearch-credentials", ("password",)),),
}
KEY_NAMES = 'go-template={{range $key, $value := .data}}{{if $value}}{{$key}}{{"\\n"}}{{end}}{{end}}'


def required_secrets(run, rows):
    """Refuse while a referenced Secret, a key of it or the key's value is absent. Prints key names, never a value."""
    for row in rows:
        namespace = row["id"].split("/")[0]
        for name, keys in REQUIRED_SECRETS.get(row["id"], ()):
            found = run(["kubectl", "-n", namespace, "get", "secret", name, "--ignore-not-found", "-o", KEY_NAMES],
                        capture=True).stdout.split()
            absent = sorted(set(keys) - set(found))
            require(not absent, f"Secret {namespace}/{name} is missing or has no value for the key {', '.join(absent)}: "
                    "create it before deploying (docs/releases.md#opensearch-credentials)")


def unlisted_releases(rows, found, run):
    """Helm 4's default listing omits a release in the unknown state. Read every other release by name:
    {key: history entry} for the present ones, None for the absent ones."""
    listed = listed_releases(found)
    return {row["id"]: history(run, row["id"]) for row in rows if row["id"] not in listed}


def live_diff_gate(run, root, rows, values, companions):
    """Adoption changes ownership only. Refuse a live-mode apply that would change any release.

    The diff takes the apply's own selection and values. Its output, which can hold rendered
    values, stays out of the log: only the exit status counts.
    """
    for row in rows:
        command = release_command(root, row, "diff", values, companions)
        command += ["--concurrency", "1", "--reset-values", "--diff-args=--allow-unreleased=false",
                    "--suppress-secrets", "--detailed-exitcode"]
        code = run(command, check=False, capture=True, cwd=root).returncode
        if code:
            return {"gate": "live-diff", "release": row["id"], "result": "changes" if code == 2 else "error"}
    return None


def companion_drift_gate(run, root, namespace, open_reader):
    """Refuse a first companion install that would change anything but the ownership the preflight checked.

    The companion renders offline with the install's own chart and values, and live_drift.py
    classifies each object against the live one with GET requests only.
    """
    import live_drift  # Only this gate needs the drift report's rules.

    values = workdir(root) / f"companion-{namespace}.json"
    render = run(["helm", "template", release_phases.COMPANION, Path(root) / COMPANION_CHART, "--namespace", namespace,
                  "--values", values, "--kube-version", kube_version()], capture=True, env=offline_env()).stdout
    rendered = [(namespace + "/" + release_phases.COMPANION, obj) for obj in yaml.safe_load_all(render) if obj]
    require(rendered, f"The {namespace} companion renders no object")
    with open_reader() as get:
        items, live = live_drift.read_live(get, rendered)
    result = live_drift.compare(items, live)
    refused = [{"identity": entry["identity"], "class": entry["class"]} for entry in result["objects"]
               if entry["class"] in ("unexplained", "missing") or UNADOPTED in entry["reasons"]]
    if refused:
        return {"gate": "companion-drift", "release": namespace + "/" + release_phases.COMPANION, "objects": refused}
    return None


# ---------------------------------------------------------------- verification

def retry(check, attempts=HEALTH_ATTEMPTS, delay=HEALTH_DELAY, sleep=time.sleep):
    for attempt in range(1, attempts + 1):
        try:
            return check()
        except (ValueError, OSError) as error:
            if attempt == attempts:
                raise
            print(f"Health check attempt {attempt}/{attempts} failed ({type(error).__name__}); retrying", flush=True)
            sleep(delay)


class ProductionChecks:
    """The live checks of each stack. Each method raises on failure."""

    def __init__(self, root, run, health=stack_health.check, trace=verify_trace.verify,
                 binding=deploy.opensearch_data_binding, sleep=time.sleep, open_reader=None, clock=None):
        self.root, self.run, self.health, self.trace, self.binding, self.sleep = root, run, health, trace, binding, sleep
        self.open_reader = open_reader or (lambda: cluster_reader(run))
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.before = self.expected = None

    def prepare(self, stacks, images=None):
        # The OpenSearch data claim and its volume, read before the first write. images holds, per
        # stack, the Jaeger and HotROD images the workloads must run afterwards (None: not checked).
        self.expected = images
        if "otel" in stacks:
            self.before = self.binding()

    def running_images(self, stack):
        """Each ready Jaeger and HotROD workload runs the expected reference, and its Pods an expected digest."""
        if self.expected is None:
            return None
        ns, found = promotion_images.STACKS[stack], {}
        with self.open_reader() as get:
            for name, repo in promotion_images.REPOS.items():
                want = self.expected[stack][name]

                def source(r, tag, reference_digest=None, want=want, repo=repo):
                    if r != repo or tag != want["tag"] or reference_digest not in (None, want["digest"]):
                        raise Failed(f"The running {stack} {name} image differs from the expected one")
                    return {"sourceCommit": want["sourceCommit"], "digest": want["digest"],
                            "platformManifest": want["platformManifest"]}

                try:
                    seen = live_observation.live_image(get, source, ns, name)
                except ValueError:
                    # A Pod on another digest, a rollout in progress or another reference.
                    raise Failed(f"The running {stack} {name} image differs from the expected one") from None
                if seen["reference"] not in (want["reference"], want["reference"].removeprefix("docker.io/")):
                    raise Failed(f"The running {stack} {name} image differs from the expected one")
                found[name] = want["reference"]
        return found

    def rollouts(self, items):
        for ns, kind, name in items:
            self.run(["kubectl", "-n", ns, "rollout", "status", f"{kind}/{name}", "--timeout=5m"])
        return [f"{ns}/{kind}/{name}" for ns, kind, name in items]

    def certificates(self):
        """Every expected Certificate exists and is Ready. The scripts only log this; here it gates."""
        listed = {}
        for ns in CERTIFICATE_NAMESPACES:
            items = json.loads(self.run(["kubectl", "-n", ns, "get", "certificates.cert-manager.io", "-o", "json"],
                                        capture=True).stdout)["items"]
            listed.update({(ns, item["metadata"]["name"]): item for item in items})
        expected = expected_certificates(self.root)
        if not expected:
            raise Failed("No Certificate is expected for the OTel routes")
        for ns, name in expected:
            item = listed.get((ns, name))
            if item is None:
                raise Failed(f"Certificate {ns}/{name} is missing")
            ready = [c for c in item.get("status", {}).get("conditions", []) if c.get("type") == "Ready"]
            if not ready or ready[0].get("status") != "True":
                raise Failed(f"Certificate {ns}/{name} is not Ready")
        return [f"{ns}/{name}" for ns, name in expected]

    def fresh_health(self, stack, since):
        """The public checks, with a span and an SPM bucket newer than since (#160).

        A bucket from before the stack's last write proves nothing about that write. No bucket can
        lie wholly after since until stack_health.evidence_ready_at, so wait for it once instead of
        spending the retries on it. The wait is at most four minutes; the retries bound the rest.
        """
        wait = (stack_health.evidence_ready_at(since) - self.clock()).total_seconds()
        if wait > 0:
            print(f"Waiting {math.ceil(wait)} s for an SPM bucket newer than the {stack} changes", flush=True)
            self.sleep(wait)
        return retry(lambda: self.health(stack, since=since), sleep=self.sleep)

    def verify(self, stack, since=None):
        # The time the health evidence must be newer than: reconcile passes the one it recorded.
        since = since or self.clock()
        if stack == "oci":
            rolled = self.rollouts(OCI_ROLLOUTS)
            images = self.running_images(stack)
            return {"rollouts": rolled, "runningImages": images, "health": self.fresh_health("oci", since)}
        rolled = self.rollouts(OTEL_ROLLOUTS)
        images = self.running_images(stack)
        if self.before is None or self.binding() != self.before:
            raise Failed("The OpenSearch data claim or its bound volume changed during the run")
        versions = chart_versions(self.root)
        self.trace(versions["opensearch/opensearch"], versions["opensearch/opensearch-dashboards"])
        certificates = self.certificates()
        return {"rollouts": rolled, "runningImages": images, "openSearchDataBindingUnchanged": True, "freshTrace": "passed",
                "readyCertificates": certificates, "health": self.fresh_health("otel", since)}


# ---------------------------------------------------------------- guards and reconcile

def guards(env, root, run):
    event = env.get("GITHUB_EVENT_NAME", "")
    require(event in EVENTS, "The Helmfile engine runs only on a schedule or a manual dispatch")
    require(env.get("GITHUB_REF") == "refs/heads/main", "The Helmfile engine deploys main only")
    require(env.get("DEPLOY_ENGINE", "helmfile") == "helmfile", "DEPLOY_ENGINE does not select the Helmfile engine")
    check_helm_context(env)
    head = git_head(root, run)
    require(env.get("GITHUB_SHA") == head, "The checkout differs from the workflow revision")
    if event == "workflow_dispatch":
        expected = env.get("EXPECTED_CONFIG_SHA", "")
        require(COMMIT.fullmatch(expected) and expected == head,
                "A manual Helmfile run requires expected_config_sha equal to the workflow revision")
    operation = env.get("HELMFILE_OPERATION") or "apply"
    namespace = env.get("COMPANION_NAMESPACE") or "none"
    require(operation in OPERATIONS, f"Unknown Helmfile operation {operation!r}")
    if operation == "apply":
        require(namespace == "none", "companion_namespace applies only to install-companion")
    else:
        require(event == "workflow_dispatch", "Only a manual dispatch installs a companion release")
        require(namespace in release_phases.NAMESPACES, "install-companion needs one companion_namespace")
    mode = image_mode(root)
    if mode == "live":
        refuse_live_inputs(env)
    return event, operation, namespace, mode, head


def error_entry(stage, error):
    """What the record says about a failure: where, which type, and a fixed message."""
    if isinstance(error, (Refused, Failed)) or stage["operation"] == "gate":
        # Our own refusals and release_phases' state refusals name reviewed identifiers only.
        message = str(error)
    else:
        message = FAILURES.get(stage["operation"], "The run failed")
    return {"operation": stage["operation"], "release": stage.get("release"), "stack": stage.get("stack"),
            "type": type(error).__name__, "message": message}


def reconcile(env, *, root=ROOT, run=run_command, checks=None, live_images=None,
              verify_charts=verify_locked_charts, sleep=time.sleep, open_reader=None, companion_gate=None, clock=None):
    """Reconcile the selected releases and record the run. Returns the record; raises on failure."""
    root = Path(root)
    record_path = root / RECORD
    record_path.unlink(missing_ok=True)
    record = {"engine": "helmfile", "event": env.get("GITHUB_EVENT_NAME"), "run": env.get("GITHUB_RUN_ID"),
              "outcome": "refused", "releases": [], "verifiedStacks": [], "checks": {}, "fingerprints": [],
              "generatorRestarts": [], "evidenceSince": {}}
    clock = clock or (lambda: datetime.now(timezone.utc))
    stage = {"operation": "guards", "release": None, "stack": None}
    wrote = []
    try:
        event, operation, namespace, mode, head = guards(env, root, run)
        record.update(operation=operation, companionNamespace=None if namespace == "none" else namespace,
                      imageMode=mode, configCommit=head, tools=tool_versions())
        stage["operation"] = "charts"
        record["charts"] = verify_charts(root)
        rows = release_rows(root)
        install = frozenset()
        if operation == "install-companion":
            install = frozenset({namespace + "/" + release_phases.COMPANION})
            rows = [row for row in rows if row["id"] in install]
        work = workdir(root)
        companions = companion_values.source_values(root)
        (work / COMPANION_VALUES).write_text(json.dumps(companions, indent=2, sort_keys=True) + "\n")
        for ns, values in companions["companions"].items():
            (work / f"companion-{ns}.json").write_text(json.dumps(values, indent=2, sort_keys=True) + "\n")

        # Reads only from here until release_phases.run.
        stage["operation"] = "images"
        values = expected = None
        open_reader = open_reader or (lambda: cluster_reader(run))
        if operation == "apply":
            if mode == "digest" and (work / GATE).is_file():
                # The images step rejected the candidate: keep what it recorded about it.
                record["imageGate"] = json.loads((work / GATE).read_text())
            values, image_record, compatibility, core, expected = resolve_values(mode, root, head, run, live_images, env)
            record.update(coreMain=core, images=image_record, compatibility=compatibility)
        else:
            # A companion install renders no application release, so it needs no image values.
            record.update(coreMain=env.get("MAIN_SHA") if COMMIT.fullmatch(env.get("MAIN_SHA", "")) else None,
                          images=None, compatibility=NOT_USED)
        stage["operation"] = "read"
        if operation == "apply":
            state = run(["kubectl", "-n", "default", "get", "configmap", deploy.STATE, "--ignore-not-found",
                         "-o", "json"], capture=True).stdout
            require(state.strip(), f"The Helmfile engine requires the existing {deploy.STATE} ConfigMap")
            required_secrets(run, rows)
        found = listings(run)
        if operation == "install-companion":
            pending = sorted(key for key, entry in listed_releases(found).items() if entry["status"].startswith("pending"))
            require(not pending, "A companion is installed only while no release is pending: " + ", ".join(pending))
            # The listing omits a release in the unknown state; an absent companion is expected.
            unlisted = unlisted_releases(release_rows(root), found, run)
            hidden = sorted(key for key, entry in unlisted.items() if entry is not None and entry["status"] != "deployed")
            require(not hidden, "A companion is installed only while every present release is deployed: "
                    + ", ".join(f"{key} is {unlisted[key]['status']}" for key in hidden))
            companion_preflight(run, namespace)
        before = {row["id"]: history(run, row["id"]) for row in rows}
        check_listing_agrees(rows, found, before)
        statuses = release_phases.selected_statuses(
            rows, found, lambda key: before[key]["status"] if before[key] else None)
        # Adoption is a no-op apart from the ownership metadata. Prove it before the first write,
        # once release_phases.run would accept every state; it refuses the others itself.
        if all(statuses[row["id"]] in release_phases.METHODS or row["id"] in install for row in rows):
            stage["operation"] = "adoption"
            gate = None
            if operation == "install-companion":
                gate = (companion_gate or companion_drift_gate)(run, root, namespace, open_reader)
            elif mode == "live":
                gate = live_diff_gate(run, root, rows, values, work / COMPANION_VALUES)
            if gate:
                record["adoptionGate"] = gate
                raise Refused(f"Adoption would change {gate['release']} beyond its ownership metadata ({gate['gate']})")
            stage["operation"] = "read"
        entries = {}
        for row in rows:
            prior = before[row["id"]] or {}
            entries[row["id"]] = {"id": row["id"], "statusBefore": statuses[row["id"]],
                                  "revisionBefore": prior.get("revision"), "chartBefore": prior.get("chart"),
                                  "method": None, "revisionAfter": None, "statusAfter": None, "changed": False}
            record["releases"].append(entries[row["id"]])
        checks = checks or ProductionChecks(root, run, sleep=sleep, clock=clock)
        checks.prepare({release_phases.stack_of(row["id"]) for row in rows} | {"oci"}, images=expected)
        # Adoption must not change a pod template: the generator restart is for applies in digest
        # mode only, the routine deployments after adoption (parity with the scripts until #2).
        restart = operation == "apply" and mode == "digest"

        def reconcile_one(row, method):
            entry = entries[row["id"]]
            entry["method"] = method
            stage.update(operation="reconcile", release=row["id"], stack=None)
            wrote.append(row["id"])
            print(f"::group::{method} {row['id']}", flush=True)
            after = {}
            try:
                if method == "install":
                    ns = row["id"].split("/")[0]
                    run(["helm", *release_phases.install_args(ns, root / COMPANION_CHART, work / f"companion-{ns}.json")],
                        cwd=root)
                else:
                    run(helmfile_command(root, row, method, values, work / COMPANION_VALUES), cwd=root)
            finally:
                # A failed read here must neither hide the original error nor leave the group open.
                try:
                    after = history(run, row["id"]) or {}
                except Exception as error:  # noqa: BLE001
                    print(f"::warning::Could not read the history of {row['id']} ({type(error).__name__})", flush=True)
                # Without a revision after, whether the release changed is unknown, never assumed.
                known = after.get("revision") is not None
                entry.update(revisionAfter=after.get("revision"), statusAfter=after.get("status"),
                             changed=after["revision"] != entry["revisionBefore"] if known else None)
                print("::endgroup::", flush=True)
            if after.get("status") != "deployed":
                raise Failed(f"{row['id']} is {after.get('status') or 'unreadable'} after {method}, not deployed")

        def verify_stack(stack):
            print(f"::group::Verify {stack}", flush=True)
            try:
                if restart:
                    # Before the checks, so they exercise the restarted generator.
                    stage.update(operation="restart", release=None, stack=stack)
                    ns = GENERATOR[stack]
                    run(["kubectl", "-n", ns, "rollout", "restart", "deployment/trace-generator"])
                    run(["kubectl", "-n", ns, "rollout", "status", "deployment/trace-generator", "--timeout=5m"])
                    record["generatorRestarts"].append(stack)
                stage.update(operation="verify", release=None, stack=stack)
                # Every write to the stack, and its generator restart, happened before this. Recorded
                # before the checks start, so a failed verification keeps the bound it failed against.
                since = clock()
                record["evidenceSince"][stack] = since.isoformat()
                record["checks"][stack] = checks.verify(stack, since)
                record["verifiedStacks"].append(stack)
                if operation == "apply":
                    # Keep the script engine's records current, one key at a time as deploy.py writes them.
                    stage.update(operation="fingerprints", release=None, stack=stack)
                    for name, (target, _, _) in deploy.COMPONENTS.items():
                        if target == stack:
                            patch = json.dumps({"data": {name: deploy.fingerprint(name, root)}})
                            run(["kubectl", "-n", "default", "patch", "configmap", deploy.STATE, "--type=merge", "-p", patch])
                            record["fingerprints"].append(name)
                return True
            finally:
                print("::endgroup::", flush=True)

        stage.update(operation="gate", release=None, stack=None)
        release_phases.run(rows, statuses, reconcile_one, verify_stack, install=install)
        record["outcome"] = "succeeded"
        return record
    except BaseException as error:
        record["outcome"] = "failed" if wrote else "refused"
        record["error"] = error_entry(stage, error)
        raise
    finally:
        record_path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
        if env.get("GITHUB_STEP_SUMMARY"):
            with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as output:
                output.write(summary(record))


def summary(record):
    lines = ["## Helmfile deployment", "",
             f"- Outcome: **{record['outcome']}**",
             f"- Event: {record.get('event')}; operation: {record.get('operation')}; image mode: {record.get('imageMode')}",
             f"- Configuration commit: {record.get('configCommit')}; upstream Jaeger main: {record.get('coreMain')}",
             f"- Verified stacks: {', '.join(record['verifiedStacks']) or 'none'}"]
    bounds = record.get("evidenceSince")
    if bounds:
        lines.append("- Health evidence newer than: " + ", ".join(f"{stack} {at}" for stack, at in bounds.items()))
    compatibility = record.get("compatibility")
    if isinstance(compatibility, dict):
        compatibility = f"passed for selection {compatibility.get('selectionSHA256')}"
    lines.append(f"- Compatibility: {compatibility}")
    error = record.get("error")
    if error:
        where = error["release"] or error["stack"] or "run"
        lines.append(f"- Error: {error['operation']} ({where}), {error['type']}: {error['message']}")
    gate = record.get("adoptionGate")
    if gate:
        objects = ", ".join(f"{o['identity']} ({o['class']})" for o in gate.get("objects", []))
        lines.append(f"- Adoption gate {gate['gate']} refused {gate['release']}"
                     + (f": {gate['result']}" if gate.get("result") else "") + (f": {objects}" if objects else ""))
    image_gate = record.get("imageGate")
    if image_gate:
        candidate = "; ".join(f"{name} {image['reference']}" for name, image in image_gate["images"].items())
        lines.append(f"- Image gate rejected stack {image_gate.get('rejectedStack') or 'unknown'} "
                     f"({image_gate['type']}): {candidate}")
    if record["releases"]:
        lines += ["", "| Release | Status before | Revision before | Method | Revision after | Changed |",
                  "| --- | --- | --- | --- | --- | --- |"]

        def after(r):
            if not r["method"]:
                return "-", "no"
            changed = {True: "yes", False: "no", None: "unknown"}[r["changed"]]
            return ("unknown" if r["revisionAfter"] is None else r["revisionAfter"]), changed

        lines += [f"| {r['id']} | {r['statusBefore']} | {r['revisionBefore']} | {r['method'] or 'not run'} | "
                  f"{after(r)[0]} | {after(r)[1]} |" for r in record["releases"]]
    if record.get("images"):
        lines += ["", "| Stack | Image | Reference | Source commit | Digest |", "| --- | --- | --- | --- | --- |"]
        lines += [f"| {stack} | {name} | {image['reference']} | {image['sourceCommit']} | {image['digest']} |"
                  for stack, entries in record["images"].items() for name, image in entries.items()]
    return "\n".join(lines) + "\n\nThe full record is the deploy-record artifact of this run.\n"


# ---------------------------------------------------------------- diff

def diff(env, root=ROOT, run=run_command, live_images=None, verify_charts=verify_locked_charts):
    """Read-only: report which releases Helmfile would change. Returns the per-release result."""
    root = Path(root)
    check_helm_context(env)
    # The same freshness and archive checks as reconcile: a diff of a stale state answers nothing.
    verify_charts(root)
    mode = image_mode(root)
    head = git_head(root, run)
    values = resolve_values(mode, root, head, run, live_images, env)[0]
    work = workdir(root)
    (work / COMPANION_VALUES).write_text(json.dumps(companion_values.source_values(root), indent=2, sort_keys=True))
    results = {}
    for row in release_rows(root):
        command = release_command(root, row, "diff", values, work / COMPANION_VALUES)
        command += ["--concurrency", "1", "--reset-values", "--diff-args=--allow-unreleased=false",
                    "--suppress-secrets", "--detailed-exitcode", "--context", "3"]
        code = run(command, check=False, cwd=root).returncode
        results[row["id"]] = {0: "no changes", 2: "changes"}.get(code, "error")
    for key, result in results.items():
        print(f"{key}: {result}")
    return results


# ---------------------------------------------------------------- entry point

def pinned_tools():
    plugins = os.environ.get("HELM_PLUGINS")
    if not plugins:
        return False
    tools = Path(plugins).parent / "bin"
    return all(shutil.which(name) == str(tools / name) for name in ("helm", "helmfile"))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("prepare", "images", "diff", "reconcile"))
    args = parser.parse_args(argv)
    if not pinned_tools():
        if os.environ.get(REEXEC):
            parser.exit(1, "error: the pinned Helm and Helmfile are not first on PATH\n")
        os.execve(sys.executable, [sys.executable, str(HELMFILE_TOOLS), "run", "--", sys.executable,
                                   str(Path(__file__).resolve()), *argv], dict(os.environ, **{REEXEC: "1"}))
    env = dict(os.environ)
    try:
        if args.command == "prepare":
            prepare()
        elif args.command == "images":
            images(env)
        elif args.command == "diff":
            return 1 if "error" in diff(env).values() else 0
        else:
            reconcile(env)
    except (Refused, Failed) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except Exception as error:  # noqa: BLE001
        # Like live_observation: no traceback and no exception data, which can hold command lines,
        # endpoints or command output. Commands print their own diagnostics above.
        print(f"error: {args.command} failed ({type(error).__name__}); see the log above and deploy-record.json",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
