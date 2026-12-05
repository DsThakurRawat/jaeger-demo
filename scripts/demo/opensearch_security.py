#!/usr/bin/env python3
# Copyright (c) 2026 The Jaeger Authors.
# SPDX-License-Identifier: Apache-2.0

"""Create and apply what the OpenSearch security plugin needs, outside Git and outside the Helm releases.

An administrator runs `bootstrap` once, before the first deployment that references a Secret
below (docs/releases.md#opensearch-credentials). It creates each absent Secret: a random
password per account, the internal users file with their hashes, and the transport
certificates. A Secret that exists is kept, so a second run changes nothing.

`status` reports which Secrets exist. `apply` sends the reviewed roles and role mappings of
examples/otel-demo/opensearch-values.yaml to a running cluster, which loads those files by
itself only on its first secured start (docs/releases.md#changing-the-security-policy).
`rotate --user <name>` replaces one account's password in the running cluster, in its Secret
and in the internal users file (docs/releases.md#replacing-the-credentials). `requirements`
checks what `bootstrap` needs on this machine and touches no cluster.

No value is printed, passed on a command line or left in a file: every Secret and every
request body goes to kubectl on standard input, and the output names Secrets, keys, roles and
HTTP status codes only.
"""

import argparse
import base64
from collections import namedtuple
import json
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

import yaml

import chart_archives

ROOT = Path(__file__).resolve().parents[2]
VALUES = ROOT / "examples/otel-demo/opensearch-values.yaml"
NAMESPACE = "opensearch"
STATEFULSET = "opensearch-cluster-single"
POD = STATEFULSET + "-0"
CONTAINER = "opensearch"
API = "http://localhost:9200/"
IMAGE = "docker.io/opensearchproject/opensearch"

# One row per OpenSearch internal user: the Secret that holds its password, the form its reader
# needs, and who that reader is. "curlrc" is a curl configuration file, read with `curl -K`.
Account = namedtuple("Account", "user namespace secret form reader")
ACCOUNTS = (
    Account("jaeger", "jaeger", "jaeger-opensearch-credentials", "password",
            "Jaeger and its index cleaner (examples/otel-demo/jaeger-values.yaml)"),
    Account("kibanaserver", NAMESPACE, "opensearch-dashboards-account", "dashboards",
            "the Dashboards server (opensearchAccount in opensearch-dashboard-values.yaml)"),
    Account("workspace-bootstrap", NAMESPACE, "opensearch-workspace-bootstrap-curl", "curlrc",
            "the workspace-bootstrap sidecar of the Dashboards Pod"),
    Account("demo-operator", NAMESPACE, "opensearch-operator-curl", "curlrc",
            "verify_trace.py, opensearch_reset.py and opensearch-expand-volume.sh, in the OpenSearch Pod"),
    Account("security-admin", NAMESPACE, "opensearch-security-admin", "curlrc",
            "an administrator running this script's apply; mounted in no Pod"),
)
FORM_KEYS = {"password": ("password",), "curlrc": ("curlrc",), "dashboards": ("username", "password", "cookie")}
# Derived from the accounts, and created last: its presence means the bootstrap completed.
USERS = ("opensearch-internal-users", ("internal_users.yml",))
CERTIFICATES = ("opensearch-security-certs", ("root-ca.pem", "node.pem", "node-key.pem"))
# The node subject must equal plugins.security.nodes_dn in the values file.
CA_SUBJECT = "/O=jaeger-demo/CN=opensearch-ca"
NODE_SUBJECT = "/O=jaeger-demo/CN=opensearch-cluster-single"
CERTIFICATE_DAYS = "3650"

# Prints the names of the keys that hold a value, and nothing else. An empty value counts as absent.
KEY_NAMES = 'go-template={{range $key, $value := .data}}{{if $value}}{{$key}}{{"\\n"}}{{end}}{{end}}'
CREATED_BY = {"jaegertracing.io/created-by": "opensearch-security-bootstrap"}
HASH = re.compile(r"\$2[aby]\$12\$[./A-Za-z0-9]{53}")
HASH_SCRIPT = ("cd /usr/share/opensearch/plugins/opensearch-security/tools || exit 1; "
               "while IFS= read -r PW; do export PW; ./hash.sh -env PW 2>/dev/null | tail -n 1; done")
# The policy files this script applies, and the REST collection each one fills.
POLICY = {"roles.yml": "roles", "roles_mapping.yml": "rolesmapping"}


class Refused(ValueError):
    """The cluster is not in a state this command changes."""


