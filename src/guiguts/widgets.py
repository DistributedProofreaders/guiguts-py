"""Common code/classes relating to Tk widgets."""

import contextlib
import os.path
import tkinter as tk
import webbrowser
from collections.abc import Callable
from tkinter import filedialog, ttk
from tkinter import font as tk_font
from typing import Any, ClassVar, TypeVar, cast

import darkdetect
import regex as re
from packaging.version import Version

from guiguts.preferences import (
    PersistentString,
    PrefKey,
    preferences,
)
from guiguts.root import RootWindowState, disable_macos_native_fullscreen, root
from guiguts.utilities import cmd_ctrl_string, is_mac, is_windows, is_x11, process_accel

NUM_HISTORY = 10
GLOBAL_FONT_NAME = "global_font"
GLOBAL_FONT: tk_font.Font | None = None
DEFAULT_FONT: tk_font.Font | None = None


TlDlg = TypeVar("TlDlg", bound="ToplevelDialog")


class ToplevelDialog(tk.Toplevel):
    """Basic dialog with a frame - to avoid duplicated code.

    Dialogs inheriting from ToplevelDialog can add widgets inside
    `self.frame` (which resizes with the dialog)

    Attributes:
        top_frame: Frame widget in grid(0,0) position to contain widgets.

    """

    # Dictionary of ToplevelDialog objects, keyed by class name.
    # Used to ensure only one instance of any dialog is created.
    toplevel_dialogs: ClassVar[dict[str, "ToplevelDialog"]] = {}

    # Most recently focused dialog - must check it still exists before using it
    recent_dialog: tk.Toplevel | None = None

    # Location of manual page for most recently focused dialog
    context_help = ""
    manual_page: str | None = None

    def __init__(
        self,
        title: str,
        resize_x: bool = True,
        resize_y: bool = True,
        disable_geometry_save: bool = False,
        **kwargs: Any,
    ) -> None:
        """Initialize the dialog.

        Args:
            title: Dialog title.
            resize_x: True(default) to allow resizing and remembering of the dialog width.
            resize_y: True(default) to allow resizing and remembering of the dialog height.
            disable_geometry_save: True to disable handling of configure events, i.e. so
                geometry will not be saved. For complex geometry handling, e.g. Search dialog,
                which can change size and has restrictions on resizability, set this to True,
                then create widgets in dialog, and only then call allow_geometry_save()
            kwargs: Optional arguments to pass to tk.Toplevel

        """
        self.disable_geometry_save = disable_geometry_save

        super().__init__(**kwargs)
        self.bind("<Escape>", lambda event: self.destroy())

        self.base_title = title
        self.resizable(resize_x, resize_y)
        # Under Tk9, root menus need explicitly assigning to Toplevel dialogs
        # Only needed on Macs, since menus are not contained within the main window
        if is_mac() and is_tk9():
            self["menu"] = root()["menu"]

        if not is_x11():
            # Bind right-click context menu for pin/unpin anywhere in the dialog
            self._pin_menu = tk.Menu(self, tearoff=False)
            self._pin_menu.add_command(label="Pin 📌", command=self.toggle_pin)
            mouse_bind(self, "3", self._show_context_menu)
            self.pin_unpin()

        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.top_frame: ttk.Frame = ttk.Frame(self, padding=5)
        self.top_frame.columnconfigure(0, weight=1)
        self.top_frame.rowconfigure(0, weight=1)
        self.top_frame.grid(row=0, column=0, sticky="NSEW")

        self._do_config()
        self.save_config = False
        self.bind("<Configure>", self._handle_config)

        # Ensure manual page has been initialized in subclasses
        assert self.manual_page is not None

        self.wm_withdraw()
        self.wm_attributes("-fullscreen", False)
        # In fullscreen mode on macOS, dialogs become *tabs* on the root
        # window unless marked as transient. Side-effect of this is that
        # dialogs are always-on-top windows. Only mark as transient on Mac,
        # and then only when in fullscreen mode.
        if (
            is_mac()
            and preferences.get(PrefKey.ROOT_GEOMETRY_STATE)
            == RootWindowState.FULLSCREEN
        ):
            self.transient(root())
        self.wm_deiconify()
        disable_macos_native_fullscreen(self)

        self.tooltip_list: list[ToolTip] = []
        # Bind to top_frame being destroyed because if binding is to dialog,
        # function will be called for every child of dialog due to their
        # "top level" bind tag
        self.top_frame.bind("<Destroy>", lambda _: self.on_destroy())

        # Keep a track of which dialog had focus last for help purposes
        self.bind("<FocusIn>", lambda _: self.got_focus())

        bind_focus_next_window(self)

        grab_focus(self)
        self.after_idle(self.lift)

    def __new__(cls, *args: Any, **kwargs: Any) -> "ToplevelDialog":
        """Ensure ToplevelDialogs are not instantiated directly."""
        if cls is ToplevelDialog:
            raise NotImplementedError
        return object.__new__(cls)

    @classmethod
    def show_dialog(
        cls: type[TlDlg],
        **kwargs: Any,
    ) -> TlDlg:
        """Show the instance of this dialog class, or create it if it doesn't exist.

        Args:
            title: Dialog title.
            kwargs: Optional kwargs to pass to dialog constructor.

        """
        # If dialog already exists, deiconify it
        dlg_name = cls.get_dlg_name()
        # Can we just deiconify dialog & reset it?
        if dlg := cls.get_dialog():
            dlg.deiconify()
            dlg.reset()
        # Or do we need to create it?
        else:
            dlg = cls(**kwargs)
        ToplevelDialog.toplevel_dialogs[dlg_name] = dlg
        dlg.grab_focus()
        return dlg

    @classmethod
    def get_dialog(cls) -> TlDlg | None:
        """Return the one occurrence of this dialog class if it exists.

        Returns:
            The one instance of this dialog type, or None if it's not currently shown.

        """
        dlg_name = cls.get_dlg_name()
        dialog = ToplevelDialog.toplevel_dialogs.get(dlg_name)
        if dialog is not None and dialog.winfo_exists():
            return cast(TlDlg, dialog)
        return None

    @classmethod
    def get_dlg_name(cls) -> str:
        """Get reduced dialog name where a unique identifier for a dialog type is needed,
        such as prefix for mark names, keys in dictionaries, etc.
        """
        return cls.__name__.removesuffix("Dialog")

    def is_pinned(self) -> bool:
        """Return whether dialog is pinned on not."""
        return bool(self.get_dialog_pref(PrefKey.DIALOG_PIN_DICT))

    def toggle_pin(self) -> None:
        """Toggle whether dialog is pinned or not."""
        new_pin = not self.is_pinned()
        self.save_dialog_pref(PrefKey.DIALOG_PIN_DICT, new_pin)
        self.pin_unpin()

    def pin_unpin(self) -> None:
        """Pin/unpin dialog based on its pref setting."""
        if self.is_pinned():
            self.transient(root())
            self.title(f"{self.base_title} 📌")
        else:
            # Can't use `self.transient(None)` (old approach) since tkinter truncates
            # the Tcl command at `None`, turning it into a query rather than an unset.
            self.tk.call("wm", "transient", str(self), "")
            self.title(self.base_title)
            # Unpinning can drop dialog behind main window, so raise it. Dropping behind
            # the main window looks the same to the user as if the window closed; this
            # helps avoid confusion.
            self.lift()

    def _show_context_menu(self, event: tk.Event) -> None:
        """Display pin/unpin context menu."""
        label = "Unpin 📍" if self.is_pinned() else "Pin 📌"
        self._pin_menu.entryconfigure(0, label=label)
        self._pin_menu.tk_popup(event.x_root, event.y_root)

    def grab_focus(self) -> None:
        """Grab focus and raise to top (if permitted by window manager)."""
        if is_x11():
            grab_focus(self)

    def got_focus(self) -> None:
        """Called when dialog gets focus."""
        assert self.manual_page is not None
        ToplevelDialog.context_help = self.manual_page
        ToplevelDialog.recent_dialog = self

    def register_tooltip(self, tooltip: "ToolTip") -> None:
        """Register a tooltip as being attached to a widget in this
        ToplevelDialog so it can be destroyed when the dialog is destroyed.

        Args:
            tooltip: the ToolTip widget to register

        """
        self.tooltip_list.append(tooltip)

    def key_bind(self, accel: str, handler: Callable[[], None]) -> None:
        """Convert given accelerator string to a key-event string and bind both
        the upper & lower case versions to the given handler.

        Args:
            accel: Accelerator string, e.g. "Cmd/Ctrl+Z", to trigger call to ``handler``.
            handler: Callback function to be bound to ``accel``.

        """
        _, key_event = process_accel(accel)
        lk = re.sub("[A-Z]>?$", lambda m: m.group(0).lower(), key_event)
        self.bind(lk, lambda _: handler())
        uk = re.sub("[a-z]>?$", lambda m: m.group(0).upper(), key_event)
        self.bind(uk, lambda _: handler())

    def on_destroy(self) -> None:
        """Tidy up when the dialog is destroyed.

        Also calls the reset method.
        """
        for tooltip in self.tooltip_list:
            tooltip.destroy()
        self.tooltip_list = []
        self.reset()

    def reset(self) -> None:
        """Reset the dialog.

        Can be overridden if derived dialog creates marks, tags, etc., that need removing.
        """

    @classmethod
    def reset_all(cls) -> None:
        """Reset all open ToplevelDialogs."""
        for dlg in ToplevelDialog.toplevel_dialogs.values():
            if dlg.winfo_exists():
                dlg.reset()

    def _do_config(self) -> None:
        """Configure the geometry of the ToplevelDialog.

        It is not possible (easy) to set just the width or height at this point,
        since the `geometry` method doesn't support that, and the current width
        or height can't be queried (in order to keep it unchanged) because the
        dialog doesn't yet have any contents, so no size.

        The parent dialog is responsible for setting the size correctly in the
        case of a dialog that is only resizable in one direction, using
        the config_width/config_height methods.
        """
        if geometry := self._get_pref_geometry():
            x_resize, y_resize = self.resizable()
            if not (x_resize and y_resize):
                geometry = re.sub(r"^\d+x\d+", "", geometry)
            self.geometry(geometry)

    def config_width(self) -> None:
        """Configure the width of the dialog to the Prefs value,
        leaving the height unchanged.

        This must not be called until all the contents of the dialog have
        been created & managed.
        """
        if geometry := self._get_pref_geometry():
            width = re.sub(r"x.+", "", geometry)
            self.update()  # Needed before querying geometry
            cur_geometry = self.geometry()
            new_geometry = re.sub(r"^\d+", width, cur_geometry)
            self.geometry(new_geometry)

    def config_height(self) -> None:
        """Configure the height of the dialog to the Prefs value,
        leaving the width unchanged.

        This must not be called until all the contents of the dialog have
        been created & managed.
        """
        if geometry := self._get_pref_geometry():
            height = re.sub(r"^\d+x(\d+).+", r"\1", geometry)
            self.update()  # Needed before querying geometry
            new_geometry = re.sub(r"(?<=x)\d+", height, self.geometry())
            self.geometry(new_geometry)

    def _get_pref_geometry(self) -> str:
        """Get preferred dialog geometry from Prefs file.

        Returns:
            String containing geometry, or empty string if none stored.

        """
        return self.get_dialog_pref(PrefKey.DIALOG_GEOMETRY)

    def allow_geometry_save(self) -> None:
        """Enable the saving of geometry changes via Configure events.

        See __init__ docstring for details of use.
        """
        self.update()
        self.disable_geometry_save = False

    def _handle_config(self, _event: tk.Event) -> None:
        """Callback from dialog <Configure> event.

        By setting flag now, and queuing calls to _save_config,
        we ensure the flag will be true for the first call to
        _save_config when process becomes idle.
        """
        if self.disable_geometry_save:
            return
        self.save_config = True
        self.after_idle(self._save_config)

    def _save_config(self) -> None:
        """Only save geometry when process becomes idle.

        Several calls to this may be queued by config changes during
        dialog creation and resizing. Only the first will actually
        do a save, because the flag will only be true on the first call.
        """
        if self.save_config:
            self.save_dialog_pref(PrefKey.DIALOG_GEOMETRY, self.geometry())
            self.save_config = False

    def save_dialog_pref(self, key: PrefKey, value: Any) -> None:
        """Save a preference that is unique to the dialog class.

        Dictionary indexed by classname is saved in the prefs file,
        so a preference can be saved per dialog.

        Args:
            key: Preference to be saved.
            value: New value for preference.

        """
        config_dict = preferences.get(key)
        config_dict[self.get_dlg_name()] = value
        preferences.set(key, config_dict)

    def get_dialog_pref(self, key: PrefKey) -> Any:
        """Get a preference that is unique to the dialog class.

        Dictionary in prefs file is indexed by classname,
        so a preference can be obtained per dialog.

        Args:
            key: Preference to be fetched.

        Returns:
            Preference value.

        """
        config_dict = preferences.get(key)
        try:
            return config_dict[self.get_dlg_name()]
        except KeyError:
            return None

    @classmethod
    def show_manual_page(cls) -> None:
        """Show the manual page for the dialog."""
        sub_page = f"/{cls.context_help}" if cls.context_help else ""
        webbrowser.open(
            f"https://www.pgdp.net/wiki/PPTools/Guiguts/Guiguts_2_Manual{sub_page}"
        )

    @classmethod
    def orphan_wrapper(cls, method_name: str, *args: Any, **kwargs: Any) -> Callable:
        """Return a wrapper to simplify calls to add_button_orphan.

        Args:
            method_name: Name of method to be called when command is executed.
            args: Positional args for `method_name` method.
            kwargs: Named args for `method_name` method.

        """

        def is_class_or_static_method(
            cls: type[ToplevelDialog], method_name: str
        ) -> bool:
            """Check Method Resolution Order to find if it's a class/static method.

            Args:
                cls: Class to be checked.
                method_name: Name of method to be checked.

            Returns:
                True if method is a class or static method.

            """
            for cls_ in cls.__mro__:
                if method_name in cls_.__dict__:
                    attr = cls_.__dict__[method_name]
                    return isinstance(attr, (classmethod, staticmethod))
            return False

        def wrapper() -> None:
            """Call given method on dialog or dialog class."""
            if is_class_or_static_method(cls, method_name):
                getattr(cls, method_name)(*args, **kwargs)
            elif dlg := cls.get_dialog():
                getattr(dlg, method_name)(*args, **kwargs)

        assert hasattr(cls, method_name)
        return wrapper

    @classmethod
    def toggle_pin_last_dialog(cls) -> None:
        """Toggle pinning for the most recently focused dialog."""
        if ToplevelDialog.recent_dialog and ToplevelDialog.recent_dialog.winfo_exists():
            ToplevelDialog.recent_dialog.toggle_pin()  # ty: ignore[missing-attribute]


