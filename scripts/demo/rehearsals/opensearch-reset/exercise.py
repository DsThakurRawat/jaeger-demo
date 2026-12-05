#!/usr/bin/env python3
# Copyright (c) 2026 The Jaeger Authors.
# SPDX-License-Identifier: Apache-2.0

"""Rehearse enabling the OpenSearch security plugin, and the trace reset, on disposable Kubernetes.

Installs the pinned OpenSearch chart as production runs it before this change,
with the security plugin disabled, and writes indices to its data volume. It
then creates the credentials with opensearch_security.py bootstrap and upgrades
the same release in place with the hosted demo's committed values: the plugin
starts from the committed policy, the data and the volume claim stay. It checks
what each account may do on the REST port, that a visitor of Dashboards without
a login can read the workspace and the spans and can write nothing, that the
reviewed policy can be applied again through the REST API, and that replacing a
password takes effect at once.

It then binds a rehearsal user to the committed deployer roles and runs the reset
as that user: the access check, a listing, the refusals and the deletion. A
stand-in Deployment takes the Jaeger restart. No Jaeger runs here, so the reset's
last step, the fresh trace through Jaeger, is expected to fail; production proves it.
"""

import argparse
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import chart_archives
import deployer_access
import opensearch_reset as reset
import opensearch_security as security

ROOT = Path(__file__).resolve().parents[4]
SCRIPTS = ROOT / "scripts/demo"
USER = "ocid1.user.oc1..aaaarehearsalmanual"
TRACES = ["jaeger-main-jaeger-dependencies-2026-01-01", "jaeger-main-jaeger-sampling-2026-01-01",
          "jaeger-main-jaeger-service-2026-01-01", "jaeger-main-jaeger-span-2026-01-01",
          "jaeger-main-jaeger-span-2026-01-02"]
OTHERS = [".rehearsal-kept", "jaeger-archive-jaeger-span-2026-01-01", "jaeger-main-jaeger-span-2026-01-01-000001",
          "jaeger-main-jaeger-spans-2026-01-01", "unrelated-2026-01-01"]
TEMPLATE = "jaeger-main-jaeger-span"


def unsecured_values():
    """The OpenSearch values this change replaces: the committed ones with the security plugin disabled."""
    values = yaml.safe_load((ROOT / "examples/otel-demo/opensearch-values.yaml").read_text())
    for key in ("secretMounts", "extraVolumes", "extraVolumeMounts", "extraObjects"):
        del values[key]
    values["securityConfig"] = {"enabled": False}
    values["extraEnvs"] = [{"name": "DISABLE_INSTALL_DEMO_CONFIG", "value": "true"},
                           {"name": "DISABLE_SECURITY_PLUGIN", "value": "true"}]
    values["config"] = {"opensearch.yml": "cluster.name: opensearch-cluster\nnetwork.host: 0.0.0.0\n"
                                          "bootstrap.memory_lock: false\nplugins.security.disabled: true\n"}
    return values


