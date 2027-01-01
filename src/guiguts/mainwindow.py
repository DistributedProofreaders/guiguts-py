"""Define key components of main window."""

import contextlib
import importlib.resources
import logging
import os.path
import shlex
import subprocess
import time
import tkinter as tk
import urllib.parse
from collections.abc import Callable
from enum import Enum, auto
from pathlib import Path
from string import ascii_uppercase
from tkinter import EventType, messagebox, ttk
from typing import Any, cast

import regex as re
from PIL import Image, ImageChops, ImageOps, ImageTk

from guiguts.data import icons
from guiguts.maintext import (
    MainText,
    MenuMetadata,
    ScrolledReadOnlyText,
    add_text_context_menu,
    maintext,
    menubar_metadata,
)
from guiguts.preferences import PersistentBoolean, PrefKey, preferences
from guiguts.root import Root, disable_macos_native_fullscreen, root
from guiguts.utilities import (
    bell_set_callback,
    folder_dir_str,
    is_mac,
    is_windows,
    is_x11,
    process_accel,
    sound_bell,
)
from guiguts.widgets import (
    Busy,
    FileDialog,
    ThemedStyle,
    ToolTip,
    ToplevelDialog,
    TreeviewList,
    bind_focus_next_window,
    bind_shift_tab,
    focus_next_widget,
    focus_prev_widget,
    init_global_font,
    mouse_bind,
    themed_style,
)

logger = logging.getLogger(__package__)

TEXTIMAGE_WINDOW_ROW = 0
TEXTIMAGE_WINDOW_COL = 0
SEPARATOR_ROW = 1
SEPARATOR_COL = 0
STATUS_ROW = 2
STATUS_COL = 0
MIN_PANE_WIDTH = 20


class CustomMenuDialog(ToplevelDialog):
    """A dialog to customize the Custom menu."""

    manual_page = "Custom_Menu"
    filename = ""
    recreate_menus_callback: Callable | None = None

    def __init__(self, menu: MenuMetadata) -> None:
        """Initialize the Custom Menu dialog.

        Args:
            menu: The Custom menu.

        """
        super().__init__("Customize Menu")
        self.menu = menu
        # Stored in prefs file as list of [label, command] pairs
        self.menu_entries: list[list[str]] = preferences.get(
            PrefKey.CUSTOM_MENU_ENTRIES
        )

        # Treeview Frame with border
        treeview_frame = ttk.Frame(
            self.top_frame, padding=5, borderwidth=1, relief=tk.GROOVE
        )
        treeview_frame.grid(row=0, column=0, pady=5, padx=5, sticky="NSEW")

        # Treeview setup with scrollbar
        self.list = TreeviewList(
            treeview_frame,
            columns=("Label", "Command"),
        )
        self.list.heading("Label", text="Label")
        self.list.column("Label", minwidth=10, width=200)
        self.list.heading("Command", text="Command")
        self.list.column("Command", minwidth=10, width=500)
        self.list.grid(row=0, column=0, sticky="NSEW")

        scrollbar = ttk.Scrollbar(
            treeview_frame, orient="vertical", command=self.list.yview
        )
        self.list.configure(yscrollcommand=scrollbar.set)
        scrollbar.grid(row=0, column=1, sticky="ns")

        treeview_frame.grid_columnconfigure(0, weight=1)
        treeview_frame.grid_rowconfigure(0, weight=1)

        # Move Up and Move Down Buttons
        move_button_frame = ttk.Frame(self.top_frame)
        move_button_frame.grid(row=1, column=0, pady=5)

        ttk.Button(
            move_button_frame,
            text="Move Up",
            command=lambda: self.move_up_down(-1),
        ).grid(row=0, column=0, padx=2)
        ttk.Button(
            move_button_frame,
            text="Move Down",
            command=lambda: self.move_up_down(1),
        ).grid(row=0, column=1, padx=2)

        # Edit LabelFrame
        edit_frame = ttk.LabelFrame(self.top_frame, padding=3, text="Edit")
        edit_frame.grid(row=2, column=0, pady=5, padx=5, sticky="NSEW")
        edit_frame.columnconfigure(1, weight=1)

        ttk.Label(edit_frame, text="Label:").grid(
            row=0, column=0, padx=5, pady=2, sticky="NSE"
        )
        self.label_entry = ttk.Entry(edit_frame)
        self.label_entry.grid(row=0, column=1, padx=5, pady=2, sticky="NSEW")

        ttk.Label(edit_frame, text="Command:").grid(
            row=1, column=0, padx=5, pady=2, sticky="NSE"
        )
        self.command_entry = ttk.Entry(edit_frame)
        self.command_entry.grid(row=1, column=1, padx=5, pady=2, sticky="NSEW")

        # Buttons inside Edit LabelFrame
        button_frame = ttk.Frame(edit_frame)
        button_frame.grid(row=2, column=0, columnspan=2, pady=5)

        ttk.Button(button_frame, text="Add Entry", command=self.add_entry).grid(
            row=0, column=0, padx=2
        )
        ttk.Button(
            button_frame,
            text="Update Entry",
            command=self.update_entry,
        ).grid(row=0, column=1, padx=2)
        ttk.Button(
            button_frame,
            text="Remove Entry",
            command=self.remove_entry,
        ).grid(row=0, column=2, padx=2)

        # Help LabelFrame
        start_open = "start" if is_windows() else "open" if is_mac() else "xdg-open"
        help_frame = ttk.LabelFrame(self.top_frame, padding=3, text="Help")
        help_frame.grid(row=3, column=0, pady=5, padx=5, sticky="NSEW")
        help_frame.columnconfigure(0, weight=1)
        given_app_str = "" if is_x11() else ", or a given app,"
        help_label = ttk.Label(
            help_frame,
            text=f"""\
The command for each menu entry may be an app on your computer, or the "{start_open}" command. \
Typically, "{start_open}" will use the default app{given_app_str} to open the given file type. \
Alternatively, if a URL is given with no command, it will be displayed using your default \
browser via "{start_open}". To use a different browser, specify that browser as part of your command. \
Enclose commands or filenames that may contain spaces in "double quotes".

The following variables are available for use in commands:
$d: current project {folder_dir_str(lowercase=True)}
$f: full pathname of the current File
$p: Png name of current image, e.g. 007 for 007.png
$s: Sequence number of current page, e.g. 7 for 7th png, regardless of numbering
$t: selected text with HTML tags stripped (only the first line if column selection)
$u: Unicode codepoint of current character from status bar, e.g. "0041" for capital A.

To assist in opening a hi-res scan for the current page, $s can also be given an offset, \
e.g. $(s+7) would give 12 for the 5th png.
""",
        )
        help_label.grid(row=0, column=0, padx=5, pady=2, sticky="NSEW")
        help_label.bind(
            "<Configure>",
            lambda e: help_label.config(wraplength=help_label.winfo_width() - 20),
        )

        self.list.bind("<<TreeviewSelect>>", self.on_select)
        self.list.bind("<Down>", lambda _: self.change_selection(1))
        self.list.bind("<Up>", lambda _: self.change_selection(-1))
        self.save_and_refresh()
        self.list.focus_force()

    @classmethod
    def rewrite_custom_menu(cls, menu: MenuMetadata) -> None:
        """Rewrite the Custom menu, given as an argument."""

        def subst_in_token(token: str) -> str:
            """Substitute values for "variables" in token.
            $f: full pathname of file
            $p: png name of current image
            $s: sequence number of current page from start of file
            $t: selected text (only first part if column selection)
            $u: unicode codepoint of current char.

            Args:
                token: The token to make substitutions in.

            Returns:
                Substituted token.

            """
            # Png file name
            token = token.replace("$p", maintext().get_current_image_name())
            # Text/HTML file name
            token = token.replace("$f", cls.filename)
            # Current project directory name
            token = token.replace("$d", os.path.dirname(cls.filename))
            # Offset png sequence number
            token = re.sub(
                r"\$\(s(-|\+)(\d+)\)",
                lambda m: str(
                    sequence_number() + (int(m[2]) if m[1] == "+" else -int(m[2]))
                ),
                token,
            )
            # Non-offset png sequence number
            token = token.replace("$s", str(sequence_number()))
            # Selected text, strip HTML tags, consolidate whitespace
            seltext = re.sub(
                r"\s+", " ", re.sub(r"<[^>]+>", "", maintext().selected_text())
            )
            # Escape URL special chars only if token is a URL
            if token.startswith("http"):
                seltext = urllib.parse.quote(seltext)
            token = token.replace("$t", seltext)

            # Unicode codepoint of current char (single selected char, or char following cursor)
            cur = maintext().current_character()
            token = token.replace("$u", f"{ord(cur):04x}" if cur else "")
            return token

        def sequence_number() -> int:
            """Return sequence number of current page."""
            sequence_number = 0
            cur_pos = maintext().get_insert_index().index()
            mark = "1.0"
            while mark := maintext().page_mark_next(mark):
                if maintext().compare(mark, ">", cur_pos):
                    break
                sequence_number += 1
            return max(1, sequence_number)

        def run_command(cmd_string: str) -> None:
            """Run command in subprocess. Copes with command containing
            quoted strings.

            Args:
                cmd_string: Command as single string.

            """
            cmd = shlex.split(cmd_string)
            if not cmd:
                return
            # Check if tokens require substitutions
            for itok, token in enumerate(cmd):
                cmd[itok] = subst_in_token(token)

            # If first token is a URL, insert `open`/`start`
            if cmd[0].startswith("http"):
                cmd.insert(
                    0, "start" if is_windows() else "open" if is_mac() else "xdg-open"
                )

            shell = False
            creationflags = 0
            run_func: Callable = subprocess.run
            # Windows needs shell and a dummy arg with `start` command
            if is_windows() and cmd[0] == "start":
                cmd.insert(1, "")
                shell = True
                # `&` in URLs need escaping with `^` for the shell in Windows
                for itok, token in enumerate(cmd):
                    if token.startswith("http"):
                        cmd[itok] = token.replace("&", "^&")

            # Linux/Windows using app name rather than `open`/`start`
            # need `Popen` instead of `run` to avoid blocking
            if not is_mac() and cmd[0] not in ("start", "xdg-open"):
                run_func = subprocess.Popen
                # Windows needs a new console window to run command in
                if is_windows():
                    creationflags = subprocess.CREATE_NEW_CONSOLE

            # Run from project directory if there is one
            proj_dir = os.path.dirname(cls.filename)
            cwd = proj_dir if os.path.isdir(proj_dir) else None
            try:
                run_func(cmd, shell=shell, creationflags=creationflags, cwd=cwd)
            except OSError:
                logger.error(f"Unable to execute {cmd_string}")

        def add_custom_button(count: int, entry: list[str]) -> None:
            # 1 - 9 have numbers (& Alt-key shorcuts)
            if count < 10:
                count_str = f"~{count}: "
            # 10 - 34 have letters. Omit Z for use in "Customi~ze Menu" button
            elif count - 10 < len(ascii_uppercase) - 1:
                count_str = f"~{ascii_uppercase[count - 10]}: "
            else:
                count_str = ""
            menu.add_button(
                f"{count_str}{entry[0]}",
                lambda: run_command(entry[1]),
                add_to_command_palette=False,
            )

        menu.entries = []
        for count, entry in enumerate(
            preferences.get(PrefKey.CUSTOM_MENU_ENTRIES), start=1
        ):
            add_custom_button(count, entry)
        menu.add_separator()
        menu.add_button(
            "Customi~ze Menu",
            lambda: CustomMenuDialog.show_dialog(menu=menu),
        )

    @classmethod
    def store_filename(cls, filename: str) -> None:
        """Store current filename in class variable."""
        cls.filename = filename

    @classmethod
    def store_recreate_menus_callback(cls, callback: Callable) -> None:
        """Store function to be called to recreate menus."""
        cls.recreate_menus_callback = callback

    def move_up_down(self, direction: int) -> None:
        """Move the selected entry up/down in the list.

        Args:
            direction: +1 for down, -1 for up.

        """
        selected_item = self.list.selection()
        if not selected_item:
            return
        index = self.list.index(selected_item[0])
        new_index = index + direction
        if 0 <= index < len(self.menu_entries) and 0 <= new_index < len(
            self.menu_entries
        ):
            self.menu_entries[index], self.menu_entries[new_index] = (
                self.menu_entries[new_index],
                self.menu_entries[index],
            )
            self.save_and_refresh()
            self.list.select_and_focus_by_index(index + direction)

    def save_and_refresh(self) -> None:
        """Save entries in Prefs, reconfigure the Custom menu, and
        refresh the dialog view of the custom entries.
        """
        try:
            sel_index = self.list.index(self.list.selection()[0])
        except IndexError:
            sel_index = 0

        # Refresh the list
        self.list.delete(*self.list.get_children())
        for entry in self.menu_entries:
            self.list.insert("", tk.END, values=entry)
        if sel_index >= len(self.menu_entries):
            sel_index = len(self.menu_entries) - 1
        if sel_index >= 0:
            self.list.select_and_focus_by_index(sel_index)

        # Save to prefs file
        preferences.set(PrefKey.CUSTOM_MENU_ENTRIES, self.menu_entries)

        # Rewrite the menu
        self.rewrite_custom_menu(self.menu)
        assert CustomMenuDialog.recreate_menus_callback is not None
        CustomMenuDialog.recreate_menus_callback()

    def change_selection(self, direction: int) -> str:
        """Change which is the selected entry in the list.

        Args:
            direction: +1 to move down, -1 to move up.

        """
        current_selection = self.list.selection()
        if current_selection:
            list_len = len(self.list.get_children())
            current_index = self.list.index(current_selection[0])
            new_index = current_index + direction
            if 0 <= new_index < list_len:
                self.list.select_and_focus_by_index(new_index)
        return "break"

    def add_entry(self) -> None:
        """Add an entry to the list."""
        label: str = self.label_entry.get().strip()
        command: str = self.command_entry.get().strip()
        if label and command:
            self.menu_entries.append([label, command])
            self.save_and_refresh()
            iid = self.list.get_children()[-1]
            self.list.selection_set(iid)

    def update_entry(self) -> None:
        """Update the current entry in the list."""
        selected_item = self.list.selection()
        if not selected_item:
            return
        index: int = self.list.index(selected_item[0])
        self.menu_entries[index] = [
            self.label_entry.get().strip(),
            self.command_entry.get().strip(),
        ]
        self.save_and_refresh()

    def remove_entry(self) -> None:
        """Remove the current entry from the list."""
        selected_item = self.list.selection()
        if not selected_item:
            return
        index: int = self.list.index(selected_item[0])
        del self.menu_entries[index]
        self.save_and_refresh()

    def on_select(self, _: tk.Event) -> None:
        """Display the values for the current entry."""
        selected_item = self.list.selection()
        if selected_item:
            values = cast(tuple[str, ...], self.list.item(selected_item[0], "values"))
            self.label_entry.delete(0, tk.END)
            self.label_entry.insert(0, values[0])
            self.command_entry.delete(0, tk.END)
            self.command_entry.insert(0, values[1])


