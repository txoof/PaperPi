"""The scheduler (paperpi.scheduler), run with a fake clock.

The fake clock is also the executor: an update takes 1 second of fake time (or what a test
sets), and the scheduler's waits jump straight to the next event. Hours of switching are
checked in a fraction of a second, and every run gives the same result.

Each fake plugin follows a plan: the outcome of each update, by the fake time it finishes.
An outcome is a label, which becomes an image in a shade of gray of its own, or "nothing" or
"fail". The fake screen turns each image it is sent back into its label.
"""

import heapq
import itertools
import math
from datetime import datetime, timedelta

import pytest
from PIL import Image

from paperpi import config, limits
from paperpi.plugin import State
from paperpi.runner import PluginFailed, UpdateResult
from paperpi.scheduler import Scheduler

SIZE = (40, 30)


class FakeTime:
    """A fake clock, which is also the executor that runs the updates."""

    def __init__(self, start=datetime(2026, 10, 5, 10, 0, 0)):
        self.t = 0.0
        self.start = start
        self.jobs = []
        self.order = itertools.count()
        self.duration = lambda context: 1.0
        """Seconds of fake time an update takes."""

    def monotonic(self):
        return self.t

    def now(self):
        return self.start + timedelta(seconds=self.t)

    def submit(self, fn, *args):
        self.at(self.t + self.duration(args[-1]), fn, *args)

    def at(self, when, fn, *args):
        heapq.heappush(self.jobs, (when, next(self.order), fn, args))

    def _run_next(self):
        when, _, fn, args = heapq.heappop(self.jobs)
        self.t = max(self.t, when)
        fn(*args)

    def shutdown(self, **options):
        pass

    def wait(self, events, timeout):
        deadline = math.inf if timeout is None else self.t + timeout
        while events.empty() and self.jobs and self.jobs[0][0] <= deadline:
            self._run_next()
        while self.jobs and self.jobs[0][0] <= self.t:
            self._run_next()  # everything that finishes at the same moment
        if not events.empty():
            return events.get_nowait()
        assert deadline != math.inf, "the scheduler would wait forever"
        self.t = deadline
        return None


class Labels:
    """Gives each label its own shade of gray, and back."""

    def __init__(self):
        self.shades = {}

    def image(self, label, size=SIZE):
        shade = self.shades.setdefault(label, len(self.shades) + 1)
        return Image.new("L", size, shade)

    def label(self, image):
        """A picture with the strip of quiet hours gets "*" (at the bottom), "^" (at the top)
        or "<" (at the left, on a turned screen). The strip is black; no label is."""
        top, bottom = image.getpixel((0, 0)), image.getpixel((0, image.height - 1))
        shade, mark = (bottom, "^") if top == 0 else (top, "*" if bottom == 0 else "")
        if shade == 0:
            shade, mark = image.getpixel((image.width - 1, 0)), "<"
        return next(label for label, s in self.shades.items() if s == shade) + mark


class FakeUpdates:
    """Stands in for running a plugin process. Records when each update finished."""

    def __init__(self, clock, labels):
        self.clock = clock
        self.labels = labels
        self.plans = {}
        self.calls = []
        self.contexts = []
        self.default_fails = False

    def __call__(self, plugin_type, context, time_limit):
        name = context.storage.name
        self.calls.append((self.clock.t, name))
        self.contexts.append(context)
        if context.status is not None:
            if self.default_fails:
                raise PluginFailed(plugin_type, "fake failure of default")
            outcome = f"default {context.status.failing}/{context.status.total}"
        else:
            plan = self.plans.get(name, name.upper())
            outcome = plan(self.clock.t) if callable(plan) else plan
        if outcome == "fail":
            raise PluginFailed(plugin_type, "fake failure")
        if outcome == "nothing":
            return UpdateResult(State.NOTHING, None, 1.0)
        image = self.labels.image(outcome, (context.width, context.height))
        if outcome.startswith("alert:"):  # the plugin reports the state "alert"
            return UpdateResult(State.ALERT, image, 1.0)
        return UpdateResult(State.READY, image, 1.0)

    def times(self, name):
        return [t for t, n in self.calls if n == name]


class FakeScreen:
    """Records each write (fake time it started, label), whether it was fast, the clears and
    the config changes. ``fail`` is raised by each write (and by the check at start)."""

    def __init__(self, clock, labels):
        self.clock = clock
        self.labels = labels
        self.write_seconds = 0.0
        self.fail: Exception | bool = False
        self.writes = []
        self.sizes = []
        self.fast = []
        self.clears = []
        self.changes = []
        self.tries = []
        """``fast`` of every write, also the failed ones."""
        self.checks = 0
        self.fail_after_clear = False
        """The write after the next clear fails (once); the clear itself works."""
        self._fail_next = False

    def started(self, image):
        assert len(self.writes) < 5000, "the scheduler writes without waiting"
        self.sizes.append(image.size)
        self.writes.append((self.clock.t, self.labels.label(image)))

    def _failing(self):
        if self.fail:
            raise self.fail if isinstance(self.fail, Exception) else OSError("not answering")

    def check(self):
        self.checks += 1
        self._failing()

    def change(self, make_driver):
        self.changes.append(make_driver)

    def retry_now(self, *, fresh):
        self.changes.append(("retry", fresh))

    def clear(self):
        self._failing()
        self.clears.append(self.clock.t)
        self._fail_next = self.fail_after_clear

    def write(self, image, *, fast=False):
        self.tries.append(fast)
        self._failing()
        if self._fail_next:
            self._fail_next = self.fail_after_clear = False
            raise OSError("write after the clear failed")
        self.fast.append(fast)


class FakeWriter:
    """Runs each screen write; it ends ``screen.write_seconds`` of fake time later. The check
    at start takes no time."""

    def __init__(self, clock, screen):
        self.clock = clock
        self.screen = screen

    def submit(self, fn, *args):
        if args and isinstance(args[0], Image.Image):
            self.screen.started(args[0])
            self.clock.at(self.clock.t + self.screen.write_seconds, fn, *args)
        else:
            self.clock.at(self.clock.t, fn, *args)

    def shutdown(self, **options):
        pass


class FakeHealth:
    """Records each "still running" report: (fake time, seconds since the last write)."""

    def __init__(self, clock):
        self.clock = clock
        self.reports = []
        self.states = []

    def __call__(self, since_screen, screen_state):
        self.reports.append((self.clock.t, since_screen))
        self.states.append(screen_state)


def make_config(*blocks, display=""):
    text = f'config_version = 1\n[display]\ntype = "virtual"\nwidth = {SIZE[0]}\n'
    text += f"height = {SIZE[1]}\n{display}\n"
    if "splash_time" not in display:
        text = text.replace("[display]\n", "[display]\nsplash_time = 0\n")  # tests below
    for block in blocks:
        plugin_type = "" if "type =" in block else 'type = "debugging"\n'
        text += f"[[plugin]]\n{plugin_type}{block}\n"
    loaded = config.parse(text)
    assert not loaded.errors, loaded.problems
    return loaded


def rotation(name, display_time=100, refresh=30):
    return f'id = "{name}"\nlevel = "rotation"\ndisplay_time = {display_time}\n' + (
        f"refresh = {refresh}"
    )


def interrupt(name, refresh=5):
    return f'id = "{name}"\nlevel = "interrupt"\nrefresh = {refresh}\ndisplay_time = 100'


def alert(name, refresh=10, **extra):
    """An alert plugin block; ``extra`` are more settings, e.g. ``alert_reminder=300``."""
    lines = "".join(f"\n{key} = {value}" for key, value in extra.items())
    return f'id = "{name}"\nlevel = "alert"\nrefresh = {refresh}{lines}'


def between(start, end, inside, outside="nothing"):
    """A plan: ``inside`` from fake time ``start`` up to ``end``, else ``outside``."""
    return lambda t: inside if start <= t < end else outside


