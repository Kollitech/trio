"""`trio setup` offering to install missing AI CLIs. No network and no real package manager: stub brew/npm on PATH."""
import contextlib
import io
import os
import subprocess
import sys
import unittest
from unittest import mock
from helpers import IsolatedCase

import trio_common as tc
import trio_setup as ts


def only(*names):
    """A `which` that finds just these programs."""
    return mock.patch.object(tc, "which", lambda n, path=None: "/x/" + n if n in names else None)


class PlanTests(unittest.TestCase):
    def plan(self, name, platform, *have):
        with only(*have), mock.patch.object(sys, "platform", platform), mock.patch.object(tc, "is_windows", lambda: platform == "win32"):
            return tc.install_plan(name)

    def test_the_command_fits_the_machine(self):
        self.assertEqual(self.plan("codex", "darwin", "brew", "npm")["show"], "brew install --cask codex")
        self.assertEqual(self.plan("claude", "darwin", "brew")["show"], "brew install --cask claude-code")
        self.assertEqual(self.plan("gemini", "darwin", "brew")["show"], "brew install --cask antigravity-cli")
        self.assertEqual(self.plan("codex", "linux", "brew", "npm")["show"], "npm install -g @openai/codex")     # casks are for macOS
        self.assertEqual(self.plan("codex", "linux")["show"], "curl -fsSL https://chatgpt.com/codex/install.sh | sh")
        self.assertEqual(self.plan("grok", "darwin", "brew", "npm")["show"], "curl -fsSL https://x.ai/cli/unified/install.sh | bash")
        self.assertEqual(self.plan("gemini", "linux", "npm")["show"], "curl -fsSL https://antigravity.google/cli/install.sh | bash")
        self.assertEqual(self.plan("claude", "win32", "winget", "npm")["argv"][:2], ["winget", "install"])
        self.assertIn("https://x.ai/cli/unified/install.ps1", self.plan("grok", "win32", "npm")["show"])

    def test_every_cli_has_a_plan_a_login_note_and_never_sudo(self):
        for platform in ("darwin", "linux", "win32"):
            for have in ((), ("npm",), ("brew", "npm", "winget")):
                for c in tc.CLOUD_CLIS:
                    p = self.plan(c, platform, *have)
                    self.assertNotIn("sudo", p["show"])
                    self.assertTrue("argv" in p or p["url"].startswith("https://"))
                    self.assertTrue(tc.LOGIN_NOTES[c])

    def test_a_package_manager_that_vanished_is_explained(self):
        with only(), mock.patch.object(tc, "install_plan", lambda n: {"argv": ["npm", "install"], "show": ""}):
            self.assertIn("nodejs.org", tc.install_cli("codex"))


class ScriptInstallTests(unittest.TestCase):
    """The curl-style installers: downloaded whole, checked, then run."""
    def reply(self, body, url="https://x.ai/cli/unified/install.sh"):
        r = mock.MagicMock()
        r.__enter__.return_value = r
        r.read.return_value, r.geturl.return_value = body, url
        return mock.patch.object(tc.urllib.request, "urlopen", return_value=r)

    def go(self, body, url="https://x.ai/cli/unified/install.sh", code=0):
        seen = {}

        def call(argv):
            seen["argv"] = argv
            with open(argv[-1], "rb") as fh:
                seen["body"] = fh.read()
            return code
        with only(), mock.patch.object(tc, "is_windows", lambda: False), self.reply(body, url), mock.patch.object(tc.subprocess, "call", call):
            return tc.install_cli("grok"), seen

    def test_runs_the_whole_file_and_cleans_up(self):
        problem, seen = self.go(b"#!/bin/bash\necho hi\n")
        self.assertEqual(problem, "")
        self.assertEqual((seen["argv"][0], seen["body"]), ("bash", b"#!/bin/bash\necho hi\n"))
        self.assertFalse(os.path.exists(seen["argv"][-1]))

    def test_refuses_a_web_page_an_empty_answer_and_a_plain_http_address(self):
        for body, url in ((b"<!doctype html>", "https://x.ai/a"), (b"", "https://x.ai/a"), (b"#!/bin/bash", "http://x.ai/a")):
            problem, seen = self.go(body, url)
            self.assertIn("not running it", problem)
            self.assertEqual(seen, {})

    def test_a_failed_download_or_installer_is_reported(self):
        self.assertIn("code 3", self.go(b"#!/bin/bash", code=3)[0])
        with only(), mock.patch.object(tc, "is_windows", lambda: False), mock.patch.object(tc.urllib.request, "urlopen", side_effect=tc.urllib.request.URLError("offline")):
            self.assertIn("offline", tc.install_cli("grok"))


