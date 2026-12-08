# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

An MCP server (Windows and macOS) that sends and reads Viber Desktop messages by **automating the
running, signed-in Viber app** — Viber has no API and its message DB is encrypted, so everything goes
through the UI: the `viber://` URL scheme, Qt's accessibility tree (UIA on Windows, AX on macOS) to
find and read controls, input the OS lets a background app receive, and screen OCR.

## Commands

```bash
uv sync                                    # install deps (Python managed by uv)

# Standalone client = the way to test/run tools without Claude (spawns a fresh server each call,
# so it always uses the latest code). Subcommands map 1:1 to tools:
uv run client.py list                      # advertise tools
uv run client.py open|openread|search "<name-or-+E164>"
uv run client.py send  "<to>" "<text>" [--dry-run]
uv run client.py reply "<text>"            # into the currently-open chat
uv run client.py draft "<text>"            # paste into open chat, do NOT send
uv run client.py note  "<text>"            # save to My Notes
uv run client.py call  <tool> '<json>'     # any tool (images go to <temp>/viber-mcp-images, kept a day)
uv run client.py chats | read | contacts

# Register with Claude Code (user scope):
claude mcp add --transport stdio --scope user viber -- uv --directory "$(pwd)" run server.py

# Claude Desktop extension -> dist/viber-mcp-<version>.mcpb (stdlib only; CI's `extension` job
# builds it, validates it with `npx @anthropic-ai/mcpb validate`, and uploads it as an artifact;
# the `release` job publishes every merge to main as a GitHub Release):
uv run extension/build.py            # --release: version <major>.<minor>.<commit count>
```

**Tests:** `uv run --with pytest pytest tests -q` (no Viber needed; CI runs it on windows-latest via
`.github/workflows/tests.yml`). Pure decision logic lives in `viber_gc_logic.py` (template parsing,
naming, `pending_templates`, `choose_listing`) and pure helpers in `viber_ui.py` (`_messages`,
`_preview`, `find_number_row`, ...) so it can be tested with fixture data; UI-structure tests inject a
fake backend via `backends._backend` (no module mocking). **Every bug found on the live app gets a
regression test** in `tests/test_regressions.py` (or the matching test file) before/with the fix.
`docs/STATE-MACHINES.md` models the stateful flows (chat confirmation, GC run, listing post,
update, sign-in, backends): their invariants, transitions and the open/suspected issues — update
it when a fix changes a transition.
Flows that poll (`_poll`) are tested with stateful fakes (`ChatBackend`, `PickerBackend`,
`PanelBackend`, `GroupFlowBackend` in `test_regressions.py`) that change state after N reads; a
fake that must make a poll time out uses `_use(..., fast_clock=True)` so the deadline is virtual.
`conftest.py` replaces `backends._backend` and `viber_send.backend` with a guard that fails the
test on use: on a dev Mac a test that reached the real backend typed into the live Viber.
`tests/test_windows_backend.py` unit-tests the Windows backend (cached UIA walk, `wait_still`,
`observe(region)`, value caching, `open_url`) with fake COM elements; it skips off Windows.

**End-to-end tests** (`e2e/`, the tester-army `e2e` runner with an engine-free target; see
`e2e/README.md`): TypeScript tests that start the real `server.py` and talk to it over MCP stdio.
`contract.e2e.ts` needs only Windows/macOS (CI job `e2e-contract`); `live-my-notes.e2e.ts`
(`VIBER_E2E_LIVE=1`) writes one note in My Notes on the real Viber; `crm-notion.e2e.ts`
(`NOTION_TOKEN`) checks the Notion CRM databases and trashes its own test row. No model calls.

Then **verify on the real app** with `client.py` (or `client.py call <tool> '<json>'`) and screenshots —
the returned `verified` flag is best-effort and gives false negatives. Only test writes in My Notes.

After editing server code, the **registered** MCP server keeps running the old code until reconnected
(`/mcp` → reconnect `viber`, or restart Claude Code); `client.py` always runs fresh code.

## Architecture

The code is split into **platform-neutral domain logic** and a **platform Backend** (so the app is
port-ready for Windows/Linux — see "Porting" below):