class Sim:
    def __init__(self, tmp_path, *blocks, display="", health=False, low_disk=None, reloaded=None):
        self.clock = FakeTime()
        self.labels = Labels()
        self.updates = FakeUpdates(self.clock, self.labels)
        self.screen = FakeScreen(self.clock, self.labels)
        self.next_config = None
        self.health = FakeHealth(self.clock) if health else None
        self.scheduler = Scheduler(
            make_config(*blocks, display=display),
            self.screen,
            state_dir=tmp_path,
            reload=self.load,
            clock=self.clock,
            executor=self.clock,
            writer=FakeWriter(self.clock, self.screen),
            update=self.updates,
            health=self.health,
            reloaded=reloaded,
            low_disk=low_disk,
        )

    def load(self):
        if isinstance(self.next_config, Exception):
            raise self.next_config
        return self.next_config

    def plan(self, **plans):
        self.updates.plans.update(plans)

    def at(self, when, fn, *args):
        self.clock.at(when, fn, *args)

    def run(self, until):
        self.clock.at(until, self.scheduler.stop)
        self.scheduler.run()

    @property
    def writes(self):
        return self.screen.writes

    @property
    def shown(self):
        """The labels written, in order."""
        return [label for _, label in self.writes]


# Rotation


def test_rotation_plugins_take_turns(tmp_path):
    sim = Sim(tmp_path, rotation("a"), rotation("b"), rotation("c"))
    sim.run(until=450)
    assert sim.writes == [(1, "A"), (101, "B"), (201, "C"), (301, "A"), (401, "B")]


def test_each_plugin_has_its_own_display_time(tmp_path):
    sim = Sim(tmp_path, rotation("a", display_time=50), rotation("b", display_time=200))
    sim.run(until=400)
    assert sim.writes == [(1, "A"), (51, "B"), (251, "A"), (301, "B")]


def test_plugins_update_all_the_time_also_when_not_on_screen(tmp_path):
    sim = Sim(tmp_path, rotation("a", display_time=1000, refresh=60), rotation("b", refresh=60))
    sim.run(until=200)
    # An update takes 1 s, the next one starts 60 s after it finished.
    assert sim.updates.times("b") == [1, 62, 123, 184]
    assert sim.shown == ["A"]


def test_unchanged_image_is_not_written_again(tmp_path):
    sim = Sim(tmp_path, rotation("a", refresh=30))
    sim.run(until=1000)
    assert len(sim.updates.times("a")) > 30
    assert sim.writes == [(1, "A")]


def test_changed_image_of_the_plugin_on_screen_is_written(tmp_path):
    sim = Sim(tmp_path, rotation("a", refresh=30))
    sim.plan(a=lambda t: "A1" if t < 50 else "A2")
    sim.run(until=200)
    assert sim.writes == [(1, "A1"), (63, "A2")]


def test_rotation_plugin_with_nothing_is_skipped_without_failing(tmp_path):
    sim = Sim(tmp_path, rotation("a"), rotation("b"), rotation("c"))
    sim.plan(b="nothing")
    sim.run(until=400)
    assert sim.shown == ["A", "C", "A", "C"]
    assert sim.updates.times("default") == []


def test_plugin_on_screen_that_has_nothing_now_is_replaced(tmp_path):
    sim = Sim(tmp_path, rotation("a", display_time=1000), rotation("b"))
    sim.plan(a=between(0, 50, "A"))
    sim.run(until=200)
    assert sim.writes == [(1, "A"), (63, "B")]


def test_one_plugin_gets_turn_after_turn(tmp_path):
    sim = Sim(tmp_path, rotation("a"))
    sim.run(until=1000)
    assert sim.writes == [(1, "A")]


def test_refresh_near_the_end_of_a_turn_is_not_written(tmp_path):
    # Screen writes take 20 s. A's turn starts once its first image is on screen (t=21)
    # and ends at 121. A's updates finish every 26 s, each with a new image.
    sim = Sim(tmp_path, rotation("a", refresh=25), rotation("b", refresh=1000))
    sim.screen.write_seconds = 20
    sim.plan(a=lambda t: f"A{t:g}")
    sim.run(until=130)
    assert sim.updates.times("a") == [1, 27, 53, 79, 105]
    # A105 is not written: only 16 s of A's turn are left, less than a screen write.
    assert sim.writes == [(1, "A1"), (27, "A27"), (53, "A53"), (79, "A79"), (121, "B")]


def test_refresh_near_the_end_is_written_when_no_other_plugin_is_waiting(tmp_path):
    sim = Sim(tmp_path, rotation("a", refresh=25))
    sim.screen.write_seconds = 20
    sim.plan(a=lambda t: f"A{t:g}")
    sim.run(until=130)
    assert (105, "A105") in sim.writes


@pytest.mark.parametrize(("display_time", "written"), [(100, False), (100.5, True)])
def test_refresh_at_the_exact_edge_of_the_end_of_a_turn(tmp_path, display_time, written):
    # Updates take no time and screen writes 20 s. A's updates finish at 0, 25, 50, 75 and
    # 100. Its turn starts once the first image is on screen (t=20) and ends at 120 or
    # 120.5. At 100, 20 s are left: exactly a screen write, so A100 is not written. Half a
    # second more, and it is.
    sim = Sim(tmp_path, rotation("a", display_time, refresh=25), rotation("b", refresh=1000))
    sim.clock.duration = lambda context: 0.0
    sim.screen.write_seconds = 20
    sim.plan(a=lambda t: f"A{t:g}")
    sim.run(until=110)
    assert ((100, "A100") in sim.writes) is written


# Interrupts and alerts


def test_interrupt_takes_over_at_once_and_rotation_goes_on_with_the_next(tmp_path):
    sim = Sim(tmp_path, rotation("a"), rotation("b"), rotation("c"), interrupt("m"))
    sim.plan(m=between(150, 250, "M"))
    sim.run(until=400)
    # M is checked every 6 s (5 s refresh + 1 s update): it finds the song at 150..156.
    assert sim.shown == ["A", "B", "M", "C", "A"]
    m_start = sim.writes[2][0]
    assert 150 <= m_start <= 157
    c_start = sim.writes[3][0]
    assert 250 <= c_start <= 257


@pytest.mark.parametrize("level", ["", 'level = "rotation"\n'])
def test_music_plugin_interrupts_unless_its_block_says_rotation(tmp_path, level):
    # lms_client suggests level "interrupt" (the updates here are pretend ones).
    music = f'id = "m"\ntype = "lms_client"\n{level}server = "lms:9000"\nplayer = "Kitchen"\n'
    sim = Sim(tmp_path, rotation("a"), rotation("b"), music + "refresh = 5\ndisplay_time = 100")
    sim.plan(m=between(150, 250, "M"))
    sim.run(until=400)
    assert sim.shown == ["A", "B", "M", "A", "B"]
    m_start = sim.writes[2][0]
    # An interrupt takes over as soon as it finds the song; in the rotation it waits for its turn.
    assert 200 <= m_start <= 201 if level else 150 <= m_start <= 157


def test_several_interrupts_take_turns(tmp_path):
    sim = Sim(tmp_path, rotation("a"), interrupt("m"), interrupt("n"))
    sim.plan(m="M", n="N")
    sim.run(until=350)
    assert sim.shown == ["M", "N", "M", "N"]


def test_alert_is_not_interrupted(tmp_path):
    sim = Sim(tmp_path, rotation("a"), interrupt("m"), alert("x"))
    sim.plan(x=between(50, 10_000, "X"), m=between(100, 10_000, "M"))
    sim.run(until=500)
    assert sim.shown == ["A", "X"]


def test_dismissed_alert_comes_back_as_a_reminder(tmp_path):
    sim = Sim(tmp_path, rotation("a", display_time=10_000), alert("x", alert_reminder=300))
    sim.plan(x=between(50, 10_000, "X"))
    sim.at(100, sim.scheduler.dismiss, "x")
    sim.run(until=1000)
    # X is checked every 11 s (10 s refresh + 1 s update): it finds the alert at 56.
    assert sim.writes == [(1, "A"), (56, "X"), (100, "A"), (400, "X")]


