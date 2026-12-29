"""The config file: reading it, checking it, and the last good copy.

The reasons behind this design are in ``docs/specs/config.md``. In short:

- One TOML file, ``/etc/paperpi/paperpi.toml``, that holds only values that differ from
  the defaults.
- It is checked when it is loaded. Every problem names the line and the setting.
- What happens when something is wrong:

  ========================================  ==================================================
  Problem                                   What PaperPi does
  ========================================  ==================================================
  file can't be read, is not valid TOML,    :func:`load` uses the last good copy and reports
  or ``config_version``, ``[display]``,     the problems; with no last good copy it raises
  ``[web]`` or ``[schedule]`` is wrong      :class:`ConfigError`
  one ``[[plugin]]`` block is wrong         only that plugin is left out
  unknown setting                           a warning, with "did you mean ...?"
  ``refresh`` equals ``display_time``       a hint (see ``plugin-scheduling.md``)
  ========================================  ==================================================

- Each time the file loads without errors, a copy is saved as the last good copy.
"""

from __future__ import annotations

import difflib
import logging
import re
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlencode

from epdlib import ScreenMode
from epdlib.drivers import DisplayInfo
from epdlib.drivers.it8951 import MODELS as IT8951_MODELS
from epdlib.drivers.it8951 import VCOM_RANGE
from epdlib.drivers.waveshare import MODELS as WAVESHARE_MODELS
from epdlib.drivers.waveshare import NOT_WORKING as WAVESHARE_NOT_WORKING
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from . import __version__, limits, plugins
from .files import write_atomic
from .plugin import (
    SHARED_SETTINGS,
    Level,
    Plugin,
    PluginDefinitionError,
    PluginEntry,
    PluginSettings,
)
from .schedule import QuietHours, Schedule, Window

log = logging.getLogger(__name__)

CONFIG_FILE = Path("/etc/paperpi/paperpi.toml")
STATE_DIR = Path("/var/lib/paperpi")
LAST_GOOD_NAME = "paperpi.last-good.toml"

#: The config file layout this PaperPi reads (``config_version`` in the file).
CONFIG_VERSION = 1

#: Screen types PaperPi knows: ``virtual`` writes PNG files, ``it8951`` is Waveshare's
#: IT8951 board with one of the screens in :data:`IT8951_MODELS` (by size in inches),
#: ``waveshare`` one of Waveshare's small screens in :data:`WAVESHARE_MODELS` (by the name
#: of Waveshare's file for it, e.g. ``epd7in5_V2``).
DISPLAY_TYPES = ("virtual", "it8951", "waveshare")

#: GitHub's form for telling how a screen works with PaperPi
#: (``.github/ISSUE_TEMPLATE/screen-report.yml``).
SCREEN_REPORT = "https://github.com/txoof/PaperPi/issues/new"


def screen_report_url(model: str) -> str:
    """The address of the screen report form, with ``model`` and PaperPi's version filled in."""
    fields = {
        "template": "screen-report.yml",
        "title": f"Screen report: {model}",
        "model": model,
        "version": __version__,
    }
    return f"{SCREEN_REPORT}?{urlencode(fields)}"


#: Colour modes a virtual screen can have, and what they mean in epdlib.
MODES = {
    "bw": ScreenMode.bw(),
    "gray4": ScreenMode.gray(4),
    "gray16": ScreenMode.gray(16),
    "7color": ScreenMode.palette(),
    "rgb": ScreenMode.rgb(),
}


def mode_name(mode: ScreenMode) -> str:
    """The short name of a screen mode, as in the config file: ``gray16``, ``7color``, ..."""
    for name, known in MODES.items():
        if known == mode:
            return name
    return f"{mode.kind}{mode.levels}"


#: A virtual screen without a size or mode is like the 9.7" IT8951 screen.
VIRTUAL_WIDTH, VIRTUAL_HEIGHT, VIRTUAL_MODE = 1200, 825, "gray16"

_TOP_LEVEL = ("config_version", "display", "web", "schedule", "plugin")
_VIRTUAL_ONLY = ("width", "height", "mode")

#: ``[display]`` settings that need the screen to be connected again, so a change applies
#: only at the next start of PaperPi (see ``docs/specs/config.md``).
NEXT_START = ("type", "model", "width", "height", "mode")

#: ``[display]`` settings the screen driver uses: a change starts a new screen helper process.
DRIVER_SETTINGS = ("vcom", "max_refresh")


