---
name: set-priority
description: Use when Sean asks to classify and set the Priority GitHub Issue Field on open issues across an organization or repository (for daily cron sweeps or manual catch-up). Requires a target and a time period; asks for either if omitted.
---

# Set Priority on open issues

Sean invokes this skill with `/set-priority <org | owner/repo> <time period>` (or runs it on a daily schedule across an organization such as `ponylang`). The request authorizes reading issues and code, setting the `Priority` GitHub Issue Field via GraphQL, and posting the summary report to internal Zulip. Metadata-only sweeps do not reserve issues on Zulip or assign Sean on GitHub.

## Required inputs

Before scanning or modifying issues, confirm you have both inputs:

1. **Target (`<org>` or `<owner/repo>`)** — an organization (scans all non-archived repositories) or a single repository. If omitted, ask which target to use.
2. **Time period** — if omitted, ask Sean what time period to cover (for example: `last 2 days` for a daily cron with 48-hour overlap, `last 30 days`, `since YYYY-MM-DD`, or `all`). Do not default to all open issues without asking.

If both are missing, ask for both in one question and wait for Sean's answer. Filter by issue `createdAt` unless Sean specifies `updated`.

For daily cron runs, use a **48-hour (`last 2 days`) overlap window**. Because this skill skips issues that already have `Priority` set, the overlap guarantees a missed or delayed run leaves no gap.

## Fetch open issues and check fields

Use [issue-field.py](../graphql-bash/issue-field.py) (`~/.claude/skills/graphql-bash/issue-field.py` or `~/.agents/skills/graphql-bash/issue-field.py`). `Priority` is a GitHub **Issue Field**, not a GitHub Projects v2 field (`projectsV2`). Do not hand-write GraphQL.

1. List unset open issues for the requested time period (omit `--unset` only if Sean explicitly asks to re-classify existing values; use `--updated-since` if Sean specifies `updated`):
   - Organization: `python3 ~/.claude/skills/graphql-bash/issue-field.py list-org ORG --field "Priority" --unset --since YYYY-MM-DD` (if it warns that GitHub Search matched > 900 issues, split the date range or run `list` per repository).
   - Single repository: `python3 ~/.claude/skills/graphql-bash/issue-field.py list OWNER/REPO --field "Priority" --unset --since YYYY-MM-DD` (omit `--since` for `all`).
2. For each repository with candidate issues, verify `Priority` is defined with `issue-field.py options OWNER/REPO "Priority"`. If a repository does not define `Priority`, skip its issues and note that in the report.

## Classify each issue

Read each candidate issue's body, comments, and labels. Inspect the relevant code when the report alone does not clarify user impact.

Classify by severity and breadth of impact on users so the highest-impact issues get fixed first:

- **`Urgent`**: Security vulnerabilities, data loss or corruption, runtime crashes or silent miscompilations in common paths, or broken builds or releases blocking all users.
- **`High`**: Correctness bugs affecting real users, crashes or hangs in narrower paths, broken core API behavior, or high-impact regressions without a practical workaround.
- **`Medium`**: Real bugs with reasonable workarounds, edge-case behavioral bugs, meaningful missing functionality or usability gaps, or important test and reliability gaps.
- **`Low`**: Minor polish, cosmetic or documentation improvements, nice-to-have enhancements, internal cleanup, or low-impact edge cases.

## Apply and report

Set `Priority` directly on each classified issue with:

```sh
python3 ~/.claude/skills/graphql-bash/issue-field.py set OWNER/REPO NUMBER "Priority" LEVEL --rationale "Short reason (<= 280 chars)"
```

`issue-field.py` verifies the mutation echoes the expected option name and exits non-zero on failure.

### Reporting on Zulip

Load `/zulip` and report to the `issue-triage` channel on Pony Development (create the channel with a short description and subscribe Sean if it does not exist yet):

- **Org-wide run**: post to topic `Priority`, grouping updated issues by repository.
- **Single-repo run**: post to topic `<owner/repo> — Priority`.
- Use explicit Markdown links for every issue (`[owner/repo#N](https://github.com/owner/repo/issues/N)`), and include assigned `Priority`, short rationale, skipped counts, and any failures.
- **Stay quiet on zero changes**: if 0 issues were updated and no errors occurred, do not post to Zulip (if run interactively in the CLI, print a one-line `0 issues updated` summary there). Always post if errors occurred so failures are not silent.
