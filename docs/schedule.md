# Schedules

PaperPi supports schedules, to show relevant information at a particular time of day or to pause updates during quiet hours.

Schedules can:

- **stop screen updates**, for example at night (quiet hours)
- **show only some plugins at defined times**, such as public transport on weekday mornings (a time window)
- **change the screen less often**, such as once an hour while you are out (also a time window)

Schedules are optional. If left unset, plugins take turns as described in [Understanding Plugin Schedules](take-turns.md).

## Quiet Hours

To preserve screen life or limit distractions during a selected period, use the **Quiet Hours** feature. During quiet hours, the screen is not updated, and a banner on it shows that it is sleeping.

Note: quiet hours can be interrupted by a [scheduled plugin window](#scheduled-plugin-windows), and by plugins with the level alert or interrupt, such as music players (see [During quiet hours](#during-quiet-hours)).

To set quiet hours:

1. Open **Screen & system** in the web interface. In the **Schedule** section, press **Change schedule…**.
2. Tick **On** next to **Quiet Hours**, and set **From** and **To**, for example 23:00 and 08:00. (Some browsers show these fields with AM and PM.)
3. Choose the **Plugin to display during sleep**: one whose picture is still right hours later, such as the moon or the weather.
4. Press **Save**. It applies at once, every day.

![The Change schedule page: Quiet Hours on top, the time windows below it](images/web/change-schedule-light.png)

From 23:00 to 08:00 the screen now keeps one picture. The banner at the top or bottom of the screen shows when quiet hours end, so you can see that the screen is resting and not malfunctioning. You can choose its place, or switch it off.

![The moon phase plugin in quiet hours, with the line "Sleeping until 08:00" at the bottom](images/quiet-hours-moon.png)

Alerts and music players can still interrupt quiet hours; see [During quiet hours](#during-quiet-hours).

!!! warning "A clock shows the wrong time during quiet hours"
    The picture does not change, so a clock or departure times left on the screen are soon wrong. That can also happen with **Last shown plugin**, which is used when you don't choose a plugin.

## Scheduled Plugin Windows

A time window shows only the plugins you select, on the days and at the times you set. For example, only public transport and the weather, on weekdays from 07:00 to 09:00:

1. On **Screen & system**, press **Change schedule…**, then **Add a time window…**. (If you just changed quiet hours, press **Save** there first; changes you didn't save are lost.)
2. Untick the **Days** you don't want, here Sat and Sun, and set **From** and **To**.
3. Under **Plugins**, choose **Only these, in this order** and tick the plugins. Change their order with the arrows or by dragging.
4. Under **Screen changes**, choose:
    - **Normal turns**: each plugin stays for its own display time, as it does without a schedule.
    - **A new plugin every …**: the screen changes at a fixed pace, for example every 3 minutes. For every hour, fill in 1 and choose **hours**.
5. Press **Save**. It applies at once.

![The page of a time window: days, times, plugins and how often the screen changes](images/web/schedule-window-light.png)

The list has only plugins that take turns, are switched on, and have all their required settings. Music players and alerts are not in it: they appear by themselves when they have something to show.

**Edit** and **Remove…** next to a window change it or take it out. The **Schedule** section of Screen & system then shows your whole week, and what applies now.

## How it fits together

1. **Normally**, at any time you didn't set, PaperPi works as it does without a schedule.
2. **In quiet hours** the screen rests.
3. **A window wins over quiet hours.** With quiet hours until 09:00 and a window from 08:00 on weekdays, the screen starts changing at 08:00 on weekdays and at 09:00 at the weekend.

Two windows can't overlap. Quiet hours and a window may both cross midnight; a window's days are the days it starts on. Times are the Pi's local time, and follow summer and winter time.

## During quiet hours

- The chosen plugin is drawn once and its picture stays up. It has to be a plugin that takes turns (level `rotation`).
- The banner ("Sleeping until" and the time) is white text on a black strip, at the bottom or at the top, or not there at all. The plugin's picture is made a little smaller to make room, so nothing is covered. Music, alerts, and the pictures PaperPi shows when no plugin has anything (such as the small clock) don't have the banner.
- **Alerts** still appear. When an alert ends, the quiet picture comes back.
- **Music players** also appear: while music plays, the screen shows each new song. When the music stops, the quiet picture comes back.
- **To keep a music player off the screen at night**, open its settings page, open **General** and then **Time limit, alerts, storage, quiet hours**, untick `show_in_quiet_hours` and save. Only some plugins have this setting, and it only works at level `interrupt`. Every other interrupt plugin waits until quiet hours end.
- **Show now** on the Home page works in quiet hours too. After that plugin's turn, the quiet picture comes back.

## Plugins get new data only when needed

With a schedule, a plugin gets new data only when its picture could be shown: while it takes turns, or shortly before the screen changes to it. In quiet hours, once the quiet picture is made, only alerts and the music players that may appear are checked. Pictures on the web interface may be hours old; this is normal and expected.

Every plugin gets new data once when PaperPi starts.

## When it doesn't do what you expect

- **The screen doesn't change.** Look at the **Schedule** section of Screen & system: it says what applies now. In quiet hours the screen rests, and in a window with a new plugin every hour, it changes once an hour.
- **A plugin never appears.** It has to be switched on, and ticked in the windows where you want to see it. When the schedule leaves it out, its card on the Home page usually says **Not at this time**. A plugin with nothing to show is skipped.
- **The window can't be saved.** The page says why next to the field, for example that it overlaps another window.
- **It changes at the wrong time.** Check the Pi's clock and time zone: run `timedatectl` on the Pi. `sudo raspi-config` sets the time zone, under **Localisation Options**. Then restart PaperPi, with **Restart PaperPi** on Screen & system.

## In the config file

The web interface writes the schedule to `/etc/paperpi/paperpi.toml`. You can also write it there yourself. This example has quiet hours and two windows; replace the ids with those of your own plugins.

```toml
# Quiet hours, every day: the screen shows one picture and stops changing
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

- `from` and `to`: 24-hour times in quotes.
- `plugin`: leave it out to keep the last shown plugin.
- `note`: leave it out for `"bottom"`.
- `days`: `"mon"` to `"sun"`. Leave it out for every day.
- `plugins`: the ids of the plugins that take turns, in that order, or `"all"`.
- `update_every`: the screen changes every so many seconds (at least 60), each time to the next plugin. Leave it out for normal turns.
- `show_in_quiet_hours = false` in the `[[plugin]]` block of a music player keeps it off the screen in quiet hours.

A plugin's id is on its settings page, under **Technical information**; `sudo paperpi list` on the Pi lists all of them.

After saving the file, press **Apply changes** on the web interface's **Review changes** page, or run `sudo paperpi reload`. All settings: [Settings reference](settings.md#schedule).
