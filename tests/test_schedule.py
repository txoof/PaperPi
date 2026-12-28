"""The schedule: which period it is (paperpi.schedule), the config check, and what the
scheduler shows (with the fake clock of test_scheduler; its day is Monday 5 October 2026,
starting at 10:00)."""

from datetime import datetime, timedelta

import pytest

from paperpi import config
from paperpi.schedule import NORMAL

from .test_scheduler import Sim, alert, between, interrupt, make_config, rotation

HOUR = 3600


def quiet(start, end, plugin=None):
    named = f'plugin = "{plugin}"\n' if plugin else ""
    return f'[schedule.quiet]\nfrom = "{start}"\nto = "{end}"\n{named}'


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
def test_quiet_time_past_midnight(when, expected):
    assert at(parse(quiet("23:00", "07:00")).schedule, when) == expected


WEEKDAYS = '["mon", "tue", "wed", "thu", "fri"]'


@pytest.mark.parametrize(
    ("when", "expected"),
    [
        ("mon 06:00", ("quiet", "mon 06:30")),  # a window ends quiet time early
        ("mon 06:30", ("window", "mon 07:45")),
        ("mon 07:45", ("window", "mon 21:00")),
        ("mon 21:00", ("quiet", "tue 06:30")),
        ("fri 22:00", ("quiet", "sat 09:00")),  # no window at the weekend
        ("sat 12:00", ("normal", "sat 21:00")),
        ("sun 23:00", ("quiet", "mon 06:30")),
    ],
)
def test_a_window_wins_over_quiet_time(when, expected):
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


def test_quiet_time_keeps_the_last_picture_and_ends_with_the_next_turn(tmp_path):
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


def test_the_quiet_plugin_is_shown_when_paperpi_starts_in_quiet_time(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), schedule=quiet("09:00", "12:00", "b"))
    sim.plan(a=changing("a"), b=changing("b"))
    sim.run(until=HOUR)
    assert sim.shown[-1][0] == "b" and len(sim.writes) <= 2


def test_after_the_splash_screen_quiet_time_shows_a_plugin(tmp_path):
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


def test_an_interrupt_without_the_setting_waits_for_the_end_of_quiet_time(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), interrupt("m"), schedule=quiet("10:05", "11:00"))
    sim.plan(m=between(200, 5000, "SONG"))
    sim.run(until=HOUR + 100)
    found = [(t, label) for t, label in sim.writes if t >= 150]
    assert [label for _, label in found] == ["SONG", "A", "SONG"]
    assert found[1][0] == 300 and found[2][0] == HOUR


@pytest.mark.parametrize(
    ("part", "back"),
    [
        (quiet("10:05", "12:00"), "C"),  # the rotation plugin shown last
        (quiet("10:05", "12:00", "a"), "A"),
        (window("10:05", "12:00", '["a", "c"]', update_every=HOUR), "C"),  # the next one
    ],
)
def test_after_show_now_the_schedule_goes_on(tmp_path, part, back):
    blocks = [rotation(name) for name in "abc"]
    sim = sim_with(tmp_path, *blocks, schedule=part)
    sim.at(1000, sim.scheduler.show_now, "b")
    sim.run(until=HOUR + 299)
    assert [(t, x) for t, x in sim.writes if t >= 900] == [(1000, "B"), (1100, back)]


def test_a_failing_quiet_plugin_does_not_change_the_screen(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), rotation("b"), schedule=quiet("10:05", "12:00", "b"))
    sim.plan(b=lambda t: "B" if t < 1000 or t > 5000 else "fail")
    sim.run(until=2 * HOUR - 1)
    assert [t for t, _ in sim.writes if t > 300] == []


def test_the_fallback_clock_stands_still_in_quiet_time(tmp_path):
    sim = sim_with(tmp_path, interrupt("m"), schedule=quiet("10:05", "12:00"))
    sim.updates.plans["m"] = "nothing"
    sim.updates.plans["built-in-clock"] = changing("clock")
    sim.run(until=2 * HOUR - 1)
    assert len([t for t, _ in sim.writes if t < 300]) > 3
    assert len([t for t, _ in sim.writes if t >= 300]) <= 1


def test_no_cleaning_in_quiet_time_but_at_the_first_write_after_it(tmp_path):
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
def test_a_failed_write_in_quiet_time_is_tried_again(tmp_path, name):
    block = rotation("a", refresh=90000) if name == "a" else interrupt("m")
    sim = sim_with(tmp_path, block, schedule=quiet("09:00", "20:00"))
    sim.plan(m="nothing")
    sim.screen.fail = True
    sim.at(1000, setattr, sim.screen, "fail", False)
    sim.run(until=5 * HOUR)
    tries = [t for t, _ in sim.writes]
    assert 5 < len(tries) < 15 and 1000 <= tries[-1] <= 1130  # none after the one that worked
    assert len(sim.screen.fast) == 1


# Music in quiet time: show_in_quiet_time, offered by lms_client (on by default). The fake
# updates go by the block's id, so no player is needed.


