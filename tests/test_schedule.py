"""The schedule: which period it is (paperpi.schedule), the config check, and what the
scheduler shows (with the fake clock of test_scheduler; its day is Monday 5 October 2026,
starting at 10:00)."""

import itertools
from datetime import datetime, timedelta

import pytest

from paperpi import config, scheduler
from paperpi.schedule import NORMAL

from .test_scheduler import Sim, alert, between, interrupt, make_config, rotation

HOUR = 3600


def quiet(start, end, plugin=None, note="off"):
    named = f'plugin = "{plugin}"\n' if plugin else ""
    return f'[schedule.quiet]\nfrom = "{start}"\nto = "{end}"\nnote = "{note}"\n{named}'


def window(start, end, plugins='"all"', **more):
    lines = "".join(f"{key} = {value}\n" for key, value in more.items())
    return f'[[schedule.window]]\nfrom = "{start}"\nto = "{end}"\nplugins = {plugins}\n{lines}'


def parse(*parts, blocks=("a", "b")):
    text = 'config_version = 1\n[display]\ntype = "virtual"\n' + "\n".join(parts)
    for name in blocks:
        text += f'\n[[plugin]]\ntype = "debugging"\n{rotation(name)}\n'
    return config.parse(text)


def at(schedule, text):
    """What applies at e.g. "mon 07:30" in the week of 5 October 2026: (kind, end)."""
    day, clock = text.split()
    date = 5 + ["mon", "tue", "wed", "thu", "fri", "sat", "sun"].index(day)
    period = schedule.at(datetime.strptime(f"2026-10-{date:02} {clock}", "%Y-%m-%d %H:%M"))
    return period.kind, period.end and f"{period.end:%a %H:%M}".lower()


# Which period it is


def test_without_a_schedule_there_is_none():
    assert parse().schedule is None


@pytest.mark.parametrize(
    ("when", "expected"),
    [
        ("mon 22:59", ("normal", "mon 23:00")),
        ("mon 23:00", ("quiet", "tue 07:00")),
        ("tue 06:59", ("quiet", "tue 07:00")),
        ("tue 07:00", ("normal", "tue 23:00")),
    ],
)
def test_quiet_hours_past_midnight(when, expected):
    assert at(parse(quiet("23:00", "07:00")).schedule, when) == expected


WEEKDAYS = '["mon", "tue", "wed", "thu", "fri"]'


@pytest.mark.parametrize(
    ("when", "expected"),
    [
        ("mon 06:00", ("quiet", "mon 06:30")),  # a window ends quiet hours early
        ("mon 06:30", ("window", "mon 07:45")),
        ("mon 07:45", ("window", "mon 21:00")),
        ("mon 21:00", ("quiet", "tue 06:30")),
        ("fri 22:00", ("quiet", "sat 09:00")),  # no window at the weekend
        ("sat 12:00", ("normal", "sat 21:00")),
        ("sun 23:00", ("quiet", "mon 06:30")),
    ],
)
def test_a_window_wins_over_quiet_hours(when, expected):
    loaded = parse(
        quiet("21:00", "09:00"),
        window("06:30", "07:45", days=WEEKDAYS),
        window("07:45", "21:00", days=WEEKDAYS),
    )
    assert not loaded.problems
    assert at(loaded.schedule, when) == expected


def test_a_window_past_midnight_belongs_to_the_day_it_starts():
    schedule = parse(window("22:00", "01:00", days='["sun"]')).schedule
    assert at(schedule, "sun 23:00") == ("window", "mon 01:00")
    assert at(schedule, "mon 00:30") == ("window", "mon 01:00")
    assert at(schedule, "mon 23:00") == ("normal", "sun 22:00")


def test_the_next_window_can_be_a_week_away():
    schedule = parse(window("08:00", "09:00", days='["mon"]')).schedule
    assert schedule.at(datetime(2026, 10, 5, 10)).end == datetime(2026, 10, 12, 8)


def test_an_empty_schedule_changes_nothing():
    assert parse("[schedule]").schedule.at(datetime(2026, 10, 5)) == NORMAL


# The config check


@pytest.mark.parametrize(
    ("part", "message"),
    [
        (quiet("23:00", "25:00"), 'must be a time such as "07:30"'),
        (quiet("23:00", "23:00"), "from and to are the same time"),
        ('[schedule.quiet]\nfrom = "23:00"', "to: required setting is missing"),
        ('[[schedule.window]]\nfrom = "08:00"\nto = "09:00"', "plugins: required setting"),
        (window("08:00", "09:00", "[]"), "names no plugin"),
        (window("08:00", "09:00", '["a", "a"]'), "names a plugin twice"),
        (window("08:00", "09:00", '"a"'), "must be a list of plugin ids"),
        (window("08:00", "09:00", update_every=30), "greater than or equal to 60"),
        (window("08:00", "09:00", days='["monday"]'), "'mon'"),
        ('[schedule.window]\nfrom = "08:00"', "two brackets"),
        ("schedule = 3", "write [schedule.quiet]"),
    ],
)
def test_a_wrong_schedule_is_an_error(part, message):
    text = 'config_version = 1\n{0}\n[display]\ntype = "virtual"\n{1}'
    top = part.startswith("schedule =")
    with pytest.raises(config.ConfigError) as error:
        config.parse(text.format(part if top else "", "" if top else part))
    assert message in str(error.value)


@pytest.mark.parametrize(
    ("first", "second", "overlap"),
    [
        (window("08:00", "10:00"), window("09:00", "11:00"), True),
        (window("08:00", "10:00"), window("10:00", "11:00"), False),
        (window("08:00", "10:00", days='["sat"]'), window("09:00", "11:00", days='["sun"]'), False),
        # Past midnight, also from Sunday into Monday.
        (window("22:00", "02:00", days='["sun"]'), window("01:00", "03:00", days='["mon"]'), True),
        (window("22:00", "02:00", days='["sun"]'), window("01:00", "03:00", days='["tue"]'), False),
    ],
)
def test_windows_may_not_overlap(first, second, overlap):
    if not overlap:
        assert not parse(first, second).problems
        return
    with pytest.raises(config.ConfigError, match=r"line \d+ .*window\]\] 2: overlaps window 1 \(l"):
        parse(first, second)


