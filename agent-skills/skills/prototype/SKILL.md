---
name: prototype
description: Try variants of a screen or a short flow on the repository's kept prototype harness, building the harness the first time, then carry the decision into the real code. Use when the user asks for a prototype, a demo to try, or design variants to compare; do not use for code that will ship.
---

# Prototype

A prototype answers one question about how something looks or flows. Its
variants are thrown away; the harness that shows them stays in the repository,
so the next prototype only writes variants.

## 1. Find or build the harness

The harness is a folder named `prototype` in the app's source, opened by one
command (`git ls-files | grep -i prototype`). Its code shows where a variant, an
option and a scenario are registered: add yours there and leave the rest alone.
Change the harness itself only when the question cannot be asked without it,
and then so that the next prototype gets the change too.

When the repository has none, build it once to this contract, and keep it:

- It runs the app's real screens, navigation, theme and shell on fixed fake
  data that the screens' own actions change, so a short flow can be walked.
  Nothing reaches a backend.
- A variant is one builder registered against a real screen or route; value 0
  is the real screen.
- A bar at the bottom is built from a list of options, each a label and its
  values, stepped with previous and next, and with the arrow keys where there
  is a keyboard, except in a text field. Variante and Cenário come with the
  harness; a prototype declares any other option it needs (a role, a text size,
  a device mode) once, in the registry, without touching the bar, and its
  variants read the current value of every option.
- A scenario is a named fixed state (a busy day, an empty one, an edge case)
  that covers every screen.
- One command opens it in any state, given as `option=value` pairs, where the
  user will try it: a browser, a simulator or the phone.
- It never reaches a production build.
- A test opens every screen and every registered variant in every scenario and
  runs with the repository's checks, so the harness cannot rot.
- It follows the repository's UI rules and uses its components.

A harness cannot show what the system does (notifications, alarms,
permissions), real data or the backend; say so when the question depends on
them.

## 2. Build the variants

Build several radically different variants: 3 by default, at most 5. Each
differs in layout, information hierarchy or primary affordance, not only
colour; redo a variant that comes out too similar to another with an explicit
constraint. One agent may write all the variants.

Open the harness on them and let the user try it. Their try-out answers the
question.

## 3. Capture the decision

Rebuild the chosen variant properly in the real code, following the
repository's own rules. Then delete every variant, adopted or not, and keep the
harness, its options and scenarios, with its test passing.
