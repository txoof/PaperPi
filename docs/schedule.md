# Resting the Screen and Schedules

A schedule is optional: without one, your plugins take turns at all times, as described in [Understanding Plugin Schedules](take-turns.md). Add one if you want the screen to stop changing at night, or to show other plugins at some times of the day.

## Rest at night

On the web interface, open **Screen & system** and press **Change schedule…**. Tick **Quiet time**, choose the times and press **Save**. The **Schedule** part of Screen & system shows the whole week.

![The Change schedule page](images/web/change-schedule-light.png)

In the config file, the same is:

```toml
[schedule.quiet]
from = "23:00"
to = "07:00"
```

From 23:00 to 07:00 the screen keeps one picture: the one of the plugin shown last, with the line "Sleeping until 07:00" under it. Only alerts and music players change it (see [Quiet time](#quiet-time)).

!!! warning "A clock in quiet time shows the wrong time"
    The picture does not change, so a clock or departure times left on the screen are soon wrong. Name a plugin whose picture can stay up for hours: add `plugin = "moon"` under `[schedule.quiet]`, with the id of your own plugin.

## A full example

You only write down what should differ from normal. Replace the ids with your own.

```toml
# Quiet time, every day: the screen shows one picture and stops changing
[schedule.quiet]
from = "21:00"
to = "09:00"
plugin = "weather-later"    # the picture that stays up; optional
note = "bottom"             # "Sleeping until ..." at the "bottom", the "top", or "off"

# Weekday mornings: a new plugin every 3 minutes
[[schedule.window]]
days = ["mon", "tue", "wed", "thu", "fri"]
from = "08:00"
to = "09:00"
plugins = ["transport", "weather-today", "xkcd", "moon"]
update_every = 180

# Weekdays: a new plugin every hour
[[schedule.window]]
days = ["mon", "tue", "wed", "thu", "fri"]
from = "09:00"
to = "21:00"
plugins = ["weather-later", "xkcd", "moon"]
update_every = 3600
```

## Three rules

1. **Normally**, at any time not mentioned, PaperPi works as it does without a schedule.
2. **In quiet time** the screen rests.
3. **A window wins over quiet time.** In the example, quiet time ends at 08:00 on weekdays and at 09:00 at the weekend.

## Windows

On the web interface, open **Screen & system**, press **Change schedule…** and then **Add a time window…**. Choose the days, the times, the plugins (and their order) and how often the screen changes, then press **Save**. Each window in the list can be changed with **Edit** or taken out with **Remove…**.

![The page of a time window](images/web/schedule-window-light.png)

In the config file, a window is a `[[schedule.window]]` block (two brackets), one for each time of day.

- `from` and `to`: 24-hour times in quotes.
- `plugins`: the ids of the plugins that take turns, in that order, or `"all"`.
- `update_every`: with it, the screen changes every so many seconds (at least 60), each time to the next plugin. Without it, plugins take their normal turns.
- `days`: `"mon"` to `"sun"`. Leave it out for every day.

Music and alerts appear at once, without being listed. Two windows may not overlap. A window or quiet time may cross midnight; `days` is the day it starts. Times are the Pi's local time, so summer and winter time are handled.

## Quiet time

- `plugin` is drawn once at the start and stays up. Without it, the plugin shown last stays. It has to be a plugin that takes turns (level `rotation`).
- The picture says when quiet time ends, e.g. "Sleeping until 08:00". `note` says where: `"bottom"` (if you leave it out), `"top"`, or `"off"` for no line. It is white text on a black strip. The plugin draws a little lower to make room, so nothing is covered. Music, alerts, and the pictures PaperPi shows when no plugin has anything (such as the small clock) don't have the line.
- Alerts still appear. When an alert ends, the quiet picture comes back.
- Music players also appear in quiet time: while music plays, its plugin is on the screen and shows each new song. When the music stops, the quiet picture comes back.
- To keep a music player off the screen at night, open its settings page, open **Time limit, alerts, storage, quiet time**, untick `show_in_quiet_time` and save. In the config file it is `show_in_quiet_time = false` in that plugin's `[[plugin]]` block. Only some plugins have this setting, and it only works at level `interrupt`; every other interrupt plugin waits until quiet time ends.

All settings are in the [Settings reference](settings.md#schedule).

## Plugins get new data only when needed

With a schedule, a plugin gets new data only when its picture could be shown: while it takes turns, or shortly before the screen changes to it. For the picture with the line, the plugin gets new data once: just before quiet time when `plugin` names it, else when quiet time starts. In quiet time, only alerts and the music players that may appear are checked. Every plugin still gets new data once when PaperPi starts. So a plugin's picture on the web interface may be hours old.

## Where to find a plugin's id

Open the plugin's settings page in the web interface and look under **Technical information**, or run `sudo paperpi list` on the Pi.

## Saving it

Quiet time and time windows can be set on the web interface (**Screen & system**, then **Change schedule…**); a saved change applies at once. You can also write them in the config file, `/etc/paperpi/paperpi.toml`, by hand. Then press **Apply changes** on the web interface's **Review changes** page, or run `sudo paperpi reload`.