class DisplaySettings(BaseModel):
    """The ``[display]`` part of the config file."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    type: str = Field(
        description='The kind of screen: "virtual" (writes PNG files), "it8951" (Waveshare\'s '
        'IT8951 board) or "waveshare" (Waveshare\'s small screens)'
    )
    rotation: Literal[0, 90, 180, 270] = Field(0, description="Turn the picture, in degrees")
    color: bool = Field(True, description="false: draw in gray, even on a color screen")
    fallback_clock: bool = Field(
        True,
        description="Show a small clock when no plugin has anything to show (strongly "
        "recommended: without it, an empty screen looks like a broken one)",
    )
    splash_time: float = Field(
        60,
        ge=0,
        le=3600,
        description="At start, show PaperPi's version and web address this many seconds "
        "before the plugins (0: not at all). With no plugin ready to show, it is shown until "
        "one is",
    )
    width: int | None = Field(
        None, gt=0, le=10_000, description="Virtual screen only: width in pixels"
    )
    height: int | None = Field(
        None, gt=0, le=10_000, description="Virtual screen only: height in pixels"
    )
    mode: Literal["bw", "gray4", "gray16", "7color", "rgb"] | None = Field(
        None, description="Virtual screen only: what it can show"
    )
    model: str | None = Field(
        None,
        description="Real screens, and required for them: the screen model. For it8951 its "
        'size in inches: "6", "7.8", "9.7" or "10.3"; for waveshare the name of Waveshare\'s '
        'file for it, e.g. "epd7in5_V2"',
    )
    vcom: float | None = Field(
        None,
        ge=VCOM_RANGE[0],
        le=VCOM_RANGE[1],
        allow_inf_nan=False,
        description="it8951 only, and required: the voltage printed on the screen's ribbon "
        "cable, e.g. -1.9 (between -3.0 and -0.5). Each screen has its own; a wrong value "
        "gives poor contrast",
    )
    max_refresh: int = Field(
        4,
        ge=0,
        le=1000,
        strict=True,
        description="After this many fast refreshes in a row, the next one is a full refresh, "
        "which removes most leftovers of earlier images (0 = never force one)",
    )
    clean_every: float = Field(
        60 * 60.0,
        ge=0,
        le=limits.LONGEST_SETTING,
        description="Seconds between cleaning refreshes, which flash the screen white to "
        "remove all leftovers of earlier images; also at the first write after a start (0 = "
        "never; else at least 600)",
    )
    on_exit: Literal["clear", "keep"] = Field(
        "clear",
        description="When PaperPi is stopped on purpose (Ctrl+C, systemctl stop, shutdown): "
        "make the screen blank, or keep the last picture. After a crash the picture stays",
    )

    @field_validator("model", mode="before")
    @classmethod
    def _model_as_text(cls, model: Any) -> Any:
        # model = 9.7 without quotes is a number in TOML; it means the same.
        if isinstance(model, int | float) and not isinstance(model, bool):
            return f"{model:g}"
        return model

    @field_validator("clean_every")
    @classmethod
    def _not_too_often(cls, seconds: float) -> float:
        # Each one flashes the whole screen; Waveshare advises few full refreshes.
        if 0 < seconds < 600:
            raise ValueError("must be 0 (never) or at least 600 seconds")
        return seconds

    @property
    def size(self) -> tuple[int, int]:
        """The screen's width and height in pixels, before rotation."""
        info = self.model_info
        if info is not None:
            return (info.width, info.height)
        return (self.width or VIRTUAL_WIDTH, self.height or VIRTUAL_HEIGHT)

    @property
    def layout_size(self) -> tuple[int, int]:
        """The width and height plugins draw at: turned when the screen is rotated 90 or 270."""
        width, height = self.size
        return (height, width) if self.rotation in (90, 270) else (width, height)

    @property
    def model_info(self) -> DisplayInfo | None:
        """epdlib's facts about the real screen's model; ``None`` for a virtual screen or a
        model epdlib doesn't know."""
        if self.type == "it8951":
            return IT8951_MODELS.get(self.model or "")
        if self.type == "waveshare":
            return WAVESHARE_MODELS.get(self.model or "")
        return None

    @property
    def fast_writes(self) -> bool:
        """The screen has fast writes. Without them every write is a full refresh, which
        leaves no leftovers, so the screen is never cleaned (``clean_every`` is not used)."""
        info = self.model_info
        return info is None or info.fast_refresh

    @property
    def screen_mode(self) -> ScreenMode:
        """What plugins draw in, with ``color = false`` applied."""
        if self.type == "it8951":
            return IT8951_MODELS[self.model or "9.7"].mode
        info = self.model_info
        mode = info.mode if info is not None else MODES[self.mode or VIRTUAL_MODE]
        if not self.color and mode.kind == "palette":
            return ScreenMode.bw()
        if not self.color and mode.kind == "rgb":
            return ScreenMode.gray(256)
        return mode


