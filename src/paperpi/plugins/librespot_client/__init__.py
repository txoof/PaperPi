"""librespot_client: the song Spotify is playing on this device, through go-librespot or
Spotify Soloist."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml
from PIL import Image, ImageDraw, UnidentifiedImageError
from pydantic import Field

from ... import limits, webrequest
from ...files import write_atomic
from ...plugin import (
    NOTHING,
    Context,
    Helper,
    HelperProblem,
    Plugin,
    PluginSettings,
    Query,
    ready,
    setting,
)
from .layouts import LAYOUTS

log = logging.getLogger(__name__)

#: Both players only listen on this device (soloist's WebSocket must too).
HOST = "localhost"
#: The usual port of each player. go-librespot has no default; this is the one in PaperPi v1's
#: example config. Soloist's is the one its documentation uses.
PORTS = {"go-librespot": 24879, "soloist": 9878}
#: Remembers when the song was paused, between updates (each update is a new process).
PAUSED = "paused.json"
COVER = ".cover"
COVER_BYTES = 5_000_000
FORMATS = ("JPEG", "PNG")
MAX_SIDE = 3000
#: Spotify's cover addresses hold a size code after "ab67616d". This one is a 2000 px picture.
#: It is not documented, so the address Spotify gave is the fallback.
SCDN_COVER = re.compile(r"^(https://i\.scdn\.co/image/ab67616d)[0-9a-f]{8}([0-9a-f]+)$")
SCDN_BIG = "000082c1"
#: Seconds for all the cover downloads of one update (an update may take 60 s).
COVER_BUDGET = 25
#: Seconds to open the WebSocket, and to wait for soloist's state.
SOLOIST_OPEN = 5
SOLOIST_WAIT = 5
SOLOIST_MAX_BYTES = 1_000_000
#: Soloist's cover sizes, best first.
SIZES = ("xlarge", "large", "default", "small")
#: Where go-librespot's config.yml is often kept, after the folder of a running go-librespot
#: (and go-librespot's own default, ``~/.config/go-librespot``).
CONFIG_FOLDERS = (Path("/var/lib/go-librespot"),)
#: Addresses at which a player's server can be reached as ``localhost``.
LOCAL = ("", "localhost", "127.0.0.1", "::1", "0.0.0.0", "::")
SAMPLE = Path(__file__).parent / "sample" / "cover.png"


class Settings(PluginSettings):
    player: Literal["go-librespot", "soloist"] = setting(
        "go-librespot",
        helper="find",
        description="The program that plays Spotify on this device",
    )
    port: int | None = setting(
        None,
        ge=1,
        le=65535,
        description="Port of the player's server. Empty: the player's usual port "
        "(24879 for go-librespot, 9878 for soloist)",
    )
    idle_timeout: float = Field(
        10,
        ge=0,
        le=limits.LONGEST_SETTING,
        description="Seconds a paused song stays on the screen before other plugins are shown",
    )


@dataclass(frozen=True)
class Song:
    """What ``draw`` gets. ``cover`` is the picture file's content, a path (only for the
    sample), or ``None`` when the song has no cover."""

    title: str
    artist: str
    album: str
    cover: bytes | Path | None


@dataclass(frozen=True)
class Reading:
    """What a player says is going on: the same for every player."""

    paused: bool
    uri: str
    title: str
    artist: str
    album: str
    cover_url: object


class PlayerError(RuntimeError):
    pass


def _text(value) -> str:
    return value if isinstance(value, str) else ""


def read_go_librespot(port: int) -> Reading | None:
    """go-librespot's status, or ``None`` when it plays nothing."""
    try:
        answer = webrequest.get(f"http://{HOST}:{port}/status")
    except webrequest.WebError as error:
        raise PlayerError(f"go-librespot does not answer on port {port}: {error}") from None
    status = answer.json() if answer.status == 200 else None  # 204: nobody is connected
    track = status.get("track") if isinstance(status, dict) else None
    if not isinstance(track, dict) or status.get("stopped"):
        return None
    artists = track.get("artist_names") or []
    return Reading(
        paused=bool(status.get("paused")),
        uri=str(track.get("uri")),
        title=str(track.get("name") or ""),
        artist=", ".join(str(name) for name in artists),
        album=str(track.get("album_name") or ""),
        cover_url=track.get("album_cover_url"),
    )


