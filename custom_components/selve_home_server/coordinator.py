"""Data update coordinator of the SELVE Home Server 2 integration."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Coroutine, Iterable, Iterator, Mapping
import contextlib
from dataclasses import dataclass, field, replace
from datetime import timedelta
from itertools import count
import logging
from time import monotonic
from typing import Any, Protocol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_SCAN_INTERVAL
from homeassistant.core import CALLBACK_TYPE, CoreState, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import device_registry as dr, update_coordinator
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util.file import WriteError

from .api import (
    NOT_REPEATABLE,
    SelveAuthError,
    SelveClient,
    SelveConnectionError,
    SelveError,
    SelveRejectedError,
    SelveResponseError,
    SelveSupersededError,
    SelveTimeoutError,
)
from .const import (
    BUSY_HOLD,
    BUSY_SCAN_INTERVAL,
    CMD_AUTOMATIC,
    CMD_DOWN,
    CMD_GO_POSITION_1,
    CMD_GO_POSITION_2,
    CMD_MANUAL,
    CMD_MOVE_TO,
    CMD_OFF,
    CMD_ON,
    CMD_SAVE_POSITION_1,
    CMD_SAVE_POSITION_2,
    CMD_STEP_DOWN,
    CMD_STEP_UP,
    CMD_STOP,
    CMD_UP,
    CONF_IGNORE_POSITION,
    CONF_IMPORT_GROUPS,
    CONF_INVERT_POSITION,
    CONF_INVERT_SWITCH,
    CONF_IVEO_SWITCHES,
    DEFAULT_SCAN_INTERVAL,
    DETAILS_PAUSE,
    DOMAIN,
    FAST_SCAN_INTERVAL,
    FAST_SCAN_WINDOW,
    GAP_SCAN_INTERVAL,
    GATEWAY_INFO_INTERVAL,
    MAX_DETAILS_PAUSE,
    MAX_GAP,
    MAX_POSITION_GAP,
    MAX_RETRY_INTERVAL,
    MAX_UPDATE_DELAY,
    REPEAT_DELAY,
    REPORT_DELAY,
    SLOW_ANSWER,
    STOP_MARGIN,
    STOP_WINDOW,
)
from .models import (
    SUBSTITUTE_NAME,
    DeviceDetails,
    DeviceKind,
    GatewayInfo,
    RunState,
    SelveDevice,
    SelveSystem,
    describe_motor,
    device_key,
    needs_details,
    parse_states,
)
from .travel import TravelEstimator, TravelTimes, clean_storage

# It does not exist before Home Assistant 2026.12
UpdateFailedUnreachable: type[UpdateFailed] = getattr(
    update_coordinator, "UpdateFailedUnreachable", UpdateFailed
)

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1

# After one of these, it does not matter what the device was told before
REPLACING = frozenset(
    {
        CMD_UP,
        CMD_DOWN,
        CMD_STOP,
        CMD_MOVE_TO,
        CMD_GO_POSITION_1,
        CMD_GO_POSITION_2,
        CMD_ON,
        CMD_OFF,
    }
)
# These are dropped if a replacing command follows while they wait. The others, such as
# the automatic mode, have nothing to do with the movement.
REPLACEABLE = REPLACING | NOT_REPEATABLE

# A commeo motor gets one of these again if there was no answer. A tester of firmware
# 1.14.1 saw that the motor does not start later in that case (issue 4). If it got the
# command after all, the second one changes nothing. The reported state is no help here,
# because it can be wrong after such a timeout.
REPEATED_AFTER_TIMEOUT = REPLACING - {CMD_ON, CMD_OFF}

# Each of these has its own translated messages, because Home Assistant cannot translate
# a word inside of a message
COMMAND_LABELS = {
    CMD_UP: "up",
    CMD_DOWN: "down",
    CMD_STOP: "stop",
    CMD_MOVE_TO: "move_to",
    CMD_STEP_UP: "step_up",
    CMD_STEP_DOWN: "step_down",
    CMD_GO_POSITION_1: "go_position",
    CMD_GO_POSITION_2: "go_position",
    CMD_SAVE_POSITION_1: "save_position",
    CMD_SAVE_POSITION_2: "save_position",
    CMD_AUTOMATIC: "automatic",
    CMD_MANUAL: "manual",
    CMD_ON: "on",
    CMD_OFF: "off",
}
POSITION_NUMBERS = {
    CMD_GO_POSITION_1: "1",
    CMD_GO_POSITION_2: "2",
    CMD_SAVE_POSITION_1: "1",
    CMD_SAVE_POSITION_2: "2",
}

type SelveConfigEntry = ConfigEntry[SelveCoordinator]


@dataclass(frozen=True, slots=True)
class SelveData:
    """Everything the Home Server reported."""

    info: GatewayInfo
    devices: dict[str, SelveDevice]


@dataclass(slots=True)
class AddedDevice:
    """What a platform has already added for a device."""

    values: frozenset[str] = frozenset()
    """Names of the sensor values that were known by then."""
    unique_ids: set[str | None] = field(default_factory=set)


@dataclass(frozen=True, slots=True)
class Expectation:
    """What a command has changed, as long as an update may not know it yet."""

    number: int
    key: str
    values: Mapping[str, Any]
    reported: SelveDevice | None
    """What the server had reported by then."""
    late_until: float
    """Until this moment, the server may still report the same as before."""


class Motor(Protocol):
    """What the coordinator and other entities need from a cover."""

    @property
    def is_learning(self) -> bool:
        """Return True during a learning run."""

    @property
    def is_moving(self) -> bool:
        """Return True while the cover moves, as far as this is known."""

    @property
    def current_cover_position(self) -> int | None:
        """Return the position, or None if it is unknown."""

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Move to a position."""

    def async_group_moved(self, run_state: RunState) -> None:
        """Track a movement that a group has started or stopped."""

    def async_group_moved_to(self, position: int) -> None:
        """Track a movement of a group to a position, as SELVE counts it."""

    def async_cancel_plans(self) -> None:
        """Give up a planned stop and a learning run, because of a new command."""

    async def async_start_learning(self) -> None:
        """Start a full run to measure its time."""

    async def async_finish_learning(self) -> None:
        """Save the time, because the motor has reached its end."""


class TravelStore(Store[dict[str, Any]]):
    """The storage for travel times and positions, which knows if a write failed.

    Home Assistant only logs most of these errors. But the user has to learn that a
    value was not saved.
    """

    failure: HomeAssistantError | None = None

    async def _async_write_data(self, *args: Any, **kwargs: Any) -> None:
        self.failure = None
        try:
            await super()._async_write_data(*args, **kwargs)
        except HomeAssistantError as err:
            self.failure = err
            raise
        except OSError as err:
            # For example, if the folder is missing. Home Assistant would not catch it,
            # and it would stop a reload halfway.
            self.failure = WriteError(str(err))
            raise self.failure from err

    @callback
    def async_cancel_save(self) -> None:
        """Give up a delayed save, whose timer and listener would stay otherwise.

        Home Assistant only does this when it writes or deletes the file.
        """
        self._async_cleanup_delay_listener()
        self._async_cleanup_final_write_listener()
        self._data = None

    async def async_remove(self) -> None:
        """Delete the file, and let nothing bring it back."""
        self.async_cancel_save()
        # A write that has already begun goes on, so it has to end first
        async with self._write_lock:
            pass
        await super().async_remove()


