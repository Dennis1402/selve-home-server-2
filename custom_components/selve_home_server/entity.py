"""Base entity of the SELVE Home Server 2 integration."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import AddedDevice, SelveConfigEntry, SelveCoordinator
from .models import ActuatorProfile, DeviceKind, SelveDevice, SelveSystem

_PROFILE_KEYS: dict[int | None, str] = {
    profile: profile.name.lower() for profile in ActuatorProfile
}
# Models in English. The keys also select the translated name of a device without one.
MODELS = {
    "blind_inside": "Venetian blind (inside)",
    "blind_outside": "Venetian blind (outside)",
    "awning_inside": "Awning (inside)",
    "awning_outside": "Awning (outside)",
    "awning_business": "Awning (commercial)",
    "roller_shutter": "Roller shutter",
    "window": "Window",
    "folding_shutter": "Folding shutter",
    "light_night": "Light switch (night)",
    "light_dusk": "Light switch (dusk)",
    "heating": "Heating switch",
    "cooling": "Cooling switch",
    "switch": "Switch",
    "switch_sun": "Switch (sun)",
    "group": "Group",
    "plug": "Plug",
    "iveo_plug": "Plug",
    "cover": "Drive",
    "sensor": "Sensor",
}


def model_key(device: SelveDevice) -> str:
    """Return the key of the model of a device."""
    if device.is_group:
        return "group"
    if device.is_plug:
        return "plug"
    if (key := _PROFILE_KEYS.get(device.profile)) is not None:
        return key
    if device.system is SelveSystem.IVEO and device.kind is DeviceKind.SWITCH:
        return "iveo_plug"
    return device.kind.value


def _system_name(device: SelveDevice) -> str:
    return "commeo" if device.system is SelveSystem.COMMEO else "iveo"


def model_name(device: SelveDevice) -> str:
    """Return the model shown for a device, such as "commeo Roller shutter"."""
    return f"{_system_name(device)} {MODELS[model_key(device)]}"


@callback
def async_add_devices(
    entry: SelveConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    create: Callable[[SelveCoordinator, SelveDevice], Iterable[Entity]],
) -> None:
    """Add entities for all devices, now and when new ones are taught in."""
    coordinator = entry.runtime_data
    added: dict[str, AddedDevice] = {}
    # The coordinator removes a device from it that the user has deleted
    coordinator.added_devices.append(added)

    @callback
    def add_new() -> None:
        entities: list[Entity] = []
        for key, device in coordinator.data.devices.items():
            # A sensor without contact has no values at first
            values = device.readings.available if device.readings else frozenset()
            if key in added and values <= added[key].values:
                continue
            known = added.setdefault(key, AddedDevice())
            known.values |= values
            new = [
                entity
                for entity in create(coordinator, device)
                if entity.unique_id not in known.unique_ids
            ]
            known.unique_ids.update(entity.unique_id for entity in new)
            entities += new
        if entities:
            async_add_entities(entities)

    add_new()
    entry.async_on_unload(coordinator.async_add_listener(add_new))


class SelveGatewayEntity(CoordinatorEntity[SelveCoordinator]):
    """An entity of the Home Server itself."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: SelveCoordinator, key: str) -> None:
        """Set up the entity."""
        super().__init__(coordinator)
        uid = coordinator.config_entry.unique_id
        self._attr_unique_id = f"{uid}_{key}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, f"{uid}")})


class SelveEntity(CoordinatorEntity[SelveCoordinator]):
    """An entity of a device or group behind the Home Server."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: SelveCoordinator, device: SelveDevice, key: str | None = None
    ) -> None:
        """Set up the entity. Without a key, it is the main one of its device."""
        super().__init__(coordinator)
        self.device_key = device.key
        self._last_device = device
        base = f"{coordinator.config_entry.unique_id}_{device.key}"
        self._attr_unique_id = f"{base}_{key}" if key else base
        if key is None:
            self._attr_name = None
        if device.name:
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, base)},
                manufacturer=MANUFACTURER,
                model=model_name(device),
                name=device.name,
                serial_number=None if device.is_group else device.address,
                sw_version=device.firmware,
                via_device_id=coordinator.hub_id,
            )
        else:
            # Home Assistant translates it into the language of the system
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, base)},
                manufacturer=MANUFACTURER,
                model=model_name(device),
                serial_number=None if device.is_group else device.address,
                sw_version=device.firmware,
                translation_key=model_key(device),
                translation_placeholders={
                    "system": _system_name(device),
                    "number": device.sid,
                },
                via_device_id=coordinator.hub_id,
            )

    @property
    def device(self) -> SelveDevice:
        """Return the current state of the device."""
        self._last_device = self.coordinator.data.devices.get(
            self.device_key, self._last_device
        )
        return self._last_device

    @property
    def available(self) -> bool:
        """Return False if the server is offline or no longer knows the device."""
        return super().available and self.device_key in self.coordinator.data.devices
