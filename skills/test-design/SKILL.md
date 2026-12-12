---
name: test-design
description: Disciplines and lightweight ensemble for planning meaningful tests. Load when planning or writing tests, including regression tests, or reviewing test quality. Counters the tendency to write tests that exercise the stdlib instead of your code. Has direct (single-agent) and ensemble (4-persona) modes.
disable-model-invocation: false
---

# Test Design

This skill targets tests that pass and get merged while providing false confidence — tests that exercise the stdlib instead of your code, cannot fail when the code breaks, mirror internal constants instead of contracts, or depend on brittle OS/timer behavior.

For a Pony test suite, also read `pony-ref`'s `references/tests.md` (Pony test conventions).

## Mode selection

Select **direct** or **ensemble** mode based on scope and report the choice:

- **Direct mode (single agent)** for bounded test work within established patterns:
  - Adding a regression test for a known bug
  - Extending an existing test pattern to a new variant
  - Testing a straightforward function or module with clear inputs and outputs
  - Apply the disciplines and portability checklist below directly without spawning an ensemble.
- **Ensemble mode (2 planning + 2 evaluation personas)** for complex test strategy:
  - Testing a new subsystem, protocol, or concurrency/actor interaction
  - Code under test has complex state, many paths, or crosses multiple boundaries
  - The right test approach (integration boundary, property invariants, failure injection) is genuinely uncertain

## Process: ensemble mode

Load `ensemble` for basic spawning and synthesis mechanics; the personas and output format below replace its generic focuses.

### 1. Stage 1 — Planning (2 personas in parallel)

Spawn 2 fresh-context planners in parallel (from `personas/planning/`), using your most capable available model. Pass each planner the task description, paths to the code under test, paths to existing tests, the path to this skill, and (for Pony projects) paths to `pony-ref` (including `references/tests.md`), plus `pony-pbt-patterns` when property tests apply:

| File | Focus |
|------|-------|
| `contract-focused.md` | Outside-in from the public API, types, docstrings, and promises (without anchoring on implementation) |
| `boundary-and-failure.md` | Inside-out from implementation branches/state transitions plus backward from failure modes and misuse |

**Stage 1 output format:** Each planner returns a concise inline candidate test list where each proposed test specifies:

- **Test name**
- **Coverage target** (exact contract promise or implementation branch, boundary, state transition, or failure mode with `file:line`)
- **Input approach** (property-based or example-based with rationale)
- **Expected assertions** (specific observable dimension checked)
- **Rationale** (what concrete bug makes the test fail)

Each planner finishes with **Key decisions**, **Uncertainties**, and **Assumptions**, and self-checks coherence and evidence before returning.

Synthesize both plans into one deduplicated candidate test strategy, noting where inside-out and outside-in tests converge, where failure modes add missing cases, and resolving any scope or property-vs-example disagreements.

### 2. Stage 2 — Evaluation (2 personas in parallel, single pass)

Spawn 2 fresh-context evaluators in parallel with the candidate test strategy from Stage 1 synthesis, paths to the code under test, paths to existing tests, the path to this skill, and (for Pony projects) paths to `pony-ref` (including `references/tests.md`), plus `pony-pbt-patterns` when property tests apply:

- **`personas/evaluation/evaluator.md`**: Checks all five axes in one pass:
  1. **Specificity**: Does each test exercise the code written (not the stdlib) at the right integration boundary?
  2. **Counterfactual**: Is there a concrete code mutation that breaks each test, without mirroring internal layout?
  3. **Coverage**: Are branches, boundaries, state transitions, and sibling variants covered with consistent rigor?
  4. **Property opportunities**: Should repeated examples be replaced or complemented by property-based invariants?
  5. **Portability**: Does any test rely on OS socket buffer hints, application-level mute blocking kernel TCP state, or negative assertions behind timers?
- **`personas/evaluation/wildcard.md`**: Unconstrained check for weird, cross-cutting, or unstated assumptions the five structured axes miss (include the identity statement of `evaluator.md` in its prompt).

**Stage 2 output format:** Each evaluator returns concise inline findings grouped into:

- **Adjustments**: local fixes applied directly to the test strategy, each naming the test, the evaluation axis (for the Test Strategy Evaluator), the issue, and the concrete fix.
- **Tensions**: tradeoffs requiring human judgment, each stating the conflict and options.
- **Rejections**: structural flaws, each explaining why the overall approach fails and proposing an alternative direction.
- **Passes** (Test Strategy Evaluator, `evaluator.md`): a brief summary confirming which axes had no findings.
- **Signals** (Wildcard Evaluator, `wildcard.md`): unusual or non-obvious observations not yet fully articulated, or a note when nothing outside the structured axes stood out.

Both evaluators self-check coherence and evidence against the actual code before returning.

Act on the evaluation results directly: apply **Adjustments** to the test strategy, present **Tensions** (with options) and any **Signals** to the human, and on a **Rejection** rethink the strategy or escalate the structural flaw and proposed direction to the human (do not run automated multi-round loops).

## The disciplines

Apply these in both direct and ensemble modes:

1. **Test the code you wrote.** Ask whether the test would still pass with your feature code deleted. If your feature wraps a stdlib function, test through the boundary where your code parses input, makes decisions, calls the stdlib, and produces output.
2. **Test at integration boundaries.** Find the narrowest boundary that still exercises your actual code paths (for an actor, construct it with controlled inputs and observe outputs rather than testing private helpers in isolation). Check constructors and injectable interfaces before concluding something is untestable.
3. **Each test owns its inputs.** Define inputs inline per test instead of coupling tests through shared mutable fixtures.
4. **Properties and edge cases.** Favor property-based tests for invariants across input spaces (for Pony projects, load `pony-pbt-patterns` for generator design; write a manual property loop when no PBT library is available). Pair them with explicit example-based tests for exact boundaries (zero, empty, one, max, off-by-one, valid/invalid transition).
5. **No unverified magic values.** Never assume a specific literal triggers overflow, throttling, or an error path — compute or verify the boundary explicitly, or test across a property range.
6. **Counterfactual testing.** For regression, async/actor, and property-based tests, verify empirically by mutating the code under test (or checking generator coverage) that each assertion actually fails when the tested behavior is broken; for straightforward synchronous assertions where the failing condition is obvious, a static check is sufficient. Always assert on the specific dimension under test rather than whole-output snapshots. Run only the targeted test during iteration, then the full suite once at the end.
7. **Consistent rigor across variants.** If a pattern has N variants (type families, format handlers, similar APIs), test all N with the same boundary rigor — do not test the first thoroughly and smoke-test the rest.
8. **Tests are part of done.** Do not defer test coverage for code introduced in the current change to follow-up issues. Include exact build and test commands in every test plan.

## Systems and portability checklist

Check every test plan against these failure modes before writing code:

- **Mirroring internal layout**: Assert on contract-level observables, not copied internal constants, offsets, or private geometry that break on harmless refactors.
- **Application-level control as OS-level guarantee**: Muting a connection in user space does not stop the OS kernel from ACKing TCP FINs. Control protocol state explicitly through a fake backend or protocol ordering rather than hoping the kernel pauses.
- **Relying on socket buffer hints**: `SO_SNDBUF` and `SO_RCVBUF` are hints the kernel may double or ignore. If a test requires backpressure, detect whether backpressure actually formed and fail fast with a diagnostic instead of assuming a fixed payload triggers it.
- **Negative assertions behind timers**: Waiting N milliseconds to assert "X did not happen" proves only window timing, not prevention, and flakes under load. Assert on the mechanism that prevents X instead.
