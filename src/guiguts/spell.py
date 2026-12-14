"""Spell checking functionality."""

import importlib.resources
import logging
import tkinter as tk
import unicodedata
from collections.abc import Callable
from pathlib import Path
from tkinter import ttk
from typing import Any

import regex as re
from rapidfuzz import process
from rapidfuzz.distance import Levenshtein

from guiguts.checkers import CheckerDialog, CheckerEntry, CheckerMatchType
from guiguts.data import dictionaries
from guiguts.file import ProjectDict, the_file
from guiguts.maintext import FindMatch, maintext
from guiguts.misc_tools import tool_save
from guiguts.preferences import PersistentInt, PersistentString, PrefKey, preferences
from guiguts.utilities import (
    IndexRange,
    IndexRowCol,
    cmd_ctrl_string,
    is_test,
    load_wordfile_into_dict,
    non_text_line,
    process_accel,
)
from guiguts.widgets import Busy, Combobox, ToolTip, mouse_bind

logger = logging.getLogger(__package__)

DEFAULT_DICTIONARY_DIR = importlib.resources.files(dictionaries)

SPELL_CHECK_OK_YES = 0
SPELL_CHECK_OK_NO = 1
SPELL_CHECK_OK_BAD = 2

_THE_SPELL_CHECKER: "SpellChecker | None" = None


class DictionaryNotFoundError(Exception):
    """Raised when no dictionary found to match languages."""

    def __init__(self, language: str) -> None:
        """Initialize Dictionary Not Found Error exception."""
        self.language = language


class SpellingError(FindMatch):
    """Class containing info about spelling error.

    Attributes:
        rowcol: Location of start of word in file.
        count: Number of characters in word.
        word: Word spelt wrongly.
        frequency: Number of occurrences of word.
        bad_word: True if word is in project's bad word list

    """

    def __init__(self, index: IndexRowCol, word: str, bad_word: bool) -> None:
        """Initialize SpellingError class."""
        super().__init__(index, len(word))
        self.word = word
        self.frequency = 0
        self.bad_word = bad_word


