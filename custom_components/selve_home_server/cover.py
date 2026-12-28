"""Covers of the SELVE Home Server 2: shutters, blinds, awnings and their groups."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
import contextlib
from datetime import datetime, timedelta
from functools import partial
from itertools import count
import logging
from time import monotonic
from typing import Any

from homeassistant.components.cover import (
    CoverDeviceClass,
    CoverEntity,
    CoverEntityFeature,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later, async_track_time_interval

from .api import SelveConnectionError, SelveError, SelveSupersededError
from .const import (
    CMD_DOWN,
    CMD_MOVE_TO,
    CMD_STEP_DOWN,
    CMD_STEP_UP,
    CMD_STOP,
    CMD_UP,
    DOMAIN,
    MAX_STOP_LEAD,
    MAX_TRAVEL_TIME,
    MIN_TRAVEL_TIME,
    SHUTDOWN_STOP_TIMEOUT,
    UNLOAD_STOP_TIMEOUT,
)
from .coordinator import Motor, SelveConfigEntry, SelveCoordinator
from .entity import SelveEntity, async_add_devices
from .models import (
    ActuatorProfile,
    DeviceKind,
    RunState,
    SelveDevice,
)
from .travel import CLOSING, OPENING

_LOGGER = logging.getLogger(__name__)

# The client sends one command at a time, and lets a stop go first. With a limit here,
# the stop would not even get there while an older command waits.
PARALLEL_UPDATES = 0

# The constant in homeassistant.components.cover is deprecated, and the enum that
# replaces it does not exist in all supported versions
ATTR_POSITION = "position"

TICK = timedelta(seconds=1)
# The reported state follows a command with a delay
REPORT_GRACE = 10.0
# A motor that stops this many seconds early has reached its target
ARRIVAL_TOLERANCE = 3.0
# A planned stop that is off by more than this many seconds has missed its target
STOP_TOLERANCE = 0.1

DEVICE_CLASSES = {
    ActuatorProfile.BLIND_INSIDE: CoverDeviceClass.BLIND,
    ActuatorProfile.BLIND_OUTSIDE: CoverDeviceClass.BLIND,
    ActuatorProfile.AWNING_INSIDE: CoverDeviceClass.AWNING,
    ActuatorProfile.AWNING_OUTSIDE: CoverDeviceClass.AWNING,
    ActuatorProfile.AWNING_BUSINESS: CoverDeviceClass.AWNING,
    ActuatorProfile.ROLLER_SHUTTER: CoverDeviceClass.SHUTTER,
    ActuatorProfile.WINDOW: CoverDeviceClass.WINDOW,
    ActuatorProfile.FOLDING_SHUTTER: CoverDeviceClass.SHUTTER,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SelveConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the covers."""

    def create(
        coordinator: SelveCoordinator, device: SelveDevice
    ) -> Iterator[CoverEntity]:
        if device.kind is not DeviceKind.COVER:
            return
        if device.is_group:
            yield SelveCoverGroup(coordinator, device)
        else:
            yield SelveCover(coordinator, device)

    async_add_devices(entry, async_add_entities, create)


def _may_have_arrived(err: BaseException) -> bool:
    """Return True if a command failed without telling whether the motor got it."""
    cause = err.__cause__
    return isinstance(cause, SelveConnectionError) and cause.outcome_unknown


def device_class_of(device: SelveDevice) -> CoverDeviceClass:
    """Return the device class for the profile of a motor."""
    if device.profile in list(ActuatorProfile):
        profile = ActuatorProfile(device.profile)
        return DEVICE_CLASSES.get(profile, CoverDeviceClass.SHUTTER)
    # Roller shutters are by far the most common use of SELVE motors
    return CoverDeviceClass.SHUTTER


def _end_of(direction: int) -> int:
    """Return the position at the end of a direction."""
    return 100 if direction == OPENING else 0


def _run_state_to(target: int, member: SelveDevice) -> RunState | None:
    """Return how a member of a group moves to a position, as SELVE counts it.

    Without a reported position, its movement is calculated instead.
    """
    if member.position is None:
        return member.run_state
    if member.position == target:
        return RunState.STOPPED
    return RunState.MOVING_UP if target < member.position else RunState.MOVING_DOWN


def _stopped(member: SelveDevice) -> RunState | None:
    """Return the state of a member after a stop, with the same exception."""
    return member.run_state if member.position is None else RunState.STOPPED


