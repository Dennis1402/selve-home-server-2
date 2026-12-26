"""Numbers of the SELVE Home Server 2: travel times to estimate positions."""

from __future__ import annotations

from collections.abc import Iterator

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberMode,
)
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN, MAX_TRAVEL_TIME, MIN_TRAVEL_TIME
from .coordinator import SelveConfigEntry, SelveCoordinator
from .entity import SelveEntity, async_add_devices
from .models import SelveDevice

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SelveConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up travel times for covers that do not report their position."""

    def create(
        coordinator: SelveCoordinator, device: SelveDevice
    ) -> Iterator[SelveTravelTime]:
        if coordinator.needs_travel_times(device):
            yield SelveTravelTime(coordinator, device, "opening")
            yield SelveTravelTime(coordinator, device, "closing")

    async_add_devices(entry, async_add_entities, create)


class SelveTravelTime(SelveEntity, NumberEntity):
    """The time for a full run in one direction. 0 turns the estimate off."""

    _attr_device_class = NumberDeviceClass.DURATION
    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _attr_native_max_value = MAX_TRAVEL_TIME
    _attr_native_min_value = 0
    _attr_native_step = 0.1
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS

    def __init__(
        self, coordinator: SelveCoordinator, device: SelveDevice, direction: str
    ) -> None:
        """Set up the number."""
        super().__init__(coordinator, device, f"{direction}_time")
        self._attr_translation_key = f"{direction}_time"
        self._direction = direction

    @property
    def native_value(self) -> float:
        """Return the travel time."""
        times = self.coordinator.travel_times(self.device_key)
        return times.opening if self._direction == "opening" else times.closing

    async def async_set_native_value(self, value: float) -> None:
        """Save the travel time."""
        if value < 0 or 0 < value < MIN_TRAVEL_TIME:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="travel_time_too_short",
                translation_placeholders={"minimum": str(MIN_TRAVEL_TIME)},
            )
        self.coordinator.async_store_travel(self.device_key, **{self._direction: value})
        # The cover gets its position slider as soon as both times are set
        self.coordinator.async_update_listeners()
