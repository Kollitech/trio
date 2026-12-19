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