class SelveBaseCover(SelveEntity, CoverEntity):
    """Translate between the directions of SELVE and Home Assistant.

    SELVE counts from 0 (up, retracted) to 100 (down, extended). In Home Assistant,
    100 is open. An awning is open when it is extended, everything else when it
    is up.
    """

    _attr_supported_features = (
        CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.STOP
    )

    @property
    def _is_awning(self) -> bool:
        return self.device.is_awning

    def _convert(self, position: int) -> int:
        """Convert a position between SELVE and Home Assistant, in both ways."""
        return self.coordinator.convert_position(position, self._is_awning)

    def _position_of(self, device: SelveDevice) -> int | None:
        """Return the reported position of a device, or else the estimated one."""
        if device.position is not None:
            return self._convert(device.position)
        estimate = self.coordinator.estimator(device.key).position(monotonic())
        if estimate is None:
            return None
        return round(estimate if self._counts_like(device) else 100 - estimate)

    def _direction_of(self, device: SelveDevice) -> int:
        """Return the reported direction of a device."""
        return self._direction_for(device.run_state)

    def _direction_for(self, run_state: RunState | None) -> int:
        """Return the direction of a movement."""
        if not run_state:
            return 0
        is_up = run_state is RunState.MOVING_UP
        return OPENING if is_up != self._is_awning else CLOSING

    def _counts_like(self, device: SelveDevice) -> bool:
        """Return False for an awning in a group that also has other covers.

        Such a group counts like a shutter, but the estimate of the awning does not.
        """
        return device.is_awning == self._is_awning

    def _movement(self, direction: int) -> tuple[str, RunState]:
        """Return command and expected movement for a direction."""
        if (direction == OPENING) != self._is_awning:
            return CMD_UP, RunState.MOVING_UP
        return CMD_DOWN, RunState.MOVING_DOWN


