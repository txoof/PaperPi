"""The librespot_client plugin: reading go-librespot's and soloist's status, the pause timer,
covers, the "Find Spotify player" helper and drawing. No network, no player needed."""

import io
import json
import threading

import pytest
from epdlib import ScreenMode
from PIL import Image

import paperpi.plugins.librespot_client as spotify
from paperpi import webrequest
from paperpi.config import parse
from paperpi.helper import Query, clean
from paperpi.plugin import Context, HelperProblem, State
from paperpi.plugins.librespot_client import (
    PLUGIN,
    PORTS,
    Settings,
    Song,
    config_choice,
    fetch,
    find,
    running_config_folders,
    running_soloists,
    soloist_choice,
)

COVER_URL = "https://i.scdn.co/image/ab67616d00001e02ee0d0dce888c6c8a70db6e8b"


def jpeg(side=64) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (side, side), "red").save(buffer, "JPEG")
    return buffer.getvalue()


def status(**changes):
    """go-librespot's answer while a song plays (shortened from a real one)."""
    track = {
        "album_cover_url": COVER_URL,
        "album_name": "This Is Happening",
        "artist_names": ["LCD Soundsystem"],
        "name": "Dance Yrself Clean",
        "uri": "spotify:track:2cmRpmO04TLaKPzmAzySYZ",
    } | changes.pop("track", {})
    return (
        {"device_name": "DevelPi-Spotify", "paused": False, "stopped": False}
        | {"track": track}
        | changes
    )


class FakeLibrespot:
    """Stands in for webrequest.get: ``answer`` is the /status JSON (``None``: 204, nobody
    connected), ``cover`` the cover's bytes (``None``: the download fails)."""

    def __init__(self, monkeypatch, answer=None, cover=None):
        self.answer = answer
        self.cover = cover
        self.urls = []
        monkeypatch.setattr(spotify.webrequest, "get", self)

    def __call__(self, url, **options):
        self.urls.append(url)
        if url.endswith("/status"):
            if self.answer is None:
                return webrequest.Answer(204, b"", {}, url)
            return webrequest.Answer(200, json.dumps(self.answer).encode(), {}, url)
        if url == COVER_URL and self.cover is not None:
            return webrequest.Answer(200, self.cover, {}, url)
        raise webrequest.WebError("i.scdn.co answered 404 Not Found")


def context(tmp_path, layout="two_column_three_row", low_disk=False, **settings):
    settings = Settings(**settings)
    return Context(settings, 400, 300, ScreenMode.gray(16), tmp_path, layout, low_disk=low_disk)


def test_a_playing_song_is_shown(tmp_path, monkeypatch):
    player = FakeLibrespot(monkeypatch, status(), jpeg())
    fetched = fetch(context(tmp_path, port=3678))
    assert fetched.state is State.READY
    assert fetched.data == Song(
        "Dance Yrself Clean", "LCD Soundsystem", "This Is Happening", jpeg()
    )
    big = COVER_URL.replace("00001e02", spotify.SCDN_BIG)  # tried first; this fake has none
    assert player.urls == ["http://localhost:3678/status", big, COVER_URL]


def test_all_artists_are_named(tmp_path, monkeypatch):
    FakeLibrespot(monkeypatch, status(track={"artist_names": ["A", "B"]}), jpeg())
    assert fetch(context(tmp_path)).data.artist == "A, B"


@pytest.mark.parametrize(
    "answer", [None, status(stopped=True), {**status(), "track": None}, ["not", "a dict"]]
)
def test_nothing_when_nothing_plays(tmp_path, monkeypatch, answer):
    FakeLibrespot(monkeypatch, answer)
    (tmp_path / spotify.PAUSED).write_text("{}")
    assert fetch(context(tmp_path)).state is State.NOTHING
    assert not (tmp_path / spotify.PAUSED).exists()  # a new pause starts the timer again