class SpellCheckerDialog(CheckerDialog):
    """Spell Checker dialog."""

    manual_page = "Tools_Menu#Spelling"

    no_suggestions = "No suggestions"

    def __init__(self, **kwargs: Any) -> None:
        """Initialize Spell Checker dialog."""

        def add_to_global_dict() -> None:
            """Add current word to global dictionary."""
            current_index = self.current_entry_index()
            if current_index is None:
                return
            checker_entry = self.entries[current_index]
            if checker_entry.text_range:
                word = checker_entry.text.split(maxsplit=1)[0]
                self.add_global_word_callback(word)
                checker = get_spell_checker()
                assert checker is not None
                checker.dictionary[word] = True
            self.remove_entry_current(all_matching=True)

        def add_to_project_dict() -> None:
            """Add current word to project dictionary."""
            current_index = self.current_entry_index()
            if current_index is None:
                return
            checker_entry = self.entries[current_index]
            if checker_entry.text_range:
                self.add_project_word_callback(checker_entry.text.split(maxsplit=1)[0])
            self.remove_entry_current(all_matching=True)

        # Complication because callbacks to add to project/global dictionaries
        # are passed in from outside, but we need "process_command" to call
        # one of them.
        assert "add_project_word_callback" in kwargs
        self.add_project_word_callback = kwargs["add_project_word_callback"]
        del kwargs["add_project_word_callback"]
        assert "add_global_word_callback" in kwargs
        self.add_global_word_callback = kwargs["add_global_word_callback"]
        del kwargs["add_global_word_callback"]
        super().__init__(
            "Spelling Check Results",
            tooltip="\n".join(
                [
                    "Left click: Select & find spelling error",
                    "Right click: Skip spelling error",
                    "Shift Right click: Skip all matching spelling errors",
                    f"{cmd_ctrl_string()}-click: Add spelling to project dictionary",
                    f"Shift {cmd_ctrl_string()}-click: Add spelling to global dictionary",
                ]
            ),
            **kwargs,
        )
        frame = ttk.Frame(self.custom_frame)
        self.custom_frame.columnconfigure(0, weight=1)
        frame.grid(column=0, row=1, sticky="NSW", pady=5)
        frame.columnconfigure(0, weight=10)
        frame.columnconfigure(1, weight=0)
        frame.columnconfigure(2, weight=5)
        frame.columnconfigure(3, weight=3)
        frame.columnconfigure(4, weight=1)
        frame.columnconfigure(5, weight=1)
        ttk.Label(
            frame,
            text="Threshold ≤ ",
        ).grid(column=0, row=0, sticky="EW")
        threshold_spinbox = ttk.Spinbox(
            frame,
            textvariable=PersistentInt(PrefKey.SPELL_THRESHOLD),
            from_=1,
            to=999,
            width=4,
        )
        threshold_spinbox.grid(column=1, row=0, sticky="EW", padx=(0, 10))
        ToolTip(
            threshold_spinbox,
            "Do not show errors that appear more than this number of times",
        )

        def invoke_and_break(evt: tk.Event, button: ttk.Button) -> str:
            """Invoke a button and return "break" to avoid further callbacks."""
            # Don't override default text entry behavior for shortcuts
            if evt.widget.winfo_class() in ("Entry", "TEntry", "TCombobox", "TSpinbox"):
                return ""
            button.invoke()
            return "break"

        def unbind_shifted_shortcut(key: str) -> None:
            """Unbind shifted version of dialog specific Cmd/Ctrl shortcut."""
            for accel in (f"Shift+Cmd/Ctrl+{key}", f"Shift+Cmd/Ctrl+{key.upper()}"):
                _, key_event = process_accel(accel)
                self.bind(key_event, lambda _: None)

        lang = maintext().get_language_list()[0]
        global_dict_button = ttk.Button(
            frame,
            text=f"Add to Global Dict ({lang})",
            command=add_to_global_dict,
        )
        global_dict_button.grid(column=2, row=0, sticky="EW")
        for accel in ("Cmd/Ctrl+a", "Cmd/Ctrl+A"):
            _, key_event = process_accel(accel)
            self.bind(key_event, lambda e: invoke_and_break(e, global_dict_button))
        unbind_shifted_shortcut("a")
        ToolTip(
            global_dict_button,
            f"{cmd_ctrl_string()}+A or Shift-{cmd_ctrl_string()}-click message",
        )
        project_dict_button = ttk.Button(
            frame,
            text="Add to Project Dict",
            command=add_to_project_dict,
        )
        project_dict_button.grid(column=3, row=0, sticky="EW")
        for accel in ("Cmd/Ctrl+p", "Cmd/Ctrl+P"):
            _, key_event = process_accel(accel)
            self.bind(key_event, lambda e: invoke_and_break(e, project_dict_button))
        unbind_shifted_shortcut("p")
        ToolTip(
            project_dict_button,
            f"{cmd_ctrl_string()}+P or {cmd_ctrl_string()}-click message",
        )
        skip_button = ttk.Button(
            frame,
            text="Skip",
            command=lambda: self.remove_entry_current(all_matching=False),
        )
        skip_button.grid(column=4, row=0, sticky="EW")
        for accel in ("Cmd/Ctrl+s", "Cmd/Ctrl+S"):
            _, key_event = process_accel(accel)
            self.bind(key_event, lambda e: invoke_and_break(e, skip_button))
        unbind_shifted_shortcut("s")
        ToolTip(
            skip_button,
            f"{cmd_ctrl_string()}+S or right-click message",
        )
        skip_all_button = ttk.Button(
            frame,
            text="Skip All",
            command=lambda: self.remove_entry_current(all_matching=True),
        )
        skip_all_button.grid(column=5, row=0, sticky="EW")
        for accel in ("Cmd/Ctrl+i", "Cmd/Ctrl+I"):
            _, key_event = process_accel(accel)
            self.bind(key_event, lambda e: invoke_and_break(e, skip_all_button))
        unbind_shifted_shortcut("i")
        ToolTip(
            skip_all_button,
            f"{cmd_ctrl_string()}+I or Shift+right-click message",
        )

        # Add bindings for right-click, because CheckerDialog doesn't add them when
        # the Hide buttons are not displayed
        mouse_bind(self.text, "3", self.remove_entry_by_click)
        mouse_bind(
            self.text,
            "Shift+3",
            lambda event: self.remove_entry_by_click(event, all_matching=True),
        )

        # When we add to global/project dict using (Shift+)Cmd/Ctrl click, we also want to
        # remove all entries from the list, so need to override default checker bindings.
        def select_invoke_and_break(evt: tk.Event, button: ttk.Button) -> str:
            """Select clicked message, then invoke given button and return "break"."""
            self.select_entry_by_click(evt)
            return invoke_and_break(evt, button)

        mouse_bind(
            self.text,
            "Cmd/Ctrl+1",
            lambda evt: select_invoke_and_break(evt, project_dict_button),
        )
        mouse_bind(
            self.text,
            "Cmd/Ctrl+3",
            lambda evt: select_invoke_and_break(evt, project_dict_button),
        )
        mouse_bind(
            self.text,
            "Shift+Cmd/Ctrl+1",
            lambda evt: select_invoke_and_break(evt, global_dict_button),
        )
        mouse_bind(
            self.text,
            "Shift+Cmd/Ctrl+3",
            lambda evt: select_invoke_and_break(evt, global_dict_button),
        )

        sug_frame = ttk.Frame(frame)
        sug_frame.grid(column=0, row=1, columnspan=6, pady=(5, 0), sticky="W")
        sug_frame.columnconfigure(0, weight=5)
        sug_frame.columnconfigure(1, weight=0)
        sug_frame.columnconfigure(2, weight=2)
        sug_frame.columnconfigure(3, weight=2)
        sug_frame.columnconfigure(4, weight=1)
        sug_frame.columnconfigure(5, weight=1)
        self.suggestion_cb = None
        col = 0
        if preferences.get(PrefKey.SPELL_SUGGESTIONS):
            ttk.Label(
                sug_frame,
                text="Suggestions: ",
            ).grid(column=col, row=0, sticky="EW")
            self.suggestion_var = tk.StringVar()
            self.suggestion_cb = ttk.Combobox(
                sug_frame, textvariable=self.suggestion_var
            )
            self.suggestion_cb.grid(column=col + 1, row=0, sticky="EW", padx=(0, 5))
            col += 2

        ttk.Button(
            sug_frame,
            text="Fix",
            command=lambda: self.process_entry_current(all_matching=False),
        ).grid(row=0, column=col, sticky="EW")
        ttk.Button(
            sug_frame,
            text="Fix All",
            command=lambda: self.process_entry_current(all_matching=True),
        ).grid(row=0, column=col + 1, sticky="EW")
        ttk.Button(
            sug_frame,
            text="Fix&Hide",
            command=lambda: self.process_remove_entry_current(all_matching=False),
        ).grid(row=0, column=col + 2, sticky="EW")
        ttk.Button(
            sug_frame,
            text="Fix&Hide All",
            command=lambda: self.process_remove_entry_current(all_matching=True),
        ).grid(row=0, column=col + 3, sticky="EW")

        # Create list of words to be used for suggestions
        # Map lowercased version to cased version so can retrieve cased version
        # after doing a case-insensitive match later
        assert _THE_SPELL_CHECKER is not None
        word_list = list(_THE_SPELL_CHECKER.dictionary.keys()) + list(
            the_file().project_dict.good_words.keys()
        )
        self.suggest_map = {w.lower(): w for w in word_list}
        self.suggest_words = list(self.suggest_map.keys())

    def select_entry_by_index(self, entry_index: int, focus: bool = True) -> None:
        """Overridden to allow suggestions for good spellings."""
        super().select_entry_by_index(entry_index, focus)

        def apply_case_pattern(original: str, corrected: str) -> str:
            """Apply original case pattern to corrected word, with one exception."""
            # If dictionary entry is capitalized (proper noun), keep its case
            if corrected[0].isupper() and corrected[1:].islower():
                return corrected
            # Otherwise apply the original case pattern
            if original.islower():
                return corrected.lower()
            if original.isupper():
                return corrected.upper()
            if len(original) > 1 and original[0].isupper() and original[1:].islower():
                return corrected.capitalize()
            return corrected  # Unknown pattern

        def suggest_with_case(word: str) -> list[str]:
            """Suggest list of matches for word."""
            matches = process.extract(
                word.lower(),
                self.suggest_words,
                scorer=Levenshtein.distance,
                limit=10,
                score_cutoff=3,
            )  # List of (match, score, index)

            # Convert matches back to word's original case pattern
            return [apply_case_pattern(word, self.suggest_map[m[0]]) for m in matches]

        # Only show suggestions if combobox exists (i.e. setting was "on" when dlg was created)
        if self.suggestion_cb is not None:
            word = re.sub(r" \(.+\)$", "", self.selected_text)

            matches = suggest_with_case(word)
            self.suggestion_cb["values"] = matches
            if matches:
                self.suggestion_var.set(matches[0])
            else:
                self.suggestion_var.set(self.no_suggestions)


