import tomllib
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from paperpi import config
from paperpi.schedule import DAYS
from paperpi.web import auth, config_file, schedule, system
from paperpi.web.app import create_app
from paperpi.web.plugins import PluginEditor

PLUGINS = """
[[plugin]]
id = "Clock"
type = "basic_clock"

[[plugin]]
id = "Words"
type = "word_clock"
name = "Kitchen <words>"
"""
BASE = 'config_version = 1\n[display]\ntype = "virtual"\n' + PLUGINS
QUIET = '[schedule.quiet]\nfrom = "23:00"\nto = "07:00"\n'
WINDOW = """
[[schedule.window]]
days = ["mon", "tue", "wed", "thu", "fri"]
from = "06:00"
to = "09:00"
plugins = ["Words", "Clock"]
update_every = 180
"""
#: A Monday.
NOW = datetime(2026, 3, 2, 3, 0)
FORM = {"on": "true", "from": "23:00", "to": "07:00", "plugin": "", "note": "bottom"}


def parts(found):
    return [(days, [(p.start, p.end, p.number or p.kind) for p in day]) for days, day in found.week]


@pytest.mark.parametrize("extra", ["", "[schedule]\n"])
def test_without_a_schedule_there_is_no_week(extra):
    assert schedule.overview(BASE + extra, NOW) == schedule.Overview()


def test_quiet_hours_runs_past_midnight_every_day():
    found = schedule.overview(BASE + QUIET, NOW)
    night = [(0, 420, "quiet"), (420, 1380, "normal"), (1380, 1440, "quiet")]
    assert parts(found) == [("Every day", night)]
    assert [(line.title, line.text) for line in found.lines] == [
        ("Quiet Hours", "23:00 to 07:00, every day; the last shown plugin stays up"),
        ("Other times", "every plugin takes turns"),
    ]
    assert found.now == "Now: quiet hours until 07:00"


def test_a_window_wins_over_quiet_hours_and_equal_days_are_grouped():
    found = schedule.overview(BASE + QUIET + 'plugin = "words"\n' + WINDOW, NOW)
    assert [days for days, _ in found.week] == ["Mon–Fri", "Sat–Sun"]
    assert parts(found)[0][1][:2] == [(0, 360, "quiet"), (360, 540, 1)]
    assert found.lines[0].text.endswith("Kitchen <words> stays up")
    assert found.lines[1].text == (
        "06:00 to 09:00, Mon–Fri; Kitchen <words>, Clock; every 3 minutes"
    )
    assert found.now == "Now: quiet hours until 06:00"
    assert schedule.overview(BASE + QUIET + WINDOW, NOW.replace(hour=8)).now == (
        "Now: window 1 until 09:00"
    )


def test_a_window_on_sunday_night_runs_into_monday():
    window = '[[schedule.window]]\ndays = ["sun"]\nfrom = "22:00"\nto = "02:00"\nplugins = "all"\n'
    found = schedule.overview(BASE + window, datetime(2026, 3, 2, 12, 0))
    assert [days for days, _ in found.week] == ["Mon", "Tue–Sat", "Sun"]
    assert parts(found)[0][1] == [(0, 120, 1), (120, 1440, "normal")]
    assert found.lines[0].text == "22:00 to 02:00, Sun; all plugins; normal turns"
    # Neither today nor tomorrow: the day is named.
    assert found.now == "Now: every plugin takes turns, until Sun 22:00"
    # Tomorrow, but later than now: without the day it would read as today.
    assert schedule.overview(BASE + window, datetime(2026, 3, 7, 10)).now.endswith("Sun 22:00")


def test_windows_that_touch_have_different_colours():
    def colors(*spans):
        block = '[[schedule.window]]\nfrom = "{}:00"\nto = "{}:00"\nplugins = "all"\ndays = {}\n'
        return schedule.overview(BASE + "".join(block.format(*s) for s in spans), NOW).colors

    every = list(DAYS)
    assert colors(("08", "10", every), ("10", "12", every), ("12", "14", every)) == (0, 1, 2)
    # The fourth starts where the first one ends.
    spans = [("08", "10", every), ("12", "13", every), ("14", "15", every), ("10", "11", every)]
    assert colors(*spans) == (0, 1, 2, 1)
    # From Sunday night into Monday morning.
    assert colors(("22", "02", ["sun"]), ("05", "06", every), ("07", "08", every)) == (0, 1, 2)
    week = [("22", "00", ["sun"]), ("05", "06", every), ("07", "08", every), ("00", "02", ["mon"])]
    assert colors(*week)[3] != 0


