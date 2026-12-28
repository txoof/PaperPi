"""The schedule on the web interface: the overview on the Screen & system page, and the
quiet time form of the Change schedule page.

- :func:`overview` reads the ``[schedule]`` part of the config file and says it twice: as a
  week of bars (:meth:`~paperpi.schedule.Schedule.at` decides what each part of a day is,
  so a window wins over quiet time) and in words, with what applies now.
- :func:`quiet_form` gives the form's values, and :func:`with_quiet` checks the sent form
  and writes it into ``[schedule.quiet]`` (:func:`config_file.set_quiet`). Windows are
  written in the config file by hand.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

from pydantic import TypeAdapter, ValidationError

from .. import config, plugins
from ..config import folder_name
from ..schedule import DAYS, ClockTime, QuietTime, Schedule
from . import config_file, system
from .plugins import listed

#: Replaced by tests.
clock = datetime.now
DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
#: A week to draw, from its Monday. The real date does not change what a day looks like.
_MONDAY = date(2001, 1, 1)
_DAY = 24 * 60


@dataclass(frozen=True)
class Segment:
    """A part of one day's bar."""

    start: int
    """Minutes since midnight."""
    end: int
    kind: str
    """``normal``, ``quiet`` or ``window``."""
    number: int | None = None
    """The window's place in the file, counted from 1."""


@dataclass(frozen=True)
class Line:
    """The schedule in words: one line about quiet time, a window or the other times."""

    kind: str
    number: int | None
    title: str
    text: str


@dataclass(frozen=True)
class Overview:
    broken: bool = False
    """The file has an error, so the schedule can't be shown."""
    week: tuple[tuple[str, tuple[Segment, ...]], ...] = ()
    """(days, the parts of each of those days); empty without a schedule."""
    lines: tuple[Line, ...] = ()
    now: str = ""


def overview(text: str, now: datetime) -> Overview:
    """What the Screen & system page shows of the schedule in the config file ``text``."""
    try:
        found = config.parse(text)
    except config.ConfigError:
        return Overview(broken=True)
    schedule = found.schedule
    if schedule is None or (schedule.quiet is None and not schedule.windows):
        return Overview()
    week = _week(schedule)
    names = {folder_name(row.id): row.name for row in reversed(listed(text).rows) if row.id}

    def name(plugin_id: str) -> str:
        return names.get(folder_name(plugin_id), plugin_id)

    # The others are never shown by the schedule, e.g. a plugin that is switched off.
    turns = {
        folder_name(p.entry.id)
        for p in found.plugins
        if p.shown and p.level == "rotation" and p.plugin.type != "default"
    }

    lines = []
    quiet = schedule.quiet
    if quiet is not None:
        named = quiet.plugin and folder_name(quiet.plugin) in turns
        stays = name(quiet.plugin) if named else "the plugin shown last"
        when = f"{_times(quiet)}, every day; {stays} stays up"
        lines.append(Line("quiet", None, "Quiet time", when))
    for number, window in enumerate(schedule.windows, 1):
        days = _days([DAYS.index(day) for day in window.days])
        who = "all plugins"
        if window.plugins != "all":
            shown = [name(i) for i in window.plugins if folder_name(i) in turns]
            who = ", ".join(shown) or "no plugin that takes turns"
        when = f"{_times(window)}, {'every day' if days == 'Every day' else days}"
        text_ = f"{when}; {who}; {_every(window.update_every)}"
        lines.append(Line("window", number, f"Window {number}", text_))
    if any(part.kind == "normal" for _, parts in week for part in parts):
        lines.append(Line("normal", None, "Other times", "every plugin takes turns"))
    return Overview(week=week, lines=tuple(lines), now=_now(schedule, now))


def _week(schedule: Schedule) -> tuple[tuple[str, tuple[Segment, ...]], ...]:
    spans = [*schedule.windows, *([schedule.quiet] if schedule.quiet else [])]
    edges = {0, _DAY}
    edges |= {t.hour * 60 + t.minute for span in spans for t in (span.start, span.end)}
    grouped: list[tuple[list[int], tuple[Segment, ...]]] = []
    for day in range(7):
        midnight = datetime.combine(_MONDAY + timedelta(days=day), time())
        parts: list[Segment] = []
        ordered = sorted(edges)
        for start, end in zip(ordered, ordered[1:], strict=False):
            period = schedule.at(midnight + timedelta(minutes=start))
            number = _number(schedule, period.window)
            last = parts[-1] if parts else None
            if last is not None and (last.kind, last.number) == (period.kind, number):
                parts[-1] = Segment(last.start, end, last.kind, number)
            else:
                parts.append(Segment(start, end, period.kind, number))
        if grouped and grouped[-1][1] == tuple(parts):
            grouped[-1][0].append(day)
        else:
            grouped.append(([day], tuple(parts)))
    return tuple((_days(days), parts) for days, parts in grouped)


def _number(schedule: Schedule, window: Any) -> int | None:
    return next((n for n, w in enumerate(schedule.windows, 1) if w is window), None)


def _days(days: Sequence[int]) -> str:
    """Days of the week (0 = Monday) in words: "Every day", "Mon–Fri", "Mon, Wed"."""
    if len(set(days)) == 7:
        return "Every day"
    runs: list[list[int]] = []
    for day in sorted(set(days)):
        if runs and day == runs[-1][-1] + 1:
            runs[-1].append(day)
        else:
            runs.append([day])
    return ", ".join(
        DAY_NAMES[run[0]] + (f"–{DAY_NAMES[run[-1]]}" if len(run) > 1 else "") for run in runs
    )