def test_a_paused_song_stays_for_idle_timeout(tmp_path, monkeypatch):
    player = FakeLibrespot(monkeypatch, status(paused=True), jpeg())
    ctx = context(tmp_path, idle_timeout=10)
    assert fetch(ctx, clock=lambda: 1000).state is State.READY
    assert fetch(ctx, clock=lambda: 1010).state is State.READY
    assert fetch(ctx, clock=lambda: 1011).state is State.NOTHING
    player.answer = status()  # playing again
    assert fetch(ctx, clock=lambda: 1020).state is State.READY
    player.answer = status(paused=True)  # paused again: the timer starts again
    assert fetch(ctx, clock=lambda: 1030).state is State.READY
    assert fetch(ctx, clock=lambda: 1041).state is State.NOTHING


def test_another_paused_song_starts_the_timer_again(tmp_path, monkeypatch):
    player = FakeLibrespot(monkeypatch, status(paused=True), jpeg())
    ctx = context(tmp_path)
    fetch(ctx, clock=lambda: 1000)
    player.answer = status(paused=True, track={"uri": "spotify:track:other"})
    assert fetch(ctx, clock=lambda: 1050).state is State.READY


def test_a_clock_that_went_back_starts_the_timer_again(tmp_path, monkeypatch):
    FakeLibrespot(monkeypatch, status(paused=True), jpeg())
    ctx = context(tmp_path)
    fetch(ctx, clock=lambda: 5000)
    assert fetch(ctx, clock=lambda: 1000).state is State.READY
    assert fetch(ctx, clock=lambda: 1011).state is State.NOTHING


def test_a_damaged_pause_file_starts_the_timer_again(tmp_path, monkeypatch):
    FakeLibrespot(monkeypatch, status(paused=True), jpeg())
    (tmp_path / spotify.PAUSED).write_text("not json")
    assert fetch(context(tmp_path), clock=lambda: 1000).state is State.READY


def test_go_librespot_not_answering_is_a_failure(tmp_path, monkeypatch):
    def refuse(url, **options):
        raise webrequest.WebError("localhost refused the connection")

    monkeypatch.setattr(spotify.webrequest, "get", refuse)
    with pytest.raises(spotify.PlayerError, match="does not answer on port 24879"):
        fetch(context(tmp_path))


def test_the_cover_is_downloaded_once(tmp_path, monkeypatch):
    player = FakeLibrespot(monkeypatch, status(), jpeg())
    fetch(context(tmp_path))
    assert fetch(context(tmp_path)).data.cover == jpeg()
    assert player.urls.count(COVER_URL) == 1


def test_the_cover_is_not_saved_when_the_disk_is_nearly_full(tmp_path, monkeypatch):
    player = FakeLibrespot(monkeypatch, status(), jpeg())
    assert fetch(context(tmp_path, low_disk=True)).data.cover == jpeg()
    fetch(context(tmp_path, low_disk=True))
    assert player.urls.count(COVER_URL) == 2


@pytest.mark.parametrize(
    ("url", "cover"),
    [
        (None, jpeg()),  # no cover
        ("file:///etc/passwd", jpeg()),  # not a web address
        (COVER_URL, None),  # the download fails
        (COVER_URL, b"<html>not a picture</html>"),
        (COVER_URL, jpeg()[:200]),  # damaged
    ],
)
def test_a_song_without_a_usable_cover_is_shown_without_it(tmp_path, monkeypatch, url, cover):
    FakeLibrespot(monkeypatch, status(track={"album_cover_url": url}), cover)
    fetched = fetch(context(tmp_path))
    assert fetched.state is State.READY
    assert fetched.data.cover is None
    assert not list(tmp_path.glob(f"*{spotify.COVER}"))


@pytest.mark.parametrize("layout", PLUGIN.layouts)
def test_draw_gives_each_block_of_the_layout(tmp_path, layout):
    for cover in (jpeg(), None):  # None: the record picture
        values = PLUGIN.draw(Song("Title", "Artist", "Album", cover), context(tmp_path, layout))
        blocks = PLUGIN.layout(layout, Settings()).blocks
        assert set(values) == set(blocks)
        if "cover" in values:
            assert isinstance(values["cover"], Image.Image)


# --- The "Find go-librespot" helper ----------------------------------------------------------


def write_config(folder, text):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.yml").write_text(text)
    return folder / "config.yml"


CONFIG = "device_name: Kitchen\nserver:\n  enabled: true\n  port: 3678\n"


