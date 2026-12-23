"""Functions to convert from text to HTML."""

import importlib.resources
import logging
import os
import tkinter as tk
from enum import StrEnum, auto
from pathlib import Path
from tkinter import messagebox, ttk

import regex as re

from guiguts.data import html
from guiguts.file import the_file
from guiguts.maintext import maintext
from guiguts.misc_tools import tool_save
from guiguts.page_details import PAGE_LABEL_PREFIX, PageDetail
from guiguts.preferences import (
    PersistentBoolean,
    PersistentString,
    PrefKey,
    preferences,
)
from guiguts.utilities import (
    DiacriticRemover,
    IndexRange,
    IndexRowCol,
    is_test,
    process_accel,
)
from guiguts.widgets import Busy, ToplevelDialog

logger = logging.getLogger(__package__)

css_indents: set[int] = set()
BOOK_TITLE: str | None = None
DEFAULT_HTML_DIR = importlib.resources.files(html)
HTML_HEADER_NAME = "html_header.txt"
PAGE_ID_PREFIX = "Page_"
H1_SKIP_REGEX = r"(\[Illustr|/[*$fxcr]|[*$fxcr]/)"
WORD_JOINER = "&#x2060;"

inline_conversion_dict = {
    PrefKey.HTML_ITALIC_MARKUP: ("i", "italic"),
    PrefKey.HTML_BOLD_MARKUP: ("b", "bold"),
    PrefKey.HTML_GESPERRT_MARKUP: ("g", "gesperrt"),
    PrefKey.HTML_FONT_MARKUP: ("f", "antiqua"),
    PrefKey.HTML_UNDERLINE_MARKUP: ("u", "u"),
}


class HTMLMarkupTypes(StrEnum):
    """Enum class to store values for markup conversion."""

    KEEP = auto()
    EM = auto()
    EM_CLASS = auto()
    SPAN_CLASS = auto()


class HTMLGeneratorDialog(ToplevelDialog):
    """Dialog for converting text file to HTML."""

    manual_page = "HTML_Menu#HTML_Generator"
    book_title = None

    def __init__(self) -> None:
        """Initialize HTML Generator dialog."""
        super().__init__("HTML Auto-generator", resize_x=False, resize_y=False)

        # Title
        title_frame = ttk.Frame(self.top_frame, padding=2)
        title_frame.grid(row=0, column=0, sticky="NSEW")
        title_frame.columnconfigure(1, weight=1)
        ttk.Label(title_frame, text="Title:").grid(row=0, column=0, padx=(0, 5))
        HTMLGeneratorDialog.book_title = tk.StringVar(self, get_title())
        self.title_entry = ttk.Entry(
            title_frame,
            textvariable=HTMLGeneratorDialog.book_title,
        )
        self.title_entry.grid(row=0, column=1, sticky="NSEW")
        self.title_entry.focus_set()

        def clean_entry(event: tk.Event) -> None:
            """Schedule cleanup after paste has occurred."""
            assert isinstance(event.widget, ttk.Entry)
            widget = event.widget
            widget.after_idle(lambda: sanitize_entry(widget))

        def sanitize_entry(entry: ttk.Entry) -> None:
            """Replace newlines, spaces, etc., with single space."""
            text = entry.get()
            cleaned = " ".join(text.split())
            entry.delete(0, tk.END)
            entry.insert(0, cleaned)

        _, event_string = process_accel("Cmd/Ctrl+V")
        self.title_entry.bind(event_string, clean_entry)
        self.title_entry.bind("<<Paste>>", clean_entry)

        # Whether to display page numbers
        ttk.Checkbutton(
            self.top_frame,
            text="Show Page Numbers in HTML",
            variable=PersistentBoolean(PrefKey.HTML_SHOW_PAGE_NUMBERS),
        ).grid(row=1, column=0, sticky="NSW", pady=5)

        # Whether h2 headings should include multiple lines
        ttk.Checkbutton(
            self.top_frame,
            text="Multi-line Chapter Headings",
            variable=PersistentBoolean(PrefKey.HTML_MULTILINE_CHAPTER_HEADINGS),
        ).grid(row=2, column=0, sticky="NSW", pady=5)

        # Whether h3 headings should be added
        ttk.Checkbutton(
            self.top_frame,
            text="Mark Up Single-line Section Headings",
            variable=PersistentBoolean(PrefKey.HTML_SECTION_HEADINGS),
        ).grid(row=3, column=0, sticky="NSW", pady=5)

        # Markup conversion
        markup_frame = ttk.LabelFrame(self.top_frame, text="Inline Markup", padding=2)
        markup_frame.grid(row=4, column=0, sticky="NSEW")
        for col, text in enumerate(
            ("Keep", "<em>", "<em class>", "<span class>"), start=1
        ):
            ttk.Label(markup_frame, text=text, anchor=tk.CENTER).grid(
                row=0, column=col, padx=5
            )
        for row, (key, (letter, _)) in enumerate(
            inline_conversion_dict.items(), start=1
        ):
            ttk.Label(markup_frame, text=f"<{letter}>:").grid(
                row=row, column=0, sticky="NSE", padx=(0, 5)
            )
            type_var = PersistentString(key)
            for col, value in enumerate(
                (
                    HTMLMarkupTypes.KEEP,
                    HTMLMarkupTypes.EM,
                    HTMLMarkupTypes.EM_CLASS,
                    HTMLMarkupTypes.SPAN_CLASS,
                ),
                start=1,
            ):
                ttk.Radiobutton(
                    markup_frame,
                    text="",
                    variable=type_var,
                    value=value,
                ).grid(row=row, column=col, padx=(7, 0))

        ttk.Button(
            self.top_frame,
            text="Auto-generate HTML",
            command=html_autogenerate,
        ).grid(row=5, column=0, pady=2)


def html_autogenerate() -> None:
    """Autogenerate HTML from text file."""
    if not tool_save():
        return

    Busy.busy()
    backup_fn = ""
    # In production, `tool_save` call above ensures there is a filename, but
    # in `-d` debugging, that check is skipped
    if the_file().filename:
        backup_fn = re.sub(r"\.[^\.]*$", "-htmlbak.txt", the_file().filename)
        the_file().save_copy(backup_fn)

    try:
        do_html_autogenerate()
    except SyntaxError as exc:
        logger.error(exc)
        # Check if user would like to reload backup file
        if backup_fn:
            reload = messagebox.askokcancel(
                title="Re-load backup file?",
                message="An error occurred during HTML autogeneration,\nand the file was not completely converted.",
                detail='Click "OK" to re-load pre-conversion backup file,\nor "Cancel" to explore partially converted file (see manual).',
                icon=messagebox.QUESTION,
            )
            if reload:
                # Save name because load_file will overwrite it
                old_filename = the_file().filename
                the_file().load_file(backup_fn)
                # Restore original filename
                the_file().filename = old_filename
                # Put it at the top of the recent files list
                the_file().store_recent_file(old_filename)
        # Go to error line number if available
        line_num, is_line_num = re.subn(r"Line (\d+):.*", r"\1", str(exc))
        if is_line_num:
            maintext().set_insert_index(IndexRowCol(int(line_num), 0))

    Busy.unbusy()


def do_html_autogenerate() -> None:
    """Do the work of HTML autogenerate."""
    css_indents.clear()
    maintext().undo_block_begin()
    remove_trailing_spaces()
    adjust_pagemark_postions()
    html_convert_entities()
    html_convert_title()
    html_convert_body()
    html_convert_inline()
    html_convert_smallcaps()
    html_convert_footnotes()
    html_convert_page_anchors()
    html_convert_footnote_landing_zones()
    html_convert_sidenotes()
    html_add_chapter_divs()
    html_wrap_long_lines()
    html_tidy_up()
    maintext().set_insert_index(maintext().start())


def remove_trailing_spaces() -> None:
    """Remove trailing spaces from every line."""
    maintext().replace_all(" +$", "", regexp=True)