def test_a_plugin_that_cannot_take_turns_is_only_a_warning():
    loaded = parse(
        quiet("23:00", "07:00", "gone"), window("08:00", "09:00", '["A", "off", "music", "lost"]')
    )
    assert [p.level for p in loaded.problems] == ["warning"] * 4
    text = config.parse(loaded.text + '\n[[plugin]]\ntype = "debugging"\nenabled = false\nid="off"')
    text = config.parse(text.text + f'\n[[plugin]]\ntype = "debugging"\n{interrupt("music")}')
    problems = "\n".join(str(p) for p in text.problems)
    assert "'gone': there is no plugin with this id" in problems
    assert "'off': this plugin is switched off" in problems
    assert "'music': its level is interrupt" in problems
    assert text.schedule.windows[0].plugins == ("a", "off", "music")  # as the block writes it
    assert text.schedule.quiet.plugin is None


def test_two_spellings_of_one_plugin_count_once():
    loaded = parse(
        window("08:00", "09:00", '["my-clock", "My_Clock", "b"]'), blocks=("my_clock", "b")
    )
    assert loaded.schedule.windows[0].plugins == ("my_clock", "b")


def test_unknown_settings_are_warnings():
    loaded = parse(window("08:00", "09:00", updat_every=60), "[schedule.quit]\n")
    messages = [p.message for p in loaded.problems]
    assert any("did you mean 'update_every'" in m for m in messages)
    assert any("did you mean 'quiet'" in m for m in messages)


# What is on screen. Second 0 is 10:00; an update takes 1 s.


def sim_with(tmp_path, *blocks, schedule, display=""):
    # The schedule goes after [display]: every block after it is a [[plugin]].
    return Sim(tmp_path, *blocks, display=f"{display}\n{schedule}")


def changing(name):
    """A plan: a new picture at every update (the fake screen knows at most 255 in all)."""
    return lambda t: f"{name}{t // 7 % 60:.0f}"


def test_quiet_hours_keeps_the_last_picture_and_ends_with_the_next_turn(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), schedule=quiet("10:05", "12:00"))
    sim.plan(a=changing("a"), b=changing("b"))
    sim.run(until=2 * HOUR + 50)
    times = [t for t, _ in sim.writes]
    assert not [t for t in times if 300 <= t < 2 * HOUR]
    before = [label for t, label in sim.writes if t < 300][-1]
    after = next(label for t, label in sim.writes if t >= 2 * HOUR)
    assert {before[0], after[0]} == {"a", "b"}
    assert 2 * HOUR in times


def test_the_quiet_plugin_is_drawn_once(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), schedule=quiet("10:05", "12:00", "b"))
    sim.plan(a=changing("a"), b=changing("b"))
    sim.run(until=2 * HOUR - 1)
    late = [(t, label[0]) for t, label in sim.writes if t >= 300]
    assert late == [(300, "b")]


def test_the_quiet_plugin_is_shown_when_paperpi_starts_in_quiet_hours(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), schedule=quiet("09:00", "12:00", "b"))
    sim.plan(a=changing("a"), b=changing("b"))
    sim.run(until=HOUR)
    assert sim.shown[-1][0] == "b" and len(sim.writes) <= 2


def test_after_the_splash_screen_quiet_hours_shows_a_plugin(tmp_path):
    schedule = quiet("09:00", "12:00")
    sim = sim_with(tmp_path, rotation("a"), schedule=schedule, display="splash_time = 60")
    sim.run(until=HOUR)
    assert sim.shown[-1] == "A"


def test_an_alert_comes_through_and_the_quiet_picture_comes_back(tmp_path):
    schedule = quiet("10:05", "12:00", "b")
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), alert("leak"), schedule=schedule)
    sim.plan(leak=between(1000, 2000, "alert:leak"))
    sim.run(until=2 * HOUR - 1)
    late = [label for t, label in sim.writes if t >= 900]
    assert late == ["alert:leak", "B"]


def test_an_interrupt_without_the_setting_waits_for_the_end_of_quiet_hours(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), interrupt("m"), schedule=quiet("10:05", "11:00"))
    sim.plan(m=between(200, 5000, "SONG"))
    sim.run(until=HOUR + 100)
    found = [(t, label) for t, label in sim.writes if t >= 150]
    assert [label for _, label in found] == ["SONG", "A", "SONG"]
    assert found[1][0] == 300 and found[2][0] == HOUR


@pytest.mark.parametrize(
    ("part", "back"),
    [
        (quiet("10:05", "12:00"), (1100, "C")),  # the rotation plugin shown last
        (quiet("10:05", "12:00", "a"), (1100, "A")),
        # The next one; its picture is old, so it is updated first (1 s).
        (window("10:05", "12:00", '["a", "c"]', update_every=HOUR), (1101, "C")),
    ],
)
def test_after_show_now_the_schedule_goes_on(tmp_path, part, back):
    blocks = [rotation(name) for name in "abc"]
    sim = sim_with(tmp_path, *blocks, schedule=part)
    sim.at(1000, sim.scheduler.show_now, "b")
    sim.run(until=HOUR + 299)
    assert [(t, x) for t, x in sim.writes if t >= 900] == [(1000, "B"), back]


def test_a_failing_quiet_plugin_does_not_change_the_screen(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), schedule=quiet("10:05", "12:00", "b"))
    sim.plan(b=lambda t: "B" if t < 1000 or t > 5000 else "fail")
    sim.run(until=2 * HOUR - 1)
    assert [t for t, _ in sim.writes if t > 300] == []


def test_the_fallback_clock_stands_still_in_quiet_hours(tmp_path):
    sim = sim_with(tmp_path, interrupt("m"), schedule=quiet("10:05", "12:00"))
    sim.updates.plans["m"] = "nothing"
    sim.updates.plans["built-in-clock"] = changing("clock")
    sim.run(until=2 * HOUR - 1)
    assert len([t for t, _ in sim.writes if t < 300]) > 3
    assert len([t for t, _ in sim.writes if t >= 300]) <= 1


def test_no_cleaning_in_quiet_hours_but_at_the_first_write_after_it(tmp_path):
    schedule = quiet("10:30", "14:00", "a")
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), alert("leak"), schedule=schedule)
    sim.plan(leak=between(2 * HOUR, 2 * HOUR + 60, "alert:leak"))
    sim.run(until=4 * HOUR + 10)
    assert [t for t in sim.screen.clears if t > 100] == [4 * HOUR]


def test_a_changed_plugin_is_shown_while_the_screen_rests(tmp_path):
    schedule = quiet("10:05", "12:00", "a")
    sim = sim_with(tmp_path, rotation("a"), schedule=schedule)
    sim.plan(a=changing("a"))
    sim.next_config = make_config(rotation("a", refresh=40), display=schedule)
    sim.at(1000, sim.scheduler.reload)
    sim.run(until=2 * HOUR - 1)
    assert [t for t, _ in sim.writes if t > 300] == [1001]


