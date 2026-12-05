#!/usr/bin/env python3
# Copyright (c) 2026 The Jaeger Authors.
# SPDX-License-Identifier: Apache-2.0

"""Refresh the second locations that a chart or tool version update leaves stale.

The `Pin refresh patch` workflow runs this on the head of a Renovate pull request and
attaches the resulting diff as a patch (CONTRIBUTING.md#completing-a-renovate-update).
It changes files in the working tree only: no commit, no push, no credential.

1. The checksums of each tool in helmfile-tools.lock.json whose keys name another version.
2. The chart archive lock, from the publishers' indexes.
3. The chart object inventory, rendered with the pinned tools.
4. A CHANGELOG.md entry that names each moved pin, unless the changelog links the pull request.

The run fails when a command fails or when a file outside those four changed.
"""

import argparse
import datetime
import json
from pathlib import Path
import re
import subprocess
import sys
import textwrap

import chart_archives
import chart_objects
import changelog_check
import helmfile_tools

ROOT = Path(__file__).resolve().parents[2]
TOOLS_LOCK = "scripts/demo/helmfile-tools.lock.json"
INVENTORY = "ops/rbac/chart-objects.json"
CHANGELOG = changelog_check.CHANGELOG
ALLOWED = (CHANGELOG, INVENTORY, chart_archives.LOCK, TOOLS_LOCK)
PULLS = "https://github.com/jaegertracing/jaeger-demo/pull/"
CATEGORY = "Changed"
ARCHIVE = re.compile(rf"(.+)-({chart_archives.VERSION})\.tgz")
REFRESH_TOOL = [sys.executable, "scripts/demo/helmfile_tools.py", "refresh"]
REFRESH_CHARTS = [sys.executable, "scripts/utils/update-chart-archives.py"]
WRITE_INVENTORY = [sys.executable, "scripts/demo/helmfile_tools.py", "run", "--",
                   sys.executable, "scripts/demo/chart_objects.py", "--write"]
APPLY = """
Read the patch before you commit it. It was built on commit {head}, the head of the pull request at the time of
this run. The commands apply nothing when the branch is at another commit: if Renovate has updated the pull request
since, use the summary of its latest `Pin refresh` run.

```bash
bash -euo pipefail <<'EOF'
gh pr checkout {pr}
if [ "$(git rev-parse HEAD)" != {head} ]; then
  echo "HEAD is not {head}, the commit this patch was built on." >&2
  exit 1
fi
dir=$(mktemp -d)
gh run download {run} --repo jaegertracing/jaeger-demo --name pin-refresh-patch --dir "$dir"
git apply --stat "$dir/pin-refresh.patch"
git apply --index "$dir/pin-refresh.patch"
EOF
git diff --cached
```

Then commit with `git commit -s`, run the checks and push: CONTRIBUTING.md, "Completing a Renovate update"."""


class Failed(Exception):
    """A refresh command failed or changed a file it does not own."""


def execute(root, command):
    """Run one refresh command in the checkout. Returns its exit status.

    All of its output goes to the job log on stderr, so that stdout holds the summary only.
    """
    done = subprocess.run(command, cwd=root, check=False, capture_output=True, text=True)
    sys.stderr.write(done.stdout + done.stderr)
    return done.returncode


def stale_tools(tools):
    """{tool: the versions its checksum keys name} for each tool whose keys are not its pinned version's."""
    stale = {}
    for name, entry in tools.items():
        wanted = {f"{entry['version']}/{system}" for system in helmfile_tools.PLATFORMS}
        if set(entry["sha256"]) != wanted:
            stale[name] = sorted({key.split("/")[0] for key in entry["sha256"]} - {entry["version"]})
    return stale


def chart_versions(root):
    """{chart: version} from the archive names of the chart lock."""
    names = json.loads((root / chart_archives.LOCK).read_text())["charts"]
    return dict(ARCHIVE.fullmatch(name).groups() for name in names)


def refresh(root, run=execute):
    """Run the refresh commands. Returns (moves, notes): moves are (kind, name, old, new)."""
    moves, notes = [], []
    tools = json.loads((root / TOOLS_LOCK).read_text())["tools"]
    for name, old in stale_tools(tools).items():
        if run(root, REFRESH_TOOL + [name]):
            raise Failed(f"helmfile_tools.py refresh {name} failed")
        moves.append(("tool", name, " and ".join(old) or "no checksums", tools[name]["version"]))
    before = chart_versions(root)
    if run(root, REFRESH_CHARTS):
        raise Failed("update-chart-archives.py failed")
    after = chart_versions(root)
    moves += [("chart", name, before.get(name, "no pin"), version)
              for name, version in sorted(after.items()) if before.get(name) != version]
    code = run(root, WRITE_INVENTORY)
    # --write returns this status after it has written the inventory, when only the CRD names differ from the
    # grant, which a person reviews. Every other non-zero status is a run that may not have written it.
    drift = code == chart_objects.CRD_DRIFT_ONLY
    if code and not drift:
        raise Failed("chart_objects.py --write failed")
    if drift:
        notes.append("The rendered CRD names differ from the deployer role's named grant. Change the grant before "
                     "merging: docs/deployer-access.md#changing-the-role.")
    return moves, notes


