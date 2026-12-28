"""Switches of the SELVE Home Server 2: plugs, switching actuators, automatic mode."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.const import STATE_OFF, STATE_ON, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity

from .const import CMD_AUTOMATIC, CMD_MANUAL, CMD_OFF, CMD_ON
from .coordinator import SelveConfigEntry, SelveCoordinator
from .entity import SelveEntity, async_add_devices
from .models import (
    ActuatorProfile,
    DeviceFlags,
    DeviceKind,
    SelveDevice,
    SelveSystem,
)

# The client sends one command at a time. With a limit here, a newer command could not
# replace an older one that still waits, and a rejected one would hold up the others.
PARALLEL_UPDATES = 0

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


class _AssumedState(ExtraStoredData):
    """The last state that Home Assistant told an iveo switch."""

    def __init__(self, is_on: bool) -> None:
        """Remember the state."""
        self._is_on = is_on

    def as_dict(self) -> dict[str, bool]:
        """Return the state for the storage."""
        return {"assumed_on": self._is_on}


class SelveSwitch(SelveEntity, SwitchEntity, RestoreEntity):
    """A plug, a switching actuator, or a group of them."""

    def __init__(self, coordinator: SelveCoordinator, device: SelveDevice) -> None:
        """Set up the switch."""
        super().__init__(coordinator, device)
        self._attr_assumed_state = not device.has_feedback
        if not device.is_plug and device.profile in TRANSLATION_KEYS:
            self._attr_translation_key = TRANSLATION_KEYS[
                ActuatorProfile(device.profile)
            ]
        if not device.is_group:
            # The server does not tell what an iveo device is. Most of them are plugs.
            is_outlet = device.is_plug or device.system is SelveSystem.IVEO
            self._attr_device_class = (
                SwitchDeviceClass.OUTLET if is_outlet else SwitchDeviceClass.SWITCH
            )

    async def async_added_to_hass(self) -> None:
        """Restore the last state of an iveo switch, which nobody else knows."""
        await super().async_added_to_hass()
        if self.device.has_feedback or self.device_key in self._assumed:
            return
        restored = await self._async_restored_state()
        if restored is not None:
            self._assumed[self.device_key] = restored
            # A group that was added earlier shows it as well
            self.coordinator.async_update_listeners()

    async def _async_restored_state(self) -> bool | None:
        """Return the state from the previous run, even if it was unavailable."""
        if (extra := await self.async_get_last_extra_data()) is not None:
            value = extra.as_dict().get("assumed_on")
            if isinstance(value, bool):
                return value
        last = await self.async_get_last_state()
        if last is not None and last.state in (STATE_ON, STATE_OFF):
            return last.state == STATE_ON
        return None

    @property
    def extra_restore_state_data(self) -> ExtraStoredData | None:
        """Keep the assumed state, which the shown state loses while unavailable."""
        if self.device.has_feedback:
            return None
        if (assumed := self._assumed.get(self.device_key)) is None:
            return None
        return _AssumedState(assumed)

    @property
    def _assumed(self) -> dict[str, bool]:
        return self.coordinator.assumed_switches

    def _is_device_on(self, device: SelveDevice) -> bool | None:
        return device.is_on if device.has_feedback else self._assumed.get(device.key)

    @property
    def is_on(self) -> bool | None:
        """Return True if the switch, or a member of the group, is on."""
        device = self.device
        members = self.coordinator.members_of(device) if device.is_group else []
        if not members:
            return self._is_device_on(device)
        states = [self._is_device_on(member) for member in members]
        if True in states:
            return True
        return None if None in states else False

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the switch on."""
        await self._async_switch(CMD_ON, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the switch off."""
        await self._async_switch(CMD_OFF, False)

    async def _async_switch(self, command: str, is_on: bool) -> None:
        device = self.device
        await self.coordinator.async_send_command(device, command, is_on=is_on)
        if device.has_feedback:
            self.async_write_ha_state()
            return
        members = self.coordinator.members_of(device) if device.is_group else []
        self._assumed.update(dict.fromkeys((d.key for d in (device, *members)), is_on))
        # A group shows the state of its members, and the other way round
        self.coordinator.async_update_listeners()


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
        await self.coordinator.async_send_command(
            self.device,
            CMD_AUTOMATIC,
            flags=lambda device: device.flags | DeviceFlags.AUTOMATIC,
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Switch to manual mode."""
        await self.coordinator.async_send_command(
            self.device,
            CMD_MANUAL,
            flags=lambda device: device.flags & ~DeviceFlags.AUTOMATIC,
        )