@pytest.mark.parametrize("name", ["a", "built-in-clock"])
def test_a_failed_write_in_quiet_hours_is_tried_again(tmp_path, name):
    block = rotation("a", refresh=90000) if name == "a" else interrupt("m")
    sim = sim_with(tmp_path, block, schedule=quiet("09:00", "20:00"))
    sim.plan(m="nothing")
    sim.screen.fail = True
    sim.at(1000, setattr, sim.screen, "fail", False)
    sim.run(until=5 * HOUR)
    tries = [t for t, _ in sim.writes]
    assert 5 < len(tries) < 15 and 1000 <= tries[-1] <= 1130  # none after the one that worked
    assert len(sim.screen.fast) == 1


# Music in quiet hours: show_in_quiet_hours, offered by lms_client (on by default). The fake
# updates go by the block's id, so no player is needed.


def music(name="m", level=None, on=None):
    lines = f'type = "lms_client"\nid = "{name}"\nserver = "server:9000"\nplayer = "Kitchen"\n'
    if level:
        lines += f'level = "{level}"\n'
    if on is not None:
        lines += f"show_in_quiet_hours = {str(on).lower()}\n"
    return lines + "display_time = 100"


def late(sim, after=300):
    return [(t, label) for t, label in sim.writes if t >= after]


@pytest.mark.parametrize(
    ("block", "expected"),
    [(music(), ["SONG", "A"]), (music(on=False), []), (interrupt("m"), [])],
)
def test_music_starting_in_quiet_hours(tmp_path, block, expected):
    sim = sim_with(tmp_path, rotation("a"), block, schedule=quiet("10:05", "11:00"))
    sim.plan(m=between(1000, 1500, "SONG"))
    sim.run(until=HOUR - 1)
    assert [label for _, label in late(sim, 900)] == expected


def test_the_next_song_is_drawn_in_quiet_hours(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), music(), schedule=quiet("10:05", "12:00"))
    sim.updates.plans["m"] = lambda t: "nothing" if t < 1000 else "ONE" if t < 1200 else "TWO"
    sim.run(until=1600)
    assert [label for _, label in late(sim)] == ["ONE", "TWO"]
    summary = sim.scheduler.summary
    assert summary.on_screen == "m" and summary.next is None
    assert {p.id: p.status for p in summary.plugins} == {"a": "resting", "m": "on_screen"}
    assert summary.quiet_until == datetime(2026, 10, 5, 12)


@pytest.mark.parametrize("named", [None, "a"])
def test_the_quiet_picture_comes_back_when_the_music_stops(tmp_path, named):
    blocks = (rotation("a"), rotation("b"), music())
    sim = sim_with(tmp_path, *blocks, schedule=quiet("10:05", "12:00", named))
    sim.plan(m=between(1000, 1500, "SONG"))
    sim.run(until=2 * HOUR - 1)
    before = [label for t, label in sim.writes if t < 1000][-1]
    assert [label for _, label in late(sim, 1000)] == ["SONG", "A" if named else before]


@pytest.mark.parametrize(("on", "expected"), [(None, []), (False, ["A"])])
def test_music_playing_when_quiet_hours_start(tmp_path, on, expected):
    sim = sim_with(tmp_path, rotation("a"), music(on=on), schedule=quiet("10:05", "12:00"))
    sim.plan(m=between(200, 5000, "SONG"))
    sim.run(until=HOUR)
    assert [label for _, label in late(sim)] == expected


def test_no_cleaning_while_music_plays_in_quiet_hours(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), music(), schedule=quiet("09:00", "14:00"))
    sim.plan(m=between(2 * HOUR, 2 * HOUR + 60, "SONG"))
    sim.run(until=3 * HOUR)
    assert "SONG" in sim.shown and not [t for t in sim.screen.clears if t > 100]


def test_an_alert_over_music_in_quiet_hours(tmp_path):
    blocks = (rotation("a"), music(), alert("leak"))
    sim = sim_with(tmp_path, *blocks, schedule=quiet("10:05", "12:00"))
    sim.plan(m=between(1000, 3000, "SONG"), leak=between(1500, 2000, "alert:leak"))
    sim.run(until=2500)
    assert [label for _, label in late(sim, 1000)] == ["SONG", "alert:leak", "SONG"]


def test_skipping_music_in_quiet_hours(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), music(), schedule=quiet("10:05", "12:00"))
    sim.plan(m=between(1000, 3000, "SONG"))
    sim.at(1500, sim.scheduler.skip)
    sim.run(until=2500)
    assert [label for _, label in late(sim, 1000)] == ["SONG", "A"]
    assert {p.id: p.status for p in sim.scheduler.summary.plugins}["m"] == "dismissed"


def test_show_now_over_music_in_quiet_hours(tmp_path):
    blocks = (rotation("a"), rotation("b"), music())
    sim = sim_with(tmp_path, *blocks, schedule=quiet("10:05", "12:00"))
    sim.plan(m=between(1000, 3000, "SONG"))
    sim.at(1500, sim.scheduler.show_now, "b")
    sim.run(until=2500)
    assert [label for _, label in late(sim, 1000)] == ["SONG", "B", "SONG"]


def test_music_goes_on_when_quiet_hours_end(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), music(), schedule=quiet("10:05", "10:30"))
    sim.plan(m=between(1000, 2500, "SONG"))
    sim.run(until=3000)
    assert [label for _, label in late(sim, 1000)] == ["SONG", "A"]
    assert late(sim, 1000)[-1][0] >= 2500


def test_a_failed_write_of_a_song_in_quiet_hours_is_tried_again(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), music(), schedule=quiet("10:05", "12:00"))
    sim.plan(m=between(1000, 3000, "SONG"))
    sim.at(900, setattr, sim.screen, "fail", True)
    sim.at(1100, setattr, sim.screen, "fail", False)
    sim.run(until=2500)
    assert sim.scheduler.summary.on_screen == "m"


def test_only_the_music_player_with_it_on_is_shown_in_quiet_hours(tmp_path):
    blocks = (rotation("a"), music("m"), music("n", on=False))
    sim = sim_with(tmp_path, *blocks, schedule=quiet("10:05", "12:00"))
    sim.plan(m=between(1000, 2000, "ONE"), n=between(1000, 3000, "OTHER"))
    sim.run(until=2500)
    assert [label for _, label in late(sim, 1000)] == ["ONE", "A"]


@pytest.mark.parametrize(("first", "then"), [(None, False), (False, None)])
def test_a_reload_switches_it_in_quiet_hours(tmp_path, first, then):
    schedule = quiet("10:05", "12:00")
    sim = sim_with(tmp_path, rotation("a"), music(on=first), schedule=schedule)
    sim.plan(m=between(1000, 5000, "SONG"))
    sim.next_config = make_config(rotation("a"), music(on=then), display=schedule)
    sim.at(1500, sim.scheduler.reload)
    sim.run(until=2500)
    expected = ["SONG", "A"] if first is None else ["SONG"]
    assert [label for _, label in late(sim, 900)] == expected