class SelveCover(SelveBaseCover):
    """A single motor."""

    def __init__(self, coordinator: SelveCoordinator, device: SelveDevice) -> None:
        """Set up the cover."""
        super().__init__(coordinator, device)
        self._attr_device_class = device_class_of(device)
        self._attr_assumed_state = not device.has_feedback
        self._estimator = coordinator.estimator(device.key)
        self._cancel_tick: CALLBACK_TYPE | None = None
        self._cancel_timed_stop: CALLBACK_TYPE | None = None
        self._plan_id = 0
        # The planned stop is sent this many seconds before the motor is at its target
        self._stop_lead = 0.0
        # The planned stop is on its way, or waits for the result of a newer command
        self._is_stop_open = False
        # The number of the planned stop while it is on its way
        self._stop_command: int | None = None
        # How many movements to a position still wait or are on their way. Their stop is
        # only planned after the answer.
        self._open_timed_moves = 0
        self._reported_direction = self._direction_of(device)
        # None is a movement in an unknown direction
        self._sent_direction: int | None = 0
        self._destination: int | None = None
        self._cancel_arrival_check: CALLBACK_TYPE | None = None
        self._last_reported = device.reported_closed
        self._last_command = 0.0
        self._command_numbers = count(1)
        self._latest_command = 0
        self._learning_direction = 0
        self._learning_started = 0.0
        self._cancel_learning_timeout: CALLBACK_TYPE | None = None
        # While a learning run is about to start, or its time is written
        self._is_learning_busy = False
        # A command can get its answer after this. Then nobody follows the movement.
        self._is_removed = False
        is_configured = coordinator.travel_times(device.key).configured
        if device.has_feedback and (device.position is not None or not is_configured):
            # The saved position is outdated, unless all movements are calculated
            self._estimator.set_position(None)
        self._assume_reported_position()

    async def async_added_to_hass(self) -> None:
        """Let groups and buttons reach this cover."""
        await super().async_added_to_hass()
        # Some versions remove a renamed entity, and add the same object again
        self._is_removed = False
        self.async_on_remove(
            self.coordinator.async_register_motor(self.device_key, self)
        )
        self.async_on_remove(
            self.hass.bus.async_listen(
                EVENT_HOMEASSISTANT_STOP, self._async_stop_before_shutdown
            )
        )

    @property
    def supported_features(self) -> CoverEntityFeature:
        """Return the features, which grow once travel times are configured."""
        features = self._attr_supported_features
        device = self.device
        if (
            device.has_feedback
            or self.coordinator.travel_times(self.device_key).configured
        ):
            features |= CoverEntityFeature.SET_POSITION
        if device.is_blind and device.has_feedback:
            features |= CoverEntityFeature.OPEN_TILT | CoverEntityFeature.CLOSE_TILT
        return features

    @property
    def current_cover_position(self) -> int | None:
        """Return the reported position, or else the estimated one."""
        return self._position_of(self.device)

    @property
    def is_closed(self) -> bool | None:
        """Return True if the cover is closed."""
        if (position := self.current_cover_position) is not None:
            return position == 0
        reported = self.device.reported_closed
        return not reported if reported is not None and self._is_awning else reported

    @property
    def is_opening(self) -> bool:
        """Return True while the cover opens."""
        return self._direction == OPENING

    @property
    def is_closing(self) -> bool:
        """Return True while the cover closes."""
        return self._direction == CLOSING

    @property
    def is_moving(self) -> bool:
        """Return True while the cover moves, as far as this is known."""
        return bool(self._direction)

    @property
    def _direction(self) -> int:
        return (
            self._learning_direction
            or self._direction_of(self.device)
            or self._estimator.direction
            or self._expected_direction
        )

    @property
    def _expected_direction(self) -> int:
        """Return the direction of a command, until the server reports the movement."""
        if self._destination is None or self.current_cover_position is not None:
            return 0
        return self._sent_direction or 0

    @property
    def is_learning(self) -> bool:
        """Return True during a learning run."""
        return bool(self._learning_direction)

    async def async_start_learning(self) -> None:
        """Start a full run to the other end to measure its time.

        A second press changes nothing. Otherwise, the time would start again on the
        way, and would be too short.
        """
        if self._is_learning_busy or self.is_learning:
            return
        position = self.current_cover_position
        if self.is_closed is None or position not in (None, 0, 100):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="learning_needs_end"
            )
        direction = OPENING if self.is_closed else CLOSING
        self._is_learning_busy = True
        try:
            await self._async_send_instead(self._movement(direction)[0])
        finally:
            self._is_learning_busy = False
        if self._is_removed:
            return
        self._sent_direction = direction
        self._learning_started = monotonic()
        self._learning_direction = direction
        # Until the end is reached, nobody knows where the cover is
        self._forget_position()
        self._expect_arrival(_end_of(direction))
        self._cancel_learning_timeout = async_call_later(
            self.hass, MAX_TRAVEL_TIME, self._async_learning_timed_out
        )
        self.coordinator.async_update_listeners()

    async def async_finish_learning(self) -> None:
        """Save the time, because the motor has reached its end.

        A second press changes nothing, because its time would be too long.
        """
        if self._is_learning_busy:
            return
        direction, started = self._learning_direction, self._learning_started
        duration = round(monotonic() - started, 1)
        if not direction or duration < MIN_TRAVEL_TIME:
            self.async_cancel_learning()
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="learning_too_short"
            )
        # The timeout can come a little late. The storage drops a longer time when it is
        # loaded.
        duration = min(duration, MAX_TRAVEL_TIME)
        self._is_learning_busy = True
        try:
            await self.coordinator.async_store_now(
                self.device_key,
                **{"opening" if direction == OPENING else "closing": duration},
            )
        finally:
            self._is_learning_busy = False
            # A new command may have ended the run while the time was written. Then the
            # cover is not at its end anymore.
            if self.is_learning and self._learning_started == started:
                self._end_learning()
                self._forget_destination()
                position = _end_of(direction)
                self._estimator.set_position(position)
                self.coordinator.async_store_travel(self.device_key, position=position)
            self.coordinator.async_update_listeners()

    @callback
    def async_cancel_learning(self) -> None:
        """End a learning run without a result."""
        if self._learning_direction:
            self._end_learning()
            self.coordinator.async_update_listeners()

    async def _async_learning_timed_out(self, _now: datetime) -> None:
        self._cancel_learning_timeout = None
        # After such a long time, no arrival is expected anymore
        self._forget_destination()
        self.async_cancel_learning()

    @callback
    def _end_learning(self) -> None:
        self._learning_direction = 0
        if self._cancel_learning_timeout is not None:
            self._cancel_learning_timeout()
            self._cancel_learning_timeout = None

    @callback
    def _forget_position(self) -> None:
        self._estimator.set_position(None)
        self.coordinator.async_store_travel(self.device_key, position=None)

    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the cover."""
        await self._async_run(OPENING)

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close the cover."""
        await self._async_run(CLOSING)

    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Stop the cover."""
        await self._async_send_instead(CMD_STOP, run_state=RunState.STOPPED)
        self._finish_estimate(by_command=True)

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Move the cover to a position."""
        target: int = kwargs[ATTR_POSITION]
        direction = self._direction_to(target)

        if self.device.has_feedback:
            expected = {"run_state": self._movement(direction)[1]} if direction else {}
            await self._async_send(CMD_MOVE_TO, self._convert(target), **expected)
            if self._is_removed:
                return
            # If the command fails, the motor is still on its old way
            self.async_cancel_plans()
            self._sent_direction = direction or None
            self._track_move_to(direction, target)
            return

        # iveo motors know no positions, so they are stopped at the right moment
        if target in (0, 100):
            await self._async_run(OPENING if target else CLOSING)
        elif self.current_cover_position is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="position_unknown"
            )
        elif direction:
            await self._async_run(direction, target)
        elif self._estimator.direction:
            # It is passing the target right now, and would go on to its end
            await self.async_stop_cover()

    async def async_open_cover_tilt(self, **kwargs: Any) -> None:
        """Turn the slats one step up."""
        await self._async_step(CMD_STEP_UP)

    async def async_close_cover_tilt(self, **kwargs: Any) -> None:
        """Turn the slats one step down."""
        await self._async_step(CMD_STEP_DOWN)

    async def _async_step(self, command: str) -> None:
        await self._async_send(command)
        if self.is_learning:
            # The motor does not go on to its end, so the time would be wrong
            self.async_cancel_plans()

    def _direction_to(self, target: int) -> int:
        """Return the direction to a position, or 0 if it is reached or unknown."""
        current = self.current_cover_position
        if current is None or current == target:
            return 0
        return OPENING if target > current else CLOSING

    @callback
    def _show_state(self) -> None:
        """Show the calculated movement, also in the groups of this cover."""
        self.async_write_ha_state()
        if self.device.group_sids:
            self.coordinator.async_update_groups_of(self.device)

    @callback
    def _track_move_to(self, direction: int, target: int) -> None:
        """Track a commeo motor, which finds its target by itself."""
        if direction:
            self._start_estimate(direction, target)
        else:
            self._finish_estimate()
        self._expect_arrival(target)

    async def _async_run(self, direction: int, target: int | None = None) -> None:
        """Move to the end, or stop at the target after the calculated time."""
        command, run_state = self._movement(direction)
        if target is None:
            answer_time = await self._async_send_instead(command, run_state=run_state)
        else:
            if self._is_removed:
                # Nobody would stop the motor
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="cover_removed"
                )
            if self.hass.is_stopping:
                # The same, because the stops for the end were already sent
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="shutting_down"
                )
            self._open_timed_moves += 1
            try:
                answer_time = await self._async_send_instead(
                    command, is_timed=True, run_state=run_state
                )
            except HomeAssistantError as err:
                if _may_have_arrived(err) and not self._is_removed:
                    await self._async_stop_unknown_movement()
                raise
            finally:
                self._open_timed_moves -= 1
        if self._is_removed:
            return
        self._sent_direction = direction
        duration = self._start_estimate(direction, target)
        self._expect_arrival(_end_of(direction))
        if target is not None:
            self._stop_lead = min(answer_time, MAX_STOP_LEAD)
            self._plan_stop(max(0.0, duration - self._stop_lead))

    async def _async_stop_unknown_movement(self) -> None:
        """Stop a motor whose timed movement may have started without an answer.

        Nobody knows when it started, so its position is unknown afterwards.
        """
        self.coordinator.async_forget_position(self.device_key)
        try:
            async with asyncio.timeout(UNLOAD_STOP_TIMEOUT):
                await self.coordinator.async_stop_timed_movement(self.device, None)
        except (SelveError, TimeoutError) as err:
            _LOGGER.warning(
                "%s may have started, but was not stopped: %s",
                self.entity_id,
                str(err) or type(err).__name__,
            )

    @callback
    def _plan_stop(self, delay: float, plan_id: int | None = None) -> None:
        self._is_stop_open = False
        self._plan_id = self.coordinator.async_plan_stop(
            self.device_key, delay, plan_id
        )
        self._cancel_timed_stop = async_call_later(
            self.hass, delay, partial(self._async_timed_stop, self._plan_id)
        )

    @callback
    def _restore_planned_stop(self) -> None:
        """Plan the stop again, because the motor is still on its old way.

        It keeps its ID. So it is dropped if another movement was sent after all.
        """
        if self._stop_command is not None:
            # It is already on its way, and has to end the movement again
            self._latest_command = self._stop_command
            return
        remaining = self._estimator.remaining(monotonic())
        if not remaining:
            # The motor has already passed its target
            self._estimator.set_position(None)
        self._plan_stop(max(0.0, remaining - self._stop_lead), self._plan_id)

    @callback
    def _cancel_planned_stop(self) -> bool:
        """Cancel the planned stop. Return False if there was none."""
        if self._cancel_timed_stop is None:
            return False
        self._cancel_timed_stop()
        self._cancel_timed_stop = None
        self.coordinator.async_forget_stop(self.device_key, self._plan_id)
        return True

    async def _async_send_instead(
        self, command: str, *, is_timed: bool = False, **expected: Any
    ) -> float:
        """Send a command that replaces a planned stop, and return the answer time.

        If it fails or is cancelled, the motor is still on its old way, and has to be
        stopped there. If there is an even newer command by then, that one takes care
        of the stop. Once the entity is removed, no stop is open anymore.
        """
        if self._cancel_planned_stop():
            # It must not stop the motor while the new command is on its way
            self._is_stop_open = True
        this_command = self._count_command()
        try:
            answer_time = await self._async_deliver(
                command, is_timed=is_timed, **expected
            )
        except (HomeAssistantError, asyncio.CancelledError) as err:
            if _may_have_arrived(err):
                # The motor may already be on its new way, so the old stop is wrong
                self._is_stop_open = False
            elif self._is_stop_open and self._latest_command == this_command:
                self._restore_planned_stop()
            raise
        # The old plans end only now, like a stop that was planned in the meantime
        self.async_cancel_plans()
        return answer_time

    async def _async_send(
        self, command: str, value: int | None = None, **expected: Any
    ) -> None:
        self._count_command()
        await self._async_deliver(command, value, **expected)

    @callback
    def _count_command(self) -> int:
        """Return the number of a new command.

        A timed stop has to notice a newer command that is still on its way.
        """
        self._latest_command = next(self._command_numbers)
        return self._latest_command

    async def _async_deliver(
        self,
        command: str,
        value: int | None = None,
        *,
        plan_id: int | None = None,
        is_timed: bool = False,
        **expected: Any,
    ) -> float:
        device = self.device
        if device.position is None:
            # The movement comes from the estimate, not from the server
            expected = {}
        answer_time = await self.coordinator.async_send_command(
            device, command, value, plan_id=plan_id, is_timed=is_timed, **expected
        )
        # If a failed command moves the motor anyway, the report of the server is
        # treated like a movement that was started elsewhere
        self._last_command = monotonic()
        return answer_time

    async def _async_timed_stop(self, plan_id: int, _now: datetime) -> None:
        """Stop an iveo motor at its target."""
        self._cancel_timed_stop = None
        self._is_stop_open = True
        this_command = self._stop_command = self._count_command()
        # Updates may go on, because the stop goes before them from now on
        self.coordinator.async_forget_stop(self.device_key, plan_id)
        try:
            try:
                await self._async_deliver(CMD_STOP, plan_id=plan_id)
            except HomeAssistantError as err:
                if self._latest_command != this_command or not self._is_stop_open:
                    # There is a newer command, which must not be stopped
                    return
                # Better late than at the end, but nobody knows where that is
                self._estimator.set_position(None)
                if not isinstance(err.__cause__, SelveSupersededError):
                    _LOGGER.warning(
                        "%s was not stopped in time: %s", self.entity_id, err
                    )
                    with contextlib.suppress(HomeAssistantError):
                        await self._async_deliver(CMD_STOP, plan_id=plan_id)
            else:
                # It was sent, so no newer movement has begun. If a newer command
                # waits, the motor stands still until then.
                self._estimator.stop_by_command(monotonic(), STOP_TOLERANCE)
        except asyncio.CancelledError:
            # Also if the second attempt is cancelled
            if self._latest_command == this_command:
                self._is_stop_open = False
            raise
        finally:
            if self._stop_command == this_command:
                self._stop_command = None
        self._is_stop_open = False
        if self._latest_command == this_command:
            # Otherwise, the estimate already belongs to a newer command
            self._finish_estimate(by_command=True)

    @callback
    def _start_estimate(self, direction: int, target: float | None = None) -> float:
        """Track the movement if the position is not reported."""
        times = self.coordinator.travel_times(self.device_key)
        if self.device.position is not None or not times.configured:
            return 0.0
        now = monotonic()
        if not self.device.has_feedback:
            # The motor went on while the command waited, maybe past its old target
            self._estimator.stop_by_command(now, STOP_TOLERANCE)
            begin = self._estimator.position(now)
            if (
                target is not None
                and begin is not None
                and (target - begin) * direction < 0
            ):
                # It has also passed the new one, so it has to stop at once
                target = begin
        duration = self._estimator.start(direction, times, now, target)
        # If Home Assistant ends before the movement does, the motor still gets here
        end: float = _end_of(direction)
        if target is not None and self.device.has_feedback:
            end = target
        self.coordinator.async_store_travel(self.device_key, position=end)
        if self._cancel_tick is None:
            self._cancel_tick = async_track_time_interval(self.hass, self._tick, TICK)
        self._show_state()
        return duration

    @callback
    def _tick(self, _now: datetime) -> None:
        """Show the progress of a movement."""
        if self._estimator.remaining(monotonic()) > 0:
            self._show_state()
        elif self._cancel_timed_stop is None and not self._is_stop_open:
            self._finish_estimate()

    @callback
    def _finish_estimate(
        self, tolerance: float = 0, *, by_command: bool = False
    ) -> None:
        """End the movement and keep the position that was reached.

        An iveo motor does not know its target. So if it was stopped by a command, the
        time of the command decides where it is.
        """
        if self._cancel_tick is not None:
            self._cancel_tick()
            self._cancel_tick = None
        if by_command and not self.device.has_feedback:
            self._estimator.stop_by_command(monotonic(), STOP_TOLERANCE)
        else:
            self._estimator.stop(monotonic(), tolerance)
        if self._destination is not None and self._estimator.position(0) is None:
            self._estimator.set_position(self._destination)
        self._forget_destination()
        if (
            self.device.position is None
            and self.coordinator.travel_times(self.device_key).configured
        ):
            self.coordinator.async_store_travel(
                self.device_key, position=self._estimator.position(monotonic())
            )
        self._show_state()

    @callback
    def _expect_arrival(self, destination: int) -> None:
        """Remember where a commeo motor stops, if it is not stopped on its way.

        The server reports when it stops, but not where. This is for movements that
        cannot be calculated, because the travel times or the start are unknown.
        """
        self._forget_destination()
        if not self.device.has_feedback or self.device.position is not None:
            return
        self._destination = destination
        if not self._estimator.direction:
            if self._estimator.position(0) != destination:
                self._estimator.set_position(None)
            self._cancel_arrival_check = async_call_later(
                self.hass, REPORT_GRACE, self._async_check_arrival
            )
        self.async_write_ha_state()

    @callback
    def _forget_destination(self) -> None:
        self._destination = None
        if self._cancel_arrival_check is not None:
            self._cancel_arrival_check()
            self._cancel_arrival_check = None

    @callback
    def _async_check_arrival(self, _now: datetime) -> None:
        """Notice that a motor did not move, because it was already there."""
        self._cancel_arrival_check = None
        # A learning run has its own timeout, and its start can be reported late
        if (
            not self._reported_direction
            and not self._estimator.direction
            and not self._learning_direction
        ):
            self._finish_estimate()

    @callback
    def _assume_reported_position(self) -> None:
        """Start with the end position that the server knows."""
        device = self.device
        has_estimate = self.coordinator.has_estimate(device.key)
        if not self.coordinator.travel_times(device.key).configured:
            if has_estimate:
                self.coordinator.async_discard_estimate(device.key)
                if not device.has_feedback:
                    # Its next movement could go unnoticed
                    self._estimator.set_position(None)
        elif device.reported_closed is not None and not has_estimate:
            position = 0 if device.reported_closed != self._is_awning else 100
            self._estimator.set_position(position)
            self.coordinator.async_store_travel(device.key, position=position)

    @callback
    def async_group_moved(self, run_state: RunState) -> None:
        """Track a movement that a group has started or stopped."""
        direction = self._direction_for(run_state)
        self.async_cancel_plans()
        self._last_command = monotonic()
        self._count_command()
        self._sent_direction = direction
        if not direction:
            self._finish_estimate(by_command=True)
            return
        if not self._start_estimate(direction):
            self.async_write_ha_state()
        self._expect_arrival(_end_of(direction))

    @callback
    def async_group_moved_to(self, position: int) -> None:
        """Track a movement of a group to a position, as SELVE counts it."""
        self.async_cancel_plans()
        target = self._convert(position)
        direction = self._direction_to(target)
        self._last_command = monotonic()
        self._count_command()
        self._sent_direction = direction or None
        self._track_move_to(direction, target)

    @callback
    def async_cancel_plans(self) -> None:
        """Give up a planned stop and a learning run, because of a new command."""
        self._forget_destination()
        self._cancel_planned_stop()
        self._is_stop_open = False
        self.async_cancel_learning()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Follow movements that were started elsewhere."""
        device = self.device
        if device.position is None:
            self._assume_reported_position()
            if device.has_feedback:
                self._follow_run_state(device)
            else:
                self._follow_reported_state(device)
        else:
            # It would be outdated when the reported position is missing again
            self._forget_destination()
            self._estimator.set_position(None)
        super()._handle_coordinator_update()

    @callback
    def _follow_run_state(self, device: SelveDevice) -> None:
        """React when a motor reports that it starts or stops."""
        direction = self._direction_of(device)
        previous, self._reported_direction = self._reported_direction, direction
        if direction == previous:
            return
        is_recent = monotonic() - self._last_command < REPORT_GRACE
        if not direction:
            if not is_recent or self._sent_direction in (0, previous):
                self._finish_estimate(ARRIVAL_TOLERANCE)
            # Otherwise, it only pauses before it turns to follow a new command
            return
        # A busy server can report the start of a learning run late
        is_own = (is_recent and self._sent_direction in (direction, None)) or (
            self._learning_direction == direction == self._sent_direction
        )
        # One command causes one movement, so the next one comes from elsewhere
        self._sent_direction = 0
        if not is_own:
            self._forget_destination()
            self.async_cancel_learning()
            if self._estimator.direction != direction:
                self._start_estimate(direction)
        if not self.coordinator.travel_times(self.device_key).configured:
            # Nobody can calculate where it is on its way
            self._estimator.set_position(None)

    @callback
    def _follow_reported_state(self, device: SelveDevice) -> None:
        reported, last = device.reported_closed, self._last_reported
        self._last_reported = reported
        if (
            reported is None
            or reported == last
            or self._estimator.direction
            or self._learning_direction
            or monotonic() - self._last_command < REPORT_GRACE
            or not self.coordinator.travel_times(self.device_key).configured
        ):
            return
        self._estimator.set_position(0 if reported != self._is_awning else 100)
        self._finish_estimate()

    @property
    def _is_renamed(self) -> bool:
        """Return True if the entity is only removed to get a new ID.

        Up to Home Assistant 2026.10, the same object is added again right afterwards.
        The registry already has the new ID then, and the entity still has the old one.
        """
        entry = self.registry_entry
        return (
            entry is not None
            and entry.entity_id != self.entity_id
            and not entry.disabled
            and self.coordinator.config_entry.state is ConfigEntryState.LOADED
        )

    @property
    def _open_plan_id(self) -> int | None:
        """Return the ID of the planned stop if nobody has sent it so far.

        Not if it is already on its way. A motor that stands still could take a second
        one for a different command.
        """
        is_waiting = self._is_stop_open and self._stop_command is None
        is_open = self._cancel_timed_stop is not None or is_waiting
        return self._plan_id if is_open else None

    async def async_will_remove_from_hass(self) -> None:
        """Stop a movement that only this cover would have ended, and cancel timers."""
        if self._is_renamed:
            # The movement goes on, and so do the timers that follow and stop it
            await super().async_will_remove_from_hass()
            return
        self._is_removed = True
        plan_id = self._open_plan_id
        has_to_stop = plan_id is not None or self._open_timed_moves > 0
        is_command_open = (
            self.device.position is None
            and self.coordinator.travel_times(self.device_key).configured
            and self.coordinator.has_open_movement(self.device_key)
        )
        if self._cancel_timed_stop is not None or self._is_stop_open or is_command_open:
            # Nobody will know if the motor was stopped in time, or notice that it
            # starts, so its position is unknown
            self.async_cancel_plans()
            self._forget_position()
        elif self._estimator.direction:
            # It goes on to its target, but nobody follows it there. Without this, its
            # groups would show the movement forever.
            self._estimator.stop(monotonic(), MAX_TRAVEL_TIME)
        self._end_learning()
        self._forget_destination()
        if self._cancel_tick is not None:
            self._cancel_tick()
            self._cancel_tick = None
        if has_to_stop:
            # Only now, so that nothing else can happen while it waits
            await self._async_stop_before_removal(plan_id)
        await super().async_will_remove_from_hass()

    async def _async_stop_before_removal(self, plan_id: int | None) -> None:
        """Try to stop an iveo motor that would go on to its end otherwise."""
        try:
            async with asyncio.timeout(UNLOAD_STOP_TIMEOUT):
                await self.coordinator.async_stop_timed_movement(self.device, plan_id)
        except (SelveError, TimeoutError) as err:
            _LOGGER.warning(
                "%s was not stopped before it was removed, and may go on to its end: "
                "%s",
                self.entity_id,
                str(err) or type(err).__name__,
            )

    async def _async_stop_before_shutdown(self, _event: Event) -> None:
        """Stop a timed movement, because nobody ends it while Home Assistant is off.

        Such a movement can also be on its way, or still wait. Then it is stopped right
        after its answer, or never sent.

        Entities are not removed then. Unlike after a removal, the position is still
        known, because the movement is followed until the stop is answered.
        """
        plan_id = self._open_plan_id
        if plan_id is None and not self._open_timed_moves:
            return
        if self._cancel_planned_stop():
            # There must not be a second one
            self._is_stop_open = True
        this_command = self._count_command()
        try:
            async with asyncio.timeout(SHUTDOWN_STOP_TIMEOUT):
                is_stopped = await self.coordinator.async_stop_timed_movement(
                    self.device, plan_id
                )
        except (SelveError, TimeoutError) as err:
            if self._is_removed:
                # It has its own stop
                return
            _LOGGER.warning(
                "%s was not stopped before Home Assistant ended, and may go on to its "
                "end: %s",
                self.entity_id,
                str(err) or type(err).__name__,
            )
            if isinstance(err, TimeoutError):
                # Nobody knows if the motor has got it
                self.coordinator.async_forget_position(self.device_key)
            elif self._is_stop_open and self._latest_command == this_command:
                self._restore_planned_stop()
            return
        if is_stopped and not self._is_removed:
            self.async_cancel_plans()
            self._finish_estimate(by_command=True)

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Keep running when the entity is renamed (Home Assistant 2026.11)."""
        # Older versions do not have this method, and never call it
        parent: Any = super()
        parent.async_entity_id_changed(old_entity_id)


