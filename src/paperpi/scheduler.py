"""The scheduler: decides which plugin is on screen, and is the only part that writes to it.

The reasons behind these rules are in ``docs/specs/scheduling.md``. In short:

- Every plugin updates on its own refresh timer. Without a schedule it does so all the time,
  whether it is on screen or not, so when a turn changes, the next plugin's image is ready
  and is shown at once. With a schedule a plugin is only updated when its picture could be
  shown (see :meth:`Scheduler._update_times`). Each update runs in its own process
  (:mod:`paperpi.runner`), at most :data:`~paperpi.limits.PARALLEL_UPDATES` at the same
  time.
- Each plugin has a level:

  =========  ===========================================================================
  alert      Shown while the plugin has something, unless someone dismissed it. Nothing
             interrupts it. Several alerts take turns.
  interrupt  Shown while the plugin has something (e.g. a song is playing). Several take
             turns. When it ends, the rotation goes on with the next plugin.
  rotation   When no alert or interrupt is shown, these take turns in config order, each
             for its ``display_time``.
  =========  ===========================================================================

  In the schedule's quiet hours the screen keeps one picture, with a line that says when quiet
  hours end (:mod:`paperpi.quiet_note`; ``note`` in ``[schedule.quiet]``). That picture is
  made by an update of its own, so the plugin's own picture never has the line. Alerts still
  appear, and so do
  interrupt plugins with ``show_in_quiet_hours`` on (see
  :attr:`paperpi.config.PluginConfig.show_in_quiet_hours`), with new pictures as usual.

  The level decides. A plugin's state only says whether it has something: "ready" and
  "alert" mean the same.
- The screen is written only when the image changes. A new image from the plugin on screen
  is not written when its turn ends sooner than a screen write takes.
- Before each update the plugin is told whether the disk is low (``low_disk``,
  :mod:`paperpi.storage`). After each update, also a failed one, its storage folder is
  cleaned up in the worker thread, before the result reaches the loop.
- A write is a fast one (only the changed part, no flash) when the plugin on screen shows a
  new image, and a full one when another plugin comes on screen. The screen driver makes
  every ``max_refresh``-th fast write in a row a full one. Every ``[display] clean_every``
  seconds, at the next write (and at the first write after a start), the screen is first
  cleared, which removes all leftovers of earlier images, and the image is drawn in full;
  not on a screen without fast writes, where every write is full already.
- At start, a check in the writer thread starts the screen (the driver's ``init``) to see
  that it answers; when it does not, the error is logged and PaperPi keeps running.
- Screen writes run in their own thread (and, with :class:`paperpi.screen.Screen`, in a
  helper process with a time limit), so the loop keeps reporting "still running" during a
  slow write. Nothing new is chosen until the write has finished. A failed write is tried
  again at the next update of the plugin on screen; while the screen watchdog pauses writes,
  at the end of the pause. When a helper process is stuck, :meth:`Scheduler.run` raises
  :class:`~paperpi.screen.ScreenStuck`, so PaperPi exits and is started again.
- A failed update is skipped and tried again at the next refresh. After
  :data:`~paperpi.limits.FAILURES_BEFORE_LEFT_OUT` failures in a row the plugin is left out
  for :data:`~paperpi.limits.LEFT_OUT` seconds. When nothing can be shown because plugins
  fail, or no plugin is ready to show (switched on, with all its required settings filled
  in) and the splash screen fails (see below), the ``default`` plugin says so. When no
  plugin has
  anything to show and none fail, a small fallback clock is shown (``[display]
  fallback_clock``), so an empty screen is never mistaken for a broken one.
- At start, the ``splash_screen`` plugin (name, version and web address) is updated first
  and shown for ``[display] splash_time`` seconds, while the other plugins update in the
  background; then the normal choice starts. Alerts and interrupts wait until it ends.
  When its update fails, the normal choice starts at once. A config reload does not show it
  again.
- When no plugin is ready to show (e.g. the first start after installing, with the default
  config), the splash screen stays on screen until one is, so the web address is there to
  set PaperPi up. If it fails, the ``default`` plugin says that no plugin is ready to show.
- The web interface (and later buttons on the frame) can ask for:

  =============  ======================================================================
  Show now       One extra turn of the plugin's full ``display_time``, also over an alert
                 or interrupt; then the order goes on as planned. Without a picture, it
                 is updated at once and its turn starts when the picture is ready.
  Skip to next   The turn on screen ends. An alert is dismissed; an interrupt stays away
                 until its picture changes (e.g. the next song).
  Refresh        The plugin on screen is updated at once, and its picture is drawn in full
                 after a clear, also when it did not change.
  Try again now  A failing plugin is updated at once; a paused screen is tried at once.
  Dismiss        The alert of a plugin is dismissed.
  =============  ======================================================================

  :attr:`Scheduler.summary` tells what is on screen, what comes next and how each plugin
  is doing.

One loop (:meth:`Scheduler.run`) makes every decision, in one thread, so two decisions can
never happen at the same moment. Finished updates and screen writes, "stop", "reload" and the
requests above reach it as events in one queue. The loop sleeps until the next event or the next
moment something is due, and at least every :data:`~paperpi.limits.HEALTH_REPORT` seconds it
reports "still running" (:mod:`paperpi.health`), so a stuck loop is noticed and PaperPi
restarted. The clock, the executor (what runs the updates) and the writer (what runs the
screen writes) are passed in, so tests can use a fake clock and check hours of switching in a
fraction of a second.
"""

from __future__ import annotations

import dataclasses
import logging
import math
import queue
import threading
import time
from collections.abc import Callable
from concurrent.futures import Executor, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path

from PIL import Image, ImageChops

from . import limits, plugins
from .config import (
    DRIVER_SETTINGS,
    NEXT_START,
    Config,
    ConfigError,
    DisplaySettings,
    PluginConfig,
)
from .plugin import Context, PluginEntry, PluginsStatus, State
from .quiet_note import add_note, note_text, strip_height
from .runner import UpdateResult, run_update, stop_all
from .schedule import NORMAL, Period, Schedule
from .screen import MakeDriver, Screen, ScreenResting, ScreenStuck
from .storage import LowDisk, clean

log = logging.getLogger(__name__)

#: Runs one update: ``update(plugin_type, context, time_limit)``. Raises on failure.
Update = Callable[[str, Context, float], UpdateResult]

#: Says "still running": ``report(seconds since the last screen write or None, screen state)``.
#: The screen state is ``None`` before the first write, then "ok", "failing" or "paused".
Report = Callable[[float | None, str | None], None]


class Clock:
    """Real time. Tests pass a fake clock with the same three methods."""

    def monotonic(self) -> float:
        """Seconds from a clock that only counts forward. Used for every duration."""
        return time.monotonic()

    def now(self) -> datetime:
        """The local time. Used only to start updates "on the minute"."""
        return datetime.now()

    def wait(self, events: queue.SimpleQueue, timeout: float | None):
        """The next event, or ``None`` when ``timeout`` seconds pass first (``None``: no limit)."""
        if timeout is not None:
            # Very long waits are cut short: the queue can't wait longer than about 290 years,
            # and waking up once an hour costs nothing.
            timeout = min(max(timeout, 0), limits.LONGEST_WAIT)
        try:
            return events.get(timeout=timeout)
        except queue.Empty:
            return None


@dataclass(frozen=True)
class _Finished:
    slot: _Slot
    result: UpdateResult | None
    error: BaseException | None


@dataclass(frozen=True)
class _Written:
    seconds: float
    error: Exception | None
    new_turn: bool
    plugin_id: str | None = None
    """The plugin whose image was written."""
    cleared: bool = False
    """The screen was cleared first (also when the write after it failed)."""
    generation: int = 0
    """:attr:`Scheduler._generation` when the write started."""
    check: bool = False
    """The check at start, not a write."""


@dataclass(frozen=True)
class _Dismiss:
    plugin_id: str


@dataclass(frozen=True)
class _ShowNow:
    plugin_id: str


@dataclass(frozen=True)
class _TryAgain:
    plugin_id: str | None
    """``None``: the screen."""


_STOP = "stop"
_RELOAD = "reload"
_SKIP = "skip"
_REFRESH = "refresh"


@dataclass(frozen=True)
class PluginSummary:
    """How one ``[[plugin]]`` block is doing, for the web interface."""

    id: str
    status: str
    """"on_screen"; "next" and "rotation" (takes turns); "resting" (the
    schedule doesn't show it at this time); "waiting" (nothing to show now: no picture yet,
    or an alert or interrupt with nothing); "dismissed" (an alert dismissed, or an interrupt
    skipped); "paused" (left out after failures); "off"; "needs_settings"."""
    picture: Image.Image | None = None
    """Its latest picture, kept after a failure."""
    drawn_at: datetime | None = None
    shows_at: datetime | None = None
    """"next" and "rotation": about when its turn starts, when nothing comes in between."""
    paused_until: datetime | None = None
    error: str | None = None
    """Why its last update failed (``None`` after one that worked)."""
    missing: tuple[str, ...] = ()
    """Required settings that are not set yet."""


