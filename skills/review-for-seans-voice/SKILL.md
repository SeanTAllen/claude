---
name: review-for-seans-voice
description: Ensemble review of long-form prose written in Sean's voice — blog posts, LWIP, essays, announcements, and GitHub discussions, issues, or PR descriptions with more than 5 prose paragraphs. Runs lens personas in parallel, checks the draft against seans-voice and the craft rules, and returns Fix/Park findings. Load after a long-form draft exists, before it ships.
disable-model-invocation: false
---

# Review for Sean's Voice

This review supplements the form's own review. Give reviewers the project instructions that apply to the draft. If a project specifies another voice, review the draft against that project's rules, references, and review instructions instead.

This skill has **no dependency on any ponylang/pony skill** — Sean writes personal
prose that must load only Sean-world skills. All the ensemble mechanics it needs are
inlined below; nothing is loaded from `pony-ensemble` / `pony-synthesize`.

## When to run

Run this review before publication on long-form prose written in Sean's voice under the active profile's "Writing attributed to Sean" rule. When Sean's prose is a signed passage inside a larger document (such as a signed introduction to a README), review only that passage.

Count the draft's **prose paragraphs**: blank-line-separated blocks of running prose. Do not count fenced code blocks, YAML/metadata, headings, tables, blockquotes, or short bullets. If a draft's main body consists of multi-sentence prose list items, count each multi-sentence prose item as a paragraph.

```
PARAGRAPH_THRESHOLD = 5
```