- `server.py` — FastMCP stdio server; thin `@mcp.tool()` wrappers only. Tools: `send_message`,
  `reply`, `open_chat`, `open_and_read`, `read_open_chat`, `list_chats` (structured `chats` rows via
  `viber_ocr.chat_rows`, pure; `unread_only` clicks Viber's Unread/All filter pills at their OCR'd
  position), `current_chat` (`viber_send.current_chat`: title / subtitle / `is_group` / number from
  the header band only), `mark_as_read` (right-click the sidebar row → UIA `MenuItem` "Mark as
  read"; the menu also holds "Delete conversation", never clicked; a posted Escape does NOT close
  that menu — `_close_sidebar_menu` clicks the "Chats" label instead), `rename_group`
  (`_rename_open_chat` with `_name_matches`: exact after OCR folding, or prefix for 8+ chars so the
  truncated sidebar/header name works), `groups_in_common` (`_groups_in_common`; `existing_client`),
  `put_draft`,
  `search_and_open`, `search_messages` (message-text search: the 2nd `TabComponent` under the
  search box; `message_search_rows` parses the OCR'd rows), `save_to_my_notes`, `open_my_notes`, `list_contacts`, `scroll_chat`,
  `scroll_chat_list` (backend `scroll(area, notches)`; Windows posts `WM_MOUSEWHEEL`, macOS sends
  real wheel events during a brief front hand-off),
  `backread_chat` (`viber_ui.backread`: scrolls up 10 notches a screen from the newest, joins the
  UIA screens at their longest overlap (`_merge_older`, keeps repeated "ok"/photo rows), stops
  when the top stops moving twice; returns the whole chat oldest first, then jumps back down).
- `viber_crm.py` — **pure** CRM digest (`snapshot(current_chat, backread)`): GC-name parts,
  template fields, listing titles we sent, who wrote last, ocular/LOI/broker mentions, the last
  few messages per side shortened. Tool `crm_snapshot(chat="", screens)`. The UI tree has no
  sender names, so in a group "theirs" includes colleagues: `staff_wrote` moves to our side only
  what the text proves (the template, a listing of ours with the photos after it, an @mention of
  the client; staff names from gc_members.json via `viber_gc.staff_names`) and the note says the
  rest can't be told. `repair_title` puts the digits back in an OCR'd GC size ("IOOOSQM"). The CRM itself is in
  Notion ("APG Realty CRM (Viber)": Clients / Owners / Activity Log); this server never writes
  there — the rules for the model driving both connectors are guidelines.md's CRM section.
- `viber_app.py` — **platform-neutral** start/quit/restart of Viber itself (tools `start_viber`,
  `quit_viber`, `restart_viber`). server.py registers every tool that drives Viber with
  `@viber_tool` (= `@mcp.tool()` + `viber_app.ensure_running()` first); Drive-only tools stay
  `@mcp.tool()` (`extension/build.py` `TOOL_DECORATORS` counts both). `ensure_running`: running
  and responding → nothing (two cheap checks); not running → `launch_app` and wait for the main
  screen (`viber_ocr._chat_pane` in `elements()`: splash/sign-in screens have none; raises
  `ViberAppError` after 60 s so the tool doesn't run against them); not responding for
  `HUNG_GRACE` → quit + start. `VIBER_MCP_AUTO_START` ("Start Viber automatically") turns that
  off. Updates: while `updater_running()` names an installer (a process name with "viber" and
  setup/update/install, `looks_like_updater`), Viber isn't launched (the installer relaunches it)
  or quit — for at most `UPDATER_GRACE`, since it's a guess by name. Backend side:
  `launch_app` / `quit_app(timeout)` / `app_responding` / `updater_running`, one native
  counterpart per platform (keep them paired — a piece added on one OS gets its equivalent on
  the other, with a test in `test_windows_backend.py` / `test_macos_app.py`):

  | | Windows (`WindowsBackend`) | macOS (`MacBackend`) |
  |---|---|---|
  | where Viber is | `viber://` handler's registry command (`_handler_exe`), else last seen running exe, else `%LOCALAPPDATA%\Viber\Viber.exe` | Launch Services (`URLForApplicationWithBundleIdentifier`, `_ls_app_path`), else last seen running bundle, else `/Applications`, `~/Applications` (`ml.app_executable` reads Info.plist) |
  | launch | `DETACHED_PROCESS \| CREATE_BREAKAWAY_FROM_JOB`, DEVNULL stdio (stdout is the MCP stream); `explorer.exe` if the job forbids breakaway | `NSWorkspace.openApplicationAtURL` with `activates=NO` (launchd's child; completion handler on a dispatch queue, no run loop needed); `open -g` if it fails |
  | front app | `_keep_viber_behind`: 20 s, only when a Viber window takes the foreground | same, via `AXFrontmost`, never mid-hand-off |
  | quit | `WM_CLOSE` (usually only hides to the tray), then kill this user's Viber.exe + children | `NSRunningApplication.terminate` (no Automation prompt), then `forceTerminate`/SIGKILL, then this user's leftover processes inside Viber.app (`ml.bundle_processes`) |
  | this user only | psutil `username` | `pgrep -U <uid>` (`_viber_pid`, everywhere) |
  | not responding | `IsHungAppWindow` | an AX read failing with kAXErrorCannotComplete within `_RESPONDING_TIMEOUT` (3 s, `AXUIElementSetMessagingTimeout`) |
  | update in progress | Viber.exe gone from the handler's folder, or a process named like an installer | Viber.app's executable gone while Launch Services has the bundle, or a process path like an updater (Sparkle's Autoupdate inside Viber.app) |
  | frozen mid-tool | `_on_uia` 30 s timeout → "restart_viber" | `_walk`'s window read fails with kAXErrorCannotComplete → "restart_viber" |

  Not verified on the live app yet (written 2026-11-06). Auto-update: `test_extension`'s
  `test_bundle_has_every_module_the_server_imports` keeps a new module from being left out of
  the release bundle (an installed extension would update into a server that can't start).
- `viber_send.py` — **platform-neutral** write/navigation logic: recipient resolution
  (`contacts.json` alias → E.164), the send pipeline, search-result scoring, panel detection, send
  verification. Holds a module-level `backend = get_backend()` and calls only its semantic methods.
  Raises `SendError`.
- `viber_ocr.py` — **platform-neutral** read side: `read_open_chat()` / `read_chat_list()` format
  `backend.observe()` output (`read_chat_list` keeps only left-column x<0.30). Raises `OCRError`.
- `backends/` — the platform layer.
  - `base.py` — `Backend` ABC + `OCRError`. Semantic interface: `app_running/focus/open_url`,
    `observe()→[{text,x,y}]`, clipboard, `type_text/select_all/delete/paste`, and element clicks
    `click_compose/send/search/result(norm_y)/panel_close`. The domain never sees pixels or key codes.
  - `macos.py` — `MacBackend`: AX (ApplicationServices), Quartz, Vision; `_maclogic.py` holds its
    pure helpers (AX node → element dict, popup nesting, unread-badge detection), tested everywhere.
  - `windows.py` — `WindowsBackend` (UIA, PrintWindow, posted messages); pure helpers in `_winlogic.py`.
  - `__init__.py` — `get_backend()` picks the backend by `sys.platform`.
- `client.py` — standalone MCP stdio client for testing.
- `contacts.json` — name→E.164 map, **git-ignored (real numbers)**; ship `contacts.example.json`.
- `viber_config.py` — `VIBER_MCP_*` settings. `env()` treats blank and the literal
  `${user_config.<key>}` / `${PLUGIN_*}` as unset (Claude Desktop / Antigravity pass unexpanded
  placeholders that way); `user_file()` finds contacts.json / gc_members.json / google_oauth_client.json:
  the env var, else next to server.py, else `DATA_DIR` (`%LOCALAPPDATA%\viber-mcp`, `~/viber-mcp` on
  macOS), else `PLUGIN_DATA` (Antigravity's per-plugin persistent data dir).
- `extension/` & Antigravity plugin (`plugin.json`, `mcp_config.json`, `rules/AGENTS.md`,
  `skills/<name>/SKILL.md`, `assets/icon.png`) — the Claude Desktop extension (MCPB, manifest 0.4,
  `server.type = "uv"`: Claude Desktop runs `uv run --frozen --directory ${__dirname} server.py`
  from the bundled pyproject.toml + uv.lock) and the Antigravity plugin (`mcp_config.json` runs
  `uv run --frozen --directory ${PLUGIN_ROOT} server.py`). Each `user_config` setting maps to one
  `VIBER_MCP_*` env var (`test_extension.py` checks each is read somewhere). `build.py` ships only
  its `BUNDLE` allow-list — never `mcpb pack` the repo root: it would zip contacts.json and the
  OAuth client (that's why `extension/manifest.json` isn't at the root). It fills `tools` from
  server.py's `@mcp.tool()`s. `plugin.json`'s and `extension/manifest.json`'s `version` must equal
  pyproject's (bump all three) and is what local builds get.
  **Releases:** every push to main that passes `pytest` + `extension` runs the `release` job:
  `build.py --release` stamps `<major>.<minor>.<git rev-list --count HEAD>` into both manifests
  (refuses a shallow clone) and `gh release create v<version>` attaches it as both `viber-mcp.mcpb`
  and `viber-mcp-plugin.zip`, so `releases/latest/download/viber-mcp.mcpb` is always the newest.
  Only the commit still at the tip of main publishes (two quick merges: the newer run releases both).
  **Auto-update** (`viber_update.py`): a `manifest.json` next to server.py (Claude Desktop extension)
  or `PLUGIN_ROOT` set with `plugin.json` next to server.py (installed Antigravity plugin; git
  checkouts don't set `PLUGIN_ROOT` so dev checkouts don't self-update) means "running as an
  installed package".
  server.py runs `update_and_restart()` under `__main__` before its heavy imports: it compares that
  version with GitHub's latest release (cached 1 h in `DATA_DIR/update_check.json`, failures too;
  2 s timeout; system CAs, then certifi), downloads that tag's asset, checks it (`_bundle`: name,
  version, required files, no unsafe paths), `install`s it over `config.HERE` (all or nothing: every file
  staged as `.updating` first, then `os.replace` each with the old bytes kept, rolled back if a
  rename fails, `plugin.json` and `manifest.json` last so a killed install is redone; deletes only
  the .py files the release dropped; `.venv` stays), then runs the new server as a child on the same
  stdio via `$UV run --frozen` (installs new deps; `VIBER_MCP_UPDATED` stops a second check),
  forwarding SIGTERM/SIGINT. Not `os.execv`: on Windows that ends the process and Claude Desktop sees
  the server exit. Any failure → the old version runs and `notice()` gives Claude the link. Setting
  "Update automatically" = `VIBER_MCP_AUTO_UPDATE`. conftest makes `_fetch`/`_download`/`_restart`
  fail any test that reaches them. **Access** (`viber_setup.py`, like flow-mcp's session check): at
  start a thread runs `request_access()`: `backend.access(ask=True)` (base `{}`; macOS: the AX and
  Screen Recording prompts, once per run), then `viber_drive.sign_in_at_start()`: Google's sign-in
  page when the OAuth client is here and no upload sign-in works (at most every 12 h,
  `SIGN_IN_ASKED_FILE`). One sign-in: reads without the service account key use the upload token.
  `_browser_sign_in` holds `_SIGN_IN` and re-checks the token (start-up and a tool can race; for a
  read the upload token counts too, so the start-up sign-in doesn't lead to a second page), and
  passes `authorization_prompt_message=None`: the library prints it to stdout, which is the MCP
  stream. `check_setup` = `viber_setup.status()` with `to_fix`.
  On macOS the TCC grant goes to `uv`, not "Viber MCP" (README says so;
  `setup_macos.sh` stays the scoped route). `macos/uninstall.sh` undoes setup_macos.sh to switch
  to the extension or Antigravity plugin: copies the per-user files to `~/viber-mcp`, removes all
  registrations (Claude Code, Claude Desktop, and Antigravity), the app and its TCC grants, and
  trashes the checkout only when clean, pushed and stash-free (it finds the checkout from the app's
  `command` file, else its own path — don't run it from a checkout you want to keep without
  `--keep-checkout`). Refuses while Claude Desktop runs.

Data flow for a send: resolve recipient → `backend.open_url("viber://chat?number=…")` → poll
`backend.observe()` until the chat is confirmed → `click_compose` → `select_all`+`delete` → `paste`
(clipboard, restored after) → `click_send` → OCR-verify the box cleared.

## Porting to another OS

Add `backends/<os>.py` implementing `Backend`, wire it into `get_backend()`, and re-tune that
platform's element locations. The domain logic, tool definitions, and `contacts.json` handling are
already shared and need no changes.

Status:

| Platform | Backend | State |
|----------|---------|-------|
| macOS | `backends/macos.py` (`MacBackend`) | ✅ implemented, mostly background (AX to locate/read/type/press, Vision OCR, posted characters, files pasted; real input with a brief front hand-off for clicks on non-controls, scrolling and named keys; stops while another app is full screen; `macos_selftest.py`) |
| Windows | `backends/windows.py` (`WindowsBackend`) | ✅ implemented, background (PrintWindow + Windows.Media.Ocr, UIA to locate, posted messages for input; `windows_selftest.py`) |
| Linux | — | ❌ not started |

**Windows (background mode) — constraints learned the hard way:**
- **Pick the window titled "Rakuten Viber".** Qt also owns hidden helper windows
  (`...ThemeChangeObserverWindow`, `QTrayIconMessageWindow`) that can be *larger*; never
  `ShowWindow` them — doing so leaves a blank white window on screen.
- **UIA is for locating/reading only.** UIA `SetValue`/`Invoke` make Qt activate Viber and steal
  keyboard focus. Clicks and text are *posted* (`WM_LBUTTONDOWN/UP`, `WM_CHAR`, `WM_KEYDOWN`) to
  the main hwnd at UIA-derived client coords — Qt handles them without activation.
- **Posted `WM_CHAR` drops non-BMP chars** (surrogate pairs, e.g. 😀; `WM_UNICHAR` is ignored
  too) and Enter may send, so those texts fall back to UIA `SetValue` + `_restore_foreground`
  (AttachThreadInput trick; activation arrives asynchronously, so wait for it before restoring).
  `type_into_focus` takes that field from Viber's own tree under the last click (never
  `ControlFromPoint`: with Viber covered that's the user's window).
- **Search-result UIA delegates are whole sections**, not rows — click the OCR'd row position.
- Capture with `PrintWindow(..., PW_RENDERFULLCONTENT)`; it works while Viber is covered.
- **Viber must sit on the main screen.** On a monitor that's switched off or unplugged Qt
  draws nothing and PrintWindow captures black (2026-12-05: every tool failed, restart didn't
  help). `focus()` → `_keep_on_primary` moves a window that's mostly off the main monitor's
  work area back onto it (`_winlogic.placement_on_primary`, centred at `HOME_SIZE`), with
  SWP_NOACTIVATE so the user's foreground app keeps focus.
- **The display must be awake.** With it asleep or the monitor off (2026-12-06, 2026-12-08)
  PrintWindow returns an all-black window and every tool failed — restart_viber can't help.
  At start the server holds a power request (`keep_awake`: SetThreadExecutionState
  ES_CONTINUOUS|SYSTEM|DISPLAY on its own daemon thread; macOS `caffeinate -d -i -w <pid>`),
  setting "Keep the display on" = `VIBER_MCP_KEEP_DISPLAY_ON`. `grab()` checks every frame
  (`_winlogic.blank_capture`): a black one → `wake_display()` (one-shot DISPLAY_REQUIRED + a
  zero-pixel mouse move) + RedrawWindow, re-captured for up to `_WAKE_WAIT` s, then OCRError
  `display_off_message` (says if the PC is locked) instead of an empty OCR.
- **Speed (profiled 2026-10-21 on the live app).** OCR takes the raw BGRA pixels straight into a
  `SoftwareBitmap` (the PNG round trip cost more than recognition; words are identical).
  `observe(region=(l, t, r, b))` crops before OCR — the sidebar is ~5x cheaper, the header band
  ~20x; it's a *hint*, so callers still filter by x/y. UIA is read through
  `_levels()` (one `FindAllBuildCache` per tree level, `_Node`s with cached properties) — never
  go back to per-property `Control` reads in loops. The message/search box located by
  `click_compose`/`click_search` is kept (`_target_node`) so `_value()` polls cost ~1 ms; anything
  that can navigate (`click_at`, `click_result`, `press_key`, `open_url`) drops it. Wheel notches
  are posted `_WHEEL_GAP` apart (5 ms; 30 ms made a 60-notch scroll take 2 s). `open_url`'s
  foreground guard runs in a thread so chat polling starts at once. Prefer `viber_send._poll`
  over fixed sleeps; `number_confirmed` accepts an unsaved number's chat from its "not in your
  contact list" banner instead of the 4 s settle (never from the header: its band overlaps the
  first message's). GC flow (profiled with a test group): `_ocr_px(region_px=...)` reads only
  the side panel / mention zone, `_SB_CACHE` keeps the sidebar edge (no UIA walk per read), the
  picker/rename/info-panel steps poll UIA state instead of sleeping, and the post-Save
  `hold_foreground` runs in a thread. A tick went 3.4 s → 1.7 s, the mention 6.6 s → 3.3 s.
  **Never walk the UIA tree while Qt animates** (a panel sliding in, a page fading): each
  round trip then waits about a frame, so a ~50 ms walk takes >1 s. After a click that opens
  or changes a panel, call `backend.wait_still()` (two identical PrintWindow captures) and
  then walk once; `_levels` also fetches two levels per call (children + cached grandchildren)
  to halve the round trips. A UIA call that doesn't return in 30 s leaves its thread stuck, so
  `_on_uia` abandons that thread, starts a fresh one and raises `OCRError` ("try again"); the
  guarded write (`_uia_write_keeping_focus`) has the same deadline, and the UIA thread never
  stores shared state (`_value` returns the node; the caller keeps it). OCR is abandoned the
  same way after 40 s (`_ocr_lines`). Both are `_Worker`s, one daemon thread each:
  ThreadPoolExecutor's threads are joined at exit, so an abandoned stuck one kept the server
  process alive. `_restore_foreground` only takes the foreground back from a Viber.exe window
  (`_is_viber_window`): an app the user switched to is left be.
  **UIA has no text for the chat list rows, the search result rows or the chat header** (they
  are unnamed `ListViewDelegateLoader`s), so those stay OCR; `_await_results` hands over to the
  open-first-result fallback after two reads with the results header up and no readable row.
  Dialogs ARE in UIA: a `Window` of class `QQuickPopupItem` named by the title ("Pin note?",
  "Couldn't be added") with `NotificationButton` children — `_popup` / `_dismiss_privacy_dialog`
  poll for one instead of OCR-ing four times. GC coordination (`gc_exists`, `_find_message`,
  `_collect_templates_chat`, `client_name_from_chat`) polls too (`_scroll_up_a_screen` waits for
  the topmost message to change after a scroll).
- **Windows OCR drops a token that mixes letters with a thousands comma** (2026-12-08): the
  header "AEROS-WH-(1,250SQM, BATANGAS)" was read as "BATANGAS)" (some as nothing), at every
  scale and inverted, so `search_and_open`, `current_chat` and every `expect_chat` guard failed
  on such GCs. Without the commas the title reads. So `observe(region)` reads a header-sized
  band (`_TWO_PASS_BAND`) twice: again from a copy with the commas and full stops painted out
  (`_winlogic.without_low_marks`: small blobs on the baseline of the glyph to their left), and
  `merge_passes` takes from that read only the lost front of a line or a line the first read
  dropped — what the first read got whole is never replaced. Measured on a windows-latest
  runner with drawn Viber windows (Segoe UI 16-24 px): such titles 0 of 15 → 15 of 15,
  ordinary titles and subtitles unchanged. The band is also read at 2x on wide windows. The
  chat list has the same loss (2026-12-09: the row "ISEA-WH-(2,5.." had no name), so a region
  at most `_TWO_PASS_COLUMN` of the width (the chat list, the search results) is read the same
  two ways, at 2x: drawn lists went from 0 of 8 comma names to all 8 read (bold digits can
  still come back as letters, "500" as "SOO"), ~100 → ~240 ms a read.
  `list_chats` marks a row whose preview names a colleague as the sender `last_from` "staff"
  (`viber_ocr.mark_staff`, names from gc_members.json). The
  repaired title has no commas ("AEROS-WH-(1 250SQM BATANGAS)"): `_title_is` folds punctuation
  away, and `viber_crm.repair_title` puts them back for the CRM.
- The "not in your contact list" banner appears on every unsaved-number chat — not an error.

**Linux:** hardest target — Wayland heavily restricts screen capture and synthetic input; X11
(via `xdotool`/`wmctrl` + Tesseract) is far easier.

## Critical, non-obvious constraints (most bugs here come from violating these)

- **macOS (Viber 29.1, macOS 15) — measured, not assumed:**
  - Qt's accessibility tree IS usable on macOS: every AX element's `AXIdentifier` is the QML object
    path, so `short_class` gives the same classes as Windows UIA (StackView, TextEditItem,
    SendToolbarButton, QQuickTextEdit, TextFieldItem, SideBarContent, …). AX skips role-less
    items, so the tree is flatter: messages are direct children of the StackView (`_messages`
    handles that layout) and popups lose their levels — `nest_popups` rebuilds them from the
    identifier (Popup → `Window`/`QQuickPopupItem`, then ScrollView …), only for popups. Dialogs
    ("Pin note?", "Couldn't be added") are `MainWindow.NotificationBox` with only their
    NotificationButtons in AX (no title text): the virtual window's rect is widened above the
    buttons so `_ocr_px(popup rect)` reads the message.
  - Qt exposes items it isn't drawing (the hidden ChatGPT panel's `TextArea`, pages under a side
    panel); `_walk` keeps only elements that `AXUIElementCopyElementAtPosition` at their visible
    centre returns (self, descendant or ancestor). Popup overlays don't take part in that hit test,
    so code looking for a popup's part must check structure (`_preview` picks the TextArea whose
    overlay has a send button).
  - Work in the background: `AXValue` set on the message/search box (search reacts to it),
    `AXPress` on buttons (Viber rebuilds the send button once text is in — look it up fresh), and
    characters posted with `CGEventPostToPid`. Ignored in the background: posted mouse clicks
    (even with the window-number fields), posted wheel events, posted Escape to the image viewer.
    Those go through `_with_viber_front`: Viber made frontmost via `AXFrontmost`, real HID events,
    then the cursor and the previous front app are restored (~0.6 s) — on every path, and it
    returns only once that app is back (a next hand-off read too early sent its key to the
    user's app). It holds `_handoff`, and it sends nothing unless Viber really is in front (the
    input would land in the user's app); `hold_foreground` only acts while it can take that
    lock, and only when Viber itself took the front (`_keep_viber_behind`).
  - `NSWorkspace.frontmostApplication()` goes stale in this run-loop-less process and the
    system-wide AX focused app is empty for Electron apps: `foreground()` asks the window owners
    (topmost first) for `AXFrontmost`. Window order alone is wrong after a click on the desktop
    (Finder active, Viber's window still on top), so real input needs both (`_viber_in_front`, I19).
  - All synthetic input comes from a HID event source with zeroed modifier flags (a leftover Cmd
    turns "M" into Cmd+M = minimize).
  - Vision misses a lone white digit in the purple unread badge: `badge_boxes` finds the badges by
    colour, `_read_badges` reads them as one line of black-on-white digits and maps each digit by
    its character box; they're added to `observe()` as bare-number observations for `chat_rows`.
    Language correction is off (it rewrites names/numbers and costs ~25%).
  - Coordinates are points relative to the window's top-left (title bar included);
    `screenshot()` is downscaled to points on Retina so viber_ui's pixel offsets hold.
  - The red ✕ hides Viber's window without quitting; `focus()` reopens it with `open -g -b`.
    Viber activates itself on a `viber://` link even with `open -g`, so `open_url` hands the
    front back for 4 s in a thread (like the Windows backend).
  - **Files are pasted, not picked** (`paste_files`): file URLs on the general pasteboard, the
    message box focused through AX, Cmd+V posted to Viber's pid → one preview with all of them,
    fully in the background; the user's clipboard is restored once the preview shows (unless
    they copied something meanwhile: `changeCount`). `focus()` never starts Viber (`open -b`
    would): that's `viber_app`'s, under "Start Viber automatically". The
    "send a file" picker (an `AXSheet`) needed Cmd+Shift+G and Return as real keys, so Viber came
    to the front for every file (a 12-photo listing took over the screen 12 times and timed out).
    Viber's Edit menu has no Paste item, so it's the posted shortcut.
  - **Another app full screen** (2026-11-01, Safari): Viber's window is on another Space —
    `AXWindows` is empty and CG lists it off screen, but `AXMainWindow` still has it.
    `focus()` used to `open -b` it, which switched the user into Viber. Off its Space Viber
    doesn't draw: the in-process capture returns nothing, `screencapture -l` returns an old frame
    (the chat header too, which isn't in AX, so `require_open_chat` could pass on a stale name),
    and the screen hit test returns the other app's menu bar. So `_stop_if_away` raises (`_AWAY`,
    nothing done) from `_window`, `open_url` (Viber activates itself on a link) and
    `_with_viber_front`; `focus()` leaves such a window where it is.
  - **Text-editing keys are posted** (`_EDIT_KEYS`: End/Home/Left/Right/Backspace/Delete into the
    field clicked last, after `_check_focus`), so the GC rename and the picker/mention clean-up
    stay in the background. Other keys still need the hand-off: posted Return/Down didn't open a
    search result (2026-11-01), posted Escape doesn't reach the image viewer.
  - **Don't post mouse events to Viber** (2026-11-01, reproduced): an NSEvent with the window
    number, posted to the pid, reaches Qt but not where it was aimed — a press on the Unread pill
    swiped the *open chat's* row in the list open on its delete (trash) button, wherever the
    real cursor was. A CGEvent with the window-under-pointer fields does nothing; neither moved
    the message box's caret, and posted mouse-moved events don't hover. Search results, chat
    rows and the filter pills have no AX element (the hit test returns the window), and posted
    Return, Down+Return and Tab+Return in a search don't open a result, so those still need the
    real click (`_with_viber_front`).
  - The reaction hearts aren't in the macOS AX tree, so `like_message` can't find them there.
  - **Posted characters go to Viber's keyboard focus, which is often still the message box**:
    AXFocused on another field doesn't always take, and Viber hands focus back to the message
    box when a search closes. `type_into_focus` therefore posts nothing unless the field last
    focused by `click_at`/`click_compose`/`click_search` still has the focus (`_check_focus`,
    `typing_target_ok`); a real click that puts the focus in a text field makes that the field,
    and a field that's gone (no AX role: the page was rebuilt) is refused, for edit keys too. Search text goes in via AXValue on the box itself, and
    `viber_send.type_search_query` checks the message box didn't change (puts it back, raises).
  - With Viber's search already open the hit test can miss the search box; `click_search`
    falls back to the unfiltered tree (`sidebar_search_box`: a TextFieldItem in the sidebar's
    top bar only). `search_and_open` accepts an unconfirmed chat only if the header changed.
- **The send button is found by identity** (`SendToolbarButton`) on both platforms, so side panels
  that shift it don't matter (`panel_shifts_send = False`); `_ensure_panel_closed` only runs for a
  backend that clicks by position.
- **Click the send button; do not press Return.** "Send message on Enter" may be off, in which case
  Return just inserts a newline.
- **`viber://chat?number=` navigation is slow (~seconds), mobile-first, and sometimes doesn't
  navigate at all.** Never assume the chat opened — poll via OCR (`_wait_for_sendable_chat`), and
  confirm it ONLY from the chat pane's header band (`chat_confirmed`: the number under the name,
  the unsaved-number banner, or the title matching the name) — never from the sidebar, the compose
  placeholder or message text, which all belong to whatever chat was open before (that sent
  messages to the wrong person). Without strong proof a chat is accepted after a 4 s settle only
  if its title (`header_title_key`: the title row only, not the "Active"/"Last seen …" line)
  differs from the one captured before `open_url`; when that couldn't be read (OCR error,
  blank), only strong proof counts. It also errors "isn't on Viber"
  for non-users and "cannot add yourself" for the user's own number (My Notes is separate).
- **Every open-chat writer takes `expect_chat`** (`reply`, `paste_into_open_chat`,
  `reply_to_message`, `send_files`, `send_listing` — passed through to each step):
  `viber_send.require_open_chat` reads the header band (`_HEADER_REGION`, ~20x cheaper than a full
  OCR) and raises `SendError` naming the chat that IS open before anything is staged or clicked.
  `chat_confirmed` does the matching (name prefix-tolerant and OCR-folded, or number digits).
  A named contact's header shows "Last seen …", not the number: when a number doesn't match the
  header, it reads down to `_BANNER_REGION` and accepts the unsaved-number banner (`number_confirmed`,
  chat-pane x only).
  Guidelines tell the model to always pass it. On 2026-10-24 a test send with the wrong
  `expect_chat` reached a staff chat because My Notes hadn't actually been opened — the guard was
  right, the caller wasn't; `current_chat` first when unsure.
- **Send verification is UIA-first.** `sent_confirmed(text, before)` compares `own_message_texts()`
  (my `TextEditItem` texts, isolate marks stripped, long texts by first line) before and after the
  send; a new matching message = verified. Only without a UI tree or when no new message is
  seen does it fall back to the OCR check (`_verify_sent`: text seen AND placeholder back). The
  OCR check passes texts under 6 alphanumerics unverified-as-true ("ok"), so short texts still
  can't fail it. Tests that fake the backend must patch BOTH `backends._backend` and
  `viber_send.backend` (viber_send keeps its own module-level reference).
- **Search results are substring-matched and alphabetically sorted**, so the first row is often wrong
  (searching "Ivy" lists "Divya" first). `_find_result_row` scores exact/prefix over substring and
  clicks the matched row's actual OCR position; excludes the search-bar text (y<0.12), section
  headers, phone numbers, and action rows.
- **`MacBackend._onscreen_window` ignores the tiny menu-bar window** (>200px filter) so captures
  aren't blank.
- **OCR interleaves the sidebar and the open conversation.** Use x-position filtering
  (`read_chat_list` keeps x<0.30) or headers to disambiguate; OCR also garbles small/emoji text.

## Environment requirements

- Viber running, signed in, and in a **normal window on the main desktop — not macOS fullscreen**
  (fullscreen puts it on a separate Space, causing window-ID churn and blank captures). Don't resize
  it mid-operation. The same goes for another app being full screen: Viber is then on another
  Space and tools stop with "an app is full screen" until the user leaves it.
- macOS **Accessibility** (AX tree and input) and **Screen Recording** (capture) granted to the
  server's *responsible app*. Claude spawns MCP servers with responsibility disclaimed, so the
  first binary of the command is what macOS asks about: register `~/Applications/Viber MCP.app`
  (`setup_macos.sh`, `macos/launcher.c`, which spawns the server as its child) so the grant is
  "Viber MCP" and not `uv`. **Nothing may write into that bundle after `codesign`** (a write voids
  the ad-hoc signature, macOS no longer matches the app to its grant, and Claude Desktop asked for
  Accessibility on every start): setup_macos.sh writes `Contents/Resources/command` before
  signing and only rebuilds when the launcher, the command or `codesign --verify` say so
  (`tests/test_setup_macos.py`). It signs with `--requirements '=designated => identifier
  "com.alphapremier.viber-mcp"'`: TCC stores the designated requirement with a grant, and the
  default ad-hoc one is the cdhash, so every rebuild was a new app (Screen Recording kept asking
  with the old entry shown on). An app still signed by hash is re-signed once and its stale
  grants cleared with `tccutil reset`. `client.py`/tests run from a terminal or Claude Code's shell use that
  app's grants instead. `MacBackend` calls `AXIsProcessTrustedWithOptions(prompt)` /
  `CGRequestScreenCaptureAccess()` once per run when missing, so the app shows up in Settings. A stuck grant shows error 1002 ("not allowed
  to send keystrokes") despite the toggle being on — fix with
  `tccutil reset Accessibility <bundle-id>` (e.g. `com.googlecode.iterm2`) and relaunch.

## Staff rules, prompts, computer use

- `guidelines.md` is the staff operating rulebook; `server.py` serves it as MCP server
  `instructions`, so every client gets it automatically. Change rules there, not in tool docs.
- MCP prompts (`inbox_triage`, `draft_reply`, `unsend`, `property_details`, `client_gc`) are the
  slash-command workflows.
- Client GCs: `viber_gc_logic.py` (pure: template parsing, client-field whitelist, naming rules,
  tested) + `viber_gc.py` (plan/run) + `viber_ui.create_group_from_chat` / `mention`.
  **GCs are built from the client's 1:1 chat** (staff: "the most reliable route"): the intro
  message is always sent first, then header `AddParticipantsButton` → the side-panel picker (client
  pre-ticked) → tick the staff → `Save` → rename via the info panel's ✎. The old New group screen
  flow (`create_group`, `number_on_viber`) failed with "GC NOT CREATED — name missing" and was
  removed; `find_number_row` / `select_circle_point` / `privacy_blocked_from_dialog` stay (used by
  the picker and the privacy check). Guards: `is_one_to_one_with` (banner/header number, not "N participants" —
  `open_chat`'s viber:// link sometimes doesn't navigate and the client's GC also shows the number
  in its template); "Groups in common" non-empty → EXISTING CLIENT (hard rule: one GC per client; `viber_gc` checks
  it via `viber_ui.existing_group_with` BEFORE the intro, and `create_group_from_chat` again after); picker search text that lands
  in the message box is backspaced. Side-panel ← must be INSIDE the panel (`side_panel_back_point`)
  — the chat pane's own ← next to it jumps to the previous chat.
  The pickers and the mention list aren't in the UIA tree — rows are found by OCR; OCR confuses
  I/l/1 and O/0, so names are compared after folding those (`_norm`, `viber_send._ocr_fold`).
  **Sponsored ad:** while Viber's ad box shows (bottom of the chat list), Qt's UIA tree can loop and
  drop the chat pane → "No chat is open" / "message box was not found" from send_files, reply,
  send_listing. `WindowsBackend.elements()`/`_rect` close the ad (`_winlogic.ad_close_point`), and
  the Viber Plus upsell that pops up after it (`promo_close_point`).
  The picker labels unsaved numbers "Unknown"; their Viber name comes from the 1:1 chat's
  "<Name> +63… is not in your contact list" banner (`viber_gc.client_name_from_chat`). When no
  name can be read (brand-new numbers are "Unknown" in the mention list too), the client is
  mentioned as `@Unknown` — staff expect that: "Hello po, @Unk" → pick the row → "Hello po,
  @Unknown! Please check the listing above po." → DONE. `send_with_mention` refuses (nothing sent,
  flow stops before DONE) when more than one mention-list row is exactly the name (two "Unknown"s).
  Mentions are picked with Down×k + Tab and accepted only if the box holds exactly `@<name>`
  (`mention_inserted` — "Anthony" is inside "Mark Anthony Santos"); then a space closes the list
  before send (sending with it open sent the highlighted, wrong person). Punctuation right after
  the name ("@Unknown!") is typed after that space is backspaced away; if the backspace takes the
  mention with it, it starts over keeping the space. Clicking a sent mention
  opens that person's 1:1 chat (number under the name, or in the banner) — `mention_opens_number`.
  **Runs resume, never repeat** (2026-11-01: a picker tick didn't register, and each rerun sent
  the client the intro again): `create_client_gc` records each finished step (intro, group,
  template, listing, mention) in `DATA_DIR/gc_progress.json` per template and skips them on the
  next run; the intro is also skipped when it's already my message in the 1:1 chat; a GC an
  earlier run made is reopened by name (`_reopen_gc`) instead of counting as an existing client;
  `_RUN_LOCK` refuses a second run while one (e.g. an MCP call that timed out) still runs.
  A client whose privacy settings block group invites gets a "Couldn't be added … due to their
  privacy settings" dialog after Save; the GC exists with the staff only.
  `privacy_blocked_from_dialog` detects it, `_dismiss_privacy_dialog` closes it, and `create_client_gc`
  stops with CLIENT NOT ADDED before posting anything (ask the client to allow group invites).
  Only the client's name and Viber number are required: `infer_fields` reads free-form notes
  (first digit-free line = name, a line naming a type, a line with "sqm"), and
  `fill_from_listing` takes a missing type/size/place from the listing folder ("City, sqm Area"
  + category). `client_message` rebuilds the template format when the note has no labels.
- `viber_ui.py` holds the computer-use primitives (screenshot/click/type/key/scroll/elements)
  and the actions built on them (`list_messages`, `open_image`, `unsend_message`). On Windows,
  messages are `FeedDelegate` elements; text is the child `TextEditItem` edit's value, images
  have a `RemixImageButton` child just under the picture; own messages are right of the chat
  pane's (`StackView`) centre. The context menu, image viewer and dialogs render inside the main
  window. Never click a generic "Delete" *button* — the info panel's "Delete" deletes the chat;
  unsend only uses the context-menu `MenuItem` "Delete".
- `send_files` (viber_ui.py) first asks the backend to `paste_files` (macOS; base returns False);
  otherwise (Windows) it drives Viber's attach flow with window messages only. The
  attach button is the leftmost `IconButton` on the message-box row; the first click on it is
  sometimes swallowed, so it retries. The picker is a `#32770` dialog: fill the filename via
  `WM_SETTEXT` on `ComboBoxEx32 > ComboBox > Edit`, then `WM_COMMAND` `IDOK`. After it closes Windows
  re-activates Viber, so focus is handed back immediately. The preview overlay: the caption `Edit`
  (class `TextArea`); the overlay container is the caption's grandparent; send is a `RoundIconButton`
  child of the overlay; add-more is the `IconButton` child of the overlay just above the caption
  (NOT the overlay's close X `IconButton` at the top right). `dry_run` stops before send. After
  the send, `_settle_and_resend` waits for the feed to stop changing (`_feed_still`: Viber
  animates a progress ring on the bubbles while uploading; nothing of it is in UIA, and the
  delivered ticks show once it's still) instead of a fixed 4 s + 1.5 s/file, which is now only
  the cap; then it presses the not-sent banner's Resend if it shows.
- `viber_drive.py` — Google Drive listings (read-only OAuth desktop flow). Client file
  `google_oauth_client.json` next to `server.py` (git-ignored) or env `VIBER_MCP_GOOGLE_CLIENT`;
  token at `%LOCALAPPDATA%\viber-mcp\google_token.json`; downloads go to
  `%LOCALAPPDATA%\viber-mcp\drive-cache` (fetched in parallel, `DOWNLOAD_THREADS`, each thread
  with its own Drive service — httplib2 isn't thread-safe; written as `.part` then renamed, so a
  file under its final name is whole and is reused without a metadata call; each id once per
  download; reuse and prune share `_CACHE_LOCK`; .docx listing text is read straight from Drive,
  never from this cache) and are kept ~3 days, then pruned by `prune_downloads` (after every download, every send_listing and at server start; a reused cached file counts as fresh)
  (`VIBER_MCP_KEEP_DOWNLOADS_DAYS`; never delete right after sending — that raced Viber's upload and
  left photos "not sent"). `remove_downloads` /
  `clear_downloads`, which never delete outside that folder); root folder name from `VIBER_MCP_LISTINGS_FOLDER`
  (default `APR LISTING`). Layout: root / CATEGORY / `FOR LEASE/RENT` or `FOR SALE` / [group, e.g.
  `LOT` — a comma-less folder with subfolders, `_is_subfolder_group`] / `City, sqm Area`
  folder with ONE doc holding the latest info (new ones are named `*<folder>`) plus JPGs. One doc
  per listing folder is the staff rule: `_listing_doc` refuses a folder with several (never
  picks one), `upload_listing` keeps an existing folder's doc whatever it's named (and notes
  it), `confirm_listing_in_drive` checks for that one doc, and in-place edits need it to be a
  Google Doc (`_editable_doc`). Drive calls use
  `execute(num_retries=RETRIES)` — 500s and dropped connections (WinError 10053) are common;
  creates go through `_create_once` instead (it looks for the file before sending again: a
  blind retry of a create Drive had done made a second folder/doc/photo). Doc
  text is read via `_plain_export`: Drive's text/plain export uses \r\n and two breaks per empty
  paragraph, so without it a get_listing → update_listing_doc round trip doubled every gap. The doc is split at the typed dashed
  line: text above is client-facing, below is INTERNAL (address, owner/agent numbers) and withheld in
  code unless `get_listing(include_internal=True)`. Docs with no dashed line are split by inference
  (`split_listing`: the client part ends with our company contact block, else before the first
  internal-looking line; it refuses if a non-company phone number would be sent).
  `post_new_listing` still requires the line (`strict=True`). `send_listing` is the client way (staff rule 2026-11-13: Drive text + photos, NO website link; also
  what `create_client_gc` posts). `send_listing_link` is only for a client who asks for more options; it sends ONE
  message: "hello po, paki-click … property details …" (typed like Ma'am Jean: lowercase, no "!") + the listing's realty website link
  (`website_ref` = APR- + md5(folder id)[:6], apg-website's drive-sync.php), after checking the page exists
  (`_website_status`; conftest fails a test that reaches the site); a listing the site doesn't
  show falls back to `send_listing`. It backreads the chat first (`viber_ui.backread(until=ref)`)
  and sends nothing if the ref is already in it (result `already_offered`; also nothing if the history
  can't be read; `check_history=False` for a brand-new GC, which `create_client_gc` uses).
  `send_listing` sends the text, then the photos via
  `send_files`, then the folder's videos as a second batch (`include_videos` defaults to True —
  some folders only have a video); never the internal part. Tools: `drive_sign_in`, `find_listings`, `get_listing`,
  `send_listing`, `send_listing_link`, `drive_search`, `drive_download`, `post_new_listing`, `confirm_listing_in_drive`,
  `add_listing_to_drive`, `drive_upload_files`, `update_listing_doc`, `move_listing_to_sold`
  (`sold_target` picks SOLD / SOLD <CATEGORY>; refuses folders already under SOLD — `_property_folders`
  walks SOLD too, as category "SOLD"), `view_listing_photos` (`listing_photos`: downloads through
  the cache, shrinks to 1024 px JPEG with Pillow, EXIF-upright; staff rule: look at the photos and
  know the client's line of business before recommending), and `record_availability` (Deign's
  standing rule: every owner availability answer is recorded). It writes
  `Last availability check (Oct 22, 2026): STATUS. note` as the first line under the separator,
  replacing an earlier check line (`availability_requests`, pure, tested with fake Docs bodies), via
  the **Docs API** (`_docs()`, company account, `drive` scope; docs.googleapis.com was enabled in
  `apg-viber-assistant` on 2026-10-24) with `requiredRevisionId`, so formatting and tabs survive.
  `update_listing_doc` replaces the whole text through the Docs API too, and only at the
  `doc_revision` that `get_listing(include_internal=True)` read (as the upload account: a revision
  id only holds for the account that read it), so an edit made in between is never overwritten.
- **Two Google identities.** Reads use the read-only service account
  (`viber-drive-reader@apg-viber-assistant.iam.gserviceaccount.com`, gcloud project
  `apg-viber-assistant`). Service accounts have 0 bytes of storage (uploads failed with
  `storageQuotaExceeded`), so **writes never use it**: `_writer()` signs in the company account
  (thealphapremiergroup@gmail.com) through the OAuth desktop client `google_oauth_client.json`
  (git-ignored; client "Viber MCP" in that project) with the full `drive` scope (`drive.file` can't
  write into the existing APR LISTING folders); token in `%LOCALAPPDATA%\viber-mcp\google_token_write.json`.
  `drive_sign_in(write=True)` does the one-time browser consent. While the consent screen is in
  "Testing" the refresh token expires after 7 days and the next upload reopens the browser.
  `upload_listing` reuses an existing `*<name>` folder/doc, skips photos already there (same
  md5Checksum, so the prescribed re-run doesn't duplicate them) and numbers new ones after them.
  Cached Drive/Docs services are rebuilt when their sign-in can't be refreshed (`_still_signed_in`). Without the client file, `post_new_listing` falls back to returning the plan for
  the Drive connector. Tests patch `CLIENT_FILE`/`WRITE_TOKEN_FILE` away (conftest autouse) — a
  test once opened the real consent page and hung.
- `post_new_listing` (viber_drive.py) validates everything first (separator, photos,
  category/deal[/subfolder] via `pick_folder`, no existing folder of that name — compared by `listing_key`, which ignores `*`, "Brgy." and
  punctuation; `add_listing_to_drive` reuses such a folder in the same parent by id, under its own
  name, and `confirm_listing_in_drive` falls back to `listing_key`), opens
  `VIBER_MCP_LISTINGS_GC` (default `APR LISTING ONLY`; `is_listings_gc` tolerates OCR junk like a
  trailing "w"), refuses if the listing is already the latest post, posts the text, confirms it is
  on screen (`find_posted_message`, which strips Viber's U+2068/U+2069 isolate marks — `reply`'s
  `verified` gives false negatives on long texts), then photos → dashed separator, then
  `upload_listing(drive_upload)` (parent folder id, folder name, doc title/text with
  `Added to Drive: <date>`, `AlphaPremier_Photo_NN` names) and `confirm_listing_in_drive`. `confirm_listing_in_drive` checks folder/doc/photo count in Drive,
  then quote-replies `Added to Drive [File name:*<name>]`. A failure after the first GC send returns
  `STOP` with what's done instead of raising — never re-run it.
- Test any tool with `uv run client.py call <tool> '<json>'`; element ids from `list_elements`
  only live within one server process (each `client.py` call starts a new one).
