"""The schedule on the web interface: the overview on the Screen & system page, the quiet
hours form of the Change schedule page, and the pages of the time windows.

- :func:`overview` reads the ``[schedule]`` part of the config file and says it twice: as a
  week of bars (:meth:`~paperpi.schedule.Schedule.at` decides what each part of a day is,
  so a window wins over quiet hours) and in words, with what applies now.
- :func:`quiet_form` gives the form's values, and :func:`with_quiet` checks the sent form
  and writes it into ``[schedule.quiet]`` (:func:`config_file.set_quiet`).
- :func:`window_form` and :func:`with_window` do the same for one ``[[schedule.window]]``
  block, a new one or one that is there.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

from pydantic import TypeAdapter, ValidationError

from .. import config, limits, plugins
from ..config import folder_name
from ..schedule import DAYS, WEEK, ClockTime, QuietHours, Schedule, Window
from . import config_file, system
from .plugins import listed

#: Replaced by tests.
clock = datetime.now
DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
#: A week to draw, from its Monday. The real date does not change what a day looks like.
_MONDAY = date(2001, 1, 1)
_DAY = 24 * 60
#: Window colours in the style sheet (``color-0`` ...).
_COLORS = 3
_UNITS = {"seconds": 1, "minutes": 60, "hours": 3600}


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
    """The schedule in words: one line about quiet hours, a window or the other times."""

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
    colors: tuple[int, ...] = ()
    """The colour of each window, from 0; see :func:`_colors`."""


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
        stays = name(quiet.plugin) if named else "the last shown plugin"
        when = f"{_times(quiet)}, every day; {stays} stays up"
        lines.append(Line("quiet", None, "Quiet Hours", when))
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
    return Overview(
        week=week,
        lines=tuple(lines),
        now=_now(schedule, now),
        colors=_colors(schedule.windows),
    )


def _colors(windows: Sequence[Window]) -> tuple[int, ...]:
    """A colour for each window: the colours in turn, but another one when a window that
    starts where this one ends (or the other way round) has it already."""
    spans = [[(start % WEEK, end % WEEK) for start, end in w.minutes()] for w in windows]
    colors: list[int] = []
    for number, own in enumerate(spans):
        used = {
            color
            for color, other in zip(colors, spans, strict=False)
            if any(a == d or b == c for a, b in own for c, d in other)
        }
        wanted = [(number + n) % _COLORS for n in range(_COLORS)]
        colors.append(next((c for c in wanted if c not in used), wanted[0]))
    return tuple(colors)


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
    what = {"quiet": "quiet hours", "normal": "every plugin takes turns,"}.get(period.kind)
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
    """(value, text) of the plugin list, without "Last shown plugin"."""


def quiet_form(text: str) -> QuietForm:
    """The Change schedule page's values for the config file ``text``."""
    _, quiet = _file_quiet(text)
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
    return QuietForm(values, tuple(choices))


def with_quiet(text: str, sent: Mapping[str, Sequence[str]]) -> str:
    """``text`` with the quiet hours of the sent form ``sent``. Raises
    :class:`system.SectionErrors` when a value can't be used and
    :class:`config_file.EditError` when the file can't be changed."""
    one = _one(sent)
    _, quiet = _file_quiet(text)
    if one.get("on") != "true":
        return config_file.remove_quiet(text)
    new = {key: one.get(key, "") for key in ("from", "to", "plugin")}
    new["note"] = one.get("note") or "bottom"
    errors: dict[str, str] = {}
    try:
        QuietHours.model_validate({key: new[key] for key in ("from", "to", "note")})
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


@dataclass(frozen=True)
class WindowForm:
    values: dict[str, str]
    """from, to, which (all, only), turns (normal, every), every, unit."""
    days: tuple[str, ...]
    """The ticked days."""
    rows: tuple[tuple[str, str, bool], ...]
    """(id, name, ticked) of the plugin list, in the order shown."""
    mark: str
    """:func:`config_file.window_mark` of the window; ``""`` for a new one."""


def window_form(
    text: str, index: int | None, sent: Mapping[str, Sequence[str]] | None = None
) -> WindowForm | None:
    """The window page's values: of window ``index`` of the config file ``text`` (``None``:
    a new one), or as ``sent`` before. ``None``: there is no window ``index``."""
    block: dict[str, Any] = {}
    mark = ""
    if index is not None:
        windows = _file_windows(text)
        if not 0 <= index < len(windows):
            return None
        mark = config_file.window_mark(windows[index])
        block = windows[index] if isinstance(windows[index], dict) else {}
    if sent is None:
        days = block.get("days", DAYS)
        saved = block.get("plugins")
        ids = [i for i in saved if isinstance(i, str)] if isinstance(saved, list) else []
        every = block.get("update_every")
        number, unit = "", "minutes"
        # (Not isfinite: it fails for a very large whole number.)
        if isinstance(every, int | float) and abs(every) <= limits.LONGEST_SETTING:
            unit = next((u for u in ("hours", "minutes") if every % _UNITS[u] == 0), "seconds")
            number = f"{every / _UNITS[unit]:.12g}"
        values = {
            "from": _clock(block.get("from", "")),
            "to": _clock(block.get("to", "")),
            "which": "only" if isinstance(saved, list) else "all",
            "turns": "normal" if every is None else "every",
            "every": number,
            "unit": unit,
        }
    else:
        one = _one(sent)
        values = {k: one.get(k, "") for k in ("from", "to", "which", "turns", "every", "unit")}
        mark = one.get("mark", "")
        days = sent.get("days", ())
        ids = list(sent.get("plugins", ()))
    choices = _choices(text)
    rows: list[tuple[str, str, bool]] = []
    for saved_id in ids:
        found = next((c for c in choices if _same_id(c[0], saved_id)), None)
        if found is None:
            rows.append((saved_id, f"{saved_id} (not available)", True))
        else:
            rows.append((*found, True))
            choices.remove(found)
    rows += [(*choice, False) for choice in choices]
    ticked = tuple(d for d in DAYS if isinstance(days, list | tuple) and d in days)
    return WindowForm(values, ticked, tuple(rows), mark)