def html_convert_entities() -> None:
    """Replace occurrences of ampersand, less & greater than, non-breaking space
    with HTML entities (except for things like `<i>`).
    """
    maintext().replace_all("&", "&amp;")
    maintext().replace_all("\xa0", "&nbsp;")
    maintext().replace_all("--", "—")

    # Find all < and > characters
    search_range = maintext().start_to_end()
    while match := maintext().find_match("(<|>)", search_range, regexp=True):
        match_index = match.rowcol.index()
        match_text = maintext().get(match_index, f"{match_index} lineend")
        # Check if it's a DP/HTML tag, like `<i>`, `</sc>`, or `<del id="error13">`
        check_match = re.match("(</?[^<]+?>)", match_text)
        if check_match is None:
            maintext().replace(
                match_index,
                f"{match_index}+1c",
                "&lt;" if match_text[0] == "<" else "&gt;",
            )
            advance = 4
        else:
            advance = len(check_match[0])  # Skip whole of DP tag
        search_range = IndexRange(
            maintext().rowcol(f"{match_index}+{advance}c"), maintext().end()
        )


def html_convert_title() -> None:
    """Find first bit of text that matches the book title, and mark it up with h1."""
    assert HTMLGeneratorDialog.book_title is not None
    escaped_title = re.escape(HTMLGeneratorDialog.book_title.get())
    # Escaped title will have `\ ` for spaces - change that them to `\s+`
    title_regex = re.sub(" ", "s+", escaped_title)
    if title_match := maintext().find_match(
        title_regex, IndexRange("1.0", "500.0"), regexp=True, nocase=True
    ):
        start = title_match.rowcol.index()
        end = f"{start}+{title_match.count}c lineend"
        end_row = maintext().rowcol(end).row
        prev_line = maintext().get(f"{start}-1l linestart", f"{start}-1l lineend")
        block_markup_before = bool(
            re.fullmatch("/[*$fxcr].*", prev_line, flags=re.IGNORECASE)
        )
        next_line = maintext().get(f"{end}+1l linestart", f"{end}+1l lineend")
        block_markup_after = bool(
            re.fullmatch("[*$fxcr]/", next_line, flags=re.IGNORECASE)
        )
        # Work in reverse to avoid affecting index locations - add "</h1>" markup
        if block_markup_after:  # Markup after needs removing
            maintext().replace(f"{end}+1l linestart", f"{end}+1l lineend", "</h1>\n")
        elif block_markup_before:  # Insert "before" markup after "</h1>"
            maintext().insert(end, f"\n</h1>\n\n{prev_line}")
            # Remove blank line after inserted block markup
            blank = f"{end} +4l"
            if maintext().get(f"{blank} linestart", f"{blank} lineend") == "":
                maintext().delete(f"{blank} linestart", f"{blank} +1l linestart")
        else:
            maintext().insert(end, "\n</h1>\n")
        # Add "<br>" on  intervening lines
        for row in range(title_match.rowcol.row, end_row):
            maintext().insert(f"{row}.end", "<br>")
        # Add "<h1>" markup
        if block_markup_before:  # Markup before needs removing
            maintext().replace(f"{start}-1l linestart", f"{start}-1l lineend", "<h1>")
        elif block_markup_after:  # Insert "after" markup before title
            maintext().insert(start, f"\n{next_line}\n<h1>")
        else:
            maintext().insert(start, "<h1>\n")


def html_convert_inline() -> None:
    """Replace occurrences of <i>...</i> and other inline markup
    with em/span depending on settings.
    """
    for key, (letter, classname) in inline_conversion_dict.items():
        match preferences.get(key):
            case HTMLMarkupTypes.EM:
                maintext().replace_all(f"<{letter}>", "<em>")
                maintext().replace_all(f"</{letter}>", "</em>")
            case HTMLMarkupTypes.EM_CLASS:
                maintext().replace_all(f"<{letter}>", f'<em class="{classname}">')
                maintext().replace_all(f"</{letter}>", "</em>")
            case HTMLMarkupTypes.SPAN_CLASS:
                maintext().replace_all(f"<{letter}>", f'<span class="{classname}">')
                maintext().replace_all(f"</{letter}>", "</span>")


def html_convert_smallcaps() -> None:
    """Replace occurrences of <sc>...</sc> with HTML span.

    Classname is `smcap` unless string contains no lowercase when it is `allsmcap`
    """
    # Easier to work backward so replacements don't affect search for next occurrence
    search_index = "end"
    while smcap_end := maintext().search("</sc>", search_index, backwards=True):
        smcap_start = maintext().search("<sc>", smcap_end, backwards=True)
        if not smcap_start:
            return
        test_text = maintext().get(f"{smcap_start}+4c", smcap_end)
        classname = (
            "smcap" if re.search(r"\p{Lowercase_Letter}", test_text) else "allsmcap"
        )
        maintext().replace(smcap_end, f"{smcap_end}+5c", "</span>")
        maintext().replace(
            smcap_start, f"{smcap_start}+4c", f'<span class="{classname}">'
        )


