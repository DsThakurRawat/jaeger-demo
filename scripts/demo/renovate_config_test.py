# Copyright (c) 2026 The Jaeger Authors.
# SPDX-License-Identifier: Apache-2.0

"""renovate.json describes only what it sets, and the docs say where the update cadence comes from."""

import json
from pathlib import Path
import re
import unittest

import helmfile_tools

ROOT = Path(__file__).resolve().parents[2]
UNRESTRICTED = ["at any time"]
# A word that claims how often something happens.
CADENCE = re.compile(r"\b(hourly|daily|nightly|weekly|fortnightly|monthly|quarterly|yearly|annually|schedule[sd]?)\b",
                     re.IGNORECASE)


def objects(node, where="renovate.json"):
    """Every object of the configuration, with its location."""
    if isinstance(node, dict):
        yield where, node
        for key, value in node.items():
            yield from objects(value, f"{where}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from objects(value, f"{where}[{index}]")


def unbacked(config):
    """Descriptions that name a cadence or a schedule their own object does not set."""
    return [f"{where}: {node['description']}" for where, node in objects(config)
            if "description" in node and CADENCE.search(str(node["description"])) and node.get("schedule", UNRESTRICTED) == UNRESTRICTED]


class DescriptionTests(unittest.TestCase):
    def setUp(self):
        self.config = json.loads((ROOT / "renovate.json").read_text())

    def test_no_description_names_a_schedule_the_file_does_not_set(self):
        self.assertEqual([], unbacked(self.config))

    def test_the_check_catches_the_description_it_replaced(self):
        rule = {"description": "Review hosted demo updates daily, independently of the monthly repository schedule",
                "schedule": ["at any time"]}
        self.assertEqual(["renovate.json.packageRules[0]: " + rule["description"]], unbacked({"packageRules": [rule]}))
        self.assertEqual(["renovate.json: Updates arrive weekly"], unbacked({"description": "Updates arrive weekly"}))

    def test_the_file_restricts_no_update_to_a_schedule(self):
        # The docs say every run of the hosted app may raise an update. A schedule here would make that false.
        schedules = [node["schedule"] for _where, node in objects(self.config) if "schedule" in node]
        self.assertEqual([UNRESTRICTED, UNRESTRICTED], schedules)
        hosted = self.config["packageRules"][0]
        self.assertEqual(["examples/oci/**", "examples/otel-demo/**", "scripts/demo/jaeger-chart.sh"], hosted["matchFileNames"])
        self.assertEqual((UNRESTRICTED, False), (hosted["schedule"], hosted["automerge"]))
        self.assertEqual(("7 days", False), (self.config["minimumReleaseAge"], self.config["automerge"]))


class DocumentationTests(unittest.TestCase):
    """The written procedure names the commands and files that exist."""

    def setUp(self):
        text = (ROOT / "CONTRIBUTING.md").read_text()
        start = text.index("## Completing a Renovate update")
        self.section = text[start:text.index("\n## ", start + 1)]

    def test_the_procedure_names_each_refresh_command_and_its_file(self):
        for needle in ("python3 scripts/utils/update-chart-archives.py",
                       "python3 scripts/demo/helmfile_tools.py run -- python3 scripts/demo/chart_objects.py --write",
                       "python3 scripts/demo/helmfile_tools.py refresh",
                       "scripts/demo/chart-archives.lock.json", "ops/rbac/chart-objects.json",
                       "scripts/demo/helmfile-tools.lock.json", "CHANGELOG.md",
                       "python3 scripts/demo/changelog_check.py origin/main HEAD"):
            self.assertIn(needle, self.section, needle)
        # Every repository path the section names, inside a command or on its own.
        paths = set(re.findall(r"(?<![\w./-])((?:scripts|ops|examples|docs)/[\w./-]*\w)", self.section))
        self.assertGreaterEqual(len(paths), 10)
        for path in sorted(paths):
            self.assertTrue((ROOT / path.split("#")[0]).exists(), path)

    def test_the_refresh_subcommand_and_the_tools_it_takes_exist(self):
        tools = json.loads((ROOT / "scripts/demo/helmfile-tools.lock.json").read_text())["tools"]
        self.assertEqual(sorted(helmfile_tools.ARCHIVES), sorted(tools))
        named = re.search(r"refresh <tool>` with (.*?), then", self.section).group(1)
        self.assertEqual(sorted(tools), sorted(re.findall(r"`([^`]+)`", named)))

    def test_the_procedure_names_each_image_whose_tag_renovate_does_not_raise(self):
        # "An image tag update needs only its changelog entry" is false for these: no such update arrives.
        config = json.loads((ROOT / "renovate.json").read_text())
        held = [(rule["matchFileNames"], name) for rule in config["packageRules"]
                if rule.get("enabled") is False and "patch" in rule.get("matchUpdateTypes", [])
                for name in rule.get("matchPackageNames", [])]
        values = ["examples/oci/monitoring-values.yaml"]
        self.assertEqual([(values, "registry.k8s.io/kubectl"), (values, "ghcr.io/jkroepke/kube-webhook-certgen")], held)
        self.assertIn(values[0], self.section)
        for _files, name in held:
            self.assertIn(name.rsplit("/", 1)[1], self.section)

    def test_no_document_says_the_repository_sets_a_daily_renovate_check(self):
        for name in ("CONTRIBUTING.md", "scripts/demo/README.md", "docs/releases.md", "README.md"):
            text = " ".join((ROOT / name).read_text().split())
            self.assertNotRegex(text, r"Renovate (checks|considers)[^.]*\bdaily\b", name)
        self.assertIn("at any time", self.section)
        self.assertIn("https://docs.renovatebot.com/mend-hosted/overview/#resources-and-scheduling", self.section)


if __name__ == "__main__":
    unittest.main()
