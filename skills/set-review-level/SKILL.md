---
name: set-review-level
description: Use when Sean asks to classify and set the Review Level GitHub Issue Field on open issues across an organization or repository (for daily cron sweeps or manual catch-up). Requires a target and a time period; asks for either if omitted.
---

# Set Review Level on open issues

Sean invokes this skill with `/set-review-level <org | owner/repo> <time period>` (or runs it on a daily schedule across an organization such as `ponylang`). The request authorizes reading issues and code, setting the `Review Level` GitHub Issue Field via GraphQL, and posting the summary report to internal Zulip. Metadata-only sweeps do not reserve issues on Zulip or assign Sean on GitHub.

## Required inputs

Before scanning or modifying issues, confirm you have both inputs:

1. **Target (`<org>` or `<owner/repo>`)** — an organization (scans all non-archived repositories) or a single repository. If omitted, ask which target to use.
2. **Time period** — if omitted, ask Sean what time period to cover (for example: `last 2 days` for a daily cron with 48-hour overlap, `last 30 days`, `since YYYY-MM-DD`, or `all`). Do not default to all open issues without asking.

If both are missing, ask for both in one question and wait for Sean's answer. Filter by issue `createdAt` unless Sean specifies `updated`.

For daily cron runs, use a **48-hour (`last 2 days`) overlap window**. Because this skill skips issues that already have `Review Level` set, the overlap guarantees a missed or delayed run leaves no gap.

## Fetch open issues and check fields

Use [issue-field.py](../graphql-bash/issue-field.py) (`~/.claude/skills/graphql-bash/issue-field.py` or `~/.agents/skills/graphql-bash/issue-field.py`). `Review Level` is a GitHub **Issue Field**, not a GitHub Projects v2 field (`projectsV2`). Do not hand-write GraphQL.

1. List unset open issues for the requested time period (omit `--unset` only if Sean explicitly asks to re-classify existing values; use `--updated-since` if Sean specifies `updated`):
   - Organization: `python3 ~/.claude/skills/graphql-bash/issue-field.py list-org ORG --field "Review Level" --unset --since YYYY-MM-DD` (if it warns that GitHub Search matched > 900 issues, split the date range or run `list` per repository).
   - Single repository: `python3 ~/.claude/skills/graphql-bash/issue-field.py list OWNER/REPO --field "Review Level" --unset --since YYYY-MM-DD` (omit `--since` for `all`).
2. For each repository with candidate issues, verify `Review Level` is defined with `issue-field.py options OWNER/REPO "Review Level"`. If a repository does not define `Review Level`, skip its issues and note that in the report.

## Classify each issue

Read each candidate issue's body, comments, and labels. Inspect the affected code when the report alone does not clarify the risk.

Classify by how damaging a wrong fix or regression in that area would be, aligned with the active profile's "Mandatory review checkpoints":

- **`High`**: High blast radius or hard-to-catch failure modes — type system or reference capabilities, runtime, GC, scheduler, concurrency, memory safety, FFI, security, public API changes, cross-subsystem or ownership boundary changes, or non-obvious design.
- **`Medium`**: Bounded bug fixes, moderate refactors, straightforward tests, small pattern-following features, or mechanical multi-file documentation or configuration updates.
- **`Low`**: Local, low-risk changes where a mistake causes limited pain — CI or workflow tweaks, build or tooling adjustments, isolated scripts, or small local cleanups.
- **`None`**: Trivial changes with zero behavior risk — typos, small documentation edits, comment tweaks, or one-line link fixes.

When an issue sits on the border between two levels, choose the higher level (`Review Level` is a floor).

## Apply and report

Set `Review Level` directly on each classified issue with:

```sh
python3 ~/.claude/skills/graphql-bash/issue-field.py set OWNER/REPO NUMBER "Review Level" LEVEL --rationale "Short reason (<= 280 chars)"
```

`issue-field.py` verifies the mutation echoes the expected option name and exits non-zero on failure.

### Reporting on Zulip

Load `/zulip` and report to the `issue-triage` channel on Pony Development (create the channel with a short description and subscribe Sean if it does not exist yet):

- **Org-wide run**: post to topic `Review Level`, grouping updated issues by repository.
- **Single-repo run**: post to topic `<owner/repo> — Review Level`.
- Use explicit Markdown links for every issue (`[owner/repo#N](https://github.com/owner/repo/issues/N)`), and include assigned `Review Level`, short rationale, skipped counts, and any failures.
- **Stay quiet on zero changes**: if 0 issues were updated and no errors occurred, do not post to Zulip (if run interactively in the CLI, print a one-line `0 issues updated` summary there). Always post if errors occurred so failures are not silent.
