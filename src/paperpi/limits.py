"""Default time and size limits, all in one place.

The numbers come from ``docs/specs/errors.md``. All durations are in
seconds and are measured with the monotonic clock (``time.monotonic``), which does not jump
when the system time is corrected.
"""

#: Longest one plugin update (fetch data and draw) may take. Can be changed per plugin.
PLUGIN_UPDATE = 60.0

#: Highest time limit a user may set for one plugin update.
PLUGIN_UPDATE_MAX = 600.0

#: Longest a web interface preview may wait for a plugin's real data (the plugin's own time
#: limit, if that is shorter). Then the preview draws the sample data instead.
PREVIEW_LIVE = 45.0

#: Longest drawing a plugin's sample data may take for a preview or a Plugin Library example
#: picture.
PREVIEW_SAMPLE = 10.0

#: How long the Plugin Library's example pictures wait after PaperPi starts before they are
#: drawn, so the first screen update goes first. Opening the Library page starts them at once.
LIBRARY_PICTURES_WAIT = 60.0

#: How long Apply changes on the Review changes page waits for PaperPi to load the config
#: file, in seconds, before the page says it is still busy.
APPLY_WAIT = 3.0

#: After a restart to a new web address or port, how long PaperPi waits for Keep these
#: settings before it goes back to the old ones by itself, in seconds.
KEEP_WEB = 5 * 60.0

#: Longest one search of a setting helper may take: one web request with its retry
#: (``docs/specs/plugins.md``).
HELPER_SEARCH = 30.0

#: Longest one request to the place search may take (``paperpi.places``), with its retry.
#: A search may need two requests (the browser's language, then English), and both must fit
#: in :data:`HELPER_SEARCH`, with time left to start the plugin process.
PLACE_REQUEST = 12.0

#: Longest the place search may take to connect.
PLACE_CONNECT = 5.0

#: Most characters the user may type into a helper's search box.
HELPER_TEXT = 100

#: Most choices a helper's search shows.
HELPER_CHOICES = 10

#: Most characters a Use button may send (one choice's ``fill``, as JSON).
HELPER_USE = 20_000

#: How long a plugin process may take to exit after it has handed over its image.
PLUGIN_EXIT = 5.0

#: Longest reading and checking the config file may take when it is loaded again (reload).
CONFIG_RELOAD = 10.0

#: Largest config file PaperPi reads. A real config is a few kilobytes.
CONFIG_FILE_BYTES = 256_000

#: Most ``[[plugin]]`` blocks PaperPi uses from one config file.
PLUGIN_BLOCKS = 100

#: Plugin updates that may run at the same time. Plugins update rarely, so 3 is enough, and
#: it keeps memory use low on a Pi 3.
PARALLEL_UPDATES = 3

#: Failed updates in a row after which a plugin is left out for a while.
FAILURES_BEFORE_LEFT_OUT = 3

#: How long a plugin that keeps failing is left out.
LEFT_OUT = 30 * 60.0

#: Default time before a dismissed alert that is still active comes back as a reminder.
ALERT_REMINDER = 60 * 60.0

#: Default longest time an alert is held; then it is dismissed in case the plugin is stuck.
ALERT_MAX_TIME = 24 * 60 * 60.0

#: Plugins that refresh "on the minute" start this many seconds after the minute changes.
ON_THE_MINUTE_DELAY = 1.0

#: Shortest time between two updates of a plugin. Faster is never wanted: a slow screen
#: takes tens of seconds to redraw, and a fast one would flicker.
SHORTEST_REFRESH = 5.0

#: Longest a ``refresh``, ``display_time``, ``alert_reminder`` or ``alert_max_time`` may be.
LONGEST_SETTING = 7 * 24 * 60 * 60.0

#: Shortest ``update_every`` of a window in the schedule. For faster changes, leave it out.
SHORTEST_UPDATE_EVERY = 60.0

#: With a schedule, a plugin that is only needed at the next screen change is updated this
#: long before it, so its picture is new then. A picture whose update is due and more than
#: twice this old is not shown where the schedule keeps pictures; a new one is waited
#: for, also this long at most.
UPDATE_BEFORE = 60.0

#: With a schedule, the scheduler looks at the clock at least this often: the clock may jump
#: (summer time, or a Pi that gets the right time only once it is online).
SCHEDULE_CHECK = 60.0

#: Time until a failed screen write is tried again while the schedule keeps the picture as it
#: is (otherwise the next update or turn tries again).
HELD_WRITE_RETRY = 120.0

#: Longest the scheduler sleeps in one go. It wakes up earlier when something happens.
LONGEST_WAIT = 60 * 60.0

#: Longest wait to connect to a web server (one attempt).
WEB_CONNECT = 10.0

#: Longest one web request may take in total, including the retry and the wait before it.
#: Well under the plugin time limit, so a plugin still has time to draw.
WEB_TOTAL = 30.0

#: Wait before the one retry of a failed web request.
WEB_RETRY_WAIT = 5.0

#: Largest answer PaperPi accepts from a web server, after unpacking. A weather forecast is
#: well under 1 MB. JSON takes several times its size in memory once read, which matters on a
#: Pi Zero 2, so plugins that download large images pass a higher ``max_bytes`` themselves.
WEB_ANSWER_BYTES = 5_000_000

#: How often the scheduler loop reports "still running" to systemd and the health file.
HEALTH_REPORT = 30.0