def kubectl(context, args, body=None):
    """Run kubectl against one named context. The caller never sees stderr, which could echo a request body."""
    done = subprocess.run(["kubectl", "--context", context] + args, input=body, text=True, capture_output=True)
    if done.returncode:
        raise Refused("kubectl " + " ".join(args[:6]) + " failed")
    return done.stdout


def secret_rows():
    """Every Secret of the bootstrap: (namespace, name, keys, reader)."""
    rows = [(account.namespace, account.secret, FORM_KEYS[account.form], account.reader) for account in ACCOUNTS]
    rows.append((NAMESPACE, CERTIFICATES[0], CERTIFICATES[1], "the OpenSearch transport layer"))
    rows.append((NAMESPACE, USERS[0], USERS[1], "the security plugin, on its first secured start"))
    return rows


def key_names(run, context, namespace, name):
    """The names of a Secret's keys that hold a value, or None when it does not exist. Prints no value."""
    found = run(context, ["-n", namespace, "get", "secret", name, "--ignore-not-found", "-o", "jsonpath={.metadata.name}"])
    if not found.strip():
        return None
    return run(context, ["-n", namespace, "get", "secret", name, "-o", KEY_NAMES]).split()


def states(run, context):
    """{(namespace, name): "present" | "absent" | "incomplete"} from key names alone."""
    result = {}
    for namespace, name, keys, _reader in secret_rows():
        found = key_names(run, context, namespace, name)
        result[(namespace, name)] = "absent" if found is None else "present" if set(keys) <= set(found) else "incomplete"
    return result


def manifest(namespace, name, data):
    encoded = {key: base64.b64encode(value if isinstance(value, bytes) else value.encode()).decode()
               for key, value in data.items()}
    return {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
            "metadata": {"namespace": namespace, "name": name, "labels": CREATED_BY}, "data": encoded}


def account_data(account, password, new_token):
    if account.form == "password":
        return {"password": password}
    if account.form == "curlrc":
        return {"curlrc": f'user = "{account.user}:{password}"\n'}
    return {"username": account.user, "password": password, "cookie": new_token()}


def stored_password(run, context, account):
    """The password of an existing account Secret, read into memory to hash it or to send a request."""
    key = "curlrc" if account.form == "curlrc" else "password"
    value = base64.b64decode(run(context, ["-n", account.namespace, "get", "secret", account.secret,
                                           "-o", "jsonpath={.data." + key + "}"])).decode()
    if account.form == "curlrc":
        match = re.fullmatch(r'user = "' + re.escape(account.user) + r':([A-Za-z0-9_-]+)"\n', value)
        if not match:
            raise Refused(f"Secret {account.namespace}/{account.secret} does not hold the {account.user} credentials")
        value = match.group(1)
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,}", value):
        raise Refused(f"Secret {account.namespace}/{account.secret} holds a password this script did not create")
    return value


def chart_app_version(chart, variable, pull=chart_archives.pull):
    """The application version of a pinned chart, read from its archive after the lock verified it."""
    with tempfile.TemporaryDirectory() as temp:
        archive = pull(chart, chart_archives.pin(ROOT, variable), temp)
        with tarfile.open(archive) as bundle:
            metadata = yaml.safe_load(bundle.extractfile(chart + "/Chart.yaml").read())
    version = str(metadata.get("appVersion") or "")
    if not re.fullmatch(chart_archives.VERSION, version):
        raise Refused(f"The {chart} chart archive names no application version")
    return version


def hash_image(context, run=kubectl, app_version=None):
    """The image whose tool hashes the passwords: the one the StatefulSet runs, else the pinned chart's."""
    live = run(context, ["-n", NAMESPACE, "get", "statefulset", STATEFULSET, "--ignore-not-found", "-o",
                         'jsonpath={.spec.template.spec.containers[?(@.name=="' + CONTAINER + '")].image}']).strip()
    if live:
        return live
    # A chart release can repackage an unchanged application, so the chart version is not the image tag.
    return IMAGE + ":" + (app_version or (lambda: chart_app_version("opensearch", "OPENSEARCH_CHART_VERSION")))()