def test_an_unknown_plugin_is_left_out_and_a_broken_schedule_says_so():
    window = WINDOW.replace('"Words", "Clock"', '"gone"')
    found = schedule.overview(BASE + QUIET + 'plugin = "gone"\n' + window, NOW)
    assert found.lines[0].text.endswith("the last shown plugin stays up")
    assert "; no plugin that takes turns;" in found.lines[1].text
    assert schedule.overview(BASE + QUIET.replace("07:00", "23:00"), NOW).broken


def sent(**changes):
    return {key: [value] for key, value in (FORM | changes).items()}


def test_turning_quiet_hours_on_writes_only_what_differs_from_the_defaults():
    text = schedule.with_quiet(BASE, sent())
    assert tomllib.loads(text)["schedule"] == {"quiet": {"from": "23:00", "to": "07:00"}}


def test_changing_one_value_keeps_comments_and_windows():
    text = BASE + '\n# night\n[schedule.quiet]\nfrom = "23:00" # late\nto = 07:00:00\n' + WINDOW
    assert schedule.with_quiet(text, sent()) == text
    changed = schedule.with_quiet(text, sent(to="08:00", note="off", plugin="Words"))
    for kept in ["# night", 'from = "23:00" # late', WINDOW.strip()]:
        assert kept in changed
    quiet = config.parse(changed).schedule.quiet
    assert (quiet.end.hour, quiet.note, quiet.plugin) == (8, "off", "Words")
    off = schedule.with_quiet(changed, {"on": ["false"]})
    assert "quiet" not in tomllib.loads(off)["schedule"] and "# night" not in off
    assert WINDOW.strip() in off


@pytest.mark.parametrize(
    "changes, field",
    [({"to": "23:00"}, "to"), ({"from": "25:00"}, "from"), ({"plugin": "gone"}, "plugin")],
)
def test_a_value_that_cant_be_used_is_named_at_its_field(changes, field):
    with pytest.raises(system.SectionErrors) as error:
        schedule.with_quiet(BASE, sent(**changes))
    assert list(error.value.errors) == [field]


def test_a_plugin_that_is_not_available_stays_selected():
    text = BASE + '[[plugin]]\nid = "Moon"\ntype = "moon_phase"\nenabled = false\n'
    text += QUIET + 'plugin = "Moon"\n'
    form = schedule.quiet_form(text)
    assert form.values["plugin"] == "Moon" and ("Moon", "Moon (not available)") in form.choices
    assert [value for value, _ in form.choices] == ["Clock", "Words", "Moon"]
    changed = schedule.with_quiet(text, sent(plugin="Moon", note="top"))
    assert tomllib.loads(changed)["schedule"]["quiet"]["plugin"] == "Moon"


def test_plugins_that_are_not_shown_are_not_named():
    text = BASE.replace('type = "word_clock"', 'type = "word_clock"\nenabled = false')
    lines = schedule.overview(text + QUIET + 'plugin = "Words"\n' + WINDOW, NOW).lines
    assert lines[0].text.endswith("the last shown plugin stays up")
    assert "; Clock; every" in lines[1].text


def test_a_plugin_with_the_id_plugin_can_be_chosen_and_unchosen():
    text = BASE.replace('"Words"', '"plugin"')
    on = schedule.with_quiet(text, sent(plugin="plugin"))
    assert tomllib.loads(on)["schedule"]["quiet"]["plugin"] == "plugin"
    assert "plugin" not in tomllib.loads(schedule.with_quiet(on, sent()))["schedule"]["quiet"]


@pytest.fixture
def cfg(tmp_path):
    path = tmp_path / "paperpi.toml"
    path.write_text(BASE)
    return path