def test_running_config_folders(tmp_path):
    for number, words in enumerate(
        [
            ["/usr/local/bin/go-librespot-daemon", "--config_dir", "/var/lib/go-librespot"],
            ["go-librespot", "--config_dir=/srv/spotify"],
            ["/usr/bin/python3", "--config_dir", "/not/this/one"],
            ["go-librespot", "--config_dir"],  # no folder after it
            ["go-librespot", "--config_dir="],
        ]
    ):
        (tmp_path / str(number)).mkdir()
        (tmp_path / str(number) / "cmdline").write_bytes("\0".join(words).encode() + b"\0")
    (tmp_path / "self").mkdir()  # not a program number
    found = sorted(str(path) for path in running_config_folders(tmp_path))
    assert found == ["/srv/spotify", "/var/lib/go-librespot"]


def test_helper_fills_the_port(tmp_path):
    choice = config_choice(write_config(tmp_path, CONFIG), answers=lambda port: port == 3678)
    assert choice["fill"] == {"player": "go-librespot", "port": 3678}
    assert choice["show"]["Player"] == "Kitchen"
    assert choice["show"]["Answers now"] == "yes"


def test_helper_says_when_nothing_answers(tmp_path):
    choice = config_choice(write_config(tmp_path, CONFIG), answers=lambda port: False)
    assert choice["show"]["Answers now"].startswith("no")
    assert choice["fill"] == {"player": "go-librespot", "port": 3678}


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("device_name: Kitchen\n", "API server is off"),
        ("server:\n  enabled: false\n  port: 3678\n", "API server is off"),
        ("server:\n  enabled: true\n", "API server is off"),  # no port
        ("server:\n  enabled: true\n  port: 0\n", "API server is off"),
        ("server: [1, 2]\n", "API server is off"),
        ("server:\n  enabled: true\n  port: 3678\n  address: 192.0.2.7\n", "only on 192.0.2.7"),
        ("server:\n  enabled: true\n  port: 3678\n  cert_file: /x.pem\n", "https"),
        ("server: [unclosed\n", "can't be read"),
    ],
)
def test_helper_explains_a_config_it_cant_use(tmp_path, text, problem):
    choice = config_choice(write_config(tmp_path, text), answers=lambda port: True)
    assert problem in choice["show"]["Problem"]
    assert "Answers now" not in choice["show"]


def test_helper_skips_missing_files(tmp_path):
    assert config_choice(tmp_path / "config.yml", answers=lambda port: True) is None


def test_find_reads_running_and_usual_folders_once(tmp_path, monkeypatch):
    running = tmp_path / "running"
    usual = tmp_path / "usual"
    write_config(running, CONFIG)
    write_config(usual, CONFIG.replace("3678", "24879"))
    monkeypatch.setattr(spotify, "CONFIG_FOLDERS", (usual, running))
    monkeypatch.setattr(spotify, "_answers", lambda port: True)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    found = clean(
        find(Query("", Settings()), folders=lambda: [running], proc=tmp_path / "proc"),
        ["player", "port"],
    )
    assert [choice.fill for choice in found.choices] == [
        {"player": "go-librespot", "port": 3678},
        {"player": "go-librespot", "port": 24879},
    ]


def test_find_without_any_config(tmp_path, monkeypatch):
    monkeypatch.setattr(spotify, "CONFIG_FOLDERS", ())
    monkeypatch.setenv("HOME", str(tmp_path))
    with pytest.raises(HelperProblem, match="Found neither"):
        find(Query("", Settings()), folders=lambda: [], proc=tmp_path / "proc")


# --- Soloist ---------------------------------------------------------------------------------


def cover_list(*sizes):
    return [{"url": f"https://example.org/{size}.jpg", "size": size} for size in sizes]


def playback(status="playing", **item):
    """Soloist's ``playback_state`` message (shortened from a real one)."""
    song = {
        "uri": "spotify:track:4hGc42qyzkBMoHGddyX565",
        "decorations": {
            "identity": {"name": "Andrew in Drag"},
            "visual_identity": {"cover": cover_list("small", "default", "large", "xlarge")},
            "parent": {"entity": {"decorations": {"identity": {"name": "Love at the Bottom"}}}},
            "creators": [
                {"entity": {"decorations": {"identity": {"name": "The Magnetic Fields"}}}},
                {"entity": {"decorations": {"identity": {"name": "Second"}}}},
            ],
        },
    } | item
    return {"type": "playback_state", "status": status, "item": song}