class OkApplyCancelDialog(ToplevelDialog):
    """A ToplevelDialog with OK, Apply & Cancel buttons."""

    def __init__(self, title: str, display_apply: bool = True, **kwargs: Any) -> None:
        """Initialize the dialog.

        Args:
            title: Title for dialog.
            display_apply: Set to False if Apply button not required.
            kwargs: Optional arguments to pass to ToplevelDialog

        """
        super().__init__(title, **kwargs)
        self.display_apply = display_apply
        outer_button_frame = ttk.Frame(self, padding=5)
        outer_button_frame.grid(row=1, column=0, sticky="NSEW")
        outer_button_frame.columnconfigure(0, weight=1)
        button_frame = ttk.Frame(outer_button_frame)
        button_frame.grid(row=1, column=0)
        column = 0
        self.ok_btn = ttk.Button(
            button_frame,
            text="OK",
            default="active",
            command=self.ok_pressed,
        )
        self.ok_btn.grid(row=0, column=column, padx=5)
        self.bind("<Return>", lambda event: self.ok_pressed())
        if self.display_apply:
            column += 1
            self.apply_btn = ttk.Button(
                button_frame,
                text="Apply",
                default="normal",
                command=self.apply_changes,
            )
            self.apply_btn.grid(row=0, column=column, padx=5)
            self.bind("<Shift-Return>", lambda event: self.apply_changes())
        column += 1
        ttk.Button(
            button_frame,
            text="Cancel",
            default="normal",
            command=self.cancel_pressed,
        ).grid(row=0, column=column, padx=5)
        self.bind("<Escape>", lambda event: self.cancel_pressed())

    def enable_ok_apply(self, enable: bool) -> None:
        """Enable/disable the OK/Apply buttons."""
        state = "normal" if enable else "disable"
        self.ok_btn["state"] = state
        self.apply_btn["state"] = state

    def apply_changes(self) -> bool:
        """Complete processing needed when Apply/OK are pressed, e.g. storing
        dialog values in persistent variables.

        Will usually be overridden.

        Returns:
                True if OK to close dialog, False if not

        """
        return True

    def ok_pressed(self) -> None:
        """Apply changes and destroy dialog."""
        if self.apply_changes():
            self.destroy()

    def cancel_pressed(self) -> None:
        """Destroy dialog."""
        self.destroy()