def with_window(text: str, index: int | None, sent: Mapping[str, Sequence[str]]) -> str:
    """``text`` with the sent window form saved as window ``index`` (``None``: a new one).
    Raises as :func:`with_quiet` does."""
    one = _one(sent)
    windows = _file_windows(text)
    current: dict[str, Any] = {}
    if index is not None:
        mark = one.get("mark", "")
        if not 0 <= index < len(windows) or config_file.window_mark(windows[index]) != mark:
            raise config_file.ChangedMeanwhile()
        current = windows[index] if isinstance(windows[index], dict) else {}
    errors: dict[str, str] = {}
    days = [d for d in DAYS if d in sent.get("days", ())]
    if not days:
        errors["days"] = "tick at least one day"
    times = {key: _clock(one.get(key, "")) for key in ("from", "to")}
    for key, value in times.items():
        if not value:
            errors[key] = 'must be a time such as "07:30"'
    if times["from"] and times["from"] == times["to"]:
        errors["to"] = "from and to are the same time"

    saved = current.get("plugins")
    before = [i for i in saved if isinstance(i, str)] if isinstance(saved, list) else []
    chosen: str | list[str] = "all"
    if one.get("which") != "all":
        chosen = list(dict.fromkeys(sent.get("plugins", ())))
        allowed = [*before, *(i for i, _ in _choices(text))]
        if not chosen:
            errors["plugins"] = "tick at least one plugin, or choose All plugins"
        elif not all(any(_same_id(i, a) for a in allowed) for i in chosen):
            errors["plugins"] = "choose only plugins from the list"

    seconds: float | None = None
    if one.get("turns") != "normal":
        try:
            seconds = float(one.get("every", "").replace(",", ".")) * _UNITS[one.get("unit", "")]
        except (ValueError, KeyError):
            seconds = math.nan
        if not math.isfinite(seconds):
            errors["every"] = "must be a number"
        elif seconds < limits.SHORTEST_UPDATE_EVERY:
            errors["every"] = "must be at least 60 seconds"
        elif seconds > limits.LONGEST_SETTING:
            errors["every"] = "must be at most 7 days"
        else:
            seconds = round(seconds, 6)
            seconds = int(seconds) if seconds.is_integer() else seconds

    if not {"days", "from", "to"} & errors.keys():
        new_window = Window.model_validate(times | {"days": days, "plugins": "all"})
        for number, block in enumerate(windows):
            if number == index:
                continue
            try:
                other = Window.model_validate(block)
            except ValidationError:
                raise config_file.EditError(
                    f"Window {number + 1} in the config file has an error. Fix the file first."
                ) from None
            if new_window.overlaps(other):
                when = _days([DAYS.index(d) for d in other.days])
                when = "every day" if when == "Every day" else when
                errors["from"] = (
                    f"overlaps window {number + 1} ({_times(other)}, {when}); "
                    "change the days or times"
                )
                break
    if errors:
        raise system.SectionErrors(errors, one)

    every_day = len(days) == len(DAYS)
    new = {
        "days": None if every_day else days,
        **times,
        "plugins": chosen,
        "update_every": seconds,
    }
    if index is None:
        return config_file.add_window(text, new)
    # Unchanged settings keep their lines as written.
    old_days = current.get("days", DAYS)
    same = {
        "days": isinstance(old_days, list | tuple) and sorted(map(str, old_days)) == sorted(days),
        "from": _clock(current.get("from", "")) == times["from"],
        "to": _clock(current.get("to", "")) == times["to"],
        "plugins": saved == chosen
        or (
            isinstance(saved, list)
            and isinstance(chosen, list)
            and len(before) == len(saved) == len(chosen)
            and all(map(_same_id, before, chosen))
        ),
        "update_every": current.get("update_every") == seconds,
    }
    changes = {key: value for key, value in new.items() if not same[key]}
    return config_file.set_window(text, index, one["mark"], changes) if changes else text


def _one(sent: Mapping[str, Sequence[str]]) -> dict[str, str]:
    """The last value of each sent setting."""
    return {key: (texts[-1] if texts else "").strip() for key, texts in sent.items()}


def _file_windows(text: str) -> list[Any]:
    """The ``[[schedule.window]]`` blocks as the file has them."""
    windows = _file_quiet(text)[0].get("window", [])
    if not isinstance(windows, list):
        raise config_file.UnknownScheduleForm()
    return windows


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