class SpellChecker:
    """Provides spell check functionality."""

    def __init__(self, default_only: bool = False) -> None:
        """Initialize SpellChecker class.

        Args:
            default_only: If true, do not load user dictionary if there's a default dictionary.

        """
        self.dictionary: dict[str, bool] = {}
        self.language_list = maintext().get_language_list()
        for lang in self.language_list:
            self.add_words_from_language(lang, default_only)

    def do_spell_check(self, project_dict: ProjectDict) -> list[SpellingError]:
        """Spell check the currently loaded file, or just the selected range(s).

        Returns:
            List of spelling errors.

        """
        spelling_errors = []
        spelling_counts: dict[str, int] = {}

        minrow = mincol = maxrow = maxcol = 0
        if sel_ranges := maintext().selected_ranges():
            minrow = sel_ranges[0].start.row
            mincol = sel_ranges[0].start.col
            maxrow = sel_ranges[-1].end.row
            maxcol = sel_ranges[-1].end.col
        column_selection = len(sel_ranges) > 1
        for line, line_num in maintext().get_lines():
            # Handle doing selection only
            if sel_ranges:
                # If haven't reached the line range, skip
                if line_num < minrow:
                    continue
                # If past the line range, stop
                if line_num > maxrow:
                    break
                # Clear the columns outside the selection
                if column_selection or line_num == minrow:
                    line = mincol * " " + line[mincol:]
                if column_selection or line_num == maxrow:
                    line = line[:maxcol]

            # Don't spellcheck page separators, etc.
            if non_text_line(line):
                continue

            # Mask HTML code, like `<span...>`, `</div>`, etc. (to preserve columns)
            line = re.sub(r"<[^>]*", lambda m: "." * len(m.group()), line)

            words = re.split(r"[^\p{Alnum}\p{Mark}'’]", line)
            next_col = 0
            for word in words:
                col = next_col
                next_col = col + len(word) + 1
                if word:
                    spell_check_result = self.spell_check_word(word, project_dict)

                    # If word has leading straight apostrophe, it might be
                    # open single quote; trim it and check again
                    if spell_check_result == SPELL_CHECK_OK_NO and word.startswith("'"):
                        word = word[1:]
                        col += 1
                        spell_check_result = self.spell_check_word(word, project_dict)

                    # If trailing straight/curly apostrophe, it might be
                    # close single quote; trim it and check again
                    if spell_check_result == SPELL_CHECK_OK_NO and re.search(
                        r"['’]$", word
                    ):
                        word = word[:-1]
                        spell_check_result = self.spell_check_word(word, project_dict)

                    # If not found in dictionary, and word is not now empty
                    # or only consisting of single quotes, add it to errors list
                    if spell_check_result != SPELL_CHECK_OK_YES and not re.fullmatch(
                        r"['’]*", word
                    ):
                        spelling_errors.append(
                            SpellingError(
                                IndexRowCol(line_num, col),
                                word,
                                spell_check_result == SPELL_CHECK_OK_BAD,
                            )
                        )
                        try:
                            spelling_counts[word] += 1
                        except KeyError:
                            spelling_counts[word] = 1
        # Now all spelling errors have been found, update the frequency of each one
        for spelling in spelling_errors:
            spelling.frequency = spelling_counts[spelling.word]
        return spelling_errors

    def spell_check_word(self, word: str, project_dict: ProjectDict) -> int:
        """Spell check the given word.

        Allows things like numbers, years, decades, etc.

        Args:
            word: Word to be checked.
            project_dict: Project dictionary to also be used when checking

        Returns:
            SPELL_CHECK_OK_BAD if word is in the bad_words list
            SPELL_CHECK_OK_YES if word is in dictionary
            SPELL_CHECK_OK_NO if neither (wrong spelling)

        """
        word_status = self.spell_check_word_apos(word, project_dict)
        # If it's a bad word or in the dictionary, we're done
        if word_status in (SPELL_CHECK_OK_BAD, SPELL_CHECK_OK_YES):
            return word_status

        # Some languages use l', quest', etc., before word.
        # Accept if the "prefix" and the remainder are both good.
        # Prefix can be with or without apostrophe, but dictionary
        # is safer if prefix has apostrophe to avoid prefix being
        # accepted it it is used as a standalone word.
        match = re.match(r"(?P<prefix>\w+)['’](?P<remainder>\w+)", word)
        if (
            match is not None
            and self.spell_check_word_apos(match.group("remainder"), project_dict)
            == SPELL_CHECK_OK_YES
            and (
                self.spell_check_word_apos(match.group("prefix"), project_dict)
                == SPELL_CHECK_OK_YES
                or self.spell_check_word_apos(match.group("prefix") + "'", project_dict)
                == SPELL_CHECK_OK_YES
                or self.spell_check_word_apos(match.group("prefix") + "’", project_dict)
                == SPELL_CHECK_OK_YES
            )
        ):
            return SPELL_CHECK_OK_YES

        # Now check numbers
        if (
            # word is all digits
            re.fullmatch(r"\d+", word)
            # ...1st, ...21st, ...31st, etc
            or re.fullmatch(r"(\d*[02-9])?1st", word, flags=re.IGNORECASE)
            # ...2nd, ...22nd, ...32nd, etc (also 2d, 22d, etc)
            or re.fullmatch(r"(\d*[02-9])?2n?d", word, flags=re.IGNORECASE)
            # ...3rd, ...23rd, ...33rd, etc (also 3d, 33d, etc)
            or re.fullmatch(r"(\d*[02-9])?3r?d", word, flags=re.IGNORECASE)
            # ...0th, ...4th, ...5th, etc
            or re.fullmatch(r"\d*[04-9]th", word, flags=re.IGNORECASE)
            # ...11th, ...12th, ...13th
            or re.fullmatch(r"\d*1[123]th", word, flags=re.IGNORECASE)
        ):
            return SPELL_CHECK_OK_YES

        # Allow decades/years
        if (
            # e.g. '20s or 20s (abbreviation for 1820s)
            re.fullmatch(r"['’]?\d\ds", word)
            # e.g. '62 (abbreviation for 1862)
            or re.fullmatch(r"['’]\d\d", word)
            # e.g. 1820s
            or re.fullmatch(r"1\d{3}s", word)
        ):
            return SPELL_CHECK_OK_YES

        # Allow abbreviations for shillings and pence (not pounds
        # because 20l is common scanno for the number 201)
        # e.g. 15s or 6d (up to 2 digits of old English shillings and pence)
        if re.fullmatch(r"\d{1,2}[sd]", word):
            return SPELL_CHECK_OK_YES

        # <sc> DP markup
        if re.fullmatch(r"sc", word, flags=re.IGNORECASE):
            return SPELL_CHECK_OK_YES

        return SPELL_CHECK_OK_NO

    def spell_check_word_apos(self, word: str, project_dict: ProjectDict) -> int:
        """Spell check the given word.

        Copes with straight or curly apostrophes.

        Args:
            word: Word to be checked.
            project_dict: Project dictionary to also be used when checking

        Returns:
            SPELL_CHECK_OK_BAD if word is in the bad_words list
            SPELL_CHECK_OK_YES if word is in dictionary
            SPELL_CHECK_OK_NO if neither (wrong spelling)

        """
        word_status = self.spell_check_word_case(word, project_dict)
        # If it's a bad word or in the dictionary, we're done
        if word_status in (SPELL_CHECK_OK_BAD, SPELL_CHECK_OK_YES):
            return word_status

        # Otherwise, try swapping apostrophes if there are any, and re-check
        if "'" in word:
            word = re.sub(r"'", r"’", word)
        elif "’" in word:
            word = re.sub(r"’", r"'", word)
        else:
            return word_status
        return self.spell_check_word_case(word, project_dict)

    def spell_check_word_case(self, word: str, project_dict: ProjectDict) -> int:
        """Spell check word, allowing for differences of case.

        Check same case, lower case, or title case (e.g. LONDON matches London)
        Can't just do case-insensitive check because we don't want "london" to be OK.

        Args:
            word: Word to be checked.
            project_dict: Project dictionary to also be used when checking

        Returns:
            SPELL_CHECK_OK_BAD if word is in the bad_words list
            SPELL_CHECK_OK_YES if word is in dictionary
            SPELL_CHECK_OK_NO if neither (wrong spelling)

        """
        # Check if word is a bad word - case must match for bad words
        if word in project_dict.bad_words:
            return SPELL_CHECK_OK_BAD

        lower_word = word.lower()
        if lower_word == word:
            lower_word = ""
        # Caution converting to title case - we want "LONDON" to match "London",
        # but we don't want "london" to match London, so leave first letter case
        # as-is, and lowercase the rest
        if len(word) > 1:
            title_word = word[0:1] + word[1:].lower()
            if title_word == word:
                title_word = ""
        else:
            title_word = ""

        # Now check global & project dictionaries for good words
        for dictionary in (self.dictionary, project_dict.good_words):
            if (
                word in dictionary
                or (lower_word and lower_word in dictionary)
                or (title_word and title_word in dictionary)
            ):
                return SPELL_CHECK_OK_YES

        return SPELL_CHECK_OK_NO

    def add_words_from_language(self, lang: str, default_only: bool) -> None:
        """Add dictionary words for given language.

        Attempts to load default and optionally user dictionaries.
        Outputs warning if default dictionary doesn't exist.
        Raises DictionaryNotFoundError exception if neither dictionary exists.

        Args:
            lang: Language to be loaded.
            default_only: If default dictionary exists, just load it not user dictionary.

        """
        if not lang:  # No language --> empty dictionary
            return
        path = DEFAULT_DICTIONARY_DIR.joinpath(f"dict_{lang}_default.txt")
        words_loaded = load_wordfile_into_dict(path, self.dictionary)
        if not words_loaded:
            logger.warning(f"No default dictionary for language {lang}")

        # Don't load user dictionary if testing or it will skew results
        if not is_test():
            path = Path(preferences.prefsdir, f"dict_{lang}_user.txt")
            # If no default dictionary, or if default_only is False, add user dictionary too
            if (not words_loaded or not default_only) and load_wordfile_into_dict(
                path, self.dictionary
            ):
                words_loaded = True
            if not words_loaded:  # Neither default nor user dictionary exist
                raise DictionaryNotFoundError(lang)


