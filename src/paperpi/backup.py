"""Back up and restore the config file as one TOML file (issue #328).

- :func:`export_text` returns the config with a warning header. The export holds secrets
  (web password and plugin API keys) and does not hold plugin files or storage folders.
- :func:`prepare_import` checks an uploaded or loaded file as PaperPi reads it. A plugin
  block whose type is not installed is kept, but switched off (``enabled = false``) and
  reported in a warning. Any other mistake refuses the file.
- :func:`apply_import` saves a copy of the old config next to it, then writes the new
  config safely and keeps its permissions. :func:`paperpi.web.plugins.PluginEditor`
  applies it to a running PaperPi the same way as ``paperpi reload``.
"""

from __future__ import annotations

import os
import stat
import tomllib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import config, limits, plugins
from .files import write_atomic
from .web import config_file

#: Shown for every export, in the file and in the command line and web page.
EXPORT_WARNING = (
    "This export contains your PaperPi settings, including the web password and plugin "
    "API keys. Keep it somewhere safe and do not share it. Plugin files, slide shows and "
    "plugin storage folders are not included."
)
#: Written at the top of an exported config file.
EXPORT_HEADER = (
    "# PaperPi config export\n"
    f"# WARNING: {EXPORT_WARNING}\n"
    "# Only the configuration is in this file; plugin files are not.\n"
)
#: Name of the copy of the old config kept next to the config file by an import.
BACKUP_SUFFIX = ".before-import"
#: Default name of an export saved from the web interface on the frame's disk.
DEFAULT_FILE = "paperpi-backup.toml"


class BackupError(ValueError):
    """The config can't be exported or imported; the message says why."""


@dataclass(frozen=True)
class ImportResult:
    """The checked config text and what the import did or found."""

    text: str
    """The config text to save (missing plugin blocks are switched off)."""
    missing: tuple[tuple[str, str], ...] = ()
    """``(name, type)`` of plugin blocks whose plugin is not installed here."""
    warnings: tuple[str, ...] = ()
    """Warnings to show after the import."""
    backup: Path | None = None
    """The copy of the old config, once it is saved."""


def export_text(path: Path = config.CONFIG_FILE) -> str:
    """The config file ``path`` as one text file, with the warning header."""
    path = Path(path)
    try:
        text = config.read_text(path)
        config.parse(text, path.name)
    except config.ConfigError as error:
        raise BackupError(f"the config file can't be exported:\n{error}") from None
    first = text.replace("\r\n", "\n").split("\n", 1)[0]
    if first == "# PaperPi config export":
        return text  # already an export: keep one warning header
    return EXPORT_HEADER + text


def write_export(path: Path, target: Path, refuse_existing: bool = False) -> Path:
    """Write the export of ``path`` to ``target``, readable only by its owner.

    With ``refuse_existing`` (the web interface), an existing file is never replaced.
    """
    path = Path(path)
    target = Path(target).expanduser()
    if os.path.realpath(target) == os.path.realpath(path):
        raise BackupError("choose another file: that is the config file itself")
    if refuse_existing and target.exists():
        raise BackupError(f"choose another file: {target} is already there")
    text = export_text(path)
    try:
        write_atomic(target, text.encode("utf-8"), mode=0o600)
    except OSError as error:
        raise BackupError(f"can't save the export to {target}: {error}") from None
    return target


def decode(data: bytes, source: str = "the file") -> str:
    """Check the size and UTF-8 of an imported file's bytes."""
    if len(data) > limits.CONFIG_FILE_BYTES:
        raise BackupError(
            f"{source} is larger than {limits.CONFIG_FILE_BYTES} bytes, which PaperPi can't read"
        )
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise BackupError(f"{source} is not UTF-8 text (byte {error.start})") from None


def read_import(path: Path) -> str:
    """Read an import file from ``path`` with the config file's size limit."""
    path = Path(path)
    try:
        with open(path, "rb") as file:
            data = file.read(limits.CONFIG_FILE_BYTES + 1)
    except FileNotFoundError:
        raise BackupError(f"{path} is not there") from None
    except OSError as error:
        raise BackupError(f"can't read {path}: {error}") from None
    return decode(data, str(path))


def disk_path(text: str, state_dir: Path) -> Path:
    """The file on the frame's disk named by ``text``, or the default in ``state_dir``."""
    text = (text or "").strip()
    if not text:
        return Path(state_dir) / DEFAULT_FILE
    path = Path(text).expanduser()
    return path if path.is_absolute() else Path(state_dir) / path