def sentence(moves):
    parts = [f"the {name} chart pin moves from {old} to {new}" if kind == "chart"
             else f"the pinned {name} moves from {old} to {new}" for kind, name, old, new in moves]
    text = ", ".join(parts[:-1]) + (" and " if parts[:-1] else "") + parts[-1]
    return text[0].upper() + text[1:]


def entry(moves, pr):
    """One changelog bullet in the file's wrapping, with the pull request link on its own line."""
    body = textwrap.fill(sentence(moves), width=80, initial_indent="- ", subsequent_indent="  ",
                         break_long_words=False, break_on_hyphens=False)
    return f"{body}\n  ([#{pr}]({PULLS}{pr})).\n"


def add_entry(text, bullet, today):
    """Return the changelog with the bullet under today's date and the Changed category."""
    lines = (text if text.endswith("\n") else text + "\n").splitlines(keepends=True)
    dates = [i for i, line in enumerate(lines) if changelog_check.DATE_HEADING.match(line.rstrip("\n"))]
    if not dates:
        raise Failed(f"{CHANGELOG} has no dated heading")
    top = changelog_check.DATE_HEADING.match(lines[dates[0]].rstrip("\n")).group(1)
    if top < today:
        return "".join(lines[:dates[0]] + [f"## {today}\n", "\n", f"### {CATEGORY}\n", "\n", bullet, "\n"] + lines[dates[0]:])
    end = dates[1] if len(dates) > 1 else len(lines)
    headings = [(i, lines[i][4:].strip()) for i in range(dates[0] + 1, end) if lines[i].startswith("### ")]
    existing = [i for i, name in headings if name == CATEGORY]
    if existing:
        # After the category's last line, before the blank line that closes it.
        at = min([i for i, _name in headings if i > existing[0]] + [end])
        while not lines[at - 1].strip():
            at -= 1
        first = ["\n"] if at == existing[0] + 1 else []
        return "".join(lines[:at] + first + [bullet] + lines[at:])
    order = changelog_check.CATEGORIES
    later = [i for i, name in headings if name in order and order.index(name) > order.index(CATEGORY)]
    at = later[0] if later else end
    return "".join(lines[:at] + [f"### {CATEGORY}\n", "\n", bullet, "\n"] + lines[at:])


def changed_files(root):
    """Every path that differs from HEAD, new files included, so that nothing outside the patch goes unseen."""
    done = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=root, check=True,
                          capture_output=True, text=True)
    return sorted(line[3:] for line in done.stdout.splitlines())


def head_commit(root):
    """The commit the refresh ran on. A patch built on it must not be applied to a later head of the pull request."""
    done = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def main(argv=None, root=ROOT, run=execute, changed=changed_files, today=None, out=sys.stdout, head=head_commit):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--pr", required=True, type=int, help="the pull request number the changelog entry links")
    parser.add_argument("--run", type=int, help="the workflow run that uploads the patch; prints how to apply it")
    args = parser.parse_args(argv)
    today = today or datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    try:
        moves, notes = refresh(root, run)
        path = root / CHANGELOG
        text = path.read_text()
        linked = f"]({PULLS}{args.pr})" in text
        if moves and not linked:
            path.write_text(add_entry(text, entry(moves, args.pr), today))
        files = changed(root)
        unexpected = [name for name in files if name not in ALLOWED]
        if unexpected:
            raise Failed("the refresh changed a file it does not own: " + ", ".join(unexpected))
    except Failed as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    if not files:
        print("Nothing is stale: the locks, the inventory and the changelog need no refresh.", file=out)
        for note in notes:
            print("\n" + note, file=out)
        return 0
    print("The refresh changed:\n", file=out)
    for name in files:
        print(f"- `{name}`", file=out)
    for kind, name, old, new in moves:
        print(f"- {kind} `{name}`: {old} to {new}", file=out)
    if moves and not linked:
        print(f"\nThe `{CHANGELOG}` entry names the pins only. Say what the next deployment replaces before "
              "you push, and move it if the merge lands on another UTC date.", file=out)
    for note in notes:
        print("\n" + note, file=out)
    if args.run:
        print(APPLY.format(pr=args.pr, run=args.run, head=head(root)), file=out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