@dataclass(frozen=True)
class Summary:
    """What is on screen and what comes next. Made by the loop; other threads only read it."""

    on_screen: str | None = None
    """The ID of the plugin whose picture is on screen (the built-in ones: "built-in-splash",
    "built-in-clock", "built-in-default")."""
    since: datetime | None = None
    """When the turn on screen started."""
    picture: Image.Image | None = None
    """The picture on screen, upright as people see it (before ``[display] rotation``)."""
    extra: bool = False
    """The turn on screen is an extra one (Show now)."""
    alert: bool = False
    """An alert is on screen (Skip and Dismiss alert dismiss it)."""
    next: str | None = None
    next_at: datetime | None = None
    screen: str | None = None
    """``None`` before the first write, then "ok", "failing" or "paused"."""
    screen_retry_at: datetime | None = None
    """While the screen is paused: when it is tried again."""
    written_at: datetime | None = None
    """The last screen write that worked; ``None``: none yet."""
    plugins: tuple[PluginSummary, ...] = ()
    """Every ``[[plugin]]`` block but ``default``, in config order."""
    quiet_until: datetime | None = None
    """In quiet hours: when they end."""
    config_errors: tuple[str, ...] = ()
    """Why the config file could not be used at its last load (PaperPi keeps the settings
    it had); empty after a load that worked."""


@dataclass(eq=False)
class _Slot:
    """One plugin, and what the scheduler knows about it."""

    config: PluginConfig
    due: float = 0.0
    """When the next update starts (monotonic clock)."""
    started: float = 0.0
    """When its last update started (monotonic clock)."""
    updated: float | None = None
    """When its last update finished, also a failed one (monotonic clock)."""
    asked: bool = False
    """Update it when ``due``, also when the schedule doesn't need it now."""
    running: bool = False
    state: State = State.NOTHING
    image: Image.Image | None = None
    """The latest image; ``None`` when it has nothing, or its last update failed."""
    failures: int = 0
    """Failed updates in a row."""
    alert_since: float | None = None
    """Alert plugins: when the current alert began."""
    dismissed_at: float | None = None
    expired: bool = False
    """Alert plugins: held for ``alert_max_time`` and dismissed; no reminders until a new alert."""
    status: PluginsStatus | None = None
    """``default`` only: the status its latest update was asked to show."""
    reported: bool = False
    """It has finished at least one update (so its state is known)."""
    waits_for: _Slot | None = None
    """After a reload: the old version of this plugin, still updating. This one starts
    when that update has finished, so two updates never use the same storage folder."""
    picture: Image.Image | None = None
    """The latest image it made, kept when it has nothing or fails (for the web interface)."""
    drawn_at: datetime | None = None
    error: str | None = None
    """Why its last update failed; ``None`` after one that worked."""
    skipped: Image.Image | None = None
    """Interrupt plugins: the image skipped (Skip to next); not shown until its image changes."""
    lent: bool = False
    """``running`` because the update for the quiet picture uses its storage folder."""
    source: _Slot | None = None
    """Only the quiet picture (:attr:`Scheduler._quiet`): the plugin's own slot."""
    key: tuple = ()
    """The quiet picture only: what it was made for. A new one is made when this changes."""
    wait_end: float = 0.0
    """The quiet picture only: until when the screen waits for its first update."""
    add_note: Callable[[Image.Image], Image.Image] | None = None
    """The quiet picture only: draws the line on the plugin's picture."""

    @property
    def id(self) -> str:
        return self.config.entry.id

    @property
    def level(self) -> str:
        return self.config.level

    @property
    def has_image(self) -> bool:
        return self.image is not None


