---
name: mac-app-testing
description: See and drive a running macOS app in the background with the Peekaboo CLI (window screenshots, accessibility tree, clicks, values, menus) while the user keeps working in their own apps. Use when a change to a native Mac app must be checked in the real app, for its look or its behavior. Do not use for web pages (use a browser skill) or for checks that tests in the repository already cover.
---

# Mac app testing

**The user keeps working while you test.** Never bring a window to the front, move the pointer, type into the frontmost app, or drive, quit or relaunch their own copy of the app. A check that needs any of it goes to the user, with what to look at.

**Drive only the test copy** that the repository's `scripts/agent-test-app.sh` builds and starts. When there is none, agree it with the user and build it from the one in another of their repositories. It works on real data: read freely, and trigger an action with side effects only when the check is about it, on data made for it.

The tool is `peekaboo`, and its `--help` has the commands: `see` gives the screenshot and the elements, by window ID, because a capture of the screen also holds what else is open.

## What its help does not say

- **With the screen locked,** windows report no elements and captures fail: `ioreg -n Root -d1 -a | grep -A1 CGSSessionScreenIsLocked` prints `<true/>`.
- **Not possible in the background:** shortcuts, typing, paste, hover, tooltips, drag and tap gestures. Never use `--foreground`, `app switch` or `focus`. Open and Save panels ignore background input too: open files through the launch command.
- **Elements exist only for a window on the user's current Space;** elsewhere there is only the screenshot.
- **One action for each `see`:** the next one is refused as stale.
- **`set-value` can fill a field without the app noticing:** read back what depends on it.
- **A SwiftUI `Button` answers a click;** `.onTapGesture` and a `List` row do not. Select a row through `AXSelected` on its `AXRow`.
- **A control that shows only on hover is not in the tree,** and a `Menu` does not expose its choice: give them `.accessibilityAction(named:)` and `.accessibilityValue(...)` in the app.
- **A menu opened to read it stays open** and is read again as stale: close it.

At the end quit the test copy, restore the clipboard if a test copied (`peekaboo clipboard save` before, `restore` after), delete the screenshots, and report each check you handed to the user and why.