@pytest.mark.parametrize(
    ("block", "why"),
    [
        (music(level="rotation", on=True), "its level is rotation"),
        (music(level="alert", on=False), "alerts always appear"),
        (interrupt("m") + "\nshow_in_quiet_hours = false", "debugging doesn't offer it"),
        (music(level="rotation"), None),  # only the default: nothing to say
        (music(), None),
        (music(on=False), None),  # also without a schedule
    ],
)
def test_the_config_check_says_when_it_has_no_effect(block, why):
    loaded = make_config(block)
    found = [p for p in loaded.problems if "show_in_quiet_hours" in p.message]
    if why is None:
        assert not found
    else:
        assert [p.level for p in found] == ["warning"] and why in found[0].message


# Windows


def test_a_window_shows_its_plugins_in_order_one_per_update(tmp_path):
    schedule = window("10:10", "14:00", '["b", "a"]', update_every=HOUR)
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), rotation("c"), schedule=schedule)
    sim.plan(a=changing("a"), b=changing("b"), c=changing("c"))
    sim.run(until=4 * HOUR - 1)
    late = [(t, label[0]) for t, label in sim.writes if t >= 600]
    assert late == [(600, "b"), (600 + HOUR, "a"), (600 + 2 * HOUR, "b"), (600 + 3 * HOUR, "a")]


def test_one_plugin_in_a_window_is_updated_each_time(tmp_path):
    schedule = window("10:10", "10:20", '["a"]', update_every=180)
    sim = sim_with(tmp_path, rotation("a", refresh=30), rotation("b"), schedule=schedule)
    sim.plan(a=changing("a"))
    sim.run(until=1199)
    late = [(t, label[0]) for t, label in sim.writes if t >= 600]
    assert late == [(600, "a"), (780, "a"), (960, "a"), (1140, "a")]


def test_a_window_without_update_every_has_normal_turns(tmp_path):
    schedule = window("10:10", "11:00", '["b", "a"]')
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), rotation("c"), schedule=schedule)
    sim.run(until=950)
    assert [(t, x) for t, x in sim.writes if t >= 600] == [
        (600, "B"),
        (700, "A"),
        (800, "B"),
        (900, "A"),
    ]


def test_slow_screen_writes_do_not_move_the_updates(tmp_path):
    schedule = window("10:10", "14:00", update_every=600)
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), schedule=schedule)
    sim.screen.write_seconds = 20
    sim.run(until=3000)
    assert [t for t, _ in sim.writes if t >= 600] == [600, 1200, 1800, 2400]


def test_a_failed_update_in_a_window_does_not_change_the_screen(tmp_path):
    schedule = window("10:10", "14:00", '["a", "b"]', update_every=HOUR)
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), schedule=schedule)
    sim.plan(a=lambda t: "A" if t < 1000 else "fail")
    sim.run(until=600 + 2 * HOUR + 10)
    assert [(t, x) for t, x in sim.writes if t >= 600][:2] == [(600, "A"), (600 + HOUR, "B")]


def test_music_interrupts_a_window(tmp_path):
    schedule = window("10:10", "14:00", '["a", "b"]', update_every=HOUR)
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), interrupt("m"), schedule=schedule)
    sim.plan(m=between(1000, 1500, "SONG"))
    sim.run(until=HOUR)
    assert [x for t, x in sim.writes if t >= 600] == ["A", "SONG", "B"]


def test_a_schedule_can_be_added_and_removed_by_a_reload(tmp_path):
    sim = Sim(tmp_path, rotation("a"), rotation("b"))
    blocks = (rotation("a"), rotation("b"))
    sim.next_config = make_config(*blocks, display=quiet("09:00", "12:00"))
    sim.at(150, sim.scheduler.reload)
    sim.run(until=1000)
    assert max(t for t, _ in sim.writes) < 150
    sim.next_config = make_config(*blocks)
    sim.scheduler.reload()
    sim.run(until=1500)
    assert len([t for t, _ in sim.writes if t >= 1000]) >= 4


def test_a_clock_that_jumps_is_noticed_within_a_minute(tmp_path):
    block = rotation("a", display_time=90000, refresh=90000)  # nothing else wakes the scheduler
    sim = sim_with(tmp_path, block, schedule=quiet("20:00", "21:00"))

    def jump():
        sim.clock.start += timedelta(hours=9)  # a Pi that gets the right time once online

    sim.at(630, jump)
    sim.at(700, lambda: found.append(sim.scheduler.summary.quiet_until))
    found = []
    sim.clock.start = datetime(2026, 10, 5, 11)
    sim.run(until=800)
    assert found == [datetime(2026, 10, 5, 21)]


def test_music_held_back_is_not_called_in_rotation(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), interrupt("m"), schedule=quiet("09:00", "12:00"))
    sim.run(until=600)
    assert {p.id: p.status for p in sim.scheduler.summary.plugins}["m"] == "resting"


def test_the_summary_says_what_rests(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), schedule=quiet("10:05", "12:00", "b"))
    sim.run(until=600)
    summary = sim.scheduler.summary
    assert summary.quiet_until == datetime(2026, 10, 5, 12) and summary.next is None
    assert {p.id: p.status for p in summary.plugins} == {"a": "resting", "b": "on_screen"}

    schedule = window("10:05", "12:00", '["c", "a"]', update_every=HOUR)
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), rotation("c"), schedule=schedule)
    sim.run(until=600)
    summary = sim.scheduler.summary
    assert summary.quiet_until is None
    assert (summary.next, summary.next_at) == ("a", datetime(2026, 10, 5, 11, 5))
    assert {p.id: p.status for p in summary.plugins}["b"] == "resting"


# With a schedule, a plugin is updated only when its picture could be shown. 10:10 is second
# 600, and an update takes 1 s, so one for a change at second t ends at t - 59.


def stamp(name):
    """A plan: a picture that tells when it was made."""
    return lambda t: f"{name}{t:.0f}"


def fetched(sim, name, start, end=10**9):
    return [t for t in sim.updates.times(name) if start <= t < end]


def abc(tmp_path, schedule, *more, names="abc"):
    sim = sim_with(tmp_path, *[rotation(n) for n in names], *more, schedule=schedule)
    sim.plan(**{n: stamp(n) for n in names})
    return sim


