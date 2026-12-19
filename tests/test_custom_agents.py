"""`trio add`: any command-line agent as a pane, for team and for MCP; and `team --in-pane`.

Everything that needs tmux runs on a private tmux server (its own socket, no config file) through a `tmux` wrapper
placed first on PATH, so no real session is ever touched. The agents are tiny stub programs."""
import importlib.machinery
import importlib.util
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path

from helpers import IsolatedCase, BIN, make_custom_stub, needs_tmux_stub

REAL_TMUX = shutil.which("tmux")           # found before a test narrows PATH

import trio_common as tc


def load_script(name, modname):
    loader = importlib.machinery.SourceFileLoader(modname, str(BIN / name))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


# a stub agent: reads lines from its terminal; on a "Do the task in <file>. ... write your final report to <file>"
# line it reads the task, does what the task says (a build writes and commits a file in the folder it names),
# and writes the report. mode (argv[2]): ok | silent (never reports) | slow
FAKE_AGENT = r'''
import os, re, subprocess, sys, time
log, mode = sys.argv[1], sys.argv[2]
name = sys.argv[3] if len(sys.argv) > 3 else "fake"
sys.stdout.write("ready\n"); sys.stdout.flush()
for line in sys.stdin:
    with open(log, "a") as fh:
        fh.write(line)
    m = re.search(r"Do the task in (\S+\.md)\. When finished, write your final report to (\S+\.md) and", line)
    if not m:
        continue
    task = open(m.group(1)).read()
    if mode == "silent":
        continue
    if mode == "slow":
        time.sleep(1.5)
    w = re.search(r"Work only in this folder \(go there first\): (\S+)", task)
    if "You are the builder" in task and w:
        folder = w.group(1)
        open(os.path.join(folder, "built.txt"), "w").write("built by " + name + "\n")
        g = ["git", "-C", folder, "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(g + ["add", "built.txt"], check=True)
        subprocess.run(g + ["commit", "-q", "-m", "add built.txt"], check=True)
        report = "Added built.txt in " + folder
    elif "independent checker" in task or "independent reviewer" in task:
        report = "VERDICT: PASS\nlooks fine (from the " + name + " pane)"
    else:
        report = "pane answer from " + name
    open(m.group(2), "w").write(report + "\n")
'''

ASK_STDIN = "import sys; sys.stdout.write('asked-stdin: ' + sys.stdin.read().strip()[:200])"
ASK_FILE = ("import os, stat, sys\n"
            "p = sys.argv[sys.argv.index('--message-file') + 1]\n"
            "open(os.environ['ARGV_LOG'], 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
            "open(os.environ['ARGV_LOG'] + '.mode', 'w').write(oct(stat.S_IMODE(os.stat(p).st_mode)))\n"
            "open(os.environ['ARGV_LOG'] + '.path', 'w').write(p)\n"
            "sys.stdout.write('asked-file: ' + open(p).read().strip()[:200])")


class CustomCase(IsolatedCase):
    stubs = ("claude", "grok", "gemini")

    def add_agent(self, name="aider", pane=None, ask=None, color=""):
        agents = tc.all_custom_agents()
        agents[name] = {"pane": pane or name + " --yes", "ask": ask or "", "color": color}
        tc.save_custom_agents(agents)

    def trio(self, *args, **kw):
        return self.run_script("agents", *args, **kw)


class NameAndFileTests(CustomCase):
    def test_bad_and_reserved_names(self):
        for bad in ("A", "a", "1abc", "has space", "x" * 17, "UPPER", "a_b", "-lead", "\u00fcn\u00ef"):
            self.assertIsNotNone(tc.check_agent_name(bad), bad)
        for reserved in ("claude", "grok", "gemini", "codex", "local", "team", "kai"):
            self.assertIn("built-in", tc.check_agent_name(reserved))
        for word in ("layout", "add", "remove", "agents", "help", "project", "resume", "quota", "mcp", "swap"):
            self.assertIn("already a trio command", tc.check_agent_name(word))
        for good in ("aider", "my-agent", "ab", "a1", "x" * 16, "open-hands"):
            self.assertIsNone(tc.check_agent_name(good), good)

    def test_file_round_trip(self):
        data = {"aider": {"pane": "aider --yes", "ask": "aider --message-file {prompt_file} --yes", "color": "#FF8800"},
                "plain": {"pane": "plain-agent", "ask": "", "color": ""}}
        tc.save_custom_agents(data)
        self.assertEqual(tc.all_custom_agents(), data)
        self.assertTrue((self.cfg / "trio" / "agents").is_file())
        self.assertEqual(list(tc.all_custom_agents()), ["aider", "plain"])        # file order is kept

    def test_parse_is_forgiving(self):
        text = ("\ufeff# a comment\n\naider = aider --yes\naider.ask=  run {prompt_file}  \nbogus line\n"
                "Bad-Name = x\nlayout = x\ncodex = x\nplain =\n  other = o --flag=1\nother.color = green\n"
                "ghost.ask = only an ask\nctl = bad\x01char\n")
        got = tc.parse_agents(text)
        self.assertEqual(got["aider"], {"pane": "aider --yes", "ask": "run {prompt_file}", "color": ""})
        self.assertEqual(got["other"], {"pane": "o --flag=1", "ask": "", "color": "green"})
        self.assertEqual(sorted(got), ["aider", "other"])

    def test_missing_file_means_none(self):
        self.assertEqual(tc.all_custom_agents(), {})

    def test_off_switch(self):
        self.add_agent("aider", ask="aider -m x")
        self.assertIn("aider", tc.custom_agents())
        for v in ("1", "yes", "on"):
            os.environ["TRIO_AGENTS_OFF"] = v
            self.assertEqual(tc.custom_agents(), {})
        os.environ["TRIO_AGENTS_OFF"] = "0"
        self.assertIn("aider", tc.custom_agents())
        os.environ.pop("TRIO_AGENTS_OFF")

    def test_colours(self):
        self.add_agent("one")
        self.add_agent("two", color="#123456")
        got = tc.pane_colors()
        self.assertEqual(got["two"], "#123456")
        self.assertIn(got["one"], tc.CUSTOM_COLORS)
        builtin = set(tc.PANE_COLORS.values())
        for c in tc.CUSTOM_COLORS:
            self.assertNotIn(c, builtin)
        self.assertEqual(len(set(tc.CUSTOM_COLORS)), len(tc.CUSTOM_COLORS))
        os.environ["TRIO_COLORS"] = "one=#00ff00"                                  # TRIO_COLORS still wins
        self.assertEqual(tc.pane_colors()["one"], "#00ff00")
        os.environ["TRIO_COLORS"] = "off"
        self.assertEqual(tc.pane_colors(), {})
        os.environ["TRIO_COLORS"] = ""
        os.environ["TRIO_AGENTS_OFF"] = "1"
        self.assertNotIn("one", tc.pane_colors())