def prepare_import(text: str, source: str = "config") -> ImportResult:
    """Check an imported config; switch off plugin blocks whose plugin is not installed."""
    if len(text.encode("utf-8")) > limits.CONFIG_FILE_BYTES:
        raise BackupError(
            f"the config file is larger than {limits.CONFIG_FILE_BYTES} bytes, "
            "which PaperPi can't read"
        )
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise BackupError(f"the config file is not valid TOML: {error}") from None
    except (RecursionError, ValueError) as error:
        raise BackupError(
            f"the config file is not valid TOML: {type(error).__name__}: {str(error)[:200]}"
        ) from None

    current = text
    missing: list[tuple[str, str]] = []
    available = set(plugins.available())
    blocks = raw.get("plugin", [])
    if isinstance(blocks, list):
        for index, block in enumerate(blocks):
            if not isinstance(block, dict):
                continue
            plugin_type = block.get("type")
            if not isinstance(plugin_type, str) or plugin_type in available:
                continue
            name = block.get("name")
            plugin_id = block.get("id")
            shown = (
                name
                if isinstance(name, str) and name
                else (
                    plugin_id if isinstance(plugin_id, str) and plugin_id else f"plugin {index + 1}"
                )
            )
            missing.append((shown, plugin_type))
            if isinstance(plugin_id, str):
                try:
                    current = config_file.set_enabled(current, index, plugin_id, False)
                except config_file.EditError as error:
                    raise BackupError(
                        f"can't switch off the missing plugin {shown!r}: {error}"
                    ) from None

    try:
        checked = config.parse(current, source)
    except config.ConfigError as error:
        raise BackupError(f"the config file can't be used:\n{error}") from None
    errors = [problem for problem in checked.problems if problem.level == "error"]
    if errors:
        found = "\n".join(str(problem) for problem in errors)
        raise BackupError(f"the config file can't be used:\n{found}")

    warnings = tuple(
        f"Plugin {shown!r} needs the plugin type {plugin_type!r}, which is not installed. "
        "It was switched off (enabled = false). Install the plugin, then switch the "
        "plugin on in the plugin list."
        for shown, plugin_type in missing
    )
    return ImportResult(current, tuple(missing), warnings)


def backup_path(path: Path) -> Path:
    """Where :func:`apply_import` keeps the old config."""
    real = Path(os.path.realpath(path))
    return real.with_name(f"{real.name}{BACKUP_SUFFIX}")


def _new_backup_path(path: Path) -> Path:
    """A backup file name not used yet: ``<name>.before-import``, then dated names so an
    older copy is never replaced."""
    base = backup_path(path)
    if not base.exists():
        return base
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    candidate = base.with_name(f"{base.name}-{stamp}")
    number = 2
    while candidate.exists():
        candidate = base.with_name(f"{base.name}-{stamp}-{number}")
        number += 1
    return candidate


def _write_like(target: Path, data: bytes, config_path: Path) -> None:
    info = os.stat(config_path)
    geteuid = getattr(os, "geteuid", None)
    owner = (info.st_uid, info.st_gid) if geteuid is not None and geteuid() == 0 else None
    write_atomic(target, data, mode=stat.S_IMODE(info.st_mode), owner=owner)


def apply_import(path: Path, uploaded_text: str) -> ImportResult:
    """Check ``uploaded_text`` and use it as the config file ``path``.

    The old config is kept as :func:`_new_backup_path` when the import changes it. A bad
    file raises :class:`BackupError` and leaves the config file unchanged. When the config
    file does not exist yet, the imported file is created (restore after a fresh install).
    The new file is written atomically with the old file's permissions.
    """
    with config_file.LOCK:
        real = Path(os.path.realpath(path))
        try:
            path, old = config_file.read(path)
        except config_file.EditError as error:
            if real.exists():
                raise BackupError(f"can't read the current config file: {error}") from None
            path, old = real, None
        result = prepare_import(uploaded_text, path.name)
        if old is not None and result.text == old:
            return ImportResult(result.text, result.missing, result.warnings, None)
        kept = None
        if old is not None:
            try:
                kept = _new_backup_path(path)
                _write_like(kept, old.encode("utf-8"), path)
            except OSError as error:
                raise BackupError(f"can't save the old config: {error}") from None
        try:
            config_file.write(path, result.text)
        except config_file.EditError as error:
            raise BackupError(str(error)) from None
    return ImportResult(result.text, result.missing, result.warnings, kept)