def get_spell_checker() -> SpellChecker | None:
    """Avoid duplicate spell checker by returning a SpellChecker object to
    calling tool/application.

    Returns:
        A SpellChecker object if required dictionary present, otherwise None

    """
    global _THE_SPELL_CHECKER

    # If we already have a spell checker with the wrong languages, delete it
    if (
        _THE_SPELL_CHECKER is not None
        and _THE_SPELL_CHECKER.language_list != maintext().get_language_list()
    ):
        _THE_SPELL_CHECKER = None
    if _THE_SPELL_CHECKER is None:
        try:
            _THE_SPELL_CHECKER = SpellChecker()
        except DictionaryNotFoundError as exc:
            logger.error(f"Dictionary not found for language: {exc.language}")
            return None
    return _THE_SPELL_CHECKER


def process_suggestion(checker_entry: CheckerEntry) -> None:
    """Process the Spellcheck suggestion."""
    if checker_entry.text_range is None:
        return
    start_mark = SpellCheckerDialog.mark_from_rowcol(checker_entry.text_range.start)
    end_mark = SpellCheckerDialog.mark_from_rowcol(checker_entry.text_range.end)
    word = re.sub(r" \(.+\)$", "", checker_entry.text)
    match_text = maintext().get(start_mark, end_mark)
    dialog: SpellCheckerDialog | None = SpellCheckerDialog.get_dialog()
    assert dialog is not None
    replacement_text = dialog.suggestion_var.get()
    if word != match_text or replacement_text == dialog.no_suggestions:
        return
    maintext().replace(start_mark, end_mark, replacement_text)