class HardeningTests(CustomCase):
    def test_bad_colours_in_the_file_are_dropped(self):
        got = tc.parse_agents("a1 = x\na1.color = red#,fg=blue\na2 = y\na2.color = #GGGGGG\na3 = z\na3.color = #00ff00\n")
        self.assertEqual(got["a1"]["color"], "")
        self.assertEqual(got["a2"]["color"], "")
        self.assertEqual(got["a3"]["color"], "#00ff00")

    def test_the_agents_file_read_is_capped(self):
        (self.cfg / "trio").mkdir(parents=True)
        pad = "# " + "x" * 100 + "\n"
        (self.cfg / "trio" / "agents").write_text("early = early-agent\n" + pad * 2000 + "late = late-agent\n")
        got = tc.all_custom_agents()
        self.assertIn("early", got)
        self.assertNotIn("late", got)

    @unittest.skipIf(os.name == "nt", "POSIX permissions and symlinks")
    def test_run_folder_private_and_report_symlink_not_followed(self):
        team = load_script("team", "team_custom_harden")
        team.HOME = self.tmp / "th"
        run = team.Run("some task")
        self.assertEqual(oct(run.dir.stat().st_mode & 0o777), "0o700")
        team.CURRENT_RUN = run
        victim = self.tmp / "victim.txt"
        victim.write_text("TOP SECRET")
        team.PANE_CALLS[0] = 40
        calls = []
        def fake_tmux(*a):
            calls.append(a)
            if a[:2] == ("send-keys", "-t") and "-l" in a:
                (run.dir / "pane-41-x.report.md").symlink_to(victim)   # planted after the send
            return ""
        team._tmux = fake_tmux
        os.environ["TRIO_PANE_POLL"] = "0.05"
        text, err = team.run_in_pane("x", "%1", "prompt", self.tmp, "l")
        self.assertEqual(text, "")
        self.assertNotIn("SECRET", text + err)
        task = run.dir / "pane-41-x.task.md"
        self.assertEqual(oct(task.stat().st_mode & 0o777), "0o600")

    def test_an_awkward_path_falls_back_to_headless(self):
        team = load_script("team", "team_custom_quote")
        run_home = self.tmp / "we'ird $(x)"
        team.HOME = run_home
        run = team.Run("t")
        team.CURRENT_RUN = run
        team._tmux = lambda *a: self.fail("nothing may be typed")
        text, err = team.run_in_pane("x", "%1", "p", self.tmp, "l")
        self.assertTrue(err.startswith("fallback:"), err)
        self.assertIn("quoting", err)


class CommandTests(CustomCase):
    def test_add_list_remove(self):
        r = self.trio("add", "aider", "aider --yes", "--ask", "aider --message-file {prompt_file} --yes",
                      "--color", "#FF8800")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("added aider", r.stdout)
        self.assertIn("not installed", r.stderr)                                    # a note, not an error
        self.assertEqual(tc.all_custom_agents()["aider"],
                         {"pane": "aider --yes", "ask": "aider --message-file {prompt_file} --yes", "color": "#FF8800"})
        r = self.trio("agents")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("built in", r.stdout)
        row = [l for l in r.stdout.splitlines() if l.strip().startswith("aider")][0]
        self.assertIn("missing", row)
        self.assertIn("headless: yes", row)
        self.assertIn("#FF8800", row)
        make_custom_stub(self.stubdir, "aider", "print('hi')")
        row = [l for l in self.trio("agents").stdout.splitlines() if l.strip().startswith("aider")][0]
        self.assertIn("installed", row)
        r = self.trio("remove", "aider")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(tc.all_custom_agents(), {})
        self.assertIn("none yet", self.trio("agents").stdout)

    def test_update_replaces(self):
        self.trio("add", "aider", "aider --yes")
        r = self.trio("add", "aider", "aider --other", "--ask=aider -m x")
        self.assertIn("updated aider", r.stdout)
        self.assertEqual(tc.all_custom_agents()["aider"]["pane"], "aider --other")
        self.assertEqual(tc.all_custom_agents()["aider"]["ask"], "aider -m x")

    def test_refusals(self):
        cases = [
            (("add", "claude", "x"), "built-in"),
            (("add", "layout", "x"), "trio command"),
            (("add", "Bad Name", "x"), "not a usable name"),
            (("add", "aider"), "usage"),
            (("add", "aider", "  "), "empty"),
            (("add", "aider", "a 'unclosed"), "not valid shell words"),
            (("add", "aider", "a\nb"), "one line"),
            (("add", "aider", "a", "--ask", "b\nc"), "one line"),
            (("add", "aider", "a", "--ask", "'oops"), "not valid shell words"),
            (("add", "aider", "a", "--color", "red;rm"), "not a colour"),
            (("add", "aider", "a", "--color"), "needs a value"),
            (("add", "aider", "a", "--nope", "x"), "unknown option"),
        ]
        for args, word in cases:
            r = self.trio(*args)
            self.assertEqual(r.returncode, 2, (args, r.stdout, r.stderr))
            self.assertIn(word, r.stderr, args)
            self.assertEqual(tc.all_custom_agents(), {}, args)
        r = self.trio("remove", "nobody")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no added agent", r.stderr)
        r = self.trio("remove", "claude")
        self.assertIn("built-in", r.stderr)
        self.assertEqual(self.trio("remove").returncode, 2)

    def test_help_mentions_the_new_commands(self):
        out = self.trio("help").stdout
        for word in ("trio add", "trio remove", "trio agents", "--in-pane"):
            self.assertIn(word, out)