def hash_passwords(context, passwords, run=kubectl, image=None, sleep=time.sleep):
    """bcrypt hashes from the security plugin's own tool, in a one-off Pod that reads standard input."""
    image = image or hash_image(context, run)
    name = "opensearch-security-hash-" + secrets.token_hex(4)
    # A namespace created a moment ago has no default ServiceAccount yet, and a Pod needs one.
    for attempt in range(30):
        if run(context, ["-n", NAMESPACE, "get", "serviceaccount", "default", "--ignore-not-found", "-o", "name"]).strip():
            break
        sleep(2)
    else:
        raise Refused(f"Namespace {NAMESPACE} has no default ServiceAccount, so the hash Pod cannot start")
    try:
        # The image pull can outlast kubectl's default one-minute wait for the Pod.
        output = run(context, ["-n", NAMESPACE, "run", name, "--rm", "-i", "--quiet", "--restart=Never",
                               "--pod-running-timeout=10m", "--image=" + image,
                               "--image-pull-policy=IfNotPresent", "--command", "--", "bash", "-c", HASH_SCRIPT],
                     "".join(p + "\n" for p in passwords))
    finally:
        # --rm removes the Pod when the command ends normally; this covers an interrupted attach.
        run(context, ["-n", NAMESPACE, "delete", "pod", name, "--ignore-not-found", "--wait=false"])
    hashes = output.split()
    if len(hashes) != len(passwords) or not all(HASH.fullmatch(value) for value in hashes):
        raise Refused("The hash tool did not return one bcrypt hash per account")
    return hashes


def internal_users(hashes):
    """The internal_users.yml of the security plugin for {user: hash}."""
    document = {"_meta": {"type": "internalusers", "config_version": 2}}
    for account in ACCOUNTS:
        # Not reserved: the security REST API refuses to change a reserved user, which rotate needs.
        document[account.user] = {"hash": hashes[account.user], "reserved": False,
                                  "description": "Read by " + account.reader}
    return yaml.safe_dump(document, sort_keys=False)


def certificates(run=subprocess.run):
    """A new CA and one node certificate. The CA key is discarded, so the pair is replaced as a whole."""
    with tempfile.TemporaryDirectory() as temp:
        def openssl(*args):
            done = run(["openssl", *args], cwd=temp, capture_output=True)
            if done.returncode:
                raise Refused("openssl " + args[0] + " failed")

        openssl("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", "ca-key.pem")
        openssl("req", "-new", "-x509", "-sha256", "-key", "ca-key.pem", "-subj", CA_SUBJECT,
                "-days", CERTIFICATE_DAYS, "-out", "root-ca.pem")
        # genpkey writes PKCS#8, which the plugin requires for the node key.
        openssl("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", "node-key.pem")
        openssl("req", "-new", "-key", "node-key.pem", "-subj", NODE_SUBJECT, "-out", "node.csr")
        openssl("x509", "-req", "-in", "node.csr", "-CA", "root-ca.pem", "-CAkey", "ca-key.pem", "-CAcreateserial",
                "-sha256", "-days", CERTIFICATE_DAYS, "-out", "node.pem")
        return {key: (Path(temp) / key).read_bytes() for key in CERTIFICATES[1]}


def bootstrap(context, run=kubectl, new_password=lambda: secrets.token_urlsafe(32), hasher=None, make_certificates=certificates):
    """Create each absent Secret. Returns {(namespace, name): "created" | "kept"}; refuses a state it cannot complete."""
    found = states(run, context)
    incomplete = sorted(key for key, state in found.items() if state == "incomplete")
    if incomplete:
        raise Refused("Secret %s/%s exists without a value for each of its keys; nothing was created. "
                      "Inspect it before deleting it" % incomplete[0])
    users = (NAMESPACE, USERS[0])
    absent = [account for account in ACCOUNTS if found[(account.namespace, account.secret)] == "absent"]
    if found[users] == "present" and absent:
        raise Refused(f"The internal users exist but Secret {absent[0].namespace}/{absent[0].secret} is absent, so a new "
                      "password could not match its stored hash; nothing was created "
                      "(docs/releases.md#replacing-the-credentials)")
    # Everything that can fail runs before the first Secret is created.
    created = {}
    passwords = {account.user: new_password() for account in absent}
    for account in absent:
        created[(account.namespace, account.secret)] = account_data(account, passwords[account.user], new_password)
    if found[(NAMESPACE, CERTIFICATES[0])] == "absent":
        created[(NAMESPACE, CERTIFICATES[0])] = make_certificates()
    if found[users] == "absent":
        for account in ACCOUNTS:
            if account.user not in passwords:
                passwords[account.user] = stored_password(run, context, account)
        ordered = [passwords[account.user] for account in ACCOUNTS]
        hashes = (hasher or (lambda values: hash_passwords(context, values, run)))(ordered)
        created[users] = {USERS[1][0]: internal_users(dict(zip((a.user for a in ACCOUNTS), hashes)))}
    for (namespace, name), data in created.items():
        # create, not apply: apply would copy the values into an annotation of the Secret.
        run(context, ["create", "-f", "-"], json.dumps(manifest(namespace, name, data)))
    return {key: "created" if key in created else "kept" for key in found}


