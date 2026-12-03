# Copyright (c) 2026 The Jaeger Authors.
# SPDX-License-Identifier: Apache-2.0

import base64
import contextlib
import io
import json
from pathlib import Path
import re
import unittest
from unittest.mock import patch

import yaml

import helmfile_deploy
import opensearch_security as security

ROOT = Path(__file__).resolve().parents[2]
JAEGER = security.CREDENTIALS[0]


class Cluster:
    """A fake kubectl holding Secrets as {(namespace, name): {key: base64}}."""

    def __init__(self, secrets=None):
        self.secrets, self.calls = dict(secrets or {}), []

    def __call__(self, context, args, body=None):
        self.calls.append((context, list(args), body))
        if args[:2] == ["create", "-f"]:
            obj = json.loads(body)
            key = (obj["metadata"]["namespace"], obj["metadata"]["name"])
            if key in self.secrets:
                raise security.Refused("kubectl create failed")
            self.secrets[key] = obj["data"]
            return ""
        namespace, name, output = args[1], args[4], args[-1]
        data = self.secrets.get((namespace, name))
        if output == "jsonpath={.metadata.name}":
            return name if data is not None else ""
        assert output == security.KEY_NAMES and data is not None, args
        return "".join(key + "\n" for key, value in data.items() if value)


class BootstrapTests(unittest.TestCase):
    def test_an_absent_secret_is_created_with_a_random_password_on_standard_input(self):
        cluster = Cluster()
        self.assertEqual([(JAEGER, "created")], security.bootstrap("fixture", run=cluster))
        stored = cluster.secrets[("jaeger", "jaeger-opensearch-credentials")]
        password = base64.b64decode(stored["password"]).decode()
        self.assertRegex(password, r"\A[A-Za-z0-9_-]{43}\Z")
        creates = [call for call in cluster.calls if call[1][:1] == ["create"]]
        self.assertEqual([("fixture", ["create", "-f", "-"])], [call[:2] for call in creates])
        for context, args, _body in cluster.calls:
            self.assertEqual("fixture", context)
            self.assertNotIn(password, " ".join(args))
            self.assertNotIn(stored["password"], " ".join(args))
        other = Cluster()
        security.bootstrap("fixture", run=other)
        self.assertNotEqual(stored, other.secrets[("jaeger", "jaeger-opensearch-credentials")])

    def test_the_created_object_is_a_plain_secret_without_an_applied_copy_of_its_value(self):
        obj = security.manifest(JAEGER, "value")
        self.assertEqual(("v1", "Secret", "Opaque"), (obj["apiVersion"], obj["kind"], obj["type"]))
        self.assertEqual({"namespace": "jaeger", "name": "jaeger-opensearch-credentials", "labels": security.CREATED_BY},
                         obj["metadata"])
        self.assertEqual({"password": base64.b64encode(b"value").decode()}, obj["data"])

    def test_an_existing_secret_is_kept_and_a_second_run_changes_nothing(self):
        cluster = Cluster()
        security.bootstrap("fixture", run=cluster)
        before = dict(cluster.secrets)
        cluster.calls.clear()
        self.assertEqual([(JAEGER, "kept")], security.bootstrap("fixture", run=cluster))
        self.assertEqual(before, cluster.secrets)
        self.assertEqual([], [call for call in cluster.calls if call[1][:1] == ["create"]])

    def test_a_secret_without_its_key_is_refused_and_nothing_is_created(self):
        cluster = Cluster({("jaeger", "jaeger-opensearch-credentials"): {"other": "eA=="}})
        with self.assertRaisesRegex(security.Refused, "exists without a value for the key password; nothing was created"):
            security.bootstrap("fixture", run=cluster)
        self.assertEqual([], [call for call in cluster.calls if call[1][:1] == ["create"]])
        self.assertEqual([(JAEGER, "incomplete")], security.status("fixture", run=cluster))

    def test_an_empty_password_is_incomplete_not_present(self):
        cluster = Cluster({("jaeger", "jaeger-opensearch-credentials"): {"password": ""}})
        self.assertEqual([(JAEGER, "incomplete")], security.status("fixture", run=cluster))
        with self.assertRaisesRegex(security.Refused, "without a value for the key password"):
            security.bootstrap("fixture", run=cluster)
        self.assertEqual([], [call for call in cluster.calls if call[1][:1] == ["create"]])
        self.assertEqual(helmfile_deploy.KEY_NAMES, security.KEY_NAMES)

    def test_status_reads_key_names_only(self):
        cluster = Cluster()
        self.assertEqual([(JAEGER, "absent")], security.status("fixture", run=cluster))
        security.bootstrap("fixture", run=cluster)
        cluster.calls.clear()
        self.assertEqual([(JAEGER, "present")], security.status("fixture", run=cluster))
        for _context, args, body in cluster.calls:
            self.assertIsNone(body)
            self.assertIn(args[-1], ("jsonpath={.metadata.name}", security.KEY_NAMES))
        self.assertNotIn("{{$value}}", security.KEY_NAMES)

    def test_the_command_prints_names_and_never_a_value(self):
        cluster = Cluster()
        passwords = []

        def remember():
            passwords.append("fixture-password-" + str(len(passwords)))
            return passwords[-1]

        real = security.bootstrap

        def bootstrap(context):
            return real(context, run=cluster, new_password=remember)

        out, err = io.StringIO(), io.StringIO()
        with patch.object(security, "bootstrap", side_effect=bootstrap), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(0, security.main(["bootstrap", "--context", "fixture"]))
        self.assertEqual(1, len(passwords))
        printed = out.getvalue() + err.getvalue()
        self.assertIn("created: Secret jaeger/jaeger-opensearch-credentials (key password)", printed)
        self.assertNotIn(passwords[0], printed)
        self.assertNotIn(base64.b64encode(passwords[0].encode()).decode(), printed)

    def test_a_missing_or_empty_context_stops_before_any_kubectl_call(self):
        for argv in (["bootstrap"], ["bootstrap", "--context", ""], ["status", "--context", "  "]):
            with self.subTest(argv), patch.object(security.subprocess, "run") as run, \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                security.main(argv)
            run.assert_not_called()

    def test_a_kubectl_failure_reports_the_command_without_its_output(self):
        failed = type("Done", (), {"returncode": 1, "stdout": "", "stderr": "data: c2VjcmV0"})()
        with patch.object(security.subprocess, "run", return_value=failed) as run, \
                self.assertRaisesRegex(security.Refused, r"\Akubectl create -f - failed\Z"):
            security.kubectl("fixture", ["create", "-f", "-"], "body")
        self.assertEqual(["kubectl", "--context", "fixture", "create", "-f", "-"], run.call_args.args[0])


