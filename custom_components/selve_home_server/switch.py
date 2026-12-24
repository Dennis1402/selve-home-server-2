"""Switches of the SELVE Home Server 2: plugs, switching actuators, automatic mode."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CMD_AUTOMATIC, CMD_MANUAL, CMD_OFF, CMD_ON
from .coordinator import SelveConfigEntry, SelveCoordinator
from .entity import SelveEntity, async_add_devices
from .models import ActuatorProfile, DeviceFlags, DeviceKind, SelveDevice

PARALLEL_UPDATES = 1

# Selects the icon of actuators that are no plug
TRANSLATION_KEYS = {
    ActuatorProfile.LIGHT_NIGHT: "light",
    ActuatorProfile.LIGHT_DUSK: "light",
    ActuatorProfile.HEATING: "heating",
    ActuatorProfile.COOLING: "cooling",
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SelveConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the switches."""

    def create(
        coordinator: SelveCoordinator, device: SelveDevice
    ) -> Iterator[SwitchEntity]:
        if device.kind is DeviceKind.SWITCH:
            yield SelveSwitch(coordinator, device)
        elif (
            device.kind is DeviceKind.COVER
            and device.has_feedback
            and not device.is_group
        ):
            yield SelveAutomaticSwitch(coordinator, device)

    async_add_devices(entry, async_add_entities, create)


class SelveSwitch(SelveEntity, SwitchEntity):
    """A plug, a switching actuator, or a group of them."""

    def __init__(self, coordinator: SelveCoordinator, device: SelveDevice) -> None:
        """Set up the switch."""
        super().__init__(coordinator, device)
        self._attr_assumed_state = not device.has_feedback
        if not device.is_plug and device.profile in TRANSLATION_KEYS:
            self._attr_translation_key = TRANSLATION_KEYS[
                ActuatorProfile(device.profile)
            ]
            self._attr_device_class = SwitchDeviceClass.SWITCH
        elif not device.is_group:
            self._attr_device_class = SwitchDeviceClass.OUTLET
        self._assumed: bool | None = None

    @property
    def is_on(self) -> bool | None:
        """Return True if the switch, or a member of the group, is on."""
        device = self.device
        if not device.has_feedback:
            return self._assumed
        if not device.is_group:
            return device.is_on
        states = [member.is_on for member in self.coordinator.members_of(device)]
        if True in states:
            return True
        return None if not states or None in states else False

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the switch on."""
        await self._async_switch(CMD_ON, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the switch off."""
        await self._async_switch(CMD_OFF, False)

    async def _async_switch(self, command: str, is_on: bool) -> None:
        await self.coordinator.async_send_command(self.device, command, is_on=is_on)
        self._assumed = is_on
        self.async_write_ha_state()


class SelveAutomaticSwitch(SelveEntity, SwitchEntity):
    """Automatic mode, in which a motor follows its sensors and timers."""

    _attr_translation_key = "automatic"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: SelveCoordinator, device: SelveDevice) -> None:
        """Set up the switch."""
        super().__init__(coordinator, device, "automatic")
        self._attr_entity_registry_enabled_default = bool(
            device.flags & (DeviceFlags.SENSOR_LEARNED | DeviceFlags.AUTOMATIC)
        )

    @property
    def is_on(self) -> bool:
        """Return True in automatic mode."""
        return DeviceFlags.AUTOMATIC in self.device.flags

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Switch to automatic mode."""
        device = self.device
        await self.coordinator.async_send_command(
            device, CMD_AUTOMATIC, flags=device.flags | DeviceFlags.AUTOMATIC
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Switch to manual mode."""
        device = self.device
        await self.coordinator.async_send_command(
            device, CMD_MANUAL, flags=device.flags & ~DeviceFlags.AUTOMATIC
        )