@pytest.fixture
def client(cfg, monkeypatch):
    monkeypatch.setattr(schedule, "clock", lambda: NOW)
    editor = PluginEditor(cfg, lambda: None)
    editor.loaded(cfg.read_text())
    app = create_app(auth.Auth(cfg, config.WebSettings(login=False)), editor)
    return TestClient(app, follow_redirects=False, base_url="http://192.168.1.20:8080")


def test_the_pages_show_save_and_escape_names(client, cfg):
    page = client.get("/system").text
    assert "Your plugins take turns all day." in page and 'href="/system/schedule"' in page
    page = client.get("/system/schedule").text
    assert "<h1>Change schedule</h1>" in page and "Kitchen &lt;words&gt;" in page
    assert 'value="23:00"' in page and "No time windows." in page

    response = client.post("/system/schedule", data=FORM | {"plugin": "Words"})
    assert response.status_code == 303
    assert response.headers["location"] == "/system?done=schedule#schedule"
    page = client.get("/system?done=schedule").text
    assert "Schedule saved." in page and "Now: quiet hours until 07:00" in page
    assert "Kitchen &lt;words&gt; stays up" in page and "<words>" not in page
    assert 'class="part-quiet"' in page


def test_the_form_page_shows_errors(client, cfg):
    response = client.post("/system/schedule", data=FORM | {"to": "23:00"})
    assert response.status_code == 400
    assert "From and to are the same time" in response.text and cfg.read_text() == BASE
    cfg.write_text("schedule = { quiet = { from = '1:00', to = '2:00' } }\n" + BASE)
    response = client.post("/system/schedule", data=FORM)
    assert response.status_code == 409 and "written in a way" in response.text


def test_a_broken_schedule_links_to_the_warnings(client, cfg):
    cfg.write_text(BASE + QUIET.replace("07:00", "late"))
    response = client.get("/system")
    assert response.status_code == 200 and "schedule can't be shown" in response.text
    assert client.get("/system/schedule").status_code == 200


NEW = {"days": list(DAYS), "from": "12:00", "to": "13:00", "which": "all", "turns": "normal"}


def window_sent(**changes):
    return {
        key: value if isinstance(value, list) else [value] for key, value in (NEW | changes).items()
    }


def mark(text, index=0):
    return config_file.window_mark(tomllib.loads(text)["schedule"]["window"][index])


def save(text, index=0, **changes):
    form = schedule.window_form(text, index)
    old = form.values | {
        "days": list(form.days),
        "plugins": [value for value, _, ticked in form.rows if ticked],
        "mark": form.mark,
    }
    return schedule.with_window(text, index, window_sent(**old | changes))


def test_a_new_window_writes_no_defaults_and_keeps_the_order_of_the_plugins():
    text = schedule.with_window(BASE, None, window_sent())
    assert tomllib.loads(text)["schedule"]["window"] == [
        {"from": "12:00", "to": "13:00", "plugins": "all"}
    ]
    changes = {"which": "only", "plugins": ["Words", "Clock"], "turns": "every"}
    text = schedule.with_window(
        BASE + QUIET, None, window_sent(days=["sun", "sat"], every="1.5", unit="minutes", **changes)
    )
    assert 'days = ["sat", "sun"]' in text and 'plugins = ["Words", "Clock"]' in text
    assert "update_every = 90\n" in text


def test_saving_a_window_unchanged_changes_nothing_and_one_change_keeps_the_rest():
    text = BASE + WINDOW.replace('"Words", "Clock"', '"words", "Clock"') + "# end\n"
    form = schedule.window_form(text, 0)
    assert (form.values["every"], form.values["unit"]) == ("3", "minutes")
    assert [row[0] for row in form.rows] == ["Words", "Clock"]
    assert save(text) == text
    assert save(text, to="09:30") == text.replace('to = "09:00"', 'to = "09:30"')
    assert save(text, plugins=["Clock", "Words"]) == text.replace(
        '"words", "Clock"', '"Clock", "Words"'
    )
    changed = save(text, days=list(DAYS), turns="normal")
    assert "days" not in changed and "update_every" not in changed and "# end" in changed