def test_alert_held_too_long_is_dismissed_until_a_new_alert(tmp_path):
    sim = Sim(tmp_path, rotation("a", display_time=10_000), alert("x", alert_max_time=1000))
    # Alert from 50 to 2000, nothing until 2500, then a new alert.
    sim.plan(x=lambda t: "X" if 50 <= t < 2000 or t >= 2500 else "nothing")
    sim.run(until=3000)
    assert sim.shown == ["A", "X", "A", "X"]
    assert sim.writes[2][0] == pytest.approx(56 + 1000)
    assert 2500 <= sim.writes[3][0] <= 2511


def test_several_alerts_take_turns(tmp_path):
    sim = Sim(tmp_path, rotation("a"), alert("x", display_time=50), alert("y", display_time=50))
    sim.plan(x="X", y="Y")
    sim.run(until=250)
    assert sim.writes == [(1, "X"), (51, "Y"), (101, "X"), (151, "Y"), (201, "X")]


def test_new_alert_after_a_dismissed_one_ended_is_shown_at_once(tmp_path):
    sim = Sim(tmp_path, rotation("a", display_time=10_000), alert("x", alert_reminder=3000))
    sim.plan(x=lambda t: "X" if 50 <= t < 150 or t >= 200 else "nothing")
    sim.at(100, sim.scheduler.dismiss, "x")
    sim.run(until=300)
    assert sim.writes == [(1, "A"), (56, "X"), (100, "A"), (210, "X")]


def test_alert_safety_limit_wakes_the_scheduler_at_the_exact_time(tmp_path):
    sim = Sim(tmp_path, rotation("a", display_time=10_000), alert("x", alert_max_time=1003))
    sim.plan(x=between(50, 10_000, "X"))
    sim.run(until=1100)
    assert sim.writes == [(1, "A"), (56, "X"), (56 + 1003, "A")]


def test_alert_that_fails_while_on_screen_gives_the_screen_back(tmp_path):
    sim = Sim(tmp_path, rotation("a"), alert("x"))
    sim.plan(x=lambda t: "X" if 50 <= t < 100 else ("fail" if t >= 100 else "nothing"))
    sim.run(until=150)
    assert sim.writes == [(1, "A"), (56, "X"), (100, "A")]


def test_rotation_plugin_that_reports_alert_is_shown_in_its_turn(tmp_path):
    sim = Sim(tmp_path, rotation("a"), rotation("b"))
    sim.plan(b="alert:B")
    sim.run(until=250)
    assert sim.writes == [(1, "A"), (101, "alert:B"), (201, "A")]


def test_alert_ends_when_the_plugin_has_nothing(tmp_path):
    sim = Sim(tmp_path, rotation("a"), rotation("b"), alert("x"))
    sim.plan(x=between(150, 180, "X"))
    sim.run(until=300)
    assert sim.shown == ["A", "B", "X", "A", "B"]


# Failures


def test_failing_plugin_is_skipped_and_left_out_after_three_failures(tmp_path):
    sim = Sim(tmp_path, rotation("a", refresh=60), rotation("b", refresh=60))
    sim.plan(a="fail")
    sim.run(until=2000)
    left_out = limits.LEFT_OUT
    # Fails at 1, 62 and 123; then left out until 123 + 30 minutes.
    assert sim.updates.times("a") == [1, 62, 123, 123 + left_out + 1]
    assert set(sim.shown) == {"B"}


def test_one_good_update_resets_the_failure_count(tmp_path):
    sim = Sim(tmp_path, rotation("a", refresh=60), rotation("b", refresh=60))
    outcomes = iter(["fail", "fail", "A", "fail", "fail", "A"])
    sim.plan(a=lambda t: next(outcomes, "A"))
    sim.run(until=600)
    assert sim.updates.times("a") == [1, 62, 123, 184, 245, 306, 367, 428, 489, 550]


def test_failure_of_the_plugin_on_screen_moves_on(tmp_path):
    sim = Sim(tmp_path, rotation("a", display_time=1000), rotation("b"))
    sim.plan(a=lambda t: "A" if t < 30 else "fail")
    sim.run(until=100)
    assert sim.writes == [(1, "A"), (32, "B")]


def test_default_is_shown_when_every_plugin_fails(tmp_path):
    sim = Sim(tmp_path, rotation("a"), rotation("b"), interrupt("m"))
    sim.plan(a="fail", b="fail", m="nothing")
    sim.run(until=100)
    assert sim.shown == ["default 2/3"]


def test_default_is_updated_when_the_count_changes_and_left_when_one_works(tmp_path):
    sim = Sim(tmp_path, rotation("a", refresh=60), rotation("b", refresh=60))
    sim.plan(a="fail", b=lambda t: "fail" if t < 100 else "B")
    sim.run(until=200)
    assert sim.shown == ["default 2/2", "B"]


def test_default_is_only_updated_when_the_count_changes(tmp_path):
    sim = Sim(tmp_path, rotation("a", refresh=60), rotation("b", refresh=60))
    sim.plan(a="fail", b=lambda t: "fail" if t < 100 else "nothing")
    sim.run(until=1000)
    # 2 of 2 failing, then 1 of 2 once b works (but has nothing to show).
    assert sim.shown == ["default 2/2", "default 1/2"]
    assert len(sim.updates.times("built-in-default")) == 2


def test_default_block_in_the_config_is_used_and_not_rotated(tmp_path):
    sim = Sim(tmp_path, rotation("a"), 'id = "fallback"\ntype = "default"')
    sim.plan(a=lambda t: "A" if t < 50 else "fail")
    sim.run(until=200)
    assert sim.shown == ["A", "default 1/1"]
    assert sim.updates.times("fallback") == [64]
    assert sim.updates.times("built-in-default") == []


def test_screen_keeps_its_picture_when_default_fails(tmp_path, caplog):
    sim = Sim(tmp_path, rotation("a"))
    sim.plan(a=lambda t: "A" if t < 50 else "fail")
    sim.updates.default_fails = True
    sim.run(until=200)
    assert sim.shown == ["A"]
    assert "the default plugin failed" in caplog.text


def test_default_says_when_no_plugin_is_ready_and_the_splash_fails(tmp_path):
    sim = Sim(tmp_path, rotation("a") + "\nenabled = false")
    sim.plan(**{"built-in-splash": "fail"})
    sim.run(until=7300)
    assert sim.shown == ["default 0/0"]
    assert sim.updates.times("built-in-splash") == [1, 3602, 7203]  # once an hour


def test_plugin_without_its_required_settings_is_not_updated(tmp_path):
    weather = rotation("w") + '\ntype = "met_no"\nlat = 1\nlon = 2'
    sim = Sim(tmp_path, rotation("a"), weather)
    sim.plan(a="A", w="W")
    sim.run(until=100)
    assert sim.updates.times("w") == []
    assert sim.shown == ["A"]
    # Filling in the email address (a reload) starts it.
    sim.next_config = make_config(rotation("a"), weather + '\nemail = "me@example.com"')
    sim.at(100, sim.scheduler.reload)
    sim.run(until=150)
    assert sim.updates.times("w")[0] == 101


def test_reload_without_a_required_setting_takes_the_plugin_off_screen(tmp_path):
    weather = rotation("w") + '\ntype = "met_no"\nlat = 1\nlon = 2'
    sim = Sim(tmp_path, rotation("a"), weather + '\nemail = "me@example.com"')
    sim.plan(a="A", w="W")
    sim.run(until=150)  # w is on screen since 101
    sim.next_config = make_config(rotation("a"), weather)
    sim.scheduler.reload()
    sim.run(until=300)
    assert sim.writes[:3] == [(1, "A"), (101, "W"), (150, "A")]
    assert [t for t in sim.updates.times("w") if t >= 150] == []