class AutoImageState(Enum):
    """Enum class to store AutoImage states to facilitate pausing
    and restarting AutoImage when needed.
    """

    NORMAL = auto()
    PAUSED = auto()
    RESTARTING = auto()


class MainImage(tk.Frame):
    """MainImage is a Frame, containing a Canvas which can display a png/jpeg file.

    Also contains scrollbars, and can be scrolled with mousewheel (vertically),
    Shift-mousewheel (horizontally) and zoomed with Control-mousewheel.

    MainImage can be docked or floating. Floating is not supported with ttk.Frame,
    hence inherits from tk.Frame.

    Attributes:
        hbar: Horizontal scrollbar.
        vbar: Vertical scrollbar.
        canvas: Canvas widget.
        image: Whole loaded image (or None)
        image_scale: Zoom scale at which image should be drawn.
        scale_delta: Ratio to multiply/divide scale when Control-scrolling mouse wheel.

    """

    def __init__(
        self,
        parent: tk.PanedWindow,
        hide_func: Callable[[], None],
        float_func: Callable[[], None],
        dock_func: Callable[[], None],
    ) -> None:
        """Initialize the MainImage to contain an empty Canvas with scrollbars.

        Args:
            parent: Parent widget for Frame creation.
            hide_func: Function to hide the image viewer.
            float_func: Function to float the image viewer.
            dock_func: Function to dock the image viewer.

        """
        tk.Frame.__init__(self, parent, name=" Image Viewer")
        self.parent = parent
        self.hide_func = hide_func
        self.float_func = float_func
        self.dock_func = dock_func
        self.allow_geometry_storage = False
        self.short_name = ""
        self.short_name_label = tk.StringVar(self, "<no image>")
        self.rotation_details: dict[str, int] = {}
        self.image_dir = ""
        self.proj_filename = ""
        self.grayscale = True

        # Introduce an apparently superfluous Frame to contain everything.
        # This is because when MainImage is undocked, Tk converts it to a
        # Toplevel widget. Any bindings on the MainImage are then reapplied
        # to the Toplevel widget, and Toplevel widgets apply their bindings
        # to all their children. So an Enter/Leave binding on MainImage would
        # cause an Enter/Leave to trigger when the mouse enters/leaves a button,
        # for example. Binding to top_frame instead means that the binding
        # doesn't get reapplied to the Toplevel widget, and it continues to
        # behave as required.
        top_frame = ttk.Frame(self)
        top_frame.grid(row=0, column=0, columnspan=2, sticky="NSEW")
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        control_frame = ttk.Frame(top_frame)
        control_frame.grid(row=0, column=0, columnspan=2, sticky="NSEW")
        control_frame.columnconfigure(9, weight=1)

        min_button_width = 1 if is_mac() else 2

        self.prev_img_button = ttk.Button(
            control_frame,
            text="<",
            width=min_button_width,
            command=lambda: self.next_image(reverse=True),
        )
        self.prev_img_button.grid(row=0, column=0, sticky="NSEW")
        ToolTip(self.prev_img_button, msg="Previous image")

        self.next_img_button = ttk.Button(
            control_frame,
            text=">",
            width=min_button_width,
            command=self.next_image,
        )
        self.next_img_button.grid(row=0, column=1, sticky="NSEW")
        ToolTip(self.next_img_button, msg="Next image")

        ttk.Label(control_frame, textvariable=self.short_name_label).grid(
            row=0, column=2, sticky="NSEW", padx=5
        )
        self.browse_btn = ttk.Button(
            control_frame,
            text="📂",
            width=min_button_width + 1 if is_mac() else min_button_width,
            command=self.browse,
        )
        self.browse_btn.grid(row=0, column=3, sticky="NSEW")
        ToolTip(self.browse_btn, msg="Load an image file")

        self.zoom_in_btn = ttk.Button(
            control_frame,
            text="+",
            width=min_button_width,
            command=lambda: self.image_zoom(zoom_in=True),
        )
        self.zoom_in_btn.grid(row=0, column=4, sticky="NSEW", padx=(10, 0))
        ToolTip(self.zoom_in_btn, msg="Zoom in")

        self.zoom_out_btn = ttk.Button(
            control_frame,
            text="-",
            width=min_button_width,
            command=lambda: self.image_zoom(zoom_in=False),
        )
        self.zoom_out_btn.grid(row=0, column=5, sticky="NSEW")
        ToolTip(self.zoom_out_btn, msg="Zoom out")

        self.rotate_btn = ttk.Button(
            control_frame,
            text="↺",
            width=min_button_width + 1 if is_mac() else min_button_width,
            command=self.rotate,
        )
        self.rotate_btn.grid(row=0, column=6, sticky="NSEW", padx=(10, 0))
        ToolTip(self.rotate_btn, msg="Rotate 90º counter-clockwise")

        self.ftw_btn = ttk.Checkbutton(
            control_frame,
            text="Fit ←→",
            variable=PersistentBoolean(PrefKey.IMAGE_AUTOFIT_WIDTH),
        )
        self.ftw_btn.grid(row=0, column=7, sticky="NSEW", padx=(10, 0))
        ToolTip(self.ftw_btn, msg="Fit image to viewer width")

        self.fth_btn = ttk.Checkbutton(
            control_frame,
            text="Fit ↑↓",
            variable=PersistentBoolean(PrefKey.IMAGE_AUTOFIT_HEIGHT),
        )
        self.fth_btn.grid(row=0, column=8, sticky="NSEW", padx=(10, 0))
        ToolTip(self.fth_btn, msg="Fit image to viewer height")

        self.invert_btn = ttk.Checkbutton(
            control_frame,
            text="Invert",
            command=self.show_image,
            variable=PersistentBoolean(PrefKey.IMAGE_INVERT),
        )
        self.invert_btn.grid(row=0, column=9, sticky="NSEW", padx=(10, 0))
        ToolTip(self.invert_btn, msg="Invert image colors")

        self.dock_btn = ttk.Checkbutton(
            control_frame,
            text="Dock",
            command=self.set_image_docking,
            variable=PersistentBoolean(PrefKey.IMAGE_WINDOW_DOCKED),
        )
        self.dock_btn.grid(row=0, column=10, sticky="NSEW", padx=(10, 0))
        ToolTip(
            self.dock_btn,
            use_pointer_pos=True,
            msg="Dock / undock image viewer from main window",
        )

        self.close_btn = ttk.Button(
            control_frame,
            text="×",
            width=min_button_width,
            command=self.hide_func,
        )
        self.close_btn.grid(row=0, column=11, sticky="NSE")
        ToolTip(self.close_btn, msg="Hide image viewer")

        def close_tab(evt: tk.Event) -> str:
            if preferences.get(PrefKey.IMAGE_WINDOW_DOCKED):
                maintext().focus()
            else:
                focus_next_widget(evt)
            return "break"

        self.close_btn.bind("<Tab>", close_tab)
        bind_shift_tab(self.close_btn, focus_prev_widget)

        def peer_reverse_tab(_: tk.Event) -> str:
            """Switch focus from peer widget to main text."""
            maintext().focus()
            return "break"

        maintext().peer.bind("<Tab>", focus_next_widget)
        bind_shift_tab(maintext().peer, peer_reverse_tab)

        for wgt in (
            self.prev_img_button,
            self.next_img_button,
            self.browse_btn,
            self.zoom_in_btn,
            self.zoom_out_btn,
            self.rotate_btn,
            self.ftw_btn,
            self.fth_btn,
            self.invert_btn,
            self.dock_btn,
            self.close_btn,
        ):
            bind_focus_next_window(wgt)

        self.hbar = ttk.Scrollbar(top_frame, orient=tk.HORIZONTAL)
        self.hbar.grid(row=3, column=0, sticky="EW")
        self.hbar.configure(command=self.scroll_x)
        self.vbar = ttk.Scrollbar(top_frame, orient=tk.VERTICAL)
        self.vbar.grid(row=2, column=1, sticky="NS")
        self.vbar.configure(command=self.scroll_y)

        self.canvas = tk.Canvas(
            top_frame,
            xscrollcommand=self.hbar.set,
            yscrollcommand=self.vbar.set,
            highlightthickness=0,
            highlightbackground="darkorange",
        )
        self.canvas.grid(row=2, column=0, sticky="NSEW")
        top_frame.rowconfigure(2, weight=1)
        top_frame.columnconfigure(0, weight=1)

        self.canvas.bind("<Configure>", self.handle_configure)
        top_frame.bind("<Enter>", self.handle_enter)
        top_frame.bind("<Leave>", self.handle_leave)
        self.canvas.bind("<ButtonPress-1>", self.move_from)
        self.canvas.bind("<B1-Motion>", self.move_to)
        if is_x11():
            self.canvas.bind("<Control-Button-5>", self.wheel_zoom)
            self.canvas.bind("<Control-Button-4>", self.wheel_zoom)
            self.canvas.bind("<Button-5>", self.wheel_scroll)
            self.canvas.bind("<Button-4>", self.wheel_scroll)
        else:
            _, cm = process_accel("Cmd/Ctrl+MouseWheel")
            self.canvas.bind(cm, self.wheel_zoom)
            self.canvas.bind("<MouseWheel>", self.wheel_scroll)
            with contextlib.suppress(
                tk.TclError
            ):  # OK if TouchpadScroll not supported (Tk <= 8.6)
                self.canvas.bind("<TouchpadScroll>", self.touchpad_scroll)

        self.image_scale = float(preferences.get(PrefKey.IMAGE_SCALE_FACTOR))
        self.scale_delta = 1.1
        self.image: Image.Image | None = None
        self.imageid = 0
        self.imagetk: ImageTk.PhotoImage | None = None
        self.filename = ""
        self.width = 0
        self.height = 0
        # May want to pause auto image if user clicks prev/next file buttons
        self._auto_image_state = AutoImageState.NORMAL

    def add_orphan_commands(self) -> None:
        """Add orphan (i.e. not in menu) commands to command palette."""
        menubar_metadata().add_checkbutton_orphan(
            "Image AutoFit ←→", PrefKey.IMAGE_AUTOFIT_WIDTH
        )
        menubar_metadata().add_checkbutton_orphan(
            "Image AutoFit ↑↓",
            PrefKey.IMAGE_AUTOFIT_HEIGHT,
        )
        menubar_metadata().add_button_orphan(
            "Image Scroll ↑",
            lambda: self.canvas.yview_scroll(1, "units"),
        )
        menubar_metadata().add_button_orphan(
            "Image Scroll ↓",
            lambda: self.canvas.yview_scroll(-1, "units"),
        )
        menubar_metadata().add_button_orphan(
            "Image Scroll ←",
            lambda: self.canvas.xview_scroll(1, "units"),
        )
        menubar_metadata().add_button_orphan(
            "Image Scroll →",
            lambda: self.canvas.xview_scroll(-1, "units"),
        )
        menubar_metadata().add_button_orphan(
            "Image Zoom In", lambda: self.image_zoom(zoom_in=True), "Cmd/Ctrl+plus"
        )
        menubar_metadata().add_button_orphan(
            "Image Zoom In ", lambda: self.image_zoom(zoom_in=True), "Cmd/Ctrl+equal"
        )
        menubar_metadata().add_button_orphan(
            "Image Zoom Out", lambda: self.image_zoom(zoom_in=False), "Cmd/Ctrl+minus"
        )
        menubar_metadata().add_button_orphan(
            "Image Fit ↑↓",
            lambda: self.image_zoom_to_height(disable_autofit=True),
            "Cmd/Ctrl+0",
        )
        menubar_metadata().add_button_orphan(
            "Image Browse",
            self.browse,
        )
        menubar_metadata().add_button_orphan(
            "Image Prev",
            lambda: self.next_image(reverse=True),
        )
        menubar_metadata().add_button_orphan(
            "Image Next",
            self.next_image,
        )

    def scroll_y(self, *args: Any, **kwargs: Any) -> None:
        """Scroll canvas vertically and redraw the image."""
        self.canvas.yview(*args, **kwargs)
        self.show_image()

    def scroll_x(self, *args: Any, **kwargs: Any) -> None:
        """Scroll canvas horizontally and redraw the image."""
        self.canvas.xview(*args, **kwargs)
        self.show_image()

    def move_from(self, event: tk.Event) -> None:
        """Remember previous coordinates for dragging with the mouse."""
        self.canvas.scan_mark(event.x, event.y)

    def move_to(self, event: tk.Event) -> None:
        """Drag canvas to the new position."""
        self.canvas.scan_dragto(event.x, event.y, gain=1)
        self.show_image()

    def wheel_zoom(self, event: tk.Event) -> None:
        """Zoom with mouse wheel.

        Args:
            event: Event containing mouse wheel info.

        """
        # Respond to Linux (event.num) or Windows/MacOS (event.delta) wheel event
        if event.num == 5 or event.delta < 0:
            self.zoom_out_btn.invoke()
        if event.num == 4 or event.delta > 0:
            self.zoom_in_btn.invoke()

    def image_zoom(self, zoom_in: bool) -> None:
        """Zoom the image in or out.

        Args:
            zoom_in: True to zoom in, False to zoom out.

        """
        # If user zooms manually, turn off the autofit modes to avoid
        # unexpected weird behaviors and confusion.
        preferences.set(PrefKey.IMAGE_AUTOFIT_WIDTH, False)
        preferences.set(PrefKey.IMAGE_AUTOFIT_HEIGHT, False)
        if zoom_in:
            if self.image_scale < 3:
                self.image_scale *= self.scale_delta
        elif self.image_scale > 0.1:
            self.image_scale /= self.scale_delta
        preferences.set(PrefKey.IMAGE_SCALE_FACTOR, self.image_scale)
        self.show_image()

    def image_zoom_to_width(self) -> None:
        """Zoom image to fit to width of image window."""
        if not self.imageid:
            return
        bbox_image = self.canvas.bbox(self.imageid)
        scale_factor = (
            self.canvas.canvasx(self.canvas.winfo_width()) - self.canvas.canvasx(0)
        ) / (bbox_image[2] - bbox_image[0])
        self.image_zoom_by_factor(scale_factor)

    def image_zoom_to_height(self, disable_autofit: bool = False) -> None:
        """Zoom image to fit to height of image window."""
        if not self.imageid:
            return
        if disable_autofit:
            preferences.set(PrefKey.IMAGE_AUTOFIT_WIDTH, False)
            preferences.set(PrefKey.IMAGE_AUTOFIT_HEIGHT, False)
        bbox_image = self.canvas.bbox(self.imageid)
        scale_factor = (
            self.canvas.canvasy(self.canvas.winfo_height()) - self.canvas.canvasy(0)
        ) / (bbox_image[3] - bbox_image[1])
        self.image_zoom_by_factor(scale_factor)

    def image_zoom_by_factor(self, scale_factor: float) -> None:
        """Zoom image by the given scale factor.

        Args:
            scale_factor: Factor to zoom by.

        """
        self.image_scale *= scale_factor
        preferences.set(PrefKey.IMAGE_SCALE_FACTOR, self.image_scale)
        self.show_image()

    def show_image(self, internal_only: bool = True) -> None:
        """Show image on the Canvas.

        Args:
            internal_only: Whether to only reload internal viewer.

        """
        # If using external viewer, spawn a process to run it
        # If internal viewer is shown, image will be loaded in that too
        if preferences.get(PrefKey.IMAGE_VIEWER_EXTERNAL) and not internal_only:
            viewer_path = preferences.get(PrefKey.IMAGE_VIEWER_EXTERNAL_PATH)

            # All 3 OSes can open a file with the default viewer or specific app:
            # Windows (default):  `start "" <filename>`
            # Windows (with app): `<app> <filename>`
            # macOS (default):    `open -g <filename>`
            # macOS (with app):   `open -g [-a <app>] <filename>`
            # Linux (default):    `open <filename>`
            # Linux (with app):   `<app> <filename>`

            # Only Windows needs `shell=True` arg to use with `start`
            shell = False
            # Linux/Windows using `<app>` need `Popen` instead of `run` to avoid blocking
            run_func: Callable[..., Any] = subprocess.run

            if is_windows():
                if viewer_path:
                    cmd = [viewer_path]
                    run_func = subprocess.Popen
                else:
                    cmd = ["start", ""]
                    shell = True
            elif is_mac():
                cmd = ["open", "-g"]  # `-g` to avoid bringing app to foreground
                if viewer_path:
                    cmd += ["-a", *viewer_path.split()]
            elif viewer_path:
                cmd = viewer_path.split()
                run_func = subprocess.Popen
            else:
                cmd = ["xdg-open"]
            # IrfanView is sensitive to forward slashes in file path
            if is_windows():
                cmd.append(self.filename.replace("/", "\\"))
            else:
                cmd.append(self.filename)

            focus_widget = root().focus_get()
            try:
                run_func(cmd, shell=shell)
            except OSError:
                logger.error(
                    f"Unable to execute {cmd}\nTry configuring viewer in Preferences dialog."
                )
            # Try to get focus back for 200 milliseconds
            if not is_mac():
                self.regrab_focus(focus_widget, 200)

        # Get image area & remove 1 pixel shift
        if self.image is None:
            return
        self.canvas["background"] = themed_style().lookup("TButton", "background")
        image = self.image
        self.image_scale = max(self.image_scale, 50 / image.width, 50 / image.height)
        preferences.set(PrefKey.IMAGE_SCALE_FACTOR, self.image_scale)
        scaled_width = int(self.image_scale * image.width + 1)
        scaled_height = int(self.image_scale * image.height + 1)
        if preferences.get(PrefKey.IMAGE_INVERT) and self.grayscale:
            image = ImageChops.invert(self.image)
        if self.imagetk:
            del self.imagetk
        image = image.resize(
            size=(scaled_width, scaled_height), resample=Image.Resampling.LANCZOS
        )
        if not preferences.get(PrefKey.HIGH_CONTRAST):
            alpha_value = 180 if themed_style().is_dark_theme() else 200
            image.putalpha(alpha_value)  # Adjust contrast using transparency
        self.imagetk = ImageTk.PhotoImage(image)
        if self.imageid:
            self.canvas.delete(self.imageid)
        self.imageid = self.canvas.create_image(
            0,
            0,
            anchor="nw",
            image=self.imagetk,
        )
        self.canvas.configure(scrollregion=self.canvas.bbox(self.imageid))

    def regrab_focus(self, focus_widget: tk.Misc | None, remaining_period: int) -> None:
        """Grab focus back from external image viewer.

        Args:
            focus_widget: Widget to return focus to
            remaining_period: Number of milliseconds remaining in regrab period

        """
        # If focus widget no longer exists, then focus in main text instead
        if focus_widget is None or not focus_widget.winfo_exists():
            focus_widget = maintext()
        focus_widget.focus_force()
        remaining_period -= 10
        if remaining_period >= 0:
            self.after(10, lambda: self.regrab_focus(focus_widget, remaining_period))

    def wheel_scroll(self, evt: tk.Event) -> None:
        """Scroll image up/down using mouse wheel."""
        if is_x11():
            scroll_amount = -1 if evt.num == 4 else 1
        elif is_mac() and tk.TkVersion < 8.7:
            scroll_amount = int(-1 * evt.delta)
        else:
            scroll_amount = int(-1 * (evt.delta / 120))
        if int(evt.state) & 1:
            self.canvas.xview_scroll(scroll_amount, "units")
        else:
            self.canvas.yview_scroll(scroll_amount, "units")

    def touchpad_scroll(self, evt: tk.Event) -> None:
        """Scroll image using touchpad."""

        def to_signed_16(n: int) -> int:
            return n if n < 0x8000 else n - 0x10000

        xscr = to_signed_16((evt.delta >> 16) & 0xFFFF)
        yscr = to_signed_16(evt.delta & 0xFFFF)
        # Only act on the given fraction of events
        scroll_rate_numerator = 1
        scroll_rate_denominator = 3
        if abs(evt.serial % scroll_rate_denominator) >= scroll_rate_numerator:
            return
        absy = abs(yscr)
        absx = abs(xscr)
        wiggle_tolerance = 2
        # To try to avoid slight wiggling while attempting unidirectional scroll,
        # only scroll bidirectionally if lesser change is more than wiggle_tolerance.
        # Also scroll bidirectionally if x & y change equal
        if (
            (absy > absx > wiggle_tolerance)
            or (absx > absy > wiggle_tolerance)
            or absx == absy
        ):
            self.canvas.xview_scroll(-xscr, "units")
            self.canvas.yview_scroll(-yscr, "units")
        # Lesser change is within wiggle_tolerance, so suppress it
        elif absy > absx:
            self.canvas.yview_scroll(-yscr, "units")
        elif absx > absy:
            self.canvas.xview_scroll(-xscr, "units")

    def load_image(self, filename: str | None = None) -> bool:
        """Load or clear the given image file.

        Args:
            filename: Optional name of image file. If none given, clear image.

        Returns:
            True if new file was loaded, False otherwise

        """
        if filename == self.filename:
            return False

        if filename and os.path.isfile(filename):
            self.filename = filename
            image = Image.open(filename)
            self.grayscale = self.is_it_grayscale(image)
            self.image = image.convert("RGB")  # Needed for some operations
            self.width, self.height = self.image.size
            self.canvas.yview_moveto(0)
            self.canvas.xview_moveto(0)
            self.set_short_name()
            if (
                self.short_name in self.rotation_details
                and self.rotation_details[self.short_name] != 0
            ):
                self.image = self.image.rotate(
                    self.rotation_details[self.short_name], expand=True
                )
            self.show_image(internal_only=False)
            if preferences.get(PrefKey.IMAGE_AUTOFIT_WIDTH):
                mainimage().image_zoom_to_width()
            elif preferences.get(PrefKey.IMAGE_AUTOFIT_HEIGHT):
                mainimage().image_zoom_to_height()
        else:
            self.clear_image()
        return True

    def is_it_grayscale(self, image: Image.Image) -> bool:
        """Return True if image is grayscale (or at least invertable)."""
        if image.mode in ("1", "L"):  # True grayscale
            return True
        if image.mode == "P":  # Palette - are all colors gray?
            palette = image.getpalette()
            if palette is None:
                return False  # No palette defined
            if len(palette) <= 2 * 3:
                return True  # One- or two-color palette, OK to invert
            for idx in range(len(palette) // 3):
                r = palette[idx * 3]
                g = palette[idx * 3 + 1]
                b = palette[idx * 3 + 2]
                if r != g or r != b:
                    return False
            return True
        if image.mode == "RGB":  # RGB color - are sample of colors all gray?
            width, height = image.size
            for y in range(0, height, 10):
                for x in range(0, width, 10):
                    rgb = image.getpixel((x, y))
                    assert isinstance(rgb, tuple)
                    if rgb[0] != rgb[1] or rgb[0] != rgb[2]:
                        return False
            return True
        return False

    def clear_image(self) -> None:
        """Clear the image and reset variables accordingly."""
        self.filename = ""
        self.image = None
        if self.imageid:
            self.canvas.delete(self.imageid)
        self.imageid = 0
        self.set_short_name()

    def set_image_docking(self) -> None:
        """Float/dock image depending on flag."""
        if preferences.get(PrefKey.IMAGE_WINDOW_DOCKED):
            self.dock_func()
        else:
            self.float_func()

    def is_image_loaded(self) -> bool:
        """Return if an image is currently loaded."""
        return self.image is not None

    def enable_geometry_storage(self) -> None:
        """Permit storage of image viewer geometry.

        Don't want to allow it right at start in case window manager places
        dialog, causing a config event and overwriting the stored geometry.
        """
        with contextlib.suppress(tk.TclError):
            tk.Wm.geometry(self, preferences.get(PrefKey.IMAGE_FLOAT_GEOMETRY))  # ty: ignore[no-matching-overload]
        self.allow_geometry_storage = True

    def handle_configure(self, evt: tk.Event | None) -> None:
        """Handle configure event."""
        if preferences.get(PrefKey.IMAGE_WINDOW_DOCKED):
            # OK if unlucky timing means it tries to configure during undocking & finds sash doesn't exist
            with contextlib.suppress(tk.TclError):
                preferences.set(
                    PrefKey.IMAGE_DOCK_SASH_COORD, self.parent.sash_coord(0)[0]
                )
        elif self.allow_geometry_storage:
            # In case unlucky timing means it tries to configure during docking & widget isn't a toplevel
            with contextlib.suppress(tk.TclError):
                preferences.set(PrefKey.IMAGE_FLOAT_GEOMETRY, tk.Wm.geometry(self))  # ty: ignore[invalid-argument-type]
        if evt and evt.type == EventType.Configure:
            if preferences.get(PrefKey.IMAGE_AUTOFIT_WIDTH):
                mainimage().image_zoom_to_width()
            elif preferences.get(PrefKey.IMAGE_AUTOFIT_HEIGHT):
                mainimage().image_zoom_to_height()

    def handle_enter(self, _event: tk.Event) -> None:
        """Handle enter event."""
        if self.auto_image_state() != AutoImageState.NORMAL:
            mainimage().alert_user()
        self.auto_image_state(AutoImageState.NORMAL)

    def handle_leave(self, _event: tk.Event | None = None) -> None:
        """Handle leave event."""
        # Restart auto img
        if self.auto_image_state() == AutoImageState.PAUSED:
            self.auto_image_state(AutoImageState.RESTARTING)

    def alert_user(self) -> None:
        """Flash the image border if preference enabled."""
        if not preferences.get(PrefKey.IMAGE_VIEWER_ALERT):
            return
        if not preferences.get(PrefKey.AUTO_IMAGE):
            return

        def set_canvas_highlight(thickness: int) -> None:
            """Set highlightthickness for canvas."""
            self.canvas["highlightthickness"] = thickness

        set_canvas_highlight(4)
        self.after(500, lambda: set_canvas_highlight(0))

    def auto_image_state(self, value: AutoImageState | None = None) -> AutoImageState:
        """Set or query whether auto_image is paused or restarting."""
        if value is not None:
            self._auto_image_state = value
        return self._auto_image_state

    def next_image(self, reverse: bool = False) -> None:
        """Load the next image alphabetically.

        Args:
            reverse: True to load previous image instead.

        """
        if not self.filename:
            sound_bell()
            return

        # Check current directory is valid
        current_dir = os.path.dirname(self.filename)
        if not os.path.isdir(current_dir):
            logger.error(f"Image directory invalid: {current_dir}")
            return

        current_basename = os.path.basename(self.filename)
        found = False
        for fn in sorted(os.listdir(current_dir), reverse=reverse):
            # Skip non-image files by checking extension
            if os.path.splitext(fn)[1] not in (".jpg", ".gif", ".png"):
                continue
            # If found on previous time through loop, this is the file we want
            if found:
                self.load_image(os.path.join(current_dir, fn))
                self.auto_image_state(AutoImageState.PAUSED)
                return
            if fn == current_basename:
                found = True

        # Reached end of dir listing without finding next file
        sound_bell()

    def set_short_name(self) -> None:
        """Extract a short name from the full image path to use as a label
        in the image viewer. When no image is loaded, returns a placeholder
        '<no image>'.
        """
        if self.filename:
            self.short_name = Path(self.filename).stem
            self.short_name_label.set(self.short_name)
        else:
            self.short_name = ""
            self.short_name_label.set("<no image>")

    def rotate(self) -> None:
        """Rotate the current image counter-clockwise."""
        if self.image:
            current_rotation = self.get_current_rotation()
            if current_rotation == 270:
                self.rotation_details[self.short_name] = 0
            elif self.short_name in self.rotation_details:
                self.rotation_details[self.short_name] += 90
            else:
                self.rotation_details[self.short_name] = 90

            self.image = self.image.rotate(90, expand=True)
            maintext().set_modified(True)
            self.show_image()

            if preferences.get(PrefKey.IMAGE_AUTOFIT_WIDTH):
                mainimage().image_zoom_to_width()
            elif preferences.get(PrefKey.IMAGE_AUTOFIT_HEIGHT):
                mainimage().image_zoom_to_height()

    def browse(self) -> None:
        """Browse for a file to open."""
        if self.filename and os.path.isfile(self.filename):
            initial_dir = os.path.dirname(self.filename)
        elif self.image_dir != "" and os.path.isdir(self.image_dir):
            initial_dir = self.image_dir
        elif self.proj_filename != "":
            initial_dir = os.path.dirname(self.proj_filename)
        else:
            initial_dir = None
        if filename := FileDialog.askopenfilename(
            initialdir=initial_dir,
            title="Choose Image File",
            filetypes=(
                ("Image files", "*.png *.jpg"),
                ("All files", "*.*"),
            ),
        ):
            self.load_image(filename)
        preferences.set(PrefKey.AUTO_IMAGE, False)

    def get_current_rotation(self) -> int:
        """Return the current rotation for one image."""
        if self.image and self.short_name in self.rotation_details:
            return self.rotation_details[self.short_name]

        # Default rotation is 0; return even if there's not an image loaded
        return 0

    def reset_rotation_details(self) -> None:
        """Reset rotation state for the mainimage widget."""
        self.rotation_details = {}


class StatusBar(ttk.Frame):
    """Statusbar at the bottom of the screen.

    Fields in statusbar can be automatically or manually updated.
    """

    BTN_1 = "ButtonRelease-1"
    BTN_3 = "ButtonRelease-3"
    SHIFT_BTN_1 = "Shift-ButtonRelease-1"
    SHIFT_BTN_3 = "Shift-ButtonRelease-3"

    def __init__(self, parent: ttk.Frame) -> None:
        """Initialize statusbar within given frame.

        Args:
            parent: Frame to contain status bar.

        """
        super().__init__(parent)
        self.fields: dict[str, ttk.Button] = {}
        self.callbacks: dict[str, Callable[[], str] | None] = {}
        self._update()

    def add(
        self,
        key: str,
        tooltip: str = "",
        update: Callable[[], str] | None = None,
        **kwargs: Any,
    ) -> None:
        """Add field to status bar.

        Args:
            key: Key to use to refer to field.
            tooltip: Tooltip string for status bar entry.
            update: Optional callback function that returns a string.
              If supplied, field will be regularly updated automatically with
              the string returned by ``update()``. If argument not given,
              application is responsible for updating, using ``set(key)``.
            **kwargs: Optional arguments to pass to ttk.Button.

        """
        self.fields[key] = ttk.Button(self, **kwargs)
        bind_focus_next_window(self.fields[key])
        self.callbacks[key] = update
        self.fields[key].grid(column=len(self.fields), row=0)
        if tooltip:
            ToolTip(self.fields[key], msg=tooltip)

    def set(self, key: str, value: str) -> None:
        """Set field in statusbar to given value.

        Args:
            key: Key to refer to field.
            value: String to use to update field.

        """
        self.fields[key].config(text=value)

    def _update(self) -> None:
        """Update fields in statusbar that have callbacks. Updates every
        200 milliseconds.
        """
        for key in self.fields:
            func = self.callbacks[key]
            if func is not None:
                self.set(key, func())
        self.after(200, self._update)

    def add_binding(
        self, key: str, event: str, callback: Callable[[], Any], refocus: bool = True
    ) -> None:
        """Add an action to be executed when the given event occurs.

        Args:
            key: Key to refer to field.
            event: Event to trigger action. Use button release to avoid
              clash with button activate appearance behavior.
              Also bind Space to do same as button 1;
              Cmd/Ctrl+button 1 and Cmd/Ctrl+space as button 3,
              all with optional Shift key modifier
            callback: Function to be called when event occurs.
            refocus: Set False if it should not refocus on main text after: defaults to True.

        """

        def callback_and_focus(_: tk.Event) -> Any:
            result = callback()
            if refocus:
                maintext().focus_widget().focus_set()
            return result

        mouse_bind(self.fields[key], event, callback_and_focus)
        if event == StatusBar.BTN_1:
            mouse_bind(self.fields[key], "space", callback_and_focus)
        elif event == StatusBar.SHIFT_BTN_1:
            mouse_bind(self.fields[key], "Shift+space", callback_and_focus)
        if event == StatusBar.BTN_3:
            mouse_bind(self.fields[key], "Ctrl+ButtonRelease-1", callback_and_focus)
            mouse_bind(self.fields[key], "Ctrl+space", callback_and_focus)
        elif event == StatusBar.SHIFT_BTN_3:
            mouse_bind(
                self.fields[key], "Shift+Ctrl+ButtonRelease-1", callback_and_focus
            )
            mouse_bind(self.fields[key], "Shift+Ctrl+space", callback_and_focus)

    def set_first_tab_behavior(self, key: str) -> None:
        """Set up tab bindings for first status bar button.

        Args:
            key: Key of button to bind to.

        """

        def focus_prev(_: tk.Event) -> str:
            if preferences.get(PrefKey.SPLIT_TEXT_WINDOW):
                maintext().peer.focus()
            else:
                maintext().focus()
            return "break"

        self.fields[key].bind("<Tab>", focus_next_widget)
        bind_shift_tab(self.fields[key], focus_prev)

    def set_focus(self, key: str) -> None:
        """Set focus to given statusbar button."""
        self.fields[key].focus()


class MessageLogDialog(ToplevelDialog):
    """A dialog that displays error/info messages."""

    manual_page = "View_Menu#Message_Log"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize messagelog dialog."""
        super().__init__("Message Log", *args, **kwargs)
        self.messagelog = ScrolledReadOnlyText(self.top_frame, wrap=tk.NONE)
        self.messagelog.grid(column=0, row=0, sticky="NSEW")

    def append(self, message: str) -> None:
        """Append a message to the message log dialog."""
        self.messagelog.insert("end", message)


class ErrorHandler(logging.Handler):
    """Handle GUI output of error messages."""

    def __init__(self, *args: Any) -> None:
        """Initialize error logging handler."""
        super().__init__(*args)

    def emit(self, record: logging.LogRecord) -> None:
        """Output error message to message box.

        Args:
            record: Record containing error message.

        """
        messagebox.showerror(title=record.levelname, message=record.getMessage())
        # Since this will have interrupted processing, restore the cursor to be non-busy
        Busy.unbusy()


class MessageLog(logging.Handler):
    """Handle GUI output of all messages."""

    def __init__(self, label_widget: ttk.Label, *args: Any) -> None:
        """Initialize the message log handler."""
        super().__init__(*args)
        self._messagelog: str = ""
        self.dialog: MessageLogDialog | None = None
        self.label_widget = label_widget
        self.label_fade_ids: list[str] = []  # Store so they can be canceled

    def emit(self, record: logging.LogRecord) -> None:
        """Log message in message log.

        Args:
            record: Record containing message.

        """
        self.display_in_label(record.getMessage())
        message = self.format(record) + "\n"
        self._messagelog += message

        # If dialog is visible, append error
        if self.dialog is not None and self.dialog.winfo_exists():
            self.dialog.append(message)
            self.dialog.lift()

    def show(self) -> None:
        """Show the message log dialog."""
        already_shown = self.dialog is not None and self.dialog.winfo_exists()
        self.dialog = MessageLogDialog.show_dialog()
        if not already_shown:
            self.dialog.append(self._messagelog)
        self.dialog.lift()

    def display_in_label(self, text: str) -> None:
        """Display (last line of) given message in label."""
        # Cancel any pending fade steps
        for fid in self.label_fade_ids:
            self.label_widget.after_cancel(fid)
        self.label_fade_ids.clear()

        def hex_to_rgb(hex_color: str) -> tuple[int, ...]:
            """Convert #rrggbb to (r, g, b) tuple."""
            col_tuple = self.label_widget.winfo_rgb(
                hex_color
            )  # returns 16-bit RGB (0–65535)
            return tuple(c // 256 for c in col_tuple)  # convert to 0–255

        def rgb_to_hex(rgb: tuple[int, ...]) -> str:
            """Convert (r, g, b) tuple to #rrggbb."""
            r, g, b = rgb
            return f"#{r:02x}{g:02x}{b:02x}"

        fg_hex = rgb_to_hex(maintext().winfo_rgb(maintext()["foreground"]))
        lines = text.splitlines()
        msg = lines[-1] if lines else ""
        self.label_widget.config(text=msg, foreground=fg_hex)

        def error_fade() -> None:
            steps = 20
            delay = 100  # milliseconds

            fg_rgb = hex_to_rgb(fg_hex)
            bg_rgb = hex_to_rgb(themed_style().lookup("TLabel", "background"))

            def interpolate_rgb(
                c1: tuple[int, ...], c2: tuple[int, ...], t: float
            ) -> tuple[int, ...]:
                """Interpolate between two RGB tuples by factor t (0.0 to 1.0)."""
                return tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(3))

            for step in range(steps + 1):

                def fade_step(s: int = step) -> None:
                    current_color = rgb_to_hex(
                        interpolate_rgb(fg_rgb, bg_rgb, s / steps)
                    )
                    self.label_widget.config(foreground=current_color)

                self.label_fade_ids.append(
                    self.label_widget.after(step * delay, fade_step)
                )

        self.label_fade_ids.append(self.label_widget.after(5000, error_fade))
        self.label_fade_ids.append(
            self.label_widget.after(10000, lambda: self.label_widget.config(text=""))
        )


class MainWindow:
    """Handles the construction of the main window with its basic widgets.

    These class variables are set in ``__init__`` to store the single instance
    of these main window items. They are exposed externally via convenience
    functions with the same names, e.g. ``root()`` returns ``MainWindow.root``
    """

    menubar: tk.Menu
    mainimage: MainImage
    statusbar: StatusBar
    messagelog: MessageLog

    def __init__(self) -> None:
        """Initialize MainWindow."""
        Root()
        # Themes
        themed_style(ThemedStyle())
        init_global_font()

        MainWindow.menubar = tk.Menu()
        root()["menu"] = menubar()

        self.status_frame = ttk.Frame(root())
        self.status_frame.grid(
            column=STATUS_COL,
            row=STATUS_ROW,
            sticky="NSEW",
        )
        self.status_frame.columnconfigure(0, weight=1)
        self.status_frame_wrapped = False
        MainWindow.statusbar = StatusBar(self.status_frame)
        MainWindow.statusbar.grid(
            column=0,
            row=0,
            sticky="NSEW",
        )
        status_row2_frame = ttk.Frame(self.status_frame)
        status_row2_frame.grid(row=1, column=0, sticky="NSEW", pady=(2, 0))
        status_row2_frame.columnconfigure(1, weight=1)
        toolbar_frame = ttk.Frame(status_row2_frame)
        toolbar_frame.grid(row=0, column=0, sticky="EW")

        self.tool_btns: dict[str, ttk.Button] = {}
        self.light_photos: dict[str, ImageTk.PhotoImage] = {}
        self.dark_photos: dict[str, ImageTk.PhotoImage] = {}

        def create_toolbar_btn(
            col: int, name: str, tooltip: str, size: tuple[int, int] | None = None
        ) -> None:
            """Create a toolbar button.

            Args:
                col: Column of toolbar; if <0, don't create button, just create image.
                name: Name of image to create & file to use (stripping "_small" suffix).
                tooltip: Tooltip for button.
                size: Size of image to create.

            """
            if size is None:
                default_size = max(preferences.get(PrefKey.TOOLBAR_ICON_SIZE), 1)
                size = (default_size, default_size)
            icon_path = str(
                importlib.resources.files(icons).joinpath(
                    f"{name.removesuffix('_small')}.png"
                )
            )
            image_light = (
                Image.open(icon_path)
                .convert("RGBA")
                .resize(size, Image.Resampling.LANCZOS)
            )
            photo_light = ImageTk.PhotoImage(image_light)
            # Invert image for dark mode - ensure alpha is preserved
            r, g, b, a = image_light.split()
            inverted_rgb = ImageOps.invert(Image.merge("RGB", (r, g, b)))
            inverted_image = Image.merge("RGBA", (*inverted_rgb.split(), a))
            photo_dark = ImageTk.PhotoImage(inverted_image)

            if col >= 0:
                self.tool_btns[name] = ttk.Button(toolbar_frame)
                bind_focus_next_window(self.tool_btns[name])
                if themed_style().is_dark_theme():
                    self.tool_btns[name].config(image=photo_dark)
                else:
                    self.tool_btns[name].config(image=photo_light)
                self.tool_btns[name].grid(row=0, column=col)
                ToolTip(self.tool_btns[name], tooltip)
            # Save photo images or python will garbage collect them
            self.light_photos[name] = photo_light
            self.dark_photos[name] = photo_dark

        def create_separator(col: int) -> None:
            """Create a toolbar separator."""
            sep = ttk.Frame(toolbar_frame)  # Just some empty space
            sep.grid(row=0, column=col, sticky="NSEW", padx=3)

        create_toolbar_btn(-1, "open_small", "", size=(14, 14))
        create_toolbar_btn(0, "open", "Open")
        create_toolbar_btn(1, "save", "Save")
        create_separator(2)
        create_toolbar_btn(3, "undo", "Undo")
        create_toolbar_btn(4, "redo", "Redo")
        create_separator(5)
        create_toolbar_btn(6, "cut", "Cut")
        create_toolbar_btn(7, "copy", "Copy")
        create_toolbar_btn(8, "paste", "Paste")
        create_separator(9)
        create_toolbar_btn(10, "search", "Search & Replace")
        create_separator(11)
        create_toolbar_btn(12, "back", "Back - Right-click for history")
        create_toolbar_btn(13, "forward", "Forward - Right-click for history")
        create_separator(14)
        create_toolbar_btn(15, "help", "Help")

        def help_focus_next(_: tk.Event) -> str:
            if preferences.get(PrefKey.IMAGE_VIEWER_INTERNAL) and preferences.get(
                PrefKey.IMAGE_WINDOW_DOCKED
            ):
                self.mainimage.prev_img_button.focus()
            else:
                maintext().focus()
            return "break"

        self.tool_btns["help"].bind("<Tab>", help_focus_next)
        bind_shift_tab(self.tool_btns["help"], focus_prev_widget)

        status_label_frame = ttk.Frame(status_row2_frame)
        status_label_frame.grid(row=0, column=1, sticky="EW", pady=(2, 0))
        status_label_frame.columnconfigure(0, weight=1)
        status_label_frame.columnconfigure(1, weight=0)
        self.status_label_widget = ttk.Label(
            status_label_frame, borderwidth=1, relief=tk.SUNKEN
        )
        self.status_label_widget.grid(row=0, column=0, sticky="EW", padx=5)
        self.status_label_widget.bind(
            "<ButtonRelease-1>", lambda _: self.messagelog.show()
        )
        ToolTip(self.status_label_widget, "Click to view message log")
        self.busy_widget = ttk.Label(
            status_label_frame,
            foreground="red",
            width=8,
            borderwidth=1,
            relief=tk.SUNKEN,
        )
        self.busy_widget.grid(column=1, row=0, sticky="E", padx=(3, 0))
        Busy.busy_widget_setup(self.busy_widget)

        ttk.Separator(root()).grid(
            column=SEPARATOR_COL,
            row=SEPARATOR_ROW,
            sticky="NSEW",
        )

        self.paned_window = tk.PanedWindow(
            root(),
            orient=tk.HORIZONTAL,
            sashwidth=4,
            sashrelief=tk.RIDGE,
            showhandle=True,
            handlesize=10,
        )
        self.paned_window.grid(
            column=TEXTIMAGE_WINDOW_COL, row=TEXTIMAGE_WINDOW_ROW, sticky="NSEW"
        )

        self.paned_text_window = tk.PanedWindow(
            self.paned_window,
            orient=tk.VERTICAL,
            sashwidth=4,
            sashrelief=tk.RIDGE,
            showhandle=True,
            handlesize=10,
        )
        self.paned_text_window.grid(
            column=TEXTIMAGE_WINDOW_COL, row=TEXTIMAGE_WINDOW_ROW, sticky="NSEW"
        )

        MainText(
            self.paned_text_window,
            root(),
            undo=True,
            wrap=tk.WORD if preferences.get(PrefKey.SOFT_WRAP_WORD) else tk.NONE,
            autoseparators=True,
            maxundo=-1,
            highlightthickness=2,
            padx=5,
        )

        self.paned_window.add(self.paned_text_window, minsize=MIN_PANE_WIDTH)
        add_text_context_menu(maintext())
        add_text_context_menu(maintext().peer)

        MainWindow.mainimage = MainImage(
            self.paned_window,
            hide_func=self.hide_image,
            float_func=self.float_image,
            dock_func=self.dock_image,
        )
        # Applies whenever image viewer is floated
        disable_macos_native_fullscreen(MainWindow.mainimage)
        if preferences.get(PrefKey.IMAGE_VIEWER_INTERNAL):
            root().after_idle(lambda: self.load_image("", force_show=True))

        MainWindow.messagelog = MessageLog(self.status_label_widget)

        # By default Tab is accepted by text widget, but we want it to move focus
        def text_reverse_tab(_: tk.Event) -> str:
            if preferences.get(PrefKey.IMAGE_VIEWER_INTERNAL) and preferences.get(
                PrefKey.IMAGE_WINDOW_DOCKED
            ):
                self.mainimage.close_btn.focus()
            else:
                self.tool_btns["help"].focus()
            return "break"

        def text_tab(_: tk.Event) -> str:
            """Switch focus from main text to peer widget."""
            if preferences.get(PrefKey.SPLIT_TEXT_WINDOW):
                maintext().peer.focus()
            else:
                statusbar().set_focus("rowcol")
            return "break"

        maintext().bind("<Tab>", text_tab)
        bind_shift_tab(maintext(), text_reverse_tab)

        def prev_img_focus_prev(evt: tk.Event) -> str:
            if preferences.get(PrefKey.IMAGE_WINDOW_DOCKED):
                self.tool_btns["help"].focus()
            else:
                focus_prev_widget(evt)
            return "break"

        bind_shift_tab(self.mainimage.prev_img_button, prev_img_focus_prev)

    def toolbar_button_command(
        self, name: str, command: Callable, refocus: bool = True
    ) -> None:
        """Set command to be executed by toolbar button.

        Args:
            name: Name of button to set command for.
            command: Function to be executed.
            refocus: Set False if it should not refocus on main text after: defaults to True.

        """

        def callback_and_focus() -> None:
            command()
            if refocus:
                maintext().focus_widget().focus_set()

        self.tool_btns[name].config(command=callback_and_focus)

    def toolbar_button_right_menu(
        self, name: str, menu_builder: Callable[[tk.Menu], None]
    ) -> None:
        """Set command to be executed by right-click on toolbar button."""

        def event_handler(event: tk.Event) -> None:
            """Handle right-click event."""
            menu = tk.Menu(self.tool_btns[name], tearoff=False)
            menu_builder(menu)
            menu.tk_popup(event.x_root, event.y_root)
            maintext().focus_widget().focus_set()

        mouse_bind(self.tool_btns[name], "3", event_handler)

    def toolbar_button_virtual_event(self, name: str, event: str) -> None:
        """Set virtual event to be executed by toolbar button."""
        self.toolbar_button_command(
            name, lambda: maintext().focus_widget().event_generate(event)
        )

    def toolbar_theme_update(self) -> None:
        """Update theme colors in toolbar."""
        for name, btn in self.tool_btns.items():
            if themed_style().is_dark_theme():
                btn.config(image=self.dark_photos[name])
            else:
                btn.config(image=self.light_photos[name])
        # Also update browse button in image viewer toolbar
        self.mainimage.browse_btn["image"] = (
            self.dark_photos["open_small"]
            if themed_style().is_dark_theme()
            else self.light_photos["open_small"]
        )

        # Configure Entry widgets to match colors of Comboboxes
        root().option_add(
            "*Entry.background", themed_style().lookup("TCombobox", "fieldbackground")
        )
        root().option_add(
            "*Entry.foreground", themed_style().lookup("TCombobox", "foreground")
        )
        root().option_add(
            "*Entry.insertBackground", themed_style().lookup("TCombobox", "foreground")
        )
        root().option_add(
            "*Entry.disabledBackground",
            themed_style().lookup("TCombobox", "fieldbackground", state=("disabled",)),
        )
        root().option_add(
            "*Entry.disabledForeground",
            themed_style().lookup("TCombobox", "foreground", state=("disabled",)),
        )
        root().option_add(
            "*Entry.borderWidth",
            0,
        )
        root().option_add(
            "*Entry.highlightThickness",
            1,
        )
        root().option_add(
            "*Entry.highlightBackground",
            themed_style().lookup("TCombobox", "bordercolor"),
        )
        root().option_add(
            "*Entry.highlightColor",
            themed_style().lookup("TCombobox", "focuscolor"),
        )

    def hide_image(self) -> None:
        """Stop showing the current image."""
        # If only showing internal viewer, then closing it also requires
        # turning off AutoImg, or it will just be shown again
        # If external viewer is on, then AutoImg can remain on, and
        # display images in external viewer once internal viewer is closed.
        if not preferences.get(PrefKey.IMAGE_VIEWER_EXTERNAL):
            preferences.set(PrefKey.AUTO_IMAGE, False)
        self.clear_image()
        root().wm_forget(mainimage())  # ty: ignore[invalid-argument-type]
        self.paned_window.forget(mainimage())
        preferences.set(PrefKey.IMAGE_VIEWER_INTERNAL, False)

    def float_image(self) -> None:
        """Float the image into a separate window."""
        mainimage().grid_remove()
        root().wm_manage(mainimage())
        mainimage().lift()
        # Obscure tk.Wm calls needed because although mainimage has been converted
        # to a toplevel by Tk, it doesn't appear as though tkinter knows about it,
        # so can't call mainimage().wm_geometry() or set the size via normal config
        # methods.
        tk.Wm.geometry(mainimage(), preferences.get(PrefKey.IMAGE_FLOAT_GEOMETRY))  # ty: ignore[no-matching-overload]
        tk.Wm.protocol(mainimage(), "WM_DELETE_WINDOW", self.hide_image)  # ty: ignore[no-matching-overload]
        preferences.set(PrefKey.IMAGE_VIEWER_INTERNAL, True)

        # It is OK to save image viewer geometry from now on
        mainimage().enable_geometry_storage()

    def dock_image(self) -> None:
        """Dock the image back into the main window."""
        root().wm_forget(mainimage())  # ty: ignore[invalid-argument-type]
        self.paned_window.forget(mainimage())
        self.paned_window.forget(self.paned_text_window)
        if preferences.get(PrefKey.IMAGE_VIEWER_DOCK_SIDE) == "right":
            self.paned_window.add(self.paned_text_window, minsize=MIN_PANE_WIDTH)
            self.paned_window.add(mainimage(), minsize=MIN_PANE_WIDTH)
        else:
            self.paned_window.add(mainimage(), minsize=MIN_PANE_WIDTH)
            self.paned_window.add(self.paned_text_window, minsize=MIN_PANE_WIDTH)
        self.paned_window.sash_place(
            0, preferences.get(PrefKey.IMAGE_DOCK_SASH_COORD), 0
        )
        preferences.set(PrefKey.IMAGE_VIEWER_INTERNAL, True)
        preferences.set(PrefKey.IMAGE_WINDOW_DOCKED, True)

    def load_image(self, filename: str, force_show: bool = False) -> None:
        """Load the image for the given page.

        Args:
            filename: Path to image file.
            force_show: True to force dock or float image

        """
        image_already_loaded = mainimage().is_image_loaded()
        if force_show or (
            mainimage().load_image(filename) and not image_already_loaded
        ):
            if preferences.get(PrefKey.IMAGE_VIEWER_EXTERNAL) and not force_show:
                return  # External viewer launched from MainImage
            if preferences.get(PrefKey.IMAGE_WINDOW_DOCKED):
                self.dock_image()
            else:
                self.float_image()

    def clear_image(self) -> None:
        """Clear the image currently being shown."""
        mainimage().clear_image()


def do_sound_bell() -> None:
    """Sound warning bell audibly and/or visually.

    Audible uses the default system bell sound.
    Visible flashes the first statusbar button (must be ttk.Button)
    """
    if preferences.get(PrefKey.BELL_AUDIBLE):
        root().bell()
    if preferences.get(PrefKey.BELL_VISUAL):
        bell_button = statusbar().fields["rowcol"]
        # Belt & suspenders: uses the "disabled" state of button in temporary style,
        # but also restores setting in temporary style, and restores default style.
        style = themed_style()
        # Set temporary style's disabled bg to red
        style.map("W.TButton", foreground=[("disabled", "red")])
        # Save current disabled bg default for buttons
        save_bg = style.lookup("TButton", "background", state=["disabled"])
        # Save style currently used by button
        cur_style = bell_button["style"]
        # Set button to use temporary style
        bell_button.configure(style="W.TButton")
        # Flash 3 times
        for state in ("disabled", "normal", "disabled", "normal", "disabled", "normal"):
            bell_button["state"] = state
            bell_button.update()
            time.sleep(0.08)
        # Set button to use its previous style again
        bell_button.configure(style=cur_style)
        # Just in case, set the temporary style back to the default
        style.map("W.TButton", background=[("disabled", save_bg)])


bell_set_callback(do_sound_bell)


def mainimage() -> MainImage:
    """Return the single MainImage widget."""
    assert MainWindow.mainimage is not None
    return MainWindow.mainimage


def menubar() -> tk.Menu:
    """Return the single Menu widget used as the menubar."""
    assert MainWindow.menubar is not None
    return MainWindow.menubar


def statusbar() -> StatusBar:
    """Return the single StatusBar widget."""
    assert MainWindow.statusbar is not None
    return MainWindow.statusbar


def image_autofit_width_callback(value: bool) -> None:
    """Callback when fit-to-width checkbox is clicked.

    Deactivates the other mode (due to mutual exclusivity), then
    activates the appropriate zoom mode.
    """
    if value:
        preferences.set(PrefKey.IMAGE_AUTOFIT_HEIGHT, False)
        mainimage().image_zoom_to_width()


def image_autofit_height_callback(value: bool) -> None:
    """Callback when fit-to-height checkbox is clicked.

    Deactivates the other mode (due to mutual exclusivity), then
    activates the appropriate zoom mode.
    """
    if value:
        preferences.set(PrefKey.IMAGE_AUTOFIT_WIDTH, False)
        mainimage().image_zoom_to_height()
