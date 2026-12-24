"""Binary sensors of the SELVE Home Server 2: messages of motors and sensors."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SelveConfigEntry, SelveCoordinator
from .entity import SelveEntity, async_add_devices
from .models import DeviceFlags, DeviceKind, SelveDevice

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class SelveBinarySensorDescription(BinarySensorEntityDescription):
    """Describe a binary sensor."""

    value_fn: Callable[[SelveDevice], bool | None]
    exists_fn: Callable[[SelveDevice], bool]
    needs_sensor: bool = False
    """Only enable this by default if a sensor is taught in to the motor."""


def _is_motor(device: SelveDevice) -> bool:
    return device.kind is DeviceKind.COVER


def _flag(flag: DeviceFlags) -> Callable[[SelveDevice], bool]:
    return lambda device: flag in device.flags


DESCRIPTIONS = (
    SelveBinarySensorDescription(
        key="connection",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: DeviceFlags.TIMEOUT not in device.flags,
        exists_fn=lambda device: True,
    ),
    SelveBinarySensorDescription(
        key="obstacle",
        translation_key="obstacle",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_flag(DeviceFlags.OBSTACLE),
        exists_fn=_is_motor,
    ),
    SelveBinarySensorDescription(
        key="overload",
        translation_key="overload",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_flag(DeviceFlags.OVERLOAD),
        exists_fn=_is_motor,
    ),
    SelveBinarySensorDescription(
        key="emergency",
        translation_key="emergency",
        device_class=BinarySensorDeviceClass.SAFETY,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=_flag(DeviceFlags.EMERGENCY),
        exists_fn=_is_motor,
    ),
    SelveBinarySensorDescription(
        key="sensor_lost",
        translation_key="sensor_lost",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        needs_sensor=True,
        value_fn=_flag(DeviceFlags.SENSOR_LOST),
        exists_fn=_is_motor,
    ),
    SelveBinarySensorDescription(
        key="wind_alarm",
        translation_key="wind_alarm",
        device_class=BinarySensorDeviceClass.SAFETY,
        needs_sensor=True,
        value_fn=_flag(DeviceFlags.WIND_ALARM),
        exists_fn=_is_motor,
    ),
    SelveBinarySensorDescription(
        key="rain_alarm",
        translation_key="rain_alarm",
        device_class=BinarySensorDeviceClass.SAFETY,
        needs_sensor=True,
        value_fn=_flag(DeviceFlags.RAIN_ALARM),
        exists_fn=_is_motor,
    ),
    SelveBinarySensorDescription(
        key="frost_alarm",
        translation_key="frost_alarm",
        device_class=BinarySensorDeviceClass.SAFETY,
        needs_sensor=True,
        value_fn=_flag(DeviceFlags.FROST_ALARM),
        exists_fn=_is_motor,
    ),
    SelveBinarySensorDescription(
        key="battery",
        device_class=BinarySensorDeviceClass.BATTERY,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: (
            device.readings.battery_low if device.readings else None
        ),
        exists_fn=lambda device: device.kind is DeviceKind.SENSOR,
    ),
    SelveBinarySensorDescription(
        key="rain",
        translation_key="rain",
        device_class=BinarySensorDeviceClass.MOISTURE,
        value_fn=lambda device: device.readings.rain if device.readings else None,
        exists_fn=lambda device: bool(
            device.readings and device.readings.rain is not None
        ),
    ),
    SelveBinarySensorDescription(
        key="wind_threshold",
        translation_key="wind_threshold",
        device_class=BinarySensorDeviceClass.SAFETY,
        value_fn=lambda device: device.readings.wind_alarm if device.readings else None,
        exists_fn=lambda device: bool(
            device.readings and device.readings.wind_alarm is not None
        ),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SelveConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensors."""

    def create(
        coordinator: SelveCoordinator, device: SelveDevice
    ) -> Iterator[SelveBinarySensor]:
        if device.is_group or not device.has_feedback:
            return
        for description in DESCRIPTIONS:
            if description.exists_fn(device):
                yield SelveBinarySensor(coordinator, device, description)

    async_add_devices(entry, async_add_entities, create)


class SelveBinarySensor(SelveEntity, BinarySensorEntity):
    """A message of a commeo device."""

    entity_description: SelveBinarySensorDescription

    def __init__(
        self,
        coordinator: SelveCoordinator,
        device: SelveDevice,
        description: SelveBinarySensorDescription,
    ) -> None:
        """Set up the binary sensor."""
        super().__init__(coordinator, device, description.key)
        self.entity_description = description
        if description.needs_sensor:
            self._attr_entity_registry_enabled_default = (
                DeviceFlags.SENSOR_LEARNED in device.flags
            )

    @property
    def is_on(self) -> bool | None:
        """Return the state."""
        return self.entity_description.value_fn(self.device)
