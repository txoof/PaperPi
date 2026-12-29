import tomllib

import pytest

from paperpi import example, plugins
from paperpi.web import config_file
from paperpi.web.config_file import ChangedMeanwhile, EditError

CONFIG = """\
config_version = 1
[display]
type = "virtual"

# the clock in the kitchen
[[plugin]]
id = "Clock"
type = "basic_clock"
# refresh = 60

# words
[[plugin]]
id = "Words"
type = "word_clock"
enabled = true  # for now
[plugin.extra]
a = 1

[web]
port = 8081
"""


def names(text):
    return [b["id"] for b in tomllib.loads(text).get("plugin", [])]


def test_blocks_start_at_their_comments():
    found = config_file.blocks(CONFIG)
    lines = CONFIG.splitlines()
    assert [lines[b.start] for b in found] == ["# the clock in the kitchen", "# words"]
    assert [lines[b.header] for b in found] == ["[[plugin]]", "[[plugin]]"]
    # The second block holds its [plugin.extra] part, not [web].
    assert lines[found[1].own_end] == "[plugin.extra]"
    assert lines[found[1].end] == "[web]"


def test_moving_a_block_takes_its_comments_and_parts_along():
    moved = config_file.move(CONFIG, 1, "Words", -1)
    assert names(moved) == ["Words", "Clock"]
    assert moved.index("# words") < moved.index('id = "Words"') < moved.index("[plugin.extra]")
    assert moved.index("[plugin.extra]") < moved.index("# the clock in the kitchen")
    assert tomllib.loads(moved)["plugin"][0]["extra"] == {"a": 1}
    assert tomllib.loads(moved)["web"] == {"port": 8081}
    # And back again: the same settings, nothing lost.
    back = config_file.move(moved, 0, "Words", 1)
    assert tomllib.loads(back) == tomllib.loads(CONFIG)
    for comment in ["# the clock in the kitchen", "# refresh = 60", "# words", "# for now"]:
        assert back.count(comment) == 1


def test_a_block_cant_move_past_the_ends():
    with pytest.raises(EditError, match="can't move further"):
        config_file.move(CONFIG, 0, "Clock", -1)
    with pytest.raises(EditError, match="can't move further"):
        config_file.move(CONFIG, 1, "Words", 1)


def test_a_block_can_move_to_any_place():
    three = CONFIG + '\n[[plugin]]\nid = "Moon"\ntype = "moon_phase"\n'
    first = config_file.move_to(three, 2, "Moon", 0)
    assert names(first) == ["Moon", "Clock", "Words"]
    assert first.index("# the clock in the kitchen") < first.index('id = "Clock"')
    last = config_file.move_to(first, 0, "Moon", 2)
    assert tomllib.loads(last) == tomllib.loads(three)
    assert config_file.move_to(three, 1, "Words", 1) == three
    with pytest.raises(EditError, match="can't move there"):
        config_file.move_to(three, 1, "Words", 3)
    with pytest.raises(EditError, match="changed after this page was opened"):
        config_file.move_to(three, 1, "Clock", 0)


def test_removing_a_block_removes_its_comments():
    removed = config_file.remove(CONFIG, 0, "Clock")
    assert names(removed) == ["Words"]
    assert "kitchen" not in removed and "# refresh" not in removed
    gone = config_file.remove(removed, 0, "Words")
    assert "plugin" not in tomllib.loads(gone)
    assert tomllib.loads(gone)["web"] == {"port": 8081}


def test_switching_off_and_on():
    off = config_file.set_enabled(CONFIG, 0, "Clock", False)
    assert 'type = "basic_clock"\nenabled = false\n' in off
    assert config_file.set_enabled(off, 0, "Clock", True) == CONFIG
    # An "enabled" line written by hand is changed; switching on removes it (the default).
    words_off = config_file.set_enabled(CONFIG, 1, "Words", False)
    assert tomllib.loads(words_off)["plugin"][1]["enabled"] is False
    assert (
        "enabled"
        not in tomllib.loads(config_file.set_enabled(words_off, 1, "Words", True))["plugin"][1]
    )


def test_adding_a_block_after_the_last_plugin():
    block = example.plugin_block(plugins.load("dec_binary_clock"), "Dots", {})
    added = config_file.add(CONFIG, block)
    assert names(added) == ["Clock", "Words", "Dots"]
    assert added.index('id = "Dots"') < added.index("[web]")
    assert tomllib.loads(added)["web"] == {"port": 8081}
    # A file without plugins: at the end.
    empty = 'config_version = 1\n[display]\ntype = "virtual"'
    assert names(config_file.add(empty, block)) == ["Dots"]


