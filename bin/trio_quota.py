"""Quota awareness for trio: how much of each agent's subscription is used, and who should lead because of it.

Standard library only. Sources of real data, newest wins, every value carries its age:
  * Claude Code (and Grok, when it sends the same JSON): `trio-statusline` saves the `rate_limits` it is given
    to <data_home>/quota/<agent>.json.
  * Codex: the newest session file under $CODEX_HOME/sessions (default ~/.codex/sessions) holds the last
    `rate_limits` object the service sent; only the tail of the file is read.
  * Every agent: when a call fails with a usage-limit message, a cool-down is recorded in
    <data_home>/quota/cooldown.json until the reset time if the message names one, else for
    TRIO_QUOTA_COOLDOWN hours (default 1).
No data (Gemini, usually Grok) means "treated as available", and is shown as such.

  TRIO_QUOTA=off          turn all of it off; routing behaves as if this module did not exist
  TRIO_QUOTA_MAX=90       an agent at or above this percent on any known window is skipped as a lead
  TRIO_QUOTA_COOLDOWN=1   hours to avoid an agent after a usage-limit failure with no reset time in it
"""
import json
import os
import re
import sys
import time
from pathlib import Path

try:
    import trio_common as tc
except ImportError:                     # the statusline must still work when this folder is odd
    tc = None

AGENTS = ("claude", "grok", "gemini", "codex", "local")
CLOUD = ("claude", "grok", "gemini", "codex")

# label, length of the window in seconds, name used in sentences
WINDOWS = (("5h", 5 * 3600, "5-hour"), ("7d", 7 * 86400, "weekly"), ("30d", 30 * 86400, "monthly"))
WINDOW_SECONDS = {w[0]: w[1] for w in WINDOWS}
WINDOW_NAME = {w[0]: w[2] for w in WINDOWS}

# Failure text that means "this subscription is used up for now" (matched case-insensitively). One list.
FAIL_PATTERNS = (
    r"\b429\b",
    r"rate[ _-]?limit",
    r"usage[ _-]?limit",
    r"\bquota\b",
    r"resource[ _-]?exhausted",
    r"too many requests",
    r"limit (?:reached|exceeded)",
)
FAIL_RE = re.compile("|".join(FAIL_PATTERNS), re.I)

# Who can do what: groups from most to least preferred; inside a group the one with more room goes first.
# claude is last for ordinary work because it is the scarcest; first for sensitive work.
TIERS = {
    "build": (("grok", "codex"), ("claude",)),
    "review": (("grok", "codex"), ("gemini",), ("claude",)),
    "research": (("gemini",), ("grok", "codex"), ("claude",)),
    "answer": (("gemini",), ("grok", "codex"), ("claude",)),
    "draft": (("local",), ("gemini",), ("grok", "codex"), ("claude",)),
}
SENSITIVE_TIERS = {
    "build": (("claude",), ("grok", "codex")),
    "review": (("claude",), ("grok", "codex"), ("gemini",)),
}
REVIEWER_TIERS = (("grok", "gemini", "codex"), ("claude",))


# ---------- settings --------------------------------------------------------------------------

def enabled():
    return os.environ.get("TRIO_QUOTA", "").strip().lower() not in ("off", "0", "no", "false")


def _float_env(name, default):
    try:
        v = float(os.environ.get(name, ""))
    except ValueError:
        return default
    return v if v == v else default


def max_pct():
    return _float_env("TRIO_QUOTA_MAX", 90.0)


def cooldown_hours():
    h = _float_env("TRIO_QUOTA_COOLDOWN", 1.0)
    return h if h > 0 else 1.0


def quota_dir():
    if tc is not None:
        return Path(tc.data_home()) / "quota"
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "trio" / "quota"


def _now(now):
    return time.time() if now is None else float(now)


# ---------- small file helpers ----------------------------------------------------------------