def html_convert_body() -> None:
    """Convert body of text to HTML one line at a time."""
    next_step = 1
    contents_start = "1.0"
    in_chap_heading = False
    in_h1_heading = False
    sec_chap_id = ""
    chap_heading = ""
    auto_toc = ""
    in_para = False
    in_front_para = False
    in_stanza = False
    pre_flag = False
    front_flag = False
    poetry_flag = False
    list_flag = False
    index_flag = False
    dollar_nowrap_flag = False
    asterisk_nowrap_flag = False
    center_nowrap_flag = False
    right_nowrap_flag = False
    right_block_line_num = 0
    poetry_indent = 0
    blockquote_level = 0
    p_chapter_div_open = False
    l_chapter_div_open = False
    bq_chapter_div_open = False
    d_chapter_div_open = False
    a_chapter_div_open = False
    i_chapter_div_open = False
    c_chapter_div_open = False
    r_chapter_div_open = False
    right_line_lengths: list[int] = []
    ibs_dict = {
        "i": False,
        "b": False,
        "sc": False,
    }  # Flags to track open inline markup across lines

    def check_valid_open_markup() -> None:
        """Raise exception if already inside block markup, or if no blank line
        immediately preceding.
        """
        if (
            pre_flag
            or front_flag
            or poetry_flag
            or list_flag
            or dollar_nowrap_flag
            or asterisk_nowrap_flag
            or center_nowrap_flag
            or right_nowrap_flag
            or index_flag
        ):
            raise SyntaxError(f"Line {step}: Illegally nested block markup")
        if step == 1:  # OK if first line of file
            return
        prev_line = maintext().get(f"{step - 1}.0", f"{step - 1}.end")
        # Previous line must be blank, or open block quote (div or blockquote)
        if prev_line and not prev_line.startswith(("<div", "<blockquote")):
            raise SyntaxError(
                f"Line {step}: Open block markup must be preceded by blank line"
            )

    def reset_ibs_dict() -> None:
        """Set the italic/bold/smcap flags to False when starting a new block."""
        for key in ibs_dict:
            ibs_dict[key] = False

    def maybe_insert_chapter_div(start_idx: str) -> bool:
        """Return if block is being surrounded with chapter div.

        Args:
            start_idx: Index of start of line of block open markup

        """
        if maintext().get(f"{start_idx}-4l", start_idx) != "\n\n\n\n":
            return False
        maintext().insert(
            f"{line_start}-3l", '<hr class="chap x-ebookmaker-drop" aria-hidden="true">'
        )
        maintext().insert(f"{line_start}-1l", '<div class="chapter">')
        return True

    def maybe_close_chapter_div(chapter_div_open: bool, next_step: int) -> int:
        """Close chapter div if needed, returning how many lines were inserted.

        Args:
            chapter_div_open: True if there's currently a chapter div open.
            next_step: Line number of next line to be processed.

        """
        if not chapter_div_open:
            return 0
        maintext().insert(f"{next_step}.0", "</div>\n")
        return 1

    def get_class(line: str) -> str:
        """Extract optional `{classname}` from line`.
        If no classname, return empty string.
        """
        match = re.search(r"\{([^}]*)\}", line)
        return match[1] if match else ""

    markup_start = 1
    chap_start = 1
    front_classadd = ""
    while next_step <= maintext().end().row:
        step = next_step
        next_step += 1
        line_start = f"{step}.0"
        line_end = f"{step}.end"
        selection = maintext().get(line_start, line_end)
        next_lower = (
            maintext()
            .get(f"{line_start}+1l linestart", f"{line_end}+1l lineend")
            .lower()
        )
        n_spaces = len(selection) - len(selection.lstrip())

        # Remove trailing spaces first
        sel_strip = selection.rstrip()
        if n_trail := len(selection) - len(sel_strip):
            maintext().delete(f"{line_end}-{n_trail}c", line_end)
        selection = sel_strip
        selection_lower = selection.lower()

        # Note start of table of contents (English-only atm)
        if step < 100 and contents_start == "1.0" and "contents" in selection_lower:
            contents_start = f"{line_start}+2l"

        selection = html_convert_sub_super(selection, line_start, line_end)
        if html_convert_tb(selection, line_start, line_end):
            continue

        # Skip h1 heading - dealt with earlier
        if "<h1>" in selection_lower:
            in_h1_heading = True
        if in_h1_heading:
            if "</h1>" in selection_lower:
                in_h1_heading = False
            continue

        classname = get_class(selection_lower)
        classadd = f" {classname}" if classname else ""
        classattr = f' class="{classname}"' if classname else ""
        # "/x" is replaced with "<pre>", then leave lines unchanged until "/x"-->"</pre>"
        if selection_lower.startswith("/x"):  # open
            maintext().replace(line_start, line_end, f"<pre{classattr}>")
            pre_flag = True
            markup_start = step
            continue
        if pre_flag:
            if selection_lower == "x/":  # close
                maintext().replace(line_start, line_end, "</pre>")
                pre_flag = False
            continue

        # Remove leading spaces now "pre" is dealt with.
        # n_spaces stores the number of spaces if needed later.
        maintext().delete(line_start, f"{line_start}+{n_spaces}c")

        # "/f" --> center all paragraphs until we get "f/"
        if selection_lower.startswith("/f"):  # open
            check_valid_open_markup()
            maintext().delete(line_start, line_end)
            front_flag = True
            front_classadd = classadd  # store for all subsequent paragraphs
            markup_start = step
            in_front_para = False
            continue
        if front_flag:
            if selection_lower == "f/":  # close
                if in_front_para:
                    maintext().insert(f"{line_start} -1l lineend", "</p>")
                maintext().delete(line_start, line_end)
                front_flag = False
            elif selection:
                if not in_front_para:  # start of paragraph
                    maintext().insert(line_start, f'<p class="center{front_classadd}">')
                    in_front_para = True
            elif in_front_para:  # blank line - end of paragraph
                maintext().insert(f"{line_start} -1l lineend", "</p>")
                in_front_para = False
            continue

        # "/p" --> poetry until we get "p/"
        # Don't process here if we're in chapter heading - allow the "/p"
        # to signal the end of chapter heading - code will loop round again
        if selection_lower.startswith("/p") and not in_chap_heading:  # open
            check_valid_open_markup()
            p_chapter_div_open = maybe_insert_chapter_div(line_start)
            poetry_flag = True
            markup_start = step
            in_stanza = False
            poetry_end = maintext().search(
                "^p/$", line_end, tk.END, regexp=True, nocase=True
            )
            if not poetry_end:
                raise SyntaxError(f"Line {step}: Unclosed poetry")
            poetry_indent = poetry_indentation(
                maintext().get(f"{line_start}+1l", poetry_end)
            )
            maintext().replace(
                line_start,
                line_end,
                f'<div class="poetry-container">\n  <div class="poetry{classadd}">',
            )
            next_step += 1
            reset_ibs_dict()
            continue
        if poetry_flag:
            if selection_lower == "p/":  # close
                maintext().replace(line_start, line_end, "  </div>\n</div>")
                if in_stanza:
                    maintext().insert(f"{line_start} -1l lineend", "\n    </div>")
                    next_step += 1
                next_step += 1
                next_step += maybe_close_chapter_div(p_chapter_div_open, next_step)
                poetry_flag = False
            elif selection:
                # Handle line numbers (at least 2 spaces plus digits at end of line)
                # Remove line number prior to handling per-line bold/ital/smcap
                # then add marked up line number afterwards.
                replacement = ""
                if linenum_match := re.search(r" {2,}(\d+) *$", selection):
                    linenum_len = len(linenum_match[0])
                    replacement = f'<span class="linenum">{linenum_match[1]}</span>'
                    maintext().delete(f"{line_end}-{linenum_len}c", line_end)
                do_per_line_markup(selection, line_start, line_end, ibs_dict)
                # Now safe to add indent markup and line number markup
                indent = n_spaces - poetry_indent
                maintext().insert(
                    line_start,
                    f'      <div class="verse indent{indent}">',
                )
                maintext().insert(line_end, replacement + "</div>")
                add_indent_to_css(indent)
                if not in_stanza:  # start of stanza
                    maintext().insert(line_start, '    <div class="stanza">\n')
                    next_step += 1
                    in_stanza = True
            elif in_stanza:  # blank line - end of stanza
                maintext().insert(f"{line_start}", "    </div>")
                in_stanza = False
            continue

        # "/l" --> list until we get "l/"
        if selection_lower.startswith("/l"):  # open
            check_valid_open_markup()
            l_chapter_div_open = maybe_insert_chapter_div(line_start)
            maintext().replace(
                line_start,
                line_end,
                f"<ul{classattr}>",
            )
            list_flag = True
            markup_start = step
            reset_ibs_dict()
            continue
        if list_flag:
            if selection_lower == "l/":  # close
                maintext().replace(line_start, line_end, "</ul>")
                list_flag = False
                next_step += maybe_close_chapter_div(l_chapter_div_open, next_step)
            elif selection:
                do_per_line_markup(selection, line_start, line_end, ibs_dict)
                # Now safe to add list markup
                maintext().insert(line_start, "  <li>")
                maintext().insert(line_end, "</li>")
            continue

        # "/#" --> enter new level of blockquote until we get "#/"
        # Don't process here if we're in chapter heading - allow the blockquote
        # to signal the end of chapter heading - code will loop round again
        if selection.startswith("/#") and not in_chap_heading:  # open
            blockquote_level += 1
            if blockquote_level == 1:
                bq_chapter_div_open = maybe_insert_chapter_div(line_start)
            maintext().replace(
                line_start,
                line_end,
                f"<blockquote{classattr}>",
            )
            markup_start = step
            continue
        if selection == "#/":  # close
            if blockquote_level > 0:
                if blockquote_level == 1:
                    next_step += maybe_close_chapter_div(bq_chapter_div_open, next_step)
                blockquote_level -= 1
                maintext().replace(
                    line_start,
                    line_end,
                    "</blockquote>",
                )
                if in_para:
                    maintext().insert(f"{line_start}-1l lineend", "</p>")
                    in_para = False
            else:
                raise SyntaxError(f"Line {step}: Unmatched close blockquote (#/)")
            continue

        # "/$" --> nowrap until we get "$/"
        if selection.startswith("/$"):  # open
            check_valid_open_markup()
            d_chapter_div_open = maybe_insert_chapter_div(line_start)
            dollar_nowrap_flag = True
            markup_start = step
            maintext().replace(
                line_start,
                line_end,
                f"<p{classattr}>",
            )
            reset_ibs_dict()
            continue
        if dollar_nowrap_flag and selection == "$/":  # close
            dollar_nowrap_flag = False
            next_step += maybe_close_chapter_div(d_chapter_div_open, next_step)
            maintext().replace(
                line_start,
                line_end,
                "</p>",
            )
            continue
        # "/*" --> nowrap until we get "*/"
        # Don't process here if we're in chapter heading - allow the "/*"
        # to signal the end of chapter heading - code will loop round again
        if selection.startswith("/*") and not in_chap_heading:  # open
            check_valid_open_markup()
            a_chapter_div_open = maybe_insert_chapter_div(line_start)
            asterisk_nowrap_flag = True
            markup_start = step
            maintext().replace(
                line_start,
                line_end,
                f"<p{classattr}>",
            )
            reset_ibs_dict()
            continue
        if asterisk_nowrap_flag and selection == "*/":  # close
            asterisk_nowrap_flag = False
            next_step += maybe_close_chapter_div(a_chapter_div_open, next_step)
            maintext().replace(
                line_start,
                line_end,
                "</p>",
            )
            continue
        # lines within "/$" or "/*" markup
        if dollar_nowrap_flag or asterisk_nowrap_flag:
            do_per_line_markup(selection, line_start, line_end, ibs_dict)
            # Preserve mid-line multiple spaces for "/$"
            if dollar_nowrap_flag:
                nbsp_sel = re.sub("  ", "&nbsp; ", selection.lstrip())
                maintext().replace(line_start, line_end, nbsp_sel)
            # Add 0.5em margin per space character
            if n_spaces > 0:
                maintext().insert(
                    line_start,
                    f'<span style="margin-left: {n_spaces * 0.5}em;">',
                )
                maintext().insert(line_end, "</span>")
            if next_lower not in ("$/", "*/"):
                maintext().insert(line_end, "<br>")
            maintext().insert(line_start, "  ")
            continue

        # "/i" --> index until we get "i/"
        if selection_lower.startswith("/i"):  # open
            check_valid_open_markup()
            i_chapter_div_open = maybe_insert_chapter_div(line_start)
            index_flag = True
            markup_start = step
            maintext().replace(
                line_start,
                line_end,
                f'<nav data-epub-type="index">\n<ul class="index{classadd}">',
            )
            next_step += 1
            reset_ibs_dict()
            index_blank_lines = 2  # Force first entry to be start of section
            continue
        if index_flag:
            if selection_lower == "i/":  # close
                index_flag = False
                next_step += maybe_close_chapter_div(i_chapter_div_open, next_step)
                maintext().replace(
                    line_start,
                    line_end,
                    "</ul>\n</nav>",
                )
                next_step += 1
                continue
            if selection == "":
                index_blank_lines += 1
                continue
            if index_blank_lines >= 2:  # Section start
                classname = "ifrst"
            elif index_blank_lines == 1:  # Top-level entry
                classname = "indx"
            else:
                classname = f"isub{int((n_spaces + 1) / 2)}"
            # Convert numbers to page links where the formatting guidelines have been followed:
            # 1. Number must be preceded by a comma (optionally close quote) then one or more spaces
            # 2. Number must be no more than 3 digits (to avoid converting dates, like 1910)
            # 3. Page range may be specified by hyphen/ndash and second number following the first
            # 4. Number or range may be marked up italic or bold, e.g. <b>123</b> or <i>123-124</i>
            linked_selection = re.sub(
                r'(,["\'”’]?) +((<[ib]>)?\b(\d{1,3})([-–]\d{1,3})?\b(</[ib]>)?)',
                rf'\1 <a href="#{PAGE_ID_PREFIX}\4">\2</a>',
                selection,
            )
            maintext().replace(
                line_start,
                line_end,
                f'  <li class="{classname}">{linked_selection.strip()}</li>',
            )
            index_blank_lines = 0
            continue

        # "/c" --> center until we get "c/"
        if selection_lower.startswith("/c") and not in_chap_heading:  # open
            check_valid_open_markup()
            c_chapter_div_open = maybe_insert_chapter_div(line_start)
            center_nowrap_flag = True
            markup_start = step
            maintext().replace(
                line_start,
                line_end,
                f'<p class="center{classadd}">',
            )
            reset_ibs_dict()
            continue
        if center_nowrap_flag:
            if selection_lower == "c/":  # close
                center_nowrap_flag = False
                next_step += maybe_close_chapter_div(c_chapter_div_open, next_step)
                maintext().replace(
                    line_start,
                    line_end,
                    "</p>",
                )
            else:  # lines within "/c" markup
                do_per_line_markup(selection, line_start, line_end, ibs_dict)
                maintext().insert(line_start, "  ")  # Indent line to prettify
                if next_lower != "c/":
                    maintext().insert(line_end, "<br>")
            continue

        # "/r" --> right-align block until we get "r/"
        if selection_lower.startswith("/r") and not in_chap_heading:  # open
            check_valid_open_markup()
            r_chapter_div_open = maybe_insert_chapter_div(line_start)
            right_nowrap_flag = True
            markup_start = step
            maintext().replace(
                line_start,
                line_end,
                f'<p class="right{classadd}">',
            )
            reset_ibs_dict()
            # Begin list of line lengths in order to add right-margin indents later
            right_line_lengths = []
            right_block_line_num = maintext().rowcol(line_start).row
            continue
        if right_nowrap_flag:
            if selection_lower == "r/":  # close
                right_nowrap_flag = False
                next_step += maybe_close_chapter_div(r_chapter_div_open, next_step)
                maintext().replace(
                    line_start,
                    line_end,
                    "</p>",
                )
                # Add the right-margin indents calculated from line lengths
                # Attempt to preserve shape of right margin (0.5em per character)
                max_len = max(right_line_lengths)
                for line_idx, line_len in enumerate(right_line_lengths):
                    right_block_line_num += 1
                    right_pad = max_len - line_len
                    if line_len > 0 and right_pad > 0:
                        maintext().insert(
                            f"{right_block_line_num}.0",
                            f'<span style="margin-right: {right_pad * 0.5}em;">',
                        )
                        maintext().insert(f"{right_block_line_num}.end", "</span>")
                    if line_len > 0:
                        maintext().insert(f"{right_block_line_num}.0", "  ")
                    if line_idx < len(right_line_lengths) - 1:
                        maintext().insert(f"{right_block_line_num}.end", "<br>")
            else:  # lines within "/r" markup
                # Store line length for later right-margin calculations
                # Convert entities back to single character to get length correct
                # Also sup/sub HTML markup don't count towards length
                len_str = re.sub("&[a-z]+?;", "X", selection)
                len_str = re.sub("</?su[pb]>", "", len_str)
                right_line_lengths.append(len(len_str))
                do_per_line_markup(selection, line_start, line_end, ibs_dict)
            continue

        # In chapter heading - store lines in heading until we get 2 blank lines
        # (if HTML_MULTILINE_CHAPTER_HEADINGS is True) or 1 blank line if it's False
        if in_chap_heading:
            if selection and not selection_lower.startswith(
                ("/#", "/p", "/*", "/c", "/r", "[footnote")
            ):
                chap_line = selection.strip()
                maintext().replace(line_start, line_end, f"    {chap_line}")
                chap_heading += (" " if chap_heading else "") + chap_line
                chap_head_blanks = 0
            elif chap_head_blanks == 0 and preferences.get(
                PrefKey.HTML_MULTILINE_CHAPTER_HEADINGS
            ):
                # First blank line, maybe of a two part heading, e.g. "Chapter 1|<blank line>|The Start"
                maintext().insert(line_start, "    <br>")
                chap_head_blanks += 1
            else:
                # Three cases drop through to here and imply "end of heading":
                #   First blank line of single line heading
                #   Second blank line of multiline heading
                #   Start of blockquote, after blank line of multiline heading
                #   Start of poetry, after blank line of multiline heading
                #   Start of footnote, after blank line of multiline heading
                # First blank line may have had "<br>" inserted in elif above.
                # Remove that and add </h2> at end of chapter heading.
                if preferences.get(PrefKey.HTML_MULTILINE_CHAPTER_HEADINGS):
                    maintext().replace(
                        f"{line_start}-1l linestart",
                        f"{line_start}-1l lineend",
                        "  </h2>\n",
                    )
                    # Want to re-process the blank line - could be before section heading
                    # Decrement next_step, to cancel out increment below
                    next_step -= 1
                else:
                    maintext().insert(line_start, "  </h2>\n")
                # If stopping due to blockquote/poetry/footnote/etc, don't advance through file
                # Need to loop round again so the found markup is processed
                if not selection_lower.startswith(
                    ("/#", "/p", "/*", "/c", "/r", "[footnote")
                ):
                    next_step += 1
                # Don't want footnote anchors in auto ToC
                chap_heading = re.sub(r"\[.{1,5}\]", "", chap_heading)
                auto_toc += "\n".join(
                    [
                        '  <li class="autoflex-entry">',
                        '    <!--<span class="toc-num">##</span>-->',
                        f'    <a class="toc-title" href="#{sec_chap_id}">{chap_heading}</a>',
                        '    <!--<span class="toc-page">NN</span>-->',
                        "  </li>",
                        "",
                    ]
                )

                in_chap_heading = False
            continue

        if selection:
            if not in_para:  # start of paragraph
                maintext().insert(line_start, "<p>")
                in_para = True
        elif in_para:  # blank line - end of paragraph
            maintext().insert(f"{line_start} -1l lineend", "</p>")
            in_para = False
        else:
            # blank line - not in paragraph, so might be section or chapter heading
            sec_chap_check = maintext().get(
                f"{line_start}-3l", f"{line_start}+1l lineend"
            )
            is_chap = bool(re.match(r"\n\n\n\n[^\n]", sec_chap_check))
            is_sec = False
            if not is_chap and preferences.get(PrefKey.HTML_SECTION_HEADINGS):
                sec_chap_check = maintext().get(
                    f"{line_start}-1l", f"{line_start}+1l lineend"
                )
                single_line_check = (
                    maintext()
                    .get(f"{line_start}+2l", f"{line_start}+2l lineend")
                    .strip()
                    == ""
                )
                is_sec = single_line_check and bool(
                    re.match(r"\n\n[^\n]", sec_chap_check)
                )
            if is_chap or is_sec:
                # Look ahead to see what's coming next
                # Don't want to treat h1, centered, poetry, etc as a heading
                # even if it has 2/4 blank lines before it.
                sec_chap_check = sec_chap_check.lstrip("\n")
                if re.match(
                    r"<h1>|\[Illustration|\[Sidenote|\[Footnote|/[$*#cfilprx]|[$*#cfilprx]/|]",
                    sec_chap_check,
                    flags=re.IGNORECASE,
                ):
                    continue
                sec_chap_id = make_anchor_id(
                    maintext().get(f"{line_start}+1l", f"{line_start}+1l lineend")
                )
                if is_chap:
                    maintext().insert(
                        f"{line_start}+1l linestart",
                        f'  <h2 class="nobreak" id="{sec_chap_id}">\n',
                    )
                    next_step += 1
                    in_chap_heading = True
                    chap_start = step
                    chap_head_blanks = 0
                    chap_heading = ""
                elif is_sec:
                    maintext().insert(
                        f"{line_start}+1l lineend",
                        "\n</h3>",
                    )
                    maintext().insert(
                        f"{line_start}+1l linestart",
                        f'<h3 id="{sec_chap_id}">\n  ',
                    )
                    next_step += 3

    # End of line-at-a-time loop

    # May hit end of file without a final blank line
    if in_para:
        maintext().insert(tk.END, "</p>")

    if pre_flag:
        raise SyntaxError(
            f"Line {markup_start}: Pre-formatted (/x) markup not closed by end of file"
        )
    if front_flag:
        raise SyntaxError(
            f"Line {markup_start}: Frontmatter (/f) markup not closed by end of file"
        )
    if poetry_flag:
        raise SyntaxError(
            f"Line {markup_start}: Poetry (/p) markup not closed by end of file"
        )
    if list_flag:
        raise SyntaxError(
            f"Line {markup_start}: List (/l) markup not closed by end of file"
        )
    if dollar_nowrap_flag:
        raise SyntaxError(
            f"Line {markup_start}: No rewrap (/$) markup not closed by end of file"
        )
    if asterisk_nowrap_flag:
        raise SyntaxError(
            f"Line {markup_start}: No rewrap (/*) markup not closed by end of file"
        )
    if index_flag:
        raise SyntaxError(
            f"Line {markup_start}: Index (/i) markup not closed by end of file"
        )
    if blockquote_level > 0:
        raise SyntaxError(
            f"Line {markup_start}: Blockquote (/#) not closed by end of file"
        )
    if in_chap_heading:
        raise SyntaxError(
            f"Line {chap_start}: Chapter heading does not have two blank lines before end of file"
        )

    # Add autogenerated ToC without trailing unnecessary <br>
    if auto_toc:
        auto_toc = re.sub(r"<br>\n$", "\n", auto_toc)
        maintext().insert(
            contents_start,
            "\n".join(
                [
                    "",
                    "<!-- Autogenerated TOC. Modify or delete as required. -->",
                    '<nav data-epub-type="toc">',
                    '<div class="autoflex-width">',
                    '<ul class="autoflex-list">',
                    "  <!-- Header row -->",
                    '  <!--<li class="autoflex-entry toc-head">',
                    '    <span class="toc-num">Chap.</span>',
                    '    <span class="toc-title">Title</span>',
                    '    <span class="toc-page">Page</span>',
                    "  </li>-->",
                    f"{auto_toc}</ul>",  # auto_toc has trailing newline already
                    "</div>",
                    "</nav>",
                    "<!-- End Autogenerated TOC. -->",
                    "",
                ]
            ),
        )

    insert_header_footer()
    flush_css_indents()