class OkCancelDialog(OkApplyCancelDialog):
    """A ToplevelDialog with OK & Cancel buttons."""

    def __init__(self, title: str, **kwargs: Any) -> None:
        """Initialize the dialog.

        Args:
            title: Title for dialog.
            kwargs: Optional arguments to pass to OKApplyCancelDialog

        """
        kwargs["display_apply"] = False
        super().__init__(title, **kwargs)


class Combobox(ttk.Combobox):
    """A ttk Combobox with some convenience functions.

    Can also set font, which base ttk.Combobox can't.
    Uses code from https://stackoverflow.com/questions/43086378/how-to-modify-ttk-combobox-fonts

    Attributes:
        prefs_key: Key to saved history in prefs.

    """

    def __init__(
        self, parent: tk.Widget, prefs_key: PrefKey, *args: Any, **kwargs: Any
    ) -> None:
        """Initialize Combobox with convenience functions."""
        super().__init__(parent, *args, **kwargs)
        self._handle_popdown_font()
        self.prefs_key = prefs_key
        self.validate_history()
        self["values"] = preferences.get(self.prefs_key)
        # If user selects value from dropdown, add it to top of history list
        self.bind("<<ComboboxSelected>>", lambda *_: self.add_to_history(self.get()))

    def _handle_popdown_font(self) -> None:
        """Handle popdown font
        Note: https://github.com/nomad-software/tcltk/blob/master/dist/library/ttk/combobox.tcl#L270.
        """
        #   grab (create a new one or get existing) popdown
        popdown = self.tk.eval(f"ttk::combobox::PopdownWindow {self}")
        #   configure popdown font
        try:  # Tk8 structure
            self.tk.call(f"{popdown}.f.l", "configure", "-font", self["font"])
        except tk.TclError:  # Tk9 structure
            self.tk.call(f"{popdown}.menu", "configure", "-font", self["font"])

    def configure(  # ty: ignore[incompatible-method-override]
        self, cnf: dict[str, Any], **kw: dict[str, Any]
    ) -> None:
        """Configure resources of a widget.

        The values for resources are specified as keyword
        arguments. To get an overview about
        the allowed keyword arguments call the method keys.
        """
        #   default configure behavior
        self._configure("configure", cnf, kw)  # ty: ignore[missing-attribute]
        #   if font was configured - configure font for popdown as well
        if "font" in kw or "font" in cnf:
            self._handle_popdown_font()

    #   keep overridden shortcut
    config = configure  # ty: ignore[incompatible-method-override]

    def add_to_history(self, string: str) -> None:
        """Store given string in history list.

        Stores string in prefs as well as widget drop-down.

        Args:
            string: String to add to list.

        """
        self.validate_history()
        if string:
            history = preferences.get(self.prefs_key)
            with contextlib.suppress(ValueError):  # OK if string wasn't in list
                history.remove(string)
            history.insert(0, string)
            del history[NUM_HISTORY:]
            preferences.set(self.prefs_key, history)
            self["values"] = history

    def display_latest_value(self) -> None:
        """Display most recent value (if any) from history list."""
        try:
            self.current(0)
        except tk.TclError:
            self.set("")

    def validate_history(self) -> None:
        """Validate the history list."""
        # Does nothing for default combobox


class PathnameCombobox(Combobox):
    """A Combobox with better display for pathnames.

    Dropdown menu is wide enough to display all entries.
    Entry field displays the right-hand end of the pathname.
    Tooltip displays full contents of entry field.
    """

    def __init__(
        self,
        parent: tk.Widget,
        history_key: PrefKey,
        value_key: PrefKey,
        **kwargs: Any,
    ) -> None:
        """Initialize PathnameCombox widget.

        Args:
            parent: Parent widget.
            history_key: Key of preference to store history.
            value_key: Key of preference to store value.
            kwargs: Optional arguments to pass to Combobox.

        """
        kwargs["textvariable"] = PersistentString(value_key)
        super().__init__(parent, history_key, **kwargs)
        self.bind("<ButtonPress>", lambda _e: self.dropdown_width_configure())
        self.bind("<Configure>", lambda _e: self.dropdown_width_configure())
        self.tooltip = ToolTip(self, "")
        # Set up callback whenever value preference is changed
        preferences.set_callback(value_key, self.update_callback)
        self.update_callback(preferences.get(value_key))

    def dropdown_width_configure(self) -> None:
        """Configure width of combo dropdown to be sufficient to
        display the widest entry, so all entries are visible.
        And show tail end of file path.
        """
        values = self.cget("values")
        longest = max((str(value) for value in values), key=len, default="1")

        font = tk_font.nametofont(str(self.cget("font")))
        width = max(0, font.measure(longest.strip() + "pad") - self.winfo_width())

        themed_style().configure("TCombobox", postoffset=(0, 0, width, 0))
        self.xview_moveto(1.0)

    def update_callback(self, value: str) -> None:
        """Update dropdown width and tooltip when value is updated."""
        if self.winfo_exists():
            self.dropdown_width_configure()
            # Don't destroy & recreate the tooltip here. With Tk 9.0.5 on macOS, a
            # combobox selection can be processed while Tk is in the middle of
            # withdrawing the tooltip window, and destroying it then is a segfault.
            self.tooltip.set_msg(value)

    def validate_history(self) -> None:
        """Validate the history list, checking paths exist."""
        path_list: list[str] = [
            path for path in preferences.get(self.prefs_key) if os.path.exists(path)
        ]
        # Ensure default files are included in list (in case new default is added
        # in a later release after the user has customized the list)
        for path in preferences.get_default(self.prefs_key):
            if path not in path_list and os.path.exists(path):
                path_list.append(path)
        preferences.set(self.prefs_key, path_list)


