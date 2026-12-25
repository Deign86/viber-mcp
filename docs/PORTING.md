# Porting to another OS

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
- **A black PrintWindow capture is Viber's disappearing-messages feature** (it blocks screen
  capture while it is on in the open chat), not the display or the monitor. The "keep the
  display on / wake it / move the window to the main screen" changes (#73, #74) were reverted
  on 2026-12-09: they brought Viber's window to the front. Nothing may move, redraw or
  activate the window to get a capture.
- The "not in your contact list" banner appears on every unsaved-number chat — not an error.

**Linux:** hardest target — Wayland heavily restricts screen capture and synthetic input; X11
(via `xdotool`/`wmctrl` + Tesseract) is far easier.
