---
name: set-priority
description: Use when Sean asks to classify and set the Priority GitHub Issue Field on open issues in a repository. Requires a repository and a time period; asks for either if omitted.
---

# Set Priority on open issues

Sean invokes this skill with `/set-priority <owner/repo> <time period>` (or asks to set `Priority` on open issues in a repository). The request authorizes reading issues and code, and setting the `Priority` GitHub Issue Field via GraphQL.

## Required inputs

Before scanning or modifying issues, confirm you have both inputs:

1. **Repository (`<owner/repo>`)** — if omitted, ask which repository to use.
2. **Time period** — if omitted, ask Sean what time period to cover (for example: all open issues, issues created since a date, or issues created or updated in the last N days). Do not default to all open issues without asking.

If both are missing, ask for both in one question and wait for Sean's answer.

## Fetch open issues and resolve field IDs

Load `/graphql-bash` and follow [set-issue-field.md](../graphql-bash/references/set-issue-field.md). `Priority` is a GitHub **Issue Field** (`issueFieldValues` / `repository.issueFields`), not a GitHub Projects v2 field (`projectsV2`).

1. Query `repository.issueFields` once to resolve the `Priority` field node ID and option node IDs (`Urgent`, `High`, `Medium`, `Low`). If the repository does not define `Priority`, stop and report that to Sean.
2. List open issues across all pages with their `id`, `number`, `title`, `createdAt`, `updatedAt`, and `issueFieldValues`.
3. Filter to the requested time period.
4. Skip issues that already have `Priority` set unless Sean explicitly asks to re-classify existing values.

## Classify each issue

Read each eligible issue's body, comments, and labels. Inspect the relevant code when the report alone does not clarify user impact.

Classify by severity and breadth of impact on users so the highest-impact issues get fixed first:

- **`Urgent`**: Security vulnerabilities, data loss or corruption, runtime crashes or silent miscompilations in common paths, or broken builds or releases blocking all users.
- **`High`**: Correctness bugs affecting real users, crashes or hangs in narrower paths, broken core API behavior, or high-impact regressions without a practical workaround.
- **`Medium`**: Real bugs with reasonable workarounds, edge-case behavioral bugs, meaningful missing functionality or usability gaps, or important test and reliability gaps.
- **`Low`**: Minor polish, cosmetic or documentation improvements, nice-to-have enhancements, internal cleanup, or low-impact edge cases.

## Apply and report

Set `Priority` directly on each classified issue using `setIssueFieldValue` from `/graphql-bash` (`references/set-issue-field.md`) with a short `rationale` (at most 280 characters) explaining the user impact. Verify each mutation echoes the expected option name. Clean up any temporary `.graphql` file when done.

Report a summary table with issue number, title, assigned `Priority`, and short rationale. Include counts of skipped issues (already set or outside the time period) and any issues that failed to update.