def test_a_window_without_update_every_updates_only_its_plugins(tmp_path):
    sim = abc(tmp_path, window("10:10", "11:00", '["b", "a"]'))
    sim.run(until=HOUR + 100)
    assert fetched(sim, "c", 100, 600)  # normal time: all
    # Before normal time starts, then on its own timer (30 s).
    assert fetched(sim, "c", 600, HOUR) == [HOUR - 59, HOUR - 28]
    assert len(fetched(sim, "a", 600, HOUR)) > 90 and len(fetched(sim, "b", 600, HOUR)) > 90


def test_an_hourly_window_updates_each_plugin_once_before_its_turn(tmp_path):
    sim = abc(tmp_path, window("10:10", "16:00", update_every=HOUR))
    sim.run(until=600 + 3 * HOUR - 100)
    found = sorted((t, n) for n in "abc" for t in fetched(sim, n, 600))
    assert [t for t, _ in found] == [600 + HOUR - 59, 600 + 2 * HOUR - 59]
    assert found[0][1] != found[1][1]
    assert [x for t, x in sim.writes if t >= 600][1:] == [f"{n}{t:.0f}" for t, n in found]


@pytest.mark.parametrize("names", ["a", "ab"])
def test_a_refresh_as_long_as_update_every_does_not_drift(tmp_path, names):
    blocks = [rotation(n, refresh=600) for n in names]
    sim = sim_with(tmp_path, *blocks, schedule=window("10:10", "20:00", update_every=600))
    sim.run(until=8 * HOUR)
    found = sorted(t for n in names for t in fetched(sim, n, 601))
    assert found == list(range(1141, 8 * HOUR, 600))


def test_the_shortest_update_every_with_slow_screen_writes(tmp_path):
    sim = abc(tmp_path, window("10:10", "11:00", update_every=60), names="ab")
    sim.screen.write_seconds = 30
    sim.run(until=1000)
    late = [(t, label) for t, label in sim.writes if t >= 620]
    assert [t for t, _ in late] == [660, 720, 780, 840, 900, 960]
    assert all(t - int(label[1:]) <= 60 for t, label in late)


@pytest.mark.parametrize("outcome", ["fail", "nothing"])
def test_when_the_next_plugin_has_nothing_the_following_one_is_updated(tmp_path, outcome):
    sim = abc(tmp_path, window("10:10", "16:00", '["a", "b", "c"]', update_every=HOUR))
    sim.plan(b=lambda t: outcome if t > 3000 else "B")
    sim.run(until=600 + HOUR + 10)
    assert fetched(sim, "c", 700, 600 + HOUR) == [600 + HOUR - 58]
    assert sim.writes[-1] == (600 + HOUR, f"c{600 + HOUR - 58}")


def test_the_screen_waits_for_a_slow_update(tmp_path):
    sim = abc(tmp_path, window("10:10", "16:00", '["a", "b"]', update_every=HOUR))
    sim.clock.duration = lambda x: 200 if sim.clock.t > 3000 else 1
    sim.run(until=600 + HOUR + 500)
    # A minute at most: then the old picture, and the new one when it is there.
    late = [(t, x) for t, x in sim.writes if t > 700]
    done = 600 + HOUR - 60 + 200
    assert [t for t, _ in late] == [600 + HOUR + 60, done]
    assert int(late[0][1][1:]) < 700 and late[1][1] == f"b{done}"


@pytest.mark.parametrize("skip_at", [2000.1, 2239.313413746415, 2360.999999857473])
def test_the_longest_wait_ends_at_any_fraction_of_a_second(tmp_path, skip_at):
    sim = abc(tmp_path, window("10:10", "16:00", '["a", "b"]', update_every=HOUR))
    sim.clock.duration = lambda x: 200 if sim.clock.t > 1000 else 1
    sim.at(skip_at, sim.scheduler.skip)
    waits = []
    wait = sim.clock.wait
    sim.clock.wait = lambda events, timeout: waits.append(sim.clock.t) or wait(events, timeout)
    sim.run(until=3000)
    assert max(waits.count(t) for t in waits) < 10
    assert [t for t, _ in sim.writes if t > 1000] == [skip_at + 60, skip_at + 200]


def test_an_update_longer_than_a_minute_does_not_miss_a_change(tmp_path):
    schedule = window("10:10", "16:00", update_every=600)
    sim = sim_with(tmp_path, rotation("a", refresh=600), schedule=schedule)
    sim.plan(a=stamp("a"))
    sim.clock.duration = lambda context: 70
    sim.run(until=8000)
    assert [t for t, _ in sim.writes if t > 1000] == list(range(1210, 8000, 600))


def test_an_ended_alert_goes_within_a_minute_when_nothing_answers(tmp_path):
    schedule = window("10:05", "16:00", update_every=HOUR)
    sim = abc(tmp_path, schedule, alert("leak"), names="abcde")
    old = {n: (lambda t, n=n: "fail" if t > 2000 else f"{n}{t:.0f}") for n in "abcde"}
    sim.plan(leak=between(2000, 2500, "alert:leak"), **old)
    slow = lambda c: 60 if c.storage.name in "abcde" and sim.clock.t > 1900 else 1  # noqa: E731
    sim.clock.duration = slow
    sim.run(until=3500)
    ended = next(t for t in fetched(sim, "leak", 2500))
    assert [t for t, _ in sim.writes if t > 2100] == [ended + 60]


def test_unnamed_quiet_hours_after_music_starts_with_a_new_picture(tmp_path):
    before = window("10:10", "14:00", update_every=HOUR)
    schedule = before + quiet("14:00", "16:00")
    sim = abc(tmp_path, schedule, interrupt("m"), names="ab")
    sim.plan(m=between(700, 4 * HOUR + 500, "SONG"))
    sim.run(until=5 * HOUR)
    assert sim.writes[-1][0] == 4 * HOUR + 1 and sim.writes[-1][1].endswith(str(4 * HOUR + 1))


def test_an_old_failure_of_a_plugin_that_is_not_needed_does_not_count(tmp_path):
    sim = abc(tmp_path, window("10:10", "16:00", '["a"]'), names="ac")
    sim.plan(a="nothing", c=lambda t: "fail" if 550 < t < 610 else "C")
    sim.updates.plans["built-in-clock"] = "clock"
    sim.run(until=HOUR)
    assert sim.shown[-1] == "clock"


def test_a_plugin_that_is_not_needed_has_no_time_for_a_new_try(tmp_path):
    sim = abc(tmp_path, window("10:10", "16:00", '["a"]'), names="ab")
    sim.plan(b="fail")
    sim.run(until=4 * HOUR)
    found = sim.scheduler.summary.plugins[1]
    assert found.status == "paused" and found.paused_until is None