def policy(values=VALUES):
    """{collection: {name: body}} from the security policy ConfigMap of the values file."""
    objects = yaml.safe_load(Path(values).read_text())["extraObjects"]
    data = next(o for o in objects if o["kind"] == "ConfigMap" and o["metadata"]["name"] == "opensearch-security-policy")["data"]
    result = {}
    for filename, collection in POLICY.items():
        entries = yaml.safe_load(data[filename])
        entries.pop("_meta")
        result[collection] = entries
    return result


def curl_config(user, password, method, path, body):
    """One request as a curl configuration, so neither the password nor the body is an argument."""
    def quoted(text):
        return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'

    lines = ["silent", "show-error", 'output = "/dev/null"', 'write-out = "%{http_code}"', "max-time = 60",
             "user = " + quoted(user + ":" + password), "request = " + quoted(method),
             "url = " + quoted(API + path)]
    if body is not None:
        lines += ['header = "Content-Type: application/json"', "data = " + quoted(json.dumps(body, sort_keys=True))]
    return "\n".join(lines) + "\n"


def apply(context, run=kubectl, values=VALUES):
    """Send the reviewed roles and role mappings through the security REST API. Returns [(collection, name, status)]."""
    admin = next(account for account in ACCOUNTS if account.user == "security-admin")
    password = stored_password(run, context, admin)
    results = []
    for collection, entries in policy(values).items():
        for name, body in entries.items():
            if body.get("reserved"):
                # The API refuses to change a reserved entry, such as the Dashboards server's own mapping.
                results.append((collection, name, "reserved, not sent"))
                continue
            status = request(context, run, admin.user, password, "PUT", f"_plugins/_security/api/{collection}/{name}", body)
            results.append((collection, name, status))
    failed = [f"{collection}/{name} ({status})" for collection, name, status in results
              if status not in ("200", "201", "reserved, not sent")]
    if failed:
        raise Refused("The security API refused " + ", ".join(failed))
    return results


def request(context, run, user, password, method, path, body):
    """One request to the engine from inside its Pod; returns the HTTP status."""
    return run(context, ["-n", NAMESPACE, "exec", "-i", POD, "-c", CONTAINER, "--", "curl", "-K", "-"],
               curl_config(user, password, method, path, body)).strip()


# One rotation at a time. Each one reads the internal users file, changes one entry and writes the
# whole file back, so two at once would drop one of the new hashes. kubectl create fails if the
# ConfigMap exists, which makes it a lock that every administrator's rotation sees.
LOCK = "opensearch-security-rotation"


def rotate(context, user, run=kubectl, new_password=lambda: secrets.token_urlsafe(32), hasher=None):
    """Replace one account's password: in the running cluster, in its Secret and in the internal users file.

    The internal users Secret is what a later first start would load, so it must follow the live
    index. Returns what the administrator restarts for the reader to pick the new value up.
    """
    account = next((a for a in ACCOUNTS if a.user == user), None)
    if account is None:
        raise Refused("Unknown account; choose one of " + ", ".join(a.user for a in ACCOUNTS))
    missing = sorted(key for key, state in states(run, context).items() if state != "present")
    if missing:
        raise Refused("Secret %s/%s is not present; run bootstrap first" % missing[0])
    try:
        run(context, ["-n", NAMESPACE, "create", "configmap", LOCK])
    except Refused:
        raise Refused(f"ConfigMap {NAMESPACE}/{LOCK} exists: another rotation is running, or one was interrupted. "
                      "Nothing was changed. When none is running, delete it and run this again") from None
    try:
        return rotate_locked(context, account, run, new_password, hasher)
    finally:
        try:
            run(context, ["-n", NAMESPACE, "delete", "configmap", LOCK, "--ignore-not-found"])
        except Refused:
            print(f"ConfigMap {NAMESPACE}/{LOCK} could not be deleted; delete it before the next rotation", file=sys.stderr)