def do_per_line_markup(
    selection: str,
    line_start: str,
    line_end: str,
    ibs_flags: dict[str, bool],
) -> None:
    """Add <i>, <b>, <sc> markup to this line if needed.

    Some constructions, e.g. poetry, use divs/spans for each line, which
    means that italic, bold or smcap cannot span line breaks, even if
    it was marked up that way at DP. Therefore need to stop/restart these
    inline markups on every line.

    Args:
        selection: Text of the line currently being worked on.
        line_start: Index of start of line.
        line_end: Index of end of line.
        ibs_flags: Global dictionary of flags keeping track of which markups are active.

    """
    if not selection:
        return
    for ch, is_open in ibs_flags.items():
        # Add open at start if already in markup when we got to this line
        if is_open:
            maintext().insert(line_start, f"<{ch}>")
        # Check status at end of line
        open_idx = selection.rfind(f"<{ch}>")
        close_idx = selection.rfind(f"</{ch}>")
        if open_idx > close_idx:
            is_open = True  # Markup was left open
        if close_idx > open_idx:
            is_open = False  # Markup was left closed
        # Add close at end of line if markup was left open
        if is_open:
            maintext().insert(line_end, f"</{ch}>")
        ibs_flags[ch] = is_open  # Store potentially-updated openness