def _read_json(path):
    try:
        with open(str(path), "r", encoding="utf-8", errors="replace") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path, data):
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".%d.tmp" % os.getpid())
        with open(str(tmp), "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh)
        try:
            os.chmod(str(tmp), 0o600)
        except (OSError, NotImplementedError):
            pass
        os.replace(str(tmp), str(path))
        return True
    except OSError:
        return False


def _num(value):
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def _epoch(value):
    """Seconds since 1970 from a number (seconds or milliseconds) or an ISO 8601 string; None if unreadable."""
    f = _num(value)
    if f is not None:
        return f / 1000.0 if f > 1e11 else f
    if isinstance(value, str) and value.strip():
        import datetime
        text = value.strip().replace("Z", "+00:00")
        # Python 3.9's fromisoformat takes only 3 or 6 fractional digits: pad or cut to 6
        text = re.sub(r"\.(\d+)", lambda m: "." + (m.group(1) + "000000")[:6], text, count=1)
        try:
            d = datetime.datetime.fromisoformat(text)
        except ValueError:
            return None
        if d.tzinfo is None:
            d = d.replace(tzinfo=datetime.timezone.utc)
        return d.timestamp()
    return None


# ---------- 1. Claude Code / Grok: the status row feeds a cache -------------------------------

def detect_agent(payload):
    """Which agent sent this status-line JSON? Decided by the model it names; unknown means None (nothing is
    saved rather than attributing one agent's limits to another)."""
    forced = os.environ.get("TRIO_STATUS_AGENT", "").strip().lower()
    if forced in AGENTS:
        return forced
    model = payload.get("model") if isinstance(payload, dict) else None
    text = ""
    if isinstance(model, dict):
        text = "%s %s" % (model.get("id") or "", model.get("display_name") or "")
    elif isinstance(model, str):
        text = model
    text = text.lower()
    if "grok" in text:
        return "grok"
    if "gemini" in text:
        return "gemini"
    if any(k in text for k in ("claude", "sonnet", "opus", "haiku", "fable")):
        return "claude"
    if any(k in text for k in ("gpt", "codex")):
        return "codex"
    return None


def _window_label(key):
    k = str(key).lower()
    if k in ("five_hour", "5h", "primary_5h"):
        return "5h"
    if k in ("seven_day", "7d", "weekly", "week"):
        return "7d"
    if k in ("thirty_day", "30d", "monthly", "month"):
        return "30d"
    return None


def save_rate_limits(agent, rate_limits, now=None):
    """Called by trio-statusline with the `rate_limits` object it received. Returns True when something was saved."""
    if agent not in AGENTS or not isinstance(rate_limits, dict):
        return False
    t = _now(now)
    path = quota_dir() / (agent + ".json")
    old = _read_json(path)
    windows = old.get("windows") if isinstance(old.get("windows"), dict) else {}
    got = False
    for key, val in rate_limits.items():
        label = _window_label(key)
        if label is None or not isinstance(val, dict):
            continue
        used = _num(val.get("used_percentage", val.get("used_percent")))
        if used is None:
            continue
        entry = {"used": used, "seen_at": t}
        reset = _epoch(val.get("resets_at"))
        if reset is not None:
            entry["resets_at"] = reset
        windows[label] = entry
        got = True
    if not got:
        return False
    return _write_json(path, {"agent": agent, "seen_at": t, "windows": windows})


def _valid(entry, label, now):
    """A saved percentage is only good while its window can still be the current one."""
    used = _num(entry.get("used"))
    seen = _num(entry.get("seen_at"))
    if used is None or seen is None:
        return False
    reset = _num(entry.get("resets_at"))
    if reset is not None and reset <= now:
        return False
    return now - seen < WINDOW_SECONDS.get(label, 86400)


def _cached_windows(agent, now):
    data = _read_json(quota_dir() / (agent + ".json"))
    wins = data.get("windows") if isinstance(data.get("windows"), dict) else {}
    out = {}
    for label, entry in wins.items():
        if label in WINDOW_SECONDS and isinstance(entry, dict) and _valid(entry, label, now):
            out[label] = {"used": float(entry["used"]), "seen_at": float(entry["seen_at"]),
                          "resets_at": _num(entry.get("resets_at"))}
    return out


# ---------- 2. Codex: the last rate_limits object in the newest session file -------------------

def codex_home():
    base = os.environ.get("CODEX_HOME")
    if base:
        return Path(base)
    home = tc.home_dir() if tc is not None else Path.home()
    return Path(home) / ".codex"


def _newest_session_files(root, limit=3):
    """Newest *.jsonl files under root, found by walking year/month/day folders newest first (no full scan)."""
    found = []

    def walk(d, depth):
        try:
            entries = sorted(os.listdir(str(d)), reverse=True)
        except OSError:
            return
        files = [d / n for n in entries if n.endswith(".jsonl")]
        files = [f for f in files if f.is_file()]
        found.extend(files)
        if len(found) >= limit:
            return
        if depth < 4:
            for n in entries:
                p = d / n
                if not n.endswith(".jsonl") and p.is_dir():
                    walk(p, depth + 1)
                    if len(found) >= limit:
                        return

    walk(Path(root), 0)

    def mtime(p):
        try:
            return p.stat().st_mtime
        except OSError:
            return 0

    return sorted(found, key=mtime, reverse=True)[:limit]


def _tail(path, size=262144):
    try:
        with open(str(path), "rb") as fh:
            fh.seek(0, os.SEEK_END)
            end = fh.tell()
            fh.seek(max(0, end - size))
            return fh.read().decode("utf-8", "replace")
    except OSError:
        return ""


def _find_rate_limits(obj):
    """The rate_limits object anywhere inside one parsed jsonl line."""
    if isinstance(obj, dict):
        rl = obj.get("rate_limits")
        if isinstance(rl, dict):
            return rl
        for v in obj.values():
            r = _find_rate_limits(v)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find_rate_limits(v)
            if r is not None:
                return r
    return None


def _window_for_minutes(minutes):
    m = _num(minutes)
    if m is None:
        return None
    if m <= 6 * 60:
        return "5h"
    if m <= 8 * 24 * 60:
        return "7d"
    return "30d"


def parse_codex_rate_limits(rl, seen_at):
    """{'primary': {used_percent, window_minutes, resets_at}, 'secondary': ...} -> {label: entry}."""
    out = {}
    if not isinstance(rl, dict):
        return out
    for key in ("primary", "secondary"):
        w = rl.get(key)
        if not isinstance(w, dict):
            continue
        used = _num(w.get("used_percent", w.get("used_percentage")))
        label = _window_for_minutes(w.get("window_minutes"))
        if used is None or label is None:
            continue
        entry = {"used": used, "seen_at": seen_at}
        reset = _epoch(w.get("resets_at"))
        if reset is not None:
            entry["resets_at"] = reset
        out[label] = entry
    return out


def codex_windows(now):
    root = codex_home() / "sessions"
    for f in _newest_session_files(root):
        text = _tail(f)
        try:
            seen = f.stat().st_mtime
        except OSError:
            continue
        for line in reversed(text.splitlines()):
            if '"rate_limits"' not in line:
                continue
            try:
                rl = _find_rate_limits(json.loads(line))
            except ValueError:
                continue
            if not rl:
                continue           # "rate_limits": null (or empty) says nothing; an earlier report may still be valid
            wins = parse_codex_rate_limits(rl, seen)
            wins = {k: v for k, v in wins.items() if _valid(v, k, now)}
            if wins:
                return {k: {"used": float(v["used"]), "seen_at": float(v["seen_at"]),
                            "resets_at": _num(v.get("resets_at"))} for k, v in wins.items()}
            break          # the latest real report in this file is stale; an older one would be older still
    return {}


# ---------- 3. Failures: cool-down ------------------------------------------------------------

_UNITS = (("d", 86400), ("h", 3600), ("m", 60), ("s", 1))


def _unit_seconds(word):
    w = word.lower()
    for u, secs in _UNITS:
        if w.startswith(u):
            return secs
    return 0


def parse_reset(text, now):
    """Seconds-since-1970 when the limit lifts, if the message says so; else None."""
    if not text:
        return None
    m = re.search(r"retry[- ]after[:= ]+(\d+(?:\.\d+)?)\b(?!\s*[a-z])", text, re.I)
    if m:
        return now + float(m.group(1))
    m = re.search(r"(?:try again|retry|resets?|available|again|wait)\s+(?:in|after)\s+([^.\n;]*)", text, re.I)
    if m:
        total = 0.0
        for num, unit in re.findall(r"(\d+(?:\.\d+)?)\s*(days?|d|hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b",
                                    m.group(1), re.I):
            total += float(num) * _unit_seconds(unit)
        if total > 0:
            return now + total
    m = re.search(r"reset\w*[^0-9]{0,40}(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)",
                  text, re.I)
    if m:
        ts = m.group(1).replace(" ", "T", 1)
        ts = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", ts)
        return _epoch(ts)
    return None


def is_limit_message(text):
    return bool(text) and bool(FAIL_RE.search(str(text)))


def record_failure(agent, text, now=None):
    """If `text` (the error of a failed call) is a usage-limit message, remember to avoid `agent` until the limit
    lifts. Returns the cool-down end (epoch seconds) or None. Never raises."""
    try:
        if not enabled() or agent not in CLOUD or not is_limit_message(text):
            return None
        t = _now(now)
        until = parse_reset(str(text), t)
        if until is None or until <= t + 30 or until > t + 8 * 86400:
            until = t + cooldown_hours() * 3600
        path = quota_dir() / "cooldown.json"
        data = {k: v for k, v in _read_json(path).items() if _num(v) is not None and float(v) > t}
        data[agent] = max(until, float(data.get(agent, 0)))
        _write_json(path, data)
        return until
    except Exception:
        return None


MAX_COOLDOWN_SECONDS = 8 * 86400


def cooldowns(now=None):
    t = _now(now)
    limit = t + MAX_COOLDOWN_SECONDS      # a hand-edited huge value must not break time formatting
    return {k: min(float(v), limit) for k, v in _read_json(quota_dir() / "cooldown.json").items()
            if k in AGENTS and _num(v) is not None and float(v) > t}


# ---------- status of one agent ---------------------------------------------------------------

def status(agent, now=None):
    """{'agent', 'windows': {label: {used, seen_at, resets_at}}, 'cooldown_until': epoch|None}."""
    t = _now(now)
    wins = {}
    try:
        wins = codex_windows(t) if agent == "codex" else {}
        for label, entry in _cached_windows(agent, t).items():     # a saved value newer than the codex scan wins
            old = wins.get(label)
            if old is None or entry["seen_at"] >= old["seen_at"]:
                wins[label] = entry
    except Exception:
        wins = {}
    return {"agent": agent, "windows": wins, "cooldown_until": cooldowns(t).get(agent)}


def worst(st):
    """(highest used percent, its window label) over the known windows, or (None, None)."""
    best = (None, None)
    for label, w in st["windows"].items():
        if best[0] is None or w["used"] > best[0]:
            best = (w["used"], label)
    return best


def exhausted(st, limit=None, now=None):
    """'' when the agent has room, else a plain-English reason."""
    t = _now(now)
    limit = max_pct() if limit is None else limit
    until = st.get("cooldown_until")
    if until and until > t:
        return "%s hit a usage limit and is cooling down until %s" % (st["agent"], _clock(until, t))
    used, label = worst(st)
    if used is not None and used >= limit:
        return "%s at %.0f%% of its %s limit" % (st["agent"], used, WINDOW_NAME[label])
    return ""


# an agent that reports nothing is assumed to have room, but ranks behind one known to be under 10% used
UNKNOWN_HEADROOM = 90.0


def headroom(st):
    used, _ = worst(st)
    return UNKNOWN_HEADROOM if used is None else 100.0 - used


def _clock(epoch, now):
    lt = time.localtime(epoch)
    if epoch - now > 20 * 3600:
        return time.strftime("%a %H:%M", lt)
    return time.strftime("%H:%M", lt)


def _age(seconds):
    s = int(max(0, seconds))
    if s < 90:
        return "%ds" % s
    if s < 5400:
        return "%dm" % round(s / 60)
    if s < 2 * 86400:
        return "%dh" % round(s / 3600)
    return "%dd" % round(s / 86400)


# ---------- routing ---------------------------------------------------------------------------

def _eligible(group, installed, states, limit, avoid, now):
    ok = [a for a in group if a not in avoid and installed(a) and not exhausted(states[a], limit, now)]
    return sorted(ok, key=lambda a: -headroom(states[a]))           # stable: ties keep the listed order


def apply(plan, explicit_lead, explicit_reviewer, installed, now=None):
    """Quota step after the router, the heuristics and `enforce`: swap an agent that is out of room for the next
    capable one, and say why in plan['notes']. Never overrides an explicit --lead/--reviewer (warning only).
    `installed(agent)` says whether an agent can be used at all."""
    if not enabled():
        return plan
    t = _now(now)
    limit = max_pct()
    states = {a: status(a, t) for a in AGENTS}
    notes = plan.setdefault("notes", [])
    kind = plan.get("kind")
    sensitive = bool(plan.get("sensitive")) and kind in SENSITIVE_TIERS
    lead = plan["lead"]

    reason = exhausted(states.get(lead, status(lead, t)), limit, t) if lead in states else ""
    if reason:
        if explicit_lead:
            notes.append("warning: %s (you chose it with --lead, so it stays)" % reason)
        else:
            groups = (SENSITIVE_TIERS if sensitive else TIERS).get(kind, TIERS["answer"])
            new = None
            for g in groups:
                got = _eligible(g, installed, states, limit, (lead,), t)
                if got:
                    new = got[0]
                    break
            if new:
                extra = ""
                if sensitive and lead == "claude":
                    extra = " (this is sensitive work and Claude is out, so it goes to a different agent: check the result with extra care)"
                plan["lead"] = new
                notes.append("%s → %s leads%s" % (reason, new, extra))
            else:
                notes.append("%s, and no other agent that can do this has room → %s stays lead" % (reason, lead))

    rev = plan.get("reviewer")
    if rev and rev != "none":
        reason = exhausted(states[rev], limit, t) if rev in states and rev != plan["lead"] else ""
        if rev == plan["lead"]:           # the lead moved onto the reviewer's seat: pick another reviewer
            for g in REVIEWER_TIERS:
                got = _eligible(g, installed, states, limit, (plan["lead"],), t)
                if got:
                    plan["reviewer"] = got[0]
                    break
            else:
                others = [a for g in REVIEWER_TIERS for a in g if a != plan["lead"] and installed(a)]
                plan["reviewer"] = others[0] if others else "none"
            notes.append("%s now leads, so %s reviews instead" % (plan["lead"], plan["reviewer"]))
        elif reason:
            if explicit_reviewer:
                notes.append("warning: %s (you chose it with --reviewer, so it stays)" % reason)
            else:
                new = None
                for g in REVIEWER_TIERS:
                    got = _eligible(g, installed, states, limit, (plan["lead"], rev), t)
                    if got:
                        new = got[0]
                        break
                if new:
                    plan["reviewer"] = new
                    notes.append("%s → %s reviews" % (reason, new))
                else:
                    notes.append("%s, and no other reviewer has room → %s stays reviewer" % (reason, rev))
    return plan


# ---------- the table -------------------------------------------------------------------------

def rows(installed, now=None):
    """One dict per agent, for the table and for --json."""
    t = _now(now)
    limit = max_pct()
    out = []
    for a in AGENTS:
        st = status(a, t)
        row = {"agent": a, "installed": bool(installed(a)), "windows": {}, "cooldown_until": st["cooldown_until"],
               "age_seconds": None, "limited": ""}
        newest = None
        for label, w in st["windows"].items():
            row["windows"][label] = {"used_percent": round(w["used"], 1), "resets_at": w["resets_at"],
                                     "age_seconds": int(max(0, t - w["seen_at"]))}
            newest = w["seen_at"] if newest is None else max(newest, w["seen_at"])
        if newest is not None:
            row["age_seconds"] = int(max(0, t - newest))
        row["limited"] = exhausted(st, limit, t)
        out.append(row)
    return out


def format_table(installed, now=None):
    t = _now(now)
    lines = ["quota" + ("" if enabled() else " (routing by quota is OFF: TRIO_QUOTA=off)") +
             "   an agent at %.0f%% or more is skipped as lead" % max_pct()]
    for r in rows(installed, t):
        name = r["agent"].ljust(7)
        if not r["installed"]:
            lines.append("  %s not installed" % name)
            continue
        if r["agent"] == "local":
            lines.append("  %s free (runs on this machine)" % name)
            continue
        parts = []
        for label, title in (("5h", "5h"), ("7d", "weekly"), ("30d", "monthly")):
            w = r["windows"].get(label)
            parts.append("%s %s" % (title, "%.0f%%" % w["used_percent"] if w else "-"))
        if not r["windows"]:
            body = "no data"
        else:
            body = "  ".join(p.ljust(11) for p in parts).rstrip() + "  seen %s ago" % _age(r["age_seconds"] or 0)
        if r["cooldown_until"]:
            body += "  · cooling down until %s" % _clock(r["cooldown_until"], t)
        elif r["limited"]:
            body += "  · skipped as lead"
        lines.append("  %s %s" % (name, body))
    return "\n".join(lines)


def default_installed(agent):
    """Install check for `trio quota` outside team: a cloud CLI on PATH, or an answering local model."""
    if tc is None:
        return False
    if agent == "local":
        try:
            return tc.local_models(timeout=1) is not None
        except Exception:
            return False
    return tc.which_agent(agent) is not None


def main(argv):
    if any(a in ("-h", "--help") for a in argv):
        sys.stdout.write("usage: trio quota [--json]\n  Shows how much of each agent's subscription is used "
                         "(5-hour, weekly, monthly), how old that number is and\n  whether the agent is cooling down "
                         "after a usage-limit error. team picks its lead agent with this.\n")
        return 0
    if "--json" in argv:
        t = time.time()
        data = {"enabled": enabled(), "max_percent": max_pct(), "agents": rows(default_installed, t)}
        sys.stdout.write(json.dumps(data, indent=2) + "\n")
        return 0
    sys.stdout.write(format_table(default_installed) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