class Notebook(ttk.Notebook):
    """A ttk Notebook with some additional bindings.

    In particular, provide keyboard bindings for switching tabs. Note that
    bindings are made to parent dialog, i.e. code assumes that there is
    nothing else in the dialog that the bindings will clash with.
    """

    def __init__(self, parent: tk.Widget, *args: Any, **kwargs: Any) -> None:
        """Initialize Notebook - standard ttk.Notebook with extra bindings."""
        super().__init__(parent, *args, **kwargs)
        self.toplevel = self.winfo_toplevel()

        # On Macs, bind Command-Option with Left/Right arrows to switch tabs
        # Standard Ctrl-tab & Shift-Ctrl-tab are inbuilt on all systems
        if is_mac():
            self.toplevel.bind(
                "<Command-Option-Left>",
                lambda _: self.select_tab(self.index(tk.CURRENT) - 1),
            )
            self.toplevel.bind(
                "<Command-Option-Right>",
                lambda _: self.select_tab(self.index(tk.CURRENT) + 1),
            )

    def add(self, child: tk.Widget, *args: Any, **kwargs: Any) -> None:
        """Override add method to bind Cmd/Ctrl-digit keyboard shortcuts."""
        super().add(child, *args, **kwargs)
        tab = self.index(tk.END)
        if 1 <= tab <= 9:
            self.toplevel.bind(
                f"<{cmd_ctrl_string()}-Key-{tab}>",
                lambda _, tab=tab: self.select_tab(tab - 1),
            )

    def select_tab(self, tab: int) -> str:
        """Select specific tab (for use with keyboard bindings
        to avoid macOS bug).

        Args:
            tab: zero-based tab number, wraps around from last tab to first.

        Returns:
            "break" to avoid default behavior (bookmark shortcuts)

        """
        tab %= self.index(tk.END)
        self.select(tab)
        self.hide(tab)  # Hide then reselect forces macOS to display it
        self.select(tab)
        return "break"


class TreeviewList(ttk.Treeview):
    """Treeview to be used as a single-selection list."""

    def __init__(
        self, parent: tk.Widget, sort_pref: PrefKey | None = None, **kwargs: Any
    ) -> None:
        """Initialize TreeviewList - standard ttk.Treeview in "browse" mode with extra bindings.

        Args:
            parent: Parent widget.
            sort_pref: PrefKey to hold which column sorted by (-ve for reverse sort).
            kwargs: Optional arguments to pass to tk.Treeview

        """
        if "show" not in kwargs:
            kwargs["show"] = "headings"
        if "height" not in kwargs:
            kwargs["height"] = 10
        kwargs["selectmode"] = tk.BROWSE

        self.sort_pref = sort_pref

        # Use background color of selected row as the focus border color
        bg_color = themed_style().lookup(
            "Treeview", "background", ("selected", "focus")
        )
        # Fallback blues in case the above fails with some themes
        # Fallbacks are based on awdark/light selected row background colors
        if not bg_color:
            bg_color = "#215d9c" if themed_style().is_dark_theme() else "#1a497c"
        themed_style().map(
            "Custom.Treeview",
            bordercolor=[("focus", bg_color)],
            relief=[("focus", "solid")],
        )
        # Ensure rowheight is sufficient for font size
        fnt = get_global_font()
        rowheight = fnt.metrics("linespace") + 4
        themed_style().configure(
            "Custom.Treeview",
            rowheight=rowheight,
        )
        themed_style().configure(
            "Custom.Treeview.Heading",
            rowheight=rowheight,
        )

        super().__init__(parent, style="Custom.Treeview", **kwargs)
        self.bind("<Home>", lambda _e: self.select_and_focus_by_index(0))
        self.bind("<End>", lambda _e: self.select_and_focus_by_index(-1))
        if is_mac():
            self.bind("<Command-Up>", lambda _e: self.select_and_focus_by_index(0))
            self.bind("<Command-Down>", lambda _e: self.select_and_focus_by_index(-1))

    def select_and_focus_by_child(self, item: str) -> None:
        """Select and set focus to the given item.

        Although for the "browse" select mode used in this TreeView, there is
        only one selected item, there can be several items selected in other
        TreeViews, and one item can have focus. Since user can use mouse & arrow
        keys to change selection, and we also change it programmatically to
        support use of Home/End keys, it's necessary to ensure the selection and
        the focus always point to the same item. Otherwise using Home to go to
        top of list then arrow key to move to second item will not work.

        Args:
            item: The item to be selected/focused.

        """
        children = self.get_children()
        if not children:
            return
        self.selection_set(item)
        self.focus(item)
        iid = self.index(item)
        self.see(item)
        # "see" puts item at top, so alsosee the position a few earlier
        self.see(children[max(0, iid - 3)])

    def select_and_focus_by_index(self, idx: int) -> None:
        """Select and set focus to the given index.

        Args:
            idx: The index of the item to be selected/focused.

        """
        children = self.get_children()
        if abs(idx) >= len(children):
            return
        self.select_and_focus_by_child(children[idx])

    def clear(self) -> None:
        """Clear list of all children."""
        children = self.get_children()
        for child in children:
            self.delete(child)

    def identify_rowcol(self, event: tk.Event) -> tuple[str, str]:
        """Get row and column from mouse click event x & y. Row is
        empty if mouse not over a valid row.

        Returns:
            Tuple of row and column IDs.

        """
        if self.identify_region(event.x, event.y) == "cell":
            row_id = self.identify_row(event.y)
        else:
            row_id = ""
        col_id = self.identify_column(event.x)
        return row_id, col_id

    def process_click(self, event: tk.Event | None) -> str | None:
        """Insert character corresponding to row clicked or change sort order.

        Args:
            event: Event containing location of mouse click. If None, use focused row.

        Returns:
            ID of row clicked, or empty string if header clicked, None to abandon processing

        """
        if event is None:
            row_id = self.focus()
            if not row_id:
                return None
            col_id = "#1"
        else:
            row_id, col_id = self.identify_rowcol(event)
        if self.sort_pref is not None and not row_id and col_id:
            col = int(col_id[1])
            cur = preferences.get(self.sort_pref)
            if abs(cur) == col:
                col = -cur
            preferences.set(self.sort_pref, col)
        return row_id


class FileDialog:
    """Interface to file load/save convenience functions, to support persistence of
    last directory used.
    """

    @staticmethod
    def goodinitialdir(initialdir: str | None) -> str:
        """Return a good initialdir, using Pref, or its (grand)parent or home dir.

        Args:
            initialdir: Candidate for initialdir, or None if unset.

        """
        if initialdir is not None and os.path.isdir(initialdir):  # Already good?
            return initialdir
        initialdir = preferences.get(PrefKey.INITIAL_DIR)
        if not os.path.isdir(initialdir):  # Try parent
            initialdir = os.path.dirname(initialdir)
        if not os.path.isdir(initialdir):  # Try grandparent
            initialdir = os.path.dirname(initialdir)
        if not os.path.isdir(initialdir):  # Finally, try home dir
            initialdir = preferences.get_default(PrefKey.INITIAL_DIR)
        return initialdir

    @staticmethod
    def askopenfilename(
        # Although docs say that `filetypes` can be `None`, actually get an exception
        # in Python 3.14.2, so default to `()` instead.
        filetypes: tuple[tuple[str, str], ...] = (),
        initialdir: str | None = None,
        initialfile: str | None = None,
        parent: tk.Misc | None = None,
        title: str | None = None,
    ) -> str:
        """Interface to tk.filedialog.askopenfilename with persistent initialdir."""
        initialdir = FileDialog.goodinitialdir(initialdir)
        file_name = filedialog.askopenfilename(
            filetypes=filetypes,
            initialdir=initialdir,
            initialfile=initialfile,
            parent=parent,
            title=title,
        )
        if not isinstance(
            file_name, str
        ):  # Possible empty tuple returned on cancellation
            file_name = ""
        if file_name:
            preferences.set(PrefKey.INITIAL_DIR, os.path.dirname(file_name))
        return file_name

    @staticmethod
    def asksaveasfilename(
        # Although docs say that `filetypes` can be `None`, actually get an exception
        # in Python 3.14.2, so default to `()` instead.
        filetypes: tuple[tuple[str, str], ...] = (),
        initialdir: str | None = None,
        initialfile: str | None = None,
        parent: tk.Misc | None = None,
        title: str | None = None,
    ) -> str:
        """Interface to tk.filedialog.asksaveasfilename with persistent initialdir."""
        initialdir = FileDialog.goodinitialdir(initialdir)
        file_name = filedialog.asksaveasfilename(
            filetypes=filetypes,
            initialdir=initialdir,
            initialfile=initialfile,
            parent=parent,
            title=title,
        )
        if not isinstance(
            file_name, str
        ):  # Possible empty tuple returned on cancellation
            file_name = ""
        if file_name:
            preferences.set(PrefKey.INITIAL_DIR, os.path.dirname(file_name))
        return file_name

    @staticmethod
    def askdirectory(
        initialdir: str | None = None,
        mustexist: bool | None = False,
        parent: tk.Misc | None = None,
        title: str | None = None,
    ) -> str:
        """Interface to tk.filedialog.askdirectory with persistent initialdir."""
        initialdir = FileDialog.goodinitialdir(initialdir)
        file_name = filedialog.askdirectory(
            initialdir=initialdir,
            mustexist=mustexist,
            parent=parent,
            title=title,
        )
        if not isinstance(
            file_name, str
        ):  # Possible empty tuple returned on cancellation
            file_name = ""
        if file_name:
            preferences.set(PrefKey.INITIAL_DIR, os.path.dirname(file_name))
        return file_name