SCHEDULE = """\
# rest at night
[schedule.quiet]
from = "23:00"  # bedtime
to = "07:00"
plugin = "Words"

# mornings
[[schedule.window]]
from = "08:00"
to = "09:00"
# the order matters
plugins = ["Words", "Clock"]
"""


@pytest.mark.parametrize("before_plugins", [True, False])
def test_adding_changing_and_removing_a_plugin_leaves_the_schedule_as_it_is(before_plugins):
    if before_plugins:
        text = CONFIG.replace("# the clock", f"{SCHEDULE}\n# the clock")
    else:
        text = f"{CONFIG}\n{SCHEDULE}"
    block = example.plugin_block(plugins.load("dec_binary_clock"), "Dots", {})
    added = config_file.add(text, block)
    changed = config_file.set_settings(added, 2, "Dots", {"display_time": 30})
    off = config_file.set_enabled(changed, 1, "Words", False)
    moved = config_file.move(off, 2, "Dots", -1)
    removed = config_file.remove(moved, 1, "Dots")
    for made in (added, changed, off, moved, removed):
        assert SCHEDULE in made
        assert tomllib.loads(made)["schedule"] == tomllib.loads(SCHEDULE)["schedule"]


def test_a_block_changed_meanwhile_is_not_touched():
    with pytest.raises(ChangedMeanwhile):
        config_file.remove(CONFIG, 0, "Words")
    with pytest.raises(ChangedMeanwhile):
        config_file.move(CONFIG, 5, "Clock", 1)


def test_files_it_doesnt_understand_are_not_changed():
    # A [[plugin]] line inside a multi-line string is not a block...
    text = CONFIG.replace('type = "virtual"', 'type = "virtual"\nnote = """\n[[plugin]]\n"""')
    assert names(config_file.remove(text, 0, "Clock")) == ["Words"]
    # ... and a header written in another way is not found, so nothing is changed.
    quoted = CONFIG.replace('[[plugin]]\nid = "Words"', '[["plugin"]]\nid = "Words"')
    with pytest.raises(EditError, match="config file itself"):
        config_file.move(quoted, 0, "Clock", 1)
    with pytest.raises(EditError, match="not valid TOML"):
        config_file.move("[[plugin]\n", 0, "Clock", 1)


def test_copy_keeps_settings_and_comments_inside_the_block():
    text = (
        '[[plugin]]\nid = "A"\ntype = "basic_clock"\n# keep this\nrefresh = 30\n'
        '\n[[plugin]]\nid = "B"\ntype = "basic_clock"\n'
    )
    new = config_file.copy(text, 0, "A", "basic_clock-new", "A (copy)")
    found = tomllib.loads(new)["plugin"]
    assert [b["id"] for b in found] == ["A", "basic_clock-new", "B"]
    assert found[1] == {
        "id": "basic_clock-new",
        "name": "A (copy)",
        "type": "basic_clock",
        "refresh": 30,
        "enabled": False,
    }
    assert new.count("# keep this") == 2
    assert new.count('id = "A"') == 1


@pytest.mark.parametrize("enabled", ["", "enabled = true\n", "enabled = false\n"])
@pytest.mark.parametrize("name", ["", 'name = "Hall"\n'])
@pytest.mark.parametrize("id_first", [True, False])
def test_copy_with_and_without_a_name_and_enabled(name, enabled, id_first):
    lines = ['id = "A"\n', name + enabled]
    text = "[[plugin]]\n" + "".join(lines if id_first else lines[::-1]) + 'type = "basic_clock"\n'
    new = config_file.copy(text, 0, "A", "basic_clock-new", "Hall (copy)")
    first, copied = tomllib.loads(new)["plugin"]
    assert first == tomllib.loads(text)["plugin"][0]
    assert copied == {
        "id": "basic_clock-new",
        "name": "Hall (copy)",
        "type": "basic_clock",
        "enabled": False,
    }


def test_every_plugin_of_the_example_config_can_be_copied():
    text = example.example_config()
    for index, block in enumerate(tomllib.loads(text)["plugin"]):
        new = config_file.copy(text, index, block["id"], "new", "Copy")
        assert tomllib.loads(new)["plugin"][index + 1]["id"] == "new"


