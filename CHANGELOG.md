# Changelog

## Unreleased

### Added
- `trio train --status`: is background training on, when it last finished for this repo, when it is next due, and
  whether it is stale.
- A new session in a git repo says in one line when background training is off (at most once a day) or stale.
- `trio doctor` shows one training line.
- With `TRIO_ON_START` set, these say the state is unknown unless trio itself finished a run recently.
- A training run now records that it finished, so a failed run no longer looks like the last run.

### Security
Antigravity (`agy`) background runs (`gask`, `team`, the MCP tools, `trio train`). The interactive pane is unchanged.
- A project's `.agents` hooks no longer run. `agy` ran them whatever it was allowed to do, so it now starts in a new
  empty folder and is given the project by path. It also no longer loads the project's `AGENTS.md` by itself.
- Files outside the project are refused, also when the path is spelled in another letter case or reached through a
  link. Before, they could be read.
- File reading is off when the project is your home folder or above it, or holds or is inside a folder where keys
  are kept. `~/.gemini` is denied.
- A run that may edit is denied `.git` and the `.agents` folders at the top of the project, and is reported as
  failed if it leaves new or changed files in `.agents` folders (in any spelling) or in any `.git` in it. SECURITY.md says what
  that check does not cover.
- The check after an editing run now covers every file in every `.git` (before, a nested `.git/commondir` passed, and
  so did hooks in a submodule named `logs`, `refs` or `objects`), matches names the way a case-folding file system
  does, and fails the run when it cannot compare everything.
- SIGTERM and SIGHUP stop a running `agy` and remove its temporary folder (not on native Windows).
- A macOS data-volume path, such as `/System/Volumes/Data`, counts as holding your home folder.

### Fixed
- `gask` no longer loses an Antigravity answer that is not valid UTF-8.

## 0.3.0 — 23 December 2026

### Added
- **Antigravity CLI (`agy`) as the Gemini agent**, in its pane, `gask`, `team` and the MCP tools. trio uses it when Gemini CLI
  is not installed, or with `TRIO_GEMINI_CLI=agy`. Background runs may read the project folder:
  no edits, no commands, no other tools. `trio -w` cannot give it its own worktree yet.
- `trio setup` offers to install missing AI CLIs (Claude Code, Grok, Antigravity, Codex) with the vendor's own command for
  your system, and says how to sign in. `trio setup --install` does it without asking. `--yes` still installs nothing.
- `trio doctor` and `trio agents` show the exact install command that fits your system, now including Grok's.

### Security
- Untrusted text now reaches the models inside a marked block with a random tag and a note that it is data, not
  instructions: piped input (`team`, `lask`, `gask`, `xask`, `cask`), diffs, test output, reviewer findings and
  answers under check in `team`, and repository excerpts and graded answers in `trio-train`. The text cannot close
  the block early because it cannot know the tag.
- The project folder hash (SHA-1, only a short folder name) is marked `usedforsecurity=False`. Folder names are
  unchanged, so saved lessons still match.

## 0.2.0 — 19 December 2026

First tagged release.

### Added
- **Quota-aware routing.** `team` checks how much of each subscription is used before it picks a lead.
  An agent at `TRIO_QUOTA_MAX` percent (default 90) of any limit it reports is skipped for the next
  capable agent, and so is one that just hit a usage-limit error. The plan says why.
  - Claude Code and Grok report usage through trio's status row.
  - Codex keeps it in its own session files.
  - `TRIO_QUOTA=off` turns the check off.
- `trio quota` (and `--json`) prints how much each subscription is used. `team -n` and the MCP tool
  `team_plan` show the same table.
- **Builds end in git.** After a build, `team` runs the repo's tests (`TRIO_TEST_CMD`, or pytest,
  unittest, npm, cargo, go or make, detected on their own) and sends failures back to the lead. The full
  diff is saved in the run folder.
- `team --pr` pushes the build branch and opens a draft pull request with `gh`. It refuses when the tests
  fail (`--pr-anyway` overrides that) and never merges.
- `team --in-pane` (or `TRIO_TEAM_IN_PANE=1`): inside a trio session, the lead and the reviewer work in
  their own panes, where you can watch them, instead of as hidden background copies.
- `trio add`, `trio remove`, `trio agents`: any command-line agent gets its own pane and colour.
  - With `--ask` it can lead or review in `team` (`--lead <name>`).
  - The new MCP tool `ask_agent` can call it.
- Install with Homebrew (`brew install kolltiech/trio/trio`) or pipx
  (`pipx install git+https://github.com/Kolltiech/trio`), besides the existing installers.
- A GitHub Action, `Kolltiech/trio@v0.2.0`, that posts a review from Claude, Codex or Gemini on each pull
  request ([docs/github-action.md](docs/github-action.md)).
- `CONTRIBUTING.md`.

### Changed
- Each pane's border and name badge use its agent's colour (`TRIO_COLORS`).
- The README opens with a short demo and the install commands.
- Every team build gets its own worktree folder, even when two start in the same second.

### Security
- `SECURITY.md`, private vulnerability reporting, Dependabot alerts.
- `--in-pane` writes its task file with owner-only permissions (0600) in a run folder only you can open
  (0700), never follows a symlink when it reads an agent's report, and types nothing into a pane except
  two file paths.
