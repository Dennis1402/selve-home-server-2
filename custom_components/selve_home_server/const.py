"""Constants of the SELVE Home Server 2 integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "selve_home_server"
MANUFACTURER: Final = "SELVE"
MODEL: Final = "Home Server 2"

CONF_IGNORE_POSITION: Final = "ignore_position"
CONF_IMPORT_GROUPS: Final = "import_groups"
CONF_INVERT_POSITION: Final = "invert_position"
CONF_INVERT_SWITCH: Final = "invert_switch"
CONF_IVEO_SWITCHES: Final = "iveo_switches"
# Only a field of the form, it is not saved
CONF_REMOVE_PASSWORD: Final = "remove_password"

SERVICE_CLEAR_SAVED_POSITION: Final = "clear_saved_position"
ISSUE_HIDDEN_TRAVEL_TIMES: Final = "hidden_travel_times"

DEFAULT_SCAN_INTERVAL: Final = 15
MIN_SCAN_INTERVAL: Final = 5
MAX_SCAN_INTERVAL: Final = 300

# Used while something moves and shortly after a command
FAST_SCAN_INTERVAL: Final = timedelta(seconds=2)
FAST_SCAN_WINDOW: Final = 10.0
GATEWAY_INFO_INTERVAL: Final = 300.0
# An answer takes about a second. A server that needs longer than this is busy, for
# example because many motors move. Then it is asked less often.
SLOW_ANSWER: Final = 3.0
BUSY_SCAN_INTERVAL: Final = timedelta(seconds=10)
# Seconds a slow or missing answer keeps the server busy, even if the next one is fast
BUSY_HOLD: Final = 30.0
# The server can accept a command for a commeo motor, and still report the old state for
# a moment (issue 4). In states that are requested within this many seconds after the
# answer, the movement that was sent counts.
REPORT_DELAY: Final = 3.0
# Seconds before a commeo command that was rejected is sent once more
REPEAT_DELAY: Final = 2.0
# The planned stop of an iveo motor is sent earlier by the time that the server took to
# answer the start, because it needs about as long for the stop. This is the limit in
# seconds. A busy server may have started the motor long after it got the command.
MAX_STOP_LEAD: Final = 0.5
# An update that would start less than this many seconds before the planned stop of an
# iveo motor waits until the stop is sent. Otherwise, the stop would have to wait for
# the answer.
STOP_WINDOW: Final = 2.0
# If the stop does not come, the update waits this many seconds longer
STOP_MARGIN: Final = 0.5
# Before a cover is unloaded on its way to a position, it is stopped. The unloading
# waits no longer than this many seconds for it.
UNLOAD_STOP_TIMEOUT: Final = 3.0
# The same when Home Assistant ends. Then all covers are stopped at once, and the last
# one has to wait for the others.
SHUTDOWN_STOP_TIMEOUT: Final = 10.0
# Many stops in a row hold up an update no longer than this
MAX_UPDATE_DELAY: Final = 5.0
# A server that restarts is back within seconds, but one that moves many motors can
# miss a few requests in a row, and each takes 20 seconds with the pause. For this
# long, the last state stays, because Home Assistant skips commands to unavailable
# entities.
MAX_GAP: Final = 60.0
GAP_SCAN_INTERVAL: Final = timedelta(seconds=10)
# After a restart, commeo motors report their positions one after another
MAX_POSITION_GAP: Final = 300.0
# While the server does not answer, the interval doubles up to this many seconds
MAX_RETRY_INTERVAL: Final = 60

# After two failures in a row, the name of a device has to wait this many seconds. The
# pause doubles up to the maximum, because every timeout holds up commands.
DETAILS_PAUSE: Final = 300.0
MAX_DETAILS_PAUSE: Final = 3600.0

# Seconds. Anything outside is no travel time of a real motor.
MIN_TRAVEL_TIME: Final = 3
MAX_TRAVEL_TIME: Final = 300

# Commands of the API, in the exact spelling of the documentation
CMD_UP: Final = "moveUp"
CMD_DOWN: Final = "moveDown"
CMD_STOP: Final = "stop"
CMD_MOVE_TO: Final = "moveTo"
CMD_STEP_UP: Final = "stepUp"
CMD_STEP_DOWN: Final = "stepDown"
CMD_GO_POSITION_1: Final = "movetoP1"
CMD_GO_POSITION_2: Final = "movetoP2"
CMD_SAVE_POSITION_1: Final = "saveP1"
CMD_SAVE_POSITION_2: Final = "saveP2"
CMD_AUTOMATIC: Final = "auto"
CMD_MANUAL: Final = "manu"
CMD_ON: Final = "on"
CMD_OFF: Final = "off"