def test_saving_keeps_the_permissions(tmp_path):
    path = tmp_path / "paperpi.toml"
    path.write_text(CONFIG)
    path.chmod(0o640)
    real, text = config_file.read(path)
    config_file.write(real, config_file.remove(text, 0, "Clock"))
    assert names(path.read_text()) == ["Words"]
    assert path.stat().st_mode & 0o777 == 0o640
    with pytest.raises(EditError, match="file not found"):
        config_file.read(tmp_path / "nothing.toml")


def test_comments_right_after_a_setting_stay_with_the_block_above():
    text = '[[plugin]]\nid = "A"\ntype = "x"\n# refresh = 60\n[[plugin]]\nid = "B"\ntype = "y"\n'
    assert config_file.remove(text, 1, "B") == '[[plugin]]\nid = "A"\ntype = "x"\n# refresh = 60\n'


def test_windows_line_endings_are_kept():
    text = CONFIG.replace("\n", "\r\n")
    block = example.plugin_block(plugins.load("dec_binary_clock"), "Dots", {})
    for changed in [
        config_file.move(text, 1, "Words", -1),
        config_file.set_enabled(text, 0, "Clock", False),
        config_file.set_enabled(text, 1, "Words", True),
        config_file.remove(text, 0, "Clock"),
        config_file.add(text, block),
    ]:
        assert "\n" not in changed.replace("\r\n", "")


def test_a_file_without_a_last_line_break():
    text = CONFIG.removesuffix("\n")
    assert tomllib.loads(config_file.move(text, 1, "Words", -1))["web"] == {"port": 8081}
    last = '[[plugin]]\nid = "A"\ntype = "x"'
    off = config_file.set_enabled(last, 0, "A", False)
    assert tomllib.loads(off)["plugin"][0]["enabled"] is False


def test_other_parts_between_blocks_stay_where_they_are():
    text = CONFIG.replace("[web]\nport = 8081\n", "").replace(
        "# words\n", "[web]\nport = 8081\n\n# words\n"
    )
    moved = config_file.move(text, 1, "Words", -1)
    assert names(moved) == ["Words", "Clock"]
    # The blocks swap places; [web] stays between them.
    assert moved.index('id = "Words"') < moved.index("[web]") < moved.index('id = "Clock"')
    assert tomllib.loads(moved)["web"] == {"port": 8081}


def test_enabled_in_a_part_or_a_string_is_not_the_switch():
    text = (
        '[[plugin]]\nid = "A"\nnote = """\nenabled = true\n"""\ntype = "x"\n'
        "[plugin.extra]\nenabled = true\n"
    )
    off = config_file.set_enabled(text, 0, "A", False)
    data = tomllib.loads(off)["plugin"][0]
    assert data["enabled"] is False and data["extra"] == {"enabled": True}
    assert data["note"] == "enabled = true\n"
    assert config_file.set_enabled(off, 0, "A", True) == text
    # Only a "type" inside a string: the new line goes right below [[plugin]].
    hidden = '[[plugin]]\nnote = """\ntype = "y"\n"""\nid = "B"\n'
    assert tomllib.loads(config_file.set_enabled(hidden, 0, "B", False))["plugin"][0] == {
        "note": 'type = "y"\n',
        "id": "B",
        "enabled": False,
    }


def test_unicode_line_breaks_inside_a_value_are_not_line_breaks():
    text = CONFIG.replace('id = "Words"', 'id = "Words"\nplace = "a b\x85c"')
    assert names(config_file.remove(text, 0, "Clock")) == ["Words"]
    off = config_file.set_enabled(text, 1, "Words", False)
    assert tomllib.loads(off)["plugin"][1]["place"] == "a b\x85c"


def test_a_file_too_large_for_paperpi_is_not_saved(tmp_path, monkeypatch):
    from paperpi import limits

    path = tmp_path / "paperpi.toml"
    path.write_text(CONFIG)
    monkeypatch.setattr(limits, "CONFIG_FILE_BYTES", len(CONFIG))
    with pytest.raises(EditError, match="larger than"):
        config_file.write(path, CONFIG + "#\n")
    assert path.read_text() == CONFIG
    config_file.write(path, CONFIG)
    assert config_file.saved_here(path, CONFIG)
    assert not config_file.saved_here(path, CONFIG + "#\n")


# --- Changing settings ------------------------------------------------------------------------


