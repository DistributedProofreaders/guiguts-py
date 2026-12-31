"""Tools relating to HTML."""

import contextlib
import gzip
import io
import json
import logging
import os
import platform
import shutil
import subprocess
import threading
import tkinter as tk
import webbrowser
import xml.sax
import zipfile
from collections.abc import Callable
from enum import StrEnum
from html.parser import HTMLParser
from importlib.metadata import version
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any, ClassVar
from urllib.parse import urlsplit

import regex as re
import requests
import roman
from PIL import Image, ImageTk, UnidentifiedImageError

from guiguts.checkers import CheckerDialog, CheckerEntry, CheckerEntrySeverity
from guiguts.file import the_file
from guiguts.html_convert import make_anchor_id
from guiguts.maintext import HighlightTag, maintext, menubar_metadata
from guiguts.page_details import (
    STYLE_ARABIC,
    STYLE_ROMAN,
    PageDetail,
    PageDetails,
)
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
    folder_dir_str,
    is_windows,
    make_anchor,
    sound_bell,
)
from guiguts.widgets import (
    Busy,
    Combobox,
    FileDialog,
    ToolTip,
    ToplevelDialog,
    TreeviewList,
    grab_focus,
    mouse_bind,
)

logger = logging.getLogger(__package__)

IMAGE_THUMB_SIZE = 200
RETURN_ARROW = "⏎"
EM_PX = 16.0  # 16 pixels per em
LAND_X = 4  # Common landscape screen ratio
LAND_Y = 3
SEP_CHAR = "―"


class ImageDialogType(StrEnum):
    """Enum class to store image dialog types - use dialog title as value."""

    AUTO_ILLUS = "Auto-Illustrations"
    ADD_ILLUS = "HTML Images"
    EDIT_ILLUS = "Edit Alt Text/Role"