class LayoutNamesTests(unittest.TestCase):
    def setUp(self):
        self.tl = load_script("trio-layout", "trio_layout_custom")
        self.base = ["claude", "grok", "codex", "gemini", "local"]

    def test_default_layout_is_unchanged_without_custom_agents(self):
        self.assertEqual(self.tl.structure(self.tl.default_spec(self.base)),
                         [["claude"], ["grok", "codex"], ["gemini", "local"]])

    def test_added_agents_are_one_more_column(self):
        spec = self.tl.default_spec(self.base + ["aider"])
        self.assertEqual(self.tl.structure(spec), [["claude"], ["grok", "codex"], ["gemini", "local"], ["aider"]])
        spec = self.tl.default_spec(["claude", "grok", "gemini", "local", "aider", "goose"])
        self.assertEqual(self.tl.structure(spec), [["claude"], ["grok", "gemini", "local"], ["aider", "goose"]])
        self.assertAlmostEqual(sum(c["width"] for c in spec["columns"]), 100.0, places=1)
        self.assertGreaterEqual(min(c["width"] for c in spec["columns"]), 15.0)     # the added column is not squeezed

    def test_only_added_agents(self):
        spec = self.tl.default_spec(["aider", "goose"])
        self.assertEqual(self.tl.structure(spec), [["aider"], ["goose"]])

    def test_layout_string_may_name_them(self):
        roles = self.base + ["aider"]
        spec = self.tl.parse_spec("claude | aider grok | gemini", roles)
        self.assertEqual(self.tl.structure(spec), [["claude"], ["aider", "grok"], ["gemini", "codex", "local"]])
        with self.assertRaises(ValueError):
            self.tl.parse_spec("claude | nobody", roles)
        with self.assertRaises(ValueError):
            self.tl.parse_spec("claude aider aider", roles)

    def test_reconcile_drops_a_removed_agent_and_adds_a_new_one(self):
        saved = self.tl.parse_spec("aider claude | grok", ["claude", "grok", "aider"])
        got = self.tl.reconcile(saved, ["claude", "grok"])
        self.assertEqual(self.tl.structure(got), [["claude"], ["grok"]])
        got = self.tl.reconcile(saved, ["claude", "grok", "aider", "goose"])
        self.assertEqual(self.tl.structure(got)[-1][-1], "goose")

    def test_observed_accepts_added_panes(self):
        panes = [{"id": "%1", "role": "claude", "left": 0, "top": 0, "width": 50, "height": 20, "active": True},
                 {"id": "%2", "role": "aider", "left": 51, "top": 0, "width": 49, "height": 20, "active": False},
                 {"id": "%3", "role": "team", "left": 0, "top": 21, "width": 100, "height": 9, "active": False}]
        spec = self.tl.observed(panes, {"width": 100, "height": 30})
        self.assertEqual(self.tl.structure(spec), [["claude"], ["aider"]])


