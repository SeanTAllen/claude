---
name: vet-suspected-issues
description: Use during planning to decide what the work must cover and whether it needs more than one PR. Use when research, implementation, or review uncovers a problem, when new evidence warrants revisiting those decisions, and when the PR that completes the work opens with suspected issues to vet.
disable-model-invocation: false
---

# Vet Suspected Issues

Decide which findings to address in the current PR. If you leave a concrete problem for later and it looks worth tracking, record it for vetting. Check the evidence before you file an issue.

## Three lists, kept distinct

- **Suspected issues** — this skill. Findings you set aside to investigate for a possible follow-up issue.
- **Parked items** — decisions awaiting Sean's input on the current change.
- **Decision log** — autonomous mode only; decisions you made and Sean's answers to questions you asked, posted as you go (see `/autonomous-mode`).

A suspected issue is none of the other two. It is not a parked decision and it is not a logged one — it is a problem to look into later.

## Decide what belongs in the work

Include related fixes when doing so improves the PR. For a bug, use `/pony-debug` to find the cause and which callers it affects. If two callers fail because of the same parser bug and one change fixes both, fix the parser and test both callers.

Compare the proposed change with what happens today. If it makes something better without making anything worse, the PR can stand on its own. For example, if fixing the second caller requires an independent redesign and that caller still behaves as before, the fix for the first caller can stand. If the change makes an existing failure happen more often or on more inputs, fix that regression in this PR or narrow the change to avoid it.

Deliver what you agreed to in the plan. If you split that work across PRs, each PR must be safe to merge in order. Record which PR completes the work.

## Capture problems for later

Each entry on the list records enough to vet it later without rediscovering it:

- What you saw, and where (`file:line`).
- What you were doing when you noticed it.
- Your initial hypothesis — **marked as a hypothesis, not a conclusion.**
- Why you left it out of this PR and what work might be worth tracking.

Keep the list in your working notes file, or in your session context if you are not keeping notes, so you can return to it during vetting.

**Intentional narrowings introduced by your own change.** When a soundness fix, conservative check, or stricter validation rejects programs or inputs that were previously valid, capture those rejected valid cases on the list too — even when rejecting them is the right call. A note in the plan or release notes does not track allowing them again after merge. When the PR opens, file a follow-up issue (or add the concrete cases to an existing tracking issue) that lists each rejected valid case with a complete example and its before/after behavior, explains why this change cannot accept it yet, and links the PR and any related design issue.

## Revisit scope and PRs as you learn

Before you write code and when you get new evidence, check what each PR improves, what it might make worse and whether the full plan covers the agreed work. Revisit deferred findings on the same basis. Adjust the scope or the PR split when the evidence warrants it.

## Vet suspected issues

When the PR that completes the work opens, return to the list and vet each remaining suspected issue. Use what you learn to reconsider whether the fix belongs in this PR. Address any regression the PR caused and any agreed deliverable it missed.

Lock down each suspected issue. Default to direct verification; escalate when one is bigger or more subtle than it looked.

1. **Verify from evidence.** Read the actual code and judge from evidence, not argument ("How do you know that you know that?"). For a behavioral bug, reproduce the failure when you can (or verify the code path directly and note what you did not run). Spawn a fresh-context subagent only when the claim is subtle or contested. Outcomes:
   - **Confirmed** — if you can already tell the remaining work is not worth tracking, record why and stop here for this finding. Otherwise, check its cause and reach.
   - **Not a problem** — discard it and record why. This is a real outcome, not a failure. It is the wrong issue caught before it ships.
   - **Needs more information** — dig until you can confirm or discard.
2. **Establish cause and reach.** Trace the cause and check where else it applies so the issue does not describe only one symptom. Load `/pony-debug` when the cause or reach is not clear from direct inspection or reproduction.
3. **Decide whether to file.** If the remaining work is worth tracking, search the existing issues. If an issue covers it, record its number and stop here. Draft a new issue only for work that still needs one. Record why if you decide to leave a finding unfiled.
4. **Draft the issue** under the existing conventions in the active profile and the project. Follow [Commits, issues and pull requests](../git-workflow/references/github.md) and the active profile's "Writing attributed to Sean" rule for the issue body. Load `/how-to-write` for long issues (more than 5 prose paragraphs or needing a narrative arc).
5. **Review the draft before filing.**
   - **Correctness and completeness** — self-check that the claim holds, the scope is right, and nothing is missing. Spawn a fresh-context reviewer only for complex or high-stakes issues.
   - **Voice and craft** — check the draft against `/seans-voice` (or the project's voice) and project issue conventions. When writing in Sean's voice, run `/review-for-seans-voice` only if the issue exceeds the paragraph threshold in that skill; for another project voice, review against the project's rules, references, and review instructions.
6. **File it.** When the profile or project calls for an issue type and the repository supports types, use `/graphql-bash` to set it.

**Escalate** to a heavier ensemble review when a suspected issue turns out to be a pattern across the codebase or a design problem rather than a single bug — `/pony-code-review` for code, `/pony-software-design` for a design problem.

If vetting a suspected issue surfaces a question that needs a decision — a design call, an ambiguous tradeoff — the finding stops being a suspected issue. Outside autonomous mode, park the question instead of forcing it into an issue. In autonomous mode, decide an internal question under the active profile's "Internal engineering decisions" rule and log the decision. Ask Sean when that rule or another approval rule says to ask.

**Fast path.** For a typo or stale comment, check the text and decide whether a follow-up is worth tracking. If it is, continue at step 3. If the comment describes a gap in behavior, use the full vetting process.

## In autonomous mode

Complete the vetting as part of the goal. Autonomous mode authorizes you to file issues for work you decide is worth tracking (see `/autonomous-mode`). Include the outcome for each suspected issue in the final report (see [At the end](../autonomous-mode/SKILL.md#at-the-end)). Include issue numbers for new or existing issues and the reason for leaving a finding unfiled.