class HTMLImageBaseDialog(ToplevelDialog):
    """Dialog for inserting image markup into HTML."""

    manual_page = ""

    def __init__(self, dlg_type: ImageDialogType) -> None:
        """Initialize HTML Image dialog.

        Args:
            dlg_type: Which type of dialog this is

        """
        super().__init__(str(dlg_type))

        self.image: Image.Image | None = None
        self.imagetk: ImageTk.PhotoImage | None = None
        self.width = 0
        self.height = 0
        self.illo_range: IndexRange | None = None
        self.mark_img_start = HTMLImageEditDialog.get_dlg_name() + "ImgStart"
        self.mark_img_end = HTMLImageEditDialog.get_dlg_name() + "ImgEnd"
        self.mark_alt_start = HTMLImageEditDialog.get_dlg_name() + "AltStart"
        self.mark_alt_end = HTMLImageEditDialog.get_dlg_name() + "AltEnd"
        self.mark_pres_start = HTMLImageEditDialog.get_dlg_name() + "PresStart"
        self.mark_pres_end = HTMLImageEditDialog.get_dlg_name() + "PresEnd"

        for r in (0, 5):
            self.top_frame.rowconfigure(r, weight=0)
        self.top_frame.rowconfigure(
            3 if dlg_type == ImageDialogType.EDIT_ILLUS else 1, weight=1
        )

        # File
        file_frame = ttk.LabelFrame(self.top_frame, text="File", padding=2)
        file_frame.grid(row=0, column=0, sticky="NSEW")
        file_frame.columnconfigure(0, weight=1)
        file_name_frame = ttk.Frame(file_frame)
        file_name_frame.grid(row=0, column=0, sticky="NSEW")
        file_name_frame.columnconfigure(0, weight=1)
        self.filename_textvariable = tk.StringVar(self, "")
        self.fn_entry = ttk.Entry(
            file_name_frame,
            textvariable=self.filename_textvariable,
        )
        self.fn_entry.grid(row=0, column=0, sticky="EW", padx=(0, 2))
        if dlg_type != ImageDialogType.EDIT_ILLUS:
            ttk.Button(
                file_name_frame,
                text="Browse...",
                command=self.choose_file,
            ).grid(row=0, column=1, sticky="NSEW")

        # Buttons to see prev/next file & whether decorative-only
        file_btn_frame = ttk.Frame(file_frame)
        file_btn_frame.grid(row=1, column=0, pady=(3, 0))
        file_btn_frame.columnconfigure(0, weight=1, uniform="uniimg")
        file_btn_frame.columnconfigure(1, weight=1, uniform="uniimg")
        if dlg_type != ImageDialogType.EDIT_ILLUS:
            ttk.Button(
                file_btn_frame,
                text="Prev File",
                command=lambda: self.next_file(reverse=True),
            ).grid(row=0, column=0, padx=2)
            ttk.Button(
                file_btn_frame,
                text="Next File",
                command=lambda: self.next_file(reverse=False),
            ).grid(row=0, column=1, padx=(2, 0))

        file_chk_frame = ttk.Frame(file_frame)
        file_chk_frame.grid(row=2, column=0, pady=(3, 0))
        deco = ttk.Checkbutton(
            file_chk_frame,
            text="Decorative only",
            variable=PersistentBoolean(PrefKey.HTML_IMAGE_DECORATIVE_ONLY),
        )
        deco.grid(row=0, column=0, padx=(0, 10))
        ToolTip(
            deco, "Image is decorative and should not be announced by screen readers"
        )
        if dlg_type != ImageDialogType.EDIT_ILLUS:
            hr = ttk.Checkbutton(
                file_chk_frame,
                text="Horizontal rule",
                variable=PersistentBoolean(PrefKey.HTML_IMAGE_EMBELLISHED_HR),
                command=self.hr_update,
            )
            hr.grid(row=0, column=1, padx=(10, 0))
            ToolTip(hr, "Use <hr> element rather than <img> for horizontal rule")
            file_chk_frame.columnconfigure(0, weight=1, uniform="uniimg")
            file_chk_frame.columnconfigure(1, weight=1, uniform="uniimg")

        # Label to display thumbnail of image - allocate a
        # square space the same width as the filename frame
        frame_width = 280
        thumbnail_frame = ttk.LabelFrame(self.top_frame, text="Thumbnail")
        thumbnail_frame.grid(row=1, column=0, sticky="NSEW")
        thumbnail_frame.columnconfigure(0, minsize=frame_width, weight=1)
        thumbnail_frame.rowconfigure(0, minsize=frame_width, weight=1)
        self.thumbnail = ttk.Label(thumbnail_frame, justify=tk.CENTER)
        self.thumbnail.grid(row=0, column=0)
        self.thumbsize = frame_width - 10

        # Caption text
        if dlg_type != ImageDialogType.EDIT_ILLUS:
            caption_frame = ttk.LabelFrame(
                self.top_frame, text="Caption text", padding=2
            )
            caption_frame.grid(row=2, column=0, sticky="NSEW")
            caption_frame.columnconfigure(0, weight=1)
            self.caption_textvariable = tk.StringVar(self, "")
            self.wcaption_text = ttk.Entry(
                caption_frame,
                textvariable=self.caption_textvariable,
            )
            self.wcaption_text.grid(row=0, column=0, sticky="NSEW")
            self.wcaption_chk = ttk.Checkbutton(
                caption_frame,
                text="Use <p> markup for caption",
                variable=PersistentBoolean(PrefKey.HTML_IMAGE_CAPTION_P),
            )
            self.wcaption_chk.grid(row=2, column=0, sticky="NS")

        # Alt text
        alt_frame = ttk.LabelFrame(self.top_frame, text="Alt text", padding=2)
        alt_frame.grid(row=3, column=0, sticky="NSEW")
        alt_frame.columnconfigure(0, weight=1)
        alt_frame.rowconfigure(0, weight=1)
        scrollbar = ttk.Scrollbar(alt_frame, orient="vertical")
        self.walt_text = tk.Text(
            alt_frame,
            yscrollcommand=scrollbar.set,
            height=3,
            width=20,
            wrap="word",
            background=maintext()["background"],
            foreground=maintext()["foreground"],
            font=maintext()["font"],
            insertwidth=maintext().cget("insertwidth"),
            insertbackground=maintext().cget("insertbackground"),
            insertborderwidth=maintext().cget("insertborderwidth"),
        )
        scrollbar.config(command=self.walt_text.yview)
        self.walt_text.grid(row=0, column=0, sticky="NSEW")
        scrollbar.grid(row=0, column=1, sticky="NS")

        # Geometry
        if dlg_type != ImageDialogType.EDIT_ILLUS:
            geom_frame = ttk.LabelFrame(self.top_frame, padding=2, text="Geometry")
            geom_frame.grid(row=4, column=0, pady=(5, 0), sticky="NSEW")
            geom_frame.columnconfigure(0, weight=1)
            width_height_frame = ttk.Frame(geom_frame)
            width_height_frame.grid(row=0, column=0)
            width_height_frame.columnconfigure(0, weight=1)
            self.image_width = 0
            self.image_height = 0

            def width_updated(new_value: str) -> bool:
                """Use validation routine for width box to update height box."""
                self.height_textvariable.set(self.get_height_from_width(new_value))
                return True

            ttk.Label(width_height_frame, text="Width").grid(row=0, column=0, padx=4)
            self.width_textvariable = tk.StringVar(self, "")
            self.wwidth = ttk.Entry(
                width_height_frame,
                textvariable=self.width_textvariable,
                width=8,
                validate="all",
                validatecommand=(self.register(width_updated), "%P"),
            )
            self.wwidth.grid(row=0, column=1, sticky="NSEW", padx=(4, 10))
            ttk.Label(width_height_frame, text="Height").grid(
                row=0, column=2, padx=(10, 4)
            )
            self.height_textvariable = tk.StringVar(self, "")
            self.wheight = ttk.Entry(
                width_height_frame,
                textvariable=self.height_textvariable,
                width=8,
                state=tk.DISABLED,
            )
            self.wheight.grid(row=0, column=3, sticky="NSEW", padx=4)

            unit_frame = ttk.Frame(geom_frame)
            unit_frame.grid(row=1, column=0, pady=5)
            unit_textvariable = PersistentString(PrefKey.HTML_IMAGE_UNIT)
            self.wrp = ttk.Radiobutton(
                unit_frame,
                text="%",
                variable=unit_textvariable,
                value="%",
                command=self.update_geometry_fields,
            )
            self.wrp.grid(row=0, column=4, sticky="NSEW", padx=10)
            self.wre = ttk.Radiobutton(
                unit_frame,
                text="em",
                variable=unit_textvariable,
                value="em",
                command=self.update_geometry_fields,
            )
            self.wre.grid(row=0, column=5, sticky="NSEW", padx=10)
            self.wrx = ttk.Radiobutton(
                unit_frame,
                text="px",
                variable=unit_textvariable,
                value="px",
                command=self.update_geometry_fields,
            )
            self.wrx.grid(row=0, column=6, sticky="NSEW", padx=10)

            self.file_info_textvariable = tk.StringVar(self, "")
            ttk.Label(
                geom_frame, text="", textvariable=self.file_info_textvariable
            ).grid(row=2, column=0)
            self.max_width_textvariable = tk.StringVar(self, "")
            ttk.Label(
                geom_frame, text="", textvariable=self.max_width_textvariable
            ).grid(row=3, column=0)
            self.override_checkbutton = ttk.Checkbutton(
                geom_frame,
                text="Override % with 100% in epub",
                variable=PersistentBoolean(PrefKey.HTML_IMAGE_OVERRIDE_EPUB),
            )
            self.override_checkbutton.grid(row=4, column=0, sticky="NS")
            # Dummy placeholder label for when above checkbutton is ungridded
            ttk.Label(geom_frame, width=0, text="").grid(
                row=4, column=1, sticky="NS", pady=3
            )

            # Alignment
            align_frame = ttk.LabelFrame(self.top_frame, padding=2, text="Alignment")
            align_frame.grid(row=5, column=0, pady=(5, 0), sticky="NSEW")
            align_frame.columnconfigure(0, weight=1)
            align_frame.columnconfigure(1, weight=1)
            align_frame.columnconfigure(2, weight=1)
            align_textvariable = PersistentString(PrefKey.HTML_IMAGE_ALIGNMENT)
            self.wal = ttk.Radiobutton(
                align_frame,
                text="Left",
                variable=align_textvariable,
                value="left",
            )
            self.wal.grid(row=0, column=0, sticky="NSW", padx=10)
            self.wac = ttk.Radiobutton(
                align_frame,
                text="Center",
                variable=align_textvariable,
                value="center",
            )
            self.wac.grid(row=0, column=1, sticky="NSW", padx=10)
            self.war = ttk.Radiobutton(
                align_frame,
                text="Right",
                variable=align_textvariable,
                value="right",
            )
            self.war.grid(row=0, column=2, sticky="NSW", padx=10)

        # Buttons to Find illos and Convert to HTML
        btn_frame = ttk.Frame(self.top_frame, padding=2)
        btn_frame.grid(row=6, column=0, pady=(5, 0))
        markup_string = (
            "<img>" if dlg_type == ImageDialogType.EDIT_ILLUS else "[Illustration]"
        )
        if dlg_type in ImageDialogType.AUTO_ILLUS:
            ttk.Checkbutton(
                btn_frame,
                text="Always Find First [Illustration] in file",
                variable=PersistentBoolean(PrefKey.HTML_IMAGE_FIND_FIRST),
            ).grid(row=0, column=0, columnspan=3, pady=(0, 3))
        ttk.Button(
            btn_frame,
            text=(
                "Convert to HTML"
                if dlg_type == ImageDialogType.AUTO_ILLUS
                else (
                    "Insert Markup"
                    if dlg_type == ImageDialogType.ADD_ILLUS
                    else "Update Markup"
                )
            ),
            command=self.do_markup,
        ).grid(row=1, column=0, sticky="NSEW", padx=2)

        self.hr_update()

        if dlg_type in (ImageDialogType.AUTO_ILLUS, ImageDialogType.EDIT_ILLUS):
            ttk.Button(
                btn_frame,
                text="Convert & Find Next",
                command=self.convert_and_advance,
            ).grid(row=1, column=1, sticky="NSEW", padx=2)
            ttk.Button(
                btn_frame,
                text=f"Find Next {markup_string}",
                command=self.generic_advance,
            ).grid(row=1, column=2, sticky="NSEW", padx=2)
            for col in range(2):
                btn_frame.columnconfigure(col, uniform="btn_frame")

        self.generic_advance()

    def generic_advance(self) -> None:
        """Advance to next markup & load file appropriately for dialog type."""
        if isinstance(self, HTMLImageAutoDialog):
            self.find_illo_markup()
        elif isinstance(self, HTMLImageEditDialog):
            self.find_html_img_markup(load=True)
        else:
            self.choose_file()

    def hr_update(self) -> None:
        """Update widgets' states based on HR flag."""
        if isinstance(self, HTMLImageEditDialog):
            return
        state = (
            tk.DISABLED
            if preferences.get(PrefKey.HTML_IMAGE_EMBELLISHED_HR)
            else tk.ACTIVE
        )
        for wgt in (
            self.wcaption_text,
            self.wcaption_chk,
            self.wwidth,
            self.wheight,
            self.wrp,
            self.wre,
            self.wrx,
            self.override_checkbutton,
            self.wal,
            self.wac,
            self.war,
        ):
            wgt["state"] = state
        self.walt_text["state"] = (
            tk.DISABLED
            if preferences.get(PrefKey.HTML_IMAGE_EMBELLISHED_HR)
            else tk.NORMAL
        )

    def load_file(self, file_name: str) -> None:
        """Load given image file."""
        assert file_name
        file_name = os.path.normpath(file_name)
        if not os.path.isfile(file_name):
            logger.error(f"Missing or unsuitable image file: {file_name}")
            self.clear_image()
            return

        # Display filename and load image file
        rel_file_name = os.path.relpath(
            file_name, start=os.path.dirname(the_file().filename)
        )
        # We want forward slashes in HTML file, even if Windows uses backslashes
        self.filename_textvariable.set(rel_file_name.replace("\\", "/"))
        self.fn_entry.xview_moveto(1.0)
        if self.image is not None:
            del self.image
        try:
            self.image = Image.open(file_name).convert("RGB")
        except UnidentifiedImageError:
            self.image = None
            logger.error(f"Unable to identify image file: {file_name}")
            return
        self.image_width, self.image_height = self.image.size
        self.update_geometry_fields()

        # Resize image to fit thumbnail label
        scale = min(
            self.thumbsize / self.image_width, self.thumbsize / self.image_height, 1.0
        )
        width = int(self.image_width * scale)
        height = int(self.image_height * scale)
        image = self.image.resize(
            size=(width, height), resample=Image.Resampling.LANCZOS
        )
        if self.imagetk:
            del self.imagetk
        self.imagetk = ImageTk.PhotoImage(image)
        del image
        self.thumbnail.config(image=self.imagetk)
        em_info = f"{self.image_width / EM_PX:.4f} x {self.image_height / EM_PX:.4f} em"
        px_info = f"({self.image_width} x {self.image_height} px)"
        if not isinstance(self, HTMLImageEditDialog):
            self.file_info_textvariable.set(f"File size: {em_info} {px_info}")
        self.lift()

    def reset(self) -> None:
        """Reset dialog, removing spotlights."""
        maintext().remove_spotlights()

    def choose_file(self) -> None:
        """Allow user to choose image file."""
        if file_name := FileDialog.askopenfilename(
            filetypes=(
                ("Image files", "*.jpg *.png *.gif"),
                ("All files", "*.*"),
            ),
            title="Select Image File",
            parent=self,
        ):
            self.load_file(file_name)

    def next_file(self, reverse: bool = False) -> None:
        """Load the next file alphabetically.

        Args:
            reverse: True to load previous file instead.

        """
        # If no current file, can't get "next", so make user choose one
        current_fn = self.filename_textvariable.get()
        if not current_fn:
            self.choose_file()
            return
        current_fn = os.path.join(os.path.dirname(the_file().filename), current_fn)
        # Check current directory is valid
        current_dir = os.path.dirname(current_fn)
        if not os.path.isdir(current_dir):
            logger.error(f"Image directory invalid: {current_dir}")
            return
        current_basename = os.path.basename(current_fn)
        found = False
        for fn in sorted(os.listdir(current_dir), reverse=reverse):
            # Skip non-image files by checking extension
            if os.path.splitext(fn)[1] not in (".jpg", ".gif", ".png"):
                continue
            # If found on previous time through loop, this is the file we want
            if found:
                self.load_file(os.path.join(current_dir, fn))
                return
            if fn == current_basename:
                found = True
        # Reached end of dir listing without finding next file
        sound_bell()

    def find_illo_markup(self) -> None:
        """Find next unconverted illo markup in file and
        advance to the next file.
        """
        self.illo_range = None
        idxrng = (
            maintext().start_to_end()
            if preferences.get(PrefKey.HTML_IMAGE_FIND_FIRST)
            else IndexRange(
                maintext().rowcol(f"{maintext().get_insert_index().index()}+1c"),
                maintext().end(),
            )
        )
        # Find and go to start of next unconverted illo markup
        illo_match_start = maintext().find_match(
            r"\[Illustration",
            idxrng,
            regexp=True,
        )
        if illo_match_start is None:
            sound_bell()
            return
        maintext().set_insert_index(illo_match_start.rowcol, focus=False)
        # Find end of markup and spotlight it
        search_start = maintext().rowcol(f"{illo_match_start.rowcol.index()}+12c")
        nested = False
        while True:
            illo_match_end = maintext().find_match(
                r"[][]",
                IndexRange(search_start, maintext().end()),
                regexp=True,
            )
            if illo_match_end is None:
                break
            start_index = illo_match_end.rowcol.index()
            match_text = maintext().get(start_index, f"{start_index} lineend")
            # Have we found the end of the illo markup (i.e. end of line bracket)
            if not nested and re.fullmatch("] *(</p>|<br>|</div>)?$", match_text):
                break
            # Keep track of whether there are nested brackets, e.g. [12] inside illo markup
            nested = match_text[0] == "["
            search_start = maintext().rowcol(f"{illo_match_end.rowcol.index()}+1c")
        if illo_match_end is None:
            logger.error("Unclosed [Illustration markup")
            return
        self.illo_range = IndexRange(
            illo_match_start.rowcol,
            maintext().rowcol(f"{illo_match_end.rowcol.index()} +1c"),
        )
        maintext().spotlight_range(self.illo_range)
        # Display caption in dialog
        caption = maintext().get(
            self.illo_range.start.index(), self.illo_range.end.index()
        )
        caption = re.sub(r"(?<=(^<(p|div).*?>|^))\[Illustration:? ?", "", caption)
        caption = re.sub(r"\](<br> *)?(?=(</(p|div)> *$| *$))", "", caption)
        # Remove simple <p> markup and replace newlines with return_arrow character
        if caption:
            caption = re.sub("</?p>", "", caption)
            caption = re.sub("^\n+", "", caption)
            caption = re.sub("\n$", "", caption)
            caption = re.sub("\n *", RETURN_ARROW, caption)
            caption = re.sub("^ +", "", caption)
        self.caption_textvariable.set(caption)
        # Clear alt text, ready for user to type in required string
        self.walt_text.delete("1.0", "end")
        self.next_file()
        self.lift()

    def find_html_img_markup(self, load: bool) -> None:
        """Find next html img markup in file and
        advance to the next file.

        Args:
            load: True if next file should be loaded. False to reload current img.

        """
        if load:
            idxrng = IndexRange(
                maintext().rowcol(f"{maintext().get_insert_index().index()}+1c"),
                maintext().end(),
            )
            # Find and go to start of next markup
            illo_match_start = maintext().find_match(
                "<img",
                idxrng,
            )
            if illo_match_start is None:
                sound_bell()
                return
            maintext().mark_set(self.mark_img_start, illo_match_start.rowcol.index())

        # If not loading, mark_img_start is already at the start of the img tag
        maintext().set_insert_index(maintext().rowcol(self.mark_img_start), focus=False)
        # Get a 20-line chunk of text that will include the whole `img` element
        img_chunk = maintext().get(self.mark_img_start, f"{self.mark_img_start}+20l")

        tag_end = -1  # End of img tag
        alt_value_start = -1  # Start of the alt text value
        alt_value_end = -1  # End of the alt text value
        presentation_start = -1  # Start of data-role=presentation
        presentation_end = -1  # End of data-role=presentation
        filename = ""
        i = 4
        while True:
            # Skip whitespace
            while i < len(img_chunk) and img_chunk[i].isspace():
                i += 1

            if i >= len(img_chunk):
                logger.error("Unterminated <img tag")
                return

            # End of tag?
            if img_chunk[i] == ">":
                tag_end = i + 1
                break

            if (
                img_chunk[i] == "/"
                and i + 1 < len(img_chunk)
                and img_chunk[i + 1] == ">"
            ):
                tag_end = i + 2
                break

            # Read attribute name
            attr_start = i

            while i < len(img_chunk) and (
                img_chunk[i].isalnum() or img_chunk[i] in "-_:."
            ):
                i += 1

            if i == attr_start:
                logger.error(f"Expected attribute name at index {i}")
                return

            attr_name = img_chunk[attr_start:i].lower()

            # Skip whitespace before '='
            while i < len(img_chunk) and img_chunk[i].isspace():
                i += 1

            if i >= len(img_chunk) or img_chunk[i] != "=":
                logger.error(f"Expected '=' after attribute '{attr_name}'")
                return

            i += 1

            # Skip whitespace after '='
            while i < len(img_chunk) and img_chunk[i].isspace():
                i += 1

            if i >= len(img_chunk):
                logger.error("Unexpected end of tag")
                return

            quote = img_chunk[i]
            if quote not in "\"'":
                logger.error("Expected quoted attribute value")
                return

            i += 1
            value_start = i

            while i < len(img_chunk):
                if img_chunk[i] == quote:
                    break
                i += 1
            else:
                logger.error("Unterminated quoted attribute")
                return

            value_end = i
            i += 1

            if attr_name == "alt":
                alt_value_start, alt_value_end = value_start, value_end
            elif (
                attr_name == "data-role"
                and img_chunk[value_start:value_end] == "presentation"
            ):
                presentation_start = attr_start
                presentation_end = i
            elif attr_name == "src":
                filename = img_chunk[value_start:value_end]

        if tag_end < 0:
            sound_bell()
            return

        # Mark start/end points in case user manually edits tag while dialog is up
        # Absence of mark means value not set
        maintext().mark_set(self.mark_img_end, f"{self.mark_img_start} +{tag_end}c")
        if alt_value_start >= 0:
            maintext().mark_set(
                self.mark_alt_start,
                f"{self.mark_img_start} +{alt_value_start}c",
            )
        else:
            maintext().mark_unset(self.mark_alt_start)
        if alt_value_end >= 0:
            maintext().mark_set(
                self.mark_alt_end,
                f"{self.mark_img_start} +{alt_value_end}c",
            )
        else:
            maintext().mark_unset(self.mark_alt_end)
        if presentation_start >= 0:
            maintext().mark_set(
                self.mark_pres_start,
                f"{self.mark_img_start} +{presentation_start}c",
            )
        else:
            maintext().mark_unset(self.mark_pres_start)
        if presentation_end >= 0:
            maintext().mark_set(
                self.mark_pres_end,
                f"{self.mark_img_start} +{presentation_end}c",
            )
        else:
            maintext().mark_unset(self.mark_pres_end)

        # Spotlight img tag
        maintext().spotlight_range(
            IndexRange(
                maintext().rowcol(self.mark_img_start),
                maintext().rowcol(self.mark_img_end),
            )
        )

        # Display alt text
        self.walt_text.delete("1.0", "end")
        if alt_value_start >= 0 and alt_value_end >= 0:
            self.walt_text.insert("1.0", img_chunk[alt_value_start:alt_value_end])
        # Display presentation flag
        preferences.set(PrefKey.HTML_IMAGE_DECORATIVE_ONLY, presentation_start >= 0)
        self.load_file(os.path.join(os.path.dirname(the_file().filename), filename))
        self.filename_textvariable.set(filename)
        self.lift()

    def convert_and_advance(self) -> None:
        """Add markup to HTML & find next illo markup."""
        self.do_markup()
        self.generic_advance()

    def do_markup(self) -> None:
        """Add/Edit/Convert illustration markup."""
        if isinstance(self, HTMLImageEditDialog):
            self.update_markup()
        else:
            self.convert_to_html()

    def update_markup(self) -> None:
        """Update HTML with new alt text & "decorative" flag."""
        maintext().undo_block_begin()

        # Update (or insert) alt text - escape any double quotes
        alt = self.walt_text.get("1.0", "end").replace('"', "&quot;").strip()
        try:
            alt_start = maintext().index(self.mark_alt_start)
            alt_end = maintext().index(self.mark_alt_end)
        except tk.TclError:
            alt_start = alt_end = f"{maintext().index(self.mark_img_end)}-1c"
            alt = f' alt="{alt}"'
        maintext().replace(alt_start, alt_end, alt)

        # Update or insert presentation role
        try:
            pres_start = maintext().index(self.mark_pres_start)
            pres_end = maintext().index(self.mark_pres_end)
            # There but we don't want it
            if not preferences.get(PrefKey.HTML_IMAGE_DECORATIVE_ONLY):
                maintext().delete(pres_start, pres_end)
                # Remove unwanted space if necessary
                if re.fullmatch(
                    r"  .|. [> ]",
                    maintext().get(f"{pres_start}-2c", f"{pres_start}+1c"),
                ):
                    maintext().delete(f"{pres_start}-1c")
        except tk.TclError:
            # Not there but we do want it
            if preferences.get(PrefKey.HTML_IMAGE_DECORATIVE_ONLY):
                # Add space if needed
                if maintext().get(f"{maintext().index(self.mark_img_end)}-2c") != " ":
                    maintext().insert(f"{maintext().index(self.mark_img_end)}-1c", " ")
                maintext().insert(
                    f"{maintext().index(self.mark_img_end)}-1c",
                    'data-role="presentation"',
                )

        # Re-analyze and spotlight
        self.find_html_img_markup(load=False)

    def convert_to_html(self) -> None:
        """Add illustration markup to HTML."""
        filename = self.filename_textvariable.get()
        if not filename:
            sound_bell()
            return
        # Adjust auto-illo range if surrounded by simple <p> markup (added by HTML gen)
        # but not if user has surrounded it with their custom <p> or <div> markup
        if isinstance(self, HTMLImageAutoDialog):
            # Retrieve spotlit range in case user has moved it by editing text since illo was found
            spotlit = maintext().tag_nextrange(HighlightTag.SPOTLIGHT, "1.0")
            if not spotlit:
                sound_bell()
                return
            start, end = spotlit
            pre_markup = maintext().get(f"{start} linestart", start)
            post_markup = maintext().get(end, f"{end} lineend")
            if pre_markup == "<p>":
                start = maintext().index(f"{start} linestart")
                if re.fullmatch(" *</p>", post_markup):
                    end = maintext().index(f"{end} lineend")
            if re.fullmatch(" *<br>", post_markup):
                end = maintext().index(f"{end} lineend")
            self.illo_range = IndexRange(start, end)
        else:
            self.illo_range = IndexRange(
                maintext().get_insert_index(), maintext().get_insert_index()
            )
        # Get caption & add some space to prettify HTML
        caption = self.caption_textvariable.get()
        if caption:
            if preferences.get(PrefKey.HTML_IMAGE_CAPTION_P):
                caption = f"<p>{caption.lstrip()}</p>"
                caption = re.sub(
                    f"{RETURN_ARROW}{RETURN_ARROW} *", "</p>\n<p>", caption
                )
            caption = re.sub(RETURN_ARROW, "\n", f"    {caption}")
            caption = re.sub("^ +", "", caption)
            caption = re.sub("\n +", "\n", caption)
            # Add space at start of each line
            caption = re.sub("^", "    ", caption)
            caption = re.sub("\n", "\n    ", caption)
            caption = f"  <figcaption>\n{caption}\n  </figcaption>\n"
            # If caption already had p markup, e.g. for right justify, avoid double markup
            caption = caption.replace("<p><p", "<p")
        # Now alt text - escape any double quotes
        alt = self.walt_text.get("1.0", "end").replace('"', "&quot;").strip()
        alt = f' alt="{alt}"'
        # Create a unique ID from the filename
        image_id = os.path.splitext(os.path.basename(filename))[0]
        image_id = DiacriticRemover.remove_diacritics(image_id)
        # If ID already exists in file, try suffixes "_2", "_3", etc.
        id_base = image_id
        id_suffix = 1
        whole_file = IndexRange(maintext().start(), maintext().end())
        # Loop until we find an id that is not found in the file
        while maintext().find_match(f'id="{image_id}"', whole_file):
            id_suffix += 1
            image_id = f"{id_base}_{id_suffix}"
        # Alignment
        alignment = f"fig{preferences.get(PrefKey.HTML_IMAGE_ALIGNMENT)}"
        # Set up classes & styles
        unit_type = preferences.get(PrefKey.HTML_IMAGE_UNIT)
        width = self.width_textvariable.get()
        height = self.height_textvariable.get()
        img_size = fig_class = style = ""
        if unit_type == "px":
            img_size = f' width="{width}" height="{height}"'
            style = f' style="width: {width}px;"'
        else:
            fig_class = " illow"
            fig_class += "p" if unit_type == "%" else "e"
            fig_class += width.replace(".", "_")
            if unit_type == "%":  # Never want %-width image to exceed natural size
                style = f' style="max-width: {self.image_width / EM_PX}em;"'
        role = (
            ' data-role="presentation"'
            if preferences.get(PrefKey.HTML_IMAGE_DECORATIVE_ONLY)
            else ""
        )

        # Construct HTML
        if preferences.get(PrefKey.HTML_IMAGE_EMBELLISHED_HR):
            hr_class = "hr_" + DiacriticRemover.remove_diacritics(Path(filename).stem)
            html = f'<hr class="hrimage {hr_class}">'
        else:
            html = f'<figure class="{alignment}{fig_class}" id="{image_id}"{style}>\n'
            html += f'  <img src="{filename}"{img_size}{alt}{role}>\n'
            html += f"{caption}</figure>"

        maintext().undo_block_begin()
        # If in Auto-Illustration mode, replace [Illustration...] with HTML
        # If not, dummy illo_range was set up above so HTML gets inserted at cursor
        maintext().replace(
            self.illo_range.start.index(), self.illo_range.end.index(), html
        )
        self.illo_range = None

        # Now to insert CSS at end of style block
        if preferences.get(PrefKey.HTML_IMAGE_EMBELLISHED_HR):
            insert_point = maintext().search("</style", "1.0", tk.END)
            if not insert_point:
                return
            cssdef = f".{hr_class} {{background-image: url('{filename}');}}"
            # Add heading if there's not one already
            heading = "/* Illustration classes */"
            if not maintext().search(heading, "1.0", insert_point):
                cssdef = f"\n{heading}\n{cssdef}"
            # Only insert if definition not already in file
            if not maintext().search(cssdef, "1.0", insert_point):
                maintext().insert(f"{insert_point} linestart", f"{cssdef}\n")
        else:
            insert_point = maintext().search("</style", "1.0", tk.END)
            if unit_type == "px" or not insert_point:
                return
            fig_class = fig_class[1:]  # Remove leading space to get classname
            class_def = f".{fig_class} {{width: {width}{unit_type};}}"
            cssdef = class_def
            # If % width and override flag set  then also add CSS to override width to 100% for epub
            if (
                unit_type == "%"
                and preferences.get(PrefKey.HTML_IMAGE_OVERRIDE_EPUB)
                and width != "100"
            ):
                cssdef += f"\n.x-ebookmaker .{fig_class} {{width: 100%;}}"
            # Add heading if there's not one already
            heading = "/* Illustration classes */"
            if not maintext().search(heading, "1.0", insert_point):
                cssdef = f"\n{heading}\n{cssdef}"
            # Only insert if definition not already in file
            if not maintext().search(class_def, "1.0", insert_point):
                maintext().insert(f"{insert_point} linestart", f"{cssdef}\n")
        # Remove spotlight
        maintext().remove_spotlights()

    def clear_image(self) -> None:
        """Clear the image and reset variables accordingly."""
        if self.image:
            del self.image
        self.image = None
        if self.imagetk:
            del self.imagetk
        self.imagetk = None
        self.thumbnail.config(image="")

    def update_geometry_fields(self) -> None:
        """Update the width and height fields with data from the image."""
        # Nothing to do for HTMLImageEdit dialogs
        if isinstance(self, HTMLImageEditDialog):
            return
        if self.image_width <= 0 or self.image_height <= 0:
            logger.error("Image file has illegal width/height")
            return
        unit_type = preferences.get(PrefKey.HTML_IMAGE_UNIT)
        match unit_type:
            case "%":
                # Percentage width for the current image such that
                # both its width and height will fit a landscape screen
                size_x = f"{min(100, int(100.0 * LAND_Y / LAND_X * self.image_width / self.image_height))}"
            case "em":
                size_x = f"{self.image_width / EM_PX:.4f}"
            case "px":
                size_x = f"{self.image_width}"
            case _:
                size_x = ""
        self.width_textvariable.set(size_x)
        self.height_textvariable.set(self.get_height_from_width(size_x))
        if unit_type == "%":
            # Tell user maximum % width such that both dimensions will fit a 4:3 screen
            self.max_width_textvariable.set(
                f"Max width to fit {LAND_X}:{LAND_Y} screen is {size_x}%"
            )
            self.override_checkbutton.grid()
        else:
            self.max_width_textvariable.set("")
            self.override_checkbutton.grid_remove()

    def get_height_from_width(self, width: str) -> str:
        """Return HTML image height as string, based on width,
        type of units, and aspect ratio of image.

        Args:
            width: HTML width of image as string.

        Return:
            String containing expected height of image (or "--")

        """
        try:
            width_fl = float(width)
        except ValueError:
            return "--"
        if self.image_width <= 0 or self.image_height <= 0:
            return "--"
        match preferences.get(PrefKey.HTML_IMAGE_UNIT):
            case "%":
                return "--"
            case "em":
                return f"{width_fl * self.image_height / self.image_width:.4f}"
            case "px":
                return f"{width_fl * self.image_height / self.image_width:.0f}"
        return "--"


