"""macOS backend: Accessibility (locate, read, set text, press buttons), Quartz (capture, input),
Apple Vision (OCR).

Like the Windows backend it runs in the background where macOS allows it:

| Step | How | Your Mac |
|------|-----|----------|
| See | In-process window capture (CGWindowListCreateImage) + Vision OCR | Works while Viber is covered (not minimized/closed). |
| Find controls | Qt's accessibility tree via AX; each AXIdentifier is the QML object path, so the classes match the Windows UIA ones (StackView, FeedDelegate, SendToolbarButton, …). | No pixel offsets. |
| Type / send | AXValue on the message/search box, AXPress on buttons. | Cursor, keyboard and front app untouched. |
| Typing | Characters and text-editing keys (End, Backspace, …) posted to Viber's process (CGEventPostToPid). | Untouched. |
| Files | Pasted: file URLs on the clipboard, Cmd+V posted to Viber's process. | Clipboard put back. |
| Clicks with no AX element under them (chat rows, search results, right-click menus), scrolling and other named keys (Escape, Up/Down, Enter, Tab) | Real HID events: Viber is brought to the front, then the user's front app and cursor are put back. | Brief hand-off. |

Measured on Viber 29.1 (macOS 15): posted mouse/scroll events are ignored by a background Qt
window, and posted Escape doesn't reach the image viewer, while posted characters do land in the
focused field; AXPress/AXValue work without activating Viber.
Qt also exposes items it isn't drawing (the hidden ChatGPT panel, pages under a side panel), so
`elements()` keeps only those that hit-testing at their visible centre returns.
"""

from __future__ import annotations

import hashlib
import os
import re
import signal
import subprocess
import tempfile
import threading
import time
from collections import deque

import AppKit  # type: ignore
import ApplicationServices  # type: ignore
import Quartz  # type: ignore
import Vision  # type: ignore
from ApplicationServices import (  # type: ignore
    AXIsProcessTrusted,
    AXIsProcessTrustedWithOptions,
    AXUIElementCopyActionNames,
    AXUIElementCopyAttributeValue,
    AXUIElementCopyElementAtPosition,
    AXUIElementCopyMultipleAttributeValues,
    AXUIElementCreateApplication,
    AXUIElementPerformAction,
    AXUIElementSetAttributeValue,
    AXValueGetType,
    AXValueGetTypeID,
    AXValueGetValue,
    kAXValueAXErrorType,
    kAXValueCGPointType,
    kAXValueCGSizeType,
)
from AppKit import NSPasteboard, NSPasteboardItem, NSRunningApplication, NSWorkspace  # type: ignore
from CoreFoundation import CFEqual, CFGetTypeID, CFHash  # type: ignore
from Foundation import NSURL, NSData, NSMakeRange  # type: ignore
from PIL import Image

from . import _maclogic as ml
from . import _winlogic as wl  # pure element helpers (Remix / Viber Plus pop-ups) are shared
from .base import Backend, OCRError

_BUNDLE_ID = "com.viber.osx"
_APP_FOLDERS = ("/Applications/Viber.app", "~/Applications/Viber.app")
_set_messaging_timeout = getattr(ApplicationServices, "AXUIElementSetMessagingTimeout", None)
_AX_CANNOT_COMPLETE = -25204  # kAXErrorCannotComplete: the app didn't answer in time
_RESPONDING_TIMEOUT = 3.0     # s an AX request may take before Viber counts as not responding
_LAUNCH_TIMEOUT = 15.0        # s for Launch Services to report a launch
_ATTRS = ["AXRole", "AXIdentifier", "AXTitle", "AXDescription", "AXValue", "AXPosition",
          "AXSize", "AXChildren"]
_MAX_NODES = 4000
_CAPTURE_TIMEOUT = 3.0  # an in-process window capture normally takes ~0.3 s
_KEY_V = 9  # key code; Cmd+V pastes files into the message box
# Keys a text field takes when posted to Viber's process (measured 2026-11-01: End, Home, Left,
# Backspace and Delete edited the message box with Viber behind another app). Return didn't
# open a search result that way, and posted Escape doesn't reach the image viewer, so other
# keys still go through the front hand-off.
_EDIT_KEYS = frozenset({"end", "home", "left", "right", "backspace", "delete"})
# Measured 2026-11-01 with Safari full screen: Viber's window on another Space isn't drawn, so a
# capture shows an old frame (the chat header too, which isn't in AX), and the screen hit test
# finds the other app. Bringing Viber forward switches the user out of full screen. So: stop.
_AWAY = ("Viber's window is on another Space (an app is full screen), where Viber doesn't draw "
         "it, so it can't be read or used safely, and bringing it forward would switch the user "
         "out of full screen. Nothing was done. Ask them to leave full screen (or switch to "
         "Viber's desktop), then try again.")


def _get(el, attr):
    err, value = AXUIElementCopyAttributeValue(el, attr, None)
    return value if err == 0 else None


def _is_error(value) -> bool:
    return (value is not None and CFGetTypeID(value) == AXValueGetTypeID()
            and AXValueGetType(value) == kAXValueAXErrorType)


def _frame(pos, size):
    if pos is None or size is None or _is_error(pos) or _is_error(size):
        return None
    _, pt = AXValueGetValue(pos, kAXValueCGPointType, None)
    _, sz = AXValueGetValue(size, kAXValueCGSizeType, None)
    return (pt.x, pt.y, sz.width, sz.height)


def _app_frontmost(pid: int) -> bool:
    """The app's own AXFrontmost; a short timeout so a hung app can't stall a hand-off."""
    app = AXUIElementCreateApplication(pid)
    if _set_messaging_timeout is not None:
        try:
            _set_messaging_timeout(app, 0.5)
        except Exception:
            pass
    return _get(app, "AXFrontmost") is True


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _wait_gone(pid: int, timeout: float) -> bool:
    """Wait up to `timeout` s for `pid` to exit; True once it has."""
    end = time.time() + timeout
    while _alive(pid):
        if time.time() >= end:
            return False
        time.sleep(0.1)
    return True


def _actions(el) -> list[str]:
    err, names = AXUIElementCopyActionNames(el, None)
    return list(names or []) if err == 0 else []


