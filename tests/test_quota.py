"""Quota-aware routing: where the numbers come from (status row, Codex sessions, failed calls), how stale ones
are ignored, and how team uses them. No real agent CLI is ever called."""
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from helpers import IsolatedCase, BIN

import trio_quota as tq


def statusline(payload, env=None):
    e = dict(os.environ, NO_COLOR="1")
    e.update(env or {})
    r = subprocess.run([sys.executable, str(BIN / "trio-statusline")], input=json.dumps(payload), capture_output=True,
                       text=True, env=e, timeout=20)
    assert r.returncode == 0, r.stderr
    return r.stdout


def payload(model="claude-sonnet", five=12, seven=93, reset=None):
    rl = {"five_hour": {"used_percentage": five}, "seven_day": {"used_percentage": seven}}
    if reset:
        rl["seven_day"]["resets_at"] = reset
    return {"model": {"id": model, "display_name": model}, "workspace": {"current_dir": "/x/r", "branch": "main"},
            "rate_limits": rl}


class QuotaCase(IsolatedCase):
    stubs = ("claude", "grok", "gemini")

    def cache(self, agent, windows, seen=None):
        """Write a status-row cache file the way trio-statusline would."""
        seen = time.time() if seen is None else seen
        d = Path(self.data) / "trio" / "quota"
        d.mkdir(parents=True, exist_ok=True)
        (d / (agent + ".json")).write_text(json.dumps({"agent": agent, "seen_at": seen, "windows": {
            k: {"used": v, "seen_at": seen} for k, v in windows.items()}}))

    def plan_lines(self, *args, env=None, repo=None):
        r = self.run_script("team", "-n", "-q", "-C", str(repo or self.tmp), *args, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout


class StatusRowCacheTests(QuotaCase):
    def test_statusline_saves_what_it_was_given_and_prints_the_same_row(self):
        out = statusline(payload())
        self.assertIn("5h:12% 7d:93%", out)
        data = json.loads((self.data / "trio" / "quota" / "claude.json").read_text())
        self.assertEqual(data["windows"]["7d"]["used"], 93)
        self.assertEqual(data["windows"]["5h"]["used"], 12)
        self.assertIn("seen_at", data)

    def test_grok_and_unknown_models(self):
        statusline(payload(model="grok-4"))
        self.assertTrue((self.data / "trio" / "quota" / "grok.json").is_file())
        statusline(payload(model="mystery-model", seven=77))
        self.assertFalse((self.data / "trio" / "quota" / "mystery-model.json").exists())
        self.assertEqual(len(list((self.data / "trio" / "quota").glob("*.json"))), 1)

    def test_no_rate_limits_writes_nothing(self):
        statusline({"model": {"id": "claude-sonnet"}})
        self.assertFalse((self.data / "trio" / "quota").exists())

    def test_reset_time_is_kept_and_a_passed_one_is_stale(self):
        now = time.time()
        tq.save_rate_limits("claude", {"seven_day": {"used_percentage": 95, "resets_at": now + 3600}}, now)
        self.assertEqual(tq.status("claude", now)["windows"]["7d"]["used"], 95)
        self.assertEqual(tq.status("claude", now + 7200)["windows"], {})      # past resets_at
        tq.save_rate_limits("claude", {"five_hour": {"used_percentage": 50}}, now)
        self.assertIn("5h", tq.status("claude", now + 3600)["windows"])
        self.assertNotIn("5h", tq.status("claude", now + 6 * 3600)["windows"])  # older than its own window


class CodexTests(QuotaCase):
    def session(self, lines, age=0):
        d = self.home / ".codex" / "sessions" / "2026" / "12" / "19"
        d.mkdir(parents=True, exist_ok=True)
        f = d / "rollout-2026-12-19T10-00-00-abc.jsonl"
        f.write_text("\n".join(json.dumps(l) for l in lines) + "\n")
        t = time.time() - age
        os.utime(str(f), (t, t))
        return f

    def limits(self, five=None, week=None, reset=None, month=None):
        rl = {"limit_id": "codex", "primary": None, "secondary": None}
        if month is not None:
            rl["primary"] = {"used_percent": month, "window_minutes": 43200, "resets_at": reset}
        if five is not None:
            rl["primary"] = {"used_percent": five, "window_minutes": 300, "resets_at": reset}
        if week is not None:
            rl["secondary"] = {"used_percent": week, "window_minutes": 10080, "resets_at": reset}
        return {"type": "event_msg", "payload": {"type": "token_count", "info": None, "rate_limits": rl}}

    def test_reads_the_last_rate_limits_object(self):
        now = time.time()
        self.session([{"type": "x"}, self.limits(five=10, week=20, reset=now + 999), {"type": "y"},
                      self.limits(five=41, week=96, reset=now + 999), {"type": "z"}])
        w = tq.status("codex", now)["windows"]
        self.assertEqual((w["5h"]["used"], w["7d"]["used"]), (41, 96))
        self.assertIn("weekly limit", tq.exhausted(tq.status("codex", now), 90, now))

    def test_monthly_window_is_recognised(self):
        now = time.time()
        self.session([self.limits(month=21, reset=now + 999)])
        self.assertEqual(tq.status("codex", now)["windows"]["30d"]["used"], 21)

    def test_stale_data_is_ignored(self):
        now = time.time()
        self.session([self.limits(five=99, reset=now - 60)])                  # window already reset
        self.assertEqual(tq.status("codex", now)["windows"], {})
        self.session([self.limits(five=99)], age=6 * 3600)                    # 5h value, file 6 h old
        self.assertEqual(tq.status("codex", now)["windows"], {})
        self.session([self.limits(five=99)], age=60)                          # fresh again
        self.assertEqual(tq.status("codex", now)["windows"]["5h"]["used"], 99)

    def test_codex_home_and_missing_folder(self):
        self.assertEqual(tq.status("codex")["windows"], {})
        other = self.tmp / "ch" / "sessions"
        other.mkdir(parents=True)
        (other / "a.jsonl").write_text(json.dumps(self.limits(week=55)) + "\n")
        os.environ["CODEX_HOME"] = str(self.tmp / "ch")
        self.assertEqual(tq.status("codex")["windows"]["7d"]["used"], 55)

    def test_reading_is_fast_on_a_big_file(self):
        now = time.time()
        f = self.session([self.limits(five=5, reset=now + 999)])
        with open(str(f), "a") as fh:
            for i in range(20000):
                fh.write(json.dumps({"type": "event_msg", "payload": {"text": "x" * 80, "n": i}}) + "\n")
        t0 = time.time()
        w = tq.status("codex", now)["windows"]
        self.assertLess(time.time() - t0, 1.0)
        self.assertEqual(w, {})        # the report is far above the tail that is read: no data, quickly, no crash


class CooldownTests(QuotaCase):
    def test_record_and_expire(self):
        now = 1_000_000.0
        until = tq.record_failure("grok", "Error: 429 usage limit reached. Try again in 2 hours 30 minutes", now)
        self.assertEqual(int(until - now), 9000)
        self.assertIn("cooling down", tq.exhausted(tq.status("grok", now + 60), 90, now + 60))
        self.assertEqual(tq.exhausted(tq.status("grok", now + 9100), 90, now + 9100), "")

    def test_default_hours_and_env(self):
        now = 1_000_000.0
        self.assertEqual(int(tq.record_failure("gemini", "RESOURCE_EXHAUSTED", now) - now), 3600)
        os.environ["TRIO_QUOTA_COOLDOWN"] = "3"
        self.assertEqual(int(tq.record_failure("claude", "You exceeded your quota", now) - now), 3 * 3600)

    def test_iso_reset_time(self):
        now = 1_000_000.0
        self.assertEqual(tq.parse_reset("limit resets at 1970-01-13T00:00:00Z", now), 12 * 86400)

    def test_ordinary_failures_and_local_and_off_are_not_recorded(self):
        self.assertIsNone(tq.record_failure("grok", "exit 3 boom"))
        self.assertIsNone(tq.record_failure("local", "429"))
        os.environ["TRIO_QUOTA"] = "off"
        self.assertIsNone(tq.record_failure("grok", "429 rate limit"))
        self.assertFalse((self.data / "trio" / "quota" / "cooldown.json").exists())

    def test_team_records_a_failed_call(self):
        repo = self.git_repo("p")
        os.environ["STUB_GROK"] = "fail"          # the stub writes "boom" and exits 3: not a limit
        self.run_script("team", "-q", "-C", str(repo), "--kind", "answer", "--lead", "grok", "--no-review", "--", "x")
        self.assertFalse((self.data / "trio" / "quota" / "cooldown.json").exists())


class RoutingTests(QuotaCase):
    def test_a_lead_at_the_limit_is_swapped_and_explained(self):
        repo = self.git_repo("p")
        self.cache("grok", {"7d": 95})
        out = self.plan_lines("--kind", "build", "add a flag to the exporter", repo=repo)
        self.assertIn("lead claude", out)
        self.assertIn("grok at 95% of its weekly limit → claude leads", out)

    def test_claude_out_on_sensitive_work_goes_to_the_next_agent(self):
        repo = self.git_repo("p")
        self.cache("claude", {"7d": 93})
        out = self.plan_lines("fix the login password check", repo=repo)
        self.assertIn("lead grok", out)
        self.assertIn("claude at 93% of its weekly limit → grok leads", out)
        self.assertIn("sensitive", out)

    def test_below_the_limit_nothing_changes(self):
        repo = self.git_repo("p")
        self.cache("grok", {"7d": 40, "5h": 89})
        out = self.plan_lines("--kind", "build", "add a flag", repo=repo)
        self.assertIn("lead grok", out)
        self.assertNotIn("→", out.split("\n\n")[0])

    def test_max_is_configurable(self):
        repo = self.git_repo("p")
        self.cache("grok", {"7d": 60})
        out = self.plan_lines("--kind", "build", "add a flag", repo=repo, env={"TRIO_QUOTA_MAX": "50"})
        self.assertIn("grok at 60% of its weekly limit", out)

    def test_explicit_lead_is_never_overridden(self):
        repo = self.git_repo("p")
        self.cache("grok", {"7d": 99})
        out = self.plan_lines("--kind", "build", "--lead", "grok", "add a flag", repo=repo)
        self.assertIn("lead grok", out)
        self.assertIn("warning: grok at 99% of its weekly limit", out)

    def test_explicit_reviewer_is_never_overridden(self):
        repo = self.git_repo("p")
        self.cache("gemini", {"5h": 99})
        out = self.plan_lines("--kind", "build", "--lead", "grok", "--reviewer", "gemini", "add a flag", repo=repo)
        self.assertIn("reviewer gemini", out)
        self.assertIn("warning: gemini at 99%", out)

    def test_a_cooled_down_reviewer_is_replaced(self):
        repo = self.git_repo("p")
        tq.record_failure("gemini", "429 too many requests")
        out = self.plan_lines("--kind", "build", "add a flag", repo=repo)
        self.assertIn("cooling down", out)
        self.assertIn("reviewer claude", out)

    def test_off_gives_the_same_plan_as_no_data(self):
        repo = self.git_repo("p")
        base = self.plan_lines("--kind", "build", "add a flag", repo=repo, env={"TRIO_QUOTA": "off"})
        self.cache("grok", {"7d": 99})
        again = self.plan_lines("--kind", "build", "add a flag", repo=repo, env={"TRIO_QUOTA": "off"})
        self.assertEqual(base, again)
        self.assertNotIn("quota", again)
        self.assertIn("lead grok", again)

    def test_plan_prints_the_table(self):
        repo = self.git_repo("p")
        self.cache("claude", {"5h": 12, "7d": 95})
        out = self.plan_lines("--kind", "build", "add a flag", repo=repo)
        row = [l for l in out.splitlines() if l.strip().startswith("claude ")][-1]
        self.assertIn("5h 12%", row)
        self.assertIn("weekly 95%", row)
        self.assertIn("skipped as lead", row)
        self.assertTrue([l for l in out.splitlines() if l.strip().startswith("gemini") and "no data" in l])
        self.assertTrue([l for l in out.splitlines() if l.strip().startswith("codex") and "not installed" in l])

    def test_everyone_out_keeps_the_lead(self):
        repo = self.git_repo("p")
        for a in ("claude", "grok", "gemini"):
            self.cache(a, {"7d": 99})
        out = self.plan_lines("--kind", "build", "add a flag", repo=repo)
        self.assertIn("lead grok", out)
        self.assertIn("no other agent", out)

    def test_more_headroom_wins_between_equals(self):
        installed = lambda a: a in ("grok", "codex", "claude")
        now = time.time()
        self.cache("grok", {"7d": 80})
        tq.save_rate_limits("codex", {"seven_day": {"used_percentage": 20}}, now)
        plan = {"kind": "build", "lead": "claude", "reviewer": "grok", "notes": [], "sensitive": False}
        self.cache("claude", {"7d": 95})
        tq.apply(plan, None, None, installed, now)
        self.assertEqual(plan["lead"], "codex")
        self.assertEqual(plan["reviewer"], "grok")

    def test_trio_quota_command(self):
        self.cache("claude", {"7d": 50})
        r = self.run_script("agents", "quota")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("weekly 50%", r.stdout)
        j = self.run_script("agents", "quota", "--json")
        data = json.loads(j.stdout)
        claude = [a for a in data["agents"] if a["agent"] == "claude"][0]
        self.assertEqual(claude["windows"]["7d"]["used_percent"], 50)


if __name__ == "__main__":
    unittest.main()