def test_setting_a_value_uses_the_commented_line_and_keeps_its_help():
    new = config_file.set_settings(CONFIG, 0, "Clock", {"refresh": 120, "hours": 12})
    assert '# the clock in the kitchen\n[[plugin]]\nid = "Clock"\n' in new
    assert 'type = "basic_clock"\nrefresh = 120\nhours = 12\n' in new
    assert tomllib.loads(new)["plugin"][0] == {
        "id": "Clock",
        "type": "basic_clock",
        "refresh": 120,
        "hours": 12,
    }


def test_changing_a_value_keeps_its_place_and_loses_the_comment_on_its_line():
    new = config_file.set_settings(CONFIG, 1, "Words", {"enabled": False})
    assert 'type = "word_clock"\nenabled = false\n[plugin.extra]' in new


def test_a_name_goes_below_the_id():
    new = config_file.set_settings(CONFIG, 1, "Words", {"name": 'Words "big"'})
    assert '[[plugin]]\nid = "Words"\nname = "Words \\"big\\""\ntype = "word_clock"' in new


def test_removing_a_value_shows_its_default_as_a_comment_or_takes_the_line_out():
    text = CONFIG.replace("# refresh = 60", "refresh = 120\nhours = 12")
    new = config_file.set_settings(
        text, 0, "Clock", {"refresh": None, "hours": None}, {"refresh": 60}
    )
    assert 'type = "basic_clock"\n# refresh = 60\n\n# words' in new
    assert tomllib.loads(new)["plugin"][0] == {"id": "Clock", "type": "basic_clock"}
    # None as the default: "# key =", as in the example config.
    new = config_file.set_settings(text, 0, "Clock", {"hours": None}, {"hours": None})
    assert "refresh = 120\n# hours =\n" in new


def test_new_settings_go_below_the_last_one_that_stays():
    text = CONFIG.replace("# refresh = 60", "refresh = 120\n# help for hours\nhours = 12")
    new = config_file.set_settings(text, 0, "Clock", {"hours": None, "display_time": 30})
    assert "refresh = 120\ndisplay_time = 30\n# help for hours\n\n# words" in new


def test_settings_in_a_part_or_a_string_are_not_changed():
    text = CONFIG.replace("a = 1", "a = 1\nlevel = 'alert'").replace(
        "enabled = true  # for now", 'note = """\nlevel = "x"\n"""'
    )
    new = config_file.set_settings(text, 1, "Words", {"level": "interrupt"})
    block = tomllib.loads(new)["plugin"][1]
    assert block["level"] == "interrupt" and block["extra"]["level"] == "alert"
    assert block["note"] == 'level = "x"\n'


def test_a_value_over_several_lines_is_not_changed():
    text = CONFIG.replace("# refresh = 60", "hours = [\n  12,\n]")
    with pytest.raises(config_file.UnknownForm):
        config_file.set_settings(text, 0, "Clock", {"hours": 24})


def test_settings_of_a_block_changed_meanwhile_are_not_changed():
    with pytest.raises(ChangedMeanwhile):
        config_file.set_settings(CONFIG, 0, "Words", {"hours": 12})


def test_windows_line_breaks_are_kept_when_settings_change():
    text = CONFIG.replace("\n", "\r\n")
    new = config_file.set_settings(text, 0, "Clock", {"refresh": 120, "name": "Kitchen"})
    assert "\n" not in new.replace("\r\n", "")


def test_a_quoted_key_in_the_file_is_not_changed_wrongly():
    text = CONFIG.replace("# refresh = 60", '"hours" = 24')
    with pytest.raises(config_file.UnknownForm):
        config_file.set_settings(text, 0, "Clock", {"hours": 12})


def test_a_key_that_starts_like_another_is_another():
    text = CONFIG.replace("# refresh = 60", "latitude = 1")
    new = config_file.set_settings(text, 0, "Clock", {"lat": 2})
    assert tomllib.loads(new)["plugin"][0] | {} == {
        "id": "Clock",
        "type": "basic_clock",
        "latitude": 1,
        "lat": 2,
    }


def test_a_key_that_needs_quotes_gets_them():
    new = config_file.set_settings(CONFIG, 0, "Clock", {"my key": 1})
    assert '"my key" = 1\n' in new


def test_removing_a_value_with_its_comment_there_already_adds_no_second_one():
    text = CONFIG.replace("# refresh = 60", "# hours = 24\nhours = 12")
    new = config_file.set_settings(text, 0, "Clock", {"hours": None}, {"hours": 24})
    assert new.count("# hours = 24") == 1 and "hours = 12" not in new