def _dig(value, *path):
    """``value[path[0]][path[1]]...``, or ``None`` when a step is missing or not a dictionary
    (or a list, for a number)."""
    for step in path:
        try:
            value = value[step]
        except (KeyError, IndexError, TypeError):
            return None
    return value


def soloist_reading(message: dict) -> Reading | None:
    """The song in one of soloist's ``playback_state`` messages."""
    status = message.get("status")
    item = message.get("item")
    if status not in ("playing", "buffering", "paused") or not isinstance(item, dict):
        return None
    decorations = item.get("decorations")
    names = _dig(decorations, "creators")
    artists = [
        _text(_dig(creator, "entity", "decorations", "identity", "name"))
        for creator in (names if isinstance(names, list) else [])
    ]
    covers = _dig(decorations, "visual_identity", "cover")
    best, best_rank = None, len(SIZES)
    for cover in covers if isinstance(covers, list) else []:
        size = _dig(cover, "size")
        rank = SIZES.index(size) if size in SIZES else len(SIZES)
        if isinstance(_dig(cover, "url"), str) and rank < best_rank:
            best, best_rank = cover["url"], rank
    return Reading(
        paused=status == "paused",
        uri=_text(item.get("uri")),
        title=_text(_dig(decorations, "identity", "name")),
        artist=", ".join(name for name in artists if name),
        album=_text(_dig(decorations, "parent", "entity", "decorations", "identity", "name")),
        cover_url=best,
    )


def read_soloist(port: int, connect: Callable | None = None) -> Reading | None:
    """Soloist's state, asked through its WebSocket, or ``None`` when it plays nothing.
    ``connect`` (a ``websockets`` ``connect``) is for tests."""
    from websockets.exceptions import WebSocketException
    from websockets.sync.client import connect as real_connect

    deadline = time.monotonic() + SOLOIST_WAIT
    try:
        with (connect or real_connect)(
            f"ws://{HOST}:{port}/",
            open_timeout=SOLOIST_OPEN,
            close_timeout=1,
            max_size=SOLOIST_MAX_BYTES,
        ) as socket:
            socket.send(json.dumps({"type": "command", "command": "get_state"}))
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError("no answer to get_state")
                try:
                    message = json.loads(socket.recv(timeout=left))
                except (ValueError, RecursionError):  # not JSON, or nested too deep
                    continue
                if not isinstance(message, dict):
                    continue
                if message.get("type") == "auth_state" and message.get("logged_in") is False:
                    return None
                if message.get("type") == "playback_state":
                    return soloist_reading(message)
    except (OSError, WebSocketException) as error:
        raise PlayerError(f"soloist does not answer on port {port}: {error}") from None


def fetch(
    context: Context, clock: Callable[[], float] = time.time, connect: Callable | None = None
):
    """The song that is playing, or that was paused less than ``idle_timeout`` seconds ago.
    Nothing when the player plays nothing. ``clock`` and ``connect`` are for tests."""
    player = context.settings.player
    port = context.settings.port or PORTS[player]
    reading = read_soloist(port, connect) if player == "soloist" else read_go_librespot(port)
    if reading is None:
        _forget_pause(context.storage)
        return NOTHING
    if reading.paused and _paused_too_long(context, reading.uri, clock()):
        return NOTHING
    if not reading.paused:
        _forget_pause(context.storage)
    return ready(
        Song(
            title=reading.title,
            artist=reading.artist,
            album=reading.album,
            cover=cover_for(reading.cover_url, context),
        )
    )