class ToolTip:
    """Create a tooltip for a widget.

    Actual tooltip Toplevel window isn't created until it's needed.
    """

    def __init__(
        self,
        widget: tk.Widget,
        msg: str,
        use_pointer_pos: bool = False,
    ) -> None:
        """Create a ToolTip.

        Args:
            widget : The widget this tooltip is assigned to
            msg : String to display in tooltip
            use_pointer_pos: Set True to position tooltip at mouse pointer

        """
        self.widget = widget
        self.widget_tl = widget.winfo_toplevel()

        # If widget part of a dialog, register so tooltip can be deleted when dialog destroyed
        if issubclass(type(self.widget_tl), ToplevelDialog):
            self.widget_tl.register_tooltip(self)  # ty: ignore[missing-attribute]
        self.use_pointer_pos = use_pointer_pos

        self.open_delay = 0.5
        self.close_delay = 7
        self.open_id = ""
        self.close_id = ""
        self.inside = False
        self.msg = msg
        self.width = self.height = 0
        self.tooltip_window: tk.Toplevel | None = None
        self.label: ttk.Label | None = None
        self.enter_bind = self.widget.bind("<Enter>", self.on_enter, add="+")
        self.leave_bind = self.widget.bind("<Leave>", self.on_leave, add="+")
        self.press_bind = self.widget.bind("<ButtonRelease>", self.on_leave, add="+")

    def _create_tooltip(self) -> None:
        """Actually create the toolip if it doesn't exist."""
        if self.tooltip_window is not None:
            return
        self.tooltip_window = tk.Toplevel()
        self.tooltip_window.overrideredirect(True)
        # Make tooltip transparent initially, in case it appears briefly on startup
        self.tooltip_window.wm_attributes("-alpha", 0.0)
        # Move it off screen too - belt & suspenders - "alpha" not necessarily supported
        self.tooltip_window.geometry("+-1000+-1000")
        frame = ttk.Frame(self.tooltip_window, borderwidth=1, relief=tk.SOLID)
        frame.grid(padx=1, pady=1)
        self.label = ttk.Label(frame, text=self.msg)
        self.label.grid()
        self.tooltip_window.update_idletasks()
        # Hide tooltip then make non-transparent for later use
        self.tooltip_window.withdraw()
        self.tooltip_window.wm_attributes("-alpha", 1.0)

    def set_msg(self, msg: str) -> None:
        """Change the text of the tooltip, keeping any existing tooltip window.

        Args:
            msg: New string to display in tooltip.

        """
        self.msg = msg
        if self.label is not None and self.label.winfo_exists():
            self.label["text"] = msg

    def on_enter(self, _event: tk.Event) -> None:
        """When mouse enters widget, prepare to show tooltip."""
        self._create_tooltip()
        assert self.tooltip_window is not None
        self.inside = True
        if preferences.get(PrefKey.SHOW_TOOLTIPS):
            # Store schedule ids to cancel if user clicks or leaves window before show/hide
            self.open_id = self.tooltip_window.after(
                int(self.open_delay * 1000), self._show
            )
            self.close_id = self.tooltip_window.after(
                int(self.close_delay * 1000), self.on_leave
            )

    def on_leave(self, _event: tk.Event | None = None) -> None:
        """Hides tooltip when mouse leaves, or button pressed."""
        self._create_tooltip()
        assert self.tooltip_window is not None
        self.inside = False
        # Cancel scheduled show/hide - necessary because there are 3 ways to get here:
        # timeout, click, or leave window, and we don't want to leave a scheduled hide,
        # for example, in case pointer leaves and returns to window
        try:
            self.tooltip_window.after_cancel(self.open_id)
            self.tooltip_window.after_cancel(self.close_id)
        except ValueError:
            pass  # OK if scheduled hide/show have not been set up, e.g. tooltips are "off"
        if self.tooltip_window.winfo_exists():
            self.tooltip_window.withdraw()

    def _show(self) -> None:
        """Displays the ToolTip if mouse still inside."""
        if not (self.inside and self.widget.winfo_exists()):
            return
        self._create_tooltip()
        assert self.tooltip_window is not None
        # Message may have changed, so get up-to-date size
        self.tooltip_window.update_idletasks()
        self.width = self.tooltip_window.winfo_reqwidth()
        self.height = self.tooltip_window.winfo_reqheight()
        if self.use_pointer_pos:
            x_pos = self.widget.winfo_pointerx() + 20
            y_pos = self.widget.winfo_pointery() + 10
        else:
            # Attempt to center horizontally below widget
            x_pos = self.widget.winfo_rootx() + int(
                self.widget.winfo_width() / 2 - self.width / 2
            )
            y_pos = self.widget.winfo_rooty() + int(self.widget.winfo_height())
            # Keep tooltip just inside main window/dialog horizontal limits
            x_pos = max(x_pos, self.widget_tl.winfo_rootx())
            if (
                x_pos + self.width
                > self.widget_tl.winfo_rootx() + self.widget_tl.winfo_width()
            ):
                x_pos = (
                    self.widget_tl.winfo_rootx()
                    + self.widget_tl.winfo_width()
                    - self.width
                )
            # If tooltip would go below bottom of main window or dialog
            # that widget is in, display it above the widget instead
            if (
                y_pos + self.height
                > self.widget_tl.winfo_rooty() + self.widget_tl.winfo_height()
            ):
                y_pos = self.widget.winfo_rooty() - self.height
        self.tooltip_window.geometry(f"+{x_pos}+{y_pos}")
        self.tooltip_window.deiconify()

    def destroy(self) -> None:
        """Destroy the ToolTip and unbind all the bindings."""
        try:
            if self.widget.winfo_exists():
                unbind_from(self.widget, "<Enter>", self.enter_bind)
                unbind_from(self.widget, "<Leave>", self.leave_bind)
                unbind_from(self.widget, "<ButtonRelease>", self.press_bind)
        except KeyError:
            pass  # OK if binding hasn't happened yet
        if self.tooltip_window is not None:
            self.tooltip_window.destroy()


def unbind_from(widget: tk.Widget, sequence: str, func_id: str) -> None:
    """Unbind function associated with `func_id`.

    Based on: https://github.com/python/cpython/issues/75666#issuecomment-1877547466
    Necessary due to long-standing bug in tkinter: when `unbind` is called
    all bindings to the given sequence are removed, not just the one associated
    with `func_id`.

    Args:
        widget: Widget to unbind from.
        sequence: Sequence function was bound to.
        func_id: Function ID returned by original `bind` call.

    """
    # Make dictionary of all bindings to seq
    bindings = {
        x.split()[1][3:]: x for x in widget.bind(sequence).splitlines() if x.strip()
    }
    # Delete the binding associated with `funcid`
    del bindings[func_id]
    # Re-bind all the other bindings to the widget
    widget.bind(sequence, "\n".join(list(bindings.values())))