class WebSettings(BaseModel):
    """The ``[web]`` part of the config file: the web interface (``paperpi.web``)."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    enabled: bool = Field(True, description="false: no web interface")
    address: str = Field(
        "0.0.0.0",
        min_length=1,
        pattern=r"^\S+$",
        description='The network address the web interface listens on: "0.0.0.0" for every '
        'device on the home network, "127.0.0.1" for this Pi only',
    )
    port: int = Field(8080, ge=1, le=65535, strict=True, description="The web interface's port")
    login: bool = Field(
        True,
        description="false: no password; anyone on the home network can change the settings",
    )
    password_hash: str | None = Field(
        None,
        description="The web password, scrambled so it can't be read back. Written by the "
        "web interface. For a new password: run sudo paperpi reset-password (or remove this "
        "line), restart or reload PaperPi, and open the web interface",
    )


#: ``[web]`` settings that apply only at the next start of PaperPi.
WEB_NEXT_START = ("enabled", "address", "port")


@dataclass(frozen=True)
class Problem:
    """One thing wrong with the config file."""

    level: Literal["error", "warning", "hint"]
    message: str
    source: str = "config"
    """The file name."""
    line: int | None = None
    where: str = ""
    """Which part of the file: ``[display]``, ``[[plugin]] 'Clock'``, ..."""

    def __str__(self) -> str:
        place = self.source if self.line is None else f"{self.source} line {self.line}"
        where = f" {self.where}" if self.where else ""
        return f"{place}{where}: {self.message}"


class ConfigError(ValueError):
    """The config file can't be used at all."""

    def __init__(self, problems: list[Problem]):
        super().__init__("\n".join(str(p) for p in problems))
        self.problems = problems


@dataclass(frozen=True)
class PluginConfig:
    """One checked ``[[plugin]]`` block."""

    entry: PluginEntry
    """The shared settings: id, name, type, level, ..."""
    settings: PluginSettings
    """The plugin's own settings."""
    plugin: Plugin
    line: int | None = None

    @property
    def refresh(self) -> float:
        """Seconds between updates: the user's choice, or the plugin's suggestion."""
        return self.entry.refresh if self.entry.refresh is not None else self.plugin.refresh

    @property
    def level(self) -> Level:
        """When it is shown: the user's choice, or the plugin's suggestion."""
        return self.entry.level or self.plugin.level

    @property
    def show_in_quiet_hours(self) -> bool:
        """Whether it may be shown in quiet hours (at level ``interrupt``): the user's choice,
        or the plugin's default; always ``False`` when the plugin doesn't offer it."""
        default = self.plugin.show_in_quiet_hours
        if default is None:
            return False
        chosen = self.entry.show_in_quiet_hours
        return default if chosen is None else chosen

    @property
    def layout(self) -> str:
        return self.entry.layout or self.plugin.default_layout

    @property
    def storage_mb(self) -> int:
        """Most megabytes in the storage folder: the user's choice, or the plugin's."""
        return self.plugin.storage_mb if self.entry.storage_mb is None else self.entry.storage_mb

    @property
    def storage_days(self) -> int:
        """Days after which saved files are removed (0 = keep): the user's or the plugin's."""
        days = self.entry.storage_days
        return self.plugin.storage_days if days is None else days

    @property
    def folder_name(self) -> str:
        """The name of this plugin's storage folder, made from its ID."""
        return folder_name(self.entry.id)

    @property
    def missing(self) -> tuple[str, ...]:
        """Required settings that are not set yet (see :func:`paperpi.plugin.setting`).
        Until they are, the plugin is not shown."""
        return self.plugin.missing(self.settings)

    @property
    def shown(self) -> bool:
        """Switched on, and every required setting is set."""
        return self.entry.enabled and not self.missing


@dataclass
class Config:
    """A loaded config file."""

    display: DisplaySettings
    plugins: list[PluginConfig]
    """The plugin blocks without errors, in file order (also the ones switched off)."""
    problems: list[Problem] = field(default_factory=list)
    from_last_good: bool = False
    """True when the file was wrong and the last good copy is used instead."""
    web: WebSettings = field(default_factory=WebSettings)
    schedule: Schedule | None = None
    """When the screen rests and which plugins take turns when; ``None``: no schedule."""
    text: str = ""
    """The file text it was read from (with ``from_last_good``: the last good copy's)."""

    @property
    def errors(self) -> list[Problem]:
        return [p for p in self.problems if p.level == "error"]

    def plugin(self, plugin_id: str) -> PluginConfig:
        """The plugin block with ID ``plugin_id`` (capitals don't count, and - is the same
        as _, as when IDs are checked to be different). Raises ``KeyError`` if there is
        none."""
        for plugin in self.plugins:
            if folder_name(plugin.entry.id) == folder_name(plugin_id):
                return plugin
        raise KeyError(plugin_id)


@dataclass(frozen=True)
class PluginRow:
    """One configured plugin, as the plugin list shows it."""

    id: str
    name: str
    """The name it is shown with: its ``name``, or its ID without one."""
    type: str
    enabled: bool
    level: str
    """As used: the setting, or the plugin's suggestion."""
    display_time: float
    refresh: float
    """As used: the setting, or the plugin's suggestion."""
    layout: str
    """As used: the setting, or the plugin's first layout."""
    storage_mb: int
    """As used: the setting, or the plugin's suggestion."""
    storage_days: int
    """As used: the setting, or the plugin's suggestion (0 = files are kept)."""
    missing: tuple[str, ...] = ()
    """Required settings that are not set yet; until they are, the plugin is not shown."""