class HTMLImageManualDialog(HTMLImageBaseDialog):
    """Dialog for manually inserting image markup into HTML."""

    manual_page = "HTML_Menu#HTML_Images"

    def __init__(self) -> None:
        """Initialize HTML Manual Image dialog."""
        super().__init__(dlg_type=ImageDialogType.ADD_ILLUS)


class HTMLImageAutoDialog(HTMLImageBaseDialog):
    """Dialog for "Auto-Illus" inserting image markup into HTML."""

    manual_page = "HTML_Menu#Auto-Illustrations"

    def __init__(self) -> None:
        """Initialize HTML Auto Image dialog."""
        super().__init__(dlg_type=ImageDialogType.AUTO_ILLUS)


class HTMLImageEditDialog(HTMLImageBaseDialog):
    """Dialog for editing existing HTML image markup, e.g. alt text."""

    manual_page = "HTML_Menu#Edit_Image_HTML"

    def __init__(self) -> None:
        """Initialize HTML image edit dialog."""
        super().__init__(dlg_type=ImageDialogType.EDIT_ILLUS)


class HTMLValidatorDialog(CheckerDialog):
    """Minimal class to identify dialog type so that it can exist
    simultaneously with other checker dialogs.
    """

    manual_page = "HTML_Menu#HTML_Validator"

    def __init__(self, **kwargs: Any) -> None:
        """Initialize HTML Validator dialog."""
        super().__init__(
            "HTML Validator Results",
            tooltip="\n".join(
                [
                    "Left click: Select & find validation error",
                    "Right click: Hide validation error",
                    "Shift Right click: Also hide all matching validation errors",
                ]
            ),
            **kwargs,
        )


class HTMLValidator:
    """HTML Validator."""

    def __init__(self) -> None:
        """Initialize HTML Validator."""
        self.dialog = HTMLValidatorDialog.show_dialog(rerun_command=self.run)

    def run(self) -> None:
        """Do the check and add messages to the dialog."""
        self.dialog.reset()
        self.dialog.update_count_label(working=True)

        validator_url = "https://validator.w3.org/nu/"

        def report_exception(message: str, exc: Exception | str) -> None:
            """Report exception to user and suggest manual validation.
            Also call `display_entries to clear "busy" message.

            Args:
                message: Initial part of message to user.
                exc: Exception that was thrown, or a string describing the problem

            """
            logger.error(f"{message}\nValidate manually online.\nError details:\n{exc}")
            self.dialog.display_entries()

        if not file_check(self.dialog):
            self.dialog.update_count_label(working=False)
            return

        try:
            req = requests.post(
                validator_url,
                data=gzip.compress(bytes(maintext().get("1.0", tk.END), "UTF-8")),
                params={"out": "json"},
                headers={
                    "Content-Type": "text/html; charset=UTF-8",
                    "Content-Encoding": "gzip",
                    "Accept-Encoding": "gzip",
                },
                timeout=30,
            )
        except (requests.exceptions.Timeout, TimeoutError) as exc:
            report_exception(f"Request to {validator_url} timed out.", exc)
            return
        except (requests.exceptions.ConnectionError, ConnectionError) as exc:
            report_exception(f"Connection error to {validator_url}.", exc)
            return
        except requests.exceptions.RequestException as exc:
            report_exception("Validator request failed.", exc)
            return
        # Check if HTTP request was unsuccessful
        try:
            req.raise_for_status()
        except (
            requests.exceptions.HTTPError,
            requests.exceptions.TooManyRedirects,
        ) as exc:
            report_exception(f"Request to {validator_url} was unsuccessful.", exc)
            return

        # Even if there are no errors, there should still be a messages list
        try:
            messages = req.json()["messages"]
        except requests.exceptions.JSONDecodeError:
            report_exception(
                f"Invalid data returned from {validator_url}.",
                "Invalid or missing JSON",
            )
            return
        except KeyError:
            report_exception(
                f"Invalid data returned from {validator_url}.", 'No "messages" key'
            )
            return

        self.show_messages(messages)

    def runlocal(self) -> None:
        """Do the check locally with vnu and add messages to the dialog."""
        self.dialog.rerun_command = self.runlocal
        self.dialog.reset()
        self.dialog.update_count_label(working=True)

        def report_exception(message: str, exc: Exception | str | None) -> None:
            """Report exception to user and suggest manual validation.
            Also call `display_entries to clear "busy" message.

            Args:
                message: Initial part of message to user.
                exc: Exception that was thrown, or a string describing the problem

            """
            logger.error(
                f"{message}\nTry using online HTML Validator.\nError details:\n{exc}"
            )
            self.dialog.display_entries()

        if not file_check(self.dialog):
            self.dialog.update_count_label(working=False)
            return

        # Locate and run vnu
        if platform.system() == "Windows":
            vnu_path = shutil.which("vnu.bat")
            cmd = ["cmd.exe", "/c", vnu_path]
        else:
            vnu_path = shutil.which("vnu")
            cmd = [vnu_path]
        if not vnu_path:
            messagebox.showinfo(
                title="Install vnu",
                message="This function requires local installation of vnu. See <https://github.com/validator/validator>.",
            )
            self.dialog.update_count_label(working=False)
            return
        try:
            req = subprocess.run(  # noqa: S603
                [*cmd, "--stdout", "--format", "json", the_file().filename],
                check=False,
                capture_output=True,
                text=True,
                env=os.environ,
            )  # type: ignore
        except FileNotFoundError:
            messagebox.showinfo(
                title="Install vnu",
                message="This function requires local installation of vnu. See <https://github.com/validator/validator>.",
            )
            self.dialog.update_count_label(working=False)
            return

        # Even if there are no errors, there should still be a messages list
        try:
            messages = json.loads(req.stdout)["messages"]
        except KeyError:
            report_exception("Invalid data returned from vnu.", 'No "messages" key')
            self.dialog.update_count_label(working=False)
            return

        self.show_messages(messages)

    def show_messages(self, messages: list[dict[str, Any]]) -> None:
        """Add a line to the checker dialog for each message."""
        for message in messages:
            try:
                end = IndexRowCol(int(message["lastLine"]), int(message["lastColumn"]))
            except KeyError:
                end = None
            # Missing start line means it's all on one line, so same as end line
            try:
                start_row: int | None = int(message["firstLine"])
            except KeyError:
                start_row = None if end is None else end.row
            # Missing start column means it's just one character
            try:
                start_col: int | None = int(message["firstColumn"]) - 1
            except KeyError:
                start_col = None if end is None else end.col - 1
            if start_row is None or start_col is None:
                start = None
            else:
                # Messages sometimes range from end of previous line,
                # in which case switch to start of next line
                if start_col >= maintext().rowcol(f"{start_row}.end").col:
                    start_col = 0
                    start_row += 1
                start = IndexRowCol(start_row, start_col)
            if start is None or end is None:
                error_range = None
            else:
                error_range = IndexRange(start, end)
            try:
                line = message["message"]
            except KeyError:
                line = "Data error - no message found"
            try:
                error_type = f"{message['type'].upper()}: "
            except KeyError:
                error_type = ""

            self.dialog.add_entry(line, error_range, error_prefix=error_type)

        if not messages:
            self.dialog.add_entry("No errors reported by validator")
        self.dialog.display_entries()


class CSSValidatorDialog(CheckerDialog):
    """Dialog to show CSS validation results.

    Uses SOAP/XML interface to CSS validator.
    """

    manual_page = "HTML_Menu#CSS_Validator"

    def __init__(self, **kwargs: Any) -> None:
        """Initialize CSS Checker dialog."""
        super().__init__(
            "CSS Validation Results",
            tooltip="\n".join(
                [
                    "Left click: Select & find error",
                    "Right click: Remove error from list",
                ]
            ),
            **kwargs,
        )
        frame = ttk.Frame(self.custom_frame)
        frame.grid(column=0, row=1, sticky="NSEW")
        css_level = PersistentString(PrefKey.CSS_VALIDATION_LEVEL)
        ttk.Radiobutton(
            frame,
            text="CSS level 2.1",
            variable=css_level,
            value="css21",
        ).grid(row=0, column=0, sticky="NSEW", padx=(0, 10))
        ttk.Radiobutton(
            frame,
            text="CSS level 3",
            variable=css_level,
            value="css3",
        ).grid(row=0, column=1, sticky="NSEW")


