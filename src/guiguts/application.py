#!/usr/bin/env python
"""Guiguts - an application to support creation of ebooks for PG"""

import argparse
import logging
from importlib.metadata import version
from pathlib import Path
import os
import sys
import tkinter as tk
from tkinter import messagebox
from typing import Optional
import unicodedata
import webbrowser
from importlib.metadata import version

import darkdetect  # type: ignore[import-untyped]
from packaging.version import Version

from guiguts.ascii_tables import ASCIITableDialog, JustifyStyle
from guiguts.checkers import CheckerDialog
from guiguts.content_providing import (
    CPCharSuitesDialog,
    CPRenumberDialog,
    DehyphenatorChecker,
    HeadFootChecker,
    cp_compress_pngs,
    cp_fix_common_scannos,
    cp_fix_empty_pages,
    cp_fix_englifh,
    cp_list_good_words,
    cp_show_process_dialog,
    export_prep_text_files,
    import_prep_text_files,
    import_tia_ocr_file,
)
from guiguts.file import NUM_RECENT_FILES, File, the_file
from guiguts.footnotes import FootnoteIndexStyle, footnote_check, footnote_mask
from guiguts.html_convert import HTMLGeneratorDialog, HTMLMarkupTypes, end_of_css
from guiguts.html_tools import (
    CSSValidator,
    EbookmakerChecker,
    EbookmakerCheckerAPI,
    HTMLAltTextChecker,
    HTMLAutoListDialog,
    HTMLAutoTableDialog,
    HTMLImageAutoDialog,
    HTMLImageEditDialog,
    HTMLImageManualDialog,
    HTMLLinkChecker,
    HTMLLinksDialog,
    HTMLMarkupDialog,
    HTMLValidator,
    latex_convert_pageseps,
    latex_svg_convert,
    latex_undo_autogen,
)
from guiguts.illo_sn_fixup import illosn_check
from guiguts.maintext import (
    CUSTOM_TEAROFF_PERFORATIONS,
    ButtonMetadata,
    CheckbuttonMetadata,
    Menu,
    MenuMetadata,
    SeparatorMetadata,
    create_tearoff,
    maintext,
    menubar_metadata,
)
from guiguts.mainwindow import (
    AutoImageState,
    CustomMenuDialog,
    ErrorHandler,
    MainWindow,
    StatusBar,
    image_autofit_height_callback,
    image_autofit_width_callback,
    mainimage,
    menubar,
    statusbar,
)
from guiguts.misc_dialogs import (
    CommandPaletteDialog,
    ComposeHelpDialog,
    ComposeSequenceDialog,
    DidYouKnowDialog,
    HelpAboutDialog,
    PreferencesDialog,
    ReleaseNotesDialog,
    SurroundWithDialog,
    UnicodeBlockDialog,
    UnicodeSearchDialog,
)
from guiguts.misc_tools import (
    DEFAULT_DASHES_REGEX_LIBRARY,
    DEFAULT_DIACRITICAL_MARKS_REGEX_LIBRARY,
    DEFAULT_ITALIC_SEMANTIC_REGEX_LIBRARY,
    DEFAULT_MISSPELLED_SCANNOS,
    DEFAULT_REGEX_LIBRARY_DIR,
    DEFAULT_REGEX_SCANNOS,
    DEFAULT_SCANNOS_DIR,
    DEFAULT_STEALTH_SCANNOS,
    BasicFixup,
    FractionConvertType,
    PageSepAutoType,
    ProoferCommentChecker,
    RegexCheckerDialog,
    ScannoCheckerDialog,
    TextMarkupConvertorDialog,
    align_selection,
    asterisk_check,
    check_curly_quotes,
    convert_sequential,
    convert_to_curly_quotes,
    fraction_convert,
    indent_selection,
    library_regexes,
    open_ngram,
    page_separator_fixup,
    protect_html_straight_quotes,
    restore_html_straight_quotes,
    right_align_numbers,
    stealth_scannos,
    unicode_normalize,
    unmatched_block_markup,
    unmatched_brackets,
    unmatched_dp_markup,
    unmatched_html_markup,
)
from guiguts.page_details import PageDetailsDialog
from guiguts.preferences import PersistentBoolean, PrefKey, preferences
from guiguts.root import install_macos_hide_workaround, root
from guiguts.search import (
    SearchDialog,
    find_next,
    replace_matched_string,
    show_search_dialog,
)
from guiguts.spell import LanguageFinder, spell_check
from guiguts.tools.bookloupe import bookloupe_check
from guiguts.tools.jeebies import JeebiesParanoiaLevel, jeebies_check
from guiguts.tools.levenshtein import LevenshteinEditDistance, levenshtein_check
from guiguts.tools.ppcomp import PPcompChecker, PPcompDisplayType
from guiguts.tools.pphtml import PPhtmlChecker
from guiguts.tools.pptxt import pptxt
from guiguts.utilities import (
    folder_dir_str,
    get_keyboard_layout,
    is_debug,
    is_mac,
    is_test,
    is_windows,
    is_x11,
)
from guiguts.widgets import (
    GLOBAL_FONT_NAME,
    ToplevelDialog,
    themed_style,
)
from guiguts.word_frequency import (
    WFDisplayType,
    WFSortType,
    WordFrequencyDialog,
    word_frequency,
)

logger = logging.getLogger(__package__)

MESSAGE_FORMAT = "%(asctime)s: %(levelname)s - %(message)s"
DEBUG_FORMAT = "%(asctime)s: %(levelname)s - %(filename)s:%(lineno)d - %(message)s"


