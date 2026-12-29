"""The plugin interface (v2).

A plugin puts something on the screen: a clock, the weather, the song that is playing. The
reasons behind this interface are in ``docs/specs/plugins.md``; how to write a
plugin is in ``docs/writing-plugins.md``.

A plugin is a folder in ``src/paperpi/plugins/<type>/`` whose ``__init__.py`` has a
:class:`Plugin` called ``PLUGIN``. One update is two steps:

1. ``fetch(context)`` gets the data (from the clock, the network, ...) and returns
   :data:`NOTHING`, :func:`ready` or :func:`alert`.
2. ``draw(data, context)`` turns the data into values for the blocks of the chosen layout.
   PaperPi draws the layout with epdlib.

For sample images and tests, step 1 is skipped and ``sample`` is drawn instead, so every
plugin can draw an image without network access. Each update runs in its own short-lived
process (see :mod:`paperpi.runner`); a plugin can't keep anything in memory between updates.
"""

from __future__ import annotations

import dataclasses
import re
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, get_args
from urllib.parse import urlsplit

from epdlib import Layout, ScreenMode
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, SecretBytes, SecretStr, field_validator
from pydantic.fields import FieldInfo

from . import limits
from .helper import WEB

# Part of the plugin interface too, so plugins import them from here.
from .helper import Helper as Helper
from .helper import HelperProblem as HelperProblem
from .helper import Query as Query


class State(StrEnum):
    """What a plugin has to show (see ``docs/specs/scheduling.md``)."""

    NOTHING = "nothing"
    """Nothing to show right now, e.g. the music is stopped."""
    READY = "ready"
    """Here is something to show."""
    ALERT = "alert"
    """Here is something to show, and it is an alert."""


@dataclass(frozen=True)
class Fetched:
    """What ``fetch`` returns: a state, and the data to draw (none for ``NOTHING``)."""

    state: State
    data: Any = None


#: ``fetch`` returns this when there is nothing to show.
NOTHING = Fetched(State.NOTHING)


def ready(data: Any) -> Fetched:
    """``fetch`` returns this when it has data to show."""
    return Fetched(State.READY, data)


def alert(data: Any) -> Fetched:
    """``fetch`` returns this when its data is an alert."""
    return Fetched(State.ALERT, data)


@dataclass(frozen=True)
class Drawn:
    """What ``draw`` returns when a plain dictionary of values is not enough."""

    values: Mapping[str, Any]
    """A value for each block of the layout, as ``draw`` normally returns."""
    seed: int | None = None
    """Makes epdlib's ``random`` alignment repeatable: the same seed puts the blocks in the
    same places. Without it, blocks with ``random`` alignment move at every update."""
    colors: tuple[str, str] | None = None
    """Text and background colour (names or ``#rrggbb``) for every block that has
    ``rgb_support``, in place of the colours in the layout. See :mod:`paperpi.colors`."""


class PluginSettings(BaseModel):
    """Base class for a plugin's own settings.

    Each setting is a field with a type, a default and a short help text::

        class Settings(PluginSettings):
            hours: Literal[12, 24] = Field(24, description="12- or 24-hour clock")

    The same description checks the config file, builds the web interface's forms (M5)
    and the docs. A plugin may not use the names of the shared settings
    (:data:`SHARED_SETTINGS`) for its own. Use :func:`setting` instead of ``Field`` for a
    setting PaperPi must know more about, such as one the user has to fill in.
    """

    model_config = ConfigDict(extra="ignore", frozen=True)


#: The key under which :func:`setting` keeps PaperPi's own options in a pydantic field.
_OPTIONS = "paperpi"


