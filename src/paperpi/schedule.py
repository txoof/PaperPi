"""The schedule: when the screen rests, and which plugins take turns at which times.

The ``[schedule]`` part of the config file is optional. The rules, as in
``docs/specs/scheduling.md``:

1. **Normally**, at any time not mentioned, PaperPi works as it does without a schedule.
2. In **quiet time** (``[schedule.quiet]``) the screen rests.
3. A **window** (``[[schedule.window]]``) says which plugins take turns and how often the
   screen changes. It wins over quiet time.

:meth:`Schedule.at` says which of the three it is. Times are the Pi's local time, without a
time zone, so a window from 07:00 starts at 07:00 in summer and in winter.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator, model_validator

from . import limits

Day = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DAYS: tuple[Day, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
WEEK = 7 * 24 * 60
"""Minutes in a week."""


def _clock_time(value: Any) -> Any:
    if isinstance(value, time):
        return value.replace(second=0, microsecond=0)  # from = 07:00:00, without quotes
    if isinstance(value, str) and re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", value.strip()):
        hour, minute = value.strip().split(":")
        return time(int(hour), int(minute))
    raise ValueError('must be a time such as "07:30" (24-hour clock; midnight is "00:00")')


ClockTime = Annotated[time, BeforeValidator(_clock_time)]


class _Span(BaseModel):
    """From one time to another; past midnight when ``to`` is not later than ``from``."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    start: ClockTime = Field(alias="from", description='When it starts, e.g. "23:00"')
    end: ClockTime = Field(alias="to", description='When it ends, e.g. "07:00" (the next day)')

    @model_validator(mode="after")
    def _some_time(self) -> _Span:
        if self.start == self.end:
            raise ValueError("from and to are the same time")
        return self

    def on(self, day: date) -> tuple[datetime, datetime]:
        """Its start and end when it starts on ``day``."""
        end = day if self.end > self.start else day + timedelta(days=1)
        return datetime.combine(day, self.start), datetime.combine(end, self.end)


class QuietTime(_Span):
    """The ``[schedule.quiet]`` part: every day, the screen rests between two times."""

    plugin: str | None = Field(
        None,
        description="The id of the plugin whose picture stays up; it is drawn once, when quiet "
        "time starts. Leave it out for the plugin shown last",
    )
    note: Literal["bottom", "top", "off"] = Field(
        "bottom",
        description='Where the picture that stays up says when quiet time ends ("Sleeping until '
        '07:00"): "bottom", "top" or "off"',
    )


class Window(_Span):
    """One ``[[schedule.window]]`` block."""

    start: ClockTime = Field(alias="from", description='When it starts, e.g. "07:00"')
    end: ClockTime = Field(alias="to", description='When it ends, e.g. "09:00"')
    days: tuple[Day, ...] = Field(
        DAYS,
        min_length=1,
        description='The days it starts on, e.g. ["sat", "sun"]. Leave it out for every day',
    )
    plugins: Literal["all"] | tuple[str, ...] = Field(
        description='The ids of the plugins that take turns, in this order; or "all"'
    )
    update_every: float | None = Field(
        None,
        ge=limits.SHORTEST_UPDATE_EVERY,
        le=limits.LONGEST_SETTING,
        description="Seconds between screen changes (at least 60); each one shows the next "
        "plugin. Leave it out for normal turns",
    )

    @field_validator("plugins", mode="before")
    @classmethod
    def _names(cls, value: Any) -> Any:
        if value == "all":
            return value
        if not isinstance(value, list | tuple) or not all(isinstance(v, str) for v in value):
            raise ValueError('must be a list of plugin ids, e.g. ["weather", "moon"], or "all"')
        if not value:
            raise ValueError("names no plugin; for a time without changes use [schedule.quiet]")
        if len(set(value)) < len(value):
            raise ValueError("names a plugin twice")
        return tuple(value)

    def minutes(self) -> list[tuple[int, int]]:
        """Its times as minutes since Monday 00:00; the last one may go past the week's end."""
        start = self.start.hour * 60 + self.start.minute
        end = self.end.hour * 60 + self.end.minute
        length = (end - start) % (24 * 60)
        starts = [DAYS.index(day) * 24 * 60 + start for day in dict.fromkeys(self.days)]
        return [(s, s + length) for s in starts]

    def overlaps(self, other: Window) -> bool:
        return any(
            a < d + shift and c + shift < b
            for a, b in self.minutes()
            for c, d in other.minutes()
            for shift in (-WEEK, 0, WEEK)
        )


@dataclass(frozen=True)
class Period:
    """What the schedule says for one moment."""

    kind: Literal["normal", "window", "quiet"] = "normal"
    start: datetime | None = None
    """When the window or quiet time started."""
    end: datetime | None = None
    """When something else begins; ``None``: never."""
    window: Window | None = None
    quiet: QuietTime | None = None

    @property
    def update_every(self) -> float | None:
        return self.window.update_every if self.window else None

    @property
    def plugins(self) -> tuple[str, ...] | None:
        """The plugins that take turns, in order; ``None``: all of them, in config order."""
        if self.window is None or self.window.plugins == "all":
            return None
        return self.window.plugins

    def turn(self, now: datetime) -> tuple:
        """Changes when the screen may change: at the start of the period and, with
        ``update_every``, at each multiple of it since then."""
        number = 0
        if self.update_every and self.start:
            number = int((now - self.start).total_seconds() // self.update_every)
        return (self.kind, self.start, self.window or self.quiet, number)

    def next_turn(self, now: datetime) -> datetime | None:
        """When :meth:`turn` changes; ``None`` without ``update_every``."""
        if not self.update_every or not self.start:
            return None
        return self.start + timedelta(seconds=(self.turn(now)[-1] + 1) * self.update_every)


NORMAL = Period()


@dataclass(frozen=True)
class Schedule:
    """The checked ``[schedule]`` part."""

    quiet: QuietTime | None = None
    windows: tuple[Window, ...] = ()

    def at(self, now: datetime) -> Period:
        """What applies at the local time ``now``."""
        yesterday = now.date() - timedelta(days=1)
        # A window or quiet time that started yesterday may still last. Eight days ahead: the
        # next window may be on the same day next week.
        days = [yesterday + timedelta(days=n) for n in range(9)]
        windows = [
            (*window.on(day), window)
            for window in self.windows
            for day in days
            if DAYS[day.weekday()] in window.days
        ]
        for start, end, window in windows:
            if start <= now < end:
                return Period("window", start, end, window=window)
        coming = [start for start, _, _ in windows if start > now]
        if self.quiet is not None:
            for start, end in (self.quiet.on(day) for day in days):
                if start <= now < end:
                    return Period("quiet", start, min([end, *coming]), quiet=self.quiet)
                if start > now:
                    coming.append(start)
        return Period(end=min(coming)) if coming else NORMAL
