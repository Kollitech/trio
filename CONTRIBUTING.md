# Contributing to trio

Thanks for helping. Bug reports, small fixes and new agent integrations are all welcome.

## Before you start
- For anything bigger than a small fix, open an issue first so we can agree on the approach.
- Security problems go through GitHub's private reporting, not a public issue (see [SECURITY.md](SECURITY.md)).

## Ground rules for the code
- **Standard library only.** trio runs anywhere Python 3.9+ and tmux run; no third-party packages.
- **Python 3.9 syntax.** No `match`, and no `X | Y` type unions at run time.
- **Three platforms.** macOS, Linux and native Windows (plus WSL2). Use `pathlib`, and guard anything POSIX-only.
- **User text never reaches a shell or a command line.** Prompts go on stdin or in a 0600 temp file. On Windows,
  `.cmd` children are a known hazard; see `check_batch_args` in `bin/trio_common.py`.
- **Commands stay short.** A bare word should work, with sensible defaults instead of required flags.

## Running the tests

```sh
python3 -m unittest discover -s tests
```

- Run it outside tmux (`env -u TMUX -u TMUX_PANE ...`), or the session tests notice they are inside one.
- The tests never start a real `claude`, `grok`, `gemini`, `codex`, `gh` or tmux server. Agent CLIs are stubs
  on a narrowed PATH (see `tests/helpers.py`), and tmux tests use a private socket (`tmux -L <name> -f /dev/null`).
  New tests must keep it that way.
- The whole suite runs on every push: macOS and Ubuntu with Python 3.9 and 3.13, native Windows with 3.9 and 3.13,
  and WSL2.

## Adding support for another agent CLI
In most cases you don't need to change the code. Try `trio add <name> "<command>" --ask "<headless command>"`
first. If an agent deserves built-in support (a role, a pane in the default layout, a one-shot helper), open an
issue describing:
- its headless mode;
- how it takes a prompt (stdin or a file);
- how it reports usage, if it does.

## Pull requests
- Keep each one focused, add tests for the behaviour you change, and update the README if a user would notice.
- Plain commit messages; describe what changed and why.