def dashboards(helm, kubectl, temp):
    """Dashboards with the hosted demo's values: a visitor without a login reads and cannot write."""
    version = chart_archives.pin(ROOT, "OPENSEARCH_DASHBOARDS_CHART_VERSION")
    # The status API reports the application version, which a chart release need not share.
    application = security.chart_app_version("opensearch-dashboards", "OPENSEARCH_DASHBOARDS_CHART_VERSION")
    archive = subprocess.run([sys.executable, str(SCRIPTS / "chart_archives.py"), "pull", "opensearch-dashboards", version, temp],
                             text=True, check=True, capture_output=True).stdout.strip()
    subprocess.run(helm + ["install", "opensearch-dashboards", archive, "--namespace", reset.NAMESPACE,
                           "-f", str(ROOT / "examples/otel-demo/opensearch-dashboard-values.yaml"),
                           "--set", "resources.requests.cpu=100m", "--set", "resources.requests.memory=512Mi",
                           "--set", "resources.limits.memory=1Gi", "--wait", "--timeout", "10m"],
                   check=True, stdout=subprocess.DEVNULL)
    pod = subprocess.run(kubectl + ["-n", reset.NAMESPACE, "get", "pods", "-l", "app.kubernetes.io/name=opensearch-dashboards",
                                    "-o", "jsonpath={.items[0].metadata.name}"], text=True, check=True, capture_output=True).stdout
    base = "http://localhost:5601"
    jar = "/tmp/visitor.jar"

    def curl(*args):
        return subprocess.run(kubectl + ["-n", reset.NAMESPACE, "exec", pod, "-c", "dashboards", "--", "curl", "-s",
                                         "--max-time", "30", *args], text=True, check=True, capture_output=True).stdout

    def visit(method, path, body=None):
        """(status, body) of one request in the visitor's anonymous session."""
        args = ["-b", jar, "-c", jar, "-X", method, "-H", "osd-xsrf: true", "-w", "\n%{http_code}", base + path]
        if body is not None:
            args += ["-H", "Content-Type: application/json", "-d", json.dumps(body)]
        text, _, status = curl(*args).rpartition("\n")
        return status, text

    # The readiness probe and the public checks have no session.
    status = json.loads(curl(base + "/api/status"))
    assert status["version"]["number"] == application, status["version"]
    assert curl("-o", "/dev/null", "-w", "%{http_code}", base + "/api/workspaces/observability") == "401"
    # A browser without a session is signed in as the anonymous user.
    def land():
        return curl("-L", "--max-redirs", "8", "-b", jar, "-c", jar, "-o", "/dev/null", "-w", "%{http_code} %{url_effective}",
                    base + "/")

    assert land().startswith("200 "), "The anonymous sign-in did not complete"
    account = json.loads(visit("GET", "/api/v1/configuration/account")[1])
    assert account["data"]["user_name"] == "opendistro_security_anonymous", account

    # The sidecar creates the workspace and the index pattern as its own account.
    pattern = "/w/observability/api/saved_objects/index-pattern/jaeger-spans"
    for _ in range(40):
        if visit("GET", pattern)[0] == "200":
            break
        time.sleep(5)
    else:
        raise AssertionError("The workspace-bootstrap sidecar did not create the index pattern")
    # Once the workspace exists, the root lands in it. Before that it is the page for creating one.
    landed = land()
    assert landed.startswith("200 ") and "/w/observability/" in landed, landed
    before = visit("GET", pattern)[1]
    assert json.loads(visit("GET", "/api/workspaces/observability")[1])["result"]["name"] == "Observability"
    found = visit("POST", "/w/observability/internal/search/opensearch",
                  {"params": {"index": "jaeger-main-jaeger-span-*", "body": {"size": 1}}})
    assert found[0] == "200" and len(json.loads(found[1])["rawResponse"]["hits"]["hits"]) == 1, found
    ppl = visit("POST", "/w/observability/api/enhancements/search/ppl", {"query": {
        "query": "source = jaeger-main-jaeger-span-* | head 1", "language": "PPL", "format": "jdbc",
        "dataset": {"id": "jaeger-spans", "title": "jaeger-main-jaeger-span-*", "type": "INDEX_PATTERN"}}})
    assert ppl[0] == "200", ppl

    # Every write of the visitor is refused by OpenSearch, whichever Dashboards route carries it.
    probe = {"attributes": {"title": "visitor-*"}}
    renamed = {"attributes": {"name": "Visitor", "features": ["use-case-observability"]}, "settings": {}}
    forbidden = [("POST", "/api/saved_objects/index-pattern/visitor-probe", probe),
                 ("POST", "/w/observability/api/saved_objects/index-pattern/visitor-probe", probe),
                 ("POST", pattern + "?overwrite=true", probe), ("PUT", pattern, probe), ("DELETE", pattern, None),
                 ("POST", "/api/saved_objects/_bulk_create", [dict(probe, type="index-pattern", id="visitor-bulk")]),
                 ("POST", "/api/opensearch-dashboards/settings", {"changes": {"dateFormat": "YYYY"}}),
                 ("POST", "/api/shorten_url", {"url": "/app/home"})]
    for method, path, body in forbidden:
        answer = visit(method, path, body)
        assert answer[0] == "403" and "no permissions" in answer[1], (method, path, answer)
    # The workspace routes answer 200 and report the refusal in the body.
    for method, path in (("POST", "/api/workspaces"), ("PUT", "/api/workspaces/observability"),
                         ("DELETE", "/api/workspaces/observability")):
        answer = visit(method, path, None if method == "DELETE" else renamed)
        assert answer[0] == "200" and json.loads(answer[1])["success"] is False and "no permissions" in answer[1], (
            method, path, answer)
    assert visit("POST", "/api/console/proxy?path=_cat/indices&method=GET")[0] == "404"
    assert visit("GET", pattern)[1] == before
    assert json.loads(visit("GET", "/api/workspaces/observability")[1])["result"]["name"] == "Observability"