@pytest.mark.parametrize(
    ("action", "writes"),
    [
        (None, [(2005, "SONG"), (2504, "b2504")]),  # music ends in the middle of a turn
        ("skip", [(2001, "b2001")]),
        # Show now: the old picture at once, then a new one; then the next plugin, new.
        (
            "show_now",
            [(2000, "c1"), (2001, "c2001"), (2032, "c2032"), (2063, "c2063")]
            + [(2094, "c2094"), (2101, "b2101")],
        ),
    ],
)
def test_a_new_picture_after_an_early_change_in_a_window(tmp_path, action, writes):
    schedule = window("10:10", "16:00", '["a", "b", "c"]', update_every=HOUR)
    sim = abc(tmp_path, schedule, interrupt("m"))
    sim.plan(m=between(2000, 2500, "SONG") if action is None else "nothing")
    if action == "skip":
        sim.at(2000, sim.scheduler.skip)
    elif action == "show_now":
        sim.plan(c=lambda t: "c1" if t < 1000 else f"c{t:.0f}")
        sim.at(2000, sim.scheduler.show_now, "c")
    sim.run(until=3000)
    assert [(t, x) for t, x in sim.writes if t > 700] == writes


def quiet_after_a_window():
    """Quiet hours from second 1800, after a window that does not show "b"."""
    before = window("10:10", "10:30", '["a"]', update_every=600)
    return before + quiet("10:30", "14:00", "b")


def test_the_quiet_plugin_is_updated_once_before_quiet_hours(tmp_path):
    sim = abc(tmp_path, quiet_after_a_window(), music(), names="ab")
    sim.plan(m=between(3000, 3500, "SONG"))
    sim.run(until=4 * HOUR + 10)
    assert fetched(sim, "b", 700, 4 * HOUR - 60) == [1741]
    assert fetched(sim, "a", 1800, 4 * HOUR - 60) == []
    assert [x for t, x in sim.writes if 1800 <= t < 4 * HOUR] == ["b1741", "SONG", "b1741"]
    # Before normal time, then on its own timer.
    assert fetched(sim, "a", 4 * HOUR - 60, 4 * HOUR) == [4 * HOUR - 59, 4 * HOUR - 28]
    assert len(fetched(sim, "m", 1800, 4 * HOUR)) > 100  # music that may be shown


def test_music_until_after_quiet_hours_started_gives_a_new_quiet_picture(tmp_path):
    sim = abc(tmp_path, quiet_after_a_window(), music(), names="ab")
    sim.plan(m=between(1500, 3000, "SONG"))
    sim.run(until=HOUR)
    [new] = fetched(sim, "b", 1800, HOUR)
    assert new > 3000 and sim.writes[-1] == (new, f"b{new:.0f}")


def test_unnamed_quiet_hours_updates_nothing_but_alerts(tmp_path):
    sim = abc(tmp_path, quiet("10:30", "14:00"), alert("leak"), names="ab")
    sim.plan(leak="nothing")
    sim.run(until=4 * HOUR - 100)
    assert not fetched(sim, "a", 1800) and not fetched(sim, "b", 1800)
    assert len(fetched(sim, "leak", 1800)) > 1000


def test_a_failing_quiet_plugin_is_tried_until_it_has_a_picture(tmp_path):
    sim = abc(tmp_path, quiet_after_a_window(), names="ab")
    sim.plan(b=lambda t: "fail" if 1700 < t < 2000 else f"b{t:.0f}")
    sim.run(until=3 * HOUR)
    tries = fetched(sim, "b", 1700)
    assert len(tries) == 4 and tries[:3] == [1741, 1772, 1803]  # then left out for a while
    assert sim.writes[-1] == (tries[3], f"b{tries[3]:.0f}")


def test_music_held_back_is_not_checked_and_no_old_song_appears(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), interrupt("m"), schedule=quiet("10:05", "12:00"))
    sim.plan(m=between(200, 400, "SONG"))
    sim.at(5000, lambda: status.extend(p.status for p in sim.scheduler.summary.plugins))
    status = []
    sim.run(until=2 * HOUR + 100)
    assert status[1] == "resting"
    assert fetched(sim, "m", 310, 2 * HOUR - 60) == []
    assert fetched(sim, "m", 2 * HOUR - 60, 2 * HOUR)[0] == 2 * HOUR - 59
    assert "SONG" not in [x for t, x in sim.writes if t >= 300]


def test_each_plugin_is_updated_once_when_paperpi_starts_in_quiet_hours(tmp_path):
    schedule = quiet("09:00", "14:00")
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), interrupt("m"), schedule=schedule)
    sim.run(until=HOUR)
    assert [sim.updates.times(n) for n in "abm"] == [[1], [1], [1]]


def test_in_quiet_hours_reload_refresh_and_try_again_update_one_plugin(tmp_path):
    schedule = quiet("09:00", "14:00")
    blocks = (rotation("a"), rotation("b"), rotation("c"))
    sim = sim_with(tmp_path, *blocks, schedule=schedule)
    sim.plan(c="fail")
    changed = (rotation("a"), rotation("b", refresh=40), rotation("c"))
    sim.next_config = make_config(*changed, display=schedule)
    sim.at(1000, sim.scheduler.reload)
    sim.at(2000, sim.scheduler.try_again, "c")
    sim.at(3000, sim.scheduler.refresh)
    sim.run(until=HOUR)
    on_screen = sim.scheduler.on_screen
    expected = {"a": [1], "b": [1, 1001], "c": [1, 2001]}
    expected[on_screen].append(3001)
    assert {n: sim.updates.times(n) for n in "abc"} == expected


# The line "Sleeping until 12:00" on the picture that stays up. The fake screen marks a
# picture with the line at the bottom with "*", and at the top with "^".


def noted(plugin=None, start="10:05", end="12:00", note="bottom"):
    return quiet(start, end, plugin, note)


def quiet_fetches(sim):
    """The updates for the quiet picture: the ones drawn lower than the screen."""
    return [
        (t, name)
        for (t, name), context in zip(sim.updates.calls, sim.updates.contexts, strict=True)
        if context.height < sim.scheduler.display.layout_size[1]
    ]


def note_texts(monkeypatch):
    texts = []
    add = scheduler.add_note

    def record(picture, **more):
        texts.append(more["text"])
        image = add(picture, **more)
        # The fake screen is too narrow for the time: one dot for each text instead.
        image.putpixel((image.width // 2, image.height - 1), 100 + len(set(texts)))
        return image

    monkeypatch.setattr(scheduler, "add_note", record)
    return texts


@pytest.mark.parametrize(("place", "mark"), [("bottom", "*"), ("top", "^")])
def test_the_named_plugin_is_drawn_once_with_the_line(tmp_path, monkeypatch, place, mark):
    texts = note_texts(monkeypatch)
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), schedule=noted("b", note=place))
    sim.run(until=2 * HOUR - 1)
    assert late(sim) == [(300, f"B{mark}")]
    assert quiet_fetches(sim) == [(241, "b")] and texts == ["Sleeping until 12:00"]


