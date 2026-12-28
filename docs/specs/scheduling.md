# Which plugin is shown, and when

The scheduler is the part of PaperPi that decides which plugin is on the screen and for how long. It is also the only part that writes to the screen: plugins never draw on the screen themselves, they only hand in pictures. Every plugin updates on its own timer, so when a turn changes, the next plugin's picture is already there and is shown at once. With a schedule, a plugin only updates when its picture could be shown (see [Updates](#updates)).

How this looks to a user is on [Understanding Plugin Schedules](../take-turns.md). This page describes the exact rules.

## Levels

Every plugin has a level. The level decides when the plugin may take the screen.

| Level       | When it is shown                                                                 | How its turn ends                                                       |
| ----------- | -------------------------------------------------------------------------------- | ----------------------------------------------------------------------- |
| `alert`     | as soon as the plugin has something; nothing interrupts it                       | the plugin has nothing any more, or someone dismisses the alert         |
| `interrupt` | as soon as the plugin has something (e.g. a song is playing), at once           | the plugin has nothing any more; the rotation goes on with the next one |
| `rotation`  | when no alert or interrupt is shown; these plugins take turns in config order   | its `display_time` is over                                              |

Several alerts, or several interrupts, take turns for their `display_time` each.

A plugin suggests its own level (`rotation` unless it says otherwise), and a `[[plugin]]` block without `level` uses that suggestion. The music plugins suggest `interrupt`.

Note: a plugin only reports whether it has something to show. It does not choose its level. A warning that should take over the screen is a separate `[[plugin]]` block with level `alert`.

## The schedule

The `[schedule]` part of the config file is optional. Without it, everything on this page applies at all times. How to write it is on [Resting the Screen and Schedules](../schedule.md).

1. **Normally,** at any time not mentioned in it, PaperPi works as it does without a schedule.
2. **In quiet time** (`[schedule.quiet]`) the screen rests.
3. **A window** (`[[schedule.window]]`) says which plugins take turns. It wins over quiet time.

Windows and quiet time may cross midnight; a window's `days` are the days it starts on. Times are the Pi's local time. Two windows that overlap are a mistake in the file.

**In a window:**