class ConsumerTests(unittest.TestCase):
    """The Secret this command creates is the one the release references and the engine requires."""

    def test_the_jaeger_values_reference_the_bootstrapped_secret(self):
        storage = yaml.safe_load((ROOT / "examples/otel-demo/jaeger-values.yaml").read_text())["storage"]["elasticsearch"]
        self.assertEqual({"anonymous": False, "user": "jaeger", "usePassword": True,
                          "existingSecret": JAEGER.name, "existingSecretKey": JAEGER.key}, storage)

    def test_the_engine_requires_the_same_secret_before_a_write(self):
        self.assertEqual({"jaeger/jaeger": ((JAEGER.name, (JAEGER.key,)),)}, helmfile_deploy.REQUIRED_SECRETS)
        self.assertEqual("jaeger", JAEGER.namespace)

    def test_the_jaeger_configuration_takes_the_password_from_the_environment_only(self):
        text = (ROOT / "examples/otel-demo/jaeger-config.yaml").read_text()
        backends = yaml.safe_load(text)["extensions"]["jaeger_storage"]["backends"]
        for name in ("some_storage", "another_storage"):
            self.assertEqual({"basic": {"username": "jaeger", "password": "${env:ES_PASSWORD}"}},
                             backends[name]["opensearch"]["auth"], name)
        self.assertEqual(["${env:ES_PASSWORD}"], sorted(set(re.findall(r"password: *(\S+)", text))))


if __name__ == "__main__":
    unittest.main()
