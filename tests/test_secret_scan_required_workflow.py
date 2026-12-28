"""Run the shared secret scan's own steps against disposable repositories."""
from __future__ import annotations

import hashlib
import os
import platform
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path


WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "secret-scan-required.yml"
TEXT = WORKFLOW.read_text()


def step_script(name: str) -> str:
    step = TEXT.split(f"      - name: {name}\n", 1)[1].split("\n      - ", 1)[0]
    return textwrap.dedent(step.split("        run: |\n", 1)[1])


def matching_text(seed: str) -> str:
    return 'api_key = "' + hashlib.sha256(seed.encode()).hexdigest() + '"\n'


def run(args, cwd, env=None):
    return subprocess.run(args, cwd=cwd, env=env, text=True, capture_output=True, check=False)


@unittest.skipUnless(sys.platform == "linux" and platform.machine() == "x86_64",
                     "the pinned gitleaks download is for Linux on x86-64")
class SecretScanBehavior(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        tools = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tools.cleanup)
        cls.pins = dict(re.findall(r"^      (GITLEAKS_\w+): (\S+)$", TEXT, re.M))
        env = {**os.environ, **cls.pins, "RUNNER_TEMP": tools.name}
        result = run(["bash", "-eo", "pipefail", "-c", step_script("Install checksum-verified gitleaks")], tools.name, env)
        if result.returncode != 0:
            raise RuntimeError("gitleaks could not be installed: " + result.stderr)
        cls.gitleaks = Path(tools.name) / "gitleaks"

    def setUp(self) -> None:
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.repo = Path(root.name) / "repo"
        self.repo.mkdir()
        self.temp = Path(root.name) / "temp"
        self.temp.mkdir()
        (self.temp / "gitleaks").symlink_to(self.gitleaks)
        self.git("init", "--quiet", "--initial-branch=main")
        self.commit("shared.txt", "base\n")
        self.git("checkout", "--quiet", "-b", "change")

    def git(self, *args: str, allowed=(0,)) -> str:
        result = run(["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid",
                      "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args], self.repo)
        self.assertIn(result.returncode, allowed, f"git {args[0]}: {result.stderr}")
        return result.stdout.strip()

    def commit(self, path: str, text: str) -> str:
        (self.repo / path).write_text(text)
        self.git("add", "--all")
        self.git("commit", "--quiet", "--message", "fixture")
        return self.git("rev-parse", "HEAD")

    def scan(self, base: str = "main", head: str = "change"):
        env = {**os.environ, "RUNNER_TEMP": str(self.temp), "BASE": base, "HEAD": head}
        return run(["bash", "-eo", "pipefail", "-c", step_script("Scan the commits this change adds")], self.repo, env)

    def assert_found(self, result, *paths: str) -> None:
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("Possible secrets found.", result.stdout)
        for path in paths:
            self.assertIn(f":{path}:generic-api-key:", result.stdout)

    def assert_stopped(self, result, message: str) -> None:
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn(message, result.stdout)

    def assert_clean(self, result) -> None:
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("No secrets found", result.stdout)

    def test_a_clean_change_passes(self) -> None:
        self.commit("code.ts", "export {};\n")
        self.assert_clean(self.scan())

    def test_a_new_secret_fails_without_printing_it(self) -> None:
        text = matching_text("new")
        self.commit("code.ts", text)
        result = self.scan()
        self.assert_found(result, "code.ts")
        value = text.split('"')[1]
        written = [result.stdout, result.stderr, *((self.temp / name).read_text() for name in ["report.json", "scan.log"])]
        for start in range(len(value) - 11):
            for output in written:
                self.assertNotIn(value[start:start + 12], output)

    def test_it_works_from_the_checkout_and_references_the_workflow_uses(self) -> None:
        clean = self.commit("code.ts", "export {};\n")
        leaking = self.commit("later.ts", matching_text("later"))
        base = self.git("rev-parse", "main")
        checkout = self.repo.parent / "checkout"
        self.git("clone", "--quiet", "--no-checkout", str(self.repo), str(checkout))
        self.repo = checkout
        self.git("checkout", "--quiet", "--detach", leaking)
        self.git("branch", "--quiet", "--delete", "--force", "change")
        for reference in ["refs/remotes/origin/main", base]:
            with self.subTest(reference=reference):
                self.assert_clean(self.scan(base=reference, head=clean))
                self.assert_found(self.scan(base=reference, head=leaking), "later.ts")

    def test_a_secret_removed_later_in_the_change_still_fails(self) -> None:
        self.commit("code.ts", matching_text("removed"))
        self.commit("code.ts", "export {};\n")
        self.assert_found(self.scan(), "code.ts")

    def test_a_secret_already_on_the_base_does_not_block_new_work(self) -> None:
        self.git("checkout", "--quiet", "main")
        self.commit("old.ts", matching_text("old"))
        self.git("checkout", "--quiet", "-B", "change")
        self.commit("code.ts", "export {};\n")
        self.assert_clean(self.scan())

    def test_bringing_the_base_into_the_change_does_not_report_the_base(self) -> None:
        self.commit("code.ts", "export {};\n")
        self.git("checkout", "--quiet", "main")
        self.commit("old.ts", matching_text("old"))
        self.git("checkout", "--quiet", "change")
        self.git("merge", "--quiet", "--no-edit", "main")
        self.assert_clean(self.scan())

    def start_merge(self) -> None:
        self.commit("shared.txt", "change\n")
        self.git("checkout", "--quiet", "main")
        self.commit("shared.txt", "main\n")
        self.git("checkout", "--quiet", "change")
        self.git("merge", "--quiet", "--no-commit", "main", allowed=(1,))

    def test_a_secret_added_only_in_a_merge_commit_fails(self) -> None:
        self.start_merge()
        (self.repo / "shared.txt").write_text("both\n")
        self.commit("added.ts", matching_text("merge"))
        self.assert_found(self.scan(), "added.ts")

    def test_a_secret_added_while_resolving_a_conflict_fails(self) -> None:
        self.start_merge()
        self.commit("shared.txt", matching_text("conflict"))
        self.assert_found(self.scan(), "b/shared.txt")

    def test_the_change_cannot_hide_its_own_secret(self) -> None:
        (self.repo / ".gitattributes").write_text("* -diff\n")
        (self.repo / ".gitleaks.toml").write_text('[allowlist]\npaths = [".*"]\n')
        first = self.commit("code.ts", matching_text("hidden").rstrip() + " # gitleaks:allow\n")
        self.commit(".gitleaksignore", f"{first}:code.ts:generic-api-key:1\n")
        self.assert_found(self.scan(), "code.ts")

    def test_a_file_git_takes_for_binary_is_still_read(self) -> None:
        self.commit("data.txt", "\0\n" + matching_text("binary"))
        self.assert_found(self.scan(), "data.txt")

    def test_a_file_git_takes_for_binary_is_read_in_a_merge_commit_too(self) -> None:
        self.start_merge()
        (self.repo / "shared.txt").write_text("both\n")
        self.commit("data.txt", "\0\n" + matching_text("binary merge"))
        self.assert_found(self.scan(), "data.txt")

    def test_real_binary_files_pass(self) -> None:
        noise = b"".join(hashlib.sha512(str(n).encode()).digest() for n in range(40_000))
        (self.repo / "image.bin").write_bytes(noise)
        self.commit("code.ts", "export {};\n")
        self.assert_clean(self.scan())
        (self.repo / "image.bin").write_bytes(noise[::-1])
        self.commit("later.ts", matching_text("after a binary"))
        self.assert_found(self.scan(), "later.ts")

    def test_an_exception_works_once_it_is_on_the_base(self) -> None:
        self.commit("code.ts", matching_text("reviewed"))
        reported = self.scan()
        self.assert_found(reported, "code.ts")
        fingerprint = next(line for line in reported.stdout.splitlines() if ":code.ts:" in line)
        self.git("checkout", "--quiet", "main")
        self.commit(".gitleaksignore", fingerprint + "\n")
        self.git("checkout", "--quiet", "change")
        self.assert_clean(self.scan())
        self.commit("code.ts", matching_text("another"))
        self.assert_found(self.scan(), "code.ts")

    def test_an_unreadable_base_change_or_commit_stops_the_scan(self) -> None:
        self.commit("code.ts", "one\n")
        self.commit("code.ts", "two\n")
        self.assert_stopped(self.scan(base="missing"), "The base branch cannot be read.")
        self.assert_stopped(self.scan(base=""), "The base branch cannot be read.")
        self.assert_stopped(self.scan(head="missing"), "The change cannot be read.")
        blob = self.git("rev-parse", "HEAD~1:code.ts")
        (self.repo / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
        self.assert_stopped(self.scan(), "Git cannot read every commit in this change.")

    def test_exceptions_that_cannot_be_looked_up_stop_the_scan(self) -> None:
        self.commit("code.ts", "export {};\n")
        tree = self.git("rev-parse", "main^{tree}")
        (self.repo / ".git" / "objects" / tree[:2] / tree[2:]).unlink()
        self.assert_stopped(self.scan(), "The base branch cannot be listed.")

    def test_a_merge_of_three_branches_stops_the_scan(self) -> None:
        for name in ["one", "two"]:
            self.git("checkout", "--quiet", "-b", name, "main")
            self.commit(name, name + "\n")
        self.git("checkout", "--quiet", "change")
        self.commit("code.ts", "export {};\n")
        self.git("merge", "--quiet", "--no-edit", "one", "two")
        self.assert_stopped(self.scan(), "A merge with three or more parents cannot be scanned.")

    def test_a_scanner_error_is_not_a_pass(self) -> None:
        self.commit("code.ts", "export {};\n")
        (self.temp / "gitleaks").unlink()
        (self.temp / "gitleaks").write_text("#!/bin/sh\nexit 1\n")
        (self.temp / "gitleaks").chmod(0o755)
        self.assert_stopped(self.scan(), "The scanner did not finish.")


class SecretScanWorkflow(unittest.TestCase):
    def test_it_runs_on_every_pull_request_and_merge_queue_entry(self) -> None:
        triggers = [line for line in TEXT.split("\non:\n")[1].split("\n\n")[0].split("\n") if "#" not in line]
        self.assertEqual(triggers, [
            "  pull_request:",
            "    types: [opened, synchronize, reopened, edited]",
            "  merge_group:",
        ])
        self.assertNotRegex(TEXT, r"(?m)^\s+(if|paths|paths-ignore|branches|continue-on-error):")

    def test_it_compares_the_change_with_its_base_branch_or_merge_queue_base(self) -> None:
        head = "${{ github.event.pull_request.head.sha || github.event.merge_group.head_sha }}"
        self.assertIn(f"          ref: {head}\n          fetch-depth: 0\n", TEXT)
        self.assertIn(f"          HEAD: {head}\n", TEXT)
        self.assertIn(
            "          BASE: ${{ github.event.pull_request && format('refs/remotes/origin/{0}', "
            "github.event.pull_request.base.ref) || github.event.merge_group.base_sha }}\n",
            TEXT,
        )

    def test_it_is_read_only_and_uses_no_secrets(self) -> None:
        self.assertEqual(TEXT.count("permissions:"), 1)
        self.assertIn("permissions:\n  contents: read\n", TEXT)
        self.assertNotIn("${{ secrets.", TEXT)
        self.assertNotIn("github.token", TEXT)
        self.assertIn("persist-credentials: false", TEXT)

    def test_actions_are_pinned_and_event_values_never_reach_a_script(self) -> None:
        for action in re.findall(r"uses:\s*(\S+)", TEXT):
            self.assertRegex(action, r"^[^@]+@[0-9a-f]{40}$")
        for name in ["Install checksum-verified gitleaks", "Scan the commits this change adds"]:
            self.assertNotIn("${{", step_script(name))


if __name__ == "__main__":
    unittest.main()