def setting(
    default: Any,
    *,
    required: bool = False,
    helper: str | None = None,
    group: str | None = None,
    **field: Any,
) -> Any:
    """A plugin setting: pydantic's ``Field`` (with the same ``description``, ``ge``,
    ``max_length``, ...) plus what PaperPi needs to know about it. This is the one place a
    setting gets PaperPi's own options::

        lat: float | None = setting(None, required=True, description="Latitude")

    ``required``: the plugin can't work until the user fills it in (a place, an email
    address, an API key). Its default must be "not set" (see :func:`is_set`). A plugin
    with a required setting that is not set is not shown; the config check and
    ``paperpi list`` and the web interface's home page say which settings it needs.

    ``helper``: the name of one of the plugin's ``helpers`` (a search, such as finding a
    place's latitude and longitude), shown just before this setting's field on the settings page.
    See :mod:`paperpi.helper`.

    ``group``: the heading of a foldable section on the settings page, e.g. ``"Stop 1"``.
    Settings with the same group are shown together, and groups in the order their first
    setting comes. A plugin that names no group keeps the plain settings page.
    """
    extra = field.pop("json_schema_extra", None) or {}
    if not isinstance(extra, dict):
        raise TypeError("setting() takes json_schema_extra only as a dictionary")
    options = {"required": True} if required else {}
    if helper is not None:
        options["helper"] = helper
    if group is not None:
        if not group.strip():
            raise ValueError("setting() needs a group name with text in it")
        options["group"] = group
    if options:
        extra = extra | {_OPTIONS: options}
    return Field(default, json_schema_extra=extra or None, **field)


def _options(info: FieldInfo) -> dict[str, Any]:
    """PaperPi's own options of a setting made with :func:`setting`."""
    extra = info.json_schema_extra
    options = extra.get(_OPTIONS) if isinstance(extra, dict) else None
    return options if isinstance(options, dict) else {}


def is_required(info: FieldInfo) -> bool:
    """True for a setting made with ``setting(required=True)``."""
    return bool(_options(info).get("required"))


def helper_of(info: FieldInfo) -> str | None:
    """The helper a setting names (``setting(helper=...)``), or ``None``."""
    helper = _options(info).get("helper")
    return helper if isinstance(helper, str) else None


def group_of(info: FieldInfo) -> str | None:
    """The group a setting is in (``setting(group=...)``), or ``None``."""
    group = _options(info).get("group")
    return group if isinstance(group, str) else None


def holds_secret(annotation: Any) -> bool:
    """True when a setting of this type is, or holds, a secret (``SecretStr``)."""
    if annotation in (SecretStr, SecretBytes):
        return True
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return any(holds_secret(f.annotation) for f in annotation.model_fields.values())
    return any(holds_secret(a) for a in get_args(annotation))


def is_set(value: Any) -> bool:
    """False for "not set": ``None``, empty text (also only spaces) or an empty secret."""
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    if isinstance(value, str | bytes):
        return bool(value.strip())
    return value is not None


#: When a plugin is shown (see :mod:`paperpi.scheduler`).
Level = Literal["alert", "interrupt", "rotation"]
LEVELS: tuple[Level, ...] = get_args(Level)

#: The longest plugin ID (``id`` in a ``[[plugin]]`` block).
ID_LENGTH = 40


def new_id(plugin_type: str) -> str:
    """A new plugin ID: ``plugin_type``, ``-`` and 8 random letters and digits, e.g.
    ``met_no-3f9a1c2e``. Made by the Plugin Library and ``paperpi example-config``."""
    return f"{plugin_type[: ID_LENGTH - 9]}-{secrets.token_hex(4)}"


#: Characters a plugin's name may not hold: control characters, the ones Python counts
#: as line breaks, and the invisible ones that change the direction of the text after them.
_HIDDEN_CHARACTERS = r"[\x00-\x1f\x7f-\x9f\u2028\u2029\u200e\u200f\u202a-\u202e\u2066-\u2069]"


