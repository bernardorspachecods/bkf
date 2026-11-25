---
name: mac-app-testing
description: See and drive a running macOS app in the background with the Peekaboo CLI (window screenshots, accessibility tree, clicks, values, menus) while the user keeps working in their own apps. Use when a change to a native Mac app must be checked in the real app, for its look or its behavior. Do not use for web pages (use a browser skill) or for checks that tests in the repository already cover.
---

# Mac app testing

The user keeps working while you test. Nothing you do may bring a window to the
front, move the pointer, type into the frontmost app, or touch their own copy of
the app. When a check cannot be done under that rule, stop and hand that check to
the user with what to look at; do not take the foreground to get it done.

The tool is `peekaboo` (`brew install openclaw/tap/peekaboo`). The terminal that
runs you needs Screen Recording and Accessibility; check with
`peekaboo permissions status --json`. Full reference: `peekaboo <command> --help`.

## The test copy

Drive only a test copy of the app. Look for `scripts/agent-test-app.sh` in the
repository: it builds the copy, launches it in the background (optionally opening
files), prints its bundle ID and PID, and `--quit` quits only that copy. When the
repository has none, set one up first, with the user's agreement, as a code change
of its own. A copy is ready when:

1. **It has its own bundle ID** (`<real id>.agenttest`) and executable name, and
   declares no document types. With the real ID it shares the user's saved state
   and can overwrite it, and tools cannot tell the two processes apart.
2. **It never takes the foreground.** `open -g` does not stop an app that calls
   `NSApp.activate`, `makeKeyAndOrderFront` or `orderFrontRegardless` itself.
   Route every such call through one helper that does nothing (or `orderBack`)
   for the test copy.
3. **It takes nothing the user's copy holds**: no global shortcuts, media keys,
   Now Playing, power assertions or sound (mute it). An app whose whole UI is a
   menu bar panel shows that panel in an ordinary window in the test copy, since
   a panel opened from the menu bar shows over the user's work.
4. **Its windows join every Space** (`collectionBehavior.insert(.canJoinAllSpaces)`
   for the test copy). The accessibility API lists only windows on the user's
   current Space; when the user switches Space, a window left behind becomes
   screenshot-only.
5. **It can open a given file or state** from the launch command, so you reach
   the screen under test without clicking through the app.

Never quit, relaunch or drive the user's installed copy or a dev build, and never
run a script that quits the app by its real bundle ID.

The test copy still works on real data: files, tasks, libraries, external tools.
Read freely; trigger an action with side effects (create, delete, download,
launch, send) only when the check is about that action, and on data made for it.

## Workflow

```bash
# 0. Abort if the screen is locked: windows report no elements and captures fail.
ioreg -n Root -d1 -a | grep -A1 CGSSessionScreenIsLocked   # <true/> = locked; no output = unlocked

# 1. Launch the test copy without activating it.
scripts/agent-test-app.sh [file ...]                       # prints bundle_id=… pid=…

# 2. Find its window.
peekaboo window list --app <bundle id or name> --json      # window_id, observation_capability

# 3. Look: screenshot and element map in one call (does not activate).
peekaboo see --window-id <WID> --path <scratchpad>/shot.png --json
#   data.snapshot_id, data.ui_elements[] with id (elem_N), role, label, identifier
#   "AX tree incomplete": retry once; if it persists, check the window is on this Space.

# 4. Act on elements from that snapshot: one action per snapshot, then `see` again.
peekaboo click --on elem_N --snapshot <SID> --json         # check "deliveryMode": "background"
peekaboo set-value "text" --on elem_N --snapshot <SID>     # write into a field
peekaboo menu click --app <app> --path "File > Open Recent" # menu commands
peekaboo action AXIncrement --on elem_N --snapshot <SID>   # state-only AX actions

# 5. Check the result: a new `see` (new snapshot), or wait on state instead of sleeping.
peekaboo verify --app <app> --on <identifier> --value-equals Ready --timeout 5s --json

# 6. Quit the test copy.
scripts/agent-test-app.sh --quit
```

Read the screenshots: they are the visual check. Save them in the session's
scratchpad, never in the repository. After each step, confirm the user's
frontmost app did not change:
`osascript -e 'tell application "System Events" to get name of first process whose frontmost is true'`.

## What works in the background and what does not

| Need | Background | How |
|---|---|---|
| Screenshot of one window | Yes, even covered or on another Space | `see --window-id`, or `screencapture -x -o -l <WID> file.png` |
| Element tree | Only for a window on the current Space | `see`; a window elsewhere shows `observation_capability: pixels_only` |
| Press a button, open a menu item | Yes | `click --on`, `menu click` (both use AXPress) |
| Put text in a field | Yes | `set-value`. Then read it back: a SwiftUI binding may not update |
| Keystrokes, shortcuts, paste | **No** | They go to the app that holds keyboard focus. `type` fails without the target's own focus |
| Tap gestures, hover, tooltips, drag | **No** | Need a real pointer. Hand to the user |
| `--foreground`, `app switch`, `focus` | **Never** | They take the user's front |

Never capture the whole screen or a region of it: it holds whatever else the user
has open. Capture by window ID only.

## SwiftUI and AppKit pitfalls

- A `Button` fires on AXPress, but `.onTapGesture` and `List(selection:)` do not
  react to synthetic clicks; a row selection set through `AXSelected` on its
  `AXRow` does select it. Anything that needs a real click is handed to the user.
- A control that exists only while hovering, or sits at `.opacity(0)`, is not in
  the tree. In the app, give an always-present element
  `.accessibilityAction(named:)`, then invoke it with `peekaboo action`.
- A SwiftUI `Menu` label is not exposed as a value; add `.accessibilityValue(...)`
  in the app so the current choice is readable (it helps VoiceOver too).
- A menu opened only to read its items stays open, and later reads return it
  stale. Close it before the next step.
- Open and Save panels run in another process and ignore background input. Open
  files through the app's open-files path instead.
- A snapshot drives one action; the next one is refused as stale. Take a new
  `see` before each action. `verify --on` takes the `identifier`, not `elem_N`.
- The first frames after launch finish before the first accessibility read. To
  check a layout glitch at launch, log the geometry from inside the app.

## Leave no trace

- A test that copies overwrites the user's clipboard. Save it first and restore
  it after (`peekaboo clipboard save` / `restore`, named slots).
- Quit only the processes you launched, and remove the screenshots you no longer
  need.
- Report every check you handed to the user, and why it could not run in the
  background.