class HeadlessTests(CustomCase):
    """The --ask template: stdin or {prompt_file}; never user text in argv; never a shell."""

    def setUp(self):
        super().setUp()
        make_custom_stub(self.stubdir, "stdin-agent", ASK_STDIN)
        make_custom_stub(self.stubdir, "file-agent", ASK_FILE)
        os.environ["ARGV_LOG"] = str(self.tmp / "argv.log")

    def test_stdin_variant(self):
        self.add_agent("viastdin", ask="stdin-agent")
        text, err = tc.oneshot("viastdin", "what is 2+2? $(touch /tmp/nope) ; `x`", cwd=self.tmp)
        self.assertEqual(err, "")
        self.assertEqual(text, "asked-stdin: what is 2+2? $(touch /tmp/nope) ; `x`")

    def test_prompt_file_variant(self):
        self.add_agent("viafile", ask="file-agent --message-file {prompt_file} --yes")
        text, err = tc.oneshot("viafile", "secret-looking prompt", cwd=self.tmp)
        self.assertEqual(err, "")
        self.assertEqual(text, "asked-file: secret-looking prompt")
        argv = (self.tmp / "argv.log").read_text()
        self.assertNotIn("secret-looking", argv)                       # the prompt is never an argument
        path = (self.tmp / "argv.log.path").read_text()
        self.assertIn(path, argv)
        if os.name != "nt":
            self.assertEqual((self.tmp / "argv.log.mode").read_text(), "0o600")
        self.assertFalse(os.path.exists(path), "the prompt file must be removed afterwards")

    def test_template_is_split_without_a_shell(self):
        self.add_agent("viafile", ask="file-agent --message-file {prompt_file} --yes && touch " + str(self.tmp / "pwned"))
        tc.oneshot("viafile", "hi", cwd=self.tmp)
        self.assertFalse((self.tmp / "pwned").exists())

    def test_quoted_words_survive(self):
        self.add_agent("viafile", ask="file-agent --message-file {prompt_file} --label 'two words'")
        tc.oneshot("viafile", "hi", cwd=self.tmp)
        self.assertIn("--label two words", (self.tmp / "argv.log").read_text())

    def test_errors_are_answers(self):
        self.add_agent("noask", pane="noask --yes")
        self.assertIn("no headless command", tc.oneshot("noask", "hi")[1])
        self.add_agent("gone", ask="not-installed-anywhere -m x")
        self.assertIn("not installed", tc.oneshot("gone", "hi")[1])
        self.add_agent("broken", ask="stdin-agent 'unclosed")
        self.assertIn("not valid shell words", tc.oneshot("broken", "hi")[1])
        self.add_agent("fails", ask="fails-agent")
        make_custom_stub(self.stubdir, "fails-agent", "import sys; sys.stderr.write('boom'); sys.exit(3)")
        self.assertEqual(tc.oneshot("fails", "hi"), ("", "boom"))

    def test_built_in_agents_are_untouched(self):
        self.add_agent("viastdin", ask="stdin-agent")
        self.assertEqual(tc.oneshot("grok", "hi", cwd=self.tmp)[0], "stub answer from grok")
        self.assertEqual(tc.oneshot("nobody", "hi")[1], "unknown agent nobody")


class TeamWithCustomAgentTests(CustomCase):
    def setUp(self):
        super().setUp()
        make_custom_stub(self.stubdir, "stdin-agent", ASK_STDIN)
        make_custom_stub(self.stubdir, "file-agent", ASK_FILE)
        os.environ["ARGV_LOG"] = str(self.tmp / "argv.log")
        os.environ["TEAM_HOME"] = str(self.tmp / "teamhome")
        os.environ["TRIO_QUOTA"] = "off"
        self.repo = self.git_repo()

    def team(self, *args, **kw):
        return self.run_script("team", *args, cwd=str(self.repo), **kw)

    def test_lead_over_stdin(self):
        self.add_agent("viastdin", ask="stdin-agent")
        r = self.team("--lead", "viastdin", "--kind", "answer", "--no-review", "what is up")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("asked-stdin:", r.stdout)
        self.assertIn("lead: viastdin", r.stdout)

    def test_lead_over_prompt_file(self):
        self.add_agent("viafile", ask="file-agent --message-file {prompt_file}")
        r = self.team("--lead", "viafile", "--kind", "answer", "--no-review", "what is up")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("asked-file:", r.stdout)
        self.assertNotIn("what is up", (self.tmp / "argv.log").read_text())

    def test_reviewer(self):
        self.add_agent("viastdin", ask="stdin-agent")
        r = self.team("--lead", "grok", "--reviewer", "viastdin", "--kind", "answer", "what is up")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("checked by: viastdin", r.stdout)

    def test_plan_shows_it_and_the_router_never_picks_it(self):
        self.add_agent("viastdin", ask="stdin-agent")
        r = self.team("-n", "--lead", "viastdin", "--kind", "answer", "q")
        self.assertIn("lead viastdin", r.stdout)
        r = self.team("-n", "explain how the sync job works")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("viastdin", r.stdout)

    def test_a_router_that_names_it_is_not_obeyed(self):
        self.add_agent("viastdin", ask="stdin-agent")
        team = load_script("team", "team_custom_enforce")
        args = type("A", (), dict(kind=None, lead=None, reviewer=None, no_review=False))()
        got = team.enforce({"kind": "answer", "lead": "viastdin", "reviewer": "viastdin"}, "q", args, False)
        self.assertEqual(got["lead"], "gemini")
        self.assertEqual(got["reviewer"], "none")

    def test_no_fall_back_to_another_agent(self):
        self.add_agent("failing", ask="fails-agent")
        make_custom_stub(self.stubdir, "fails-agent", "import sys; sys.stderr.write('boom'); sys.exit(3)")
        r = self.team("--lead", "failing", "--kind", "answer", "--no-review", "q")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no agent could complete", r.stderr)
        log = self.tmp / "stub.log"
        self.assertFalse(log.exists() and "grok" in log.read_text())

    def test_unknown_agent_and_missing_ask_are_refused(self):
        r = self.team("--lead", "nobody", "--kind", "answer", "q")
        self.assertEqual(r.returncode, 2)
        self.add_agent("noask", pane="noask --yes")
        r = self.team("--lead", "noask", "--kind", "answer", "q")
        self.assertEqual(r.returncode, 2)
        self.assertIn("no headless command", r.stderr)
        os.environ["TRIO_AGENTS_OFF"] = "1"
        r = self.team("--lead", "noask", "--kind", "answer", "q")
        self.assertEqual(r.returncode, 2)                       # switched off: the name is no longer known

    def test_custom_lead_builds_in_a_worktree(self):
        git = "['git', '-c', 'user.name=t', '-c', 'user.email=t@e.com'"
        make_custom_stub(self.stubdir, "build-agent",
                         "import os, subprocess, sys\n"
                         "t = sys.stdin.read()\n"
                         "open('made.txt', 'w').write('x')\n"
                         "subprocess.run(%s, 'add', 'made.txt'], check=True)\n"
                         "subprocess.run(%s, 'commit', '-qm', 'made'], check=True)\n"
                         "print('built made.txt in ' + os.getcwd())" % (git, git))
        self.add_agent("builder", ask="build-agent")
        r = self.team("--lead", "builder", "--kind", "build", "--no-review", "add made.txt")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("built by: builder", r.stdout)
        self.assertIn("-team-", r.stdout)                       # a worktree, not the main checkout
        self.assertFalse((self.repo / "made.txt").exists())