def _paused_too_long(context: Context, uri: str, now: float) -> bool:
    """True when this song was paused more than ``idle_timeout`` seconds ago. The first
    update that sees it paused saves the time."""
    path = context.storage / PAUSED
    try:
        saved = json.loads(path.read_bytes())
        since = float(saved["since"]) if saved["uri"] == uri else None
    except (OSError, ValueError, TypeError, KeyError):
        since = None
    if since is None or since > now:  # not seen paused before, or the clock went back
        try:
            write_atomic(path, json.dumps({"uri": uri, "since": now}).encode(), durable=False)
        except OSError as error:
            log.warning("can't save when the song was paused: %s", error)
        return False
    return now - since > context.settings.idle_timeout


def _forget_pause(storage: Path) -> None:
    (storage / PAUSED).unlink(missing_ok=True)


def cover_for(url, context: Context) -> bytes | None:
    """The album cover, from storage or downloaded (and then saved, unless the disk is
    nearly full), in the big size when Spotify has one. It is saved under the name of the
    address given, so a big picture that fails isn't tried again at every update. ``None``
    when there is none or it can't be used: the song is shown without it."""
    if not isinstance(url, str) or not url.startswith(("https://", "http://")):
        return None
    # Named after its address, so the address can't choose a path.
    path = context.storage / (hashlib.sha256(url.encode()).hexdigest()[:24] + COVER)
    try:
        image = path.read_bytes()
    except OSError:
        image = b""
    if usable(image):
        return image
    # Both downloads share one time budget, so a cover can't make the update too slow.
    deadline = time.monotonic() + COVER_BUDGET
    for address in _covers_to_try(url, context.low_disk):
        left = deadline - time.monotonic()
        if left < 2:
            log.info("no time left to try the album cover %s", address)
            return None
        try:
            image = webrequest.get(
                address, max_bytes=COVER_BYTES, total=left, connect_timeout=min(left, 10)
            ).body
        except webrequest.WebError as error:
            log.info("can't download the album cover %s: %s", address, error)
            continue
        if usable(image):
            break
        log.info("the album cover is not a JPEG or PNG file, or is damaged: %s", address)
    else:
        return None
    if not context.low_disk:
        try:
            write_atomic(path, image, durable=False)
        except OSError as error:
            log.warning("can't save the album cover, showing it anyway: %s", error)
    return image


def _covers_to_try(url: str, low_disk: bool = False) -> list[str]:
    """The big (2000 px) version of a Spotify cover first, when there is one, then the address
    as given. Not the big one on a nearly full disk: nothing is kept, so it would be
    downloaded again at every update."""
    found = None if low_disk else SCDN_COVER.match(url)
    big = f"{found[1]}{SCDN_BIG}{found[2]}" if found else url
    return [big, url] if big != url else [url]


def usable(image: bytes) -> bool:
    """True for a JPEG or PNG picture of at most MAX_SIDE x MAX_SIDE pixels that decodes."""
    try:
        with Image.open(io.BytesIO(image), formats=FORMATS) as picture:
            if max(picture.size) > MAX_SIDE:  # read from the header, before decoding
                return False
            picture.draft("RGB", (1000, 1000))  # JPEG: decode at a smaller size, faster
            picture.load()  # decodes it all, so a damaged file is found here, not in draw
        return True
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return False


# --- Drawing ---------------------------------------------------------------------------------


def no_cover(side: int = 300) -> Image.Image:
    """A plain picture of a record, for songs without a cover."""
    picture = Image.new("L", (side, side), 255)
    pen = ImageDraw.Draw(picture)
    pen.ellipse((side * 0.1, side * 0.1, side * 0.9, side * 0.9), fill=60)
    pen.ellipse((side * 0.38, side * 0.38, side * 0.62, side * 0.62), fill=200)
    pen.ellipse((side * 0.47, side * 0.47, side * 0.53, side * 0.53), fill=255)
    return picture