def end_of_css() -> str:
    """Find </style>, marking end of css.

    Returns:
        Index of beginning of line containing </style>

    """
    style_end = maintext().search("</style>", "1.0", regexp=False)
    if not style_end:
        raise SyntaxError("No '</style>' line found in default HTML header")
    return maintext().index(f"{style_end} linestart")


def add_indent_to_css(indent: int) -> None:
    """Add CSS for indent to CSS."""
    css_indents.add(indent)


def flush_css_indents() -> None:
    """Output saved indents to CSS section of file."""
    if not css_indents:
        return

    css_strings: list[str] = ["\n/* Poetry indents */\n"]
    # Default verse with no extra spaces has 3em padding, and -3em text-indent to
    # give hanging indent in case of a continuation line.
    # Every two spaces causes +1em indent, but continuation lines need to align at 3em,
    # so, add the half the space indent to -3em to set the em text-indent for each line
    # For example, if 4 space indent, use 4 * 0.5 - 3 = -1em text-indent, i.e.
    #    .poetry .indent4 {text-indent: -1em;}
    css_strings.extend(
        f".poetry .indent{indent} {{text-indent: {indent * 0.5 - 3}em;}}\n"
        for indent in sorted(css_indents)
    )
    css_strings.append("\n")
    maintext().insert(end_of_css(), "".join(css_strings))


def poetry_indentation(poem: str) -> int:
    """Return how much whole poem is already indented by."""
    min_indent = 1000
    for line in poem.splitlines():
        if strip_line := line.lstrip():
            min_indent = min(min_indent, len(line) - len(strip_line))
            if min_indent == 0:
                break
    return min_indent


def html_convert_sub_super(selection: str, line_start: str, line_end: str) -> str:
    """Convert all sub/superscripts in given line & return
    the modified line for later processing.

    Supports `_{subscript}`, `^{superscript}`, and `^x` (single char superscript).

    Args:
        selection: The text of one line.
        line_start: Index of start of line.
        line_end: Index of end of line.

    Returns:
        The modified text of the line.

    """
    selection, nsubs = re.subn(r"_\{(.+?)\}", r"<sub>\1</sub>", selection)
    selection, nsups1 = re.subn(r"\^{(.+?)\}", r"<sup>\1</sup>", selection)
    selection, nsups2 = re.subn(r"\^(.)", r"<sup>\1</sup>", selection)
    if nsubs or nsups1 or nsups2:
        maintext().replace(line_start, line_end, selection)
    return selection


def html_convert_tb(selection: str, line_start: str, line_end: str) -> int:
    """Convert asterisk or <tb> thoughtbreak markup to <hr>.

    Args:
        selection: The text of one line.
        line_start: Index of start of line.
        line_end: Index of end of line.

    Returns:
        True if line was a thoughtbreak.

    """
    selection, nsubs = re.subn(r"^(       \*){5}$", '<hr class="tb">', selection)
    if nsubs:
        maintext().replace(line_start, line_end, selection)
    else:
        selection, nsubs = re.subn("<tb>", '<hr class="tb">', selection)
        if nsubs:
            maintext().replace(line_start, line_end, selection)
    return nsubs


