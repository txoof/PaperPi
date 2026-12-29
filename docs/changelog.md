# What's New

The newest version is **2.1**. Every release also has notes on GitHub, with each change it brings: [PaperPi's releases](https://github.com/txoof/PaperPi/releases).

## New in 2.1

**Schedules.** The screen can now follow the time of day:

- **Quiet Hours:** the screen keeps one picture at night, with a line such as "Sleeping until 08:00". Alerts still appear, and so does music while it plays; you can switch that off for each music player.
- **Time windows:** choose which plugins take turns on which days and at what times, and how often the screen changes. For example, public transport on weekday mornings and a new picture once an hour for the rest of the day.
- **Set up in the web interface:** the new **Schedule** section on **Screen & system** shows your week and what applies now, and **Change schedule…** changes it.
- **Fewer downloads:** with a schedule, plugins get new data only when their picture could be shown.

A schedule is optional: if you don't set one, your plugins take turns as before. How to set one up: [Schedules](schedule.md).

**"Leave by" times for Dutch public transport.** When you set a walking time for a stop, the [nl_openbaar_vervoer](plugins/nl_openbaar_vervoer.md) plugin now says "leave by 08:14" instead of counting down the minutes. The text stays right between two screen updates.

**Copy a plugin.** **Copy** on the Home page adds a second plugin with the same settings, so you only change what differs.

**Stop PaperPi from the web interface**, on **Screen & system**. To start it again, run `sudo systemctl start paperpi` on the Pi.

## Planned

These are the next plans. They are not in PaperPi yet, have no date, and may still change.

- **A separate e-paper screen without a Pi**, which gets its pictures from PaperPi over Wi-Fi: first with a power cable, later on a battery. The schedule decides when it wakes up for a new picture ([#399](https://github.com/txoof/PaperPi/issues/399)).
- **Push buttons on the frame**, for example to show a favourite plugin for a while ([#275](https://github.com/txoof/PaperPi/issues/275)).
- **Updating PaperPi from the web interface** ([#393](https://github.com/txoof/PaperPi/issues/393)).
- **Saving your settings to a file**, and putting them back ([#328](https://github.com/txoof/PaperPi/issues/328)).

All ideas and known problems, and the place to add your own: [the issues on GitHub](https://github.com/txoof/PaperPi/issues).

## Which version do I have?

On the **Screen & system** page of the web interface, under **This Pi**, or at the bottom of every page. On the Pi, `paperpi --version` prints it.

## Getting the newest version

```bash
sudo paperpi-install update
```

PaperPi does not update by itself. More, and how to go back to an earlier version: [Update and Uninstall](update.md).

## Version numbers

A version such as `2.0.0` is a full release. A version with letters, such as `2.0.0a1` or `2.0.0b1`, is a test release (alpha or beta): `update` installs it only while there is no full release yet.