def test_without_a_name_the_plugin_shown_last_is_updated_once_more(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), schedule=noted())
    sim.run(until=2 * HOUR - 1)
    assert late(sim) == [(301, "A*")] and quiet_fetches(sim) == [(301, "a")]


def test_the_named_plugin_is_fetched_only_once_for_quiet_hours(tmp_path):
    before = window("10:10", "10:30", '["a"]', update_every=600)
    sim = abc(tmp_path, before + noted("b", "10:30", "14:00"), names="ab")
    sim.run(until=4 * HOUR - 100)
    assert fetched(sim, "b", 700) == [1741]
    assert late(sim, 1800) == [(1800, "b1741*")]


@pytest.mark.parametrize(
    ("named", "expected"), [("b", [(360, "B"), (440, "B*")]), (None, [(500, "A*")])]
)
def test_the_screen_waits_a_minute_for_a_slow_quiet_picture(tmp_path, named, expected):
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), schedule=noted(named))
    sim.clock.duration = lambda context: 200 if context.height < 30 else 1
    sim.run(until=2 * HOUR - 1)
    assert late(sim) == expected and len(quiet_fetches(sim)) == 1


@pytest.mark.parametrize("outcome", ["fail", "nothing"])
def test_a_quiet_picture_that_fails_once_arrives_later(tmp_path, outcome):
    before = window("10:10", "10:30", '["a"]', update_every=600)
    sim = abc(tmp_path, before + noted("b", "10:30", "14:00"), names="ab")
    sim.plan(b=lambda t: outcome if 1700 < t < 1750 else f"b{t:.0f}")
    sim.run(until=3 * HOUR)
    assert quiet_fetches(sim) == [(1741, "b"), (1772, "b")]
    assert late(sim, 1800) == [(1800, "b1772*")]


def test_a_quiet_plugin_that_keeps_failing_leaves_the_screen(tmp_path):
    before = window("10:10", "10:30", '["a"]', update_every=600)
    sim = abc(tmp_path, before + noted("b", "10:30", "14:00"), names="ab")
    sim.plan(b=lambda t: "fail" if t > 1000 else "B")
    sim.run(until=1800 + 1000)
    assert [t for t, _ in quiet_fetches(sim)] == [1741, 1772, 1803]  # then left out
    assert late(sim, 1800) == []


@pytest.mark.parametrize("on", [None, False])
def test_music_playing_when_quiet_hours_with_the_line_starts(tmp_path, on):
    sim = sim_with(tmp_path, rotation("a"), music(on=on), schedule=noted())
    sim.plan(m=between(200, 5000, "SONG"))
    sim.run(until=2 * HOUR - 1)
    # A music player that may be shown stays up without a line, which comes when it stops.
    [(when, label)] = late(sim)
    assert label == "A*" and (when > 5000 if on is None else when == 301)


@pytest.mark.parametrize("event", ["music", "alert", "show_now", "skip", "skip_music"])
def test_the_picture_with_the_line_comes_back_without_a_fetch(tmp_path, event):
    blocks = (rotation("a"), rotation("b"), music(), alert("leak"))
    sim = sim_with(tmp_path, *blocks, schedule=noted("b"))
    playing = event in ("music", "skip_music")
    sim.plan(
        m=between(1000, 3000 if event == "skip_music" else 1500, "SONG") if playing else "nothing"
    )
    sim.plan(leak=between(1000, 1500, "alert:leak") if event == "alert" else "nothing")
    if event == "show_now":
        sim.at(1000, sim.scheduler.show_now, "a")
    elif event.startswith("skip"):
        sim.at(1200, sim.scheduler.skip)
    sim.run(until=2500)
    between_them = {"music": ["SONG"], "alert": ["alert:leak"], "show_now": ["A"], "skip": []}
    between_them["skip_music"] = ["SONG"]
    back = [] if event == "skip" else ["B*"]
    assert [label for _, label in late(sim, 900)] == between_them[event] + back
    assert len(quiet_fetches(sim)) == 1


def test_refresh_draws_the_picture_with_the_line_again_in_full(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), schedule=noted("b"))
    sim.plan(b=stamp("b"))
    sim.at(1000, sim.scheduler.refresh)
    sim.run(until=2000)
    assert late(sim)[-1] == (1001, "b1001*")
    assert [t for t, _ in quiet_fetches(sim)] == [241, 1001]
    assert sim.screen.clears[-1] == 1001 and not sim.screen.fast[-1]


def test_a_failed_refresh_keeps_the_picture_with_the_line(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), music(), schedule=noted("b"))
    sim.plan(b=lambda t: "B" if t < 900 else "fail", m=between(2000, 2500, "SONG"))
    sim.at(1000, sim.scheduler.refresh)
    sim.run(until=3000)
    assert [label for _, label in late(sim)] == ["B*", "SONG", "B*"]
    assert len(quiet_fetches(sim)) == 2


@pytest.mark.parametrize(
    ("blocks", "schedule", "label", "text"),
    [
        (("a", "b"), noted("a"), "A*", "Sleeping until 12:00"),  # another plugin
        (("a", "b"), noted("b", note="top"), "B^", "Sleeping until 12:00"),
        (("a", "b"), noted("b", end="13:00"), "B*", "Sleeping until 13:00"),
        (("a", "b"), "rotation = 90\n" + noted("b"), "B<", "Sleeping until 12:00"),
        (("a", "b"), noted("b", note="off"), "B", None),
    ],
)
def test_a_reload_draws_the_quiet_picture_again(
    tmp_path, monkeypatch, blocks, schedule, label, text
):
    texts = note_texts(monkeypatch)
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), schedule=noted("b"))
    sim.next_config = make_config(*map(rotation, blocks), display=schedule)
    sim.at(1000, sim.scheduler.reload)
    sim.run(until=2000)
    assert sim.shown[-1] == label and late(sim, 900)[0][0] <= 1002
    assert texts[1:] == ([text] if text else [])


def test_a_reload_that_changes_the_quiet_plugin_draws_it_again(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), schedule=noted("b"))
    sim.next_config = make_config(rotation("a"), rotation("b", refresh=40), display=noted("b"))
    sim.at(1000, sim.scheduler.reload)
    sim.run(until=2000)
    # The changed plugin's own update first, then the one for the quiet picture.
    assert quiet_fetches(sim) == [(241, "b"), (1002, "b")]


