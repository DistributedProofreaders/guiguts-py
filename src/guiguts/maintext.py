"""Handle main text widget."""

import contextlib
import copy
import logging
import subprocess
import tkinter as tk
from collections.abc import Callable, Generator
from enum import StrEnum, auto
from html.parser import HTMLParser
from idlelib.redirector import WidgetRedirector  # ty: ignore[import-not-found]
from tkinter import Text, messagebox, ttk
from tkinter import font as tk_font
from typing import Any, Literal

import regex as re

from guiguts.preferences import PersistentBoolean, PrefKey, preferences
from guiguts.utilities import (
    IndexRange,
    IndexRowCol,
    TextWrapper,
    is_mac,
    is_x11,
    process_accel,
    process_label,
)
from guiguts.widgets import (
    ToplevelDialog,
    bind_focus_next_window,
    bind_mouse_wheel,
    bind_shift_tab,
    focus_next_widget,
    focus_prev_widget,
    grab_focus,
    insert_in_focus_widget,
    mouse_bind,
    register_focus_widget,
    themed_style,
    unbind_mouse_wheel,
)

logger = logging.getLogger(__package__)

TK_ANCHOR_MARK = "tk::anchor1"
WRAP_NEXT_LINE_MARK = "WrapParagraphStart"
INDEX_END_MARK = "IndexEnd"
INDEX_NEXT_LINE_MARK = "IndexLineStart"
WRAP_END_MARK = "WrapSectionEnd"
PAGEMARK_PIN = "\x7f"  # Temp char to pin page mark locations
# Temp chars to replace non-breaking space are from Unicode Private Use Area,
# so we know they won't appear in any of our books
NBS_DICT = {"\xa0": "\ue123", "\u2007": "\ue124", "\u202f": "\ue125"}
PAGEMARK_PREFIX = "Pg"
REPLACE_END_MARK = "ReplaceEnd"
SELECTION_MARK_START = "SelectionMarkStart"
SELECTION_MARK_END = "SelectionMarkEnd"
PEER_MIN_SIZE = 50
# Hebrew needs fixing on Linux & Windows
RTL_HEBREW_RANGES = r"\u0590-\u05FF\uFB1D-\uFB4F"
# Arabic only needs fixing on Linux
RTL_ARABIC_RANGES = (
    r"\u0600-\u06FF\u0750-\u077F\u0870-\u089F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF"
    if is_x11()
    else ""
)
# A group of Hebrew/Arabic words
RTL_SCRIPT_REGEX = re.compile(
    rf"[{RTL_HEBREW_RANGES}{RTL_ARABIC_RANGES}][\.,;:{RTL_HEBREW_RANGES}{RTL_ARABIC_RANGES} ]*[{RTL_HEBREW_RANGES}{RTL_ARABIC_RANGES}]"
)
CUSTOM_TEAROFF_PERFORATIONS = "- " * 15


class FindMatch:
    """Index and length of match found by search method.

    Attributes:
        index: Index of start of match.
        count: Length of match.

    """

    def __init__(self, index: IndexRowCol, count: int) -> None:
        """Initialize FindMatch structure."""
        self.rowcol = index
        self.count = count


class WrapParams:
    """Stores parameters used when wrapping."""

    def __init__(self, left: int, first: int, right: int) -> None:
        """Initialize WrapParams object.

        Args:
            left: Left margin position.
            first: Left margin for first line.
            right: Right margin position.

        """
        self.left = left
        self.first = first
        self.right = right


class TextColumnNumbers(tk.Text):
    """Ruler to display the column numbers.

    Attributes:
        textwidget: Text widget to provide line numbers for.
        font: Font used by text widget, also used for line numbers.

    """

    def __init__(self, parent: ttk.Frame, text_widget: tk.Text, **kwargs: Any) -> None:
        """Initialize TextColumnNumbers widget."""
        self.textwidget = text_widget
        self.font = tk_font.nametofont(self.textwidget.cget("font"))
        self._ruler = self._construct_ruler()
        super().__init__(
            parent,
            font=self.font,
            height=1,
            padx=text_widget["padx"] + (2 if is_mac() else 3),
            borderwidth=0,
            highlightthickness=0,
            takefocus=False,
            relief=tk.FLAT,
            wrap=tk.NONE,
            **kwargs,
        )
        self.bind("<<ThemeChanged>>", lambda event: self.theme_change())
        self.theme_change()

        # Ignore clicks, mousewheel scrolls, and click-drags on column ruler
        for event in (
            "Button-1",
            "Button-2",
            "Button-3",
            "Button-4",
            "Button-5",
            "ButtonRelease-1",
            "ButtonRelease-2",
            "ButtonRelease-3",
            "ButtonRelease-4",
            "ButtonRelease-5",
            "B1-Motion",
            "B2-Motion",
            "B3-Motion",
            "B4-Motion",
            "B5-Motion",
            "MouseWheel",
        ):
            self.bind(f"<{event}>", lambda x: "break")

    def _construct_ruler(self) -> str:
        """Build a ruler string for re-use later."""
        ruler_stub = ""
        for n in range(9):
            ruler_stub += f"····▾····{n + 1}"
        ruler = ""
        for n in range(5):
            ruler += f"{ruler_stub}····▾···{(n + 1)}0"
        return ruler

    def redraw(self) -> None:
        """Redraw the column ruler."""
        if not preferences.get(PrefKey.COLUMN_NUMBERS):
            return

        if self.textwidget is maintext().peer and not preferences.get(
            PrefKey.SPLIT_TEXT_WINDOW
        ):
            return

        # respond to font size changing
        cur_col_tag = "curcol"
        self.configure(height=1)
        self.tag_remove(cur_col_tag, "1.0", tk.END)
        self.delete("1.0", tk.END)

        if maintext().focus_widget() == self.textwidget:
            cur_bg = self.textwidget["selectbackground"]
        else:
            cur_bg = self.textwidget["inactiveselectbackground"]
        cur_fg = self.textwidget["selectforeground"]
        self.tag_configure(cur_col_tag, background=cur_bg, foreground=cur_fg)

        # Draw the ruler to be the length of the longest line in the viewport.
        # If the longest line is narrower than the viewport, then pad it to be
        # wide enough to fill the viewport width.
        longest_line = self.longest_line()
        width = int(self.textwidget.winfo_width() / self.font.measure("8"))
        rulerlen = max(width, longest_line)
        self.insert("1.0", self._ruler[:rulerlen])

        # Highlight the current column (unless we're at column 0)
        cur_col = IndexRowCol(self.textwidget.index(tk.INSERT)).col
        if cur_col:
            self.tag_add(cur_col_tag, f"1.{cur_col - 1}")

    def longest_line(self) -> int:
        """Look at lines in the current text widget's viewport and
        return length (in characters) of the longest one.
        """
        longest = 0
        index = self.textwidget.index("@0,0")
        while True:
            dline = self.textwidget.dlineinfo(index)
            if dline is None:
                break
            linelen = len(self.textwidget.get(f"{index} linestart", f"{index} lineend"))
            longest = max(longest, linelen)
            index = self.textwidget.index(index + "+1l")
        return longest

    def theme_change(self) -> None:
        """Handle change of color theme."""
        # Some themes do not set a plain color for
        if tbg := themed_style().lookup("TButton", "background"):
            self.configure(
                background=tbg,
            )
        if tfg := themed_style().lookup("TButton", "foreground"):
            self.configure(
                foreground=tfg,
            )


