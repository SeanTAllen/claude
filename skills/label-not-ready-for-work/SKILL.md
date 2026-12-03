---
name: label-not-ready-for-work
description: Use when Sean asks to review open issues across an organization or repository and apply Ponylang's "not ready for work" labels (needs discussion, needs investigation), for daily cron sweeps or manual catch-up. Requires a target and a time period; asks for either if omitted.
---

# Apply "not ready for work" labels to open issues

Sean invokes this skill with `/label-not-ready-for-work <org | owner/repo> <time period>` (or runs it on a daily schedule across an organization such as `ponylang`). The request authorizes reading issues and code, adding `needs discussion` and/or `needs investigation` labels, and posting the summary report to internal Zulip. Metadata-only sweeps do not reserve issues on Zulip or assign Sean on GitHub.

## Required inputs

Before scanning or modifying issues, confirm you have both inputs:

1. **Target (`<org>` or `<owner/repo>`)** — an organization (scans all non-archived repositories) or a single repository. If omitted, ask which target to use.
2. **Time period** — if omitted, ask Sean what time period to cover (for example: `last 2 days` for a daily cron with 48-hour overlap, `last 30 days`, `since YYYY-MM-DD`, or `all`). Do not default to all open issues without asking.

If both are missing, ask for both in one question and wait for Sean's answer. Filter by issue `createdAt` unless Sean specifies `updated`.

For daily cron runs, use a **48-hour (`last 2 days`) overlap window**. Because this skill skips labels already present on an issue, the overlap guarantees a missed or delayed run leaves no gap.

## Fetch open issues and verify labels

1. Fetch open issues across all pages with their repository, number, title, body, comments, labels, linked open PRs, `createdAt`, and `updatedAt` (for an organization, query non-archived repos via `gh api graphql` search `org:ORG is:issue is:open archived:false ...`; split by date or iterate repos if `issueCount` exceeds 900).
2. Filter to the requested time period.
3. Skip issues that already carry both `needs discussion` and `needs investigation`, and skip issues that already have an open PR fixing them. Do not remove existing labels (and never remove `discuss during sync`, per [pony.md](../git-workflow/references/pony.md)) unless Sean explicitly asks.
4. For each repository that has candidate issues to label, check `gh label list --repo OWNER/REPO` once to confirm `needs discussion` and `needs investigation` exist. Do not create missing labels; skip any missing label and note it in the report.

## Classify each issue

Apply Ponylang's ["not ready for work" label definitions](https://www.ponylang.io/contribute/labels/#not-ready-for-work-labels). Read the issue body and all comments — a decision already settled in comments does not need `needs discussion`, and a root cause already established in comments does not need `needs investigation`.

- **`needs discussion`**: Add when the project has not decided *how* or *whether* to resolve the issue — an open public API or design choice, competing approaches, unclear scope, or a policy tradeoff that needs maintainer agreement before someone opens a PR. This is a group/decision blocker.
- **`needs investigation`**: Add when someone needs to look into the issue further before a fix can be planned — a bug whose root cause or reproduction is not yet known, an unverified report, or missing technical facts a single contributor can dig up. This is a solo investigation blocker.
- **Both labels**: Add both when the issue lacks technical facts or reproduction *and* also requires a design or policy decision once the facts are known.
- **Neither label**: Leave unchanged when the problem, cause (or design), and expected change are already clear enough for a contributor to implement directly.

Only add labels that are not already present on the issue.

## Apply and report

Apply labels directly with `gh issue edit NUMBER --repo OWNER/REPO --add-label ...`.

### Reporting on Zulip

Load `/zulip` and report to the `issue-triage` channel on Pony Development (create the channel with a short description and subscribe Sean if it does not exist yet):

- **Org-wide run**: post to topic `Not ready for work`, grouping updated issues by repository.
- **Single-repo run**: post to topic `<owner/repo> — Not ready for work`.
- Use explicit Markdown links for every issue (`[owner/repo#N](https://github.com/owner/repo/issues/N)`), and include labels added, short reason, skipped counts, and any failures.
- **Stay quiet on zero changes**: if 0 issues were updated and no errors occurred, do not post to Zulip (if run interactively in the CLI, print a one-line `0 issues updated` summary there). Always post if errors occurred so failures are not silent.
