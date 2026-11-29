---
name: writing-handoff
description: "The process for producing any writing on Sean's behalf: the context-holder designs the piece with Sean, a fresh writer writes the words, and the context-holder checks the result for fidelity. Load before writing anything for Sean — comments, commit messages, issues, discussions, blog posts, LWIP, all of it."
disable-model-invocation: false
---

# Writing handoff

Every piece of writing on Sean's behalf runs through this process: a comment, a
docstring, a commit message, a PR description, an issue, a discussion, a blog
post, an LWIP entry, all of it. It exists because writing for Sean fails in a
specific way. An agent that holds the context and also writes the prose can't
tell that its own prose is unclear. It has the whole backstory loaded, so a
compressed, idiom-laden sentence reads as plain to it, because it fills the gaps
from memory a reader doesn't have. A reader without that memory gets nothing.
This is the curse of knowledge.

The same context that makes an agent correct is what makes it a poor plain
writer, and freshness is the reverse: the freshness that lets an agent write
plainly leaves it unable to judge whether the content is right. Being right and
writing plainly can't live in one agent. So writing splits into two roles — a
context-holder, who gets the shape and the facts right, and a fresh writer, who
turns them into words — and no agent ever plays both roles. That split is the
whole skill.

Writing is also a loop, not a line. You re-evaluate where you are as you go, and
when a later step shows an earlier one was weak, you return to it and do it
again. A distorted or invented fact goes back to the writing, where a fresh
writer re-writes the passage. A design the writing showed wrong goes back to step 1, and
to Sean. Going back is not failure; it is the process working.

Because writing loops, the split is not held once. Every return is a fresh chance
for the two roles to collapse back into one: patch the fact in yourself, rewrite
the writer's wording, reopen the design without Sean. The discipline is to refuse
that each time around.

The rest is these two ideas applied — the split held at each step, the returns
wired in — across the handoff, the content gate, the check, and every correction.

## The three steps

1. **Design the piece with Sean — the context-holder.** The audience, the
   narrative, and what goes in and stays out are design choices, so this step is a
   conversation and not a deliverable. Produce the audience, the narrative, and the
   facts, show them to Sean before any prose exists, and expect to revise.
   Iterating here is the process working. It is cheap, and everything downstream is
   built on it.

   **The artifact carries facts with their sources, not sentences for the reader.**
   Quote each fact from wherever it came from, or mark it as something Sean said.
   Write a sentence meant to appear in the piece and you are the author again: the
   writer adopts it whole, because a locked draft is exactly what it must not
   change. Your paraphrase then ships looking as sourced as everything around it.

   Gaps are still fatal, because a fresh writer fills a gap by guessing and guessing
   is inventing, so get every fact, every caveat, and the load-bearing structure
   down. **This is where content correctness is checked** — by whatever review the
   work warrants (a technical review, a principle review, running the thing). Do not
   hand off until the content is right, because the check in step 3 does not catch
   content errors (see Guardrails).

   The design iterates with Sean; the handoff does not. Once he agrees on the
   direction and the content is right, it is locked for the writer — no fact
   changes from there. The lock is on the writer, not on the design itself: if a
   later step shows the design was wrong, the context-holder reopens step
   1 with Sean rather than patching it downstream (see Guardrails).

2. **Write it — a fresh writer.** Spawn a fresh-context sub-agent, using `claude-opus-4-6` if the session uses an Anthropic model, otherwise your most capable available model. Give it the locked draft, the project's applicable style instructions, and the rulebooks below. For long-form writing in Sean's voice, include two or three of Sean's real posts for calibration. The writer has no accumulated context, so the words must carry the meaning. Let it reshape for plainness and flow — that latitude is what produces a clear draft — but bind it hard: distort no fact and invent nothing. Omitting a fact is editorial judgment, not a violation — the material shapes what the writer says, but not every fact needs to appear explicitly. It returns the rewritten draft to the context-holder; it takes no external action.

3. **Check the result — the context-holder.** For public writing in Sean's voice, run `/review-for-seans-voice` on the draft in addition to the form's own review. Give the reviewers the project style instructions you gave the writer. Follow the voice review’s mode selection for the length of the draft. If the project specifies another voice, use its rules, examples and review. Keep the form's applicable content, factual and mechanical checks. For other prose taken through the full handoff, check the selected style and fidelity to the source by hand. In each case, the context-holder is the right judge of fidelity — it knows the ground truth — and the wrong judge of whether the prose reads plainly, for the same reason it couldn't write plainly. When the check finds a distorted or invented fact, correct the locked draft and give it to a fresh writer to re-write the passage — not the writer who wrote it, and not as a patch. A resumed writer wedges the fact into the prose it already has; an agent patches where a human would reconsider, and a patch reads as bolted on. A fresh writer, handed the corrected draft and the fixed prose around the passage, writes it whole, with the reshape latitude of step 2 intact. Still don't rewrite the wording yourself, or you compress the plainness right back out. If the re-write turns up a new problem, that is another round: a fresh writer, then check again.