def insert_header_footer() -> None:
    """Insert the default and/or user HTML header, and the footer.

    User's header can either be a complete header, or just some CSS
    to be inserted at the end of the default CSS.
    """
    # Temporarily set the gravity on page markers at the start
    # of the file to RIGHT to ensure the header gets added above them.
    # Need to create list of marks first before changing any gravities,
    # because if pages 1 & 2 are both at the start, then changing the
    # gravity of page 1 to RIGHT means that page 2 is no longer the
    # "next" mark after page 1 (because page 1 is to the right of page 2).
    # Then page 2 would be skipped and remain with LEFT gravity.
    page_mark_list = []
    page_mark = "1.0"
    while page_mark := maintext().page_mark_next(page_mark):
        if maintext().compare(page_mark, ">", "1.0"):
            break
        page_mark_list.append(page_mark)
    for page_mark in page_mark_list:
        maintext().mark_gravity(page_mark, tk.RIGHT)

    # Get user's header file if there is one
    user_path = Path(preferences.prefsdir, HTML_HEADER_NAME)
    if not is_test() and user_path.is_file():
        user_header = replace_header_keywords(
            user_path.read_text(encoding="utf-8")
        ).rstrip()
    else:
        user_header = ""
    # If user has provided complete header, insert at start instead of default
    if user_header.startswith("<!DOCTYPE"):
        maintext().insert("1.0", f"{user_header}\n")
    else:
        # Insert default header at start
        default_path = DEFAULT_HTML_DIR.joinpath(HTML_HEADER_NAME)
        default_header = replace_header_keywords(
            default_path.read_text(encoding="utf-8")
        )
        maintext().insert("1.0", f"{default_header}\n")
        # Insert user header if there is one, just before closing "</style>"
        if user_header:
            begin_marker = "/* BEGIN User Header */"
            end_marker = "/* END User Header */"
            maintext().insert(
                end_of_css(), f"{begin_marker}\n{user_header}\n{end_marker}\n\n"
            )
    # Append CSS for transcriber note
    add_css_file("transcriber_note.css")
    # Insert footer
    maintext().insert(tk.END, "\n</body>\n</html>\n")
    # Restore mark gravity if changed above
    for page_mark in page_mark_list:
        maintext().mark_gravity(page_mark, tk.LEFT)


def allow_default_css() -> bool:
    """Allow GG2-supplied css only if there's no full replacement of header."""
    user_path = Path(preferences.prefsdir, HTML_HEADER_NAME)
    user_header = (
        user_path.read_text(encoding="utf-8")
        if not is_test() and user_path.is_file()
        else ""
    )
    return not user_header.startswith("<!DOCTYPE")


def get_css_filenames() -> list[str]:
    """Return list of available css files for the CSS submenu."""
    user_css_dir = Path(preferences.prefsdir, "css")
    user_css_files = {f.name for f in user_css_dir.glob("*.css")}
    if allow_default_css():
        default_css_files = {
            f.name for f in DEFAULT_HTML_DIR.iterdir() if f.name.endswith(".css")
        }
    else:
        default_css_files = set()
    return sorted(user_css_files | default_css_files)


def add_css_file(filename: str) -> None:
    """Add specified .css file to the end of the HTML style section."""
    user_css_filepath = Path(preferences.prefsdir, "css", filename)
    default_css_filepath = (
        DEFAULT_HTML_DIR.joinpath(filename) if allow_default_css() else None
    )
    css_filepath = (
        user_css_filepath
        if os.path.isfile(user_css_filepath) and not is_test()
        else default_css_filepath
    )
    if css_filepath is None:
        return
    try:
        css_text = "\n" + css_filepath.read_text(encoding="utf-8").rstrip() + "\n"
    except (OSError, UnicodeDecodeError) as exc:
        logger.error(f"Unable to read {css_filepath}\n{exc}")
        return
    try:
        insert_pos = end_of_css()
    except SyntaxError:
        logger.error("No </style> line found in the current file.")
        return
    begin_marker = f"/* BEGIN {filename} */"
    end_marker = f"/* END {filename} */"
    begin_pos = maintext().search(begin_marker, "1.0", stopindex=insert_pos)
    end_pos = maintext().search(end_marker, "1.0", stopindex=insert_pos)
    if begin_pos and end_pos:
        if not messagebox.askyesno(
            title="Replace existing CSS?",
            message=f"This will replace existing CSS imported from {filename}\n",
            detail="Are you sure you want to continue?",
            default=messagebox.NO,
            icon=messagebox.WARNING,
        ):
            return
        end_pos += "+1l linestart"
        maintext().undo_block_begin()
        maintext().replace(
            begin_pos, end_pos, f"{begin_marker}{css_text}{end_marker}\n"
        )
        return
    if begin_pos or end_pos:
        logger.error(f"END or BEGIN marker for {filename} not found")
        return
    maintext().undo_block_begin()
    maintext().insert(insert_pos, f"{begin_marker}{css_text}{end_marker}\n\n")


def replace_header_keywords(header: str) -> str:
    """Replace TITLE and BOOKLANG in the given header to
    their values.

    Args:
        header: Header potentially containing keywords.

    Returns:
        Header with keywords replaced.

    """
    assert HTMLGeneratorDialog.book_title is not None
    header = header.replace("TITLE", HTMLGeneratorDialog.book_title.get())
    header = header.replace("BOOKLANG", maintext().get_language_list()[0])
    return header


def make_anchor_id(string: str) -> str:
    """Make a valid unique HTML id from string which may contain HTML markup,
    accented characters, punctuation, etc.

    Args:
        string: String to be converted to HTML id.

    Returns:
        Valid HTML id.

    """
    # Remove any accents
    string = DiacriticRemover.remove_diacritics(string)
    # Clean up dashes and HTML entities
    string = re.sub(r"\p{Dash_Punctuation}+", "-", string)
    string = re.sub("&[a-z]+;", "_", string)
    # Remove super/subscripted text as well as other HTML markup
    string = re.sub("<su[bp]>.+?</subp>", "", string)
    string = re.sub(r"</?[\p{Letter}\p{Number}]+?>", "", string)
    # Treat newlines as spaces
    string = string.replace("\n", " ")
    # Remove anything else undesirable
    string = re.sub(r"[^-_\p{Letter}\p{Number}\p{Separator}]", "", string)
    # Replace spaces, etc. with _
    string = re.sub(r"\p{Separator}+", "_", string)
    # Replace multiple underscores with single
    string = re.sub(r"__+", "_", string)
    # IDs must be unique, so append counter if already exists
    counter = 1
    uniq_string = string
    while maintext().search(f'id="{uniq_string}"', "1.0", tk.END):
        uniq_string = f"{string}_{counter}"
        counter += 1
    return uniq_string


def get_title() -> str:
    """Determine the book title from the text, if possible.

    Returns:
        Best guess at book title.

    """
    complete_title = ""
    in_title = False
    in_blockquote = False
    # Only search first 500 lines of book
    for step in range(1, 500):
        if maintext().compare(f"{step}.0", ">=", tk.END):
            break
        selection = maintext().get(f"{step}.0", f"{step}.end")
        # Skip blockquotes
        if selection.startswith("#/"):
            in_blockquote = False
            continue
        if in_blockquote:
            continue
        if selection.startswith("/#"):
            in_blockquote = True
            continue
        # Check if title complete (blank line or end of frontmatter markup)
        if in_title and (
            not selection or re.match("f/", selection, flags=re.IGNORECASE)
        ):
            break
        # Skip blank lines, illos or block markup
        if not selection or re.match(H1_SKIP_REGEX, selection, flags=re.IGNORECASE):
            continue
        # Strip inline markup, replace whitespace with single spaces & trim trailing spaces
        selection = re.sub(r"<.+?>", "", selection)
        selection = " ".join(selection.split())
        complete_title = f"{complete_title}{selection} "
        in_title = True

    # If no lowercase letters, title is ALL CAPS, so make all but first char lowercase
    # (may not be correct, but best we can do).
    if not re.search(r"\p{Lowercase_Letter}", complete_title):
        complete_title = complete_title.capitalize()
    # Also convert double hyphens to emdashes, since that happens in HTML conversion, not yet
    complete_title = complete_title.replace("--", "—")
    # Don't want trailing space, comma or period
    return complete_title.rstrip(" ,.")