AUTH = {"type": "auth_state", "logged_in": True, "is_active": True, "device_name": "Pi"}


class FakeSocket:
    def __init__(self, messages):
        self.messages = list(messages)
        self.sent = []

    def __enter__(self):
        return self

    def __exit__(self, *error):
        return False

    def send(self, text):
        self.sent.append(json.loads(text))

    def recv(self, timeout=None):
        if not self.messages:
            raise TimeoutError("timed out waiting for a message")
        message = self.messages.pop(0)
        if isinstance(message, Exception):
            raise message
        return message if isinstance(message, str) else json.dumps(message)


def soloist(messages):
    """A ``connect`` that gives a socket answering with ``messages`` (an exception is raised)."""
    sockets = []

    def connect(url, **options):
        sockets.append((url, options, FakeSocket(messages)))
        return sockets[-1][2]

    connect.sockets = sockets
    return connect


def soloist_context(tmp_path, **settings):
    return context(tmp_path, player="soloist", **settings)


def test_a_soloist_song_is_shown(tmp_path, monkeypatch):
    FakeLibrespot(monkeypatch, cover=jpeg())
    connect = soloist([AUTH, playback()])
    fetched = fetch(soloist_context(tmp_path), connect=connect)
    assert fetched.state is State.READY
    assert fetched.data.title == "Andrew in Drag"
    assert fetched.data.artist == "The Magnetic Fields, Second"
    assert fetched.data.album == "Love at the Bottom"
    url, options, socket = connect.sockets[0]
    assert url == "ws://localhost:9878/"
    assert options["max_size"] == spotify.SOLOIST_MAX_BYTES
    assert socket.sent == [{"type": "command", "command": "get_state"}]


def test_soloist_uses_the_largest_cover(tmp_path, monkeypatch):
    player = FakeLibrespot(monkeypatch, cover=jpeg())
    fetch(soloist_context(tmp_path), connect=soloist([playback()]))
    assert player.urls == ["https://example.org/xlarge.jpg"]


@pytest.mark.parametrize("status", ["playing", "buffering"])
def test_soloist_playing_and_buffering_are_playing(tmp_path, monkeypatch, status):
    FakeLibrespot(monkeypatch, cover=jpeg())
    ctx = soloist_context(tmp_path)
    (tmp_path / spotify.PAUSED).write_text("{}")
    assert fetch(ctx, connect=soloist([playback(status)])).state is State.READY
    assert not (tmp_path / spotify.PAUSED).exists()


def test_a_paused_soloist_song_stays_for_idle_timeout(tmp_path, monkeypatch):
    FakeLibrespot(monkeypatch, cover=jpeg())
    ctx = soloist_context(tmp_path, idle_timeout=10)
    paused = lambda: soloist([AUTH, playback("paused")])  # noqa: E731
    assert fetch(ctx, clock=lambda: 1000, connect=paused()).state is State.READY
    assert fetch(ctx, clock=lambda: 1010, connect=paused()).state is State.READY
    assert fetch(ctx, clock=lambda: 1011, connect=paused()).state is State.NOTHING


@pytest.mark.parametrize(
    "messages",
    [
        [AUTH, playback("idle")],
        [AUTH, playback("surprise")],
        [AUTH, {"type": "playback_state", "status": "playing"}],  # no item
        [AUTH, {"type": "playback_state", "status": "playing", "item": 5}],
        [{**AUTH, "logged_in": False}],
        [{"type": "volume_changed"}, "not json", "[1]", playback("idle")],
    ],
)
def test_soloist_nothing_to_show(tmp_path, messages):
    assert fetch(soloist_context(tmp_path), connect=soloist(messages)).state is State.NOTHING


