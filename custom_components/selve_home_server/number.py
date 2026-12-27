"""Numbers of the SELVE Home Server 2: travel times and saved positions."""

from __future__ import annotations

from collections.abc import Iterator
from math import isnan

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberMode,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTime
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
    """Set up the numbers of covers that do not report their position."""

    def create(
        coordinator: SelveCoordinator, device: SelveDevice
    ) -> Iterator[NumberEntity]:
        if coordinator.needs_travel_times(device):
            yield SelveTravelTime(coordinator, device, "opening")
            yield SelveTravelTime(coordinator, device, "closing")
            yield SelveSavedPosition(coordinator, device, 1)
            yield SelveSavedPosition(coordinator, device, 2)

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
        # Written this way, it also refuses "nan", which Home Assistant lets pass
        if not (value == 0 or value >= MIN_TRAVEL_TIME):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="travel_time_too_short",
                translation_placeholders={"minimum": str(MIN_TRAVEL_TIME)},
            )
        # The cover gets its position slider as soon as both times are set
        await self.coordinator.async_store_now(
            self.device_key, **{self._direction: value}
        )


class SelveSavedPosition(SelveEntity, NumberEntity):
    """A position that Home Assistant has saved. It is unknown until then."""

    _attr_entity_category = EntityCategory.CONFIG
    # A slider would show an unknown position as 0
    _attr_mode = NumberMode.BOX
    _attr_native_max_value = 100
    _attr_native_min_value = 0
    _attr_native_step = 1
    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(
        self, coordinator: SelveCoordinator, device: SelveDevice, slot: int
    ) -> None:
        """Set up the number."""
        super().__init__(coordinator, device, f"position_{slot}")
        self._attr_translation_key = f"position_{slot}"
        self._slot = slot

    @property
    def available(self) -> bool:
        """Return False without travel times, because nothing can go there."""
        return super().available and self.coordinator.manages_positions(self.device)

    @property
    def native_value(self) -> int | None:
        """Return the saved position."""
        return self.coordinator.saved_position(self.device_key, self._slot)

    async def async_set_native_value(self, value: float) -> None:
        """Save the position without going there first."""
        if isnan(value):
            # Home Assistant lets it pass
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="position_unknown"
            )
        await self.coordinator.async_save_position(
            self.device_key, self._slot, round(value)
        )

    async def async_clear_saved_position(self) -> None:
        """Forget the position. 0 would not do, because it is a position as well."""
        await self.coordinator.async_clear_position(self.device_key, self._slot)
