"""Config text made from the settings (paperpi.example) and the plugin list."""

import dataclasses
import re
import tomllib
from pathlib import Path

import pytest
from pydantic import BaseModel, Field, SecretStr

from paperpi import config, plugins
from paperpi.example import _check_reads_back, example_config, plugin_block, setup_config
from paperpi.plugin import PluginEntry, PluginSettings
from paperpi.web import password

EXAMPLE_FILE = Path(__file__).parent.parent / "paperpi.example.toml"
HEAD = 'config_version = 1\n[display]\ntype = "virtual"\n'


def test_example_file_is_up_to_date():
    assert EXAMPLE_FILE.read_text() == example_config(), (
        "paperpi.example.toml is out of date; make it again with "
        "uv run paperpi example-config --fixed-ids -o paperpi.example.toml --force"
    )


def test_example_file_works_as_it_is():
    loaded = config.parse(EXAMPLE_FILE.read_text())
    # The weather blocks wait for the user's own email address (met.no's terms).
    assert [(p.level, p.message, p.where) for p in loaded.problems] == [
        ("warning", "not shown until these required settings are filled in: email", where)
        for where in ("[[plugin]] 'met_no-3a91d2f4'", "[[plugin]] 'met_no-b7e40c19'")
    ]
    assert [p.entry.id for p in loaded.plugins if p.shown] == ["basic_clock-5c1e0a7b"]
    assert [(p.entry.id, p.entry.label, p.plugin.type) for p in loaded.plugins] == [
        ("basic_clock-5c1e0a7b", "Clock", "basic_clock"),
        ("met_no-3a91d2f4", "Weather Berlin", "met_no"),
        ("met_no-b7e40c19", "Weather Rio", "met_no"),
    ]
    assert loaded.plugin("met_no-b7e40c19").settings.place == "Rio"


def test_the_example_shows_an_optional_schedule_and_a_new_install_does_not():
    assert config.parse(example_config()).schedule is None
    assert "schedule" not in setup_config()
    # The three commented lines work once the # is removed.
    made = re.sub(r"^#(\[schedule|from =|to =)", r"\1", example_config(), flags=re.MULTILINE)
    loaded = config.parse(made)
    assert [p for p in loaded.problems if "schedule" in str(p)] == []
    assert loaded.schedule.quiet.start.hour == 23 and loaded.schedule.windows == ()


def test_the_web_password_stays_in_its_part_when_the_example_schedule_is_used(tmp_path):
    file = tmp_path / "paperpi.toml"
    file.write_text(example_config())
    password._save_password_hash(file, "a hash")
    made = re.sub(r"^#(\[schedule|from =|to =)", r"\1", file.read_text(), flags=re.MULTILINE)
    loaded = config.parse(made)
    assert loaded.web.password_hash == "a hash" and loaded.schedule.quiet is not None


def test_setup_config_shows_the_clock_and_the_setup_screen():
    loaded = config.parse(setup_config({"type": "it8951", "model": "9.7", "vcom": -1.90}))
    assert [p for p in loaded.problems if p.level != "hint"] == []
    assert (loaded.display.type, loaded.display.model, loaded.display.vcom) == (
        "it8951",
        "9.7",
        -1.9,
    )
    assert [(p.entry.id, p.plugin.type, p.layout, p.shown) for p in loaded.plugins] == [
        ("basic_clock-8d2f6e30", "basic_clock", "time", True),
        ("splash_screen-1b4c9a57", "splash_screen", "setup", True),
    ]


def test_the_examples_ids_have_the_form_the_library_makes():
    # The repository's copy has fixed IDs, so the file stays the same (#263).
    for made in (example_config(), setup_config()):
        for p in config.parse(made).plugins:
            assert re.fullmatch(rf"{p.plugin.type}-[0-9a-f]{{8}}", p.entry.id)
    # A user's own copy gets new ones.
    fixed = [p.entry.id for p in config.parse(example_config()).plugins]
    fresh = [p.entry.id for p in config.parse(example_config(fresh=True)).plugins]
    assert len(set(fresh)) == 3 and not set(fresh) & set(fixed)


def uncomment(text):
    """Remove the # in front of every setting that has a value, e.g. ``# hours = 24``."""
    return re.sub(r"^# (\w+ = .+)$", r"\1", text, flags=re.MULTILINE)


