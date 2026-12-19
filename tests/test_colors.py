import os
import shutil
import subprocess
import unittest
from unittest import mock

from helpers import IsolatedCase

TMUX = shutil.which("tmux")   # found before the test narrows PATH

import trio_common as tc


class ColorTests(IsolatedCase):
    def test_every_role_has_a_distinct_colour(self):
        with mock.patch.dict(os.environ, {"TRIO_COLORS": ""}):
            got = tc.pane_colors()
        self.assertEqual(set(got), {"claude", "grok", "gemini", "codex", "local", "team"})
        self.assertEqual(len(set(got.values())), len(got))

    def test_override_and_bad_values(self):
        with mock.patch.dict(os.environ, {"TRIO_COLORS": "grok=#ffffff, codex=green kai=colour33 gemini=red;rm claude=#12"}):
            got = tc.pane_colors()
        self.assertEqual(got["grok"], "#ffffff")
        self.assertEqual(got["codex"], "green")
        self.assertEqual(got["local"], "colour33")
        self.assertEqual(got["gemini"], tc.PANE_COLORS["gemini"])   # injected text refused
        self.assertEqual(got["claude"], tc.PANE_COLORS["claude"])   # short hex refused

    def test_off(self):
        with mock.patch.dict(os.environ, {"TRIO_COLORS": "off"}):
            self.assertEqual(tc.pane_colors(), {})
            self.assertEqual(tc.pane_color_options("claude"), [])

    def test_options(self):
        with mock.patch.dict(os.environ, {"TRIO_COLORS": ""}):
            opts = dict(tc.pane_color_options("gemini"))
        self.assertEqual(opts["@color"], "#4285F4")
        self.assertEqual(opts["pane-border-style"], "fg=#4285F4")
        self.assertEqual(tc.pane_color_options("nobody"), [])

    @unittest.skipUnless(TMUX, "needs tmux")
    def test_tmux_renders_badge(self):
        sock = "trio-colors-%d" % os.getpid()
        t = [TMUX, "-L", sock, "-f", os.devnull]
        try:
            subprocess.run(t + ["new-session", "-d", "-s", "c", "-x", "80", "-y", "20", "sleep 20"], check=True)
            for k, v in [("@label", "CLAUDE"), ("@color", "#D97757")]:
                subprocess.run(t + ["set-option", "-p", "-t", "c", k, v], check=True)
            out = subprocess.run(t + ["display-message", "-p", "-t", "c", tc.BORDER_FORMAT],
                                 capture_output=True, text=True, check=True).stdout
            self.assertIn("bg=#D97757", out.replace("#d97757", "#D97757"))
            self.assertIn("CLAUDE", out)
            subprocess.run(t + ["set-option", "-p", "-u", "-t", "c", "@color"], check=True)
            out = subprocess.run(t + ["display-message", "-p", "-t", "c", tc.BORDER_FORMAT],
                                 capture_output=True, text=True, check=True).stdout
            self.assertNotIn("bg=", out)
        finally:
            subprocess.run(t + ["kill-server"], capture_output=True)


if __name__ == "__main__":
    unittest.main()
