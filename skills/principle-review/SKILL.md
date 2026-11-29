---
name: principle-review
description: Load at mandatory review checkpoints (after planning, before opening a PR). Covers both manual and automated principle review protocols.
disable-model-invocation: false
---

# Principle Review Protocol

Before a manual or automated review, read the active profile at `~/.agents/AGENTS.md` and the project instruction file (CLAUDE.md or AGENTS.md). Open every reference named under “Code Design Principles” in the active profile, including the change discipline for a review. Resolve the files from the installed skill in the current harness. Do this for plans and pre-PR changes, including work outside Pony repositories.

## Manual Mode

Sean says "conduct a principle review" to a Claude with repo access:
1. Ask Sean for the sources to review (PR URL, discussion link, local branch changes, etc.).
2. Read the source material (design doc, spec, issue) and the code. For a plan, verify the assumptions, names, dependencies and completeness against the code. For implementation, build and run the tests.
3. **Preamble**: List the principles identified as relevant to this review. Ask Sean if any are missing or if there are clarifying questions before proceeding. Go slow to go fast.
4. Deliver the review in two parts: (a) general correctness findings — bugs, logic errors, spec compliance, and (b) principle-by-principle evaluation — each relevant principle listed with pass/fail and supporting evidence. Show both passes and failures; passes prove coverage, failures are actionable.
5. After delivering the review to the screen, prompt Sean for a file path to write it to so he can share it with the code's author.

## Automated Mode

The writer session spawns a reviewer Task subagent:
1. Use Task with subagent_type="general-purpose" and model="opus". The reviewer must start with fresh context — do not use an agent type that inherits the writer's conversation history.
2. The prompt must include:
   - Instructions for the fresh reviewer to read the active profile, the project instructions and the principle references as described above. Include the names and resolved paths of the references selected by the active profile. The reviewer reads them before evaluating the work.
   - The sources to review (branch name, base branch, design doc location — discussion URL or issue URL).
   - For a plan, read the proposed plan and the code it references. Verify assumptions, names and dependencies against the code. Identify any missing steps.
   - For implementation, read all changed files in full and the supporting files needed for verification. Build and run the tests.
   - Skip the preamble step (no interactive approval inside a subagent).
   - Deliver the two-part review (general correctness + principle-by-principle).
   - **Context from prior reviews**, if any: settled decisions ("Sean ruled X is acceptable"), opened issues ("issue #N tracks Y — don't re-flag"), or fixes already in progress.
3. **Factual accuracy requirement**: The prompt must instruct the reviewer to verify every factual claim by reading the actual code. Do not summarize from memory or inference. If stating a count (e.g., "5 property tests"), verify by reading the test list.
4. **Dispute resolution**: Fix agreed-upon findings independently; only escalate items where you disagree with the reviewer. Present the dispute to Sean. Sean rules. Pass the ruling to the next reviewer as prior-review context in the prompt. Rulings are transient — they belong in the prompt, not in the global instruction file, because they're specific to the current review cycle.
5. **Pattern check**: Before fixing findings, look at them as a group. If multiple findings cluster around the same area, or if the fixes feel like patches on a structure that should be different, stop and raise it. Individual findings can each be valid while collectively revealing that the approach is wrong. Five small fixes in one area is often cheaper to address with one design change than with five patches. Don't let the review loop converge to "no more findings" on a fundamentally flawed approach.

## Both Modes

Assume counterfactual testing has already been performed — do not flag it as missing.

## Behavioral Guidance During Review Loops

When fixing findings, follow the profile's rules for implementation choices and important decisions. If you disagree with a reviewer or are unsure about a suggestion, stop and ask Sean. In autonomous mode, make the decision, log your reasoning, and continue (see `/autonomous-mode`). After a clean self-review, follow the profile’s instructions for code or documentation review. When the pre-PR reviews are complete, open the PR and report its URL.
