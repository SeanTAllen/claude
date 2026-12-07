---
name: triage-with-sean
description: Use when Sean asks to triage a repository's open issues with him — public API choices, `needs discussion` issues, and open design, scope, or priority decisions. Work through issues one at a time, record the decisions in issue comments, and clear `needs discussion` once settled.
---

# Triage open issues with Sean

Sean invokes this skill with `/triage-with-sean <owner/repo>`. If he omits the repository, ask which one to use. The request authorizes triage coordination, GitHub issue comments, and removing the `needs discussion` label once Sean settles an issue. Implementation and CI require a separate request. Follow Sean's filters and limits.

## Choose one issue

Read the open issues across all pages. Use the reports, labels, and comments to find issues that need Sean's decision — including issues without a type or label. Look for:

- an unresolved public interface, caller-observable behavior question, or specific API choice that still needs Sean's approval,
- an issue labeled `needs discussion` (including internal, tooling, or test issues), or
- an open design, scope, or priority decision blocking implementation.

Pass over issues that need none of these (already implementable or already settled).

Check assignments, comments, open PRs and [Zulip reservations](../zulip/SKILL.md#reserve-a-github-issue) for active or overlapping work. Coordinate with the owner before discussing a choice that affects their work. Reserve only the triage of one issue and check for competing reservations after posting. Leave implementation with its owner. When you resume, check the issue's Zulip topic, the CLI where Sean invoked triage, the live issue and its linked decisions. If you cannot establish which option Sean approved for a particular choice, ask him to confirm only that choice.

## Work through the choices

Read the relevant code, documentation and tests. Follow the active profile's debugging procedure when the report needs diagnosis and its design procedure when the API needs design. Resolve factual questions from evidence. Decide internal details using the project's requirements and conventions.

Discuss the remaining choices with Sean in the issue's Zulip topic. For public API choices, show how a caller uses the API today and how each viable option changes the call or its result; for internal, tooling, test, or scope questions (`needs discussion`), show the current behavior or gap and each viable option. Recommend an option and explain the tradeoff. Group independent questions. Wait for Sean's answer before asking a question that depends on it.

Get Sean's explicit approval for each public API choice, and his decision on any open `needs discussion` or scope question. Use an existing approval when it covers the exact choice under discussion. Check its scope and any later decisions before relying on it. If Sean defers a choice, identify what he settled and what still needs his decision.

## Leave an implementable issue comment

Follow the active profile's "Writing attributed to Sean" rule for comments posted on Sean's behalf. Preserve the original report and contributors' words. Add a self-contained comment that describes the current state or API, the agreed interface or approach, and the expected behavior. For API changes, include relevant errors, effects on existing callers, and an example API call; for all issues, state what the implementer should test for. Identify the exact choices Sean settled and any choices still open. Link relevant public sources, including the design Discussion when applicable. Keep private transcripts out of the comment.

Read the comment as the person who will implement the issue. Can you write the change and test its behavior without guessing what Sean meant? Resolve any gap with the available evidence or with Sean. If Sean defers a decision, name the choice that remains open.

Immediately before posting, reread the issue and its comments. Reconcile any new decision or competing account with the people involved. On resumption or after a failed post, check whether the comment already exists. Add only information the issue still needs. Verify the posted comment on GitHub. When Sean settles all open questions on a `needs discussion` issue, remove the `needs discussion` label (leave `discuss during sync` untouched per `git-workflow/references/pony.md`).

## Wrap up and continue

Post the outcome in the issue's Zulip topic and release the triage reservation. Only bugs can enter the [fix queue](../fix-bugs-mode/SKILL.md#choose-and-reserve-one-issue), subject to its eligibility rules. Refresh the list of issues that need triage and choose the next one. Revisit a deferred issue only when new evidence or a decision lets you proceed. When you reach Sean's limit or run out of issues to triage, start a topic for the run in the `issue-triage` channel and post a report there. Link to the issue comments and identify any outstanding decisions.
