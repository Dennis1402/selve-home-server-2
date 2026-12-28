"""Sensors of the SELVE Home Server 2: weather, saved positions and diagnostics."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    LIGHT_LUX,
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SelveConfigEntry, SelveCoordinator
from .entity import SelveEntity, SelveGatewayEntity, async_add_devices
from .models import DeviceKind, GatewayInfo, LightState, SelveDevice, SensorReadings

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class SelveSensorDescription(SensorEntityDescription):
    """Describe a value of a commeo sensor."""

    value_fn: Callable[[SensorReadings], float | str | None]


@dataclass(frozen=True, kw_only=True)
class SelvePositionDescription(SensorEntityDescription):
    """Describe a position that a motor has saved."""

    slot: int


@dataclass(frozen=True, kw_only=True)
class SelveGatewaySensorDescription(SensorEntityDescription):
    """Describe a value of the Home Server."""

    value_fn: Callable[[GatewayInfo], int | datetime | None]


SENSORS = (
    SelveSensorDescription(
        key="temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        value_fn=lambda readings: readings.temperature,
    ),
    SelveSensorDescription(
        key="wind_speed",
        device_class=SensorDeviceClass.WIND_SPEED,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfSpeed.METERS_PER_SECOND,
        suggested_display_precision=1,
        value_fn=lambda readings: readings.wind_speed,
    ),
    SelveSensorDescription(
        key="illuminance",
        device_class=SensorDeviceClass.ILLUMINANCE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=LIGHT_LUX,
        suggested_display_precision=0,
        value_fn=lambda readings: readings.illuminance,
    ),
    *(
        SelveSensorDescription(
            key=f"sun_{number}",
            translation_key="sun",
            translation_placeholders={"number": str(number)},
            device_class=SensorDeviceClass.ILLUMINANCE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=LIGHT_LUX,
            suggested_display_precision=0,
            value_fn=value_fn,
        )
        for number, value_fn in (
            (1, lambda readings: readings.sun_1),
            (2, lambda readings: readings.sun_2),
            (3, lambda readings: readings.sun_3),
        )
    ),
    SelveSensorDescription(
        key="light",
        translation_key="light",
        device_class=SensorDeviceClass.ENUM,
        options=[state.name.lower() for state in LightState],
        value_fn=lambda readings: (
            readings.light.name.lower() if readings.light else None
        ),
    ),
)

POSITION_SENSORS = tuple(
    SelvePositionDescription(
        key=f"position_{slot}",
        translation_key=f"position_{slot}",
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
        # The server does not tell a position, so it stays unknown until one is saved
        # with Home Assistant.
        entity_registry_enabled_default=False,
        slot=slot,
    )
    for slot in (1, 2)
)

GATEWAY_SENSORS = (
    SelveGatewaySensorDescription(
        key="rssi",
        translation_key="rssi",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda info: info.rssi,
    ),
    SelveGatewaySensorDescription(
        key="started",
        translation_key="started",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda info: (
            datetime.fromtimestamp(info.started, UTC) if info.started else None
        ),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SelveConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        SelveGatewaySensor(coordinator, description)
        for description in GATEWAY_SENSORS
        if description.value_fn(coordinator.data.info) is not None
    )

    def create(
        coordinator: SelveCoordinator, device: SelveDevice
    ) -> Iterator[SensorEntity]:
        if (
            device.kind is DeviceKind.COVER
            and not device.is_group
            and not coordinator.needs_travel_times(device)
        ):
            # The others have numbers instead, because Home Assistant can change them
            for position in POSITION_SENSORS:
                yield SelvePositionSensor(coordinator, device, position)
        if device.readings is None:
            return
        for description in SENSORS:
            if description.value_fn(device.readings) is not None:
                yield SelveSensor(coordinator, device, description)

    async_add_devices(entry, async_add_entities, create)


class SelveSensor(SelveEntity, SensorEntity):
    """A value of a commeo sensor."""

    entity_description: SelveSensorDescription

    def __init__(
        self,
        coordinator: SelveCoordinator,
        device: SelveDevice,
        description: SelveSensorDescription,
    ) -> None:
        """Set up the sensor."""
        super().__init__(coordinator, device, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> float | str | None:
        """Return the value."""
        readings = self.device.readings
        return self.entity_description.value_fn(readings) if readings else None


class SelvePositionSensor(SelveEntity, SensorEntity):
    """Where a motor goes that has saved a position itself.

    The server does not tell this. So it is unknown until the position is saved with
    the button in Home Assistant.
    """

    entity_description: SelvePositionDescription

    def __init__(
        self,
        coordinator: SelveCoordinator,
        device: SelveDevice,
        description: SelvePositionDescription,
    ) -> None:
        """Set up the sensor."""
        super().__init__(coordinator, device, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> int | None:
        """Return the position, as the cover counts it."""
        return self.coordinator.saved_position(
            self.device_key, self.entity_description.slot
        )


class SelveGatewaySensor(SelveGatewayEntity, SensorEntity):
    """A value of the Home Server."""

    entity_description: SelveGatewaySensorDescription

    def __init__(
        self,
        coordinator: SelveCoordinator,
        description: SelveGatewaySensorDescription,
    ) -> None:
        """Set up the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> int | datetime | None:
        """Return the value."""
        return self.entity_description.value_fn(self.coordinator.data.info)