class PluginEntry(BaseModel):
    """The settings every ``[[plugin]]`` block in the config file has.

    The plugin's own settings sit in the same block; they are checked by its
    :class:`PluginSettings`.
    """

    model_config = ConfigDict(extra="ignore", frozen=True)

    id: str = Field(
        min_length=1,
        max_length=ID_LENGTH,
        description="Required. Unique ID of this plugin: up to 40 letters, digits, _ and - "
        "(when checking that it is unique, capitals don't count and - is the same as _). "
        "It names the plugin's storage folder, so changing it starts with an empty folder",
    )
    name: str = Field(
        "",
        max_length=100,
        description="Name shown in the web interface; leave it out to show the ID",
    )
    type: str = Field(description="Which plugin, e.g. basic_clock")
    enabled: bool = Field(True, description="Show this plugin")
    level: Level | None = Field(
        None,
        description="When it is shown: alert, interrupt or rotation. Leave it out to use the "
        "plugin's suggestion (shown below)",
    )
    display_time: float = Field(
        120,
        gt=0,
        le=limits.LONGEST_SETTING,
        description="Seconds the plugin is displayed in the rotation",
    )
    refresh: float | None = Field(
        None,
        ge=limits.SHORTEST_REFRESH,
        le=limits.LONGEST_SETTING,
        description="Seconds between plugin updates (at least 5). Leave it out to use the "
        "plugin's suggestion (shown below)",
    )
    time_limit: float = Field(
        limits.PLUGIN_UPDATE,
        gt=0,
        le=limits.PLUGIN_UPDATE_MAX,
        description="Seconds one update may take before it is stopped",
    )
    layout: str | None = Field(
        None,
        description='Layout used to draw the plugin (see "Layouts" above). Leave it out to use '
        "the first",
    )
    alert_reminder: float = Field(
        limits.ALERT_REMINDER,
        gt=0,
        le=limits.LONGEST_SETTING,
        description="Alert plugins only: seconds before a dismissed alert comes back, "
        "if the plugin still reports it",
    )
    alert_max_time: float = Field(
        limits.ALERT_MAX_TIME,
        gt=0,
        le=limits.LONGEST_SETTING,
        description="Alert plugins only: seconds after which an alert is dismissed by itself, "
        "in case the plugin is stuck",
    )

    show_in_quiet_hours: bool | None = Field(
        None,
        description="Show it in the schedule's quiet hours too, while it has something to show. "
        "Only works at level interrupt",
    )
    storage_mb: int | None = Field(
        None,
        ge=1,
        le=limits.STORAGE_MB_MAX,
        description="Most megabytes this plugin may keep in its storage folder; over it, the files "
        "changed longest ago are removed first. Leave it out to use the plugin's suggestion "
        "(shown below)",
    )
    storage_days: int | None = Field(
        None,
        ge=0,
        le=limits.STORAGE_DAYS_MAX,
        description="Files the plugin has not changed for this many days are removed (0 = keep "
        "them). Leave it out to use the plugin's suggestion (shown below)",
    )

    @field_validator("id")
    @classmethod
    def _plain_id(cls, plugin_id: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_-]*", plugin_id):
            raise ValueError("must hold only letters, digits, _ and - (e.g. met_no-3f9a1c2e)")
        if plugin_id and not re.search(r"[A-Za-z0-9]", plugin_id):
            raise ValueError("needs at least one letter or digit")
        return plugin_id

    @field_validator("name")
    @classmethod
    def _no_control_characters(cls, name: str) -> str:
        # They can't be written back to the file reliably, and would change the terminal's
        # output in ``paperpi list``.
        # Also the characters Python counts as line breaks, and the invisible ones that change
        # the direction of the text after them (see _HIDDEN_CHARACTERS).
        if re.search(_HIDDEN_CHARACTERS, name):
            raise ValueError("must not hold control characters (such as tab or new line)")
        return name

    @property
    def label(self) -> str:
        """What the web interface calls this plugin: its name, or its ID without one."""
        return label(self.name, self.id)


def label(name: str, plugin_id: str) -> str:
    """What a plugin is called on the web pages: ``name``, or ``plugin_id`` when the name is
    empty (or only spaces)."""
    return name.strip() or plugin_id


#: Names a plugin may not use for its own settings.
SHARED_SETTINGS = frozenset(PluginEntry.model_fields)

_TYPE_NAME = re.compile(r"[a-z][a-z0-9_]*")

#: Most characters in a plugin's ``title``.
TITLE_LENGTH = 40
#: Most characters in a plugin's ``setup`` note.
SETUP_LENGTH = 200
#: Most characters in a plugin's ``show_in_quiet_hours_reason``.
QUIET_REASON_LENGTH = 200

Network = Literal["internet", "home"]
NETWORKS: tuple[Network, ...] = get_args(Network)