def test_a_plugin_waiting_for_its_settings_keeps_the_splash_screen_on(tmp_path):
    # Switched on, but not ready to show: like no plugin at all, the splash screen (with the
    # web address to fill in the settings) stays; if it fails, the default plugin says so.
    waiting = rotation("w") + '\ntype = "met_no"\nlat = 1\nlon = 2'
    sim = Sim(tmp_path, waiting)
    sim.run(until=100)
    assert sim.shown == ["BUILT-IN-SPLASH"]
    sim = Sim(tmp_path, waiting)
    sim.plan(**{"built-in-splash": "fail"})
    sim.run(until=100)
    assert sim.shown == ["default 0/0"]  # "No plugins are ready to show."


def clock_labels(t):
    """A plan for the fallback clock: a new picture every minute."""
    return f"clock {int(t // 60)}"


def test_fallback_clock_when_nothing_has_anything_to_show(tmp_path):
    sim = Sim(tmp_path, interrupt("m"))
    sim.plan(m="nothing", **{"built-in-clock": clock_labels})
    sim.run(until=200)
    # Started once m has reported (t=1); then 1 s after each minute (10:01:01, 10:02:01).
    assert sim.writes == [(2, "clock 0"), (62, "clock 1"), (122, "clock 2"), (182, "clock 3")]


def test_fallback_clock_after_an_alert_ends(tmp_path):
    sim = Sim(tmp_path, interrupt("m"), alert("x"))
    sim.plan(m="nothing", x=between(50, 100, "X"), **{"built-in-clock": clock_labels})
    sim.run(until=150)
    # The clock's picture from t=2 is out of date by then: it waits for a new one.
    assert sim.writes == [(2, "clock 0"), (56, "X"), (101, "clock 1"), (122, "clock 2")]


def test_fallback_clock_waits_until_every_plugin_has_reported(tmp_path):
    sim = Sim(tmp_path, interrupt("m"), rotation("slow"))
    sim.clock.duration = lambda context: 10.0 if context.storage.name == "slow" else 1.0
    sim.plan(m="nothing")
    sim.run(until=50)
    assert sim.writes == [(10, "SLOW")]


def test_screen_keeps_its_picture_when_the_fallback_clock_is_off(tmp_path):
    sim = Sim(tmp_path, interrupt("m"), alert("x"), display="fallback_clock = false")
    sim.plan(m="nothing", x=between(50, 100, "X"))
    sim.run(until=1000)
    assert sim.writes == [(56, "X")]


def test_rotation_goes_on_with_the_next_plugin_after_the_fallback_clock(tmp_path):
    sim = Sim(tmp_path, rotation("a"), rotation("b"), rotation("c"))
    gap = between(50, 200, "nothing", outside="")  # nothing to show from 50 to 200
    sim.plan(a=lambda t: gap(t) or "A", b=lambda t: gap(t) or "B", c=lambda t: gap(t) or "C")
    sim.plan(**{"built-in-clock": clock_labels})
    sim.run(until=300)
    # a was shown last, so b is next, not the first plugin again.
    assert sim.shown == ["A", "clock 1", "clock 2", "clock 3", "B"]


def test_failed_screen_write_is_tried_again_at_the_next_update_and_logged_once(tmp_path, caplog):
    sim = Sim(tmp_path, rotation("a", refresh=30))
    sim.plan(a=lambda t: "A1" if t < 50 else "A2")
    sim.screen.fail = True
    sim.run(until=100)
    # Tried at every update of the plugin on screen, not again and again in between.
    assert sim.writes == [(1, "A1"), (32, "A1"), (63, "A2"), (94, "A2")]
    # Logged once: by the check at start, which failed too.
    assert caplog.text.count("the screen does not answer at start: not answering") == 1
    assert caplog.text.count("screen write failed") == 0
    sim.screen.fail = False
    sim.run(until=130)
    assert sim.writes[-1] == (125, "A2")
    assert "screen writes work again, after 5 failed" in caplog.text


def test_updates_go_on_during_a_slow_screen_write(tmp_path):
    sim = Sim(tmp_path, rotation("a", refresh=30))
    # Each write takes 40 s; a's updates still finish every 31 s.
    sim.screen.write_seconds = 40
    sim.plan(a=lambda t: f"A{t:g}")
    sim.run(until=130)
    assert sim.updates.times("a") == [1, 32, 63, 94, 125]
    # The next write starts when the one before has finished, with the newest image.
    assert sim.writes == [(1, "A1"), (41, "A32"), (81, "A63"), (121, "A94")]


def test_paused_screen_is_tried_again_at_the_end_of_the_pause(tmp_path):
    from paperpi.screen import ScreenResting

    sim = Sim(tmp_path, rotation("a", refresh=1000), health=True)
    sim.at(0.5, setattr, sim.screen, "fail", ScreenResting("paused", wait=50))  # after the check
    sim.at(30, setattr, sim.screen, "fail", False)
    sim.run(until=100)
    # Tried at the end of the pause, although a has no new update.
    assert sim.writes == [(1, "A"), (51, "A")]
    assert sim.health.states == [None, "paused", "ok", "ok"]


@pytest.mark.parametrize("paused, write_seconds", [(False, 0), (False, 30), (True, 0)])
def test_failing_screen_does_not_make_the_loop_spin(tmp_path, paused, write_seconds):
    from paperpi.screen import ScreenResting

    sim = Sim(tmp_path, *(rotation(n, display_time=50, refresh=1000) for n in "abc"))
    sim.screen.write_seconds = write_seconds
    error = ScreenResting("paused", wait=600) if paused else OSError("not answering")
    sim.at(150, setattr, sim.screen, "fail", error)
    sim.run(until=400)
    # One try per turn at most (every 50 s), not thousands without the clock moving.
    assert len(sim.writes) <= 400 / 50 + 1


def test_scheduler_and_the_real_screen_watchdog_agree(tmp_path):
    from paperpi.screen import Screen

    from .test_screen import FakeHelper

    sim = Sim(tmp_path, rotation("a", refresh=10), health=True)
    helper = FakeHelper()
    helper.fail = True
    sim.scheduler.screen = Screen(None, helper=helper, clock=sim.clock.monotonic)
    sim.run(until=125)  # 10 failed writes (one per update, every 11 s): the pause starts
    assert sim.health.states[-1] == "paused"
    starts = helper.starts
    helper.fail = False
    sim.run(until=125 + 600 + 40)
    assert helper.starts == starts + 1  # one new helper at the end of the pause
    assert sim.health.states[-1] == "ok"


def test_stuck_screen_ends_the_run(tmp_path):
    from paperpi.screen import ScreenStuck

    sim = Sim(tmp_path, rotation("a"))
    sim.screen.fail = ScreenStuck("stuck")
    with pytest.raises(ScreenStuck):
        sim.run(until=100)


# Splash screen at start

SPLASH = "built-in-splash"


def test_splash_is_shown_first_for_a_minute_while_the_plugins_update(tmp_path):
    sim = Sim(tmp_path, rotation("a"), rotation("b"), display="splash_time = 60")
    sim.run(until=200)
    assert sim.writes == [(1, "BUILT-IN-SPLASH"), (61, "A"), (161, "B")]
    assert sim.updates.times("a")[:2] == [1, 32]  # not kept waiting by the splash
    assert sim.updates.calls[0][1] == SPLASH  # started first, so it gets a worker first
    assert sim.updates.times(SPLASH) == [1]  # shown once, not updated again


def test_splash_time_sets_how_long(tmp_path):
    sim = Sim(tmp_path, rotation("a"), display="splash_time = 20")
    sim.run(until=50)
    assert sim.writes == [(1, "BUILT-IN-SPLASH"), (21, "A")]