def music(name="m", level=None, on=None):
    lines = f'type = "lms_client"\nid = "{name}"\nserver = "server:9000"\nplayer = "Kitchen"\n'
    if level:
        lines += f'level = "{level}"\n'
    if on is not None:
        lines += f"show_in_quiet_time = {str(on).lower()}\n"
    return lines + "display_time = 100"


def late(sim, after=300):
    return [(t, label) for t, label in sim.writes if t >= after]


@pytest.mark.parametrize(
    ("block", "expected"),
    [(music(), ["SONG", "A"]), (music(on=False), []), (interrupt("m"), [])],
)
def test_music_starting_in_quiet_time(tmp_path, block, expected):
    sim = sim_with(tmp_path, rotation("a"), block, schedule=quiet("10:05", "11:00"))
    sim.plan(m=between(1000, 1500, "SONG"))
    sim.run(until=HOUR - 1)
    assert [label for _, label in late(sim, 900)] == expected


def test_the_next_song_is_drawn_in_quiet_time(tmp_path):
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
def test_music_playing_when_quiet_time_starts(tmp_path, on, expected):
    sim = sim_with(tmp_path, rotation("a"), music(on=on), schedule=quiet("10:05", "12:00"))
    sim.plan(m=between(200, 5000, "SONG"))
    sim.run(until=HOUR)
    assert [label for _, label in late(sim)] == expected


def test_no_cleaning_while_music_plays_in_quiet_time(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), music(), schedule=quiet("09:00", "14:00"))
    sim.plan(m=between(2 * HOUR, 2 * HOUR + 60, "SONG"))
    sim.run(until=3 * HOUR)
    assert "SONG" in sim.shown and not [t for t in sim.screen.clears if t > 100]


def test_an_alert_over_music_in_quiet_time(tmp_path):
    blocks = (rotation("a"), music(), alert("leak"))
    sim = sim_with(tmp_path, *blocks, schedule=quiet("10:05", "12:00"))
    sim.plan(m=between(1000, 3000, "SONG"), leak=between(1500, 2000, "alert:leak"))
    sim.run(until=2500)
    assert [label for _, label in late(sim, 1000)] == ["SONG", "alert:leak", "SONG"]


def test_skipping_music_in_quiet_time(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), music(), schedule=quiet("10:05", "12:00"))
    sim.plan(m=between(1000, 3000, "SONG"))
    sim.at(1500, sim.scheduler.skip)
    sim.run(until=2500)
    assert [label for _, label in late(sim, 1000)] == ["SONG", "A"]
    assert {p.id: p.status for p in sim.scheduler.summary.plugins}["m"] == "dismissed"


def test_show_now_over_music_in_quiet_time(tmp_path):
    blocks = (rotation("a"), rotation("b"), music())
    sim = sim_with(tmp_path, *blocks, schedule=quiet("10:05", "12:00"))
    sim.plan(m=between(1000, 3000, "SONG"))
    sim.at(1500, sim.scheduler.show_now, "b")
    sim.run(until=2500)
    assert [label for _, label in late(sim, 1000)] == ["SONG", "B", "SONG"]


def test_music_goes_on_when_quiet_time_ends(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), music(), schedule=quiet("10:05", "10:30"))
    sim.plan(m=between(1000, 2500, "SONG"))
    sim.run(until=3000)
    assert [label for _, label in late(sim, 1000)] == ["SONG", "A"]
    assert late(sim, 1000)[-1][0] >= 2500


def test_a_failed_write_of_a_song_in_quiet_time_is_tried_again(tmp_path):
    sim = sim_with(tmp_path, rotation("a"), music(), schedule=quiet("10:05", "12:00"))
    sim.plan(m=between(1000, 3000, "SONG"))
    sim.at(900, setattr, sim.screen, "fail", True)
    sim.at(1100, setattr, sim.screen, "fail", False)
    sim.run(until=2500)
    assert sim.scheduler.summary.on_screen == "m"


def test_only_the_music_player_with_it_on_is_shown_in_quiet_time(tmp_path):
    blocks = (rotation("a"), music("m"), music("n", on=False))
    sim = sim_with(tmp_path, *blocks, schedule=quiet("10:05", "12:00"))
    sim.plan(m=between(1000, 2000, "ONE"), n=between(1000, 3000, "OTHER"))
    sim.run(until=2500)
    assert [label for _, label in late(sim, 1000)] == ["ONE", "A"]


@pytest.mark.parametrize(("first", "then"), [(None, False), (False, None)])
def test_a_reload_switches_it_in_quiet_time(tmp_path, first, then):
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
        (interrupt("m") + "\nshow_in_quiet_time = false", "debugging doesn't offer it"),
        (music(level="rotation"), None),  # only the default: nothing to say
        (music(), None),
        (music(on=False), None),  # also without a schedule
    ],
)
def test_the_config_check_says_when_it_has_no_effect(block, why):
    loaded = make_config(block)
    found = [p for p in loaded.problems if "show_in_quiet_time" in p.message]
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