class Guiguts:
    """Top level Guiguts application."""

    def __init__(self, args: list[str] | None = None) -> None:
        """Initialize Guiguts class.

        Creates windows and sets default preferences."""

        self.parse_args(args)

        if self.args.version:
            print(version("guiguts"))
            sys.exit(0)

        self.logging_init()
        logger.info("Guiguts started")

        self.initialize_preferences()
        if self.args.resetgeometry:
            preferences.reset(PrefKey.ROOT_GEOMETRY)
            preferences.reset(PrefKey.ROOT_GEOMETRY_FULL_SCREEN)
            preferences.reset(PrefKey.ROOT_GEOMETRY_STATE)
            preferences.reset(PrefKey.DIALOG_GEOMETRY)

        self.file = File(self.filename_changed, self.languages_changed)
        the_file(self.file)

        self.mainwindow = MainWindow()
        self.file.mainwindow = self.mainwindow
        self.update_title()

        # Recent menu is saved to allow deletion & re-creation when files loaded/saved
        self.recent_menu: MenuMetadata | None = None
        # Similarly for custom menu when it is customized
        self.custom_menu: MenuMetadata | None = None
        self.init_menus()

        self.init_statusbar(statusbar())
        self.init_toolbar()

        self.file.languages = preferences.get(PrefKey.DEFAULT_LANGUAGES)

        maintext().focus_set()
        maintext().add_modified_callback(self.update_title)
        maintext().add_config_callback(self.update_title)

        # Known tkinter issue - must call this before any dialogs can get created,
        # or focus will not return to maintext on Windows
        root().update_idletasks()

        # After menus, etc., have been created, set the zoomed/fullscreen state
        root().set_zoom_fullscreen()

        self.logging_add_gui()

        preferences.run_callbacks()

        self.load_file_if_given()

        def check_save_and_destroy() -> None:
            if self.file.check_save():
                try:
                    root().destroy()
                except tk.TclError:
                    pass  # Nothing we can do at this stage if Tcl/Tk fails to shut down nicely

        root().protocol("WM_DELETE_WINDOW", check_save_and_destroy)

        self.update_theme()

        # Don't pop startup dialogs if debug flag given (for tester's sake!)
        if not is_debug():
            dlg: ToplevelDialog | None = None
            # If user hasn't seen the current (or later!) release notes, show them
            ver = version("guiguts")
            if Version(ver) > Version(preferences.get(PrefKey.RELEASE_NOTES_SHOWN)):
                dlg = ReleaseNotesDialog.show_dialog(
                    title=f"What's New in Guiguts v{ver}", latest_only=True
                )
                preferences.set(PrefKey.RELEASE_NOTES_SHOWN, ver)
            elif DidYouKnowDialog.show_on_startup():
                dlg = DidYouKnowDialog.show_dialog()
            # Dialog needs bringing to front because otherwise mainwindow will cover it
            if dlg is not None:
                dlg.after_idle(dlg.lift)
                dlg.after_idle(dlg.focus_set)

    def parse_args(self, args: list[str] | None = None) -> None:
        """Parse command line args"""
        if args is None:
            args = sys.argv[1:]
        else:
            is_test(True)
        parser = argparse.ArgumentParser(
            prog="guiguts", description="Guiguts is an ebook creation tool"
        )
        parser.add_argument(
            "filename", nargs="?", help="Optional name of file to be loaded"
        )
        parser.add_argument(
            "-r",
            "--recent",
            type=int,
            choices=range(1, NUM_RECENT_FILES + 1),
            help="Number of 'Recent File' to be loaded: 1 is most recent",
        )
        parser.add_argument(
            "-p",
            "--prefsfile",
            help="Basename of prefs file (default `GGprefs`)",
        )
        parser.add_argument(
            "-d",
            "--debug",
            action="store_true",
            help="Run in debug mode",
        )
        parser.add_argument(
            "--nohome",
            action="store_true",
            help="Do not load the Preferences file",
        )
        parser.add_argument(
            "--version",
            action="store_true",
            help="Display the version of Guiguts",
        )
        parser.add_argument(
            "--resetgeometry",
            action="store_true",
            help="Reset layout of dialogs and main window to defaults",
        )
        self.args = parser.parse_args(args)

    def load_file_if_given(self) -> None:
        """If filename, or recent number, given on command line
        load the relevant file."""

        if self.args.filename:
            self.file.load_file(self.args.filename)
        elif self.args.recent:
            index = self.args.recent - 1
            try:
                self.file.load_file(preferences.get(PrefKey.RECENT_FILES)[index])
            except IndexError:
                pass  # Not enough recent files to load the requested one

    def auto_image_callback(self, value: bool) -> None:
        """Callback when auto_image preference is changed."""
        statusbar().set("see img", "Auto Img" if value else "See Img")
        if value:
            mainimage().auto_image_state(AutoImageState.NORMAL)
            self.file.image_dir_check()
            self.file.auto_image_check()

    def see_image(self) -> None:
        """Show the image corresponding to current location."""
        self.file.image_dir_check()
        self.mainwindow.load_image(self.file.get_current_image_path())
        mainimage().auto_image_state(AutoImageState.NORMAL)

    def show_image_viewer(self) -> None:
        """Show the image viewer."""
        self.file.image_dir_check()
        self.mainwindow.load_image(self.file.get_current_image_path(), force_show=True)

    def hide_image_viewer(self) -> None:
        """Hide the image viewer."""
        self.mainwindow.hide_image()

    def run(self) -> None:
        """Run the app."""
        root().mainloop()

    def filename_changed(self) -> None:
        """Handle side effects needed when filename changes."""
        # Recreate menu to reflect recent files
        self.populate_recent_menu()
        self.update_recent_menu()
        self.update_title()
        CustomMenuDialog.store_filename(self.file.filename)
        maintext().after_idle(maintext().focus_set)

    def languages_changed(self) -> None:
        """Handle side effects needed when languages change."""
        statusbar().set("languages label", "Lang: " + (self.file.languages or ""))

    def update_title(self) -> None:
        """Update the window title to reflect current status."""
        modtitle = " - edited" if maintext().is_modified() else ""
        filetitle = self.file.filename
        # Restrict filepath to rightmost W characters where W is maintext's visible width
        len_title = len(filetitle) + len(modtitle) + len("...")
        if len_title > 0:
            max_width = int(maintext().winfo_width() / maintext().font.measure("0"))
            if len_title > max_width:
                filetitle = "..." + filetitle[len_title - max_width :]
            if filetitle:
                filetitle = " - " + filetitle
        root().title(f"Guiguts {version('guiguts')}" + modtitle + filetitle)
        if is_mac():
            root().wm_attributes("-modified", maintext().is_modified())

    def quit_program(self) -> None:
        """Exit the program."""
        if self.file.check_save():
            root().quit()

    def show_page_details_dialog(self) -> None:
        """Show the page details display/edit dialog."""
        PageDetailsDialog.show_dialog(page_details=self.file.page_details)

    def open_document(self, args: list[str]) -> None:
        """Handle drag/drop on Macs.

        Accepts a list of filenames, but only loads the first.
        """
        self.file.load_file(args[0])

    def open_file(self, filename: str = "") -> None:
        """Open new file, close old image if open.

        Args:
            filename: Optional filename - prompt user if none given.
        """
        if self.file.open_file(filename):
            self.mainwindow.clear_image()

    def close_command(self) -> None:
        """Close top-level dialog with focus, or close the file if it's
        the main window."""
        try:
            focus_widget = maintext().focus_get()
        except KeyError:  # Weird stuff allowed to happen if dialog being closed
            focus_widget = None
        if focus_widget is None:
            return
        focus_tl = focus_widget.winfo_toplevel()
        if (
            focus_tl == maintext().winfo_toplevel()
            or focus_tl.__class__.__name__.endswith("TearOffMenuDialog")
        ):
            self.close_file()
        else:
            focus_tl.destroy()

    def close_file(self) -> None:
        """Close currently loaded file and associated image."""
        self.file.close_file()
        self.mainwindow.clear_image()

    def show_help_manual(self) -> None:
        """Display the manual."""
        webbrowser.open("https://www.pgdp.net/wiki/PPTools/Guiguts/Guiguts_2_Manual")

    def show_help_regex(self) -> None:
        """Display the regex cheat sheet."""
        webbrowser.open(
            "https://www.pgdp.net/wiki/PPTools/Guiguts/Guiguts_2_Manual/Help_Menu#Regular_Expression_Quick_Reference"
        )

    def highlight_quotbrac_callback(self, value: bool) -> None:
        """Callback when highlight_quotbrac preference is changed."""
        if value:
            maintext().highlight_quotbrac()
        else:
            maintext().remove_highlights_quotbrac()

    def highlight_proofercomment_callback(self, value: bool) -> None:
        """Callback when highlight_proofercomment preference is changed."""
        if value:
            maintext().highlight_proofercomment()
        else:
            maintext().remove_highlights_proofercomment()

    def initialize_preferences(self) -> None:
        """Set default preferences and load settings from the GGPrefs file."""
        preferences.set_default(PrefKey.AUTO_IMAGE, False)
        preferences.set_callback(PrefKey.AUTO_IMAGE, self.auto_image_callback)
        preferences.set_default(PrefKey.BELL_AUDIBLE, True)
        preferences.set_default(PrefKey.BELL_VISUAL, True)
        preferences.set_default(PrefKey.IMAGE_WINDOW_DOCKED, True)
        preferences.set_default(PrefKey.RECENT_FILES, [])
        preferences.set_default(PrefKey.LINE_NUMBERS, True)
        preferences.set_callback(
            PrefKey.LINE_NUMBERS, lambda value: maintext().show_line_numbers(value)
        )
        preferences.set_default(PrefKey.ORDINAL_NAMES, True)
        preferences.set_default(PrefKey.SEARCH_HISTORY, [])
        preferences.set_default(PrefKey.REPLACE_HISTORY, [])
        preferences.set_default(PrefKey.SEARCHDIALOG_REVERSE, False)
        preferences.set_default(PrefKey.SEARCHDIALOG_MATCH_CASE, False)
        preferences.set_default(PrefKey.SEARCHDIALOG_WHOLE_WORD, False)
        preferences.set_default(PrefKey.SEARCHDIALOG_WRAP, True)
        preferences.set_default(PrefKey.SEARCHDIALOG_REGEX, False)
        preferences.set_default(PrefKey.SEARCHDIALOG_MULTI_REPLACE, False)
        preferences.set_default(PrefKey.SEARCHDIALOG_MULTI_ROWS, 3)
        preferences.set_default(PrefKey.DIALOG_GEOMETRY, {})
        preferences.set_default(PrefKey.ROOT_GEOMETRY, "800x400")
        preferences.set_default(PrefKey.ROOT_GEOMETRY_STATE, "normal")
        preferences.set_default(PrefKey.ROOT_GEOMETRY_FULL_SCREEN, False)
        preferences.set_default(PrefKey.DEFAULT_LANGUAGES, "en")
        preferences.set_default(PrefKey.WFDIALOG_SUSPECTS_ONLY, False)
        preferences.set_default(PrefKey.WFDIALOG_IGNORE_CASE, False)
        preferences.set_default(PrefKey.WFDIALOG_DISPLAY_TYPE, WFDisplayType.ALL_WORDS)
        preferences.set_default(PrefKey.WFDIALOG_SORT_TYPE, WFSortType.ALPHABETIC)
        preferences.set_default(PrefKey.CHECKERDIALOG_SORT_TYPE_DICT, {})
        preferences.set_default(PrefKey.CHECKERDIALOG_SUSPECTS_ONLY_DICT, {})
        preferences.set_default(PrefKey.CHECKERDIALOG_FULL_SEARCH, False)
        preferences.set_default(PrefKey.WFDIALOG_ITALIC_THRESHOLD, ["4"])
        preferences.set_default(PrefKey.WFDIALOG_REGEX, [])
        preferences.set_default(PrefKey.WFDIALOG_HYPHEN_TWO_WORDS, False)
        preferences.set_default(
            PrefKey.JEEBIES_PARANOIA_LEVEL, JeebiesParanoiaLevel.NORMAL
        )
        preferences.set_default(
            PrefKey.LEVENSHTEIN_DISTANCE, LevenshteinEditDistance.ONE
        )
        preferences.set_default(PrefKey.FOOTNOTE_INDEX_STYLE, FootnoteIndexStyle.NUMBER)
        preferences.set_default(PrefKey.FOOTNOTE_PER_LZ, False)
        preferences.set_default(PrefKey.FOOTNOTE_SPLIT_WINDOW, True)
        preferences.set_default(PrefKey.FOOTNOTE_LIMIT_SEARCH, False)
        preferences.set_default(PrefKey.FOOTNOTE_LIMIT_LINES, 80)
        preferences.set_default(PrefKey.SHOW_TOOLTIPS, True)
        preferences.set_default(PrefKey.WRAP_LEFT_MARGIN, 0)
        preferences.set_default(PrefKey.WRAP_RIGHT_MARGIN, 72)
        preferences.set_default(PrefKey.WRAP_BLOCKQUOTE_INDENT, 2)
        preferences.set_default(PrefKey.WRAP_BLOCKQUOTE_RIGHT_MARGIN, 72)
        preferences.set_default(PrefKey.WRAP_BLOCK_INDENT, 2)
        preferences.set_default(PrefKey.WRAP_POETRY_INDENT, 4)
        preferences.set_default(PrefKey.WRAP_INDEX_MAIN_MARGIN, 2)
        preferences.set_default(PrefKey.WRAP_INDEX_WRAP_MARGIN, 8)
        preferences.set_default(PrefKey.WRAP_INDEX_RIGHT_MARGIN, 72)
        preferences.set_default(PrefKey.TEXT_MARKUP_ITALIC, "_")
        preferences.set_default(PrefKey.TEXT_MARKUP_BOLD, "=")
        preferences.set_default(PrefKey.TEXT_MARKUP_SMALLCAPS, "+")
        preferences.set_default(PrefKey.TEXT_MARKUP_GESPERRT, "~")
        preferences.set_default(PrefKey.TEXT_MARKUP_FONT, "=")
        preferences.set_default(PrefKey.PAGESEP_AUTO_TYPE, PageSepAutoType.AUTO_FIX)
        preferences.set_default(PrefKey.THEME_NAME, "Default")
        preferences.set_callback(PrefKey.THEME_NAME, self.theme_name_callback)
        preferences.set_default(PrefKey.THEME_NAME_DARK, "black")
        preferences.set_callback(PrefKey.THEME_NAME_DARK, self.theme_dark_callback)
        preferences.set_default(PrefKey.THEME_NAME_LIGHT, "default")
        preferences.set_callback(PrefKey.THEME_NAME_LIGHT, self.theme_light_callback)
        preferences.set_default(
            PrefKey.TEAROFF_MENU_TYPE, "custom" if is_mac() else "builtin"
        )
        preferences.set_default(PrefKey.COMPOSE_HISTORY, [])
        preferences.set_default(PrefKey.COMPOSE_HELP_SORT, 1)
        preferences.set_default(PrefKey.COMPOSE_HELP_HISTORY, [])
        # Since fonts aren't available until Tk has initialized, set default font family
        # to be empty string here, and set the true default later in MainText.
        preferences.set_default(PrefKey.TEXT_FONT_FAMILY, "")
        preferences.set_callback(
            PrefKey.TEXT_FONT_FAMILY,
            lambda *value: maintext().set_font(),
        )
        preferences.set_default(PrefKey.TEXT_FONT_SIZE, 12)
        preferences.set_callback(
            PrefKey.TEXT_FONT_SIZE,
            lambda *value: maintext().set_font(),
        )
        # Similarly, set empty string & negative size here, and set true default later.
        preferences.set_default(PrefKey.GLOBAL_FONT_FAMILY, "")
        preferences.set_default(PrefKey.GLOBAL_FONT_SIZE, -1)
        preferences.set_default(PrefKey.GLOBAL_FONT_SYSTEM, True)
        # For some reason line spacing on Mac is very tight, so pad a bit here
        preferences.set_default(PrefKey.TEXT_LINE_SPACING, 4 if is_mac() else 0)
        preferences.set_callback(
            PrefKey.TEXT_LINE_SPACING,
            lambda *value: maintext().set_spacing1(),
        )
        preferences.set_default(PrefKey.TEXT_CURSOR_WIDTH, 2)
        preferences.set_callback(
            PrefKey.TEXT_CURSOR_WIDTH,
            lambda *value: maintext().set_insertwidth(),
        )
        preferences.set_default(PrefKey.PREF_TAB_CURRENT, 0)
        preferences.set_default(PrefKey.SPELL_THRESHOLD, 3)
        preferences.set_default(PrefKey.SPELL_SUGGESTIONS, True)
        preferences.set_default(PrefKey.LANGUAGE_FINDER_EXCLUDE, "en")
        preferences.set_default(PrefKey.LANGUAGE_FINDER_INCLUDE, "fr")
        preferences.set_default(PrefKey.LANGUAGE_FINDER_EXCLUDE_HISTORY, ["en"])
        preferences.set_default(
            PrefKey.LANGUAGE_FINDER_INCLUDE_HISTORY, ["de", "es", "fr", "nl", "pt"]
        )
        preferences.set_default(PrefKey.UNMATCHED_NESTABLE, False)
        preferences.set_default(PrefKey.UNMATCHED_WITHIN_PARA, False)
        preferences.set_default(
            PrefKey.UNICODE_BLOCK, UnicodeBlockDialog.commonly_used_characters_name
        )
        preferences.set_default(PrefKey.UNICODE_SEARCH_HISTORY, [])
        preferences.set_default(PrefKey.SPLIT_TEXT_WINDOW, False)
        preferences.set_default(PrefKey.SOFT_WRAP_WORD, False)
        preferences.set_default(PrefKey.SPLIT_TEXT_SASH_COORD, 0)
        preferences.set_default(PrefKey.IMAGE_INVERT, False)
        preferences.set_default(PrefKey.IMAGE_FLOAT_GEOMETRY, "400x600+100+100")
        preferences.set_default(PrefKey.IMAGE_DOCK_SASH_COORD, 300)
        preferences.set_default(PrefKey.IMAGE_SCALE_FACTOR, 0.5)
        preferences.set_default(PrefKey.IMAGE_VIEWER_ALERT, True)
        preferences.set_default(PrefKey.HIGH_CONTRAST, False)
        preferences.set_callback(PrefKey.HIGH_CONTRAST, self.high_contrast_callback)
        preferences.set_default(PrefKey.IMAGE_VIEWER_EXTERNAL, False)
        preferences.set_default(PrefKey.IMAGE_VIEWER_EXTERNAL_PATH, "")
        preferences.set_default(PrefKey.IMAGE_VIEWER_INTERNAL, False)
        preferences.set_default(
            PrefKey.SCANNOS_FILENAME,
            str(DEFAULT_SCANNOS_DIR.joinpath(DEFAULT_REGEX_SCANNOS)).replace("\\", "/"),
        )
        preferences.set_default(
            PrefKey.SCANNOS_HISTORY,
            [
                str(DEFAULT_SCANNOS_DIR.joinpath(DEFAULT_REGEX_SCANNOS)).replace(
                    "\\", "/"
                ),
                str(DEFAULT_SCANNOS_DIR.joinpath(DEFAULT_STEALTH_SCANNOS)).replace(
                    "\\", "/"
                ),
                str(DEFAULT_SCANNOS_DIR.joinpath(DEFAULT_MISSPELLED_SCANNOS)).replace(
                    "\\", "/"
                ),
            ],
        )
        preferences.set_default(PrefKey.SCANNOS_AUTO_ADVANCE, True)
        preferences.set_default(
            PrefKey.REGEX_LIBRARY_FILENAME,
            str(
                DEFAULT_REGEX_LIBRARY_DIR.joinpath(DEFAULT_DASHES_REGEX_LIBRARY)
            ).replace("\\", "/"),
        )
        preferences.set_default(
            PrefKey.REGEX_LIBRARY_HISTORY,
            [
                str(
                    DEFAULT_REGEX_LIBRARY_DIR.joinpath(DEFAULT_DASHES_REGEX_LIBRARY)
                ).replace("\\", "/"),
                str(
                    DEFAULT_REGEX_LIBRARY_DIR.joinpath(
                        DEFAULT_ITALIC_SEMANTIC_REGEX_LIBRARY
                    )
                ).replace("\\", "/"),
                str(
                    DEFAULT_REGEX_LIBRARY_DIR.joinpath(
                        DEFAULT_DIACRITICAL_MARKS_REGEX_LIBRARY
                    )
                ).replace("\\", "/"),
            ],
        )
        preferences.set_default(PrefKey.REGEX_LIBRARY_AUTO_ADVANCE, True)
        preferences.set_default(PrefKey.HIGHLIGHT_QUOTBRAC, False)
        preferences.set_callback(
            PrefKey.HIGHLIGHT_QUOTBRAC, self.highlight_quotbrac_callback
        )
        preferences.set_default(PrefKey.HIGHLIGHT_HTML_TAGS, False)
        preferences.set_default(PrefKey.HIGHLIGHT_CURSOR_LINE, True)
        preferences.set_callback(
            PrefKey.HIGHLIGHT_CURSOR_LINE, lambda _: maintext().highlight_cursor_line()
        )
        preferences.set_default(PrefKey.COLUMN_NUMBERS, False)
        preferences.set_callback(
            PrefKey.COLUMN_NUMBERS, lambda value: maintext().show_column_numbers(value)
        )
        preferences.set_default(PrefKey.HTML_ITALIC_MARKUP, HTMLMarkupTypes.KEEP)
        preferences.set_default(PrefKey.HTML_BOLD_MARKUP, HTMLMarkupTypes.KEEP)
        preferences.set_default(PrefKey.HTML_GESPERRT_MARKUP, HTMLMarkupTypes.EM_CLASS)
        preferences.set_default(PrefKey.HTML_FONT_MARKUP, HTMLMarkupTypes.SPAN_CLASS)
        preferences.set_default(
            PrefKey.HTML_UNDERLINE_MARKUP, HTMLMarkupTypes.SPAN_CLASS
        )
        preferences.set_default(PrefKey.HTML_SHOW_PAGE_NUMBERS, True)
        preferences.set_default(PrefKey.HTML_MULTILINE_CHAPTER_HEADINGS, True)
        preferences.set_default(PrefKey.HTML_SECTION_HEADINGS, False)
        preferences.set_default(PrefKey.HTML_IMAGE_UNIT, "%")
        preferences.set_default(PrefKey.HTML_IMAGE_OVERRIDE_EPUB, True)
        preferences.set_default(PrefKey.HTML_IMAGE_ALIGNMENT, "center")
        preferences.set_default(PrefKey.HTML_IMAGE_CAPTION_P, True)
        preferences.set_default(PrefKey.HTML_IMAGE_DECORATIVE_ONLY, False)
        preferences.set_default(PrefKey.HTML_IMAGE_EMBELLISHED_HR, False)
        preferences.set_default(PrefKey.HTML_IMAGE_FIND_FIRST, False)
        preferences.set_default(PrefKey.HTML_LINKS_ALPHABETIC, False)
        preferences.set_default(PrefKey.HTML_LINKS_HIDE_PAGE, False)
        preferences.set_default(PrefKey.HTML_LINKS_HIDE_FOOTNOTE, True)
        preferences.set_default(PrefKey.ALIGN_COL_ACTIVE, False)
        preferences.set_default(PrefKey.CSS_VALIDATION_LEVEL, "css3")
        preferences.set_default(PrefKey.PPHTML_VERBOSE, False)
        preferences.set_default(PrefKey.PPTEXT_VERBOSE, False)
        preferences.set_default(PrefKey.HIGHLIGHT_PROOFERCOMMENT, True)
        preferences.set_callback(
            PrefKey.HIGHLIGHT_PROOFERCOMMENT, self.highlight_proofercomment_callback
        )
        preferences.set_default(PrefKey.IMAGE_AUTOFIT_WIDTH, False)
        preferences.set_callback(
            PrefKey.IMAGE_AUTOFIT_WIDTH, image_autofit_width_callback
        )
        preferences.set_default(PrefKey.IMAGE_AUTOFIT_HEIGHT, False)
        preferences.set_callback(
            PrefKey.IMAGE_AUTOFIT_HEIGHT, image_autofit_height_callback
        )
        preferences.set_default(PrefKey.CHECKER_GRAY_UNUSED_OPTIONS, False)
        # Retain the RTL fix Pref for now, even though it is not in the Prefs dialog
        # For debugging etc, it can be manually edited in the GGprefs file.
        if is_windows():
            preferences.set_default(PrefKey.AUTOFIX_RTL_TEXT, "word")
        elif is_x11():
            preferences.set_default(PrefKey.AUTOFIX_RTL_TEXT, "char")
        else:
            preferences.set_default(PrefKey.AUTOFIX_RTL_TEXT, "off")
        preferences.set_default(
            PrefKey.CUSTOM_MENU_ENTRIES,
            [
                [
                    "View HTML in browser",
                    (
                        'start "$f"'
                        if is_windows()
                        else 'open "$f"'
                        if is_mac()
                        else 'xdg-open "$f"'
                    ),
                ],
                ["Onelook.com (several dictionaries)", "https://www.onelook.com/?w=$t"],
                [
                    "Shape Catcher (Unicode character finder)",
                    "https://shapecatcher.com",
                ],
                ["Ebookmaker online", "https://ebookmaker.pglaf.org"],
            ],
        )
        preferences.set_default(PrefKey.EBOOKMAKER_PATH, "")
        preferences.set_default(PrefKey.EBOOKMAKER_EPUB2, True)
        preferences.set_default(PrefKey.EBOOKMAKER_EPUB3, True)
        preferences.set_default(PrefKey.EBOOKMAKER_KINDLE, False)
        preferences.set_default(PrefKey.EBOOKMAKER_KF8, False)
        preferences.set_default(PrefKey.EBOOKMAKER_ALL, False)
        preferences.set_default(PrefKey.EBOOKMAKER_VERBOSE_OUTPUT, False)
        preferences.set_default(PrefKey.BACKUPS_ENABLED, True)
        preferences.set_default(PrefKey.AUTOSAVE_ENABLED, False)
        preferences.set_default(PrefKey.AUTOSAVE_INTERVAL, 5)
        preferences.set_default(PrefKey.ASCII_TABLE_HANGING, True)
        preferences.set_default(PrefKey.ASCII_TABLE_INDENT, 1)
        preferences.set_default(PrefKey.ASCII_TABLE_REWRAP, False)
        preferences.set_default(PrefKey.ASCII_TABLE_JUSTIFY, JustifyStyle.LEFT)
        preferences.set_default(PrefKey.ASCII_TABLE_FILL_CHAR, "@")
        preferences.set_default(PrefKey.ASCII_TABLE_HORIZONTAL_BORDERS, False)
        preferences.set_default(PrefKey.COMMAND_PALETTE_HISTORY, [])
        preferences.set_default(PrefKey.COMMAND_PALETTE_SORT, 1)
        preferences.set_default(PrefKey.KEYBOARD_SHORTCUTS_DICT, {})
        preferences.set_default(PrefKey.AUTOTABLE_MULTILINE, False)
        preferences.set_default(PrefKey.AUTOTABLE_WIDE_FLAG, False)
        preferences.set_default(PrefKey.AUTOTABLE_DEFAULT_ALIGNMENT, "left")
        preferences.set_default(PrefKey.AUTOTABLE_COLUMN_ALIGNMENT, "")
        preferences.set_default(PrefKey.AUTOTABLE_COLUMN_ALIGNMENT_HISTORY, [])
        preferences.set_default(PrefKey.AUTOTABLE_LISTFLEX, False)
        preferences.set_default(PrefKey.AUTOLIST_MULTILINE, False)
        preferences.set_default(PrefKey.AUTOLIST_TYPE, HTMLAutoListDialog.UNORDERED)
        preferences.set_default(PrefKey.SURROUND_WITH_BEFORE, "")
        preferences.set_default(PrefKey.SURROUND_WITH_BEFORE_HISTORY, [])
        preferences.set_default(PrefKey.SURROUND_WITH_AFTER, "")
        preferences.set_default(PrefKey.SURROUND_WITH_AFTER_HISTORY, [])
        preferences.set_default(PrefKey.REGEX_TIMEOUT, 5)
        preferences.set_default(PrefKey.LEVENSHTEIN_DIGITS, True)
        preferences.set_default(PrefKey.ILLO_MOVE_PAGE_MARKS, False)
        preferences.set_default(PrefKey.CURLY_DOUBLE_QUOTE_EXCEPTION, False)
        preferences.set_default(PrefKey.CURLY_SINGLE_QUOTE_STRICT, True)
        preferences.set_default(PrefKey.CUSTOM_MARKUP_ATTRIBUTE_0, "")
        preferences.set_default(PrefKey.CUSTOM_MARKUP_ATTRIBUTE_1, "")
        preferences.set_default(PrefKey.CUSTOM_MARKUP_ATTRIBUTE_2, "")
        preferences.set_default(PrefKey.CUSTOM_MARKUP_ATTRIBUTE_3, "")
        preferences.set_default(PrefKey.CUSTOM_MARKUP_ATTRIBUTE_0_HISTORY, [])
        preferences.set_default(PrefKey.CUSTOM_MARKUP_ATTRIBUTE_1_HISTORY, [])
        preferences.set_default(PrefKey.CUSTOM_MARKUP_ATTRIBUTE_2_HISTORY, [])
        preferences.set_default(PrefKey.CUSTOM_MARKUP_ATTRIBUTE_3_HISTORY, [])
        preferences.set_default(PrefKey.CUSTOMIZABLE_COLORS, {})
        preferences.set_default(PrefKey.IMAGE_VIEWER_DOCK_SIDE, "right")
        preferences.set_default(PrefKey.PPTXT_FILE_ANALYSIS_CHECK, True)
        preferences.set_default(PrefKey.PPTXT_SPACING_CHECK, True)
        preferences.set_default(PrefKey.PPTXT_REPEATED_WORDS_CHECK, True)
        preferences.set_default(PrefKey.PPTXT_ELLIPSIS_CHECK, True)
        preferences.set_default(PrefKey.PPTXT_CURLY_QUOTE_CHECK, True)
        preferences.set_default(PrefKey.PPTXT_HYPHENATED_WORDS_CHECK, True)
        preferences.set_default(PrefKey.PPTXT_ADJACENT_SPACES_CHECK, True)
        preferences.set_default(PrefKey.PPTXT_DASH_REVIEW_CHECK, True)
        preferences.set_default(PrefKey.PPTXT_SCANNO_CHECK, True)
        preferences.set_default(PrefKey.PPTXT_WEIRD_CHARACTERS_CHECK, True)
        preferences.set_default(PrefKey.PPTXT_HTML_CHECK, True)
        preferences.set_default(PrefKey.PPTXT_UNICODE_NUMERIC_CHARACTER_CHECK, True)
        preferences.set_default(PrefKey.PPTXT_SPECIALS_CHECK, True)
        preferences.set_default(PrefKey.DIALOG_PIN_DICT, {})
        preferences.set_default(PrefKey.CP_DEHYPH_USE_DICT, False)
        preferences.set_default(PrefKey.CP_MULTIPLE_SPACES, True)
        preferences.set_default(PrefKey.CP_SPACED_HYPHENS, True)
        preferences.set_default(PrefKey.CP_SPACED_HYPHEN_EMDASH, True)
        preferences.set_default(PrefKey.CP_SPACE_BEFORE_PUNC, True)
        preferences.set_default(PrefKey.CP_SPACE_BEFORE_ELLIPSIS, True)
        preferences.set_default(PrefKey.CP_SINGLE_QUOTES_DOUBLE, True)
        preferences.set_default(PrefKey.CP_COMMON_LETTER_SCANNOS, True)
        preferences.set_default(PrefKey.CP_1_TO_I, True)
        preferences.set_default(PrefKey.CP_0_TO_O, True)
        preferences.set_default(PrefKey.CP_L_TO_I, True)
        preferences.set_default(PrefKey.CP_FRACTIONS, True)
        preferences.set_default(PrefKey.CP_SUPER_SUB_SCRIPTS, True)
        preferences.set_default(PrefKey.CP_UNDERSCORES_EMDASH, True)
        preferences.set_default(PrefKey.CP_COMMAS_DOUBLE_QUOTE, True)
        preferences.set_default(PrefKey.CP_SPACED_BRACKETS, True)
        preferences.set_default(PrefKey.CP_SLASH_COMMA_APOSTROPHE, True)
        preferences.set_default(PrefKey.CP_J_SEMICOLON, True)
        preferences.set_default(PrefKey.CP_TO_HE_BE, True)
        preferences.set_default(PrefKey.CP_PUNCT_START_END, True)
        preferences.set_default(PrefKey.CP_BLANK_LINES_TOP, True)
        preferences.set_default(PrefKey.CP_MULTI_BLANK_LINES, True)
        preferences.set_default(PrefKey.CP_DUBIOUS_SPACED_QUOTES, True)
        preferences.set_default(PrefKey.CP_SPACED_APOSTROPHES, True)
        preferences.set_default(PrefKey.CP_WHITESPACE_TO_SPACE, True)
        preferences.set_default(PrefKey.CP_DASHES_TO_HYPHEN, True)
        preferences.set_default(PrefKey.CP_CURLY_QUOTES, True)
        preferences.set_default(
            PrefKey.CP_PNG_CRUSH_COMMAND, "pngcrush -q -reduce $in $out"
        )
        preferences.set_default(PrefKey.CP_HIGHLIGHT_CHARSUITE_ORPHANS, False)
        preferences.set_default(PrefKey.CP_FILTER_VERBOSE, False)
        preferences.set_default(PrefKey.INITIAL_DIR, os.path.expanduser("~"))
        preferences.set_default(PrefKey.RELEASE_NOTES_SHOWN, "2.0.0")
        preferences.set_default(PrefKey.DID_YOU_KNOW_INTERVAL, DidYouKnowDialog.DAILY)
        preferences.set_default(PrefKey.DID_YOU_KNOW_LAST_SHOWN, "2025-09-01")
        preferences.set_default(PrefKey.DID_YOU_KNOW_INDEX, -1)
        preferences.set_default(
            PrefKey.NGRAM_PARAMETERS, "&corpus=en-2019&year_start=1700&year_end=2000"
        )
        preferences.set_default(PrefKey.TOOLBAR_ICON_SIZE, 20)
        preferences.set_default(PrefKey.PPCOMP_FILE_1, "")
        preferences.set_default(PrefKey.PPCOMP_FILE_HISTORY, [])
        preferences.set_default(PrefKey.PPCOMP_FILE_2, "")
        preferences.set_default(PrefKey.PPCOMP_FILE_HISTORY, [])
        preferences.set_default(PrefKey.PPCOMP_IGNORE_CASE, False)
        preferences.set_default(PrefKey.PPCOMP_EXTRACT_FOOTNOTES, False)
        preferences.set_default(PrefKey.PPCOMP_SUPPRESS_FOOTNOTES, False)
        preferences.set_default(PrefKey.PPCOMP_SUPPRESS_ILLOS, False)
        preferences.set_default(PrefKey.PPCOMP_SUPPRESS_ILLO_TEXT, False)
        preferences.set_default(PrefKey.PPCOMP_SUPPRESS_SIDENOTES, False)
        preferences.set_default(PrefKey.PPCOMP_CSS_ADD_ILLOS, False)
        preferences.set_default(PrefKey.PPCOMP_CSS_ADD_SIDENOTES, False)
        preferences.set_default(PrefKey.PPCOMP_CSS_SMCAP, False)
        preferences.set_default(PrefKey.PPCOMP_CSS_CUSTOM, False)
        preferences.set_default(
            PrefKey.PPCOMP_CSS_CUSTOM_VALUE,
            """/* Add brackets around footnote anchor */
/*   .fnanchor:before { content: "["; }
     .fnanchor:after { content: "]"; } */

/* .tb {display: none;} */""",
        )
        preferences.set_default(PrefKey.PPCOMP_CSS_NO_DEFAULT, False)
        preferences.set_default(PrefKey.PPCOMP_SUPPRESS_NBSP, False)
        preferences.set_default(PrefKey.PPCOMP_SUPPRESS_WJ, False)
        preferences.set_default(PrefKey.PPCOMP_ROUNDS_FORMAT, False)
        preferences.set_default(PrefKey.PPCOMP_ROUNDS_PROOFERS, False)
        preferences.set_default(PrefKey.PPCOMP_ROUNDS_REGROUP, False)
        preferences.set_default(PrefKey.PPCOMP_ROUNDS_PAGE_BLOCK, False)
        preferences.set_default(PrefKey.PPCOMP_DISPLAY_TYPE, PPcompDisplayType.EXPANDED)
        # Check all preferences have a default
        for pref_key in PrefKey:
            assert preferences.get_default(pref_key) is not None

        # If `--nohome` argument given, Prefs are not loaded & saved in Prefs file
        preferences.set_permanent(not self.args.nohome)
        preferences.load(self.args.prefsfile)

        # Deal with previous values that need to be overridden manually.
        # It won't work to just change the defaults above for the custom menu, because
        # if any custom menu entry has been changed, all custom menu entries will have
        # been saved in the prefs file, thus overriding the above defaults.
        # If user has not changed Ngrams entry from the default value, remove it
        # since it is now available via the Tools menu, with improved flexibility.
        custom_menu: list[list[str]] = preferences.get(PrefKey.CUSTOM_MENU_ENTRIES)
        if len(custom_menu) >= 3 and custom_menu[2] == [
            "Google Books Ngram Viewer",
            "https://books.google.com/ngrams/graph?content=$t",
        ]:
            del custom_menu[2]
        preferences.set(PrefKey.CUSTOM_MENU_ENTRIES, custom_menu)

    # Lay out menus
    def init_menus(self) -> None:
        """Create the menu structure."""
        self.init_file_menu()
        self.init_edit_menu()
        self.init_search_menu()
        self.init_tools_menu()
        self.init_text_menu()
        self.init_html_menu()
        self.init_view_menu()
        self.init_custom_menu()
        self.init_help_menu()
        self.init_os_menu()

        # Orphan commands to be included in Command Palette
        self.init_command_palette_orphans()

        if is_mac():
            root().createcommand(
                "tk::mac::ShowPreferences", PreferencesDialog.show_dialog
            )
            root().createcommand("tk::mac::OpenDocument", self.open_document)
            root().createcommand("tk::mac::Quit", self.quit_program)
            install_macos_hide_workaround(root())

        menubar_metadata().set_shortcuts_from_prefs()
        self.recreate_menus()

    def init_file_menu(self) -> None:
        """Create the File menu."""
        file_menu = self.top_level_menu("~File")
        file_menu.add_button("~Open...", self.open_file, "Cmd/Ctrl+O")
        self.init_file_recent_menu(file_menu)
        file_menu.add_button("~Revert/Reload from Disk", self.file.revert_file)
        file_menu.add_separator()
        file_menu.add_button("~Save", self.file.save_file, "Cmd/Ctrl+S")
        file_menu.add_button("Save ~As...", self.file.save_as_file, "Cmd/Ctrl+Shift+S")
        file_menu.add_button("Sa~ve a Copy As...", self.file.save_copy_as_file)
        file_menu.add_separator()
        file_menu.add_button("~Include File...", self.file.include_file)
        file_menu.add_button("~Close", self.close_command, "Cmd+W" if is_mac() else "")
        file_menu.add_separator()
        self.init_file_project_menu(file_menu)
        self.init_file_content_menu(file_menu)
        self.init_file_latex_menu(file_menu)
        file_menu.add_separator()
        file_menu.add_button("~Quit", self.quit_program)

    def init_file_recent_menu(self, parent: MenuMetadata) -> None:
        """Create the Recent Documents menu."""
        self.recent_menu = parent.add_submenu("Recent Doc~uments")
        self.populate_recent_menu()

    def populate_recent_menu(self) -> None:
        """Populate recent menu with recent filenames"""
        assert self.recent_menu is not None
        self.recent_menu.entries = []
        for count, file in enumerate(preferences.get(PrefKey.RECENT_FILES), start=1):
            self.recent_menu.add_button(
                f"~{count}: {file}",
                lambda fn=file: self.open_file(fn),  # type: ignore[misc]
                add_to_command_palette=False,
            )

    def init_file_content_menu(self, parent: MenuMetadata) -> None:
        """Create the File->Content Providing menu."""
        cp_menu = parent.add_submenu("Co~ntent Providing")
        cp_menu.add_button("~Import Prep Text Files...", import_prep_text_files)
        cp_menu.add_button(
            "Remove ~Headers/Footers...", lambda: HeadFootChecker().run()
        )
        cp_menu.add_separator()
        cp_menu.add_button(
            "Manage Character ~Suites...", CPCharSuitesDialog.show_dialog
        )
        cp_menu.add_checkbutton(
            "Highlight ~WF Char Counts if not in Selected Suites",
            PrefKey.CP_HIGHLIGHT_CHARSUITE_ORPHANS,
            WordFrequencyDialog.highlight_charsuite_refresh(),
            WordFrequencyDialog.highlight_charsuite_refresh(),
        )
        cp_menu.add_separator()
        cp_menu.add_button("~Filter File...", cp_show_process_dialog)
        cp_menu.add_button("Run ~Dehyphenator...", lambda: DehyphenatorChecker().run())
        cp_menu.add_button("Fix ~Common English Scannos...", cp_fix_common_scannos)
        cp_menu.add_button("Add [~Blank Page] to Empty Pages", cp_fix_empty_pages)
        cp_menu.add_button("Fix ~Olde Englifh...", cp_fix_englifh)
        cp_menu.add_separator()
        cp_menu.add_button("Compress ~PNG Files", cp_compress_pngs)
        cp_menu.add_button(
            "~Renumber Pages And PNG Files...", CPRenumberDialog.show_dialog
        )
        cp_menu.add_button("~Export As Prep Text Files...", export_prep_text_files)
        cp_menu.add_separator()
        cp_menu.add_button("~List Good Words in Project Dictionary", cp_list_good_words)
        cp_menu.add_separator()
        cp_menu.add_button("Import ~TIA Abbyy OCR File...", import_tia_ocr_file)

    def init_file_project_menu(self, parent: MenuMetadata) -> None:
        """Create the File->Project menu."""
        project_menu = parent.add_submenu("~Project")
        project_menu.add_button(
            "Add ~Good/Bad Words to Project Dictionary",
            self.file.add_good_and_bad_words,
        )
        project_menu.add_button(
            f"Set ~Scan Image {folder_dir_str()}...",
            self.file.choose_image_dir,
        )
        project_menu.add_button("Set ~Language(s)...", self.file.set_languages)
        project_menu.add_separator()
        project_menu.add_button(
            "~Configure Page Labels...", self.show_page_details_dialog
        )
        project_menu.add_separator()
        project_menu.add_button(
            "Reset ~Page Markers From Page Separators", self.file.reset_page_marks
        )
        project_menu.add_separator()
        project_menu.add_button("~Add Page Marker Flags", self.file.add_page_flags)
        project_menu.add_button(
            "~Remove Page Marker Flags", self.file.remove_page_flags
        )

    def init_file_latex_menu(self, parent: MenuMetadata) -> None:
        """Create the File->LaTeX menu."""
        project_menu = parent.add_submenu("LaTe~X")
        project_menu.add_button(
            "Convert LaTeX ~Page Separators",
            latex_convert_pageseps,
        )
        project_menu.add_button(
            "~Convert File (m2svg)",
            latex_svg_convert,
        )
        project_menu.add_button(
            "Undo Some HTML ~Autogen Changes",
            latex_undo_autogen,
        )

    def init_edit_menu(self) -> None:
        """Create the Edit menu."""
        edit_menu = self.top_level_menu("~Edit")
        edit_menu.add_button_virtual_event("~Undo", "<<Undo>>", "Cmd/Ctrl+Z")
        edit_menu.add_button_virtual_event(
            "~Redo", "<<Redo>>", "Cmd+Shift+Z" if is_mac() else "Ctrl+Y"
        )
        edit_menu.add_separator()
        edit_menu.add_button_virtual_event("Cu~t", "<<Cut>>", "Cmd/Ctrl+X")
        edit_menu.add_button_virtual_event("~Copy", "<<Copy>>", "Cmd/Ctrl+C")
        edit_menu.add_button_virtual_event("~Paste", "<<Paste>>", "Cmd/Ctrl+V")
        edit_menu.add_separator()
        edit_menu.add_button_virtual_event("Select ~All", "<<SelectAll>>", "Cmd/Ctrl+A")
        edit_menu.add_button(
            "R~estore Selection",
            maintext().restore_selection_ranges,
        )
        edit_menu.add_separator()
        edit_menu.add_button(
            "Co~lumn Cut", maintext().columnize_cut, "Cmd/Ctrl+Shift+X"
        )
        edit_menu.add_button(
            "C~olumn Copy", maintext().columnize_copy, "Cmd/Ctrl+Shift+C"
        )
        edit_menu.add_button(
            "Colu~mn Paste", maintext().columnize_paste, "Cmd/Ctrl+Shift+V"
        )
        edit_menu.add_button(
            "To~ggle Column/Regular Selection",
            maintext().toggle_selection_type,
        )
        edit_menu.add_separator()
        case_menu = edit_menu.add_submenu("C~hange Case")
        case_menu.add_button(
            "~lowercase selection",
            lambda: maintext().transform_selection(str.lower),
        )
        case_menu.add_button(
            "~Sentence case selection",
            lambda: maintext().transform_selection(
                maintext().sentence_case_transformer
            ),
        )
        case_menu.add_button(
            "~Title Case Selection",
            lambda: maintext().transform_selection(maintext().title_case_transformer),
        )
        case_menu.add_button(
            "~UPPERCASE SELECTION",
            lambda: maintext().transform_selection(str.upper),
        )
        edit_menu.add_button(
            "Surround Selection ~With...", SurroundWithDialog.show_dialog
        )
        edit_menu.add_separator()
        rtl_menu = edit_menu.add_submenu("Right-to-left Te~xt")
        if not is_mac():
            rtl_menu.add_button(
                (
                    "Paste ~Hebrew & spaces only (no punctuation)"
                    if is_windows()
                    else "Paste ~Hebrew, Arabic & spaces only (no punctuation)"
                ),
                maintext().paste_rtl,
            )
        rtl_menu.add_button(
            "~Surround selected text with RLM...LRM markers",
            maintext().surround_rtl,
        )
        edit_menu.add_separator()
        edit_menu.add_button("~Settings...", PreferencesDialog.show_dialog)

    def init_search_menu(self) -> None:
        """Create the Search menu."""
        search_menu = self.top_level_menu("~Search")
        search_menu.add_button(
            "~Search & Replace...",
            show_search_dialog,
            "Cmd/Ctrl+F",
        )
        search_menu.add_button(
            "Find Ne~xt",
            find_next,
            "Cmd+G" if is_mac() else "F3",
        )
        search_menu.add_button(
            "Find Pre~vious",
            lambda: find_next(previous=True),
            "Cmd+Shift+G" if is_mac() else "Shift+F3",
        )
        search_menu.add_button(
            "Replace ~Match",
            replace_matched_string,
        )
        search_menu.add_separator()
        search_menu.add_button(
            "Replace [::] With ~Incremental Counter",
            convert_sequential,
        )
        search_menu.add_separator()
        search_menu.add_button(
            "Go ~Back",
            lambda: maintext().go_back(),
        )
        search_menu.add_button(
            "Go ~Forward",
            lambda: maintext().go_forward(),
        )
        self.init_search_goto_menu(search_menu)
        search_menu.add_separator()
        search_menu.add_button(
            "Find Proofer ~Comments",
            lambda: ProoferCommentChecker().run(),
        )
        search_menu.add_button(
            "Find ~Asterisks w/o Slash",
            asterisk_check,
        )
        search_menu.add_separator()
        search_menu.add_button(
            "Highlight Single ~Quotes in Selection",
            maintext().highlight_single_quotes,
        )
        search_menu.add_button(
            "Highlight ~Double Quotes in Selection",
            maintext().highlight_double_quotes,
        )
        search_menu.add_button(
            "~Remove Highlights",
            maintext().remove_highlights,
        )
        search_menu.add_separator()
        search_menu.add_checkbutton(
            "Highlight S~urrounding Quotes & Brackets",
            PrefKey.HIGHLIGHT_QUOTBRAC,
        )
        search_menu.add_checkbutton(
            "Highlight Al~ignment Column",
            PrefKey.ALIGN_COL_ACTIVE,
            lambda: maintext().highlight_aligncol_callback(True),
            lambda: maintext().highlight_aligncol_callback(False),
        )
        search_menu.add_checkbutton(
            "Highlight ~Proofer Comments",
            PrefKey.HIGHLIGHT_PROOFERCOMMENT,
        )
        search_menu.add_checkbutton(
            "Highlight ~HTML tags",
            PrefKey.HIGHLIGHT_HTML_TAGS,
            lambda: maintext().highlight_html_tags_callback(True),
            lambda: maintext().highlight_html_tags_callback(False),
        )
        search_menu.add_separator()
        self.init_bookmark_menu(search_menu)

    def init_search_goto_menu(self, parent: MenuMetadata) -> None:
        """Create the Search->Goto menu."""
        goto_menu = parent.add_submenu("~Goto")
        goto_menu.add_button(
            "~Line Number...",
            self.file.goto_line,
        )
        goto_menu.add_button(
            "Pa~ge (png)...",
            self.file.goto_image,
        )
        goto_menu.add_button(
            "Page La~bel...",
            self.file.goto_page,
        )
        goto_menu.add_button(
            "~Previous Page",
            self.file.prev_page,
        )
        goto_menu.add_button(
            "~Next Page",
            self.file.next_page,
        )

    def init_bookmark_menu(self, parent: MenuMetadata) -> None:
        """Create the Bookmarks menu."""
        bookmark_menu = parent.add_submenu("~Bookmarks")
        # Because keyboard layouts are different, need to bind to several keys for some bookmarks
        kbd = get_keyboard_layout()
        shortcuts = [
            ("exclam", "exclam"),
            ("at", "quotedbl"),
            ("numbersign", "sterling"),
            ("dollar", "dollar"),
            ("percent", "percent"),
        ]
        # Shift+Cmd+number no good for Mac due to clash with screen capture shortcuts
        # Ctrl+number could also clash on Mac with virtual desktop switching, but
        # the best option we have that works at the moment.
        for bm, keys in enumerate(shortcuts, start=1):
            bookmark_menu.add_button(
                # Add tilde before one of the letters in "okmar"
                "Set Bo" + "okmar"[: bm - 1] + "~" + "okmar"[bm - 1 :] + f"k ~{bm}",
                lambda num=bm: self.file.set_bookmark(num),  # type: ignore[misc]
                f"Ctrl+Shift+Key-{keys[kbd]}",
            )

        for bm in range(1, len(shortcuts) + 1):
            bookmark_menu.add_button(
                f"Go To Bookmark ~{bm}",
                lambda num=bm: self.file.goto_bookmark(num),  # type: ignore[misc]
                f"Ctrl+Key-{bm}",
            )
        bookmark_menu.add_separator()

    def init_tools_menu(self) -> None:
        """Create the Tools menu."""
        tools_menu = self.top_level_menu("~Tools")
        tools_menu.add_button("Basic Fi~xup", lambda: BasicFixup().run())
        tools_menu.add_button("~Word Frequency", word_frequency)
        tools_menu.add_button("~Bookloupe", bookloupe_check)
        tools_menu.add_button(
            "~Spelling",
            lambda: spell_check(
                self.file.project_dict,
                self.file.add_good_word_to_project_dictionary,
                self.file.add_good_word_to_global_dictionary,
            ),
        )
        tools_menu.add_button("~Jeebies", jeebies_check)
        tools_menu.add_button("Stealt~h Scannos", stealth_scannos)
        tools_menu.add_button("Regex Librar~y", library_regexes)
        tools_menu.add_button(
            "Word ~Distance Check", lambda: levenshtein_check(self.file.project_dict)
        )
        tools_menu.add_separator()
        tools_menu.add_button("Pa~ge Separator Fixup...", page_separator_fixup)
        tools_menu.add_button("~Footnote Fixup...", footnote_check)
        fn_mask_menu = tools_menu.add_submenu("M~ask/Unmask Footnote Styles")
        fn_mask_menu.add_button(
            "Mask ~Number", lambda: footnote_mask(FootnoteIndexStyle.NUMBER, True)
        )
        fn_mask_menu.add_button(
            "Unmask N~umber", lambda: footnote_mask(FootnoteIndexStyle.NUMBER, False)
        )
        fn_mask_menu.add_separator()
        fn_mask_menu.add_button(
            "Mask ~Letter", lambda: footnote_mask(FootnoteIndexStyle.LETTER, True)
        )
        fn_mask_menu.add_button(
            "Unmask L~etter", lambda: footnote_mask(FootnoteIndexStyle.LETTER, False)
        )
        fn_mask_menu.add_separator()
        fn_mask_menu.add_button(
            "Mask ~Roman", lambda: footnote_mask(FootnoteIndexStyle.ROMAN, True)
        )
        fn_mask_menu.add_button(
            "Unmask R~oman", lambda: footnote_mask(FootnoteIndexStyle.ROMAN, False)
        )

        tools_menu.add_button("Side~note Fixup...", lambda: illosn_check("Sidenote"))
        tools_menu.add_button(
            "~Illustration Fixup...", lambda: illosn_check("Illustration")
        )
        tools_menu.add_separator()
        tools_menu.add_button("~Rewrap All", self.file.rewrap_all)
        tools_menu.add_button("R~ewrap Selection", self.file.rewrap_selection)
        tools_menu.add_button(
            "Rewrap Selection Exce~pt Indented Text",
            lambda: self.file.rewrap_selection(skip_indented=True),
        )
        tools_menu.add_button(
            "Block Rewrap Selec~tion", lambda: self.file.rewrap_selection(bq_depth=1)
        )
        tools_menu.add_button("C~lean Up Rewrap Markers", self.file.rewrap_cleanup)
        tools_menu.add_separator()
        curly_menu = tools_menu.add_submenu("Curly ~Quotes")
        curly_menu.add_button("Convert to Curly ~Quotes", convert_to_curly_quotes)
        curly_menu.add_button("~Check Curly Quotes", check_curly_quotes)
        curly_menu.add_separator()
        curly_menu.add_button(
            "~Protect HTML/TeX Straight Quotes", protect_html_straight_quotes
        )
        curly_menu.add_button(
            "~Restore HTML/TeX Straight Quotes", restore_html_straight_quotes
        )

        unmatched_menu = tools_menu.add_submenu("Un~matched")
        unmatched_menu.add_button("Bloc~k Markup", unmatched_block_markup)
        unmatched_menu.add_button("~DP Markup", unmatched_dp_markup)
        unmatched_menu.add_button("~Brackets", unmatched_brackets)

        fraction_menu = tools_menu.add_submenu("C~onvert Fractions")
        fraction_menu.add_button(
            "~Unicode Fractions Only",
            lambda: fraction_convert(FractionConvertType.UNICODE),
        )
        fraction_menu.add_button(
            "Unicode Fractions ~Or Super/Subscript",
            lambda: fraction_convert(FractionConvertType.MIXED),
        )
        fraction_menu.add_button(
            "All to ~Super/Subscript",
            lambda: fraction_convert(FractionConvertType.SUPSUB),
        )
        unicode_menu = tools_menu.add_submenu("~Unicode")
        unicode_menu.add_button(
            "Unicode ~Search/Entry", UnicodeSearchDialog.show_dialog
        )
        unicode_menu.add_button(
            "Unicode ~Blocks", UnicodeBlockDialog.show_unicode_dialog
        )
        unicode_menu.add_button(
            "C~ommonly Used Characters",
            UnicodeBlockDialog.show_common_dialog,
        )
        unicode_menu.add_button(
            "~Normalize Selected Characters",
            unicode_normalize,
        )
        unicode_menu.add_button(
            "~Compose Sequence...",
            ComposeSequenceDialog.show_dialog,
            "Cmd/Ctrl+I",
        )
        tools_menu.add_separator()
        tools_menu.add_button("PP~comp...", PPcompChecker)
        tools_menu.add_button(
            "PP Wor~kbench (opens in browser)",
            lambda: webbrowser.open("https://www.pgdp.net/ppwb/"),
        )
        tools_menu.add_button(
            "Google Books Ngram ~Viewer (opens in browser)",
            open_ngram,
        )
        tools_menu.add_separator()

    def init_text_menu(self) -> None:
        """Create the Text menu."""
        text_menu = self.top_level_menu("Te~xt")
        text_menu.add_button(
            "Convert ~Markup...", TextMarkupConvertorDialog.show_dialog
        )
        text_menu.add_button(
            "Convert <~sc> Manually...", TextMarkupConvertorDialog.manual_sc
        )
        text_menu.add_button("~PPtxt", lambda: pptxt(self.file.project_dict))
        text_menu.add_button("ASCII ~Table Effects...", ASCIITableDialog.show_dialog)
        text_menu.add_separator()
        text_menu.add_button("Indent ~1 space", lambda: indent_selection(1))
        text_menu.add_button("Indent ~4 spaces", lambda: indent_selection(4))
        text_menu.add_button("~Unindent 1 space", lambda: indent_selection(-1))
        text_menu.add_separator()
        text_menu.add_button("~Center", lambda: align_selection(True))
        text_menu.add_button("~Right Align", lambda: align_selection(False))
        text_menu.add_button("Right Align ~Numbers", right_align_numbers)

    def add_css_file(self, filename: str) -> None:
        """Add selected custom CSS to the end of the HTML style section."""
        css_filepath = Path(preferences.prefsdir, "CSS", filename)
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
        begin_pos = maintext().search(
            begin_marker, "1.0", stopindex=insert_pos, regexp=False
        )
        end_pos = maintext().search(
            end_marker, "1.0", stopindex=insert_pos, regexp=False
        )
        if begin_pos and end_pos:
            if not messagebox.askyesno(
                title="Replace existing CSS?",
                message=f"This will replace existing CSS imported from {filename}\n",
                detail="Are you sure you want to continue?",
                default=messagebox.NO,
                icon=messagebox.WARNING,
            ):
                return
            end_pos = f"{int(end_pos.split('.')[0]) + 1}.0"
            maintext().undo_block_begin()
            maintext().delete(begin_pos, end_pos)
            maintext().insert(begin_pos, f"{begin_marker}{css_text}{end_marker}\n")
            return
        if begin_pos or end_pos:
            logger.error(f"END or BEGIN marker for {filename} not found")
            return
        maintext().undo_block_begin()
        maintext().insert(insert_pos, f"\n{begin_marker}{css_text}{end_marker}\n")

    def init_html_menu(self) -> None:
        """Create the HTML menu."""
        html_menu = self.top_level_menu("HT~ML")
        html_menu.add_button("HTML ~Generator...", HTMLGeneratorDialog.show_dialog)
        html_menu.add_button(
            "Auto-~Illustrations...",
            HTMLImageAutoDialog.show_dialog,
        )
        html_menu.add_button("Auto-~Table...", HTMLAutoTableDialog.show_dialog)
        html_menu.add_button("Auto-~List...", HTMLAutoListDialog.show_dialog)
        html_menu.add_separator()
        html_menu.add_button("HTML ~Markup...", HTMLMarkupDialog.show_dialog)
        html_menu.add_button("HTML Links/A~nchors...", HTMLLinksDialog.show_dialog)
        html_menu.add_button("HTML Image~s...", HTMLImageManualDialog.show_dialog)
        html_menu.add_button("HTML Alt Te~xt/Role...", HTMLImageEditDialog.show_dialog)
        html_menu.add_button(
            "HTML Ext~ract Alt Text", lambda: HTMLAltTextChecker().run()
        )
        html_menu.add_button("HTML Language ~Finder", lambda: LanguageFinder().run())
        css_dir = Path(preferences.prefsdir, "CSS")
        if os.path.exists(css_dir):
            css_menu = html_menu.add_submenu("A~dd CSS")
            for css_file in sorted(css_dir.glob("*.css")):
                css_menu.add_button(
                    css_file.name,
                    lambda fn=css_file.name: self.add_css_file(fn),  # type: ignore[misc]
                )
        html_menu.add_separator()
        html_menu.add_button("~Unmatched HTML Tags", unmatched_html_markup)
        html_menu.add_button("HTML Lin~k Checker", lambda: HTMLLinkChecker().run())
        html_menu.add_button("~PPhtml", lambda: PPhtmlChecker().run())
        html_menu.add_button("HTML5 ~Validator (online)", lambda: HTMLValidator().run())
        html_menu.add_button("~CSS Validator (online)", lambda: CSSValidator().run())
        html_menu.add_separator()
        html_menu.add_button("~Ebookmaker (local installation)...", EbookmakerChecker)
        html_menu.add_button("Ebookmaker (online using ~API)...", EbookmakerCheckerAPI)

    def init_view_menu(self) -> None:
        """Create the View menu."""
        view_menu = self.top_level_menu("~View")
        view_menu.add_checkbutton(
            "Split ~Text Window",
            PrefKey.SPLIT_TEXT_WINDOW,
            lambda: maintext().show_peer(),
            lambda: maintext().hide_peer(),
            "Cmd/Ctrl+Shift+T",
        )
        view_menu.add_checkbutton(
            "Soft ~Wrap (Word)",
            PrefKey.SOFT_WRAP_WORD,
            lambda: maintext().change_wrap(),
            lambda: maintext().change_wrap(),
        )
        if not is_x11():
            view_menu.add_button(
                "~Pin/Unpin Dialog",
                ToplevelDialog.toggle_pin_last_dialog,
            )
        view_menu.add_separator()
        view_menu.add_checkbutton(
            "Image ~Viewer",
            PrefKey.IMAGE_VIEWER_INTERNAL,
            self.show_image_viewer,
            self.hide_image_viewer,
        )
        view_menu.add_checkbutton(
            "~Dock Image Viewer",
            PrefKey.IMAGE_WINDOW_DOCKED,
            self.mainwindow.dock_image,
            self.mainwindow.float_image,
        )
        view_menu.add_checkbutton(
            "~Auto Image",
            PrefKey.AUTO_IMAGE,
        )
        view_menu.add_button("S~ee Image", self.see_image)
        view_menu.add_checkbutton(
            "~Invert Image",
            PrefKey.IMAGE_INVERT,
            mainimage().show_image,
            mainimage().show_image,
        )
        view_menu.add_separator()
        view_menu.add_button("~Message Log", self.mainwindow.messagelog.show)
        view_menu.add_separator()
        if not is_mac():  # Full Screen behaves oddly on Macs
            view_menu.add_checkbutton(
                "~Full Screen",
                PrefKey.ROOT_GEOMETRY_FULL_SCREEN,
                lambda: root().wm_attributes("-fullscreen", True),
                lambda: root().wm_attributes("-fullscreen", False),
            )

    def init_custom_menu(self) -> None:
        """Create the Custom menu."""
        self.custom_menu = self.top_level_menu("~Custom")
        CustomMenuDialog.store_recreate_menus_callback(self.recreate_menus)
        CustomMenuDialog.rewrite_custom_menu(self.custom_menu)

    def init_help_menu(self) -> None:
        """Create the Help menu."""
        help_menu = self.top_level_menu("~Help")
        help_menu.add_button(
            "Guiguts ~Manual Contents (opens in browser)",
            self.show_help_manual,
        )
        help_menu.add_button(
            "~Dialog Manual Page (opens in browser)",
            ToplevelDialog.show_manual_page,
            "F1",
        )
        help_menu.add_button(
            "Release ~Notes",
            lambda: ReleaseNotesDialog.show_dialog(title="Guiguts Release Notes"),
        )
        help_menu.add_button(
            "Did You ~Know...?",
            DidYouKnowDialog.show_dialog,
        )
        help_menu.add_button("About ~Guiguts", HelpAboutDialog.show_dialog)
        help_menu.add_separator()
        help_menu.add_button(
            "~Regex Quick Reference (opens in browser)", self.show_help_regex
        )
        help_menu.add_button(
            "List of ~Compose Sequences", ComposeHelpDialog.show_dialog
        )
        help_menu.add_separator()
        CommandPaletteDialog.store_recreate_menus_callback(self.recreate_menus)
        help_menu.add_button(
            "Command ~Palette", CommandPaletteDialog.show_dialog, "Cmd/Ctrl+Shift+P"
        )

    def init_os_menu(self) -> None:
        """Create the OS-specific menu.

        Currently only does anything on Macs
        """
        if is_mac():
            # Window menu
            Menu(menubar(), "Window", name="window")

    def recreate_menus(self) -> None:
        """Remove the contents of all the top-level menus and re-create them from the metadata.

        Warning: don't call this too often. It appears that at least on Windows, this can
        sometimes cause the program to silently exit.
        """
        # Remove all tk submenus, buttons, checkbuttons and separators
        for top_level in menubar_metadata().entries:
            assert isinstance(top_level, MenuMetadata)
            self.remove_entries(top_level)

        # Now remove all shortcuts that were previously set up.
        # New shortcuts will be created below.
        menubar_metadata().unbind_shortcuts()

        # Create all tk submenus, buttons, checkbuttons and separators.
        for top_level in menubar_metadata().entries:
            assert isinstance(top_level, MenuMetadata)
            self.add_entries(top_level)
        # Also add orphan shortcuts since they won't be covered by the above calls
        self.add_orphan_shortcuts()

    def remove_entries(self, menu_metadata: MenuMetadata) -> None:
        """Recursively delete all entries in tk Menu corresponding to given menu_metadata."""
        tk_menu = menu_metadata.tk_menu
        if tk_menu is None:
            return

        # First, recursively destroy child submenus
        for entry in menu_metadata.entries:
            if isinstance(entry, MenuMetadata) and entry.tk_menu is not None:
                self.remove_entries(entry)
                entry.tk_menu.destroy()  # explicitly destroy the submenu widget
                entry.tk_menu = None

        # Now clear this menu’s items
        try:
            tk_menu.delete(0, tk_menu.index("end"))
        except tk.TclError:
            pass  # menu might already be empty from previous destroy

    def add_entries(self, menu_metadata: MenuMetadata) -> None:
        """Recursively add all entries to tk Menu corresponding to given menu_metadata."""
        tk_menu = menu_metadata.tk_menu
        assert tk_menu is not None
        # Add custom tear-off if needed
        if preferences.get(PrefKey.TEAROFF_MENU_TYPE) == "custom":
            tk_menu.add_button(  # type: ignore[attr-defined]
                CUSTOM_TEAROFF_PERFORATIONS, lambda: create_tearoff(menu_metadata)
            )

        for entry in menu_metadata.entries:
            if isinstance(entry, MenuMetadata):
                assert entry.tk_menu is None
                entry.tk_menu = Menu(tk_menu, entry.label)  # Create the tk menu
                self.add_entries(entry)  # Add its entries
            elif isinstance(entry, ButtonMetadata):
                tk_menu.add_button(  # type: ignore[attr-defined]
                    entry.label, entry.command, entry.shortcut, bind_all=entry.bind_all
                )
                menubar_metadata().store_shortcut(entry.shortcut, entry.bind_all)
            elif isinstance(entry, CheckbuttonMetadata):
                tk_menu.add_checkbox(  # type: ignore[attr-defined]
                    entry.label.removesuffix(" (toggle)"),
                    PersistentBoolean(entry.pref_key),
                    entry.command_on,
                    entry.command_off,
                    entry.shortcut,
                )
                menubar_metadata().store_shortcut(entry.shortcut, entry.bind_all)
            elif isinstance(entry, SeparatorMetadata):
                tk_menu.add_separator()

    def add_orphan_shortcuts(self) -> None:
        """Add all orphan shortcuts."""
        for entry in menubar_metadata().orphans:
            if isinstance(entry, ButtonMetadata):
                Menu.bind_button(entry.command, entry.shortcut, entry.bind_all)
                menubar_metadata().store_shortcut(entry.shortcut, entry.bind_all)
            elif isinstance(entry, CheckbuttonMetadata):
                Menu.bind_checkbox(
                    entry.pref_key,
                    entry.command_on,
                    entry.command_off,
                    entry.shortcut,
                )
                menubar_metadata().store_shortcut(entry.shortcut, entry.bind_all)

    def top_level_menu(self, label: str) -> MenuMetadata:
        """Create a top-level tk.Menu and return the MenuMetadata object."""
        menu_metadata = menubar_metadata().add_menu(label)
        menu_metadata.tk_menu = Menu(menubar(), label)
        return menu_metadata

    def init_command_palette_orphans(self) -> None:
        """Add "shadow" commands to command palette."""
        CheckerDialog.add_checker_orphan_commands()
        PreferencesDialog.add_orphan_commands()
        CommandPaletteDialog.add_orphan_commands()
        SearchDialog.add_orphan_commands()
        ScannoCheckerDialog.add_orphan_commands()
        RegexCheckerDialog.add_orphan_commands()
        SurroundWithDialog.add_orphan_commands()
        HTMLMarkupDialog.add_orphan_commands()
        mainimage().add_orphan_commands()
        menubar_metadata().add_button_orphan(
            "Quit Without Saving File", lambda: root().quit()
        )
        menubar_metadata().add_button_orphan(
            "Switch Text Window", lambda: maintext().switch_text_peer()
        )
        menubar_metadata().add_button_orphan(
            "Delete To End Of Line", lambda: maintext().delete_to_end_of_line()
        )
        menubar_metadata().add_button_orphan(
            "Delete Next Character", lambda: maintext().delete_next_character()
        )
        menubar_metadata().add_button_orphan(
            "Center Cursor In Text View",
            lambda: maintext().set_insert_index(
                maintext().get_insert_index(), store_location=False
            ),
        )

        def open_file_number(fn: int) -> None:
            """Open recent file number `fn`."""
            f_list = preferences.get(PrefKey.RECENT_FILES)
            if fn < len(f_list):
                self.open_file(f_list[fn - 1])

        for fn in range(1, 4):
            menubar_metadata().add_button_orphan(
                f"Load Recent File {fn}", lambda fn=fn: open_file_number(fn)
            )

    def update_recent_menu(self) -> None:
        """Update the Recent Documents menu."""
        if self.recent_menu is None:
            return
        menu_metadata = self.recent_menu
        tk_menu = menu_metadata.tk_menu
        if tk_menu is None:
            return
        offset = 0 if preferences.get(PrefKey.TEAROFF_MENU_TYPE) == "off" else 1
        file_list = preferences.get(PrefKey.RECENT_FILES)
        end_index = tk_menu.index(tk.END)
        n_entries = (0 if end_index is None else end_index + 1) - offset
        if n_entries > len(file_list):
            assert n_entries <= len(file_list)
            return  # Should never happen
        for count, file in enumerate(file_list):
            # May need to add an entry
            if count >= n_entries:
                self.recent_menu.add_button(
                    f"~{count + 1}: {file}",
                    lambda fn=file: self.open_file(fn),  # type: ignore[misc]
                    add_to_command_palette=False,
                )
                tk_menu.add_command(
                    label=f"~{count + 1}: {file}",
                    command=lambda fn=file: self.open_file(fn),  # type: ignore[misc]
                )
            else:
                # Or just reconfigure the metadata entry and the menu button
                self.recent_menu.entries[count].label = f"~{count + 1}: {file}"
                self.recent_menu.entries[count].command = (  # type: ignore[attr-defined]
                    lambda fn=file: self.open_file(fn),
                )  # type: ignore[misc]
                tk_menu.entryconfigure(
                    count + offset,
                    label=f"{count + 1}: {file}",
                    command=lambda fn=file: self.open_file(fn),  # type: ignore[misc]
                )

    def init_statusbar(self, the_statusbar: StatusBar) -> None:
        """Add labels to initialize the statusbar.

        Functions are bound to Button Release, rather than Button Press, since
        that is how buttons normally operate.
        """

        def rowcol_str() -> str:
            """Format current insert index for statusbar."""
            row, col = maintext().get_insert_index().rowcol()
            return f"L:{row} C:{col}"

        the_statusbar.add(
            "rowcol",
            tooltip="Click: Go to line\nShift click: Toggle line numbers\nShift right-click: Toggle column numbers",
            update=rowcol_str,
        )

        the_statusbar.add_binding("rowcol", StatusBar.BTN_1, self.file.goto_line)
        the_statusbar.add_binding(
            "rowcol",
            StatusBar.SHIFT_BTN_1,
            lambda: preferences.toggle(PrefKey.LINE_NUMBERS),
        )
        the_statusbar.add_binding(
            "rowcol",
            StatusBar.SHIFT_BTN_3,
            lambda: preferences.toggle(PrefKey.COLUMN_NUMBERS),
        )
        the_statusbar.set_first_tab_behavior("rowcol")

        the_statusbar.add(
            "prev img",
            tooltip="Click: Go to previous page in the text",
            text="<",
            width=1,
        )
        the_statusbar.add_binding("prev img", StatusBar.BTN_1, self.file.prev_page)

        the_statusbar.add(
            "img",
            tooltip="Click: Go to page by giving png name",
            update=lambda: "Img: " + maintext().get_current_image_name(),
        )
        the_statusbar.add_binding("img", StatusBar.BTN_1, self.file.goto_image)

        the_statusbar.add(
            "next img", tooltip="Click: Go to next page in the text", text=">", width=1
        )
        the_statusbar.add_binding("next img", StatusBar.BTN_1, self.file.next_page)

        the_statusbar.add(
            "page label",
            tooltip="Click: Go to page by giving label\nShift click: Configure page labels",
            text="Lbl: ",
            update=lambda: "Lbl: " + self.file.get_current_page_label(),
        )
        the_statusbar.add_binding("page label", StatusBar.BTN_1, self.file.goto_page)
        the_statusbar.add_binding(
            "page label",
            StatusBar.SHIFT_BTN_1,
            self.show_page_details_dialog,
            refocus=False,
        )

        the_statusbar.add(
            "see img",
            tooltip="Click: View proofing image for current location\nShift click: Toggle auto-image",
            text="See Img",
            width=9,
        )
        the_statusbar.add_binding(
            "see img",
            StatusBar.BTN_1,
            self.see_image,
        )
        the_statusbar.add_binding(
            "see img",
            StatusBar.SHIFT_BTN_1,
            lambda: preferences.toggle(PrefKey.AUTO_IMAGE),
        )

        def selection_str() -> str:
            """Format current selection range for statusbar.

            Returns:
                "Start-End" for a regular selection, and "R:rows C:cols" for column selection.
            """
            maintext().selection_cursor()
            ranges = maintext().selected_ranges()
            maintext().save_selection_ranges()
            if not ranges:
                return "No selection"
            if len(ranges) == 1:
                return f"{ranges[0].start.index()}-{ranges[-1].end.index()}"
            row_diff = abs(ranges[-1].end.row - ranges[0].start.row) + 1
            col_diff = abs(ranges[-1].end.col - ranges[0].start.col)
            return f"R:{row_diff} C:{col_diff}"

        the_statusbar.add(
            "selection",
            tooltip="Click: Restore previous selection\nShift Click: Toggle column/regular selection",
            update=selection_str,
            width=16,
        )
        the_statusbar.add_binding(
            "selection", StatusBar.BTN_1, maintext().restore_selection_ranges
        )
        the_statusbar.add_binding(
            "selection", StatusBar.SHIFT_BTN_1, maintext().toggle_selection_type
        )

        the_statusbar.add(
            "languages label",
            tooltip="Click: Set language(s), e.g. 'en' or 'de fr'",
            text="Lang: ",
        )
        the_statusbar.add_binding(
            "languages label", StatusBar.BTN_1, self.file.set_languages
        )

        def ordinal_name_display(force: bool | None = None) -> None:
            """Set, unset, or toggle, name display in ordinal button.

            Args:
                Force: True to set, False to unset, omit to toggle.
            """
            if force is None:
                force = not preferences.get(PrefKey.ORDINAL_NAMES)
            preferences.set(PrefKey.ORDINAL_NAMES, force)

        def ordinal_str() -> str:
            """Format ordinal of single selected char, or char at current insert
            index for statusbar."""
            char = maintext().current_character()
            if not char:
                return "    "
            # unicodedata.name fails to return name for "control" characters
            # but the only one we care about is line feed
            if preferences.get(PrefKey.ORDINAL_NAMES):
                try:
                    name = f": {unicodedata.name(char)}"
                except (ValueError, TypeError):
                    name = ": LINE FEED" if char == "\n" else ""
            else:
                name = ""
            return f"U+{ord(char):04x}{name}"

        the_statusbar.add(
            "ordinal",
            tooltip="Character after the cursor\nClick to toggle name display\n"
            "Shift left click to show Commonly Used Characters dialog\n"
            "Shift right click to show Unicode Blocks dialog",
            update=ordinal_str,
        )
        the_statusbar.add_binding("ordinal", StatusBar.BTN_1, ordinal_name_display)
        the_statusbar.add_binding(
            "ordinal",
            StatusBar.SHIFT_BTN_1,
            UnicodeBlockDialog.show_common_dialog,
            refocus=False,
        )
        the_statusbar.add_binding(
            "ordinal",
            StatusBar.SHIFT_BTN_3,
            UnicodeBlockDialog.show_unicode_dialog,
            refocus=False,
        )

    def init_toolbar(self) -> None:
        """Initialize toolbar commands."""
        self.mainwindow.toolbar_button_command("open", self.open_file)
        self.mainwindow.toolbar_button_command("save", self.file.save_file)
        self.mainwindow.toolbar_button_virtual_event("undo", "<<Undo>>")
        self.mainwindow.toolbar_button_virtual_event("redo", "<<Redo>>")
        self.mainwindow.toolbar_button_virtual_event("cut", "<<Cut>>")
        self.mainwindow.toolbar_button_virtual_event("copy", "<<Copy>>")
        self.mainwindow.toolbar_button_virtual_event("paste", "<<Paste>>")
        self.mainwindow.toolbar_button_command(
            "search", show_search_dialog, refocus=False
        )
        self.mainwindow.toolbar_button_command("back", lambda: maintext().go_back())
        self.mainwindow.toolbar_button_right_menu("back", maintext().populate_back_menu)
        self.mainwindow.toolbar_button_command(
            "forward", lambda: maintext().go_forward()
        )
        self.mainwindow.toolbar_button_right_menu(
            "forward", maintext().populate_forward_menu
        )
        self.mainwindow.toolbar_button_command(
            "help", ToplevelDialog.show_manual_page, refocus=False
        )

    def logging_init(self) -> None:
        """Set up basic logger until GUI is ready."""
        if self.args.debug:
            log_level = logging.DEBUG
            console_log_level = logging.DEBUG
            formatter = logging.Formatter(DEBUG_FORMAT, "%H:%M:%S")
        else:
            log_level = logging.INFO
            console_log_level = logging.WARNING
            formatter = logging.Formatter(MESSAGE_FORMAT, "%H:%M:%S")
        logger.setLevel(log_level)
        # Output to console
        console_handler = logging.StreamHandler()
        console_handler.setLevel(console_log_level)
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)

    def logging_add_gui(self) -> None:
        """Add handlers to display log messages via the GUI.

        Assumes mainwindow has created the message_log handler.
        """

        # Message log is approximate GUI equivalent to console output
        if self.args.debug:
            message_log_level = logging.DEBUG
            formatter = logging.Formatter(DEBUG_FORMAT, "%H:%M:%S")
        else:
            message_log_level = logging.INFO
            formatter = logging.Formatter(MESSAGE_FORMAT, "%H:%M:%S")
        self.mainwindow.messagelog.setLevel(message_log_level)
        self.mainwindow.messagelog.setFormatter(formatter)
        logger.addHandler(self.mainwindow.messagelog)

        # Alert is just for errors, e.g. unable to load file
        alert_handler = ErrorHandler()
        alert_handler.setLevel(logging.ERROR)
        alert_handler.setFormatter(formatter)
        logger.addHandler(alert_handler)

    def theme_name_callback(self, value: str) -> None:
        """Callback for when THEME_NAME preference is changed.

        Responsible for starting auto-dark-detection loop for Default theme,
        if theme was not Default at startup."""
        # This copes with old theme names (Dark ,Light, Default) as well as being
        # the setting for which theme to use (selected dark theme, selected light
        # theme, selected theme to match OS dark/light mode)
        if value == "Dark":
            themed_style().theme_use(preferences.get(PrefKey.THEME_NAME_DARK))
        elif value == "Light":
            themed_style().theme_use(preferences.get(PrefKey.THEME_NAME_LIGHT))
        else:  # "Default"
            self.update_theme()

        # After theme loaded, set font
        themed_style().configure(".", font=GLOBAL_FONT_NAME)
        self.mainwindow.toolbar_theme_update()

    def theme_dark_callback(self, value: str) -> None:
        """Callback for when THEME_NAME_DARK preference is changed."""
        self.theme_common_callback(True, value)

    def theme_light_callback(self, value: str) -> None:
        """Callback for when THEME_NAME_LIGHT preference is changed."""
        self.theme_common_callback(False, value)

    def theme_common_callback(self, dark: bool, value: str) -> None:
        """Callback for when THEME_NAME_DARK/LIGHT preference is changed."""
        if themed_style().is_dark_theme() != dark:
            return
        themed_style().theme_use(value)
        # After theme loaded, set font
        themed_style().configure(".", font=GLOBAL_FONT_NAME)
        self.mainwindow.toolbar_theme_update()

    def update_theme(self) -> None:
        """Self-calling method to check OS dark mode on a repeating cycle,
        updating application theme if necessary."""
        if preferences.get(PrefKey.THEME_NAME) == "Default":
            os_mode = darkdetect.theme()
            tk_theme = themed_style().theme_use()

            if os_mode == "Light" and tk_theme in ("black", "equilux"):
                themed_style().theme_use(preferences.get(PrefKey.THEME_NAME_LIGHT))
                self.mainwindow.toolbar_theme_update()
            elif os_mode == "Dark" and tk_theme not in ("black", "equilux"):
                themed_style().theme_use(preferences.get(PrefKey.THEME_NAME_DARK))
                self.mainwindow.toolbar_theme_update()
            root().after(2500, self.update_theme)

    def high_contrast_callback(self, _value: bool) -> None:
        """Callback for when HIGH_CONTRAST preference is changed"""
        # re-display image
        mainimage().show_image()
        # change theme colors for text areas
        for _widget in (maintext(), maintext().peer):
            maintext().theme_set_tk_widget_colors(_widget)


def main() -> None:
    """Main application function."""
    Guiguts().run()


if __name__ == "__main__":
    main()