class McpCustomTests(CustomCase):
    def setUp(self):
        super().setUp()
        make_custom_stub(self.stubdir, "stdin-agent", ASK_STDIN)
        import trio_mcp
        self.mcp = trio_mcp

    def test_not_listed_without_an_ask_agent(self):
        self.assertNotIn("ask_agent", [t["name"] for t in self.mcp.list_tools()])
        self.add_agent("noask", pane="noask --yes")
        self.assertNotIn("ask_agent", [t["name"] for t in self.mcp.list_tools()])

    def test_listed_and_callable(self):
        self.add_agent("viastdin", ask="stdin-agent")
        tools = {t["name"]: t for t in self.mcp.list_tools()}
        self.assertIn("ask_agent", tools)
        self.assertIn("viastdin", tools["ask_agent"]["inputSchema"]["properties"]["agent"]["description"])
        self.assertIn("viastdin", tools["team_run"]["inputSchema"]["properties"]["lead"]["enum"])
        text, is_err = self.mcp.call_tool("ask_agent", {"agent": "viastdin", "question": "hello there",
                                                         "cwd": str(self.tmp)})
        self.assertFalse(is_err, text)
        self.assertIn("asked-stdin:", text)
        self.assertIn("hello there", text)

    def test_bad_arguments(self):
        self.add_agent("viastdin", ask="stdin-agent")
        for args in ({"question": "q"}, {"agent": "grok", "question": "q"}, {"agent": "nobody", "question": "q"},
                     {"agent": "viastdin"}, {"agent": "", "question": "q"}):
            text, is_err = self.mcp.call_tool("ask_agent", dict(args, cwd=str(self.tmp)))
            self.assertTrue(is_err, args)

    def test_json_rpc_round_trip(self):
        self.add_agent("viastdin", ask="stdin-agent")
        resp = self.mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                "params": {"name": "ask_agent",
                                           "arguments": {"agent": "viastdin", "question": "ping", "cwd": str(self.tmp)}}})
        self.assertFalse(resp["result"]["isError"])
        self.assertIn("ping", resp["result"]["content"][0]["text"])


# ---------- tmux (a private server per test) ----------------------------------------------------------

@needs_tmux_stub
@unittest.skipUnless(REAL_TMUX, "needs tmux")
class TmuxCase(CustomCase):
    stubs = ("claude", "grok", "gemini", "codex")

    def setUp(self):
        super().setUp()
        self.sock = "trio-custom-%d-%d" % (os.getpid(), id(self) % 100000)
        # panes run a plain /bin/sh (not the user's login shell: its start-up files put the real agent CLIs
        # ahead of the stubs on PATH, and a test must never start a real agent)
        self.conf = self.tmp / "tmux.conf"
        self.conf.write_text('set -g default-command "/bin/sh"\n')
        wrapper = self.stubdir / "tmux"
        wrapper.write_text("#!/bin/sh\nexec %s -L %s -f %s \"$@\"\n"
                           % (shlex.quote(REAL_TMUX), self.sock, shlex.quote(str(self.conf))))
        wrapper.chmod(0o755)
        self.addCleanup(self.kill_server)
        self.fake = self.tmp / "fakeagent.py"
        self.fake.write_text(FAKE_AGENT)
        self.fake_log = self.tmp / "fake.log"
        self.repo = self.git_repo()
        os.environ["TEAM_HOME"] = str(self.tmp / "teamhome")
        os.environ["TRIO_QUOTA"] = "off"
        os.environ["TRIO_PANE_POLL"] = "0.1"
        os.environ["TRIO_LIVE"] = "off"

    def kill_server(self):
        subprocess.run([REAL_TMUX, "-L", self.sock, "-f", str(self.conf), "kill-server"], capture_output=True)
        for _ in range(30):                   # kill-server returns before the panes have exited
            if subprocess.run([REAL_TMUX, "-L", self.sock, "-f", str(self.conf), "has-session"],
                              capture_output=True).returncode != 0:
                break
            time.sleep(0.1)

    def tearDown(self):
        self.kill_server()                    # before the temp HOME the panes write into is removed
        super().tearDown()

    def t(self, *args):
        r = subprocess.run([REAL_TMUX, "-L", self.sock, "-f", str(self.conf), *args], capture_output=True, text=True)
        return r.stdout.rstrip("\n")

    def fake_cmd(self, mode="ok", name="fake"):
        return "%s %s %s %s %s" % (shlex.quote(sys.executable), shlex.quote(str(self.fake)),
                                   shlex.quote(str(self.fake_log)), mode, name)

    def make_session(self, panes, session="s", trio=True, cwd=None):
        """panes: {role: command or None (a shell)}; a TEAM strip is added. -> {role: pane_id}"""
        cwd = str(cwd or self.repo)
        ids = {}
        first = True
        for role, cmd in list(panes.items()) + [("team", None)]:
            argv = [cmd] if cmd else []
            if first:
                pid = self.t("new-session", "-d", "-s", session, "-n", "agents", "-x", "200", "-y", "50", "-c", cwd,
                             "-P", "-F", "#{pane_id}", *argv)
                first = False
            else:
                pid = self.t("split-window", "-t", "=%s:agents" % session, "-c", cwd, "-P", "-F", "#{pane_id}", *argv)
            self.t("set-option", "-p", "-t", pid, "@role", role)
            ids[role] = pid
        if trio:
            self.t("set-option", "-t", "=%s:" % session, "@trio_layout", "4")
        return ids

    def wait_for(self, fn, seconds=10):
        end = time.time() + seconds
        while time.time() < end:
            v = fn()
            if v:
                return v
            time.sleep(0.1)
        return fn()

    def ready(self, ids, role):
        self.assertTrue(self.wait_for(lambda: "ready" in self.t("capture-pane", "-p", "-t", ids[role])))

    def team_env(self, ids, **extra):
        env = dict(TMUX_PANE=ids["team"], TRIO_TMUX="tmux")
        env.update(extra)
        return env

    def team(self, ids, *args, env=None, **kw):
        e = self.team_env(ids)
        e.update(env or {})
        return self.run_script("team", *args, cwd=str(self.repo), env=e, **kw)

    def panes_info(self, session="s"):
        out = self.t("list-panes", "-t", "=%s:agents" % session, "-F",
                     "#{pane_id}|#{@role}|#{@color}|#{@label}|#{pane_left}|#{pane_top}|#{pane_width}|#{pane_height}")
        return [dict(zip(("id", "role", "color", "label", "left", "top", "width", "height"), l.split("|")))
                for l in out.splitlines()]