def _times(span: Any) -> str:
    return f"{span.start:%H:%M} to {span.end:%H:%M}"


def _every(seconds: float | None) -> str:
    if seconds is None:
        return "normal turns"
    for size, unit in ((3600, "hour"), (60, "minute"), (1, "second")):
        if seconds % size == 0 or size == 1:
            count = f"{seconds / size:g}"
            return f"every {unit}" if count == "1" else f"every {count} {unit}s"


def _now(schedule: Schedule, now: datetime) -> str:
    period = schedule.at(now)
    what = {"quiet": "quiet time", "normal": "every plugin takes turns,"}.get(period.kind)
    what = what or f"window {_number(schedule, period.window)}"
    end = period.end
    if end is None:
        return f"Now: {what.rstrip(',')}"
    soon = end - now < timedelta(days=1)
    day = "" if soon else f"{DAY_NAMES[end.weekday()]} "
    return f"Now: {what} until {day}{end:%H:%M}"


@dataclass(frozen=True)
class QuietForm:
    values: dict[str, str]
    """on, from, to, plugin, note."""
    choices: tuple[tuple[str, str], ...]
    """(value, text) of the plugin list, without "The plugin shown last"."""
    windows: bool
    """The file has time windows."""


def quiet_form(text: str) -> QuietForm:
    """The Change schedule page's values for the config file ``text``."""
    schedule, quiet = _file_quiet(text)
    current = quiet or {}
    values = {
        "on": "true" if quiet is not None else "false",
        "from": _clock(current.get("from", "23:00")),
        "to": _clock(current.get("to", "07:00")),
        "plugin": str(current.get("plugin") or ""),
        "note": str(current.get("note", "bottom")),
    }
    choices = _choices(text)
    if values["plugin"]:
        found = next((i for i, _ in choices if _same_id(i, values["plugin"])), None)
        if found is None:
            choices.append((values["plugin"], f"{values['plugin']} (not available)"))
        else:
            values["plugin"] = found
    return QuietForm(values, tuple(choices), bool(schedule.get("window")))


def with_quiet(text: str, sent: Mapping[str, Sequence[str]]) -> str:
    """``text`` with the quiet time of the sent form ``sent``. Raises
    :class:`system.SectionErrors` when a value can't be used and
    :class:`config_file.EditError` when the file can't be changed."""
    one = {key: (texts[-1] if texts else "").strip() for key, texts in sent.items()}
    _, quiet = _file_quiet(text)
    if one.get("on") != "true":
        return config_file.remove_quiet(text)
    new = {key: one.get(key, "") for key in ("from", "to", "plugin")}
    new["note"] = one.get("note") or "bottom"
    errors: dict[str, str] = {}
    try:
        QuietTime.model_validate({key: new[key] for key in ("from", "to", "note")})
    except ValidationError as error:
        for problem in error.errors():
            # Without a place: from and to are the same time.
            key = str(problem["loc"][0]) if problem["loc"] else "to"
            errors[key] = problem["msg"].removeprefix("Value error, ")
    current = quiet or {}
    # "": the plugin shown last. One in the file that is not available may stay.
    allowed = ["", str(current.get("plugin") or ""), *(i for i, _ in _choices(text))]
    if not any(_same_id(new["plugin"], i) for i in allowed):
        errors["plugin"] = "choose one of the plugins"
    if errors:
        raise system.SectionErrors(errors, one)
    defaults = {"plugin": "", "note": "bottom"}
    changes: dict[str, Any] = {}
    for key, value in new.items():
        before = current.get(key, defaults.get(key))
        if key in ("from", "to"):
            same = before is not None and _clock(before) == _clock(value)
            value = _clock(value)
        elif key == "plugin":
            same = _same_id(str(before or ""), value)
        else:
            same = before == value
        # Unchanged settings keep their lines as written (with a comment at the end).
        if not same:
            changes[key] = None if value == defaults.get(key) else value
    return config_file.set_quiet(text, changes) if changes else text


def _file_quiet(text: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """``[schedule]`` and ``[schedule.quiet]`` as the file has them."""
    schedule = config_file.load(text).get("schedule")
    schedule = schedule if isinstance(schedule, dict) else {}
    quiet = schedule.get("quiet")
    return schedule, quiet if isinstance(quiet, dict) else None


def _same_id(one: str, other: str) -> bool:
    """The same plugin, or both ``""``."""
    return bool(one) == bool(other) and folder_name(one) == folder_name(other)


def _clock(value: Any) -> str:
    """A time of the file or the form as "HH:MM"; ``""`` when it is not a time."""
    try:
        return f"{TypeAdapter(ClockTime).validate_python(value):%H:%M}"
    except ValidationError:
        return ""


def _choices(text: str) -> list[tuple[str, str]]:
    """The plugins whose picture can stay up: switched on, set up and taking turns."""
    blocks = config_file.plugin_blocks(config_file.load(text))
    found = []
    for row in listed(text).rows:
        if not row.id or not row.enabled or row.errors or row.missing or row.type == "default":
            continue
        level = blocks[row.index].get("level")
        if level is None and row.type in plugins.available():
            try:
                level = plugins.load(row.type).level
            except Exception:  # noqa: BLE001 - a broken plugin can't stay up
                continue
        if level == "rotation":
            found.append((row.id, row.name))
    return found
