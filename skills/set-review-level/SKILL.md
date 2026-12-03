---
name: set-review-level
description: Use when Sean asks to classify and set the Review Level GitHub Issue Field on open issues in a repository. Requires a repository and a time period; asks for either if omitted.
---

# Set Review Level on open issues

Sean invokes this skill with `/set-review-level <owner/repo> <time period>` (or asks to set `Review Level` on open issues in a repository). The request authorizes reading issues and code, and setting the `Review Level` GitHub Issue Field via GraphQL.

## Required inputs

Before scanning or modifying issues, confirm you have both inputs:

1. **Repository (`<owner/repo>`)** — if omitted, ask which repository to use.
2. **Time period** — if omitted, ask Sean what time period to cover (for example: all open issues, issues created since a date, or issues created or updated in the last N days). Do not default to all open issues without asking.

If both are missing, ask for both in one question and wait for Sean's answer.

## Fetch open issues and resolve field IDs

Load `/graphql-bash` and follow [set-issue-field.md](../graphql-bash/references/set-issue-field.md). `Review Level` is a GitHub **Issue Field** (`issueFieldValues` / `repository.issueFields`), not a GitHub Projects v2 field (`projectsV2`).

1. Query `repository.issueFields` once to resolve the `Review Level` field node ID and option node IDs (`High`, `Medium`, `Low`, `None`). If the repository does not define `Review Level`, stop and report that to Sean.
2. List open issues across all pages with their `id`, `number`, `title`, `createdAt`, `updatedAt`, and `issueFieldValues`.
3. Filter to the requested time period.
4. Skip issues that already have `Review Level` set unless Sean explicitly asks to re-classify existing values.

## Classify each issue

Read each eligible issue's body, comments, and labels. Inspect the affected files in the repository when the report alone does not clarify the risk.

Classify by how damaging a wrong fix or regression in that area would be, aligned with the active profile's "Mandatory review checkpoints":

- **`High`**: High blast radius or hard-to-catch failure modes — type system or reference capabilities, runtime, GC, scheduler, concurrency, memory safety, FFI, security, public API changes, cross-subsystem or ownership boundary changes, or non-obvious design.
- **`Medium`**: Bounded bug fixes, moderate refactors, straightforward tests, small pattern-following features, or mechanical multi-file documentation or configuration updates.
- **`Low`**: Local, low-risk changes where a mistake causes limited pain — CI or workflow tweaks, build or tooling adjustments, isolated scripts, or small local cleanups.
- **`None`**: Trivial changes with zero behavior risk — typos, small documentation edits, comment tweaks, or one-line link fixes.

When an issue sits on the border between two levels, choose the higher level (`Review Level` is a floor).

## Apply and report

Set `Review Level` directly on each classified issue using `setIssueFieldValue` from `/graphql-bash` (`references/set-issue-field.md`) with a short `rationale` (at most 280 characters) explaining why it got that level. Verify each mutation echoes the expected option name. Clean up any temporary `.graphql` file when done.

Report a summary table with issue number, title, assigned `Review Level`, and short rationale. Include counts of skipped issues (already set or outside the time period) and any issues that failed to update.