- The plugins in `plugins` take turns in that order, starting with the first one that has something to show when the window starts. `"all"` means every rotation plugin, in config order. Ids of plugins that don't take turns are left out.
- Without `update_every`, each plugin stays for its `display_time`.
- With `update_every`, the screen changes only at the start of the window and then every `update_every` seconds, each time to the next plugin. A new picture of the plugin on screen waits for the next change. With one plugin, that plugin stays up and its newest picture is written at each change.
- Alerts and interrupts appear at once, without being listed. After an interrupt, the turns go on with the next plugin.
- If no plugin in the window has anything to show, the [fallback clock](#start-the-fallback-clock-and-reloads) or `default` is shown, as without a window.

**In quiet time:**

- One picture is drawn when quiet time starts and stays up: the rotation plugin named by `plugin`, else the rotation plugin shown last. If the named plugin has no picture yet, it is drawn when it has one.
- That picture says when quiet time ends; see [The line on the quiet picture](#the-line-on-the-quiet-picture).
- Alerts come through. When an alert ends, the quiet picture is drawn again.
- Interrupt plugins with `show_in_quiet_time` on also come through, after alerts: they take turns as usual and each new picture (e.g. the next song) is written. When none has anything to show, the quiet picture is drawn again. All other interrupts wait until quiet time ends.
- Only plugins whose developer offers `show_in_quiet_time` have the setting (the music players do, with `true` as their default). It has no effect at level `rotation` or `alert`; the config check warns when it is set there, or for a plugin that doesn't offer it.
- The full clean every `clean_every` seconds is not done; it is done at the first screen write after quiet time.

**Show now** works at any time. When its extra turn ends, the quiet picture is drawn again; in a window the next plugin is shown, and with `update_every` it stays until the next change.

### The line on the quiet picture

With `note = "bottom"` (the value when it is left out) or `"top"` in `[schedule.quiet]`, the picture that stays up carries the line "Sleeping until 08:00", with the time quiet time really ends (a window may end it early), on the 24-hour clock. With `note = "off"` there is no line.

- **Room for it:** the line has a strip of its own, a sixteenth of the screen's shorter side and at least 16 pixels high. The plugin draws in the rest of the screen, so nothing is covered.
- **Which pictures:** only the quiet picture. Music, alerts and the built-in pictures (splash screen, fallback clock, `default`) don't have the line.
- **Its own update:** the picture with the line is made by one update of its own and kept apart from the plugin's picture, so the line never appears outside quiet time. The update runs 60 seconds before quiet time when `plugin` names a plugin, else when quiet time starts, with the rotation plugin shown last (else the first one with a picture). The same plugin is kept for that quiet time. Two updates of one plugin never run at the same time.
- **Until it is there:** the screen is kept as it is for at most 60 seconds, counted from the start of quiet time or of the update, whichever is later. After that, or after a failed update or one with nothing to show, the screen is chosen as without the line (after a failure, an older picture of the named plugin is not brought back), and the picture with the line replaces it when it arrives. A failed update is tried again at the plugin's `refresh`, with the usual [3 failures](#failures) rule.
- **After an alert, music, Show now or Skip to next** the same picture comes back, without a new update.
- **Refresh** makes it again and draws it in full. If that fails, the picture stays as it was.
- **A config reload** that changes the plugin, `note`, the times of quiet time, or the size or colours of the screen makes it again.
- **When its update fails,** the web interface shows the error with the plugin, and **Try again now** tries that update again.
- **When quiet time ends,** turns go on with the plugin after the one in the quiet picture. The screen doesn't wait for a new picture then, so the line goes at once. Only when no plugin has anything to show and `fallback_clock` is off does the screen stay as it is, with the line.
- **Colours:** the strip is always black with white text.

A schedule also limits which plugins update; see [Updates with a schedule](#updates-with-a-schedule).

## Updates

- **Every plugin updates at its own `refresh` rate,** on screen or not. `refresh` is at least 5 seconds. With a schedule, [only the plugins that are needed](#updates-with-a-schedule) do.
- **At most 3 updates run at the same time,** each in its own process. A music plugin's check never waits behind a slow weather download.
- **Updates on the minute:** a plugin can say that its updates line up with the clock (the clocks do). Its update then starts 1 second after the minute changes, instead of counting from the last update.
- **The screen is written only when the picture changed.** The new picture is compared with the last one on the screen, pixel by pixel.
- **Near the end of a turn:** a new picture from the plugin on screen is not written when its turn ends sooner than a screen write takes. The next plugin is about to take over anyway.

Note: when a plugin's `refresh` equals its `display_time`, the config check shows a hint (not an error): the plugin may redraw just as its turn ends. Make `refresh` a little longer, or a fraction of `display_time`.

### Updates with a schedule

With a `[schedule]`, a plugin updates only when its picture could be shown.

| When                                    | What updates                                                        |
| --------------------------------------- | ------------------------------------------------------------------- |
| normal time, or a window without `update_every` | the plugins that take turns then, each at its own `refresh`  |
| a window with `update_every`            | the next plugin, once, 60 seconds before the screen changes         |
| quiet time                              | the quiet picture, once (see [The line on the quiet picture](#the-line-on-the-quiet-picture)); with `note = "off"`, the plugin named by `plugin`, once, 60 seconds before quiet time starts |
| the 60 seconds before normal time or a window starts | the plugins needed first                               |
| always                                  | alert plugins, and interrupt plugins that may be shown at that time |

- **Once at start,** and after its settings changed, every plugin updates, also one that isn't needed. So the web interface has its picture, and errors are seen.
- **A picture that is still fresh** (its next update is due after the screen change) is not fetched again.
- **A plugin without a picture** (it failed or had nothing to show) doesn't count as the next one: the one after it is updated too. When no plugin that takes turns has a picture, all of them update at their own `refresh`. With `note = "off"`, so does the named quiet plugin while it has none.
- **The screen waits for a new picture** where the schedule keeps it until a later change: in a window with `update_every`, and, with `note = "off"`, for the first picture of quiet time (for the picture with the line, see [above](#the-line-on-the-quiet-picture)). This happens when that picture's next update is due or running and its last one is more than 2 minutes old, for example when music ends in the middle of a turn, or after **Skip to next**. It waits at most 60 seconds: then the old picture is shown, and the new one is drawn when it is ready. A quiet picture that was on the screen already comes back as it was. At all other times the old picture is shown at once and replaced when the update is done.
- **Failures of plugins that aren't needed now** don't count for the `default` plugin, because they are not tried again until they are needed.
- **Interrupt plugins that wait for the end of quiet time** are not checked in quiet time, and what they had before is forgotten. An old song does not appear when quiet time ends.
- **Show now, Refresh and Try again now** update their plugin also when the schedule doesn't need it.

## Alerts

- **Dismissed, but still reported:** a dismissed alert comes back as a reminder after `alert_reminder` seconds (1 hour unless changed) if the plugin still reports it.
- **Safety limit:** an alert held longer than `alert_max_time` (24 hours unless changed) is dismissed by itself, in case the plugin is stuck. There are no reminders after that until the plugin reports a new alert, and the web interface shows a warning.

## Controls

The web interface's home page has these buttons. Buttons on the frame will use the same controls later.

| Control           | What happens                                                                                                  |
| ----------------- | ------------------------------------------------------------------------------------------------------------- |
| **Show now**      | the plugin gets one extra turn of its full `display_time`, also over an alert or interrupt; then the order goes on as planned |
| **Skip to next**  | the turn on screen ends; an alert is dismissed; an interrupt stays away until its picture changes (e.g. the next song) |
| **Refresh**       | the plugin on screen is updated at once, and its picture is drawn in full after a clear, also when it did not change |
| **Try again now** | a failing plugin is updated at once; a paused screen is tried again at once                                   |
| **Dismiss alert** | the alert is dismissed; see [Alerts](#alerts)                                                                 |

Note: **Show now** on a plugin without a picture (paused after failures, or its first update not done yet) updates it at once. Its turn starts when the picture is ready. If that update fails, nothing changes on the screen and the error is shown with the plugin.

## Failures

- **A failed update** (a crash, the time limit, a data source that doesn't answer) is skipped, and the plugin is tried again at its next refresh. One good update sets its failure count back to 0.
- **After 3 failures in a row** the plugin is left out for 30 minutes, and the web interface shows a warning. If its first update after that fails too, it is left out for another 30 minutes.
- **A plugin with nothing to show** is skipped. That is not a failure.
- **When nothing can be shown because plugins are failing,** the [`default`](../plugins/default.md) plugin shows how many are not working.
- **A failed screen write** is tried again at the next update of the plugin on screen; for a picture that quiet time or `update_every` keeps on the screen, after 2 minutes at the latest.

## Start, the fallback clock and reloads

- **Start:** the screen is not touched until the first picture is ready. The [splash screen](../plugins/splash_screen.md) is updated first and shown for `splash_time` seconds (60 unless changed; `0`: not at all) while the other plugins update. Alerts and interrupts wait until it ends.
- **No plugin ready to show** (for example the first start after installing): the splash screen stays on the screen until a plugin is configured, with a new picture every hour. If it fails, `default` says that no plugin is ready to show.
- **Fallback clock:** when no plugin has anything to show and none is failing (for example only a music plugin, and no music), a small clock is shown: the [Clock](../plugins/basic_clock.md) plugin's `small` layout. An empty screen can't be told apart from a broken one; a clock that changes every minute shows that PaperPi works. It waits until every plugin has reported once, so it doesn't flash up at start. `fallback_clock = false` in `[display]` switches it off; the config check then shows a hint.
- **Config reload:** plugins whose settings did not change keep their place and their picture. A changed plugin keeps its old picture on the screen until its new one is ready. Plugins take turns in the order of the new file. When the plugin on screen is removed, the rotation goes on with the one after it. A reload does not show the splash screen again.
- **Stop:** updates that have not started are dropped, and running ones are stopped at once, so stopping never waits for a hanging plugin.

## Numbers

| What                                  | Value                                     | Setting                      |
| ------------------------------------- | ----------------------------------------- | ---------------------------- |
| time on screen per turn               | 120 seconds                               | `display_time`               |
| time between updates                  | the plugin's suggestion; at least 5 seconds | `refresh`                  |
| longest time for one update           | 60 seconds (at most 600)                  | `time_limit`                 |
| updates at the same time              | 3                                         | none                         |
| update on the minute                  | 1 second after the minute changes         | none (the plugin says so)    |
| failures before a plugin is left out  | 3 in a row                                | none                         |
| time a failing plugin is left out     | 30 minutes                                | none                         |
| reminder of a dismissed alert         | 1 hour                                    | `alert_reminder`             |
| longest alert                         | 24 hours                                  | `alert_max_time`             |
| splash screen at start                | 60 seconds                                | `splash_time` in `[display]` |
| time between screen changes in a window | normal turns; at least 60 seconds       | `update_every`               |
| update before a screen change that needs it | 60 seconds                          | none                         |
| longest wait for a new picture where the schedule keeps it | 60 seconds           | none                         |
| the clock is checked for the schedule | at least every 60 seconds                 | none                         |
| longest value of any time setting     | 7 days                                    | none                         |

## Not built yet

- **Several plugins on the screen at once:** the scheduler picks plugins for one region, the whole screen. Later, each region of the screen will get its own scheduler with the same rules.
- **Buttons on the frame** that send the same controls as the web interface.

## Why it works this way

- **Levels instead of numbers:** PaperPi v1 used priority numbers that only made sense compared with other plugins' numbers. Three named levels cover every real use found in v1.
- **One part decides:** if two parts of PaperPi could change the screen at the same moment, the result would depend on which one was first. The scheduler makes every decision in one step, in one place, so two plugins can never both win.
- **Without a schedule, every plugin updates all the time:** a turn change then never waits for a download.
- **With a schedule, only the plugins that are needed:** when the screen changes once an hour, or not at all, most updates would never be seen, and each one costs time, power and requests to the data source. Updating 60 seconds before the change still has the picture ready in time.
- **The full story** of these choices, with the options that were not chosen, is in the old design note [`plugin-scheduling.md`](https://github.com/txoof/PaperPi/blob/main/docs/history/decisions/plugin-scheduling.md).

## In the code

- `src/paperpi/scheduler.py`: the scheduler. One loop makes every decision, in one thread; finished updates, screen writes, reloads and the controls reach it as messages in one queue.
- `src/paperpi/schedule.py`: the `[schedule]` settings, and which window or quiet time applies at a moment.
- `src/paperpi/quiet_note.py`: the line on the quiet picture and the height of its strip.
- `src/paperpi/limits.py`: the numbers above that have no setting.
- `src/paperpi/plugin.py`: the scheduling settings of a `[[plugin]]` block.
- `tests/test_schedule.py`: the tests of the schedule.
- `tests/test_quiet_note.py`: the tests of the line on each kind of screen.
- `tests/test_scheduler.py`: the tests, which use a pretend clock so hours of switching are checked in seconds. The [`debugging`](../plugins/debugging.md) plugin can crash, hang and switch states on purpose.
