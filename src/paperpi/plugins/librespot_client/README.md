# librespot_client

Shows the currently playing song, artist and album art from Spotify, played on this Pi through [go-librespot](https://github.com/devgianlu/go-librespot) or Spotify Soloist.

This plugin typically remains dormant and invisible on PaperPi until music starts playing. When music starts, the plugin will jump to the foreground using the `interrupt` display level and keep control of the screen until the music stops.

![The plugin's default layout on the 9.7" screen: the cover, with the artist and album next to it and the title below](../../../../tests/images/librespot_client-two_column_three_row-9in7.png)

## What you need

One Spotify player running on the same Pi as PaperPi. A player turns the Pi into a Spotify speaker: in the Spotify app, you pick the Pi as the speaker. The plugin works with two players:

- **Spotify Soloist** (`soloist`): Spotify's own player for devices like the Pi. Use this one for a new setup.
- **go-librespot**: a player written by volunteers, not by Spotify. It still works for many people, but it has limits (see below).

Both players only answer programs on the same Pi, so PaperPi and the player must run on the same Pi. Run only one Spotify player on a Pi; with two, the Spotify app shows the Pi twice.

### go-librespot has limits

go-librespot logs in to Spotify in a way that Spotify does not support and is slowly shutting down. Some accounts, often new ones, can't log in through go-librespot at all, and others may stop working later. Spotify does not say which accounts are affected. If go-librespot doesn't show up in the Spotify app, or plays nothing, use Spotify Soloist instead.

### Set up Spotify Soloist

Soloist is a program from Spotify. It is not part of PaperPi, and Spotify does not allow sharing its program file, so each Pi downloads its own copy from Spotify. [soloist-autoupdate](https://github.com/txoof/soloist-autoupdate) installs soloist on a Pi and keeps it up to date (a soloist program stops working about 90 days after it was made).

1. **Get an API key.** An API key is a password that lets soloist use your Spotify account. You need a Spotify **Premium** account to make one. Log in at <https://developer.spotify.com/dashboard/soloist>, accept the terms if asked, and click **Generate**. Keep the key private, like a password.
2. **Install soloist.** Log in to the Pi (with SSH, as the user who will listen to the music, not as root) and run:

    ```bash
    curl -fsSL https://raw.githubusercontent.com/txoof/soloist-autoupdate/main/install.sh | bash
    ```

    It asks for the name to show in the Spotify app (default: the Pi's name followed by "Spotify") and for your API key.
3. **Check it plays.** In the Spotify app, pick that name as the speaker and play a song.

soloist-autoupdate starts soloist with its **WebSocket** on `127.0.0.1:9878`. A WebSocket is a connection over which a program can ask soloist what is playing; this plugin uses it. It has no password, so keep the address `127.0.0.1`: then only programs on this Pi can reach it. The [soloist-autoupdate README](https://github.com/txoof/soloist-autoupdate#readme) explains updates, sound settings and how to remove it.

Started soloist yourself, without soloist-autoupdate? Then give it `-w 127.0.0.1:9878`, so the WebSocket is switched on.

### Set up go-librespot

Switch on go-librespot's **API server**: the part that tells other programs what is playing. Add this to go-librespot's `config.yml`, then restart go-librespot:

```yaml
server:
  enabled: true
  port: 24879
```

## Set it up

1. In the PaperPi web interface, open the **Plugin Library** and add **Spotify**.
2. On its settings page, press **Find Spotify player**. The plugin looks for go-librespot's `config.yml` and for a running soloist on this Pi, and shows each player's name, its port, and whether it answers now.
3. Press **Use** next to your player. That fills in the `player` and `port` settings. When you switch to soloist by hand, leave `port` empty: an old `port = 24879` is go-librespot's port, not soloist's.
4. Save, and play a song from the Spotify app.

Note: if go-librespot's API server is switched off, **Find Spotify player** says what to change in `config.yml`. For soloist it says when it was started without `-w`.

## When it is shown

While actively playing, the plugin takes over the screen. When the music stops, the other plugins are shown again. A paused song stays on the screen for `idle_timeout`, a default of 10 seconds, so a short pause doesn't change the screen. This is called an interrupt plugin; [Understanding Plugin Schedules](https://txoof.github.io/PaperPi/take-turns/) explains the levels.

**Quiet hours:** if you use a [schedule](https://txoof.github.io/PaperPi/schedule/), the music also appears in its quiet hours. The setting `show_in_quiet_hours` is on by default: when music starts playing, the screen should respond. Untick it on the settings page (or write `show_in_quiet_hours = false`) to have the music wait until quiet hours end.

## Layouts

| Layout                           | Shows                                                           |
| -------------------------------- | --------------------------------------------------------------- |
| `two_column_three_row` (default) | the cover with the artist and album next to it, the title below |
| `album_art_title`                | a large cover with the title below it                           |
| `cover_art_only`                 | only the cover                                                  |
| `two_rows_text_only`             | the title and the artist                                        |
| `three_rows_text_only`           | the title, the artist and the album                             |

| `two_column_three_row` | `album_art_title` | `cover_art_only` |
|---|---|---|
| ![two_column_three_row](../../../../tests/images/librespot_client-two_column_three_row-9in7.png) | ![album_art_title](../../../../tests/images/librespot_client-album_art_title-9in7.png) | ![cover_art_only](../../../../tests/images/librespot_client-cover_art_only-9in7.png) |

| `two_rows_text_only` | `three_rows_text_only` | `two_column_three_row` on a color screen |
|---|---|---|
| ![two_rows_text_only](../../../../tests/images/librespot_client-two_rows_text_only-9in7.png) | ![three_rows_text_only](../../../../tests/images/librespot_client-three_rows_text_only-9in7.png) | ![color](../../../../tests/images/librespot_client-two_column_three_row-5in65.png) |

Long titles are drawn smaller; text that still doesn't fit ends with "…". Titles are in [Oswald](https://fonts.google.com/specimen/Oswald), the artist and album in [Montserrat](https://fonts.google.com/specimen/Montserrat) SemiBold, as in PaperPi v1. The layouts are the same as the [Music server (LMS)](../lms_client/README.md) plugin's.

## Covers

Each album cover is downloaded once and kept in the plugin's storage folder (at most 5 MB, JPEG or PNG; on a nearly full disk it is not kept), so a song played again doesn't download it again. When Spotify offers it, the plugin asks for the large 2000 px picture. If that fails, it uses the size the player gave. Covers saved before this was added stay at the size they were saved at, until they are removed from the plugin's storage folder. A song without a cover shows a plain picture of a record.

## When something is wrong

When the player doesn't answer (it is not running, or the port is wrong), the plugin's card on the web interface's home page shows the error, and PaperPi tries again at the next update. After 3 failures in a row the plugin is paused for 30 minutes and the Warnings page shows it too ([Troubleshooting](https://txoof.github.io/PaperPi/troubleshooting/)). When nothing is playing, the plugin just waits: that is not an error.

## Settings

| Setting        | Default        | Meaning                                                                  |
| -------------- | -------------- | ------------------------------------------------------------------------ |
| `player`       | `go-librespot` | `go-librespot` or `soloist`                                              |
| `port`         | empty          | port of the player's server; empty means its usual port: `24879` for go-librespot, `9878` for soloist |
| `idle_timeout` | `10`           | seconds a paused song stays on the screen before other plugins are shown |

The plugin asks for a new picture every 10 seconds unless you change `refresh`.

PaperPi v1's `player_name` setting is gone: the plugin only reports on the player you choose. A config file that has only a `port` and no `player` still means go-librespot.

### Configuration Keys

```toml
[[plugin]]
id = "librespot_client-e17e8f3c"
name = "Spotify"
type = "librespot_client"
player = "soloist"
port = 9878
idle_timeout = 30
```

## For developers

Each update is run as a new process; the plugin saves the time a song was paused in a small file for memory.

- **go-librespot** is read with a web request to `http://localhost:<port>/status`.
- **Soloist** is read through a WebSocket (the `websockets` library) at `ws://localhost:<port>/`. The plugin sends `{"type":"command","command":"get_state"}`, reads messages until a `playback_state` arrives (at most 5 seconds), and closes the connection. `playing` and `buffering` count as playing, `paused` as paused, and `idle` or no song as nothing to show. The cover is the largest of the item's covers.
- **Find Spotify player** looks for `config.yml` in the folder of each go-librespot program that runs now (its `--config_dir`), then in `/var/lib/go-librespot/` and `~/.config/go-librespot/`. For soloist it reads the command line of each running `soloist` in `/proc`, and keeps only the `-w` address and the `-n` name, never the secret `-k` key.
- **Covers**: a Spotify cover address holds a size code (`0000b273` is 640 px). The plugin swaps it for `000082c1` (2000 px). Spotify does not document this, so the original address is the fallback; the saved file is named after the original address.

Try it without a screen: `uv run paperpi render librespot_client` (sample song), or with the song playing now: `uv run paperpi render librespot_client --live`. The sample cover, [`sample/cover.png`](sample/cover.png), was drawn for PaperPi; the sample song is made up. The fonts are under the SIL Open Font License ([`fonts/Oswald-OFL.txt`](../../fonts/Oswald-OFL.txt), [`fonts/Montserrat-OFL.txt`](../../fonts/Montserrat-OFL.txt)).