#: A layout is an epdlib layout dictionary, or a function that makes one from the settings
#: (for layouts that depend on a setting, such as a 12- or 24-hour clock).
LayoutSource = Mapping[str, Any] | Callable[[PluginSettings], Mapping[str, Any]]


@dataclass(frozen=True)
class PluginsStatus:
    """How many plugins are not working. The scheduler gives this to the ``default`` plugin."""

    failing: int
    """Plugins that failed their last update, or are left out after failing again and again."""
    total: int
    """Plugins that are ready to show: switched on, with all their required settings."""


@dataclass(frozen=True)
class Context:
    """What one update gets from PaperPi."""

    settings: PluginSettings
    """The plugin's own settings, already checked."""
    width: int
    """Width of the area to draw, in pixels. In v2.0 always the screen's width."""
    height: int
    """Height of the area to draw, in pixels: the screen's height, or a little less for the
    picture that stays up in quiet hours (see :mod:`paperpi.quiet_note`)."""
    mode: ScreenMode
    """What the screen can show: black and white, gray levels or colours."""
    storage: Path
    """The plugin's own folder for saved files, e.g. downloaded data."""
    layout: str
    """The name of the layout to draw."""
    status: PluginsStatus | None = None
    """Only for the ``default`` plugin: how many plugins are not working."""
    low_disk: bool = False
    """Less than :data:`~paperpi.limits.FREE_DISK_MB` is free on the disk that holds
    PaperPi's state folder (``/var/lib/paperpi``): don't save more
    files (e.g. don't download new photos). Files can still be replaced."""


class PluginDefinitionError(ValueError):
    """A plugin's ``PLUGIN`` breaks the rules of this interface. A bug in the plugin."""


