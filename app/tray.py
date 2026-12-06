"""
tray.py — System tray icon for FuseMark

States:
  idle          — grey icon, menu shows Start Recording
  recording     — red icon, menu shows Stop Recording
  transcribing  — blue icon (set from worker thread via set_transcribing())

Recording state is driven only by RecordingService (set_recording()), never
optimistically by the menu callbacks — so the icon and menu reflect what
actually happened, whether the recording was started from the tray or the
app window. pystray posts icon/menu updates to its message-pump thread, so
set_recording()/set_transcribing() are safe to call from any thread.

Left-click on the icon activates the default menu item ("Open").
"""

import os
import sys

from PIL import Image
import pystray


def _tint(path, color):
    """Return a copy of the PNG at `path` with all pixels replaced by `color`."""
    img = Image.open(path).convert("RGBA")
    _, _, _, a = img.split()
    colored = Image.new("RGBA", img.size, color)
    colored.putalpha(a)
    return colored


_BASE = sys._MEIPASS if getattr(sys, "frozen", False) else os.path.dirname(os.path.dirname(__file__))
_ICON_PATH = os.path.join(_BASE, "assets", "icon.png")
ICON_IDLE          = _tint(_ICON_PATH, (120, 120, 120, 255))
ICON_RECORDING     = _tint(_ICON_PATH, (210,  40,  40, 255))
ICON_TRANSCRIBING  = _tint(_ICON_PATH, ( 40, 120, 210, 255))

_ICON_MAP = {"idle": ICON_IDLE, "recording": ICON_RECORDING, "transcribing": ICON_TRANSCRIBING}


def icon_for_state(recording: bool, transcribing: bool) -> str:
    """Return the icon state key given recording/transcribing flags.
    Recording takes precedence over transcribing."""
    if recording:
        return "recording"
    if transcribing:
        return "transcribing"
    return "idle"


class TrayIcon:
    def __init__(self, on_start, on_stop, on_open, on_quit):
        self._on_start = on_start
        self._on_stop = on_stop
        self._on_open = on_open
        self._on_quit = on_quit
        self._recording = False
        self._transcribing = False
        self._icon = None

    def _menu(self):
        # "Open" is the default item: on Windows a left-click on the tray
        # icon activates it (#84); the menu stays on right-click.
        # Labels follow the interface language (#130); refresh_menu() rebuilds
        # the menu when that setting changes.
        from app.i18n import current_strings
        t = current_strings()
        first = (pystray.MenuItem(t["tray_menu_stop"], self._stop) if self._recording
                 else pystray.MenuItem(t["tray_menu_start"], self._start))
        return pystray.Menu(
            first,
            pystray.MenuItem(t["tray_menu_open"], self._open, default=True),
            pystray.MenuItem(t["tray_menu_quit"], self._quit),
        )

    # ------------------------------------------------------------------
    # Tray menu callbacks
    #
    # These deliberately don't change the recording state themselves (#92):
    # on success RecordingService calls set_recording(), so the icon and
    # menu only ever reflect what actually happened. On failure, main.py's
    # callbacks show the error via notify().
    # ------------------------------------------------------------------

    def _start(self, icon, item):
        self._on_start()

    def _stop(self, icon, item):
        self._on_stop()

    def _open(self, icon, item):
        self._on_open()

    def _quit(self, icon, item):
        self.stop()
        self._on_quit()

    # ------------------------------------------------------------------
    # Called from background threads — safe: pystray uses PostMessage for
    # icon updates on Windows, which is thread-safe (async message queue).
    # ------------------------------------------------------------------

    def set_recording(self, recording):
        self._recording = recording
        if self._icon:
            self._icon.icon = _ICON_MAP[icon_for_state(self._recording, self._transcribing)]
            self._icon.menu = self._menu()

    def set_transcribing(self, transcribing):
        self._transcribing = transcribing
        if self._icon:
            self._icon.icon = _ICON_MAP[icon_for_state(self._recording, self._transcribing)]
            self._icon.menu = self._menu()

    def refresh_menu(self):
        """Rebuild the menu, e.g. after the interface language changed."""
        if self._icon:
            self._icon.menu = self._menu()

    def set_tooltip(self, text):
        if self._icon:
            self._icon.title = text[:127]

    def notify(self, message, title="FuseMark"):
        """Show a Windows notification from the tray icon. Never raises —
        a failed toast must not break the action that triggered it."""
        if not self._icon:
            return
        try:
            self._icon.notify(message[:255], title)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def run_detached(self):
        """Start the tray icon in a background thread (non-blocking)."""
        self._icon = pystray.Icon(
            "fusemark",
            ICON_IDLE,
            "FuseMark",
            menu=self._menu(),
        )
        self._icon.run_detached()

    def stop(self):
        if self._icon:
            self._icon.stop()