def exercise(cfg, context):
    kubectl = ["kubectl", "--kubeconfig", str(cfg), "--context", context]
    helm = ["helm", "--kubeconfig", str(cfg), "--kube-context", context]

    def kube(args, body=None):
        return subprocess.run(kubectl + args, input=body, text=True, check=True, capture_output=True).stdout.strip()

    view = json.loads(kube(["config", "view", "--minify", "-o", "json"]))
    if urlsplit(view["clusters"][0]["cluster"]["server"]).hostname != "127.0.0.1":
        raise ValueError("This rehearsal requires a disposable loopback API server")
    namespaces = set(kube(["get", "ns", "-o", "jsonpath={.items[*].metadata.name}"]).split())
    if namespaces & {"opensearch", "jaeger", "otel-demo"}:
        raise ValueError("Use a new fixture without the demo namespaces")
    # The committed roles span these namespaces; only two of them hold anything here.
    for namespace in ("opensearch", "jaeger", "otel-demo"):
        kube(["create", "namespace", namespace])

    def admin_run(_context, args, body=None):
        return subprocess.run(kubectl + args, input=body, text=True, check=True, capture_output=True).stdout

    def engine(method, path):
        """A read as the demo-operator, with the credentials file the operator scripts use."""
        command = kubectl + ["-n", reset.NAMESPACE, "exec", reset.POD, "-c", reset.CONTAINER, "--",
                             "curl", "-fsS", "--max-time", "60", "-K", reset.CREDENTIALS, "-X", method, reset.API + path]
        return json.loads(subprocess.run(command, text=True, check=True, capture_output=True).stdout)

    passwords = {}

    def send(user, method, path, body=None):
        """The HTTP status of one request as a named account, or without credentials for None."""
        target = kubectl + ["-n", reset.NAMESPACE, "exec", "-i", reset.POD, "-c", reset.CONTAINER, "--", "curl"]
        if user is None:
            command = target + ["-s", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "60", "-X", method,
                                reset.API + path]
            if body is not None:
                command += ["-H", "Content-Type: application/json", "-d", json.dumps(body)]
            return subprocess.run(command, text=True, check=True, capture_output=True).stdout.strip()
        if user not in passwords:
            account = next(a for a in security.ACCOUNTS if a.user == user)
            passwords[user] = security.stored_password(admin_run, context, account)
        # The request, password and body travel on standard input, as opensearch_security.py apply sends them.
        config = security.curl_config(user, passwords[user], method, path, body)
        return subprocess.run(target + ["-K", "-"], input=config, text=True, check=True, capture_output=True).stdout.strip()

    def indices():
        return sorted(row["index"] for row in engine("GET", "_cat/indices?format=json&h=index&expand_wildcards=all"))

    with tempfile.TemporaryDirectory() as temp:
        # The chart, values and object names of the hosted demo. Only size, storage class and memory differ.
        version = chart_archives.pin(ROOT, "OPENSEARCH_CHART_VERSION")
        archive = subprocess.run([sys.executable, str(SCRIPTS / "chart_archives.py"), "pull", "opensearch", version, temp],
                                 text=True, check=True, capture_output=True).stdout.strip()
        sizing = ["--set", "persistence.storageClass=standard", "--set", "persistence.size=1Gi",
                  "--set-string", "opensearchJavaOpts=-Xms512m -Xmx512m",
                  "--set", "resources.requests.cpu=100m", "--set", "resources.requests.memory=1Gi",
                  "--set", "resources.limits.memory=2Gi", "--set", "sysctlInit.enabled=true",
                  "--wait", "--timeout", "10m"]

        def answering(read):
            for _ in range(60):
                try:
                    if read("_cluster/health").get("number_of_nodes") == 1:
                        return
                except subprocess.CalledProcessError:
                    pass
                time.sleep(5)
            raise AssertionError("OpenSearch did not answer")

        def plain(method, path, body=None):
            """A request without credentials, as every client sent before the security plugin was enabled."""
            command = kubectl + ["-n", reset.NAMESPACE, "exec", reset.POD, "-c", reset.CONTAINER, "--",
                                 "curl", "-fsS", "--max-time", "60", "-X", method, reset.API + path]
            if body is not None:
                command += ["-H", "Content-Type: application/json", "-d", json.dumps(body)]
            return json.loads(subprocess.run(command, text=True, check=True, capture_output=True).stdout)

        def claim():
            found = json.loads(kube(["-n", reset.NAMESPACE, "get", "pvc", "-o", "json"]))["items"]
            assert len(found) == 1, found
            return found[0]["metadata"]["uid"], found[0]["spec"]["volumeName"]

        # The cluster as production holds it before this change: the security plugin disabled, with
        # what Jaeger created and what it and other components must keep on its data volume.
        before = Path(temp) / "unsecured-values.yaml"
        before.write_text(yaml.safe_dump(unsecured_values()))
        subprocess.run(helm + ["install", "opensearch", archive, "--namespace", reset.NAMESPACE, "-f", str(before)] + sizing,
                       check=True, stdout=subprocess.DEVNULL)
        kube(["-n", reset.NAMESPACE, "rollout", "status", "statefulset/" + reset.STATEFULSET, "--timeout=5m"])
        answering(lambda path: plain("GET", path))
        small = {"settings": {"number_of_shards": 1, "number_of_replicas": 0}}
        plain("PUT", "_index_template/" + TEMPLATE, {"index_patterns": [TEMPLATE + "-*"], "template": small})
        for name in TRACES + OTHERS:
            plain("PUT", name, small)
        span = {"traceID": "1", "operationName": "rehearsal", "startTimeMillis": 1767225600000}
        plain("POST", TRACES[3] + "/_doc?refresh=true", span)
        unsecured = {row["index"] for row in plain("GET", "_cat/indices?format=json&h=index&expand_wildcards=all")}
        assert set(TRACES + OTHERS) <= unsecured and ".opendistro_security" not in unsecured, unsecured
        bound = claim()

        # The credentials an administrator creates before the first secured start. A second run keeps
        # them. The running StatefulSet names the image whose tool hashes the passwords.
        first = security.bootstrap(context, run=admin_run)
        assert set(first.values()) == {"created"}, first
        assert set(security.bootstrap(context, run=admin_run).values()) == {"kept"}
        assert set(security.states(admin_run, context).values()) == {"present"}

        # The change itself: the same release upgraded in place with the committed values. The plugin
        # creates its index from the reviewed policy and leaves the data, and the claim keeps its volume.
        subprocess.run(helm + ["upgrade", "opensearch", archive, "--namespace", reset.NAMESPACE,
                               "-f", str(ROOT / "examples/otel-demo/opensearch-values.yaml")] + sizing,
                       check=True, stdout=subprocess.DEVNULL)
        kube(["-n", reset.NAMESPACE, "rollout", "status", "statefulset/" + reset.STATEFULSET, "--timeout=5m"])
        answering(lambda path: engine("GET", path))
        assert claim() == bound, "The upgrade replaced the data claim or its volume"
        secured = set(indices())
        assert unsecured <= secured and ".opendistro_security" in secured, secured - unsecured
        counts = {row["index"]: row["docs.count"] for row in engine("GET", "_cat/indices?format=json&h=index,docs.count")}
        assert counts[TRACES[3]] == "1", counts
        # A request without credentials worked a moment ago and is now the read-only anonymous user.
        try:
            plain("PUT", "unsecured-leftover", small)
            raise AssertionError("An unauthenticated write succeeded after the upgrade")
        except subprocess.CalledProcessError:
            pass

        # Jaeger's own account creates templates, indices and documents in its families.
        assert send("jaeger", "PUT", "_index_template/" + TEMPLATE + "-next",
                    {"index_patterns": [TEMPLATE + "-next-*"], "priority": 10, "template": small}) == "200"
        assert send("jaeger", "PUT", "_template/" + TEMPLATE + "-legacy",
                    {"index_patterns": [TEMPLATE + "-legacy-*"], "settings": small["settings"]}) == "200"
        assert send("jaeger", "PUT", TEMPLATE + "-2026-01-05", small) == "200"
        assert send("jaeger", "POST", TRACES[3] + "/_doc?refresh=true", span) == "201"
        for path in ("_index_template/" + TEMPLATE + "-next", "_template/" + TEMPLATE + "-legacy"):
            assert send("jaeger", "DELETE", path) == "403", path
            assert send("security-admin", "DELETE", path) == "200", path
        assert send("jaeger", "DELETE", TEMPLATE + "-2026-01-05") == "200"

        # What each account may do on the REST port. A request without credentials is the anonymous
        # user every visitor of the public Dashboards is: it reads the trace indices and writes nothing.
        search = TEMPLATE + "-*/_search"
        everything = {"query": {"match_all": {}}}
        template = {"index_patterns": ["anonymous-*"], "template": small}
        refused = [(None, "GET", "", None), (None, "GET", "_cat/indices", None), (None, "PUT", "anonymous-index", None),
                   (None, "PUT", TRACES[3] + "/_doc/2", span), (None, "DELETE", TRACES[3], None),
                   (None, "DELETE", ".rehearsal-kept", None), (None, "POST", TRACES[3] + "/_delete_by_query", everything),
                   (None, "PUT", "_index_template/anonymous", template),
                   (None, "GET", "_plugins/_security/api/internalusers", None),
                   ("jaeger", "PUT", "unrelated-2026-01-01/_doc/1", span), ("jaeger", "DELETE", "unrelated-2026-01-01", None),
                   ("jaeger", "GET", "_plugins/_security/api/internalusers", None),
                   ("demo-operator", "PUT", "operator-index", None), ("demo-operator", "PUT", TRACES[3] + "/_doc/3", span),
                   ("demo-operator", "DELETE", "jaeger-archive-jaeger-span-2026-01-01", None),
                   ("demo-operator", "DELETE", "unrelated-2026-01-01", None),
                   # Names the reset must keep: a rollover index and a lookalike of the span family.
                   ("demo-operator", "DELETE", "jaeger-main-jaeger-span-2026-01-01-000001", None),
                   ("demo-operator", "DELETE", "jaeger-main-jaeger-spans-2026-01-01", None),
                   ("demo-operator", "DELETE", "jaeger-main-jaeger-*", None),
                   ("workspace-bootstrap", "DELETE", TRACES[3], None),
                   ("workspace-bootstrap", "PUT", TRACES[3] + "/_doc/4", span)]
        for user, method, path, body in refused:
            assert send(user, method, path, body) == "403", (user, method, path)
        assert send(None, "POST", search, {"size": 1}) == "200"
        assert send("jaeger", "POST", search, {"size": 1}) == "200"
        assert send("workspace-bootstrap", "POST", search, {"size": 1}) == "200"
        assert send("jaeger", "GET", "") == "200"
        wrong = subprocess.run(kubectl + ["-n", reset.NAMESPACE, "exec", reset.POD, "-c", reset.CONTAINER, "--", "curl", "-s",
                                          "-o", "/dev/null", "-w", "%{http_code}", "-u", "jaeger:not-the-password",
                                          reset.API], text=True, check=True, capture_output=True).stdout
        assert wrong == "401", wrong

        # The reviewed policy applies again through the REST API, as an administrator applies a later edit.
        applied = security.apply(context, run=admin_run)
        assert {name for collection, name, _ in applied if collection == "roles"} == {
            "demo_public_read", "jaeger_storage", "workspace_bootstrap", "demo_operator"}, applied
        assert send(None, "PUT", "anonymous-index") == "403" and send(None, "POST", search, {"size": 1}) == "200"

        dashboards(helm, kubectl, temp)

        # Replacing a password changes the running cluster, the account's Secret and the internal users
        # file together. The old password stops working, also for the Dashboards server's account.
        for user in ("jaeger", "kibanaserver"):
            old = passwords.setdefault(user, security.stored_password(
                admin_run, context, next(a for a in security.ACCOUNTS if a.user == user)))
            hash_before = yaml.safe_load(base64.b64decode(kube(
                ["-n", reset.NAMESPACE, "get", "secret", "opensearch-internal-users", "-o",
                 "jsonpath={.data.internal_users\\.yml}"])))[user]["hash"]
            assert security.rotate(context, user, run=admin_run)
            del passwords[user]
            assert send(user, "GET", "") == "200", user
            assert passwords[user] != old
            stale = security.curl_config(user, old, "GET", "", None)
            answer = subprocess.run(kubectl + ["-n", reset.NAMESPACE, "exec", "-i", reset.POD, "-c", reset.CONTAINER, "--",
                                               "curl", "-K", "-"], input=stale, text=True, check=True, capture_output=True)
            assert answer.stdout.strip() == "401", (user, answer.stdout)
            hash_after = yaml.safe_load(base64.b64decode(kube(
                ["-n", reset.NAMESPACE, "get", "secret", "opensearch-internal-users", "-o",
                 "jsonpath={.data.internal_users\\.yml}"])))[user]["hash"]
            assert hash_after != hash_before, user
        # The engine keeps indices of its own, and may add more while this runs.
        seeded = set(indices())
        assert set(TRACES + OTHERS) <= seeded, seeded
        kept = seeded - set(TRACES)

        # A stand-in for the Jaeger Deployment that the reset restarts.
        stub = {"apiVersion": "apps/v1", "kind": "Deployment",
                "metadata": {"name": reset.JAEGER_DEPLOYMENT, "namespace": reset.JAEGER_NAMESPACE},
                "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "jaeger-stand-in"}},
                         "template": {"metadata": {"labels": {"app": "jaeger-stand-in"}},
                                      "spec": {"terminationGracePeriodSeconds": 0, "containers": [{
                                          "name": "jaeger", "image": "docker.io/busybox:latest",
                                          "command": ["sleep", "3600"]}]}}}}
        workload = "deployment/" + reset.JAEGER_DEPLOYMENT
        kube(["apply", "-f", "-"], json.dumps(stub))
        kube(["-n", reset.JAEGER_NAMESPACE, "rollout", "status", workload, "--timeout=5m"])
        restarted = "{.spec.template.metadata.annotations.kubectl\\.kubernetes\\.io/restartedAt}"
        assert kube(["-n", reset.JAEGER_NAMESPACE, "get", workload, "-o", "jsonpath=" + restarted]) == ""

        # The committed roles, bound to a rehearsal user. Everything below runs as that user.
        kube(["apply", "-f", str(deployer_access.ROLES)])
        kube(["apply", "-f", "-"], json.dumps(deployer_access.bindings(USER)))
        config = yaml.safe_load(Path(cfg).read_text())
        config["current-context"] = context
        for user in config["users"]:
            user["user"]["as"] = USER
        manual = Path(temp) / "manual.yaml"
        manual.write_text(yaml.safe_dump(config))
        manual.chmod(0o600)

        def as_manual(script, argv, event="workflow_dispatch"):
            env = dict(os.environ, KUBECONFIG=str(manual), GITHUB_EVENT_NAME=event, GITHUB_REF="refs/heads/main")
            env.pop("GITHUB_STEP_SUMMARY", None)
            return subprocess.run([sys.executable, str(SCRIPTS / script)] + argv, env=env, text=True, capture_output=True)

        who = subprocess.run(["kubectl", "auth", "whoami", "-o", "jsonpath={.status.userInfo.username}"],
                             env=dict(os.environ, KUBECONFIG=str(manual)), text=True, check=True, capture_output=True)
        assert who.stdout.strip() == USER, who.stdout
        access = as_manual("deployer_access.py", ["check", "--self", "--identity", "manual"])
        assert access.returncode == 0 and "manual: 0 difference(s)" in access.stdout, access.stdout + access.stderr

        listed = as_manual("opensearch_reset.py", ["list"])
        assert listed.returncode == 0, listed.stderr
        assert all(name in listed.stdout.splitlines() for name in TRACES), listed.stdout
        assert not any(name in listed.stdout.splitlines() for name in OTHERS), listed.stdout

        accepted = ["reset", "--acknowledge", reset.ACKNOWLEDGMENT]
        refusals = [(["reset"], "workflow_dispatch"), (["reset", "--acknowledge", "yes"], "workflow_dispatch"),
                    (["reset", "--acknowledge", reset.ACKNOWLEDGMENT.lower()], "workflow_dispatch"),
                    (accepted, "schedule"), (accepted, "push")]
        for argv, event in refusals:
            refused = as_manual("opensearch_reset.py", argv, event)
            assert refused.returncode == 2 and "Refused, nothing was deleted" in refused.stderr, (argv, event, refused.stderr)
        assert seeded <= set(indices()), "A listing or a refused request removed an index"
        assert kube(["-n", reset.JAEGER_NAMESPACE, "get", workload, "-o", "jsonpath=" + restarted]) == ""

        # The reset itself. It deletes and restarts, then fails only where it needs a real Jaeger.
        result = as_manual("opensearch_reset.py", accepted)
        assert result.returncode == 1, result.stdout + result.stderr
        assert "Fresh deployment trace could not be written and retrieved" in result.stderr, result.stderr
        for name in TRACES:
            assert "Deleted " + name in result.stdout.splitlines(), result.stdout
        remaining = set(indices())
        assert not remaining & set(TRACES) and kept <= remaining, remaining
        assert [row["name"] for row in engine("GET", "_cat/templates/jaeger*?format=json&h=name")] == [TEMPLATE]
        assert kube(["-n", reset.JAEGER_NAMESPACE, "get", workload, "-o", "jsonpath=" + restarted]) != ""
        kube(["-n", reset.JAEGER_NAMESPACE, "rollout", "status", workload, "--timeout=5m"])

        # The surviving template shapes the next index that ingestion creates.
        renewed = TEMPLATE + "-2026-01-03"
        assert send("jaeger", "POST", renewed + "/_doc?refresh=true", {"traceID": "1"}) == "201"
        settings = engine("GET", renewed + "/_settings")[renewed]["settings"]["index"]
        assert settings["number_of_replicas"] == "0", settings

        # A second run finds only what was written since, and the role still cannot touch storage.
        again = as_manual("opensearch_reset.py", ["list"])
        assert again.returncode == 0 and renewed in again.stdout.splitlines(), again.stdout + again.stderr
        for verb, resource in (("delete", "persistentvolumeclaims"), ("delete", "pods"), ("create", "pods")):
            answer = subprocess.run(["kubectl", "-n", reset.NAMESPACE, "auth", "can-i", verb, resource],
                                    env=dict(os.environ, KUBECONFIG=str(manual)), text=True, capture_output=True)
            assert answer.stdout.strip() == "no", (verb, resource, answer.stdout)

    print(json.dumps({"chart": "opensearch-" + version, "accessCheckDifferences": 0, "refusedRequests": len(refusals),
                      "deletedTraceIndices": len(TRACES), "keptIndices": len(kept),
                      "templateKept": True, "jaegerStandInRestarted": True, "freshTraceCheck": "not rehearsed"}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--kubeconfig", required=True, type=Path)
    parser.add_argument("--context", required=True, choices=("kind-jaeger-demo-reset-fixture",))
    args = parser.parse_args()
    if not __debug__:
        parser.error("Rehearsal assertions must be enabled")
    exercise(args.kubeconfig.resolve(), args.context)