def grab_focus(
    toplevel: tk.Toplevel | tk.Tk,
    focus_widget: tk.Widget | None = None,
    icon_deicon: bool = False,
) -> None:
    """Arcane calls to force window manager to put toplevel window
    to the front and make it active, optionally setting focus to
    specific widget.

    Args:
        toplevel: Toplevel widget to receive focus
        focus_widget: Optional widget within the toplevel tree to take keyboard focus
        icon_deicon: True if iconify/deiconify Windows hack required

    """
    toplevel.lift()
    if icon_deicon and is_windows():
        toplevel.iconify()
        toplevel.deiconify()
    toplevel.focus_force()
    if focus_widget is not None:
        focus_widget.focus_set()


def _cyclable_windows() -> list[str]:
    """Return Tk paths of windows user can cycle through: main window first,
    then the others, pinned or not, in a fixed order (i.e. not stacking order).
    Minimized windows are not included.

    Tk paths are used because a floated image viewer is a toplevel window to Tk,
    but tkinter still considers it to be a frame.
    """
    tk_call = root().tk.call
    child_order = {name: idx for idx, name in enumerate(root().children)}

    def sort_key(path: str) -> tuple[int, str]:
        return child_order.get(path.split(".")[1], -1), path

    windows = [
        path
        for path in map(str, root().tk.splitlist(tk_call("wm", "stackorder", ".")))
        # Exclude tooltips, etc.
        if not root().tk.getboolean(tk_call("wm", "overrideredirect", path))
    ]
    return sorted(windows, key=sort_key)


def focus_next_window(reverse: bool = False) -> str:
    """Move focus to the app's next window, including pinned dialogs.

    Pinning only affects stacking: pinned dialogs stay above the main window.

    Args:
        reverse: True to move to previous window instead.

    """
    tk_call = root().tk.call
    if tk_call("grab", "current"):
        return ""  # Modal dialog must keep focus
    windows = _cyclable_windows()
    if not windows:
        return ""
    focus = tk_call("focus")
    current = str(tk_call("winfo", "toplevel", focus)) if focus else ""
    if current in windows:
        step = -1 if reverse else 1
        new_window = windows[(windows.index(current) + step) % len(windows)]
    else:
        new_window = windows[0]

    def activate() -> None:
        if not tk_call("winfo", "exists", new_window):
            return
        # macOS won't raise a pinned dialog above other pinned dialogs, but
        # the most recently pinned is on top, so re-pin it.
        if master := tk_call("wm", "transient", new_window):
            tk_call("wm", "transient", new_window, "")
            tk_call("wm", "transient", new_window, master)
        tk_call("raise", new_window)
        # Return to the widget that last had focus in the window
        tk_call("focus", "-force", tk_call("focus", "-lastfor", new_window))

    if current and tk_call("winfo", "class", current) not in ("Toplevel", "Tk"):
        # A floated image viewer is really a frame, so can't have the app's menus.
        # Without the menu shortcut, macOS also does its own window cycling, so
        # wait for that to finish, then override it.
        root().after(50, activate)
    else:
        activate()
    return "break"


def bind_focus_next_window(widget: tk.Widget | tk.Toplevel) -> None:
    """Bind `focus_next_window` to appropriate keys for platform."""
    if is_mac():
        return
    widget.bind("<Control-Tab>", lambda _: focus_next_window())
    widget.bind("<Shift-Control-Tab>", lambda _: focus_next_window(reverse=True))
    # Rather than check is_x11, just try it. Then if in future a system
    # is X11 but uses Shift-Tab instead of ISO_Left_Tab, it'll work
    with contextlib.suppress(tk.TclError):
        widget.bind("<Control-ISO_Left_Tab>", lambda _: focus_next_window(reverse=True))


def mouse_bind(
    widget: tk.Widget | tk.Toplevel, event: str, callback: Callable[[tk.Event], object]
) -> None:
    """Bind mouse button callback to event on widget.

    If binding is to mouse button 3, then if on a Mac also bind
    to mouse-2 and Control-mouse-1 instead

    Args:
        widget: Widget to bind to
        event: Event string to trigger callback
        callback: Function to be called when event occurs

    """
    assert not event.startswith("<") and not event.endswith(">")
    # Convert to event format and handle Cmd/Ctrl
    _, event = process_accel(event)

    if is_mac() and (match := re.match(r"<(.*)3>", event)):
        button2 = f"<{match[1]}2>"
        widget.bind(button2, callback)
        control1 = f"<Control-{match[1]}1>"
        widget.bind(control1, callback)
    widget.bind(event, callback)


def handle_mouse_wheel(widget: tk.Widget, event: tk.Event, vertical: bool) -> None:
    """Cross platform scroll wheel event.

    Args:
        widget: Widget to be scrolled.
        event: Event containing scroll delta.
        vertical: True for vertical scroll, False for horizontal.

    """
    assert isinstance(widget, (tk.Canvas, tk.Text))
    scroll_func = widget.yview_scroll if vertical else widget.xview_scroll
    if is_windows():
        scroll_func(int(-1 * (event.delta / 120)), "units")
    elif is_mac():
        scroll_func(int(-1 * event.delta), "units")
    elif event.num == 4:
        scroll_func(-1, "units")
    elif event.num == 5:
        scroll_func(1, "units")


def bind_mouse_wheel(
    bind_widget: tk.Widget, scroll_widget: tk.Widget | None = None
) -> None:
    """Bind wheel events when the cursor enters the control.
    Necessary to use bind_all to catch events on bind_widget's children,
    hence the need to bind/unbind on Enter/Leave.
    """
    if scroll_widget is None:
        scroll_widget = bind_widget
    if is_x11():
        bind_widget.bind_all(
            "<Button-4>", lambda evt: handle_mouse_wheel(scroll_widget, evt, True)
        )
        bind_widget.bind_all(
            "<Button-5>", lambda evt: handle_mouse_wheel(scroll_widget, evt, True)
        )
        bind_widget.bind_all(
            "<Shift-Button-4>",
            lambda evt: handle_mouse_wheel(scroll_widget, evt, False),
        )
        bind_widget.bind_all(
            "<Shift-Button-5>",
            lambda evt: handle_mouse_wheel(scroll_widget, evt, False),
        )
    else:
        bind_widget.bind_all(
            "<MouseWheel>", lambda evt: handle_mouse_wheel(scroll_widget, evt, True)
        )
        bind_widget.bind_all(
            "<Shift-MouseWheel>",
            lambda evt: handle_mouse_wheel(scroll_widget, evt, False),
        )


def unbind_mouse_wheel(bind_widget: tk.Widget) -> None:
    """Unbind wheel events when the cursor enters the control.
    Necessary to use bind_all to catch events on bind_widget's children,
    hence the need to bind/unbind on Enter/Leave.
    """
    if is_x11():
        bind_widget.unbind_all("<Button-4>")
        bind_widget.unbind_all("<Button-5>")
        bind_widget.unbind_all("<Shift-Button-4>")
        bind_widget.unbind_all("<Shift-Button-5>")
    else:
        bind_widget.unbind_all("<MouseWheel>")
        bind_widget.unbind_all("<Shift-MouseWheel>")


# For convenient access, store the single Style instance here,
# with a function to set/query it.
# Also store the default colors for a Text widget that are not
# altered by the default themes.
_SINGLE_STYLE = None