@pytest.mark.parametrize("plugin_type", plugins.available())
def test_every_default_shown_is_a_valid_setting(plugin_type):
    # Uncommenting every setting gives a block that loads without problems, so each
    # default is written correctly and is a setting the plugin really has.
    plugin = plugins.load(plugin_type)
    block = plugin_block(plugin, "Test", shared=True)
    loaded = config.parse(HEAD + uncomment(block))
    waits = [f"not shown until these required settings are filled in: {', '.join(plugin.required)}"]
    assert [p.message for p in loaded.problems if p.level != "hint"] == (
        waits if plugin.required else []
    )
    found = loaded.plugin("Test")
    assert found.settings == plugin.settings()
    assert found.refresh == plugin.refresh
    assert found.layout == plugin.default_layout
    assert found.level == plugin.level
    assert (found.storage_mb, found.storage_days) == (plugin.storage_mb, plugin.storage_days)
    assert found.show_in_quiet_hours == bool(plugin.show_in_quiet_hours)
    skip = {"id", "type", "refresh", "level", "layout", "storage_mb", "storage_days"}
    skip.add("show_in_quiet_hours")
    default = PluginEntry(id="Test", type=plugin_type)
    assert found.entry.model_dump(exclude=skip) == default.model_dump(exclude=skip)


def test_every_default_in_the_example_is_valid():
    # Also the [display] part.
    loaded = config.parse(uncomment(example_config()))
    waiting = "not shown until these required settings are filled in: email"
    assert [p.message for p in loaded.problems if p.level != "hint"] == [waiting, waiting]
    assert loaded.display.size == config.DisplaySettings(type="virtual").size


@pytest.mark.parametrize("plugin_type", plugins.available())
def test_block_lists_every_setting_of_the_plugin(plugin_type):
    plugin = plugins.load(plugin_type)
    block = plugin_block(plugin, "Test")
    for key in plugin.settings.model_fields:
        assert re.search(rf"^# {key} =", block, re.MULTILINE), key
    comments = " ".join(line[2:] for line in block.splitlines() if line.startswith("# "))
    assert f'Layouts (values for "layout"): {", ".join(plugin.layouts)}' in comments  # wrapped
    assert "# refresh =" in block and "# layout =" in block
    assert f"# level = {plugin.level!r}".replace("'", '"') in block
    assert "display_time" not in block  # the other shared settings only with shared=True
    full = plugin_block(plugin, "Test", shared=True)
    keys = set(PluginEntry.model_fields) - {"id", "type"}
    if plugin.show_in_quiet_hours is None:
        keys.remove("show_in_quiet_hours")
        assert "show_in_quiet_hours" not in block + full
    for key in keys:
        assert re.search(rf"^# {key} =", full, re.MULTILINE), key


def test_block_sets_the_values_given_and_says_what_each_setting_is():
    clock = plugins.load("basic_clock")
    values = {"name": 'Clock "big"', "hours": 12, "refresh": 120.0, "layout": None}
    block = plugin_block(clock, "big", values)
    assert '[[plugin]]\nid = "big"\nname = "Clock \\"big\\""\ntype = "basic_clock"\n' in block
    assert "\n# 12-hour (3:45 PM) or 24-hour (15:45) clock\nhours = 12\n" in block
    assert "\nrefresh = 120\n" in block  # 120, not 120.0
    assert "# refresh =" not in block  # set, so not repeated as a comment
    assert '# layout = "time"' in block  # None: not set, shown with its default
    assert config.parse(HEAD + block).plugin("big").settings.hours == 12


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"hours": 13}, "Input should be 12 or 24"),
        ({"houres": 12}, "basic_clock has no setting 'houres'; it has: hours, name, enabled"),
        ({"id": "Other"}, "has no setting 'id'"),
        ({"display_time": -1}, "greater than 0"),
        ({"layout": "nope"}, "basic_clock has no layout 'nope'"),
    ],
)
def test_block_refuses_values_the_plugin_would_not_accept(values, message):
    with pytest.raises(ValueError, match=re.escape(message)):
        plugin_block(plugins.load("basic_clock"), "Clock", values)


def test_block_refuses_what_paperpi_could_not_read_back():
    # Control characters such as ESC are refused.
    with pytest.raises(ValueError, match="control characters"):
        plugin_block(plugins.load("basic_clock"), "b", {"name": "B\x1bad"})
    # Characters Python counts as line breaks, which the web interface's line counting skips.
    for name in ["a\u2028b", "a\u2029b", "a\x85b"]:
        with pytest.raises(ValueError, match="control characters"):
            plugin_block(plugins.load("basic_clock"), "b", {"name": name})
    with pytest.raises(ValueError, match="only letters, digits"):
        plugin_block(plugins.load("basic_clock"), "B\x1bad")


def test_check_reads_back_refuses_text_python_cannot_read():
    # tomlkit before 0.15.2 wrote ESC as \e, which Python's TOML reader refuses.
    values = {"id": "b", "type": "met_no", "place": "B\x1bad"}
    text = '[[plugin]]\nid = "b"\ntype = "met_no"\nplace = "B\\ead"\n'
    with pytest.raises(ValueError, match="reads it back:"):
        _check_reads_back(text, values)
    # Text Python reads, but as different values.
    with pytest.raises(ValueError, match="reads it back the same"):
        _check_reads_back(text.replace("B\\ead", "Bad"), values)
    _check_reads_back(text.replace("\\e", "\\u001b"), values)