class CSSValidator:
    """CSS Validator."""

    def __init__(self) -> None:
        """Initialize CSS Validator."""
        self.dialog = CSSValidatorDialog.show_dialog(rerun_command=self.run)

    def run(self) -> None:
        """Validate CSS using SOAP interface."""
        self.dialog.reset()
        self.dialog.update_count_label(working=True)

        def report_exception(message: str, exc: Exception | str) -> None:
            """Report exception to user and suggest manual validation.
            Also call `display_entries to clear "busy" message.

            Args:
                message: Initial part of message to user.
                exc: Exception that was thrown, or a string describing the problem

            """
            logger.error(f"{message}\nValidate manually online.\nError details:\n{exc}")
            self.dialog.display_entries(complete_msg=False)
            self.dialog.lift()

        # Send the text for validation & get SOAP1.2/XML response
        validator_url = "https://jigsaw.w3.org/css-validator/validator"
        files = {"file": ("css.html", maintext().get_text(), "text/html")}
        params = {
            "output": "soap12",
            "profile": preferences.get(PrefKey.CSS_VALIDATION_LEVEL),
        }
        try:
            response = requests.post(
                validator_url, data=params, files=files, timeout=30
            )
        except (requests.exceptions.Timeout, TimeoutError) as exc:
            report_exception(f"Request to {validator_url} timed out.", exc)
            return
        except (requests.exceptions.ConnectionError, ConnectionError) as exc:
            report_exception(f"Connection error to {validator_url}.", exc)
            return
        except requests.exceptions.RequestException as exc:
            report_exception("Validator request failed.", exc)
            return
        # Check if HTTP request was unsuccessful
        try:
            response.raise_for_status()
        except (
            requests.exceptions.HTTPError,
            requests.exceptions.TooManyRedirects,
        ) as exc:
            report_exception(f"Request to {validator_url} was unsuccessful.", exc)
            return

        class XMLHandler(xml.sax.ContentHandler):
            """Class to handle SOAP 1.2 / XML response from validator."""

            def __init__(self, dialog: CSSValidatorDialog) -> None:
                super().__init__()
                self.dialog = dialog
                self.current_tag = ""
                self.line = ""
                self.skippedstring = ""
                self.message = ""
                self.ok_fail = "FAILED"

            def startElement(self, name: str, attrs: Any) -> None:  # noqa: N802
                """Handle an XML start tag.

                Args:
                    name: Name of tag.
                    attrs: Unused.

                """
                match name:
                    case "m:error":
                        self.line = ""
                        self.skippedstring = ""
                        self.message = ""
                self.current_tag = name

            def characters(self, content: str) -> None:
                """Store the data - may come in chunks."""
                match self.current_tag:
                    case "m:line":
                        self.line += content.strip()
                    case "m:skippedstring":
                        self.skippedstring += content.strip()
                    case "m:message":
                        content = re.sub(r" \(\[error.+?#.+?\)", "", content)
                        self.message += re.sub("\n+", RETURN_ARROW, content).strip()
                    case "m:validity":
                        if content.strip() == "true":
                            self.ok_fail = "PASSED"

            def endElement(self, name: str) -> None:  # noqa: N802
                """Handle an XML end tag - add error to dialog.

                Args:
                    name: Name of tag.

                """
                match name:
                    case "m:validity":
                        if preferences.get(PrefKey.CSS_VALIDATION_LEVEL) == "css3":
                            level = "CSS Level 3"
                        else:
                            level = "CSS Level 2.1"
                        self.dialog.add_header(
                            f"{self.ok_fail} {level} validation.", ""
                        )
                    case "m:error":
                        message = re.sub(f"^{RETURN_ARROW}+", "", self.message)
                        message = re.sub(f"{RETURN_ARROW}+$", "", message)
                        message = re.sub(f"{RETURN_ARROW}+", ": ", message)
                        if self.skippedstring:
                            if message[-1] != ":":
                                message += ":"
                            message += f" {self.skippedstring}"
                        line = self.line.strip()
                        location = IndexRange(f"{line}.0", f"{line}.0")
                        self.dialog.add_entry(message, location)

        xml_handler = XMLHandler(self.dialog)
        try:
            xml.sax.parseString(response.text, xml_handler)  # noqa: S317 - trust XML from CSS validator
        except xml.sax.SAXParseException:
            report_exception(
                f"Invalid data returned from {validator_url}.",
                "Invalid or missing SOAP1.2/XML",
            )
            return
        self.dialog.display_entries()


class HTMLLinkCheckerDialog(CheckerDialog):
    """HTML Link Checker dialog."""

    manual_page = "HTML_Menu#HTML_Link_Checker"

    def __init__(self, **kwargs: Any) -> None:
        """Initialize HTML Link Checker dialog."""
        super().__init__(
            "HTML Link Checker Results",
            tooltip="\n".join(
                [
                    "Left click: Select & find issue",
                    "Right click: Hide issue",
                    "Shift Right click: Also hide all matching issues",
                ]
            ),
            **kwargs,
        )


class HTMLLinkChecker:
    """HTML Link checker."""

    def __init__(self) -> None:
        """Initialize HTML Link checker."""
        self.dialog = HTMLLinkCheckerDialog.show_dialog(rerun_command=self.run)

    def run(self) -> None:
        """Do the actual check and add messages to the dialog."""
        self.dialog.reset()
        self.dialog.update_count_label(working=True)

        class AttrPos:
            """Class to store attribute & position in file."""

            def __init__(
                self, attr: str, value: str, position: tuple[int, int]
            ) -> None:
                """Initialize attribute pos class.

                Args:
                    attr: Attribute name, e.g. "href".
                    value: Reference to file or location, e.g. "images/i1.jpg" or "#page1".
                    position: Line & column number of start of attribute in file.

                """
                self.attr = attr
                self.value = value
                self.rowcol = IndexRowCol(position[0], position[1])

        class UrlPos:
            """Class to store url & position in file."""

            def __init__(
                self, value: str, position: tuple[int, int], count: int
            ) -> None:
                """Initialize url pos class.

                Args:
                    value: File name, e.g. "images/i1.jpg".
                    position: Line & column number of start of `style` attribute in file.
                    count: Which url("...") within `style` attribute

                """
                self.value = value
                self.rowcol = IndexRowCol(position[0], position[1])
                self.count = count

        class IdPos:
            """Class to store position of id in file and whether used.
            Name of id is used as key in dict.
            """

            def __init__(self, position: tuple[int, int]) -> None:
                """Initialize id pos class.

                Args:
                    position: Line & column number of start of `id` in file.

                """
                self.rowcol = IndexRowCol(position[0], position[1])
                self.used = False

        links: list[AttrPos] = []
        ids: dict[str, IdPos] = {}  # Dict for speed of lookup
        urls: list[UrlPos] = []

        class HTMLParserLink(HTMLParser):
            """Class to parse HTML."""

            def handle_starttag(
                self, tag: str, attrs: list[tuple[str, str | None]]
            ) -> None:
                """Handle an HTML start tag."""
                for attr in attrs:
                    match attr:
                        case ("href" | "src", value) if value is not None:
                            links.append(AttrPos(attr[0], value, self.getpos()))
                        case ("id", value) if value is not None:
                            ids[value] = IdPos(self.getpos())
                        case ("style", value) if value is not None:
                            for num, match in enumerate(
                                re.finditer(r"""\burl\(['"](.*?)['"]\)""", value)
                            ):
                                urls.append(UrlPos(match[1], self.getpos(), num))

        def get_index_range(link: AttrPos) -> IndexRange:
            """Get relevant index range, given info about tag & attribute.

            Args:
                link: Info about tag and attribute.

            """
            rgx = rf"""{link.attr} *= *["'][^'"]*["']"""
            length = tk.IntVar()
            if attr_start := maintext().search(
                rgx, link.rowcol.index(), tk.END, regexp=True, count=length
            ):
                return IndexRange(
                    attr_start, maintext().index(f"{attr_start}+{length.get()}c")
                )
            return IndexRange(link.rowcol, link.rowcol)

        def get_url_range(url: UrlPos) -> IndexRange:
            """Get relevant index range, given info about tag & attribute.

            Args:
                url: Info about tag and attribute.

            """
            rgx = r"""url\(['"][^'"]*['"]\)"""
            length = tk.IntVar()
            count = 0
            url_start = url.rowcol.index()
            while url_start := maintext().search(
                rgx, f"{url_start}+5c", tk.END, regexp=True, count=length
            ):
                if count == url.count:
                    return IndexRange(
                        url_start, maintext().index(f"{url_start}+{length.get()}c")
                    )
                count += 1
            return IndexRange(url.rowcol, url.rowcol)

        # Get list of image files to check if they are referenced
        cur_dir = os.path.dirname(the_file().filename)
        images_used: dict[str, bool] = {}
        images_dir = os.path.join(cur_dir, "images")
        if not os.path.isdir(images_dir):
            logger.error(f"Directory {images_dir} does not exist")
            self.dialog.display_entries()
            return
        for fn in os.listdir(images_dir):
            # Force forward slash (unlike os.join) so it matches attribute value
            images_used[f"images/{fn}"] = False

        # Parse HTML - tags trigger calls to handle_starttag above
        parser = HTMLParserLink()
        parser.feed(maintext().get_text())

        # Also check style block for refs to image files, e.g. `background-image: url('images/illo.jpg')`
        if end_style := maintext().search("</style>", "1.0", tk.END):
            end_rowcol = IndexRowCol(end_style)
            search_start = IndexRowCol("1.0")
            while True:
                search_range = IndexRange(search_start, end_rowcol)
                match = maintext().find_match(
                    r"url *\(.*?\)", search_range, regexp=True
                )
                if match is None:
                    break
                text = maintext().get_match_text(match)
                text = re.sub(r"^.*?['\"]", "", text)
                text = re.sub(r"['\"].*$", "", text)
                # Store position 5 characters before "url" since `get_url_range` expects that
                temp_rowcol = maintext().rowcol(f"{match.rowcol.index()}-5c")
                urls.append(UrlPos(text, (temp_rowcol.row, temp_rowcol.col), 0))
                search_start = match.rowcol
                search_start.col += match.count

        n_externals = 0
        # Report on any broken links
        for link in links:
            if not link.value.strip():
                self.dialog.add_entry(
                    f"Empty {link.attr} string", get_index_range(link)
                )
            elif re.match("https?:", link.value):
                self.dialog.add_entry(
                    f"External link: {link.value}", get_index_range(link)
                )
                n_externals += 1
            elif link.value.startswith("#"):
                if link.value[1:] in ids:
                    ids[link.value[1:]].used = True
                else:
                    self.dialog.add_entry(
                        f"Internal link without anchor: {link.value}",
                        get_index_range(link),
                    )
            else:
                if any(char.isupper() for char in link.value):
                    self.dialog.add_entry(
                        f"Filename contains uppercase: {link.value}",
                        get_index_range(link),
                    )
                if os.path.isfile(os.path.join(cur_dir, link.value)):
                    images_used[link.value] = True
                else:
                    self.dialog.add_entry(
                        f"File not found: {link.value}", get_index_range(link)
                    )

        # Report on any broken urls
        for url in urls:
            if not url.value.strip():
                self.dialog.add_entry("Empty url string", get_url_range(url))
            elif re.match("https?:", url.value):
                self.dialog.add_entry(
                    f"External url link: {url.value}", get_url_range(url)
                )
                n_externals += 1
            else:
                if any(char.isupper() for char in url.value):
                    self.dialog.add_entry(
                        f"Filename contains uppercase: {url.value}", get_url_range(url)
                    )
                if os.path.isfile(os.path.join(cur_dir, url.value)):
                    images_used[url.value] = True
                else:
                    self.dialog.add_entry(
                        f"Url not found: {url.value}", get_url_range(url)
                    )

        # Report any unused image files
        unused_header = False
        for image, used in images_used.items():
            if not used:
                if not unused_header:
                    self.dialog.add_header("")
                    self.dialog.add_header("UNUSED IMAGE FILES")
                    unused_header = True
                self.dialog.add_entry(f"File not used: {image}")

        # Statistics summary
        self.dialog.add_header("")
        self.dialog.add_header("LINK STATISTICS")
        self.dialog.add_entry(f"{len(ids)} anchors (tags with id attribute)")
        n_refs = sum(1 for link in links if link.value.startswith("#"))
        self.dialog.add_entry(f"{n_refs} internal links (using href)")
        self.dialog.add_entry(f"{len(links) - n_refs} file links (using href or src)")
        self.dialog.add_entry(f"{len(urls)} url links (using CSS style url)")

        # Report any unused anchors - last because only informational and may be long
        n_unused = sum(1 for id_pos in ids.values() if not id_pos.used)
        unused_header = False
        rgx = r"""id *= *["'][^'"]*["']"""
        for id_name, id_pos in ids.items():
            # Don't report used anchors or page numbers - they shouldn't be removed anyway
            if id_pos.used or re.fullmatch(r"Page_[ivxlc\d]+", id_name):
                continue
            if not unused_header:
                self.dialog.add_header("")
                self.dialog.add_header(
                    f"{n_unused} ANCHORS WITHOUT LINKS (INFORMATIONAL)"
                )
                unused_header = True
            length = tk.IntVar()
            if attr_start := maintext().search(
                rgx, id_pos.rowcol.index(), tk.END, regexp=True, count=length
            ):
                self.dialog.add_entry(
                    f"Anchor not used: {id_name}",
                    IndexRange(
                        attr_start, maintext().index(f"{attr_start}+{length.get()}c")
                    ),
                )
            else:
                self.dialog.add_entry(f"Anchor not used: {id_name}")

        self.dialog.display_entries()


class HTMLAltTextCheckerDialog(CheckerDialog):
    """HTML Alt Text Checker dialog."""

    manual_page = "HTML_Menu#HTML_Extract_Alt_Text"

    def __init__(self, **kwargs: Any) -> None:
        """Initialize HTML Alt Text Checker dialog."""
        super().__init__(
            "HTML Alt Text Extraction Results",
            tooltip="\n".join(
                [
                    "Left click entry with line number: Select & find alt text",
                    "Right click: Hide line",
                    "Shift Right click: Also hide all matching lines",
                ]
            ),
            **kwargs,
        )
        self.sort_frame.grid_forget()