- **Always run (full review):** Blog posts (personal on `seantallen.com` and LWIP / ponylang), essays, and public announcements.
- **Run when > 5 prose paragraphs (or when Sean asks):** GitHub discussions, discussion comments, issues (bodies and substantial comments), PR descriptions, and signed passages inside larger documents.
- **Skip this review:** Commit messages, PR comments, and discussions, issues, PR descriptions, or signed passages with 5 or fewer prose paragraphs (unless Sean asks). For skipped artifacts, follow `/seans-voice`, verify claims directly against their sources, and run the applicable checks in [Mechanical pre-check](#mechanical-pre-check-scripted-not-an-agent).

`PARAGRAPH_THRESHOLD` is one line so you can change it (or run this review explicitly) when the paragraph count does not fit the artifact. Sean or the agent can also run a manual **lightweight** ensemble (Voice, Agency, Narrative, and Content-honesty — plus conditional Accuracy when the draft has code or technical claims) as an override when a mid-size draft warrants lighter coverage than the full ensemble. Provide the source bundle to Content-honesty in lightweight mode.

## Two rulebooks this skill reads

- **`/seans-voice`** — the voice rulebook. The Voice persona reads it in full.
- **`references/craft-rules.md`** (alongside this skill) — the non-voice craft rules (narrative, reader-orientation, tightness, content-honesty/source-fidelity). The Narrative, Orientation, Tightness, and Content-honesty personas read their relevant sections.

## Source bundle

The content-honesty persona can only catch invented claims and flattened source voice if it has the source, and the tightness persona can only catch reproduced-source the same way. Assemble the source bundle per artifact and hand it to **both** of those personas (in lightweight mode, hand it to Content-honesty):

| Artifact | Source bundle |
|---|---|
| LWIP | the rotated issue + all its comments; linked prior LWIP/blog posts; release notes (`gh release view`) |
| personal / feature blog post or essay | linked posts; release notes / `gh release view`; the originating discussion or issue |
| public announcement | the decision record, event details or release notes for what Sean is announcing |
| long-form GitHub discussion / discussion comment | the related issues/PRs and any doc it responds to |
| long-form GitHub issue (body or comment) | the related issues/PRs, code or docs cited, and `references/github.md` in `/git-workflow` |
| long-form PR description | the diff, the related thread or review, and `references/github.md` in `/git-workflow` |
| signed passage in a larger document | the surrounding document and any source material the passage cites |

Use unvetted issues and discussions for facts. Choose examples of Sean's wording from sources he has vetted for voice (see `/seans-voice`, "ask before voice source").

## Mechanical pre-check (scripted, not an agent)

Check that each link points to what its text describes. For prose in a website repository with a cspell configuration and a buildable site, run cspell on the file and build the site (for example, `mkdocs build --strict`). These checks apply in every voice.

For Sean's voice, also count em dashes and flag heavy use. For another project voice, follow its punctuation rules. When running this ensemble, complete these checks before spawning personas and include the results in synthesis.

## Ensemble process

1. **Identify the artifact and assemble the source bundle** (table above).
2. **Run the mechanical pre-check.** Capture results.
3. **Make an evidence dir:** `~/tmp/voice-review-<timestamp>/`. Each persona writes its detailed evidence to a file there; pass the path in the prompt.
4. **Spawn the lens personas in parallel**, each a fresh-context subagent using `claude-opus-4-6` if the session uses an Anthropic model, otherwise your most capable available model. Full review runs six lenses: Voice, Agency, Narrative, Orientation, Tightness, and Content-honesty. Lightweight mode runs four lenses: Voice, Agency, Narrative, and Content-honesty. In both modes, **Accuracy** joins **only when the draft has code or makes technical/behavioral claims about a system** (a feature post, an architecture walkthrough, or a technical issue or PR description); skip it for an essay or opinion piece with nothing to verify. Each prompt includes:
   - The persona document, read from `personas/<lens>.md`.
   - Its rulebook slice: the **Voice** persona gets the full `/seans-voice` content; the Narrative, Orientation, Tightness, and Content-honesty personas get the relevant sections of `references/craft-rules.md`. When reviewing a GitHub issue or PR description, also include `references/github.md` from `/git-workflow`. The **Agency** persona needs no rulebook slice — its rule is self-contained in its persona doc, and it works from the draft alone. The **Accuracy** persona reads the actual source instead — it checks against ground truth, not a rulebook.
   - The draft in full.
   - For the **Voice** persona: 2–3 of Sean's real posts from
     `~/code/seantallen/seantallen.com/content/posts/` for calibration (read them and
     include, or point the persona to read them).
   - For the **Content-honesty** and **Tightness** personas: the full source bundle.
   - For the **Accuracy** persona: the source the draft describes — the repo/files behind a
     code example, the release notes / API for a feature claim, the version it targets.
   - The shared persona output format (below).
   - "You are an ensemble agent — return findings to the orchestrator, take no external
     actions, edit nothing."
5. **Triage persona outputs** — confirm each addressed the actual draft and stayed on its
   lens. Drop nothing silently. Hold the **enumerative lenses to a higher bar**: the Agency
   lens must return its subject–verb table for the whole draft, and the Narrative lens the
   numbered idea-sequence for each section. A holistic verdict from either — "no
   anthropomorphizing," "reads fine" — with no enumeration behind it is not a pass; it is a
   lens that skipped the work. Re-run it and demand the enumeration. This is the check the
   last failure turned on: the voice persona returned "strongly in-voice" on prose full of
   anthropomorphizing because nothing forced it to list what it claimed to have checked.
6. **Synthesize** (inlined below — no external synthesizer skill).
7. **Triage into Fix / Park** and act (below).

**Freeze the draft during a round.** The lens personas read the draft in parallel; if you edit it while they run, each reads a different version, no two personas review the same text, and the round's agreement is worthless. Apply Fix items after synthesis, never as a persona returns one. A finding urgent enough to fix at once is a reason to stop the round, not to edit under it.

## Shared persona output format

Include in every persona prompt. Each persona produces two artifacts.

**Evidence file** (written to the provided path): every finding with the exact quoted
text from the draft, what's wrong, the rule it violates, and the concrete rewrite.

**Summary** (returned to the orchestrator):

- **Findings**, ordered by severity (Blocking > Should-fix > Minor). Each:
  - **Quote**: the exact span from the draft.
  - **Lens**: this persona.
  - **Problem**: what's wrong (concise — full reasoning is in the evidence file).
  - **Fix or Park**: the persona's call — is the right change obvious (Fix), or does it
    need Sean (Park)? With the suggested rewrite (Fix) or the question (Park).
- **Passes**: key things checked that read true. Brief — builds confidence.
- **Uncertainties**: anything the persona couldn't judge without Sean or more source.

**Enumerative lenses must show their work.** Agency and Narrative are enumeration lenses,
not judgment lenses. Their summary carries the enumeration itself — Agency's subject–verb
table for the whole draft, Narrative's numbered idea-sequence for each section — even when
the verdict is clean. "None found" is credible only with the enumeration that proves every
subject, and every section's order, was actually looked at. A summary without it goes back.

## Synthesis (inlined)

The synthesizer is a fresh-context agent (or the orchestrator) given all persona
summaries and the mechanical-check results, with these instructions:

**Job:** integrate the persona findings into one deduplicated list. You are not
averaging opinions — you are assembling the strongest, non-redundant set of findings.

**Focus:**
- **Don't drop anything.** Every persona finding appears in the output or is explicitly
  merged into another. A review that surfaces a real problem and then loses it has
  wasted the discovery.
- **Cross-persona corroboration is high-confidence.** When two personas flag the same
  span from different angles (e.g. Voice flags a flattened colloquialism as register,
  Content-honesty flags it as source-fidelity), merge them into one finding marked
  high-confidence — never let each assume the other owns it and drop both.
- **Clusters signal structure.** Several small findings in one section often mean the
  section's shape is wrong (an enumeration, a reproduced source, a missing on-ramp).
  Call out the structural problem, not just the symptoms.
- **Severity stands.** If one persona says Blocking with evidence and another didn't
  mention it, it's Blocking. Don't soften by consensus.

## Fix / Park triage

Categorize every finding. Nothing is silently dropped.

- **Fix** — the right change is obvious from the finding itself: a misspelling, an
  unclear antecedent, a term used before it's introduced, an enumeration to reweave,
  prose reproduced from the linked source, a flattened source colloquialism, an em-dash
  glut. Apply these directly.
- **Park** — needs Sean: is this POV actually yours? is this the right register? keep
  this metaphor or cut it? your colloquialism or mine? a thesis/framing the draft
  asserts that no source supports. **Never ship a parked call as final** — that's the
  exact failure this skill exists to prevent (an invented POV shipped as Sean's). Batch
  parked items and present them as questions.

When run inside a drafting skill's pipeline: apply the Fix items and list the Park findings on the active profile's channel. Proceed only when the next step does not publish live (for example, opening a PR for review). Resolve Park findings before posting a GitHub issue, Discussion, or public PR description directly. When run standalone: return both lists.

In autonomous mode, do not ship an unresolved Park finding as final. When plain verifiable facts stand on their own, reduce the questioned framing, POV, or flourish to plain facts and log that decision. When the questioned framing or a structural section call is load-bearing, ask Sean on the active profile's channel: wait before posting a direct-publish artifact, or follow `/autonomous-mode` (`do not merge` / draft PR) for a PR-delivered post.

## Output format

```
## Voice review — <artifact>  (<full | lightweight>, N findings)

### Applied (Fix)
- <quote> → <change>  [lens]
...

### Parked for you (Park)
- <quote> — <the question>  [lens]
...

### Mechanical
- cspell: <clean | issues>   build: <pass | fail>   em-dashes: <count>   links: <ok | …>

### Passes
- <brief confidence notes>
```

## The lenses

| Persona | Catches |
|---|---|
| `voice.md` | register/voice: AI tells, math-symmetry framings, definitional label-parallels, clipped-imperative cadence, glossed allusions, flattened colloquialisms, em-dash overuse, clipped-notes, twee register. Reads `seans-voice`. Anthropomorphizing has its own lens (`agency.md`); the voice lens flags an obvious one but the exhaustive pass is agency's. |
| `agency.md` | the enumerative anthropomorphizing pass: every clause whose subject is not a person, tabled and judged person / literal-op / AGENCY. Catches a library, release, change, or version given an action it can't take, and a machine given cognition. Deliverable is the table, not a verdict. |
| `narrative.md` | enumeration vs story, at section **and** prop level (a snippet/line-count/parenthetical can be dead cargo inside a good section); **and idea-order within each section** — a conclusion before its setup, a paragraph doubling back, a stranded sentence. Deliverable includes each section's numbered idea-sequence. |
| `orientation.md` | concept-before-use, unclear antecedents, missing on-ramps, offloaded context, compressed recaps that strip framing, series-framing over the reader's question. |
| `tightness.md` | reproduced linked source, props that don't earn their place, filler, wrong altitude for the artifact. **Gets the source bundle.** |
| `content-honesty.md` | unsourced claims, invented framing/POV/thesis, invented quantitative characterizations, unearned promises, flattened source personality, lifted wording from unvetted sources, authorship/tense honesty. **Gets the source bundle.** |
| `accuracy.md` | **conditional** — runs only when the draft has code or technical/behavioral claims. Verifies code examples, API signatures, behavior claims, version claims against the actual source (ground truth, not the source bundle). |
