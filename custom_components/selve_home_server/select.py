"""Selects of the SELVE Home Server 2: the type of iveo devices."""

from __future__ import annotations

from collections.abc import Iterator

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SelveConfigEntry, SelveCoordinator
from .entity import SelveEntity, async_add_devices
from .models import DeviceKind, SelveDevice, SelveSystem

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SelveConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the type selection of iveo devices."""

    def create(
        coordinator: SelveCoordinator, device: SelveDevice
    ) -> Iterator[SelveDeviceType]:
        if device.system is SelveSystem.IVEO and not device.is_group:
            yield SelveDeviceType(coordinator, device)

    async_add_devices(entry, async_add_entities, create)


class SelveDeviceType(SelveEntity, SelectEntity):
    """Whether an iveo device is a motor or a switch.

    The server does not tell this, so the user has to choose it.
    """

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "device_type"

    def __init__(self, coordinator: SelveCoordinator, device: SelveDevice) -> None:
        """Set up the select."""
        super().__init__(coordinator, device, "device_type")
        self._attr_options = [DeviceKind.COVER.value, DeviceKind.SWITCH.value]

    @property
    def current_option(self) -> str:
        """Return the current type."""
        return self.device.kind.value

    async def async_select_option(self, option: str) -> None:
        """Change the type. The integration reloads to replace the entities."""
        if option != self.current_option:
            self.coordinator.async_set_iveo_type(self.device_key, DeviceKind(option))
