# Copyright (c) 2026 The Jaeger Authors.
# SPDX-License-Identifier: Apache-2.0

"""Offline tests for pin_refresh.py: the refresh commands are replaced by fixtures that edit the files."""

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

import changelog_check
import chart_archives
import chart_objects
import helmfile_tools
import pin_refresh

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/pin-refresh.yml"
SHA = "a" * 64
HEAD = "c0ffee" + "0" * 34
CHANGELOG = """# Changelog

Intro.

## 2026-12-01

### Added

- An added thing
  ([#1](https://github.com/jaegertracing/jaeger-demo/pull/1)).

### Changed

- A changed thing
  ([#2](https://github.com/jaegertracing/jaeger-demo/pull/2)).

### Fixed

- A fixed thing.

## 2026-11-30

### Changed

- Older.
"""


def tool(version, keys=None):
    return {"repository": "x/y", "version": version,
            "sha256": {f"{keys or version}/{system}": SHA for system in helmfile_tools.PLATFORMS}}


class Checkout:
    """A fixture checkout and a stand-in for the three refresh commands."""

    def __init__(self, directory, tools=None, charts=None, changelog=CHANGELOG):
        self.root = Path(directory)
        self.calls, self.codes, self.extra, self.workflow_run = [], {}, [], None
        self.publish = dict(charts or {"kube-prometheus-stack-93.9.0.tgz": SHA})
        tools = tools or {name: tool("v1.0.0") for name in helmfile_tools.ARCHIVES}
        self.write(pin_refresh.TOOLS_LOCK, {"tools": tools})
        self.write(chart_archives.LOCK, {"charts": dict(self.publish), "jaegerDependencies": {"kept.tgz": SHA}})
        self.write(pin_refresh.INVENTORY, {"chartArchiveSHA256": dict(self.publish), "records": []})
        (self.root / pin_refresh.CHANGELOG).write_text(changelog)
        self.before = self.snapshot()

    def write(self, name, document):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(document, indent=2) + "\n")

    def read(self, name):
        return json.loads((self.root / name).read_text())

    def snapshot(self):
        return {name: (self.root / name).read_text() for name in pin_refresh.ALLOWED}

    def changed(self, _root):
        now = self.snapshot()
        return sorted([name for name in now if now[name] != self.before[name]] + self.extra)

    def run(self, root, command):
        assert root == self.root
        self.calls.append(command)
        key = tuple(command)
        if key in self.codes:
            return self.codes[key]
        if command[:3] == pin_refresh.REFRESH_TOOL:
            lock = self.read(pin_refresh.TOOLS_LOCK)
            entry = lock["tools"][command[3]]
            entry["sha256"] = {f"{entry['version']}/{system}": "b" * 64 for system in helmfile_tools.PLATFORMS}
            self.write(pin_refresh.TOOLS_LOCK, lock)
        elif command == pin_refresh.REFRESH_CHARTS:
            lock = self.read(chart_archives.LOCK)
            lock["charts"] = dict(self.publish)
            self.write(chart_archives.LOCK, lock)
        elif command == pin_refresh.WRITE_INVENTORY:
            inventory = self.read(pin_refresh.INVENTORY)
            inventory["chartArchiveSHA256"] = self.read(chart_archives.LOCK)["charts"]
            self.write(pin_refresh.INVENTORY, inventory)
        else:
            raise AssertionError(command)
        return 0

    def main(self, pr=230, today="2026-12-02"):
        out = io.StringIO()
        argv = ["--pr", str(pr)] + (["--run", str(self.workflow_run)] if self.workflow_run else [])
        code = pin_refresh.main(argv, root=self.root, run=self.run, changed=self.changed, today=today, out=out,
                                head=lambda root: HEAD)
        return code, out.getvalue()


class RefreshTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name

    def test_a_chart_version_update_refreshes_the_lock_the_inventory_and_the_changelog(self):
        checkout = Checkout(self.directory)
        checkout.publish = {"kube-prometheus-stack-93.10.0.tgz": "c" * 64}
        code, out = checkout.main()
        self.assertEqual(0, code, out)
        self.assertEqual([pin_refresh.REFRESH_CHARTS, pin_refresh.WRITE_INVENTORY], checkout.calls)
        lock = checkout.read(chart_archives.LOCK)
        self.assertEqual({"kube-prometheus-stack-93.10.0.tgz": "c" * 64}, lock["charts"])
        self.assertEqual({"kept.tgz": SHA}, lock["jaegerDependencies"])
        self.assertEqual(lock["charts"], checkout.read(pin_refresh.INVENTORY)["chartArchiveSHA256"])
        text = (checkout.root / "CHANGELOG.md").read_text()
        self.assertIn("## 2026-12-02\n\n### Changed\n\n"
                      "- The kube-prometheus-stack chart pin moves from 93.9.0 to 93.10.0\n"
                      "  ([#230](https://github.com/jaegertracing/jaeger-demo/pull/230)).\n\n## 2026-12-01\n", text)
        errors, entries = changelog_check.parse(text)
        self.assertEqual(([], len(changelog_check.parse(CHANGELOG)[1]) + 1), (errors, len(entries)))
        self.assertEqual(("2026-12-02", "Changed"), entries[min(entries)])
        for name in (chart_archives.LOCK, pin_refresh.INVENTORY, "CHANGELOG.md"):
            self.assertIn(f"- `{name}`", out)
        self.assertIn("- chart `kube-prometheus-stack`: 93.9.0 to 93.10.0", out)
        self.assertIn("Say what the next deployment replaces", out)

    def test_a_tool_version_update_refreshes_only_that_tools_checksums(self):
        tools = {name: tool("v1.0.0") for name in helmfile_tools.ARCHIVES}
        tools["helmfile"] = tool("v1.8.5", keys="v1.8.4")
        checkout = Checkout(self.directory, tools=tools)
        code, out = checkout.main(pr=200)
        self.assertEqual(0, code, out)
        self.assertEqual(pin_refresh.REFRESH_TOOL + ["helmfile"], checkout.calls[0])
        self.assertEqual(3, len(checkout.calls))
        after = checkout.read(pin_refresh.TOOLS_LOCK)["tools"]
        self.assertEqual({f"v1.8.5/{system}": "b" * 64 for system in helmfile_tools.PLATFORMS}, after["helmfile"]["sha256"])
        self.assertEqual(tools["helm"], after["helm"])
        self.assertIn("- The pinned helmfile moves from v1.8.4 to v1.8.5\n  ([#200](", (checkout.root / "CHANGELOG.md").read_text())
        self.assertNotIn(f"`{chart_archives.LOCK}`", out)

    def test_a_workflow_run_prints_how_to_apply_its_patch(self):
        checkout = Checkout(self.directory)
        checkout.publish = {"kube-prometheus-stack-93.10.0.tgz": "c" * 64}
        checkout.workflow_run = 4242
        code, out = checkout.main()
        self.assertEqual(0, code)
        for line in (f"It was built on commit {HEAD}, the head of the pull request",
                     f'if [ "$(git rev-parse HEAD)" != {HEAD} ]; then\n', "gh pr checkout 230\n",
                     'gh run download 4242 --repo jaegertracing/jaeger-demo --name pin-refresh-patch --dir "$dir"\n',
                     'git apply --stat "$dir/pin-refresh.patch"\n', 'git apply --index "$dir/pin-refresh.patch"\n',
                     "Then commit with `git commit -s`"):
            self.assertIn(line, out)

    def test_nothing_stale_changes_nothing(self):
        checkout = Checkout(self.directory)
        checkout.workflow_run = 4242
        code, out = checkout.main()
        self.assertEqual((0, "Nothing is stale: the locks, the inventory and the changelog need no refresh.\n"), (code, out))
        self.assertEqual(checkout.before, checkout.snapshot())

    def test_a_changelog_that_links_the_pull_request_gets_no_second_entry(self):
        linked = CHANGELOG.replace("pull/2)", "pull/230)")
        checkout = Checkout(self.directory, changelog=linked)
        checkout.publish = {"kube-prometheus-stack-93.10.0.tgz": "c" * 64}
        code, out = checkout.main()
        self.assertEqual(0, code)
        self.assertEqual(linked, (checkout.root / "CHANGELOG.md").read_text())
        self.assertNotIn("Say what the next deployment replaces", out)
        self.assertIn(f"- `{chart_archives.LOCK}`", out)

    def test_an_inventory_change_without_a_moved_pin_drafts_no_entry(self):
        # A Jaeger chart commit update: the render changes, no lock names a new version.
        checkout = Checkout(self.directory)
        original = checkout.run

        def run(root, command):
            result = original(root, command)
            if command == pin_refresh.WRITE_INVENTORY:
                checkout.write(pin_refresh.INVENTORY, {"chartArchiveSHA256": checkout.publish, "records": [{"kind": "Job"}]})
            return result

        checkout.run = run
        code, out = checkout.main()
        self.assertEqual(0, code)
        self.assertEqual(CHANGELOG, (checkout.root / "CHANGELOG.md").read_text())
        self.assertEqual("The refresh changed:\n\n- `ops/rbac/chart-objects.json`\n", out)

    def test_changed_crd_names_keep_the_patch_and_say_what_a_person_reviews(self):
        checkout = Checkout(self.directory)
        checkout.publish = {"kube-prometheus-stack-94.0.0.tgz": "c" * 64}
        key = tuple(pin_refresh.WRITE_INVENTORY)
        checkout.codes[key] = chart_objects.CRD_DRIFT_ONLY
        code, out = checkout.main()
        self.assertEqual(0, code)
        self.assertIn("- chart `kube-prometheus-stack`: 93.9.0 to 94.0.0", out)
        self.assertIn("The rendered CRD names differ from the deployer role's named grant", out)
        self.assertIn("docs/deployer-access.md#changing-the-role", out)

    def test_changed_crd_names_are_reported_when_nothing_else_is_stale(self):
        checkout = Checkout(self.directory)
        key = tuple(pin_refresh.WRITE_INVENTORY)
        checkout.codes[key] = chart_objects.CRD_DRIFT_ONLY
        code, out = checkout.main()
        self.assertEqual(0, code)
        self.assertTrue(out.startswith("Nothing is stale"))
        self.assertIn("The rendered CRD names differ", out)

    def test_only_the_crd_drift_status_keeps_the_patch(self):
        # The tools wrapper exits 1 for a failed download, and so does an error raised after the CRD message
        # was printed and before the inventory was written. Neither may pass for a written inventory.
        self.assertNotIn(chart_objects.CRD_DRIFT_ONLY, (0, 1, 2))
        for status in (1, 2, -9, 137):
            with self.subTest(status=status):
                checkout = Checkout(tempfile.mkdtemp(dir=self.directory))
                checkout.publish = {"kube-prometheus-stack-94.0.0.tgz": "c" * 64}
                checkout.codes[tuple(pin_refresh.WRITE_INVENTORY)] = status
                with self.assertRaisesRegex(pin_refresh.Failed, "chart_objects.py --write failed"):
                    pin_refresh.refresh(checkout.root, checkout.run)

    def test_a_failed_command_fails_the_run(self):
        for command, message in ((pin_refresh.REFRESH_CHARTS, "update-chart-archives.py failed"),
                                 (pin_refresh.WRITE_INVENTORY, "chart_objects.py --write failed")):
            with self.subTest(command=command[-1]), tempfile.TemporaryDirectory() as directory:
                checkout = Checkout(directory)
                checkout.codes[tuple(command)] = 2
                with self.assertRaisesRegex(pin_refresh.Failed, message):
                    pin_refresh.refresh(checkout.root, checkout.run)
                err, sys.stderr = sys.stderr, io.StringIO()
                try:
                    self.assertEqual(1, checkout.main()[0])
                finally:
                    sys.stderr = err
                self.assertEqual(CHANGELOG, (checkout.root / "CHANGELOG.md").read_text())
        checkout = Checkout(self.directory, tools={name: tool("v2.0.0", keys="v1.0.0") for name in helmfile_tools.ARCHIVES})
        checkout.codes[tuple(pin_refresh.REFRESH_TOOL + ["helm"])] = 1
        with self.assertRaisesRegex(pin_refresh.Failed, "refresh helm failed"):
            pin_refresh.refresh(checkout.root, checkout.run)

    def test_a_change_outside_the_four_files_fails_the_run(self):
        checkout = Checkout(self.directory)
        checkout.extra = ["helmfile.yaml"]
        err, sys.stderr = sys.stderr, io.StringIO()
        try:
            code, _out = checkout.main()
            message = sys.stderr.getvalue()
        finally:
            sys.stderr = err
        self.assertEqual(1, code)
        self.assertEqual("error: the refresh changed a file it does not own: helmfile.yaml\n", message)
        self.assertEqual(("CHANGELOG.md", "ops/rbac/chart-objects.json", "scripts/demo/chart-archives.lock.json",
                          "scripts/demo/helmfile-tools.lock.json"), pin_refresh.ALLOWED)

    def test_the_real_commands_and_git_are_read_as_the_fixtures_assume(self):
        log, sys.stderr = sys.stderr, io.StringIO()
        try:
            code = pin_refresh.execute(
                ROOT, [sys.executable, "-c", "import sys; print('out'); sys.stderr.write('err'); sys.exit(3)"])
            self.assertEqual((3, "out\nerr"), (code, sys.stderr.getvalue()))
        finally:
            sys.stderr = log
        git = ["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", "-C", self.directory]
        subprocess.run(git + ["init", "-q"], check=True)
        for name in ("CHANGELOG.md", "kept.txt"):
            (Path(self.directory) / name).write_text("one\n")
        subprocess.run(git + ["add", "."], check=True)
        subprocess.run(git + ["commit", "-q", "-m", "fixture"], check=True)
        self.assertEqual([], pin_refresh.changed_files(Path(self.directory)))
        (Path(self.directory) / "CHANGELOG.md").write_text("two\n")
        (Path(self.directory) / "new file.txt").write_text("new\n")
        subprocess.run(git + ["add", "CHANGELOG.md"], check=True)
        # A staged change and a new file both count. Git quotes a name with a space, which is then refused as unowned.
        self.assertEqual(['"new file.txt"', "CHANGELOG.md"], pin_refresh.changed_files(Path(self.directory)))
        head = subprocess.run(git + ["rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        self.assertRegex(head, r"^[0-9a-f]{40}$")
        self.assertEqual(head, pin_refresh.head_commit(Path(self.directory)))

    def test_the_printed_commands_apply_the_patch_to_the_commit_it_was_built_on_only(self):
        # Renovate can move the pull request after the run. The lock files it left alone would take the older
        # patch cleanly, with the previous version's checksums and changelog entry.
        repo, tools = Path(self.directory) / "repo", Path(self.directory) / "bin"
        repo.mkdir()
        tools.mkdir()
        git = ["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", "-C", str(repo)]
        subprocess.run(git + ["init", "-q"], check=True)
        (repo / "lock.json").write_text("old\n")
        subprocess.run(git + ["add", "."], check=True)
        subprocess.run(git + ["commit", "-q", "-m", "built on"], check=True)
        built_on = pin_refresh.head_commit(repo)
        (repo / "lock.json").write_text("refreshed\n")
        patch = Path(self.directory) / "pin-refresh.patch"
        patch.write_text(subprocess.run(git + ["diff", "--binary"], check=True, capture_output=True, text=True).stdout)
        subprocess.run(git + ["checkout", "-q", "--", "lock.json"], check=True)
        # Stands in for the GitHub CLI: the checkout leaves the branch as it is, the download copies the patch
        # into the directory that its last argument names.
        (tools / "gh").write_text("#!/bin/sh\nif [ \"$1\" = run ]; then\n  for last; do :; done\n"
                                  f"  cp '{patch}' \"$last/\"\nfi\n")
        (tools / "gh").chmod(0o755)
        environment = dict(os.environ, PATH=f"{tools}{os.pathsep}{os.environ['PATH']}", GIT_PAGER="cat")

        def staged():
            printed = pin_refresh.APPLY.format(pr=230, run=4242, head=built_on)
            script = printed[printed.index("```bash\n") + 8:printed.index("\n```\n")]
            done = subprocess.run(["bash", "-c", script], cwd=repo, env=environment, capture_output=True, text=True)
            names = subprocess.run(git + ["diff", "--cached", "--name-only"], check=True, capture_output=True, text=True)
            return names.stdout.split(), done.stderr

        (repo / "values.yaml").write_text("renovate moved on\n")
        subprocess.run(git + ["add", "."], check=True)
        subprocess.run(git + ["commit", "-q", "-m", "a later head"], check=True)
        names, errors = staged()
        self.assertEqual(([], f"HEAD is not {built_on}, the commit this patch was built on.\n"), (names, errors))
        self.assertEqual("old\n", (repo / "lock.json").read_text())
        subprocess.run(git + ["reset", "-q", "--hard", built_on], check=True)
        names, errors = staged()
        self.assertEqual((["lock.json"], "refreshed\n"), (names, (repo / "lock.json").read_text()), errors)

    def test_stale_tools_are_found_from_the_checksum_keys(self):
        tools = {"helm": tool("v4.3.2"), "helmfile": tool("v1.8.5", keys="v1.8.4"), "kubeconform": tool("v0.8.0")}
        del tools["kubeconform"]["sha256"]["v0.8.0/linux-arm64"]
        self.assertEqual({"helmfile": ["v1.8.4"], "kubeconform": []}, pin_refresh.stale_tools(tools))
        real = json.loads((ROOT / pin_refresh.TOOLS_LOCK).read_text())["tools"]
        self.assertEqual({}, pin_refresh.stale_tools(real))
        self.assertEqual(4, len(pin_refresh.chart_versions(ROOT)))

    def test_the_commands_are_the_documented_ones_and_exist(self):
        for command in (pin_refresh.REFRESH_TOOL, pin_refresh.REFRESH_CHARTS, pin_refresh.WRITE_INVENTORY):
            self.assertEqual(sys.executable, command[0])
            self.assertTrue((ROOT / command[1]).is_file(), command[1])
        self.assertEqual(["scripts/demo/chart_objects.py", "--write"], pin_refresh.WRITE_INVENTORY[-2:])


class ChangelogTests(unittest.TestCase):
    BULLET = pin_refresh.entry([("chart", "opensearch", "3.10.0", "3.11.0"), ("chart", "opensearch-dashboards", "3.10.0", "3.11.0"),
                                ("tool", "helm", "v4.3.2", "v4.3.3")], 7)

    def test_several_moves_make_one_wrapped_entry(self):
        self.assertEqual("- The opensearch chart pin moves from 3.10.0 to 3.11.0, the\n"
                         "  opensearch-dashboards chart pin moves from 3.10.0 to 3.11.0 and the pinned\n"
                         "  helm moves from v4.3.2 to v4.3.3\n"
                         "  ([#7](https://github.com/jaegertracing/jaeger-demo/pull/7)).\n", self.BULLET)

    def test_an_existing_category_of_today_gets_the_entry_as_its_last_bullet(self):
        text = pin_refresh.add_entry(CHANGELOG, self.BULLET, "2026-12-01")
        self.assertIn("  ([#2](https://github.com/jaegertracing/jaeger-demo/pull/2)).\n" + self.BULLET + "\n### Fixed\n", text)
        self.assertEqual([], changelog_check.parse(text)[0])
        self.assertEqual(text.count("### Changed"), 2)

    def test_a_missing_category_is_added_in_the_usual_order(self):
        without = CHANGELOG.replace("### Changed\n\n- A changed thing\n  ([#2](https://github.com/jaegertracing/jaeger-demo/pull/2)).\n\n", "", 1)
        text = pin_refresh.add_entry(without, self.BULLET, "2026-12-01")
        self.assertIn("pull/1)).\n\n### Changed\n\n" + self.BULLET + "\n### Fixed\n", text)
        last = without.replace("\n### Fixed\n\n- A fixed thing.\n", "", 1)
        text = pin_refresh.add_entry(last, self.BULLET, "2026-12-01")
        self.assertIn("pull/1)).\n\n### Changed\n\n" + self.BULLET + "\n## 2026-11-30\n", text)
        self.assertEqual([], changelog_check.parse(text)[0])

    def test_a_category_that_ends_the_file_gets_the_entry_too(self):
        only = "# Changelog\n\n## 2026-12-01\n\n### Changed\n\n- One.\n"
        self.assertEqual(only + self.BULLET, pin_refresh.add_entry(only, self.BULLET, "2026-12-01"))

    def test_a_file_without_a_final_newline_and_an_empty_category_keep_the_layout(self):
        self.assertEqual("# Changelog\n\n## 2026-12-01\n\n### Changed\n\n- One.\n" + self.BULLET,
                         pin_refresh.add_entry("# Changelog\n\n## 2026-12-01\n\n### Changed\n\n- One.", self.BULLET, "2026-12-01"))
        empty = "# Changelog\n\n## 2026-12-01\n\n### Changed\n\n### Fixed\n\n- One.\n"
        self.assertEqual("# Changelog\n\n## 2026-12-01\n\n### Changed\n\n" + self.BULLET + "\n### Fixed\n\n- One.\n",
                         pin_refresh.add_entry(empty, self.BULLET, "2026-12-01"))

    def test_a_newer_top_date_is_used_instead_of_adding_an_older_one(self):
        text = pin_refresh.add_entry(CHANGELOG, self.BULLET, "2026-11-30")
        self.assertEqual([], changelog_check.parse(text)[0])
        self.assertLess(text.index(self.BULLET), text.index("## 2026-11-30"))
        with self.assertRaisesRegex(pin_refresh.Failed, "no dated heading"):
            pin_refresh.add_entry("# Changelog\n", self.BULLET, "2026-12-01")


class WorkflowTests(unittest.TestCase):
    """The job that runs the refresh can read the repository and nothing else."""

    def setUp(self):
        self.source = WORKFLOW.read_text()
        self.workflow = yaml.safe_load(self.source)
        self.job = self.workflow["jobs"]["patch"]

    def test_the_workflow_reads_only_and_never_runs_with_the_base_repository_token(self):
        self.assertEqual({"contents": "read"}, self.workflow["permissions"])
        # The refresh is piped into the summary. Without pipefail the step would pass when the script fails.
        self.assertEqual({"run": {"shell": "bash"}}, self.workflow["defaults"])
        self.assertTrue(all("shell" not in step for step in self.job["steps"]))
        self.assertNotIn("permissions", self.job)
        self.assertNotIn("secrets.", self.source)
        self.assertNotIn("pull_request_target", self.source)
        self.assertEqual(["pull_request"], list(self.workflow[True]))
        for forbidden in ("git push", "git commit", "gh pr", "gh api"):
            self.assertNotIn(forbidden, "\n".join(str(step.get("run", "")) for step in self.job["steps"]))

    def test_it_runs_for_the_bots_pull_requests_that_change_a_pin_with_a_second_location(self):
        self.assertEqual("github.event.pull_request.user.login == 'renovate-bot'", self.job["if"])
        self.assertEqual(["helmfile.yaml", "examples/oci/deploy-all.sh", "examples/otel-demo/deploy-all.sh",
                          pin_refresh.TOOLS_LOCK, "scripts/demo/jaeger-chart.sh"], self.workflow[True]["pull_request"]["paths"])
        for path in self.workflow[True]["pull_request"]["paths"]:
            self.assertTrue((ROOT / path).is_file(), path)
        self.assertIsInstance(self.job["timeout-minutes"], int)

    def test_the_patch_is_built_on_the_pull_request_head_without_stored_credentials(self):
        checkout = self.job["steps"][0]
        self.assertRegex(checkout["uses"], r"^actions/checkout@[0-9a-f]{40}$")
        self.assertEqual({"ref": "${{ github.event.pull_request.head.sha }}", "persist-credentials": False}, checkout["with"])
        for step in self.job["steps"]:
            if "uses" in step:
                self.assertRegex(step["uses"], r"^actions/(checkout|upload-artifact)@[0-9a-f]{40}$")
            # Values of the event reach a script through the environment, never by interpolation.
            self.assertNotIn("${{", str(step.get("run", "")), step.get("name"))

    def test_the_patch_is_the_tracked_diff_and_is_uploaded_only_when_it_exists(self):
        refresh, upload = self.job["steps"][-2:]
        self.assertIn('python3 scripts/demo/pin_refresh.py --pr "$PR_NUMBER" --run "$GITHUB_RUN_ID" | tee -a "$GITHUB_STEP_SUMMARY"\n',
                      refresh["run"])
        self.assertIn('git diff --binary > "$RUNNER_TEMP/pin-refresh.patch"', refresh["run"])
        self.assertEqual("steps.refresh.outputs.patch == 'true'", upload["if"])
        self.assertEqual({"name": "pin-refresh-patch", "path": "${{ runner.temp }}/pin-refresh.patch",
                          "if-no-files-found": "error", "retention-days": 14}, upload["with"])
        self.assertIn("--name pin-refresh-patch ", pin_refresh.APPLY)
        self.assertIn("/pin-refresh.patch", pin_refresh.APPLY)


class DocumentationTests(unittest.TestCase):
    """CONTRIBUTING.md describes the job, the artifact and the commands that exist."""

    def setUp(self):
        text = (ROOT / "CONTRIBUTING.md").read_text()
        start = text.index("## Completing a Renovate update")
        self.section = text[start:text.index("\n## ", start + 1)]
        self.workflow = yaml.safe_load(WORKFLOW.read_text())

    def test_the_procedure_names_the_job_the_artifact_and_the_files_of_the_patch(self):
        job = self.workflow["jobs"]["patch"]
        self.assertEqual("Pin refresh patch", job["name"])
        self.assertIn(f"`{job['name']}` job", self.section)
        self.assertIn("[pin-refresh.yml](.github/workflows/pin-refresh.yml)", self.section)
        self.assertIn(f"artifact `{job['steps'][-1]['with']['name']}`", self.section)
        self.assertIn("`python3 scripts/demo/pin_refresh.py`", self.section)
        for name in pin_refresh.ALLOWED:
            self.assertIn(f"`{name}`", self.section, name)
        for path in self.workflow[True]["pull_request"]["paths"]:
            self.assertIn(f"`{path.rsplit('/', 1)[-1] if path.endswith('deploy-all.sh') else path}`", self.section, path)

    def test_the_documented_commands_are_the_ones_the_job_prints(self):
        printed = pin_refresh.APPLY.format(pr="<number>", run="<run>", head="<commit>")
        commands = printed[printed.index("```bash\n") + 8:printed.index("\n```\n")].splitlines()
        self.assertEqual(12, len(commands))
        for command in commands:
            self.assertIn("   " + command + "\n", self.section, command)

    def test_the_table_names_each_command_the_job_runs(self):
        python = sys.executable
        for command in (pin_refresh.REFRESH_CHARTS, pin_refresh.WRITE_INVENTORY, pin_refresh.REFRESH_TOOL + ["<tool>"]):
            self.assertIn("`" + " ".join("python3" if word == python else word for word in command) + "`", self.section)


if __name__ == "__main__":
    unittest.main()
