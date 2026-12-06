from app.tray import icon_for_state


# ------------------------------------------------------------------
# icon_for_state() — precedence logic
# ------------------------------------------------------------------

def test_idle_when_neither():
    assert icon_for_state(recording=False, transcribing=False) == "idle"


def test_recording_when_recording_only():
    assert icon_for_state(recording=True, transcribing=False) == "recording"


def test_transcribing_when_transcribing_only():
    assert icon_for_state(recording=False, transcribing=True) == "transcribing"


def test_recording_takes_precedence_over_transcribing():
    assert icon_for_state(recording=True, transcribing=True) == "recording"


# ------------------------------------------------------------------
# TrayIcon menu + state (#84, #92)
# ------------------------------------------------------------------

from unittest.mock import MagicMock

from app.tray import TrayIcon


def _tray(**callbacks):
    defaults = dict(on_start=MagicMock(), on_stop=MagicMock(),
                    on_open=MagicMock(), on_quit=MagicMock())
    defaults.update(callbacks)
    return TrayIcon(**defaults)


def _default_items(menu):
    return [item.text for item in menu.items if item.default]


def test_open_is_default_item_when_idle():
    """#84: left-click on the tray icon activates the default item."""
    assert _default_items(_tray()._menu()) == ["Open"]


def test_open_is_default_item_while_recording():
    tray = _tray()
    tray._recording = True
    assert _default_items(tray._menu()) == ["Open"]


def test_start_menu_does_not_assume_success():
    """#92: the menu callback must not flip to 'recording' on its own — only
    RecordingService.set_recording() may, and only on success."""
    on_start = MagicMock()
    tray = _tray(on_start=on_start)
    icon = MagicMock()
    tray._start(icon, None)
    on_start.assert_called_once()
    assert tray._recording is False


def test_stop_menu_does_not_assume_success():
    on_stop = MagicMock()
    tray = _tray(on_stop=on_stop)
    tray._recording = True
    tray._stop(MagicMock(), None)
    on_stop.assert_called_once()
    assert tray._recording is True


def test_set_recording_updates_menu():
    tray = _tray()
    tray._icon = MagicMock()
    tray.set_recording(True)
    assert tray._recording is True
    assert tray._icon.menu.items[0].text == "Stop Recording"


def test_menu_follows_ui_language():
    import app.config as cfg
    tray = _tray()
    tray._icon = MagicMock()
    cfg.save({**cfg.DEFAULTS, "ui_language": "cs"})
    tray.refresh_menu()
    assert [i.text for i in tray._icon.menu.items] == ["Spustit nahrávání", "Otevřít", "Ukončit"]
    assert tray._icon.menu.items[1].default  # left-click still opens the window (#84)


def test_notify_never_raises():
    tray = _tray()
    tray._icon = MagicMock()
    tray._icon.notify.side_effect = RuntimeError("no toast support")
    tray.notify("hello")  # must not raise


def test_notify_without_icon_is_noop():
    _tray().notify("hello")  # icon not running yet — must not raise
