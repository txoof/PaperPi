"""The line "Sleeping until 08:00" on the picture that stays up in quiet hours.

The plugin draws its picture a little lower than the screen (see :func:`strip_height`), and
:func:`add_note` draws the line in the strip that is left, so nothing is covered.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from epdlib import Layout, ScreenMode
from PIL import Image

from . import fonts


def _layout(height: int) -> Layout:
    """The line in a strip of ``height``: white on black, and smaller than the strip."""
    block = {
        "name": "note",
        "type": "text",
        "size": 1,
        "font": fonts.LATO_BOLD,
        "font_size": {"pixels": max(12, round(height * 0.6))},
        "sample": "Sleeping until 00:00",
        "align": "center",
        "valign": "center",
        "fill": "white",
        "background": "black",
    }
    return Layout({"column": [block]})


def note_text(end: datetime) -> str:
    """What the line says when quiet hours end at ``end``."""
    return f"Sleeping until {end:%H:%M}"


def strip_height(width: int, height: int) -> int:
    """The height in pixels of the line's strip on a screen of ``width`` by ``height``."""
    return max(16, round(min(width, height) / 16))


def add_note(
    picture: Image.Image,
    size: tuple[int, int],
    mode: ScreenMode,
    text: str,
    place: Literal["top", "bottom"],
) -> Image.Image:
    """A picture of ``size`` with ``picture`` (as wide, and ``strip_height`` lower) and
    ``text`` above or below it."""
    width, height = size
    top = place == "top"
    strip_size = (width, height - picture.height)
    strip = _layout(strip_size[1]).prepare(*strip_size, mode).render({"note": text})
    full = Image.new(picture.mode, size)
    full.paste(picture, (0, strip.height if top else 0))
    full.paste(strip.convert(picture.mode), (0, 0 if top else picture.height))
    return full
