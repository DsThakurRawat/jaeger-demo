#!/usr/bin/env python3
# Copyright (c) 2026 The Jaeger Authors.
# SPDX-License-Identifier: Apache-2.0

"""Create the credentials that OpenSearch clients present, outside Git and outside the Helm releases.

An administrator runs `bootstrap` once, before the first deployment that references a Secret
below (docs/releases.md#opensearch-credentials). Each absent Secret is created with a random
password. A Secret that exists is kept as it is, so a second run changes nothing.

No value is printed, passed on a command line or written to a file: each Secret goes to
`kubectl create` on standard input, and the output names Secrets and keys only.
"""

import argparse
import base64
from collections import namedtuple
import json
import secrets
import subprocess
import sys

# One row per Secret: where it lives, the key that holds the password, and who reads it.
Credential = namedtuple("Credential", "namespace name key reader")
CREDENTIALS = (
    Credential("jaeger", "jaeger-opensearch-credentials", "password",
               "Jaeger and its index cleaner, as the OpenSearch user jaeger (examples/otel-demo/jaeger-values.yaml)"),
)
KEY_NAMES = 'go-template={{range $key, $value := .data}}{{if $value}}{{$key}}{{"\\n"}}{{end}}{{end}}'
CREATED_BY = {"jaegertracing.io/created-by": "opensearch-security-bootstrap"}


class Refused(ValueError):
    """The cluster is not in a state this command changes."""


def kubectl(context, args, body=None):
    """Run kubectl against one named context. The caller never sees stderr, which could echo a request body."""
    done = subprocess.run(["kubectl", "--context", context] + args, input=body, text=True, capture_output=True)
    if done.returncode:
        raise Refused("kubectl " + " ".join(args[:6]) + " failed")
    return done.stdout


def key_names(run, context, credential):
    """The names of a Secret's keys that hold a value, or None when it does not exist. Prints no value."""
    found = run(context, ["-n", credential.namespace, "get", "secret", credential.name, "--ignore-not-found",
                          "-o", "jsonpath={.metadata.name}"])
    if not found.strip():
        return None
    return run(context, ["-n", credential.namespace, "get", "secret", credential.name, "-o", KEY_NAMES]).split()


def manifest(credential, password):
    return {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
            "metadata": {"namespace": credential.namespace, "name": credential.name, "labels": CREATED_BY},
            "data": {credential.key: base64.b64encode(password.encode()).decode()}}


def bootstrap(context, run=kubectl, new_password=lambda: secrets.token_urlsafe(32)):
    """Create each absent Secret. Returns [(credential, "created" | "kept")]; refuses a Secret without its key."""
    states = [(credential, key_names(run, context, credential)) for credential in CREDENTIALS]
    for credential, keys in states:
        if keys is not None and credential.key not in keys:
            raise Refused(f"Secret {credential.namespace}/{credential.name} exists without a value for the key "
                          f"{credential.key}; nothing was created. Inspect it before deleting it")
    outcome = []
    for credential, keys in states:
        if keys is None:
            # create, not apply: apply would copy the value into an annotation of the Secret.
            run(context, ["create", "-f", "-"], json.dumps(manifest(credential, new_password())))
        outcome.append((credential, "kept" if keys is not None else "created"))
    return outcome


def status(context, run=kubectl):
    """[(credential, "present" | "absent" | "incomplete")] without reading a value."""
    result = []
    for credential in CREDENTIALS:
        keys = key_names(run, context, credential)
        result.append((credential, "absent" if keys is None else "present" if credential.key in keys else "incomplete"))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("bootstrap", "status"))
    parser.add_argument("--context", required=True, help="the kubeconfig context to act on; never the current one by default")
    args = parser.parse_args(argv)
    if not args.context.strip():
        # kubectl would fall back to the current context, which may be another cluster.
        parser.error("--context must name a kubeconfig context")
    try:
        rows = bootstrap(args.context) if args.command == "bootstrap" else status(args.context)
    except Refused as error:
        print(f"Refused: {error}", file=sys.stderr)
        return 2
    for credential, state in rows:
        print(f"{state}: Secret {credential.namespace}/{credential.name} (key {credential.key}), read by {credential.reader}")
    return 1 if args.command == "status" and any(state != "present" for _, state in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