class SessionTests(TmuxCase):
    """A real `trio` session on a private server gets a pane for each installed added agent."""

    def start_session(self, extra_env=None):
        e = dict(os.environ, **(extra_env or {}))
        e.pop("TMUX", None)
        r = subprocess.run([sys.executable, str(BIN / "agents"), str(self.repo)], capture_output=True, text=True,
                           env=e, stdin=subprocess.DEVNULL, timeout=90)
        return r, "ai-" + self.repo.name

    def test_added_agent_gets_a_pane_with_role_label_and_colour(self):
        make_custom_stub(self.stubdir, "aider", "import sys; print('aider ready'); sys.stdin.read()")
        self.add_agent("aider", pane="aider --yes", color="#FF8800")
        self.add_agent("goose", pane="goose-not-installed")
        r, name = self.start_session()
        info = {p["role"]: p for p in self.panes_info(name)}
        self.assertIn("aider", info, r.stderr)
        self.assertEqual(info["aider"]["color"], "#FF8800")
        self.assertIn("AIDER", info["aider"]["label"])
        self.assertNotIn("goose", info)                                   # not installed: no pane
        for role in ("claude", "grok", "gemini", "codex", "local", "team"):
            self.assertIn(role, info)
        self.assertTrue(self.wait_for(lambda: "aiderready" in "".join(self.t("capture-pane", "-p", "-t", info["aider"]["id"]).split())))

    def test_default_session_is_the_same_without_added_agents(self):
        r, name = self.start_session()
        self.assertEqual(sorted(p["role"] for p in self.panes_info(name)),
                         ["claude", "codex", "gemini", "grok", "local", "team"])

    def test_off_switch_gives_no_pane(self):
        make_custom_stub(self.stubdir, "aider", "import sys; sys.stdin.read()")
        self.add_agent("aider")
        r, name = self.start_session({"TRIO_AGENTS_OFF": "1"})
        self.assertNotIn("aider", [p["role"] for p in self.panes_info(name)])

    def test_layout_and_swap_accept_an_added_agent(self):
        make_custom_stub(self.stubdir, "aider", "import sys; sys.stdin.read()")
        self.add_agent("aider", color="#FF8800")
        r, name = self.start_session()
        base = [sys.executable, str(BIN / "trio-layout"), "-t", name]
        env = dict(os.environ)
        env.pop("TMUX", None)
        r = subprocess.run(base + ["claude | aider grok | gemini codex local"], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        info = {p["role"]: p for p in self.panes_info(name)}
        self.assertEqual(info["claude"]["left"], "0")
        self.assertEqual(info["aider"]["left"], info["grok"]["left"])
        self.assertLess(int(info["aider"]["top"]), int(info["grok"]["top"]))
        saved = json.loads((self.cfg / "trio" / "layout").read_text())
        self.assertEqual([[p["role"] for p in c["panes"]] for c in saved["columns"]][1], ["aider", "grok"])
        r = subprocess.run(base + ["swap", "aider", "claude"], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        info = {p["role"]: p for p in self.panes_info(name)}
        self.assertEqual(info["aider"]["left"], "0")
        r = subprocess.run(base + ["claude | nobody"], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 2)

    def test_fallback_colour_when_none_given(self):
        make_custom_stub(self.stubdir, "aider", "import sys; sys.stdin.read()")
        self.add_agent("aider")
        r, name = self.start_session()
        aider = [p for p in self.panes_info(name) if p["role"] == "aider"][0]
        self.assertEqual(aider["color"], tc.custom_fallback_color("aider"))
        self.assertIn(aider["color"], tc.CUSTOM_COLORS)


class InPaneTests(TmuxCase):
    def run_in_pane(self, ids, *args, **kw):
        return self.team(ids, "--in-pane", *args, **kw)

    def test_the_agent_pane_gets_one_line_and_team_continues_with_the_report(self):
        ids = self.make_session({"claude": None, "grok": self.fake_cmd("ok", "grok")})
        self.ready(ids, "grok")
        r = self.run_in_pane(ids, "--lead", "grok", "--kind", "answer", "--no-review", "what is up")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("pane answer from grok", r.stdout)
        self.assertIn("lead: grok", r.stdout)
        lines = self.fake_log.read_text().splitlines()
        self.assertEqual(len(lines), 1)                                    # ONE short line, not the prompt
        self.assertRegex(lines[0], r"^Do the task in \S+\.task\.md\. When finished, write your final report to "
                                   r"\S+\.report\.md and nothing else there\.$")
        self.assertLess(len(lines[0]), 400)
        self.assertNotIn("what is up", lines[0])
        run_dirs = sorted((self.tmp / "teamhome" / "runs").iterdir())
        task_file = list(run_dirs[-1].glob("pane-*.task.md"))[0]
        self.assertIn("what is up", task_file.read_text())                 # the full prompt is in the file
        self.assertIn("Work only in this folder", task_file.read_text())
        if os.name != "nt":
            self.assertEqual(oct(task_file.stat().st_mode & 0o777), "0o600")
        log = self.tmp / "stub.log"
        self.assertFalse(log.exists() and "grok" in log.read_text(), "no background copy may run")

    def test_a_custom_agent_pane_with_no_headless_command(self):
        self.add_agent("aider", pane=self.fake_cmd("ok", "aider"))
        ids = self.make_session({"claude": None, "aider": self.fake_cmd("ok", "aider")})
        self.ready(ids, "aider")
        r = self.run_in_pane(ids, "--lead", "aider", "--kind", "answer", "--no-review", "who are you")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("pane answer from aider", r.stdout)

    def test_a_custom_agent_without_ask_needs_the_pane_flag(self):
        self.add_agent("aider", pane="aider --yes")
        ids = self.make_session({"claude": None})
        r = self.team(ids, "--lead", "aider", "--kind", "answer", "q")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--in-pane", r.stderr)

    def test_a_build_names_the_worktree_and_team_continues(self):
        ids = self.make_session({"claude": None, "grok": self.fake_cmd("ok", "grok")})
        self.ready(ids, "grok")
        r = self.run_in_pane(ids, "--lead", "grok", "--kind", "build", "--no-review", "add built.txt")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("built by: grok", r.stdout)
        self.assertIn("built.txt", r.stdout)
        self.assertIn("## Tests", r.stdout)                                # the rest of the flow still ran
        self.assertIn("## Where", r.stdout)
        self.assertFalse((self.repo / "built.txt").exists())               # not in the main checkout
        run_dirs = sorted((self.tmp / "teamhome" / "runs").iterdir())
        task = list(run_dirs[-1].glob("pane-*.task.md"))[0].read_text()
        work = [l.split(": ", 1)[1] for l in task.splitlines() if l.startswith("Work only in this folder")][0]
        self.assertIn("-team-", work)
        self.assertTrue(Path(work, "built.txt").exists())

    def test_the_reviewer_may_use_its_pane_while_the_lead_runs_headless(self):
        ids = self.make_session({"claude": None, "gemini": self.fake_cmd("ok", "gemini")})
        self.ready(ids, "gemini")
        r = self.run_in_pane(ids, "--lead", "grok", "--reviewer", "gemini", "--kind", "answer", "what is up")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("stub answer from grok", r.stdout)                   # lead: no grok pane, background copy
        self.assertIn("checked by: gemini (PASS)", r.stdout)
        self.assertIn("looks fine (from the gemini pane)", "".join(
            p.read_text() for p in (self.tmp / "teamhome" / "runs").rglob("*.report.md")))
        self.assertIn("runs in the background", r.stderr)                  # one note line for the lead

    def test_config_makes_it_the_default(self):
        ids = self.make_session({"claude": None, "grok": self.fake_cmd("ok", "grok")})
        self.ready(ids, "grok")
        r = self.team(ids, "--lead", "grok", "--kind", "answer", "--no-review", "q", env={"TRIO_TEAM_IN_PANE": "1"})
        self.assertIn("pane answer from grok", r.stdout)
        (self.cfg / "trio").mkdir(parents=True, exist_ok=True)
        (self.cfg / "trio" / "config").write_text("TRIO_TEAM_IN_PANE=1\n")
        r = self.team(ids, "--lead", "grok", "--kind", "answer", "--no-review", "q")
        self.assertIn("pane answer from grok", r.stdout)

    def test_a_slow_agent_is_waited_for(self):
        ids = self.make_session({"claude": None, "grok": self.fake_cmd("slow", "grok")})
        self.ready(ids, "grok")
        t0 = time.time()
        r = self.run_in_pane(ids, "--lead", "grok", "--kind", "answer", "--no-review", "q")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertGreater(time.time() - t0, 1.4)
        self.assertIn("waiting for", r.stderr)

    # ----- fallbacks: headless, with one note -----

    def assert_headless(self, r, why):
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("stub answer from grok", r.stdout)
        self.assertEqual(r.stderr.count("runs in the background"), 1, r.stderr)
        self.assertIn(why, r.stderr)

    def test_fallback_not_in_tmux(self):
        self.make_session({"claude": None, "grok": self.fake_cmd()})
        r = self.run_script("team", "--in-pane", "--lead", "grok", "--kind", "answer", "--no-review", "q",
                            cwd=str(self.repo), env=dict(TMUX_PANE="", TRIO_TMUX="", TMUX=""))
        self.assert_headless(r, "not inside tmux")
        self.assertFalse(self.fake_log.exists() and self.fake_log.read_text())

    def test_fallback_not_a_trio_session(self):
        ids = self.make_session({"claude": None, "grok": self.fake_cmd()}, trio=False)
        r = self.run_in_pane(ids, "--lead", "grok", "--kind", "answer", "--no-review", "q")
        self.assert_headless(r, "not a trio session")

    def test_fallback_no_pane_for_that_agent(self):
        ids = self.make_session({"claude": None, "gemini": self.fake_cmd()})
        r = self.run_in_pane(ids, "--lead", "grok", "--kind", "answer", "--no-review", "q")
        self.assert_headless(r, "grok has no pane")

    def test_fallback_pane_at_a_shell_prompt(self):
        ids = self.make_session({"claude": None, "grok": None})
        time.sleep(0.5)
        r = self.run_in_pane(ids, "--lead", "grok", "--kind", "answer", "--no-review", "q")
        self.assert_headless(r, "shell prompt")

    def test_fallback_pane_the_attached_client_is_working_in(self):
        ids = self.make_session({"claude": None, "grok": self.fake_cmd("ok", "grok")})
        self.ready(ids, "grok")
        self.t("select-pane", "-t", ids["grok"])
        # a control-mode client attaches without a terminal: the session now has a client
        client = subprocess.Popen([REAL_TMUX, "-L", self.sock, "-f", str(self.conf), "-C", "attach", "-t", "=s:"],
                                  stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            self.assertTrue(self.wait_for(lambda: self.t("display-message", "-p", "-t", "=s:", "#{session_attached}") == "1"))
            r = self.run_in_pane(ids, "--lead", "grok", "--kind", "answer", "--no-review", "q")
            self.assert_headless(r, "the one you are working in")
            self.assertFalse(self.fake_log.exists() and self.fake_log.read_text(), "nothing may be typed there")
            self.t("select-pane", "-t", ids["claude"])                    # looking at another pane: fine
            r = self.run_in_pane(ids, "--lead", "grok", "--kind", "answer", "--no-review", "q")
            self.assertIn("pane answer from grok", r.stdout)
        finally:
            client.stdin.close()
            client.wait(timeout=10)

    def test_fallback_local_model_has_no_pane(self):
        team = load_script("team", "team_custom_local")
        os.environ["TRIO_TMUX"] = "tmux"
        pane, why = team.pane_target("local")
        self.assertIsNone(pane)
        self.assertIn("local model", why)

    def test_fallback_pane_showing_a_live_view(self):
        ids = self.make_session({"claude": None, "grok": self.fake_cmd()})
        self.t("set-option", "-p", "-t", ids["grok"], "@live", "1")
        r = self.run_in_pane(ids, "--lead", "grok", "--kind", "answer", "--no-review", "q")
        self.assert_headless(r, "background call")

    def test_timeout_never_starts_a_second_copy(self):
        ids = self.make_session({"claude": None, "grok": self.fake_cmd("silent", "grok")})
        self.ready(ids, "grok")
        r = self.run_in_pane(ids, "--lead", "grok", "--kind", "answer", "--no-review", "q",
                             env={"TRIO_PANE_TIMEOUT": "1.5"})
        self.assertEqual(r.returncode, 1)
        self.assertIn("may still be working", r.stderr)
        self.assertIn("no agent could complete", r.stderr)
        log = self.tmp / "stub.log"
        self.assertFalse(log.exists() and log.read_text().strip(), "no background copy may start")

    def test_ctrl_c_stops_waiting_and_says_the_agent_may_still_work(self):
        ids = self.make_session({"claude": None, "grok": self.fake_cmd("silent", "grok")})
        self.ready(ids, "grok")
        e = dict(os.environ)
        e.update(self.team_env(ids))
        p = subprocess.Popen([sys.executable, str(BIN / "team"), "--in-pane", "--lead", "grok", "--kind", "answer",
                              "--no-review", "q"], cwd=str(self.repo), env=e, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True,
                             # a suite started in the background inherits "ignore SIGINT", and Python then keeps it
                             preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
        try:
            self.assertTrue(self.wait_for(lambda: self.fake_log.exists() and self.fake_log.read_text()))
            time.sleep(0.5)
            p.send_signal(signal.SIGINT)
            out, err = p.communicate(timeout=20)
        finally:
            if p.poll() is None:
                p.kill()
                p.communicate()
        self.assertEqual(p.returncode, 130, err)
        self.assertIn("may still be working in its pane", err)
        self.assertEqual(out, "")


class SixPaneSessionTests(TmuxCase):
    """Criterion 3: a real session with five built-in panes and one added agent, rendered on a private server."""

    def test_render(self):
        make_custom_stub(self.stubdir, "aider", "import sys\nprint('AIDER READY: type here')\nsys.stdin.read()")
        self.add_agent("aider", pane="aider --yes", color="#FF8800")
        e = dict(os.environ)
        e.pop("TMUX", None)
        subprocess.run([sys.executable, str(BIN / "agents"), str(self.repo)], capture_output=True, text=True, env=e,
                       stdin=subprocess.DEVNULL, timeout=90)
        name = "ai-" + self.repo.name
        info = self.panes_info(name)
        self.assertEqual(sorted(p["role"] for p in info), ["aider", "claude", "codex", "gemini", "grok", "local", "team"])
        out = os.environ.get("SIXPANE_CAPTURE_DIR")
        if out:
            aider = [p for p in info if p["role"] == "aider"][0]
            self.wait_for(lambda: "AIDERREADY" in "".join(self.t("capture-pane", "-p", "-t", aider["id"]).split()))
            order = sorted(info, key=lambda p: (int(p["left"]), int(p["top"])))
            lines = ["session %s, window 200x50" % name]
            for p in order:
                lines.append("%-7s %-4s left=%-3s top=%-3s %sx%s  colour=%s  label=%r"
                             % (p["role"], p["id"], p["left"], p["top"], p["width"], p["height"], p["color"], p["label"]))
            for p in order:
                lines += ["", "==== %s pane (capture-pane -e -p) ====" % p["role"],
                          self.t("capture-pane", "-e", "-p", "-t", p["id"])]
            Path(out, "six-pane-session.txt").write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    unittest.main()