def test_no_splash_with_splash_time_0(tmp_path):
    sim = Sim(tmp_path, rotation("a"), display="splash_time = 0")
    sim.run(until=50)
    assert sim.writes == [(1, "A")]
    assert sim.updates.times(SPLASH) == []


def test_failing_splash_starts_the_plugins_at_once(tmp_path, caplog):
    sim = Sim(tmp_path, rotation("a"), display="splash_time = 60")
    sim.plan(**{SPLASH: "fail"})
    sim.run(until=4000)
    assert set(sim.shown) == {"A"}  # never comes back in the rotation
    assert sim.updates.times(SPLASH) == [1]  # and is not tried again
    assert "the splash screen failed" in caplog.text


def test_alert_waits_until_the_splash_has_been_shown(tmp_path):
    sim = Sim(tmp_path, rotation("a"), alert("x"), display="splash_time = 60")
    sim.plan(x=between(10, 500, "X"))
    sim.run(until=100)
    assert sim.writes == [(1, "BUILT-IN-SPLASH"), (61, "X")]


def test_reload_does_not_show_the_splash_again(tmp_path):
    sim = Sim(tmp_path, rotation("a", display_time=1000), display="splash_time = 60")
    sim.next_config = make_config(rotation("a", display_time=1000), display="splash_time = 60")
    sim.at(100, sim.scheduler.reload)
    sim.run(until=200)
    assert sim.writes == [(1, "BUILT-IN-SPLASH"), (61, "A")]


def test_splash_keeps_the_web_port_until_the_next_start(tmp_path):
    def ports():
        return [c.settings.port for c in sim.updates.contexts if c.storage.name == SPLASH]

    sim = Sim(tmp_path, display="splash_time = 60\n[web]\nport = 9000")  # no plugins
    sim.run(until=10)
    assert ports() == [9000]
    sim.next_config = make_config(display="splash_time = 60\n[web]\nport = 9100")
    sim.at(20, sim.scheduler.reload)
    sim.run(until=40)
    # The web interface keeps its port until the next start, so the splash does too.
    sim.plan(**{SPLASH: lambda t: f"splash {int(t)}"})
    sim.next_config = make_config(display="splash_time = 60\nrotation = 90\n[web]\nport = 9100")
    sim.at(50, sim.scheduler.reload)
    sim.run(until=70)
    assert ports() == [9000, 9000]  # drawn again (turned), still with the old port


def test_reload_changing_splash_time_during_the_splash_applies(tmp_path):
    sim = Sim(tmp_path, rotation("a", refresh=5000), display="splash_time = 60")
    sim.next_config = make_config(rotation("a", refresh=5000), display="splash_time = 300")
    sim.at(10, sim.scheduler.reload)
    sim.run(until=400)
    assert sim.writes == [(1, "BUILT-IN-SPLASH"), (301, "A")]


def test_reload_that_redraws_during_the_splash_keeps_its_end(tmp_path):
    sim = Sim(tmp_path, rotation("a", display_time=1000), display="splash_time = 60")
    turned = make_config(
        rotation("a", display_time=1000), display="splash_time = 60\nrotation = 90"
    )
    sim.next_config = turned
    sim.at(30, sim.scheduler.reload)
    sim.run(until=200)
    assert [t for t, label in sim.writes if label == "A"] == [61]


def test_splash_that_comes_back_shows_a_new_picture_only(tmp_path):
    sim = Sim(tmp_path, rotation("a"), display="splash_time = 60")
    sim.plan(**{SPLASH: lambda t: f"splash {int(t)}"})
    sim.next_config = make_config(rotation("a") + "\nenabled = false", display="splash_time = 60")
    sim.at(20000, sim.scheduler.reload)
    sim.run(until=20100)
    assert sim.shown == ["splash 1", "A", "splash 20001"]


def test_first_start_shows_the_splash_until_a_plugin_is_switched_on(tmp_path):
    # Right after installing, the config has no plugins: the splash, with the web address
    # to set PaperPi up, stays on screen (also with splash_time = 0)...
    sim = Sim(tmp_path)
    sim.plan(**{SPLASH: lambda t: f"splash {int(t // 3600)}"})
    sim.run(until=7300)
    assert sim.shown == ["splash 0", "splash 1", "splash 2"]  # new picture every hour
    # ... until a plugin is ready to show.
    sim.next_config = make_config(rotation("a"))
    sim.at(7400, sim.scheduler.reload)
    sim.run(until=7500)
    assert sim.shown[-1] == "A"
    assert sim.writes[-1][0] == 7401


def test_splash_comes_back_when_every_plugin_is_switched_off(tmp_path):
    sim = Sim(tmp_path, rotation("a"))
    sim.next_config = make_config(rotation("a") + "\nenabled = false")
    sim.at(50, sim.scheduler.reload)
    sim.run(until=100)
    assert sim.shown == ["A", "BUILT-IN-SPLASH"]


# On the minute


def test_on_the_minute_plugin_updates_just_after_the_minute_changes(tmp_path):
    sim = Sim(tmp_path, 'id = "clock"\ntype = "basic_clock"\nlevel = "rotation"')
    sim.clock.start = datetime(2026, 10, 5, 10, 0, 20)
    sim.run(until=200)
    # Started at 10:00:20; then at 10:01:01, 10:02:01 and 10:03:01 (each takes 1 s).
    assert sim.updates.times("clock") == [1, 42, 102, 162]


# Config reload


def test_reload_keeps_unchanged_plugins_and_redraws_a_changed_one(tmp_path):
    sim = Sim(tmp_path, rotation("a", display_time=1000), rotation("b"))
    sim.run(until=50)
    changed = rotation("a", display_time=1000) + '\ntext = "new"'
    sim.next_config = make_config(changed, rotation("b"))
    sim.plan(a="A new")
    sim.scheduler.reload()
    sim.run(until=100)
    assert sim.writes == [(1, "A"), (51, "A new")]
    # b goes on with its own timer, as if nothing happened (a new b would update at 51).
    assert sim.updates.times("b") == [1, 32, 63, 94]


def test_reload_during_an_update_waits_for_it(tmp_path):
    sim = Sim(tmp_path, rotation("a", refresh=100))
    sim.clock.duration = lambda context: 10.0
    sim.at(5, sim.scheduler.reload)
    sim.next_config = make_config(rotation("a", refresh=100) + '\ntext = "new"')
    sim.run(until=30)
    # The new version starts when the old update has finished, never both at once.
    assert sim.updates.times("a") == [10, 20]


def test_refresh_also_waits_for_the_update_of_before_a_reload(tmp_path):
    sim = Sim(tmp_path, rotation("a", refresh=100))
    sim.clock.duration = lambda context: 10.0
    sim.run(until=111)  # a is on screen, and its second update started at 110
    sim.next_config = make_config(rotation("a", refresh=100) + '\ntext = "new"')
    sim.at(112, sim.scheduler.reload)
    sim.at(113, sim.scheduler.refresh)
    sim.run(until=140)
    assert sim.updates.times("a") == [10, 120, 130]


def test_reload_keeps_a_dismissed_alert_dismissed(tmp_path):
    sim = Sim(tmp_path, rotation("a", display_time=10_000), alert("x"))
    sim.plan(x=between(50, 10_000, "X"))
    sim.at(100, sim.scheduler.dismiss, "x")
    sim.run(until=150)
    sim.next_config = make_config(rotation("a", display_time=10_000), alert("x", refresh=20))
    sim.scheduler.reload()
    sim.run(until=1000)
    assert sim.shown == ["A", "X", "A"]


def test_reload_removing_the_plugin_on_screen_moves_on_to_the_next(tmp_path):
    sim = Sim(tmp_path, rotation("a"), rotation("b"), rotation("c"))
    sim.run(until=150)  # b is on screen since 101
    sim.next_config = make_config(rotation("a"), rotation("c"))
    sim.scheduler.reload()
    sim.run(until=200)
    assert sim.writes == [(1, "A"), (101, "B"), (150, "C")]