class MacBackend(Backend):
    name = "macos"
    _app_path: str | None = None  # Viber.app as last seen running (to start it again)
    input_confirmed = True     # text goes in through AXValue and is read back
    panel_shifts_send = False  # the send button is found by identity, not position
    avoid_spare_escape = True  # clearing the search box closes the search by itself here

    def __init__(self) -> None:
        # A real HID event source so Qt accepts our synthetic events.
        self._src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateHIDSystemState)
        self._pid: int | None = None
        self._target = ml.is_compose   # field type_text/delete/_value act on
        self._target_el = None         # its AX element, kept between calls
        self._focus_el = None          # text field the last click_at focused
        self._staged: str | None = None
        self._trusted = False
        self._asked_ax = self._asked_screen = False
        self._cg_hangs = False         # CGWindowListCreateImage never returned: screencapture
        self._sb_cache: tuple = (None, 0)
        self._handoff = threading.Lock()  # held while real input needs Viber in front

    # --- app / process ---------------------------------------------------------------
    def _viber_pid(self) -> int | None:
        """This user's Viber (not another signed-in user's, under fast user switching)."""
        out = subprocess.run(["pgrep", "-x", "-U", str(os.getuid()), "Viber"],
                             capture_output=True, text=True)
        pids = [int(p) for p in out.stdout.split()]
        self._pid = pids[0] if pids else None
        if self._pid is not None and self._app_path is None:
            app = NSRunningApplication.runningApplicationWithProcessIdentifier_(self._pid)
            url = app.bundleURL() if app is not None else None
            self._app_path = str(url.path()) if url is not None else None
        return self._pid

    def app_running(self) -> bool:
        return self._viber_pid() is not None

    # --- starting / quitting Viber (viber_app) ----------------------------------------
    # The macOS counterparts of the Windows backend's: Launch Services for where Viber.app is
    # (Windows: the viber:// handler in the registry), NSWorkspace to launch it as the user's
    # own app (Windows: a detached process out of the server's job), NSRunningApplication's
    # terminate for a polite quit (Windows: WM_CLOSE), an AX request that times out for
    # "not responding" (Windows: IsHungAppWindow).
    def _ls_app_path(self) -> str | None:
        """Where Launch Services has Viber.app (it follows the app through updates and moves)."""
        url = NSWorkspace.sharedWorkspace().URLForApplicationWithBundleIdentifier_(_BUNDLE_ID)
        return str(url.path()) if url is not None else None

    def _viber_app_path(self) -> str:
        """Viber.app: Launch Services' record, else where the running Viber was seen, else the
        usual install folders. Only a bundle whose executable is there counts."""
        candidates = [self._ls_app_path(), self._app_path,
                      *(os.path.expanduser(p) for p in _APP_FOLDERS)]
        for path in candidates:
            if path and ml.app_executable(path):
                return path
        raise OCRError("Viber.app wasn't found (Launch Services doesn't know it and it isn't in "
                       "/Applications). Is Viber Desktop installed? Open it by hand once.")

    def launch_app(self) -> None:
        """Start Viber.app through Launch Services as the user's own app (launchd's child, so it
        outlives this server), without activating it; `open -g` if that API fails. Viber may
        come forward anyway, so the user's front app gets the front back while it starts."""
        path = self._viber_app_path()
        prev = self.foreground()
        error = self._open_app(path)
        if error is not None:
            done = subprocess.run(["open", "-g", path], capture_output=True, text=True)
            if done.returncode != 0:
                raise OCRError(f"Viber couldn't be started: {error}; "
                               f"{done.stderr.strip() or 'open failed'}")
        self._pid = None
        self._target_el = self._focus_el = None
        if prev:
            threading.Thread(target=self._keep_viber_behind, args=(prev, 20.0),
                             name="viber-fg-guard", daemon=True).start()

    def _open_app(self, path: str) -> str | None:
        """NSWorkspace.openApplicationAtURL with activates=NO; None once it has started the app,
        else why not. Its completion handler runs on a dispatch queue, so this process needs no
        run loop for it."""
        config_class = getattr(AppKit, "NSWorkspaceOpenConfiguration", None)
        if config_class is None:
            return "NSWorkspaceOpenConfiguration isn't available (macOS before 10.15)"
        config = config_class.configuration()
        config.setActivates_(False)
        config.setAddsToRecentItems_(False)
        config.setPromptsUserIfNeeded_(False)
        done, result = threading.Event(), {}

        def finished(app, error):
            result["error"] = error
            done.set()
        NSWorkspace.sharedWorkspace().openApplicationAtURL_configuration_completionHandler_(
            NSURL.fileURLWithPath_(path), config, finished)
        if not done.wait(_LAUNCH_TIMEOUT):
            return "Launch Services didn't answer"
        error = result.get("error")
        return None if error is None else str(error.localizedDescription())

    def _live_pid(self) -> int | None:
        """This user's Viber now: the remembered pid while it lives, else looked up again."""
        return self._pid if self._pid is not None and _alive(self._pid) else self._viber_pid()

    def _keep_viber_behind(self, prev: int, seconds: float, interval: float = 0.2) -> None:
        """For `seconds`, whenever Viber is the front app, give the front back to `prev` (a
        pid). Other apps the user switches to are left be."""
        if not prev:
            return
        end = time.time() + seconds
        while time.time() < end:
            pid = self._live_pid()
            if pid and pid != prev and self.foreground() == pid \
                    and self._handoff.acquire(blocking=False):  # never mid-click
                try:
                    AXUIElementSetAttributeValue(AXUIElementCreateApplication(prev), "AXFrontmost", True)
                finally:
                    self._handoff.release()
            time.sleep(interval)

    def _processes(self) -> list[tuple[int, int, str]]:
        """(pid, uid, executable path) of every process; `ps` gives macOS paths whole."""
        out = subprocess.run(["ps", "-Axo", "pid=,uid=,comm="], capture_output=True, text=True,
                             env={**os.environ, "LC_ALL": "C"}).stdout
        return ml.parse_ps(out)

    def quit_app(self, timeout: float) -> bool:
        """Ask Viber to quit as the Dock's Quit does (NSRunningApplication.terminate: Viber
        gets to close properly; no Automation permission needed), force it once `timeout`
        seconds pass, then end any of its helper processes (QtWebEngineProcess, crash reporter)
        still running from its bundle. Only this user's Viber."""
        pid = self._viber_pid()
        if pid is None:
            return False
        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        bundle = (str(app.bundleURL().path()) if app is not None and app.bundleURL() is not None
                  else self._app_path)
        helpers = ml.bundle_processes(self._processes(), bundle, os.getuid(), skip=pid)
        if app is not None:
            app.terminate()
        else:
            os.kill(pid, signal.SIGTERM)
        forced = not _wait_gone(pid, timeout)
        if forced:
            if app is not None:
                app.forceTerminate()
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
            _wait_gone(pid, 5.0)
        for helper in helpers:
            if _wait_gone(helper, 2.0 if forced else 0.5):
                continue
            try:
                os.kill(helper, signal.SIGKILL)
            except OSError:
                pass
        self._pid = None
        self._target_el = self._focus_el = None
        return forced

    def app_responding(self) -> bool:
        """False while Viber doesn't answer an accessibility request within
        _RESPONDING_TIMEOUT s (kAXErrorCannotComplete): the spinning beach ball. True when that
        can't be asked (not running, no Accessibility access)."""
        pid = self._live_pid()
        if pid is None or not AXIsProcessTrusted():
            return True
        app = AXUIElementCreateApplication(pid)
        if _set_messaging_timeout is not None:
            _set_messaging_timeout(app, _RESPONDING_TIMEOUT)
        err, _ = AXUIElementCopyAttributeValue(app, "AXRole", None)
        return err != _AX_CANNOT_COMPLETE

    def updater_running(self) -> str | None:
        """An update in progress: Viber.app's executable gone while Launch Services still has
        the bundle (an installer or the App Store swapping it), or an updater running, from
        inside Viber.app (Sparkle's Autoupdate) or named like one."""
        path = self._ls_app_path()
        if path and os.path.isdir(path) and not ml.app_executable(path):
            return f"{os.path.basename(path)} (being replaced)"
        return ml.updater_process(self._processes())

    def debug_info(self) -> dict:
        """For macos_selftest.py (the counterpart of WindowsBackend.debug_info): the window,
        and whether the search box, message box and send button are in the AX tree."""
        window = self._window()
        bounds = window["kCGWindowBounds"]
        found = self.elements()
        return {"window": int(window["kCGWindowNumber"]),
                "title": str(window.get("kCGWindowName") or window.get("kCGWindowOwnerName") or ""),
                "rect": tuple(int(float(bounds[k])) for k in ("X", "Y", "Width", "Height")),
                "ax": {"search_box": any(ml.is_search(e) for e in found),
                       "compose_box": any(ml.is_compose(e) for e in found),
                       "send_button": any(ml.is_send(e) for e in found)}}

    def access(self, ask: bool = False) -> dict[str, bool]:
        """Accessibility (find, read, type, press) and Screen Recording (see the window). With
        ask=True, macOS's prompt for each missing one, which also lists the app in Settings."""
        accessibility = bool(AXIsProcessTrusted())
        if accessibility:
            self._trusted = True
        elif ask and not self._asked_ax:
            self._asked_ax = True
            AXIsProcessTrustedWithOptions({"AXTrustedCheckOptionPrompt": True})
        preflight = getattr(Quartz, "CGPreflightScreenCaptureAccess", None)
        screen = True if preflight is None else bool(preflight())
        if not screen and ask and not self._asked_screen:
            self._asked_screen = True
            Quartz.CGRequestScreenCaptureAccess()
        return {"accessibility": accessibility, "screen_recording": screen}

    def _app(self):
        # Asked every time (it's cheap): a grant revoked mid-run used to stay "trusted", and every
        # AX read then failed as "not found (is a chat open?)".
        self._trusted = bool(AXIsProcessTrusted())
        if not self._trusted:
            if not self._asked_ax:  # once per run: shows macOS's prompt and lists the app
                self._asked_ax = True
                AXIsProcessTrustedWithOptions({"AXTrustedCheckOptionPrompt": True})
            raise OCRError(
                "macOS hasn't allowed the Viber server to control Viber. In System Settings → "
                "Privacy & Security → Accessibility, turn on \"Viber MCP\" (or the app that "
                "started the server: uv, your terminal), then restart Claude.")
        pid = self._live_pid()
        if pid is None:
            raise OCRError("Viber is not running. Start it with start_viber (or launch it and "
                           "sign in).")
        return AXUIElementCreateApplication(pid)

    def _onscreen_window(self) -> dict | None:
        options = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
        windows = Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or []
        # Owner is "Rakuten Viber"; skip the menu-bar/status windows (>200px filter).
        viber = [
            w for w in windows
            if "viber" in (w.get("kCGWindowOwnerName") or "").lower()
            and w.get("kCGWindowNumber")
            and float(w.get("kCGWindowBounds", {}).get("Width", 0)) > 200
            and float(w.get("kCGWindowBounds", {}).get("Height", 0)) > 200
        ]
        if not viber:
            return None
        return max(viber, key=lambda w: (
            float(w["kCGWindowBounds"]["Width"]) * float(w["kCGWindowBounds"]["Height"])))

    def _offspace_window(self) -> dict | None:
        """Viber's main window while it's open on another Space (another app full screen, or
        another desktop): AX still has it as the main window, not minimized, though AXWindows
        is empty and CG lists it off screen. None when it's minimized, hidden or closed."""
        try:
            app = self._app()
        except OCRError:
            return None
        win = _get(app, "AXMainWindow")
        if win is None or _get(app, "AXHidden") or _get(win, "AXMinimized"):
            return None
        frame = _frame(_get(win, "AXPosition"), _get(win, "AXSize"))
        if not frame:
            return None
        windows = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionAll, Quartz.kCGNullWindowID)
        return ml.window_with_frame(list(windows or []), frame)

    def _stop_if_away(self) -> None:
        """Raise (nothing done) while Viber's window is open on another Space."""
        if self._onscreen_window() is None and self._offspace_window() is not None:
            raise OCRError(_AWAY)

    def focus(self) -> None:
        """Make sure Viber's window is on screen (un-minimize, or reopen it after the red ✕
        closed it) without bringing it to the front when it already is. A window open on another
        Space is left there: reopening it switched the user out of their full-screen app."""
        if self._onscreen_window() is not None or self._offspace_window() is not None:
            return
        if self._viber_pid() is None:
            # `open -b` below would start it: that's viber_app's job, under the "Start Viber
            # automatically" setting and its wait for an update to finish.
            raise OCRError("Viber is not running. Start it with start_viber.")
        try:
            win = _get(self._app(), "AXMainWindow")
            if win is not None and _get(win, "AXMinimized"):
                AXUIElementSetAttributeValue(win, "AXMinimized", False)
        except OCRError:
            pass
        for args in (["open", "-g", "-b", _BUNDLE_ID], ["open", "-b", _BUNDLE_ID]):
            subprocess.run(args, check=False)
            for _ in range(15):
                time.sleep(0.1)
                if self._onscreen_window() is not None:
                    return

    def open_url(self, url: str) -> None:
        """Hand a viber:// link to Viber. Viber activates itself to handle it even with `open -g`,
        so the user's front app is handed back for a few seconds (in a thread: chat polling
        starts at once), as the Windows backend does."""
        self._target_el = None  # opening a chat rebuilds the page
        self._stop_if_away()  # Viber's activation would switch Spaces
        prev = self.foreground()
        subprocess.run(["open", "-g", url], check=True)
        if prev and prev != self._live_pid():
            threading.Thread(target=self.hold_foreground, args=(prev, 4.0), daemon=True).start()

    # --- display power -----------------------------------------------------------------
    def keep_awake(self) -> bool:
        """Keep the display and the Mac awake while the server runs: `caffeinate -d -i -w <our
        pid>` (it ends with this process). Every window captures black while the display sleeps
        (Windows twin: SetThreadExecutionState)."""
        proc = getattr(self, "_caffeinate", None)
        if proc is not None and proc.poll() is None:
            return True
        try:
            self._caffeinate = subprocess.Popen(
                ["caffeinate", "-d", "-i", "-w", str(os.getpid())], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            self._caffeinate = None
            return False
        return True

    def wake_display(self) -> None:
        """Turn a sleeping display back on (`caffeinate -u` declares the user active)."""
        try:
            subprocess.run(["caffeinate", "-u", "-t", "2"], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass

    # --- window geometry -------------------------------------------------------------
    def _window(self) -> dict:
        window = self._onscreen_window()
        if window is None:
            self._stop_if_away()
            self.focus()
            window = self._onscreen_window()
        if window is None:
            raise OCRError(
                "No visible Viber window found. Make sure Viber is running and signed in, in a "
                "normal window (not macOS fullscreen); start_viber starts it.")
        return window

    def _bounds(self) -> dict:
        return self._window()["kCGWindowBounds"]

    def _wframe(self) -> tuple[float, float, float, float]:
        b = self._bounds()
        return float(b["X"]), float(b["Y"]), float(b["Width"]), float(b["Height"])

    # --- perception ------------------------------------------------------------------
    def _cgimage(self):
        """The window as a CGImage at full resolution (2x on Retina), in-process (~0.3 s);
        `screencapture -l` (twice as slow) if that API is unavailable."""
        window_id = int(self._window()["kCGWindowNumber"])
        session = Quartz.CGSessionCopyCurrentDictionary() or {}
        if not session.get("CGSSessionScreenIsLocked") and Quartz.CGDisplayIsAsleep(Quartz.CGMainDisplayID()):
            self.wake_display()  # asleep but not locked: declare the user active, then look again
            time.sleep(1.0)
        if session.get("CGSSessionScreenIsLocked") or Quartz.CGDisplayIsAsleep(Quartz.CGMainDisplayID()):
            # Every window captures black while the Mac is locked or its display sleeps.
            raise OCRError("The Mac's screen is locked or asleep, so Viber can't be read. Unlock "
                           "it (and keep it awake) and try again.")
        preflight = getattr(Quartz, "CGPreflightScreenCaptureAccess", None)
        if preflight is not None and not preflight():
            if not self._asked_screen:  # once per run: shows macOS's prompt and lists the app
                self._asked_screen = True
                Quartz.CGRequestScreenCaptureAccess()
            raise OCRError(
                "macOS hasn't allowed the Viber server to see Viber's window. In System Settings → "
                "Privacy & Security → Screen Recording, turn on \"Viber MCP\" (or the app that "
                "started the server), then restart Claude.")
        create = getattr(Quartz, "CGWindowListCreateImage", None)
        if create is not None and not self._cg_hangs:
            done, img = ml.call_with_timeout(
                lambda: create(Quartz.CGRectNull, Quartz.kCGWindowListOptionIncludingWindow,
                               window_id, Quartz.kCGWindowImageBoundsIgnoreFraming),
                _CAPTURE_TIMEOUT)
            if not done:
                # Measured 2026-10-28: started from Claude Code's shell (client.py), the call
                # waits forever inside ScreenCaptureKit although access is granted, while
                # `screencapture -l` works. Use that for the rest of the run (each hung call
                # keeps a thread).
                self._cg_hangs = True
            # While the window is being re-shown the image can come back without pixel data.
            elif img is not None and Quartz.CGImageGetWidth(img) > 1 \
                    and Quartz.CGImageGetDataProvider(img) is not None:
                return img
        with tempfile.NamedTemporaryFile(suffix=".png", delete=True) as tmp:
            # -x no sound, -o omit shadow, -l capture the window by id (works while covered).
            proc = subprocess.run(
                ["screencapture", "-x", "-o", "-l", str(window_id), tmp.name],
                capture_output=True, text=True, timeout=15)
            # From the bytes, not the URL: the image decodes lazily, after the temp file is gone,
            # and then came back all black (2026-10-28).
            data = NSData.dataWithContentsOfFile_(tmp.name)
            src = Quartz.CGImageSourceCreateWithData(data, None) if data is not None else None
            img = Quartz.CGImageSourceCreateImageAtIndex(src, 0, None) if src is not None else None
        if proc.returncode != 0 or img is None:
            raise OCRError(
                "Failed to capture the Viber window. Grant Screen Recording permission to the "
                f"app running the server in System Settings. Detail: {proc.stderr.strip()}")
        # The PNG decodes as RGBA; everything here reads BGRA (purple came out red, so the
        # unread badges weren't found).
        return self._bgra(img)

    @staticmethod
    def _bgra(img):
        """`img` redrawn as a BGRA (premultiplied-first, 32-bit little-endian) bitmap."""
        w, h = Quartz.CGImageGetWidth(img), Quartz.CGImageGetHeight(img)
        ctx = Quartz.CGBitmapContextCreate(
            None, w, h, 8, w * 4, Quartz.CGColorSpaceCreateDeviceRGB(),
            Quartz.kCGImageAlphaPremultipliedFirst | Quartz.kCGBitmapByteOrder32Little)
        Quartz.CGContextDrawImage(ctx, Quartz.CGRectMake(0, 0, w, h), img)
        return Quartz.CGBitmapContextCreateImage(ctx)

    @staticmethod
    def _pixels(img, whole_window: bool = False) -> tuple[bytes, int]:
        """(BGRA bytes, bytes per row) of a CGImage. A capture taken while the window is being
        re-shown can't hand its data over directly, so such an image is redrawn first."""
        provider = Quartz.CGImageGetDataProvider(img)
        data = Quartz.CGDataProviderCopyData(provider) if provider is not None else None
        if data is not None:
            return bytes(data), Quartz.CGImageGetBytesPerRow(img)
        redrawn = MacBackend._bgra(img)
        data =Quartz.CGDataProviderCopyData(Quartz.CGImageGetDataProvider(redrawn))
        if data is None:
            raise OCRError("Couldn't read the Viber window's pixels; try again.")
        if whole_window and not bytes(data).strip(b"\0"):
            # A whole window that's all black: it's mid-redraw, or macOS withholds the pixels
            # from this process (Screen Recording not in effect for the app that started it).
            # (A crop can legitimately be black: the empty strip of a dark-mode chat list.)
            raise OCRError("Viber's window came back blank. Try again; if it keeps happening, "
                           "re-allow Screen Recording for the app running the server and restart it.")
        return bytes(data), Quartz.CGImageGetBytesPerRow(redrawn)

    def _pil(self, img, whole_window: bool = False) -> Image.Image:
        data, row = self._pixels(img, whole_window)
        w, h = Quartz.CGImageGetWidth(img), Quartz.CGImageGetHeight(img)
        return Image.frombuffer("RGBA", (w, h), data, "raw", "BGRA", row, 1).convert("RGB")

    def grab(self) -> Image.Image:
        """The window at full resolution (2x on Retina)."""
        return self._pil(self._cgimage(), whole_window=True)

    def window_size(self) -> tuple[int, int]:
        """Window (width, height) in points without capturing pixels."""
        _, _, w, h = self._wframe()
        return round(w), round(h)

    def screenshot(self):
        """The Viber window as a PIL image in points (1 px = 1 pt, also on Retina), the
        coordinate space of elements() and click_at — viber_ui's pixel offsets assume it."""
        img = self.grab()
        w, h = self.window_size()
        if img.width != w:
            img = img.resize((w, h))
        return img

    def observe(self, region=None) -> list[dict]:
        img = full = self._cgimage()
        full_w, full_h = Quartz.CGImageGetWidth(img), Quartz.CGImageGetHeight(img)
        box = wl.region_box(region, full_w, full_h)
        if box is not None:  # OCR cost scales with the area: the header band is ~1/10 of a read
            l, t, r, b = box
            img = Quartz.CGImageCreateWithImageInRect(img, Quartz.CGRectMake(l, t, r - l, b - t))
        obs = self._ocr(img)
        if box is not None:  # normalized over the crop -> over the whole window
            obs = wl.offset_observations(obs, box, full_w, full_h)
        if region is None or region[0] < 0.2:  # the chat list is in view: add its unread badges
            obs += self._badges(full, obs, region)
        obs.sort(key=lambda o: (o["y"], o["x"]))
        return obs

    def _sidebar_right(self, width_px: int) -> int:
        """Chat list's right edge in capture pixels (where the chat pane starts). Fixed while
        the window keeps its size, so the tree walk is cached."""
        key = (width_px, self._wframe()[2:])
        if self._sb_cache[0] != key:
            pane, _ = self._find(lambda e: e["class"] in ("SplitView", "StackView"), "", required=False)
            if pane is None:
                return int(width_px * 0.28)
            self._sb_cache = (key, int(pane["rect"][0] * width_px / self._wframe()[2]))
        return self._sb_cache[1]

    def _badges(self, cgimage, obs: list[dict], region) -> list[dict]:
        """The chat list's unread badges as observations (Vision drops a lone white digit in a
        purple circle): found by colour, turned into black digits on white, read in one strip."""
        full_w, full_h = Quartz.CGImageGetWidth(cgimage), Quartz.CGImageGetHeight(cgimage)
        right = self._sidebar_right(full_w)
        top = int(full_h * (region[1] if region else 0))
        bottom = int(full_h * (region[3] if region else 1))
        x0 = int(right * 0.6)
        crop = Quartz.CGImageCreateWithImageInRect(cgimage, Quartz.CGRectMake(x0, top, right - x0, bottom - top))
        if crop is None:
            return []
        col = self._pil(crop)
        boxes = ml.badge_boxes(col)
        if not boxes:
            return []
        digits = ["" for _ in boxes]
        # Vision is deterministic per image but picky about lone digits: a setting that reads
        # them all on one screen can drop one on another, so try a few until each badge is read.
        for scale, gap in ((2, 16), (3, 14), (2, 10)):
            if all(digits):
                break
            for i, text in enumerate(self._read_badges(col, boxes, scale, gap)):
                digits[i] = digits[i] or text
        out = []
        for (l, t, r, b), text in zip(boxes, digits):
            if not text:
                continue
            nx, ny = (x0 + l) / full_w, (top + t) / full_h
            if any(o["text"].strip() == text and abs(o["y"] - ny) < 0.02 and abs(o["x"] - nx) < 0.05
                   for o in obs):
                continue  # Vision read this one already
            out.append({"text": text, "x": nx, "y": ny, "w": (r - l) / full_w, "h": (b - t) / full_h})
        return out

    def _read_badges(self, col: Image.Image, boxes, scale: int, gap: int) -> list[str]:
        """Badges laid out like one line of text (white digits on purple -> black on white),
        read in one pass; each digit run goes to the badge under its character box."""
        tiles = [col.crop(box).convert("L").point(lambda v: 0 if v > 160 else 255) for box in boxes]
        tiles = [t.resize((t.width * scale, t.height * scale), Image.LANCZOS) for t in tiles]
        strip = Image.new("L", (sum(t.width + gap for t in tiles) + gap, max(t.height for t in tiles) + 20), 255)
        spans, x = [], gap
        for t in tiles:
            strip.paste(t, (x, 10))
            spans.append((x, x + t.width))
            x += t.width + gap
        found = ["" for _ in boxes]

        def _completion(request, error):
            for o in request.results() or []:
                cand = o.topCandidates_(1)[0]
                text = cand.string()
                for m in re.finditer(r"\d+", text):
                    rect, _ = cand.boundingBoxForRange_error_(NSMakeRange(m.start(), m.end() - m.start()), None)
                    if rect is None:
                        continue
                    bb = rect.boundingBox()
                    cx = (bb.origin.x + bb.size.width / 2) * strip.width
                    for i, (a, c) in enumerate(spans):
                        if a - gap / 2 <= cx <= c + gap / 2:
                            found[i] = m.group()

        request = Vision.VNRecognizeTextRequest.alloc().initWithCompletionHandler_(_completion)
        request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        request.setUsesLanguageCorrection_(False)
        handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(
            self._cg_from_pil(strip.convert("RGB")), None)
        handler.performRequests_error_([request], None)
        return found

    @staticmethod
    def _cg_from_pil(img: Image.Image):
        data = img.convert("RGBA").tobytes("raw", "RGBA")
        provider = Quartz.CGDataProviderCreateWithData(None, data, len(data), None)
        return Quartz.CGImageCreate(img.width, img.height, 8, 32, img.width * 4,
                                    Quartz.CGColorSpaceCreateDeviceRGB(),
                                    Quartz.kCGImageAlphaPremultipliedLast, provider, None, False,
                                    Quartz.kCGRenderingIntentDefault)

    def _ocr(self, cgimage) -> list[dict]:
        handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(cgimage, None)
        results: list[dict] = []

        def _completion(request, error):
            for obs in request.results() or []:
                top = obs.topCandidates_(1)
                if not top:
                    continue
                box = obs.boundingBox()  # origin bottom-left
                results.append({
                    "text": top[0].string(),
                    "x": box.origin.x,
                    "y": 1.0 - (box.origin.y + box.size.height),  # flip to top-down
                    "w": box.size.width,
                    "h": box.size.height,
                })

        request = Vision.VNRecognizeTextRequest.alloc().initWithCompletionHandler_(_completion)
        request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        # No language correction: it rewrites names and numbers, and costs ~25% of the time.
        request.setUsesLanguageCorrection_(False)
        success, error = handler.performRequests_error_([request], None)
        if not success:
            raise OCRError(f"Vision OCR failed: {error}")
        return results

    def wait_still(self, timeout: float = 2.0, interval: float = 0.06) -> float:
        """Block until two captures are identical (a panel finished sliding), or `timeout`."""
        start, last = time.monotonic(), None
        time.sleep(interval)
        while True:
            digest = hashlib.blake2b(self._pixels(self._cgimage())[0], digest_size=8).digest()
            if digest == last or time.monotonic() - start >= timeout:
                return time.monotonic() - start
            last = digest
            time.sleep(interval)

    # --- accessibility tree ----------------------------------------------------------
    def _ax_window(self):
        app = self._app()
        x, y, w, h = self._wframe()
        for win in list(_get(app, "AXWindows") or []) + [_get(app, "AXMainWindow")]:
            if win is None:
                continue
            f = _frame(_get(win, "AXPosition"), _get(win, "AXSize"))
            if f and abs(f[0] - x) < 2 and abs(f[1] - y) < 2 and abs(f[2] - w) < 2:
                return app, win
        win = _get(app, "AXMainWindow")
        if win is None:
            raise OCRError("Viber's window isn't in the accessibility tree.")
        return app, win

    def _walk(self, hit_test: bool = True, only_if=None) -> tuple[list[dict], list]:
        """Visible elements (dicts like the Windows backend's) and their AX elements, BFS order,
        parents before children. hit_test=False keeps everything inside the window, drawn or
        not (only for a fallback that checks what it picks). `only_if` limits hit-testing to
        elements matching a predicate (so `_find` only hit-tests candidate controls)."""
        app, win = self._ax_window()
        wframe = self._wframe()
        origin = wframe[:2]
        out: list[dict] = []
        refs: list = []
        index_of: dict[int, list[tuple[object, int]]] = {}  # CFHash -> [(element, index)]
        queue = deque([(win, None)])
        seen = 0
        while queue and seen < _MAX_NODES:
            el, parent = queue.popleft()
            seen += 1
            err, vals = AXUIElementCopyMultipleAttributeValues(el, _ATTRS, 0, None)
            if err == _AX_CANNOT_COMPLETE and seen == 1:
                raise OCRError("Viber didn't answer its accessibility requests (is Viber frozen?). "
                               "Try again; if it keeps happening, restart_viber.")
            if err != 0 or vals is None:
                continue
            role, ident, title, desc, value, pos, size, kids = (
                None if _is_error(v) else v for v in vals)
            frame = _frame(pos, size)
            idx = None
            if frame is not None and frame[2] > 0 and frame[3] > 0 \
                    and ml.visible_center(frame, wframe) is not None:
                cls = ml.short_class(ident)
                kind = ml.ax_type(role, cls)
                idx = len(out)
                out.append({
                    "type": kind,
                    "name": str(title or desc or (value if kind == "Text" and value is not None else "")),
                    "class": cls,
                    "text": ml.edit_text(value) if kind == "Edit" else "",
                    "parent": parent,
                    "rect": ml.to_rect(frame, origin),
                    "_frame": frame,
                    "_ident": str(ident) if ident else "",
                })
                refs.append(el)
                index_of.setdefault(CFHash(el), []).append((el, idx))
            for kid in kids or []:
                queue.append((kid, idx if idx is not None else parent))
        visible = (self._visible(app, out, refs, index_of, wframe, only_if=only_if)
                   if hit_test else [True] * len(out))
        return ml.nest_popups(*self._reindex(out, refs, visible))

    def _lookup(self, index_of, el) -> int | None:
        for cand, idx in index_of.get(CFHash(el), []):
            if CFEqual(cand, el):
                return idx
        return None

    def _visible(self, app, out, refs, index_of, wframe, only_if=None) -> list[bool]:
        """Hit-test each element's visible centre: drawn iff the topmost element there is the
        element itself, one of its descendants, or one of its ancestors. Stops walking AXParent
        as soon as a node in `index_of` is reached (the rest of the ancestor chain is already in
        `out`), and caches hit-tests at identical screen points."""
        visible = [True] * len(out)
        hit_cache: dict[tuple[float, float], int | None] = {}
        for i, e in enumerate(out):
            if only_if is not None and not only_if(e):
                visible[i] = False
                continue
            if e["parent"] is None and e["type"] == "Window":
                continue
            if only_if is None and e["parent"] is not None and not visible[e["parent"]]:
                visible[i] = False  # inside a hidden container
                continue
            cx, cy = ml.visible_center(e["_frame"], wframe)
            pt = (round(cx, 1), round(cy, 1))
            if pt not in hit_cache:
                err, hit = AXUIElementCopyElementAtPosition(app, cx, cy, None)
                hit_idx = None
                if err == 0 and hit is not None:
                    node, steps = hit, 0
                    while node is not None and steps < 40:
                        j = self._lookup(index_of, node)
                        if j is not None:
                            hit_idx = j
                            break
                        node, steps = _get(node, "AXParent"), steps + 1
                hit_cache[pt] = hit_idx
            hit_idx = hit_cache[pt]
            visible[i] = hit_idx is not None and (
                ml.same_or_ancestor(out, i, hit_idx) or ml.same_or_ancestor(out, hit_idx, i)
            )
        return visible

    @staticmethod
    def _reindex(out, refs, visible):
        new_index: dict[int, int] = {}
        els, kept = [], []
        for i, e in enumerate(out):
            if not visible[i]:
                continue
            p = e["parent"]
            while p is not None and p not in new_index:
                p = out[p]["parent"]  # parent hidden: attach to the nearest kept ancestor
            new_index[i] = len(els)
            d = {k: v for k, v in e.items() if k != "_frame"}
            d["parent"] = new_index.get(p) if p is not None else None
            els.append(d)
            kept.append(refs[i])
        return els, kept

    def elements(self) -> list[dict]:
        """Visible UI elements: type, name, short class, text (edits), parent index, and rect in
        screenshot coordinates (points from the window's top-left), parents before children.
        Closes the ChatGPT "Remix your image" and Viber Plus pop-ups first."""
        els, _ = self._walk()
        for point in (wl.remix_close_point(els), wl.promo_close_point(els)):
            if point is not None:
                self.click_at(*point)
                self.wait_still()
                els, _ = self._walk()
        return els

    def _find(self, predicate, what: str, required: bool = True):
        els, refs = self._walk(only_if=predicate)
        for e, el in zip(els, refs):
            if predicate(e):
                return e, el
        if required:
            raise OCRError(f"Viber's {what} was not found (is a chat open?).")
        return None, None

    # --- text fields: AXValue in and out --------------------------------------------
    def _target_ref(self):
        if self._target_el is not None and _get(self._target_el, "AXRole") is not None:
            return self._target_el
        _, self._target_el = self._find(self._target, "text box")
        return self._target_el

    def _value(self) -> str:
        """The target field's text (the box picked by the last click_compose / click_search)."""
        try:
            value = _get(self._target_ref(), "AXValue")
        except OCRError:
            return ""
        return ml.edit_text(value)

    def _set_value(self, text: str) -> None:
        if AXUIElementSetAttributeValue(self._target_ref(), "AXValue", text) != 0:
            self._target_el = None
            if AXUIElementSetAttributeValue(self._target_ref(), "AXValue", text) != 0:
                raise OCRError("Could not set the text in Viber's text box.")

    def _wait_value(self, expected: str, timeout: float = 2.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._value() == expected:
                return True
            time.sleep(0.05)
        return False

    def _enter(self, text: str) -> None:
        """Put `text` in the target field (already cleared) and wait until it reads back."""
        self._set_value(text)
        if not self._wait_value(text, timeout=3.0):
            raise OCRError("Could not enter the text into Viber.")

    # --- "clipboard" (staged text only; the real clipboard is never touched) ----------
    def clipboard_get(self) -> str | None:
        return None  # nothing to restore

    def clipboard_set(self, text: str) -> None:
        self._staged = text

    # --- keyboard-equivalents --------------------------------------------------------
    def type_text(self, text: str) -> None:
        self._enter(text)

    def select_all(self) -> None:
        pass  # delete() clears the whole box

    def delete(self) -> None:
        if not self._value():
            return
        self._set_value("")
        if not self._wait_value("", timeout=3.0):
            raise OCRError("Could not clear the existing text in Viber.")

    def paste(self) -> None:
        if self._staged is None:
            raise OCRError("Nothing staged to paste.")
        self._enter(self._staged)

    # --- element actions -------------------------------------------------------------
    def _focus_target(self, predicate, what: str, el=None) -> None:
        self._target = predicate
        self._target_el = el if el is not None else self._find(predicate, what)[1]
        AXUIElementSetAttributeValue(self._target_el, "AXFocused", True)
        self._focus_el = self._target_el  # type_into_focus types here (the mention flow)
        time.sleep(0.1)

    def click_compose(self) -> None:
        self._focus_target(ml.is_compose, "message box")

    def click_search(self) -> None:
        """Pick the sidebar's search box. Its text goes in through AXValue on the box itself, so
        it can't land in a message box even when Viber keeps the keyboard focus there."""
        _, el = self._find(ml.is_search, "search box", required=False)
        if el is None:
            # Search already open: the hit test can miss the box (2026-10-28, "Recent chats"
            # showing). Take it from the unfiltered tree, the sidebar's top bar only.
            els, refs = self._walk(hit_test=False)
            box = ml.sidebar_search_box(els, self._wframe()[2])
            if box is None:
                raise OCRError("Viber's search box was not found (is a chat open?).")
            el = refs[els.index(box)]
        self._focus_target(ml.is_search, "search box", el)

    def click_send(self) -> None:
        # Viber rebuilds the button once the box has text, so look it up fresh each time.
        _, el = self._find(ml.is_send, "send button")
        if AXUIElementPerformAction(el, "AXPress") != 0:
            _, el = self._find(ml.is_send, "send button")
            if AXUIElementPerformAction(el, "AXPress") != 0:
                raise OCRError("Viber's send button didn't respond.")

    def click_result(self, norm_y: float) -> None:
        """Click the left-column row whose text top is at normalized window height `norm_y`."""
        _, _, w, h = self._wframe()
        self.click_at(w * 0.15, h * norm_y + 8)

    def click_panel_close(self) -> None:
        pass  # side panels don't matter: the send button is found by identity, not position

    # --- clicks and scrolling --------------------------------------------------------
    def _to_screen(self, x: float, y: float) -> tuple[float, float]:
        wx, wy, _, _ = self._wframe()
        return wx + x, wy + y

    def _hit(self, sx: float, sy: float):
        err, hit = AXUIElementCopyElementAtPosition(self._app(), sx, sy, None)
        return hit if err == 0 else None

    @staticmethod
    def _actionable_hit(hit):
        """Walk up at most 3 AXParent levels from `hit` so clicking the inner label/icon of a
        button or menu item still triggers AXPress in the background instead of stealing focus."""
        node = hit
        for _ in range(4):
            if node is None:
                break
            role = _get(node, "AXRole")
            if role in ("AXTextField", "AXTextArea"):
                return node, role
            if role in ("AXButton", "AXCheckBox", "AXMenuItem", "AXRadioButton") and "AXPress" in _actions(node):
                return node, role
            node = _get(node, "AXParent")
        return hit, (_get(hit, "AXRole") if hit is not None else None)

    def click_at(self, x: float, y: float, button: str = "left", double: bool = False) -> None:
        """Click at screenshot coordinates. A plain left click on a control is an AXPress (or
        focuses a text field) in the background; anything else is a real click."""
        if button not in ("left", "right", "middle"):
            raise ValueError("button must be 'left', 'right' or 'middle'")
        self._target_el = None  # a click anywhere may navigate
        sx, sy = self._to_screen(x, y)
        if button == "left" and not double:
            hit, role = self._actionable_hit(self._hit(sx, sy))
            if role in ("AXTextField", "AXTextArea"):
                AXUIElementSetAttributeValue(hit, "AXFocused", True)
                self._focus_el = hit
                time.sleep(0.1)
                return
            if hit is not None and role in ("AXButton", "AXCheckBox", "AXMenuItem",
                                            "AXRadioButton") and "AXPress" in _actions(hit):
                if AXUIElementPerformAction(hit, "AXPress") == 0:
                    return
        self._with_viber_front(lambda: self._hid_click(sx, sy, button, double))
        # Typing goes where this click put Viber's focus: a text field the hit test missed (the
        # search box while a search is open) becomes the field; picking a mention row or a
        # picker circle leaves the focus, and so _focus_el, in the field clicked before.
        if button == "left":
            focused = self._focused()
            if focused is not None and _get(focused, "AXRole") in ("AXTextField", "AXTextArea"):
                self._focus_el = focused

    def _hid_click(self, sx: float, sy: float, button: str, double: bool) -> None:
        kinds = {
            "left": (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp, Quartz.kCGMouseButtonLeft),
            "right": (Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp, Quartz.kCGMouseButtonRight),
            "middle": (Quartz.kCGEventOtherMouseDown, Quartz.kCGEventOtherMouseUp, Quartz.kCGMouseButtonCenter),
        }
        down, up, btn = kinds[button]
        move = Quartz.CGEventCreateMouseEvent(self._src, Quartz.kCGEventMouseMoved, (sx, sy), btn)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, move)
        time.sleep(0.05)
        for click in ((1, 2) if double else (1,)):
            for kind in (down, up):
                e = Quartz.CGEventCreateMouseEvent(self._src, kind, (sx, sy), btn)
                Quartz.CGEventSetIntegerValueField(e, Quartz.kCGMouseEventClickState, click)
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, e)
                time.sleep(0.05)

    def _with_viber_front(self, action) -> None:
        """Run `action` (real HID input) with Viber in front, then give the front app and the
        cursor back. macOS delivers mouse and wheel input by position, so Viber must be on top;
        if it can't be brought there nothing is sent (the input would land in the user's app).
        Never while Viber is on another Space: bringing it forward switches the user out of
        their full-screen app."""
        self._stop_if_away()
        with self._handoff:  # hold_foreground pauses meanwhile
            prev_pid = self.foreground() or None
            cursor = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
            app = self._app()
            asked = prev_pid != self._pid or not self._viber_in_front()
            try:
                if asked:
                    AXUIElementSetAttributeValue(app, "AXFrontmost", True)
                    for _ in range(50):
                        if self._viber_in_front():
                            break
                        time.sleep(0.02)
                    time.sleep(0.05)
                if not self._viber_in_front():
                    raise OCRError("Couldn't bring Viber to the front for a click; nothing was sent.")
                action()
            finally:
                # Also when Viber didn't come forward in time: its activation can still land
                # after the raise, and it then kept the front (and the user's typing).
                time.sleep(0.1)
                Quartz.CGWarpMouseCursorPosition(cursor)
                Quartz.CGAssociateMouseAndMouseCursorPosition(True)
                if prev_pid is not None and prev_pid != self._pid and asked:
                    AXUIElementSetAttributeValue(AXUIElementCreateApplication(prev_pid), "AXFrontmost", True)
                    # Until it's back: the next hand-off (Down then Tab in a mention) read
                    # Viber as the front app, skipped bringing it forward, and its key went to
                    # the user's app once that came back.
                    for _ in range(25):
                        if self.foreground() == prev_pid:
                            break
                        time.sleep(0.02)

    def scroll(self, area: str, notches: int) -> None:
        """Scroll the chat list ("chats") or the conversation by `notches` mouse-wheel notches;
        positive scrolls up (older messages / top of the list)."""
        _, _, w, h = self._wframe()
        anchor, fallback_x = (ml.is_search, 0.15) if area == "chats" else (ml.is_compose, 0.65)
        e, _ = self._find(anchor, "", required=False)
        x = (e["rect"][0] + e["rect"][2]) / 2 if e else w * fallback_x
        # A wheel notch moves Viber's chat list about one row, a conversation about 3 lines.
        self.scroll_at(x, h * 0.55, notches, per_notch=73.0 if area == "chats" else 60.0)

    def scroll_at(self, x: float, y: float, notches: int, per_notch: float = 60.0) -> None:
        """Scroll whatever is under (x, y). In the background through the scrollbar's AXValue
        (posted wheel events are ignored by a background Qt window); real wheel events with Viber
        brought forward only where there's no scrollbar to drive."""
        notches = int(notches)
        if notches == 0:
            return
        try:
            if self._ax_scroll(x, y, notches, per_notch):
                return
        except OCRError:
            pass
        sx, sy = self._to_screen(x, y)
        step = 1 if notches > 0 else -1

        def wheel():
            move = Quartz.CGEventCreateMouseEvent(self._src, Quartz.kCGEventMouseMoved, (sx, sy),
                                                  Quartz.kCGMouseButtonLeft)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, move)
            time.sleep(0.05)
            for _ in range(abs(notches)):
                e = Quartz.CGEventCreateScrollWheelEvent(self._src, Quartz.kCGScrollEventUnitLine, 1, 3 * step)
                Quartz.CGEventSetLocation(e, (sx, sy))
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, e)
                time.sleep(0.01)
            time.sleep(0.1)
        self._with_viber_front(wheel)

    def _ax_scroll(self, x: float, y: float, notches: int, per_notch: float) -> bool:
        """Scroll by setting the scrollbar's AXValue (0 = top, 100 = bottom), in the background.
        The value is a percentage of the scrollable height, which isn't exposed, so a 1% nudge
        is measured on screen first and the rest set from it. False if there's no scrollbar."""
        els, refs = self._walk()
        bars = [(e, r) for e, r in zip(els, refs) if r is not None and e["class"] == "ScrollBar"
                and e["rect"][1] <= y <= e["rect"][3] and e["rect"][0] >= x - 20]
        if not bars:
            return False
        bar, ref = min(bars, key=lambda br: br[0]["rect"][0] - x)
        value = _get(ref, "AXValue")
        if value is None:
            return False
        value = float(value)
        sign = -1.0 if notches > 0 else 1.0  # up = toward 0; content then moves down
        l, t, r, b = bar["rect"]
        box = (max(0, l - 220), t, max(1, l - 8), b)
        px_per_pct = None
        # A small nudge first: in a long list 1% can be several rows, and rows look alike.
        for nudge in (0.2, 1.0, 5.0):
            probe = max(0.0, min(100.0, value + sign * nudge))
            if probe == value:
                return True  # already at that end
            before = self._strip(box)
            AXUIElementSetAttributeValue(ref, "AXValue", probe)
            time.sleep(0.25)
            moved = ml.vertical_shift(before, self._strip(box), direction=1 if notches > 0 else -1)
            if moved:
                px_per_pct = abs(moved) / abs(probe - value)
                break
            value = probe
        target = value + sign * abs(notches) * per_notch / (px_per_pct or 40.0)
        AXUIElementSetAttributeValue(ref, "AXValue", max(0.0, min(100.0, target)))
        time.sleep(0.3)
        return True

    def _strip(self, box) -> Image.Image:
        """Grayscale crop of the window in points (box = l, t, r, b in screenshot coordinates)."""
        img = self.screenshot()
        return img.crop(tuple(int(v) for v in box)).convert("L")

    # --- keys: posted to Viber's process (works while it's in the background) --------
    def _post_key(self, code: int, flags: int = 0, text: str | None = None) -> None:
        self._app()  # refreshes self._pid if Viber restarted
        pid = self._pid
        for down in (True, False):
            e = Quartz.CGEventCreateKeyboardEvent(self._src, code, down)
            Quartz.CGEventSetFlags(e, flags)  # zero: a leftover Cmd would turn keys into shortcuts
            if text is not None:
                Quartz.CGEventKeyboardSetUnicodeString(e, ml.utf16_units(text), text)
            Quartz.CGEventPostToPid(pid, e)
            time.sleep(0.012)

    def press_key(self, key: str, repeat: int = 1) -> None:
        code = ml.KEYCODES.get(key.strip().lower())
        if code is None:
            raise ValueError(f"Unknown key {key!r}. Supported: {', '.join(sorted(ml.KEYCODES))}. "
                             "Modifier shortcuts (Cmd+...) aren't offered.")
        self._target_el = None  # Escape/Enter may close or change the page
        field = self._focus_el
        if key.strip().lower() in _EDIT_KEYS and field is not None:
            if _get(field, "AXRole") not in ("AXTextField", "AXTextArea"):
                # Gone (the page was rebuilt): real keys would edit whatever Viber has focused.
                raise OCRError("The field clicked last isn't there any more; click it again.")
            # Text editing in the field clicked last: posted to Viber, in the background.
            AXUIElementSetAttributeValue(field, "AXFocused", True)
            self._check_focus(field)
            for _ in range(max(1, min(int(repeat), 100))):
                self._post_key(code)
            time.sleep(0.05)
            return
        shown = self._onscreen_window() is not None

        def keys():
            # Real key events: posted to the process, Escape doesn't reach the image viewer.
            for _ in range(max(1, min(int(repeat), 100))):
                for down in (True, False):
                    e = Quartz.CGEventCreateKeyboardEvent(self._src, code, down)
                    Quartz.CGEventSetFlags(e, 0)
                    Quartz.CGEventPost(Quartz.kCGHIDEventTap, e)
                    time.sleep(0.012)
                time.sleep(0.03)
        self._with_viber_front(keys)
        if shown and self._onscreen_window() is None:
            # On macOS an Escape with nothing left to close hides Viber's window (like the red ✕).
            time.sleep(0.2)
            if self._onscreen_window() is None:
                self.focus()

    def _focused(self):
        return _get(self._app(), "AXFocusedUIElement")

    def _check_focus(self, field) -> None:
        """Refuse to post characters unless `field` (focused by click_at on a text field or
        click_compose / click_search) really has Viber's keyboard focus: they go to whatever has
        it, and that can be the message box of a client's chat (AXFocused doesn't always take;
        Viber hands the focus back to the message box when a search closes)."""
        focused = self._focused()
        focused_id = _get(focused, "AXIdentifier") if focused is not None else None
        if ml.typing_target_ok(focused_id, _get(field, "AXIdentifier") or ""):
            return
        raise OCRError(f"Viber's keyboard focus is on {ml.field_kind(ml.short_class(focused_id))}, "
                       "not on the field that was clicked; nothing was typed. Click the field "
                       "again, then type.")

    def type_into_focus(self, text: str) -> None:
        """Type into whatever field has Viber's focus — click it first. Newlines (Enter would
        send) are appended through AXValue on the focused field instead. Nothing is typed unless
        the clicked field really has the focus (`_check_focus`)."""
        field = self._focus_el
        if field is not None and _get(field, "AXRole") not in ("AXTextField", "AXTextArea"):
            # The field clicked last is gone (the page was rebuilt) or doesn't answer: posting
            # anyway sent the characters to whatever had Viber's focus, unchecked.
            raise OCRError("The field clicked last isn't there any more; click it again, then type.")
        if field is not None:
            # After real keys (press_key's hand-off to the front and back) Qt's focus had left the
            # field and posted characters vanished: the GC rename typed nothing and the mention's
            # closing text was lost (2026-10-28). Focus it again first.
            AXUIElementSetAttributeValue(field, "AXFocused", True)
            time.sleep(0.05)
        if "\n" not in text and "\r" not in text:
            if field is not None:
                self._check_focus(field)
            before = _get(field, "AXValue") if field is not None else None
            for ch in text:
                self._post_key(0, 0, ch)
            time.sleep(0.2 + len(text) / 400)
            if before is not None and not self._changed(field, before, timeout=1.0):
                raise OCRError(f"The typed text didn't reach Viber's field ({text!r}); click the "
                               "field and try again.")
            return
        field = field or _get(self._app(), "AXFocusedUIElement")
        if field is None or _get(field, "AXRole") not in ("AXTextField", "AXTextArea"):
            raise OCRError("Click the text field first, then type (needed for newlines).")
        current = _get(field, "AXValue") or ""
        AXUIElementSetAttributeValue(field, "AXValue", str(current) + text)

    @staticmethod
    def _changed(field, before, timeout: float) -> bool:
        deadline = time.time() + timeout
        while True:
            if _get(field, "AXValue") != before:
                return True
            if time.time() >= deadline:
                return False
            time.sleep(0.05)

    # --- focus protection ------------------------------------------------------------
    def _window_owners(self) -> list[int]:
        """Pids owning on-screen normal windows, topmost first."""
        options = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
        owners: list[int] = []
        for w in Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or []:
            b = w.get("kCGWindowBounds", {})
            if w.get("kCGWindowLayer") == 0 and w.get("kCGWindowAlpha", 1) > 0 \
                    and float(b.get("Width", 0)) > 50 and float(b.get("Height", 0)) > 50:
                pid = int(w.get("kCGWindowOwnerPID", 0))
                if pid and pid not in owners:
                    owners.append(pid)
        return owners

    def _top_window_owner(self) -> int:
        """Pid owning the topmost normal window: where a real click lands."""
        owners = self._window_owners()
        return owners[0] if owners else 0

    def foreground(self) -> int:
        """Pid of the active app (the one real keys go to): the first window owner, topmost
        first, that answers AXFrontmost, else another regular app that does, else the topmost
        window's owner. Window order alone was wrong after a click on the desktop: Finder is
        then active while Viber's window stays on top (measured 2026-11-07). NSWorkspace's
        answer goes stale in a process without a run loop, like this server, and the
        system-wide AX focus is empty for some apps."""
        owners = self._window_owners()
        for pid in owners:
            if _app_frontmost(pid):
                return pid
        try:
            others = [int(a.processIdentifier()) for a in NSWorkspace.sharedWorkspace().runningApplications()
                      if a.activationPolicy() == 0]  # NSApplicationActivationPolicyRegular
        except Exception:
            others = []
        for pid in others:
            if pid not in owners and _app_frontmost(pid):
                return pid
        return owners[0] if owners else 0

    def _viber_in_front(self) -> bool:
        """Viber both owns the topmost window (clicks land on it) and is the active app (keys
        go to it). Either alone isn't enough."""
        return self._top_window_owner() == self._pid and self.foreground() == self._pid

    def hold_foreground(self, prev: int, seconds: float) -> None:
        """For `seconds`, hand the front back to `prev` (a pid) whenever Viber takes it. An app
        the user switches to meanwhile is left be: it used to be pulled back to `prev`."""
        self._keep_viber_behind(prev, seconds, interval=0.05)

    # --- files: pasted into the message box ------------------------------------------
    def paste_files(self, paths: list[str], taken) -> bool:
        """Paste `paths` as files: their URLs on the general pasteboard, the message box focused
        through AX and Cmd+V posted to Viber's process. Viber opens one preview with all of
        them, in the background. (The "send a file" picker needed Cmd+Shift+G and Return as
        real keys, so Viber came to the front for every file.) The user's clipboard is put back
        once Viber shows the files."""
        self.click_compose()
        self._check_focus(self._focus_el)  # Cmd+V goes to Viber's keyboard focus
        before = self._value()
        board = NSPasteboard.generalPasteboard()
        saved = [{t: item.dataForType_(t) for t in item.types()}
                 for item in board.pasteboardItems() or []]
        ours = None  # the pasteboard's changeCount once it holds our files
        try:
            board.clearContents()
            if not board.writeObjects_([NSURL.fileURLWithPath_(p) for p in paths]):
                raise OCRError("Couldn't put the files on the clipboard; nothing was sent.")
            ours = board.changeCount()
            self._post_key(_KEY_V, Quartz.kCGEventFlagMaskCommand)
            deadline = time.time() + 10
            while not taken():
                if time.time() > deadline:
                    if self._value() != before:  # a late paste could land as text
                        self._set_value(before)
                    raise OCRError("Viber didn't take the pasted files; nothing was sent.")
                time.sleep(0.2)
        finally:
            # Put the user's clipboard back, unless they copied something meanwhile (that's
            # their clipboard now: restoring the snapshot overwrote it).
            if ours is None or board.changeCount() == ours:
                board.clearContents()
                items = []
                for types in saved:
                    item = NSPasteboardItem.alloc().init()
                    for t, data in types.items():
                        if data is not None:
                            item.setData_forType_(data, t)
                    items.append(item)
                if items:
                    board.writeObjects_(items)
        return True