## Routing: the rulebooks and the order they load

Follow the project's writing style wherever it applies, including conventions for a specific form such as a commit subject. Use the following defaults for the choices the project leaves open.

- For public writing attributed to Sean, use `how-to-write`, then the form skill if one applies (such as `blog-post` or `sean-lwip`). Load `seans-voice` for the wording unless the project specifies a different voice. Public writing includes blog posts, LWIP, GitHub issue bodies, discussions and discussion comments, commit messages, PR descriptions and comments, and announcements. Skip `pony-prose` when writing in Sean's voice.
- For all other new prose, use ASD-STE100 Simplified Technical English. Write one idea per sentence. Use the active voice and, when accurate, the present tense. Use each technical term in one sense. Use the same term for the same thing throughout. For code comments, docstrings, release notes and READMEs, load `pony-prose` alongside the form skill. For code comments and docstrings, also load `pony-comments`.

For a commit message, issue body or PR description, also read [Commits, issues and pull requests](references/github.md).

For the public forms listed above, verify the draft’s claims against the sources and run the applicable checks in [Mechanical pre-check](../review-for-seans-voice/SKILL.md#mechanical-pre-check-scripted-not-an-agent).

## Scale it

The full handoff — a fresh sub-agent plus a step-3 review — earns its keep on
substantial prose: a blog post, an LWIP entry, a discussion, a long issue, a PR
description. On a one-line commit subject, a short PR comment, or a docstring, it is
pure overhead, and slow.

For more than two paragraphs, run the full handoff. For two paragraphs or fewer, the context-holder writes the draft and does a **fresh-reader pass**. Read it with only the information the reader will have. Rewrite anything that needs more context. Check the wording against the selected style, including any applicable project conventions. For prose that defaults to Simplified Technical English, check the rules under Routing. If the selected voice is Sean's, run `/review-for-seans-voice`.

## Guardrails

- **The fidelity check catches only what the writer changed.** A wrong fact that was
  already in the locked draft passes through it unchanged — the writer renders it
  plainly, the check confirms it matches, and now it is plausible and wrong. Content
  correctness is a separate, earlier gate (step 1), not something step 3 catches.
- **The context-holder must not rewrite the wording in step 3.** Its context
  is why it writes badly; using it to "fix" the fresh draft's wording undoes the
  handoff.
- **The writer distorts no fact and invents nothing.** Reshaping for plainness is
  allowed and wanted; changing meaning is not. Omitting a fact is editorial
  judgment — the material shapes the piece, but not every fact needs to appear.
  The step-3 check enforces distortion and invention, not completeness.
- **Your prose in the artifact becomes the piece's defects.** A fact with a citation
  is checkable, and the writer renders it in its own words. A sentence you drafted is
  unverified, and the writer adopts it whole. Decisions still have to be recorded, or
  they get lost on any restart — but record them as constraints the writer applies
  ("treat these two absences as one", "no cognition verbs on that function"), never
  as sentences it can lift.
- **Reviews test the implementation; they cannot validate the design.** A clean
  step-3 review means the prose matches the facts and follows the rules. It says
  nothing about whether the audience, the narrative, or the selection were right.
  Those get settled in step 1, with Sean, or not at all. Running more review passes
  on a piece whose design is wrong produces clean reports and a piece he rejects on
  sight.
- **A design problem sends it back, not around.** A design error usually surfaces
  in the writing or the check — the arc doesn't carry once it's drafted, the payoff
  doesn't land. When it does, stop and reopen step 1 with Sean. Don't hand it to the
  writer to patch, and don't run it around the review loop again — that only
  produces the clean report on a rejected piece from the bullet above. Going back to
  the design is the process working, not a break from it, the same move
  `how-to-write` names.
- **Adherence is the weak point.** Nothing forces the handoff — it runs because the
  context-holder follows this process. On any writing task for Sean, run it; do not
  let the context-holder talk itself into writing the final words directly, which is
  the exact failure this skill exists to prevent.