@dataclass(frozen=True)
class Plugin:
    """Everything PaperPi needs to know about one plugin type."""

    type: str
    """The plugin type, the same as its folder name, e.g. ``basic_clock``."""
    description: str
    """One sentence: what it shows."""
    settings: type[PluginSettings]
    """Its own settings."""
    layouts: Mapping[str, LayoutSource]
    """Named layouts. The first is the default."""
    fetch: Callable[[Context], Fetched]
    """Gets the data and says whether there is something to show."""
    draw: Callable[[Any, Context], Mapping[str, Any] | Drawn]
    """Turns the data into values for the layout's blocks (or a :class:`Drawn`)."""
    sample: Any
    """Fixed example data for ``draw``, used for tests and sample images."""
    refresh: float
    """Suggested seconds between updates."""
    refresh_on_minute: bool = False
    """Updates should start just after the minute changes (for clocks)."""
    level: Level = "rotation"
    """Suggested level, e.g. ``interrupt`` for a plugin that only has something now and then."""
    storage_mb: int = limits.STORAGE_MB
    """Suggested most megabytes in its storage folder (e.g. more for a photo album)."""
    storage_days: int = limits.STORAGE_DAYS
    """Suggested days after which its saved files are removed (0 = keep them)."""
    helpers: Mapping[str, Helper] = dataclasses.field(default_factory=dict)
    """Searches for the settings page, by name (see :mod:`paperpi.helper`)."""
    title: str = ""
    """A plain name for the web interface, e.g. ``Weather`` (empty: the type is shown)."""
    network: Network | None = None
    """What it connects to: ``internet``, ``home`` (a device on the home network, such as
    a music server), or ``None`` (nothing)."""

    setup: str = ""
    """One sentence about what must be set up outside PaperPi first, e.g. another program
    (empty: nothing)."""
    layout_titles: Mapping[str, str] = dataclasses.field(default_factory=dict)
    """A plain name for each layout in the web interface, e.g. ``{"time_date": "Time and
    date"}``. A layout without one is shown by its name."""
    show_in_quiet_hours: bool | None = None
    """``None``: the plugin doesn't offer the setting ``show_in_quiet_hours``. ``True`` or
    ``False``: it does, with this default. Only for plugins about things that happen now,
    such as music; it has an effect at level ``interrupt``."""
    show_in_quiet_hours_reason: str = ""
    """One sentence saying why ``show_in_quiet_hours`` has that default; shown to users."""

    @property
    def shown_title(self) -> str:
        """``title``, or the type when there is none."""
        return self.title or self.type

    def __post_init__(self) -> None:
        problems = []
        if not _TYPE_NAME.fullmatch(self.type):
            problems.append("type must be lowercase letters, digits and _")
        if not (isinstance(self.settings, type) and issubclass(self.settings, PluginSettings)):
            problems.append("settings must be a subclass of PluginSettings")
        else:
            clash = sorted(SHARED_SETTINGS & set(self.settings.model_fields))
            if clash:
                problems.append(f"settings use the names of shared settings: {', '.join(clash)}")
            try:
                defaults = self.settings()
            except ValueError:
                problems.append("every setting needs a default")
            else:
                if self.missing(defaults) != self.required:
                    problems.append(
                        'a required setting\'s default must be "not set" (None, "" or an empty '
                        "secret)"
                    )
        if not self.layouts:
            problems.append("needs at least one layout")
        problems += self._helper_problems()
        if not limits.SHORTEST_REFRESH <= self.refresh <= limits.LONGEST_SETTING:
            problems.append(
                f"refresh must be between {limits.SHORTEST_REFRESH:g} "
                f"and {limits.LONGEST_SETTING:g} seconds"
            )
        if not _good_title(self.title, empty=True):
            problems.append(
                f"title must be one line of at most {TITLE_LENGTH} characters, "
                "with single spaces between words and none at the ends"
            )
        if len(self.setup) > SETUP_LENGTH or self.setup != " ".join(self.setup.split()):
            problems.append(
                f"setup must be one line of at most {SETUP_LENGTH} characters, "
                "with single spaces between words and none at the ends"
            )
        problems += self._layout_title_problems()
        problems += self._quiet_hours_problems()
        if self.network not in (None, *NETWORKS):
            problems.append(f"network must be None or one of: {', '.join(NETWORKS)}")
        if self.level not in LEVELS:
            problems.append(f"level must be one of: {', '.join(LEVELS)}")
        if not 1 <= self.storage_mb <= limits.STORAGE_MB_MAX:
            problems.append(f"storage_mb must be between 1 and {limits.STORAGE_MB_MAX}")
        if not 0 <= self.storage_days <= limits.STORAGE_DAYS_MAX:
            problems.append(f"storage_days must be between 0 and {limits.STORAGE_DAYS_MAX}")
        if problems:
            raise PluginDefinitionError(f"plugin {self.type!r}: " + "; ".join(problems))

    def _quiet_hours_problems(self) -> list[str]:
        default, reason = self.show_in_quiet_hours, self.show_in_quiet_hours_reason
        problems = []
        if default is not None and not isinstance(default, bool):
            problems.append("show_in_quiet_hours must be True, False or None")
        if not isinstance(reason, str) or (
            len(reason) > QUIET_REASON_LENGTH or reason != " ".join(reason.split())
        ):
            problems.append(
                "show_in_quiet_hours_reason must be one line of at most "
                f"{QUIET_REASON_LENGTH} characters, with single spaces between words and none "
                "at the ends"
            )
        elif default is not None and not reason:
            problems.append("show_in_quiet_hours needs a show_in_quiet_hours_reason")
        elif default is None and reason:
            problems.append("show_in_quiet_hours_reason needs show_in_quiet_hours")
        return problems

    def _layout_title_problems(self) -> list[str]:
        if not isinstance(self.layout_titles, Mapping):
            return ["layout_titles must be a dictionary"]
        problems = []
        if unknown := [k for k in self.layout_titles if k not in self.layouts]:
            problems.append(f"layout_titles names layouts it doesn't have: {unknown}")
        for name, title in self.layout_titles.items():
            if not _good_title(title):
                problems.append(
                    f"layout title of {name!r} must be one line of at most {TITLE_LENGTH} "
                    "characters, with single spaces between words and none at the ends"
                )
        return problems

    def _helper_problems(self) -> list[str]:
        problems = []
        if not isinstance(self.helpers, Mapping):
            return ["helpers must be a dictionary"]
        if not (isinstance(self.settings, type) and issubclass(self.settings, PluginSettings)):
            return []  # already a problem of its own
        own = self.settings.model_fields
        for name, helper in self.helpers.items():
            if not isinstance(helper, Helper):
                problems.append(f"helper {name!r} must be a Helper")
            elif unknown := [k for k in helper.needs if k not in own]:
                problems.append(f"helper {name!r} needs settings it doesn't have: {unknown}")
            elif helper.source_link and urlsplit(helper.source_link).scheme not in WEB:
                problems.append(f"helper {name!r}: source_link must start with http or https")
        for key, info in own.items():
            name = helper_of(info)
            if name is not None and name not in self.helpers:
                problems.append(f"setting {key!r} names helper {name!r}, which it doesn't have")
        return problems

    def helper(self, key: str) -> Helper | None:
        """The helper the setting ``key`` names, or ``None``."""
        info = self.settings.model_fields.get(key)
        name = helper_of(info) if info is not None else None
        return self.helpers.get(name) if name is not None else None

    @property
    def default_layout(self) -> str:
        return next(iter(self.layouts))

    def layout_title(self, name: str) -> str:
        """The plain name of the layout ``name``, or ``name`` when it has none."""
        return self.layout_titles.get(name) or name

    @property
    def required(self) -> tuple[str, ...]:
        """The settings the user has to fill in (see :func:`setting`)."""
        return tuple(k for k, info in self.settings.model_fields.items() if is_required(info))

    def missing(self, settings: PluginSettings) -> tuple[str, ...]:
        """The required settings that are not set in ``settings``."""
        return tuple(k for k in self.required if not is_set(getattr(settings, k)))

    def layout(
        self, name: str, settings: PluginSettings, colors: tuple[str, str] | None = None
    ) -> Layout:
        """The epdlib layout called ``name``, for these settings. ``colors`` (text,
        background) replaces the colours of every block that has ``rgb_support``."""
        source = self.layouts[name]
        description = source(settings) if callable(source) else source
        if colors:
            description = _recolor(description, *colors)
        return Layout(description)


