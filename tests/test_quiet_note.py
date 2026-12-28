"""The line on the quiet picture (paperpi.quiet_note)."""

from datetime import datetime

import pytest
from epdlib import ScreenMode
from PIL import Image

from paperpi import quiet_note
from paperpi.quiet_note import add_note, note_text, strip_height

MODES = [ScreenMode.bw(), ScreenMode.gray(16), ScreenMode.palette(), ScreenMode.rgb()]
SIZES = [(1200, 825), (800, 480), (480, 800), (264, 176), (122, 250)]


def test_the_time_has_24_hours():
    assert note_text(datetime(2026, 10, 6, 8, 0)) == "Sleeping until 08:00"


def test_the_strip_is_a_sixteenth_of_the_short_side_and_at_least_16_pixels():
    assert [strip_height(*size) for size in SIZES] == [52, 30, 30, 16, 16]


@pytest.mark.parametrize("color", ["black", "white"])
@pytest.mark.parametrize("place", ["top", "bottom"])
@pytest.mark.parametrize("mode", MODES, ids=lambda mode: mode.kind)
@pytest.mark.parametrize("size", SIZES)
def test_the_line_is_added_next_to_the_picture(size, mode, place, color):
    width, height = size
    strip = strip_height(*size)
    picture = Image.new(mode.pil_mode, (width, height - strip), color)
    full = add_note(picture, size, mode, "Sleeping until 08:00", place)
    assert full.size == size and full.mode == mode.pil_mode
    top = 0 if place == "top" else height - strip
    rest = strip if place == "top" else 0
    assert full.crop((0, rest, width, rest + picture.height)).tobytes() == picture.tobytes()
    line = full.crop((0, top, width, top + strip)).convert("L")
    # The strip is black with white text, whatever the picture looks like.
    assert line.getpixel((0, 0)) == 0
    assert line.getextrema() == (0, 255)


@pytest.mark.parametrize("size", SIZES)
def test_the_whole_line_fits(size):
    strip = strip_height(*size)
    layout = quiet_note._layout(strip).prepare(size[0], strip, ScreenMode.bw())
    assert layout.text_fit("note", "Sleeping until 00:00").complete