def test_config_file_refuses_control_characters_in_names():
    loaded = config.parse(
        HEAD + '[[plugin]]\nid = "a"\nname = "A\\u001b[31m"\ntype = "basic_clock"\n'
    )
    assert loaded.plugins == []
    assert "control characters" in loaded.problems[0].message


class Part(BaseModel):
    a: int = 1
    b: str = "x"


class Settings(PluginSettings):
    shade: str | None = Field(None, description="Colour")
    size: int = Field(3, description="How large. A very long help text that goes on and on " * 3)
    token: SecretStr = Field(SecretStr("default-secret"), description="API key")
    kinds: list[str] = Field(["a", "b"], description="Kinds")
    empty: list[str] = Field(default_factory=list, description="Made by a function")
    part: Part = Field(Part(), description="A group of settings")
    parts: list[Part] = Field([Part(a=2)], description="Several groups")


def test_values_without_default_long_help_secrets_lists_and_groups():
    plugin = dataclasses.replace(
        plugins.load("basic_clock"), settings=Settings, description="Two\nlines"
    )
    block = plugin_block(plugin, "Test", {"token": "my-key", "part": {"a": 5}})
    assert "\n# shade =\n" in block  # no value to show
    assert "default-secret" not in block  # a secret default is never written
    assert '\ntoken = "my-key"\n' in block  # a secret that is set is
    assert '\n# kinds = ["a", "b"]\n' in block
    assert "\n# empty = []\n" in block
    assert "\npart = {a = 5}\n" in block
    assert '\n# parts = [{a = 2, b = "x"}]\n' in block
    assert block.startswith("# basic_clock: Two lines\n")
    assert max(len(line) for line in block.splitlines()) <= 100  # long help is wrapped
    # Uncommented, the block reads back as valid settings (it is not a real plugin, so it
    # is checked here, not by loading a config).
    read = tomllib.loads(uncomment(block))["plugin"][0]
    settings = Settings.model_validate(
        {k: v for k, v in read.items() if k in Settings.model_fields}
    )
    assert settings.part == Part(a=5)
    assert settings.parts == [Part(a=2)]
    assert settings.empty == []


def test_choices_are_listed_when_the_help_does_not_name_them():
    text = example_config()
    assert "# Turn the picture, in degrees. One of: 0, 90, 180, 270\n# rotation = 0" in text
    assert "# When it is shown: alert, interrupt or rotation. Leave it" in text  # named already
    assert 'what it can show. One of: "bw", "gray4", "gray16", "7color", "rgb"\n' in text
    # "C" is in "Celsius", but not as a word of its own.
    assert '# Degrees Celsius or Fahrenheit. One of: "C", "F"\n' in text
    assert "\n# display_time = 120\n" in text  # 120, not 120.0


def test_plugin_rows():
    text = (
        HEAD
        + '[[plugin]]\nid = "Clock"\ntype = "basic_clock"\n'
        + '[[plugin]]\nid = "Big"\ntype = "basic_clock"\nenabled = false\nrefresh = 300\n'
        + 'layout = "time_date"\ndisplay_time = 90\nlevel = "interrupt"\n'
        + "storage_mb = 20000\nstorage_days = 0\n"
        + '[[plugin]]\nid = "Broken"\ntype = "basic_clock"\nhours = 13\n'
    )
    rows = config.plugin_rows(config.parse(text))
    assert rows == [
        config.PluginRow(
            "Clock", "Clock", "basic_clock", True, "rotation", 120, 60, "time", 500, 30
        ),
        config.PluginRow(
            "Big", "Big", "basic_clock", False, "interrupt", 90, 300, "time_date", 20000, 0
        ),
    ]


def test_block_marks_the_required_settings():
    block = plugin_block(plugins.load("met_no"), "Weather", {"lat": 1, "lon": 2})
    assert "# Latitude of the place, e.g. 52.52 (required)\nlat = 1\n" in block
    assert 'terms of service ask for one) (required)\n# email = ""\n' in block
    assert "Berlin (else lat, lon)\n# place" in block  # not required


@pytest.mark.parametrize("plugin_type", ["lms_client", "librespot_client"])
def test_music_blocks_show_the_quiet_hours_default_and_why(plugin_type):
    plugin = plugins.load(plugin_type)
    for shared in (False, True):
        text = plugin_block(plugin, "music", shared=shared)
        assert "# show_in_quiet_hours = true" in text
        said = " ".join(text.replace("#", "").split())
        assert f"it is on unless you change it. {plugin.show_in_quiet_hours_reason}" in said
    text = plugin_block(plugin, "music", {"show_in_quiet_hours": False})
    assert "\nshow_in_quiet_hours = false" in text


def test_other_blocks_dont_have_show_in_quiet_hours():
    plugin = plugins.load("basic_clock")
    assert "show_in_quiet_hours" not in plugin_block(plugin, "clock", shared=True)
    with pytest.raises(ValueError, match="no setting 'show_in_quiet_hours'"):
        plugin_block(plugin, "clock", {"show_in_quiet_hours": True})
