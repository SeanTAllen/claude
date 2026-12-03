---
name: label-not-ready-for-work
description: Use when Sean asks to review open issues in a repository and apply Ponylang's "not ready for work" labels (needs discussion, needs investigation). Requires a repository and a time period; asks for either if omitted.
---

# Apply "not ready for work" labels to open issues

Sean invokes this skill with `/label-not-ready-for-work <owner/repo> <time period>` (or asks to apply Ponylang's "not ready for work" labels on a repository). The request authorizes reading issues and code, and adding `needs discussion` and/or `needs investigation` labels.

## Required inputs

Before scanning or modifying issues, confirm you have both inputs:

1. **Repository (`<owner/repo>`)** — if omitted, ask which repository to use.
2. **Time period** — if omitted, ask Sean what time period to cover (for example: all open issues, issues created since a date, or issues created or updated in the last N days). Do not default to all open issues without asking.

If both are missing, ask for both in one question and wait for Sean's answer.

## Verify labels and fetch open issues

1. Check `gh label list --repo OWNER/REPO` to confirm `needs discussion` and `needs investigation` exist in the repository. If either label is missing, stop and report that instead of creating labels unexpectedly.
2. Fetch open issues across all pages with their number, title, body, comments, labels, `createdAt`, and `updatedAt`.
3. Filter to the requested time period.
4. Skip issues that already carry both `needs discussion` and `needs investigation`. Do not remove existing labels (and never remove `discuss during sync`, per [pony.md](../git-workflow/references/pony.md)) unless Sean explicitly asks.

## Classify each issue

Apply Ponylang's ["not ready for work" label definitions](https://www.ponylang.io/contribute/labels/#not-ready-for-work-labels). Read the issue body and all comments — a decision already settled in comments does not need `needs discussion`, and a root cause already established in comments does not need `needs investigation`.

- **`needs discussion`**: Add when the project has not decided *how* or *whether* to resolve the issue — an open public API or design choice, competing approaches, unclear scope, or a policy tradeoff that needs maintainer agreement before someone opens a PR. This is a group/decision blocker.
- **`needs investigation`**: Add when someone needs to look into the issue further before a fix can be planned — a bug whose root cause or reproduction is not yet known, an unverified report, or missing technical facts a single contributor can dig up. This is a solo investigation blocker.
- **Both labels**: Add both when the issue lacks technical facts or reproduction *and* also requires a design or policy decision once the facts are known.
- **Neither label**: Leave unchanged when the problem, cause (or design), and expected change are already clear enough for a contributor to implement directly.

Only add labels that are not already present on the issue.

## Apply and report

Apply labels directly with `gh issue edit NUMBER --repo OWNER/REPO --add-label ...`.

Report a summary table with issue number, title, labels added, and short reason. Include counts of issues left unchanged (already ready for work or already labeled) and any issues that failed to update.