def test_reload_adds_a_new_plugin(tmp_path):
    sim = Sim(tmp_path, rotation("a"))
    sim.run(until=50)
    sim.next_config = make_config(rotation("a"), rotation("b"))
    sim.scheduler.reload()
    sim.run(until=200)
    assert sim.shown == ["A", "B"]


@pytest.mark.parametrize("broken", ["error", "last good copy"])
def test_broken_config_on_reload_keeps_the_old_settings(tmp_path, broken):
    sim = Sim(tmp_path, rotation("a"), rotation("b"))
    sim.run(until=50)
    problem = config.Problem("error", "not valid TOML", "paperpi.toml", line=3)
    if broken == "error":
        sim.next_config = config.ConfigError([problem, config.Problem("warning", "just a hint")])
    else:
        # What config.load gives for a broken file when a last good copy exists.
        sim.next_config = make_config(rotation("z"))
        sim.next_config.from_last_good = True
        sim.next_config.problems = [problem, config.Problem("warning", "running on the copy")]
    sim.scheduler.reload()
    sim.run(until=250)
    assert sim.shown == ["A", "B", "A"]
    assert sim.scheduler.summary.config_errors == ("paperpi.toml line 3: not valid TOML",)


def test_each_reload_result_is_passed_on_and_reported_at_once(tmp_path):
    results = []
    sim = Sim(tmp_path, rotation("a"), health=True, reloaded=results.append)
    sim.next_config = config.ConfigError([config.Problem("error", "not valid TOML", line=3)])
    sim.at(40, sim.scheduler.reload)
    sim.run(until=45)
    sim.next_config = make_config(rotation("a"))
    sim.at(50, sim.scheduler.reload)
    sim.run(until=55)
    assert results == [("config line 3: not valid TOML",), ()]
    # Reports every 30 s, and one right after each reload.
    assert [t for t, _ in sim.health.reports] == [0, 30, 40, 50]


def test_a_reload_on_the_last_good_copy_is_passed_on_as_failed(tmp_path):
    results = []
    sim = Sim(tmp_path, rotation("a"), reloaded=results.append)
    sim.next_config = make_config(rotation("z"))
    sim.next_config.from_last_good = True
    sim.next_config.problems = [config.Problem("error", "not valid TOML", line=3)]
    sim.at(10, sim.scheduler.reload)
    sim.run(until=20)
    assert results == [("config line 3: not valid TOML",)]


def test_a_reload_that_works_clears_the_config_errors(tmp_path):
    sim = Sim(tmp_path, rotation("a"))
    sim.next_config = config.ConfigError([])
    sim.at(10, sim.scheduler.reload)
    sim.run(until=20)
    # An error without a message still says something.
    assert sim.scheduler.summary.config_errors == ("ConfigError",)
    sim.next_config = make_config(rotation("a"))
    sim.scheduler.reload()
    sim.run(until=40)
    assert sim.scheduler.summary.config_errors == ()


def test_a_start_on_the_last_good_copy_has_config_errors(tmp_path):
    started = make_config(rotation("a"))
    started.from_last_good = True
    scheduler = Scheduler(started, FakeScreen(FakeTime(), Labels()), state_dir=tmp_path)
    assert scheduler._config_errors == ("the config file can't be used",)


def test_screen_size_takes_effect_at_the_next_start(tmp_path, caplog):
    sim = Sim(tmp_path, rotation("a"))
    sim.run(until=10)
    sim.next_config = make_config(rotation("a"), display='mode = "bw"')
    sim.next_config.display = sim.next_config.display.model_copy(update={"width": 80})
    sim.scheduler.reload()
    sim.run(until=200)
    assert "[display] width, mode changed: this applies at the next start" in caplog.text
    assert sim.screen.sizes == [SIZE]
    assert sim.scheduler.display.size == SIZE and sim.scheduler.display.mode is None
    assert sim.updates.contexts[-1].mode == config.MODES["gray16"]


def test_rotation_on_reload_draws_every_plugin_again(tmp_path):
    sim = Sim(tmp_path, rotation("a", refresh=1000), rotation("b", refresh=1000))
    sim.run(until=10)
    sim.next_config = make_config(
        rotation("a", refresh=1000), rotation("b", refresh=1000), display="rotation = 90"
    )
    sim.scheduler.reload()
    sim.run(until=150)
    # a and b update at once (finished at 11) with the turned size; the screen keeps A
    # until the new one, which is a full write.
    assert sim.updates.times("a") == [1, 11] and sim.updates.times("b") == [1, 11]
    assert sim.updates.contexts[-1].width == SIZE[1]
    assert sim.writes == [(1, "A"), (11, "A"), (101, "B")]
    assert sim.screen.sizes[1:] == [SIZE] * 2  # drawn at 30x40, then turned
    assert sim.screen.fast == [False, False, False]


def test_vcom_on_reload_starts_the_screen_again_with_a_full_redraw(tmp_path):
    made = []
    sim = Sim(tmp_path, rotation("a", refresh=30), display="vcom = -1.9")
    sim.scheduler._new_driver = lambda display: made.append(display.vcom) or "new driver"
    sim.plan(a=lambda t: f"A{t:g}")
    sim.run(until=40)
    sim.next_config = make_config(rotation("a", refresh=30), display="vcom = -2.1")
    sim.scheduler.reload()
    sim.run(until=100)
    assert made == [-2.1]
    assert sim.screen.changes == ["new driver"]
    # Full, fast, then at once a full one with the new driver, then fast again.
    assert sim.writes == [(1, "A1"), (32, "A32"), (40, "A32"), (63, "A63"), (94, "A94")]
    assert sim.screen.fast == [False, True, False, True, True]


def test_reload_while_paused_tries_the_screen_again_at_once(tmp_path):
    from paperpi.screen import ScreenResting

    sim = Sim(tmp_path, rotation("a", refresh=1000))
    sim.at(0.5, setattr, sim.screen, "fail", ScreenResting("paused", wait=600))
    sim.run(until=50)
    sim.screen.fail = False
    sim.next_config = make_config(rotation("a", refresh=1000))
    sim.scheduler.reload()
    sim.run(until=100)
    assert sim.writes == [(1, "A"), (50, "A")]
    # The screen's own pause ends too; the counting goes on (no screen setting changed).
    assert sim.screen.changes == [("retry", False)]


def test_reload_with_new_screen_settings_while_paused_starts_counting_again(tmp_path):
    from paperpi.screen import ScreenResting

    sim = Sim(tmp_path, rotation("a", refresh=1000))
    sim.at(0.5, setattr, sim.screen, "fail", ScreenResting("paused", wait=600))
    sim.run(until=50)
    sim.screen.fail = False
    sim.next_config = make_config(rotation("a", refresh=1000), display="clean_every = 0")
    sim.scheduler.reload()
    sim.run(until=100)
    assert sim.screen.changes == [("retry", True)]


def test_rotation_180_on_reload_redraws_the_same_image_in_full(tmp_path):
    sim = Sim(tmp_path, rotation("a", refresh=1000))
    sim.run(until=10)
    sim.next_config = make_config(rotation("a", refresh=1000), display="rotation = 180")
    sim.scheduler.reload()
    sim.run(until=100)
    # Same size, so no new images are needed; the picture is turned and written in full.
    assert sim.writes == [(1, "A"), (10, "A")]
    assert sim.screen.fast == [False, False]


def test_reload_during_a_write_still_makes_the_next_write_full(tmp_path):
    sim = Sim(tmp_path, rotation("a", refresh=30))
    sim.plan(a=lambda t: f"A{t:g}")
    sim.screen.write_seconds = 5
    sim.at(34, sim.scheduler.reload)  # during the write that started at 32
    sim.next_config = make_config(rotation("a", refresh=30), display="rotation = 90")
    sim.run(until=100)
    assert sim.screen.fast[:2] == [False, True]
    assert sim.screen.fast[2] is False  # the first picture at the new size