def spell_check(
    project_dict: ProjectDict,
    add_project_word_callback: Callable[[str], None],
    add_global_word_callback: Callable[[str], None],
) -> None:
    """Spell check the currently loaded file."""
    if not tool_save():
        return

    checker = get_spell_checker()
    if checker is None:
        return
    bad_spellings = checker.do_spell_check(project_dict)

    checker_dialog = SpellCheckerDialog.show_dialog(
        rerun_command=lambda: spell_check(
            project_dict,
            add_project_word_callback,
            add_global_word_callback,
        ),
        process_command=process_suggestion,
        show_hide_buttons=False,
        show_process_buttons=False,
        switch_focus_when_clicked=False,
        sort_custom_label="Freq",
        add_project_word_callback=add_project_word_callback,
        add_global_word_callback=add_global_word_callback,
    )

    # Construct opening line describing the search
    sel_only = " (selected text only)" if len(maintext().selected_ranges()) > 0 else ""
    checker_dialog.add_header("Start of Spelling Check" + sel_only, "")

    threshold = preferences.get(PrefKey.SPELL_THRESHOLD)
    for spelling in bad_spellings:
        if spelling.frequency > threshold:
            continue
        end_rowcol = IndexRowCol(
            maintext().index(spelling.rowcol.index() + f"+{spelling.count}c")
        )
        bad_str = " ***" if spelling.bad_word else ""
        checker_dialog.add_entry(
            f"{spelling.word} ({spelling.frequency})" + bad_str,
            IndexRange(spelling.rowcol, end_rowcol),
        )
        # Sort by frequency in descending order
        checker_dialog.entries[-1].custom_data = -spelling.frequency
    checker_dialog.display_entries()


