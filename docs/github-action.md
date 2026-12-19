# trio review on every pull request

`Kolltiech/trio` is also a GitHub Action. It runs `team` in review mode on the pull request's diff with
Claude Code, Codex or Gemini CLI and keeps one comment on the PR up to date with the findings.

```yaml
# .github/workflows/trio-review.yml
name: trio review
on:
  pull_request:
permissions:
  contents: read
  pull-requests: write
jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - uses: Kolltiech/trio@v0.2.0
        with:
          reviewer: claude          # or codex, gemini
          # checker: gemini         # optional second opinion from another model family
        env:
          ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
          # OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}
          # GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}
```

Notes
- Use `pull_request`, not `pull_request_target`. Secrets are not given to pull requests from forks, so the
  action skips (with a warning) instead of running someone else's code with your keys.
- The reviewer runs read-only (plan mode). The diff is treated as untrusted input.
- `max-diff-kb` (default 200) caps how much of a big diff is sent.
- `comment: false` writes the review to the job summary only.