def adjust_pagemark_postions() -> None:
    """Move page marks to start of next line if at end of non-empty line.

    In particular, we don't want want page mark at the end of a paragraph,
    and hence getting trapped before closing `</p>` markup.
    """

    def mark_list_at_index(mark: str, index: str) -> list[str]:
        """Return a list of the page marks after given mark that are at the given index."""
        mark_list: list[str] = []
        while mark := maintext().page_mark_next(mark):
            if maintext().compare(mark, ">", index):
                break
            mark_list.append(mark)
        return mark_list

    mark = "1.0"
    while mark := maintext().page_mark_next(mark):
        eol = maintext().compare(mark, "==", f"{mark} lineend")
        nonempty = maintext().get(f"{mark} linestart", f"{mark} lineend")
        if eol and nonempty:
            move_mark_list = mark_list_at_index(mark, mark)
            move_mark_list.insert(0, mark)
            next_linestart = maintext().index(f"{mark}+1l linestart")
            # Need to change gravity of this mark and all marks at
            # start of next line, to preserve mark order
            next_mark_list = mark_list_at_index(mark, next_linestart)
            for next_line_mark in next_mark_list:
                maintext().mark_gravity(next_line_mark, tk.RIGHT)
            for move_mark in reversed(move_mark_list):
                maintext().mark_set(move_mark, next_linestart)
            # Restore gravities
            for next_line_mark in next_mark_list:
                maintext().mark_gravity(next_line_mark, tk.LEFT)
            mark = move_mark_list[-1]


def html_convert_page_anchors() -> None:
    """Add page anchors, comments, etc., at page marks depending on dialog settings."""
    page_details = the_file().page_details
    the_file().update_page_marks(page_details)

    # We want page labels sorted by png even if their order in the file is wrong
    # Work in reverse so inserted text doesn't affect later indexes
    page_detail_buffer: list[PageDetail] = []
    last_mark_index = maintext().index("end")

    def lbl_to_pgnum(label: str) -> str:
        """Convert page label to page number by removing prefix."""
        return label.removeprefix(PAGE_LABEL_PREFIX)

    def safe_index(pnum_index: str) -> str:
        """Given an index where a pagenum span is to be inserted,
        move it if necessary, so it won't occur mid-word.

        Args:
            pnum_index: Index where pagenum may be inserted.

        Returns:
            Safe index, which is after pnum_index by as far is necessary
            to avoid mid-word page spans.

        """
        pnum_rowcol = IndexRowCol(pnum_index)
        if pnum_rowcol.col > 0:  # Not at beginning of line
            # Check from previous char to end of line - may be a space before the index point
            check_str = maintext().get(f"{pnum_index} -1c", f"{pnum_index} lineend")
            if len(check_str) > 1:  # Not at end of line
                # Truncate from first space or HTML markup opening
                move = len(re.sub(r"[\s<].*", "", check_str)) - 1
                if move > 0:
                    pnum_index = maintext().index(f"{pnum_index}+{move}c")
        else:  # At beginning of line - check it's in suitable place if within index or h2 markup
            # Skip blank lines and get potential index line
            skip = pnum_index
            line = ""
            while maintext().compare(f"{skip} lineend", "<", tk.END):
                line = maintext().get(skip, f"{skip} lineend")
                if not re.fullmatch(r"\s*", line):
                    break
                skip = maintext().index(f"{skip} +1l")

            if re.match(" *<li[> ]", line):
                col = line.index(">")
                pnum_rowcol = IndexRowCol(skip)
                if col >= 0:
                    pnum_rowcol.col = col + 1
                    pnum_index = pnum_rowcol.index()
            elif re.match(" *</h2>", line):
                # This line is closing /h2, put pagenum on the line below
                pnum_index = maintext().index(f"{skip} +1l linestart")
        return pnum_index

    def outside_paragraph(index: str) -> bool:
        """Return True if given index is not within `<p>` markup, and
        also not within poetry (best guess).
        """
        prev_pl_markup = maintext().find_match(
            r"(<(p|li)[> ]|</(p|li)>)",
            IndexRange(index, "1.0"),
            regexp=True,
            backwards=True,
        )
        needs_p_markup = bool(
            prev_pl_markup is None
            or re.fullmatch(r"</(p|li)>", maintext().get_match_text(prev_pl_markup))
        )
        # If not in above markup, check if it's inside poetry.
        if needs_p_markup:
            prev_2 = maintext().get(f"{index}-2l", index)
            if re.search('<div class="(poetry|stanza|verse)', prev_2):
                needs_p_markup = False
        return needs_p_markup

    def flush_page_detail_buffer() -> None:
        """Output contents of buffer in pgnum span."""
        pagenum_span = ""
        for idx, pd in enumerate(reversed(page_detail_buffer)):
            pgnum = lbl_to_pgnum(pd["label"])
            # Only last page number should actually be output if several at same location
            pstring = (
                pgnum
                if show_page_numbers and idx >= len(page_detail_buffer) - 1
                else ""
            )
            pagenum_span += f'<span class="pagenum" id="{PAGE_ID_PREFIX}{pgnum}" role="doc-pagebreak">{pstring}</span>'
        insert_index = safe_index(page_detail_buffer[0]["index"])
        if outside_paragraph(insert_index):
            pagenum_span = f"\n<p>{pagenum_span}</p>\n"
        maintext().insert(insert_index, pagenum_span)

    show_page_numbers = preferences.get(PrefKey.HTML_SHOW_PAGE_NUMBERS)
    for _, page_detail in sorted(page_details.items(), reverse=True):
        label = lbl_to_pgnum(page_detail["label"])
        if not label:
            continue
        # Check if this page mark is effectively at different place to last,
        # i.e. if there are non-space characters between them.
        # If it's a new location for page marks - flush the buffer, writing
        # a pagenum span for each page break if multiple coincident breaks,
        # only outputting the page number of the last one.
        text_between = maintext().get(page_detail["index"], last_mark_index)
        last_mark_index = page_detail["index"]
        if page_detail_buffer and re.search(r"\S", text_between):
            flush_page_detail_buffer()
            page_detail_buffer = []
        page_detail_buffer.append(page_detail)
    if page_detail_buffer:
        flush_page_detail_buffer()


def html_convert_sidenotes() -> None:
    """Convert sidenote markup to HTML divs.

    If multi-paragraph, retain the `<p>` markup, otherwise discard.
    """
    sidenote_end = "1.0"
    while sidenote_start := maintext().search("<p>[Sidenote: ", sidenote_end, tk.END):
        sidenote_end = maintext().search("]</p>", sidenote_start, tk.END)
        if not sidenote_end:
            raise SyntaxError(
                f"Unclosed sidenote:\n{maintext().get(f'{sidenote_start}+3c', f'{sidenote_start} lineend')}"
            )
        sidenote_text = maintext().get(sidenote_start, sidenote_end)
        p_open = p_close = ""
        if "\n\n" in sidenote_text:
            p_open = "<p>"
            p_close = "</p>"
        # Replace end first, so it isn't affected by replacement of start
        maintext().replace(sidenote_end, f"{sidenote_end}+5c", f"{p_close}</div>")
        maintext().replace(
            sidenote_start, f"{sidenote_start}+14c", f'<div class="sidenote">{p_open}'
        )