class LanguageFinderDialog(CheckerDialog):
    """HTML Language Finder dialog."""

    manual_page = "Tools_Menu#LanguageFinder"

    def __init__(self, **kwargs: Any) -> None:
        """Initialize Language Finder dialog."""
        super().__init__(
            "Language Finder Results",
            tooltip="\n".join(
                [
                    "Left click: Select & find word",
                    "Right click: Remove word from list",
                    "Shift Right click: Remove all matching words",
                    f"{cmd_ctrl_string()}-click: Add language markup to word",
                    f"Shift {cmd_ctrl_string()}-click: Add language markup to all matching words",
                ]
            ),
            **kwargs,
        )
        ttk.Label(self.custom_frame, text="Exclude: ").grid(row=0, column=0)
        self.exclude_combo = Combobox(
            self.custom_frame,
            PrefKey.LANGUAGE_FINDER_EXCLUDE_HISTORY,
            textvariable=PersistentString(PrefKey.LANGUAGE_FINDER_EXCLUDE),
        )
        self.exclude_combo.grid(row=0, column=1)
        ttk.Label(self.custom_frame, text="Include: ").grid(
            row=0, column=2, padx=(10, 0)
        )
        self.include_combo = Combobox(
            self.custom_frame,
            PrefKey.LANGUAGE_FINDER_INCLUDE_HISTORY,
            textvariable=PersistentString(PrefKey.LANGUAGE_FINDER_INCLUDE),
        )
        self.include_combo.grid(row=0, column=3)
        merge_btn = ttk.Button(
            self.custom_frame, text="Merge Spans", command=self.merge_language_spans
        )
        self.custom_frame.columnconfigure(4, weight=1)
        merge_btn.grid(row=0, column=4, sticky="E")

    def merge_language_spans(self) -> None:
        """Merge adjacent spans having the first "include" language.

        Spans may be separated by whitespace and/or punctuation.
        """
        Busy.busy()
        lang = preferences.get(PrefKey.LANGUAGE_FINDER_INCLUDE).strip().split("+")[0]
        text = maintext().get("1.0", "end-1c")

        span_re = re.compile(
            rf"""<span\b(?=[^>]*\blang\s*=\s*(?:"{re.escape(lang)}"|
            '{re.escape(lang)}'))[^>]*>.*?</span>""",
            re.IGNORECASE | re.DOTALL | re.VERBOSE,
        )
        spans = list(span_re.finditer(text))

        def is_mergeable(gap: str) -> bool:
            """Return True if the gap contains only whitespace/punctuation."""
            return all(
                char.isspace() or unicodedata.category(char).startswith("P")
                for char in gap
            )

        # Identify groups of consecutive spans to merge.
        deletions: list[tuple[int, int]] = []
        i = 0

        while i < len(spans):
            j = i + 1

            while j < len(spans):
                gap = text[spans[j - 1].end() : spans[j].start()]
                if not is_mergeable(gap):
                    break
                j += 1

            if j - i > 1:
                # Remove closing tags of all but the last span,
                # and opening tags of all but the first span.
                for k in range(i, j - 1):
                    deletions.append((spans[k].end() - len("</span>"), spans[k].end()))
                    next_span = spans[k + 1]
                    deletions.append(
                        (
                            next_span.start(),
                            next_span.start() + next_span.group().find(">") + 1,
                        )
                    )

            i = j

        # Apply deletions backwards to preserve character offsets.
        maintext().undo_block_begin()
        for start, end in reversed(deletions):
            start_index = maintext().index(f"1.0 + {start} chars")
            end_index = maintext().index(f"1.0 + {end} chars")
            maintext().delete(start_index, end_index)
        Busy.unbusy()