def travel_store(hass: HomeAssistant, entry_id: str) -> TravelStore:
    """Return the storage for travel times and estimated positions."""
    return TravelStore(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}")


def _is_same_server(expected: str, info: GatewayInfo) -> bool:
    """Return False only if the server identifies itself as another one.

    An entry is known by the MAC address, or by the sid if the server had none.
    An answer without that value, for example shortly after a start, proves nothing.
    """
    if ":" in expected:
        return info.mac in (None, expected)
    sid = str(info.raw.get("sid") or "").strip()
    return sid in ("", expected)


def _command_error(kind: str, command: str, **placeholders: str) -> HomeAssistantError:
    """Return an error that names a command in the language of the user."""
    if (number := POSITION_NUMBERS.get(command)) is not None:
        placeholders["number"] = number
    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key=f"{kind}_{COMMAND_LABELS[command]}",
        translation_placeholders=placeholders,
    )


def _with_expected(device: SelveDevice, expected: Mapping[str, Any]) -> SelveDevice:
    """Return a device as it should be after a command.

    A function gets the device, for a value that depends on the current state.
    """
    return replace(
        device,
        **{
            name: value(device) if callable(value) else value
            for name, value in expected.items()
        },
    )


def _is_reported_late(expectation: Expectation, device: SelveDevice | None) -> bool:
    """Return True if a commeo motor reports exactly the same as before a movement.

    Not if it is already at that end, because then it does not move at all.
    """
    old = expectation.reported
    if (
        old is None
        or device is None
        or not device.has_feedback
        or "run_state" not in expectation.values
        or (device.run_state, device.position) != (old.run_state, old.position)
    ):
        return False
    run_state = _with_expected(device, expectation.values).run_state
    return (run_state, device.position) not in (
        (RunState.MOVING_UP, 0),
        (RunState.MOVING_DOWN, 100),
    )