class ThemedStyle(ttk.Style):
    """Tk9-safe version of ttk.Style."""

    def theme_use(self, themename: str | None = None) -> str | None:  # ty: ignore[incompatible-method-override]
        """Overridden, to avoid crash with Tk9.

        If themename is None, returns the theme in use, otherwise, set
        the current theme to themename, refreshes all widgets and emits
        a <<ThemeChanged>> event.
        """
        if themename is None:
            # OLD CODE
            # # Starting on Tk 8.6, checking this global is no longer needed
            # # since it allows doing self.tk.call(self._name, "theme", "use")
            # return self.tk.eval("return $ttk::currentTheme")

            # NEW CODE
            # Above line fails with Tk9, since $ttk::currentTheme doesn't exist,
            # so replaced with line below as suggested in above comment.
            return self.tk.call(self._name, "theme", "use")  # ty: ignore[missing-attribute]
        try:
            super().theme_use(themename)
        except tk.TclError:
            try:
                root().after(500, lambda: None)
                super().theme_use(themename)  # Try again - it occasionally fails
            except tk.TclError:
                super().theme_use("default")
        fg = self.lookup("TButton", "foreground")
        if fg:
            self.map("TButton", focuscolor=[("focus", fg)])
            self.map("TCheckbutton", focuscolor=[("focus", fg)])
            self.map("TRadiobutton", focuscolor=[("focus", fg)])
            self.map("TCombobox", focuscolor=[("focus", fg)])
            self.map("TEntry", focuscolor=[("focus", fg)])
        # Some themes have no border on LabelFrames - force one
        if not self.lookup("TLabelframe", "borderwidth"):
            self.configure("TLabelframe", borderwidth="2", relief=tk.GROOVE)
        return None

    def is_dark_theme(self) -> bool:
        """Returns True if theme is a dark one."""
        os_mode = darkdetect.theme()
        tk_theme = self.theme_use()
        if tk_theme in ("black", "equilux"):
            return True
        # Mac "aqua" theme reflects OS Dark/Light setting, so if OS
        # is "Dark" then "aqua" theme is a dark theme.
        return bool(is_mac() and tk_theme == "aqua" and os_mode == "Dark")


def themed_style(style: ThemedStyle | None = None) -> ThemedStyle:
    """Store and return the single Style object."""
    global _SINGLE_STYLE
    if style is not None:
        assert _SINGLE_STYLE is None
        _SINGLE_STYLE = style
    assert _SINGLE_STYLE is not None
    return _SINGLE_STYLE


# Keep track of which Text/Entry widget of interest last had focus.
# "Of interest" means those we might want to paste special characters into,
# e.g. main text widget, search dialog fields, etc., but not the entry field
# in dialogs like Compose Sequence (which are used to create the special
# characters).

_TEXT_FOCUS_WIDGET: tk.Widget | None = None


def register_focus_widget(widget: ttk.Entry | tk.Text) -> None:
    """Register a widget as being "of interest", i.e. to track when it gets focus.

    Args:
        widget: The widget whose focus is to be tracked.

    """
    global _TEXT_FOCUS_WIDGET
    assert isinstance(widget, (ttk.Entry, tk.Text))

    def set_focus_widget(event: tk.Event) -> None:
        """Store the widget that triggered the event."""
        global _TEXT_FOCUS_WIDGET
        assert isinstance(event.widget, tk.Widget)
        _TEXT_FOCUS_WIDGET = event.widget

    widget.bind("<FocusIn>", set_focus_widget, add=True)
    if _TEXT_FOCUS_WIDGET is None:
        _TEXT_FOCUS_WIDGET = widget


def focus_in_focus_widget() -> None:
    """Return focus to the text/entry widget of interest where characters get inserted
    by `insert_in_focus_widget`.

    This is useful if a dialog was popped from the status/tool bar, rather than leaving
    focus there.
    """
    if _TEXT_FOCUS_WIDGET is None or not _TEXT_FOCUS_WIDGET.winfo_exists():
        return
    _TEXT_FOCUS_WIDGET.focus_set()


def insert_in_focus_widget(string: str) -> None:
    """Insert given string in the text/entry widget of interest that most recently had focus.

    Args:
        string: String to be inserted.

    """
    if _TEXT_FOCUS_WIDGET is None or not _TEXT_FOCUS_WIDGET.winfo_exists():
        return
    assert isinstance(_TEXT_FOCUS_WIDGET, (ttk.Entry, tk.Text))

    if isinstance(_TEXT_FOCUS_WIDGET, tk.Text):
        sel_ranges = _TEXT_FOCUS_WIDGET.tag_ranges("sel")
        if sel_ranges:
            _TEXT_FOCUS_WIDGET.mark_set(tk.INSERT, sel_ranges[0])
            _TEXT_FOCUS_WIDGET.delete(sel_ranges[0], sel_ranges[1])
            _TEXT_FOCUS_WIDGET.tag_remove("sel", "1.0", tk.END)
    elif isinstance(_TEXT_FOCUS_WIDGET, ttk.Entry):
        if _TEXT_FOCUS_WIDGET.selection_present():
            _TEXT_FOCUS_WIDGET.delete("sel.first", "sel.last")
    _TEXT_FOCUS_WIDGET.insert(tk.INSERT, string)


def focus_next_widget(event: tk.Event) -> str:
    """Focus on next widget, as a <Tab> keystroke would."""
    next_w = event.widget.tk_focusNext()
    if next_w is not None:
        next_w.focus_set()
    return "break"


def focus_prev_widget(event: tk.Event) -> str:
    """Focus on previous widget, as a <Shift-Tab> keystroke would."""
    prev_w = event.widget.tk_focusPrev()
    if prev_w is not None:
        prev_w.focus_set()
    return "break"


def bind_shift_tab(widget: tk.Widget, func: Callable) -> None:
    """Bind `Shift-Tab` to func, including on Linux where sequence
    is `ISO_Left_Tab` if using X11.
    """
    widget.bind("<Shift-Tab>", func)
    # Rather than check is_x11, just try it. Then if in future a system
    # is X11 but uses Shift-Tab instead of ISO_Left_Tab, it'll work
    with contextlib.suppress(tk.TclError):
        widget.bind("<ISO_Left_Tab>", func)


class Busy:
    """Class to allow program to indicate to user that it is busy.

    1. Change the busy label (registered via `busy_widget_setup`) to say "Working".
    2. Change the mouse cursor to "watch" (widgets registered via `busy_cursor_setup`).
    """

    BUSY_DELAY = 500  # Suggested time delay before setting unbusy
    _busy_widget: ttk.Label | None = None
    _busy_widget_cursors: ClassVar[dict[tk.Widget | tk.Tk | tk.Toplevel, str]] = {}

    @classmethod
    def busy_widget_setup(cls, widget: ttk.Label) -> None:
        """Register the label widget that will show if process is busy.

        Args:
            widget: The label widget to use to show busyness.

        """
        assert Busy._busy_widget is None
        Busy._busy_widget = widget

    @classmethod
    def busy(cls) -> None:
        """Tell the user the process is busy.

        1. Change the busy label to say "Working".
        2. Change the mouse cursor to "watch".

        It is safe to call `busy` more than once during an operation.
        Before control returns to the user, `unbusy` must be called.

        Note that calling this method can force the end of an undo block, so
        this method should be called before `undo_block_begin`.

        """
        assert Busy._busy_widget is not None
        Busy._busy_widget.config(text="Working")
        Busy._busy_widget.update()

        def register_children(widget: tk.Widget | tk.Tk | tk.Toplevel) -> None:
            """Register the given widget & all its children by calling
            itself recursively.

            Args:
                widget: Widget to register.

            """
            # No need to register tooltips & menus  (nor their children).
            if isinstance(widget, (ToolTip, tk.Menu)):
                return
            # Don't re-register widgets, because first call will likely have the default cursor.
            # Also, No need to register frames, but do register their children
            if widget not in Busy._busy_widget_cursors and not isinstance(
                widget, ttk.Frame
            ):
                Busy._busy_widget_cursors[widget] = widget["cursor"]

            for child in widget.winfo_children():
                register_children(child)

        # Assume the "busy widget" is in the root window.
        register_children(Busy._busy_widget.winfo_toplevel())
        Busy._busy_set_cursors("watch")

    @classmethod
    def unbusy(cls) -> None:
        """Tell the user the process is no longer busy."""
        assert Busy._busy_widget is not None
        Busy._busy_widget.config(text="")
        Busy._busy_set_cursors("")

    @classmethod
    def _busy_set_cursors(cls, cursor: str) -> None:
        """Set/restore the cursor for the registered widgets.

        Args:
            cursor: Which cursor to use; empty string to restore defaults.

        """
        for widget in list(Busy._busy_widget_cursors.keys()):
            if widget.winfo_exists():
                widget["cursor"] = cursor or Busy._busy_widget_cursors[widget]
            else:
                # Remove old widgets from register
                with contextlib.suppress(
                    KeyError
                ):  # OK if widget has already been removed
                    del Busy._busy_widget_cursors[widget]