class TextLineNumbers(tk.Canvas):
    """TextLineNumbers widget adapted from answer at
    https://stackoverflow.com/questions/16369470/tkinter-adding-line-number-to-text-widget.

    Attributes:
        textwidget: Text widget to provide line numbers for.
        font: Font used by text widget, also used for line numbers.
        offset: Gap between line numbers and text widget.

    """

    def __init__(
        self,
        parent: tk.Widget,
        text_widget: tk.Text,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        """Initialize TextLineNumbers widget."""
        self.textwidget = text_widget
        self.font = tk_font.nametofont(self.textwidget.cget("font"))
        self.x_offset = 10
        tk.Canvas.__init__(self, parent, *args, highlightthickness=0, **kwargs)
        # Canvas needs to listen for theme change
        self.bind("<<ThemeChanged>>", lambda event: self.theme_change())
        self.text_color = themed_style().lookup("TButton", "foreground")

        # Drag along the line number gutter to select lines
        self.drag_begin_index = IndexRowCol(1, 0)
        self.bind("<Button-1>", self.drag_handler_start)
        self.bind("<B1-Motion>", self.drag_handler)
        # Shift-click in line number gutter to extend selection to start of clicked line
        self.bind("<Shift-Button-1>", self.shift_drag_handler_start)
        self.bind("<Shift-B1-Motion>", self.shift_drag_handler)
        self.bind("<Enter>", lambda _: bind_mouse_wheel(self, self.textwidget))
        self.bind("<Leave>", lambda _: unbind_mouse_wheel(self))

        # On Tk9 macOS, trackpad gestures fire <TouchpadScroll> rather than
        # <MouseWheel>, and (unlike MouseWheel) it's delivered directly to the
        # widget under the pointer, so bind it here rather than via the
        # Enter/Leave + bind_all approach used for <MouseWheel> above. Rate-limit
        # to ~60fps by accumulating deltas between frames, matching the text
        # widget and scrollbars, so scrolling feels the same over the gutter.
        if is_mac():
            pending_x: float = 0.0
            pending_y: float = 0.0
            after_id: str | None = None

            def to_signed_16(n: int) -> int:
                return n if n < 0x8000 else n - 0x10000

            def flush_scroll() -> None:
                nonlocal pending_x, pending_y, after_id
                after_id = None
                y_scroll = int(-pending_y)
                x_scroll = int(-pending_x)
                pending_y += y_scroll
                pending_x += x_scroll
                if y_scroll:
                    self.textwidget.yview_scroll(y_scroll, "pixels")
                if x_scroll:
                    self.textwidget.xview_scroll(x_scroll, "pixels")

            def touchpad_scroll(event: tk.Event) -> str:
                nonlocal pending_x, pending_y, after_id
                pending_y += to_signed_16(event.delta & 0xFFFF)
                pending_x += to_signed_16((event.delta >> 16) & 0xFFFF)
                if after_id is None:
                    after_id = self.after(16, flush_scroll)
                return "break"

            with contextlib.suppress(
                tk.TclError
            ):  # OK if Tk < 9, TouchpadScroll not available
                self.bind("<TouchpadScroll>", touchpad_scroll)

    def redraw(self) -> None:
        """Redraw line numbers."""
        # Allow for 5 digit line numbers
        width = self.font.measure("88888") + self.x_offset + 5
        self["width"] = width
        self.delete("all")
        cur_line = IndexRowCol(self.textwidget.index(tk.INSERT)).row
        if maintext().focus_widget() == self.textwidget:
            cur_bg = self.textwidget["selectbackground"]
        else:
            cur_bg = self.textwidget["inactiveselectbackground"]
        cur_fg = self.textwidget["selectforeground"]
        text_pos = self.winfo_width() - self.x_offset
        line_spacing_adj = int(self.textwidget["spacing1"])
        index = self.textwidget.index("@0,0")
        while True:
            dline = self.textwidget.dlineinfo(index)
            if dline is None:
                break
            linenum = IndexRowCol(index).row
            text_color = cur_fg if linenum == cur_line else self.text_color
            text = self.create_text(
                text_pos,
                dline[1] + line_spacing_adj,
                anchor="ne",
                font=self.font,
                text=linenum,
                fill=text_color,
            )
            # Highlight the line number of the current line
            if linenum == cur_line:
                bbox = list(self.bbox(text))
                rect = self.create_rectangle(
                    (
                        3,
                        bbox[1] - line_spacing_adj,
                        bbox[2] + self.x_offset - 3,
                        bbox[3],
                    ),
                    fill=cur_bg,
                    width=0,
                )
                self.tag_lower(rect, text)
            index = self.textwidget.index(index + "+1l")

    def theme_change(self) -> None:
        """Handle change of color theme."""
        self.configure(background=themed_style().lookup("TButton", "background"))
        if tfg := themed_style().lookup("TButton", "foreground"):
            self.text_color = tfg

    def drag_handler_start(self, evt: tk.Event) -> None:
        """Handle initial click for drag-select operation."""
        self.textwidget.focus_set()
        self.textwidget.update()  # So focus is correct for do_select
        self.drag_begin_index = self.cursor_index(evt)
        self.drag_handler(evt)

    def drag_handler(self, evt: tk.Event) -> None:
        """Select text based on the current drag-select motion event."""
        drag_range = self.drag_range(evt)
        maintext().do_select(drag_range)
        self.set_insert_index(evt)
        maintext().linenumbers.redraw()
        maintext().peer_linenumbers.redraw()

    def shift_drag_handler_start(self, evt: tk.Event) -> None:
        """Handle initial click for shift-drag-select operation."""
        cursor_row = self.cursor_index(evt).row
        self.textwidget.focus_set()
        self.textwidget.update()  # So focus is correct for selected_ranges
        ranges = maintext().selected_ranges()
        if not ranges:
            self.drag_begin_index = IndexRowCol(
                self.textwidget.index(f"{tk.INSERT} linestart")
            )
            self.shift_drag_handler(evt)
            return
        start_row = ranges[0].start.row
        end_row = ranges[-1].end.row
        cursor_row = self.cursor_index(evt).row
        if cursor_row > (start_row + end_row) // 2:
            self.drag_begin_index = IndexRowCol(start_row, 0)
        else:
            self.drag_begin_index = IndexRowCol(end_row - 1, 0)
        self.shift_drag_handler(evt)

    def shift_drag_handler(self, evt: tk.Event) -> None:
        """Select text based on the current shift-drag-select motion event."""
        drag_range = self.drag_range(evt)
        maintext().do_select(drag_range)
        self.set_insert_index(evt)
        maintext().linenumbers.redraw()
        maintext().peer_linenumbers.redraw()

    def cursor_index(self, evt: tk.Event) -> IndexRowCol:
        """Return IndexRowCol for the row the cursor is positioned on."""
        return IndexRowCol(self.textwidget.index(f"@0,{evt.y}"))

    def drag_range(self, evt: tk.Event) -> IndexRange:
        """Return an IndexRange representing text to select for the
        drag-selection operation in progress.
        """
        sorted_rows = sorted((self.drag_begin_index.row, self.cursor_index(evt).row))
        # Add 1 to end row to select entire row. Instead of using `lineend`
        # which would leave a jagged end to our selection, select up to the
        # 0 index on the following line to get the nice rectangle, selecting
        # only full lines.
        return IndexRange(
            IndexRowCol(sorted_rows[0], 0), IndexRowCol(sorted_rows[1] + 1, 0)
        )

    def set_insert_index(self, evt: tk.Event) -> None:
        """Set the insert index so the line number is highlighted properly."""
        cursor = self.cursor_index(evt)
        drag_range = self.drag_range(evt)
        if self.drag_begin_index.row < cursor.row:
            # we were dragging downward
            self.textwidget.mark_set(tk.INSERT, f"{cursor.index()} linestart")
            self.textwidget.mark_set(TK_ANCHOR_MARK, drag_range.start.index())
        elif self.drag_begin_index.row > cursor.row:
            # we were dragging upward
            self.textwidget.mark_set(tk.INSERT, drag_range.start.index())
            self.textwidget.mark_set(TK_ANCHOR_MARK, f"{drag_range.end.row}.0")
        else:
            # clicked only a single line
            self.textwidget.mark_set(tk.INSERT, f"{drag_range.end.row - 1}.0")
            self.textwidget.mark_set(TK_ANCHOR_MARK, drag_range.start.index())


class HighlightTag(StrEnum):
    """Global highlight tag settings."""

    CHAR_STR_REGEX = auto()
    QUOTEMARK = auto()
    SPOTLIGHT = auto()
    PAGE_FLAG_TAG = auto()
    BOOKMARK_TAG = auto()
    PAREN = auto()
    CURLY_BRACKET = auto()
    SQUARE_BRACKET = auto()
    STRAIGHT_DOUBLE_QUOTE = auto()
    CURLY_DOUBLE_QUOTE = auto()
    STRAIGHT_SINGLE_QUOTE = auto()
    CURLY_SINGLE_QUOTE = auto()
    ALIGNCOL = auto()
    CURSOR_LINE_ACTIVE = auto()
    CURSOR_LINE_INACTIVE = auto()
    SEARCH = auto()
    PROOFERCOMMENT = auto()
    HTML_TAG_BAD = auto()
    HTML_TAG_GOOD = auto()
    HTML_TAG_DIV = auto()
    HTML_TAG_SPAN = auto()
    HTML_TAG_P = auto()
    HTML_TAG_A = auto()
    TABLE_COLUMN = auto()
    TABLE_BODY = auto()
    CHECKER_SELECTION = auto()
    CHECKER_HIGHLIGHT = auto()
    CHECKER_ERROR_PREFIX = auto()
    CHECKER_ERROR_PREFIX_1 = auto()
    CHECKER_WARNING = auto()
    WF_CHAR_HIGHLIGHT = auto()
    PPCOMP_COL_1 = auto()
    PPCOMP_COL_2 = auto()


# Dictionary to map HTML tags to HighlightTags
HTML_TAG_TAGS = {
    "div": HighlightTag.HTML_TAG_DIV,
    "span": HighlightTag.HTML_TAG_SPAN,
    "p": HighlightTag.HTML_TAG_P,
    "a": HighlightTag.HTML_TAG_A,
    "!DOCTYPE": HighlightTag.HTML_TAG_GOOD,
    "abbr": HighlightTag.HTML_TAG_GOOD,
    "area": HighlightTag.HTML_TAG_GOOD,
    "article": HighlightTag.HTML_TAG_GOOD,
    "audio": HighlightTag.HTML_TAG_GOOD,
    "b": HighlightTag.HTML_TAG_GOOD,
    "bdi": HighlightTag.HTML_TAG_GOOD,
    "bdo": HighlightTag.HTML_TAG_GOOD,
    "blockquote": HighlightTag.HTML_TAG_GOOD,
    "body": HighlightTag.HTML_TAG_GOOD,
    "br": HighlightTag.HTML_TAG_GOOD,
    "caption": HighlightTag.HTML_TAG_GOOD,
    "cite": HighlightTag.HTML_TAG_GOOD,
    "code": HighlightTag.HTML_TAG_GOOD,
    "col": HighlightTag.HTML_TAG_GOOD,
    "colgroup": HighlightTag.HTML_TAG_GOOD,
    "dd": HighlightTag.HTML_TAG_GOOD,
    "del": HighlightTag.HTML_TAG_GOOD,
    "dfn": HighlightTag.HTML_TAG_GOOD,
    "dl": HighlightTag.HTML_TAG_GOOD,
    "dt": HighlightTag.HTML_TAG_GOOD,
    "em": HighlightTag.HTML_TAG_GOOD,
    "figcaption": HighlightTag.HTML_TAG_GOOD,
    "figure": HighlightTag.HTML_TAG_GOOD,
    "footer": HighlightTag.HTML_TAG_GOOD,
    "h1": HighlightTag.HTML_TAG_GOOD,
    "h2": HighlightTag.HTML_TAG_GOOD,
    "h3": HighlightTag.HTML_TAG_GOOD,
    "h4": HighlightTag.HTML_TAG_GOOD,
    "h5": HighlightTag.HTML_TAG_GOOD,
    "h6": HighlightTag.HTML_TAG_GOOD,
    "head": HighlightTag.HTML_TAG_GOOD,
    "header": HighlightTag.HTML_TAG_GOOD,
    "hgroup": HighlightTag.HTML_TAG_GOOD,
    "hr": HighlightTag.HTML_TAG_GOOD,
    "html": HighlightTag.HTML_TAG_GOOD,
    "i": HighlightTag.HTML_TAG_GOOD,
    "img": HighlightTag.HTML_TAG_GOOD,
    "ins": HighlightTag.HTML_TAG_GOOD,
    "kbd": HighlightTag.HTML_TAG_GOOD,
    "legend": HighlightTag.HTML_TAG_GOOD,
    "li": HighlightTag.HTML_TAG_GOOD,
    "link": HighlightTag.HTML_TAG_GOOD,
    "main": HighlightTag.HTML_TAG_GOOD,
    "map": HighlightTag.HTML_TAG_GOOD,
    "mark": HighlightTag.HTML_TAG_GOOD,
    "meta": HighlightTag.HTML_TAG_GOOD,
    "ol": HighlightTag.HTML_TAG_GOOD,
    "optgroup": HighlightTag.HTML_TAG_GOOD,
    "picture": HighlightTag.HTML_TAG_GOOD,
    "pre": HighlightTag.HTML_TAG_GOOD,
    "q": HighlightTag.HTML_TAG_GOOD,
    "rp": HighlightTag.HTML_TAG_GOOD,
    "rt": HighlightTag.HTML_TAG_GOOD,
    "ruby": HighlightTag.HTML_TAG_GOOD,
    "s": HighlightTag.HTML_TAG_GOOD,
    "section": HighlightTag.HTML_TAG_GOOD,
    "small": HighlightTag.HTML_TAG_GOOD,
    "source": HighlightTag.HTML_TAG_GOOD,
    "strong": HighlightTag.HTML_TAG_GOOD,
    "style": HighlightTag.HTML_TAG_GOOD,
    "sub": HighlightTag.HTML_TAG_GOOD,
    "summary": HighlightTag.HTML_TAG_GOOD,
    "sup": HighlightTag.HTML_TAG_GOOD,
    "svg": HighlightTag.HTML_TAG_GOOD,
    "table": HighlightTag.HTML_TAG_GOOD,
    "tbody": HighlightTag.HTML_TAG_GOOD,
    "td": HighlightTag.HTML_TAG_GOOD,
    "tfoot": HighlightTag.HTML_TAG_GOOD,
    "th": HighlightTag.HTML_TAG_GOOD,
    "thead": HighlightTag.HTML_TAG_GOOD,
    "title": HighlightTag.HTML_TAG_GOOD,
    "tr": HighlightTag.HTML_TAG_GOOD,
    "track": HighlightTag.HTML_TAG_GOOD,
    "u": HighlightTag.HTML_TAG_GOOD,
    "ul": HighlightTag.HTML_TAG_GOOD,
    "var": HighlightTag.HTML_TAG_GOOD,
    "wbr": HighlightTag.HTML_TAG_GOOD,
}

StyleDict = dict[str, str | int | bool]


class ColorKey(StrEnum):
    """Enum class to store color keys."""

    MAIN_DEFAULT = auto()
    MAIN_HI_CONTRAST = auto()
    MAIN_SELECT = auto()
    MAIN_SELECT_INACTIVE = auto()
    CHAR_STR_REGEX = auto()
    QUOTEMARK = auto()
    SPOTLIGHT = auto()
    PAGE_FLAG_TAG = auto()
    BOOKMARK_TAG = auto()
    PAREN = auto()
    CURLY_BRACKET = auto()
    SQUARE_BRACKET = auto()
    STRAIGHT_DOUBLE_QUOTE = auto()
    CURLY_DOUBLE_QUOTE = auto()
    STRAIGHT_SINGLE_QUOTE = auto()
    CURLY_SINGLE_QUOTE = auto()
    ALIGNCOL = auto()
    CURSOR_LINE_ACTIVE = auto()
    CURSOR_LINE_INACTIVE = auto()
    SEARCH = auto()
    PROOFERCOMMENT = auto()
    HTML_TAG_BAD = auto()
    HTML_TAG_GOOD = auto()
    HTML_TAG_DIV = auto()
    HTML_TAG_SPAN = auto()
    HTML_TAG_P = auto()
    HTML_TAG_A = auto()
    TABLE_COLUMN = auto()
    TABLE_BODY = auto()
    CHECKER_SELECTION = auto()
    CHECKER_HIGHLIGHT = auto()
    CHECKER_ERROR_PREFIX = auto()
    CHECKER_ERROR_PREFIX_1 = auto()
    CHECKER_WARNING = auto()
    WF_CHAR_HIGHLIGHT = auto()
    PPCOMP_COL_1 = auto()
    PPCOMP_COL_2 = auto()


class ConfigurableColor:
    """Settings for a configurable color."""

    def __init__(
        self,
        tag_name: str,
        description: str,
        dark: StyleDict,
        light: StyleDict,
        update_func: Callable[[ColorKey], None] | None = None,
    ) -> None:
        """Initialize a configurable color.

        Args:
            tag_name: Tag name if color defines a tag.
            description: Description of color's use for customization dialog.
            dark: Dictionary of Tk settings for this color in dark theme.
            light: Dictionary of Tk settings for this color in light theme.
            update_func: Function to be called if color is updated. Defaults to
                updating tag in maintext.

        """
        self.tag = tag_name
        self.description = description
        self.light = light
        self.dark = dark
        if update_func is None:
            self.update_func = lambda _: None
        else:
            self.update_func = update_func


ConfigurableColors = dict[ColorKey, ConfigurableColor]


class LocationHistory:
    """Class to store location history."""

    def __init__(self, text_widget: tk.Text, prefix: str) -> None:
        """Initialize."""
        self.text_widget = text_widget
        self.prefix = prefix  # e.g. "mainhist" or "peerhist"
        self.history_marks: list[str] = []
        # Current position in history - back will go to the mark before this
        # and forward will go to the mark after this
        self.history_index: int = 0
        self.counter: int = 0  # to create unique mark names
        self.history_size = 100

    def push(self) -> None:
        """Push current location onto the stack before moving."""
        # Remove any "forward" history
        for mark in self.history_marks[self.history_index + 1 :]:
            maintext().mark_unset(mark)
        self.history_marks = self.history_marks[: self.history_index + 1]
        # Avoid pushing duplicate if current history mark is already current location
        cur_mark_idx = self._get_current_mark_index()
        cur_rowcol = maintext().get_insert_index()
        if cur_mark_idx == cur_rowcol.index():
            self.history_index += 1  # We've moved on from current mark
            return
        # Create a mark at current rowcol
        mark = f"{self.prefix}{self.counter}"
        maintext().set_mark_position(mark, cur_rowcol)
        self.counter += 1
        # Add mark to history
        self.history_marks.append(mark)
        # Delete oldest mark if stack is full
        if len(self.history_marks) > self.history_size:
            maintext().mark_unset(f"{self.history_marks[0]}")
            self.history_marks = self.history_marks[1:]
        else:
            self.history_index += 1

    def _get_current_mark_index(self) -> str:
        """Return index of current mark or empty string."""
        if self.history_index < 0 or self.history_index >= len(self.history_marks):
            return ""
        try:
            return self.text_widget.index(self.history_marks[self.history_index])
        except tk.TclError:
            return ""

    def back(self) -> None:
        """Go to previous point in history."""
        if self.history_index <= 0:
            return
        # If first step back into history, need to append current location to list first
        # so we can come forward later
        if self.history_index >= len(self.history_marks):
            self.push()
            self.history_index -= 1

        self.history_index -= 1
        if cur_mark_idx := self._get_current_mark_index():
            maintext().set_insert_index(IndexRowCol(cur_mark_idx), store_location=False)

    def forward(self) -> None:
        """Go to next point in history."""
        if self.history_index >= len(self.history_marks) - 1:
            return
        self.history_index += 1
        if cur_mark_idx := self._get_current_mark_index():
            maintext().set_insert_index(IndexRowCol(cur_mark_idx), store_location=False)

    def goto_history_index(self, idx: int) -> None:
        """Got to history location with given index."""
        self.history_index = idx

        if cur_mark_idx := self._get_current_mark_index():
            maintext().set_insert_index(
                IndexRowCol(cur_mark_idx),
                store_location=False,
            )

    def current_mark(self) -> str:
        """Get current location mark."""
        try:
            return self.history_marks[self.history_index]
        except IndexError:
            return ""

    def clear(self) -> None:
        """Clear the location history list."""
        self.history_marks = []
        self.history_index = 0
        self.counter = 0
        for mark in maintext().mark_names():
            if mark.startswith(self.prefix):
                maintext().mark_unset(mark)


class TextPeer(tk.Text):
    """A peer of maintext's text widget.

    Note that tk.Text.peer_create() doesn't work properly, creating a tk widget, but
    not a tkinter instance of tk.Text. Hence the need for this:
    https://stackoverflow.com/questions/58286794 - see top answer
    """

    def __init__(self, main_text: "MainText") -> None:
        """Create a peer & a tkinter widget based on the peer."""
        main_text.tk.call(main_text, "peer", "create", f"{main_text.peer_frame}.peer")
        tk.BaseWidget._setup(self, main_text.peer_frame, {"name": "peer"})  # ty: ignore[missing-attribute]

        self.location_history = LocationHistory(self, "peerhist")


class MainText(tk.Text):
    """MainText is the main text window, and inherits from ``tk.Text``."""

    def __init__(self, parent: tk.PanedWindow, root: tk.Tk, **kwargs: Any) -> None:
        """Create a Frame, and put a TextLineNumbers widget, a Text and two
        Scrollbars in the Frame.

        Layout and linking of the TextLineNumbers widget and Scrollbars to
        the Text widget are done here.

        Args:
            parent: Parent widget to contain MainText.
            root: Tk root.
            **kwargs: Optional additional keywords args for ``tk.Text``.

        """
        self.root = root
        self.paned_text_window = parent

        # Create surrounding Frame
        self.frame = ttk.Frame(parent)
        self.frame.columnconfigure(1, weight=1)
        self.frame.rowconfigure(1, weight=1)

        # Set up font
        family = preferences.get(PrefKey.TEXT_FONT_FAMILY)
        # If preference has never been set, then choose one of the preferred fonts
        if not family:
            families = tk_font.families()
            for pref_font in (
                "DP Sans Mono",
                "DejaVu Sans Mono",
                "Courier New",
                "Courier",
            ):
                if pref_font in families:
                    family = pref_font
                    break
        self.font = tk_font.Font(
            family=family,
            size=preferences.get(PrefKey.TEXT_FONT_SIZE),
        )
        # Create Text itself & place in Frame
        super().__init__(
            self.frame,
            font=self.font,
            spacing1=preferences.get(PrefKey.TEXT_LINE_SPACING),
            insertwidth=preferences.get(PrefKey.TEXT_CURSOR_WIDTH),
            **kwargs,
        )
        tk.Text.grid(self, column=1, row=1, sticky="NSEW")

        self.location_history = LocationHistory(self, "mainhist")

        self.languages = ""
        self.clipboard_fix_pending = False

        # Store current page mark to cope with case where several page marks are coincident
        self._stored_page_mark = ""

        # alignment column
        self.aligncol = -1
        preferences.set(PrefKey.ALIGN_COL_ACTIVE, False)

        # whether search highlights should be active
        self.search_highlight_active = False
        self.search_pattern = ""
        self.regex_highlight_active = False
        self.regex_pattern = ""
        self.regex_regexp = False
        self.regex_wholeword = False
        self.regex_nocase = False
        self.regex_start_mark = ""
        self.regex_end_mark = ""

        # Create Line Numbers widget
        self.linenumbers = TextLineNumbers(self.frame, self)
        self.linenumbers.grid(column=0, row=1, sticky="NSEW")
        self.colnumbers = TextColumnNumbers(self.frame, self)
        self.colnumbers.grid(column=1, row=0, sticky="NSEW")
        self.numbers_need_updating = False

        def hscroll_set(*args: Any) -> None:
            self.hscroll.set(*args)
            self.colnumbers.xview("moveto", args[0])
            self._on_change()

        def vscroll_set(*args: Any) -> None:
            self.vscroll.set(*args)
            self._on_change()

        def hscroll_main_and_ruler(*args: Any) -> None:
            self.xview(*args)
            self.colnumbers.xview(*args)
            self._on_change()

        # Create scrollbars, place in Frame, and link to Text
        self.hscroll = ttk.Scrollbar(
            self.frame, orient=tk.HORIZONTAL, command=hscroll_main_and_ruler
        )
        self.hscroll.grid(column=1, row=2, sticky="EW")
        self.config(xscrollcommand=hscroll_set)
        self.vscroll = ttk.Scrollbar(self.frame, orient=tk.VERTICAL, command=self.yview)
        self.vscroll.grid(column=2, row=1, sticky="NS")
        self.config(yscrollcommand=vscroll_set)

        self.config_callbacks: list[Callable[[], None]] = []

        # Register this widget to have its focus tracked for inserting special characters
        register_focus_widget(self)

        # Set up colors by initializing defaults, then loading from Prefs
        self.default_colors = self.get_default_colors()
        self.colors = copy.deepcopy(self.default_colors)
        self.update_colors_from_prefs()

        self.current_sel_ranges: list[IndexRange] = []
        self.prev_sel_ranges: list[IndexRange] = []

        maintext(self)  # Register this single instance of MainText

        # Create peer widget
        self.peer_frame = ttk.Frame()
        self.peer_frame.columnconfigure(1, weight=1)
        self.peer_frame.rowconfigure(1, weight=1)
        self.peer = TextPeer(self)
        self.peer.grid(column=1, row=1, sticky="NSEW")

        # Configure peer widget using main text as a template
        self.peer.config(
            font=self.font,
            highlightthickness=self["highlightthickness"],
            spacing1=self["spacing1"],
            insertwidth=self["insertwidth"],
            wrap=self["wrap"],
            padx=self["padx"],
        )
        self.peer.bind(
            "<<ThemeChanged>>",
            lambda _event: self.theme_set_tk_widget_colors(self.peer),
        )

        self.peer_linenumbers = TextLineNumbers(self.peer_frame, self.peer)
        self.peer_linenumbers.grid(column=0, row=1, sticky="NSEW")
        self.peer_colnumbers = TextColumnNumbers(self.peer_frame, self.peer)
        self.peer_colnumbers.grid(column=1, row=0, sticky="NSEW")

        def peer_hscroll_set(*args: Any) -> None:
            self.peer_hscroll.set(*args)
            self.peer_colnumbers.xview("moveto", args[0])
            self._on_change()

        def peer_vscroll_set(*args: Any) -> None:
            self.peer_vscroll.set(*args)
            self._on_change()

        def hscroll_peer_and_ruler(*args: Any) -> None:
            self.peer.xview(*args)
            self.peer_colnumbers.xview(*args)
            self._on_change()

        # Create peer scrollbars, place in Frame, and link to peer Text
        self.peer_hscroll = ttk.Scrollbar(
            self.peer_frame, orient=tk.HORIZONTAL, command=hscroll_peer_and_ruler
        )
        self.peer_hscroll.grid(column=1, row=2, sticky="EW")
        self.peer["xscrollcommand"] = peer_hscroll_set
        self.peer_vscroll = ttk.Scrollbar(
            self.peer_frame, orient=tk.VERTICAL, command=self.peer.yview
        )
        self.peer_vscroll.grid(column=2, row=1, sticky="NS")
        self.peer["yscrollcommand"] = peer_vscroll_set

        self.text_peer_focus: MainText | TextPeer = self

        # Track whether main text or peer most recently had focus
        def text_peer_focus_track(event: tk.Event) -> None:
            assert isinstance(event.widget, (MainText, TextPeer))
            self.text_peer_focus = event.widget

        self.bind_event("<FocusIn>", text_peer_focus_track, add=True, bind_peer=True)

        # Register peer widget to have its focus tracked for inserting special characters
        register_focus_widget(self.peer)

        # Set up response to text being modified
        self.modified_callbacks: list[Callable[[], None]] = []
        self.bind_event(
            "<<Modified>>", lambda _event: self.modify_flag_changed_callback()
        )

        self.paned_text_window.add(maintext().frame, minsize=PEER_MIN_SIZE)

        # Column selection uses Alt key on Windows, Option key on macOS, Ctrl key on Linux
        modifier = "Option" if is_mac() else "Control" if is_x11() else "Alt"
        self.bind_event(
            f"<{modifier}-ButtonPress-1>", self.column_select_click, bind_peer=True
        )
        self.bind_event(
            f"<{modifier}-B1-Motion>", self.column_select_motion, bind_peer=True
        )
        self.bind_event(
            f"<{modifier}-ButtonRelease-1>",
            self.column_select_release,
            bind_peer=True,
            add=True,
        )
        # Alt/Option Key Release is reported as Alt_L on Windows/Mac
        if is_x11():
            self.bind_event(
                "<KeyRelease-Control_L>", self.column_select_stop, bind_peer=True
            )
            self.bind_event(
                "<KeyRelease-Control_R>", self.column_select_stop, bind_peer=True
            )
        else:
            self.bind_event(
                "<KeyRelease-Alt_L>", self.column_select_stop, bind_peer=True
            )
        # Make use of built-in Shift click functionality to extend selections,
        # but adapt for column select with Option/Alt key
        self.bind_event(
            f"<Shift-{modifier}-ButtonPress-1>",
            self.column_select_release,
            bind_peer=True,
        )
        self.bind_event(
            f"<Shift-{modifier}-ButtonRelease-1>",
            lambda _event: "break",
            bind_peer=True,
        )
        self.column_selecting = False

        # Dragging a selection
        self.dragging = False  # Whether dragging
        self.drag_cursor = False  # Whether cursor has been changed to drag
        self.drag_start_index = ""  # Index of start of text
        self.drag_start_click = (-1, -1)  # Coordinates of initial click
        self.drag_text = ""  # Text being dragged
        self.drag_window: tk.Toplevel | None = None  # Window to drag
        self.drag_copy_label: tk.Label | None = None  # Label in window
        self.bind_event(
            "<ButtonPress-1>", self.start_drag_sel, add=True, bind_peer=True
        )
        self.bind_event("<B1-Motion>", self.do_drag_sel, add=True, bind_peer=True)
        self.bind_event(
            "<ButtonRelease-1>", self.end_drag_sel, add=True, bind_peer=True
        )
        self.bind_event(
            "<Escape>", lambda _: self.cancel_drag_sel(), add=True, bind_peer=True
        )
        self.bind("<Shift-Button-1>", lambda _event: self.set_tk_selection_anchor())

        # Override default left/right/up/down arrow key behavior if there is a selection
        # Above behavior would affect Shift-Left/Right/Up/Down, so also bind those to
        # null functions and allow default class behavior to happen
        for arrow in ("Left", "Up"):
            self.bind_event(
                f"<{arrow}>",
                lambda _event: self.move_to_selection_start(),
                force_break=False,
                bind_peer=True,
            )
            self.bind_event(
                f"<Shift-{arrow}>", lambda _event: "", force_break=False, bind_peer=True
            )
        for arrow in ("Right", "Down"):
            self.bind_event(
                f"<{arrow}>",
                lambda _event: self.move_to_selection_end(),
                force_break=False,
                bind_peer=True,
            )
            self.bind_event(
                f"<Shift-{arrow}>", lambda _event: "", force_break=False, bind_peer=True
            )
        # Mac also has Emacs-style equivalent to arrow keys - don't override uppercase versions
        if is_mac():
            for key in ("b", "p"):
                self.bind_event(
                    f"<Control-{key}>",
                    lambda _event: self.move_to_selection_start(),
                    force_break=False,
                    bind_peer=True,
                )
            for key in ("f", "n"):
                self.bind_event(
                    f"<Control-{key}>",
                    lambda _event: self.move_to_selection_end(),
                    force_break=False,
                    bind_peer=True,
                )
            # Control-A/E & Cmd+left/right move to start/end of line on Macs
            # so go to start/end of line that contains selection start/end
            for key in ("<Control-a>", "<Command-Left>"):
                self.bind_event(
                    key,
                    lambda _event: self.move_to_selection_start(force_line=True),
                    force_break=False,
                    bind_peer=True,
                )
            for key in ("<Control-e>", "<Command-Right>"):
                self.bind_event(
                    key,
                    lambda _event: self.move_to_selection_end(force_line=True),
                    force_break=False,
                    bind_peer=True,
                )

        # Double (word) and triple (line) clicking to select, leaves the anchor point
        # wherever the user clicked, so force it instead to be at the start of the word/line.
        # This has to be done after the default behavior, so via `after_idle`.
        # Also add a dummy event to ensure that shift double/triple clicks continue to
        # exhibit default "extend selection" behavior.
        def dbl_click(_event: tk.Event) -> None:
            self.after_idle(
                lambda: self.mark_set(
                    TK_ANCHOR_MARK, f"{self.index(tk.CURRENT)} wordstart"
                )
            )

        self.bind_event(
            "<Double-Button-1>",
            dbl_click,
            force_break=False,
            bind_peer=True,
        )
        self.bind_event(
            "<Shift-Double-Button-1>",
            lambda _event: "",
            force_break=False,
            bind_peer=True,
        )

        def triple_click(_event: tk.Event) -> None:
            self.after_idle(
                lambda: self.mark_set(
                    TK_ANCHOR_MARK, f"{self.index(tk.CURRENT)} linestart"
                )
            )

        self.bind_event(
            "<Triple-Button-1>",
            triple_click,
            force_break=False,
            bind_peer=True,
        )
        self.bind_event(
            "<Shift-Triple-Button-1>",
            lambda _event: "",
            force_break=False,
            bind_peer=True,
        )

        # Set up callbacks when Undo/Redo is executed
        self.undo_redo_callbacks: dict[str, Callable[[], None]] = {}
        self.bind_event(
            "<<Undo>>",
            lambda _event: self._call_undo_redo_callbacks(),
            add=True,
            bind_peer=True,
        )
        self.bind_event(
            "<<Redo>>",
            lambda _event: self._call_undo_redo_callbacks(),
            add=True,
            bind_peer=True,
        )

        self.bind_event(
            "<<Cut>>",
            lambda _event: self.smart_cut(),
            force_break=False,
            bind_peer=True,
        )
        self.bind_event(
            "<<Copy>>",
            lambda _event: self.smart_copy(),
            force_break=False,
            bind_peer=True,
        )
        self.bind_event(
            "<<Paste>>",
            lambda _event: self.smart_paste(),
            force_break=False,
            bind_peer=True,
        )
        self.bind_event(
            "<BackSpace>",
            lambda _event: self.smart_delete(),
            force_break=False,
            bind_peer=True,
        )
        self.bind_event(
            "<Delete>",
            lambda _event: self.smart_delete(),
            force_break=False,
            bind_peer=True,
        )
        self.bind_event(
            "<Control-BackSpace>",
            lambda evt: self.del_word(evt, -1),
            force_break=True,
            bind_peer=True,
        )
        self.bind_event(
            "<Control-Delete>",
            lambda evt: self.del_word(evt, 1),
            force_break=True,
            bind_peer=True,
        )
        if is_mac():
            self.bind_event(
                "<Option-BackSpace>",
                lambda evt: self.del_word(evt, -1),
                force_break=True,
                bind_peer=True,
            )
            self.bind_event(
                "<Option-Delete>",
                lambda evt: self.del_word(evt, 1),
                force_break=True,
                bind_peer=True,
            )

        # Bind line numbers update routine to all events that might
        # change which line numbers should be displayed in maintext and peer
        self.bind_event(
            "<Configure>", self._on_change, add=True, force_break=False, bind_peer=True
        )

        # Intercept key presses that insert a character,
        # because if there is a column selection, we need to clear it.
        def keypress(event: tk.Event) -> None:
            """Clear any column selection on keypress."""
            if len(event.char) > 0 and len(self.selected_ranges()) >= 2:
                self.clear_selection()

        self.bind_event(
            "<KeyPress>", keypress, add=True, force_break=False, bind_peer=True
        )

        # Use KeyRelease not KeyPress since KeyPress might be caught earlier and not propagated to this point.
        self.bind_event(
            "<KeyRelease>", self._on_change, add=True, force_break=False, bind_peer=True
        )
        # Add mouse event here after column selection bindings above
        self.bind_event(
            "<ButtonRelease>",
            self._on_change,
            add=True,
            force_break=False,
            bind_peer=True,
        )
        # Add common Mac key bindings for beginning/end of file
        if is_mac():
            self.bind_event(
                "<Command-Up>", lambda _event: self.move_to_start(), bind_peer=True
            )
            self.bind_event(
                "<Command-Down>", lambda _event: self.move_to_end(), bind_peer=True
            )
            self.bind_event(
                "<Command-Shift-Up>",
                lambda _event: self.select_to_start(),
                bind_peer=True,
            )
            self.bind_event(
                "<Command-Shift-Down>",
                lambda e_event: self.select_to_end(),
                bind_peer=True,
            )

        # Override page up/down behavior since it is not symmetrical,
        # so PgUp then PgDn doesn't bring you back to where you were.
        def get_page_lines(text: tk.Text) -> int:
            """Return the number of visible lines in the Text widget."""
            first_line = maintext().rowcol("@0,0").row
            last_line = maintext().rowcol(f"@0,{text.winfo_height() - 1}").row
            return last_line - first_line

        def page_down_up(idir: int) -> None:
            """Scroll down by one page.

            Args:
                idir: 1 for down; -1 for up.

            """
            text = self.focus_widget()
            text.see(tk.INSERT)
            n_lines = idir * (get_page_lines(text) - 1)
            text.mark_set(tk.INSERT, f"{tk.INSERT} {n_lines:+}l")
            text.yview_scroll(n_lines, "units")
            text.tag_remove("sel", "1.0", "end")

        def shift_page_down_up(idir: int) -> None:
            """Extend selection and move down/up by one page.

            Args:
                idir: "+" for down; "-" for up.

            """
            text = self.focus_widget()
            # anchor stores the index of the start/end of selection that will remain fixed
            anchor = text.index(tk.INSERT)  # Default to current insert position
            # If there's a selection, move the edge where the insert cursor is
            if sel_ranges := maintext().selected_ranges():
                sel_rng = sel_ranges[0]
                anchor = (
                    sel_rng.end.index()
                    if text.compare(anchor, "==", sel_rng.start.index())
                    else sel_rng.start.index()
                )
            page_down_up(idir)
            if text.compare(anchor, "<=", tk.INSERT):
                text.tag_add("sel", anchor, tk.INSERT)
            else:
                text.tag_add("sel", tk.INSERT, anchor)

        self.bind_event("<Next>", lambda _: page_down_up(1), bind_peer=True)
        self.bind_event("<Prior>", lambda _: page_down_up(-1), bind_peer=True)
        self.bind_event("<Shift-Next>", lambda _: shift_page_down_up(1), bind_peer=True)
        self.bind_event(
            "<Shift-Prior>", lambda _: shift_page_down_up(-1), bind_peer=True
        )

        # Since Text widgets don't normally listen to theme changes,
        # need to do it explicitly here.

        def theme_change(_: tk.Event) -> None:
            """Set widget colors and tag colors."""
            self.theme_set_tk_widget_colors(self)
            for color_key in self.colors:
                self.colors[color_key].update_func(color_key)

        self.bind_event("<<ThemeChanged>>", theme_change)

        # Fix macOS text selection bug
        #
        # While dragging to select text, when the mouse cursor reaches the edge
        # of the text view, it stops. Desired behavior is to continue selecting,
        # auto-scrolling the view to reach more text. That's common behavior in
        # most apps, and is the default behavior on Windows and Linux.

        if is_mac():
            # Watch mouse click and drag events to detect when user is selecting
            # text via mouse cursor dragging. During drag-to-select, watch the
            # cursor position to detect whether it has left the text widget, and
            # if so, in which direction.
            #
            # - When Button-1 is pressed, activate the drag monitoring mode
            # - When cursor is dragged, run callback to watch cursor position
            # - If cursor leaves the text widget, start scrolling in the
            #   direction it has moved beyond the edge
            # - If cursor returns to within the text widget, stop scrolling
            # - On release of Button-1, deactivate drag monitoring (which
            #   stops running the monitoring callback)
            self.bind_event(
                "<Button-1>", self._autoscroll_start, add=True, bind_peer=True
            )
            self.bind_event(
                "<ButtonRelease-1>", self._autoscroll_stop, add=True, bind_peer=True
            )
            self.bind_event(
                "<B1-Motion>", self._autoscroll_callback, add=True, bind_peer=True
            )

        def leave_event(_: tk.Event) -> str:
            if self.dragging:
                return "break"
            return ""

        self.bind_event("<Leave>", leave_event, add=True, bind_peer=True)

        # Override "Home" & "End" behavior
        self.bind_event("<Home>", self.go_home, add=True, bind_peer=True)
        self.bind_event("<Shift-Home>", self.go_home, add=True, bind_peer=True)
        if is_mac():
            self.bind_event("<Command-Left>", self.go_home, add=True, bind_peer=True)
            self.bind_event(
                "<Shift-Command-Left>", self.go_home, add=True, bind_peer=True
            )
        self.bind_event("<End>", self.go_end, add=True, bind_peer=True)
        self.bind_event("<Shift-End>", self.go_end, add=True, bind_peer=True)
        if is_mac():
            self.bind_event("<Command-Right>", self.go_end, add=True, bind_peer=True)
            self.bind_event(
                "<Shift-Command-Right>", self.go_end, add=True, bind_peer=True
            )
        # Just push location on stack, then leave for default behavior for start/end keys
        stack_keys: tuple[str, ...] = (
            "<Control-Home>",
            "<Control-Shift-Home>",
            "<Control-End>",
            "<Control-Shift-End>",
        )
        if is_mac():
            stack_keys += (
                "<Command-Up>",
                "<Command-Shift-Up>",
                "<Command-Down>",
                "<Command-Shift-Down>",
            )
        for key_combo in stack_keys:
            self.bind_event(
                key_combo,
                lambda _: self.focus_widget().location_history.push(),
                add=True,
                force_break=False,
                bind_peer=True,
            )

        # Tk9 helpfully often treats a character with a combining character as one character
        # For GG2, it is nice to be able to left/right arrow in-between the character and the
        # following combining character.
        # To do this, override left/right bindings, then unoverride Ctrl/Option-left/right
        def char_left(_: tk.Event) -> str:
            """Move insert position 1 char left, not skipping over combining characters."""
            text = self.focus_widget()
            pos = IndexRowCol(text.index(tk.INSERT))

            lend = ""
            # Start of line - go to end of previous line
            if pos.col == 0:
                if pos.row != 1:  # Not if at very start of file
                    pos.row -= 1
                    lend = " lineend"
            else:
                pos.col -= 1

            text.mark_set(tk.INSERT, f"{pos.index()}{lend}")
            text.see(tk.INSERT)
            return "break"

        def char_right(_: tk.Event) -> str:
            """Move insert position 1 char right, not skipping over combining characters."""
            text = self.focus_widget()
            pos = IndexRowCol(text.index(tk.INSERT))
            char = text.get(pos.index())

            if char == "\n":
                pos.row += 1
                pos.col = 0
            else:
                pos.col += 1

            text.mark_set(tk.INSERT, pos.index())
            text.see(tk.INSERT)
            return "break"

        self.bind_event("<Left>", char_left, add=True, bind_peer=True)
        self.bind_event("<Right>", char_right, add=True, bind_peer=True)
        modifier = "Option" if is_mac() else "Control"
        self.bind_event(
            f"<{modifier}-Left>", lambda _: "", force_break=False, bind_peer=True
        )
        self.bind_event(
            f"<{modifier}-Right>", lambda _: "", force_break=False, bind_peer=True
        )
        bind_focus_next_window(self)
        bind_focus_next_window(self.peer)

        # get the current bind tags
        bindtags = list(self.bindtags())

        # add our custom bind tag before the Canvas bind tag
        index = bindtags.index("Text")
        bindtags.insert(index, "MainText")

        # save the bind tags back to the widget
        self.bindtags(tuple(bindtags))

        # Also used for column selection, not just above bug fix, so needed on all platforms
        self._autoscroll_active = False

        # Need to wait until maintext has been registered to set the font preference
        preferences.set(PrefKey.TEXT_FONT_FAMILY, family)

        # Delay showing peer to avoid getting spurious sash positions
        if preferences.get(PrefKey.SPLIT_TEXT_WINDOW):
            self.after_idle(self.show_peer)

        # Force focus to maintext widget
        self.after_idle(lambda: grab_focus(self.root, self, True))

        # Whether we were on dark theme the last time we looked (bool)
        self.dark_theme = themed_style().is_dark_theme()

        for color_key in self.colors:
            self.colors[color_key].update_func(color_key)

        self.theme_set_tk_widget_colors(self.peer)

        # On Tk9 macOS, trackpad gestures fire <TouchpadScroll> not <MouseWheel>.
        # Rate-limit scroll updates to ~60fps by accumulating deltas between frames.
        if is_mac():

            def _make_touchpad_handler(
                widget: tk.Text,
            ) -> Callable[[tk.Event], str]:
                pending_x: float = 0.0
                pending_y: float = 0.0
                after_id: str | None = None

                def _flush() -> None:
                    nonlocal pending_x, pending_y, after_id
                    after_id = None
                    y_scroll = int(-pending_y)
                    x_scroll = int(-pending_x)
                    pending_y += y_scroll
                    pending_x += x_scroll
                    if y_scroll:
                        widget.yview_scroll(y_scroll, "pixels")
                    if x_scroll:
                        widget.xview_scroll(x_scroll, "pixels")

                def _handler(event: tk.Event) -> str:
                    nonlocal pending_x, pending_y, after_id

                    def to_signed_16(n: int) -> int:
                        return n if n < 0x8000 else n - 0x10000

                    pending_y += to_signed_16(event.delta & 0xFFFF)
                    pending_x += to_signed_16((event.delta >> 16) & 0xFFFF)
                    if after_id is None:
                        after_id = self.after(16, _flush)
                    return "break"

                return _handler

            try:
                self.bind("<TouchpadScroll>", _make_touchpad_handler(self))
                self.peer.bind("<TouchpadScroll>", _make_touchpad_handler(self.peer))
                # Scrollbars have their own default TouchpadScroll binding, which
                # scrolls much faster than the rate-limited handler above, so
                # override it to match the feel of scrolling over the text itself.
                main_handler = _make_touchpad_handler(self)
                peer_handler = _make_touchpad_handler(self.peer)
                self.vscroll.bind("<TouchpadScroll>", main_handler)
                self.hscroll.bind("<TouchpadScroll>", main_handler)
                self.peer_vscroll.bind("<TouchpadScroll>", peer_handler)
                self.peer_hscroll.bind("<TouchpadScroll>", peer_handler)
            except tk.TclError:
                pass  # Tk < 9, TouchpadScroll not available

        # Initialize highlighting tags
        self.after_idle(self.highlight_configure_tags)

    def switch_text_peer(self) -> None:
        """Switch focus between main text and peer widget."""
        if self.focus_widget() is self and preferences.get(PrefKey.SPLIT_TEXT_WINDOW):
            self.peer.focus()
        else:
            self.focus()

    def theme_set_tk_widget_colors(self, widget: tk.Text) -> None:
        """Set bg & fg colors of a Text (non-themed) widget to match
        the theme colors.

        Args:
            widget: The widget to be customized.

        """
        if preferences.get(PrefKey.HIGH_CONTRAST):
            contrast_key = ColorKey.MAIN_HI_CONTRAST
        else:
            contrast_key = ColorKey.MAIN_DEFAULT
        if themed_style().is_dark_theme():
            style_dict = self.colors[contrast_key].dark
            sel_dict = self.colors[ColorKey.MAIN_SELECT].dark
            in_sel_dict = self.colors[ColorKey.MAIN_SELECT_INACTIVE].dark
        else:
            style_dict = self.colors[contrast_key].light
            sel_dict = self.colors[ColorKey.MAIN_SELECT].light
            in_sel_dict = self.colors[ColorKey.MAIN_SELECT_INACTIVE].light
        widget.configure(style_dict)
        widget.configure(
            insertbackground=str(style_dict["foreground"]),
            highlightbackground=str(style_dict["background"]),
            highlightcolor=str(style_dict["foreground"]),
            selectbackground=str(sel_dict["background"]),
            selectforeground=str(sel_dict["foreground"]),
            inactiveselectbackground=str(in_sel_dict["background"]),
        )

    def focus_widget(self) -> "MainText | TextPeer":
        """Return whether main text or peer last had focus.

        Checks current focus, and if neither, returns the one that had it last.

        Returns:
            Main text widget or peer widget.

        """
        return self.text_peer_focus

    def bind_event(
        self,
        event_string: str,
        func: Callable[[tk.Event], str | None],
        add: bool = False,
        force_break: bool = True,
        bind_all: bool = False,
        bind_peer: bool = False,
    ) -> None:
        """Bind event string to given function. Provides ability to force
        a "break" return in order to stop class binding being executed.

        Args:
            event_string: String describing key/mouse/etc event.
            func: Function to bind to event - may handle return "break" itself.
            add: True to add this binding without removing existing binding.
            force_break: True to always return "break", regardless of return from `func`.
            bind_all: True to bind keystroke to all other widgets as well as maintext
            bind_peer: True to bind keystroke to peer, even if bind_all is False

        """

        def break_func(event: tk.Event) -> Any:
            """Call bound function. Force "break" return if needed."""
            func_ret = func(event)
            return "break" if force_break and not add else func_ret

        self.bind(event_string, break_func, add)
        if bind_all:
            self.bind_all(event_string, break_func, add)
        if bind_peer:
            self.peer.bind(event_string, break_func, add)

    # The following methods are simply calling the Text widget method
    # then updating the linenumbers widget
    def insert(self, index: Any, chars: str, *args: Any) -> None:
        """Override method to ensure line numbers are updated."""
        super().insert(index, chars, *args)
        self._on_change()

    def delete(self, index1: Any, index2: Any = None) -> None:
        """Override method to ensure line numbers are updated."""
        super().delete(index1, index2)
        self._on_change()

    def replace(self, index1: Any, index2: Any, chars: str, *args: Any) -> None:
        """Override method to ensure line numbers are updated.

        Also preserve pagemark locations within the replacement.
        """
        self._replace_preserving_pagemarks(index1, index2, chars, *args)
        self._on_change()

    def replace_all(
        self, search_str: str, replace_str: str, regexp: bool = False
    ) -> None:
        """Replace all occurrences of search string/regex with replacement.

        Args:
            search_str: Search string.
            replace_str: Replacement string.
            regexp: Set to True if `search_str` is a regex.

        """
        whole_file = IndexRange(self.start(), self.end())
        matches = self.find_matches(search_str, whole_file, nocase=False, regexp=regexp)
        for match in reversed(matches):
            start = match.rowcol.index()
            end = f"{start}+{match.count}c"
            self.replace(start, end, replace_str)

    def mark_set(self, markName: str, index: Any) -> None:  # noqa: N803
        """Override method to ensure line numbers are updated when insert cursor is moved."""
        super().mark_set(markName, index)
        if markName == tk.INSERT:
            self._on_change()

    def _do_linenumbers_redraw(self) -> None:
        """Only redraw line numbers once when process becomes idle.

        Several calls to this may be queued by _on_change, but only
        the first will actually do a redraw, because the flag will
        only be true on the first call.
        """
        if self.numbers_need_updating:
            self.numbers_need_updating = False
            self.linenumbers.redraw()
            self.peer_linenumbers.redraw()
            self.colnumbers.redraw()
            self.peer_colnumbers.redraw()

    def add_undo_redo_callback(self, key: str, func: Callable[[], None]) -> None:
        """Add callback function to a list of functions to be called when
        <<Undo>> or <<Redo>> virtual events happen.

        Calling routine has responsibility to remove callback when no longer needed.

        Args:
            key: Key to identify the caller, e.g. dialog class name
            func: Callback function to be added to list.

        """
        self.undo_redo_callbacks[key] = func

    def remove_undo_redo_callback(self, key: str) -> None:
        """Remove callback function from a list of functions to be called when
        <<Undo>> or <<Redo>> virtual events happen.

        OK if called for a dialog that didn't set up a callback.

        Args:
            key: Key to identify the caller, e.g. dialog class name

        """
        if key in self.undo_redo_callbacks:
            del self.undo_redo_callbacks[key]

    def _call_undo_redo_callbacks(self) -> None:
        """Causes all functions registered via `add_undo_redo_callback`
        to be called after idle.
        """
        for func in self.undo_redo_callbacks.values():
            self.after_idle(func)

    def add_config_callback(self, func: Callable[[], None]) -> None:
        """Add callback function to a list of functions to be called when
        widget's configuration changes (e.g. width or height).

        Args:
            func: Callback function to be added to list.

        """
        self.config_callbacks.append(func)

    def _call_config_callbacks(self) -> None:
        """Causes all functions registered via `add_config_callback` to be called."""
        for func in self.config_callbacks:
            func()

    def _on_change(self, *_args: Any) -> None:
        """Callback when visible region of file may have changed.

        By setting flag now, and queuing calls to _do_linenumbers_redraw,
        we ensure the flag will be true for the first call to
        _do_linenumbers_redraw.
        """
        if not self.numbers_need_updating:
            self.root.after_idle(self._do_linenumbers_redraw)
            self.root.after_idle(self._call_config_callbacks)
            self.root.after_idle(self.save_sash_coords)
            self.root.after_idle(self.highlight_quotbrac)
            self.root.after_idle(self.highlight_aligncol)
            self.root.after_idle(self.highlight_cursor_line)
            self.root.after_idle(self.highlight_search)
            self.root.after_idle(self.highlight_regex)
            self.root.after_idle(self.highlight_proofercomment)
            self.root.after_idle(self.highlight_html_tags)
            self.numbers_need_updating = True

    def save_sash_coords(self) -> None:
        """Save the splitter sash coords in Prefs."""
        if preferences.get(PrefKey.SPLIT_TEXT_WINDOW):
            preferences.set(
                PrefKey.SPLIT_TEXT_SASH_COORD, self.paned_text_window.sash_coord(0)[1]
            )

    def grid(self, *args: Any, **kwargs: Any) -> None:
        """Override ``grid``, so placing MainText widget actually places surrounding Frame."""
        return self.frame.grid(*args, **kwargs)

    def change_wrap(self) -> None:
        """Change the wrap mode for the text and peer."""
        wrap: Literal["none", "char", "word"] = (
            tk.WORD if preferences.get(PrefKey.SOFT_WRAP_WORD) else tk.NONE
        )
        maintext().config(wrap=wrap)
        maintext().peer.config(wrap=wrap)

    def show_peer(self) -> None:
        """Show the peer text widget in the text's parent's paned window."""
        self.paned_text_window.add(maintext().peer_frame, minsize=PEER_MIN_SIZE)
        sash_coord = preferences.get(PrefKey.SPLIT_TEXT_SASH_COORD)
        if sash_coord:
            self.paned_text_window.sash_place(0, 0, sash_coord)
        preferences.set(PrefKey.SPLIT_TEXT_WINDOW, True)
        self.peer_linenumbers.theme_change()
        self.peer_colnumbers.theme_change()

    def hide_peer(self) -> None:
        """Remove the peer text widget from the text's parent's paned window."""
        self.paned_text_window.remove(maintext().peer_frame)
        preferences.set(PrefKey.SPLIT_TEXT_WINDOW, False)
        self.focus()  # Return focus to the main text.

    def set_font(self) -> None:
        """Set the font for the main text widget, based on the current Prefs values."""
        self.font.config(
            family=preferences.get(PrefKey.TEXT_FONT_FAMILY),
            size=preferences.get(PrefKey.TEXT_FONT_SIZE),
        )

    def set_spacing1(self) -> None:
        """Set the line spacing1 setting for the text widgets, based on the current Prefs value."""
        self["spacing1"] = preferences.get(PrefKey.TEXT_LINE_SPACING)
        self.peer["spacing1"] = preferences.get(PrefKey.TEXT_LINE_SPACING)

    def set_insertwidth(self) -> None:
        """Set the insert cursor width for the text widgets, based on the current Prefs value."""
        width = max(preferences.get(PrefKey.TEXT_CURSOR_WIDTH), 1)
        self["insertwidth"] = width
        self.peer["insertwidth"] = width

        # On some systems, window isn't updated properly, so temporarily select all
        # then restore selection to force it to update.
        # Also restore after idle, or Linux version doesn't update.
        ranges = self.selected_ranges()
        self.do_select(IndexRange(self.start(), self.end()))
        self.restore_selection_ranges(ranges)
        self.after_idle(lambda: self.restore_selection_ranges(ranges))

    def show_line_numbers(self, show: bool) -> None:
        """Show or hide line numbers.

        Args:
            show: True to show, False to hide.

        """
        if show:
            self.linenumbers.grid()
            self.peer_linenumbers.grid()
        else:
            self.linenumbers.grid_remove()
            self.peer_linenumbers.grid_remove()

    def show_column_numbers(self, show: bool) -> None:
        """Show or hide column numbers.

        Args:
            show: True to show, False to hide.

        """
        if show:
            self.colnumbers.grid()
            self.peer_colnumbers.grid()
        else:
            self.colnumbers.grid_remove()
            self.peer_colnumbers.grid_remove()

    def key_bind(
        self, keyevent: str, handler: Callable[[Any], None], bind_all: bool
    ) -> None:
        """Bind lower & uppercase versions of ``keyevent`` to ``handler``
        in main text window, and all other widgets.

        If this is not done, then use of Caps Lock key causes confusing
        behavior, because pressing ``Ctrl`` and ``s`` sends ``Ctrl+S``.

        Args:
            keyevent: Key event to trigger call to ``handler``.
            handler: Callback function to be bound to ``keyevent``.
            bind_all: True to bind keystroke to all other widgets as well as maintext

        """
        lk = re.sub("(?<=[^A-Za-z])[A-Z]>$", lambda m: m.group(0).lower(), keyevent)
        uk = re.sub("(?<=[^A-Za-z])[a-z]>$", lambda m: m.group(0).upper(), keyevent)

        self.bind_event(lk, handler, bind_all=bind_all, bind_peer=True)
        self.bind_event(uk, handler, bind_all=bind_all, bind_peer=True)

    #
    # Handle "modified" flag
    #
    def add_modified_callback(self, func: Callable[[], None]) -> None:
        """Add callback function to a list of functions to be called when
        widget's modified flag changes.

        Args:
            func: Callback function to be added to list.

        """
        self.modified_callbacks.append(func)

    def modify_flag_changed_callback(self) -> None:
        """Method to call all registered `self.modified_callbacks`.

        Causes all functions registered via ``add_modified_callback`` to be called,
        whenever the widget's modified flag is changed - not just when changed to True.
        """
        for func in self.modified_callbacks:
            func()

    def set_modified(self, mod: bool) -> None:
        """Manually set widget's modified flag (may trigger call to
        ```modify_flag_changed_callback```).

        Args:
            mod: Boolean setting for widget's modified flag.

        """
        self.edit_modified(mod)

    def is_modified(self) -> bool:
        """Return whether widget's text has been modified."""
        return self.edit_modified()

    def do_save(self, fname: str, clear_modified_flag: bool = True) -> None:
        """Save widget's text to file.

        Args:
            fname: Name of file to save text to.
            clear_modified_flag: Set False if "modified" flag should not be cleared on save.

        """
        # Tidy file before saving
        self.delete_eop_blank_lines()
        self.delete_eol_whitespace()
        with open(fname, "w", encoding="utf-8") as fh:
            fh.write(maintext().reverse_rtl(self.get_text()))
        if clear_modified_flag:
            self.set_modified(False)

    def do_open(self, fname: str) -> None:
        """Load text from file into widget.

        Args:
            fname: Name of file to load text from.

        """
        warnings = []
        self.delete("1.0", tk.END)
        try:
            with open(fname, encoding="utf-8") as fh:
                self.insert(tk.END, maintext().reverse_rtl(fh.read()))
        except UnicodeDecodeError:
            warnings.append("Unable to open as UTF-8, so opened as ISO-8859-1.")
            with open(fname, encoding="iso-8859-1") as fh:
                self.insert(tk.END, fh.read())
        # Remove BOM from first line if present
        if bom_match := self.find_match(
            "\ufeff", IndexRange("1.0", self.index("1.0 lineend"))
        ):
            warnings.append("BOM detected and removed from file.")
            self.delete(bom_match.rowcol.index())
        if warnings:
            warnings.append(
                "Check encoding is correct.\nNote that files will be saved as UTF-8 without BOM"
            )
            logger.error("\n".join(warnings))
        self.reset()

    def do_close(self) -> None:
        """Close current file and clear widget."""
        self.delete("1.0", tk.END)
        self.reset()

    def reset(self) -> None:
        """Reset widget & variables when new file opened or closed."""
        self.set_modified(False)
        self.edit_reset()
        self.store_page_mark("")
        self.go_clear()

    def undo_block_begin(self) -> None:
        """Begin a block of changes that will be undone with one undo operation.

        Block is automatically closed when system becomes idle. Note that calling
        `Busy.busy()` can make this happen prematurely, so `busy` should be called
        before `undo_block_begin`.

        Note: this version does not support nesting of blocks.
        """
        self.config(autoseparators=False)
        self.edit_separator()
        self.after_idle(self.undo_block_end)

    def undo_block_end(self) -> None:
        """End a block of changes that will be undone with one undo operation.

        Normally called automatically when system becomes idle, but can safely be
        called manually if required, e.g. to start & end two blocks within one
        user operation.

        Note: this version does not support nesting of blocks.
        """
        self.edit_separator()
        self.config(autoseparators=True)

    def go_back(self) -> None:
        """Go back to previous history location."""
        self.clear_selection()
        self.focus_widget().location_history.back()

    def populate_back_menu(self, menu: tk.Menu) -> None:
        """Populate back history location menu."""
        wgt = self.focus_widget()
        menu.add_command(label="Back location history")
        menu.add_separator()
        start = max(0, wgt.location_history.history_index - 10)
        for idx in range(wgt.location_history.history_index - 1, start - 1, -1):
            self._populate_menu(menu, idx)

    def populate_forward_menu(self, menu: tk.Menu) -> None:
        """Populate forward history location menu."""
        wgt = self.focus_widget()
        menu.add_command(label="Forward location history")
        menu.add_separator()
        end = min(
            len(wgt.location_history.history_marks),
            self.location_history.history_index + 11,
        )
        for idx in range(wgt.location_history.history_index + 1, end):
            self._populate_menu(menu, idx)

    def _populate_menu(self, menu: tk.Menu, idx: int) -> None:
        """Populate entry in history location menu."""
        wgt = self.focus_widget()
        mark = wgt.location_history.history_marks[idx]
        mark_rowcol = maintext().rowcol(mark)
        line, col = mark_rowcol.row, mark_rowcol.col

        text = wgt.get(f"{line}.0", f"{line}.end")
        if not text:
            text = "⏎"
        label = f"{line}.{col}:  {text[:50]}"

        menu.add_command(
            label=label,
            command=lambda i=idx: wgt.location_history.goto_history_index(i),
        )

    def go_forward(self) -> None:
        """Go forward to next history location."""
        self.clear_selection()
        self.focus_widget().location_history.forward()

    def go_clear(self) -> None:
        """Clear location history for maintext and peer."""
        self.location_history.clear()
        self.peer.location_history.clear()

    def get_insert_index(self) -> IndexRowCol:
        """Return index of the insert cursor as IndexRowCol object.

        Returns:
            IndexRowCol containing position of the insert cursor.

        """
        return IndexRowCol(self.focus_widget().index(tk.INSERT))

    def set_insert_index(
        self,
        insert_pos: IndexRowCol,
        focus: bool = True,
        focus_widget: "MainText | TextPeer | None" = None,
        see_end_rowcol: IndexRowCol | None = None,
        top_of_page: bool = False,
        store_location: bool = True,
    ) -> None:
        """Set the position of the insert cursor.

        Args:
            insert_pos: Location to position insert cursor.
            focus: Optional, False means focus will not be forced to maintext
            focus_widget: Optionally set index in this widget, not the default
            see_end_rowcol: Optional rowcol marking the end of the text to be seen.
                If specified, and its row is the same as `insert_pos.row`, then the
                final `see` uses the mid point of these two positions. Will only
                change things if there are long lines that don't fit in screen width.
            top_of_page: If given, instead of centering index position vertically on
                screen, position it near top of page.
            store_location: Set False if current location should not be stored in
                history before insert cursor is moved.

        """
        if focus_widget is None:
            focus_widget = self.focus_widget()
        if store_location:
            focus_widget.location_history.push()
        insert_index = insert_pos.index()
        focus_widget.mark_set(tk.INSERT, insert_index)
        focus_widget.see(insert_index)
        # Check where insert index is, and where we want it, then
        # scroll up/down to get it right.
        # Use dlineinfo to make it cope with soft-wrapping, i.e. displayed lines
        # not lines of text in the file
        target_info = focus_widget.dlineinfo(insert_index)
        if target_info is not None:
            target_y = target_info[1]
            line_height = target_info[3]
            if top_of_page:
                top_y = int(focus_widget.cget("borderwidth"))
                desired_y = top_y + 2 * line_height
            else:
                desired_y = focus_widget.winfo_height() // 2
            delta = round((target_y - desired_y) / line_height)
            focus_widget.yview_scroll(delta, "units")

        # If an endpoint hint is given, try to improve the "see" position horizontally
        # by first seeing the endpoint, before seeing the start point, then the mid-point
        if see_end_rowcol is not None and insert_pos.row == see_end_rowcol.row:
            focus_widget.see(see_end_rowcol.index())
        focus_widget.see(insert_index)
        # Final attempt to improve the "see" position horizontally
        # by using the midpoint of the match to help with offscreen long lines
        if see_end_rowcol is not None and insert_pos.row == see_end_rowcol.row:
            focus_widget.see(
                f"{insert_pos.row}.{int((insert_pos.col + see_end_rowcol.col) / 2)}"
            )
        if focus:
            focus_widget.focus_set()

    def set_mark_position(
        self,
        mark: str,
        position: IndexRowCol,
        gravity: Literal["left", "right"] = tk.LEFT,
    ) -> None:
        """Set the position of a mark and its gravity.

        Args:
            mark: Name of mark.
            position: Location to position mark.
            gravity: tk.LEFT(default) to stick to left character; tk.RIGHT to stick to right

        """
        self.mark_set(mark, position.index())
        self.mark_gravity(mark, gravity)

    def clear_marks(self, mark_prefix: str) -> None:
        """Clear marks with given prefix.

        Arg:
            mark_prefix: Prefix of marks to be cleared.
        """
        for mark in self.mark_names():
            if mark.startswith(mark_prefix):
                self.mark_unset(mark)

    def get_text(self) -> str:
        """Return all the text from the text widget.

        Strips final additional newline that widget adds at tk.END.

        Returns:
            String containing text widget contents.

        """
        return self.get(1.0, f"{tk.END}-1c")

    def get_lines(self) -> Generator[tuple[str, int], None, None]:
        """Yield each line & line number in main text window."""
        for line_num in range(1, self.end().row + 1):
            line = maintext().get(f"{line_num}.0", f"{line_num}.0 lineend")
            yield line, line_num

    def toggle_selection_type(self) -> None:
        """Switch regular selection to column selection or vice versa."""
        sel_ranges = self.selected_ranges()
        if len(sel_ranges) > 1:
            self.do_select(IndexRange(sel_ranges[0].start, sel_ranges[-1].end))
        else:
            self.columnize_selection()

    def columnize_copy(self) -> None:
        """Columnize the current selection and copy it."""
        self.columnize_selection()
        self.column_copy_cut()

    def columnize_cut(self) -> None:
        """Columnize the current selection and copy it."""
        self.columnize_selection()
        self.column_copy_cut(cut=True)

    def columnize_paste(self) -> None:
        """Columnize the current selection, if any, and paste the clipboard contents."""
        self.columnize_selection()
        self.column_paste()

    def columnize_selection(self) -> None:
        """Adjust current selection to column mode,
        spanning a block defined by the two given corners.
        """
        if not (ranges := self.selected_ranges()):
            return
        self.do_column_select(IndexRange(ranges[0].start, ranges[-1].end))

    def do_column_select(self, col_range: IndexRange) -> None:
        """Use multiple selection ranges to select a block
        defined by the start & end of the given range.

        Args:
            col_range: IndexRange containing corners of block to be selected.

        """
        self.clear_selection()
        min_row = min(col_range.start.row, col_range.end.row)
        max_row = max(col_range.start.row, col_range.end.row)
        min_col = min(col_range.start.col, col_range.end.col)
        max_col = max(col_range.start.col, col_range.end.col)
        for line in range(min_row, max_row + 1):
            beg = IndexRowCol(line, min_col).index()
            end = IndexRowCol(line, max_col).index()
            self.focus_widget().tag_add("sel", beg, end)

    def clear_selection(self) -> None:
        """Clear any current text selection."""
        self.focus_widget().tag_remove("sel", "1.0", tk.END)

    def do_select(self, sel_range: IndexRange) -> None:
        """Select the given range of text.

        Args:
            sel_range: IndexRange containing start and end of text to be selected.

        """
        self.clear_selection()
        self.focus_widget().tag_add(
            "sel", sel_range.start.index(), sel_range.end.index()
        )

    def selected_ranges(self) -> list[IndexRange]:
        """Get the ranges of text marked with the `sel` tag.

        Returns:
            List of IndexRange objects indicating the selected range(s)
            Each range covers one line of selection from the leftmost
            to the rightmost selected columns in the first/last rows.
            If column is greater than line length it equates to end of line.

        """
        ranges = self.focus_widget().tag_ranges("sel")
        assert len(ranges) % 2 == 0
        sel_ranges = []
        if len(ranges) > 0:
            if len(ranges) == 2:
                # Deal with normal (single) selection first
                sel_ranges.append(IndexRange(ranges[0], ranges[1]))
            else:
                # Now column selection (read in conjunction with do_column_select)
                start_rowcol = IndexRowCol(ranges[0])
                end_rowcol = IndexRowCol(ranges[-1])
                minidx = min(ranges, key=lambda x: IndexRowCol(x).col)
                mincol = IndexRowCol(minidx).col
                maxidx = max(ranges, key=lambda x: IndexRowCol(x).col)
                maxcol = IndexRowCol(maxidx).col
                for row in range(start_rowcol.row, end_rowcol.row + 1):
                    start = IndexRowCol(row, mincol)
                    end = IndexRowCol(row, maxcol)
                    sel_ranges.append(IndexRange(start, end))
        return sel_ranges

    def selected_text(self) -> str:
        """Get the first chunk of text marked with the `sel` tag.

        Returns:
            String containing the selected text, or empty string if none selected.

        """
        ranges = self.focus_widget().tag_ranges("sel")
        assert len(ranges) % 2 == 0
        if ranges:
            return self.get(ranges[0], ranges[1])
        return ""

    def save_selection_ranges(self) -> None:
        """Save current selection ranges if they have changed since last call.

        Also save previous selection ranges, if beginning and end have both changed,
        so they can be restored if needed.
        """
        ranges = maintext().selected_ranges()
        # Inequality tests below rely on IndexCol/IndexRange having `__eq__` method
        if ranges != self.current_sel_ranges:
            # Problem is when the user drags to select, you can get multiple calls to this function,
            # which are really all the same selection. Possible better solution in future, but for now,
            # only save into prev if both the start and end are different to the last call.
            # Also save into prev if there were ranges on previous call, but not this one, i.e. the
            # selection has been cancelled.
            if self.current_sel_ranges and (
                (
                    ranges
                    and ranges[0].start != self.current_sel_ranges[0].start
                    and ranges[-1].end != self.current_sel_ranges[-1].end
                )
                or not ranges
            ):
                self.prev_sel_ranges = self.current_sel_ranges.copy()
            self.current_sel_ranges = ranges.copy()

    def restore_selection_ranges(self, ranges: list[IndexRange] | None = None) -> None:
        """Restore previous selection ranges.

        Args:
            ranges: Selection ranges to restore - defaults to previous selection range

        """
        if ranges is None:
            ranges = self.prev_sel_ranges
        if len(ranges) == 0:
            self.clear_selection()
        elif len(ranges) == 1:
            self.do_select(ranges[0])
        elif len(ranges) > 1:
            col_range = IndexRange(ranges[0].start, ranges[-1].end)
            self.do_column_select(col_range)
        self.focus()

    def selection_ranges_store_with_marks(self) -> None:
        """Set marks at start and end of selection range(s).

        This means selection can be restored even if line/col numbers have changed.
        """
        mark = "1.0"
        # Delete all selection-range marks carefully to avoid accessing a deleted one
        while mark_next := self.mark_next(mark):
            if mark_next.startswith((SELECTION_MARK_START, SELECTION_MARK_END)):
                mark = self.index(mark_next)
                self.mark_unset(mark_next)
            else:
                mark = mark_next
        for idx, sel_range in enumerate(self.selected_ranges()):
            self.set_mark_position(
                f"{SELECTION_MARK_START}{idx}", sel_range.start, gravity=tk.LEFT
            )
            self.set_mark_position(
                f"{SELECTION_MARK_END}{idx}", sel_range.end, gravity=tk.RIGHT
            )

    def selection_ranges_restore_from_marks(self) -> None:
        """Set selection range(s) from the selection-range marks.

        Assumes marks occur in pairs at start/end of ranges.
        """
        self.clear_selection()
        next_mark = self.mark_next("1.0")
        while next_mark:
            mark = next_mark
            if mark.startswith(SELECTION_MARK_START):
                start_mark = mark
            elif mark.startswith(SELECTION_MARK_END):
                assert start_mark
                self.focus_widget().tag_add("sel", start_mark, mark)
            next_mark = self.mark_next(mark)

    def current_character(self) -> str:
        """Return "current" character, i.e. the selected char if just one
        is selected; the character after the insert cursor if none is
        selected; empty string otherwise.
        """
        sel_ranges = self.selected_ranges()
        if len(sel_ranges) == 0:
            return self.get(self.get_insert_index().index())
        if len(sel_ranges) == 1:
            char = self.selected_text()
            return char if len(char) == 1 else ""
        return ""

    def column_delete(self) -> None:
        """Delete the selected column text."""
        if not (ranges := self.selected_ranges()):
            return
        for _range in ranges:
            self.delete(_range.start.index(), _range.end.index())

    def column_copy_cut(self, cut: bool = False) -> None:
        """Copy or cut the selected text to the clipboard.

        A newline character is inserted between each line.

        Args:
            cut: True if cut is required, defaults to False (copy)

        """
        if not (ranges := self.selected_ranges()):
            return
        self.clipboard_clear()
        for _range in ranges:
            start = _range.start.index()
            end = _range.end.index()
            string = self.get(start, end)
            if cut:
                self.delete(start, end)
            self.clipboard_append(string + "\n")

    def column_paste(self) -> None:
        """Paste the clipboard text column-wise, overwriting any selected text.

        If more lines in clipboard than selected ranges, remaining lines will be
        inserted in the same column in lines below. If more selected ranges than
        clipboard lines, clipboard will be repeated until all selected ranges are
        replaced.
        """
        # Trap empty clipboard or no STRING representation
        try:
            clipboard = self.clipboard_get()
        except tk.TclError:
            return
        cliplines = clipboard.splitlines()
        if not cliplines:
            return
        num_cliplines = len(cliplines)

        # If nothing selected, set up an empty selection range at the current insert position
        sel_ranges = self.selected_ranges()
        ranges = []
        if sel_ranges:
            start_rowcol = sel_ranges[0].start
            end_rowcol = sel_ranges[-1].end
            for row in range(start_rowcol.row, end_rowcol.row + 1):
                rbeg = IndexRowCol(row, start_rowcol.col)
                rend = IndexRowCol(row, end_rowcol.col)
                ranges.append(IndexRange(rbeg, rend))
        else:
            insert_index = self.get_insert_index()
            ranges.append(IndexRange(insert_index, insert_index))
        num_ranges = len(ranges)

        # Add any necessary newlines if near end of file
        min_row = ranges[0].start.row
        max_row = min_row + max(num_cliplines, num_ranges)
        end_index = self.rowcol(IndexRowCol(max_row, 0).index())
        if max_row > end_index.row:
            self.insert(
                end_index.index() + " lineend", "\n" * (max_row - end_index.row)
            )

        for line in range(max(num_cliplines, num_ranges)):
            # Add any necessary spaces if line being pasted into is too short
            start_rowcol = IndexRowCol(ranges[0].start.row + line, ranges[0].start.col)
            end_rowcol = IndexRowCol(ranges[0].start.row + line, ranges[-1].end.col)
            end_index = self.rowcol(end_rowcol.index())
            nspaces = start_rowcol.col - end_index.col
            if nspaces > 0:
                self.insert(end_index.index(), " " * nspaces)

            clipline = cliplines[line % num_cliplines]
            if line < num_ranges:
                self.replace(start_rowcol.index(), end_rowcol.index(), clipline)
            else:
                self.insert(start_rowcol.index(), clipline)
        rowcol = self.rowcol(f"{start_rowcol.index()} + {len(clipline)}c")
        self.set_insert_index(rowcol)

    def paste_rtl(self) -> None:
        """Paste the clipboard text assuming it is RTL text."""
        # Trap empty clipboard or no STRING representation
        try:
            clipboard = self.clipboard_get()
        except tk.TclError:
            return
        clipboard = self.reverse_rtl(clipboard)
        insert_in_focus_widget(clipboard)

    def reverse_rtl(self, text: str) -> str:
        """Reverse sections of RTL text within string."""
        autofix_rtl = preferences.get(PrefKey.AUTOFIX_RTL_TEXT)
        if autofix_rtl == "word":
            return RTL_SCRIPT_REGEX.sub(
                lambda match: " ".join(reversed(match.group().split(" "))),
                text,
            )
        if autofix_rtl == "char":
            return RTL_SCRIPT_REGEX.sub(
                lambda match: match.group()[::-1],
                text,
            )
        return text

    def surround_rtl(self) -> None:
        """Surround the selected text with RLM...LRM Unicode markers."""
        for a_range in self.selected_ranges():
            maintext().insert(a_range.end.index(), "\u200e")
            maintext().insert(a_range.start.index(), "\u200f")

    def clipboard_append(self, string: str, **kw: Any) -> None:
        """Override appending text to clipboard to deal with macOS limitation."""
        super().clipboard_append(string, **kw)
        self.clipboard_fix()

    def clipboard_fix(self) -> None:
        """Deal with macOS-specific clipboard limitation.

        The purpose of this is to set the clipboard by non-Tcl/Tk means.
        This should bypass the bug where Tcl/Tk doesn't update the macOS
        system clipboard counter. Some apps, e.g. BBEdit, need this to detect the
        clipboard has changed: https://github.com/python/cpython/issues/104613
        """
        if self.clipboard_fix_pending or not is_mac():
            return

        def _fix() -> None:
            """Use pbcopy macOS command to "touch" the clipboard contents."""
            try:
                with subprocess.Popen(
                    ["/usr/bin/pbcopy"], stdin=subprocess.PIPE
                ) as proc:
                    proc.communicate(input=self.clipboard_get().encode())
            except tk.TclError:
                pass
            self.clipboard_fix_pending = False

        self.clipboard_fix_pending = True
        self.after_idle(_fix)

    def smart_copy(self) -> str:
        """Do column copy if multiple ranges selected, else default copy."""
        if len(self.selected_ranges()) <= 1:
            self.clipboard_fix()
            return ""  # Permit default behavior to happen
        self.column_copy_cut()
        return "break"  # Skip default behavior

    def smart_cut(self) -> str:
        """Do column cut if multiple ranges selected, else default cut."""
        if len(self.selected_ranges()) <= 1:
            self.clipboard_fix()
            return ""  # Permit default behavior to happen
        self.column_copy_cut(cut=True)
        return "break"  # Skip default behavior

    def smart_paste(self) -> str:
        """Do column paste if multiple ranges selected, else default paste."""
        # Afterwards, make sure insert cursor is visible
        self.after_idle(lambda: self.see(tk.INSERT))
        self.undo_block_begin()  # Undo it all in one block
        sel_range = self.selected_ranges()
        # Linux default behavior doesn't clear any current selection when pasting,
        # so do it manually (on all platforms - harmless on Windows/Mac)
        if len(sel_range) == 1:
            self.delete(sel_range[0].start.index(), sel_range[0].end.index())
        if len(sel_range) <= 1:
            return ""  # Permit default behavior to happen
        self.column_paste()
        return "break"  # Skip default behavior

    def smart_delete(self) -> str:
        """Do column delete if multiple ranges selected, else default backspace."""
        if len(self.selected_ranges()) <= 1:
            return ""  # Permit default behavior to happen
        self.column_delete()
        return "break"  # Skip default behavior

    def del_word(self, event: tk.Event, idir: int) -> None:
        """Delete word backward or forward.
        For consistency, use Ctrl+arrow keys for "word" movement.
        """
        assert isinstance(event.widget, tk.Text)
        wgt = event.widget
        self.undo_block_begin()
        old_ins = wgt.index(tk.INSERT)
        modifier = "Option" if is_mac() else "Control"
        if idir > 0:
            wgt.event_generate(f"<{modifier}-Right>")
            wgt.delete(old_ins, tk.INSERT)
        else:
            wgt.event_generate(f"<{modifier}-Left>")
            wgt.delete(tk.INSERT, old_ins)

    def column_select_click_action(self, start: IndexRowCol) -> None:
        """Do what needs to be done when the user clicks to start column selection.
        Since user can click first then press modifier key, or hold modifier while
        clicking, there are two routes into this point.

        Args:
            start: Start index of column selection.

        """
        self.cancel_drag_sel()
        self.focus_widget().config(cursor="tcross")
        self.column_select_start(start)
        self._autoscroll_active = True

    def column_select_click(self, event: tk.Event) -> None:
        """Callback when column selection is started via mouse click.

        Args:
            event: Event containing mouse coordinates.

        """
        # Starting a column selection needs to manually set focus on the main/peer
        # Force an update so the focus is actually set before it's queried during motion
        self.cancel_drag_sel()
        event.widget.focus()
        event.widget.update()
        self.column_select_click_action(self.rowcol(f"@{event.x},{event.y}"))

    def column_select_motion(self, event: tk.Event) -> None:
        """Callback when column selection continues via mouse motion.

        Jiggery-pokery needed because if mouse is on a short (or empty) line,
        and mouse position is to right of the last character, its column
        reported with by "@x,y" is the end of the line, not the screen column
        of the mouse location.

        Args:
            event: Event containing mouse coordinates.

        """
        assert isinstance(event.widget, tk.Text)
        self.cancel_drag_sel()
        cur_rowcol = self.rowcol(f"@{event.x},{event.y}")
        # In case we get here without ever having clicked (can happen if user tries
        # to extend column selection as first action this run of the program)
        try:
            anchor_rowcol = self.rowcol(TK_ANCHOR_MARK)
        except tk.TclError:
            anchor_rowcol = cur_rowcol
            self.mark_set(TK_ANCHOR_MARK, cur_rowcol.index())  # Reasonable fallback
        # Find longest visible line between start of selection and current mouse location
        minrow = min(anchor_rowcol.row, cur_rowcol.row)
        # No point starting before first line of screen
        toprow = self.rowcol("@0,0").row
        minrow = max(minrow, toprow)
        maxrow = max(anchor_rowcol.row, cur_rowcol.row)
        maxlen = -1
        y_maxlen = -1
        for row in range(minrow, maxrow + 1):
            geometry = event.widget.bbox(f"{row}.{cur_rowcol.col}")
            if geometry is None:
                continue
            line_len = len(self.get(f"{row}.0", f"{row}.0 lineend"))
            if line_len > maxlen:
                maxlen = line_len
                y_maxlen = geometry[1]
        # Find which column mouse would be at if it was over the longest line
        # but in the same horizontal position - this is the "true" mouse column
        # Get y of longest line, and use actual x of mouse
        truecol_rowcol = self.rowcol(f"@{event.x},{y_maxlen}")
        # At last, we can set the column in cur_rowcol to the "screen" column
        # which is what we need to pass to do_column_select().
        cur_rowcol.col = truecol_rowcol.col

        # Attempt to start up column selection if arriving here without a previous click
        # to start, e.g. user presses modifier key after beginning mouse-drag selection.
        if not self.column_selecting:
            ranges = self.selected_ranges()
            if not ranges:  # Fallback to using insert cursor position
                insert_rowcol = self.get_insert_index()
                ranges = [IndexRange(insert_rowcol, insert_rowcol)]
            if self.compare(cur_rowcol.index(), ">", ranges[0].start.index()):
                anchor = ranges[0].start
            else:
                anchor = ranges[-1].end
            self.column_select_start(anchor)
            self.column_select_click_action(anchor)  # Fake a column_select_click

        self.do_column_select(IndexRange(self.rowcol(TK_ANCHOR_MARK), cur_rowcol))

        # Handle scrolling past edge of widget
        if self._autoscroll_active:
            self._autoscroll_callback(event)

    def column_select_release(self, event: tk.Event) -> None:
        """Callback when column selection is stopped via mouse button release.

        Args:
            event: Event containing mouse coordinates.

        """
        assert isinstance(event.widget, tk.Text)
        self.cancel_drag_sel()
        self._autoscroll_active = False
        self.column_select_motion(event)
        self.column_select_stop(event)
        event.widget.mark_set(tk.INSERT, f"@{event.x},{event.y}")

    def column_select_start(self, anchor: IndexRowCol) -> None:
        """Begin column selection.

        Args:
            anchor: Selection anchor (start point) - this is also used by Tk
                    if user switches to normal selection style.

        """
        self.cancel_drag_sel()
        self.mark_set(TK_ANCHOR_MARK, anchor.index())
        self.column_selecting = True

    def column_select_stop(self, event: tk.Event) -> None:
        """Stop column selection."""
        assert isinstance(event.widget, tk.Text)
        self.cancel_drag_sel()
        self.column_selecting = False
        event.widget.config(cursor="")

    def start_drag_sel(self, event: tk.Event) -> str:
        """Start dragging selected text."""
        assert isinstance(event.widget, tk.Text)
        self._on_change()
        self.drag_start_click = (event.x, event.y)
        index = event.widget.index(f"@{event.x},{event.y}")
        sel_ranges = self.selected_ranges()
        if len(sel_ranges) != 1:  # No selection or column selection
            return ""
        sel_start = sel_ranges[0].start.index()
        sel_end = sel_ranges[0].end.index()

        if self.compare(index, "<", sel_start) or self.compare(index, ">=", sel_end):
            return ""
        self.drag_start_index = sel_start  # Index of start of text
        self.drag_text = self.get(sel_start, sel_end)  # Text being dragged
        self.dragging = True  # We've started dragging
        self.drag_cursor = False  # Haven't changed cursor yet
        return "break"

    def do_drag_sel(self, event: tk.Event) -> str:
        """Do the dragging of selected text."""
        assert isinstance(event.widget, tk.Text)
        if not self.dragging:
            return ""
        # Return if mouse hasn't moved since initial click
        if self.drag_start_click == (event.x, event.y):
            return ""
        # Once we start dragging, clear initial click position
        self.drag_start_click = (-1, -1)

        # If first time move, change cursor and actually create the drag window
        if not self.drag_cursor:
            self._create_drag_window(event)
            event.widget.config(cursor="fleur")
            self.drag_cursor = True
        event.widget.mark_set(tk.INSERT, self._get_drag_index(event))
        event.widget.see(tk.INSERT)
        self._move_drag_window(event)

        return "break"

    def end_drag_sel(self, event: tk.Event) -> str:
        """End dragging of text, dropping it if appropriate."""
        assert isinstance(event.widget, tk.Text)
        if not self.dragging:
            return ""
        self.cancel_drag_sel()
        self.set_mark_position(
            "seldroptarget", IndexRowCol(self._get_drag_index(event))
        )

        # Don't drop onto the original selection - that is equivalent of
        # just clicking in the selection
        end_index = event.widget.index(
            f"{self.drag_start_index} + {len(self.drag_text)}c"
        )
        copying = self._is_drag_copy_mode(event)
        if (
            self.compare("seldroptarget", ">", self.drag_start_index)
            and self.compare("seldroptarget", "<", end_index)
        ) or (
            self.compare("seldroptarget", ">=", self.drag_start_index)
            and self.compare("seldroptarget", "<=", end_index)
            and not copying
        ):
            self.clear_selection()
            event.widget.mark_set(tk.INSERT, "seldroptarget")
            return ""

        # Handle dropping - may need to delete text from original position
        self.undo_block_begin()
        if not copying:
            self.delete(
                self.drag_start_index,
                f"{self.drag_start_index} + {len(self.drag_text)}c",
            )
        self.insert("seldroptarget", self.drag_text)

        # Select newly dropped text instead
        self.tag_remove("sel", "1.0", "end")
        self.tag_add("sel", "seldroptarget", f"seldroptarget + {len(self.drag_text)}c")
        return "break"

    def cancel_drag_sel(self) -> None:
        """Cancel dragging selected text."""
        if not self.dragging:
            return
        self.dragging = False
        self._delete_drag_window()
        self.config(cursor="")
        self.peer.config(cursor="")
        self.drag_cursor = False
        self.drag_start_click = (-1, -1)

    def _get_drag_index(self, event: tk.Event) -> str:
        """Get index from event with slight offset, or it feels as though
        it goes to the left of the character too soon.
        """
        assert isinstance(event.widget, tk.Text)
        return event.widget.index(f"@{event.x + 5},{event.y}")

    def _create_drag_window(self, event: tk.Event) -> None:
        """Create a window previewing the text being dragged."""
        self.drag_window = tk.Toplevel(event.widget)
        self.drag_window.overrideredirect(True)  # No window manager frame
        self.drag_window.attributes("-topmost", True)
        self.drag_window.attributes("-alpha", 0.6)
        truncated_text = self._get_truncated_drag_preview(self.drag_text)
        tk.Label(
            self.drag_window,
            text=truncated_text,
            relief="solid",
            bd=1,
            justify="left",
            anchor="w",
        ).grid(row=0, column=0)
        self.drag_copy_label = tk.Label(
            self.drag_window,
            text="+",
            relief="solid",
            bd=1,
        )
        self.drag_copy_label.grid(row=0, column=1, sticky="NSEW")
        if not self._is_drag_copy_mode(event):
            self.drag_copy_label.grid_remove()
        self._move_drag_window(event)

    def _move_drag_window(self, event: tk.Event) -> None:
        """Move the drag preview window with the cursor."""
        assert isinstance(event.widget, tk.Text)
        if self.drag_window is None:
            return
        # Position drag preview window 10 pixels  south east of the cursor
        x = event.widget.winfo_rootx() + event.x + 10
        y = event.widget.winfo_rooty() + event.y + 10
        self.drag_window.geometry(f"+{x}+{y}")
        assert self.drag_copy_label is not None
        if self._is_drag_copy_mode(event):
            self.drag_copy_label.grid()  # Show "+" label/cursor when copying
            event.widget.config(cursor="cross")
        else:
            self.drag_copy_label.grid_remove()  # Hide "+" label & use 4-way arrow cursor when moving
            event.widget.config(cursor="fleur")

    def _delete_drag_window(self) -> None:
        """Delete the drag preview window."""
        if self.drag_window is None:
            return
        self.drag_window.destroy()
        self.drag_window = None

    def _is_drag_copy_mode(self, event: tk.Event) -> bool:
        """Return whether select drag should be copying."""
        # Shift, Ctrl, (Cmd)
        mods = 0x0001 | 0x0004 | 0x0008 if is_mac() else 0x0001 | 0x0004
        return bool(int(event.state) & mods)

    def _get_truncated_drag_preview(self, text: str) -> str:
        """Get a truncated version of the drag text."""
        max_lines = 3
        max_chars = 20
        lines = text.splitlines()

        truncated_lines = []
        for i, line in enumerate(lines):
            if i >= max_lines:
                break
            # If any line is too long, set last char to ellipsis
            if len(line) > max_chars:
                truncated_lines.append(line[: max_chars - 1] + "…")
            else:
                truncated_lines.append(line)

        # If too many lines, set last char of last line to ellipsis
        if len(lines) > max_lines:
            truncated_lines[-1] = truncated_lines[-1][: max_chars - 1] + "…"

        return "\n".join(truncated_lines)

    def rowcol(self, index: str) -> IndexRowCol:
        """Return IndexRowCol corresponding to given index in maintext/peer.

        Args:
            index: Index to position in maintext.

        Returns:
            IndexRowCol representing the position.

        """
        return IndexRowCol(self.focus_widget().index(index))

    def start(self) -> IndexRowCol:
        """Return IndexRowCol for start of text in widget, i.e. "1.0"."""
        return self.rowcol("1.0")

    def end(self) -> IndexRowCol:
        """Return IndexRowCol for end of text in widget, i.e. "end - 1c"
        because text widget "end" is start of line below last char.
        """
        return self.rowcol(tk.END + "-1c")

    def start_to_end(self) -> IndexRange:
        """Return IndexRange from start to end of file."""
        return IndexRange(self.start(), self.end())

    def move_to_selection_start(self, force_line: bool = False) -> str:
        """Set insert position to start of any selection text.

        Args:
            force_line: True to force movement to start/end of relevant line

        """
        return self._move_to_selection_edge(end=False, force_line=force_line)

    def move_to_selection_end(self, force_line: bool = False) -> str:
        """Set insert position to end of any selection text.

        Args:
            force_line: True to force movement to start/end of relevant line

        """
        return self._move_to_selection_edge(end=True, force_line=force_line)

    def _move_to_selection_edge(self, end: bool, force_line: bool = False) -> str:
        """Set insert position to start or end of selection text.

        Args:
            end: True for end, False for start.
            force_line: True to force movement to start/end of relevant line

        """
        sel_ranges = self.selected_ranges()
        if not sel_ranges:
            if force_line:
                sel_ranges.append(
                    IndexRange(
                        maintext().get_insert_index(), maintext().get_insert_index()
                    )
                )
            else:
                return ""
        pos = sel_ranges[-1].end if end else sel_ranges[0].start
        idx = pos.index()
        if force_line:
            idx += " lineend" if end else "linestart"
        # Use low-level calls to avoid "see" behavior of set_insert_index
        self.focus_widget().mark_set(tk.INSERT, idx)
        self.focus_widget().see(tk.INSERT)
        self.clear_selection()
        self.set_tk_selection_anchor()
        return "break"

    def move_to_start(self) -> None:
        """Set insert position to start of text & clear any selection."""
        self.clear_selection()
        self.set_insert_index(self.start())

    def move_to_end(self) -> None:
        """Set insert position to end of text & clear any selection."""
        self.clear_selection()
        self.set_insert_index(self.end())

    def select_to_start(self) -> None:
        """Select from current position to start of text."""
        self.do_select(IndexRange(self.start(), self.get_insert_index()))
        self.set_insert_index(self.start())

    def select_to_end(self) -> None:
        """Select from current position to start of text."""
        self.do_select(IndexRange(self.get_insert_index(), self.end()))
        self.set_insert_index(self.end())

    def page_mark_previous(self, mark: str) -> str:
        """Return page mark previous to given one, or empty string if none."""
        return self.page_mark_next_previous(mark, -1)

    def page_mark_next(self, mark: str) -> str:
        """Return page mark after given one, or empty string if none."""
        return self.page_mark_next_previous(mark, 1)

    def page_mark_next_previous(self, mark: str, direction: Literal[1, -1]) -> str:
        """Return page mark before/after given one, or empty string if none.

        Args:
            mark: Mark to begin search from
            direction: +1 to go to next page; -1 for previous page

        """
        mark_next_previous = self.mark_previous if direction < 0 else self.mark_next
        while (next_mark := mark_next_previous(mark)) is not None:
            mark = next_mark
            if self.is_page_mark(mark):
                return mark
        return ""

    def is_page_mark(self, mark: str) -> bool:
        """Check whether mark is a page mark, e.g. "Pg027".

        Args:
            mark: String containing name of mark to be checked.

        Returns:
            True if string matches the format of page mark names.

        """
        return mark.startswith(PAGEMARK_PREFIX)

    def _replace_preserving_pagemarks(
        self, start_index: Any, end_index: Any, replacement: str, *tags: Any
    ) -> None:
        """Replace text indicated by indexes with given string (& optional tags).

        If text being replaced is multiline, and replacement has the same number
        of lines, replace each line separately to keep page breaks on the same line.

        Args:
            start_index: Start of text to be replaced.
            end_index: End of text to be replaced.
            replacement:  Replacement text.
            tags: Optional tuple of tags to be applied to inserted text.

        """
        # Convert to simple row.col index, otherwise indexes like "53.end-5c"
        # that can "move" when text is inserted/deleted will cause problems later.
        start_index = self.index(start_index)
        end_index = self.index(end_index)
        start_row = IndexRowCol(start_index).row
        end_row = IndexRowCol(end_index).row
        num_newlines_match = end_row - start_row
        num_newlines_replacement = replacement.count("\n")

        # If match is all on one line, or different number of lines in match/replacement,
        # do it in one block without splitting into lines
        if num_newlines_match == 0 or num_newlines_match != num_newlines_replacement:
            self._replace_preserving_pagemarks_block(
                start_index, end_index, replacement, tags
            )
            return

        # At least one line break in match & replacement - split & do one line at a time
        # We know that there are the same number of line breaks in match & replacement
        for chunk_num, replace_line in enumerate(replacement.split("\n")):
            chunk_start = (
                start_index if chunk_num == 0 else f"{start_row + chunk_num}.0"
            )
            chunk_end = (
                end_index
                if chunk_num == num_newlines_replacement
                else f"{start_row + chunk_num}.end"
            )
            self._replace_preserving_pagemarks_block(
                chunk_start, chunk_end, replace_line, tags
            )

    def _replace_preserving_pagemarks_block(
        self, start_point: Any, end_point: Any, replacement: str, *tags: Any
    ) -> None:
        """Replace text indicated by indexes with given string (& optional tags).

        If text being replaced contains page markers, preserve the location of those markers
        in the same proportions along the replacement text. E.g. if a marker exists at the mid-point
        of the replaced text, then put that marker at the mid-point of the replacement text.
        Without this, all page markers within replaced text end up at the beginning (or end
        depending on gravity) of the replacement text.

        Algorithm works backwards through file so that early partial replacements do not
        affect locations for subsequent partial replacements.

        Args:
            start_point: Start of text to be replaced.
            end_point: End of text to be replaced.
            replacement:  Replacement text.
            tags: Optional tuple of tags to be applied to inserted text.

        """
        # Convert input args to index because if marks, can get odd behavior depending on gravity.
        start_index = self.index(start_point)
        end_index = self.index(end_point)
        # Get lengths from start of replacement to each page marker
        len_to_marks: list[int] = []
        mark = end_index
        while mark := self.page_mark_previous(mark):
            if self.compare(mark, "<", start_index):
                break
            len_to_marks.append(len(self.get(start_index, mark)))
        # Scale any lengths by the ratio of new string length to old string length
        if len_to_marks:
            ratio = len(replacement) / len(self.get(start_index, end_index))
            len_to_marks = [round(x * ratio) for x in len_to_marks]
        # First length is the whole string length
        len_to_marks.insert(0, len(replacement))

        # Set gravity of page markers immediately after old text to "right" so they stay at the end
        end_marks: list[str] = []
        mark = end_index
        while mark := self.page_mark_next(mark):
            if self.compare(mark, ">", end_index):
                break
            end_marks.append(mark)
        for mark in end_marks:  # Safe to set the gravity now we have the list
            self.mark_gravity(mark, tk.RIGHT)

        mark = end_index
        prev_mark = mark
        len_idx = 0

        # Replace inter-page-marker chunks
        def replace_chunk(
            mark: str, prev_mark: str, beg_idx: int, end_idx: int
        ) -> None:
            """Convenience function to replace one chunk."""
            ins_str = replacement[beg_idx:end_idx]
            self.mark_set(REPLACE_END_MARK, prev_mark)
            self.insert(mark, ins_str, tags)
            self.delete(f"{mark}+{len(ins_str)}c", REPLACE_END_MARK)

        while mark := self.page_mark_previous(mark):
            if self.compare(mark, "<", start_index):
                break
            replace_chunk(
                mark, prev_mark, len_to_marks[len_idx + 1], len_to_marks[len_idx]
            )
            prev_mark = mark
            len_idx += 1

        # Replace final chunk (actually the earliest since going in reverse)
        replace_chunk(start_index, prev_mark, 0, len_to_marks[len_idx])

        # Restore gravity to left for marks at the end of the string
        for mark in end_marks:
            self.mark_gravity(mark, tk.LEFT)

    def find_match(
        self,
        search_string: str,
        start_range: IndexRange,
        nocase: bool = False,
        regexp: bool = False,
        backwards: bool = False,
    ) -> FindMatch | None:
        """Find occurrence of string/regex in given range.

        Args:
            search_string: String/regex to be searched for.
            start_range: Range in which to search, or just start point to search whole file.
            nocase: True to ignore case.
            regexp: True if string is a *Tcl* regex; False for exact string match.
            backwards: True to search backwards through text.

        Returns:
            FindMatch containing index of start and count of characters in match.
            None if no match.

        """
        start_index = start_range.start.index()
        stop_index = start_range.end.index()

        count_var = tk.IntVar()
        try:
            match_start = self.search(
                search_string,
                start_index,
                stop_index,
                count=count_var,
                nocase=nocase,
                regexp=regexp,
                backwards=backwards,
            )
        except tk.TclError as exc:
            if str(exc).startswith("couldn't compile regular expression pattern"):
                raise TclRegexCompileError(str(exc)) from exc
            match_start = None

        if match_start:
            return FindMatch(IndexRowCol(match_start), count_var.get())
        return None

    def find_matches(
        self,
        search_string: str,
        text_range: IndexRange,
        nocase: bool = False,
        regexp: bool = False,
    ) -> list[FindMatch]:
        """Find all occurrences of string/regex in given range.

        Args:
            search_string: String/regex to be searched for.
            text_range: Range in which to search.
            nocase: True to ignore case.
            regexp: True if string is a *Tcl* regex; False for exact string match.

        Returns:
            List of FindMatch objects, each containing index of start and count of characters in a match.
            Empty list if no matches.

        """
        start_index = text_range.start.index()
        stop_index = text_range.end.index()

        matches = []
        count_var = tk.IntVar()
        start = start_index
        while start:
            try:
                start = self.search(
                    search_string,
                    start,
                    stop_index,
                    count=count_var,
                    nocase=nocase,
                    regexp=regexp,
                )
            except tk.TclError as exc:
                if str(exc).startswith("couldn't compile regular expression pattern"):
                    raise TclRegexCompileError(str(exc)) from exc
                break
            if start:
                matches.append(FindMatch(IndexRowCol(start), count_var.get()))
                start += f"+{count_var.get()}c"
        return matches

    def get_match_text(self, match: FindMatch) -> str:
        """Return text indicated by given match.

        Args:
            match: Start and length of matched text - assumed to be valid.

        """
        start_index = match.rowcol.index()
        end_index = maintext().index(start_index + f"+{match.count}c")
        return maintext().get(start_index, end_index)

    def select_match_text(self, match: FindMatch) -> None:
        """Select text indicated by given match.

        Args:
            match: Start and length of matched text - assumed to be valid.

        """
        start_index = match.rowcol.index()
        end_index = maintext().index(start_index + f"+{match.count}c")
        maintext().do_select(IndexRange(start_index, end_index))

    def find_match_user(
        self,
        search_string: str,
        start_point: IndexRowCol,
        nocase: bool,
        wholeword: bool,
        regexp: bool,
        backwards: bool,
        wrap: bool,
    ) -> FindMatch | None:
        """Find occurrence of string/regex in file by slurping text into string.
        Called for user searches - regexps are Python flavor.

        If searching backwards with backref/lookaround, avoid regex bug by actually
        searching forward in range and getting last match.

        Args:
            search_string: Regex to be searched for.
            start_point: Start point for search.
            nocase: True to ignore case.
            wholeword: True to only search for whole words (i.e. word boundary at start & end).
            regexp: True if search_string is a regex.
            backwards: True to search backwards through text.
            wrap: True to wrap search round end (or start) of file.

        Returns:
            FindMatch containing index of start and count of characters in match.
            None if no match.

        """
        # Search first chunk from start point to beg/end of file
        if backwards:
            chunk_range = IndexRange(self.start(), start_point)
            # Doesn't matter if this ends up True, when not strictly necessary, e.g. `\\1`
            # Should include cases where reverse searching doesn't work: backrefs,
            # lookahead/behind, `^` & `$` (since they are converted to lookahead/behind)
            # Matching code in
            backrefs = regexp and re.search(
                r"(\\\d|\(\?[<=!]|(?<![\[\\])\^|(?<![\\])\$)", search_string
            )
        else:
            chunk_range = IndexRange(start_point, self.end())
            backrefs = False
        slurp_text = self.get(chunk_range.start.index(), chunk_range.end.index())

        # Searching backwards with backrefs/lookarounds doesn't behave as required, so
        # call special routine to use forward searching to search backward
        if backrefs:
            match = self._find_last_match_in_range(
                search_string,
                slurp_text,
                chunk_range,
                nocase,
                wholeword,
            )
        else:
            match, _ = self.find_match_in_range(
                search_string,
                slurp_text,
                chunk_range,
                nocase=nocase,
                regexp=regexp,
                wholeword=wholeword,
                backwards=backwards,
            )

        # If not found, and we're wrapping, search the other half of the file
        if match is None and wrap:
            if backwards:
                chunk_range = IndexRange(start_point, self.end())
            else:
                chunk_range = IndexRange(self.start(), start_point)
            slurp_text = self.get(chunk_range.start.index(), chunk_range.end.index())
            # Special backref search again
            if backrefs:
                match = self._find_last_match_in_range(
                    search_string,
                    slurp_text,
                    chunk_range,
                    nocase,
                    wholeword,
                )
            else:
                match, _ = self.find_match_in_range(
                    search_string,
                    slurp_text,
                    chunk_range,
                    nocase=nocase,
                    regexp=regexp,
                    wholeword=wholeword,
                    backwards=backwards,
                )
        return match

    def _find_last_match_in_range(
        self,
        search_string: str,
        slurp_text: str,
        slurp_range: IndexRange,
        nocase: bool,
        wholeword: bool,
    ) -> FindMatch | None:
        """Find last match in given range.

        This is used instead of searching backwards if regex contains backreference,
        lookbehind or lookahead, since these don't work backwards without adjustment.

        Returns:
            Last match in range (or None).

        """
        slice_start = 0
        last_match = None
        slurp_len = len(slurp_text)
        while True:
            match, match_start = self.find_match_in_range(
                search_string,
                slurp_text[slice_start:],
                slurp_range,
                nocase=nocase,
                regexp=True,
                wholeword=wholeword,
                backwards=False,
            )
            if match is None:
                break
            last_match = match
            # Adjust start of slice of slurped text, and where that point is in the file
            advance = max(match.count, 1)  # Always advance at least 1 character
            slice_start += match_start + advance
            if slice_start >= slurp_len:
                break
            slurp_start = IndexRowCol(self.index(f"{match.rowcol.index()}+{advance}c"))
            slurp_range = IndexRange(slurp_start, slurp_range.end)
        return last_match

    def find_match_in_range(
        self,
        search_string: str,
        slurp_text: str,
        slurp_range: IndexRange,
        nocase: bool,
        regexp: bool,
        wholeword: bool,
        backwards: bool,
    ) -> tuple[FindMatch | None, int]:
        """Find occurrence of regex in text range using slurped text, and also
        where it is in the slurp text.

        Args:
            search_string: Regex to be searched for.
            slurp_text: Text from search range slurped from file.
            slurp_range: Range of `slurp_text` in file.
            nocase: True to ignore case.
            regexp: True if `search_string` is a regexp.
            wholeword: True to only search for whole words (i.e. word boundary at start & end).
            backwards: True to search backwards from the end, i.e. find last occurrence.

        Returns:
            Tuple: a FindMatch containing index in file of start and count of characters in match,
            and None if no match; also the index into the slurp text of the match start, which is
            needed for iterated use with the same slurp text, such as Replace All

        """
        slurp_newline_adjustment = 0
        slurp_start = slurp_range.start
        slurp_end = slurp_range.end
        # Special handling for ^/$: we can't just use `(?m)` or `re.MULTILINE` in order to
        # make these match start/end of line, because that flag also permit matchings
        # at start/end of *string* for ^/$, not just after/before newlines.
        # That would give a false match if search is in a range with part lines at start/end.
        if regexp:
            # Since "^" matches start of string (when not escaped with "\"), and we want it
            # to match start of line, replace it with lookbehind for newline.
            if re.search(r"(?<![\[\\])\^", search_string):
                search_string = re.sub(r"(?<![\[\\])\^", r"(?<=\\n)", search_string)
                # Need to make sure there is a newline before start of string
                # if string starts at the beginning of a line
                if slurp_start.col == 0:
                    slurp_text = "\n" + slurp_text
                    slurp_newline_adjustment = 1
            # Since "$" matches end of string (when not escaped with "\"), and we want it
            # to match end of line, replace it with lookahead for newline.
            if re.search(r"(?<![\\])\$", search_string):
                search_string = re.sub(r"(?<![\\])\$", r"(?=\\n)", search_string)
                # Need to make sure there is a newline after end of string
                # if string ends at the end of a line
                end_line_len = IndexRowCol(self.index(f"{slurp_end.row}.0 lineend")).col
                last_linestart_in_slurp = slurp_text.rfind("\n")
                if last_linestart_in_slurp < 0:  # Slurp text all on one line
                    last_slurp_line_len = slurp_start.col + len(slurp_text)
                else:
                    last_slurp_line_len = len(slurp_text[last_linestart_in_slurp:]) - 1
                if last_slurp_line_len >= end_line_len:
                    slurp_text = slurp_text + "\n"
        else:
            search_string = re.escape(search_string)
        # Don't use \b for word boundary because it includes underscore
        # Use non-capture group round user's regex to avoid `a|b` being split
        if wholeword:
            search_string = (
                r"(?=[[:alnum:]])(?<![[:alnum:]])"
                + f"(?:{search_string})"
                + r"(?<=[[:alnum:]])(?![[:alnum:]])"
            )
        # Preferable to use flags rather than prepending "(?i)", for example,
        # because if we need to report bad regex to user, it's better if it's
        # the regex they typed.
        flags = re.V1  # Use advanced version 1 behavior
        if backwards:
            flags |= re.REVERSE
        if nocase:
            flags |= re.IGNORECASE

        try:
            match = re.search(
                search_string,
                slurp_text,
                flags=flags,
                timeout=preferences.get(PrefKey.REGEX_TIMEOUT),
            )
        except TimeoutError:
            logger.error(
                "Regex timed out. Try changing the regex or flags;\n"
                "or increase the timeout in the Preferences dialog, Advanced tab.\n\n"
                "Search & regex highlighting turned off temporarily."
            )
            self.highlight_search_deactivate()
            self.highlight_regex_deactivate()
            return None, 0
        except re.error as e:
            logger.error(
                f"Regex error: {e!s}\n\n"
                "Search & regex highlighting turned off temporarily."
            )
            self.highlight_search_deactivate()
            self.highlight_regex_deactivate()
            return None, 0
        if match is None:
            return None, 0

        line_num = slurp_text.count("\n", 0, match.start())
        if line_num > 0:
            match_col = match.start() - slurp_text.rfind("\n", 0, match.start()) - 1
        else:
            match_col = match.start() + slurp_start.col
        line_num += slurp_start.row - slurp_newline_adjustment
        return (
            FindMatch(IndexRowCol(line_num, match_col), len(match[0])),
            match.start() - slurp_newline_adjustment,
        )

    def find_all(
        self,
        find_range: IndexRange,
        search_string: str,
        regexp: bool | None = None,
        wholeword: bool | None = None,
        nocase: bool | None = None,
    ) -> list[FindMatch]:
        """Find all matches in given range.

        Args:
            find_range: Range to find all in.
            search_string: String or regex to search for.
            regexp: Whether to regex search - defaults to search dialog setting.
            wholeword: Whether to wholeword search - defaults to search dialog setting.
            nocase: Whether to nocase search - defaults to search dialog setting.

        Returns:
            List of FindMatch objects.

        """
        if regexp is None:
            regexp = preferences.get(PrefKey.SEARCHDIALOG_REGEX)
        if wholeword is None:
            wholeword = preferences.get(PrefKey.SEARCHDIALOG_WHOLE_WORD)
        if nocase is None:
            nocase = not preferences.get(PrefKey.SEARCHDIALOG_MATCH_CASE)

        slurp_text = self.get(find_range.start.index(), find_range.end.index())
        slice_start = 0

        matches: list[FindMatch] = []
        while True:
            match, match_start = self.find_match_in_range(
                search_string,
                slurp_text[slice_start:],
                find_range,
                nocase=nocase,
                regexp=regexp,
                wholeword=wholeword,
                backwards=False,
            )
            if match is None:
                break
            matches.append(match)
            # Adjust start of slice of slurped text, and where that point is in the file
            advance = max(match.count, 1)
            slice_start += match_start + advance
            if slice_start >= len(slurp_text):  # No text left to match
                break
            slurp_start = IndexRowCol(self.index(f"{match.rowcol.index()}+{advance}c"))
            find_range = IndexRange(slurp_start, find_range.end)
        return matches

    def transform_selection(self, fn: Callable[[str], str]) -> None:
        """Transform a text selection by applying a function or method.

        Args:
            fn: Reference to a function or method

        """
        if not (ranges := self.selected_ranges()):
            return
        maintext().undo_block_begin()
        for _range in ranges:
            start = _range.start.index()
            end = _range.end.index()
            string = self.get(start, end)
            # apply transform, then replace old string with new
            self.replace(start, end, fn(string))

    def sentence_case_transformer(self, s: str) -> str:
        """Text transformer to convert a string to "Sentence case".

        The transformation is not aware of sentence structure; if the
        input string consists of multiple sentences, the result will
        likely not be what was desired. This behavior was ported as-is
        from Guiguts 1.x, but could potentially be improved, at least
        for languages structured like English.

        To be more specific: if multiple sentences are selected, the
        first character of the first sentence will be capitalized, and
        the subsequent sentences will begin with a lowercase letter.

        When using column selection, *each line* within the column
        has its first letter capitalized and the remainder lowercased.
        Why anyone would want to use sentence case with a column
        selection is left as an exercise for the reader.

        Args:
            s: an input string to be transformed

        Returns:
            A transformed string

        """
        # lowercase string, then look for first word character.
        # DOTALL allows '.' to match newlines
        m = re.match(r"(\W*\w)(.*)", s.lower(), flags=re.DOTALL)
        if m:
            return m.group(1).upper() + m.group(2)
        return s

    def title_case_transformer(self, s: str) -> str:
        """Text transformer to convert a string to "Title Case".

        Args:
            s: an input string to be transformed

        Returns:
            A transformed string

        """
        # A list of words to *not* capitalize.
        exception_words: tuple[str, ...] = ()
        if any(lang.startswith("en") for lang in self.get_language_list()):
            # This list should only be used for English text.
            exception_words = (
                "a",
                "an",
                "and",
                "at",
                "by",
                "from",
                "in",
                "of",
                "on",
                "the",
                "to",
            )

        def capitalize_first_letter(match: re.Match[str]) -> str:
            word = match.group()
            if word in exception_words:
                return word
            return word.capitalize()

        # Look for word characters either at the start of the string, or which
        # immediately follow whitespace or punctuation; then apply capitalization.
        s2 = re.sub(
            r"(?<=[\s\"“‘']|^|\p{P}\s?)(\w[\w'’]*)", capitalize_first_letter, s.lower()
        )

        # Edge case: if the string started with a word found in exception_words, it
        # will have been lowercased erroneously. Also need to allow for leading quotes/apostrophe
        # so uppercase first letter.
        return re.sub(r"(\p{L})", lambda m: m.group(1).upper(), s2, count=1)

    def set_languages(self, languages: str) -> None:
        """Set languages used in text.

        Args:
            languages: Language, or list of languages separated by "+". Assumed valid.

        """
        self.languages = languages

    def get_language_list(self) -> list[str]:
        """Get list of languages used in text.

        Returns:
            List of language strings.

        """
        return self.languages.split("+")

    def rewrap_section(
        self,
        section_range: IndexRange,
        tidy_function: Callable[[], None],
        bq_depth: int,
        skip_indented: bool = False,
    ) -> None:
        """Wrap a section of the text.

        Args:
            section_range: Range of text to be wrapped.
            tidy_function: Function to call to tidy up before returning.
            bq_depth: Block quote depth to start at - only 0 and 1 supported.
            skip_indented: If True, skip paragraphs that begin with a space

        """
        default_left = preferences.get(PrefKey.WRAP_LEFT_MARGIN)
        default_right = preferences.get(PrefKey.WRAP_RIGHT_MARGIN)
        block_indent = preferences.get(PrefKey.WRAP_BLOCK_INDENT)
        poetry_indent = preferences.get(PrefKey.WRAP_POETRY_INDENT)
        bq_indent = preferences.get(PrefKey.WRAP_BLOCKQUOTE_INDENT)
        bq_right = preferences.get(PrefKey.WRAP_BLOCKQUOTE_RIGHT_MARGIN)

        paragraph = ""
        paragraph_complete = False
        section_start = section_range.start.index()
        # Mark end since line numbers will change during wrapping process
        self.set_mark_position(WRAP_END_MARK, section_range.end, tk.RIGHT)
        line_start = section_start
        paragraph_start = section_start
        self.set_mark_position(
            WRAP_NEXT_LINE_MARK, IndexRowCol(section_start), tk.RIGHT
        )
        # For efficiency with many wrap operations, it is recommended to
        # re-use a single TextWrapper object, rather than creating new ones.
        wrapper = TextWrapper()
        # Keep list of wrap_params so user can nest block quotes
        # First is depth=0, i.e. not blockquote
        block_params_list: list[WrapParams] = [
            WrapParams(default_left, default_left, default_right)
        ]
        # If operation is "block rewrap", also add the depth=1 parameters
        assert bq_depth in (0, 1)  # Only non-zero initial depth supported is 1
        if bq_depth > 0:
            block_params_list.append(
                WrapParams(
                    block_params_list[-1].left + bq_indent,
                    block_params_list[-1].left + bq_indent,
                    bq_right,
                )
            )
        paragraph_complete = False

        # Loop until we reach the end of the whole section we want to rewrap
        while self.compare(WRAP_NEXT_LINE_MARK, "<", WRAP_END_MARK):
            line_start = self.index(WRAP_NEXT_LINE_MARK)
            self.set_mark_position(
                WRAP_NEXT_LINE_MARK,
                IndexRowCol(self.index(f"{line_start} +1l")),
                tk.RIGHT,
            )
            line = self.get(line_start, WRAP_NEXT_LINE_MARK)

            bq_depth_change = 0
            # Split for non-blank/blank lines
            if re.search(rf"[^\s{PAGEMARK_PIN}]", line):
                paragraph_complete = False
                # Check for various block markup types
                trimmed = line.lower().rstrip(" \n").replace(PAGEMARK_PIN, "")
                # Remove optional HTML wrap class
                trimmed = re.sub(r" *\{[^}]*\} *", "", trimmed)
                # Begin block quote (maybe customized)
                if match := re.fullmatch(r"/#(\[\d+)?(\.\d+)?(,\d+)?]?", trimmed):
                    bq_depth_change = 1
                    # Default is to just indent left margins by block_indent
                    # Special case if block depth currently zero - use default block right margin not general right margin
                    # If block depth > 0, use right margin of block level above
                    (
                        new_block_left,
                        new_block_first,
                        new_block_right,
                    ) = self.wrap_interpret_margins(
                        match[1],
                        match[2],
                        match[3],
                        block_params_list[-1].left + bq_indent,
                        block_params_list[-1].left + bq_indent,
                        block_params_list[-1].right if bq_depth > 0 else bq_right,
                    )
                    # Save latest wrap params
                    block_params_list.append(
                        WrapParams(new_block_left, new_block_first, new_block_right)
                    )
                    paragraph_complete = True
                # End block quote
                elif trimmed == "#/":
                    bq_depth_change = -1
                    paragraph_complete = True
                # Some common code for start of all other block types
                elif match := re.fullmatch(
                    r"/([\$xf\*plrci])(\[\d+)?(\.\d+)?(,\d+)?]?", trimmed
                ):
                    block_type = match[1]
                    # Output any previous paragraph
                    if paragraph:
                        self.wrap_paragraph(
                            paragraph_start,
                            line_start,
                            paragraph,
                            block_params_list[bq_depth],
                            wrapper,
                            skip_indented,
                        )
                        paragraph = ""
                    # Reposition line_start in case above wrapping changed line numbering
                    # to be the line after the markup line
                    line_start = self.index(WRAP_NEXT_LINE_MARK)

                    # Find matching close markup within section being wrapped
                    if close_index := self.search(
                        rf"^{PAGEMARK_PIN}*{re.escape(block_type)}{PAGEMARK_PIN}*/[{PAGEMARK_PIN}\s]*$",
                        line_start,
                        stopindex=WRAP_END_MARK,
                        nocase=True,
                        regexp=True,
                    ):
                        self.set_mark_position(
                            WRAP_NEXT_LINE_MARK,
                            IndexRowCol(self.index(f"{close_index} +1l")),
                            tk.RIGHT,
                        )
                    else:
                        tidy_function()
                        next_line_rowcol = IndexRowCol(self.index(WRAP_NEXT_LINE_MARK))
                        logger.error(
                            f"No closing markup found to match /{block_type} at line {next_line_rowcol.row - 1}"
                        )
                        return

                    # Handle complete no-indent block by skipping the whole thing
                    if block_type in "$xf":
                        pass

                    # Handle complete fixed-indent block
                    elif block_type in "*l":
                        left_margin = self.wrap_interpret_single_margin(
                            match[2], block_params_list[-1].left + block_indent
                        )
                        block_min_left, _ = self.wrap_get_block_limits(
                            line_start, close_index
                        )
                        self.wrap_reindent_block(
                            line_start,
                            close_index,
                            left_margin - block_min_left,
                        )

                    # Handle complete poetry block
                    elif block_type == "p":
                        (
                            poetry_wrap_left,
                            poetry_main_left,
                            poetry_right,
                        ) = self.wrap_interpret_margins(
                            match[2],
                            match[3],
                            match[4],
                            poetry_indent + poetry_indent,
                            poetry_indent,
                            preferences.get(PrefKey.WRAP_RIGHT_MARGIN),
                        )
                        block_min_left, _ = self.wrap_get_block_limits(
                            line_start, close_index
                        )
                        self.wrap_reindent_block(
                            line_start,
                            close_index,
                            poetry_main_left - block_min_left,
                        )
                        # Wrap each line if necessary
                        start_row = IndexRowCol(line_start).row
                        end_row = IndexRowCol(close_index).row
                        for row in range(end_row, start_row - 1, -1):
                            this_line = maintext().get(f"{row}.0", f"{row}.end")
                            # Find indent on this line after initial poetry wrap
                            # Use that indent as the initial indent when re-wrapping
                            # the line to permit poetry to wrap
                            p_indent = len(this_line) - len(this_line.lstrip())
                            if len(this_line) > poetry_right:
                                wrapper.width = poetry_right
                                wrapper.initial_indent = p_indent * " "
                                wrapper.subsequent_indent = poetry_wrap_left * " "
                                # Wrap using the same first margin as line had already,
                                # but the given subsequent margin & right margin
                                wrapped = wrapper.fill(this_line).rstrip()
                                maintext().replace(f"{row}.0", f"{row}.end", wrapped)

                    # Handle complete right-align block
                    elif block_type == "r":
                        right_margin = self.wrap_interpret_single_margin(
                            match[2], block_params_list[-1].right
                        )
                        block_min_left, block_max_right = self.wrap_get_block_limits(
                            line_start, close_index
                        )
                        # Ideally, we'd like to insert/delete this number of spaces (negative for delete)
                        # But check we're not deleting so much that block is to the left of left margin
                        n_spaces = right_margin - block_max_right
                        if (
                            n_spaces > 0
                            or -n_spaces <= block_min_left - block_params_list[-1].left
                        ):
                            self.wrap_reindent_block(line_start, close_index, n_spaces)

                    # Handle complete center block
                    elif block_type == "c":
                        default_center = int(
                            (block_params_list[-1].left + block_params_list[-1].right)
                            / 2
                        )
                        center_point = self.wrap_interpret_single_margin(
                            match[2],
                            default_center,
                        )
                        self.wrap_center_block(line_start, close_index, center_point)

                    # Handle complete index block
                    elif block_type == "i":
                        (
                            index_wrap_margin,
                            index_main,
                            index_right,
                        ) = self.wrap_interpret_margins(
                            match[2],
                            match[3],
                            match[4],
                            preferences.get(PrefKey.WRAP_INDEX_WRAP_MARGIN),
                            preferences.get(PrefKey.WRAP_INDEX_MAIN_MARGIN),
                            preferences.get(PrefKey.WRAP_INDEX_RIGHT_MARGIN),
                        )
                        self.wrap_index_block(
                            line_start,
                            close_index,
                            index_wrap_margin,
                            index_main,
                            index_right,
                            wrapper,
                            skip_indented,
                        )

                # End blocks should have been dealt with by the begin block code
                elif match := re.fullmatch(r"([\$\*xfcrpl]/)", trimmed):
                    tidy_function()
                    next_line_rowcol = IndexRowCol(self.index(WRAP_NEXT_LINE_MARK))
                    logger.error(
                        f"{match[1]} markup error at line {next_line_rowcol.row - 1}"
                    )
                    return
                else:
                    # Is it the first line of a paragraph?
                    if not paragraph:
                        paragraph_start = line_start
                    paragraph += line
            else:
                # Blank line - end of paragraph
                paragraph_complete = True

            if paragraph_complete and paragraph:
                self.wrap_paragraph(
                    paragraph_start,
                    line_start,
                    paragraph,
                    block_params_list[bq_depth],
                    wrapper,
                    skip_indented,
                )
                paragraph = ""

            if bq_depth_change < 0:
                # Exiting a block level - discard the params
                try:
                    block_params_list.pop()
                    if len(block_params_list) <= 0:
                        raise IndexError
                except IndexError:
                    tidy_function()
                    next_line_rowcol = IndexRowCol(self.index(WRAP_NEXT_LINE_MARK))
                    logger.error(
                        f"Block quote markup error at line {next_line_rowcol.row - 1}"
                    )
                    return
            bq_depth += bq_depth_change

        # Output any last paragraph
        if paragraph:
            # If paragraph runs right to end of file, ensure it has a terminating newline
            if (
                IndexRowCol(maintext().index(f"{line_start} +1l")).row
                == maintext().end().row
            ):
                maintext().insert(tk.END, "\n")
            self.wrap_paragraph(
                paragraph_start,
                f"{line_start} +1l",
                paragraph,
                block_params_list[bq_depth],
                wrapper,
                skip_indented,
            )
        tidy_function()

    def wrap_paragraph(
        self,
        paragraph_start: str,
        paragraph_end: str,
        paragraph: str,
        wrap_params: WrapParams,
        wrapper: TextWrapper,
        skip_indented: bool = False,
    ) -> None:
        """Wrap a complete paragraph and replace it in the text.

        Args:
            paragraph_start: Index of start of paragraph.
            paragraph_end: Index of end of paragraph (beginning of line following paragraph).
            paragraph: Text of the paragraph to be wrapped.
            wrap_params: Wrapping parameters.
            wrapper: TextWrapper object to perform the wrapping - re-used for efficiency.
            skip_indented: If True, skip paragraphs that begin with a space

        """
        if skip_indented and paragraph.startswith(" "):
            return
        if paragraph.startswith("       *" * 5):
            return
        # Remove leading/trailing space
        paragraph = paragraph.strip()
        # Replace all multiple space/newline with single space
        paragraph = re.sub(r"[\n ]+", " ", paragraph)
        # Don't want pagemark pins to trap spaces around them, so...
        # Remove space between pagemark pins
        paragraph = re.sub(rf"(?<={PAGEMARK_PIN}) (?={PAGEMARK_PIN})", "", paragraph)
        # Remove space after pagemark pins if space (or linestart) before
        paragraph = re.sub(rf"(( |^){PAGEMARK_PIN}+) ", r"\1", paragraph)
        # Remove space before pagemark pins if space (or lineend) after
        paragraph = re.sub(rf" ({PAGEMARK_PIN}+( |$)) ", r"\1", paragraph)
        # Convert non-breaking spaces to temporary non-space characters
        # to stop the wrapper from putting a break there
        for nbs, temp in NBS_DICT.items():
            paragraph = paragraph.replace(nbs, temp)

        wrapper.width = wrap_params.right
        wrapper.initial_indent = wrap_params.first * " "
        wrapper.subsequent_indent = wrap_params.left * " "

        wrapped = wrapper.fill(paragraph)

        # Restore non-breaking spaces
        for nbs, temp in NBS_DICT.items():
            wrapped = wrapped.replace(temp, nbs)

        self.delete(paragraph_start, paragraph_end)
        self.insert(paragraph_start, wrapped + "\n")

    def wrap_center_block(
        self, start_index: str, end_index: str, center_point: int
    ) -> None:
        """Center each line in the block between start_index and end_index
        within the given margins.

        Args:
            start_index: Beginning of first line to center.
            end_index: Beginning of line immediately after text block (the "c/" line).
            center_point: Column to center on.

        """
        line_start = start_index
        while self.compare(line_start, "<", end_index):
            next_start = self.index(f"{line_start} +1l")
            left_limit, right_limit = self.wrap_get_block_limits(line_start, next_start)
            indent = center_point - int((right_limit + left_limit) / 2)
            self.wrap_reindent_block(line_start, next_start, indent)
            line_start = next_start

    def wrap_index_block(
        self,
        start_index: str,
        end_index: str,
        wrap_margin: int,
        main_margin: int,
        right_margin: int,
        wrapper: TextWrapper,
        skip_indented: bool = False,
    ) -> None:
        """Wrap the index section between start_index and end_index.

        Index must have been formatted according to DP guidelines, i.e one entry per line,
        indented for sublevels, etc.

        Args:
            start_index: Beginning of first line to center.
            end_index: Beginning of line immediately after text block (the "i/" line).
            wrap_margin: Left margin that long lines wrap to.
            main_margin: Left margin for main index entries
            right_margin: Right margin to wrap between.
            wrapper: TextWrapper object to perform the wrapping - re-used for efficiency.
            skip_indented: If True, skip paragraphs that begin with a space

        """
        # Mark end_index in case wrapping below changes line numbering
        self.set_mark_position(
            INDEX_END_MARK,
            IndexRowCol(end_index),
            tk.RIGHT,
        )
        # Index may have been wrapped before, so first go through and find minimum indent
        # within range, and ignore that number of spaces at the start of all lines.
        min_indent = 999
        line_start = start_index
        while self.compare(line_start, "<", INDEX_END_MARK):
            line_end = self.index(f"{line_start} lineend")
            line = self.get(line_start, line_end).rstrip()
            if line:
                # Don't include pagemark pins in calculations, since removed after wrapping
                line_no_pin = line.replace(PAGEMARK_PIN, "")
                min_indent = min(
                    min_indent, len(line_no_pin) - len(line_no_pin.lstrip())
                )
            line_start = self.index(f"{line_start}+1l")

        # Now do actual wrapping
        line_start = start_index
        while self.compare(line_start, "<", INDEX_END_MARK):
            line_end = self.index(f"{line_start} lineend")
            line = self.get(line_start, line_end).rstrip()
            # No need to wrap blank lines - just move on to the next l
            if line == "":
                line_start = self.index(f"{line_start}+1l")
                continue
            # Don't include pagemark pins in calculations, since removed after wrapping
            line_no_pin = line.replace(PAGEMARK_PIN, "")
            # Remove min_indent (i.e. whole index had been indented by this previously)
            indent = len(line_no_pin) - len(line_no_pin.lstrip()) - min_indent
            # Mark next line postion in case wrapping below changes line numbering
            self.set_mark_position(
                INDEX_NEXT_LINE_MARK,
                IndexRowCol(self.index(f"{line_start} +1l")),
                tk.RIGHT,
            )
            self.wrap_paragraph(
                line_start,
                f"{line_start}+1l",
                line,
                WrapParams(wrap_margin, main_margin + indent, right_margin),
                wrapper,
                skip_indented,
            )
            line_start = self.index(INDEX_NEXT_LINE_MARK)

    def wrap_reindent_block(
        self, start_index: str, end_index: str, n_spaces: int
    ) -> None:
        """Re-indent the block by adding/removing spaces at start of lines.

        Args:
            start_index: Beginning of first line to center.
            end_index: Beginning of line immediately after text block (the "c/" line).
            n_spaces: Number of spaces to insert (positive) or delete (negative).

        """
        if n_spaces == 0:
            return
        line_start = start_index
        while self.compare(line_start, "<", end_index):
            line = self.get(line_start, f"{line_start} lineend")
            # Don't include pagemark pins in calculations, since removed after wrapping
            line_no_pin = line.replace(PAGEMARK_PIN, "")
            if length := len(line_no_pin):
                if n_spaces < 0:
                    # Don't remove more than number of leading spaces, or you will start
                    # removing spaces between words
                    n_leading_spaces = length - len(line_no_pin.lstrip())
                    n_spaces = max(n_spaces, -n_leading_spaces)
                    # Can't just delete first few chars, since they may be pagemark pins, not spaces
                    # So, replace just spaces in the line, then replace whole line in text widget
                    line = line.replace(" ", "", -n_spaces)
                    self.delete(line_start, f"{line_start} lineend")
                    self.insert(line_start, line)
                else:
                    self.insert(line_start, n_spaces * " ")
            line_start = self.index(f"{line_start} +1l")

    def wrap_get_block_limits(
        self, start_index: str, end_index: str
    ) -> tuple[int, int]:
        """Get the min left and max right non-space columns of the given block. Also ignore
        pagemark pin characters.

        Args:
            start_index: Beginning of first line of block.
            end_index: Beginning of line immediately after text block (the closing markup line).

        Returns:
            Tuple contain columns of leftmost & rightmost non-space chars in block.

        """
        line_start = start_index
        min_left = 1000
        max_right = 0
        while self.compare(line_start, "<", end_index):
            line_end = self.index(f"{line_start} lineend")
            strip_line = (
                self.get(line_start, line_end).replace(PAGEMARK_PIN, "").rstrip()
            )
            right_col = len(strip_line)
            max_right = max(max_right, right_col)
            if right_col > 0:
                left_col = right_col - len(strip_line.lstrip())
                min_left = min(min_left, left_col)
            line_start = self.index(f"{line_start} +1l")
        return min_left, max_right

    def wrap_interpret_margins(
        self,
        match_left: str | None,
        match_first: str | None,
        match_right: str | None,
        default_left: int,
        default_first: int,
        default_right: int,
    ) -> tuple[int, int, int]:
        """Interpret margins from markup, e.g. `/#[6.4,72]`.

        Args:
            match_left: Matched string for left margin.
            match_first: Matched string for first line's left margin.
            match_right: Matched string for right margin.
            default_left: Default value for left margin if not specified in match.
            default_first: Default value for first line's left margin if neither first nor left specified in match.
            default_right: Default value for right margin if not specified in match.

        Returns:
            Tuple containing the three values.

        """
        new_left = default_left if match_left is None else int(match_left[1:])
        if match_first is None:
            new_first = default_first if match_left is None else new_left
        else:
            new_first = int(match_first[1:])
        new_right = default_right if match_right is None else int(match_right[1:])
        return new_left, new_first, new_right

    def wrap_interpret_single_margin(
        self,
        match_group: str | None,
        default_value: int,
    ) -> int:
        """Interpret single margin from markup, e.g. `/*[6]`.

        Args:
            match_group: Matched string for single value.
            default_value: Default value for margin if not specified in match.

        Returns:
            The margin value.

        """
        return default_value if match_group is None else int(match_group[1:])

    def strip_end_of_line_spaces(self) -> None:
        """Remove end-of-line spaces from all lines."""
        start = "1.0"
        while start := self.search(" +$", start, regexp=True):
            self.delete(start, f"{start} lineend")

    def set_tk_selection_anchor(self) -> str:
        """Set anchor point at current position."""
        self.mark_set(TK_ANCHOR_MARK, f"{self.index(tk.INSERT)}")
        return ""

    def go_home(self, event: tk.Event) -> str:
        """Handle the Home key. Either move to start of line, or if
        already there, move to first non-space on line.
        """
        assert isinstance(event.widget, tk.Text)
        if int(event.state) & 0x0004:
            return ""
        start = self.get_insert_index()
        # If already at home, move forward to first non-space
        if start.col == 0:
            idx = start.index()
            line = maintext().get(idx, f"{idx} lineend")
            new = IndexRowCol(start.row, len(line) - len(line.lstrip(" ")))
        else:
            new = IndexRowCol(start.row, 0)
        event.widget.mark_set(tk.INSERT, new.index())
        # If Shift key is held, need to adjust selection
        if int(event.state) & 0x0001:
            # If there's already a selection range with start index as one of
            # its boundaries, adjust that boundary to the new position
            if selns := self.selected_ranges():
                sel = selns[0]
                if sel.start == start:
                    sel.start = new
                elif sel.end == start:
                    sel.end = new
                # Ensure start of selection is before end
                if self.compare(sel.start.index(), ">", sel.end.index()):
                    sel.start, sel.end = sel.end, sel.start
                self.do_select(sel)
            # If no selection, select from start position to "Home"
            else:
                self.do_select(IndexRange(new, start))
        # If no Shift, just moving, so clear selection
        else:
            self.clear_selection()
            self.set_tk_selection_anchor()
        self.see(tk.INSERT)
        return "break"

    def go_end(self, event: tk.Event) -> str:
        """Handle the End key. Move to end of line."""
        assert isinstance(event.widget, tk.Text)
        if int(event.state) & 0x0004:
            return ""
        start = self.get_insert_index()
        new = self.rowcol(f"{start.row}.end")
        event.widget.mark_set(tk.INSERT, new.index())
        # If Shift key is held, need to adjust selection
        if int(event.state) & 0x0001:
            # If there's already a selection range with start index as one of
            # its boundaries, adjust that boundary to the new position
            if selns := self.selected_ranges():
                sel = selns[0]
                if sel.start == start:
                    sel.start = new
                elif sel.end == start:
                    sel.end = new
                # Ensure start of selection is before end
                if self.compare(sel.start.index(), ">", sel.end.index()):
                    sel.start, sel.end = sel.end, sel.start
                self.do_select(sel)
            # If no selection, select from start position to "Home"
            else:
                self.do_select(IndexRange(start, new))
        # If no Shift, just moving, so clear selection
        else:
            self.clear_selection()
            self.set_tk_selection_anchor()
        self.see(tk.INSERT)
        return "break"

    def store_page_mark(self, mark: str) -> None:
        """Store a page mark for use when page marks are coincident.

        Args:
            mark: Name of mark to be stored.

        """
        self._stored_page_mark = mark

    def stored_page_mark(self) -> str:
        """Store a page mark for use when page marks are coincident."""
        return self._stored_page_mark

    def get_current_page_mark(self) -> str:
        """Find page mark corresponding to where the insert cursor is.

        Returns:
            Name of preceding mark. Empty string if none found.

        """
        insert = self.get_insert_index().index()
        mark = insert
        good_mark = ""
        # First check for page marks at the current cursor position
        # If stored page mark is one of them, use it, otherwise use the last mark
        # This allows us elsewhere to set the stored page mark to a mark
        # other than the last one at a place with coincident marks
        while (mark := self.page_mark_next(mark)) and self.compare(mark, "==", insert):
            good_mark = mark
            if good_mark == self.stored_page_mark():
                break
        # If not, then find page mark before current position
        if not good_mark:
            if mark := self.page_mark_previous(insert):
                good_mark = mark
        # If not, then maybe we're before the first page mark, so search forward
        if not good_mark:
            if mark := self.page_mark_next(insert):
                good_mark = mark
        self.store_page_mark(good_mark)
        return good_mark

    def get_current_image_name(self) -> str:
        """Find basename of the image file corresponding to where the
        insert cursor is.

        Returns:
            Basename of image file. Empty string if none found.

        """
        mark = self.get_current_page_mark()
        if mark == "":
            return ""
        return img_from_page_mark(mark)

    def selection_cursor(self) -> None:
        """Make the insert cursor (in)visible depending on selection."""
        current = self.focus_widget().cget("insertontime")
        ontime = 0 if self.selected_ranges() and not self.dragging else 600
        if ontime != current:
            self.focus_widget().configure(insertontime=ontime)

    def _highlight_configure_tag(
        self, tag_name: str, tag_colors: dict[str, dict[str, str]]
    ) -> None:
        """Configure highlighting tag colors to match the theme.

        Args:
            tag_name: Tag to be configured.
            tag_colors: Dictionary of attributes for each theme.

        """
        theme = "Dark" if self.dark_theme else "Light"
        self.tag_configure(tag_name, **tag_colors[theme])

    def highlight_selection(
        self,
        pat: str,
        tag_name: str,
        nocase: bool = False,
        regexp: bool = False,
    ) -> None:
        """Highlight matches in the current selection.

        Args:
            pat: string or regexp to find in the current selection
            tag_name: tkinter tag to apply to matched text region(s)
        Optional keyword args:
            nocase (default False): set True for case-insensitivity
            regexp (default False): whether to assume 's' is a regexp

        """
        if not (ranges := self.selected_ranges()):
            return

        for _range in ranges:
            matches = self.find_matches(pat, _range, nocase=nocase, regexp=regexp)
            for match in matches:
                self.tag_add(
                    tag_name, match.rowcol.index(), match.rowcol.index() + "+1c"
                )

    def remove_search_highlights(self) -> None:
        """Remove highlights for search."""
        if maintext().winfo_exists():
            self.tag_remove(HighlightTag.SEARCH, "1.0", tk.END)

    def remove_highlights(self) -> None:
        """Remove active highlights."""
        self.highlight_search_deactivate()
        self.highlight_regex_deactivate()
        self.tag_remove(HighlightTag.QUOTEMARK, "1.0", tk.END)
        self.tag_remove(HighlightTag.CHAR_STR_REGEX, "1.0", tk.END)

    def highlight_quotemarks(self, pat: str) -> None:
        """Highlight quote marks in current selection which match a pattern."""
        self.remove_highlights()
        self.highlight_selection(pat, HighlightTag.QUOTEMARK, regexp=True)

    def highlight_single_quotes(self) -> None:
        """Highlight single quotes (straight or curly) in current selection."""
        self.highlight_quotemarks("['‘’]")

    def highlight_double_quotes(self) -> None:
        """Highlight double quotes (straight or curly) in current selection."""
        self.highlight_quotemarks('["“”]')

    def spotlight_range(self, spot_range: IndexRange, add: bool = False) -> None:
        """Highlight the given range in the spotlight color.

        Args:
            spot_range: The range to be spotlighted.
            add: Add spotlight, rather than replacing existing spotlights

        """
        if not add:
            self.remove_spotlights()
        self.tag_add(
            HighlightTag.SPOTLIGHT, spot_range.start.index(), spot_range.end.index()
        )

    def remove_spotlights(self) -> None:
        """Remove active spotlights."""
        if self.winfo_exists():
            self.tag_remove(HighlightTag.SPOTLIGHT, "1.0", tk.END)

    def get_screen_window_coordinates(
        self, viewport: Text, offscreen_lines: int = 5
    ) -> IndexRange:
        """Find start and end coordinates for a viewport (with a margin of offscreen
        text added for padding). Returns an IndexRange.

        Args:
            viewport: the viewport to inspect
            offscreen_lines: optional count of offscreen lines to inspect (default: 5)

        """
        toprow = IndexRowCol(viewport.index("@0,0")).row
        botrow = IndexRowCol(viewport.index(f"@0,{viewport.winfo_height()}")).row

        # Don't try to go beyond the boundaries of the document.
        top_line = max(toprow - offscreen_lines, 1)
        bot_line = min(botrow + offscreen_lines, self.rowcol("end").row)

        return IndexRange(f"{top_line}.0", f"{bot_line}.0")

    def search_for_base_character_in_pair(
        self,
        top_index: str,
        searchfromindex: str,
        bot_index: str,
        startchar: str,
        endchar: str,
        *,
        backwards: bool = False,
        charpair: str = "",
        exception: str = "",
    ) -> str:
        """If searching backward, count characters (e.g. parenthesis) until finding a
        startchar which does not have a forward matching endchar.

        (<= search backward will return this index
        ()
        START X HERE
        ( (  )  () )
        )<== search forward will return this index

        If searching forward, count characters until finding an endchar which does
        not have a rearward matching startchar.

        Default search direction is forward.

        If charpair is not specified, a default regex is constructed from startchar,
        endchar using f"[{startchar}{endchar}]". For example,

        startchar='(', endchar=')' results in: charpar='[()]'

        Args:
            top_index: Top of range to search in.
            searchfromindex: Index of point to search from.
            bot_index: Bottom of range to search in.
            startchar: First character of pair.
            endchar: Last character of pair.
            backwards: True to search backwards.
            charpair: Optional regex to match both chars where default will not work.
            exception: Optional 3 character exception regex, e.g. to ignore quote
                if is surrounded by letters.

        """
        forwards = True
        if backwards:
            forwards = False

        if not charpair:
            charpair = startchar if startchar == endchar else f"[{startchar}{endchar}]"

        if forwards:
            plus_one_char = endchar
            search_end_index = bot_index
            index_offset = " +1c"
            done_index = self.index("end")
        else:
            plus_one_char = startchar
            search_end_index = top_index
            index_offset = ""
            done_index = "1.0"

        at_done_index = False
        count = 0

        while True:
            searchfromindex = self.search(
                charpair,
                searchfromindex,
                search_end_index,
                backwards=backwards,
                forwards=forwards,
                regexp=True,
            )
            if not searchfromindex:
                break

            # Check if this is an exception, in which case, skip it
            test_str = self.get(f"{searchfromindex}-1c", f"{searchfromindex}+2c")
            if exception and re.fullmatch(exception, test_str):
                searchfromindex = f"{searchfromindex}{index_offset}"
                continue

            # get one character at the identified index
            char = self.get(searchfromindex)
            if char == plus_one_char:
                count += 1
            else:
                count -= 1

            if count == 1:
                break

            # boundary condition exists when first char in widget is the match char
            # need to be able to determine if search tried to go past index '1.0'
            # if so, set index to undef and return.
            if at_done_index:
                searchfromindex = ""
                break

            if searchfromindex == done_index:
                at_done_index = True

            searchfromindex = self.index(f"{searchfromindex}{index_offset}")

        return searchfromindex

    def highlight_single_pair_bracketing_cursor(
        self,
        startchar: str,
        endchar: str,
        tag_name: str,
        *,
        charpair: str = "",
        exception: str = "",
    ) -> None:
        """Search for a pair of matching characters that bracket the cursor and tag
        them with the given tagname. If charpair is not specified, a default regex
        of f"[{startchar}{endchar}]" will be used.

        If a selection is active, the entire selected region is considered to be
        the cursor, and pairs surrounding that region are marked; characters
        inside the selected region will not be considered.

        Args:
            startchar: opening char of pair (e.g. '(')
            endchar: closing chair of pair (e.g. ')')
            tag_name: name of tag for highlighting (class HighlightTag)
            charpair: optional regex override for matching the pair (e.g. '[][]')
            exception: Optional 3 character exception regex, e.g. to ignore quote
                if is surrounded by letters.

        """
        self.tag_remove(tag_name, "1.0", tk.END)
        cursor = self.get_insert_index().index()

        viewport_range = self.get_screen_window_coordinates(self.focus_widget(), 80)

        if sel_ranges := maintext().selected_ranges():
            cursor = sel_ranges[0].start.index()
        else:
            cursor = maintext().get_insert_index().index()

        # search backward for the startchar
        startindex = self.search_for_base_character_in_pair(
            viewport_range.start.index(),
            cursor,
            viewport_range.end.index(),
            startchar,
            endchar,
            charpair=charpair,
            backwards=True,
            exception=exception,
        )
        if not startindex:
            return

        if sel_ranges:
            cursor = sel_ranges[-1].end.index()

        # search forward for the endchar
        endindex = self.search_for_base_character_in_pair(
            viewport_range.start.index(),
            cursor,
            viewport_range.end.index(),
            startchar,
            endchar,
            charpair=charpair,
            exception=exception,
        )

        if not (startindex and endindex):
            return

        self.tag_add(tag_name, startindex, self.index(f"{startindex}+1c"))
        self.tag_add(tag_name, endindex, self.index(f"{endindex}+1c"))

    def highlight_parens_around_cursor(self) -> None:
        """Highlight pair of parens that most closely brackets the cursor."""
        self.highlight_single_pair_bracketing_cursor(
            "(",
            ")",
            HighlightTag.PAREN,
        )

    def highlight_curly_brackets_around_cursor(self) -> None:
        """Highlight pair of curly brackets that most closely brackets the cursor."""
        self.highlight_single_pair_bracketing_cursor(
            "{",
            "}",
            HighlightTag.CURLY_BRACKET,
        )

    def highlight_square_brackets_around_cursor(self) -> None:
        """Highlight pair of square brackets that most closely brackets the cursor."""
        self.highlight_single_pair_bracketing_cursor(
            "[",
            "]",
            HighlightTag.SQUARE_BRACKET,
            charpair="[][]",
        )

    def highlight_double_quotes_around_cursor(self) -> None:
        """Highlight pair of double quotes that most closely brackets the cursor."""
        self.highlight_single_pair_bracketing_cursor(
            '"',
            '"',
            HighlightTag.STRAIGHT_DOUBLE_QUOTE,
        )
        self.highlight_single_pair_bracketing_cursor(
            "“",
            "”",
            HighlightTag.CURLY_DOUBLE_QUOTE,
        )

    def highlight_single_quotes_around_cursor(self) -> None:
        """Highlight pair of single quotes that most closely brackets the cursor."""
        self.highlight_single_pair_bracketing_cursor(
            "'", "'", HighlightTag.STRAIGHT_SINGLE_QUOTE, exception=r"\p{L}'\p{L}"
        )
        self.highlight_single_pair_bracketing_cursor(
            "‘", "’", HighlightTag.CURLY_SINGLE_QUOTE, exception=r"\p{L}’\p{L}"
        )

    def highlight_quotbrac(self) -> None:
        """Highlight all the character pairs that most closely bracket the cursor."""
        if preferences.get(PrefKey.HIGHLIGHT_QUOTBRAC):
            self.highlight_parens_around_cursor()
            self.highlight_curly_brackets_around_cursor()
            self.highlight_square_brackets_around_cursor()
            self.highlight_double_quotes_around_cursor()
            self.highlight_single_quotes_around_cursor()

    def remove_highlights_quotbrac(self) -> None:
        """Remove highlights for quotes & brackets."""
        for tag in (
            HighlightTag.PAREN,
            HighlightTag.CURLY_BRACKET,
            HighlightTag.SQUARE_BRACKET,
            HighlightTag.STRAIGHT_DOUBLE_QUOTE,
            HighlightTag.CURLY_DOUBLE_QUOTE,
            HighlightTag.STRAIGHT_SINGLE_QUOTE,
            HighlightTag.CURLY_SINGLE_QUOTE,
        ):
            self.tag_remove(tag, "1.0", tk.END)

    def highlight_aligncol_in_viewport(self, viewport: Text) -> None:
        """Do highlighting of the alignment column in a single viewport."""
        viewport_range = self.get_screen_window_coordinates(viewport)

        col = self.aligncol
        row = viewport_range.start.row
        end_row = viewport_range.end.row

        while row <= end_row:
            # find length of row; don't highlight if row is too short to contain col
            rowlen = int(self.index(f"{row}.0 lineend").split(".")[1])
            if 0 <= col < rowlen:
                self.tag_add(HighlightTag.ALIGNCOL, f"{row}.{col}")
            row += 1

    def highlight_aligncol(self) -> None:
        """Add a highlight to all characters in the alignment column."""
        # Check that alignment column is 0 or higher; there are no negative
        # columns in a textview. Since the column is decremented when align
        # highlight is turned on, it's possible that this value is set to -1.
        if preferences.get(PrefKey.ALIGN_COL_ACTIVE) and self.aligncol >= 0:
            self.tag_remove(HighlightTag.ALIGNCOL, "1.0", tk.END)

            self.highlight_aligncol_in_viewport(self)
            if PrefKey.SPLIT_TEXT_WINDOW:
                self.highlight_aligncol_in_viewport(self.peer)

    def remove_highlights_aligncol(self) -> None:
        """Remove highlights for alignment column."""
        self.tag_remove(HighlightTag.ALIGNCOL, "1.0", tk.END)

    def highlight_aligncol_callback(self, value: bool) -> None:
        """Callback when highlight_aligncol active state is changed."""
        if value:
            col = self.get_insert_index().col
            if col == 0:
                logger.error(
                    "Can't create an alignment column at column 0. Choose another column."
                )
                preferences.set(PrefKey.ALIGN_COL_ACTIVE, False)
                return

            # Highlight column immediately preceding cursor for consistency with ruler.
            # (There is no ruler as of today, but we'll implement one in GG2 at some point...)
            self.aligncol = col - 1
            self.highlight_aligncol()
        else:
            self.aligncol = -1
            self.remove_highlights_aligncol()

    def highlight_cursor_line(self) -> None:
        """Handle redraw of cursor line highlights."""
        self.tag_remove(HighlightTag.CURSOR_LINE_ACTIVE, "1.0", tk.END)
        self.tag_remove(HighlightTag.CURSOR_LINE_INACTIVE, "1.0", tk.END)

        if preferences.get(PrefKey.HIGHLIGHT_CURSOR_LINE):
            self.highlight_cursor_line_in_viewport(self)
            if preferences.get(PrefKey.SPLIT_TEXT_WINDOW):
                self.highlight_cursor_line_in_viewport(self.peer)

    def highlight_cursor_line_in_viewport(self, viewport: Text) -> None:
        """Highlight entire line cursor is focused on, in this viewport."""
        if maintext().focus_widget() == viewport:
            hilite = HighlightTag.CURSOR_LINE_ACTIVE
        else:
            hilite = HighlightTag.CURSOR_LINE_INACTIVE

        if not viewport.tag_ranges("sel"):
            row = IndexRowCol(viewport.index(tk.INSERT)).row
            viewport.tag_add(hilite, f"{row}.0", f"{row + 1}.0")

    def highlight_search_in_viewport(self, viewport: Text) -> None:
        """Highlights current search pattern in designated viewport."""
        if not self.search_pattern:
            return
        for _match in self.find_all(
            self.get_screen_window_coordinates(viewport, 80), self.search_pattern
        ):
            viewport.tag_add(
                HighlightTag.SEARCH,
                _match.rowcol.index(),
                f"{_match.rowcol.index()}+{_match.count}c",
            )

    def highlight_search(self) -> None:
        """Highlight search matches during redraw."""
        self.remove_highlights_search()
        if self.search_highlight_active:
            self.highlight_search_in_viewport(self)
            if PrefKey.SPLIT_TEXT_WINDOW:
                self.highlight_search_in_viewport(self.peer)

    def remove_highlights_search(self) -> None:
        """Remove highlights for search."""
        if self.winfo_exists():
            self.tag_remove(HighlightTag.SEARCH, "1.0", tk.END)

    def highlight_search_deactivate(self) -> None:
        """Turn off the highlight-matches mode."""
        self.search_highlight_active = False
        self.remove_highlights_search()

    def highlight_regex_in_viewport(self, viewport: Text) -> None:
        """Highlights current char/str/regex pattern in designated viewport."""
        if not self.regex_pattern:
            return
        # Restrict search range to intersection of visible screen and marked area
        index_range = self.get_screen_window_coordinates(viewport, 80)
        idx_start = maintext().index(self.regex_start_mark)
        if maintext().compare(index_range.start.index(), "<", idx_start):
            index_range.start = IndexRowCol(idx_start)
        idx_end = maintext().index(self.regex_end_mark)
        if maintext().compare(index_range.end.index(), ">", idx_end):
            index_range.end = IndexRowCol(idx_end)
        # No overlap between marked region and viewport range
        if maintext().compare(index_range.start.index(), ">", index_range.end.index()):
            return
        for _match in self.find_all(
            index_range,
            self.regex_pattern,
            regexp=self.regex_regexp,
            wholeword=self.regex_wholeword,
            nocase=self.regex_nocase,
        ):
            viewport.tag_add(
                HighlightTag.CHAR_STR_REGEX,
                _match.rowcol.index(),
                f"{_match.rowcol.index()}+{_match.count}c",
            )

    def highlight_regex(self) -> None:
        """Highlight char/str/regex matches."""
        self.remove_highlights_regex()
        if self.regex_highlight_active:
            self.highlight_regex_in_viewport(self)
            if PrefKey.SPLIT_TEXT_WINDOW:
                self.highlight_regex_in_viewport(self.peer)

    def remove_highlights_regex(self) -> None:
        """Remove highlights for char/str/regex highlighting."""
        if self.winfo_exists():
            self.tag_remove(HighlightTag.CHAR_STR_REGEX, "1.0", tk.END)

    def highlight_regex_deactivate(self) -> None:
        """Turn off the highlight char/str/regex mode."""
        self.regex_highlight_active = False
        self.remove_highlights_regex()

    def highlight_proofercomment(self) -> None:
        """Highlight [** proofer comments] for attention."""
        self.remove_highlights_proofercomment()
        if preferences.get(PrefKey.HIGHLIGHT_PROOFERCOMMENT):
            self.highlight_proofercomment_in_viewport(maintext())
            if preferences.get(PrefKey.SPLIT_TEXT_WINDOW):
                self.highlight_proofercomment_in_viewport(maintext().peer)

    def highlight_proofercomment_in_viewport(self, viewport: Text) -> None:
        """Highlight [** proofer comments] in a single viewport."""
        for _match in self.find_matches(
            r"\[\*\*([^]]|\n)*\]",
            self.get_screen_window_coordinates(viewport),
            regexp=True,
        ):
            viewport.tag_add(
                HighlightTag.PROOFERCOMMENT,
                _match.rowcol.index(),
                f"{_match.rowcol.index()}+{_match.count}c",
            )

    def remove_highlights_proofercomment(self) -> None:
        """Remove proofer comment-related highlights."""
        self.tag_remove(HighlightTag.PROOFERCOMMENT, "1.0", tk.END)

    def highlight_html_tags_callback(self, value: bool) -> None:
        """Callback when highlight HTML tags state is changed."""
        if value:
            self.highlight_html_tags()
        else:
            self.remove_highlights_html_tags()

    def highlight_html_tags(self) -> None:
        """Highlight visible HTML tags in text file."""
        if not preferences.get(PrefKey.HIGHLIGHT_HTML_TAGS):
            return
        self.remove_highlights_html_tags()
        self.highlight_html_tags_in_viewport(self)
        if PrefKey.SPLIT_TEXT_WINDOW:
            self.highlight_html_tags_in_viewport(self.peer)

    def highlight_html_tags_in_viewport(self, viewport: Text) -> None:
        """Highlight visible HTML tags in given viewport."""
        vp_range = self.get_screen_window_coordinates(viewport)

        class HTMLParserTags(HTMLParser):
            """Class to parse and tk-tag HTML tags in a section of the file."""

            def handle_starttag(
                self, tag: str, attrs: list[tuple[str, str | None]]
            ) -> None:
                """Handle an HTML start tag."""
                tag_text = self.get_starttag_text()
                if tag_text is None:
                    return
                self.handle_tag(tag, len(tag_text))

            def handle_endtag(self, tag: str) -> None:
                """Handle an HTML end tag."""
                self.handle_tag(tag, len(tag) + 3)

            def handle_tag(self, tag: str, tag_len: int) -> None:
                """Highlight an HTML tag."""
                line, col = self.getpos()
                start = f"{vp_range.start.row - 1 + line}.{col}"
                end = f"{start}+{tag_len}c"
                try:
                    highlight_tag = HTML_TAG_TAGS[tag]
                except KeyError:
                    highlight_tag = HighlightTag.HTML_TAG_BAD
                viewport.tag_add(highlight_tag, start, end)

        parser = HTMLParserTags()
        parser.feed(self.get(vp_range.start.index(), vp_range.end.index()))
        parser.close()

    def remove_highlights_html_tags(self) -> None:
        """Remove HTML tag highlighting in text file."""
        self.tag_remove(HighlightTag.HTML_TAG_BAD, "1.0", tk.END)
        for tag in HTML_TAG_TAGS.values():
            self.tag_remove(tag, "1.0", tk.END)

    def highlight_configure_tags(self) -> None:
        """Initialize the tag stack order."""
        # Loop through a list of tags, in order of priority. Earlier in the list will
        # take precedence over later in the list; that is, the first entry in this
        # list will win over the second; the second wins over the third; and so on
        # down the line.
        #
        # ** THE ORDER MATTERS HERE **
        #
        for tag in (
            HighlightTag.BOOKMARK_TAG,
            HighlightTag.CHAR_STR_REGEX,
            HighlightTag.QUOTEMARK,
            HighlightTag.SPOTLIGHT,
            HighlightTag.PROOFERCOMMENT,
            HighlightTag.SEARCH,
            HighlightTag.PAGE_FLAG_TAG,
            HighlightTag.PAREN,
            HighlightTag.CURLY_BRACKET,
            HighlightTag.SQUARE_BRACKET,
            HighlightTag.STRAIGHT_DOUBLE_QUOTE,
            HighlightTag.CURLY_DOUBLE_QUOTE,
            HighlightTag.STRAIGHT_SINGLE_QUOTE,
            HighlightTag.CURLY_SINGLE_QUOTE,
            HighlightTag.HTML_TAG_BAD,
            HighlightTag.HTML_TAG_GOOD,
            HighlightTag.HTML_TAG_DIV,
            HighlightTag.HTML_TAG_SPAN,
            HighlightTag.HTML_TAG_P,
            HighlightTag.HTML_TAG_A,
            HighlightTag.ALIGNCOL,
            HighlightTag.TABLE_COLUMN,
            HighlightTag.TABLE_BODY,
            HighlightTag.CURSOR_LINE_ACTIVE,
            HighlightTag.CURSOR_LINE_INACTIVE,
        ):
            self.tag_lower(tag)

        # Position the "sel" tag specially. This must be done for both widgets
        # since they're independent.
        self.tag_lower("sel", HighlightTag.QUOTEMARK)
        self.peer.tag_lower("sel", HighlightTag.QUOTEMARK)

    def save_colors_to_prefs(self) -> None:
        """Save current color settings to Prefs file."""
        colors_dict = {}
        for color_key, color in self.colors.items():
            colors_dict[color_key] = {
                "dark": color.dark,
                "light": color.light,
            }
        preferences.set(PrefKey.CUSTOMIZABLE_COLORS, colors_dict)

    def update_colors_from_prefs(self) -> None:
        """Update current color settings from Prefs file."""
        colors_dict: dict[ColorKey, dict[str, StyleDict]] = preferences.get(
            PrefKey.CUSTOMIZABLE_COLORS
        )
        for color_key, color in colors_dict.items():
            if color_key not in self.colors:
                continue
            self.colors[color_key].dark = color["dark"]
            self.colors[color_key].light = color["light"]

    def get_colors(self) -> ConfigurableColors:
        """Return configurable colors."""
        return self.colors

    def get_default_colors(self) -> ConfigurableColors:
        """Return configurable color defaults."""

        def update_maintext_colors(_: ColorKey) -> None:
            """Update default text foreground & background for maintext & peer."""
            for widget in self, self.peer:
                self.theme_set_tk_widget_colors(widget)

        def update_maintext_tag(key: ColorKey) -> None:
            """Update maintext tag with new settings."""
            c_color = maintext().colors[key]
            assert c_color.tag
            maintext().tag_configure(
                c_color.tag,
                c_color.dark if themed_style().is_dark_theme() else c_color.light,
            )

        def update_checker_tag(key: ColorKey) -> None:
            """Update all checker dialogs' text widget's tag with new settings."""
            c_color = maintext().colors[key]
            assert c_color.tag
            for dlg in ToplevelDialog.toplevel_dialogs.values():
                # Ignore dialogs that don't have a "text" widget or that have been closed
                with contextlib.suppress(AttributeError):
                    dlg.text.tag_configure(  # ty: ignore[missing-attribute]
                        c_color.tag,
                        (
                            c_color.dark
                            if themed_style().is_dark_theme()
                            else c_color.light
                        ),
                    )

        # Temporarily create a Text to get the default select bg & fg colors
        # which may be a name like "SystemHighlightText" so convert it to rgb
        temp_text = tk.Text()
        r, g, b = (
            value // 256 for value in temp_text.winfo_rgb(temp_text["selectbackground"])
        )
        sel_bg = f"#{r:02x}{g:02x}{b:02x}"
        r, g, b = (
            value // 256 for value in temp_text.winfo_rgb(temp_text["selectforeground"])
        )
        sel_fg = f"#{r:02x}{g:02x}{b:02x}"
        temp_text.destroy()

        return {
            ColorKey.MAIN_DEFAULT: ConfigurableColor(
                "",
                "Default text",
                {
                    "background": "#061626",
                    "foreground": "#DADADA",
                },
                {
                    "background": "#F1F1F1",
                    "foreground": "#4A3F31",
                },
                update_maintext_colors,
            ),
            ColorKey.MAIN_HI_CONTRAST: ConfigurableColor(
                "",
                "Hi-contrast text",
                {
                    "background": "#000000",
                    "foreground": "#FFFFFF",
                },
                {
                    "background": "#FFFFFF",
                    "foreground": "#000000",
                },
                update_maintext_colors,
            ),
            ColorKey.CURSOR_LINE_ACTIVE: ConfigurableColor(
                HighlightTag.CURSOR_LINE_ACTIVE,
                "Active cursor line",
                {
                    "background": "#122E57",
                    "foreground": "#DADADA",
                },
                {
                    "background": "#E8E1DC",
                    "foreground": "#4A3F31",
                },
                update_maintext_tag,
            ),
            ColorKey.CURSOR_LINE_INACTIVE: ConfigurableColor(
                HighlightTag.CURSOR_LINE_INACTIVE,
                "Inactive cursor line",
                {
                    "background": "#122232",
                    "foreground": "#DADADA",
                },
                {
                    "background": "#E8E8E8",
                    "foreground": "#4A3F31",
                },
                update_maintext_tag,
            ),
            ColorKey.MAIN_SELECT: ConfigurableColor(
                "",
                "Selected text",
                {
                    "background": sel_bg,
                    "foreground": sel_fg,
                },
                {
                    "background": sel_bg,
                    "foreground": sel_fg,
                },
                update_maintext_colors,
            ),
            ColorKey.MAIN_SELECT_INACTIVE: ConfigurableColor(
                "",
                "Selected text inactive",
                {
                    "background": "#666666",
                    "foreground": "",
                },
                {
                    "background": "#666666",
                    "foreground": "",
                },
                update_maintext_colors,
            ),
            ColorKey.SEARCH: ConfigurableColor(
                HighlightTag.SEARCH,
                "Search highlight",
                {
                    "background": "#0f0f0f",
                    "foreground": "#8a8a8a",
                    "relief": tk.RIDGE,
                    "borderwidth": 2,
                },
                {
                    "background": "#f0f0f0",
                    "foreground": "#606060",
                    "relief": tk.RIDGE,
                    "borderwidth": 2,
                },
                update_maintext_tag,
            ),
            ColorKey.CHAR_STR_REGEX: ConfigurableColor(
                HighlightTag.CHAR_STR_REGEX,
                "Regex highlight",
                {"background": "darkmagenta", "foreground": "white"},
                {"background": "#a08dfc", "foreground": "black"},
                update_maintext_tag,
            ),
            ColorKey.QUOTEMARK: ConfigurableColor(
                HighlightTag.QUOTEMARK,
                "Quotes highlight",
                {"background": "darkmagenta", "foreground": "white"},
                {"background": "#a08dfc", "foreground": "black"},
                update_maintext_tag,
            ),
            ColorKey.SPOTLIGHT: ConfigurableColor(
                HighlightTag.SPOTLIGHT,
                "Checker spotlight",
                {"background": "darkorange", "foreground": "white"},
                {"background": "orange", "foreground": "black"},
                update_maintext_tag,
            ),
            ColorKey.PAGE_FLAG_TAG: ConfigurableColor(
                HighlightTag.PAGE_FLAG_TAG,
                "Page markers",
                {"background": "gold", "foreground": "black"},
                {"background": "gold", "foreground": "black"},
                update_maintext_tag,
            ),
            ColorKey.BOOKMARK_TAG: ConfigurableColor(
                HighlightTag.BOOKMARK_TAG,
                "Bookmarks",
                {"background": "lime", "foreground": "black"},
                {"background": "lime", "foreground": "black"},
                update_maintext_tag,
            ),
            ColorKey.PAREN: ConfigurableColor(
                HighlightTag.PAREN,
                "Parentheses highlight",
                {"background": "mediumpurple", "foreground": "white"},
                {"background": "violet", "foreground": "white"},
                update_maintext_tag,
            ),
            ColorKey.CURLY_BRACKET: ConfigurableColor(
                HighlightTag.CURLY_BRACKET,
                "Curly bracket highlight",
                {"background": "blue", "foreground": "white"},
                {"background": "blue", "foreground": "white"},
                update_maintext_tag,
            ),
            ColorKey.SQUARE_BRACKET: ConfigurableColor(
                HighlightTag.SQUARE_BRACKET,
                "Square bracket highlight",
                {"background": "purple", "foreground": "white"},
                {"background": "purple", "foreground": "white"},
                update_maintext_tag,
            ),
            ColorKey.STRAIGHT_DOUBLE_QUOTE: ConfigurableColor(
                HighlightTag.STRAIGHT_DOUBLE_QUOTE,
                "Straight double highlight",
                {"background": "green", "foreground": "white"},
                {"background": "green", "foreground": "white"},
                update_maintext_tag,
            ),
            ColorKey.CURLY_DOUBLE_QUOTE: ConfigurableColor(
                HighlightTag.CURLY_DOUBLE_QUOTE,
                "Curly double highlight",
                {"background": "teal", "foreground": "white"},
                {"background": "limegreen", "foreground": "white"},
                update_maintext_tag,
            ),
            ColorKey.STRAIGHT_SINGLE_QUOTE: ConfigurableColor(
                HighlightTag.STRAIGHT_SINGLE_QUOTE,
                "Straight single highlight",
                {"background": "sienna", "foreground": "white"},
                {"background": "grey", "foreground": "white"},
                update_maintext_tag,
            ),
            ColorKey.CURLY_SINGLE_QUOTE: ConfigurableColor(
                HighlightTag.CURLY_SINGLE_QUOTE,
                "Curly single highlight",
                {"background": "#b23e0c", "foreground": "white"},
                {"background": "dodgerblue", "foreground": "white"},
                update_maintext_tag,
            ),
            ColorKey.ALIGNCOL: ConfigurableColor(
                HighlightTag.ALIGNCOL,
                "Alignment column",
                {"background": "green", "foreground": "white"},
                {"background": "greenyellow", "foreground": "black"},
                update_maintext_tag,
            ),
            ColorKey.PROOFERCOMMENT: ConfigurableColor(
                HighlightTag.PROOFERCOMMENT,
                "Proofer comments",
                {"background": "#1C1C1C", "foreground": "DarkOrange"},
                {"background": "LightYellow", "foreground": "Red"},
                update_maintext_tag,
            ),
            ColorKey.HTML_TAG_BAD: ConfigurableColor(
                HighlightTag.HTML_TAG_BAD,
                "HTML tag bad",
                {"foreground": "red2"},
                {"foreground": "red"},
                update_maintext_tag,
            ),
            ColorKey.HTML_TAG_GOOD: ConfigurableColor(
                HighlightTag.HTML_TAG_GOOD,
                "HTML tag good",
                {"foreground": "purple1"},
                {"foreground": "purple"},
                update_maintext_tag,
            ),
            ColorKey.HTML_TAG_DIV: ConfigurableColor(
                HighlightTag.HTML_TAG_DIV,
                "HTML tag div",
                {"foreground": "green2"},
                {"foreground": "green"},
                update_maintext_tag,
            ),
            ColorKey.HTML_TAG_SPAN: ConfigurableColor(
                HighlightTag.HTML_TAG_SPAN,
                "HTML tag span",
                {"foreground": "RoyalBlue2"},
                {"foreground": "blue"},
                update_maintext_tag,
            ),
            ColorKey.HTML_TAG_P: ConfigurableColor(
                HighlightTag.HTML_TAG_P,
                "HTML tag p",
                {"foreground": "cyan2"},
                {"foreground": "cyan3"},
                update_maintext_tag,
            ),
            ColorKey.HTML_TAG_A: ConfigurableColor(
                HighlightTag.HTML_TAG_A,
                "HTML tag a",
                {"foreground": "gold2"},
                {"foreground": "gold4"},
                update_maintext_tag,
            ),
            ColorKey.TABLE_BODY: ConfigurableColor(
                HighlightTag.TABLE_BODY,
                "ASCII table body",
                {"background": "salmon", "foreground": "white"},
                {"background": "salmon", "foreground": "black"},
                update_maintext_tag,
            ),
            ColorKey.TABLE_COLUMN: ConfigurableColor(
                HighlightTag.TABLE_COLUMN,
                "ASCII table col",
                {"background": "lime", "foreground": "white"},
                {"background": "lime", "foreground": "black"},
                update_maintext_tag,
            ),
            ColorKey.CHECKER_SELECTION: ConfigurableColor(
                HighlightTag.CHECKER_SELECTION,
                "Checker selected line",
                {"background": "#dddddd", "foreground": "black"},
                {"background": "#dddddd", "foreground": "black"},
                update_checker_tag,
            ),
            ColorKey.CHECKER_HIGHLIGHT: ConfigurableColor(
                HighlightTag.CHECKER_HIGHLIGHT,
                "Checker highlighted text",
                {
                    "background": sel_bg,
                    "foreground": sel_fg,
                },
                {
                    "background": sel_bg,
                    "foreground": sel_fg,
                },
                update_checker_tag,
            ),
            ColorKey.CHECKER_ERROR_PREFIX: ConfigurableColor(
                HighlightTag.CHECKER_ERROR_PREFIX,
                "Checker error prefix",
                {"background": "", "foreground": "red"},
                {"background": "", "foreground": "red"},
                update_checker_tag,
            ),
            ColorKey.CHECKER_ERROR_PREFIX_1: ConfigurableColor(
                HighlightTag.CHECKER_ERROR_PREFIX_1,
                "Checker error prefix 2",
                {"background": "", "foreground": "#009900"},
                {"background": "", "foreground": "#009900"},
                update_checker_tag,
            ),
            ColorKey.CHECKER_WARNING: ConfigurableColor(
                HighlightTag.CHECKER_WARNING,
                "Checker warning",
                {"background": "", "foreground": "#b26d0c"},
                {"background": "", "foreground": "#b26d0c"},
                update_checker_tag,
            ),
            ColorKey.WF_CHAR_HIGHLIGHT: ConfigurableColor(
                HighlightTag.WF_CHAR_HIGHLIGHT,
                "WF Character highlight",
                {"background": "#b23e0c", "foreground": "white"},
                {"background": "yellow", "foreground": "black"},
                update_checker_tag,
            ),
            ColorKey.PPCOMP_COL_1: ConfigurableColor(
                HighlightTag.PPCOMP_COL_1,
                "PPcomp File 1 color",
                {"background": "#061626", "foreground": "#d506e8"},
                {"background": "#f1f1f1", "foreground": "#d506e8"},
                update_checker_tag,
            ),
            ColorKey.PPCOMP_COL_2: ConfigurableColor(
                HighlightTag.PPCOMP_COL_2,
                "PPcomp File 2 color",
                {"background": "#061626", "foreground": "#10a000"},
                {"background": "#f1f1f1", "foreground": "#0d7501"},
                update_checker_tag,
            ),
        }

    def _autoscroll_start(self, _event: tk.Event) -> None:
        """When Button-1 is pressed, turn mouse-drag monitoring on."""
        self._autoscroll_active = True
        self._on_change()

    def _autoscroll_stop(self, _event: tk.Event) -> None:
        """When Button-1 is released, turn mouse-drag monitoring off."""
        self._autoscroll_active = False
        self._on_change()

    def _autoscroll_callback(self, event: tk.Event) -> None:
        """As long as mouse position monitoring is active, continue running
        a callback every (n) ms to watch mouse cursor position, scrolling
        the view as appropriate based on its current position.
        """
        assert isinstance(event.widget, tk.Text)
        if not self._autoscroll_active:
            return

        # Convert screen coordinates to widget coordinates. Just using the
        # winfo_width, winfo_height data results in endless scrolling.
        widget_x, widget_y = event.widget.winfo_pointerxy()
        widget_x -= event.widget.winfo_rootx()
        widget_y -= event.widget.winfo_rooty()

        width, height = event.widget.winfo_width(), event.widget.winfo_height()

        # Stop scrolling if the mouse pointer is within the text widget bounds
        if 0 <= widget_x <= width and 0 <= widget_y <= height:
            return

        out_of_bounds_distance = 0
        out_of_bounds_direction = ""

        if widget_x < 0:
            out_of_bounds_distance = abs(widget_x)
            out_of_bounds_direction = "left"
        elif widget_x > width:
            out_of_bounds_distance = abs(widget_x - width)
            out_of_bounds_direction = "right"
        elif widget_y < 0:
            out_of_bounds_distance = abs(widget_y)
            out_of_bounds_direction = "up"
        elif widget_y > height:
            out_of_bounds_distance = abs(widget_y - height)
            out_of_bounds_direction = "down"

        # Attempt to "smooth scroll" by basing the delay on math rather than
        # choosing some arbitrary boundaries. Enforce a minimum and maximum
        # value, otherwise we start at about 5 seconds and get to ridiculous
        # minimums.
        scroll_delay_fastest = 50
        scroll_delay_slowest = 150
        scroll_delay = max(
            scroll_delay_slowest,
            min(scroll_delay_fastest, (5000 / out_of_bounds_distance)),
        )

        # Increase speed for horizontal scrolling
        if out_of_bounds_direction in ("left", "right"):
            scroll_delay = scroll_delay / 1.5

        # Scroll in the appropriate direction (x or y).
        if widget_y < 0:
            event.widget.yview_scroll(-5, "pixels")
        elif widget_y > height:
            event.widget.yview_scroll(5, "pixels")
        elif widget_x < 0:
            event.widget.xview_scroll(-5, "pixels")
        elif widget_x > width:
            event.widget.xview_scroll(5, "pixels")

        self._on_change()
        self.after(int(scroll_delay), lambda: self._autoscroll_callback(event))

    def delete_eop_blank_lines(self) -> None:
        """Remove blank lines immediately preceding a page separator."""
        self.undo_block_begin()
        search_range = self.start_to_end()
        # Check every page separator
        while match := self.find_match(
            r"^-----*\s*File:\s?\S+\.(png|jpg)", search_range, regexp=True
        ):
            # Delete all blank (or whitespace) lines before page separator
            line_num = match.rowcol.row - 1
            while line_num > 0 and re.fullmatch(
                r"\s*", self.get(f"{line_num}.0", f"{line_num}.end")
            ):
                self.delete(f"{line_num}.0", f"{line_num + 1}.0")
                line_num -= 1
            search_range = IndexRange(self.index(f"{line_num + 2}.0"), self.end())

    def delete_eol_whitespace(self) -> None:
        """Remove end-of-line whitespace."""
        self.undo_block_begin()
        search_range = self.start_to_end()
        while match := self.find_match(r"[ \t]+$", search_range, regexp=True):
            match_index = match.rowcol.index()
            self.delete(f"{match_index}", f"{match_index} lineend")
            search_range = IndexRange(match.rowcol, self.end())

    def delete_to_end_of_line(self) -> None:
        """Delete from current cursor position to end of line, as Ctrl+K does
        by default in Text widgets. If at end of line, delete newline character.
        """
        self.undo_block_begin()
        ins_idx = self.get_insert_index().index()
        ins_end = f"{ins_idx} lineend"
        if self.compare(ins_idx, "==", ins_end):
            self.delete(ins_idx)
        else:
            self.delete(ins_idx, f"{ins_idx} lineend")

    def delete_next_character(self) -> None:
        """Delete character to right of current cursor position, as Ctrl+D does
        by default in Text widgets. If at end of line, delete newline character.
        """
        # undo_block_begin is intentionally NOT used here
        ranges = maintext().selected_ranges()
        if ranges:
            for _range in ranges:
                self.delete(_range.start.index(), _range.end.index())
        else:
            self.delete(self.get_insert_index().index())


def img_from_page_mark(mark: str) -> str:
    """Get base image name from page mark, e.g. "Pg027" gives "027".

    Args:
        mark: String containing name of mark whose image is needed.
          Does not check if mark is a page mark. If it is not, the
          full string is returned.

    Returns:
        Image name.

    """
    # `&` is used in place of `-` in page mark names - see below for details
    return mark.removeprefix(PAGEMARK_PREFIX).replace("&", "-")


def page_mark_from_img(img: str) -> str:
    """Get page mark from base image name, e.g. "027" gives "Pg027".

    Args:
        img: Name of png img file whose mark is needed.
          Does not check validity of png img file name.

    Returns:
        Page mark string.

    """
    # Use `&` in place of `-` in page mark names. Without this, Tcl/Tk
    # interprets the minus sign as attempting to subtract from the index position,
    # e.g. if png file is "001-1.png", "Pg001-1-3c" causes an error
    return PAGEMARK_PREFIX + img.replace("-", "&")


class TclRegexCompileError(Exception):
    """Raise if Tcl fails to compile regex."""


# For convenient access, store the single MainText instance here,
# with a function to set/query it.
_THE_MAINTEXT = None


def maintext(text_widget: MainText | None = None) -> MainText:
    """Store and return the single MainText widget."""
    global _THE_MAINTEXT
    if text_widget is not None:
        assert _THE_MAINTEXT is None
        _THE_MAINTEXT = text_widget
    assert _THE_MAINTEXT is not None
    return _THE_MAINTEXT


class KeyboardShortcutsDict(dict):
    """Dictionary of keyboard shortcuts, keyed by "Label|Menu"."""

    DIVIDER = "|"

    def __init__(self) -> None:
        """Initialize by loading from Prefs."""
        super().__init__()
        for key, value in preferences.get(PrefKey.KEYBOARD_SHORTCUTS_DICT).items():
            self[key] = value

    def save_to_prefs(self) -> None:
        """Save shortcuts dictionary to Prefs."""
        preferences.set(PrefKey.KEYBOARD_SHORTCUTS_DICT, self)

    def set_shortcut(self, label: str, parent_label: str, shortcut: str) -> None:
        """Set the shortcut for the given label|menu combination."""
        parent_label = process_label(parent_label)[1] if parent_label else ""
        self[f"{process_label(label)[1]}{self.DIVIDER}{parent_label}"] = shortcut

    def labels_from_key(self, key: str) -> tuple[str, str]:
        """Return label and parent/menu label, given dictionary key."""
        label, parent_label = key.split(self.DIVIDER, maxsplit=1)
        return (label, parent_label)

    def reset(self) -> None:
        """Reset shortcuts, by clearing dictionary and saving to Prefs."""
        if not messagebox.askyesno(
            title="Reset Shortcuts to Default?",
            message="This will reset all keyboard shortcuts to their default values.\n"
            "Any custom shortcuts you’ve set will be lost.\n"
            "Guiguts must be restarted after resetting shortcuts.",
            detail="Are you sure you want to continue?",
            default=messagebox.NO,
            icon=messagebox.WARNING,
        ):
            return
        self.clear()
        self.save_to_prefs()


class ScrolledReadOnlyText(tk.Text):
    """Implement a read only mode text editor class with scroll bar.

    Done by replacing the bindings for the insert and delete events. From:
    http://stackoverflow.com/questions/3842155/is-there-a-way-to-make-the-tkinter-text-widget-read-only
    """

    def __init__(
        self, parent: tk.Widget, context_menu: bool = True, **kwargs: Any
    ) -> None:
        """Init the class and set the insert and delete event bindings."""
        self.frame = ttk.Frame(parent)
        self.frame.grid(row=0, column=0, sticky="NSEW")
        self.frame.columnconfigure(0, weight=1)
        self.frame.rowconfigure(0, weight=1)

        super().__init__(self.frame, spacing1=maintext()["spacing1"], **kwargs)
        super().grid(column=0, row=0, sticky="NSEW")
        self.redirector = WidgetRedirector(self)
        self.insert = self.redirector.register("insert", lambda *args, **kw: "break")
        self.delete = self.redirector.register("delete", lambda *args, **kw: "break")

        hscroll = ttk.Scrollbar(self.frame, orient=tk.HORIZONTAL, command=self.xview)
        hscroll.grid(column=0, row=1, sticky="NSEW")
        self["xscrollcommand"] = hscroll.set
        vscroll = ttk.Scrollbar(self.frame, orient=tk.VERTICAL, command=self.yview)
        vscroll.grid(column=1, row=0, sticky="NSEW")
        self["yscrollcommand"] = vscroll.set
        ttk.Sizegrip(self.frame).grid(row=1, column=1, sticky="SE")

        self["cursor"] = "arrow"

        def update_cols() -> None:
            """Update colors when theme changes."""
            maintext().theme_set_tk_widget_colors(self)
            line_col = maintext().colors[ColorKey.CHECKER_SELECTION]
            hil_col = maintext().colors[ColorKey.CHECKER_HIGHLIGHT]
            err_col = maintext().colors[ColorKey.CHECKER_ERROR_PREFIX]
            err_col_1 = maintext().colors[ColorKey.CHECKER_ERROR_PREFIX_1]
            err_col_2 = maintext().colors[ColorKey.CHECKER_WARNING]
            wf_col = maintext().colors[ColorKey.WF_CHAR_HIGHLIGHT]
            ppcomp_1 = maintext().colors[ColorKey.PPCOMP_COL_1]
            ppcomp_2 = maintext().colors[ColorKey.PPCOMP_COL_2]
            if themed_style().is_dark_theme():
                self.tag_configure(HighlightTag.CHECKER_SELECTION, line_col.dark)
                self.tag_configure(HighlightTag.CHECKER_HIGHLIGHT, hil_col.dark)
                s_dict = err_col.dark.copy()
                del s_dict["background"]
                self.tag_configure(HighlightTag.CHECKER_ERROR_PREFIX, s_dict)
                s_dict = err_col_1.dark.copy()
                del s_dict["background"]
                self.tag_configure(HighlightTag.CHECKER_ERROR_PREFIX_1, s_dict)
                s_dict = err_col_2.dark.copy()
                del s_dict["background"]
                self.tag_configure(HighlightTag.CHECKER_WARNING, s_dict)
                self.tag_configure(HighlightTag.WF_CHAR_HIGHLIGHT, wf_col.dark)
                self.tag_configure(HighlightTag.PPCOMP_COL_1, ppcomp_1.dark)
                self.tag_configure(HighlightTag.PPCOMP_COL_2, ppcomp_2.dark)
            else:
                self.tag_configure(HighlightTag.CHECKER_SELECTION, line_col.light)
                self.tag_configure(HighlightTag.CHECKER_HIGHLIGHT, hil_col.light)
                s_dict = err_col.light.copy()
                del s_dict["background"]
                self.tag_configure(HighlightTag.CHECKER_ERROR_PREFIX, s_dict)
                s_dict = err_col_1.light.copy()
                del s_dict["background"]
                self.tag_configure(HighlightTag.CHECKER_ERROR_PREFIX_1, s_dict)
                s_dict = err_col_2.light.copy()
                del s_dict["background"]
                self.tag_configure(HighlightTag.CHECKER_WARNING, s_dict)
                self.tag_configure(HighlightTag.WF_CHAR_HIGHLIGHT, wf_col.light)
                self.tag_configure(HighlightTag.PPCOMP_COL_1, ppcomp_1.light)
                self.tag_configure(HighlightTag.PPCOMP_COL_2, ppcomp_2.light)

        # Since Text widgets don't normally listen to theme changes,
        # need to do it explicitly here.
        super().bind(
            "<<ThemeChanged>>",
            lambda _event: update_cols,
        )
        # Also on creation, so it's correct for the current theme
        update_cols()

        # By default Tab is accepted by text widget, but we want it to move focus
        self.bind("<Tab>", focus_next_widget)
        bind_shift_tab(self, focus_prev_widget)
        bind_focus_next_window(self)

        # Redirect attempts to undo & redo to main text window
        # Keystrokes match those in Undo/Redo menu buttons, with case handled manually here
        _, key_event = process_accel("Cmd/Ctrl+Z")
        super().bind(key_event, lambda _event: maintext().event_generate("<<Undo>>"))
        _, key_event = process_accel("Cmd/Ctrl+z")
        super().bind(key_event, lambda _event: maintext().event_generate("<<Undo>>"))
        _, key_event = process_accel("Cmd+Shift+Z" if is_mac() else "Ctrl+Y")
        super().bind(key_event, lambda _event: maintext().event_generate("<<Redo>>"))
        _, key_event = process_accel("Cmd+Shift+z" if is_mac() else "Ctrl+y")
        super().bind(key_event, lambda _event: maintext().event_generate("<<Redo>>"))

        # Intercept copy/cut to queue macOS fix before default copy/cut behavior
        def copy_fix(_e: tk.Event) -> str:
            maintext().clipboard_fix()
            return ""  # Permit default behavior to happen

        super().bind("<<Copy>>", copy_fix)
        super().bind("<<Cut>>", copy_fix)

        if context_menu:
            add_text_context_menu(self, read_only=True)

    def grid(self, *args: Any, **kwargs: Any) -> None:
        """Override ``grid``, so placing Text actually places surrounding Frame."""
        return self.frame.grid(*args, **kwargs)

    def select_line(self, line_num: int) -> None:
        """Highlight the line_num'th line of text, removing any other highlights.

        Args:
            line_num: Line number to be highlighted - assumed valid.

        """
        self.tag_remove(HighlightTag.CHECKER_SELECTION, "1.0", tk.END)
        self.tag_add(
            HighlightTag.CHECKER_SELECTION, f"{line_num}.0", f"{line_num + 1}.0"
        )
        self.see(f"{line_num}.0")

    def get_select_line_num(self) -> int | None:
        """Get the line number of the currently selected line.

        Returns:
            Line number of selected line, or None if no line selected.

        """
        if tag_range := self.tag_nextrange(HighlightTag.CHECKER_SELECTION, "1.0"):
            return IndexRowCol(tag_range[0]).row
        return None


class Menu(tk.Menu):
    """Extend ``tk.Menu`` to make adding buttons with accelerators simpler."""

    def __init__(self, parent: tk.Widget, label: str, **kwargs: Any) -> None:
        """Initialize menu and add to parent.

        Args:
            parent: Parent menu/menubar, or another widget if context menu.
            label: Label string for menu, including tilde for keyboard
              navigation, e.g. "~File".
            **kwargs: Optional additional keywords args for ``tk.Menu``.

        """
        super().__init__(parent, **kwargs)
        command_args: dict[str, Any] = {"menu": self}
        label_txt = ""
        if label:
            label_tilde, label_txt = process_label(label)
            command_args["label"] = label_txt
            if label_tilde >= 0:
                command_args["underline"] = label_tilde
        # Only needs cascade if a child of menu/menubar, not if a context popup menu
        if isinstance(parent, tk.Menu):
            parent.add_cascade(command_args)

    def add_button(
        self,
        label: str,
        callback: Callable[[], Any],
        accel: str = "",
        bind_all: bool = True,
    ) -> None:
        """Add a button to the menu.

        Args:
            label: Label string for button, including tilde for keyboard
              navigation, e.g. "~Save".
            callback: Callback function.
            accel: String describing optional accelerator key, used when a
              callback function is passed in as ``handler``. Will be displayed
              on the button, and will be bound to the same action as the menu
              button. "Cmd/Ctrl" means `Cmd` key on Mac; `Ctrl` key on
              Windows/Linux.
            bind_all: Set False to only bind to maintext.

        """
        Menu.bind_button(callback, accel, bind_all)

        label_tilde, label_txt = process_label(label)
        accel = process_accel(accel)[0]
        command_args = {
            "label": label_txt,
            "command": callback,
            "accelerator": accel,
        }
        if label_tilde >= 0:
            command_args["underline"] = label_tilde
        self.add_command(command_args)

    @classmethod
    def bind_button(
        cls,
        callback: Callable[[], Any],
        accel: str = "",
        bind_all: bool = True,
    ) -> None:
        """Bind callback to shortcut."""
        key_event = process_accel(accel)[1]

        if accel:
            maintext().key_bind(key_event, lambda _: callback(), bind_all=bind_all)

    def add_checkbox(
        self,
        label: str,
        bool_var: PersistentBoolean,
        handler_on: Callable[[], None] | None = None,
        handler_off: Callable[[], None] | None = None,
        accel: str = "",
    ) -> None:
        """Add a checkbox to the menu.

        Args:
            label: Label string for button, including tilde for keyboard
              navigation, e.g. "~Save".
            bool_var: Tk variable to keep track of state or set it from elsewhere
            handler_on: Callback function for when checkbox gets checked
            handler_off: Callback function for when checkbox gets checked
            accel: String describing optional accelerator key, used when a
              callback function is passed in as ``handler``. Will be displayed
              on the button, and will be bound to the same action as the menu
              button. "Cmd/Ctrl" means `Cmd` key on Mac; `Ctrl` key on
              Windows/Linux.

        """
        Menu.bind_checkbox(bool_var.pref_key, handler_on, handler_off, accel)

        label_tilde, label_txt = process_label(label)
        accel = process_accel(accel)[0]
        command_args = {
            "label": label_txt,
            "command": lambda: Menu.checkbox_clicked(
                bool_var.pref_key, handler_on, handler_off
            ),
            "variable": bool_var,
            "accelerator": accel,
        }
        if label_tilde >= 0:
            command_args["underline"] = label_tilde
        self.add_checkbutton(command_args)

    @classmethod
    def checkbox_clicked(
        cls,
        pref_key: PrefKey,
        handler_on: Callable[[], None] | None = None,
        handler_off: Callable[[], None] | None = None,
    ) -> None:
        """Callback when checkbox is clicked.

        Call appropriate handler depending on setting.
        """
        if preferences.get(pref_key):
            if handler_on is not None:
                handler_on()
        elif handler_off is not None:
            handler_off()

    @classmethod
    def bind_checkbox(
        cls,
        pref_key: PrefKey,
        handler_on: Callable[[], None] | None = None,
        handler_off: Callable[[], None] | None = None,
        accel: str = "",
    ) -> None:
        """Bind callback to shortcut."""
        _, key_event = process_accel(accel)

        def accel_command(_: tk.Event) -> None:
            """Command to simulate checkbox click via shortcut key.

            Because key hasn't been clicked, variable hasn't been toggled.
            """
            preferences.set(pref_key, not preferences.get(pref_key))
            Menu.checkbox_clicked(pref_key, handler_on, handler_off)

        if accel:
            maintext().key_bind(key_event, accel_command, bind_all=True)

    def add_button_virtual_event(
        self, label: str, virtual_event: str, accel: str = ""
    ) -> None:
        """Add a button to this menu to call virtual event."""

        def command() -> None:
            widget = maintext().winfo_toplevel().focus_get()
            if widget is None:
                widget = maintext().focus_widget()
            widget.event_generate(virtual_event)

        self.add_button(label, command, accel, bind_all=False)

    def add_cut_copy_paste(self, read_only: bool = False) -> None:
        """Add cut/copy/paste buttons to this menu."""
        if not read_only:
            self.add_button_virtual_event("Cu~t", "<<Cut>>", "Cmd/Ctrl+X")
        self.add_button_virtual_event("~Copy", "<<Copy>>", "Cmd/Ctrl+C")
        if not read_only:
            self.add_button_virtual_event("~Paste", "<<Paste>>", "Cmd/Ctrl+V")
        self.add_separator()
        self.add_button_virtual_event("Select ~All", "<<SelectAll>>", "Cmd/Ctrl+A")


def add_text_context_menu(text_widget: tk.Text, read_only: bool = False) -> None:
    """Add a context menu to a Text widget.

    Puts Cut, Copy, Paste, Select All menu buttons in a context menu.

    Args:
        text_widget: Text widget to add context menu to.
        read_only: True if text is read-only, so does not require Cut & Paste options.

    """
    menu_context = Menu(text_widget, "")
    menu_context.add_cut_copy_paste(read_only=read_only)

    def post_context_menu(event: tk.Event) -> None:
        event.widget.focus_set()
        menu_context.post(event.x_root, event.y_root)

    mouse_bind(text_widget, "3", post_context_menu)


class EntryMetadata:
    """Store metadata about a menu entry."""

    def __init__(self, label: str, parent_label: str, shortcut: str) -> None:
        """Initialize EntryMetadata."""
        self.label = label
        self.parent_label = parent_label
        self.shortcut = shortcut

    def display_label(self) -> str:
        """Return label, processed for display, i.e. tilde removed."""
        return process_label(self.label)[1]

    def display_parent_label(self) -> str:
        """Return parent label, processed for display, i.e. tilde removed."""
        return process_label(self.parent_label)[1]

    def display_shortcut(self) -> str:
        """Return shortcut, processed for display."""
        return process_accel(self.shortcut)[0]

    def __lt__(self, other: "EntryMetadata") -> bool:
        """Define "<" to support case insensitve sorting by label."""
        return self.label.lower() < other.label.lower()

    def get_command(self) -> Callable:
        """Return command to be executed - must be overridden."""
        raise NotImplementedError()

    def matches(self, search_str: str) -> bool:
        """Return whether given search string is in the entry's label
        or the parent's label (case insensitive).

        Args:
            search_str: Filter string to search for in labels.

        Returns:
            True if search_str in label or parent's label, otherwise False.

        """
        search_str = search_str.lower()
        return (
            search_str in self.label.lower() or search_str in self.parent_label.lower()
        )


class SeparatorMetadata(EntryMetadata):
    """Store metadata about a menu separator - just a placeholder."""

    def __init__(
        self,
    ) -> None:
        """Initialize SeparatorMetadata."""
        super().__init__("", "", "")

    def get_command(self) -> Callable:
        """No command to be exectuted for a separator."""
        raise NotImplementedError()


class ButtonMetadata(EntryMetadata):
    """Store metadata about a menu button."""

    def __init__(
        self,
        label: str,
        parent_label: str,
        shortcut: str,
        command: Callable,
        bind_all: bool,
        add_to_command_palette: bool,
    ) -> None:
        """Initialize ButtonMetadata."""
        super().__init__(label, parent_label, shortcut)
        self.command = command
        self.bind_all = bind_all
        self.add_to_command_palette = add_to_command_palette

    def get_command(self) -> Callable:
        """Return command to be executed."""
        return self.command


class CheckbuttonMetadata(EntryMetadata):
    """Store metadata about a menu checkbox."""

    def __init__(
        self,
        label: str,
        parent_label: str,
        shortcut: str,
        pref_key: PrefKey,
        command_on: Callable | None,
        command_off: Callable | None,
    ) -> None:
        """Initialize CheckboxMetadata."""
        super().__init__(f"{label} (toggle)", parent_label, shortcut)
        self.pref_key = pref_key
        self.command_on = command_on
        self.command_off = command_off
        self.bind_all = True  # Checkbox bindings are always to "all" widgets
        self.add_to_command_palette = True  # Also always in command palette

    def get_command(self) -> Callable:
        """Return command to be executed."""

        def toggle_command() -> None:
            """Function that will toggle boolean and call command."""
            if preferences.get(self.pref_key):
                preferences.set(self.pref_key, False)
                if self.command_off is not None:
                    self.command_off()
            else:
                preferences.set(self.pref_key, True)
                if self.command_on is not None:
                    self.command_on()

        return toggle_command


class MenuMetadata(EntryMetadata):
    """Store metadata about a menu item."""

    def __init__(self, label: str, parent_label: str) -> None:
        """Initialize MenuMetadata object.

        Args:
            label: Label string for menu button.
            parent_label: The menu that is being added to.

        """
        super().__init__(label, parent_label, "")
        self.entries: list[EntryMetadata] = []
        # Not easy to navigate actual tk menu structure, so store tk Menu here
        self.tk_menu: tk.Menu | None = None

    def add_submenu(self, label: str) -> "MenuMetadata":
        """Add a submenu to this menu & return it.

        Args:
            label: Label string for menu button.

        Returns:
            MenuMetadata object representing added menu

        """
        menu = MenuMetadata(label, self.label)
        self.entries.append(menu)
        return menu

    def add_button(
        self,
        label: str,
        callback: Callable[[], Any],
        accel: str = "",
        bind_all: bool = True,
        add_to_command_palette: bool = True,
    ) -> None:
        """Add a button to this menu.

        Args:
            label: Label string for button, including tilde for keyboard
              navigation, e.g. "~Save".
            accel: String describing optional shortcut key.
            callback: Callback function.
            bind_all: Set False if binding should only apply to maintext
            add_to_command_palette: Set False if button should not be in command palette.

        """
        button = ButtonMetadata(
            label, self.label, accel, callback, bind_all, add_to_command_palette
        )
        self.entries.append(button)

    def add_button_virtual_event(
        self, label: str, virtual_event: str, accel: str = ""
    ) -> None:
        """Add a button to this menu to call virtual event."""

        def command() -> None:
            widget = maintext().winfo_toplevel().focus_get()
            if widget is None:
                widget = maintext().focus_widget()
            widget.event_generate(virtual_event)

        self.add_button(label, command, accel, bind_all=False)

    def add_checkbutton(
        self,
        label: str,
        pref_key: PrefKey,
        callback_on: Callable | None = None,
        callback_off: Callable | None = None,
        accel: str = "",
    ) -> None:
        """Add a checkbutton to this menu.

        Args:
            label: The text displayed for the button.
            accel: String describing optional accelerator key.
            pref_key: Boolean preference key.
            callback_on: The function to execute when checkbox turned on.
            callback_off: The function to execute when checkbox turned off.

        """
        checkbutton = CheckbuttonMetadata(
            label,
            self.label,
            accel,
            pref_key,
            callback_on,
            callback_off,
        )
        self.entries.append(checkbutton)

    def add_separator(self) -> None:
        """Add a separator to this menu."""
        self.entries.append(SeparatorMetadata())

    def get_all_palette_commands(self) -> list[EntryMetadata]:
        """Recursively collect entries (buttons & checkboxes) in this menu.
        Only include if command would show in command palette.
        """
        commands: list[EntryMetadata] = []
        for entry in self.entries:
            if isinstance(entry, (ButtonMetadata, CheckbuttonMetadata)):
                if entry.add_to_command_palette:
                    commands.append(entry)
            elif isinstance(entry, MenuMetadata):
                commands.extend(entry.get_all_palette_commands())
        return commands

    def get_command(self) -> Callable:
        """Return command to be executed - should never be called."""
        raise NotImplementedError()


class MenubarMetadata:
    """Store metadata about entries in the menu bar."""

    def __init__(self) -> None:
        """Initialize MenubarMetadata object."""
        self.entries: list[MenuMetadata] = []
        self.orphans: list[EntryMetadata] = []
        self.stored_shortcuts: dict[str, bool] = {}  # Keyevents

    def add_menu(self, label: str) -> MenuMetadata:
        """Add a menu to the menubar structure & return it.

        Args:
            label: Label string for menu button.

        Returns:
            MenuMetadata object representing added menu

        """
        menu = MenuMetadata(label, "")
        self.entries.append(menu)
        return menu

    def add_button_orphan(
        self,
        label: str,
        command: Callable,
        shortcut: str = "",
    ) -> None:
        """Add a command button to the list of orphans.

        Args:
            label: The text displayed for the button.
            command: The function to execute when clicked.
            shortcut: Optional shortcut to execute command.

        """
        self.orphans.append(ButtonMetadata(label, "", shortcut, command, True, True))

    def add_checkbutton_orphan(
        self,
        label: str,
        pref_key: PrefKey,
        command_on: Callable | None = None,
        command_off: Callable | None = None,
        shortcut: str = "",
    ) -> None:
        """Add a command button to the list of orphans.

        Args:
            label: The text displayed for the button.
            pref_key: Boolean preference key.
            command_on: Optional function to execute when checkbox turned on.
            command_off: Optional function to execute when checkbox turned off.
            shortcut: Optional shortcut to execute command.

        """
        self.orphans.append(
            CheckbuttonMetadata(label, "", shortcut, pref_key, command_on, command_off)
        )

    def get_all_palette_commands(self) -> list[EntryMetadata]:
        """Collect command buttons from the entire menu structure.
        Only include if command would show in command palette.
        """
        commands: list[EntryMetadata] = []
        for entry in self.entries:
            commands.extend(entry.get_all_palette_commands())
        commands.extend(self.orphans)
        return commands

    def store_shortcut(self, accel: str, bind_all: bool) -> None:
        """Store a shortcut so it can be unbound later."""
        if not accel:
            return
        _, key_event = process_accel(accel)
        self.stored_shortcuts[key_event] = bind_all

    def unbind_shortcuts(self) -> None:
        """Unbind all shortcuts and reset list."""
        for shortcut, bind_all in self.stored_shortcuts.items():
            lk = re.sub("(?<=[^A-Za-z])[A-Z]>$", lambda m: m.group(0).lower(), shortcut)
            uk = re.sub("(?<=[^A-Za-z])[a-z]>$", lambda m: m.group(0).upper(), shortcut)
            if bind_all:
                maintext().unbind(lk)
                maintext().unbind(uk)
                maintext().unbind_all(lk)
                maintext().unbind_all(uk)
            else:
                maintext().unbind(lk)
                maintext().unbind(uk)
        self.stored_shortcuts = {}

        # Also defang some potentially destructive editing keys
        def do_nothing() -> None:
            """The only winning move is not to play."""

        for _key in ("D", "H", "K", "T"):
            maintext().key_bind(
                f"<Control-{_key}>", lambda _event: do_nothing(), bind_all=False
            )
        if is_mac():
            for _key in ("I", "O"):
                maintext().key_bind(
                    f"<Control-{_key}>",
                    lambda _event: do_nothing(),
                    bind_all=False,
                )

    def set_shortcuts_from_prefs(self) -> None:
        """Set the shortcuts for label|menu combination stored in Prefs."""
        shortcuts_dict = KeyboardShortcutsDict()
        all_commands = self.get_all_palette_commands()
        for key, shortcut in shortcuts_dict.items():
            label, parent_label = shortcuts_dict.labels_from_key(key)
            for command in all_commands:
                if (
                    command.display_label() == label
                    and command.display_parent_label() == parent_label
                ):
                    command.shortcut = shortcut
                    break

    def metadata_from_shortcut(self, shortcut: str) -> EntryMetadata | None:
        """Return metadata that has given shortcut assigned (or None)."""
        if not shortcut:
            return None
        all_commands = self.get_all_palette_commands()
        for command in all_commands:
            if process_accel(command.shortcut)[0] == shortcut:
                return command
        return None


_MENUBAR_METADATA = None


def menubar_metadata() -> MenubarMetadata:
    """Return single instance of menubar metadata."""
    global _MENUBAR_METADATA
    if _MENUBAR_METADATA is None:
        _MENUBAR_METADATA = MenubarMetadata()
    assert _MENUBAR_METADATA is not None
    return _MENUBAR_METADATA


class TearOffMenuDialog(ToplevelDialog):
    """Dialog to emulate a tear-off menu."""

    manual_page = "Introduction#Tear-Off_Menus"

    def __init__(self, title: str, menu_metadata: MenuMetadata) -> None:
        """Initialize dialog to emulate Tearoff Menu."""
        super().__init__(f"{title} Menu", resize_x=False, resize_y=False)

        self._submenu: Menu | None = None

        bg = themed_style().lookup("TFrame", "background")
        themed_style().configure(
            "TearOff.TButton", relief="flat", borderwidth=0, anchor=tk.W, background=bg
        )
        row = 0
        for entry in menu_metadata.entries:
            if isinstance(entry, MenuMetadata):
                submenu_btn = ttk.Button(
                    self.top_frame,
                    text=f"{process_label(entry.label)[1]}   ▸",
                    style="TearOff.TButton",
                )
                submenu_btn["command"] = lambda btn=submenu_btn, data=entry: (
                    self.show_submenu(btn, data)
                )
                submenu_btn.grid(row=row, column=0, sticky="NSEW")
                row += 1
            elif isinstance(entry, ButtonMetadata):
                ttk.Button(
                    self.top_frame,
                    text=process_label(entry.label)[1],
                    command=entry.command,
                    style="TearOff.TButton",
                ).grid(row=row, column=0, sticky="NSEW")
                row += 1
            elif isinstance(entry, CheckbuttonMetadata):
                ttk.Checkbutton(
                    self.top_frame,
                    text=process_label(entry.label.removesuffix(" (toggle)"))[1],
                    variable=PersistentBoolean(entry.pref_key),
                    command=lambda k=entry.pref_key, c_on=entry.command_on, c_off=entry.command_off: (
                        Menu.checkbox_clicked(k, c_on, c_off)
                    ),
                ).grid(row=row, column=0, sticky="NSEW")
                row += 1
            elif isinstance(entry, SeparatorMetadata):
                ttk.Separator(self.top_frame, orient=tk.HORIZONTAL).grid(
                    row=row, column=0, sticky="NSEW", pady=5
                )
                row += 1

    def show_submenu(self, button: ttk.Button, menu_metadata: MenuMetadata) -> None:
        """Create the submenu (destroy old one first to avoid stacking).
        Assumes the submenu has no submenus.
        """
        if self._submenu is not None and self._submenu.winfo_exists():
            self._submenu.destroy()
        self._submenu = Menu(button, "", tearoff=False)
        self._submenu.add_button(
            CUSTOM_TEAROFF_PERFORATIONS, lambda: create_tearoff(menu_metadata)
        )
        for entry in menu_metadata.entries:
            if isinstance(entry, ButtonMetadata):
                self._submenu.add_button(entry.label, entry.command)
            elif isinstance(entry, CheckbuttonMetadata):
                self._submenu.add_checkbox(
                    entry.label,
                    PersistentBoolean(entry.pref_key),
                    entry.command_on,
                    entry.command_off,
                )
            elif isinstance(entry, SeparatorMetadata):
                self._submenu.add_separator()

        # Position relative to button
        x = button.winfo_rootx() + button.winfo_width()
        y = button.winfo_rooty()
        self._submenu.post(x, y)


# Factory with cache to produce unique dialog for each tear-off.
# It relies on the menu's name (i.e. label of button that opens it) being unique.
_tearoff_class_cache: dict[str, type[TearOffMenuDialog]] = {}


def get_tearoff_class(name: str) -> type[TearOffMenuDialog]:
    """Return a unique TearOffMenuDialog subclass for the given menu name."""
    if name not in _tearoff_class_cache:
        _tearoff_class_cache[name] = type(
            f"{name}TearOffMenuDialog", (TearOffMenuDialog,), {}
        )
    return _tearoff_class_cache[name]


def create_tearoff(menu_metadata: MenuMetadata) -> None:
    """Create a Tear-Off Menu dialog."""
    name = menu_metadata.display_label()
    dlg = get_tearoff_class(name).show_dialog(title=name, menu_metadata=menu_metadata)
    if not dlg.is_pinned():
        dlg.toggle_pin()