def test_the_line_says_when_a_window_ends_quiet_hours(tmp_path, monkeypatch):
    texts = note_texts(monkeypatch)
    schedule = noted("a") + window("11:00", "11:30", '["a"]')
    sim = sim_with(tmp_path, rotation("a"), schedule=schedule)
    sim.plan(a=stamp("a"))
    sim.run(until=2 * HOUR - 100)
    assert texts == ["Sleeping until 11:00", "Sleeping until 12:00"]


@pytest.mark.parametrize("named", [None, "b"])
def test_starting_in_quiet_hours_writes_only_the_picture_with_the_line(tmp_path, named):
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), schedule=noted(named, "09:00"))
    sim.run(until=HOUR)
    assert sim.shown == ["B*" if named else "A*"] and len(quiet_fetches(sim)) == 1


def test_when_quiet_hours_end_the_turns_go_on_without_the_line(tmp_path):
    blocks = [rotation(name) for name in "abc"]
    sim = sim_with(tmp_path, *blocks, schedule=noted("b", end="10:30"))
    sim.run(until=HOUR)
    after = [label for _, label in late(sim, 1800)]
    assert after[0] == "C" and not [label for label in after if label.endswith("*")]
    assert len(quiet_fetches(sim)) == 1


def test_two_updates_of_one_plugin_never_run_at_the_same_time(tmp_path):
    blocks = (rotation("a", refresh=10), rotation("b", refresh=10))
    sim = sim_with(tmp_path, *blocks, schedule=noted("b"))
    runs = []

    def duration(context):
        runs.append((context.storage.name, sim.clock.t, sim.clock.t + 100))
        return 100

    sim.clock.duration = duration
    changed = make_config(*blocks, display=noted("b", note="top"))
    again = make_config(blocks[0], rotation("b", refresh=20), display=noted("b", note="top"))
    for when, config_then in ((250, changed), (330, again)):
        sim.at(when, setattr, sim, "next_config", config_then)
        sim.at(when, sim.scheduler.reload)
    sim.at(600, sim.scheduler.refresh)
    sim.at(610, sim.scheduler.show_now, "b")
    sim.run(until=2000)
    for name in "ab":
        times = sorted((start, end) for n, start, end in runs if n == name)
        assert all(end <= start for (_, end), (start, _) in itertools.pairwise(times))
    assert sim.shown[-1] == "B^"


@pytest.mark.parametrize("start", [1800.0, 1739.313413746415, 2360.999999857473])
def test_waiting_for_the_quiet_picture_does_not_spin(tmp_path, start):
    sim = sim_with(tmp_path, rotation("a"), schedule=noted("a", "10:30", "14:00"))
    sim.clock.duration = lambda context: 200 if context.height < 30 else 1
    sim.clock.start += timedelta(seconds=start % 1)
    sim.at(start, sim.scheduler.skip)
    waits = []
    wait = sim.clock.wait
    sim.clock.wait = lambda events, timeout: waits.append(sim.clock.t) or wait(events, timeout)
    sim.run(until=3000)
    assert max(waits.count(t) for t in waits) < 10 and sim.shown[-1] == "A*"


def test_the_summary_shows_the_quiet_plugin_as_on_screen(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), schedule=noted("b"))
    sim.run(until=600)
    summary = sim.scheduler.summary
    assert summary.on_screen == "b" and summary.next is None
    assert summary.picture.getpixel((0, summary.picture.height - 1)) in (0, 255)  # the strip
    assert {p.id: p.status for p in summary.plugins} == {"a": "resting", "b": "on_screen"}


def test_the_line_is_at_the_bottom_unless_the_config_says_otherwise():
    assert parse('[schedule.quiet]\nfrom = "23:00"\nto = "07:00"').schedule.quiet.note == "bottom"
    with pytest.raises(config.ConfigError, match="'bottom', 'top' or 'off'"):
        parse(quiet("23:00", "07:00", note="left"))


def test_a_failing_quiet_update_is_seen_and_can_be_tried_again(tmp_path):
    blocks = (rotation("a"), rotation("b", refresh=600))
    sim = sim_with(tmp_path, *blocks, schedule=noted("b", end="14:00"))
    sim.plan(b=lambda t: "fail" if 200 < t < 1990 else "B")
    seen = []
    sim.at(1900, lambda: seen.append(sim.scheduler.summary.plugins[1]))
    sim.at(2000, sim.scheduler.try_again, "b")
    sim.run(until=HOUR)
    assert seen[0].status == "paused" and "fake failure" in seen[0].error
    assert seen[0].paused_until is not None
    assert late(sim, 1000) == [(2001, "B*")]
    assert sim.scheduler.summary.plugins[1].error is None


def test_a_left_out_plugin_is_not_tried_again_for_quiet_hours(tmp_path):
    schedule = noted("b", "10:10", "14:00")
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), schedule=schedule)
    sim.plan(b=lambda t: "fail" if t < 1000 else "B")
    sim.run(until=HOUR)
    assert fetched(sim, "b", 0) == [1, 32, 63, 63 + 1800 + 1]
    assert sim.shown[-1] == "B*"


def test_the_line_goes_at_once_when_quiet_hours_end_with_a_slow_update(tmp_path):
    schedule = noted("a", "10:10", "11:00") + window("11:00", "14:00", '["b"]', update_every=HOUR)
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), schedule=schedule)
    sim.plan(b=stamp("b"))
    sim.clock.duration = lambda x: 200 if sim.clock.t > 1000 else 1
    sim.run(until=HOUR + 300)
    writes = late(sim, HOUR - 100)
    assert [t for t, _ in writes] == [HOUR, HOUR + 140]
    assert int(writes[0][1][1:]) < 700 and writes[1][1] == f"b{HOUR + 140}"


def test_refresh_twice_in_quiet_hours_updates_once(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), schedule=noted("b"))
    sim.clock.duration = lambda x: 20 if sim.clock.t > 900 else 1
    for moment in (1000, 1010):
        sim.at(moment, sim.scheduler.refresh)
    sim.run(until=2000)
    assert fetched(sim, "b", 900) == [1020]


def test_two_reloads_during_one_update_never_run_two_updates_of_a_plugin(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), schedule="")
    running, most = [], []

    def duration(context):
        now = sim.clock.t
        running[:] = [end for end in running if end > now] + [now + 50]
        most.append(len(running))
        return 50

    sim.clock.duration = duration
    for moment, refresh in ((10, 40), (20, 50)):
        new = make_config(rotation("a", refresh=refresh))
        sim.at(moment, setattr, sim, "next_config", new)
        sim.at(moment, sim.scheduler.reload)
    sim.run(until=400)
    assert max(most) == 1 and len(most) > 2
