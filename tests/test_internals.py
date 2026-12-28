"""Test functions."""

import ctypes
from tkinter import ttk

import pytest

from guiguts.application import Guiguts
from guiguts.file import File
from guiguts.misc_dialogs import CommandPaletteDialog
from guiguts.preferences import PrefKey, preferences
from guiguts.root import _ns_ordered_windows, _objc_send, root
from guiguts.search import SearchDialog
from guiguts.utilities import (
    _is_system,
    is_mac,
    is_windows,
    is_x11,
    process_accel,
    process_label,
)
from guiguts.widgets import ToolTip, focus_next_window


def test_which_os(guiguts_app: Guiguts) -> None:
    """Test the OS checking functions."""
    assert is_mac() or is_windows() or is_x11()
    assert not _is_system("Android")


def test_file(guiguts_app: Guiguts) -> None:
    """Test the File class."""
    ff = File(lambda: None, lambda: None)
    ff.filename = "dummy.txt"
    assert ff.filename == "dummy.txt"


def test_preferences(guiguts_app: Guiguts) -> None:
    """Test the Preferences class."""
    preferences.set_default(PrefKey.ROOT_GEOMETRY, "500x500")
    assert preferences.get_default(PrefKey.ROOT_GEOMETRY) == "500x500"
    preferences.set(PrefKey.ROOT_GEOMETRY, "600x600")
    assert preferences.get(PrefKey.ROOT_GEOMETRY) == "600x600"
    assert preferences.get_default(PrefKey.ROOT_GEOMETRY) == "500x500"
    keys = preferences.keys()
    assert len(keys) >= 1
    assert PrefKey.ROOT_GEOMETRY in keys
    preferences.set_default(PrefKey.AUTO_IMAGE, False)
    keys = preferences.keys()
    assert len(keys) >= 2
    assert PrefKey.ROOT_GEOMETRY in keys
    assert PrefKey.AUTO_IMAGE in keys


def test_mainwindow(guiguts_app: Guiguts) -> None:
    """Test mainwindow functions."""
    tilde, text = process_label("~Save...")
    assert tilde == 0
    assert text == "Save..."
    tilde, text = process_label("Save ~As...")
    assert tilde == 5
    assert text == "Save As..."
    accel, event = process_accel("Ctrl+X")
    assert accel == "Ctrl+X"
    assert event == "<Control-X>"
    accel, event = process_accel("Cmd/Ctrl+y")
    if is_mac():
        assert accel == "Cmd+y"
        assert event == "<Command-y>"
        accel, event = process_accel("Cmd+?")
        assert accel == "Cmd+?"
        assert event == "<Command-?>"
    else:
        assert accel == "Ctrl+y"
        assert event == "<Control-y>"
    accel, event = process_accel("Shift+Ctrl+Z")
    assert accel == "Shift+Ctrl+Z"
    assert event == "<Shift-Control-Z>"


def test_tooltip(guiguts_app: Guiguts) -> None:  # pylint: disable=unused-argument
    """Test changing a tooltip's message, and destroying the tooltip."""
    widget = ttk.Label(root())
    tooltip = ToolTip(widget, "before")
    tooltip.set_msg("no window yet")
    assert tooltip.tooltip_window is None
    tooltip.on_leave()  # Creates the hidden tooltip window
    window = tooltip.tooltip_window
    assert window is not None and tooltip.label is not None
    assert tooltip.label["text"] == "no window yet"
    tooltip.set_msg("after")
    assert tooltip.tooltip_window is window
    assert window.winfo_exists()
    assert tooltip.label["text"] == "after"
    tooltip.destroy()
    assert not window.winfo_exists()
    for sequence in ("<Enter>", "<Leave>", "<ButtonRelease>"):
        assert not widget.bind(sequence).strip()
    widget.destroy()


@pytest.mark.skipif(not is_mac(), reason="Window cycling shortcuts are macOS only")
def test_focus_next_window_pinned(guiguts_app: Guiguts) -> None:
    """Test that window cycling includes a pinned dialog, in both directions."""
    dialog = CommandPaletteDialog.show_dialog()
    try:
        if not dialog.is_pinned():
            dialog.toggle_pin()
        for reverse in (False, True):
            root().focus_force()
            root().update()
            visited = set()
            # Other windows may be open, so go far enough to visit them all
            for _ in range(10):
                focus_next_window(reverse=reverse)
                root().update()
                focus = root().tk.call("focus")
                visited.add(str(root().tk.call("winfo", "toplevel", focus)))
            assert {".", str(dialog)} <= visited
            assert dialog.is_pinned()
            assert str(root().tk.call("wm", "transient", dialog)) == "."
    finally:
        if dialog.is_pinned():
            dialog.toggle_pin()
        dialog.destroy()


@pytest.mark.skipif(not is_mac(), reason="Window cycling shortcuts are macOS only")
def test_focus_next_window_raises_pinned(guiguts_app: Guiguts) -> None:
    """Test that moving to a pinned dialog raises it above other pinned dialogs."""

    def mac_window_titles() -> list[str]:
        """Return titles of windows in macOS stacking order, front to back."""
        titles = []
        for ns_window in _ns_ordered_windows():
            ns_title = _objc_send(ctypes.c_void_p, ns_window, "title")
            titles.append(_objc_send(ctypes.c_char_p, ns_title, "UTF8String").decode())
        return titles

    dialogs = [CommandPaletteDialog.show_dialog(), SearchDialog.show_dialog()]
    try:
        for dialog in dialogs:
            if not dialog.is_pinned():
                dialog.toggle_pin()
        for reverse in (False, True):
            root().focus_force()
            root().update()
            visited = set()
            # Other windows may be open, so go far enough to visit them all
            for _ in range(10):
                focus_next_window(reverse=reverse)
                root().update()
                focus = root().tk.call("focus")
                current = str(root().tk.call("winfo", "toplevel", focus))
                titles = mac_window_titles()
                positions = {str(dlg): titles.index(dlg.title()) for dlg in dialogs}
                if current in positions:
                    visited.add(current)
                    assert positions[current] == min(positions.values())
                for dialog in dialogs:
                    assert dialog.is_pinned()
                    assert str(root().tk.call("wm", "transient", dialog)) == "."
                    assert positions[str(dialog)] < titles.index(root().title())
            assert visited == {str(dialog) for dialog in dialogs}
    finally:
        for dialog in dialogs:
            if dialog.is_pinned():
                dialog.toggle_pin()
            dialog.destroy()
