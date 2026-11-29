---
name: sean-lwip
description: Sean's entry point for writing a Last Week in Pony post. Seeds voice and process before any drafting, then runs the public /lwip for the form. Load this when Sean writes an LWIP, not the bare /lwip.
disable-model-invocation: false
---

# Sean's Last Week in Pony

This is how Sean writes a Last Week in Pony post. Run it when Sean asks for an
LWIP, instead of jumping straight into the public `/lwip`.

It adds no rules of its own. Every rule it leans on already lives in the skills
below. Its only job is to load them, in order, and seed the right context before
a word gets drafted. That seeding is the part that gets skipped, and skipping it
is how an LWIP comes out sounding like someone gussied up Sean's words.

## The order

1. **Load `/how-to-write` and follow it.** Plain first. Write the true thing with
   no decoration, then add flourish only on top, and cover-test every bit of it:
   cover the flourish, and if the plain fact isn't still there underneath, cut
   it. This is the step that gets skipped. Do not skip it.

2. **Choose the voice.** Follow the project's style instructions. Use `/seans-voice` unless the project specifies a different voice.

3. **Calibrate on the real source.** For a project voice, use the project's voice references. For Sean's voice, read 2-3 recent posts from `~/code/seantallen/seantallen.com/content/posts/`. When writing in his voice, use the Last Week in Pony posts in the ponylang-website repo only for format and structure. They carry earlier dress-up, and calibrating on them reproduces it.

4. **Run `/lwip`** for the form and the week's mechanics: rotating the issue, the
   structure, the releases list, the footer, the domain notes. `/lwip` owns the
   form. This skill does not repeat it.

5. **Review.** For Sean's voice, run `/review-for-seans-voice`. For another project voice, review the draft against the project's rules and references. In both cases, run `/lwip`'s own review (`ponylang-prose-review`) for format, accuracy, links and the mechanical pre-check.

## Handoff shape

When `/writing-handoff` hands a section to a fresh writer, the handoff
describes each section's **narrative thread** — the story shape the section
tells — not a list of facts to include. A fact list produces enumeration: the
writer turns each bullet into a paragraph and the result is the same list in
paragraph form. A narrative thread ("open with the upgrade recommendation,
then the three highlights as cause-and-consequence, close with the
twelve-entry note") gives the writer a shape to write into. Facts go in the
handoff too, but organized under the thread, not as the structure itself.

## Why this exists

Nothing was missing the last time it went wrong. `/how-to-write` already had
plain-first and the cover-test. `/lwip` already said to read Sean's personal
posts for voice. The post still came out dressed up, because those steps were
skipped and then the review ran against the same dressed-up examples. This skill
removes the chance to skip. Load it, and the right context is in place before
the first sentence.
