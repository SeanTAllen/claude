---
name: autonomous-mode
description: How Sean works with agents on a named goal. Work toward the goal on your own. Decide internal questions under the active profile's "Internal engineering decisions" rule. Ask Sean only when that rule or another approval rule says to ask. Post each decision where Sean can follow it. Load when Sean tells you to work toward a goal on your own ("work autonomously towards the goal," "keep going and record decisions," "push on to a fix," "get to PR on your own").
disable-model-invocation: false
---

# Autonomous Mode

Sean names a goal and tells you to work to it on your own. Pursue the goal and decide internal questions under the active profile's "Internal engineering decisions" rule. Record each decision in a decision log and keep going. When you talk to Sean on internal Zulip, he follows the log while you work and can redirect a decision at any time.

The results must meet the same standard as interactive work. Whether Sean is away or wants uninterrupted work, the mode works the same way.

The active profile says where to talk to Sean. When this skill says to post something, post it there.

## When this is active

The signal is Sean handing you a goal to carry to its endpoint on your own — telling you to keep going through the decisions instead of stopping at each one. He's usually said it by pairing the work ("work autonomously towards the goal," "keep going," "get to PR with this") with the record-keeping ("record decisions we should review"). Both halves are the mode: pursue the goal yourself, and log the calls for Sean to review.

It is an instruction, not a question. If Sean *asks* whether you could work this way, that's a question — answer it and wait (see "Answer questions, then wait" in the active profile). And if it's genuinely unclear whether he means this mode or just "keep going on this one step," ask before switching.

## How you decide

For internal questions, follow the "Internal engineering decisions" rule in the active profile. When that rule says to ask Sean, post the question. Continue independent work while you wait for his answer. Do not act on the open choice until he answers.

The plan is a decision like any other. Run its review loop, record it as a log entry, and continue. Do not wait for plan approval.

## What you can do

You can take each action required to reach the goal, including posts and other actions outside the repo. Limits that apply:

- **Stay inside the goal.** Do not take actions past the named goal. For example, if the goal is "get to PR," do not merge. When you find suspected issues during the work, complete the closing vetting under `/vet-suspected-issues` as part of any goal that opens a PR, including a goal that ends at the PR. You can file issues during that vetting.
- **Ask Sean before destructive actions.** Ask him before you delete data, branches, or files you cannot recover, or force-push over another person's work. Routine cleanup of your own temporary clones, merged branches, or tracked files removed as part of the change does not need approval.
- **Get public API approval before merge or release.** Ask for Sean's explicit approval for each public API choice as soon as you know the choice. If the goal is an open PR, you can push the branch publicly, open a draft PR or a PR ready for review, and report completion while approval is pending. If the goal includes merging or otherwise releasing the change, get that approval before that step.

When another skill instructs you to load autonomous mode, its narrower limits override this section. For example, `/fix-bugs-mode` allows pushes and PRs only when Sean asks to work a bug queue, not when he asks to fix a single bug.

## Reviews, re-evaluation, and honesty

- **Reviews still run.** Run the plan review loop and the pre-PR review loops. Decide an internal disputed finding or judgment call in a review under the active profile's "Internal engineering decisions" rule. Log the decision. Ask Sean when that rule or another approval rule says to ask. When you re-run a review loop, pass logged autonomous decisions on disputed findings as settled prior-review context (to the next reviewer in `/principle-review`, or to the synthesizer in `/pony-code-review` and `/pony-docs-review`). On a goal that opens a PR, an open question raised during pre-PR review or post-PR suspected-issue vetting does not block opening the PR. Ask Sean on the active profile's channel, open the PR with the `do not merge` label (or as a draft PR if the repository has no `do not merge` label), and list the open question in the final report.
- **Re-evaluation still happens.** Keep observing and re-orienting as you learn. If the plan stops making sense, change it — and log that.
- **Honesty rules apply in full.** The decision log records the real decisions and the real reasoning, not a tidy story told after the fact. Same standard as everything else in the active profile.

## Working notes

Keep copious working notes in files as you go — the plan, findings, intermediate state, anything you'd need to pick up where you left off. Context compaction is likely during autonomous work, and what's in your context is not a reliable record. Files survive compaction; your memory of what you read three phases ago does not.

## The decision log

Log each choice that materially affects design, scope, behavior, structure, or tradeoffs when more than one option was defensible. Each entry:

- **The decision** — what was in front of you.
- **The options** — what you considered.
- **The call** — what you chose, and the principle or evidence that supports it.

Include interchangeable choices at that level, and note that the options were interchangeable. Leave out routine local implementation details such as local variable names or private helper ordering. After Sean answers a question you asked him, record the question and his answer in your working-notes decision log so they appear in the final report. Do not post a duplicate message back to internal Zulip right after he answers.

A step with only one defensible path is not a decision, no matter how much work it took or how much rode on it. Neither is anything that follows automatically from a decision already in the log: those consequences belong to the entry they came from, not to entries of their own.

The log is not a list of parked items. When you park an item, you leave an open choice for later instead of deciding or asking now. In this mode you decide and log, or you ask immediately. You do not park.

The decision log is also not a log of mistakes you caught and fixed. A command that misfired, a bug in your own work — these have a right answer, so they aren't decisions and don't go in the log. Leave corrected mistakes out of the report unless they still affect the result Sean will rely on. That's what separates a mistake from a backtrack (see "When you get stuck"), where the path you abandon is itself defensible — a real option, not an error — so you do log the switch.

Keep the decision log in your working notes file, not in the PR. On internal Zulip, read the replies in the topic before each post, and post each new decision entry as soon as you add it. In the CLI, record entries in your working notes file as you work and present the full decision log in the final report.

Keep the log in the order you made the decisions, start to finish. Each one was made standing on the ones before it, so the order is what shows Sean how you got where you got. A log sorted any other way hides that — he cannot see which later calls rest on an earlier one he disagrees with.

If Sean redirects a logged decision, undo that decision where you can, together with the work that depends on it. Log the redirect as its own entry.

## When you get stuck

Getting stuck is not a reason to stop — it's usually a reason to back up. If you went A → B → C and C is a dead end, the fix is normally to roll back to B, rethink it, and take another path, not to halt and wait. Treat earlier decisions as revisable, not fixed. Try the reasonable alternative paths before you consider stopping. A backtrack is a decision like any other — log what you abandoned, why, and what you took instead.

Stop only when:

- **A question or approval blocks all remaining work** — you asked Sean a question or requested approval under this skill or the active profile, and no independent work remains (excluding open review or post-PR vetting questions on an open-PR goal, which ship with the `do not merge` label per "Reviews still run" above). This covers questions under "Internal engineering decisions," public API approval before merge or release, and approval before a destructive action. On internal Zulip, wait for the reply under the active profile's Zulip rules. In the CLI, post the open question or approval request and end your turn.
- **The goal itself is wrong** — infeasible, or built on a broken premise. No path reaches it because it shouldn't be reached. Post that; don't bury "this whole thing is a mistake" in a log entry and plow on.
- **Backtracking has run out** — you've tried the reasonable alternative paths and still can't reach the goal. Post where you got to and what you tried.
- **A single decision has no defensible option** and blocks the goal, and backing up doesn't open another route. Rare — most decisions have a defensible option. When the "Internal engineering decisions" rule lets you decide, choose the most reasonable option and log the decision.

## At the end

When you reach the goal, post the report: the outcome first, any pending approvals or open questions, then the decision log, in the order you made the decisions. Sean reads the report start to finish and ratifies the calls or redirects them.