def rotate_locked(context, account, run, new_password, hasher):
    """The rotation itself. Everything it changes is read here, after the lock was taken."""
    def read(namespace, name, key):
        return base64.b64decode(run(context, ["-n", namespace, "get", "secret", name, "-o",
                                              "jsonpath={.data." + key.replace(".", "\\.") + "}"])).decode()

    def replace(namespace, name, data):
        run(context, ["replace", "-f", "-"], json.dumps(manifest(namespace, name, data)))

    admin = next(a for a in ACCOUNTS if a.user == "security-admin")
    admin_password = stored_password(run, context, admin)
    # The account's whole Secret as it is now, to put back if a later step fails: for the
    # Dashboards server that includes the session cookie key.
    original = {key: read(account.namespace, account.secret, key) for key in FORM_KEYS[account.form]}
    users = yaml.safe_load(read(NAMESPACE, USERS[0], USERS[1][0]))
    previous = dict(users[account.user])
    password = new_password()
    replacement = (hasher or (lambda values: hash_passwords(context, values, run)))([password])[0]

    def live(entry, as_password):
        status = request(context, run, admin.user, as_password, "PUT", "_plugins/_security/api/internalusers/" + account.user,
                         {"hash": entry["hash"], "description": entry.get("description", "")})
        if status not in ("200", "201"):
            raise Refused(f"The security API refused the password of {account.user} ({status})")

    try:
        live(dict(previous, hash=replacement), admin_password)
    except Refused as error:
        raise Refused(f"{error}; nothing was changed") from None
    # From here the cluster expects the new password, also from the administrator if that is the
    # account. Each completed step is undone, newest first, if a later one fails.
    undo = [("the running cluster", lambda: live(previous, password if account is admin else admin_password))]
    try:
        replace(account.namespace, account.secret, account_data(account, password, new_password))
        undo.append((f"Secret {account.namespace}/{account.secret}", lambda: replace(account.namespace, account.secret, original)))
        users[account.user]["hash"] = replacement
        replace(NAMESPACE, USERS[0], {USERS[1][0]: yaml.safe_dump(users, sort_keys=False)})
    except Refused:
        kept = []
        for label, step in reversed(undo):
            try:
                step()
            except Refused:
                kept.append(label)
        if kept:
            raise Refused(f"A Secret of {account.user} could not be replaced, and the previous password was NOT restored in "
                          + " and ".join(kept) + ", which still holds the new one. Its readers fail until that is "
                          "repaired; repair it before anything restarts") from None
        raise Refused(f"A Secret of {account.user} could not be replaced; the previous password was restored "
                      "in the running cluster and in its Secret") from None
    return RESTART[account.user]


# What reads each account's Secret only at start, and so needs a restart after rotate.
RESTART = {
    "jaeger": "kubectl -n jaeger rollout restart deployment/jaeger (the index cleaner reads it at its next run)",
    "kibanaserver": "kubectl -n opensearch rollout restart deployment/opensearch-dashboards",
    "workspace-bootstrap": "nothing: the sidecar reads its mounted file on every request",
    "demo-operator": "nothing: the scripts read the mounted file on every request",
    "security-admin": "nothing: no Pod holds it",
}


def requirements(which=shutil.which):
    """What bootstrap needs on this machine besides kubectl. Importing this module already proved PyYAML."""
    return [tool for tool in ("openssl", "helm") if which(tool) is None]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("bootstrap", "status", "apply", "rotate", "requirements"))
    parser.add_argument("--context", default="", help="the kubeconfig context to act on; never the current one by default")
    parser.add_argument("--user", help="for rotate: the account whose password to replace")
    args = parser.parse_args(argv)
    if args.command == "requirements":
        absent = requirements()
        if absent:
            print("Missing: " + ", ".join(absent), file=sys.stderr)
        return 1 if absent else 0
    if not args.context.strip():
        # kubectl would fall back to the current context, which may be another cluster.
        parser.error("--context must name a kubeconfig context")
    if (args.command == "rotate") != bool(args.user):
        parser.error("--user is required for rotate and for nothing else")
    readers = {(namespace, name): (keys, reader) for namespace, name, keys, reader in secret_rows()}
    try:
        if args.command == "apply":
            for collection, name, status in apply(args.context):
                print(f"{status}: {collection}/{name}")
            return 0
        if args.command == "rotate":
            print(f"Replaced the password of {args.user}. Restart: {rotate(args.context, args.user)}")
            return 0
        rows = bootstrap(args.context) if args.command == "bootstrap" else states(kubectl, args.context)
    except Refused as error:
        print(f"Refused: {error}", file=sys.stderr)
        return 2
    for (namespace, name), state in rows.items():
        keys, reader = readers[(namespace, name)]
        print(f"{state}: Secret {namespace}/{name} (keys {', '.join(keys)}), read by {reader}")
    return 1 if args.command == "status" and any(state != "present" for state in rows.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
