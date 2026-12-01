---
name: vet-suspected-issues
description: Use during planning to decide what the work must cover and whether it needs more than one PR. Use when research, implementation, or review uncovers a problem, when new evidence warrants revisiting those decisions, and when the PR that completes the work opens with suspected issues to vet.
disable-model-invocation: false
---

# Vet Suspected Issues

First decide what the work must cover. Then decide how to deliver it. If you find an independent problem, record it as a suspected issue. Vet it later to decide whether to file it or discard it and record why.

The reason for the deferral: issues filed on the spot are often wrong or incomplete. You file them from a sideways glance while loaded on the main task, off a single observation, without verifying the claim, searching for related cases, or reviewing the issue itself. Moving the work to a phase with full attention and real verification is what makes the issue correct.

## Three lists, kept distinct

- **Suspected issues** — this skill. Problems you noticed mid-work that the capture test places outside your change, held back for vetting before any issue is filed.
- **Parked items** — decisions awaiting Sean's input on the current change.
- **Decision log** — autonomous mode only; decisions you made and acted on, recorded for later review (see `/autonomous-mode`).

A suspected issue is none of the other two. It is not a parked decision and it is not a logged one — it is a problem to look into later.

## Decide what belongs in the work

When you notice a problem, check what the current work must cover. For a bug fix, use the following cases.

- If users can reach the original problem by another route, include that route in the fix.
- If the proposed fix introduces a failure or makes an existing failure reachable for existing users, address that failure as part of the fix.
- If the fix is complete whichever way you decide a separate question, handle that decision separately. Record any concrete independent problem as a suspected issue.

When you are adding a feature or reshaping code, the same question takes another form: would leaving this alone leave the thing you are building wrong or half-done? Not merely leave value on the table somewhere else — wrong, here, for what you set out to do. If so, your change is scoped to one instance of an idea that has several.

- **You cannot yet say what your own change is responsible for** → you cannot answer this about anything, so settle that first. Whatever the work is, you cannot say what belongs in it until you can say what it is for. When the work is a bug, that means you have not found the cause; go find it (`/pony-debug`). When it is a feature, its shape hasn't settled; go settle it (`/pony-software-design`). Write down what you found while you go, so it doesn't get lost.
- **You cannot state any way it belongs** → suspected issue. Write it down and keep moving. Most of the time you cannot even begin the sentence — a stale comment three files away has nothing to do with what you are building, and seeing that costs nothing.
- **You can state a way it belongs** → verify the connection. If the evidence shows the finding belongs, add it to the plan. If the evidence shows it is independent, capture it as a suspected issue.

Investigate even a tentative connection if you can say how the finding might belong. Apply the same test to any further problems you find during that investigation.

When the evidence settles whether a finding belongs in the work, act on it. If the evidence leaves a scope decision open, bring Sean the unresolved question and the evidence. In autonomous mode, make the decision and record it in the decision log.

Once you know what belongs in the fix, decide whether to deliver it in one PR or a sequence. Each PR in a sequence must be safe to merge in order. Record which PR completes the fix.

## Capture independent problems

Each entry on the list records enough to vet it later without rediscovering it:

- What you saw, and where (`file:line`).
- What you were doing when you noticed it.
- Your initial hypothesis — **marked as a hypothesis, not a conclusion.**
- Why you think it is separate from the work at hand — one sentence.

That last line is cheap to write now and hard to reconstruct later. It is also the sentence that reads as plainly wrong once a shared cause turns up, which is what it is for.

Capture bar: a concrete problem you can point at in code. A vague "this could be nicer" does not go on the list.

Keep the list in the conversation so you can return to it during vetting.

## Revisit scope and PRs as you learn

Before you write code, check the suspected issues against what you learned about the cause of the bug or the shape of the feature. Two symptoms can look unrelated until you find their cause. A feature can cover a case you deferred before you settled its design.

Repeat the scope check whenever new evidence changes what you know. Check both the work you included and the findings you deferred. Move findings into or out of the plan as the evidence warrants. Reconsider the PR split and update which PR completes the fix.

## Vet suspected issues

When the PR that completes the work opens, bring the list back into the conversation and vet each remaining suspected issue. If vetting shows that a finding belongs in the current work, return to the plan and reconsider how to deliver the fix.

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