def test_the_seconds_of_a_window_as_a_person_may_write_them():
    text = schedule.with_window(BASE, None, window_sent(turns="every", every="1,5", unit="minutes"))
    assert tomllib.loads(text)["schedule"]["window"][0]["update_every"] == 90
    odd = BASE + WINDOW.replace("180", "100.12345")
    assert save(odd) == odd
    huge = schedule.window_form(BASE + WINDOW.replace("180", "1" + "0" * 400), 0)
    assert huge.values["every"] == ""


def test_a_plugin_that_is_not_available_stays_ticked_in_a_window():
    text = BASE + WINDOW.replace('"Words", "Clock"', '"gone", "Clock"')
    assert schedule.window_form(text, 0).rows[0] == ("gone", "gone (not available)", True)
    assert '"gone", "Clock"' in save(text, to="09:30")


@pytest.mark.parametrize(
    "changes, field",
    [
        ({"days": []}, "days"),
        ({"from": ""}, "from"),
        ({"to": "12:00"}, "to"),
        ({"which": "only"}, "plugins"),
        ({"which": "only", "plugins": ["nope"]}, "plugins"),
        ({"turns": "every", "every": "x", "unit": "minutes"}, "every"),
        ({"turns": "every", "every": "nan", "unit": "minutes"}, "every"),
        ({"turns": "every", "every": "59", "unit": "seconds"}, "every"),
        ({"turns": "every", "every": "200", "unit": "hours"}, "every"),
        ({"from": "08:00"}, "from"),
    ],
)
def test_a_window_value_that_cant_be_used_is_named_at_its_field(changes, field):
    with pytest.raises(system.SectionErrors) as error:
        schedule.with_window(BASE + WINDOW, None, window_sent(**changes))
    assert list(error.value.errors) == [field]


def test_an_overlap_past_the_end_of_the_week_names_the_other_window():
    text = BASE + '[[schedule.window]]\ndays = ["sun"]\nfrom = "22:00"\nto = "02:00"\n'
    text += 'plugins = "all"\n'
    with pytest.raises(system.SectionErrors) as error:
        schedule.with_window(text, None, window_sent(days=["mon"], **{"from": "01:00"}))
    assert error.value.errors["from"] == (
        "overlaps window 1 (22:00 to 02:00, Sun); change the days or times"
    )
    assert 'to = "03:00"' in save(text, to="03:00")  # not overlapping itself
    with pytest.raises(config_file.EditError, match="Window 1 .* has an error"):
        schedule.with_window(text.replace("22:00", "late"), None, window_sent())


def test_the_window_pages_add_change_and_remove(client, cfg):
    page = client.get("/system/schedule").text
    assert "No time windows." in page and 'href="/system/schedule/window/new"' in page
    page = client.get("/system/schedule/window/new").text
    assert "Add a time window" in page and "Kitchen &lt;words&gt;" in page
    assert "<words>" not in page and page.count('name="days"') == 7

    response = client.post("/system/schedule/window/new", data=NEW)
    assert response.headers["location"] == "/system?done=schedule#schedule"
    page = client.get("/system/schedule").text
    assert "12:00 to 13:00, every day; all plugins" in page
    old = mark(cfg.read_text())

    response = client.post("/system/schedule/window/0", data=NEW | {"mark": old, "to": "12:00"})
    assert response.status_code == 400 and "From and to are the same" in response.text
    assert client.get("/system/schedule/window/0").status_code == 200
    response = client.post("/system/schedule/window/0", data=NEW | {"mark": old, "to": "14:00"})
    assert response.status_code == 303
    for address in ("/system/schedule/window/0", "/system/schedule/window/0/remove"):
        response = client.post(address, data=NEW | {"mark": old})
        assert response.status_code == 409 and "changed after this page" in response.text
    for address in ("/system/schedule/window/5", "/system/schedule/window/5/remove"):
        assert client.get(address).headers["location"] == "/system/schedule"
    page = client.get("/system/schedule/window/0/remove").text
    assert "Remove window 1?" in page and "12:00 to 14:00" in page
    response = client.post("/system/schedule/window/0/remove", data={"mark": mark(cfg.read_text())})
    assert response.status_code == 303 and "schedule" not in tomllib.loads(cfg.read_text())