class Scheduler:
    """Decides what is on ``screen`` and writes it there.

    ``state_dir`` holds each plugin's storage folder (``<state_dir>/plugins/<id>/``).
    ``reload`` returns a freshly loaded config when :meth:`reload` is called. ``clock``,
    ``executor``, ``update`` and ``stop_updates`` are for tests; by default updates run in
    plugin processes with :func:`paperpi.runner.run_update`, at most
    :data:`~paperpi.limits.PARALLEL_UPDATES` at once, and stopping ends the running ones
    with :func:`paperpi.runner.stop_all`. ``writer`` runs the screen writes (default: one
    thread of their own). ``health`` (e.g. :meth:`paperpi.health.Health.report`)
    is called by the loop every :data:`~paperpi.limits.HEALTH_REPORT` seconds.
    ``reloaded`` (e.g. :meth:`paperpi.health.Health.reloaded`) is called after each reload
    with why the config could not be used (empty: it was applied); the next health report
    then goes out at once.
    ``new_driver`` makes the screen driver for changed ``[display]`` settings, so a reload
    can change ``vcom`` and ``max_refresh`` (``None``: they apply at the next start).
    """

    def __init__(
        self,
        config: Config,
        screen: Screen,
        *,
        state_dir: Path,
        reload: Callable[[], Config] | None = None,
        clock: Clock | None = None,
        executor: Executor | None = None,
        writer: Executor | None = None,
        update: Update | None = None,
        stop_updates: Callable[[], None] | None = None,
        health: Report | None = None,
        reloaded: Callable[[tuple[str, ...]], None] | None = None,
        low_disk: LowDisk | None = None,
        new_driver: Callable[[DisplaySettings], MakeDriver] | None = None,
    ):
        self.screen = screen
        self.state_dir = Path(state_dir)
        self.display = config.display
        self._reload = reload
        self._config_errors = _errors_of(config)
        """See :attr:`Summary.config_errors`."""
        self.clock = clock or Clock()
        self.executor = executor or ThreadPoolExecutor(
            max_workers=limits.PARALLEL_UPDATES, thread_name_prefix="paperpi-update"
        )
        self.writer = writer or ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="paperpi-screen"
        )
        self._update = update or _run_update
        if stop_updates is None:
            stop_updates = stop_all if update is None else lambda: None
        self._stop_updates = stop_updates
        self._health = health
        self._reloaded = reloaded
        self._low_disk = low_disk or LowDisk(self.state_dir)
        self._cleaned: dict[Path, float] = {}
        """When each storage folder was last cleaned (monotonic clock)."""
        self._stopping = False
        self.restart_asked = False
        """:meth:`restart` was called: PaperPi exits so that systemd starts it again."""
        self._next_report = -math.inf
        self._last_written: float | None = None
        """When the screen was last written without an error."""
        self._events: queue.SimpleQueue = queue.SimpleQueue()
        self._slots: list[_Slot] = []
        self._default = _Slot(_default_config(config))
        self._fallback = _Slot(_fallback_config()) if config.display.fallback_clock else None
        """The fallback clock, shown when no plugin has anything to show."""
        self._web_port = config.web.port
        """The web interface's port: it only changes at the next start (WEB_NEXT_START)."""
        self._splash = _Slot(_splash_config(self._web_port))
        """The splash screen: at start, and while no plugin is ready to show."""
        self._starting = config.display.splash_time > 0
        """The splash screen is still to be shown (or being shown) at start."""
        self._current: _Slot | None = None
        """The plugin on screen."""
        self._turn_start = 0.0
        self._last_rotation: str | None = None
        """The ID of the rotation plugin shown last; the rotation goes on after it."""
        self._attempted: Image.Image | None = None
        """The image last sent to the screen (also when the write failed)."""
        self.write_seconds = 0.0
        """How long the last screen write took."""
        self._write_failures = 0
        """Failed screen writes in a row."""
        self._writing = False
        """A screen write is running."""
        self._retry_at: float | None = None
        """While the screen watchdog pauses writes: when to try again."""
        self._shown_by: str | None = None
        """The plugin whose image is on screen (``None``: unknown, so the next write is full)."""
        self._last_clean = -math.inf
        """When the screen was last cleared (monotonic clock): never, so the first write cleans."""
        self._new_driver = new_driver
        self._change: Callable[[], None] | None = None
        """For the next write: tell the screen the config changed (a new driver, or try a
        paused screen again); runs in the writer thread, before the write."""
        self._generation = 0
        """Goes up when what is on screen must be drawn in full again, so a write that was
        running at that moment does not count as the screen's picture."""
        self._reloading: threading.Thread | None = None
        """The thread reading the config, while it runs."""
        self._checked = False
        self._extra: _Slot | None = None
        """Show now: the plugin that gets an extra turn, once it has a picture."""
        self._extra_on = False
        """The extra turn has begun."""
        self._skip: str | None = None
        """Skip to next was asked for while this plugin was seen on screen: done at the next
        choice, unless another plugin's turn has started by then (e.g. during a write)."""
        self._turn_over = False
        """The turn on screen ends now (Skip, or the end of an extra turn)."""
        self._refresh: _Slot | None = None
        """Refresh was asked for: this plugin's next picture is drawn in full, after a clear."""
        self._clean_next = False
        """The next write clears the screen first."""
        self._sending: tuple[str, Image.Image] | None = None
        """The plugin and (upright) image of the running write."""
        self._on_screen: tuple[str, Image.Image] | None = None
        """The plugin and (upright) image of the last write that worked."""
        self._schedule: Schedule | None = None
        self._period = NORMAL
        """What the schedule says for this moment; without a schedule always ``NORMAL``."""
        self._coming: Period | None = None
        """What the schedule says from the end of this period on."""
        self._write_again: float | None = None
        """A write failed while the schedule keeps the picture as it is: when to try again."""
        self._wait_until: float | None = None
        """The schedule's next picture is old, so the screen waits for a new one: how long."""
        self._turn: tuple | None = None
        """:meth:`Period.turn` when the turn on screen started."""
        self._plugins: list[PluginConfig] = []
        """Every ``[[plugin]]`` block but ``default``, also the ones not shown."""
        self._quiet: _Slot | None = None
        """The picture for quiet hours, with the line that says when they end. Not in
        ``_slots``; ``None`` without such a line, and at other times."""
        self._quiet_wait: float | None = None
        """The screen waits for the quiet picture: until when."""
        self._apply(config)
        self.summary = self._summarize(self.clock.monotonic())
        """What is on screen and what comes next; replaced as a whole by the loop."""

    # Called from other threads or signal handlers: they only put an event in the queue.
    # SimpleQueue.put is safe to call from a signal handler.

    def stop(self) -> None:
        """Ask :meth:`run` to end."""
        self._events.put(_STOP)

    def restart(self) -> None:
        """Ask :meth:`run` to end so that PaperPi starts again (see :attr:`restart_asked`)."""
        self.restart_asked = True
        self._events.put(_STOP)

    def reload(self) -> None:
        """Ask :meth:`run` to load the config again and apply the changes."""
        self._events.put(_RELOAD)

    def dismiss(self, plugin_id: str) -> None:
        """Dismiss the alert of the plugin with ID ``plugin_id``."""
        self._events.put(_Dismiss(plugin_id))

    def show_now(self, plugin_id: str) -> None:
        """Give the plugin with ID ``plugin_id`` one extra turn, as soon as it has a picture."""
        self._events.put(_ShowNow(plugin_id))

    def skip(self) -> None:
        """End the turn on screen."""
        self._events.put(_SKIP)

    def refresh(self) -> None:
        """Update the plugin on screen at once, and draw its picture in full."""
        self._events.put(_REFRESH)

    def try_again(self, plugin_id: str | None = None) -> None:
        """Update a failing plugin at once; ``None``: try a paused screen at once."""
        self._events.put(_TryAgain(plugin_id))

    @property
    def on_screen(self) -> str | None:
        """The ID of the plugin on screen."""
        return None if self._current is None else self._current.id

    def run(self) -> None:
        """Show plugins until :meth:`stop` is called."""
        self._stopping = False
        if not self._checked:
            self._checked = True
            self._writing = True
            self.writer.submit(self._check_job, self.clock.monotonic())
            if self._starting or not self._slots:
                # Before the other plugins, so it is not kept waiting for a free worker.
                self._start(self._splash, None)
        try:
            while True:
                now = self.clock.monotonic()
                self._report(now)
                self._look_at_schedule()
                self._look_at_quiet(now)
                self._start_due(now)
                self._show(now)
                self.summary = self._summarize(self.clock.monotonic())
                event = self.clock.wait(self._events, self._wait_time(self.clock.monotonic()))
                # Handle every event that is already waiting, then decide once, so updates
                # that finish together don't each cause a screen write.
                while event is not None:
                    if event == _STOP:
                        return
                    self._handle(event)
                    event = None if self._events.empty() else self._events.get_nowait()
        finally:
            # Drop the updates that have not started, and stop the running ones, so stopping
            # never waits for a hanging plugin's time limit.
            self._stopping = True
            self.executor.shutdown(wait=False, cancel_futures=True)
            self._stop_updates()
            self.executor.shutdown(wait=True)
            # A running write is ended by closing the screen (paperpi.screen.Screen.close).
            self.writer.shutdown(wait=False)

    # Everything below runs in the loop's thread only.

    def _look_at_schedule(self) -> None:
        if self._schedule is None:
            self._period, self._coming = NORMAL, None
            return
        old, self._period = self._period, self._schedule.at(self.clock.now())
        if self._period.kind != old.kind or self._period.start != old.start:
            until = f" until {self._period.end:%a %H:%M}" if self._period.end else ""
            log.info("schedule: %s%s", _PERIODS[self._period.kind], until)
        if self._coming is None or self._period.end != old.end:
            end = self._period.end
            self._coming = None if end is None else self._schedule.at(end)

    def _look_at_quiet(self, now: float) -> None:
        """Make, keep or drop the quiet picture (:attr:`_quiet`): in quiet hours, and just
        before it when it names the plugin."""
        old, new = self._quiet, None
        period, wall = self._period, self.clock.now()
        start = now
        if period.kind != "quiet":
            coming, period = self._coming_quiet(), None
            if coming is not None:
                left = (self._period.end - wall).total_seconds()
                # A millisecond more: the clock and the waits are rounded differently.
                if left <= limits.UPDATE_BEFORE + 0.001:
                    period, start = coming, now + left
        if period is not None and period.quiet.note != "off":
            source = self._quiet_plugin(period)
            if source is None and old is not None and old.key[:2] == (period.start, period.end):
                kept = self._find(old.source.id)  # the same one for all of the quiet hours
                source = kept if kept is not None and kept.level == "rotation" else None
            if source is None:
                source = self._shown_last()
            if source is not None:
                size = self.display.layout_size
                key = (period.start, period.end, source, period.quiet.note, size)
                if old is not None and old.key == key:
                    return
                wait_end = max(now, start) + limits.UPDATE_BEFORE
                new = _Slot(source.config, due=now, source=source, key=key, wait_end=wait_end)
                if source.failures >= limits.FAILURES_BEFORE_LEFT_OUT:
                    # Left out after failures: not tried again before that time is over.
                    new.due, new.failures = max(now, source.due), source.failures
                    new.error, new.reported = source.error, True
        if old is not None and self._refresh is old:
            self._refresh = new
        self._quiet = new

    def _coming_quiet(self) -> Period | None:
        """The quiet hours that come next, when they name a plugin and have the line: its
        picture is made just before."""
        coming = self._coming
        if coming is None or coming.kind != "quiet" or coming.quiet.note == "off":
            return None
        return None if self._quiet_plugin(coming) is None else coming

    def _shown_last(self) -> _Slot | None:
        """The rotation plugin shown last, when it has a picture; else the first that has."""
        rotation = self._rotation()
        if not rotation:
            return None
        return next((s for s in rotation if s.id == self._last_rotation), rotation[0])

    def _handle(self, event) -> None:
        now = self.clock.monotonic()
        if isinstance(event, _Finished):
            self._finished(event, now)
        elif isinstance(event, _Written):
            self._written(event, now)
        elif isinstance(event, _Dismiss):
            slot = self._find(event.plugin_id)
            if slot is not None and slot.level == "alert":
                slot.dismissed_at = now
                log.info("alert %r dismissed", slot.id)
        elif isinstance(event, _ShowNow):
            self._show_now(event.plugin_id, now)
        elif event == _SKIP:
            seen = self._on_screen if self._writing else None
            current = self._current
            self._skip = seen[0] if seen else None if current is None else current.id
        elif event == _REFRESH:
            self._ask_refresh(now)
        elif isinstance(event, _TryAgain):
            self._try_again(event.plugin_id, now)
        elif event == _RELOAD and self._reload is not None:
            self._load_again()

    def _load_again(self) -> None:
        try:
            new = self._load_with_time_limit()
        except Exception as error:  # noqa: BLE001 - a broken file keeps the old settings
            log.error("config not applied, the old settings keep running: %s", error)
            self._config_errors = _errors_of_exception(error)
        else:
            if new.from_last_good:
                log.error("config file can't be used; the old settings keep running")
                self._config_errors = _errors_of(new)
            else:
                self._config_errors = ()
                self._apply(new)
        if self._reloaded is not None:
            self._reloaded(self._config_errors)
            # The health report carries the result: send it at once, not up to 30 s later.
            self._next_report = -math.inf

    def _find(self, plugin_id: str) -> _Slot | None:
        """The plugin with this ID, when it is shown (switched on, with its settings)."""
        return next((slot for slot in self._slots if slot.id == plugin_id), None)

    def _show_now(self, plugin_id: str, now: float) -> None:
        slot = self._find(plugin_id)
        if slot is None:
            log.warning("show now: no plugin %r is switched on and ready to show", plugin_id)
            return
        log.info("show now: %r", slot.id)
        self._extra, self._extra_on = slot, False
        if not slot.has_image and (not slot.running or slot.lent):
            slot.due = now  # its picture first (also when it is left out after failures)

    def _ask_refresh(self, now: float) -> None:
        slot = self._current
        if slot is None:
            return
        if slot.source is not None and self._quiet is not None:
            self._refresh = self._quiet
            if not self._quiet.running:
                self._quiet.due, self._quiet.asked = now, True
        elif slot in self._slots:
            self._refresh = slot  # drawn in full when the update has finished
            if not slot.running or slot.lent:
                slot.due = now
        else:
            # A built-in one (splash screen, clock, default): draw its picture again.
            self._redraw_in_full()
            self._clean_next = True

    def _try_again(self, plugin_id: str | None, now: float) -> None:
        if plugin_id is None:
            if self._retry_at is not None:
                self._retry_at = None
                self._change = partial(self.screen.retry_now, fresh=True)
            if self._write_failures:
                self._attempted = None  # write again at once
            return
        quiet = self._quiet
        if quiet is not None and quiet.id == plugin_id and quiet.failures:
            if not quiet.running:
                quiet.due = now
            return
        slot = self._find(plugin_id)
        if slot is not None and slot.failures and (not slot.running or slot.lent):
            slot.due, slot.asked = now, True

    def _skip_turn(self, now: float) -> None:
        current = self._current
        if current is None:
            return
        if current is self._extra:
            self._end_extra()
        elif current is self._splash:
            self._starting = False  # stays while no plugin is ready to show
        elif current.level == "alert" and current in self._slots:
            current.dismissed_at = now
            log.info("alert %r dismissed (skip)", current.id)
        elif current.level == "interrupt" and current in self._slots:
            current.skipped = current.image
        else:
            self._turn_over = True

    def _end_extra(self) -> None:
        self._extra, self._extra_on, self._turn_over = None, False, True

    def _report(self, now: float) -> None:
        # Only this loop reports, so the reports stop when the loop is stuck, for example
        # in a screen write that never ends.
        if self._health is None or now < self._next_report:
            return
        since = None if self._last_written is None else now - self._last_written
        self._health(since, self._screen_state)
        self._next_report = now + limits.HEALTH_REPORT

    def _apply(self, config: Config) -> None:
        """Use a new config. Plugins whose settings did not change keep their place and image."""
        redraw = self._apply_display(config.display)
        self._schedule, self._coming = config.schedule, None
        self._look_at_schedule()
        now = self.clock.monotonic()
        old = {slot.id: slot for slot in self._slots}
        slots = []
        for found in config.plugins:
            if not found.shown or found.plugin.type == "default":
                continue
            slot = old.get(found.entry.id)
            if slot is None or redraw or not _same_plugin(slot.config, found):
                changed = _Slot(found, due=now)
                if slot is not None:
                    # Keep the old image on screen until the new one is ready, and keep
                    # what is known about its alert (e.g. that it was dismissed).
                    changed.state, changed.image = slot.state, slot.image
                    changed.alert_since, changed.dismissed_at = slot.alert_since, slot.dismissed_at
                    changed.expired, changed.reported = slot.expired, slot.reported
                    changed.picture, changed.drawn_at = slot.picture, slot.drawn_at
                    changed.error, changed.skipped = slot.error, slot.skipped
                    if redraw:
                        # The old image has the wrong size or colours. The screen keeps its
                        # picture until the new images are ready.
                        changed.state, changed.image, changed.reported = State.NOTHING, None, False
                    if slot.running:
                        changed.due, changed.waits_for = math.inf, slot
                    elif slot.waits_for is not None:  # changed twice during one update
                        changed.due, changed.waits_for = math.inf, slot.waits_for
                    if slot is self._current:
                        if self._holds(slot):
                            self._refresh = changed  # show the change, also when resting
                        self._current = changed
                    if slot is self._extra:
                        self._extra = changed
                    if slot is self._refresh:
                        self._refresh = changed
                slot = changed
            slots.append(slot)
        if self._extra is not None and self._extra not in slots:
            self._extra, self._extra_on = None, False  # switched off or removed
        self._plugins = [p for p in config.plugins if p.plugin.type != "default"]
        ids = [slot.id for slot in slots]
        if self._last_rotation is not None and self._last_rotation not in ids:
            # The plugin shown last was removed: go on after the one before it.
            old_ids = [slot.id for slot in self._slots]
            index = old_ids.index(self._last_rotation)
            before = old_ids[:index][::-1] + old_ids[index + 1 :][::-1]
            self._last_rotation = next((i for i in before if i in ids), None)
        self._slots = slots
        default = _default_config(config)
        if redraw or not _same_plugin(self._default.config, default):
            self._default = _Slot(default)
        if redraw:
            new_splash = _Slot(self._splash.config)
            if self._current is self._splash:
                self._current = new_splash  # the same turn goes on with the new picture
            self._splash = new_splash
        if redraw or (self._fallback is None) == self.display.fallback_clock:
            self._fallback = _Slot(_fallback_config()) if self.display.fallback_clock else None

    def _apply_display(self, new: DisplaySettings) -> bool:
        """Use new ``[display]`` settings; True when every plugin must draw again."""
        old = self.display
        if self._retry_at is not None:
            # Writes are paused: the change may be the fix, so try again at once.
            self._retry_at, self._attempted = None, None
            self._change = partial(self.screen.retry_now, fresh=new != old)
        if new == old:
            return False
        later = [key for key in NEXT_START if getattr(new, key) != getattr(old, key)]
        if later:
            if "type" in later or "model" in later:
                # The driver settings belong to the screen that keeps running until then.
                later += [key for key in DRIVER_SETTINGS if getattr(new, key) != getattr(old, key)]
            log.warning(
                "[display] %s changed: this applies at the next start of PaperPi",
                ", ".join(later),
            )
            new = new.model_copy(update={key: getattr(old, key) for key in later})
        if self._new_driver is not None and any(
            getattr(new, key) != getattr(old, key) for key in DRIVER_SETTINGS
        ):
            log.info("[display] changed: the screen starts again with the new settings")
            self._change = partial(self.screen.change, self._new_driver(new))
            self._redraw_in_full()
        self.display = new
        redraw = new.layout_size != old.layout_size or new.screen_mode != old.screen_mode
        if redraw or new.rotation != old.rotation:
            self._redraw_in_full()
        return redraw

    def _redraw_in_full(self) -> None:
        """The next write is a full one, also when it shows the same image."""
        self._attempted = self._shown_by = None
        self._generation += 1

    def _load_with_time_limit(self) -> Config:
        """Read the config in a thread of its own: a file that can't be read in time (e.g.
        on a network drive that does not answer) must not stop the loop. At most one such
        thread runs; while one is still reading, a new reload is not done."""
        if self._reloading is not None and self._reloading.is_alive():
            raise TimeoutError("the last reload is still reading the config")
        result: list = []

        def run() -> None:
            try:
                result.append(("ok", self._reload()))
            except BaseException as error:  # noqa: BLE001 - handed to the loop
                result.append(("error", error))

        self._reloading = threading.Thread(target=run, name="paperpi-reload", daemon=True)
        self._reloading.start()
        self._reloading.join(limits.CONFIG_RELOAD)
        if not result:
            raise TimeoutError(f"reading the config took longer than {limits.CONFIG_RELOAD:g} s")
        status, value = result[0]
        if status == "error":
            raise value
        return value

    def _start_due(self, now: float) -> None:
        times = self._update_times(now)
        for slot in self._slots:
            if times.get(slot, math.inf) <= now:
                self._start(slot, None)
            elif self._held_back(slot) and not slot.running and slot.due <= now:
                # It isn't checked now, so what it has is not known: an old song must not
                # appear when quiet hours end.
                slot.state, slot.image = State.NOTHING, None
        quiet = self._quiet
        # Its plugin may have started just now: two updates never share a storage folder.
        if quiet is not None and times.get(quiet, math.inf) <= now and not quiet.source.running:
            self._start(quiet, None)
            quiet.source.running = quiet.source.lent = True

    def _update_times(self, now: float) -> dict[_Slot, float]:
        """When each plugin that isn't updating starts its next update; a plugin that isn't
        needed is left out.

        Without a schedule that is each one's ``due``. With a schedule, a plugin is needed
        while it may be shown, and from :data:`~paperpi.limits.UPDATE_BEFORE` before a
        screen change that may show it.
        """
        # One that waits for the update of before a reload never starts early, also not after
        # Refresh or Show now: two updates never share a storage folder.
        waiting = [s for s in self._slots if not s.running and s.waits_for is None]
        if self._schedule is None:
            return {s: s.due for s in waiting}
        needed = self._needed_now()
        times = {
            s: s.due
            for s in waiting
            if s.updated is None  # once at start and after its settings changed
            or s.asked
            or s.level == "alert"
            or s in (self._extra, self._refresh)
            or s in needed
        }
        on_their_timers = set(times)
        wall = self.clock.now()
        for change, repeated, once in self._changes(wall):
            at = now + (change - wall).total_seconds()
            gate = at - limits.UPDATE_BEFORE
            for slot in (*repeated, *once):
                if slot not in waiting or slot in on_their_timers:
                    continue
                fresh = slot.updated >= gate
                if fresh and slot in once and slot.has_image:
                    continue
                # Not updated since the gate: at the gate, also when ``due`` is a little
                # later, so a `refresh` as long as `update_every` doesn't get later each time.
                # ``due`` counts from the end of its last update; here it counts from the start.
                left_out = slot.failures >= limits.FAILURES_BEFORE_LEFT_OUT
                due = slot.due - (slot.updated - slot.started)
                early = not fresh and due <= at and not left_out
                start = gate if early else max(slot.due, gate)
                times[slot] = min(start, times.get(slot, math.inf))
        quiet = self._quiet
        # Once, until it has a picture, and after Refresh. Not while its plugin updates.
        if (
            quiet is not None
            and not quiet.running
            and (quiet.image is None or quiet.asked)
            and not quiet.source.running
            and quiet.source.waits_for is None
        ):
            times[quiet] = quiet.due
        return times

    def _needed_now(self) -> list[_Slot]:
        """The plugins that may be shown in this period at any moment."""
        quiet = self._period.kind == "quiet"
        needed = [s for s in self._slots if s.level == "interrupt" and not self._held_back(s)]
        rotation = [s for s in self._order() if s.level == "rotation"]
        # Without any picture, all are tried, so there is something to show.
        if (not quiet and not self._period.update_every) or not self._rotation():
            needed += rotation
        elif quiet and self._period.quiet.note == "off":
            named = self._quiet_plugin(self._period)
            if named is not None and not named.has_image:
                needed.append(named)
        return needed

    def _changes(self, wall: datetime) -> list[tuple[datetime, list[_Slot], list[_Slot]]]:
        """The coming screen changes that may need updates first. Each with its time, the
        plugins that update on their own timers before it, and those that update once."""
        interrupts = [s for s in self._slots if s.level == "interrupt"]
        period, coming = self._period, self._coming
        changes = []
        turn = period.next_turn(wall)
        if turn is not None and (period.end is None or turn < period.end):
            changes.append((turn, interrupts, self._walk(period, self._last_rotation)))
        if coming is None:
            return changes
        if coming.kind == "quiet":
            # With the line, the quiet picture has an update of its own.
            named = self._quiet_plugin(coming) if coming.quiet.note == "off" else None
            changes.append((period.end, [], [] if named is None else [named]))
        elif coming.update_every:
            after = self._last_rotation if coming.plugins is None else None
            changes.append((period.end, interrupts, self._walk(coming, after)))
        else:
            rotation = [s for s in self._order(coming) if s.level == "rotation"]
            changes.append((period.end, interrupts + rotation, []))
        return changes

    def _walk(self, period: Period, after: str | None) -> list[_Slot]:
        """The rotation plugins that may be next in a window with ``update_every``: in the
        order they take turns, up to the first one that has a picture."""
        slots = self._order(period)
        names = [s.id for s in slots]
        start = names.index(after) + 1 if after in names else 0
        found = []
        for slot in slots[start:] + slots[:start]:
            if slot.level == "rotation":
                found.append(slot)
                if slot.has_image:
                    break
        return found

    def _held_back(self, slot: _Slot) -> bool:
        """An interrupt plugin that may not be shown now, because of the quiet hours."""
        return (
            self._period.kind == "quiet"
            and slot.level == "interrupt"
            and not _shown_in_quiet_hours(slot)
        )

    def _start(self, slot: _Slot, status: PluginsStatus | None) -> None:
        slot.running, slot.asked, slot.started = True, False, self.clock.monotonic()
        slot.status = status
        found = slot.config
        width, height = self.display.layout_size
        storage = self.state_dir / "plugins" / found.folder_name
        mode = self.display.screen_mode
        if slot.source is not None:
            end, place = slot.key[1], slot.key[3]
            slot.add_note = partial(
                add_note, size=(width, height), mode=mode, text=note_text(end), place=place
            )
            height -= strip_height(width, height)
        context = Context(found.settings, width, height, mode, storage, found.layout, status)
        self.executor.submit(self._job, slot, context)

    def _job(self, slot: _Slot, context: Context) -> None:
        """Runs in a worker thread: one update, then hand the result to the loop."""
        try:
            # Only PaperPi may read the plugins' files: they may hold e.g. downloaded tokens.
            context.storage.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            context.storage.mkdir(mode=0o700, exist_ok=True)
            context = dataclasses.replace(context, low_disk=self._low_disk.check())
            result = self._update(slot.config.plugin.type, context, slot.config.entry.time_limit)
            if slot.add_note is not None and result.image is not None:
                result = dataclasses.replace(result, image=slot.add_note(result.image))
            event = _Finished(slot, result, None)
        except Exception as error:  # noqa: BLE001 - every failure is handled the same way
            event = _Finished(slot, None, error)
        self._clean(slot, context.storage)
        self._events.put(event)

    def _clean(self, slot: _Slot, folder: Path) -> None:
        """Runs in a worker thread, after an update: apply the plugin's storage limits."""
        now = self.clock.monotonic()
        last = self._cleaned.get(folder)
        if self._stopping or (last is not None and now - last < limits.STORAGE_CLEAN_EVERY):
            return  # when stopping: cleaned at the next start anyway
        self._cleaned[folder] = now
        try:
            # Here, not in the plugin process: also after a failed or stopped update.
            clean(folder, slot.config.storage_mb, slot.config.storage_days)
        except Exception as error:  # noqa: BLE001 - a clean-up problem never stops updates
            log.warning("cleaning the folder of %r failed: %s", slot.id, error)

    def _finished(self, event: _Finished, now: float) -> None:
        slot = event.slot
        slot.running = False
        if slot.source is not None:
            self._quiet_finished(event, now)
            return
        if slot is self._default:
            if event.error is not None:
                log.error("the default plugin failed: %s", event.error)
            else:
                slot.state, slot.image = event.result.state, event.result.image
            return
        if slot is self._splash:
            slot.due, slot.reported = now + slot.config.refresh, True
            if event.error is not None:
                log.error("the splash screen failed: %s; showing the plugins", event.error)
                slot.state, slot.image, self._starting = State.NOTHING, None, False
            else:
                slot.state, slot.image = event.result.state, event.result.image
            return
        if slot is self._fallback:
            if event.error is not None:
                log.error("the fallback clock failed: %s", event.error)
                slot.due = now + slot.config.refresh
            else:
                slot.state, slot.image = event.result.state, event.result.image
                slot.due = self._next_update(slot, now)
            return
        if slot not in self._slots:
            # Removed or changed while it was updating. A changed one can start now.
            self._release(slot, now)
            return
        slot.reported, slot.updated = True, now
        refreshed = slot is self._refresh
        if refreshed:
            self._refresh = None
        if event.error is not None:
            slot.failures += 1
            slot.error = str(event.error)
            slot.state, slot.image = State.NOTHING, None
            self._extra_without_picture(slot)
            if slot.failures >= limits.FAILURES_BEFORE_LEFT_OUT:
                slot.due = now + limits.LEFT_OUT
                log.warning(
                    "plugin %r failed %d times in a row; left out for %g minutes: %s",
                    slot.id,
                    slot.failures,
                    limits.LEFT_OUT / 60,
                    event.error,
                )
            else:
                slot.due = self._next_update(slot, now)
                log.warning("plugin %r failed: %s", slot.id, event.error)
            return
        slot.failures, slot.error = 0, None
        if slot is self._current and self._write_failures:
            self._attempted = None  # the last screen write failed: try again with this update
        slot.state = event.result.state
        slot.image = None if slot.state is State.NOTHING else event.result.image
        slot.due = self._next_update(slot, now)
        if slot.has_image:
            slot.picture, slot.drawn_at = slot.image, self.clock.now()
            if slot.skipped is not None and not _same_image(slot.image, slot.skipped):
                slot.skipped = None  # e.g. the next song
            if refreshed and slot is self._current:
                self._redraw_in_full()
                self._clean_next = True
        else:
            slot.skipped = None
            self._extra_without_picture(slot)
        if slot.level == "alert":
            if not slot.has_image:
                slot.alert_since = slot.dismissed_at = None
                slot.expired = False
            elif slot.alert_since is None:
                slot.alert_since = now  # a new alert

    def _release(self, old: _Slot, now: float) -> None:
        """The plugins that waited for the update of ``old`` can start theirs."""
        for waiting in self._slots:
            if waiting.waits_for is old:
                waiting.waits_for, waiting.due = None, now

    def _quiet_finished(self, event: _Finished, now: float) -> None:
        """An update for the quiet picture has finished. A picture it has is kept when a
        later one (after Refresh) fails or finds nothing."""
        slot = event.slot
        slot.source.running = slot.source.lent = False
        self._release(slot.source, now)
        if slot is not self._quiet:
            return  # made anew while it was updating
        slot.reported = True
        refreshed = slot is self._refresh
        if refreshed:
            self._refresh = None
        slot.due = self._next_update(slot, now)
        if event.error is not None:
            slot.failures += 1
            slot.error = str(event.error)
            if slot.failures >= limits.FAILURES_BEFORE_LEFT_OUT:
                slot.due = now + limits.LEFT_OUT
            log.warning("plugin %r failed (quiet hours): %s", slot.id, event.error)
            return
        slot.failures, slot.error = 0, None
        if slot is self._current and self._write_failures:
            self._attempted = None
        if event.result.state is State.NOTHING:
            return
        slot.state, slot.image = event.result.state, event.result.image
        if refreshed and slot is self._current:
            self._redraw_in_full()
            self._clean_next = True

    def _extra_without_picture(self, slot: _Slot) -> None:
        if slot is self._extra and not self._extra_on:
            log.warning("show now: %r has no picture to show", slot.id)
            self._extra = None

    def _next_update(self, slot: _Slot, now: float) -> float:
        refresh = slot.config.refresh
        if not slot.config.plugin.refresh_on_minute:
            return now + refresh
        # Line up with the clock: just after the next multiple of `refresh` since midnight,
        # so a 60 s clock updates at second 1 of every minute.
        wall = self.clock.now()
        midnight = wall.replace(hour=0, minute=0, second=0, microsecond=0)
        since = (wall - midnight).total_seconds() - limits.ON_THE_MINUTE_DELAY
        return now + refresh - since % refresh

    def _alert_active(self, slot: _Slot, now: float) -> bool:
        if slot.alert_since is None or slot.expired or not slot.has_image:
            return False
        if now - slot.alert_since >= slot.config.entry.alert_max_time:
            slot.expired = True
            log.warning(
                "alert %r was active for %g hours and was dismissed",
                slot.id,
                slot.config.entry.alert_max_time / 3600,
            )
            return False
        if slot.dismissed_at is not None:
            return now - slot.dismissed_at >= slot.config.entry.alert_reminder
        return True

    def _show(self, now: float) -> None:
        """Choose what is on screen, and write it when it changed."""
        if self._writing:
            return  # decided again when the write has finished
        if self._retry_at is not None and now >= self._retry_at:
            self._retry_at = None
            self._attempted = None  # the screen watchdog allows a new try
        if self._write_again is not None and now >= self._write_again:
            self._write_again = self._attempted = None
        if self._skip is not None:
            if self._current is not None and self._current.id == self._skip:
                self._skip_turn(now)
            self._skip = None
        chosen, new_turn = self._choose(now)
        if chosen is None:
            return
        if not new_turn and self._near_end_of_turn(now):
            # The next plugin takes over before this image would be finished drawing.
            return
        takes_turns = chosen in self._slots or chosen is self._quiet
        if self._period.kind == "quiet" and chosen.level == "rotation":
            if takes_turns and chosen is not self._extra:
                self._turn = self._period.turn(self.clock.now())  # the quiet picture is up
        if not new_turn and self._attempted is not None and self._holds(chosen):
            return  # a new image waits for the next change the schedule allows
        if new_turn and takes_turns and chosen is not self._extra:
            if chosen.level == "rotation":
                self._turn = self._period.turn(self.clock.now())
        if chosen.level == "rotation" and takes_turns and chosen is not self._extra:
            self._last_rotation = chosen.id
        self._current = chosen
        paused = self._retry_at is not None
        if not paused and (
            self._attempted is None or not _same_image(chosen.image, self._attempted)
        ):
            self._write(chosen, new_turn, now)
        elif new_turn:
            self._turn_start = now

    def _choose(self, now: float) -> tuple[_Slot | None, bool]:
        """The plugin to show, and whether a new turn starts."""
        wait_until, self._wait_until = self._wait_until, None
        self._quiet_wait = None
        extra = self._choose_extra(now)
        if extra is not None:
            return extra
        if self._starting or not self._slots:
            chosen = self._choose_splash(now)
            if chosen is not None:
                return chosen
        over, self._turn_over = self._turn_over, False
        current = None if over else self._current
        alerts = [s for s in self._slots if s.level == "alert" and self._alert_active(s, now)]
        if alerts:
            return self._take_turns(alerts, now, current)
        chosen, new_turn = self._choose_without_alert(now, current, over)
        if self._quiet_wait is not None:
            self._turn_over = over  # for the choice made when the picture is there
        if new_turn and self._must_wait(chosen, now):
            if not chosen.running:
                chosen.asked = True
            if wait_until is None:
                wait_until = now + limits.UPDATE_BEFORE
            if self._current is not None and self._current.source is not None:
                wait_until = now  # quiet hours are over: their line may not stay up
            if now < wait_until:
                self._wait_until = wait_until
                self._turn_over = over  # for the choice made when the picture is there
                return None, False
            self._refresh = chosen  # long enough: the old one, and the new one when it's there
        return chosen, new_turn

    def _must_wait(self, slot: _Slot | None, now: float) -> bool:
        """The schedule would keep the picture of ``slot`` until a later turn, and it is
        old: it is updated first."""
        if slot not in self._slots or slot.level != "rotation":
            return False
        if self._period.kind == "quiet":
            if self._quiet is not None:
                return False  # the quiet picture has its own update and wait
            if self._turn == self._period.turn(self.clock.now()):
                return False  # the quiet picture was on screen already, e.g. before music
        elif not self._period.update_every:
            return False
        recent = slot.updated is not None and now - slot.updated <= 2 * limits.UPDATE_BEFORE
        return (slot.due <= now or (slot.running and not slot.lent)) and not recent

    def _choose_without_alert(
        self, now: float, current: _Slot | None, over: bool
    ) -> tuple[_Slot | None, bool]:
        """The interrupt, rotation or built-in plugin to show, and whether a new turn starts."""
        interrupts = [s for s in self._slots if s.level == "interrupt" and _interrupting(s)]
        if self._period.kind == "quiet":
            awake = [s for s in interrupts if _shown_in_quiet_hours(s)]
            if awake:
                return self._take_turns(awake, now, current)
            return self._choose_quiet(now, current)
        if interrupts:
            return self._take_turns(interrupts, now, current)
        if self._period.window is not None:
            chosen = self._choose_window(current)
            if chosen is not None:
                return chosen
        rotation = self._rotation()
        if rotation:
            if current not in rotation:
                # Back from an interrupt or an extra turn, after Skip, or the plugin on
                # screen has nothing now: go on with the next plugin after the one shown last.
                chosen = self._next(rotation, self._last_rotation)
                if over and chosen is self._current and len(rotation) > 1:
                    chosen = self._next(rotation, chosen.id)  # it just had its turn
                return chosen, True
            return self._take_turns(rotation, now, current)
        return self._choose_idle(now), True

    def _order(self, period: Period | None = None) -> list[_Slot]:
        """The plugins that may take turns now (or in ``period``), in order: a window's list,
        else all of them."""
        names = (period or self._period).plugins
        if names is None:
            return self._slots
        found = {s.id: s for s in self._slots}
        return [found[name] for name in names if name in found]

    def _rotation(self) -> list[_Slot]:
        """The rotation plugins with something to show, in the order they take turns."""
        return [s for s in self._order() if s.level == "rotation" and s.has_image]

    def _holds(self, slot: _Slot) -> bool:
        """The schedule keeps the picture of ``slot`` as it is until its next turn."""
        if slot is self._extra or slot.level == "alert":
            return False
        if self._period.kind == "quiet":
            return not _shown_in_quiet_hours(slot)
        return bool(self._period.update_every) and slot.level == "rotation" and slot in self._slots

    def _choose_window(self, current: _Slot | None) -> tuple[_Slot | None, bool] | None:
        """In a window: the first plugin of its list at the start, and each ``update_every``
        the next one. ``None``: as without a schedule."""
        period = self._period
        turn = period.turn(self.clock.now())
        rotation = self._rotation()
        if period.plugins is not None and (self._turn is None or self._turn[:-1] != turn[:-1]):
            return (rotation[0], True) if rotation else None
        if not period.update_every or current is None or current not in self._order():
            return None
        if current.level != "rotation":
            return None
        if self._turn == turn:
            # Its picture stays, also when its last update failed or found nothing.
            return (current, False) if current.has_image else (None, False)
        return (self._next(rotation, current.id), True) if rotation else None

    def _choose_quiet(self, now: float, current: _Slot | None) -> tuple[_Slot | None, bool]:
        """In quiet hours, without an alert or an interrupt that may be shown: one picture,
        drawn once. The plugin the schedule names, else the rotation plugin shown last.

        With the line that says when quiet hours end, that picture is :attr:`_quiet`. Until
        it has one, the screen is kept as it is for a while, then chosen as without the line.
        """
        quiet, failed = self._quiet, False
        if quiet is not None:
            if quiet.has_image:
                return quiet, quiet is not current
            if not quiet.reported and now < quiet.wait_end:
                self._quiet_wait = quiet.wait_end
                return None, False
            failed = quiet.reported
        named = self._quiet_plugin(self._period)
        # After a failed update the named plugin's older picture is not brought back.
        if named is not None and named.has_image and not failed:
            started = self._turn is not None and self._turn == self._period.turn(self.clock.now())
            return named, named is not current or not started
        if current in self._slots and current.level == "rotation":
            return (current, False) if current.has_image else (None, False)
        last = self._shown_last()
        if last is not None:
            return last, True
        if current is not None and current in (self._fallback, self._default):
            return current, False
        return self._choose_idle(now), True

    def _quiet_plugin(self, period: Period) -> _Slot | None:
        """The rotation plugin that the quiet hours ``period`` name, when it is shown."""
        name = period.quiet.plugin
        named = None if name is None else self._find(name)
        return named if named is not None and named.level == "rotation" else None

    def _choose_extra(self, now: float) -> tuple[_Slot, bool] | None:
        """Show now: the extra turn, or ``None`` when there is none (or it just ended)."""
        slot = self._extra
        if slot is None:
            return None
        if self._extra_on:
            if (
                slot is self._current
                and slot.has_image
                and now - self._turn_start < slot.config.entry.display_time
            ):
                return slot, False
            self._end_extra()
            return None
        if not slot.has_image:
            return None  # waiting for its picture
        self._extra_on = True
        self._starting = False  # it ends the splash screen at start
        return slot, True

    def _choose_splash(self, now: float) -> tuple[_Slot | None, bool] | None:
        """The splash screen at start, or while no plugin is ready to show; ``None`` when
        it is not (or no longer) shown."""
        splash = self._splash
        if not splash.running and (not splash.reported or splash.due <= now):
            self._start(splash, None)  # its first image, or a new one every hour
        if not splash.has_image:
            # Its first image comes first; after a failure, on with the plugins.
            return (None, False) if splash.running and not splash.reported else None
        if self._current is not splash:
            if splash.running:
                return None, False  # back after a while: never show an old address
            return splash, True
        if not self._slots:
            return splash, False  # until a plugin is ready to show
        if now - self._turn_start < self.display.splash_time:
            return splash, False
        self._starting = False
        return None

    def _take_turns(
        self, group: list[_Slot], now: float, current: _Slot | None
    ) -> tuple[_Slot, bool]:
        """Keep ``current`` on screen until its turn is over, then the next one in ``group``."""
        if current not in group:
            return group[0], True
        if now - self._turn_start < current.config.entry.display_time:
            return current, False
        return self._next(group, current.id), True

    def _next(self, group: list[_Slot], after: str | None) -> _Slot:
        """The first plugin in ``group`` after the one called ``after``, in the order they
        take turns."""
        slots = self._slots if group[0].level != "rotation" else self._order()
        names = [s.id for s in slots]
        start = names.index(after) + 1 if after in names else 0
        order = slots[start:] + slots[:start]
        return next(s for s in order if s in group)

    def _choose_idle(self, now: float) -> _Slot | None:
        """No plugin has anything to show.

        When plugins fail, or none is ready to show (and the splash screen failed): the
        ``default`` plugin, which says so.
        Otherwise (e.g. only a music plugin, and no music) the fallback clock, so the screen
        still changes every minute and can be told apart from a broken one.
        """
        counted = self._slots
        if self._schedule is not None:
            # The others are not tried again now, so an old failure would stay.
            needed = self._needed_now()
            counted = [s for s in self._slots if s.level == "alert" or s in needed]
        failing = sum(1 for s in counted if s.failures)
        if failing or not self._slots:
            status = PluginsStatus(failing, len(self._slots))
            default = self._default
            if not default.running and default.status != status:
                self._start(default, status)
            return default if default.has_image else None
        clock = self._fallback
        if clock is None or not all(s.reported for s in self._slots):
            return None  # switched off, or still starting: keep the screen as it is
        if clock.due <= now:
            # Its picture is out of date (it is only updated while it is needed): never
            # show a wrong time, wait for the new one.
            if not clock.running:
                self._start(clock, None)
            return None
        return clock if clock.has_image else None

    def _near_end_of_turn(self, now: float) -> bool:
        current = self._current
        if current is None or current.level != "rotation" or current not in self._slots:
            return False
        if self._holds(current):
            return False
        others = self._rotation()
        if others == [current]:
            return False  # it gets another turn, so there is no next plugin to wait for
        left = self._turn_start + current.config.entry.display_time - now
        return left <= self.write_seconds

    @property
    def _screen_state(self) -> str | None:
        if self._retry_at is not None:
            return "paused"
        if self._write_failures:
            return "failing"
        return None if self._last_written is None else "ok"

    def _write(self, chosen: _Slot, new_turn: bool, now: float) -> None:
        image = chosen.image
        self._attempted = image
        self._sending = (chosen.id, image)
        self._writing = True
        rotation = self.display.rotation
        # Rotation turns the picture clockwise.
        image = image.rotate(-rotation, expand=True) if rotation else image
        # A screen without fast writes has no leftovers to clean: every write is full.
        every = self.display.clean_every if self.display.fast_writes else 0
        # After Refresh; not when another plugin's turn has started since.
        refresh = self._clean_next and not new_turn
        due = bool(every) and now - self._last_clean >= every
        if self._period.kind == "quiet" and self._last_clean > -math.inf:
            due = False  # no flashing in quiet hours: done at the first write after it
        clean = refresh or due
        self._clean_next = False
        fast = not clean and self._shown_by == chosen.id
        change, self._change = self._change, None
        job = (self.clock.monotonic(), new_turn, chosen.id, fast, clean, change, self._generation)
        self.writer.submit(self._write_job, image, *job)

    def _write_job(
        self,
        image: Image.Image,
        start: float,
        new_turn: bool,
        plugin_id: str,
        fast: bool,
        clean: bool,
        change: Callable[[], None] | None,
        generation: int,
    ) -> None:
        """Runs in the writer thread: one screen write, then hand the result to the loop."""
        cleared = False
        try:
            if change is not None:
                change()
            if clean:
                self.screen.clear()
                cleared = True
            self.screen.write(image, fast=fast)
            error = None
        except Exception as failed:  # noqa: BLE001 - handled in the loop
            error = failed
        seconds = self.clock.monotonic() - start
        written = _Written(seconds, error, new_turn, plugin_id, cleared, generation=generation)
        self._events.put(written)

    def _check_job(self, start: float) -> None:
        """Runs in the writer thread at start: start the screen, to check that it answers."""
        try:
            self.screen.check()
            error = None
        except Exception as failed:  # noqa: BLE001 - handled in the loop
            error = failed
        self._events.put(_Written(self.clock.monotonic() - start, error, False, check=True))

    def _written(self, event: _Written, now: float) -> None:
        self._writing = False
        if isinstance(event.error, ScreenStuck):
            raise event.error  # only a restart of PaperPi can help
        if event.check:
            if event.error is None:
                log.info("the screen answers")
                return
            log.error("the screen does not answer at start: %s; PaperPi keeps running", event.error)
            self._write_failures += 1
            if isinstance(event.error, ScreenResting):
                self._retry_at = now + event.error.wait
            return
        if event.new_turn:
            # The turn starts once it is on screen, or once the try has failed: otherwise a
            # failing screen would hand the turn on again and again without waiting.
            self._turn_start = now
        if event.cleared:
            self._last_clean = now
        if event.error is not None:
            self._write_failures += 1
            self._shown_by = None  # what is on screen is not known now
            if event.cleared:
                self._attempted = None  # the screen is blank now: try again soon
            if isinstance(event.error, ScreenResting):
                self._retry_at = now + event.error.wait
            elif self._current is not None and self._holds(self._current):
                self._write_again = now + limits.HELD_WRITE_RETRY  # the next turn may be far away
            # Logged once; the same failure again and again would fill the log.
            level = logging.ERROR if self._write_failures == 1 else logging.DEBUG
            log.log(level, "screen write failed: %s", event.error)
            return
        if self._write_failures:
            log.warning("screen writes work again, after %d failed", self._write_failures)
            self._write_failures = 0
        self._retry_at = self._write_again = None
        self._last_written = now
        self._on_screen = self._sending
        self.write_seconds = event.seconds
        if event.generation == self._generation:
            self._shown_by = event.plugin_id

    def _summarize(self, now: float) -> Summary:
        wall = self.clock.now()

        def at(t: float | None) -> datetime | None:
            return None if t is None or not math.isfinite(t) else wall + timedelta(seconds=t - now)

        # What people see: the last write that worked (a write may be running, or failing).
        shown_id, picture = self._on_screen or (None, None)
        current = self._current
        on_turn = current is not None and current.id == shown_id
        upcoming = self._upcoming(now, shown_id)
        shows_at = {slot.id: at(t) for slot, t in upcoming}
        slots = {slot.id: slot for slot in self._slots}
        plugins = []
        for found in self._plugins:
            plugin_id = found.entry.id
            slot = slots.get(plugin_id)
            # The slot that says how its updates go: in quiet hours that of the quiet picture.
            updates = slot
            if self._quiet is not None and self._quiet.id == plugin_id and self._quiet.failures:
                updates = self._quiet
            if found.missing:
                status = "needs_settings"
            elif slot is None:
                status = "off"
            elif plugin_id == shown_id:
                status = "on_screen"
            elif updates.failures >= limits.FAILURES_BEFORE_LEFT_OUT and not updates.has_image:
                status = "paused"
            elif plugin_id in shows_at:
                status = "next" if plugin_id == upcoming[0][0].id else "rotation"
            elif slot.has_image and (
                slot.dismissed_at is not None or slot.expired or slot.skipped is not None
            ):
                status = "dismissed"
            elif (
                self._held_back(slot)
                or slot.has_image
                and (
                    (self._period.kind == "quiet" and slot.level == "rotation")
                    or (slot.level == "rotation" and slot not in self._order())
                )
            ):
                status = "resting"
            elif slot.has_image:
                status = "rotation"  # also alerts or interrupts that take turns
            else:
                status = "waiting"
            paused = status == "paused" and not updates.running
            plugins.append(
                PluginSummary(
                    plugin_id,
                    status,
                    picture=None if slot is None else slot.picture,
                    drawn_at=None if slot is None else slot.drawn_at,
                    shows_at=shows_at.get(plugin_id),
                    # In the past when the schedule doesn't need it now.
                    paused_until=at(updates.due) if paused and updates.due > now else None,
                    error=None if updates is None else updates.error,
                    missing=found.missing,
                )
            )
        return Summary(
            on_screen=shown_id,
            since=at(self._turn_start) if on_turn else None,
            picture=picture,
            extra=on_turn and current is self._extra and self._extra_on,
            alert=on_turn and current.level == "alert" and current in self._slots,
            next=upcoming[0][0].id if upcoming else None,
            next_at=at(upcoming[0][1]) if upcoming else None,
            screen=self._screen_state,
            screen_retry_at=at(self._retry_at),
            written_at=at(self._last_written),
            plugins=tuple(plugins),
            quiet_until=self._period.end if self._period.kind == "quiet" else None,
            config_errors=self._config_errors,
        )

    def _upcoming(self, now: float, shown_id: str | None) -> list[tuple[_Slot, float]]:
        """The plugins in the order they come next, each with about when its turn starts.
        First the plugin being written (or failing to be), when it is not ``shown_id``; then
        the rotation. Only that first one while an alert or interrupt has its turn: when it
        ends is not known."""
        current = self._current
        if current is None:
            return []
        listed = current in self._slots or current is self._quiet
        first = [(current, now)] if current.id != shown_id and listed else []
        rotation = self._rotation()
        extra = current is self._extra and self._extra_on
        if self._period.kind == "quiet":
            return first
        if not rotation or (current in self._slots and current.level != "rotation" and not extra):
            return first
        if current in rotation or extra:
            end = self._turn_start + current.config.entry.display_time
        elif current is self._splash and self._starting:
            end = self._turn_start + self.display.splash_time
        else:
            end = now
        if first:
            end = now + current.config.entry.display_time  # its turn starts when it is written
        wall = self.clock.now()
        every, change = self._period.update_every, self._period.next_turn(wall)
        if change is not None and not extra:
            end = now + (change - wall).total_seconds()
        after = current.id if current in rotation and not extra else self._last_rotation
        slots = self._order()
        names = [s.id for s in slots]
        start = names.index(after) + 1 if after in names else 0
        order = [s for s in slots[start:] + slots[:start] if s in rotation]
        if len(order) > 1:
            # It just had its turn (or has it now).
            order = [s for s in order if s is not current and s.id != shown_id] or order
        times = first
        for slot in order:
            if slot is not current or not first:
                times.append((slot, max(end, now)))
            end += every or slot.config.entry.display_time
        return times

    def _wait_time(self, now: float) -> float | None:
        """Seconds until something is due; ``None`` when only an event can change anything."""
        updates = list(self._update_times(now).values())
        times = list(updates)
        if self._schedule is not None:
            wall = self.clock.now()
            times.append(now + limits.SCHEDULE_CHECK)
            for change in (self._period.end, self._period.next_turn(wall)):
                if change is not None:
                    times.append(now + (change - wall).total_seconds())
            if self._quiet is None and self._coming_quiet() is not None:
                left = (self._period.end - wall).total_seconds()
                times.append(now + left - limits.UPDATE_BEFORE)
        if self._health is not None:
            times.append(self._next_report)
        if self._writing:
            # Nothing is chosen during a write; only updates and reports can be due.
            if any(t <= now for t in updates):
                return 0  # e.g. needed for the turn after the one being written
            later = [t for t in times if now < t < math.inf]
            return min(later) - now if later else None
        if self._retry_at is not None:
            times.append(self._retry_at)
        if self._write_again is not None:
            times.append(self._write_again)
        if self._wait_until is not None:
            times.append(self._wait_until)
        if self._quiet_wait is not None:
            times.append(self._quiet_wait)
        if any(t <= now for t in times):
            return 0  # something came due while the screen was being written
        if self._current is not None:
            times.append(self._turn_start + self._current.config.entry.display_time)
            if self._current is self._fallback and not self._fallback.running:
                times.append(self._fallback.due)
            if self._current is self._splash and self._starting:
                times.append(self._turn_start + self.display.splash_time)
        if (self._current is self._splash or not self._slots) and not self._splash.running:
            times.append(self._splash.due)  # a new picture, or a new try after a failure
        for slot in self._slots:
            if slot.alert_since is not None and not slot.expired:
                times.append(slot.alert_since + slot.config.entry.alert_max_time)
                if slot.dismissed_at is not None:
                    times.append(slot.dismissed_at + slot.config.entry.alert_reminder)
        later = [t for t in times if now < t < math.inf]
        if not later:
            return None
        return min(later) - now


