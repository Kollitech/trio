"""team build ends in git: test detection, failing tests trigger a fix round, the full diff is saved, and --pr
(refusals and the success path against a local bare repo with a stub `gh`)."""
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from helpers import IsolatedCase, BIN, make_custom_stub

posix_only = unittest.skipIf(os.name == "nt", "the test command is a POSIX shell line")


def load_team():
    loader = importlib.machinery.SourceFileLoader("team_under_test", str(BIN / "team"))
    spec = importlib.util.spec_from_loader("team_under_test", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


# a builder: the first call adds a.txt and commits it, a call whose prompt says the tests fail adds fixed.flag
BUILDER = r'''
import os, subprocess, sys
argv = sys.argv[1:]
prompt = open(argv[argv.index("--prompt-file") + 1], encoding="utf-8").read() if "--prompt-file" in argv else sys.stdin.read()
log = os.environ.get("STUB_PROMPT_LOG")
if log:
    open(log, "a", encoding="utf-8").write("=== grok\n" + prompt + "\n")
def commit(name):
    open(name, "w").write("x\n")
    g = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(g + ["add", "-f", name], check=True)
    subprocess.run(g + ["commit", "-q", "-m", "add " + name], check=True)
if "--permission-mode" in argv and argv[argv.index("--permission-mode") + 1] == "auto":
    if "The tests fail" in prompt:
        commit("fixed.flag")
        print("Fixed it.")
    elif not os.environ.get("STUB_NO_COMMIT"):
        commit("a.txt")
        print("Built it.\nCo-Authored-By: Someone <x@example.com>\nGenerated with a tool")
    else:
        print("Built it, left uncommitted.")
else:
    print("stub answer from grok")
'''

GH = r'''
import os, sys
a = sys.argv[1:]
open(os.environ["GH_LOG"], "a", encoding="utf-8").write(" ".join(a) + "\n")
if "--body-file" in a:
    open(os.environ["GH_BODY"], "w", encoding="utf-8").write(open(a[a.index("--body-file") + 1], encoding="utf-8").read())
print("https://github.com/example/repo/pull/7")
'''

CHECK = "import os, sys\nsys.exit(0 if os.path.exists('fixed.flag') else 1)\n"


class DetectTests(IsolatedCase):
    def setUp(self):
        super().setUp()
        self.team = load_team()

    def detect(self, files):
        d = self.tmp / ("w%d" % len(list(self.tmp.iterdir())))
        d.mkdir()
        for f, c in files.items():
            (d / f).parent.mkdir(parents=True, exist_ok=True)
            (d / f).write_text(c)
        return self.team.detect_test_cmd(d)

    def test_unittest_when_pytest_is_not_importable(self):
        real = importlib.util.find_spec
        importlib.util.find_spec = lambda name, *a: None if name == "pytest" else real(name, *a)
        try:
            found = self.detect({"tests/test_a.py": "import unittest\n"})
        finally:
            importlib.util.find_spec = real
        self.assertEqual(found[0], "python3 -m unittest discover -s tests")

    def test_pytest_first_when_importable(self):
        real = importlib.util.find_spec
        importlib.util.find_spec = lambda name, *a: object() if name == "pytest" else real(name, *a)
        try:
            found = self.detect({"tests/test_a.py": "x = 1\n"})
        finally:
            importlib.util.find_spec = real
        self.assertEqual(found[0], "python3 -m pytest -q")

    def test_npm_needs_a_real_test_script(self):
        self.make_npm = lambda: make_custom_stub(self.stubdir, "npm", "import sys")
        self.make_npm()
        found = self.detect({"package.json": json.dumps({"scripts": {"test": "jest"}})})
        self.assertEqual(found[0], "npm test")
        default = {"scripts": {"test": 'echo "Error: no test specified" && exit 1'}}
        self.assertIsNone(self.detect({"package.json": json.dumps(default)}))

    def test_make_cargo_go_and_none(self):
        for n in ("make", "cargo", "go"):
            make_custom_stub(self.stubdir, n, "import sys")
        self.assertEqual(self.detect({"Makefile": "all:\n\techo\ntest:\n\techo t\n"})[0], "make test")
        self.assertEqual(self.detect({"Cargo.toml": "[package]\n"})[0], "cargo test")
        self.assertEqual(self.detect({"go.mod": "module x\n"})[0], "go test ./...")
        self.assertIsNone(self.detect({"README.md": "hi\n"}))
        self.assertIsNone(self.detect({"Makefile": "all:\n\techo\n"}))

    def test_env_command_wins(self):
        os.environ["TRIO_TEST_CMD"] = "make check"
        self.assertEqual(self.detect({"README.md": "x"})[0], "make check")

    def test_none_is_not_a_failure(self):
        d = self.tmp / "empty"
        d.mkdir()
        res = self.team.run_tests(d)
        self.assertEqual(res["status"], "none")
        self.assertEqual(self.team.tests_section(res), ["## Tests", "no tests found"])

    @posix_only
    def test_pass_fail_timeout_and_tail(self):
        d = self.tmp / "w"
        d.mkdir()
        os.environ["TRIO_TEST_CMD"] = "echo ok"
        self.assertEqual(self.team.run_tests(d)["status"], "PASS")
        os.environ["TRIO_TEST_CMD"] = "i=0; while [ $i -lt 200 ]; do echo line$i; i=$((i+1)); done; exit 1"
        res = self.team.run_tests(d)
        self.assertEqual(res["status"], "FAIL")
        lines = res["tail"].splitlines()
        self.assertEqual((len(lines), lines[-1]), (80, "line199"))
        os.environ["TRIO_TEST_CMD"] = "sleep 20"
        os.environ["TRIO_TEST_TIMEOUT"] = "1"
        self.assertEqual(self.team.run_tests(d)["status"], "FAIL")

    def test_body_loses_attribution_lines(self):
        body = self.team.clean_body("Built it.\nCo-Authored-By: X <x@y>\nGenerated with a tool\n🤖 made\nkept")
        self.assertEqual(body, "Built it.\nkept")


@posix_only
class BuildGitTests(IsolatedCase):
    stubs = ("claude", "gemini")

    def setUp(self):
        super().setUp()
        make_custom_stub(self.stubdir, "grok", BUILDER)
        os.environ["STUB_PROMPT_LOG"] = str(self.tmp / "prompts.log")
        os.environ["TRIO_TEST_CMD"] = '"%s" check.py' % sys.executable
        self.repo = self.git_repo("proj", {"main.py": "x = 1\n", "check.py": CHECK, "README.md": "# d\n"})

    def build(self, *extra, repo=None, env=None, task="add a helper\nsecond line"):
        return self.run_script("team", "-C", str(repo or self.repo), "--kind", "build", "--lead", "grok",
                               "--reviewer", "gemini", "-q", *extra, "--", task, env=env,
                               timeout=120)

    def where(self, out):
        return {l.split("  ")[0].split(" ")[0] if not l.startswith("full diff") else "full diff":
                l.split(None, 1)[1].strip() if not l.startswith("full diff") else l[len("full diff"):].strip()
                for l in out.splitlines() if l.startswith(("branch ", "worktree ", "full diff"))}

    def test_failing_tests_trigger_a_fix_round_even_when_the_reviewer_passes(self):
        r = self.build()
        self.assertEqual(r.returncode, 0, r.stderr)
        prompts = (self.tmp / "prompts.log").read_text()
        self.assertEqual(prompts.count("=== grok"), 2)               # build + one fix round
        self.assertIn("## The tests fail", prompts)
        self.assertIn("## Tests", r.stdout)
        self.assertIn("→  PASS", r.stdout)                           # fixed.flag now exists
        self.assertIn("fixed.flag", r.stdout)                        # the diff stat includes the fix
        diff = Path(self.where(r.stdout)["full diff"])
        self.assertIn("fixed.flag", diff.read_text())

    def test_no_rounds_leaves_the_failure_visible(self):
        r = self.build("--rounds", "0")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("→  FAIL", r.stdout)
        self.assertEqual((self.tmp / "prompts.log").read_text().count("=== grok"), 1)

    def test_no_tests_found_is_said_plainly(self):
        del os.environ["TRIO_TEST_CMD"]
        plain = self.git_repo("plain", {"main.py": "x = 1\n"})
        r = self.build(repo=plain)
        self.assertIn("no tests found", r.stdout)

    # ---- --pr ----
    def gh(self):
        make_custom_stub(self.stubdir, "gh", GH)
        os.environ["GH_LOG"] = str(self.tmp / "gh.log")
        os.environ["GH_BODY"] = str(self.tmp / "gh.body")

    def with_origin(self):
        bare = self.tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
        subprocess.run(["git", "-C", str(self.repo), "remote", "add", "origin", str(bare)], check=True)
        return bare

    def test_pr_refused_without_gh(self):
        self.with_origin()
        r = self.build("--pr")
        self.assertEqual(r.returncode, 2)
        self.assertIn("`gh`", r.stderr)
        self.assertFalse((self.tmp / "prompts.log").exists())           # refused before any agent was paid

    def test_pr_refused_without_origin(self):
        self.gh()
        r = self.build("--pr")
        self.assertEqual(r.returncode, 2)
        self.assertIn("origin", r.stderr)
        self.assertFalse((self.tmp / "gh.log").exists())

    def test_pr_refused_in_place(self):
        self.gh()
        self.with_origin()
        r = self.build("--pr", "--in-place")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--in-place", r.stderr)

    def test_pr_refused_when_tests_fail_unless_anyway(self):
        self.gh()
        bare = self.with_origin()
        r = self.build("--pr", "--rounds", "0")
        self.assertEqual(r.returncode, 1)
        self.assertIn("tests failed", r.stdout)
        self.assertIn("--pr-anyway", r.stdout)
        self.assertFalse((self.tmp / "gh.log").exists())
        self.assertEqual(subprocess.run(["git", "-C", str(bare), "branch", "--list"], capture_output=True,
                                        text=True).stdout.strip(), "")        # nothing pushed
        r = self.build("--pr-anyway", "--rounds", "0", task="add another helper")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("pull request  https://github.com/example/repo/pull/7", r.stdout)

    def test_pr_refused_when_the_branch_has_no_commits(self):
        self.gh()
        self.with_origin()
        os.environ["STUB_NO_COMMIT"] = "1"
        r = self.build("--pr", "--rounds", "0", env={"TRIO_TEST_CMD": "true"})
        self.assertEqual(r.returncode, 1)
        self.assertIn("no commits", r.stdout)
        self.assertFalse((self.tmp / "gh.log").exists())

    def test_pr_success_pushes_and_opens_a_draft(self):
        self.gh()
        bare = self.with_origin()
        r = self.build("--pr")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("pull request  https://github.com/example/repo/pull/7", r.stdout)
        branch = self.where(r.stdout)["branch"]
        pushed = subprocess.run(["git", "-C", str(bare), "branch", "--list", "team/*"], capture_output=True,
                                text=True).stdout
        self.assertIn(branch, pushed)
        args = (self.tmp / "gh.log").read_text().strip()
        self.assertTrue(args.startswith("pr create --draft --title add a helper --body-file"), args)
        self.assertEqual(len((self.tmp / "gh.log").read_text().strip().splitlines()), 1)
        body = (self.tmp / "gh.body").read_text()
        self.assertIn("## Tests", body)
        self.assertIn("gemini:", body)
        self.assertIn("Fixed it.", body)
        self.assertNotIn("Co-Authored", body)
        self.assertNotIn("Generated with", body)
        self.assertNotIn("merge", args)


if __name__ == "__main__":
    unittest.main()