def test_a_help_text_that_starts_like_a_setting_stays():
    text = CONFIG.replace("# refresh = 60", "# hours = 12 or 24 (default 24)")
    new = config_file.set_settings(text, 0, "Clock", {"hours": 12})
    assert "# hours = 12 or 24 (default 24)\n" in new and "\nhours = 12\n" in new


def test_a_not_set_comment_takes_the_value():
    text = CONFIG.replace("# refresh = 60", "# help for lat\n# lat =")
    new = config_file.set_settings(text, 0, "Clock", {"lat": 2})
    assert "# help for lat\nlat = 2\n" in new


def test_windows_line_breaks_keep_the_values():
    text = CONFIG.replace("\n", "\r\n")
    new = config_file.set_settings(text, 0, "Clock", {"refresh": 120, "name": "Kitchen"})
    assert tomllib.loads(new)["plugin"][0] == {
        "id": "Clock",
        "name": "Kitchen",
        "type": "basic_clock",
        "refresh": 120,
    }


QUIET = {"from": "22:00", "to": "06:00"}


def quiet_of(text):
    return tomllib.loads(text)["schedule"]["quiet"]


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_quiet_hours_takes_the_place_of_the_commented_example(newline):
    text = example.example_config().replace("\n", newline)
    new = config_file.set_quiet(text, QUIET)
    help_text = f"https://txoof.github.io/PaperPi/schedule/{newline}[schedule.quiet]{newline}"
    assert help_text + f'from = "22:00"{newline}to = "06:00"{newline}' in new
    assert quiet_of(new) == QUIET and new.count("[schedule.quiet]") == 1
    assert new.count("\n") == new.count(newline)
    assert "schedule" not in tomllib.loads(config_file.remove_quiet(new))


def test_quiet_hours_is_added_at_the_end_and_removed_again():
    text = CONFIG + '# password\npassword_hash = "x"'  # no newline at the end
    new = config_file.set_quiet(text, QUIET | {"note": "off"})
    assert new.startswith(text + "\n\n[schedule.quiet]\n")
    assert quiet_of(new) == QUIET | {"note": "off"}
    assert config_file.remove_quiet(new) == text + "\n"
    assert config_file.remove_quiet(text) == text


def test_a_schedule_written_as_a_list_is_refused():
    with pytest.raises(config_file.UnknownScheduleForm):
        config_file.remove_quiet(CONFIG + '[[schedule]]\n[schedule.quiet]\nfrom = "1:00"\n')


def test_a_comment_below_a_removed_part_does_not_join_the_part_above():
    above = 'config_version = 1\n[display]\ntype = "virtual"\n'
    below = '\n# my clock\n[[plugin]]\nid = "a"\ntype = "basic_clock"\n'
    quiet = '[schedule.quiet]\nfrom = "23:00"\nto = "07:00"\n'
    assert config_file.remove_quiet(above + quiet + below) == above + below


def test_removing_quiet_hours_keeps_what_is_commented_out_below_it():
    quiet = '\n[schedule.quiet]\nfrom = "23:00"\n# until the morning\nto = "07:00"\n'
    below = '\n# My windows\n#[[schedule.window]]\n#from = "08:00"\n'
    assert config_file.remove_quiet(CONFIG + quiet + below) == CONFIG + below
    tight = "# mornings\n[[schedule.window]]\n" + 'from = "08:00"\nto = "09:00"\nplugins = "all"\n'
    assert config_file.remove_quiet(CONFIG + quiet + tight) == CONFIG + "\n" + tight
    window = '\n[[schedule.window]]\nfrom = "08:00"\nto = "09:00"\nplugins = "all"\n'
    assert config_file.remove_quiet(CONFIG + quiet + below + window) == CONFIG + below + window


def test_the_example_is_not_used_where_settings_would_move_into_quiet_hours():
    text = '#[schedule.quiet]\nconfig_version = 1\n[display]\ntype = "virtual"\n'
    new = config_file.set_quiet(text, QUIET)
    assert new.startswith(text) and quiet_of(new) == QUIET


@pytest.mark.parametrize(
    "inline",
    [
        '[schedule]\nquiet = { from = "1:00", to = "2:00" }\n',
        'schedule = { quiet = { from = "1:00", to = "2:00" } }\n',
        "schedule = {}\n",
    ],
)
def test_an_inline_schedule_is_never_changed(inline):
    text = inline + CONFIG if inline.startswith("schedule") else CONFIG + inline
    with pytest.raises(config_file.UnknownScheduleForm):
        config_file.set_quiet(text, QUIET)
    if "quiet" in inline:
        with pytest.raises(config_file.UnknownScheduleForm):
            config_file.remove_quiet(text)