#: What the log calls each kind of period in the schedule.
_PERIODS = {"normal": "plugins take turns as usual", "window": "a window", "quiet": "quiet hours"}


def _run_update(plugin_type: str, context: Context, time_limit: float) -> UpdateResult:
    return run_update(plugin_type, context, time_limit=time_limit)


def _default_config(config: Config) -> PluginConfig:
    """The ``default`` block from the config, or one with the default settings."""
    for found in config.plugins:
        if found.plugin.type == "default":
            return found
    plugin = plugins.load("default")
    # Its own storage folder: a [[plugin]] block can't have an ID starting with "built-in".
    entry = PluginEntry(id="built-in-default", type="default")
    return PluginConfig(entry, plugin.settings(), plugin)


def _fallback_config() -> PluginConfig:
    """The fallback clock: basic_clock with one small line of time and date."""
    plugin = plugins.load("basic_clock")
    entry = PluginEntry(id="built-in-clock", type="basic_clock", layout="small")
    return PluginConfig(entry, plugin.settings(), plugin)


def _splash_config(web_port: int) -> PluginConfig:
    """The splash screen shown at start, and while no plugin is ready to show. It shows the
    web interface's address, with the port the web interface started with."""
    plugin = plugins.load("splash_screen")
    # Its time on screen comes from [display] splash_time, not from display_time. A short
    # time limit: while its first picture is drawn, the screen waits for it.
    entry = PluginEntry(id="built-in-splash", type="splash_screen", time_limit=30)
    return PluginConfig(entry, plugin.settings(port=web_port), plugin)