class HTMLAltTextChecker:
    """HTML Alt Text checker."""

    def __init__(self) -> None:
        """Initialize HTML Alt Text checker."""
        self.dialog = HTMLAltTextCheckerDialog.show_dialog(rerun_command=self.run)

    def run(self) -> None:
        """Do the actual check and add messages to the dialog."""
        self.dialog.reset()
        self.dialog.update_count_label(working=True)

        class AltPos:
            """Class to store alt text & position in file."""

            def __init__(self, value: str, position: tuple[int, int]) -> None:
                """Initialize alt pos class.

                Args:
                    value: Value of alt attribute.
                    position: Line & column number of start of attribute in file.

                """
                self.value = value
                self.rowcol = IndexRowCol(position[0], 0)

        alts: list[AltPos] = []

        class HTMLParserLink(HTMLParser):
            """Class to parse HTML."""

            def handle_starttag(
                self, tag: str, attrs: list[tuple[str, str | None]]
            ) -> None:
                """Handle an HTML start tag."""
                if tag != "img":
                    return
                alts.extend(
                    AltPos(attr[1], self.getpos())
                    for attr in attrs
                    if attr[0] == "alt" and attr[1] is not None
                )

        # Parse HTML - img tags trigger calls to handle_starttag above
        parser = HTMLParserLink()
        parser.feed(maintext().get_text())

        # Populate dialog with results
        for alt in alts:
            self.dialog.add_header("")
            lines = alt.value.splitlines()
            if not lines:
                lines = [""]
            self.dialog.add_entry(lines[0], IndexRange(alt.rowcol, alt.rowcol))
            for line in lines[1:]:
                self.dialog.add_footer(f"         {line}")

        self.dialog.display_entries()


class EbookmakerCheckerDialog(CheckerDialog):
    """Dialog to show ebookmaker results."""

    manual_page = "HTML_Menu#Ebookmaker"

    def __init__(self, api: bool = False, **kwargs: Any) -> None:
        """Initialize ebookmaker dialog.

        Args:
            api: Set to True if API is to be used.
            kwargs: Optional arguments to be passed to CheckerDialog.

        """
        if "simple_text_widget" not in kwargs:
            kwargs["simple_text_widget"] = True
        super().__init__(
            f"Ebookmaker {'(online)' if api else '(local)'} Results",
            tooltip="Click & drag to select text\nRight-click for context menu",
            **kwargs,
        )
        self.rerun_button["text"] = "Run Ebookmaker"

        if not api:

            def locate_ebookmaker() -> None:
                """Prompt user to give path to where ebookmaker was installed using pipenv."""
                if dir_name := FileDialog.askdirectory(
                    title=f"Select the Ebookmaker 'pipenv install' {folder_dir_str(lowercase=True)}",
                    parent=self,
                ):
                    preferences.set(PrefKey.EBOOKMAKER_PATH, dir_name)

            ttk.Label(self.custom_frame, text=f"Ebookmaker {folder_dir_str()}:").grid(
                row=0, column=0, sticky="NSW", pady=(5, 0)
            )
            ttk.Entry(
                self.custom_frame,
                textvariable=PersistentString(PrefKey.EBOOKMAKER_PATH),
            ).grid(row=0, column=1, sticky="NSEW", padx=5, pady=(5, 0))
            self.custom_frame.columnconfigure(1, weight=1)
            ttk.Button(
                self.custom_frame,
                text="Browse",
                command=locate_ebookmaker,
            ).grid(row=0, column=2, sticky="NSE", pady=(5, 0))

        ttk.Label(self.custom_frame, text="Ebook formats:").grid(
            row=1, column=0, sticky="NSW"
        )
        format_frame = ttk.Frame(self.custom_frame)
        format_frame.grid(row=1, column=1, sticky="NSW", pady=5)
        e2_btn = ttk.Checkbutton(
            format_frame,
            text="EPUB 2",
            variable=PersistentBoolean(PrefKey.EBOOKMAKER_EPUB2),
        )
        e2_btn.grid(column=0, row=0, sticky="NSW", padx=5)
        e3_btn = ttk.Checkbutton(
            format_frame,
            text="EPUB 3",
            variable=PersistentBoolean(PrefKey.EBOOKMAKER_EPUB3),
        )
        e3_btn.grid(column=1, row=0, sticky="NSW", padx=5)
        k_btn = ttk.Checkbutton(
            format_frame,
            text="Kindle",
            variable=PersistentBoolean(PrefKey.EBOOKMAKER_KINDLE),
        )
        k_btn.grid(column=2, row=0, sticky="NSW", padx=5)
        k8_btn = ttk.Checkbutton(
            format_frame,
            text="KF8",
            variable=PersistentBoolean(PrefKey.EBOOKMAKER_KF8),
        )
        k8_btn.grid(column=3, row=0, sticky="NSW", padx=5)

        def toggle_all() -> None:
            """Enable/disable format buttons based on "all" flag."""
            state = (
                tk.DISABLED if preferences.get(PrefKey.EBOOKMAKER_ALL) else tk.NORMAL
            )
            for btn in (e2_btn, e3_btn, k_btn, k8_btn):
                btn["state"] = state

        if api:
            self.custom_frame.columnconfigure(2, weight=1)
            all_btn = ttk.Checkbutton(
                self.custom_frame,
                text="Create All Formats at PG",
                variable=PersistentBoolean(PrefKey.EBOOKMAKER_ALL),
                command=toggle_all,
            )
            all_btn.grid(column=2, row=1, sticky="NS", padx=5)
            ToolTip(
                all_btn,
                "Create all formats in online ebookmaker cache.\n"
                "Required files must be manually downloaded from cache.",
            )
            self.wave_btn = ttk.Button(
                self.custom_frame,
                text="WAVE report",
                command=lambda: None,
                state=tk.DISABLED,
            )
            self.wave_btn.grid(column=3, row=1, sticky="NSE")
            ToolTip(
                self.wave_btn,
                "Run WAVE Accessibility Evaluation Tool on generated HTML file.\n"
                "Display results in browser.",
            )
            self.cache_btn = ttk.Button(
                self.custom_frame,
                text="Open Cache in Browser",
                command=lambda: None,
                state=tk.DISABLED,
            )
            self.cache_btn.grid(column=4, row=1, sticky="NSE")
            toggle_all()
        else:
            verbose_frame = ttk.Frame(self.custom_frame)
            verbose_frame.grid(row=1, column=2, sticky="NSE", pady=5)
            ttk.Checkbutton(
                verbose_frame,
                text="Verbose",
                variable=PersistentBoolean(PrefKey.EBOOKMAKER_VERBOSE_OUTPUT),
            ).grid(column=0, row=0, sticky="NSE")

        self.sort_frame.grid_forget()


class EbookmakerChecker:
    """Ebookmaker checker."""

    # Rank error prefixes for sorting purposes
    severities: ClassVar[dict] = {
        "CRITICAL": 0,
        "ERROR": 1,
        "WARNING": 2,
        "INFO": 3,
        "DEBUG": 4,
    }

    def __init__(self) -> None:
        """Initialize ebookmaker checker."""
        self.dialog = EbookmakerCheckerDialog.show_dialog(
            rerun_command=self.run,
            sort_key_alpha=ebookmaker_sort_key_type,
            show_suspects_only=True,
        )
        self.dialog.update_count_label(False)
        Busy.unbusy()

    def run(self) -> None:
        """Run ebookmaker."""
        self.dialog.reset()
        self.dialog.update_count_label(working=True)
        cwd = preferences.get(PrefKey.EBOOKMAKER_PATH)
        if not cwd:
            self.dialog.display_entries()
            logger.error(
                f"Use 'Browse' button to select Ebookmaker 'pipenv install' {folder_dir_str(lowercase=True)}"
            )
            Busy.unbusy()
            self.dialog.lift()
            return
        if not os.path.isdir(cwd):
            logger.error(
                f"{folder_dir_str()} {cwd} does not exist\n"
                f"Use 'Browse' button to select Ebookmaker 'pipenv install' {folder_dir_str(lowercase=True)}"
            )
            Busy.unbusy()
            self.dialog.lift()
            return

        # Don't use an existing virtualenv for pipenv; create a new one.
        # Using an existing one makes testing from an IDE very hard, and
        # would also be problematic for anyone running Guiguts in their
        # own virtualenv (a common practice among Python users).
        my_env = os.environ.copy()
        my_env["PIPENV_IGNORE_VIRTUALENVS"] = "1"

        # Find the proper path to the venv
        result = subprocess.run(
            ["pipenv", "--venv"],  # noqa: S607 - don't want to specify complete path to command
            capture_output=True,
            text=True,
            cwd=cwd,
            env=my_env,
            check=False,
        )
        venv_dir = result.stdout.rstrip()
        if not os.path.isdir(venv_dir):
            logger.error(f"{folder_dir_str()} {venv_dir} does not exist")
            Busy.unbusy()
            self.dialog.lift()
            return

        if is_windows():
            bin_dir = os.path.join(venv_dir, "Scripts")
        else:
            bin_dir = os.path.join(venv_dir, "bin")
        venv_python_path = os.path.join(bin_dir, "python")
        venv_ebookmaker_path = os.path.join(bin_dir, "ebookmaker")

        # Base command
        command = ["pipenv", "run", venv_python_path, venv_ebookmaker_path, "-v"]
        if preferences.get(PrefKey.EBOOKMAKER_VERBOSE_OUTPUT):
            command.append("-v")
        command.append("--max-depth=3")
        # Build options
        if preferences.get(PrefKey.EBOOKMAKER_EPUB2):
            command.append("--make=epub.images")
        if preferences.get(PrefKey.EBOOKMAKER_EPUB3):
            command.append("--make=epub3.images")
        # Need Calibre to create kindle versions
        if shutil.which("ebook-convert"):
            if preferences.get(PrefKey.EBOOKMAKER_KINDLE):
                command.append("--make=kindle.images")
            if preferences.get(PrefKey.EBOOKMAKER_KF8):
                command.append("--make=kf8.images")
        elif preferences.get(PrefKey.EBOOKMAKER_KINDLE) or preferences.get(
            PrefKey.EBOOKMAKER_KF8
        ):
            logger.error(
                "To create Kindle files, install Calibre and ensure the ebook-convert command is on your PATH"
            )
            Busy.unbusy()
            self.dialog.lift()
            return
        if "--make=" not in command[-1]:
            logger.error("You must select at least one format to be built")
            self.dialog.display_entries()
            self.dialog.lift()
            return
        file_name = the_file().filename
        proj_dir = os.path.dirname(file_name)
        command.append(f"--output-dir={proj_dir}")
        base_name, _ = os.path.splitext(os.path.basename(file_name))
        command.append(f"--output-file={base_name}")
        title = get_title()
        command.append(f"--title={title}")
        command.append(file_name)

        result = subprocess.run(  # noqa: S603 - command is not "untrusted input"
            command,
            capture_output=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            cwd=cwd,
            env=my_env,
            check=False,
        )

        process_ebookmaker_messages(result.stdout, self.dialog)

        self.dialog.display_entries()


class EbookmakerCheckerAPIDialog(EbookmakerCheckerDialog):
    """Dialog to show ebookmaker results using API."""

    manual_page = "HTML_Menu#Ebookmaker"

    def __init__(self, **kwargs: Any) -> None:
        """Initialize ebookmaker dialog."""
        super().__init__(
            api=True,
            **kwargs,
        )