class SelveCoordinator(DataUpdateCoordinator[SelveData]):
    """Fetch all devices with one request and send commands."""

    config_entry: SelveConfigEntry
    hub_id: str

    def __init__(
        self, hass: HomeAssistant, entry: SelveConfigEntry, client: SelveClient
    ) -> None:
        """Set up the coordinator."""
        self._scan_interval = timedelta(
            seconds=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=self._scan_interval,
            always_update=False,
            request_refresh_debouncer=Debouncer(
                hass, _LOGGER, cooldown=1.0, immediate=False
            ),
        )
        self.client = client
        self.raw_states: list[Any] = []
        self._details: dict[str, DeviceDetails] = {}
        # The addresses of devices whose details come from the last start
        self._remembered: dict[str, str] = {}
        self._group_names: dict[str, str] = {}
        self._attempts: dict[str, int] = {}
        self._next_attempts: dict[str, float] = {}
        self._failures = 0
        self._gap_started: float | None = None
        # Why the last update failed, also if the last state stays
        self._last_error: SelveError | None = None
        self._position_gaps: dict[str, float] = {}
        self._fast_until = 0.0
        self._busy_until = 0.0
        # Commands, moments of sending and planned stops share the numbers, so a higher
        # one is always newer
        self._numbers = count(1)
        self._latest_commands: dict[str, int] = {}
        # Without those that have nothing to do with the movement
        self._latest_movements: dict[str, int] = {}
        # With the command and its value
        self._latest_replacing: dict[str, tuple[int, str, int | None]] = {}
        self._latest_sent: dict[str, int] = {}
        # The same, but with those that were cancelled on their way. They replace no
        # planned stop, but may have moved the motor all the same.
        self._latest_attempts: dict[str, int] = {}
        # The last movement of a motor that was sent and needs a stop, as long as no
        # stop is planned for it
        self._timed_moves: dict[str, int] = {}
        # How many movements of a motor still wait or are on their way
        self._open_movements: Counter[str] = Counter()
        self._expectations: list[Expectation] = []
        # The devices of the last update, without what was expected
        self._reported: dict[str, SelveDevice] = {}
        # The number and the time at which the last states were requested
        self._states_requested = 0
        self._states_requested_at = 0.0
        # The ID and the time of each planned stop
        self._planned_stops: dict[str, tuple[int, float]] = {}
        self._stop_is_over = asyncio.Event()
        self._info: GatewayInfo | None = None
        self._info_expires = 0.0
        self._store = travel_store(hass, entry.entry_id)
        # One write at a time, so that none of them misses what another one saves
        self._store_lock = asyncio.Lock()
        # Always replaced and never changed, because another thread may write it
        self._travel: dict[str, dict[str, float | None]] = {}
        # Counts the changes, to notice one that arrives during a write
        self._travel_revision = 0
        self._saved_revision = 0
        # After unloading, the file belongs to the next coordinator, or is deleted
        self._is_storage_closed = False
        self._closing: asyncio.Task[None] | None = None
        self._estimators: dict[str, TravelEstimator] = {}
        self.motors: dict[str, Motor] = {}
        self._motors_notice: asyncio.Handle | None = None
        self._group_updates: dict[str, CALLBACK_TYPE] = {}
        # What each platform has added, by the key of the device
        self.added_devices: list[dict[str, AddedDevice]] = []
        # The last known state of iveo switches, which report nothing themselves: what
        # they were told last, or what the server has reported since then
        self.assumed_switches: dict[str, bool] = {}
        self.reported_switches: dict[str, bool] = {}
        self._switched_at: dict[str, float] = {}

    async def _async_setup(self) -> None:
        """Load what is needed once, before the first update."""
        stored: Any = await self._store.async_load() or {}
        self._travel = clean_storage(stored)
        if self._travel != stored:
            # Not the entries, because their keys contain radio addresses
            _LOGGER.warning(
                "Some saved travel times or positions are invalid and were ignored"
            )

    async def _async_update_data(self) -> SelveData:
        """Fetch the state of all devices."""
        # All queries of an update together wait no longer than this
        give_up = monotonic() + MAX_UPDATE_DELAY
        self._last_error = None
        try:
            await self._async_let_stops_pass(give_up)
            info = await self._async_get_info()
            await self._async_let_stops_pass(give_up)
            old_states = self.raw_states
            self.raw_states = await self._async_get_states()
        except SelveAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except SelveConnectionError as err:
            # Another server may have the address by the time this one answers again
            self._info_expires = 0.0
            if self._is_short_gap(err):
                return self.data
            self._slow_down()
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err)},
            ) from err
        except SelveError as err:
            self._info_expires = 0.0
            if self._is_short_gap(err):
                return self.data
            self._slow_down()
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(err)},
            ) from err

        self._failures = 0
        self._gap_started = None
        self._prune()
        await self._async_load_details(give_up)
        parsed = self._parse()
        self._log_jumps(old_states, parsed)
        devices = self._keep_positions(self._apply_expectations(parsed))
        self._async_sync_group_names(devices)
        self._follow_switches(devices)
        moving = any(device.run_state for device in devices.values())
        fast = BUSY_SCAN_INTERVAL if self.is_busy else FAST_SCAN_INTERVAL
        self.update_interval = (
            min(fast, self._scan_interval)
            if moving or monotonic() < self._fast_until
            else self._scan_interval
        )
        return SelveData(info, devices)

    async def _async_let_stops_pass(self, give_up: float) -> None:
        """Wait while the planned stop of an iveo motor is about to be sent."""
        while (now := monotonic()) < give_up:
            # Before the check, so that a stop that ends after it is noticed
            self._stop_is_over.clear()
            # A stop that is overdue does not hold up the update forever
            ends = [
                due + STOP_MARGIN
                for _, due in self._planned_stops.values()
                if due - STOP_WINDOW < now < due + STOP_MARGIN
            ]
            if not ends:
                return
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(min(*ends, give_up) - now):
                    await self._stop_is_over.wait()

    @callback
    def async_plan_stop(
        self, key: str, delay: float, plan_id: int | None = None
    ) -> int:
        """Note that a motor has to be stopped after this many seconds.

        Return the ID of the plan. A stop that is restored keeps its ID, because it
        still belongs to the same movement.
        """
        if plan_id is None:
            plan_id = next(self._numbers)
        self._planned_stops[key] = (plan_id, monotonic() + delay)
        self._timed_moves.pop(key, None)
        return plan_id

    @callback
    def async_forget_stop(self, key: str, plan_id: int) -> None:
        """Let updates go on, because a planned stop is on its way or cancelled.

        A newer plan for the same motor stays.
        """
        planned = self._planned_stops.get(key)
        if planned is not None and planned[0] == plan_id:
            del self._planned_stops[key]
            self._stop_is_over.set()

    @property
    def is_busy(self) -> bool:
        """Return True for a while after an answer that took long."""
        return monotonic() < self._busy_until

    def _note_answer(self, seconds: float) -> None:
        """Keep the server busy for a while after a slow answer.

        A fast answer in between does not end that, because a busy server can still
        answer one request quickly.
        """
        if seconds > SLOW_ANSWER:
            self._note_busy()

    def _note_busy(self) -> None:
        """Ask less often for a while, because the server is busy or did not answer."""
        self._busy_until = max(self._busy_until, monotonic() + BUSY_HOLD)

    @property
    def consecutive_failures(self) -> int:
        """Return how often in a row an update has failed, without short gaps."""
        return self._failures

    @property
    def failed_details(self) -> int:
        """Return how many devices still have no details after a failed attempt."""
        return len(self._attempts)

    async def _async_get_states(self) -> list[Any]:
        """Return the state of all devices, and note if the server is busy."""
        sent: float | None = None

        def on_send() -> None:
            """Start to count only now, because commands go first."""
            nonlocal sent
            sent = self._states_requested_at = monotonic()
            self._states_requested = next(self._numbers)

        try:
            states = await self.client.async_get_states(on_send)
        finally:
            if sent is not None:
                self._note_answer(monotonic() - sent)
        if not states and self.data is not None and self.data.devices:
            # More likely that it has just started than that nothing is left
            raise SelveResponseError("the device list is empty")
        return states

    def _is_short_gap(self, err: SelveError) -> bool:
        """Return True as long as the last state may stay although an update failed."""
        now = monotonic()
        self._last_error = err
        if self._gap_started is None:
            self._gap_started = now
        if (
            not self.data
            or not self.last_update_success
            or now - self._gap_started >= MAX_GAP
        ):
            return False
        _LOGGER.debug("The last state stays, because an update failed: %s", err)
        self.update_interval = min(GAP_SCAN_INTERVAL, self._scan_interval)
        return True

    def _apply_expectations(
        self, devices: dict[str, SelveDevice]
    ) -> dict[str, SelveDevice]:
        """Add what was sent after the states were requested.

        An update goes on after that, for example with the names of new devices. In
        the meantime, a command can get its turn. Then the states are older than it.

        The server can also be late itself. Without this, a cover would seem to stand
        still again for a moment, right after it has started.
        """
        self._expectations = [
            expectation
            for expectation in self._expectations
            if expectation.number > self._states_requested
            or (
                self._states_requested_at < expectation.late_until
                and _is_reported_late(expectation, devices.get(expectation.key))
            )
        ]
        self._reported = devices
        changed = dict(devices)
        for expectation in self._expectations:
            if (device := changed.get(expectation.key)) is not None:
                changed[expectation.key] = _with_expected(device, expectation.values)
        return changed

    def _log_jumps(
        self, old_states: list[Any], devices: dict[str, SelveDevice]
    ) -> None:
        """Show what the server sent if a position changes without a movement.

        Firmware 1.14.1 sometimes reports closed covers as open for a while (issue 4).
        A hand-held transmitter can cause the same between two updates.
        """
        if not _LOGGER.isEnabledFor(logging.DEBUG):
            return
        for key, device in devices.items():
            old = self._reported.get(key)
            if (
                old is None
                or None in (old.position, device.position)
                or old.position == device.position
                or old.run_state
                or device.run_state
            ):
                continue
            _LOGGER.debug(
                "The position of device '%s' (groups %s) changed without a reported "
                "movement, from %s to %s",
                device.sid,
                " ".join(sorted(device.group_sids)) or "-",
                describe_motor(old_states, key),
                describe_motor(self.raw_states, key),
            )

    def _prune(self) -> None:
        """Forget what was only noted for devices that the server no longer has.

        Travel times and positions stay, because a device can come back. So do notes
        that a command or a planned stop still needs. An empty list more likely means
        that the server has just started.
        """
        current = {
            device_key(raw) for raw in self.raw_states if isinstance(raw, Mapping)
        } - {None}
        if not current:
            return
        notes: list[dict[str, Any]] = [
            self._details,
            self._attempts,
            self._next_attempts,
            self._group_names,
            self._position_gaps,
            self._latest_commands,
            self._latest_movements,
            self._latest_replacing,
            self._latest_sent,
            self._latest_attempts,
            self._timed_moves,
            self.assumed_switches,
            self.reported_switches,
            self._switched_at,
        ]
        known = {key for note in (*notes, self._estimators) for key in note}
        for key in known - current:
            if self.has_open_movement(key) or key in self._planned_stops:
                continue
            for note in notes:
                note.pop(key, None)
            # A cover keeps its estimator as long as it exists. Afterwards, the saved
            # position is enough for a new one.
            if key not in self.motors:
                self._estimators.pop(key, None)

    def _keep_positions(
        self, devices: dict[str, SelveDevice]
    ) -> dict[str, SelveDevice]:
        """Keep the positions that the server does not know for a while.

        Once a motor moves, its old position is worthless.
        """
        before = self.data.devices if self.data else {}
        now = monotonic()
        kept = {}
        for key, device in devices.items():
            old = before.get(key)
            if device.position is not None or old is None or old.position is None:
                self._position_gaps.pop(key, None)
                continue
            started = self._position_gaps.setdefault(key, now)
            if (
                not device.run_state
                and not old.run_state
                and now - started < MAX_POSITION_GAP
            ):
                kept[key] = replace(device, position=old.position)
        return {**devices, **kept}

    def _follow_switches(self, devices: dict[str, SelveDevice]) -> None:
        """Take over what the server reports for iveo switches, if it is news.

        The server may not notice every command. So a state that it has reported all
        along does not replace a newer command.
        """
        now = monotonic()
        is_changed = False
        for key, device in devices.items():
            if device.kind is not DeviceKind.SWITCH or device.reported_closed is None:
                continue
            is_on = not device.reported_closed
            if is_on != self.assumed_switches.get(key):
                if self.reported_switches.get(key) == is_on:
                    continue
                switched_at = self._switched_at.get(key)
                if switched_at is not None and now - switched_at < REPORT_DELAY:
                    # More likely from before the command. If not, it counts later.
                    continue
                self.assumed_switches[key] = is_on
                is_changed = True
            self.reported_switches[key] = is_on
        if is_changed:
            # An update with the same data as the one before tells nobody
            self.async_update_listeners()

    @callback
    def async_note_switched(self, keys: Iterable[str], is_on: bool) -> None:
        """Note what iveo switches were told."""
        now = monotonic()
        for key in keys:
            self.assumed_switches[key] = is_on
            self._switched_at[key] = now
        self.async_update_listeners()

    @callback
    def async_restore_switch(
        self, key: str, is_on: bool, reported_on: bool | None
    ) -> None:
        """Restore the last state of an iveo switch from the previous run.

        If the server reports something else than in the previous run, that is newer.
        """
        if key in self._switched_at:
            return
        if key in self.assumed_switches and (
            self.reported_switches.get(key) != reported_on
        ):
            return
        self.assumed_switches[key] = is_on
        # A group that was added earlier shows it as well
        self.async_update_listeners()

    def _slow_down(self) -> None:
        """Ask less often with every failure, so a restarting server gets a rest."""
        seconds = self._scan_interval.total_seconds()
        delay = min(seconds * 2 ** min(self._failures, 4), MAX_RETRY_INTERVAL)
        self._failures += 1
        self.update_interval = timedelta(seconds=max(seconds, delay))

    async def _async_get_info(self) -> GatewayInfo:
        """Return the data of the gateway, which is fetched less often."""
        if self._info is None or monotonic() >= self._info_expires:
            try:
                info = await self.client.async_get_info()
            except SelveResponseError:
                # Only the first answer is essential, because it identifies the server
                if self._info is None:
                    raise
            else:
                self._check_identity(info)
                if self._info is not None:
                    self._async_update_hub(info)
                self._info = info
            self._info_expires = monotonic() + GATEWAY_INFO_INTERVAL
        return self._info

    @callback
    def _async_update_hub(self, info: GatewayInfo) -> None:
        """Show a new name or firmware of the server without a reload."""
        if self._shutdown_requested:
            return
        registry = dr.async_get(self.hass)
        # Without a name, there is only a substitute
        if info.raw.get("name"):
            registry.async_update_device(self.hub_id, name=info.name)
        if info.firmware:
            registry.async_update_device(self.hub_id, sw_version=info.firmware)

    def _check_identity(self, info: GatewayInfo) -> None:
        """Refuse another server, which may have got the address of this one."""
        expected = self.config_entry.unique_id
        if expected and not _is_same_server(expected, info):
            self._slow_down()
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="wrong_device",
            )

    def _parse(self) -> dict[str, SelveDevice]:
        options = self.config_entry.options
        devices = parse_states(
            self.raw_states,
            self._details,
            frozenset(options.get(CONF_IVEO_SWITCHES, [])),
        )
        if not options.get(CONF_IMPORT_GROUPS, True):
            devices = {k: d for k, d in devices.items() if not d.is_group}
        if options.get(CONF_IGNORE_POSITION, False):
            devices = {k: replace(d, position=None) for k, d in devices.items()}
        if options.get(CONF_INVERT_SWITCH, False):
            devices = {
                k: replace(d, is_on=not d.is_on) if d.is_on is not None else d
                for k, d in devices.items()
            }
        return devices

    async def _async_load_details(self, give_up: float) -> None:
        """Fetch the names of commeo devices that were not seen before.

        If the server does not answer, the rest has to wait for the next update.
        Otherwise a slow server would hold up the start for minutes. A device that
        still has no name is asked again later, with growing pauses.

        Each question takes about a second. So at the start, a device that is already
        known does not wait for it, see ``async_check_remembered``.
        """
        for raw in self.raw_states:
            if self._shutdown_requested:
                # The entry was unloaded in the meantime
                return
            if not isinstance(raw, Mapping) or raw.get("type") != SelveSystem.COMMEO:
                continue
            if (key := device_key(raw)) is None or key in self._details:
                continue
            if monotonic() < self._next_attempts.get(key, 0.0):
                continue
            if (known := self._remember_details(key, raw)) is not None:
                self._details[key] = known
                self._remembered[key] = str(raw["adr"])
                continue
            await self._async_let_stops_pass(give_up)
            try:
                details = await self.client.async_get_details(str(raw["adr"]))
            except SelveError as err:
                # The device works without a name, so this is no reason to fail
                # Not the key, because it contains the radio address
                _LOGGER.debug(
                    "No configuration available for device %r: %s", raw.get("sid"), err
                )
                self._delay_details(key)
                if isinstance(err, SelveConnectionError):
                    return
                continue
            self._details[key] = details
            self._attempts.pop(key, None)
            self._next_attempts.pop(key, None)
            # After the first update, the device may already exist without its name
            if self.data is not None:
                self._async_update_device(key, details.name, details.firmware)

    def _remember_details(
        self, key: str, raw: Mapping[str, Any]
    ) -> DeviceDetails | None:
        """Return what Home Assistant knows of a device since the last start."""
        # After the first update, a question no longer holds up the start
        if self.data or needs_details(raw):
            return None
        device = self._registered_device(key)
        if device is None or not device.name or device.name.startswith(SUBSTITUTE_NAME):
            return None
        return DeviceDetails(name=device.name, firmware=device.sw_version)

    async def async_check_remembered(self) -> None:
        """Ask for the details that were remembered, because they may have changed.

        This runs in the background until the entry is unloaded. Commands go first.
        """
        while self._remembered and not self._shutdown_requested:
            key, address = next(iter(self._remembered.items()))
            await self._async_let_stops_pass(monotonic() + MAX_UPDATE_DELAY)
            details = None
            try:
                details = await self.client.async_get_details(address)
            except SelveConnectionError:
                await asyncio.sleep(DETAILS_PAUSE)
                continue
            except SelveError as err:
                # Not the address. What is known stays.
                _LOGGER.debug("The details of a known device are missing: %s", err)
            del self._remembered[key]
            # Not if the device was removed in the meantime
            if details is not None and (known := self._details.get(key)) is not None:
                self._details[key] = replace(
                    details,
                    name=details.name or known.name,
                    firmware=details.firmware or known.firmware,
                )
                self._async_update_device(key, details.name, details.firmware)

    def _delay_details(self, key: str) -> None:
        """Ask again with the next update, and after more failures less often."""
        failures = self._attempts[key] = self._attempts.get(key, 0) + 1
        if failures > 1:
            pause = DETAILS_PAUSE * 2 ** min(failures - 2, 10)
            self._next_attempts[key] = monotonic() + min(pause, MAX_DETAILS_PAUSE)

    @callback
    def _async_sync_group_names(self, devices: dict[str, SelveDevice]) -> None:
        """Take over the names of groups that were renamed on the server."""
        for key, device in devices.items():
            if not device.is_group or not device.name:
                continue
            # Before the first update, the devices get their names when they are added
            if self.data is not None and self._group_names.get(key) != device.name:
                self._async_update_device(key, device.name)
            self._group_names[key] = device.name

    @callback
    def _async_update_device(
        self, key: str, name: str | None, firmware: str | None = None
    ) -> None:
        """Set what arrived or changed after the device was created.

        An update can end after its entry was unloaded. By then, the device belongs to
        the next coordinator, which may have newer values.
        """
        if self._shutdown_requested:
            return
        if (device := self._registered_device(key)) is not None:
            dr.async_get(self.hass).async_update_device(
                device.id,
                name=name or device.name,
                sw_version=firmware or device.sw_version,
            )

    def _registered_device(self, key: str) -> dr.DeviceEntry | None:
        """Return the entry of a device in the registry of Home Assistant."""
        return dr.async_get(self.hass).async_get_device_by_identifier(
            (DOMAIN, f"{self.config_entry.unique_id}_{key}"),
            self.config_entry.entry_id,
        )

    @callback
    def async_set_iveo_type(self, key: str, kind: DeviceKind) -> None:
        """Save whether an iveo device is a motor or a switch, and reload."""
        entry = self.config_entry
        switches = set(entry.options.get(CONF_IVEO_SWITCHES, []))
        if kind is DeviceKind.SWITCH:
            switches.add(key)
        else:
            switches.discard(key)
        self.hass.config_entries.async_update_entry(
            entry, options={**entry.options, CONF_IVEO_SWITCHES: sorted(switches)}
        )
        self.hass.config_entries.async_schedule_reload(entry.entry_id)

    def members_of(self, group: SelveDevice) -> list[SelveDevice]:
        """Return the known members of a group."""
        return [
            device
            for device in self.data.devices.values()
            if not device.is_group
            and device.system is group.system
            and device.kind is group.kind
            and group.sid in device.group_sids
        ]

    @callback
    def async_register_group(self, key: str, update: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Call a function when a member of a group moves, until it is removed."""
        self._group_updates[key] = update

        @callback
        def remove() -> None:
            self._group_updates.pop(key, None)

        return remove

    @callback
    def async_update_groups_of(self, member: SelveDevice) -> None:
        """Let the groups of a cover show its calculated movement.

        The server does not report it, so there is no update that would do this.
        """
        for key, update in self._group_updates.items():
            group = self.data.devices.get(key)
            if group is not None and member in self.members_of(group):
                update()

    @callback
    def async_forget_device(self, key: str) -> None:
        """Forget a device that was deleted, so that it can be added again."""
        for added in self.added_devices:
            added.pop(key, None)
        # It may come back with another name
        self._details.pop(key, None)
        self._attempts.pop(key, None)
        self._next_attempts.pop(key, None)
        self._group_names.pop(key, None)

    async def async_fetch_now(self) -> None:
        """Fetch the state, and raise an error if the last one had to stay.

        If the caller is cancelled, for example a script that starts again, the update
        goes on. A cancelled one would count as failed, and make all entities
        unavailable until the next one.
        """
        await asyncio.shield(
            self.hass.async_create_task(self.async_refresh(), f"{DOMAIN} fetch now")
        )
        if (err := self._last_error) is not None:
            is_offline = isinstance(err, SelveConnectionError)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="cannot_connect" if is_offline else "update_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        if not self.last_update_success:
            if self.last_exception is None:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="refresh_failed"
                )
            # Such as a wrong password, which has its own message
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(self.last_exception)},
            ) from self.last_exception

    def last_movement(self, key: str) -> int:
        """Return the number of the last command that may have moved a motor."""
        return self._latest_attempts.get(key, 0)

    async def async_send_command(
        self,
        device: SelveDevice,
        command: str,
        value: int | None = None,
        *,
        plan_id: int | None = None,
        is_timed: bool = False,
        **expected: Any,
    ) -> float:
        """Send a command, and fetch the state soon and often afterwards.

        Return how many seconds the server took to answer.

        ``is_timed`` marks a movement that has to be stopped on its way. If its cover is
        removed before a stop is planned, ``async_stop_timed_movement`` knows about it.

        ``expected`` is what the command changes. A value can be a function of the
        device, because an update may arrive before it is the turn of the command.

        A cancelled command, e.g. during a reload, does not start a new request. A
        planned stop, which has a ``plan_id``, belongs to an older movement. So it does
        not replace what the user wants in the meantime, and it is dropped once a newer
        movement has been sent.
        """
        try:
            answer_time = await self._async_send_and_expect(
                device, command, value, expected, plan_id=plan_id, is_timed=is_timed
            )
        except Exception as err:
            if isinstance(err.__cause__, SelveSupersededError):
                # It was never sent, and the newer command fetches the state itself
                raise
            # Even a command that failed may have moved the motor
            self._fast_until = monotonic() + FAST_SCAN_WINDOW
            try:
                await self.async_request_refresh()
            except Exception:
                # The error of the command is the one that matters
                _LOGGER.warning(
                    "The refresh after a failed command failed", exc_info=True
                )
            raise
        self._fast_until = monotonic() + FAST_SCAN_WINDOW
        await self.async_request_refresh()
        return answer_time

    async def _async_send_and_expect(
        self,
        device: SelveDevice,
        command: str,
        value: int | None,
        expected: Mapping[str, Any],
        *,
        plan_id: int | None,
        is_timed: bool,
    ) -> float:
        """Send a command, and show the expected state until the next update."""
        answer_time = 0.0
        try:
            if plan_id is not None:
                await self.client.async_send_command(
                    device.sid,
                    command,
                    value,
                    lambda: self._latest_sent.get(device.key, 0) > plan_id,
                )
            else:
                with self._open_movement(device, command):
                    answer_time = await self._async_send_or_repeat(
                        device, command, value, is_timed=is_timed
                    )
        except SelveAuthError as err:
            self.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except SelveConnectionError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err)},
            ) from err
        except SelveSupersededError as err:
            raise _command_error("command_superseded", command) from err
        except SelveError as err:
            raise _command_error("command_failed", command, error=str(err)) from err
        else:
            # Before the refresh, so that it cannot overwrite newer data
            if expected:
                # An update may have arrived while the command waited, so the device
                # that was passed can be outdated
                devices = self.data.devices
                members = self.members_of(device) if device.is_group else []
                changed = {
                    target.key: _with_expected(devices[target.key], expected)
                    for target in (device, *members)
                    if target.key in devices
                }
                number = next(self._numbers)
                late_until = monotonic() + REPORT_DELAY
                self._expectations += [
                    Expectation(
                        number, key, expected, self._reported.get(key), late_until
                    )
                    for key in changed
                ]
                self.data = replace(self.data, devices={**devices, **changed})
                self.async_update_listeners()
        return answer_time

    @contextlib.contextmanager
    def _open_movement(self, device: SelveDevice, command: str) -> Iterator[None]:
        """Note that a command for a movement is not answered yet."""
        if command not in REPLACEABLE:
            yield
            return
        members = self.members_of(device) if device.is_group else []
        keys = [target.key for target in (device, *members)]
        self._open_movements.update(keys)
        try:
            yield
        finally:
            self._open_movements.subtract(keys)
            for key in keys:
                if self._open_movements[key] <= 0:
                    del self._open_movements[key]

    def has_open_movement(self, key: str) -> bool:
        """Return True while a movement of a motor waits or is on its way."""
        return self._open_movements[key] > 0

    async def async_stop_timed_movement(
        self, device: SelveDevice, plan_id: int | None
    ) -> bool:
        """Stop a motor that nobody would stop later, unless this is needless.

        This is for a cover that is removed, and for the end of Home Assistant. If both
        happen at once, only the first stop is sent. Return True if it was this one.

        ``plan_id`` is that of a planned stop, if there is one. A movement can also be
        on its way without one, because a stop is only planned after its answer. Then
        this waits behind it.

        All movements that still wait are dropped, also those of a group. The stop goes
        first, and nobody would stop the motor again after them.
        """
        key = device.key
        self._latest_replacing[key] = (next(self._numbers), CMD_STOP, None)
        before: list[dict[str, int]] = []

        def is_needless() -> bool:
            """Tell this only when it is the turn of the stop."""
            if before:
                # It is only repeated
                return False
            sent = self._latest_sent.get(key, 0)
            if sent == self._timed_moves.get(key):
                return False
            # The movement may have got its answer, and with it a plan, only just now
            planned = self._planned_stops.get(key)
            latest_plan = plan_id if planned is None else planned[0]
            # Otherwise, the motor stands still, or goes to its end as it should
            return latest_plan is None or sent > latest_plan

        def on_send() -> None:
            if not before:
                before.extend(self._note_sent([key]))

        try:
            await self.client.async_send_command(
                device.sid, CMD_STOP, is_superseded=is_needless, on_send=on_send
            )
        except SelveSupersededError:
            return False
        except SelveError:
            # The motor is still on its way, so another stop may follow
            self._restore_sent(before)
            raise
        return True

    async def _async_send_or_repeat(
        self,
        device: SelveDevice,
        command: str,
        value: int | None,
        *,
        is_timed: bool = False,
    ) -> float:
        """Send a command, and repeat it once if a busy server rejects or loses it.

        Return the seconds from the sending, which the queue can delay, to the answer.

        This is only for commeo. The position of an iveo motor is calculated from the
        moment of the command, and nobody knows if a rejected one has moved it.

        While the command waits for its turn, a newer one can replace it. Then it is
        not sent at all.
        """
        this_command = next(self._numbers)
        targets = [device, *(self.members_of(device) if device.is_group else [])]
        keys = [target.key for target in targets]
        self._latest_commands.update(dict.fromkeys(keys, this_command))
        latest = self._latest_commands
        if command in REPLACEABLE:
            latest = self._latest_movements
            latest.update(dict.fromkeys(keys, this_command))
        if command in REPLACING:
            self._latest_replacing.update(
                dict.fromkeys(keys, (this_command, command, value))
            )

        def is_superseded() -> bool:
            if command not in REPLACEABLE:
                return False
            newer = [
                replacing[1:]
                for key in keys
                if (replacing := self._latest_replacing.get(key)) is not None
                and replacing[0] > this_command
            ]
            if command != CMD_STOP and (CMD_STOP, None) in newer:
                return True
            # A command for one member does not replace that of its group, because the
            # others still need it. And one that says the same is no reason to fail.
            return len(newer) == len(keys) and set(newer) != {(command, value)}

        def is_outdated() -> bool:
            """Return True if a repetition would undo a newer command."""
            # If a device has vanished meanwhile, nothing is noted for it anymore
            return any(latest.get(key) != this_command for key in keys)

        async def send() -> float:
            """Send it, and let planned stops know, unless it fails."""
            before: list[dict[str, int]] = []
            sent = 0.0

            def on_send() -> None:
                nonlocal sent
                sent = monotonic()
                # A repetition is no new command
                if command in REPLACING and not before:
                    before.extend(self._note_sent(keys))
                    if is_timed:
                        self._timed_moves[device.key] = self._latest_sent[device.key]

            try:
                await self.client.async_send_command(
                    device.sid, command, value, is_superseded, on_send
                )
            except (SelveError, asyncio.CancelledError) as err:
                self._async_note_failure(device, targets, before, is_timed, err)
                raise
            answer = monotonic() - sent
            self._note_answer(answer)
            return answer

        try:
            return await send()
        except SelveRejectedError:
            if not device.has_feedback or command in NOT_REPEATABLE:
                raise
            await asyncio.sleep(REPEAT_DELAY)
            if is_outdated():
                # The repetition would undo a newer command
                if is_superseded():
                    raise SelveSupersededError(
                        "a newer command has replaced it"
                    ) from None
                raise
            # Not the key, because it contains the radio address
            _LOGGER.debug(
                "The server rejected %s for device %r, so it is sent once more",
                command,
                device.sid,
            )
        except SelveTimeoutError:
            # Without a pause, because this has already taken long
            if (
                not device.has_feedback
                or command not in REPEATED_AFTER_TIMEOUT
                or is_outdated()
            ):
                raise
            _LOGGER.debug(
                "The server did not answer %s for device %r in time, so it is sent "
                "once more",
                command,
                device.sid,
            )
        return await send()

    def _note_sent(self, keys: list[str]) -> list[dict[str, int]]:
        """Note that a movement is sent, and return what was noted before.

        The first part is about planned stops, the second one about possible movements.
        """
        notes = (self._latest_sent, self._latest_attempts)
        before = [{key: note.get(key, 0) for key in keys} for note in notes]
        numbers = dict.fromkeys(keys, next(self._numbers))
        for note in notes:
            note.update(numbers)
        return before

    def _restore_sent(self, before: list[dict[str, int]]) -> None:
        """Take back what was noted, or only its first part."""
        notes = (self._latest_sent, self._latest_attempts)
        for note, old in zip(notes, before, strict=False):
            note.update(old)

    @callback
    def _async_note_failure(
        self,
        device: SelveDevice,
        targets: list[SelveDevice],
        before: list[dict[str, int]],
        is_timed: bool,
        err: BaseException,
    ) -> None:
        """Take back a command that failed, unless the server may have got it."""
        unknown = isinstance(err, asyncio.CancelledError) or (
            isinstance(err, SelveConnectionError) and err.outcome_unknown
        )
        if before and unknown:
            self._async_note_unknown(device, targets, before, is_timed)
            if isinstance(err, SelveConnectionError):
                self._note_busy()
            return
        # The motor is still on its old way. A planned stop that waits behind this
        # command asks only after this.
        self._restore_sent(before)

    @callback
    def _async_note_unknown(
        self,
        device: SelveDevice,
        targets: list[SelveDevice],
        before: list[dict[str, int]],
        is_timed: bool,
    ) -> None:
        """Note that a command may have arrived, although nobody knows.

        If a planned stop already waits behind it, a motor that stands still is better
        than one that goes on to its end.
        """
        self._restore_sent(before[:1])
        if is_timed:
            # The end of Home Assistant also cancels its scripts. Then a stop waits
            # behind this, and has to know that it is needed.
            self._timed_moves[device.key] = self._latest_sent[device.key]
        self._async_lose_track(targets)

    @callback
    def _async_lose_track(self, targets: list[SelveDevice]) -> None:
        """Forget where iveo motors are after a command was cancelled on its way.

        The server may have got it. But nobody follows the movement, and these motors
        do not report it.
        """
        for target in targets:
            if not target.has_feedback and self.travel_times(target.key).configured:
                self.async_forget_position(target.key)

    def travel_times(self, key: str) -> TravelTimes:
        """Return the travel times that were measured or entered for a cover."""
        stored = self._travel.get(key, {})
        return TravelTimes(
            opening=stored.get("opening") or 0, closing=stored.get("closing") or 0
        )

    def estimator(self, key: str) -> TravelEstimator:
        """Return the position estimator of a cover."""
        if key not in self._estimators:
            position = self._travel.get(key, {}).get("position")
            self._estimators[key] = TravelEstimator(position)
        return self._estimators[key]

    def has_estimate(self, key: str) -> bool:
        """Return True if a position, known or unknown, was ever saved."""
        return "position" in self._travel.get(key, {})

    @callback
    def async_register_motor(self, key: str, motor: Motor) -> CALLBACK_TYPE:
        """Make a motor known, and return a function to remove it.

        Its buttons and groups depend on it, and may have been added before it. So
        they are told as soon as the cover is completely added or removed. A cover that
        the user disables is removed without a reload.
        """
        self.motors[key] = motor
        self._async_notice_motors()

        @callback
        def remove() -> None:
            # Not a newer cover, if the device was deleted and taught in again
            if self.motors.get(key) is motor:
                del self.motors[key]
                self._async_notice_motors()

        return remove

    @callback
    def _async_notice_motors(self) -> None:
        """Tell the other entities soon, and only once for several covers."""
        if self._motors_notice is None:
            self._motors_notice = self.hass.loop.call_soon(self._async_motors_changed)

    @callback
    def _async_motors_changed(self) -> None:
        self._motors_notice = None
        self.async_update_listeners()

    @callback
    def async_group_moved(self, group: SelveDevice, run_state: RunState) -> None:
        """Tell the members of a group that it moves or stops."""
        for member in self.members_of(group):
            if (motor := self.motors.get(member.key)) is not None:
                motor.async_group_moved(run_state)
            elif self.manages_positions(member):
                self._async_follow_without_cover(member, run_state)

    @callback
    def async_group_moved_to(self, group: SelveDevice, position: int) -> None:
        """Tell the members of a group that it moves to a position of SELVE."""
        for member in self.members_of(group):
            if (motor := self.motors.get(member.key)) is not None:
                motor.async_group_moved_to(position)
            elif self.manages_positions(member):
                target = self.convert_position(position, member.is_awning)
                self.estimator(member.key).set_position(target)
                self.async_store_travel(member.key, position=target)

    @callback
    def _async_follow_without_cover(
        self, member: SelveDevice, run_state: RunState
    ) -> None:
        """Keep the position of a member whose cover is disabled.

        Nobody follows its movement. A run to an end is known once it is there, and a
        stop on the way leaves the position unknown.
        """
        if not run_state:
            self.estimator(member.key).set_position(None)
            self.async_store_travel(member.key, position=None)
            return
        opening = (run_state is RunState.MOVING_UP) != member.is_awning
        position = 100.0 if opening else 0.0
        self.estimator(member.key).set_position(position)
        self.async_store_travel(member.key, position=position)

    @callback
    def async_discard_estimate(self, key: str) -> None:
        """Drop a saved estimate that cannot be continued without travel times."""
        if (entry := self._travel.get(key)) is not None:
            rest = {name: value for name, value in entry.items() if name != "position"}
            self._travel = {**self._travel, key: rest}
            self._async_save_later()

    @callback
    def async_forget_position(self, key: str) -> None:
        """Mark an estimated position as unknown until the next full run."""
        if (motor := self.motors.get(key)) is not None:
            motor.async_cancel_plans()
        self.estimator(key).set_position(None)
        self.async_store_travel(key, position=None)
        self.async_update_listeners()

    @callback
    def async_store_travel(self, key: str, **values: float | None) -> None:
        """Save an estimated position, or travel times, within a few seconds."""
        self._travel = self._travel_with(key, values)
        self._async_save_later()

    def _travel_with(
        self, key: str, values: Mapping[str, float | None]
    ) -> dict[str, dict[str, float | None]]:
        """Return everything that is saved, with new values for a cover."""
        return {**self._travel, key: {**self._travel.get(key, {}), **values}}

    async def async_store_now(self, key: str, **values: float | None) -> None:
        """Write what the user has set, and use it only afterwards.

        If this fails, the old values stay, also for the next update.
        """
        await self._async_finish(self._async_store(key, values))

    async def _async_finish(self, job: Coroutine[Any, Any, None]) -> None:
        """Do something with the storage to its end, even if the caller is cancelled.

        A thread that writes a file cannot be stopped. Without this, the lock would be
        released too early. The next write could then be replaced by the older one, and
        the file and the values in memory would differ.
        """
        await asyncio.shield(self.hass.async_create_task(job, f"{DOMAIN} storage"))

    async def _async_store(self, key: str, values: Mapping[str, float | None]) -> None:
        """Write new values for a cover, and use them afterwards."""
        async with self._store_lock:
            if self._is_storage_closed:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="storage_failed"
                )
            revision = self._travel_revision
            try:
                await self._async_write(self._travel_with(key, values))
            except (OSError, HomeAssistantError) as err:
                # The attempt has used up what was waiting
                self._async_save_later()
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="storage_failed"
                ) from err
            except asyncio.CancelledError:
                # Only when Home Assistant ends. The file may have the new values, so
                # the old ones must not be written over them.
                self._travel = self._travel_with(key, values)
                self._async_save_later()
                raise
            # Not the copy, because a movement may have changed something meanwhile
            self._travel = self._travel_with(key, values)
            if self._travel_revision == revision:
                self._saved_revision = revision
            else:
                self._async_save_later()
        self.async_update_listeners()

    @property
    def _travel_changed(self) -> bool:
        return self._travel_revision != self._saved_revision

    @callback
    def _async_save_later(self) -> None:
        # Also while the storage is being closed, so that the last write has everything
        self._travel_revision += 1
        if not self._is_storage_closed:
            self._store.async_delay_save(lambda: self._travel, 5)

    async def async_save_now(self) -> None:
        """Write what is still waiting, because a reload reads it right away."""
        if not self._is_storage_closed:
            await self._async_finish(self._async_save())

    async def _async_save(self) -> None:
        async with self._store_lock:
            # It may have been closed while this waited for the lock
            if self._travel_changed and not self._is_storage_closed:
                await self._async_save_all()

    async def _async_save_all(self) -> None:
        """Write the current values. The caller has to hold the lock."""
        revision = self._travel_revision
        # Home Assistant has logged the error, and the values are still waiting
        with contextlib.suppress(HomeAssistantError):
            await self._async_write(self._travel)
            self._saved_revision = revision

    async def async_close_storage(self) -> None:
        """Write what is still waiting, and nothing after that.

        A command can get its answer after its entry was unloaded. What it saves then
        would replace newer values, or bring back the file of a deleted entry.

        Whoever calls this again waits for the same write, because the next coordinator
        reads the file right afterwards.
        """
        if self._closing is None:
            if self._is_storage_closed:
                # The file is deleted
                return
            # Before the write, so that nothing is scheduled in the meantime. The last
            # write waits for one that is already running, so nothing can replace it.
            self._is_storage_closed = True
            self._closing = self.hass.async_create_task(
                self._async_save_last(), f"{DOMAIN} storage"
            )
        # It goes on if the caller is cancelled, see _async_finish
        await asyncio.shield(self._closing)

    async def _async_save_last(self) -> None:
        """Write what is still waiting, and cancel the timer for it.

        Without a change, nothing is written. But a timer that is left would still
        write, maybe over newer values of the next coordinator.
        """
        async with self._store_lock:
            self._store.async_cancel_save()
            # While Home Assistant ends, a storage only writes at the very end. So what
            # counts as saved may have been cancelled just now.
            if self._travel_changed or self.hass.state is CoreState.stopping:
                await self._async_save_all()

    async def async_remove_storage(self) -> None:
        """Delete the file, and write nothing after that."""
        self._is_storage_closed = True
        async with self._store_lock:
            await self._store.async_remove()

    async def _async_write(self, data: dict[str, dict[str, float | None]]) -> None:
        """Write the storage, and raise an error if this fails."""
        self._store.failure = None
        await self._store.async_save(data)
        if self._store.failure is not None:
            raise self._store.failure

    def convert_position(self, position: int, is_awning: bool) -> int:
        """Convert a position between SELVE and Home Assistant, in both ways."""
        inverted = self.config_entry.options.get(CONF_INVERT_POSITION, False)
        return position if is_awning != inverted else 100 - position

    def saved_position(self, key: str, slot: int) -> int | None:
        """Return where a saved position is, as Home Assistant counts it.

        None means that nothing is saved. If the motor keeps its positions itself, it
        means that nobody knows: the server does not tell what a motor has saved.

        Each of the two is stored in the scale that stays right if the user inverts
        the positions later. A reported position is turned around by that option, so
        ``motor_position`` is stored as SELVE counts it. A calculated position is not:
        it follows from the direction of the movement, and is always stored as Home
        Assistant counts it. ``saved_position`` has to match it.
        """
        stored = self._travel.get(key, {})
        device = self.data.devices.get(key)
        if device is None or self.manages_positions(device):
            position = stored.get(f"saved_position_{slot}")
            return None if position is None else round(position)
        position = stored.get(f"motor_position_{slot}")
        if position is None:
            return None
        return self.convert_position(round(position), device.is_awning)

    def stored_positions(self, key: str) -> dict[str, float | None]:
        """Return all saved positions of a cover as they are stored."""
        stored = self._travel.get(key, {})
        return {
            name: stored.get(name)
            for name in (
                *("saved_position_1", "saved_position_2"),
                *("motor_position_1", "motor_position_2"),
            )
        }

    async def async_save_position(self, key: str, slot: int, position: int) -> None:
        """Save a position in Home Assistant, as Home Assistant counts it."""
        await self.async_store_now(key, **{f"saved_position_{slot}": position})

    async def async_clear_position(self, key: str, slot: int) -> None:
        """Forget a position that is saved in Home Assistant."""
        await self.async_store_now(key, **{f"saved_position_{slot}": None})

    async def async_note_motor_position(
        self, key: str, slot: int, position: int | None
    ) -> None:
        """Remember what a motor has saved itself, as SELVE counts it.

        None means that it has saved something, but nobody knows where that is. The
        motor has already replaced its old position. So the new one counts even if it
        cannot be written.
        """
        self.async_store_travel(key, **{f"motor_position_{slot}": position})
        self.async_update_listeners()
        await self.async_save_now()

    def needs_travel_times(self, device: SelveDevice) -> bool:
        """Return True for covers that do not report their position.

        This does not depend on the current position, because a commeo motor can also
        have none for a moment, for example after a restart of the server.
        """
        return (
            device.kind is DeviceKind.COVER
            and not device.is_group
            and (
                not device.has_feedback
                or self.config_entry.options.get(CONF_IGNORE_POSITION, False)
            )
        )

    def manages_positions(self, device: SelveDevice) -> bool:
        """Return True if positions are calculated and saved in Home Assistant."""
        return (
            self.needs_travel_times(device) and self.travel_times(device.key).configured
        )

    def hidden_travel_times(self) -> list[SelveDevice]:
        """Return the commeo covers with travel times that nobody can see or change.

        Up to version 1.5.5, a cover that reported no position had these entities
        without the option.
        """
        return [
            device
            for device in self.data.devices.values()
            if device.kind is DeviceKind.COVER
            and device.has_feedback
            and not device.is_group
            and not self.needs_travel_times(device)
            and self.travel_times(device.key) != TravelTimes()
        ]

    def position_source(self, device: SelveDevice) -> str | None:
        """Return where the position of a cover comes from, for the diagnostics."""
        if device.kind is not DeviceKind.COVER or device.is_group:
            return None
        if device.position is not None:
            return "reported"
        is_known = self.estimator(device.key).position(monotonic()) is not None
        return "estimated" if is_known else "unknown"