def _good_title(title: object, empty: bool = False) -> bool:
    """``title`` is one line of at most :data:`TITLE_LENGTH` characters, with single spaces
    between words and none at the ends (and not empty, unless ``empty``)."""
    return (
        isinstance(title, str)
        and (empty or bool(title))
        and len(title) <= TITLE_LENGTH
        and title == " ".join(title.split())
    )


def _recolor(node: Any, fill: str, background: str) -> Any:
    """A copy of a layout description with new colours for the ``rgb_support`` blocks."""
    if isinstance(node, Mapping):
        copy = {key: _recolor(value, fill, background) for key, value in node.items()}
        if copy.get("rgb_support"):
            # ``inverse`` swaps the two when drawing; swap them here too, so the block still
            # gets the text colour for its text.
            pair = (background, fill) if copy.get("inverse") else (fill, background)
            copy |= {"fill": pair[0], "background": pair[1]}
        return copy
    if isinstance(node, list | tuple):
        return type(node)(_recolor(item, fill, background) for item in node)
    return node


def draw_update(
    plugin: Plugin, context: Context, *, sample: bool
) -> tuple[State, Image.Image | None]:
    """Run one update in this process: fetch (or take the sample data) and draw.

    Returns the state and the image (``None`` when there is nothing to show). Normally this
    runs inside a plugin process started by :mod:`paperpi.runner`.
    """
    fetched = Fetched(State.READY, plugin.sample) if sample else plugin.fetch(context)
    if not isinstance(fetched, Fetched):
        raise TypeError(
            f"fetch returned {type(fetched).__name__}; use NOTHING, ready(data) or alert(data)"
        )
    if fetched.state is State.NOTHING:
        return fetched.state, None
    drawn = plugin.draw(fetched.data, context)
    if not isinstance(drawn, Drawn):
        drawn = Drawn(drawn)
    layout = plugin.layout(context.layout, context.settings, drawn.colors)
    prepared = layout.prepare(context.width, context.height, context.mode)
    image = prepared.render(dict(drawn.values), seed=drawn.seed)
    return fetched.state, image
