---
name: prototype
description: Try variants of a screen or a short flow on the repository's kept prototype harness, building the harness the first time, then carry the decision into the real code. Use when the user asks for a prototype, a demo to try, or design variants to compare; do not use for code that will ship.
---

# Prototype

A prototype answers one question about how something looks or flows. Its variants are thrown away; the harness that shows them stays in the repository.

1. **Harness.** It is a folder named `prototype` in the app's source, and its code shows how to add to it. When the repository has none, build it from the one in another repository of the user, and keep what makes it worth keeping: the app's real screens on fake data that their actions change, no backend, never in a production build, and a test that opens every variant in every scenario. The user must be able to compare: every variant stays loaded with a storage of its own, so that switching is instant, keeps the place, and nothing done in one shows in another; they are seen one at a time or side by side; and the question is on the screen, with a line for each variant that says what to look at.
2. **Variants.** Build 3 by default, at most 5, radically different in layout, information hierarchy or primary affordance, not only in color. Redo one that comes out too similar to another. Before you open them for the user, use the harness as they will, at the size of their screen: switch, click and scroll, because a screenshot of each variant does not show what gets in the way of comparing them. Then open them side by side: trying them is what answers the question. Say so when the question depends on what a harness cannot show, such as notifications, permissions or real data.
3. **Decision.** Rebuild the chosen variant properly in the real code, then delete every variant, adopted or not, and keep the harness.
