"""Buttons of the SELVE Home Server 2: positions, steps and the learning run."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    CMD_GO_POSITION_1,
    CMD_GO_POSITION_2,
    CMD_SAVE_POSITION_1,
    CMD_SAVE_POSITION_2,
    CMD_STEP_DOWN,
    CMD_STEP_UP,
    DOMAIN,
)
from .coordinator import Motor, SelveConfigEntry, SelveCoordinator
from .entity import SelveEntity, async_add_devices
from .models import DeviceKind, SelveDevice

# The client sends one command at a time. With a limit here, a press would wait for the
# buttons of all other covers, and could not replace an older command.
PARALLEL_UPDATES = 0

# The constant in homeassistant.components.cover is deprecated
ATTR_POSITION = "position"


@dataclass(frozen=True, kw_only=True)
class SelveButtonDescription(ButtonEntityDescription):
    """Describe a button."""

    command: str
    commeo_only: bool = False
    moves: bool = True
    slot: int | None = None
    """Number of the saved position that the button uses."""


BUTTONS = (
    SelveButtonDescription(
        key="go_position_1",
        translation_key="go_position_1",
        command=CMD_GO_POSITION_1,
        slot=1,
    ),
    SelveButtonDescription(
        key="go_position_2",
        translation_key="go_position_2",
        command=CMD_GO_POSITION_2,
        slot=2,
    ),
    SelveButtonDescription(
        key="save_position_1",
        translation_key="save_position_1",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        command=CMD_SAVE_POSITION_1,
        slot=1,
        moves=False,
    ),
    SelveButtonDescription(
        key="save_position_2",
        translation_key="save_position_2",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        command=CMD_SAVE_POSITION_2,
        slot=2,
        moves=False,
    ),
    SelveButtonDescription(
        key="step_up",
        translation_key="step_up",
        entity_registry_enabled_default=False,
        command=CMD_STEP_UP,
        commeo_only=True,
    ),
    SelveButtonDescription(
        key="step_down",
        translation_key="step_down",
        entity_registry_enabled_default=False,
        command=CMD_STEP_DOWN,
        commeo_only=True,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SelveConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the buttons."""

    def create(
        coordinator: SelveCoordinator, device: SelveDevice
    ) -> Iterator[ButtonEntity]:
        if device.kind is not DeviceKind.COVER or device.is_group:
            return
        for description in BUTTONS:
            if device.has_feedback or not description.commeo_only:
                yield SelveButton(coordinator, device, description)
        if coordinator.needs_travel_times(device):
            yield SelveLearnStartButton(coordinator, device, "learn_start")
            yield SelveLearnFinishButton(coordinator, device, "learn_finish")

    async_add_devices(entry, async_add_entities, create)


