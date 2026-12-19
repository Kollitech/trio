"""Findings from the review of the quota work: each has a test."""
import json
import os
import time
import unittest

import trio_quota as tq
import trio_mcp
from test_quota import QuotaCase


class FixTests(QuotaCase):
    def session(self, lines):
        d = self.home / ".codex" / "sessions" / "2026" / "12" / "19"
        d.mkdir(parents=True, exist_ok=True)
        f = d / "rollout-2026-12-19T10-00-00-abc.jsonl"
        f.write_text("\n".join(json.dumps(l) if not isinstance(l, str) else l for l in lines) + "\n")

    def limits(self, five, reset):
        rl = {"primary": {"used_percent": five, "window_minutes": 300, "resets_at": reset}, "secondary": None}
        return {"type": "event_msg", "payload": {"type": "token_count", "rate_limits": rl}}

    def test_a_null_rate_limits_line_does_not_hide_an_earlier_valid_report(self):
        now = time.time()
        null_line = {"type": "event_msg", "payload": {"type": "token_count", "rate_limits": None}}
        self.session([self.limits(97, now + 999), null_line, null_line])
        self.assertEqual(tq.status("codex", now)["windows"]["5h"]["used"], 97)

    def test_a_stale_report_still_stops_the_search(self):
        now = time.time()
        self.session([self.limits(10, now + 999), self.limits(99, now - 60)])     # the newest one has reset: older is older
        self.assertEqual(tq.status("codex", now)["windows"], {})

    def test_known_low_use_ranks_ahead_of_no_data(self):
        now = time.time()
        installed = lambda a: a in ("grok", "codex", "claude")
        self.cache("grok", {"7d": 5})                      # known: 5% used
        plan = {"kind": "build", "lead": "claude", "reviewer": "gemini", "notes": [], "sensitive": False}
        self.cache("claude", {"7d": 95})
        tq.apply(plan, None, None, installed, now)         # codex has no data at all
        self.assertEqual(plan["lead"], "grok")
        self.assertLess(tq.UNKNOWN_HEADROOM, 100.0)
        self.assertEqual(tq.headroom({"windows": {}}), tq.UNKNOWN_HEADROOM)

    def test_no_data_still_beats_a_nearly_full_agent(self):
        installed = lambda a: a in ("grok", "codex", "claude")
        now = time.time()
        self.cache("grok", {"7d": 80})
        plan = {"kind": "build", "lead": "claude", "reviewer": "gemini", "notes": [], "sensitive": False}
        self.cache("claude", {"7d": 95})
        tq.apply(plan, None, None, installed, now)
        self.assertEqual(plan["lead"], "codex")

    def test_a_huge_cooldown_is_clamped(self):
        now = time.time()
        d = self.data / "trio" / "quota"
        d.mkdir(parents=True, exist_ok=True)
        (d / "cooldown.json").write_text(json.dumps({"grok": 1e20, "gemini": now + 3600}))
        got = tq.cooldowns(now)
        self.assertLessEqual(got["grok"], now + tq.MAX_COOLDOWN_SECONDS)
        self.assertAlmostEqual(got["gemini"], now + 3600, places=0)
        text = tq.format_table(lambda a: True, now)                   # must not raise on the huge value
        self.assertIn("cooling down", text)

    def test_a_changed_reviewer_is_explained(self):
        now = time.time()
        installed = lambda a: a in ("grok", "gemini", "claude")
        plan = {"kind": "build", "lead": "grok", "reviewer": "gemini", "notes": [], "sensitive": False}
        self.cache("grok", {"7d": 99})
        tq.apply(plan, None, None, installed, now)
        # grok is skipped as lead; the new lead may land on the reviewer's seat: then the note must say who reviews now
        if plan["lead"] == "gemini":
            self.assertTrue(any("reviews instead" in n for n in plan["notes"]), plan["notes"])
        plan = {"kind": "build", "lead": "gemini", "reviewer": "gemini", "notes": [], "sensitive": False}
        self.cache("claude", {"7d": 1})
        plan["lead"], plan["reviewer"] = "grok", "grok"
        self.cache("grok", {"7d": 1})
        tq.apply(plan, None, None, installed, now)
        self.assertNotEqual(plan["lead"], plan["reviewer"])
        self.assertTrue(any("reviews instead" in n for n in plan["notes"]), plan["notes"])

    def test_iso_dates_with_odd_fraction_lengths(self):
        base = tq._epoch("2026-12-19T10:00:00+00:00")
        self.assertIsNotNone(base)
        for text in ("2026-12-19T10:00:00.5Z", "2026-12-19T10:00:00.12345678901Z", "2026-12-19T10:00:00.1234+00:00",
                     "2026-12-19T10:00:00.12Z"):
            got = tq._epoch(text)
            self.assertIsNotNone(got, text)
            self.assertAlmostEqual(got, base, delta=1.0)

    def test_team_plan_through_mcp_shows_the_quota_lines(self):
        repo = self.git_repo("p")
        self.cache("claude", {"7d": 50})
        text, err = trio_mcp.call_tool("team_plan", {"task": "explain this repo", "cwd": str(repo)})
        self.assertFalse(err, text)
        self.assertIn("quota", text)
        self.assertIn("weekly 50%", text)


if __name__ == "__main__":
    unittest.main()