class EbookmakerCheckerAPI:
    """Ebookmaker checker using API."""

    def __init__(self) -> None:
        """Initialize ebookmaker checker."""
        self.headers = {"user-agent": f"guiguts/{version('guiguts')}"}
        self.dialog = EbookmakerCheckerAPIDialog.show_dialog(
            rerun_command=self.run,
            sort_key_alpha=ebookmaker_sort_key_type,
            show_suspects_only=True,
        )
        self.dialog.update_count_label(False)
        Busy.unbusy()

    def _ui(self, func: Callable[[], None]) -> None:
        """Execute func in Tk main thread."""
        self.dialog.after(0, func)

    def run(self) -> None:
        """Run ebookmaker using API asynchronously."""
        self.dialog.reset()
        self.dialog.update_count_label(working=True)
        self.dialog.cache_btn["command"] = lambda: None
        self.dialog.cache_btn["state"] = tk.DISABLED
        self.dialog.wave_btn["command"] = lambda: None
        self.dialog.wave_btn["state"] = tk.DISABLED
        self.dialog.rerun_button["text"] = "Running..."
        self.dialog.rerun_button["state"] = tk.DISABLED
        self.dialog.add_header(
            "Running Ebookmaker in the background…",
            "",
            "When Ebookmaker processing completes, this message",
            "will be replaced with the output.txt build info.",
            "You can then look at any downloaded files or visit the cache.",
        )
        self.dialog.display_entries(complete_msg=False)

        thread = threading.Thread(target=self._run_worker, daemon=True)
        thread.start()

    def _run_worker(self) -> None:
        """Run ebookmaker using API."""

        def report_exception(message: str, exc: Exception | str) -> None:
            """Report exception to user and suggest manual conversion.
            Also call `display_entries to clear "busy" message.

            Args:
                message: Initial part of message to user.
                exc: Exception that was thrown, or a string describing the problem

            """
            self._ui(
                lambda: logger.error(
                    f"{message}\nConvert manually online at ebookmaker.pglaf.org\nError details:\n{exc}"
                )
            )
            self._ui(self.dialog.display_entries)
            self._ui(self.dialog.lift)

        timeout = 900

        # Create list of formats to build - always generate HTML (for WAVE button)
        build = ["html"]
        if preferences.get(PrefKey.EBOOKMAKER_ALL):
            build.extend(["txt.utf-8", "epub", "epub3", "kindle", "kf8"])
        else:
            if preferences.get(PrefKey.EBOOKMAKER_EPUB2):
                build.append("epub")
            if preferences.get(PrefKey.EBOOKMAKER_EPUB3):
                build.append("epub3")
            if preferences.get(PrefKey.EBOOKMAKER_KINDLE):
                build.append("kindle")
            if preferences.get(PrefKey.EBOOKMAKER_KF8):
                build.append("kf8")

        file_name = the_file().filename
        proj_dir, file_base = os.path.split(file_name)
        file_base, _ = os.path.splitext(file_base)

        url = "https://ebookmaker.pglaf.org/"
        ebooknum = 99999
        ftypes = {
            PrefKey.EBOOKMAKER_EPUB2: "images-epub.epub",
            PrefKey.EBOOKMAKER_EPUB3: "images-epub3.epub",
            PrefKey.EBOOKMAKER_KINDLE: "images-kindle.mobi",
            PrefKey.EBOOKMAKER_KF8: "kf8-kindle.mobi",
        }

        def zip_html_images_music(
            html_file_path: str, images_folder_path: str, music_folder_path: str
        ) -> io.BytesIO:
            """Zip current file plus images folder (plus music if it exists) into bytes buffer."""
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zipf:
                # Add the text from the HTML file at the top level of the zip
                zipf.writestr(os.path.basename(html_file_path), maintext().get_text())
                # zipf.write(html_file_path, os.path.basename(html_file_path))

                # Ensure the images folder itself is present, even if empty
                root_arcname = os.path.basename(images_folder_path.rstrip(os.sep)) + "/"
                zipf.writestr(root_arcname, "")  # Add empty directory entry

                # Add all files inside the images & music folders, preserving folder structure
                for folder_path in images_folder_path, music_folder_path:
                    for root, _, files in os.walk(folder_path):
                        for f in files:
                            full_path = os.path.join(root, f)
                            if os.path.islink(full_path):
                                continue
                            arcname = os.path.relpath(
                                full_path, start=os.path.dirname(folder_path)
                            )
                            zipf.write(full_path, arcname)

            buffer.seek(0)
            return buffer

        # Post zip file to ebookmaker
        fileobj = zip_html_images_music(
            file_name, os.path.join(proj_dir, "images"), os.path.join(proj_dir, "music")
        )
        try:
            response = requests.post(
                url,
                files={"file": ("{file_base}.zip", fileobj)},
                data={
                    "out": "json",
                    "make_formats": ",".join(build),
                    "ebook_number": ebooknum,
                    "title": get_title(),
                },
                timeout=timeout,
                headers=self.headers,
            )
        except (requests.exceptions.Timeout, TimeoutError) as exc:
            report_exception(f"Initial request to {url} timed out.", exc)
            return
        except (requests.exceptions.ConnectionError, ConnectionError) as exc:
            report_exception(f"Initial connection error to {url}.", exc)
            return
        except requests.exceptions.RequestException as exc:
            report_exception("Ebookmaker request failed.", exc)
            return
        except Exception as exc:
            report_exception(f"Unexpected error during request to {url}.", exc)
            return  # Check if HTTP request was unsuccessful

        try:
            response.raise_for_status()
        except (
            requests.exceptions.HTTPError,
            requests.exceptions.TooManyRedirects,
        ) as exc:
            report_exception(f"Initial request to {url} was unsuccessful.", exc)
            return

        result = response.json()

        def is_valid_ebookmaker_url(url: str) -> bool:
            """Check that a URL belongs to the Ebookmaker service."""
            try:
                parsed = urlsplit(url)
                return (
                    parsed.scheme == "https" and parsed.netloc == "ebookmaker.pglaf.org"
                )
            except ValueError:
                return False

        output_txt_url = result["output_log"]
        if not is_valid_ebookmaker_url(output_txt_url):
            report_exception(
                "Ebookmaker returned an invalid output.txt URL.",
                output_txt_url,
            )
            return
        output_dir = result["output_dir"]
        if not is_valid_ebookmaker_url(output_dir):
            report_exception(
                "Ebookmaker returned an invalid output directory URL.",
                output_dir,
            )
            return

        # Get output.txt
        try:
            output_response = requests.get(
                output_txt_url, timeout=timeout, headers=self.headers
            )
        except (requests.exceptions.Timeout, TimeoutError) as exc:
            report_exception("Download request for output.txt timed out.", exc)
            return
        except ConnectionError as exc:
            report_exception("Connection error getting output.txt.", exc)
            return
        # Check if HTTP request was unsuccessful
        try:
            output_response.raise_for_status()
        except (
            requests.exceptions.HTTPError,
            requests.exceptions.TooManyRedirects,
        ) as exc:
            report_exception("Download request for output.txt was unsuccessful.", exc)
            return

        # Get each generated file (e.g. 99999-epub.epub) & save in project folder (e.g. myfile-epub.epub)
        for key, ftype in ftypes.items():
            # Don't download files if "All formats" flag is set - user can get them manually from cache
            if preferences.get(PrefKey.EBOOKMAKER_ALL) or not preferences.get(
                key
            ):  # Only get if user requested it
                continue

            get_name = f"{ebooknum}-{ftype}"
            put_name = f"{file_base}-{ftype}"
            try:
                response = requests.get(
                    f"{output_dir}/{get_name}", timeout=timeout, headers=self.headers
                )
            except (requests.exceptions.Timeout, TimeoutError) as exc:
                report_exception(f"Download request for {put_name} timed out.", exc)
                break
            except ConnectionError as exc:
                report_exception(f"Connection error getting {put_name}.", exc)
                break
            # Check if HTTP request was unsuccessful
            try:
                response.raise_for_status()
            except (
                requests.exceptions.HTTPError,
                requests.exceptions.TooManyRedirects,
            ) as exc:
                report_exception(
                    f"Download request for {put_name} was unsuccessful.", exc
                )
                break

            with open(os.path.join(proj_dir, put_name), mode="wb") as wfile:
                wfile.write(response.content)

        # Configure button to open cache in browser & restore Run button
        def tidy_up() -> None:
            if not self.dialog.winfo_exists():
                self.dialog = EbookmakerCheckerAPIDialog.show_dialog(
                    rerun_command=self.run,
                    sort_key_alpha=ebookmaker_sort_key_type,
                    show_suspects_only=True,
                )
            # Process output.txt into messages in dialog
            process_ebookmaker_messages(output_response.text, self.dialog)
            self.dialog.cache_btn["command"] = lambda: webbrowser.open(output_dir)
            self.dialog.cache_btn["state"] = tk.NORMAL
            self.dialog.wave_btn["command"] = lambda: webbrowser.open(
                f"https://wave.webaim.org/report#/{output_dir}/out/99999-h.html"
            )
            self.dialog.wave_btn["state"] = tk.NORMAL
            self.dialog.rerun_button["text"] = "Run Ebookmaker"
            self.dialog.rerun_button["state"] = tk.NORMAL
            self.dialog.display_entries()
            self.dialog.lift()

        self._ui(tidy_up)


def process_ebookmaker_messages(
    ebm_output: str, dialog: EbookmakerCheckerDialog
) -> None:
    """Process output from ebookmaker and display in dialog.

    Args:
        ebm_output: Output from ebookmaker run.
        dialog: The CheckerDialog where results are to be displayed.

    """
    # Clear previous messages, but don't want complete reset
    dialog.entries.clear()
    regex = re.compile(r"^(CRITICAL|ERROR|WARNING)(.*)")
    messages = ebm_output.split("\n")
    if any(message.strip() for message in messages):
        for message in messages:
            # skip this useless notice...
            if re.match(r".*Not configured, using .* for FILESDIR", message):
                continue
            # If it's an error, move the severity into the error_prefix argument
            error_prefix, is_error = regex.subn(r"\1", message)
            if is_error:
                message = regex.sub(r"\2", message)
                severity = CheckerEntrySeverity.ERROR
            elif message.startswith(("INFO", "DEBUG")):
                error_prefix = ""
                severity = CheckerEntrySeverity.INFO
            else:
                error_prefix = ""
                severity = None
            dialog.add_entry(message, error_prefix=error_prefix, severity=severity)
    else:
        dialog.add_entry("Ebookmaker completed with no messages")


def get_title() -> str:
    """Get sanitized book title from `<title>` element."""
    title, nsub = re.subn(
        r".+?<title>(.+?)</title>.+",
        r"\1",
        maintext().get("1.0", "20.0"),
        flags=re.DOTALL,
    )
    if nsub == 0 or not title:
        title = "No title"
    title = re.sub(r"\s+", " ", title)
    title = re.sub(r"\| Project Gutenberg", "", title)
    title = re.sub(r"^\s+|\s+$", "", title)
    title = DiacriticRemover.remove_diacritics(title)
    title = re.sub(r"[^A-za-z0-9 ]+", "_", title)
    return title


def ebookmaker_sort_key_type(
    entry: CheckerEntry,
) -> tuple[int, int]:
    """Sort key function to sort ebookmaker entries by error prefix, then
    retaining the order within that error type.
    """
    return (EbookmakerChecker.severities.get(entry.error_prefix, 10), entry.initial_pos)


class HTMLAutoListDialog(ToplevelDialog):
    """HTML Auto-List dialog."""

    manual_page = "HTML_Menu#Auto-List"
    ORDERED = "ordered"
    UNORDERED = "unordered"

    def __init__(self) -> None:
        """Initialize HTML Auto-List dialog."""
        super().__init__("HTML Auto-List", resize_x=False, resize_y=False)

        ttk.Checkbutton(
            self.top_frame,
            text="Multi-line (entries separated by blank lines)",
            variable=PersistentBoolean(PrefKey.AUTOLIST_MULTILINE),
        ).grid(row=0, column=0, sticky="NSEW", pady=3)

        type_frame = ttk.Frame(self.top_frame)
        type_frame.grid(row=1, column=0, sticky="NS", pady=3)
        type_variable = PersistentString(PrefKey.AUTOLIST_TYPE)
        ttk.Radiobutton(
            type_frame,
            text="Unordered",
            variable=type_variable,
            value=self.UNORDERED,
        ).grid(row=0, column=0, sticky="NS", padx=10)
        ttk.Radiobutton(
            type_frame,
            text="Ordered",
            variable=type_variable,
            value=self.ORDERED,
        ).grid(row=0, column=1, sticky="NS", padx=10)

        ttk.Button(self.top_frame, text="Convert to HTML", command=self.convert).grid(
            row=2, column=0, sticky="NS", pady=(5, 2)
        )

    def convert(self) -> None:
        """Convert selected text to HTML list."""
        sel_ranges = maintext().selected_ranges()
        if not sel_ranges:
            return
        # Extend selection range to cover full lines
        sel_ranges[0].start.col = 0
        if sel_ranges[-1].end.col != 0:
            sel_ranges[-1].end.row += 1
            sel_ranges[-1].end.col = 0

        if not maintext().selected_text():
            return

        multiline = preferences.get(PrefKey.AUTOLIST_MULTILINE)
        type_element = (
            "ol" if preferences.get(PrefKey.AUTOLIST_TYPE) == self.ORDERED else "ul"
        )
        maintext().undo_block_begin()
        maintext().insert(f"{sel_ranges[-1].end.index()}", f"</{type_element}>\n")

        for row in range(sel_ranges[-1].end.row - 1, sel_ranges[0].start.row - 1, -1):
            blank_line = len(maintext().get(f"{row}.0", f"{row}.end").strip()) == 0
            if blank_line and multiline:
                if row != sel_ranges[0].start.row:
                    maintext().insert(f"{row - 1}.end", "</li>")
                if row != sel_ranges[-1].end.row - 1:
                    maintext().insert(f"{row + 1}.0", "<li>")
            elif not blank_line and multiline:
                if row == sel_ranges[-1].end.row - 1:
                    maintext().insert(f"{row}.end", "</li>")
                if row == sel_ranges[0].start.row:
                    maintext().insert(f"{row}.0", "<li>")
            elif not blank_line and not multiline:
                maintext().insert(f"{row}.0", "<li>")
                maintext().insert(f"{row}.end", "</li>")

        maintext().insert(f"{sel_ranges[0].start.index()}", f"<{type_element}>\n")

        maintext().clear_selection()
        maintext().set_insert_index(sel_ranges[0].start)