class SelveCoverGroup(SelveBaseCover):
    """A group of motors, which all move with a single command."""

    def __init__(self, coordinator: SelveCoordinator, device: SelveDevice) -> None:
        """Set up the group."""
        super().__init__(coordinator, device)
        classes = {device_class_of(member) for member in self._members}
        if len(classes) == 1:
            self._attr_device_class = classes.pop()
        self._attr_assumed_state = not device.has_feedback

    async def async_added_to_hass(self) -> None:
        """Follow the calculated movements of the members."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_register_group(
                self.device_key, self.async_write_ha_state
            )
        )

    @property
    def supported_features(self) -> CoverEntityFeature:
        """Return the features. iveo needs the travel times of all members."""
        features = self._attr_supported_features
        if self.device.has_feedback or self._positionable_motors:
            features |= CoverEntityFeature.SET_POSITION
        return features

    @property
    def _members(self) -> list[SelveDevice]:
        return self.coordinator.members_of(self.device)

    @property
    def _positionable_motors(self) -> list[tuple[SelveDevice, Motor]]:
        """Return all members and their covers, or nothing if one cannot be stopped.

        This is the case without travel times, or if the cover is disabled.
        """
        members = self._members
        found = [
            (member, motor)
            for member in members
            if self.coordinator.manages_positions(member)
            and (motor := self.coordinator.motors.get(member.key)) is not None
        ]
        return found if len(found) == len(members) else []

    @property
    def _is_awning(self) -> bool:
        members = self._members
        return bool(members) and all(member.is_awning for member in members)

    @property
    def current_cover_position(self) -> int | None:
        """Return the average position of the members."""
        positions = [self._position_of(member) for member in self._members]
        known = [position for position in positions if position is not None]
        if not known or len(known) != len(positions):
            return None
        return round(sum(known) / len(known))

    @property
    def is_closed(self) -> bool | None:
        """Return True if all members are closed."""
        states = [self._is_member_closed(member) for member in self._members]
        if False in states:
            return False
        return None if not states or None in states else True

    @property
    def is_opening(self) -> bool:
        """Return True while a member opens."""
        return OPENING in self._directions

    @property
    def is_closing(self) -> bool:
        """Return True while a member closes."""
        return CLOSING in self._directions

    @property
    def _directions(self) -> set[int]:
        return {
            self._direction_of(member) or self._estimated_direction_of(member)
            for member in self._members
        }

    def _estimated_direction_of(self, member: SelveDevice) -> int:
        direction = self.coordinator.estimator(member.key).direction
        return direction if self._counts_like(member) else -direction

    def _is_member_closed(self, member: SelveDevice) -> bool | None:
        if (position := self._position_of(member)) is not None:
            return position == 0
        if member.reported_closed is None:
            return None
        return member.reported_closed != self._is_awning

    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open all members."""
        await self._async_run(OPENING)

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close all members."""
        await self._async_run(CLOSING)

    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Stop all members."""
        await self.coordinator.async_send_command(
            self.device, CMD_STOP, run_state=_stopped
        )
        self.coordinator.async_group_moved(self.device, RunState.STOPPED)

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Move all members to a position."""
        target: int = kwargs[ATTR_POSITION]
        if self.device.has_feedback:
            position = self._convert(target)
            await self.coordinator.async_send_command(
                self.device,
                CMD_MOVE_TO,
                position,
                run_state=partial(_run_state_to, position),
            )
            self.coordinator.async_group_moved_to(self.device, position)
            self.async_write_ha_state()
        elif target in (0, 100):
            await self._async_run(OPENING if target else CLOSING)
        else:
            await self._async_move_members(target)

    async def _async_move_members(self, target: int) -> None:
        """Move each iveo motor on its own, because each needs its own stop."""
        motors = self._positionable_motors
        if not motors or any(
            motor.current_cover_position is None for _, motor in motors
        ):
            # Before the first command, so that not only some of them move
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="position_unknown"
            )
        results = await asyncio.gather(
            *(
                motor.async_set_cover_position(
                    position=target if self._counts_like(member) else 100 - target
                )
                for member, motor in motors
            ),
            return_exceptions=True,
        )
        # The others still go to their target, so an error waits until all have started
        for result in results:
            if isinstance(result, BaseException):
                raise result

    async def _async_run(self, direction: int) -> None:
        command, run_state = self._movement(direction)
        end = 0 if run_state is RunState.MOVING_UP else 100
        await self.coordinator.async_send_command(
            self.device, command, run_state=partial(_run_state_to, end)
        )
        self.coordinator.async_group_moved(self.device, run_state)
        self.async_write_ha_state()
