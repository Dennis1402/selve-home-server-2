"""Buttons of the SELVE Home Server 2: positions, steps and the learning run."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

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

PARALLEL_UPDATES = 1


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

    async def async_press(self) -> None:
        """Send the command, or use a position saved in Home Assistant."""
        if await self._async_use_own_position():
            return
        device = self.device
        await self.coordinator.async_send_command(
            device, self.entity_description.command
        )
        if self.entity_description.moves and device.position is None:
            # Where the motor stops is only known to the motor
            self.coordinator.async_forget_position(device.key)

    async def _async_use_own_position(self) -> bool:
        """Save or approach a position without the help of the motor.

        iveo motors confirm neither that they have saved a position nor where they
        stop. With known travel times, Home Assistant can do both itself.
        Return False if the motor has to do it.
        """
        slot = self.entity_description.slot
        key = self.device_key
        motor = self.coordinator.motors.get(key)
        if (
            slot is None
            or motor is None
            or self.device.position is not None
            or not self.coordinator.travel_times(key).configured
        ):
            return False
        if self.entity_description.moves:
            if (saved := self.coordinator.saved_position(key, slot)) is None:
                return False
            await motor.async_set_cover_position(position=saved)
            return True
        if (position := motor.current_cover_position) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="position_unknown"
            )
        self.coordinator.async_save_position(key, slot, position)
        return True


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
            motor.async_finish_learning()