class HTMLAutoTableDialog(ToplevelDialog):
    """HTML Auto-Table dialog."""

    manual_page = "HTML_Menu#Auto-Table"

    def __init__(self) -> None:
        """Initialize HTML Auto-Table dialog."""
        super().__init__("HTML Auto-Table", resize_x=False, resize_y=False)

        ttk.Checkbutton(
            self.top_frame,
            text="Use List/Flex Layout",
            variable=PersistentBoolean(PrefKey.AUTOTABLE_LISTFLEX),
        ).grid(row=0, column=0, sticky="NSEW", pady=3)

        ttk.Checkbutton(
            self.top_frame,
            text="Multi-line (rows separated by blank lines)",
            variable=PersistentBoolean(PrefKey.AUTOTABLE_MULTILINE),
        ).grid(row=1, column=0, sticky="NSEW", pady=3)

        ttk.Checkbutton(
            self.top_frame,
            text='Wide Table (add "overflow-x" div)',
            variable=PersistentBoolean(PrefKey.AUTOTABLE_WIDE_FLAG),
        ).grid(row=2, column=0, sticky="NSEW", pady=3)

        align_frame = ttk.LabelFrame(self.top_frame, text="Alignment", padding=3)
        align_frame.grid(row=3, column=0, sticky="NSEW")

        default_align_frame = ttk.Frame(align_frame)
        default_align_frame.grid(row=0, column=0, sticky="NSEW", pady=2)
        ttk.Label(default_align_frame, text="Default: ").grid(
            row=0, column=0, sticky="NSEW"
        )
        default_align_textvariable = PersistentString(
            PrefKey.AUTOTABLE_DEFAULT_ALIGNMENT
        )
        ttk.Radiobutton(
            default_align_frame,
            text="Left",
            variable=default_align_textvariable,
            value="left",
        ).grid(row=0, column=1, sticky="NSEW", padx=(10, 0))
        ttk.Radiobutton(
            default_align_frame,
            text="Center",
            variable=default_align_textvariable,
            value="center",
        ).grid(row=0, column=2, sticky="NSEW", padx=10)
        ttk.Radiobutton(
            default_align_frame,
            text="Right",
            variable=default_align_textvariable,
            value="right",
        ).grid(row=0, column=3, sticky="NSEW")

        column_align_frame = ttk.Frame(align_frame)
        column_align_frame.grid(row=1, column=0, sticky="NSEW", pady=2)
        column_align_frame.columnconfigure(1, weight=1)
        ttk.Label(column_align_frame, text="Columns: ").grid(
            row=0, column=0, sticky="NSEW"
        )
        self.column_align_text = Combobox(
            column_align_frame,
            PrefKey.AUTOTABLE_COLUMN_ALIGNMENT_HISTORY,
            textvariable=PersistentString(PrefKey.AUTOTABLE_COLUMN_ALIGNMENT),
            validate=tk.ALL,
            validatecommand=(
                self.register(
                    lambda value: bool(re.fullmatch(r"[<\|>LlCcRr]*", value))
                ),
                "%P",
            ),
        )
        self.column_align_text.grid(row=0, column=1, sticky="NSEW")
        ToolTip(
            self.column_align_text,
            "Specify column alignments using <, L or l for left; |, C or c for center; >, R or r for right",
        )

        ttk.Button(self.top_frame, text="Convert to HTML", command=self.convert).grid(
            row=4, column=0, sticky="NS", pady=(5, 2)
        )

    def convert(self) -> None:
        """Convert selected text to HTML table."""
        the_table: list[list[str]] = []
        sel_ranges = maintext().selected_ranges()
        if not sel_ranges:
            return
        # Extend selection range to cover full lines
        sel_ranges[0].start.col = 0
        if sel_ranges[-1].end.col != 0:
            sel_ranges[-1].end.row += 1
            sel_ranges[-1].end.col = 0
        table_text = maintext().get(
            sel_ranges[0].start.index(), sel_ranges[-1].end.index()
        )
        # Save point just before table to move cursor to when all finished
        start_mark = "autotable_start"
        maintext().mark_set(start_mark, f"{sel_ranges[0].start.index()}-1l")
        # Trim blank lines at end of selected text
        table_lines = table_text.splitlines()
        for idx in range(len(table_lines) - 1, -1, -1):
            if table_lines[idx].strip():
                break
            sel_ranges[-1].end.row -= 1  # Adjust end of selection range
        table_text = table_text.rstrip()  # Remove blank lines from table_text
        if not table_text:
            return

        multiline = preferences.get(PrefKey.AUTOTABLE_MULTILINE)
        split_row_regex = r"\n[| \u00a0]*\n" if multiline else "\n"
        split_col_regex = r"\|" if "|" in table_text else r"[ \u00a0][ \u00a0]+"
        text_rows: list[str] = re.split(split_row_regex, table_text)
        # For each row of the table
        for text_row in text_rows:
            the_table.append([])
            # For each text line in this row (only one if not multiline)
            text_lines = text_row.split("\n")
            for text_line in text_lines:
                text_line = re.sub(r"^\||\|$", "", text_line.rstrip(" "))
                # For each cell line in that text line
                for col, cell_line in enumerate(re.split(split_col_regex, text_line)):
                    strip_line = cell_line.strip(" ")
                    if col >= len(the_table[-1]):
                        the_table[-1].append(strip_line)  # Start new cell
                    elif strip_line:
                        the_table[-1][col] += f"\n{strip_line}"  # Add to existing
        # "Square off" table, making all rows have max_cols columns
        max_cols = max(len(row) for row in the_table)
        for row in the_table:
            for _ in range(len(row), max_cols):
                row.append("")

        maintext().undo_block_begin()
        end_linenum = sel_ranges[-1].end.row
        # Work backwards through table rows to avoid affecting later indexes into file,
        # since typically replacement text will consist of more lines than original.
        # Also work a row at a time to avoid moving page markers.
        if preferences.get(PrefKey.AUTOTABLE_LISTFLEX):
            close_row = (
                "</ul>\n</div>\n</div>\n"
                if preferences.get(PrefKey.AUTOTABLE_WIDE_FLAG)
                else "</ul>\n</div>"
            )
            maintext().insert(f"{end_linenum}.0", close_row)
            for rev_row_num, text_row in enumerate(reversed(text_rows)):
                n_lines = text_row.count("\n") + 1  # No. of lines in original table row
                start_linenum = end_linenum - n_lines
                html = self.html_list_element_from_text(the_table[-1 - rev_row_num])
                # If multiline, and not the top row of the table, allow for blank line or "|  |" line above
                if (
                    multiline
                    and rev_row_num < len(text_rows) - 1
                    and re.fullmatch(
                        r"[| \u00a0]*",
                        maintext().get(
                            f"{start_linenum}.0 -1l", f"{start_linenum}.0 -1l lineend"
                        ),
                    )
                ):
                    start_linenum -= 1
                maintext().replace(f"{start_linenum}.0", f"{end_linenum - 1}.end", html)
                end_linenum = start_linenum
            open_row = (
                '<div style="overflow-x:auto;">\n<div class="autoflex-width">\n<ul class="autoflex-list">\n'
                if preferences.get(PrefKey.AUTOTABLE_WIDE_FLAG)
                else '<div class="autoflex-width">\n<ul class="autoflex-list">\n'
            )
            maintext().insert(f"{end_linenum}.0", open_row)

            # Now add CSS at end of style block
            if insert_point := maintext().search("</style", "1.0", tk.END):
                cssdef = ""
                for col in range(max_cols):
                    colname = f".autoflex-col{col + 1}"
                    # Only add if definition not already in file
                    if not maintext().search(colname, "1.0", insert_point):
                        cssdef += (
                            ("\n" if col == 0 else "")  # Separate from CSS above
                            + f"{colname} {{\n    flex-grow: 0;\n    flex-shrink: 0;\n    flex-basis: 10em;\n"
                            + ("    margin-left: 1em;\n" if col > 0 else "")
                            + "}\n"
                        )
                maintext().insert(f"{insert_point} linestart", cssdef)
        else:
            close_row = (
                "</table>\n</div>\n"
                if preferences.get(PrefKey.AUTOTABLE_WIDE_FLAG)
                else "</table>\n"
            )
            maintext().insert(f"{end_linenum}.0", close_row)
            for rev_row_num, text_row in enumerate(reversed(text_rows)):
                n_lines = text_row.count("\n") + 1  # No. of lines in original table row
                start_linenum = end_linenum - n_lines
                html = self.html_row_from_text(the_table[-1 - rev_row_num])
                # If multiline, and not the top row of the table, allow for blank line or "|  |" line above
                if (
                    multiline
                    and rev_row_num < len(text_rows) - 1
                    and re.fullmatch(
                        r"[| \u00a0]*",
                        maintext().get(
                            f"{start_linenum}.0 -1l", f"{start_linenum}.0 -1l lineend"
                        ),
                    )
                ):
                    start_linenum -= 1
                maintext().replace(f"{start_linenum}.0", f"{end_linenum - 1}.end", html)
                end_linenum = start_linenum
            open_row = (
                '<div style="overflow-x:auto;">\n<table>\n'
                if preferences.get(PrefKey.AUTOTABLE_WIDE_FLAG)
                else "<table>\n"
            )
            maintext().insert(f"{end_linenum}.0", open_row)

        maintext().clear_selection()
        maintext().set_insert_index(
            maintext().rowcol(f"{start_mark}+1l"), top_of_page=True
        )

        self.column_align_text.add_to_history(
            preferences.get(PrefKey.AUTOTABLE_COLUMN_ALIGNMENT)
        )

    def html_row_from_text(self, row_cells: list[str]) -> str:
        """Convert list of strings defining row of cells to HTML.

        Args:
            row_cells: List of strings with contents of a row of cells.

        """
        html = ["<tr>"]
        for col_num, cell in enumerate(row_cells):
            col_align = self.get_align_class(col_num)
            html.append(f'<td class="{col_align}">\n{cell}\n</td>')
        html.append("</tr>")
        return "\n".join(html)

    def html_list_element_from_text(self, row_cells: list[str]) -> str:
        """Convert list of strings defining row of cells to HTML list element.

        Args:
            row_cells: List of strings with contents of a row of cells.

        """
        html = ['<li class="autoflex-entry">']
        for col_num, cell in enumerate(row_cells):
            col_align = self.get_align_class(col_num)
            html.append(
                f'<span class="autoflex-col{col_num + 1} {col_align}">\n{cell}\n</span>'
            )
        html.append("</li>")
        return "\n".join(html)

    def get_align_class(self, col_num: int) -> str:
        """Return alignment class for column.

        Args:
            col_num: Zero-based number of column that alignment is required for.

        Returns:
            "tdl", "tdc", or "tdr" for left/center/right alignment.

        """
        # Get default l/c/r setting
        align = preferences.get(PrefKey.AUTOTABLE_DEFAULT_ALIGNMENT)[0]
        # Check if specific setting for this column
        col_align = preferences.get(PrefKey.AUTOTABLE_COLUMN_ALIGNMENT)
        if col_align and col_num < len(col_align):
            char = col_align[col_num]
            match char:
                case "l" | "L" | "<":
                    align = "l"
                case "c" | "C" | "|":
                    align = "c"
                case "r" | "R" | ">":
                    align = "r"
        return f"td{align}"