def _interrupting(slot: _Slot) -> bool:
    """An interrupt plugin has something to show, and it was not skipped."""
    return slot.has_image and slot.skipped is None


def _shown_in_quiet_hours(slot: _Slot) -> bool:
    """An interrupt plugin that may be shown in quiet hours."""
    return slot.level == "interrupt" and slot.config.show_in_quiet_hours


def _same_plugin(a: PluginConfig, b: PluginConfig) -> bool:
    return a.entry == b.entry and a.settings == b.settings and a.plugin.type == b.plugin.type


def _same_image(a: Image.Image, b: Image.Image) -> bool:
    if a is b:
        return True
    if a.size != b.size or a.mode != b.mode:
        return False
    return ImageChops.difference(a, b).getbbox() is None


def _errors_of(config: Config) -> tuple[str, ...]:
    """Why the config file could not be used (empty when it could)."""
    if not config.from_last_good:
        return ()
    return tuple(str(p) for p in config.errors) or ("the config file can't be used",)


def _errors_of_exception(error: Exception) -> tuple[str, ...]:
    """Why loading the config failed: the errors of a :class:`ConfigError` (not its
    warnings), or the text of another exception."""
    if isinstance(error, ConfigError):
        found = tuple(str(p) for p in error.problems if p.level == "error")
    else:
        found = tuple(filter(None, str(error).split("\n")))
    return found or (type(error).__name__,)
