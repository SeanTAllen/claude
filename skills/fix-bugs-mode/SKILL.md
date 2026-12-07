---
name: fix-bugs-mode
description: Use when Sean asks to work through a repository's bug queue in fix-bugs mode. Reserve one issue at a time on Zulip, fix it, and merge its PR after CI passes.
---

# Fix bugs in a repository

Sean can invoke this mode with `/fix-bugs-mode <owner/repo>` or explicitly ask you to fix bugs from a named repository's queue and merge their PRs. If he requests the mode without naming the repository, ask which repository to use. A request to fix one bug covers only that bug. Both individual and queue requests authorize assigning the claimed issue to Sean and removing him if you release it without a fix. Both also authorize Zulip coordination for the claimed issue. Only an explicit queue request authorizes pushes, PRs, merges and issue closeout within his filters and limits. These authorization limits override the broader permissions in autonomous mode.

Load [autonomous mode](../autonomous-mode/SKILL.md), [Zulip](../zulip/SKILL.md) and the [Git workflow](../git-workflow/SKILL.md). Follow the active profile and the repository instructions, including any checkout restrictions.

Reserve one anchor issue at a time by default, and expand to a confirmed cluster only when diagnosis shows one shared root cause resolves multiple open bugs (see below). On resumption, compare your autonomous-mode notes with the live issue, PR and Zulip topics. Resume the active issue or cluster first. Keep the reservation while you wait for CI or for Sean's answer on a viable fix.

For a queue request, use a `Workstream` channel for the run, as the [Zulip skill](../zulip/SKILL.md#find-or-create-a-channel) describes. Start a topic for the run there. Post decisions you make outside an issue reservation, such as which issue to take next, in that topic. Post each issue's decision-log entries and questions in its issue topic.

## Choose and reserve one issue

Read the repository's open issues across all pages. Include issues whose reports describe bugs even if they lack a bug type or label. Check assignments, issue comments, open PRs and the repository's issue reservations on Zulip. Compare symptoms, affected code and likely fixes across issues. Pass over work someone else owns and work that would interfere with another fix.

If a fix requires a public API change, take the issue only if the issue and any decisions it links to specify the interface and its behavior in enough detail to implement and verify the fix. If a public API choice remains open, or the issue is labeled `needs discussion` without a recorded decision settling it, leave the issue for [triage with Sean](../triage-with-sean/SKILL.md) and continue with the queue. A fix that restores documented behavior through the existing public API remains eligible.

Among the eligible, non-interfering bugs you can fix with the available evidence, prefer higher `Priority` first (`Urgent` > `High` > `Medium` > `Low` > unset). Read open issues' `Priority` Issue Field with [issue-field.py](../graphql-bash/issue-field.py) (`list OWNER/REPO` or `get OWNER/REPO NUMBER "Priority"`; never query `projectsV2`). Within the same priority, prefer bugs that need the fewest decisions from Sean.

Refresh the issue, PRs and reservations before claiming. Follow the Zulip issue reservation procedure and check again after posting. Once you confirm the reservation, follow the [GitHub assignment procedure](../git-workflow/SKILL.md#assign-an-issue-when-you-take-a-bug-fix) before starting diagnosis. During diagnosis, compare the actual cause and fix with other active work. If you discover overlap, coordinate with the other owner before continuing.

**Clustering related bugs.** When scanning the queue, note clusters of open issues that appear to share an underlying cause, and start with the highest-priority (or most representative) issue as your anchor — do not claim speculative siblings before diagnosis confirms the shared cause. Once diagnosis proves one root cause and one coherent fix resolves sibling open bugs (none owned by someone else, and none blocked on `needs discussion` or an open public API choice), reserve and assign each confirmed sibling on Zulip and GitHub (checking for competing reservations on each), link all of them (`Closes #A`, `Closes #B`, ...) in the same PR, and use the highest `Review Level` across the cluster (raising to `High` if fixing the deeper cause crosses subsystem boundaries). If addressing the deeper cause turns into an architectural redesign or hits an open public API choice, stop and raise it with Sean rather than expanding silently.

If diagnosis uncovers an open public API choice, record which decision is missing and leave the issue for triage. If you verify the bug is already fixed, record the evidence. If reasonable diagnosis leaves you unable to proceed, record what you checked and what you still need. In each case, post your findings and the state of any branch or PR in the issue topic. Follow the assignment procedure to remove Sean before releasing or handing off the reservation. Then move to another issue. Reconsider a deferred issue when new information lets you proceed.

## Fix the bug

Follow the profile's debugging procedure before forming a hypothesis. Reproduce the failure, establish its cause and reach, and check the issue's `Review Level` Issue Field with [issue-field.py](../graphql-bash/issue-field.py) (`get`/`set OWNER/REPO NUMBER "Review Level"`; raise it if diagnosis or the diff hits a higher-risk trigger; never lower it; never query `projectsV2`). Follow the active profile's "Mandatory review checkpoints" for that `Review Level`. Use autonomous mode to record the reviewed plan and proceed. Follow the project's test, lint, and release note procedures. Vet suspected issues under the active profile.

Decide each internal question under the active profile's "Internal engineering decisions" rule. Log the decision in the issue topic as autonomous mode describes. When that rule says to ask Sean, ask early. Get his approval wherever the active profile or repository requires it. Group the independent questions you already know. Give a small example, your recommendation and the consequences for each choice. Follow the Zulip reply procedure and continue independent work on this issue. Before merge, confirm that Sean explicitly approved each public API choice. Use his recorded approval if it covers that choice. Otherwise, ask him to approve the choice specified in the issue.

Develop and validate locally. Use a VM or another available machine when needed. Follow the [local development environment](../local-development-environments/SKILL.md) and Zulip reservation procedures. Before pushing, inspect the repository's CI triggers. Use a route that runs only PR CI for the proposed change. If a branch push would also start separate CI and you cannot find a PR-only route, raise this with Sean before pushing. Do not dispatch standalone validation, rerun non-PR jobs or change workflow triggers to bypass them. Normal automatic workflows after merge can run.

## Merge and continue

Link the PR to each resolved issue (`Closes #N` for each issue in a cluster) so GitHub closes them on merge. Monitor the PR through completion. For its current head commit, identify the applicable checks and inspect every result, including optional checks. Wait for pending checks and investigate missing results. If a check fails, flag the failure to Sean and diagnose it. Fix the failure and verify all checks again on the new head. Merge with a failed check only if Sean explicitly approves that specific failure. If no checks apply, merge only if Sean explicitly directs you to merge without checks.

Once the checks pass or Sean approves the applicable exception, confirm all separate API and repository approvals. Use the repository's merge method with `gh pr merge --match-head-commit <reviewed-sha>`. If the head changed, check the results and approvals for the new head before retrying. Verify the merged PR and the closed issue on GitHub. If the issue remains open, check why and close it once you verify the merge resolves it.

Post the result in the issue topic and finish the Zulip and Git cleanup. Refresh the queue and repeat until you reach Sean's limit or no eligible bugs remain. Report merged PRs and issues, bugs you verified were already fixed, outstanding blockers and decisions that still need Sean. For each issue left for API triage, report the issue and the decision it still needs. Post this report in the topic for the run. Include the full decision log in that report, in the order you made the decisions.