def test_switching_type_on_reload_keeps_the_driver_settings_until_the_next_start(tmp_path, caplog):
    made = []
    sim = Sim(tmp_path, rotation("a"), display="vcom = -1.9")
    sim.scheduler._new_driver = lambda display: made.append(display) or "new driver"
    sim.run(until=10)
    # E.g. type = "virtual" for a test, and vcom removed: nothing applies before the next start.
    text = 'config_version = 1\n[display]\ntype = "it8951"\nmodel = "9.7"\nvcom = -2.0\n'
    new = config.parse(text + '[[plugin]]\nid = "a"\ntype = "debugging"\n')
    sim.next_config = make_config(rotation("a"))
    sim.next_config.display = new.display
    sim.scheduler.reload()
    sim.run(until=100)
    assert made == [] and sim.screen.changes == []
    assert "[display] type, model, width, height, vcom changed" in caplog.text
    assert sim.scheduler.display.vcom == -1.9


def test_failed_write_after_a_clean_is_tried_again_soon_without_another_clean(tmp_path):
    sim = Sim(tmp_path, rotation("a", refresh=1000))
    sim.screen.fail_after_clear = True
    sim.run(until=100)
    assert sim.screen.clears == [1]  # the clean counts, although the write after it failed
    assert sim.shown == ["A", "A"]  # tried again at once: the screen is blank now
    assert sim.screen.fast == [False]  # the try that worked was a full write


def test_a_second_reload_while_the_first_one_still_reads_is_not_done(tmp_path, caplog, monkeypatch):
    import threading
    import time

    monkeypatch.setattr(limits, "CONFIG_RELOAD", 0.1)
    release = threading.Event()
    reads = []
    sim = Sim(tmp_path, rotation("a"))
    sim.scheduler._reload = lambda: reads.append(1) or release.wait(5)
    sim.run(until=10)
    sim.scheduler.reload()
    sim.scheduler.reload()
    started = time.monotonic()
    sim.run(until=20)
    release.set()
    assert time.monotonic() - started < 2
    assert reads == [1]
    assert "the last reload is still reading the config" in caplog.text


def test_slow_config_file_is_not_applied_and_the_old_settings_keep_running(
    tmp_path, caplog, monkeypatch
):
    import threading
    import time

    assert limits.CONFIG_RELOAD == 10
    monkeypatch.setattr(limits, "CONFIG_RELOAD", 0.2)
    release = threading.Event()
    sim = Sim(tmp_path, rotation("a", display_time=50), rotation("b", display_time=50))
    sim.run(until=10)
    sim.scheduler._reload = lambda: release.wait(5) and make_config(rotation("z"))
    started = time.monotonic()
    sim.scheduler.reload()
    sim.run(until=120)
    release.set()
    assert time.monotonic() - started < 2
    assert "reading the config took longer than 0.2 s" in caplog.text
    assert sim.shown == ["A", "B", "A"]


def test_write_after_a_failed_write_is_full(tmp_path):
    sim = Sim(tmp_path, rotation("a", refresh=30))
    sim.plan(a=lambda t: f"A{t:g}")
    sim.at(20, setattr, sim.screen, "fail", True)
    sim.at(40, setattr, sim.screen, "fail", False)
    sim.run(until=100)
    # A1 full, A32 fast but failed, A63 full (what is on screen is not known), A94 fast.
    assert sim.screen.tries == [False, True, False, True]


def test_first_failed_write_is_logged_as_an_error_once(tmp_path, caplog):
    import logging

    caplog.set_level(logging.DEBUG, logger="paperpi.scheduler")
    sim = Sim(tmp_path, rotation("a", refresh=30))
    sim.plan(a=lambda t: f"A{t:g}")
    sim.at(20, setattr, sim.screen, "fail", True)  # after the check at start
    sim.run(until=130)
    errors = [r for r in caplog.records if "screen write failed" in r.getMessage()]
    assert len(errors) == 4 and [r.levelno for r in errors][:2] == [logging.ERROR, logging.DEBUG]


def test_max_refresh_on_reload_starts_the_screen_again(tmp_path):
    sim = Sim(tmp_path, rotation("a", refresh=1000))
    sim.scheduler._new_driver = lambda display: f"driver {display.max_refresh}"
    sim.run(until=10)
    sim.next_config = make_config(rotation("a", refresh=1000), display="max_refresh = 0")
    sim.scheduler.reload()
    sim.run(until=100)
    assert sim.screen.changes == ["driver 0"]
    assert sim.writes == [(1, "A"), (10, "A")] and sim.screen.fast == [False, False]


def test_model_on_reload_applies_at_the_next_start(tmp_path, caplog):
    text = 'config_version = 1\n[display]\ntype = "it8951"\nvcom = -1.9\nmodel = "{}"\n'
    sim = Sim(tmp_path, rotation("a"))
    sim.scheduler.display = config.parse(text.format("9.7")).display
    sim.run(until=10)
    sim.next_config = make_config(rotation("a"))
    sim.next_config.display = config.parse(text.format("6")).display
    sim.scheduler.reload()
    sim.run(until=100)
    assert "[display] model changed: this applies at the next start" in caplog.text
    assert sim.scheduler.display.size == (1200, 825)


def test_color_off_on_reload_draws_every_plugin_again(tmp_path):
    sim = Sim(tmp_path, rotation("a", refresh=1000), display='mode = "7color"')
    sim.run(until=10)
    sim.next_config = make_config(
        rotation("a", refresh=1000), display='mode = "7color"\ncolor = false'
    )
    sim.scheduler.reload()
    sim.run(until=100)
    assert sim.updates.contexts[-1].mode == config.MODES["bw"]
    assert sim.updates.times("a") == [1, 11] and sim.screen.fast == [False, False]


def test_fast_writes_for_the_same_plugin_and_full_for_another(tmp_path):
    sim = Sim(tmp_path, rotation("a", refresh=30), rotation("b", refresh=1000))
    sim.plan(a=lambda t: f"A{t:g}")
    sim.run(until=150)
    assert sim.shown == ["A1", "A32", "A63", "A94", "B"]
    assert sim.screen.fast == [False, True, True, True, False]


def test_cleaning_at_the_first_write_and_then_every_clean_every(tmp_path):
    sim = Sim(tmp_path, rotation("a", refresh=300), display="clean_every = 600")
    sim.plan(a=lambda t: f"A{t:g}")
    sim.run(until=1300)
    # At the first write, then at the next one once 600 s have passed.
    assert sim.screen.clears == [1, 603, 1205]
    assert sim.screen.fast == [False, True, False, True, False]


def test_no_cleaning_with_clean_every_0(tmp_path):
    sim = Sim(tmp_path, rotation("a", refresh=30), display="clean_every = 0")
    sim.plan(a=lambda t: f"A{t:g}")
    sim.run(until=250)
    assert sim.screen.clears == []
    assert sim.screen.fast[0] is False and all(sim.screen.fast[1:])


def test_no_cleaning_on_a_screen_without_fast_writes(tmp_path, monkeypatch):
    # Such as most Waveshare small screens: every write is full already.
    monkeypatch.setattr(config.DisplaySettings, "fast_writes", property(lambda self: False))
    sim = Sim(tmp_path, rotation("a", refresh=300), display="clean_every = 600")
    sim.plan(a=lambda t: f"A{t:g}")
    sim.run(until=1300)
    assert sim.screen.clears == []


def test_check_at_start_that_fails_keeps_running(tmp_path, caplog):
    sim = Sim(tmp_path, rotation("a"), health=True)
    sim.screen.fail = True
    sim.at(5, setattr, sim.screen, "fail", False)
    sim.run(until=200)
    assert sim.screen.checks == 1
    assert "the screen does not answer at start" in caplog.text
    assert sim.health.states[0] is None and sim.health.states[-1] == "ok"


# The screen