def test_soloist_missing_or_wrong_fields_give_empty_text(tmp_path, monkeypatch):
    FakeLibrespot(monkeypatch)
    bad = {"uri": 5, "decorations": {"identity": 3, "creators": [None, {"entity": 1}, "x"]}}
    fetched = fetch(soloist_context(tmp_path), connect=soloist([playback(**bad)]))
    assert fetched.data == Song("", "", "", None)
    bare = {"type": "playback_state", "status": "playing", "item": {}}
    assert fetch(soloist_context(tmp_path), connect=soloist([bare])).data == Song("", "", "", None)


def test_soloist_cover_list_of_the_wrong_type(tmp_path, monkeypatch):
    FakeLibrespot(monkeypatch)
    item = {"decorations": {"visual_identity": {"cover": [{"size": "large"}, 4, {"url": 3}]}}}
    assert fetch(soloist_context(tmp_path), connect=soloist([playback(**item)])).data.cover is None


@pytest.mark.parametrize(
    "problem",
    [
        ConnectionRefusedError("refused"),
        TimeoutError("timed out"),
        OSError("unreachable"),
    ],
)
def test_soloist_not_answering_is_a_failure(tmp_path, problem):
    def refuse(url, **options):
        raise problem

    with pytest.raises(spotify.PlayerError, match="soloist does not answer on port 4000"):
        fetch(soloist_context(tmp_path, port=4000), connect=refuse)


def test_soloist_closing_the_connection_is_a_failure(tmp_path):
    from websockets.exceptions import ConnectionClosedError, InvalidHandshake

    closed = ConnectionClosedError(None, None)
    for error in (closed, InvalidHandshake("bad")):
        with pytest.raises(spotify.PlayerError, match="soloist does not answer"):
            fetch(soloist_context(tmp_path), connect=soloist([AUTH, error]))


def test_soloist_that_sends_no_state_is_a_failure(tmp_path):
    with pytest.raises(spotify.PlayerError, match="soloist does not answer"):
        fetch(soloist_context(tmp_path), connect=soloist([AUTH]))


def test_soloist_over_a_real_websocket(tmp_path, monkeypatch):
    from websockets.sync.server import serve

    FakeLibrespot(monkeypatch, cover=jpeg())

    def handler(socket):
        assert json.loads(socket.recv())["command"] == "get_state"
        socket.send(json.dumps(AUTH))
        socket.send(json.dumps(playback()))

    with serve(handler, "127.0.0.1", 0) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.socket.getsockname()[1]
        fetched = fetch(soloist_context(tmp_path, port=port))
        assert fetched.data.title == "Andrew in Drag"
        assert _answers_soloist(port)
        server.shutdown()
    assert not _answers_soloist(port)


def _answers_soloist(port):
    return spotify._answers_soloist(port)


# --- Covers in the big size ------------------------------------------------------------------

SCDN = "https://i.scdn.co/image/ab67616d0000b273b1e9334bcf30dce35439fc48"
SCDN_BIG = "https://i.scdn.co/image/ab67616d000082c1b1e9334bcf30dce35439fc48"


class FakeCovers:
    def __init__(self, monkeypatch, pictures):
        self.pictures = pictures  # address -> bytes; others fail
        self.urls = []
        monkeypatch.setattr(spotify.webrequest, "get", self)

    def __call__(self, url, **options):
        self.urls.append(url)
        if url in self.pictures:
            return webrequest.Answer(200, self.pictures[url], {}, url)
        raise webrequest.WebError("404")


def test_the_big_cover_is_tried_first(tmp_path, monkeypatch):
    covers = FakeCovers(monkeypatch, {SCDN_BIG: jpeg(80), SCDN: jpeg(40)})
    assert spotify.cover_for(SCDN, context(tmp_path)) == jpeg(80)
    assert covers.urls == [SCDN_BIG]
    assert spotify.cover_for(SCDN, context(tmp_path)) == jpeg(80)  # from storage
    assert covers.urls == [SCDN_BIG]


@pytest.mark.parametrize("big", [None, b"not a picture", jpeg(3001)])
def test_a_big_cover_that_fails_falls_back_and_is_not_tried_again(tmp_path, monkeypatch, big):
    pictures = {SCDN: jpeg(40)} | ({SCDN_BIG: big} if big else {})
    covers = FakeCovers(monkeypatch, pictures)
    assert spotify.cover_for(SCDN, context(tmp_path)) == jpeg(40)
    assert covers.urls == [SCDN_BIG, SCDN]
    assert spotify.cover_for(SCDN, context(tmp_path)) == jpeg(40)
    assert len(covers.urls) == 2