def draw(song: Song, context: Context) -> dict:
    layout = PLUGIN.layout(context.layout, context.settings)
    if song.cover is None:
        cover = no_cover()
    else:
        cover = Image.open(io.BytesIO(song.cover) if isinstance(song.cover, bytes) else song.cover)
        cover.load()
    values = {"cover": cover, "title": song.title, "artist": song.artist, "album": song.album}
    return {name: value for name, value in values.items() if name in layout.blocks}


# --- The "Find Spotify player" helper ----------------------------------------------------------


def running_config_folders(proc: Path = Path("/proc")) -> list[Path]:
    """The ``--config_dir`` of every go-librespot program running on this device (every
    user may read a program's command line in ``/proc``)."""
    folders = []
    for cmdline in proc.glob("[0-9]*/cmdline"):
        try:
            words = [w for w in cmdline.read_bytes().decode(errors="replace").split("\0") if w]
        except OSError:  # the program ended
            continue
        if not words or not Path(words[0]).name.startswith("go-librespot"):
            continue
        for number, word in enumerate(words):
            if word.startswith(("--config_dir=", "-config_dir=")) and word.split("=", 1)[1]:
                folders.append(Path(word.split("=", 1)[1]))
            elif word in ("--config_dir", "-config_dir") and number + 1 < len(words):
                folders.append(Path(words[number + 1]))
    return folders


def config_choice(path: Path, answers: Callable[[int], bool]) -> dict | None:
    """A helper choice for one go-librespot config.yml, or ``None`` when there is no such
    file. ``answers(port)`` says whether something answers on that port now."""
    try:
        config = yaml.safe_load(path.read_text())
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError, yaml.YAMLError) as error:
        return {"show": {"Config file": str(path), "Problem": f"can't be read: {error}"}}
    config = config if isinstance(config, dict) else {}
    server = config.get("server") if isinstance(config.get("server"), dict) else {}
    show = {"Player": str(config.get("device_name") or "go-librespot"), "Config file": str(path)}
    port = server.get("port")
    if not server.get("enabled") or not isinstance(port, int) or not 0 < port < 65536:
        show["Problem"] = (
            "its API server is off: set server: enabled: true and a port (e.g. 24879) in "
            "this file, then restart go-librespot"
        )
        return {"show": show}
    show["Port"] = str(port)
    address = str(server.get("address") or "")
    if address not in LOCAL:
        show["Problem"] = f"its API server listens only on {address}, not on {HOST}"
    elif server.get("cert_file"):
        show["Problem"] = "its API server uses https (cert_file), which this plugin can't read"
    else:
        show["Answers now"] = "yes" if answers(port) else "no: is go-librespot running?"
    return {"show": show, "fill": {"player": "go-librespot", "port": port}}


def _answers(port: int) -> bool:
    try:
        webrequest.get(f"http://{HOST}:{port}/", connect_timeout=2, total=3)
    except webrequest.WebError:
        return False
    return True


def running_soloists(proc: Path = Path("/proc")) -> list[dict]:
    """The name (``-n``) and WebSocket address (``-w`` or ``--ws``) of every soloist program
    running on this device, read from its command line in ``/proc``. Nothing else is kept:
    the command line also holds soloist's secret API key (``-k``)."""
    found = []
    for cmdline in proc.glob("[0-9]*/cmdline"):
        try:
            words = [w for w in cmdline.read_bytes().decode(errors="replace").split("\0") if w]
        except OSError:  # the program ended
            continue
        if not words or Path(words[0]).name != "soloist":
            continue
        if any(word.startswith("--type=") for word in words):  # a helper process of soloist
            continue
        options: dict[str, str] = {}
        for number, word in enumerate(words[1:], 1):
            if words[number - 1] in ("-k", "--key"):  # the secret: never looked at
                continue
            flag, equals, value = word.partition("=")
            if word.startswith(("-w", "-n")) and not word.startswith("--") and len(word) > 2:
                flag, equals, value = word[:2], "=", word[2:].removeprefix("=")  # -w127.0.0.1:1
            if flag in ("-w", "--ws", "-n"):
                if not equals and number + 1 < len(words):
                    value = words[number + 1]
                options[{"--ws": "-w"}.get(flag, flag)] = value
        found.append({"name": options.get("-n", ""), "ws": options.get("-w")})
    return found


