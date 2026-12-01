---
name: vet-suspected-issues
description: Use during planning to decide what the work must cover and whether it needs more than one PR. Use when research, implementation, or review uncovers a problem, when new evidence warrants revisiting those decisions, and when the PR that completes the work opens with suspected issues to vet.
disable-model-invocation: false
---

# Vet Suspected Issues

First decide what the work must cover. Then decide how to deliver it. If you find a problem that can wait, record it as a suspected issue. Vet it later to decide whether to file it or discard it and record why.

The reason for the deferral: issues filed on the spot are often wrong or incomplete. You file them from a sideways glance while loaded on the main task, off a single observation, without verifying the claim, searching for related cases, or reviewing the issue itself. Moving the work to a phase with full attention and real verification is what makes the issue correct.

## Three lists, kept distinct

- **Suspected issues** — this skill. Problems you noticed mid-work that you can leave for later, held back for vetting before any issue is filed.
- **Parked items** — decisions awaiting Sean's input on the current change.
- **Decision log** — autonomous mode only; decisions you made and acted on, recorded for later review (see `/autonomous-mode`).

A suspected issue is none of the other two. It is not a parked decision and it is not a logged one — it is a problem to look into later.

## Decide what belongs in the work

Decide PR scope yourself. Compare the proposed change with what happens now. Does it make something better without making anything worse? If so, you can defer other improvements, including another route to the same bug. If the change makes something worse, fix the regression or narrow the change until it improves something without causing the regression.

Use evidence to make the comparison. For a bug, use `/pony-debug` to find its cause and where it occurs. For example, if a fix helps one caller and another caller still has the same failure as before, you can capture the second case for a follow-up issue. If the fix makes an existing failure reachable on more inputs or makes it happen more often, that is a regression. Address it in this PR.

Deliver what you agreed to in the plan. If you split that work across PRs, each PR must be safe to merge in order. Record which PR completes the work.

## Capture problems for later

Each entry on the list records enough to vet it later without rediscovering it:

- What you saw, and where (`file:line`).
- What you were doing when you noticed it.
- Your initial hypothesis — **marked as a hypothesis, not a conclusion.**
- Why the problem can wait.

Capture bar: a concrete problem you can point at in code. A vague "this could be nicer" does not go on the list.

Keep the list in the conversation so you can return to it during vetting.

## Revisit scope and PRs as you learn

Before you write code and when you get new evidence, check what each PR improves, what it might make worse and whether the full plan covers the agreed work. Revisit deferred findings on the same basis. Adjust the scope or the PR split when the evidence warrants it.

## Vet suspected issues

When the PR that completes the work opens, bring the list back into the conversation and vet each remaining suspected issue. If vetting shows that the change caused a regression or missed an agreed deliverable, address it in the work.

Lock down each suspected issue. Default to the lightweight path; escalate when one is bigger than it looked.

1. **Establish that it is real.** Spawn a fresh-context subagent. Give it the suspected issue — the observation, the location, your hypothesis — and have it read the actual code and judge from evidence, not argument ("How do you know that you know that?"). For a behavioral bug that means reproducing it: load `/pony-debug` and work the protocol until the failure happens in front of you. Outcomes:
   - **Confirmed** — it is real. Continue.
   - **Not a problem** — discard it and record why. This is a real outcome, not a failure. It is the wrong issue caught before it ships.
   - **Needs more information** — dig until you can confirm or discard.
2. **Debug it.** Carry on through `/pony-debug`, as far as the fix, without writing one. That gives you the cause and every place it reaches. A premature issue describes one symptom; this is what finds the whole shape, and it is what stops issues from missing points.
3. **Check for duplicates.** Search the existing issues so you do not file one that is already there.
4. **Draft the issue** under the existing conventions in the active profile and the project. Follow "An issue body is the issue, nothing else" in the global instruction file. Use `/writing-handoff` to select the style and `/how-to-write` to draft the issue.
5. **Review the draft on two axes.**
   - **Correctness and completeness** — a fresh-context reviewer checks that the claim holds, the scope is right, and nothing is missing. This is the direct fix for issues that miss points.
   - **Voice and craft** — follow the handoff’s review instructions for the selected style. Check the issue’s structure and any project issue conventions. Run the applicable checks in [Mechanical pre-check](../review-for-seans-voice/SKILL.md#mechanical-pre-check-scripted-not-an-agent).
6. **File it.** When the profile or project calls for an issue type and the repository supports types, use `/graphql-bash` to set it.

**Escalate** from the lightweight path to a heavier ensemble review when a suspected issue turns out to be a pattern across the codebase or a design problem rather than a single bug — `/pony-code-review` for code, `/pony-software-design` for a design problem.

If vetting a suspected issue surfaces a question that is Sean's to decide — a design call, an ambiguous tradeoff — it stops being a suspected issue and becomes a parked item (a decision-log entry in autonomous mode), rather than being forced into an issue.

**Fast path:** a problem with nothing behavioral behind it — a typo, a stale comment — skips steps 1 and 2. Check that first: a comment recording a gap in behavior is a bug with a docstring on it, and takes the full path. When there is genuinely nothing behavioral, there is no failure to reproduce and no cause to find. Give it a light check and file. Anything that claims a bug or a behavior takes the full path. "It's obviously fine to skip" is exactly the judgment that has been going wrong.

## In autonomous mode

The vetting is part of reaching the goal, so it runs to completion — including filing the issues. Filing them is an authorized outward action for this phase, the same way opening the PR is the authorized outward action for the main work (see `/autonomous-mode`). Surface the results in the end-of-run report alongside the decision log: which suspected issues became filed issues, with their numbers, and which you discarded and why.