#: A report older than this counts as "not responding": the watchdog restarts PaperPi.
HEALTH_STALE = 2 * 60.0

#: How often the health values are also written to the log, so they can be compared over
#: weeks (the health file only holds the newest).
HEALTH_LOG = 60 * 60.0

#: Log lines kept in memory for the web interface's Full log (see :mod:`paperpi.logbook`).
LOG_LINES = 5_000

#: Size at which the log file in the state folder is replaced by a new one (the old one is
#: kept as ``paperpi.log.1``), so both together stay under about 2 MB.
LOG_FILE_BYTES = 1_000_000

#: Longest log line kept (in characters); the rest of a longer one is left out, so a
#: huge error text from a server can't fill the memory or the log file.
LOG_LINE_CHARS = 10_000

#: Log lines one plugin update or helper search may send to PaperPi; the rest are left out,
#: so a plugin that logs in a loop can't fill the log.
PLUGIN_LOG_LINES = 100

#: Longest sending one message to systemd may take.
SYSTEMD_MESSAGE = 5.0

#: Largest health file ``paperpi health`` and ``paperpi reload`` read. A report is under
#: 400 bytes, a little more after a reload that failed.
HEALTH_FILE_BYTES = 2_000

#: Most reasons a failed reload puts into the health report, and the most characters of
#: each, so the report stays small. ``paperpi reload`` finds the mistakes in the file itself.
RELOAD_ERRORS = 3
RELOAD_ERROR_CHARS = 200
#: Most bytes the reasons may take in the health report, as written (JSON writes a
#: character such as "é" as 6 bytes), so the report stays under :data:`HEALTH_FILE_BYTES`.
RELOAD_ERROR_BYTES = 1_000

#: How long ``paperpi reload`` waits for PaperPi to say it loaded the config file. PaperPi
#: does it between two screen writes, and loading may take up to :data:`CONFIG_RELOAD`.
RELOAD_WAIT = 30.0

#: Longest one screen write may take before its redraw time is measured.
SCREEN_FIRST = 2 * 60.0

#: The same for colour screens, which take much longer to redraw.
SCREEN_FIRST_COLOR = 5 * 60.0

#: Once measured, a screen write may take this many times the last redraw ...
SCREEN_REDRAW_FACTOR = 3

#: ... but never less than this ...
SCREEN_SHORTEST = 30.0

#: ... or more than this.
SCREEN_LONGEST = 5 * 60.0

#: Failed screen writes in a row after which the screen is reset (new helper process).
SCREEN_FAILURES_BEFORE_RESET = 3

#: Resets that did not help, after which screen writes pause.
SCREEN_RESETS_BEFORE_REST = 3

#: While screen writes pause, the first wait before the next try. Each failed try doubles
#: the wait, up to :data:`SCREEN_REST_LONGEST`. A config change or a restart starts again here.
SCREEN_REST = 10 * 60.0

#: The longest wait between two tries while screen writes pause.
SCREEN_REST_LONGEST = 6 * 60 * 60.0

#: When PaperPi stops: how long to wait for a running screen write before clearing the
#: screen, and the longest the clear may take. A stop must stay well under systemd's stop
#: time limit (90 s by default).
SCREEN_EXIT_WAIT = 2.0
SCREEN_EXIT_CLEAR = 30.0

#: How long a screen helper process may take to end after it was told to (or killed).
SCREEN_STOP = 5.0

#: How long closing the screen may take when PaperPi stops.
SCREEN_CLOSE = 30.0

#: PaperPi exits because of a stuck screen helper process at most this often.
SCREEN_STUCK_EXIT = 60 * 60.0

#: Default size limit of a plugin's storage folder, in megabytes (1 MB = 1,000,000 bytes,
#: as everywhere in PaperPi). A plugin may suggest its own; the ``storage_mb`` setting wins.
STORAGE_MB = 500

#: Highest ``storage_mb`` a user may set (1 TB).
STORAGE_MB_MAX = 1_000_000

#: Default age in days after which a plugin's files are removed (0 = keep them).
STORAGE_DAYS = 30

#: Highest ``storage_days`` a user may set (100 years).
STORAGE_DAYS_MAX = 36_500

#: PaperPi keeps at least this much free on the disk that holds its files, in megabytes.
#: Below it, plugins are told the disk is low, so they don't save more.
FREE_DISK_MB = 2_000

#: Once the disk is low, it counts as fine again only with this much more free, so a value
#: around the limit doesn't give a pair of log lines at every update. In megabytes.
FREE_DISK_GAP_MB = 100

#: Longest cleaning up one plugin's storage folder may take, in seconds.
STORAGE_CLEAN = 10.0

#: While the disk stays low, the warning is repeated at most this often, in seconds.
LOW_DISK_REPEAT = 10 * 60.0

#: A plugin's storage folder is cleaned after an update at most this often, in seconds, so a
#: plugin that updates every minute doesn't read a large folder every minute.
STORAGE_CLEAN_EVERY = 5 * 60.0

#: Most files PaperPi looks at in one plugin's storage folder per clean-up; keeps the
#: memory a clean-up uses small (a few tens of megabytes at most).
STORAGE_MAX_FILES = 100_000

#: Longest cleaning up all plugin folders at start may take in all, in seconds.
STORAGE_CLEAN_START = 30.0