def soloist_choice(running: dict, answers: Callable[[int], bool]) -> dict:
    """A helper choice for one running soloist. ``answers(port)`` says whether its WebSocket
    answers now."""
    show = {"Player": running["name"] or "soloist"}
    host, _, number = (running["ws"] or "").rpartition(":")
    host = host.strip("[]")
    if not number.isdigit() or not 0 < int(number) < 65536:
        show["Problem"] = "it was started without a WebSocket address: add -w 127.0.0.1:9878"
        return {"show": show}
    port = int(number)
    show["Port"] = str(port)
    if host not in LOCAL:
        show["Problem"] = f"its WebSocket listens only on {host}, not on {HOST}"
        return {"show": show}
    if host in ("0.0.0.0", "::"):
        show["Warning"] = (
            "anyone on the network can reach soloist's WebSocket: set its WS_ADDR to 127.0.0.1"
        )
    show["Answers now"] = "yes" if answers(port) else "no: is soloist running?"
    return {"show": show, "fill": {"player": "soloist", "port": port}}


def _answers_soloist(port: int) -> bool:
    """True when soloist's WebSocket opens and closes again (no command is sent)."""
    from websockets.exceptions import WebSocketException
    from websockets.sync.client import connect

    try:
        with connect(
            f"ws://{HOST}:{port}/", open_timeout=2, close_timeout=1, max_size=SOLOIST_MAX_BYTES
        ):
            return True
    except (OSError, WebSocketException):
        return False


def find(
    query: Query,
    folders: Callable[[], list[Path]] = running_config_folders,
    proc: Path = Path("/proc"),
) -> list:
    """The ``config.yml`` of the go-librespot programs that run now, then the usual places,
    and the soloist programs that run now."""
    try:
        home = [Path.home() / ".config" / "go-librespot"]
    except RuntimeError:  # no home folder, e.g. for some service users
        home = []
    paths = []
    for folder in [*folders(), *CONFIG_FOLDERS, *home]:
        path = folder / "config.yml"
        if path not in paths:
            paths.append(path)
    choices = [choice for path in paths if (choice := config_choice(path, _answers))]
    choices += [soloist_choice(running, _answers_soloist) for running in running_soloists(proc)]
    if not choices:
        raise HelperProblem(
            "Found neither a go-librespot config.yml nor a running soloist on this device. "
            "Are go-librespot or soloist installed and running? You can also choose the "
            "player and type its port."
        )
    return choices


PLUGIN = Plugin(
    type="librespot_client",
    title="Spotify",
    network="internet",
    setup="Needs go-librespot (with its API server on) or Spotify Soloist running on this Pi.",
    description="The song Spotify is playing on this device through go-librespot or Spotify "
    "Soloist, with its album cover. "
    "Shown only while music plays (interrupt); the other plugins are shown when it stops.",
    settings=Settings,
    layouts=LAYOUTS,
    layout_titles={
        "two_column_three_row": "Cover, artist, album and title",
        "album_art_title": "Cover and title",
        "cover_art_only": "Cover only",
        "two_rows_text_only": "Title and artist",
        "three_rows_text_only": "Title, artist and album",
    },
    fetch=fetch,
    draw=draw,
    sample=Song(
        "Morning Light Over the Harbour", "The Sample Band", "Songs for Paper Screens", SAMPLE
    ),
    refresh=10,
    level="interrupt",
    show_in_quiet_hours=True,
    show_in_quiet_hours_reason="When music starts playing, the screen should respond.",
    helpers={
        "find": Helper(
            find,
            prompt="Look for go-librespot and soloist on this device",
            button="Find Spotify player",
            typed=False,
        )
    },
)