def test_other_addresses_are_used_as_they_are(tmp_path, monkeypatch):
    covers = FakeCovers(monkeypatch, {"https://example.org/a.jpg": jpeg()})
    assert spotify.cover_for("https://example.org/a.jpg", context(tmp_path)) == jpeg()
    assert covers.urls == ["https://example.org/a.jpg"]


def test_no_cover_when_both_sizes_fail(tmp_path, monkeypatch):
    FakeCovers(monkeypatch, {})
    assert spotify.cover_for(SCDN, context(tmp_path)) is None


# --- Soloist in the helper -------------------------------------------------------------------


def write_cmdline(proc, number, *words):
    (proc / str(number)).mkdir(parents=True)
    (proc / str(number) / "cmdline").write_bytes("\0".join(words).encode() + b"\0")


def test_running_soloists_reads_only_name_and_address(tmp_path):
    write_cmdline(
        tmp_path, 1, "/home/pi/.local/bin/soloist", "-n", "Pi Spotify", "-k", "SECRET", "-w",
        "127.0.0.1:9878", "-z", "500",
    )  # fmt: skip
    write_cmdline(tmp_path, 2, "soloist", "-k=SECRET", "--ws=[::1]:9000", "-n=Den")
    write_cmdline(tmp_path, 3, "soloist", "--ws", "0.0.0.0:9001", "-k", "SECRET")
    write_cmdline(tmp_path, 4, "soloist", "--type=crashpad-handler", "-w", "1.2.3.4:5")
    write_cmdline(tmp_path, 5, "soloist-other", "-w", "127.0.0.1:1")
    write_cmdline(tmp_path, 6, "python3", "-w", "127.0.0.1:2")
    (tmp_path / "self").mkdir()
    found = sorted(running_soloists(tmp_path), key=lambda item: item["ws"])
    assert found == [
        {"name": "", "ws": "0.0.0.0:9001"},
        {"name": "Pi Spotify", "ws": "127.0.0.1:9878"},
        {"name": "Den", "ws": "[::1]:9000"},
    ]
    assert "SECRET" not in repr(found)


def test_soloist_choice_fills_player_and_port():
    choice = soloist_choice({"name": "Pi Spotify", "ws": "127.0.0.1:9878"}, lambda port: True)
    assert choice == {
        "show": {"Player": "Pi Spotify", "Port": "9878", "Answers now": "yes"},
        "fill": {"player": "soloist", "port": 9878},
    }
    choice = soloist_choice({"name": "", "ws": "localhost:9"}, lambda port: False)
    assert choice["show"]["Player"] == "soloist"
    assert choice["show"]["Answers now"].startswith("no")


@pytest.mark.parametrize(
    ("ws", "problem"),
    [
        ("192.0.2.7:9878", "only on 192.0.2.7"),
        (None, "without a WebSocket"),
        ("x:99999", "without"),
    ],
)
def test_soloist_choice_explains_what_it_cant_use(ws, problem):
    choice = soloist_choice({"name": "", "ws": ws}, lambda port: True)
    assert problem in choice["show"]["Problem"]
    assert "fill" not in choice


def test_find_adds_soloist_without_the_key(tmp_path, monkeypatch):
    proc = tmp_path / "proc"
    write_cmdline(proc, 1, "soloist", "-n", "Pi", "-k", "SECRET", "-w", "127.0.0.1:9878")
    write_config(tmp_path / "cfg", CONFIG)
    monkeypatch.setattr(spotify, "CONFIG_FOLDERS", ())
    monkeypatch.setattr(spotify, "_answers", lambda port: True)
    monkeypatch.setattr(spotify, "_answers_soloist", lambda port: True)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    found = find(Query("", Settings()), folders=lambda: [tmp_path / "cfg"], proc=proc)
    assert [choice["fill"]["player"] for choice in found] == ["go-librespot", "soloist"]
    assert "SECRET" not in repr(found)