MORNING = {"from": "06:00", "to": "09:00", "plugins": ["Clock"]}
WINDOWS = """
# morning
[[schedule.window]]
from = "06:00" # early
to = "09:00"
plugins = [
  "Clock",  # first
  "Words",
]
# tight below the first

# noon
[[schedule.window]]
from = "12:00"
to = "13:00"
plugins = "all"

# evening
[[schedule.window]]
from = "18:00"
to = "19:00"
plugins = "all"
"""


def windows_of(text):
    return tomllib.loads(text)["schedule"]["window"]


def mark(text, index):
    return config_file.window_mark(windows_of(text)[index])


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_a_window_goes_after_the_last_window_quiet_hours_or_at_the_end(newline):
    base = CONFIG.replace("\n", newline)
    first = config_file.add_window(base, MORNING | {"days": None, "update_every": None})
    assert first.startswith(base) and windows_of(first) == [MORNING]
    assert "days" not in first and "update_every" not in first
    quiet = base + f"{newline}[schedule.quiet]{newline}from = '23:00'{newline}to = '05:00'{newline}"
    after = f"{newline}# late{newline}[[plugin]]{newline}id = 'Late'{newline}"
    new = config_file.add_window(quiet + after, MORNING)
    assert new.startswith(quiet + newline + "[[schedule.window]]") and new.endswith(after)
    last = base + WINDOWS.replace("\n", newline) + after
    new = config_file.add_window(last, MORNING | {"update_every": 60})
    assert new.index('from = "18:00"') < new.index("update_every = 60") < new.index("# late")
    assert new.count("\n") == new.count(newline) and len(windows_of(new)) == 4


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_changing_a_window_keeps_the_rest_and_replaces_a_list_over_several_lines(newline):
    text = (CONFIG + WINDOWS).replace("\n", newline)
    new = config_file.set_window(text, 0, mark(text, 0), {"to": "10:00"})
    assert new == text.replace('to = "09:00"', 'to = "10:00"')
    new = config_file.set_window(text, 0, mark(text, 0), {"plugins": ["Words"], "days": ["sat"]})
    assert windows_of(new)[0]["plugins"] == ["Words"] and windows_of(new)[0]["days"] == ["sat"]
    assert f'plugins = ["Words"]{newline}days = ["sat"]{newline}# tight' in new
    assert 'from = "06:00" # early' in new and new.count("\n") == new.count(newline)
    assert config_file.set_window(new, 0, mark(new, 0), {"days": None}) == new.replace(
        f'days = ["sat"]{newline}', ""
    )


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_removing_windows_keeps_the_comments_of_the_others(newline):
    text = (CONFIG + WINDOWS).replace("\n", newline)
    first = config_file.remove_window(text, 0, mark(text, 0))
    assert "# morning" not in first and "# tight below" in first and "# noon" in first
    middle = config_file.remove_window(text, 1, mark(text, 1))
    assert "# noon" not in middle and "# evening" in middle and "# tight below" in middle
    last = config_file.remove_window(text, 2, mark(text, 2))
    assert last.endswith(f'plugins = "all"{newline}') and "# evening" not in last
    none = config_file.remove_window(middle, 1, mark(middle, 1))
    none = config_file.remove_window(none, 0, mark(none, 0))
    assert "schedule" not in tomllib.loads(none)
    empty = config_file.add_window(CONFIG + "[schedule]\n", MORNING)
    assert tomllib.loads(config_file.remove_window(empty, 0, mark(empty, 0)))["schedule"] == {}


def test_a_window_that_is_not_the_one_the_form_showed_is_left_alone():
    text = CONFIG + WINDOWS
    for index in (1, 3, -1):
        with pytest.raises(config_file.ChangedMeanwhile):
            config_file.remove_window(text, index, mark(text, 0))
        with pytest.raises(config_file.ChangedMeanwhile):
            config_file.set_window(text, index, mark(text, 0), {"to": "10:00"})


@pytest.mark.parametrize(
    "inline",
    [
        'schedule = { window = [{ from = "1:00", to = "2:00", plugins = "all" }] }\n',
        '[schedule]\nwindow = [{ from = "1:00", to = "2:00", plugins = "all" }]\n',
        "[schedule]\nwindow = []\n",
    ],
)
def test_windows_written_on_one_line_are_refused(inline):
    with pytest.raises(config_file.UnknownScheduleForm):
        config_file.add_window(inline + CONFIG, MORNING)