class ScrollableFrame(ttk.Frame):
    """A scrollable ttk.Frame."""

    def __init__(self, parent: tk.Widget, *args: Any, **kwargs: Any) -> None:
        """Initialize scrollable frame."""
        # Create a containing frame (not visible to the user of this widget)
        self._container = ttk.Frame(parent)
        self._container.grid(row=0, column=0, sticky="NSEW")
        self._container.columnconfigure(0, weight=1)
        self._container.rowconfigure(0, weight=1)

        # Initialize the visible frame (the one user interacts with)
        self.canvas = tk.Canvas(self._container, highlightthickness=0)
        self._v_scrollbar = ttk.Scrollbar(
            self._container, orient="vertical", command=self.canvas.yview
        )
        self._h_scrollbar = ttk.Scrollbar(
            self._container, orient="horizontal", command=self.canvas.xview
        )

        # Call ttk.Frame.__init__ with the internal scrollable frame as self
        super().__init__(self.canvas, *args, **kwargs)
        self._bg = str(ttk.Style().lookup(self["style"], "background"))
        self.canvas["background"] = self._bg

        # Put self (the scrollable frame) into the canvas
        self.canvas.create_window((0, 0), window=self, anchor="nw")

        # Scroll configuration
        self.canvas.configure(yscrollcommand=self._v_scrollbar.set)
        self.canvas.configure(xscrollcommand=self._h_scrollbar.set)

        # Grid everything
        self.canvas.grid(column=0, row=0, sticky="NSEW")
        self._v_scrollbar.grid(column=1, row=0, sticky="NS")
        self._h_scrollbar.grid(column=0, row=1, sticky="EW")

        # Bind scroll region and mouse entry
        self.bind(
            "<Configure>",
            lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")),
        )
        self.canvas.bind("<Enter>", lambda _: bind_mouse_wheel(self.canvas))
        self.canvas.bind("<Leave>", lambda _: unbind_mouse_wheel(self.canvas))

        def set_bg(_: tk.Event) -> None:
            """Set the Canvas to have the same background as the Frame whenever
            the theme is changed.
            """
            bg = themed_style().lookup("TFrame", "background")
            self.canvas["background"] = bg

        self.bind("<<ThemeChanged>>", set_bg)

    def grid(self, *args: Any, **kwargs: Any) -> None:
        """Delegate grid to the container."""
        self._container.grid(*args, **kwargs)

    def reset_scroll(self) -> None:
        """Scroll canvas to top left position."""
        self.canvas.xview_moveto(0.0)
        self.canvas.yview_moveto(0.0)


# Note this is not derived from our TopLevel dialog
class AskStringDialog(tk.Toplevel):
    """Replacement for simpledialog.askstring.

    The simpledialog doesn't respect dark mode on Windows, and the integer
    version of it interprets "010" as octal for "8".
    """

    def __init__(
        self,
        parent: tk.Widget | tk.Toplevel,
        title: str,
        prompt: str,
        integer: bool = False,
        default: str = "",
    ) -> None:
        """Initialize AskString Dialog.

        Args:
            parent: Parent widget.
            title: Dialog title.
            prompt: Prompt string for user.
            integer: Set True if an integer is required.
            default: Default value to show in dialog when created.

        """
        super().__init__(parent)
        self.withdraw()
        self.title(title)
        self.transient(parent)  # ty: ignore[no-matching-overload]
        self.resizable(False, False)

        self.result: str | None = None

        frame = ttk.Frame(self, padding=10)
        frame.grid(sticky="nsew")

        ttk.Label(frame, text=prompt).grid(row=0, column=0, sticky="w")

        self.entry = ttk.Entry(
            frame,
            width=20,
            validate="key" if integer else "none",
            validatecommand=(
                (self.register(self._validate_digits), "%P") if integer else ""
            ),
        )
        self.entry.grid(row=1, column=0, pady=5)
        self.entry.insert(0, default)
        self.entry.selection_range(0, tk.END)

        button_frame = ttk.Frame(frame)
        button_frame.grid(row=2, column=0)

        ttk.Button(button_frame, text="OK", command=self.ok).grid(
            row=0, column=0, padx=(0, 5)
        )
        ttk.Button(button_frame, text="Cancel", command=self.cancel).grid(
            row=0, column=1
        )

        self.bind("<Return>", lambda e: self.ok())
        self.bind("<Escape>", lambda e: self.cancel())

        self.protocol("WM_DELETE_WINDOW", self.cancel)

        # Centre over parent
        self.update_idletasks()
        x = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_width()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_height()) // 2
        self.geometry(f"+{x}+{y}")

        # Show dialog now it's centered & wait for it to be visible before grabbing
        # because Linux doesn't like grabbing when it's not visible
        self.deiconify()
        self.wait_visibility()
        self.grab_set()

        self.entry.focus_set()
        self.wait_window(self)

    def ok(self) -> None:
        """Handle OK button."""
        self.result = self.entry.get()
        self.destroy()

    def cancel(self) -> None:
        """Handle Cancel button."""
        self.result = None
        self.destroy()

    def _validate_digits(self, proposed: str) -> bool:
        """Validate string - must be all digits, or empty."""
        return proposed.isdigit() or proposed == ""


def askstring(
    parent: tk.Widget | tk.Toplevel, title: str, prompt: str, default: str = ""
) -> str | None:
    """Show dialog to get string from user."""
    dialog = AskStringDialog(parent, title, prompt, default=default)
    return dialog.result


def askinteger(parent: tk.Widget | tk.Toplevel, title: str, prompt: str) -> int | None:
    """Show dialog to get integer from user."""
    dialog = AskStringDialog(parent, title, prompt, integer=True)
    if dialog.result is None:
        return None
    return int(dialog.result)


def init_global_font() -> None:
    """Initialize the global font to match the default system font for labels or
    the values from preferences.
    """
    global GLOBAL_FONT, DEFAULT_FONT
    temp_label = tk.Label()
    DEFAULT_FONT = tk_font.nametofont(temp_label["font"])
    temp_label.destroy()
    GLOBAL_FONT = tk_font.Font(name=GLOBAL_FONT_NAME)
    if preferences.get(PrefKey.GLOBAL_FONT_FAMILY) == "":
        preferences.set(PrefKey.GLOBAL_FONT_FAMILY, DEFAULT_FONT.cget("family"))
    if preferences.get(PrefKey.GLOBAL_FONT_SIZE) < 0:
        preferences.set(PrefKey.GLOBAL_FONT_SIZE, DEFAULT_FONT.cget("size"))
    set_global_font()
    root().option_add("*font", GLOBAL_FONT_NAME)


def set_global_font() -> None:
    """Set the global font to match the default system font for labels or
    the values from preferences.
    """
    assert GLOBAL_FONT is not None and DEFAULT_FONT is not None
    if preferences.get(PrefKey.GLOBAL_FONT_SYSTEM):
        GLOBAL_FONT.config(
            family=DEFAULT_FONT.cget("family"),
            size=DEFAULT_FONT.cget("size"),
            weight=DEFAULT_FONT.cget("weight"),
        )
    else:
        GLOBAL_FONT.config(
            family=preferences.get(PrefKey.GLOBAL_FONT_FAMILY),
            size=preferences.get(PrefKey.GLOBAL_FONT_SIZE),
            weight=DEFAULT_FONT.cget("weight"),
        )


def get_global_font() -> tk_font.Font:
    """Return global font."""
    assert GLOBAL_FONT is not None
    return GLOBAL_FONT


def is_tk9() -> bool:
    """Return True if Tcl/Tk >= 9."""
    return Version(root().call("info", "patchlevel")) >= Version("9")