class LanguageFinder:
    """HTML Language Finder."""

    def __init__(self) -> None:
        """Initialize HTML Language Finder."""
        self.dialog = LanguageFinderDialog.show_dialog(
            rerun_command=self.run,
            match_on_highlight=CheckerMatchType.HIGHLIGHT,
            show_process_buttons=False,
            process_command=self.add_markup,
        )

        # Taken from CheckerDialog
        fix_btn = ttk.Button(
            self.dialog.message_controls_frame,
            text="Add Markup",
            command=lambda: self.dialog.process_entry_current(all_matching=False),
        )
        fix_btn.grid(row=0, column=2, sticky="NSEW")
        ToolTip(
            fix_btn, f"Add language markup round word ({cmd_ctrl_string()} left-click)"
        )
        fixall_btn = ttk.Button(
            self.dialog.message_controls_frame,
            text="Add to Matching",
            command=lambda: self.dialog.process_entry_current(all_matching=True),
        )
        fixall_btn.grid(row=0, column=3, sticky="NSEW")
        ToolTip(
            fixall_btn,
            f"Add language markup round all occurrences of word (Shift {cmd_ctrl_string()} left-click)",
        )
        fixrem_btn = ttk.Button(
            self.dialog.message_controls_frame,
            text="Add&Hide",
            command=lambda: self.dialog.process_remove_entry_current(
                all_matching=False
            ),
        )
        fixrem_btn.grid(row=0, column=4, sticky="NSEW")
        ToolTip(
            fixrem_btn,
            f"Add language markup & hide message ({cmd_ctrl_string()} right-click)",
        )
        fixremall_btn = ttk.Button(
            self.dialog.message_controls_frame,
            text="Add&Hide Matching",
            command=lambda: self.dialog.process_remove_entry_current(all_matching=True),
        )
        fixremall_btn.grid(row=0, column=5, sticky="NSEW")
        ToolTip(
            fixremall_btn,
            f"Add language markup & hide all matching selected word (Shift {cmd_ctrl_string()} right-click)",
        )

    def run(self) -> None:
        """Do the actual check and add messages to the dialog."""
        self.dialog.reset()
        self.dialog.update_count_label(working=True)
        # Create string of excluded/included language(s) in standard format, e.g. "en+de"/"fr"
        lang_exclude = preferences.get(PrefKey.LANGUAGE_FINDER_EXCLUDE)
        if lang_exclude:
            self.dialog.exclude_combo.add_to_history(lang_exclude)
        exclude_lang = "+".join(
            [lang for lang in re.split(r"\W", lang_exclude) if lang]
        )
        lang_include = preferences.get(PrefKey.LANGUAGE_FINDER_INCLUDE)
        if lang_include:
            self.dialog.include_combo.add_to_history(lang_include)
        include_lang = "+".join(
            [lang for lang in re.split(r"\W", lang_include) if lang]
        )
        if not lang_include:
            logger.error("Include lanuage list cannot be empty")
            self.dialog.display_entries(complete_msg=False)
            self.dialog.lift()
            return
        # Create exclude/include spellcheckers
        saved_langs = "+".join(maintext().get_language_list())
        maintext().set_languages(exclude_lang)
        try:
            checker_exclude = SpellChecker(default_only=True)
        except DictionaryNotFoundError as exc:
            logger.error(f"Dictionary not found for language: {exc.language}")
            self.dialog.display_entries(complete_msg=False)
            self.dialog.lift()
            return
        maintext().set_languages(include_lang)
        try:
            checker_include = SpellChecker(default_only=True)
        except DictionaryNotFoundError as exc:
            logger.error(f"Dictionary not found for language: {exc.language}")
            self.dialog.display_entries(complete_msg=False)
            self.dialog.lift()
            return
        maintext().set_languages(saved_langs)
        # Get list of spellings not in excluded languages (e.g. "en") dictionaries
        no_project_dict = ProjectDict()
        potentials: list[SpellingError] = checker_exclude.do_spell_check(
            no_project_dict
        )
        # For each such word, check if it is included languages (e.g. "fr") dictionaries
        found: list[SpellingError] = []
        found_counts: dict[str, int] = {}
        for potential in potentials:
            spell_check_result = checker_include.spell_check_word(
                potential.word, no_project_dict
            )
            if spell_check_result == SPELL_CHECK_OK_YES:
                found.append(
                    SpellingError(
                        potential.rowcol,
                        potential.word,
                        False,
                    )
                )
                try:
                    found_counts[potential.word] += 1
                except KeyError:
                    found_counts[potential.word] = 1

        for spelling in found:
            end_rowcol = IndexRowCol(
                maintext().index(spelling.rowcol.index() + f"+{spelling.count}c")
            )
            self.dialog.add_entry(
                f"{spelling.word} ({found_counts[spelling.word]})",
                IndexRange(spelling.rowcol, end_rowcol),
            )
        self.dialog.display_entries()

    def add_markup(self, checker_entry: CheckerEntry) -> None:
        """Add markup around the word."""
        if checker_entry.text_range is None:
            return
        start_mark = LanguageFinderDialog.mark_from_rowcol(
            checker_entry.text_range.start
        )
        end_mark = LanguageFinderDialog.mark_from_rowcol(checker_entry.text_range.end)
        lang_include = (
            preferences.get(PrefKey.LANGUAGE_FINDER_INCLUDE).strip().split("+")[0]
        )
        maintext().undo_block_begin()
        maintext().insert(end_mark, "</span>")
        maintext().insert(start_mark, f'<span lang="{lang_include}">')