def plugin_rows(config: Config) -> list[PluginRow]:
    """The plugins of ``config``, in file order: for ``paperpi list`` and the web
    interface's plugin list. Blocks with errors are not in it; ``config.problems`` says
    what is wrong with them."""
    return [
        PluginRow(
            id=p.entry.id,
            name=p.entry.label,
            type=p.plugin.type,
            enabled=p.entry.enabled,
            level=p.level,
            display_time=p.entry.display_time,
            refresh=p.refresh,
            layout=p.layout,
            storage_mb=p.storage_mb,
            storage_days=p.storage_days,
            missing=p.missing,
        )
        for p in config.plugins
    ]


#: The start of the IDs of PaperPi's own plugins (the fallback clock, ...), which a
#: ``[[plugin]]`` block can't use, so they always have their own storage folder.
BUILT_IN = "built-in"


def folder_name(plugin_id: str) -> str:
    """The storage folder name for a plugin ID: ``"Weather_Berlin"`` -> ``weather-berlin``."""
    return re.sub(r"[^a-z0-9]+", "-", plugin_id.casefold()).strip("-") or "plugin"


def load(path: Path = CONFIG_FILE, *, state_dir: Path | None = STATE_DIR) -> Config:
    """Read and check the config file.

    When the file can't be used, the last good copy in ``state_dir`` is used instead and
    ``from_last_good`` is set; the file's problems are in ``problems``. Without a last good
    copy, :class:`ConfigError` is raised. Each load without errors saves a new last good
    copy. ``state_dir=None`` turns the last good copy off (for previews and tests).
    """
    path = Path(path)
    last_good = None if state_dir is None else Path(state_dir) / LAST_GOOD_NAME
    try:
        text = read_text(path)
        config = parse(text, path.name)
    except ConfigError as error:
        if last_good is None or not last_good.is_file():
            raise
        try:
            config = parse(read_text(last_good), last_good.name)
        except ConfigError:
            log.error("the last good copy %s can't be used either", last_good)
            raise error from None
        config.from_last_good = True
        config.problems = [
            *error.problems,
            Problem("warning", f"{path} can't be used; running on the last good copy", path.name),
        ]
        _log_problems(config.problems)
        return config
    _log_problems(config.problems)
    if last_good is not None and not config.errors:
        _save_last_good(text, last_good)
    return config


def read_text(path: Path) -> str:
    """Read a config file as text, with a size limit. Problems raise :class:`ConfigError`."""
    try:
        with open(path, "rb") as file:
            data = file.read(limits.CONFIG_FILE_BYTES + 1)
    except FileNotFoundError:
        raise ConfigError([Problem("error", "file not found", str(path))]) from None
    except OSError as error:
        raise ConfigError([Problem("error", f"can't read: {error}", str(path))]) from None
    if len(data) > limits.CONFIG_FILE_BYTES:
        problem = f"file is larger than {limits.CONFIG_FILE_BYTES} bytes"
        raise ConfigError([Problem("error", problem, str(path))])
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as error:
        problem = f"not UTF-8 text (byte {error.start})"
        raise ConfigError([Problem("error", problem, str(path))]) from None