def test_rotated_screen_gets_a_turned_picture(tmp_path):
    sim = Sim(tmp_path, rotation("a"), display="rotation = 90")
    sim.run(until=10)
    assert sim.screen.sizes == [SIZE]  # drawn at 30x40, then turned


def test_very_long_waits_are_cut_short():
    import queue

    from paperpi.scheduler import Clock

    events = queue.SimpleQueue()
    events.put("event")
    assert Clock().wait(events, 1e300) == "event"  # no OverflowError
    assert Clock().wait(events, 0.01) is None


def test_at_most_three_updates_run_at_once(tmp_path):
    scheduler = Scheduler(make_config(rotation("a")), FakeScreen(None, None), state_dir=tmp_path)
    try:
        assert scheduler.executor._max_workers == limits.PARALLEL_UPDATES == 3
    finally:
        scheduler.executor.shutdown()


# Health reports


def test_loop_reports_every_30_seconds_also_when_nothing_happens(tmp_path):
    sim = Sim(tmp_path, rotation("a", refresh=1000), health=True)
    sim.run(until=100)
    # The first report is at the start, before anything is on screen.
    assert sim.health.reports == [(0, None), (30, 29), (60, 59), (90, 89)]


def test_time_since_the_screen_write_grows_while_writes_fail(tmp_path):
    sim = Sim(tmp_path, rotation("a", refresh=25), health=True)
    sim.plan(a=lambda t: f"A{t:g}")  # a new image with every update
    sim.at(10, setattr, sim.screen, "fail", True)
    sim.run(until=100)
    assert sim.health.reports == [(0, None), (30, 29), (60, 59), (90, 89)]
    assert len(sim.writes) > 1  # it kept trying


def test_reports_go_on_during_a_slow_screen_write(tmp_path):
    sim = Sim(tmp_path, rotation("a", refresh=1000), health=True)
    sim.screen.write_seconds = 200  # a screen write that takes 200 s
    sim.run(until=250)
    assert sim.health.reports[:3] == [(0, None), (30, None), (60, None)]
    assert sim.health.reports[-2:] == [(210, 9), (240, 39)]


# With the real parts: plugin processes, the worker pool, the virtual screen


def run_in_thread(scheduler):
    import threading

    thread = threading.Thread(target=scheduler.run)
    thread.start()
    return thread


def written(tmp_path):
    return len(list((tmp_path / "screen").glob("[0-9]*.png")))


def test_real_run_with_debugging_plugins(tmp_path):
    import time
    from functools import partial

    from epdlib import ScreenMode
    from epdlib.drivers.virtual import VirtualDriver

    from paperpi.screen import Screen

    loaded = make_config(
        rotation("one", display_time=1, refresh=5) + '\ntext = "one"',
        rotation("two", display_time=1, refresh=5) + '\ntext = "two"\ncrash_every = 2',
    )
    screen = Screen(partial(VirtualDriver, *SIZE, ScreenMode.gray(16), tmp_path / "screen"))
    scheduler = Scheduler(loaded, screen, state_dir=tmp_path)
    with screen:
        thread = run_in_thread(scheduler)
        deadline = time.monotonic() + 30
        while written(tmp_path) < 3 and time.monotonic() < deadline:
            time.sleep(0.1)
        scheduler.stop()
        thread.join(30)
    assert not thread.is_alive()
    assert written(tmp_path) >= 3  # took turns
    assert (tmp_path / "plugins" / "one" / "count").is_file()
    assert (tmp_path / "plugins" / "two" / "count").is_file()
    assert (tmp_path / "screen" / "latest.png").is_file()


def test_stop_ends_a_hanging_update_at_once(tmp_path):
    import time
    from functools import partial

    from epdlib import ScreenMode
    from epdlib.drivers.virtual import VirtualDriver

    from paperpi.screen import Screen

    block = rotation("hang", refresh=100) + "\nhang_every = 1\ntime_limit = 300"
    screen = Screen(partial(VirtualDriver, *SIZE, ScreenMode.gray(16), tmp_path / "screen"))
    scheduler = Scheduler(make_config(block), screen, state_dir=tmp_path)
    with screen:
        thread = run_in_thread(scheduler)
        count = tmp_path / "plugins" / "hang" / "count"
        deadline = time.monotonic() + 30
        while not count.exists() and time.monotonic() < deadline:
            time.sleep(0.1)  # the update has started, and hangs
        start = time.monotonic()
        scheduler.stop()
        thread.join(30)
    assert not thread.is_alive()
    assert time.monotonic() - start < 10


# Storage folders


def test_plugins_are_told_when_the_disk_is_low(tmp_path):
    from paperpi.storage import LowDisk

    free = [10**12]
    low = LowDisk(tmp_path, free=lambda path: free[0])
    sim = Sim(tmp_path, rotation("a", refresh=30), low_disk=low)
    sim.at(40, free.__setitem__, 0, 10**9)  # 1 GB free
    sim.run(until=100)
    assert [c.low_disk for c in sim.updates.contexts] == [False, False, True, True]


def test_storage_folder_is_cleaned_after_an_update_at_most_every_5_minutes(tmp_path, monkeypatch):
    import os

    from paperpi import storage

    # os.utime can't set the status-change time back, so only the modification time counts.
    monkeypatch.setattr(storage, "_changed", lambda info: info.st_mtime)

    sim = Sim(tmp_path, rotation("a", refresh=30) + "\nstorage_days = 1")
    old = tmp_path / "plugins" / "a" / "old.json"
    old.parent.mkdir(parents=True)
    old.write_text("{}")
    os.utime(old, (0, 0))
    sim.run(until=10)
    assert not old.exists()
    old.write_text("{}")
    os.utime(old, (0, 0))
    sim.run(until=290)  # updates at 32, 63, ...: not cleaned again within 5 minutes
    assert old.exists()
    sim.run(until=330)
    assert not old.exists()


@pytest.fixture
def mtime_only(monkeypatch):
    from paperpi import storage

    # os.utime can't set the status-change time back, so only the modification time counts.
    monkeypatch.setattr(storage, "_changed", lambda info: info.st_mtime)


def old_file(tmp_path, name, days):
    import os
    import time

    path = tmp_path / "plugins" / name / "old.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}")
    when = time.time() - days * 24 * 60 * 60
    os.utime(path, (when, when))
    return path


def test_the_plugins_own_storage_days_is_used(tmp_path, mtime_only):
    sim = Sim(tmp_path, rotation("a", refresh=30) + "\nstorage_days = 3")
    old = old_file(tmp_path, "a", 5)  # kept with the default of 30 days
    sim.run(until=10)
    assert not old.exists()


def test_folder_is_cleaned_also_after_a_failed_update(tmp_path, mtime_only):
    sim = Sim(tmp_path, rotation("a", refresh=30) + "\nstorage_days = 3")
    sim.plan(a="fail")
    old = old_file(tmp_path, "a", 5)
    sim.run(until=10)
    assert not old.exists()


def test_failing_clean_up_does_not_stop_updates(tmp_path, monkeypatch, caplog):
    import paperpi.scheduler

    def broken(*args):
        raise OSError("disk gone")

    monkeypatch.setattr(paperpi.scheduler, "clean", broken)
    monkeypatch.setattr(limits, "STORAGE_CLEAN_EVERY", 0)
    sim = Sim(tmp_path, rotation("a", refresh=30))
    sim.run(until=100)
    assert sim.updates.times("a") == [1, 32, 63, 94]
    assert "cleaning the folder of 'a' failed: disk gone" in caplog.text


def test_low_disk_removes_nothing_more(tmp_path, mtime_only):
    from paperpi.storage import LowDisk

    sim = Sim(tmp_path, rotation("a", refresh=30), low_disk=LowDisk(tmp_path, free=lambda p: 0))
    recent = old_file(tmp_path, "a", 1)  # within the plugin's limits
    sim.run(until=100)
    assert recent.exists()