def test_find_with_only_soloist(tmp_path, monkeypatch):
    proc = tmp_path / "proc"
    write_cmdline(proc, 1, "soloist", "-w", "127.0.0.1:9878")
    monkeypatch.setattr(spotify, "CONFIG_FOLDERS", ())
    monkeypatch.setattr(spotify, "_answers_soloist", lambda port: False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    found = find(Query("", Settings()), folders=lambda: [], proc=proc)
    assert found[0]["fill"] == {"player": "soloist", "port": 9878}


# --- Settings --------------------------------------------------------------------------------


def test_an_old_block_with_only_a_port_still_means_go_librespot():
    config = parse(
        'config_version = 1\n[display]\ntype = "virtual"\nwidth = 800\nheight = 480\n'
        '[[plugin]]\nid = "Spotify"\ntype = "librespot_client"\nport = 24879\n'
        "idle_timeout = 30\n"
    )
    old = config.plugin("Spotify").settings
    assert (old.player, old.port, old.idle_timeout) == ("go-librespot", 24879, 30)
    assert Settings().port is None
    assert PORTS == {"go-librespot": 24879, "soloist": 9878}


def test_the_usual_port_of_the_player_is_used_when_port_is_empty(tmp_path, monkeypatch):
    player = FakeLibrespot(monkeypatch, status(), jpeg())
    fetch(context(tmp_path))
    assert player.urls[0] == "http://localhost:24879/status"
    connect = soloist([AUTH, playback("idle")])
    fetch(soloist_context(tmp_path), connect=connect)
    assert connect.sockets[0][0] == "ws://localhost:9878/"


def test_a_slow_big_cover_does_not_lead_to_a_second_download(tmp_path, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(spotify.time, "monotonic", lambda: now[0])
    urls = []

    def slow(url, **options):
        urls.append((url, options["total"]))
        now[0] += options["total"]  # the request used all its time
        raise webrequest.WebError("i.scdn.co did not answer in time")

    monkeypatch.setattr(spotify.webrequest, "get", slow)
    assert spotify.cover_for(SCDN, context(tmp_path)) is None
    assert urls == [(SCDN_BIG, spotify.COVER_BUDGET)]


def test_a_nearly_full_disk_downloads_the_given_size(tmp_path, monkeypatch):
    covers = FakeCovers(monkeypatch, {SCDN_BIG: jpeg(80), SCDN: jpeg(40)})
    assert spotify.cover_for(SCDN, context(tmp_path, low_disk=True)) == jpeg(40)
    assert covers.urls == [SCDN]


def test_soloist_that_only_sends_other_messages_times_out(tmp_path, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(spotify.time, "monotonic", lambda: now[0])

    class Chatty(FakeSocket):
        def recv(self, timeout=None):
            now[0] += 2
            return json.dumps({"type": "volume_changed"})

    def connect(url, **options):
        assert options["close_timeout"] <= 1
        return Chatty([])

    with pytest.raises(spotify.PlayerError, match="no answer to get_state"):
        fetch(soloist_context(tmp_path), connect=connect)


def test_soloist_message_nested_too_deep_is_skipped(tmp_path):
    deep = "[" * 100_000
    with pytest.raises(spotify.PlayerError, match="soloist does not answer"):
        fetch(soloist_context(tmp_path), connect=soloist([deep]))


def test_soloist_every_network_address_is_offered_with_a_warning():
    for host in ("0.0.0.0", "[::]"):
        choice = soloist_choice({"name": "", "ws": f"{host}:9878"}, lambda port: True)
        assert choice["fill"] == {"player": "soloist", "port": 9878}
        assert "WS_ADDR to 127.0.0.1" in choice["show"]["Warning"]
    local = soloist_choice({"name": "", "ws": "127.0.0.1:9878"}, lambda port: True)
    assert "Warning" not in local["show"]


def test_running_soloists_reads_attached_options_and_skips_the_key(tmp_path):
    write_cmdline(tmp_path, 1, "soloist", "-k", "-wSECRET", "-nDen", "-w127.0.0.1:9878")
    assert running_soloists(tmp_path) == [{"name": "Den", "ws": "127.0.0.1:9878"}]
