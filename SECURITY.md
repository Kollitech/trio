# Security policy

## Supported versions

trio is released from `main`. Only the latest commit on `main` gets security fixes; update with the
installer (`install.sh` or `install.ps1`) to pick them up.

## Reporting a vulnerability

Please do not open a public issue for a security problem. Report it privately through GitHub:
**Security → Report a vulnerability** on this repository.

Include what you ran, what happened, and the platform (macOS, Linux, Windows native or WSL2). You should
hear back within 7 days. If the report is confirmed, a fix goes to `main` and the advisory is published
once it is out; if it is declined, you get the reason.

## Scope

trio runs other AI CLIs (Claude, Grok, Gemini, Codex, a local model) on your machine and passes your
prompts to them. Problems in those CLIs belong to their own projects. In scope here: trio running a
command or reading a file you did not ask for, text from a prompt or a repo reaching a shell or a
command line, the MCP server (`trio-mcp`) reaching folders outside its allowed roots, and secrets
leaking into training lessons or logs.

## Antigravity (`agy`) background runs

These are the limits trio puts on `agy` when it runs it for you (`gask`, `team`, the MCP tools, `trio train`). They
are `agy`'s own permission rules, not a sandbox, and were checked with agy 1.5.22 on macOS.

Covered:
- It starts in a new, empty temporary folder, so hooks, plugins and `AGENTS.md` in your project are not loaded. trio
  refuses to start it if that temporary folder is inside a git work tree.
- It reads the project folder; other files are refused, apart from what your own settings allow (below). Commands,
  MCP tools, URL fetches and writes (unless the run is an editing one) are refused.
- No file is read or written when the project is your home folder or above it, or holds or is inside `~/.ssh`,
  `~/.aws`, `~/.gnupg`, `~/.config/gh` or `~/.gemini`. Start trio from a project folder to let it read files.
- Today `team` never gives Antigravity a build, so trio's commands only run it read-only. A run that may edit is
  limited anyway: it is denied `.git`, `.agents`, `.agent`, `_agents` or `_agent` at the top of the project. An odd
  spelling the file system treats as the same name can still be written there, and deeper down there is no rule: trio compares everything in those folders, and in every `.git`, before and after,
  and reports the run as failed, naming the files. It also fails the run when there is too much to compare. It does
  not delete anything. Git work by you or an editor during such a run also changes `.git` and fails it.
- If trio gets SIGTERM or SIGHUP (a closed terminal) during a run, it stops `agy` and removes the temporary folder.
  Native Windows has no such handling, and nothing can do this after SIGKILL.

Not covered:
- **Web search and helper agents** have no permission rule that refuses them. Text given to `agy`, or read by it, can
  end up in a search query.
- **Your own global `agy` settings still apply.** Folders you have allowed there can be read (and, in an editing run,
  written) in trio's runs too. A broad one, such as your home folder, also weakens trio's denies, because a deny for a
  folder below an allowed one can be bypassed by changing its letter case.
- The before-and-after comparison covers only those names. An editing run can still change other files that run later
  (a `Makefile`, `package.json` scripts, another tool's settings, hooks kept in `core.hooksPath` such as `.husky`), a
  file or folder outside `.git` that git's settings already point to, or make a bare repository in a folder not named
  `.git`. Deleted files are not reported, and after a run stopped by a signal nothing is compared. Review the changes
  before using git there.
- An agent added with `trio add ... --ask "agy ..."` gets none of these limits and starts in your project.
- **The interactive Gemini pane** is `agy` as you run it yourself: it starts in your project and runs its hooks.
  Do not open a session with `agy` in a repository you do not trust.