def parse(text: str, source: str = "config") -> Config:
    """Check config file text. Raises :class:`ConfigError` when it can't be used at all."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        found = re.search(r"\(at line (\d+), column \d+\)", str(error))
        line = int(found.group(1)) if found else None
        problem = f"not valid TOML: {error}"
        raise ConfigError([Problem("error", problem, source, line)]) from None
    except (RecursionError, ValueError) as error:
        # E.g. lists nested thousands deep, or a number with thousands of digits.
        problem = f"not valid TOML: {type(error).__name__}: {str(error)[:200]}"
        raise ConfigError([Problem("error", problem, source)]) from None
    config = _Checker(text, source).check(data)
    config.text = text
    return config


def _log_problems(problems: list[Problem]) -> None:
    for problem in problems:
        if problem.level == "error":
            log.error("%s", problem)
        elif problem.level == "hint":
            log.warning("hint: %s", problem)
        else:
            log.warning("%s", problem)


def _save_last_good(text: str, last_good: Path) -> None:
    try:
        last_good.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Temporary files left by a power cut during an earlier save.
        for old in last_good.parent.glob(f".{last_good.name}.*.tmp"):
            old.unlink(missing_ok=True)
        if last_good.is_file() and last_good.read_bytes() == text.encode("utf-8"):
            return
        write_atomic(last_good, text.encode("utf-8"))
    except OSError as error:
        log.warning("can't save the last good copy of the config to %s: %s", last_good, error)


def _is_secret(model: type[BaseModel], key: str) -> bool:
    """True for settings such as API keys and passwords, whose values are never shown."""
    field = model.model_fields.get(key)
    annotation = repr(field.annotation) if field else ""
    return "SecretStr" in annotation or "SecretBytes" in annotation


def _short(value: Any) -> str:
    text = repr(value)
    return text if len(text) <= 40 else text[:37] + "..."


def _did_you_mean(word: str, choices: Iterable[str]) -> str:
    close = difflib.get_close_matches(word, list(choices), n=1, cutoff=0.6)
    return f" (did you mean {close[0]!r}?)" if close else ""


class _Checker:
    """Checks the data of one config file and collects the problems."""

    def __init__(self, text: str, source: str):
        self.source = source
        self.lines = _key_lines(text)
        self.problems: list[Problem] = []
        self.available = plugins.available()

    def add(self, level, message, section=(), key=None, where="") -> None:
        line = self.lines.get((*section, key)) or self.lines.get(section)
        self.problems.append(Problem(level, message, self.source, line, where))

    def add_validation(
        self, error: ValidationError, model: type[BaseModel], section=(), where="", input_keys=()
    ) -> None:
        for item in error.errors():
            key = str(item["loc"][0]) if item["loc"] else None
            if item["type"] == "missing":
                message = f"{key}: required setting is missing"
            else:
                message = f"{key}: {item['msg']}" if key else item["msg"]
                if key in input_keys and not _is_secret(model, key):
                    message += f" (got {_short(item['input'])})"
            self.add("error", message, section, key, where)

    def check(self, data: dict[str, Any]) -> Config:
        for key in data:
            if key not in _TOP_LEVEL:
                self.add(
                    "warning", f"unknown setting {key!r}{_did_you_mean(key, _TOP_LEVEL)}", key=key
                )
        display = self.check_file_level(data)
        web = self.check_web(data.get("web", {}))
        schedule = self.check_schedule(data["schedule"]) if "schedule" in data else None
        if any(p.level == "error" for p in self.problems):
            raise ConfigError(self.problems)
        found = self.check_plugins(data.get("plugin", []))
        if schedule is not None:
            schedule = self.check_schedule_plugins(schedule, found)
        return Config(display, found, self.problems, web=web, schedule=schedule)

    def check_file_level(self, data: dict[str, Any]) -> DisplaySettings | None:
        version = data.get("config_version")
        if version is None:
            self.add("error", f"config_version = {CONFIG_VERSION} is missing at the top")
        elif not isinstance(version, int) or isinstance(version, bool) or version < 1:
            self.add(
                "error",
                f"config_version must be a whole number, got {version!r}",
                key="config_version",
            )
        elif version > CONFIG_VERSION:
            self.add(
                "error",
                f"config_version {version} was written by a newer PaperPi; "
                f"this one reads version {CONFIG_VERSION}",
                key="config_version",
            )

        section = ("display",)
        display = data.get("display")
        if not isinstance(display, dict):
            self.add("error", 'a [display] part is needed, e.g. type = "virtual"')
            return None
        for key in display:
            if key not in DisplaySettings.model_fields:
                hint = _did_you_mean(key, DisplaySettings.model_fields)
                self.add("warning", f"unknown setting {key!r}{hint}", section, key, "[display]")
        try:
            settings = DisplaySettings.model_validate(display)
        except ValidationError as error:
            self.add_validation(error, DisplaySettings, section, "[display]", display.keys())
            return None
        if settings.type not in DISPLAY_TYPES:
            known = ", ".join(DISPLAY_TYPES)
            hint = _did_you_mean(settings.type, DISPLAY_TYPES)
            self.add(
                "error",
                f"unknown screen type {settings.type!r}{hint}; known: {known}",
                section,
                "type",
                "[display]",
            )
        elif settings.type != "virtual":
            for key in _VIRTUAL_ONLY:
                if key in display:
                    self.add(
                        "error",
                        f'{key} is only for type = "virtual"; a real screen\'s '
                        "size and colours come from its model",
                        section,
                        key,
                        "[display]",
                    )
        if settings.type == "it8951":
            self.check_it8951(settings, section)
        elif settings.type == "waveshare":
            self.check_waveshare(settings, section)
        if settings.max_refresh == 0 and settings.clean_every == 0 and settings.fast_writes:
            self.add(
                "hint",
                "max_refresh = 0 and clean_every = 0: the screen is never fully refreshed, so "
                "faint leftovers of earlier images build up",
                section,
                "clean_every",
                "[display]",
            )
        if not settings.fallback_clock:
            self.add(
                "hint",
                "fallback_clock = false is not recommended: when no plugin has anything to "
                "show, the screen keeps its last picture, which can't be told apart from a "
                "screen that stopped working",
                section,
                "fallback_clock",
                "[display]",
            )
        return settings

    def check_web(self, web: Any) -> WebSettings | None:
        if not isinstance(web, dict):
            self.add("error", "web must be a [web] part", key="web")
            return None
        section = ("web",)
        for key in web:
            if key not in WebSettings.model_fields:
                hint = _did_you_mean(key, WebSettings.model_fields)
                self.add("warning", f"unknown setting {key!r}{hint}", section, key, "[web]")
        try:
            settings = WebSettings.model_validate(web)
        except ValidationError as error:
            self.add_validation(error, WebSettings, section, "[web]", web.keys())
            return None
        if settings.password_hash is not None and not _looks_like_hash(settings.password_hash):
            self.add(
                "warning",
                "password_hash: this is not a password saved by PaperPi, so nobody can log "
                "in; remove the line (sudo paperpi reset-password) and set a new password",
                section,
                "password_hash",
                "[web]",
            )
        if settings.enabled and not settings.login:
            self.add(
                "hint",
                "login = false: anyone on the home network can change PaperPi's settings",
                section,
                "login",
                "[web]",
            )
        return settings

    def check_schedule(self, data: Any) -> Schedule | None:
        """The ``[schedule]`` part, without looking at the plugins it names."""
        quiet, windows = (
            (data.get("quiet"), data.get("window", [])) if isinstance(data, dict) else (None, None)
        )
        if not isinstance(windows, list) or not isinstance(quiet, dict | None):
            self.add(
                "error",
                "write [schedule.quiet] above the quiet hours, and [[schedule.window]] (two "
                "brackets) above each window",
                key="schedule",
            )
            return None
        for key in data:
            if key not in ("quiet", "window"):
                hint = _did_you_mean(key, ("quiet", "window"))
                self.add("warning", f"unknown setting {key!r}{hint}", ("schedule",), key)
        if quiet is not None:
            quiet = self._span(quiet, QuietHours, ("schedule.quiet",), "[schedule.quiet]")
        checked: list[tuple[int, Window]] = []
        for index, block in enumerate(windows):
            section = ("schedule.window", index)
            where = f"[[schedule.window]] {index + 1}"
            window = self._span(block, Window, section, where)
            if window is None:
                continue
            for other, before in checked:
                if window.overlaps(before):
                    line = self.lines.get(("schedule.window", other))
                    at = f" (line {line})" if line else ""
                    message = f"overlaps window {other + 1}{at}; change the days or times"
                    self.add("error", message, section, "from", where)
            checked.append((index, window))
        return Schedule(quiet, tuple(window for _, window in checked))

    def _span(self, block: Any, model: type, section: tuple, where: str) -> Any:
        """Checked quiet hours or a checked window, or ``None``."""
        if not isinstance(block, dict):
            self.add("error", "must be a part with from and to", section, None, where)
            return None
        known = [info.alias or key for key, info in model.model_fields.items()]
        for key in block:
            if key not in known:
                hint = _did_you_mean(key, known)
                self.add("warning", f"unknown setting {key!r}{hint}", section, key, where)
        try:
            return model.model_validate(block)
        except ValidationError as error:
            self.add_validation(error, model, section, where, block.keys())
            return None

    def check_schedule_plugins(self, schedule: Schedule, found: list[PluginConfig]) -> Schedule:
        """``schedule`` with the plugins' IDs as their blocks write them. A plugin that can't
        take turns is a warning, never an error: removing a plugin must not break the file."""
        blocks = {folder_name(p.entry.id): p for p in found}

        def checked(plugin_id: str, section: tuple, key: str, where: str) -> str | None:
            block = blocks.get(folder_name(plugin_id))
            problem = ""
            if block is None:
                hint = _did_you_mean(plugin_id, [p.entry.id for p in found])
                problem = f"there is no plugin with this id{hint}"
            elif block.plugin.type == "default":
                problem = "this plugin is only shown when others fail"
            elif not block.entry.enabled:
                problem = "this plugin is switched off"
            elif block.level != "rotation":
                problem = f"its level is {block.level}, so it doesn't take turns"
            if problem:
                self.add("warning", f"{key}: {plugin_id!r}: {problem}", section, key, where)
            return block.entry.id if block is not None else None

        quiet = schedule.quiet
        if quiet is not None and quiet.plugin is not None:
            place = (("schedule.quiet",), "plugin", "[schedule.quiet]")
            quiet = quiet.model_copy(update={"plugin": checked(quiet.plugin, *place)})
        windows = []
        for index, window in enumerate(schedule.windows):
            if window.plugins != "all":
                place = (("schedule.window", index), "plugins", f"[[schedule.window]] {index + 1}")
                names = [checked(name, *place) for name in window.plugins]
                window = window.model_copy(
                    update={"plugins": tuple(dict.fromkeys(filter(None, names)))}
                )
            windows.append(window)
        return Schedule(quiet, tuple(windows))

    def check_it8951(self, settings: DisplaySettings, section: tuple) -> None:
        known = ", ".join(f'"{name}"' for name in IT8951_MODELS)
        if settings.model is None:
            self.add(
                "error",
                f"model: required setting is missing; the screen size in inches: {known}",
                section,
                "type",
                "[display]",
            )
        elif settings.model not in IT8951_MODELS:
            hint = _did_you_mean(settings.model, IT8951_MODELS)
            self.add(
                "error",
                f"model: unknown it8951 model {settings.model!r}{hint}; known: {known}",
                section,
                "model",
                "[display]",
            )
        if settings.vcom is None:
            self.add(
                "error",
                "vcom: required setting is missing; use the value printed on the screen's "
                "ribbon cable, e.g. -1.90",
                section,
                "type",
                "[display]",
            )

    def check_waveshare(self, settings: DisplaySettings, section: tuple) -> None:
        tested = ", ".join(f'"{name}"' for name, info in WAVESHARE_MODELS.items() if info.tested)
        if settings.vcom is not None:
            self.add(
                "warning",
                'vcom is only for type = "it8951"; a Waveshare small screen doesn\'t use it',
                section,
                "vcom",
                "[display]",
            )
        if settings.model is None:
            self.add(
                "error",
                "model: required setting is missing; the name of Waveshare's file for the "
                f"screen, e.g. {tested} (the full list: https://txoof.github.io/PaperPi/screens/#waveshare)",
                section,
                "type",
                "[display]",
            )
        elif settings.model in WAVESHARE_NOT_WORKING:
            self.add(
                "error",
                f"model: {settings.model} does not work with PaperPi: "
                f"{WAVESHARE_NOT_WORKING[settings.model]}",
                section,
                "model",
                "[display]",
            )
        elif settings.model not in WAVESHARE_MODELS:
            hint = _did_you_mean(settings.model, WAVESHARE_MODELS)
            self.add(
                "error",
                f"model: unknown waveshare model {settings.model!r}{hint}; the name of "
                f"Waveshare's file for the screen, e.g. {tested} (the full list: "
                "https://txoof.github.io/PaperPi/screens/#waveshare)",
                section,
                "model",
                "[display]",
            )
        elif not WAVESHARE_MODELS[settings.model].tested:
            self.add(
                "hint",
                f"model: {settings.model} has not been tried on a real screen yet; please "
                f"report how it works: {screen_report_url(settings.model)}",
                section,
                "model",
                "[display]",
            )

    def check_plugins(self, blocks: Any) -> list[PluginConfig]:
        if not isinstance(blocks, list):
            self.add("error", "write [[plugin]] (two brackets) above each plugin", key="plugin")
            return []
        if len(blocks) > limits.PLUGIN_BLOCKS:
            self.add(
                "error",
                f"{len(blocks)} plugin blocks; at most {limits.PLUGIN_BLOCKS} are used, "
                "the rest are left out",
                key="plugin",
            )
            blocks = blocks[: limits.PLUGIN_BLOCKS]
        found: list[PluginConfig] = []
        ids: dict[str, int | None] = {}
        for index, block in enumerate(blocks):
            section = ("plugin", index)
            if not isinstance(block, dict):
                self.add("error", "each plugin must be a [[plugin]] block", key="plugin")
                continue
            plugin_id = block.get("id")
            if isinstance(plugin_id, str):
                # Checked for every block, also broken ones, so fixing one block can't
                # silently switch off another.
                folder = folder_name(plugin_id)
                if folder in ids:
                    used = ids[folder]
                    at = f" at line {used}" if used else ""
                    self.add(
                        "error",
                        f"id {plugin_id!r} is already used by the plugin block{at}; "
                        "IDs must be different (capitals don't count, and - is the same as _)",
                        section,
                        "id",
                        f"[[plugin]] {plugin_id!r}",
                    )
                    continue
                if folder.startswith(BUILT_IN):
                    self.add(
                        "error",
                        f"id {plugin_id!r}: IDs starting with {BUILT_IN!r} are kept for "
                        "PaperPi's own plugins",
                        section,
                        "id",
                        f"[[plugin]] {plugin_id!r}",
                    )
                    continue
                ids[folder] = self.lines.get(section)
            checked = self.check_plugin(block, section)
            if checked is not None:
                found.append(checked)
        return found

    def check_plugin(self, block: dict[str, Any], section: tuple) -> PluginConfig | None:
        plugin_id = block.get("id")
        where = (
            f"[[plugin]] {plugin_id!r}"
            if isinstance(plugin_id, str)
            else f"[[plugin]] {section[1] + 1}"
        )
        errors_before = len(self.problems)

        def failed() -> bool:
            return any(p.level == "error" for p in self.problems[errors_before:])

        try:
            entry = PluginEntry.model_validate(block)
        except ValidationError as error:
            self.add_validation(error, PluginEntry, section, where, block.keys())
            entry = None
        plugin_type = block.get("type")
        plugin = None
        if isinstance(plugin_type, str):
            try:
                if plugin_type not in self.available:
                    raise KeyError(plugin_type)
                plugin = plugins.load(plugin_type)
            except KeyError:
                if block.get("enabled") is False:
                    # An imported config may hold a plugin from another frame: keep the
                    # block off until the plugin is installed (issue #328).
                    self.add(
                        "warning",
                        f"plugin type {plugin_type!r} is not installed; this plugin stays "
                        "off until the plugin is installed",
                        section,
                        "type",
                        where,
                    )
                    return None
                hint = _did_you_mean(plugin_type, self.available)
                self.add(
                    "error",
                    f"unknown plugin type {plugin_type!r}{hint}; known: "
                    f"{', '.join(self.available)}",
                    section,
                    "type",
                    where,
                )
            except PluginDefinitionError as error:
                self.add("error", f"the plugin itself is broken: {error}", section, "type", where)
            except Exception as error:  # noqa: BLE001 - a bug in one plugin only stops that one
                message = f"the plugin itself is broken: {type(error).__name__}: {error}"
                self.add("error", message, section, "type", where)
        if plugin is None:
            return None

        own = {k: v for k, v in block.items() if k not in SHARED_SETTINGS}
        for key in own:
            if key not in plugin.settings.model_fields:
                choices = [*SHARED_SETTINGS, *plugin.settings.model_fields]
                hint = _did_you_mean(key, choices)
                self.add("warning", f"unknown setting {key!r}{hint}", section, key, where)
        try:
            settings = plugin.settings.model_validate(own)
        except ValidationError as error:
            self.add_validation(error, plugin.settings, section, where, own.keys())
            settings = None
        if entry is not None and entry.layout is not None and entry.layout not in plugin.layouts:
            self.add(
                "error",
                f"unknown layout {entry.layout!r}; choose from: {', '.join(plugin.layouts)}",
                section,
                "layout",
                where,
            )
        if entry is None or settings is None or failed():
            return None

        checked = PluginConfig(entry, settings, plugin, self.lines.get(section))
        if entry.enabled and checked.missing:
            names = ", ".join(checked.missing)
            self.add(
                "warning",
                f"not shown until these required settings are filled in: {names}",
                section,
                next((k for k in checked.missing if k in block), None),
                where,
            )
        if entry.show_in_quiet_hours is not None:
            why = None
            if plugin.show_in_quiet_hours is None:
                why = f"the plugin {plugin.type} doesn't offer it"
            elif checked.level == "rotation":
                why = "its level is rotation, and only level interrupt can use it"
            elif checked.level == "alert":
                why = "its level is alert, and alerts always appear in quiet hours"
            if why:
                self.add(
                    "warning",
                    f"show_in_quiet_hours has no effect: {why}",
                    section,
                    "show_in_quiet_hours",
                    where,
                )
        if checked.level == "rotation" and checked.refresh == entry.display_time:
            key = "refresh" if "refresh" in block else "display_time"
            self.add(
                "hint",
                "refresh equals display time: the plugin may redraw just as it is "
                "swapped out; make refresh slightly longer, or a fraction of the display "
                "time",
                section,
                key,
                where,
            )
        return checked


def _looks_like_hash(stored: str) -> bool:
    from .web.password import looks_like_hash  # here: that module needs this one

    return looks_like_hash(stored)


_HEADER = re.compile(r"\s*(\[\[?)\s*([A-Za-z0-9_.-]+)\s*\]\]?\s*(#.*)?")
_KEY = re.compile(r"\s*([A-Za-z0-9_-]+)\s*=")


def _key_lines(text: str) -> dict[tuple, int]:
    """Line numbers of the parts and settings in a TOML file, for error messages.

    Keys: ``("display",)`` for the ``[display]`` header, ``("display", "type")`` for a
    setting in it, ``("plugin", 0)`` for the first ``[[plugin]]`` and ``("plugin", 0,
    "name")`` for a setting in it; settings at the top have just their name. Simple on
    purpose: it understands the plain ``key = value`` lines people write. For anything else
    the messages fall back to the line of the part the setting is in.
    """
    lines: dict[tuple, int] = {}
    counts: dict[str, int] = {}
    section: tuple = ()
    quote = None  # inside a multi-line string: the quotes it started with (""" or ''')
    # Split at \n only, like TOML: splitlines() also splits at U+2028 and others, which TOML
    # allows inside strings and comments.
    for number, line in enumerate(text.split("\n"), start=1):
        starts_inside = quote is not None
        for found in re.finditer(r'"""|\'\'\'', line):
            if quote is None:
                quote = found.group()
            elif found.group() == quote:
                quote = None
        if starts_inside:
            continue
        header = _HEADER.fullmatch(line)
        if header:
            brackets, name = header.group(1), header.group(2)
            if brackets == "[[":
                counts[name] = counts.get(name, -1) + 1
                section = (name, counts[name])
            else:
                section = (name,)
            lines.setdefault(section, number)
            continue
        key = _KEY.match(line)
        if key:
            lines.setdefault((*section, key.group(1)), number)
    return lines