def html_convert_footnotes() -> None:
    """Convert `[Footnote` markup to HTML.

    For each footnote, search backward to find another identically numbered one.
    Then between those two, search for suitable anchors. Link from all anchors
    to the footnote, and from the footnote to the first anchor.
    """
    fn_end = "1.0"
    fn_number = 0
    # Find start of each footnote
    while fn_start := maintext().search(
        r"<p>\[Footnote .+?:", fn_end, tk.END, regexp=True
    ):
        # Find start of next footnote - don't want to search beyond that point
        # (cf footnotes.py:run_check)
        # Not doing full nested search because footnote may have solitary"["
        line_below = maintext().rowcol(f"{fn_start}+1l linestart")
        if search_end_match := maintext().find_match(
            r"<p>\[Footnote .+?:",
            IndexRange(line_below, maintext().end()),
            regexp=True,
            nocase=True,
        ):
            search_end_index = search_end_match.rowcol.index()
        else:
            search_end_index = tk.END
        # Find end of footnote
        this_start = fn_start
        while True:
            fn_end = maintext().search(
                r"]</p>$", this_start, search_end_index, regexp=True
            )
            if not fn_end:
                raise SyntaxError(
                    f"Unable to find footnote end:\n{maintext().get(f'{fn_start}+3c', f'{fn_start} lineend')}"
                )
            # Ignore embedded single line illustration
            if not re.fullmatch(
                r"<p>\[(Illustration|Sidenote)[^]]*]</p>",
                maintext().get(f"{fn_end} linestart", f"{fn_end} lineend"),
            ):
                break
            this_start = maintext().index(f"{fn_end}+1l linestart")
        # Extract label for footnote
        fn_label_end = maintext().search(":", fn_start, fn_end)
        fn_label = maintext().get(f"{fn_start}+13c", fn_label_end)
        fn_number += 1
        fn_id = f"Footnote_{fn_label}_{fn_number}"
        an_id = f"FNanchor_{fn_label}_{fn_number}"
        # Tidy up trailing close & reopen paragraph at end of footnote
        # which can be left if footnote ends with right/center markup
        if maintext().get(f"{fn_end}-8c", fn_end) == "</p>\n<p>":
            fn_cutoff = maintext().index(f"{fn_end}-8c")
        else:
            fn_cutoff = fn_end
        # Add markup for footnote
        maintext().replace(fn_cutoff, f"{fn_end} lineend", "</p></aside>")
        code_prior_to_fn_label = 'class="label" role="doc-backlink"'
        maintext().replace(
            fn_start,
            f"{fn_label_end}+1c",
            f'<aside class="footnote" id="{fn_id}" role="doc-footnote" data-epub-type="footnote"><p><a href="#{an_id}" {code_prior_to_fn_label}>[{fn_label}]</a>',
        )

        # Search backwards for another footnote with the same label (or start of file)
        an_search_start = maintext().search(
            f"{code_prior_to_fn_label}>[{fn_label}]</a>",
            fn_start,
            "1.0",
            backwards=True,
        )
        if an_search_start:
            an_search_start += (
                "+1l"  # Don't want to mistake label of this footnote for an anchor
            )
        else:
            an_search_start = "1.0"
        # For all matching anchors in that range, add HTML markup to anchor, with id on the first only
        id_markup = f'id="{an_id}" '
        while an_start := maintext().search(f"[{fn_label}]", an_search_start, fn_start):
            an_end = f"{an_start}+{len(fn_label) + 2}c"
            open_markup = f'<a {id_markup}href="#{fn_id}" class="fnanchor" role="doc-noteref" data-epub-type="noteref">'
            end_markup = "</a>"
            check_text = maintext().get(f"{an_start}-1c", f"{an_end}+1c")
            # Use Word Joiners to join to prev/next char if not space
            if not check_text[0].isspace():
                open_markup = f"{WORD_JOINER}{open_markup}"
            if not check_text[-1].isspace():
                end_markup = f"{end_markup}{WORD_JOINER}"
            maintext().insert(an_end, end_markup)
            maintext().insert(an_start, open_markup)
            id_markup = ""
            an_search_start = maintext().index(f"{an_start}+{len(open_markup) + 4}c")
    # Append footnote css if necessary
    if fn_number:
        add_css_file("footnotes.css")


def html_convert_footnote_landing_zones() -> None:
    """Add HTML markup around Landing Zones beginning with "FOOTNOTES".

    Also adjust footnote markup for footnotes within landing zones.
    Apple Books, for example, removes footnote text from file under some circumstances.
    """
    lz_end = "1.0"
    fnhead_regex = "(<p>| *<h[23].*>\n +)FOOTNOTES:(</p>|\n *</h[23])"
    while lz_start := maintext().search(fnhead_regex, lz_end, tk.END, regexp=True):
        # Find next LZ (or end of file) to help find the end of this LZ
        lz_next = maintext().search(
            fnhead_regex, f"{lz_start}+17c", tk.END, regexp=True
        )
        if not lz_next:
            lz_next = tk.END
        # Find last footnote in this LZ by searching backwards from next LZ
        lz_end = maintext().search(
            '<aside class="footnote', lz_next, lz_start, backwards=True
        )
        if lz_end:
            lz_end = maintext().search(
                "</aside>", lz_end, lz_next
            )  # End of last footnote
        else:
            # No FN in LZ
            lz_end = f"{lz_start}"
        lz_end += "+1l lineend"  # Allow for lines added below
        maintext().insert(lz_end, "\n</section>")
        # FOOTNOTES heading may be marked with p or h2/h3 markup
        # <p>FOOTNOTES:</p> ==> <section class="footnotes"><h3>FOOTNOTES:</h3>
        if maintext().get(lz_start, f"{lz_start}+2c") == "<p":
            maintext().replace(f"{lz_start}+15c", f"{lz_start}+16c", "h3")
            maintext().replace(f"{lz_start}+1c", f"{lz_start}+2c", "h3")

        maintext().insert(lz_start, '<section class="footnotes" role="doc-endnotes">\n')
        # Footnotes within landing zone - use `<div>` element instead of `<aside>`
        fn_start = lz_start
        while fn_start := maintext().search(
            '<aside class="footnote', f"{fn_start}+1l", lz_end, regexp=True
        ):
            line = maintext().get(fn_start, f"{fn_start} lineend")
            line = line.replace("<aside", "<div")
            maintext().replace(fn_start, f"{fn_start} lineend", line)
        # Now change closing `</aside` to `</div`
        fn_start = lz_start
        while fn_start := maintext().search(
            "</aside", f"{fn_start}+1l", lz_end, regexp=True
        ):
            line = maintext().get(fn_start, f"{fn_start} lineend")
            line = line.replace("</aside", "</div")
            maintext().replace(fn_start, f"{fn_start} lineend", line)


def html_add_chapter_divs() -> None:
    """Add chapter divs where there are h2 headings, attempting to
    enclose pagenum spans where appropriate.
    """
    h2_end = "1.0"
    while h2_start := maintext().search("  <h2", h2_end, tk.END):
        h2_end = f"{maintext().search('</h2>', h2_start, tk.END)} lineend"
        prev_page_break = maintext().search(
            '<span class="pagenum"', h2_start, "1.0", backwards=True
        )
        extra_nl = ""
        if prev_page_break:
            check_text = maintext().get(f"{prev_page_break} linestart", h2_start)
            check_text = re.sub(r'<span class="pagenum".+?</span>', "", check_text)
            check_text = re.sub(r"</?p>", "", check_text)
            check_text = re.sub(r"\[Illustration.*?\]", "", check_text)
            check_text = check_text.replace("\n", "")
            if not check_text:
                h2_start = f"{prev_page_break} linestart"
                extra_nl = "\n"
        maintext().insert(h2_end, "\n</div>")
        maintext().insert(
            h2_start,
            f'\n\n<hr class="chap x-ebookmaker-drop" aria-hidden="true">\n<div class="chapter">\n{extra_nl}',
        )
        h2_end = maintext().index(f"{h2_end}+5l")


def html_wrap_long_lines() -> None:
    """Wrap lines that are longer than 200 characters, typically where an index line
    has many linked page numbers.
    """
    wrap_limit = 200
    index = "1.0"
    # Find lines longer than 200 characters
    while index := maintext().search(
        rf"^[^\n]{{{wrap_limit},}}", f"{index} lineend", tk.END, regexp=True
    ):
        # Find previous close tag with a space after (space is possibly preceded by other text, but not an open tag)
        count = tk.IntVar()
        if insert_point := maintext().search(
            "</[a-zA-Z0-9]+?>[^ <]* ",
            f"{index}+{wrap_limit}c",
            index,
            regexp=True,
            backwards=True,
            count=count,
        ):
            # Insert a newline and three extra spaces before the space that was found
            maintext().insert(f"{insert_point}+{count.get() - 1}c", "\n   ")


def html_tidy_up() -> None:
    """Tidy up generated HTML."""
    maintext().replace_all("<p></p>", "")  # No empty paragraphs
    maintext().replace_all(
        "\n\n\n\n+", "\n\n\n", regexp=True
    )  # No triple-blank lines (doubles allowed)