class HTMLMarkupDialog(ToplevelDialog):
    """HTML Markup dialog."""

    manual_page = "HTML_Menu#HTML_Markup"

    markup_types: ClassVar[list] = [
        ("<i>", "</i>"),
        ("<em>", "</em>"),
        ("<cite>", "</cite>"),
        ("<strong>", "</strong>"),
        ("<p>", "</p>"),
        ("<h1>", "</h1>"),
        ("<h2>", "</h2>"),
        ("<h3>", "</h3>"),
        ("<h4>", "</h4>"),
        ("<h5>", "</h5>"),
        ("<table>", "</table>"),
        ("<tr>", "</tr>"),
        ("<td>", "</td>"),
        ("<sup>", "</sup>"),
        ("<sub>", "</sub>"),
        ("<ol>", "</ol>"),
        ("<ul>", "</ul>"),
        ("<li>", "</li>"),
        ("<ins>", "</ins>"),
        ("<del>", "</del>"),
        ("<blockquote>", "</blockquote>"),
        ("<pre>", "</pre>"),
        ("<hr>", ""),
        ("<br>", ""),
        ("&nbsp;", ""),
    ]
    custom_types: ClassVar[list] = ["div", "span", "i"]
    attribute_keys: ClassVar[list] = [
        PrefKey.CUSTOM_MARKUP_ATTRIBUTE_0,
        PrefKey.CUSTOM_MARKUP_ATTRIBUTE_1,
        PrefKey.CUSTOM_MARKUP_ATTRIBUTE_2,
        PrefKey.CUSTOM_MARKUP_ATTRIBUTE_3,
    ]
    history_keys: ClassVar[list] = [
        PrefKey.CUSTOM_MARKUP_ATTRIBUTE_0_HISTORY,
        PrefKey.CUSTOM_MARKUP_ATTRIBUTE_1_HISTORY,
        PrefKey.CUSTOM_MARKUP_ATTRIBUTE_2_HISTORY,
        PrefKey.CUSTOM_MARKUP_ATTRIBUTE_3_HISTORY,
    ]

    def __init__(self) -> None:
        """Initialize HTML Markup dialog."""
        super().__init__("HTML Markup", resize_x=False, resize_y=False)

        markup_frame = ttk.LabelFrame(self.top_frame, text="Markup", padding=3)
        markup_frame.grid(row=0, column=0, sticky="NSEW")
        ncols = 5
        for col in range(ncols):
            markup_frame.columnconfigure(col, uniform="markups")
        for idx, (mopen, mclose) in enumerate(self.markup_types):
            ttk.Button(
                markup_frame,
                text="<blkq>" if mopen == "<blockquote>" else mopen,  # too long
                command=lambda mopen=mopen, mclose=mclose: self.add_markup(
                    mopen,
                    mclose,
                ),
            ).grid(row=idx // ncols, column=idx % ncols, padx=1, pady=1, sticky="NSEW")

        first_row = len(self.markup_types) // ncols
        for row, attr_key in enumerate(HTMLMarkupDialog.attribute_keys):
            pady = (10, 1) if row == 0 else (1, 1)
            cbx = Combobox(
                markup_frame,
                HTMLMarkupDialog.history_keys[row],
                textvariable=PersistentString(attr_key),
            )
            cbx.grid(
                row=first_row + row,
                column=0,
                columnspan=2,
                padx=1,
                pady=pady,
                sticky="NSEW",
            )
            for idx, markup in enumerate(HTMLMarkupDialog.custom_types):
                ttk.Button(
                    markup_frame,
                    text=f"<{markup}>",
                    command=lambda attr_key=attr_key, markup=markup, cbx=cbx: (
                        self.add_custom_markup(attr_key, markup, cbx)
                    ),
                ).grid(
                    row=first_row + row,
                    column=2 + idx,
                    padx=1,
                    pady=pady,
                    sticky="NSEW",
                )
            ttk.Button(
                self.top_frame,
                text="Remove HTML Markup From Selection",
                command=self.remove_markup,
            ).grid(row=1, column=0, pady=5)

    @classmethod
    def add_orphan_commands(cls) -> None:
        """Add orphan commands to command palette."""
        for mopen, mclose in cls.markup_types:
            menubar_metadata().add_button_orphan(
                f'HTML Markup, Apply "{mopen}"',
                lambda mopen=mopen, mclose=mclose: cls.add_markup(mopen, mclose),
            )
        for idx, attr_key in enumerate(cls.attribute_keys):
            for markup in cls.custom_types:
                menubar_metadata().add_button_orphan(
                    f'HTML Markup, Apply custom "{markup}" {idx + 1}',
                    lambda attr_key=attr_key, markup=markup: cls.add_custom_markup(
                        attr_key, markup, None
                    ),
                )
        menubar_metadata().add_button_orphan(
            "HTML Markup, Remove Markup", cls.remove_markup
        )

    @classmethod
    def add_custom_markup(
        cls, attr_key: PrefKey, markup: str, cbx: Combobox | None
    ) -> None:
        """Add custom markup around selected text, or if none, just insert it.

        Args:
            attr_key: Key to pref containing class name or attribute, e.g.
                `myclass` or `lang="fr"`.
            markup: Type of markup to add, e.g. `div`.
            cbx: Combobox to add history to (or None)

        """
        attr: str = preferences.get(attr_key)
        if cbx is not None:
            cbx.add_to_history(attr)
        # If no equals sign, it's class name(s)
        if attr and "=" not in attr:
            attr = f'class="{attr}"'
        if attr:
            attr = f" {attr}"
        cls.add_markup(f"<{markup}{attr}>", f"</{markup}>")

    @classmethod
    def add_markup(cls, pre_markup: str, post_markup: str) -> None:
        """Add given markup around selected text, or if none, just insert it.

        Args:
            pre_markup: markup to add before selection
            post_markup: markup to add after selection

        """
        maintext().undo_block_begin()

        sel_ranges = maintext().selected_ranges()
        # If no selection, create dummy range at insert point,
        # so start and end markup will just be inserted there
        if sel_ranges:
            for sel_range in sel_ranges:
                maintext().insert(sel_range.end.index(), post_markup)
                maintext().insert(sel_range.start.index(), pre_markup)
        else:
            save_insert = maintext().get_insert_index().index()
            maintext().insert(save_insert, f"{pre_markup}{post_markup}")
            maintext().focus_widget().mark_set(
                tk.INSERT, f"{save_insert}+{len(pre_markup)}c"
            )

    @classmethod
    def remove_markup(cls) -> None:
        """Remove HTML markup from selected text."""
        maintext().undo_block_begin()
        maintext().selection_ranges_store_with_marks()

        for sel_range in maintext().selected_ranges():
            matches = maintext().find_all(
                sel_range,
                r"</?[a-z](.|\n)*?>",
                regexp=True,
                wholeword=False,
                nocase=False,
            )
            for match in reversed(matches):
                idx = match.rowcol.index()
                maintext().delete(idx, f"{idx}+{match.count}c")
        for sel_range in maintext().selected_ranges():
            matches = maintext().find_all(
                sel_range,
                "&nbsp;",
                regexp=False,
                wholeword=False,
                nocase=False,
            )
            for match in reversed(matches):
                idx = match.rowcol.index()
                maintext().replace(idx, f"{idx}+{match.count}c", " ")

        maintext().selection_ranges_restore_from_marks()


class HTMLLinksDialog(ToplevelDialog):
    """HTML Links dialog."""

    manual_page = "HTML_Menu#HTML_Links%%2FAnchors"
    ilist_cols = ("Links",)

    def __init__(self) -> None:
        """Initialize HTML Links/Anchors dialog."""
        super().__init__("HTML Links & Anchors")

        internal_frame = ttk.LabelFrame(self.top_frame, text="Internal Link", padding=3)
        internal_frame.grid(row=0, column=0, sticky="NSEW", pady=3)
        internal_frame.rowconfigure(2, weight=1)
        internal_frame.columnconfigure(0, weight=1)
        internal_frame.columnconfigure(1, weight=1)
        ttk.Checkbutton(
            internal_frame,
            text="Sort Alphabetically",
            variable=PersistentBoolean(PrefKey.HTML_LINKS_ALPHABETIC),
            command=self.ilist_populate,
        ).grid(row=0, column=0, sticky="NS", columnspan=2)
        ttk.Checkbutton(
            internal_frame,
            text="Hide Page Anchors",
            variable=PersistentBoolean(PrefKey.HTML_LINKS_HIDE_PAGE),
            command=self.ilist_populate,
        ).grid(row=1, column=0, sticky="NS", padx=(0, 5))
        ttk.Checkbutton(
            internal_frame,
            text="Hide Footnote Anchors",
            variable=PersistentBoolean(PrefKey.HTML_LINKS_HIDE_FOOTNOTE),
            command=self.ilist_populate,
        ).grid(row=1, column=1, sticky="NS")

        list_frame = ttk.Frame(
            internal_frame, borderwidth=1, relief=tk.GROOVE, padding=2
        )
        list_frame.grid(row=2, column=0, sticky="NSEW", columnspan=2)
        list_frame.columnconfigure(0, weight=1)
        list_frame.rowconfigure(0, weight=1)
        self.internal_list = TreeviewList(
            list_frame, columns=self.ilist_cols, height=8, show=""
        )
        ToolTip(
            self.internal_list,
            "Click (or press Space or Return) to insert link",
            use_pointer_pos=True,
        )
        self.internal_list.column(
            0,
            minwidth=100,
            stretch=True,
            anchor=tk.W,
        )
        self.internal_list.heading(
            0,
            text=self.ilist_cols[0],
            anchor=tk.W,
        )
        self.internal_list.grid(row=0, column=0, sticky=tk.NSEW)

        i_scrollbar = ttk.Scrollbar(
            list_frame, orient=tk.VERTICAL, command=self.internal_list.yview
        )
        i_scrollbar.grid(row=0, column=1, sticky=tk.NS)
        self.internal_list.configure(yscrollcommand=i_scrollbar.set)
        self.ilist_populate()

        mouse_bind(self.internal_list, "1", self.insert_ilink)
        self.internal_list.bind("<Return>", lambda _: self.insert_ilink(None))
        self.internal_list.bind("<space>", lambda _: self.insert_ilink(None))

        external_frame = ttk.LabelFrame(self.top_frame, text="External Link", padding=3)
        external_frame.grid(row=1, column=0, sticky="NSEW", pady=3)
        external_frame.columnconfigure(0, weight=1)
        self.elink_variable = tk.StringVar()
        self.e_entry = ttk.Entry(external_frame, textvariable=self.elink_variable)
        self.e_entry.grid(row=0, column=0, sticky="NSEW")
        ttk.Button(external_frame, text="Browse", command=self.browse_elink).grid(
            row=0, column=1, padx=(2, 0)
        )
        ttk.Button(external_frame, text="Insert Link", command=self.insert_elink).grid(
            row=1, column=0, columnspan=2, pady=(3, 0)
        )

        anchor_frame = ttk.LabelFrame(self.top_frame, text="Anchor", padding=3)
        anchor_frame.grid(row=2, column=0, sticky="NSEW", pady=3)
        anchor_frame.columnconfigure(0, weight=1)
        ttk.Button(
            anchor_frame, text="Insert Anchor At Selection", command=self.insert_anchor
        ).grid(row=0, column=0)

    def insert_ilink(self, event: tk.Event | None) -> None:
        """Insert internal link corresponding to row clicked.

        Args:
            event: Event containing location of mouse click. If None, use focused row.

        """
        if event is None:
            row_id = self.internal_list.focus()
            if not row_id:
                return
        else:
            row_id, _ = self.internal_list.identify_rowcol(event)
        row = self.internal_list.set(row_id)
        try:
            ilink = row[self.ilist_cols[0]]
        except KeyError:
            return
        if SEP_CHAR in ilink:  # Ignore separator
            return
        sel_ranges = maintext().selected_ranges()
        if not sel_ranges:
            sel_ranges.append(
                IndexRange(maintext().get_insert_index(), maintext().get_insert_index())
            )
        maintext().insert(sel_ranges[0].end.index(), "</a>")
        maintext().insert(sel_ranges[0].start.index(), f'<a href="{ilink}">')
        maintext().set_insert_index(sel_ranges[0].start, focus=False)

    def ilist_populate(self) -> None:
        """Populate list with internal id values."""
        for child in self.internal_list.get_children():
            self.internal_list.delete(child)

        matches = maintext().find_all(
            maintext().start_to_end(),
            r"(?<=\bid *= *['\"]).+?(?=['\"])",
            regexp=True,
            wholeword=False,
            nocase=True,
        )
        link_list: list[str] = []
        for match in matches:
            text = maintext().get_match_text(match)
            if preferences.get(PrefKey.HTML_LINKS_HIDE_PAGE) and text.startswith(
                "Page_"
            ):
                continue
            if preferences.get(PrefKey.HTML_LINKS_HIDE_FOOTNOTE) and text.startswith(
                ("Footnote_", "FNanchor_")
            ):
                continue
            link_list.append(f"#{text}")

        if preferences.get(PrefKey.HTML_LINKS_ALPHABETIC):
            link_list.sort()

        # If there's selected text, list exactly matching link(s) first, then
        # any links that contain words from the selection at the top
        separator = SEP_CHAR * 100
        if sel_text := maintext().selected_text():
            sel_text = make_anchor(sel_text)
            l_test = f"#{sel_text}".lower()
            matching_links = [link for link in link_list if l_test == link.lower()]
            # Separate identical links from matching links
            if matching_links:
                matching_links.append(separator)

            search_words = [w.lower() for w in sel_text.split("_") if w]
            for link in link_list:
                parts = link.lower().lstrip("#").split("_")
                if (
                    any(word in parts for word in search_words)
                    and link not in matching_links
                ):
                    matching_links.append(link)
            for link in matching_links:
                self.internal_list.insert("", tk.END, values=(link,))
            # Separate matching links from all links
            if matching_links and matching_links[-1] != separator:
                self.internal_list.insert("", tk.END, values=(separator,))

        # Now add all links at bottom of list
        for link in link_list:
            self.internal_list.insert("", tk.END, values=(link,))

        self.internal_list.select_and_focus_by_index(0)

    def insert_elink(self) -> None:
        """Insert external link from entry field."""
        sel_ranges = maintext().selected_ranges()
        if not sel_ranges:
            sel_ranges.append(
                IndexRange(maintext().get_insert_index(), maintext().get_insert_index())
            )
        maintext().insert(sel_ranges[0].end.index(), "</a>")
        maintext().insert(
            sel_ranges[0].start.index(), f'<a href="{self.elink_variable.get()}">'
        )
        maintext().set_insert_index(sel_ranges[0].start, focus=False)

    def browse_elink(self) -> None:
        """Browse for file to link to."""
        linkname = FileDialog.askopenfilename(title="Choose File")
        grab_focus(self, self.e_entry)
        self.e_entry.icursor(tk.END)
        if not linkname:
            return
        filename = the_file().filename
        if is_windows():  # Always want forward slashes in HTML
            linkname = linkname.replace("\\", "/")
            filename = filename.replace("\\", "/")
        # Strip common path to make chosen filename relative to project folder
        common = os.path.commonpath((filename, linkname))
        linkname = linkname[len(common) :].removeprefix("/")
        self.elink_variable.set(linkname)

    def insert_anchor(self) -> None:
        """Insert anchor for selected text."""
        sel_ranges = maintext().selected_ranges()
        if not sel_ranges:
            sel_ranges.append(
                IndexRange(maintext().get_insert_index(), maintext().get_insert_index())
            )
        sel_text = make_anchor_id(maintext().selected_text())
        maintext().insert(sel_ranges[0].start.index(), f'<a id="{sel_text}"></a>')
        maintext().set_insert_index(sel_ranges[0].start, focus=False)


def file_check(dialog: CheckerDialog) -> bool:
    """Check that there's an HTML file open and it's saved."""
    current_fn = the_file().filename
    # Ensure there's an open html file
    if not current_fn or not current_fn.endswith(".html"):
        messagebox.showinfo(
            title="No Open HTML File",
            message="To use this function, open an HTML file.",
        )
        return False
    # If the file is modified, allow user to save first
    if maintext().is_modified():
        save = messagebox.askyesnocancel(
            title="Save document?",
            message="Save changes to document first?",
            detail="Validator will not check any unsaved changes.",
            icon=messagebox.WARNING,
        )
        # If Cancel from messagebox, return & do nothing
        # If No from messagebox, continue to run tool without saving file
        # If Yes from messagebox, save file before running tool
        # if Cancel from save-as dialog (probably can't happen since we have a filename), return & do nothing
        if save is None or (save and not the_file().save_file()):
            Busy.unbusy()
            dialog.lift()
            return False
        dialog.lift()
    return True


def latex_svg_convert() -> None:
    """Convert file using m2svg."""
    filepath = the_file().filename
    root, ext = os.path.splitext(filepath)
    tmp_file = f"{root}_tempsvg{ext}"
    err_file = f"{root}_svgerr.err"
    err_base = os.path.basename(err_file)
    svg_file = f"{root}_svg{ext}"

    m2svg = shutil.which("m2svg")
    if not m2svg:
        logger.error("Unable to find m2svg on the PATH")
        return

    Busy.busy()
    # Write to temp file in case user hasn't saved
    with open(tmp_file, "w", encoding="utf-8") as f:
        f.write(maintext().get_text())
    # Run m2svg and capture stdout & stderr
    with open(err_file, "w", encoding="utf-8") as err:
        subprocess.run(  # noqa: S603 - command is not "untrusted input"
            [m2svg, "-i", tmp_file, "-o", svg_file],
            stdout=err,
            stderr=subprocess.STDOUT,
            cwd=os.path.dirname(filepath),
            text=True,
            shell=is_windows(),
            check=False,
        )
    # Check if anything in err_file, except "...Finished"
    try:
        with open(err_file, encoding="utf-8") as fh:
            for line in fh:
                if (
                    line == ""
                    or re.match("m2svg version", line)
                    or re.fullmatch(r"\.+Finished\s*", line)
                ):
                    continue
                logger.error(f"Errors during conversion - check details in {err_base}")
                break
    except OSError:
        logger.error("Unable to read m2svg results")
    with contextlib.suppress(OSError):
        os.remove(tmp_file)
    Busy.unbusy()


def latex_undo_autogen() -> None:
    """Undo some of the changes that HTML autogen makes."""
    changes = {
        "&amp;": "&",
        "&lt;": "<",
        "&gt;": ">",
        "<sub>": "_{",
        "</sub>": "}",
        "<sup>": "^{",
        "</sup>": "}",
    }

    Busy.busy()
    maintext().undo_block_begin()

    endmark = "latex_undo_autogen"
    start = "1.0"
    while True:
        # Find start/end of LaTeX markup: \[, \(, \], or \)
        start_idx = maintext().search(r"\\[[(]", start, tk.END, regexp=True)
        if not start_idx:
            break
        end_idx = maintext().search(r"\\[])]", start_idx, tk.END, regexp=True)
        if not end_idx:
            break
        # Mark end, since edits will affect column numbers
        maintext().mark_set(endmark, end_idx)

        # Undo changes within the range
        for key, replacement in changes.items():
            search_start = start_idx
            while idx := maintext().search(key, search_start, endmark):
                maintext().replace(idx, f"{idx}+{len(key)}c", replacement)
                search_start = f"{idx}+{len(replacement)}c"

        # Start next search at the end of the previous markup
        start = maintext().index(endmark)

    Busy.unbusy()


def latex_convert_pageseps() -> None:
    r"""Convert LaTeX page seps `\\PageSep{nnn}` to GG page seps."""
    Busy.busy()
    maintext().undo_block_begin()

    page_details = PageDetails()
    start_idx = "1.0"
    png_num = 0
    while True:
        start_idx = maintext().search(
            r"^\\(DP)?PageSep\{|^%+ *---+File:", start_idx, tk.END, regexp=True
        )
        if not start_idx:
            break
        latex_sep = maintext().get(start_idx, f"{start_idx} lineend")
        # Try to deal with the most common LaTeX page sep formats
        # \\DPPageSep{123.png}{89}
        if match := re.match(
            r"\\DPPageSep\{(.+?)\.png\}\{(.+?)\}", latex_sep, flags=re.IGNORECASE
        ):
            png_str = str(match.group(1))
            folio_str = str(match.group(2))
        # \\PageSep{89}
        elif match := re.match(r"\\PageSep\{(.+?)\}", latex_sep, flags=re.IGNORECASE):
            png_num += 1  # No PNG given, just use next in sequence
            png_str = str(png_num)
            folio_str = str(match.group(1))
        # %% -----File: 123.png---Folio 89-------
        elif match := re.match(
            r"%+ *---+File: *(.+?)\.png[- ]+Folio +([^ -]+)",
            latex_sep,
            flags=re.IGNORECASE,
        ):
            png_str = str(match.group(1))
            folio_str = str(match.group(2))
        # Can't make sense of it - ignore
        else:
            continue
        if len(png_str) < 4:
            png_str = "0" * (4 - len(png_str)) + png_str
        # Cope with Roman and Arabic folio numbers
        try:
            num = roman.fromRoman(folio_str.upper())
            style = STYLE_ROMAN
        except roman.InvalidRomanNumeralError:
            try:
                num = int(folio_str)
                style = STYLE_ARABIC
            except ValueError:
                continue
        page_details[png_str] = PageDetail(start_idx, style, str(num))
        # Convert to a standard page sep line
        standard_line = f"-----File: {png_str}.png"
        standard_line += "-" * (75 - len(standard_line))
        maintext().replace(start_idx, f"{start_idx} lineend", standard_line)
        # Search from next line
        start_idx = f"{start_idx} lineend"

    # If any LaTeX page seps found, calculate the label strings, store in File class,
    # and set up page marks at each position.
    if page_details:
        page_details.recalculate()
        the_file().page_details = page_details
        the_file().set_page_marks(page_details)

    Busy.unbusy()