class SelveButton(SelveEntity, ButtonEntity):
    """A button that sends one command to a motor."""

    entity_description: SelveButtonDescription

    def __init__(
        self,
        coordinator: SelveCoordinator,
        device: SelveDevice,
        description: SelveButtonDescription,
    ) -> None:
        """Set up the button."""
        super().__init__(coordinator, device, description.key)
        self.entity_description = description
        if description.slot and coordinator.needs_travel_times(device):
            self._attr_entity_registry_enabled_default = True

    @property
    def available(self) -> bool:
        """Return False if Home Assistant has no position to go to.

        This is only known where Home Assistant manages the positions. Otherwise, the
        motor has its own, which may come from a hand-held transmitter. The server does
        not tell if there are any, so these buttons stay available.
        """
        if not super().available:
            return False
        slot = self.entity_description.slot
        if slot is None or not self.coordinator.manages_positions(self.device):
            return True
        if self.device_key not in self.coordinator.motors:
            # The cover is disabled, so nobody could stop the motor in time
            return False
        return (
            not self.entity_description.moves
            or self.coordinator.saved_position(self.device_key, slot) is not None
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return where the button goes, if this is known."""
        slot = self.entity_description.slot
        if slot is None or not self.entity_description.moves:
            return None
        position = self.coordinator.saved_position(self.device_key, slot)
        return None if position is None else {ATTR_POSITION: position}

    async def async_press(self) -> None:
        """Send the command, or use a position saved in Home Assistant."""
        device = self.device
        slot = self.entity_description.slot
        if slot is not None and self.coordinator.manages_positions(device):
            await self._async_use_own_position(slot)
            return
        moves = self.entity_description.moves
        if slot is not None and not moves and device.has_feedback:
            await self._async_save_in_motor(slot)
            return
        await self.coordinator.async_send_command(
            device, self.entity_description.command
        )
        if moves and device.position is None:
            # Where the motor stops is only known to the motor
            self.coordinator.async_forget_position(device.key)

    async def _async_save_in_motor(self, slot: int) -> None:
        """Let a commeo motor save its position, and remember where that is.

        The last update may be older than a movement, for example with a hand-held
        transmitter. So the state is fetched first.
        """
        key = self.device_key
        last_movement = self.coordinator.last_movement(key)
        await self.coordinator.async_fetch_now()
        device = self.device
        position: int | None = None
        # Before the command. Otherwise, the motor would replace its position, and
        # nobody could tell where the new one is.
        if self.coordinator.needs_travel_times(device):
            # Without travel times, the position is never known. The motor can save it
            # all the same.
            self._check_standstill(slot)
        else:
            position = self._check_place(slot, device.position)
        await self.coordinator.async_send_command(
            device, self.entity_description.command
        )
        if self.coordinator.last_movement(key) != last_movement:
            # It may have started before the motor saved its position
            position = None
        await self.coordinator.async_note_motor_position(key, slot, position)

    def _check_standstill(self, slot: int) -> None:
        """Raise an error while the cover moves, because its position is outdated."""
        motor = self.coordinator.motors.get(self.device_key)
        if (
            self.device.run_state
            or (motor is not None and motor.is_moving)
            # The motor could start right before it saves its position
            or self.coordinator.has_open_movement(self.device_key)
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="cover_moving",
                translation_placeholders={"number": str(slot)},
            )

    def _check_place(self, slot: int, position: int | None) -> int:
        """Return the position, unless it is no place that can be saved."""
        self._check_standstill(slot)
        if position is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="position_unknown"
            )
        return position

    async def _async_use_own_position(self, slot: int) -> None:
        """Save or approach a position without the help of the motor.

        iveo motors confirm neither that they have saved a position nor where they
        stop. With known travel times, Home Assistant can do both itself.
        """
        key = self.device_key
        motor = self.coordinator.motors.get(key)
        if self.entity_description.moves:
            saved = self.coordinator.saved_position(key, slot)
            if motor is None or saved is None:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="position_not_saved",
                    translation_placeholders={"number": str(slot)},
                )
            await motor.async_set_cover_position(position=saved)
            return
        position = motor.current_cover_position if motor is not None else None
        await self.coordinator.async_save_position(
            key, slot, self._check_place(slot, position)
        )


class SelveLearnButton(SelveEntity, ButtonEntity):
    """A button for the learning run, which measures the travel times.

    iveo motors do not report when they arrive. So the user has to tell it.
    """

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self, coordinator: SelveCoordinator, device: SelveDevice, key: str
    ) -> None:
        """Set up the button."""
        super().__init__(coordinator, device, key)
        self._attr_translation_key = key

    @property
    def _motor(self) -> Motor | None:
        return self.coordinator.motors.get(self.device_key)


class SelveLearnStartButton(SelveLearnButton):
    """Start a full run to the other end."""

    @property
    def available(self) -> bool:
        """Return False while a learning run is active."""
        motor = self._motor
        return super().available and motor is not None and not motor.is_learning

    async def async_press(self) -> None:
        """Start the run."""
        if (motor := self._motor) is not None:
            await motor.async_start_learning()


class SelveLearnFinishButton(SelveLearnButton):
    """Tell that the cover has reached its end."""

    @property
    def available(self) -> bool:
        """Return True only while a learning run is active."""
        motor = self._motor
        return super().available and motor is not None and motor.is_learning

    async def async_press(self) -> None:
        """Save the time."""
        if (motor := self._motor) is not None:
            await motor.async_finish_learning()