class OfferTests(unittest.TestCase):
    D = {"tools": {"claude": "/x/claude", "grok": None, "gemini": None, "codex": None}, "models": None}

    def offer(self, answer, interactive=True, everything=False, broken=()):
        ran, asked, out = [], [], io.StringIO()
        have = {"claude"}

        def install(c):
            ran.append(c)
            if c in broken:
                return "the installer stopped with code 1"
            have.add(c)
            return ""

        def ask(q, default, _i):
            asked.append(q)
            return answer if answer is not None else default
        with mock.patch.object(tc, "install_cli", install), mock.patch.object(ts, "ask", ask), \
                mock.patch.object(tc, "which", lambda n, path=None: "/x/" + n if n in have else None), \
                mock.patch.object(tc, "detect", lambda: "fresh"), mock.patch.dict(os.environ), contextlib.redirect_stdout(out):
            d = ts.offer_installs(self.D, interactive, everything)
        return ran, asked, out.getvalue(), d

    def test_answers(self):
        for answer, want in ((None, ["grok", "gemini", "codex"]), ("y", ["grok", "gemini", "codex"]), ("codex", ["codex"]), ("Grok, codex", ["grok", "codex"]),
                             ("n", []), ("none", []), ("what", []), ("claude", [])):
            self.assertEqual(self.offer(answer)[0], want, answer)

    def test_without_a_terminal_nothing_is_installed_unless_asked_for(self):
        ran, asked, out, _ = self.offer(None, interactive=False)
        self.assertEqual((ran, asked), ([], []))
        self.assertIn("trio setup --install", out)
        ran, asked, out, d = self.offer(None, interactive=False, everything=True)
        self.assertEqual((ran, asked, d), (["grok", "gemini", "codex"], [], "fresh"))

    def test_one_failure_does_not_stop_the_rest_and_sign_in_is_explained(self):
        ran, _, out, _ = self.offer("y", broken=("gemini",))
        self.assertEqual(ran, ["grok", "gemini", "codex"])
        self.assertIn("gemini was not installed: the installer stopped with code 1", out)
        self.assertIn("Installed: grok, codex", out)
        self.assertIn("Sign in with ChatGPT", out)
        self.assertNotIn("sign in with Google", out)


@unittest.skipIf(os.name == "nt", "uses a shell script as the stub npm")
class EndToEndTests(IsolatedCase):
    def setUp(self):
        super().setUp()
        self.bin = self.tmp / "pm"
        self.bin.mkdir()
        npm = self.bin / "npm"
        npm.write_text('#!/bin/sh\necho "npm $*" >> "%s"\nprintf "#!/bin/sh\\n" > "%s/codex"; chmod +x "%s/codex"\n' % (self.tmp / "npm.log", self.bin, self.bin))
        npm.chmod(0o755)

    def run_setup(self, *args):
        code = ("import sys; sys.path.insert(0, %r); import trio_common as tc, trio_setup as ts; sys.platform = 'linux'; "
                "tc.CLOUD_CLIS = ('codex',); sys.exit(ts.main(%r))" % (os.path.dirname(ts.__file__), list(args)))
        env = dict(os.environ, PATH="%s:/usr/bin:/bin" % self.bin, HOME=str(self.tmp))
        return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=60)

    def test_yes_installs_nothing_and_install_does(self):
        log = self.tmp / "npm.log"
        r = self.run_setup("--yes")
        self.assertIn("trio setup --install", r.stdout, r.stderr)
        self.assertFalse(log.exists())
        r = self.run_setup("--check")
        self.assertIn("npm install -g @openai/codex", r.stdout)
        self.assertFalse(log.exists())
        r = self.run_setup("--install", "--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(log.read_text().split("\n")[0], "npm install -g @openai/codex")
        self.assertIn("Installed: codex", r.stdout)


if __name__ == "__main__":
    unittest.main()
